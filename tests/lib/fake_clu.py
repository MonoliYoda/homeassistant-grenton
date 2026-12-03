"""An asyncio UDP stand-in for a Grenton CLU, for tests.

Speaks the real framing and encryption with a synthetic key, answers a small
subset of Lua (``checkAlive``, ``fetchValues``, ``get``/``set``/``execute``,
``clientRegister``/``clientDestroy``, ``req_start_ftp``) against an in-memory
object table, and sends ``clientReport`` pushes to registered clients.

Like the real CLU it stays silent on anything it does not understand, on a
method call on an unknown object, and on requests over its size limit. In a
``fetchValues`` or ``clientRegister`` list, unknown objects and unknown
feature indices read as ``nil``, as they do on the real CLU.

    async with FakeClu({"DOU0001": {0: 0}}) as clu:
        async with GrentonClient(clu.host, CIPHER, port=clu.port) as client:
            ...
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Self

from custom_components.grenton.protocol import (
    GrentonCipher,
    LuaValue,
    Pair,
    parse_lua,
    to_lua,
)

SYNTHETIC_KEY = bytes(range(16))
SYNTHETIC_IV = bytes(range(16, 32))
CIPHER = GrentonCipher(SYNTHETIC_KEY, SYNTHETIC_IV)

# The real CLU answered a 1,248-byte request and dropped a 1,488-byte one.
REAL_SIZE_LIMIT = 1248

_REQUEST = re.compile(r"req:([^:]*):([0-9A-Fa-f]+):(.*)", re.S)
_PAIR = re.compile(r"\{\s*([A-Za-z_]\w*)\s*,\s*(\d+)\s*\}")
_FETCH = re.compile(r"SYSTEM:fetchValues\(\{(.*)\}\)", re.S)
_REGISTER = re.compile(
    r'SYSTEM:clientRegister\("([^"]*)",\s*(\d+),\s*(\d+),\s*\{(.*)\}\)', re.S
)
_DESTROY = re.compile(r'SYSTEM:clientDestroy\("([^"]*)",\s*(\d+),\s*(\d+)\)')
_METHOD = re.compile(r"([A-Za-z_]\w*):(get|set|execute)\((.*)\)", re.S)


@dataclass
class Request:
    """One datagram the fake received."""

    text: str
    """Decrypted text, e.g. ``req:10.0.0.9:00ab12:checkAlive()``."""
    size: int
    """Encrypted size in bytes."""
    req_id: str | None = None
    lua: str | None = None
    answered: bool = False


@dataclass
class Call:
    """A ``set`` or ``execute`` the fake carried out."""

    object_id: str
    method: str
    args: list[LuaValue]


@dataclass
class Subscription:
    address: tuple[str, int]
    pairs: list[Pair]
    expires: float = field(default=0.0)


class FakeClu:
    """A fake CLU on ``127.0.0.1`` with a synthetic key.

    ``objects`` maps object id → {feature index → value}. Tests may change it
    directly or with ``set_value``, which also pushes to subscribers.
    """

    def __init__(
        self,
        objects: dict[str, dict[int, LuaValue]] | None = None,
        *,
        cipher: GrentonCipher = CIPHER,
        host: str = "127.0.0.1",
        lapse: float = 60.0,
        size_limit: int | None = REAL_SIZE_LIMIT,
    ) -> None:
        self.objects: dict[str, dict[int, LuaValue]] = objects or {}
        self.cipher = cipher
        self.host = host
        self.port = 0
        self.lapse = lapse
        """Seconds a subscription lives after its last ``clientRegister``."""
        self.size_limit = size_limit
        """Requests encrypting to more bytes than this get no reply."""
        self.alive_token = "0a1b2c3d"
        self.reply_delay = 0.0
        """Seconds to wait before each reply (the reply still goes out in order)."""
        self.drop_next = 0
        """Number of upcoming requests to ignore, as if lost."""
        self.responses: dict[str, str] = {}
        """Raw results for Lua calls the fake does not model, keyed by exact Lua."""
        self.before_reply: Callable[[Request], list[str]] | None = None
        """Returns plaintext messages to send just before the reply to a request."""

        self.requests: list[Request] = []
        self.calls: list[Call] = []
        self.subscriptions: dict[int, Subscription] = {}
        self.max_in_flight = 0

        self._in_flight = 0
        self._transport: asyncio.DatagramTransport | None = None
        self._tasks: set[asyncio.Task[None]] = set()

    # --- Lifecycle ------------------------------------------------------------

    async def start(self) -> None:
        loop = asyncio.get_running_loop()
        transport, _ = await loop.create_datagram_endpoint(
            lambda: _FakeProtocol(self), local_addr=(self.host, 0)
        )
        self._transport = transport
        self.port = transport.get_extra_info("sockname")[1]

    async def close(self) -> None:
        for task in list(self._tasks):
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        if self._transport is not None:
            self._transport.close()
            self._transport = None

    async def __aenter__(self) -> Self:
        await self.start()
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()

    # --- Test controls --------------------------------------------------------

    def set_value(self, object_id: str, index: int, value: LuaValue) -> None:
        """Change a feature and push to every live subscription that covers it."""
        self.objects.setdefault(object_id, {})[index] = value
        for cookie, sub in list(self._live_subscriptions().items()):
            if (object_id, index) in sub.pairs:
                self.push(cookie)

    def push(self, cookie: int) -> None:
        """Send the current values of a live subscription to its client."""
        sub = self._live_subscriptions().get(cookie)
        if sub is None:
            return
        self.send(
            f"resp:{self.host}:00000000:clientReport:{cookie}:"
            f"{to_lua(self._values(sub.pairs))}",
            sub.address,
        )

    def restart(self) -> None:
        """Forget every subscription, as a CLU reboot does."""
        self.subscriptions.clear()

    def send(self, text: str, address: tuple[str, int]) -> None:
        """Encrypt and send a raw message."""
        if self._transport is not None:
            self._transport.sendto(self.cipher.encrypt(text), address)

    # --- Internals ------------------------------------------------------------

    def _live_subscriptions(self) -> dict[int, Subscription]:
        now = asyncio.get_running_loop().time()
        for cookie in [c for c, s in self.subscriptions.items() if s.expires <= now]:
            del self.subscriptions[cookie]
        return self.subscriptions

    def _values(self, pairs: list[Pair]) -> list[LuaValue]:
        return [self.objects.get(o, {}).get(i) for o, i in pairs]

    def _datagram_received(self, data: bytes, address: tuple[str, int]) -> None:
        try:
            text = self.cipher.decrypt(data)
        except ValueError:
            return
        request = Request(text=text, size=len(data))
        if match := _REQUEST.fullmatch(text):
            request.req_id, request.lua = match.group(2), match.group(3)
        self.requests.append(request)
        if self.size_limit is not None and len(data) > self.size_limit:
            return
        if self.drop_next:
            self.drop_next -= 1
            return

        if text == "req_start_ftp":
            self._reply(request, "resp:OK", address)
            return
        if request.req_id is None or request.lua is None:
            return
        result = self._evaluate(request.lua)
        if result is None:
            return  # silence, as the real CLU on an error
        self._reply(
            request,
            f"resp:{self.host}:{request.req_id.zfill(8)}:{result}",
            address,
        )

    def _reply(self, request: Request, text: str, address: tuple[str, int]) -> None:
        extra = self.before_reply(request) if self.before_reply else []
        request.answered = True
        self._in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self._in_flight)

        async def send_later() -> None:
            try:
                if self.reply_delay:
                    await asyncio.sleep(self.reply_delay)
                for message in extra:
                    self.send(message, address)
                self.send(text, address)
            finally:
                self._in_flight -= 1

        task = asyncio.get_running_loop().create_task(send_later())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _evaluate(self, lua: str) -> str | None:
        """Return the result text for ``lua``, or ``None`` to stay silent."""
        if lua in self.responses:
            return self.responses[lua]
        if lua == "checkAlive()":
            return self.alive_token

        if match := _FETCH.fullmatch(lua):
            return "values:" + to_lua(self._values(self._pairs(match.group(1))))

        if match := _REGISTER.fullmatch(lua):
            pairs = self._pairs(match.group(4))
            cookie = int(match.group(3))
            self.subscriptions[cookie] = Subscription(
                address=(match.group(1), int(match.group(2))),
                pairs=pairs,
                expires=asyncio.get_running_loop().time() + self.lapse,
            )
            return f"clientReport:{cookie}:{to_lua(self._values(pairs))}"

        if match := _DESTROY.fullmatch(lua):
            cookie = int(match.group(3))
            self.subscriptions.pop(cookie, None)
            return str(cookie)

        if match := _METHOD.fullmatch(lua):
            object_id, method, arg_text = match.groups()
            if object_id not in self.objects:
                return None
            try:
                args = parse_lua("{" + arg_text + "}")
            except ValueError:
                return None
            if not isinstance(args, list) or not args or not isinstance(args[0], int):
                return None
            index = args[0]
            if method == "get":
                return to_lua(self.objects[object_id].get(index))
            self.calls.append(Call(object_id, method, args))
            if method == "set" and len(args) == 2:
                self.set_value(object_id, index, args[1])
            return "nil"

        return None

    def _pairs(self, text: str) -> list[Pair]:
        return [(o, int(i)) for o, i in _PAIR.findall(text)]


class _FakeProtocol(asyncio.DatagramProtocol):
    def __init__(self, clu: FakeClu) -> None:
        self._clu = clu

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        self._clu._datagram_received(data, addr)

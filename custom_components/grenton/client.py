"""Asyncio client for a Grenton CLU's encrypted UDP protocol.

One UDP socket, one request in flight. Replies are matched to the awaited
request by id; pushes (``clientReport`` messages with id 0) go to a callback.
No Home Assistant imports.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
from collections.abc import Callable, Sequence
from typing import Self

from .protocol import (
    DEFAULT_PORT,
    MAX_REQUEST_BYTES,
    GrentonCipher,
    LuaParseError,
    LuaValue,
    Pair,
    build_request,
    chunk_pairs,
    client_destroy_call,
    client_register_call,
    encrypted_size,
    fetch_values_call,
    parse_client_report,
    parse_lua,
    parse_reply,
    parse_values,
)

_LOGGER = logging.getLogger(__name__)

DEFAULT_TIMEOUT = 2.0
"""Seconds to wait for one reply before giving up on that attempt."""

# Widest cookie assumed when sizing clientRegister chunks, so a chunk keeps
# fitting whatever cookie it is later registered under.
_COOKIE_PLACEHOLDER = 4_294_967_295
_ID_PLACEHOLDER = "ffffff"

type PushCallback = Callable[[int, list[LuaValue]], None]
"""Called with ``(cookie, values)`` for every ``clientReport`` push."""


class GrentonError(Exception):
    """Base class for client errors."""


class GrentonTimeout(GrentonError):
    """The CLU did not answer.

    The CLU stays silent on errors (e.g. an unknown object), so this alone
    does not mean the CLU is down.
    """


class GrentonProtocolError(GrentonError):
    """The CLU answered with something the client cannot interpret."""


class RequestTooLarge(GrentonError, ValueError):
    """The request would encrypt to more than the size budget."""


class GrentonClient:
    """Talks to one CLU. Use ``async with`` or ``connect()`` / ``close()``."""

    def __init__(
        self,
        host: str,
        cipher: GrentonCipher,
        *,
        port: int = DEFAULT_PORT,
        timeout: float = DEFAULT_TIMEOUT,
        on_push: PushCallback | None = None,
    ) -> None:
        self.host = host
        self.port = port
        self.timeout = timeout
        self.on_push = on_push
        self._cipher = cipher
        self._transport: asyncio.DatagramTransport | None = None
        self._local: tuple[str, int] | None = None
        self._lock = asyncio.Lock()
        # The request awaiting a reply: its id (None for a raw request) and future.
        self._pending: tuple[int | None, asyncio.Future[str]] | None = None
        self._last_id = 0

    # --- Lifecycle ------------------------------------------------------------

    async def connect(self) -> None:
        """Open the UDP socket. The CLU answers to its source address."""
        if self._transport is not None:
            return
        loop = asyncio.get_running_loop()
        transport, _ = await loop.create_datagram_endpoint(
            lambda: _ClientProtocol(self), remote_addr=(self.host, self.port)
        )
        sockname = transport.get_extra_info("sockname")
        self._transport = transport
        self._local = (sockname[0], sockname[1])

    async def close(self) -> None:
        """Close the socket and fail any request still waiting."""
        transport, self._transport = self._transport, None
        if transport is not None:
            transport.close()
        self._fail_pending(GrentonError("client closed"))

    async def __aenter__(self) -> Self:
        await self.connect()
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()

    @property
    def local_address(self) -> tuple[str, int]:
        """``(ip, port)`` the CLU sees this client as; pushes are sent here."""
        if self._local is None:
            raise GrentonError("client is not connected")
        return self._local

    # --- Requests -------------------------------------------------------------

    async def read(self, lua: str) -> LuaValue:
        """Run a call with no side effects; retried once on timeout."""
        return _parse(await self.request(lua, retry=True))

    async def write(self, lua: str) -> LuaValue:
        """Run a call that changes state (``set``/``execute``); never retried."""
        return _parse(await self.request(lua, retry=False))

    async def request(self, lua: str, *, retry: bool) -> str:
        """Send one Lua call and return the raw result text.

        Raises ``GrentonTimeout`` if no matching reply arrives (after one retry
        when ``retry`` is set) and ``RequestTooLarge`` if it would be dropped.
        """
        ip, _ = self.local_address
        size = encrypted_size(build_request(ip, _ID_PLACEHOLDER, lua))
        if size > MAX_REQUEST_BYTES:
            raise RequestTooLarge(
                f"request encrypts to {size} bytes (budget {MAX_REQUEST_BYTES})"
            )
        attempts = 2 if retry else 1
        async with self._lock:
            for attempt in range(1, attempts + 1):
                req_id = self._new_id()
                try:
                    return await self._exchange(
                        int(req_id, 16), build_request(ip, req_id, lua)
                    )
                except GrentonTimeout:
                    _LOGGER.debug(
                        "No reply to %s (attempt %d/%d)", lua[:60], attempt, attempts
                    )
        raise GrentonTimeout(f"no reply from {self.host} to {lua[:60]!r}")

    async def check_alive(self) -> str:
        """``checkAlive()``; returns the CLU's token as text."""
        return await self.request("checkAlive()", retry=True)

    async def fetch_values(self, pairs: Sequence[Pair]) -> list[LuaValue]:
        """Read features in as many ``fetchValues`` calls as the size budget needs.

        Results come back in the order of ``pairs``.
        """
        values: list[LuaValue] = []
        for chunk in self.chunk(pairs, fetch_values_call):
            raw = await self.request(fetch_values_call(chunk), retry=True)
            try:
                chunk_values = parse_values(raw)
            except LuaParseError as err:
                raise GrentonProtocolError(f"bad fetchValues reply: {err}") from err
            if len(chunk_values) != len(chunk):
                raise GrentonProtocolError(
                    f"fetchValues returned {len(chunk_values)} values for "
                    f"{len(chunk)} pairs"
                )
            values.extend(chunk_values)
        return values

    async def client_register(
        self, cookie: int, pairs: Sequence[Pair]
    ) -> list[LuaValue]:
        """Subscribe ``pairs`` under ``cookie``; returns their current values.

        ``pairs`` must fit one request: split with ``chunk_for_register``.
        Registering again with the same cookie renews the subscription.
        """
        ip, port = self.local_address
        raw = await self.request(
            client_register_call(ip, port, cookie, pairs), retry=True
        )
        try:
            report = parse_client_report(raw)
        except LuaParseError as err:
            raise GrentonProtocolError(f"bad clientRegister reply: {err}") from err
        if report is None or report[0] != cookie:
            raise GrentonProtocolError(f"unexpected clientRegister reply {raw[:60]!r}")
        return report[1]

    async def client_destroy(self, cookie: int) -> None:
        """End the subscription registered under ``cookie``."""
        ip, port = self.local_address
        await self.request(client_destroy_call(ip, port, cookie), retry=True)

    def chunk_for_register(self, pairs: Sequence[Pair]) -> list[list[Pair]]:
        """Split ``pairs`` into chunks that each fit one ``clientRegister``."""
        ip, port = self.local_address
        return self.chunk(
            pairs,
            lambda c: client_register_call(ip, port, _COOKIE_PLACEHOLDER, c),
        )

    def chunk(
        self, pairs: Sequence[Pair], call: Callable[[Sequence[Pair]], str]
    ) -> list[list[Pair]]:
        """Split ``pairs`` so each ``call(chunk)`` request fits the size budget."""
        ip, _ = self.local_address
        return chunk_pairs(pairs, lambda c: build_request(ip, _ID_PLACEHOLDER, call(c)))

    async def start_tftp(self) -> None:
        """Send ``req_start_ftp`` (unframed) and wait for ``resp:OK``."""
        async with self._lock:
            reply = None
            for _ in range(2):
                try:
                    reply = await self._exchange(None, "req_start_ftp")
                    break
                except GrentonTimeout:
                    continue
        if reply is None:
            raise GrentonTimeout(f"no reply from {self.host} to req_start_ftp")
        if reply != "resp:OK":
            raise GrentonProtocolError(f"unexpected req_start_ftp reply {reply[:60]!r}")

    # --- Internals ------------------------------------------------------------

    async def _exchange(self, req_id: int | None, text: str) -> str:
        """Send ``text`` and wait for the reply to ``req_id``. Caller holds the lock."""
        transport = self._transport
        if transport is None:
            raise GrentonError("client is not connected")
        future: asyncio.Future[str] = asyncio.get_running_loop().create_future()
        self._pending = (req_id, future)
        try:
            transport.sendto(self._cipher.encrypt(text))
            async with asyncio.timeout(self.timeout):
                return await future
        except TimeoutError as err:
            raise GrentonTimeout from err
        finally:
            self._pending = None

    def _new_id(self) -> str:
        """Six hex chars, never 0 (the push id) and never the previous id."""
        while True:
            value = secrets.randbelow(0xFFFFFF) + 1
            if value != self._last_id:
                self._last_id = value
                return f"{value:06x}"

    def _fail_pending(self, err: Exception) -> None:
        if self._pending is not None and not self._pending[1].done():
            self._pending[1].set_exception(err)

    def _datagram_received(self, data: bytes) -> None:
        try:
            text = self._cipher.decrypt(data)
        except ValueError:
            _LOGGER.debug("Dropped a datagram that does not decrypt with our key")
            return
        reply = parse_reply(text)
        pending = self._pending
        if reply is None:
            # Unframed answer, e.g. "resp:OK" to req_start_ftp.
            if pending is not None and pending[0] is None and not pending[1].done():
                pending[1].set_result(text)
            else:
                _LOGGER.debug("Ignored unframed message %r", text[:60])
            return
        if reply.is_push:
            self._dispatch_push(reply.payload)
            return
        if pending is not None and pending[0] == reply.req_id and not pending[1].done():
            pending[1].set_result(reply.payload)
            return
        _LOGGER.debug("Ignored stale reply %08x", reply.req_id)

    def _dispatch_push(self, payload: str) -> None:
        try:
            report = parse_client_report(payload)
        except LuaParseError as err:
            _LOGGER.warning("Malformed push from CLU: %s", err)
            return
        if report is None:
            _LOGGER.debug("Ignored push %r", payload[:60])
            return
        if self.on_push is None:
            return
        try:
            self.on_push(*report)
        except Exception:
            _LOGGER.exception("Error in Grenton push callback")


def _parse(raw: str) -> LuaValue:
    try:
        return parse_lua(raw)
    except LuaParseError as err:
        raise GrentonProtocolError(f"cannot parse CLU reply: {err}") from err


class _ClientProtocol(asyncio.DatagramProtocol):
    def __init__(self, client: GrentonClient) -> None:
        self._client = client

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        self._client._datagram_received(data)

    def error_received(self, exc: Exception) -> None:
        # e.g. ICMP port unreachable. The pending request times out on its own.
        _LOGGER.debug("UDP error from %s: %s", self._client.host, exc)

    def connection_lost(self, exc: Exception | None) -> None:
        self._client._fail_pending(GrentonError("socket closed"))

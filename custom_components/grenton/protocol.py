"""Grenton CLU wire protocol: framing, encryption and Lua value text.

Pure functions and small value types; no I/O and no Home Assistant imports.
See ``docs/protocol.md`` for the facts these encode.
"""

from __future__ import annotations

import base64
import binascii
import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass

from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

DEFAULT_PORT = 1234

# Largest encrypted request the client sends. The CLU silently drops requests
# somewhere between 1,248 and 1,488 encrypted bytes; this keeps a margin.
MAX_REQUEST_BYTES = 1200

# Request id the CLU uses for unsolicited messages (pushes).
PUSH_ID = 0

AES_BLOCK = 16

type LuaValue = bool | int | float | str | list[LuaValue] | None
type Pair = tuple[str, int]
"""An ``(object id, feature index)`` pair, as ``fetchValues`` takes them."""

_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


class LuaParseError(ValueError):
    """Text that is not a Lua value this parser understands."""


# --- Encryption ---------------------------------------------------------------


class GrentonCipher:
    """AES-128-CBC with the project key and IV, PKCS7 padded.

    Every message is encrypted from a fresh cipher with the same IV, so equal
    plaintexts give equal ciphertexts.
    """

    def __init__(self, key: bytes, iv: bytes) -> None:
        if len(key) != AES_BLOCK or len(iv) != AES_BLOCK:
            raise ValueError("Grenton key and IV must be 16 bytes each")
        self._key = key
        self._iv = iv

    @classmethod
    def from_base64(cls, key_b64: str, iv_b64: str) -> GrentonCipher:
        """Build from the base64 strings Object Manager shows for the project."""
        try:
            key = base64.b64decode(key_b64, validate=True)
            iv = base64.b64decode(iv_b64, validate=True)
        except binascii.Error as err:
            raise ValueError("Grenton key and IV must be base64") from err
        return cls(key, iv)

    def _cipher(self) -> Cipher:
        return Cipher(algorithms.AES(self._key), modes.CBC(self._iv))

    def encrypt(self, text: str) -> bytes:
        padder = padding.PKCS7(AES_BLOCK * 8).padder()
        data = padder.update(text.encode("utf-8")) + padder.finalize()
        encryptor = self._cipher().encryptor()
        return encryptor.update(data) + encryptor.finalize()

    def decrypt(self, data: bytes) -> str:
        """Decrypt one datagram. Raises ``ValueError`` if it is not ours."""
        if not data or len(data) % AES_BLOCK:
            raise ValueError("ciphertext is not a whole number of AES blocks")
        decryptor = self._cipher().decryptor()
        raw = decryptor.update(data) + decryptor.finalize()
        unpadder = padding.PKCS7(AES_BLOCK * 8).unpadder()
        plain = unpadder.update(raw) + unpadder.finalize()
        return plain.decode("utf-8", errors="replace")


def encrypted_size(text: str) -> int:
    """Size in bytes of ``text`` once encrypted (PKCS7 always adds a block)."""
    n = len(text.encode("utf-8"))
    return (n // AES_BLOCK + 1) * AES_BLOCK


# --- Framing ------------------------------------------------------------------


def build_request(own_ip: str, req_id: str, lua: str) -> str:
    """``req:<own ip>:<id>:<lua>``; ``req_id`` is six hex characters."""
    return f"req:{own_ip}:{req_id}:{lua}"


@dataclass(frozen=True, slots=True)
class Reply:
    """A ``resp:<clu ip>:<id>:<payload>`` message."""

    clu_ip: str
    req_id: int
    payload: str

    @property
    def is_push(self) -> bool:
        return self.req_id == PUSH_ID


def parse_reply(text: str) -> Reply | None:
    """Parse a reply, or return ``None`` for anything else (e.g. ``resp:OK``)."""
    parts = text.split(":", 3)
    if len(parts) != 4 or parts[0] != "resp":
        return None
    try:
        req_id = int(parts[2], 16)
    except ValueError:
        return None
    return Reply(clu_ip=parts[1], req_id=req_id, payload=parts[3])


def parse_values(payload: str) -> list[LuaValue]:
    """Parse a ``values:{…}`` payload (the answer to ``fetchValues``)."""
    prefix, sep, rest = payload.partition(":")
    if prefix != "values" or not sep:
        raise LuaParseError(f"not a values payload: {payload[:40]!r}")
    return _as_list(parse_lua(rest))


def parse_client_report(payload: str) -> tuple[int, list[LuaValue]] | None:
    """Parse ``clientReport:<cookie>:{…}``, or return ``None`` if it is not one.

    Raises ``LuaParseError`` if it is a client report with a malformed body.
    """
    parts = payload.split(":", 2)
    if len(parts) != 3 or parts[0] != "clientReport":
        return None
    try:
        cookie = int(parts[1])
    except ValueError as err:
        raise LuaParseError(f"bad clientReport cookie {parts[1]!r}") from err
    return cookie, _as_list(parse_lua(parts[2]))


def _as_list(value: LuaValue) -> list[LuaValue]:
    if not isinstance(value, list):
        raise LuaParseError("expected a table")
    return value


# --- Lua call text ------------------------------------------------------------


def check_identifier(name: str) -> str:
    """Return ``name`` if it is a plain Lua identifier, else raise ``ValueError``.

    Object ids are pasted into Lua source, so anything else is refused.
    """
    if not _IDENT.fullmatch(name):
        raise ValueError(f"not a Lua identifier: {name!r}")
    return name


def render_pairs(pairs: Iterable[Pair]) -> str:
    """``{{OBJ,idx},…}``, the pair list ``fetchValues`` and ``clientRegister`` take."""
    return "{" + ",".join(f"{{{check_identifier(o)},{int(i)}}}" for o, i in pairs) + "}"


def fetch_values_call(pairs: Iterable[Pair]) -> str:
    return f"SYSTEM:fetchValues({render_pairs(pairs)})"


def client_register_call(ip: str, port: int, cookie: int, pairs: Iterable[Pair]) -> str:
    return f'SYSTEM:clientRegister("{ip}",{port},{cookie},{render_pairs(pairs)})'


def client_destroy_call(ip: str, port: int, cookie: int) -> str:
    return f'SYSTEM:clientDestroy("{ip}",{port},{cookie})'


def chunk_pairs(
    pairs: Sequence[Pair],
    render: Callable[[Sequence[Pair]], str],
    budget: int = MAX_REQUEST_BYTES,
) -> list[list[Pair]]:
    """Split ``pairs`` greedily so each ``render(chunk)`` encrypts to ≤ ``budget``.

    ``render`` must return the whole request text (framing included). Order is
    kept. Raises ``ValueError`` if a single pair does not fit.
    """
    chunks: list[list[Pair]] = []
    current: list[Pair] = []
    for pair in pairs:
        candidate = [*current, pair]
        if encrypted_size(render(candidate)) <= budget:
            current = candidate
            continue
        if not current:
            raise ValueError(f"{pair!r} alone exceeds the {budget}-byte budget")
        chunks.append(current)
        current = [pair]
        if encrypted_size(render(current)) > budget:
            raise ValueError(f"{pair!r} alone exceeds the {budget}-byte budget")
    if current:
        chunks.append(current)
    return chunks


# --- Lua values ---------------------------------------------------------------

_NUMBER = re.compile(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")
_ESCAPES = {
    "n": "\n",
    "r": "\r",
    "t": "\t",
    "a": "\a",
    "b": "\b",
    "f": "\f",
    "v": "\v",
    "\\": "\\",
    '"': '"',
    "'": "'",
    "\n": "\n",
}


def to_lua(value: LuaValue) -> str:
    """Render a Python value as Lua source text (the inverse of ``parse_lua``)."""
    if value is None:
        return "nil"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            raise ValueError(f"no Lua literal for {value!r}")
        return repr(value)
    if isinstance(value, str):
        escaped = (
            value.replace("\\", "\\\\")
            .replace('"', '\\"')
            .replace("\n", "\\n")
            .replace("\r", "\\r")
        )
        return f'"{escaped}"'
    if isinstance(value, list):
        return "{" + ",".join(to_lua(v) for v in value) + "}"
    raise TypeError(f"cannot render {type(value).__name__} as Lua")


def parse_lua(text: str) -> LuaValue:
    """Parse one Lua value as the CLU prints it.

    ``nil`` → ``None``; ``true``/``false``; integers and decimals; quoted
    strings with Lua escapes; ``{…}`` tables as lists. Any other bare token
    (``checkAlive()`` answers e.g. ``0a1b2c3d``) is returned as a string.
    """
    parser = _Parser(text)
    value = parser.value()
    parser.skip_space()
    if parser.pos != len(text):
        raise LuaParseError(
            f"trailing text at {parser.pos}: {text[parser.pos :][:20]!r}"
        )
    return value


class _Parser:
    def __init__(self, text: str) -> None:
        self.text = text
        self.pos = 0

    def skip_space(self) -> None:
        while self.pos < len(self.text) and self.text[self.pos].isspace():
            self.pos += 1

    def value(self) -> LuaValue:
        self.skip_space()
        if self.pos >= len(self.text):
            raise LuaParseError("expected a value, found end of text")
        char = self.text[self.pos]
        if char == "{":
            return self.table()
        if char in "\"'":
            return self.string(char)
        return self.bare()

    def table(self) -> list[LuaValue]:
        self.pos += 1  # "{"
        items: list[LuaValue] = []
        self.skip_space()
        if self._peek() == "}":
            self.pos += 1
            return items
        while True:
            items.append(self.value())
            self.skip_space()
            char = self._peek()
            self.pos += 1
            if char == "}":
                return items
            if char not in ",;":
                raise LuaParseError(f"expected ',' or '}}' at {self.pos - 1}")
            self.skip_space()
            if self._peek() == "}":  # trailing separator
                self.pos += 1
                return items

    def string(self, quote: str) -> str:
        self.pos += 1
        out: list[str] = []
        text = self.text
        while True:
            if self.pos >= len(text):
                raise LuaParseError("unterminated string")
            char = text[self.pos]
            self.pos += 1
            if char == quote:
                return "".join(out)
            if char != "\\":
                out.append(char)
                continue
            if self.pos >= len(text):
                raise LuaParseError("unterminated escape")
            esc = text[self.pos]
            if esc.isdigit():
                digits = re.match(r"\d{1,3}", text[self.pos :])
                assert digits is not None
                out.append(chr(int(digits.group())))
                self.pos += len(digits.group())
            else:
                out.append(_ESCAPES.get(esc, esc))
                self.pos += 1

    def bare(self) -> LuaValue:
        start = self.pos
        text = self.text
        while (
            self.pos < len(text)
            and text[self.pos] not in ",;{}\"'"
            and not text[self.pos].isspace()
        ):
            self.pos += 1
        token = text[start : self.pos]
        if not token:
            raise LuaParseError(f"expected a value at {start}")
        if token == "nil":
            return None
        if token == "true":
            return True
        if token == "false":
            return False
        if _NUMBER.fullmatch(token):
            if any(c in token for c in ".eE"):
                return float(token)
            return int(token)
        return token

    def _peek(self) -> str:
        return self.text[self.pos] if self.pos < len(self.text) else ""

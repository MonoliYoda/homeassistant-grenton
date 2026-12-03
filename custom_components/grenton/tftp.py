"""Async TFTP read (RFC 1350, read requests only) for files on a Grenton CLU.

The CLU's TFTP server only listens after ``req_start_ftp`` on the CLU port
(``GrentonClient.start_tftp``). ``read_clu_file`` does both steps; ``tftp_read``
is the bare TFTP exchange. Requests go to port 69 from an ephemeral local port;
the server answers from its own ephemeral port, which the transfer then sticks
to. The file comes back as the raw bytes received (netascii line endings, i.e.
CRLF, are left in place). No Home Assistant imports.
"""

from __future__ import annotations

import asyncio
import logging
import socket
import struct
from typing import TYPE_CHECKING

from .client import GrentonError

if TYPE_CHECKING:
    from .client import GrentonClient

_LOGGER = logging.getLogger(__name__)

TFTP_PORT = 69
BLOCK_SIZE = 512
DEFAULT_TIMEOUT = 2.0
"""Seconds to wait for each packet before resending the last one."""
DEFAULT_RETRIES = 3
"""Resends of one packet before the transfer gives up."""
MAX_FILE_SIZE = 4 * 1024 * 1024

OP_RRQ = 1
OP_DATA = 3
OP_ACK = 4
OP_ERROR = 5


class TftpError(GrentonError):
    """The transfer failed: an error packet, a malformed packet or an oversize file."""


class TftpTimeout(TftpError):
    """The server stopped answering."""


async def read_clu_file(
    client: GrentonClient,
    filename: str,
    *,
    port: int = TFTP_PORT,
    packet_timeout: float = DEFAULT_TIMEOUT,
    retries: int = DEFAULT_RETRIES,
) -> bytes:
    """Start the CLU's TFTP server through ``client`` and read ``filename``.

    ``filename`` is the CLU's own path, e.g. ``a:\\om.lua``.
    """
    await client.start_tftp()
    return await tftp_read(
        client.host, filename, port=port, packet_timeout=packet_timeout, retries=retries
    )


async def tftp_read(
    host: str,
    filename: str,
    *,
    port: int = TFTP_PORT,
    packet_timeout: float = DEFAULT_TIMEOUT,
    retries: int = DEFAULT_RETRIES,
    mode: str = "netascii",
) -> bytes:
    """Read one file from the TFTP server at ``host``.

    Raises ``TftpError`` for an error packet, a malformed packet or a file
    over ``MAX_FILE_SIZE``, and ``TftpTimeout`` when a packet goes unanswered
    after ``retries`` resends.
    """
    loop = asyncio.get_running_loop()
    try:
        infos = await loop.getaddrinfo(
            host, port, family=socket.AF_INET, type=socket.SOCK_DGRAM
        )
        ip = infos[0][4][0]
        transport, protocol = await loop.create_datagram_endpoint(
            _TftpProtocol, local_addr=("0.0.0.0", 0)
        )
    except (OSError, IndexError) as err:
        raise TftpError(f"cannot open a TFTP transfer to {host!r}: {err}") from err
    try:
        return await _transfer(
            transport, protocol, ip, port, filename, mode, packet_timeout, retries
        )
    finally:
        transport.close()


async def _transfer(
    transport: asyncio.DatagramTransport,
    protocol: _TftpProtocol,
    host: str,
    port: int,
    filename: str,
    mode: str,
    packet_timeout: float,
    retries: int,
) -> bytes:
    request = (
        struct.pack("!H", OP_RRQ)
        + filename.encode("ascii")
        + b"\0"
        + mode.encode("ascii")
        + b"\0"
    )
    last_packet, last_addr = request, (host, port)
    server: tuple[str, int] | None = None  # the transfer's peer, once known
    expected = 1
    data = bytearray()

    transport.sendto(last_packet, last_addr)
    resends = 0
    while True:
        try:
            async with asyncio.timeout(packet_timeout):
                packet, addr = await protocol.queue.get()
        except TimeoutError:
            if resends >= retries:
                raise TftpTimeout(
                    f"no TFTP reply from {host} for {filename!r} "
                    f"after {len(data)} bytes"
                ) from None
            resends += 1
            transport.sendto(last_packet, last_addr)
            continue

        if addr[0] != host or (server is not None and addr != server):
            _LOGGER.debug("Ignored TFTP packet from %s", addr)
            continue
        if len(packet) < 4:
            raise TftpError(f"short TFTP packet ({len(packet)} bytes)")
        opcode, number = struct.unpack("!HH", packet[:4])

        if opcode == OP_ERROR:
            message = packet[4:].split(b"\0", 1)[0].decode("ascii", "replace")
            raise TftpError(f"TFTP error {number} for {filename!r}: {message}")
        if opcode != OP_DATA:
            raise TftpError(f"unexpected TFTP opcode {opcode}")

        server = addr
        if number != expected & 0xFFFF:
            # A duplicate of the previous block: our ACK was lost, resend it.
            if number == (expected - 1) & 0xFFFF:
                transport.sendto(struct.pack("!HH", OP_ACK, number), server)
            continue

        block = packet[4:]
        data += block
        if len(data) > MAX_FILE_SIZE:
            raise TftpError(f"{filename!r} is larger than {MAX_FILE_SIZE} bytes")
        last_packet, last_addr = struct.pack("!HH", OP_ACK, number), server
        transport.sendto(last_packet, last_addr)
        resends = 0
        if len(block) < BLOCK_SIZE:
            return bytes(data)
        expected += 1


class _TftpProtocol(asyncio.DatagramProtocol):
    def __init__(self) -> None:
        self.queue: asyncio.Queue[tuple[bytes, tuple[str, int]]] = asyncio.Queue()

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        self.queue.put_nowait((data, (addr[0], addr[1])))

    def error_received(self, exc: Exception) -> None:
        # e.g. ICMP port unreachable; the transfer times out on its own.
        _LOGGER.debug("TFTP socket error: %s", exc)

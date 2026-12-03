"""An asyncio TFTP server stand-in (read requests only), for tests.

Like the CLU's server it takes the request on one port and answers from a
fresh ephemeral port per transfer. Files missing from ``files`` get a TFTP
error packet; ``silent`` makes the server ignore requests altogether, and
``drop_acks`` ignores that many ACKs (by block number) to exercise resends.

    async with FakeTftp({"a:\\\\om.lua": b"..."}) as tftp:
        data = await tftp_read(tftp.host, "a:\\\\om.lua", port=tftp.port)
"""

from __future__ import annotations

import asyncio
import struct
from typing import Self

OP_RRQ = 1
OP_DATA = 3
OP_ACK = 4
OP_ERROR = 5
BLOCK_SIZE = 512


class FakeTftp:
    """A fake TFTP server on ``127.0.0.1``."""

    def __init__(self, files: dict[str, bytes] | None = None) -> None:
        self.files: dict[str, bytes] = files or {}
        self.host = "127.0.0.1"
        self.port = 0
        self.silent = False
        """Ignore every read request, as a CLU whose TFTP server is not started."""
        self.stall_after: int | None = None
        """Stop sending after this many blocks, as if the server went away."""
        self.drop_acks: set[int] = set()
        """ACK block numbers to ignore once each, so the block is resent."""
        self.requests: list[tuple[str, str]] = []
        """``(filename, mode)`` of every read request received."""
        self.repeat_blocks: set[int] = set()
        """Block numbers to send twice, as if a DATA packet were duplicated."""
        self.blocks_sent = 0
        self._tasks: set[asyncio.Task[None]] = set()
        self._transport: asyncio.DatagramTransport | None = None
        self._transfers: set[asyncio.DatagramTransport] = set()

    async def __aenter__(self) -> Self:
        loop = asyncio.get_running_loop()
        transport, _ = await loop.create_datagram_endpoint(
            lambda: _Listener(self), local_addr=(self.host, 0)
        )
        self._transport = transport
        self.port = transport.get_extra_info("sockname")[1]
        return self

    async def __aexit__(self, *exc: object) -> None:
        for task in list(self._tasks):
            task.cancel()
        for transfer in list(self._transfers):
            transfer.close()
        if self._transport is not None:
            self._transport.close()

    def _request(self, packet: bytes, client: tuple[str, int]) -> None:
        opcode = struct.unpack("!H", packet[:2])[0]
        if opcode != OP_RRQ:
            return
        filename, mode, *_ = packet[2:].split(b"\0")
        self.requests.append((filename.decode(), mode.decode()))
        if self.silent:
            return
        task = asyncio.get_running_loop().create_task(
            self._start(filename.decode(), client)
        )
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _start(self, filename: str, client: tuple[str, int]) -> None:
        loop = asyncio.get_running_loop()
        transfer = _Transfer(self, self.files.get(filename), client)
        transport, _ = await loop.create_datagram_endpoint(
            lambda: transfer, local_addr=(self.host, 0)
        )
        self._transfers.add(transport)
        transfer.begin(transport)


class _Listener(asyncio.DatagramProtocol):
    def __init__(self, server: FakeTftp) -> None:
        self._server = server

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        self._server._request(data, addr)


class _Transfer(asyncio.DatagramProtocol):
    def __init__(
        self, server: FakeTftp, data: bytes | None, client: tuple[str, int]
    ) -> None:
        self._server = server
        self._data = data
        self._client = client
        self._transport: asyncio.DatagramTransport | None = None
        self._block = 0

    def begin(self, transport: asyncio.DatagramTransport) -> None:
        self._transport = transport
        if self._data is None:
            transport.sendto(
                struct.pack("!HH", OP_ERROR, 1) + b"File not found\0", self._client
            )
            transport.close()
            return
        self._send(1)

    def _send(self, block: int) -> None:
        assert self._transport is not None and self._data is not None
        stall = self._server.stall_after
        if stall is not None and self._server.blocks_sent >= stall:
            return
        self._block = block
        chunk = self._data[(block - 1) * BLOCK_SIZE : block * BLOCK_SIZE]
        self._server.blocks_sent += 1
        packet = struct.pack("!HH", OP_DATA, block & 0xFFFF) + chunk
        self._transport.sendto(packet, self._client)
        if block in self._server.repeat_blocks:
            self._server.repeat_blocks.discard(block)
            self._transport.sendto(packet, self._client)

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        assert self._transport is not None and self._data is not None
        opcode, number = struct.unpack("!HH", data[:4])
        if opcode != OP_ACK or number != self._block & 0xFFFF:
            return
        if number in self._server.drop_acks:
            self._server.drop_acks.discard(number)
            return
        last_size = len(self._data) - (self._block - 1) * BLOCK_SIZE
        if last_size < BLOCK_SIZE:
            self._transport.close()
            return
        self._send(self._block + 1)

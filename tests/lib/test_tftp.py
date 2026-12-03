"""TFTP reads against a fake TFTP server over real UDP on 127.0.0.1."""

from __future__ import annotations

import pytest

from custom_components.grenton.client import GrentonClient, GrentonError
from custom_components.grenton.tftp import (
    TftpError,
    TftpTimeout,
    read_clu_file,
    tftp_read,
)
from tests.lib.fake_clu import CIPHER, FakeClu
from tests.lib.fake_tftp import FakeTftp

pytestmark = pytest.mark.usefixtures("socket_enabled")

TIMEOUT = 0.2
OM = "a:\\om.lua"


def _payload(size: int) -> bytes:
    return bytes(i % 251 for i in range(size))


async def _read(tftp: FakeTftp, name: str = OM, retries: int = 3) -> bytes:
    return await tftp_read(
        tftp.host, name, port=tftp.port, packet_timeout=TIMEOUT, retries=retries
    )


@pytest.mark.parametrize("size", [0, 1, 511, 1300, 5 * 512 + 17])
async def test_reads_whole_file(size: int) -> None:
    data = _payload(size)
    async with FakeTftp({OM: data}) as tftp:
        assert await _read(tftp) == data
        assert tftp.requests == [(OM, "netascii")]


async def test_last_block_exactly_512_bytes() -> None:
    data = _payload(3 * 512)
    async with FakeTftp({OM: data}) as tftp:
        assert await _read(tftp) == data
        # Three full blocks, then the empty block that ends the transfer.
        assert tftp.blocks_sent == 4


async def test_error_packet() -> None:
    async with FakeTftp({}) as tftp:
        with pytest.raises(TftpError, match="File not found"):
            await _read(tftp)


async def test_timeout_when_server_silent() -> None:
    async with FakeTftp({OM: b"x"}) as tftp:
        tftp.silent = True
        with pytest.raises(TftpTimeout):
            await _read(tftp, retries=1)
        # The request was resent once before giving up.
        assert len(tftp.requests) == 2


async def test_timeout_mid_transfer() -> None:
    async with FakeTftp({OM: _payload(4 * 512)}) as tftp:
        tftp.stall_after = 2
        with pytest.raises(TftpTimeout, match="after 1024 bytes"):
            await _read(tftp, retries=1)


async def test_lost_ack_is_resent() -> None:
    data = _payload(3 * 512 + 9)
    async with FakeTftp({OM: data}) as tftp:
        tftp.drop_acks = {2}
        assert await _read(tftp) == data


async def test_duplicate_block_is_ignored() -> None:
    data = _payload(2 * 512 + 3)
    async with FakeTftp({OM: data}) as tftp:
        tftp.repeat_blocks = {1}
        assert await _read(tftp) == data


async def test_errors_are_grenton_errors() -> None:
    assert issubclass(TftpTimeout, TftpError)
    assert issubclass(TftpError, GrentonError)


async def test_read_clu_file_starts_tftp_first() -> None:
    data = _payload(700)
    async with (
        FakeClu() as clu,
        FakeTftp({OM: data}) as tftp,
        GrentonClient(clu.host, CIPHER, port=clu.port, timeout=TIMEOUT) as client,
    ):
        got = await read_clu_file(client, OM, port=tftp.port, packet_timeout=TIMEOUT)
        assert got == data
        assert [r.text for r in clu.requests] == ["req_start_ftp"]

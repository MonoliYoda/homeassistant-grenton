"""GrentonClient against the fake CLU over real UDP on 127.0.0.1."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import pytest

from custom_components.grenton.client import (
    GrentonClient,
    GrentonTimeout,
    RequestTooLarge,
)
from custom_components.grenton.protocol import (
    MAX_REQUEST_BYTES,
    LuaValue,
    Pair,
)
from tests.lib.fake_clu import CIPHER, FakeClu, Request

pytestmark = pytest.mark.usefixtures("socket_enabled")

TIMEOUT = 0.2


@asynccontextmanager
async def running(
    objects: dict[str, dict[int, LuaValue]] | None = None, **kwargs: Any
) -> AsyncIterator[tuple[FakeClu, GrentonClient]]:
    async with (
        FakeClu(objects) as clu,
        GrentonClient(
            clu.host, CIPHER, port=clu.port, timeout=TIMEOUT, **kwargs
        ) as client,
    ):
        yield clu, client


def _lua(clu: FakeClu) -> list[str | None]:
    return [r.lua for r in clu.requests]


async def test_basic_calls() -> None:
    async with running({"DOU0001": {0: 0}, "PAN0001": {0: 21.5}}) as (clu, client):
        assert await client.check_alive() == clu.alive_token
        assert await client.read("PAN0001:get(0)") == 21.5
        assert await client.write("DOU0001:set(0, 1)") is None
        assert clu.objects["DOU0001"][0] == 1
        assert clu.calls[-1].method == "set"
        assert clu.requests[0].text.startswith(f"req:{client.local_address[0]}:")


async def test_reply_matched_past_push_and_stale_reply() -> None:
    pushes: list[tuple[int, list[LuaValue]]] = []

    def noise(request: Request) -> list[str]:
        assert request.req_id is not None
        stale = f"{(int(request.req_id, 16) + 1) & 0xFFFFFF:08x}"
        return [
            f"resp:{clu.host}:00000000:clientReport:77:{{1,2}}",
            f"resp:{clu.host}:{stale}:values:{{999}}",
        ]

    async with running(
        {"DOU0001": {0: 1}}, on_push=lambda c, v: pushes.append((c, v))
    ) as (clu, client):
        clu.before_reply = noise
        assert await client.fetch_values([("DOU0001", 0)]) == [1]
        assert pushes == [(77, [1, 2])]


async def test_late_reply_is_not_taken_for_the_next_request() -> None:
    async with running({"PAN0001": {0: 1}, "PAN0002": {0: 2}}) as (clu, client):
        clu.reply_delay = TIMEOUT * 1.5
        with pytest.raises(GrentonTimeout):
            await client.read("PAN0001:get(0)")
        clu.reply_delay = TIMEOUT * 0.5
        # Both late replies to PAN0001 land while this request waits.
        assert await client.read("PAN0002:get(0)") == 2


async def test_timeout_on_silence() -> None:
    async with running({"DOU0001": {0: 0}}) as (_, client):
        loop = asyncio.get_running_loop()
        start = loop.time()
        with pytest.raises(GrentonTimeout):
            await client.read("NOPE0001:get(0)")
        assert loop.time() - start >= 2 * TIMEOUT * 0.9
        # Silence is not "down": the client keeps working.
        assert await client.read("DOU0001:get(0)") == 0


async def test_one_request_in_flight() -> None:
    objects: dict[str, dict[int, LuaValue]] = {
        f"PAN{n:04d}": {0: n} for n in range(1, 6)
    }
    async with running(objects) as (clu, client):
        clu.reply_delay = 0.03
        results = await asyncio.gather(
            *(client.read(f"PAN{n:04d}:get(0)") for n in range(1, 6))
        )
        assert results == [1, 2, 3, 4, 5]
        assert len(clu.requests) == 5
        assert clu.max_in_flight == 1


async def test_read_retries_once() -> None:
    async with running({"PAN0001": {0: 7}}) as (clu, client):
        clu.drop_next = 1
        assert await client.read("PAN0001:get(0)") == 7
        assert _lua(clu) == ["PAN0001:get(0)"] * 2

        clu.requests.clear()
        clu.drop_next = 2
        with pytest.raises(GrentonTimeout):
            await client.read("PAN0001:get(0)")
        assert len(clu.requests) == 2


async def test_write_never_retries() -> None:
    async with running({"DOU0001": {0: 0}}) as (clu, client):
        clu.drop_next = 1
        with pytest.raises(GrentonTimeout):
            await client.write("DOU0001:set(0, 1)")
        assert len(clu.requests) == 1
        assert clu.calls == []


async def test_fetch_values_chunks_300_pairs() -> None:
    objects: dict[str, dict[int, LuaValue]] = {
        f"DOU{n:04d}": {0: n, 3: -n} for n in range(150)
    }
    pairs: list[Pair] = [(o, i) for o in objects for i in (0, 3)]
    assert len(pairs) == 300

    async with running(objects) as (clu, client):
        values = await client.fetch_values(pairs)

        assert values == [objects[o][i] for o, i in pairs]
        assert len(clu.requests) >= 3
        assert all(r.answered for r in clu.requests)
        assert all(r.size <= MAX_REQUEST_BYTES for r in clu.requests)


async def test_unknown_object_or_feature_reads_nil_in_fetch_values() -> None:
    async with running({"DOU0001": {0: 1}}) as (_, client):
        values = await client.fetch_values(
            [("DOU0001", 0), ("NOPE0001", 0), ("DOU0001", 99)]
        )
        assert values == [1, None, None]


async def test_push_callback_receives_cookie_and_values() -> None:
    got: asyncio.Queue[tuple[int, list[LuaValue]]] = asyncio.Queue()
    async with running(
        {"DOU0001": {0: 0}, "PAN0001": {0: 20.5}},
        on_push=lambda c, v: got.put_nowait((c, v)),
    ) as (clu, client):
        current = await client.client_register(4242, [("DOU0001", 0), ("PAN0001", 0)])
        assert current == [0, 20.5]
        assert got.empty()  # the register reply is an answer, not a push
        assert clu.subscriptions[4242].address == client.local_address

        clu.set_value("DOU0001", 0, 1)
        assert await asyncio.wait_for(got.get(), 1) == (4242, [1, 20.5])

        await client.client_destroy(4242)
        assert 4242 not in clu.subscriptions


async def test_push_callback_errors_do_not_break_the_client() -> None:
    def boom(cookie: int, values: list[LuaValue]) -> None:
        raise RuntimeError("callback failed")

    async with running({"DOU0001": {0: 0}}, on_push=boom) as (clu, client):
        await client.client_register(1, [("DOU0001", 0)])
        clu.set_value("DOU0001", 0, 1)
        assert await client.read("DOU0001:get(0)") == 1


async def test_chunk_for_register_fits_budget() -> None:
    pairs: list[Pair] = [(f"DIN{n:04d}", n % 8) for n in range(300)]
    async with running({o: {} for o, _ in pairs}) as (clu, client):
        chunks = client.chunk_for_register(pairs)
        assert len(chunks) >= 3
        assert [p for c in chunks for p in c] == pairs
        for cookie, chunk in enumerate(chunks, start=1):
            await client.client_register(cookie, chunk)
        assert all(r.size <= MAX_REQUEST_BYTES for r in clu.requests)
        assert len(clu.subscriptions) == len(chunks)


async def test_oversized_request_is_refused_before_sending() -> None:
    async with running() as (clu, client):
        with pytest.raises(RequestTooLarge):
            await client.write("x" * MAX_REQUEST_BYTES)
        assert clu.requests == []


async def test_start_tftp() -> None:
    async with running() as (clu, client):
        await client.start_tftp()
        assert clu.requests[-1].text == "req_start_ftp"

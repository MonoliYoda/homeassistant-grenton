"""Push subscriptions: values arrive by push, renewals keep them alive."""

from __future__ import annotations

import asyncio
import re
from collections import Counter
from collections.abc import Sequence
from datetime import timedelta

import pytest
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.grenton.client import GrentonClient
from custom_components.grenton.protocol import MAX_REQUEST_BYTES, Pair
from tests.ha.conftest import wait_for
from tests.lib.fake_clu import FakeClu
from tests.lib.fake_tftp import FakeTftp

RELAY = "switch.relay_hall"  # DOU0001
SENSOR = "sensor.temp_air_hall_temperature"  # PAN0001
RED = "light.x100000003_ledrgb_01_r"  # LED0001 feature 3

_REGISTER = re.compile(r'SYSTEM:clientRegister\("[^"]*",\d+,(\d+),')
_DESTROY = re.compile(r'SYSTEM:clientDestroy\("[^"]*",\d+,(\d+)\)')


def _cookies(fake_clu: FakeClu, pattern: re.Pattern[str]) -> list[int]:
    return [
        int(match.group(1))
        for r in fake_clu.requests
        if r.lua and (match := pattern.match(r.lua))
    ]


def _small_chunks(self: GrentonClient, pairs: Sequence[Pair]) -> list[list[Pair]]:
    return [list(pairs[i : i + 4]) for i in range(0, len(pairs), 4)]


@pytest.fixture
def small_chunks(monkeypatch: pytest.MonkeyPatch) -> None:
    """Four pairs per subscription, so the fixture house needs several."""
    monkeypatch.setattr(GrentonClient, "chunk_for_register", _small_chunks)


async def test_push_reaches_entity_state(
    hass: HomeAssistant, fake_clu: FakeClu, loaded_entry: MockConfigEntry
) -> None:
    assert hass.states.get(RELAY).state == STATE_ON
    fake_clu.requests.clear()

    fake_clu.set_value("DOU0001", 0, 0)
    await wait_for(hass, lambda: hass.states.get(RELAY).state == STATE_OFF)

    assert fake_clu.requests == []  # pushed, not read


async def test_subscriptions_cover_declared_pairs_under_budget(
    hass: HomeAssistant, fake_clu: FakeClu, loaded_entry: MockConfigEntry
) -> None:
    coordinator = loaded_entry.runtime_data.coordinator
    registers = [r for r in fake_clu.requests if r.lua and _REGISTER.match(r.lua)]
    assert registers
    assert all(r.size <= MAX_REQUEST_BYTES for r in registers)
    subscribed = [p for sub in fake_clu.subscriptions.values() for p in sub.pairs]
    assert subscribed == coordinator.pairs
    assert {s.cookie for s in coordinator.subscriptions} == set(fake_clu.subscriptions)


async def test_several_chunks_one_cookie_each(
    hass: HomeAssistant,
    small_chunks: None,
    fake_clu: FakeClu,
    loaded_entry: MockConfigEntry,
) -> None:
    coordinator = loaded_entry.runtime_data.coordinator
    assert len(fake_clu.subscriptions) > 2
    assert {s.cookie for s in coordinator.subscriptions} == set(fake_clu.subscriptions)
    for sub in coordinator.subscriptions:
        assert fake_clu.subscriptions[sub.cookie].pairs == list(sub.pairs)

    fake_clu.set_value("PAN0001", 0, 23.5)
    await wait_for(hass, lambda: hass.states.get(SENSOR).state == "23.5")


async def test_renewed_before_lapse(
    hass: HomeAssistant,
    fake_clu: FakeClu,
    fake_tftp: FakeTftp,
    config_entry: MockConfigEntry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A 0.5 s lapse and a 0.2 s renewal stand in for the CLU's 60 s and our 40 s."""
    monkeypatch.setattr(
        "custom_components.grenton.coordinator.RENEW_INTERVAL",
        timedelta(seconds=0.2),
    )
    fake_clu.lapse = 0.5
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    cookies = set(fake_clu.subscriptions)
    assert cookies

    await asyncio.sleep(1.5)  # three lapses
    await hass.async_block_till_done(wait_background_tasks=True)

    assert set(fake_clu._live_subscriptions()) == cookies  # alive, same cookies
    renewals = Counter(_cookies(fake_clu, _REGISTER))
    assert set(renewals) == cookies
    assert all(count >= 4 for count in renewals.values())
    assert _cookies(fake_clu, _DESTROY) == []
    fake_clu.set_value("DOU0001", 0, 0)
    await wait_for(hass, lambda: hass.states.get(RELAY).state == STATE_OFF)

    assert await hass.config_entries.async_unload(config_entry.entry_id)


async def test_clu_restart_recovered_by_next_renewal(
    hass: HomeAssistant, fake_clu: FakeClu, loaded_entry: MockConfigEntry
) -> None:
    coordinator = loaded_entry.runtime_data.coordinator
    cookies = set(fake_clu.subscriptions)
    fake_clu.restart()

    fake_clu.set_value("DOU0001", 0, 0)  # nobody is subscribed: no push
    await asyncio.sleep(0.1)
    await hass.async_block_till_done()
    assert hass.states.get(RELAY).state == STATE_ON

    await coordinator.async_renew()
    await hass.async_block_till_done()

    # The renewal's reply carries the current values, under the same cookies.
    assert hass.states.get(RELAY).state == STATE_OFF
    assert set(fake_clu.subscriptions) == cookies
    fake_clu.set_value("DOU0001", 0, 1)
    await wait_for(hass, lambda: hass.states.get(RELAY).state == STATE_ON)


async def test_two_failed_renewals_make_a_chunk_unavailable(
    hass: HomeAssistant,
    small_chunks: None,
    fake_clu: FakeClu,
    loaded_entry: MockConfigEntry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    coordinator = loaded_entry.runtime_data.coordinator
    coordinator.client.timeout = 0.05
    target = next(s for s in coordinator.subscriptions if ("DOU0001", 0) in s.pairs)
    assert ("LED0001", 3) not in target.pairs
    silent = True
    evaluate = fake_clu._evaluate

    def silent_to_target(lua: str) -> str | None:
        if silent and f",{target.cookie},{{" in lua:
            return None
        return evaluate(lua)

    monkeypatch.setattr(fake_clu, "_evaluate", silent_to_target)

    await coordinator.async_renew()
    assert hass.states.get(RELAY).state == STATE_ON  # one miss is tolerated

    await coordinator.async_renew()
    assert hass.states.get(RELAY).state == STATE_UNAVAILABLE
    assert hass.states.get(RED).state == STATE_ON  # other chunks are fine

    silent = False
    fake_clu.objects["DOU0001"][0] = 0
    await coordinator.async_renew()
    assert hass.states.get(RELAY).state == STATE_OFF
    assert target.cookie in fake_clu.subscriptions


async def test_changed_pairs_get_a_new_cookie(
    hass: HomeAssistant, fake_clu: FakeClu, loaded_entry: MockConfigEntry
) -> None:
    """A cookie is never re-registered with a different pair list."""
    coordinator = loaded_entry.runtime_data.coordinator
    (old,) = coordinator.subscriptions

    coordinator.async_add_pairs([("PAN0001", 7)])
    await coordinator.async_renew()

    (new,) = coordinator.subscriptions
    assert new.cookie != old.cookie
    assert new.pairs[-1] == ("PAN0001", 7)
    assert _cookies(fake_clu, _DESTROY) == [old.cookie]
    assert set(fake_clu.subscriptions) == {new.cookie}


async def test_bad_pushes_are_ignored(
    hass: HomeAssistant, fake_clu: FakeClu, loaded_entry: MockConfigEntry
) -> None:
    coordinator = loaded_entry.runtime_data.coordinator
    (sub,) = coordinator.subscriptions
    address = coordinator.client.local_address
    prefix = f"resp:{fake_clu.host}:00000000:clientReport"
    fake_clu.send(f"{prefix}:{sub.cookie + 1}:{{0}}", address)  # unknown cookie
    fake_clu.send(f"{prefix}:{sub.cookie}:{{0}}", address)  # too few values
    fake_clu.set_value("PAN0001", 0, 22)  # a good one after them

    await wait_for(hass, lambda: hass.states.get(SENSOR).state == "22")
    assert hass.states.get(RELAY).state == STATE_ON


async def test_unload_destroys_every_cookie(
    hass: HomeAssistant,
    small_chunks: None,
    fake_clu: FakeClu,
    loaded_entry: MockConfigEntry,
) -> None:
    cookies = set(fake_clu.subscriptions)
    assert len(cookies) > 2

    assert await hass.config_entries.async_unload(loaded_entry.entry_id)
    await hass.async_block_till_done()

    assert sorted(_cookies(fake_clu, _DESTROY)) == sorted(cookies)
    assert fake_clu.subscriptions == {}

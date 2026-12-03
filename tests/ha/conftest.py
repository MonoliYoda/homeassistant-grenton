"""Fixtures for the Home Assistant suite.

The synthetic house is ``tests/fixtures/om.lua`` + ``CONFIG.JSON`` (CLU serial
1), served by ``FakeTftp``; ``FakeClu`` answers the CLU protocol. The
integration has no port setting, so the fixtures patch the ports it uses to
the fakes'. Every fixture that opens a fake requests ``socket_enabled``.
"""

from __future__ import annotations

import asyncio
import base64
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from unittest.mock import patch

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.grenton.const import (
    CONF_ENCRYPTION_KEY,
    CONF_INIT_VECTOR,
    DOMAIN,
)
from custom_components.grenton.objects import CONFIG_JSON_PATH, OM_LUA_PATH
from custom_components.grenton.protocol import LuaValue
from tests.lib.fake_clu import SYNTHETIC_IV, SYNTHETIC_KEY, FakeClu
from tests.lib.fake_tftp import FakeTftp

FIXTURES = Path(__file__).parents[1] / "fixtures"
OM_LUA = (FIXTURES / "om.lua").read_bytes()
CONFIG_JSON = (FIXTURES / "CONFIG.JSON").read_bytes()
CLU_SERIAL = "1"
"""``sn`` in the fixture ``CONFIG.JSON``."""

ENTRY_DATA = {
    CONF_HOST: "127.0.0.1",
    CONF_ENCRYPTION_KEY: base64.b64encode(SYNTHETIC_KEY).decode(),
    CONF_INIT_VECTOR: base64.b64encode(SYNTHETIC_IV).decode(),
}


def clu_values() -> dict[str, dict[int, LuaValue]]:
    """Feature values the fake CLU starts with. Objects not listed read ``nil``."""
    return {
        "DOU0001": {0: 1},
        "DOU0002": {0: 0},
        "DOU0003": {0: 0},
        "DOU0004": {0: 1},
        "DOU0005": {0: 0},
        # LEDRGB: R, G, B, W levels.
        "LED0001": {3: 255, 4: 0, 5: 128, 15: 0},
        # Thermostat: PointValue, State, Mode, TargetTemp, ControlOut, CurrentTemp.
        "THE0001": {3: 21.5, 6: 1, 8: 0, 12: 21.5, 13: 1, 14: 20.5},
        "THE0002": {3: 20, 6: 0, 8: 2, 12: 18, 13: 0, 14: 19.5},
        "PAN0001": {0: 21.5},
        "PAN0002": {0: 40},
        "ONE0001": {0: 19.25},
        # AnalogOUT: Value (V), MinValue, MaxValue.
        "ANA0001": {0: 0, 4: 0, 5: 10},
        "ANA0002": {0: 2.5, 4: 0, 5: 10},
        # ROLLER_SHUTTER: State, Position (%), MaxTime (ms).
        "ROL0001": {0: 0, 7: 100, 9: 30000},
        "ROL0002": {0: 0, 7: 0, 9: 45000},
        # DIN: Value, HoldDelay (ms).
        "DIN0001": {0: 0, 2: 500},
        "DIN0002": {0: 1, 2: 500},
        # AnalogIN (class 12 on the analog module): Value (V). The PSU voltages
        # (POW…) are disabled by default and stay unlisted.
        "ANA0003": {0: 4.25},
        "ANA0004": {0: 0},
    }


async def wait_for(hass: HomeAssistant, condition: Callable[[], bool]) -> None:
    """Wait until ``condition()`` holds, e.g. for a push to arrive over UDP.

    ``hass.async_block_till_done`` does not wait for datagrams in flight.
    Gives up after two seconds.
    """
    async with asyncio.timeout(2):
        while True:
            await hass.async_block_till_done()
            if condition():
                return
            await asyncio.sleep(0.01)


def store_key(entry: MockConfigEntry) -> str:
    return f"{DOMAIN}.{entry.entry_id}"


def cached_files() -> dict[str, str]:
    """The Store payload holding the fixture files."""
    return {
        "om_lua": base64.b64encode(OM_LUA).decode(),
        "config_json": base64.b64encode(CONFIG_JSON).decode(),
    }


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Let Home Assistant load this repo's integration in every test."""


@pytest.fixture
async def fake_clu(socket_enabled: None) -> AsyncIterator[FakeClu]:
    async with FakeClu(clu_values()) as clu:
        with patch("custom_components.grenton.coordinator.CLU_PORT", clu.port):
            yield clu


@pytest.fixture
async def fake_tftp(socket_enabled: None) -> AsyncIterator[FakeTftp]:
    """Serves the fixture files; tests may empty ``files`` to make reads fail."""
    files = {OM_LUA_PATH: OM_LUA, CONFIG_JSON_PATH: CONFIG_JSON}
    async with FakeTftp(files) as tftp:
        with patch("custom_components.grenton.coordinator.TFTP_PORT", tftp.port):
            yield tftp


@pytest.fixture
def config_entry(hass: HomeAssistant) -> MockConfigEntry:
    """An entry shaped like the production one: titled by serial, no unique ID."""
    entry = MockConfigEntry(domain=DOMAIN, title=CLU_SERIAL, data=dict(ENTRY_DATA))
    entry.add_to_hass(hass)
    return entry


@pytest.fixture
async def loaded_entry(
    hass: HomeAssistant,
    fake_clu: FakeClu,
    fake_tftp: FakeTftp,
    config_entry: MockConfigEntry,
) -> AsyncIterator[MockConfigEntry]:
    """``config_entry`` set up against the fakes, unloaded afterwards."""
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    yield config_entry
    if config_entry.state is ConfigEntryState.LOADED:
        await hass.config_entries.async_unload(config_entry.entry_id)
        await hass.async_block_till_done()

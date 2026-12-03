"""Setup, discovery with its cache, no devices, and unload."""

from __future__ import annotations

from typing import Any

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.grenton.client import GrentonError
from tests.ha.conftest import CLU_SERIAL, cached_files, store_key
from tests.lib.fake_clu import FakeClu
from tests.lib.fake_tftp import FakeTftp


def _cache(entry: MockConfigEntry) -> dict[str, Any]:
    return {
        "version": 1,
        "minor_version": 1,
        "key": store_key(entry),
        "data": cached_files(),
    }


async def test_setup_reads_files_and_caches_them(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    fake_tftp: FakeTftp,
    loaded_entry: MockConfigEntry,
) -> None:
    assert loaded_entry.state is ConfigEntryState.LOADED
    assert [name for name, _ in fake_tftp.requests] == ["a:\\om.lua", "a:\\CONFIG.JSON"]
    assert hass_storage[store_key(loaded_entry)]["data"] == cached_files()
    assert hass.states.get("switch.relay_hall") is not None


async def test_legacy_entry_adopts_serial_as_unique_id(
    hass: HomeAssistant, loaded_entry: MockConfigEntry
) -> None:
    assert loaded_entry.title == CLU_SERIAL
    assert loaded_entry.unique_id == CLU_SERIAL


async def test_tftp_failure_uses_cache(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    fake_clu: FakeClu,
    fake_tftp: FakeTftp,
    config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    fake_tftp.files.clear()
    hass_storage[store_key(config_entry)] = _cache(config_entry)

    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED
    assert fake_tftp.requests  # the CLU was asked first
    assert "using the cached copy" in caplog.text
    assert hass.states.get("switch.relay_hall").state == "on"
    assert await hass.config_entries.async_unload(config_entry.entry_id)


async def test_tftp_failure_without_cache_is_not_ready(
    hass: HomeAssistant,
    fake_clu: FakeClu,
    fake_tftp: FakeTftp,
    config_entry: MockConfigEntry,
) -> None:
    fake_tftp.files.clear()

    assert not await hass.config_entries.async_setup(config_entry.entry_id)

    assert config_entry.state is ConfigEntryState.SETUP_RETRY
    assert hass.states.async_entity_ids("switch") == []
    await hass.config_entries.async_unload(config_entry.entry_id)


async def test_unusable_cache_is_not_ready(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    fake_clu: FakeClu,
    fake_tftp: FakeTftp,
    config_entry: MockConfigEntry,
) -> None:
    fake_tftp.files.clear()
    cache = _cache(config_entry)
    cache["data"] = {"om_lua": "not base64!"}
    hass_storage[store_key(config_entry)] = cache

    assert not await hass.config_entries.async_setup(config_entry.entry_id)

    assert config_entry.state is ConfigEntryState.SETUP_RETRY
    await hass.config_entries.async_unload(config_entry.entry_id)


async def test_no_devices(hass: HomeAssistant, loaded_entry: MockConfigEntry) -> None:
    """Entities sit on no device, so Home Assistant prefixes nothing to names."""
    entry_id = loaded_entry.entry_id
    assert dr.async_entries_for_config_entry(dr.async_get(hass), entry_id) == []
    entities = er.async_entries_for_config_entry(er.async_get(hass), entry_id)
    assert entities
    assert all(entity.device_id is None for entity in entities)


async def test_unload_releases_socket(
    hass: HomeAssistant, loaded_entry: MockConfigEntry
) -> None:
    client = loaded_entry.runtime_data.client
    assert await client.check_alive()

    assert await hass.config_entries.async_unload(loaded_entry.entry_id)
    await hass.async_block_till_done()

    assert loaded_entry.state is ConfigEntryState.NOT_LOADED
    with pytest.raises(GrentonError, match="not connected"):
        await client.check_alive()

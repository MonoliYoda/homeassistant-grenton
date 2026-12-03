"""Config flow: validation against the fakes, unique ID, duplicates."""

from __future__ import annotations

from unittest.mock import patch

from homeassistant.config_entries import SOURCE_USER
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.grenton.client import GrentonClient, GrentonTimeout
from custom_components.grenton.const import CONF_ENCRYPTION_KEY, DOMAIN
from tests.ha.conftest import CLU_SERIAL, ENTRY_DATA
from tests.lib.fake_clu import FakeClu
from tests.lib.fake_tftp import FakeTftp

_SETUP = "custom_components.grenton.async_setup_entry"


async def _start(hass: HomeAssistant) -> str:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {}
    return result["flow_id"]


async def test_creates_entry_titled_by_serial(
    hass: HomeAssistant, fake_clu: FakeClu, fake_tftp: FakeTftp
) -> None:
    flow_id = await _start(hass)
    with patch(_SETUP, return_value=True) as setup:
        result = await hass.config_entries.flow.async_configure(
            flow_id, dict(ENTRY_DATA)
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == CLU_SERIAL
    assert result["data"] == ENTRY_DATA
    assert result["result"].unique_id == CLU_SERIAL
    assert len(setup.mock_calls) == 1
    lua = [r.lua for r in fake_clu.requests]
    assert "checkAlive()" in lua
    assert [name for name, _ in fake_tftp.requests] == ["a:\\CONFIG.JSON"]


async def test_invalid_key(hass: HomeAssistant) -> None:
    flow_id = await _start(hass)
    result = await hass.config_entries.flow.async_configure(
        flow_id, {**ENTRY_DATA, CONF_ENCRYPTION_KEY: "too-short"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_auth"}


async def test_cannot_connect_then_recovers(
    hass: HomeAssistant, fake_clu: FakeClu, fake_tftp: FakeTftp
) -> None:
    flow_id = await _start(hass)
    with patch.object(GrentonClient, "check_alive", side_effect=GrentonTimeout):
        result = await hass.config_entries.flow.async_configure(
            flow_id, dict(ENTRY_DATA)
        )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}

    with patch(_SETUP, return_value=True):
        result = await hass.config_entries.flow.async_configure(
            flow_id, dict(ENTRY_DATA)
        )
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_tftp_failure_is_cannot_connect(
    hass: HomeAssistant, fake_clu: FakeClu, fake_tftp: FakeTftp
) -> None:
    fake_tftp.files.clear()
    flow_id = await _start(hass)
    result = await hass.config_entries.flow.async_configure(flow_id, dict(ENTRY_DATA))

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}


async def test_unexpected_error(
    hass: HomeAssistant, fake_clu: FakeClu, fake_tftp: FakeTftp
) -> None:
    flow_id = await _start(hass)
    with patch.object(GrentonClient, "check_alive", side_effect=RuntimeError):
        result = await hass.config_entries.flow.async_configure(
            flow_id, dict(ENTRY_DATA)
        )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "unknown"}


async def test_duplicate_serial_aborts_and_updates_host(
    hass: HomeAssistant, fake_clu: FakeClu, fake_tftp: FakeTftp
) -> None:
    existing = MockConfigEntry(
        domain=DOMAIN,
        title=CLU_SERIAL,
        unique_id=CLU_SERIAL,
        data={**ENTRY_DATA, CONF_HOST: "10.0.0.2"},
    )
    existing.add_to_hass(hass)

    flow_id = await _start(hass)
    with patch(_SETUP, return_value=True):
        result = await hass.config_entries.flow.async_configure(
            flow_id, dict(ENTRY_DATA)
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert existing.data[CONF_HOST] == ENTRY_DATA[CONF_HOST]


async def test_same_host_as_legacy_entry_aborts(hass: HomeAssistant) -> None:
    """An entry from before unique IDs is matched by host, without asking the CLU."""
    MockConfigEntry(domain=DOMAIN, title=CLU_SERIAL, data=dict(ENTRY_DATA)).add_to_hass(
        hass
    )

    flow_id = await _start(hass)
    result = await hass.config_entries.flow.async_configure(flow_id, dict(ENTRY_DATA))

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"

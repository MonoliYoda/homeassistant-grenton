"""``grenton.call``: one Lua call on the CLU, admin only, reply as response data."""

from __future__ import annotations

import pytest
import voluptuous as vol
from homeassistant.auth.models import User
from homeassistant.const import ATTR_CONFIG_ENTRY_ID
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import (
    HomeAssistantError,
    ServiceValidationError,
    Unauthorized,
)
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.grenton.const import ATTR_LUA, DOMAIN, SERVICE_CALL
from tests.lib.fake_clu import FakeClu


async def _call(hass: HomeAssistant, lua: str, **extra: object) -> object:
    return await hass.services.async_call(
        DOMAIN,
        SERVICE_CALL,
        {ATTR_LUA: lua, **extra},
        blocking=True,
        return_response=True,
    )


def _sent(fake_clu: FakeClu, lua: str) -> int:
    return sum(1 for r in fake_clu.requests if r.lua == lua)


async def test_returns_the_reply(
    hass: HomeAssistant, fake_clu: FakeClu, loaded_entry: MockConfigEntry
) -> None:
    fake_clu.responses["AllLightsOff()"] = "nil"
    fake_clu.responses["GetScene(2)"] = '{1,"a,b",true,20.5}'

    assert await _call(hass, "AllLightsOff()") == {"result": None}
    assert await _call(hass, "GetScene(2)") == {"result": [1, "a,b", True, 20.5]}
    # Object methods go through too (the fake models get).
    assert await _call(hass, "DOU0001:get(0)") == {"result": 1}
    assert _sent(fake_clu, "AllLightsOff()") == 1


async def test_unparseable_reply_is_returned_raw(
    hass: HomeAssistant, fake_clu: FakeClu, loaded_entry: MockConfigEntry
) -> None:
    fake_clu.responses["Odd()"] = "{1,"
    assert await _call(hass, "Odd()") == {"result": "{1,"}


async def test_without_response(
    hass: HomeAssistant, fake_clu: FakeClu, loaded_entry: MockConfigEntry
) -> None:
    """Automations may call it as a plain action."""
    fake_clu.responses["AllLightsOff()"] = "nil"
    await hass.services.async_call(
        DOMAIN, SERVICE_CALL, {ATTR_LUA: "AllLightsOff()"}, blocking=True
    )
    assert _sent(fake_clu, "AllLightsOff()") == 1


@pytest.mark.parametrize(
    "lua",
    [
        "",
        "AllLightsOff",
        "x = 1",
        "os.execute('reboot')",
        "1Func()",
        "OBJ:a:b()",
        "Func()\nOther()",
        " Func()",
        "Func() ",
    ],
)
async def test_rejects_anything_but_one_call(
    hass: HomeAssistant, fake_clu: FakeClu, loaded_entry: MockConfigEntry, lua: str
) -> None:
    before = len(fake_clu.requests)
    with pytest.raises(vol.Invalid):
        await _call(hass, lua)
    assert len(fake_clu.requests) == before


async def test_silence_is_an_error_and_never_retried(
    hass: HomeAssistant, fake_clu: FakeClu, loaded_entry: MockConfigEntry
) -> None:
    """The CLU says nothing at all to an unknown function or object."""
    loaded_entry.runtime_data.client.timeout = 0.05
    with pytest.raises(HomeAssistantError, match="did not answer"):
        await _call(hass, "NOPE1234:get(0)")
    assert _sent(fake_clu, "NOPE1234:get(0)") == 1


async def test_admin_only(
    hass: HomeAssistant,
    fake_clu: FakeClu,
    loaded_entry: MockConfigEntry,
    hass_read_only_user: User,
) -> None:
    fake_clu.responses["AllLightsOff()"] = "nil"
    with pytest.raises(Unauthorized):
        await hass.services.async_call(
            DOMAIN,
            SERVICE_CALL,
            {ATTR_LUA: "AllLightsOff()"},
            blocking=True,
            context=Context(user_id=hass_read_only_user.id),
        )
    assert _sent(fake_clu, "AllLightsOff()") == 0


async def test_entry_selection(
    hass: HomeAssistant, fake_clu: FakeClu, loaded_entry: MockConfigEntry
) -> None:
    fake_clu.responses["F()"] = "1"
    assert await _call(
        hass, "F()", **{ATTR_CONFIG_ENTRY_ID: loaded_entry.entry_id}
    ) == {"result": 1}
    with pytest.raises(ServiceValidationError):
        await _call(hass, "F()", **{ATTR_CONFIG_ENTRY_ID: "no-such-entry"})

    assert await hass.config_entries.async_unload(loaded_entry.entry_id)
    await hass.async_block_till_done()
    with pytest.raises(ServiceValidationError):
        await _call(hass, "F()")
    with pytest.raises(ServiceValidationError):
        await _call(hass, "F()", **{ATTR_CONFIG_ENTRY_ID: loaded_entry.entry_id})

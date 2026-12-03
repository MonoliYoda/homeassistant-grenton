"""The Grenton integration: a CLU over its native encrypted UDP protocol."""

from __future__ import annotations

import base64
import logging

from homeassistant.const import CONF_HOST, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryError, ConfigEntryNotReady
from homeassistant.helpers.storage import Store

from .client import GrentonClient, GrentonError
from .const import (
    CONF_ENCRYPTION_KEY,
    CONF_INIT_VECTOR,
    DOMAIN,
    STORAGE_VERSION,
)
from .coordinator import (
    GrentonConfigEntry,
    GrentonCoordinator,
    GrentonRuntimeData,
    async_read_clu_file,
    create_client,
)
from .objects import (
    CONFIG_JSON_PATH,
    OM_LUA_PATH,
    ObjectsParseError,
    Project,
    parse_project,
)

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [
    Platform.CLIMATE,
    Platform.LIGHT,
    Platform.SENSOR,
    Platform.SWITCH,
]

type CachedFiles = dict[str, str]
"""``om_lua`` and ``config_json``, each the raw file in base64."""


async def async_setup_entry(hass: HomeAssistant, entry: GrentonConfigEntry) -> bool:
    """Connect, discover the CLU's objects, read their values, set up platforms."""
    try:
        client = create_client(
            entry.data[CONF_HOST],
            entry.data[CONF_ENCRYPTION_KEY],
            entry.data[CONF_INIT_VECTOR],
        )
    except ValueError as err:
        raise ConfigEntryError(f"Invalid encryption key or IV: {err}") from err
    try:
        await client.connect()
    except OSError as err:
        raise ConfigEntryNotReady(f"Cannot open a socket to the CLU: {err}") from err

    try:
        project = await _async_discover(hass, entry, client)
        _async_adopt_unique_id(hass, entry, str(project.clu.serial))
        coordinator = GrentonCoordinator(hass, entry, client, project)
        await coordinator.async_config_entry_first_refresh()
    except BaseException:
        await client.close()
        raise

    entry.runtime_data = GrentonRuntimeData(
        client=client, project=project, coordinator=coordinator
    )
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    await coordinator.async_start_push()
    return True


async def async_unload_entry(hass: HomeAssistant, entry: GrentonConfigEntry) -> bool:
    """Unload platforms, end the push subscriptions and release the socket."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        await entry.runtime_data.coordinator.async_shutdown()
        await entry.runtime_data.client.close()
    return unload_ok


async def async_remove_entry(hass: HomeAssistant, entry: GrentonConfigEntry) -> None:
    """Drop the cached object list along with the entry."""
    await _store(hass, entry).async_remove()


def _store(hass: HomeAssistant, entry: GrentonConfigEntry) -> Store[CachedFiles]:
    return Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}")


async def _async_discover(
    hass: HomeAssistant, entry: GrentonConfigEntry, client: GrentonClient
) -> Project:
    """Read ``om.lua`` and ``CONFIG.JSON`` from the CLU, falling back to the cache.

    Fresh files that parse replace the cache. With neither, setup is retried.
    """
    store = _store(hass, entry)
    try:
        om_lua = await async_read_clu_file(client, OM_LUA_PATH)
        config_json = await async_read_clu_file(client, CONFIG_JSON_PATH)
        project = parse_project(om_lua, config_json)
    except (GrentonError, ObjectsParseError) as err:
        cached = await store.async_load()
        if not cached:
            raise ConfigEntryNotReady(
                f"Cannot read the object list from the CLU ({err}) "
                "and there is no cached copy"
            ) from err
        try:
            project = parse_project(
                base64.b64decode(cached["om_lua"]),
                base64.b64decode(cached["config_json"]),
            )
        except (KeyError, TypeError, ValueError) as cache_err:
            raise ConfigEntryNotReady(
                f"Cannot read the object list from the CLU ({err}) "
                f"and the cached copy is unusable ({cache_err})"
            ) from err
        _LOGGER.warning(
            "Cannot read the object list from the CLU (%s); using the cached copy",
            err,
        )
        return project

    await store.async_save(
        {
            "om_lua": base64.b64encode(om_lua).decode("ascii"),
            "config_json": base64.b64encode(config_json).decode("ascii"),
        }
    )
    return project


def _async_adopt_unique_id(
    hass: HomeAssistant, entry: GrentonConfigEntry, serial: str
) -> None:
    """Give an entry created before unique IDs (titled by serial) the CLU serial.

    Lets the config flow recognise the CLU as already configured.
    """
    if entry.unique_id is not None:
        return
    if any(
        other.unique_id == serial
        for other in hass.config_entries.async_entries(DOMAIN)
        if other.entry_id != entry.entry_id
    ):
        return
    hass.config_entries.async_update_entry(entry, unique_id=serial)

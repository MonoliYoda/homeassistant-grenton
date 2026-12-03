"""The Grenton integration: a CLU over its native encrypted UDP protocol."""

from __future__ import annotations

import base64
import logging

import voluptuous as vol
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import ATTR_CONFIG_ENTRY_ID, CONF_HOST, Platform
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
    callback,
)
from homeassistant.exceptions import (
    ConfigEntryError,
    ConfigEntryNotReady,
    HomeAssistantError,
    ServiceValidationError,
)
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.service import async_register_admin_service
from homeassistant.helpers.storage import Store
from homeassistant.helpers.typing import ConfigType

from .client import GrentonClient, GrentonError, RequestTooLarge
from .const import (
    ATTR_LUA,
    CALL_PATTERN,
    CONF_ENCRYPTION_KEY,
    CONF_FANS,
    CONF_INIT_VECTOR,
    DOMAIN,
    SERVICE_CALL,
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
    ObjectClass,
    ObjectsParseError,
    Project,
    parse_project,
)
from .protocol import LuaParseError, LuaValue, parse_lua

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.CLIMATE,
    Platform.COVER,
    Platform.FAN,
    Platform.LIGHT,
    Platform.NUMBER,
    Platform.SENSOR,
    Platform.SWITCH,
]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


def _valid_call(value: str) -> str:
    if not CALL_PATTERN.fullmatch(value):
        raise vol.Invalid(
            "expected one call on a single line, such as Function() or "
            "OBJECT:method(...)"
        )
    return value


CALL_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_LUA): vol.All(cv.string, _valid_call),
        vol.Optional(ATTR_CONFIG_ENTRY_ID): cv.string,
    }
)

type CachedFiles = dict[str, str]
"""``om_lua`` and ``config_json``, each the raw file in base64."""


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the integration's services."""

    async def async_call(call: ServiceCall) -> ServiceResponse:
        return {"result": await _async_call_lua(hass, call)}

    async_register_admin_service(
        hass,
        DOMAIN,
        SERVICE_CALL,
        async_call,
        schema=CALL_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )
    return True


async def _async_call_lua(hass: HomeAssistant, call: ServiceCall) -> LuaValue:
    """Run ``grenton.call``'s Lua call once (never retried) and return the reply.

    The reply is parsed as a Lua value; one that does not parse is returned as
    the raw text.
    """
    entry = _service_entry(hass, call.data.get(ATTR_CONFIG_ENTRY_ID))
    lua: str = call.data[ATTR_LUA]
    try:
        raw = await entry.runtime_data.client.request(lua, retry=False)
    except RequestTooLarge as err:
        raise ServiceValidationError(f"{lua[:60]!r} is too long: {err}") from err
    except GrentonError as err:
        # The CLU answers nothing at all to a call on an unknown object or
        # function, so a timeout usually means the call itself is wrong.
        raise HomeAssistantError(
            f"The CLU did not answer {lua[:60]!r} ({err}); "
            "check that the function or object exists"
        ) from err
    try:
        return parse_lua(raw)
    except LuaParseError:
        return raw


@callback
def _service_entry(hass: HomeAssistant, entry_id: str | None) -> GrentonConfigEntry:
    """The loaded entry a service call is for: the one given, or the only one."""
    if entry_id is not None:
        entry = hass.config_entries.async_get_entry(entry_id)
        if entry is None or entry.domain != DOMAIN:
            raise ServiceValidationError(f"No Grenton CLU with entry id {entry_id}")
        if entry.state is not ConfigEntryState.LOADED:
            raise ServiceValidationError(f"The Grenton CLU {entry.title} is not loaded")
        return entry
    loaded = hass.config_entries.async_loaded_entries(DOMAIN)
    if not loaded:
        raise ServiceValidationError("No Grenton CLU is loaded")
    if len(loaded) > 1:
        raise ServiceValidationError(
            f"{len(loaded)} Grenton CLUs are loaded; give {ATTR_CONFIG_ENTRY_ID}"
        )
    return loaded[0]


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
    _async_remove_switched_outputs(hass, entry, project)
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


@callback
def _async_remove_switched_outputs(
    hass: HomeAssistant, entry: GrentonConfigEntry, project: Project
) -> None:
    """Drop the registry entry an AnalogOUT left behind on the other platform.

    Each AnalogOUT is a fan or a number, by the options, under the same unique
    ID; after the choice changes, the old entity would linger as unavailable.
    """
    fans = set(entry.options.get(CONF_FANS, []))
    registry = er.async_get(hass)
    for obj in project.of_class(ObjectClass.ANALOG_OUT):
        other = Platform.NUMBER if obj.id in fans else Platform.FAN
        entity_id = registry.async_get_entity_id(other, DOMAIN, obj.id)
        if entity_id is None:
            continue
        stale = registry.async_get(entity_id)
        if stale is not None and stale.config_entry_id == entry.entry_id:
            registry.async_remove(entity_id)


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

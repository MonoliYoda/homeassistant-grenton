"""Climate: Grenton thermostats (virtual objects on the CLU).

The mode and preset mapping is the one the integration had before the rewrite:

- State (F6) off → ``off``.
- Mode (F8) 0, "use PointValue" → ``heat``, preset ``home``.
- Mode 1, holiday mode → ``auto``, preset ``away``.
- Mode 2, auto mode (schedule) → ``auto``, preset ``home``.
- Any other mode (3, heat-up) keeps the mode and preset last shown.

The target shown is the PointValue (F3) in ``heat`` and the thermostat's own
TargetTemp (F12) in ``auto``.

The current temperature (F14) is a measured value and is throttled like the
temperature sensors (``throttle.py``), after the same range check
(``glitch.py``): a failed read keeps the last current temperature shown, and
once reads have failed for ``GLITCH_HOLD`` the current temperature is ``None``
(the thermostat itself stays available). Everything else shows at once, and a
state written for any other change carries the latest current temperature.
"""

from __future__ import annotations

from typing import Any

from homeassistant.components.climate import (
    PRESET_AWAY,
    PRESET_HOME,
    ClimateEntity,
    ClimateEntityFeature,
    HVACAction,
    HVACMode,
)
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import TEMPERATURE_DEADBAND, TEMPERATURE_RANGE
from .coordinator import GrentonConfigEntry, GrentonCoordinator
from .entity import GrentonEntity
from .glitch import ValidReading
from .objects import GrentonObject, ObjectClass
from .protocol import LuaValue, to_lua
from .throttle import MeasuredValue

PARALLEL_UPDATES = 0

# Thermostat features (read) and set() indices.
POINT_VALUE = 3
"""Set point used in mode 0; ``set(3, °C)``."""
HOLIDAY_VALUE = 4
"""Set point used in holiday mode; ``set(4, °C)``."""
STATE = 6
"""On (1) or off (0); ``set(6, 0|1)``."""
MODE = 8
"""0 use PointValue, 1 holiday, 2 auto (schedule), 3 heat-up; ``set(8, mode)``."""
TARGET_TEMP = 12
"""The set point the thermostat is currently regulating to."""
CONTROL_OUT = 13
"""Non-zero while the thermostat calls for heat."""
CURRENT_TEMP = 14

MODE_POINT_VALUE = 0
MODE_AUTO = 2

HOLIDAY_START = 5
"""``execute(5)``: holiday mode on."""
HOLIDAY_STOP = 6
"""``execute(6)``: holiday mode off."""


async def async_setup_entry(
    hass: HomeAssistant,
    entry: GrentonConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data.coordinator
    async_add_entities(
        GrentonThermostat(coordinator, obj)
        for obj in coordinator.project.of_class(ObjectClass.THERMOSTAT)
    )


def _number(value: LuaValue) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return value


class GrentonThermostat(GrentonEntity, ClimateEntity):
    """A thermostat. Unique ID: the object id (frozen)."""

    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.PRESET_MODE
        | ClimateEntityFeature.TURN_ON
        | ClimateEntityFeature.TURN_OFF
    )
    _attr_temperature_unit = UnitOfTemperature.CELSIUS

    def __init__(self, coordinator: GrentonCoordinator, obj: GrentonObject) -> None:
        super().__init__(coordinator, obj)
        self._attr_hvac_modes = [HVACMode.HEAT, HVACMode.OFF, HVACMode.AUTO]
        self._attr_preset_modes = [PRESET_HOME, PRESET_AWAY]
        self._attr_hvac_mode = HVACMode.OFF
        self._attr_preset_mode = PRESET_HOME
        self._current = MeasuredValue(TEMPERATURE_DEADBAND, self.async_write_ha_state)
        self._valid = ValidReading(TEMPERATURE_RANGE, obj.id, self._async_read_failed)
        self._written: tuple[object, ...] | None = None
        """Availability and the unthrottled attributes as last written."""
        self._update_from_values()

    @property
    def current_temperature(self) -> float | None:
        return None if self._valid.failed else self._current.value

    def _accept(self, reading: float | None) -> bool:
        return self._valid.accept(
            self.hass, reading, holding=self._current.value is not None
        )

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(self._current.cancel)
        self.async_on_remove(self._valid.cancel)
        if self._accept(reading := _number(self.feature(CURRENT_TEMP))):
            self._current.offer(self.hass, reading)
        self._written = self._unthrottled()

    @callback
    def _handle_coordinator_update(self) -> None:
        self._update_from_values()
        reading = _number(self.feature(CURRENT_TEMP))
        accepted = self._accept(reading)
        if (unthrottled := self._unthrottled()) != self._written:
            self._written = unthrottled
            if accepted:
                self._current.publish(self.hass, reading)
            self.async_write_ha_state()
        elif accepted and self._current.offer(self.hass, reading):
            self.async_write_ha_state()

    @callback
    def _async_read_failed(self) -> None:
        """Current-temperature reads kept failing: show none from now."""
        self._written = self._unthrottled()
        self.async_write_ha_state()

    def _unthrottled(self) -> tuple[object, ...]:
        return (
            self.available,
            self._valid.failed,
            self._attr_hvac_mode,
            self._attr_hvac_action,
            self._attr_preset_mode,
            self._attr_target_temperature,
        )

    def _update_from_values(self) -> None:
        """Map the thermostat's features (all but the current temperature)."""
        self._attr_target_temperature = _number(self.feature(POINT_VALUE))
        state = _number(self.feature(STATE))
        if state is None:
            self._attr_hvac_mode = None
            self._attr_hvac_action = None
            return
        if not state:
            self._attr_hvac_mode = HVACMode.OFF
            self._attr_hvac_action = HVACAction.OFF
            return
        heating = bool(_number(self.feature(CONTROL_OUT)))
        self._attr_hvac_action = HVACAction.HEATING if heating else HVACAction.IDLE
        match _number(self.feature(MODE)):
            case 0:
                self._attr_hvac_mode = HVACMode.HEAT
                self._attr_preset_mode = PRESET_HOME
            case 1:
                self._attr_hvac_mode = HVACMode.AUTO
                self._attr_preset_mode = PRESET_AWAY
                self._attr_target_temperature = _number(self.feature(TARGET_TEMP))
            case 2:
                self._attr_hvac_mode = HVACMode.AUTO
                self._attr_preset_mode = PRESET_HOME
                self._attr_target_temperature = _number(self.feature(TARGET_TEMP))

    async def async_set_temperature(self, **kwargs: Any) -> None:
        if (temperature := kwargs.get(ATTR_TEMPERATURE)) is None:
            return
        if self._attr_preset_mode == PRESET_AWAY:
            await self._async_set(HOLIDAY_VALUE, temperature)
            return
        if self._attr_hvac_mode == HVACMode.AUTO:
            await self.async_set_hvac_mode(HVACMode.HEAT)
        await self._async_set(POINT_VALUE, temperature)

    async def async_turn_on(self) -> None:
        await self._async_set(STATE, 1)

    async def async_turn_off(self) -> None:
        await self._async_set(STATE, 0)

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        if hvac_mode == HVACMode.OFF:
            await self._async_set(STATE, 0)
            return
        await self._async_set(STATE, 1)
        if hvac_mode == HVACMode.HEAT:
            await self._async_set(MODE, MODE_POINT_VALUE)
            await self.async_set_preset_mode(PRESET_HOME)
        elif hvac_mode == HVACMode.AUTO:
            await self._async_set(MODE, MODE_AUTO)
            await self.async_set_preset_mode(PRESET_HOME)

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        command = HOLIDAY_START if preset_mode == PRESET_AWAY else HOLIDAY_STOP
        await self._async_call(f"execute({command})")

    async def _async_set(self, index: int, value: int | float) -> None:
        await self._async_call(f"set({index}, {to_lua(value)})")

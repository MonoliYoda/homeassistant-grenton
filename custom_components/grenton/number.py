"""Numbers: Grenton analog outputs (AnalogOUT), 0-10 V.

Every AnalogOUT is a number unless it was chosen as a fan in the options
(see ``fan.py``).
"""

from __future__ import annotations

from homeassistant.components.number import NumberDeviceClass, NumberEntity
from homeassistant.const import UnitOfElectricPotential
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import CONF_FANS
from .coordinator import GrentonConfigEntry, GrentonCoordinator
from .entity import GrentonEntity
from .objects import GrentonObject, ObjectClass

PARALLEL_UPDATES = 0

VALUE = 0
"""AnalogOUT feature 0 and ``set`` index: the output voltage, 0-10 V."""
MIN_VOLTS = 0.0
MAX_VOLTS = 10.0
STEP_VOLTS = 0.1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: GrentonConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data.coordinator
    fans = set(entry.options.get(CONF_FANS, []))
    async_add_entities(
        GrentonNumber(coordinator, obj)
        for obj in coordinator.project.of_class(ObjectClass.ANALOG_OUT)
        if obj.id not in fans
    )


def lua_volts(volts: float) -> str:
    """A voltage as Lua source, to one decimal: ``4.5``, ``10``, ``0``."""
    return f"{round(volts, 1):g}"


def read_volts(value: object) -> float | None:
    """An AnalogOUT value as volts; ``None`` unless it is a number."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value)


class GrentonNumber(GrentonEntity, NumberEntity):
    """An AnalogOUT output voltage. Unique ID: the object id (frozen)."""

    _attr_device_class = NumberDeviceClass.VOLTAGE
    _attr_native_unit_of_measurement = UnitOfElectricPotential.VOLT
    _attr_native_min_value = MIN_VOLTS
    _attr_native_max_value = MAX_VOLTS
    _attr_native_step = STEP_VOLTS

    def __init__(self, coordinator: GrentonCoordinator, obj: GrentonObject) -> None:
        super().__init__(coordinator, obj, pairs=[(obj.id, VALUE)])

    @property
    def native_value(self) -> float | None:
        return read_volts(self.feature(VALUE))

    async def async_set_native_value(self, value: float) -> None:
        volts = min(MAX_VOLTS, max(MIN_VOLTS, value))
        await self._async_call(f"set({VALUE}, {lua_volts(volts)})")

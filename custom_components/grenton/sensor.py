"""Sensors: touch-panel temperature and light, 1-Wire temperature, voltages."""

from __future__ import annotations

import math
from dataclasses import dataclass

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import (
    PERCENTAGE,
    EntityCategory,
    UnitOfElectricPotential,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import (
    LIGHT_DEADBAND,
    LIGHT_RANGE,
    TEMPERATURE_DEADBAND,
    TEMPERATURE_RANGE,
    VOLTAGE_DEADBAND,
)
from .coordinator import GrentonConfigEntry, GrentonCoordinator
from .entity import GrentonEntity
from .glitch import ValidReading
from .objects import GrentonObject, ObjectClass, Project
from .throttle import MeasuredValue

PARALLEL_UPDATES = 0

VALUE = 0
"""Feature 0 of every sensor class: the reading."""


@dataclass(frozen=True, slots=True)
class SensorKind:
    """How one object class becomes a sensor."""

    suffix: str | None
    """Appended to the object name, as before the rewrite (frozen); ``None``
    for kinds the old integration did not have, named by the object alone."""
    unit: str
    """Unit of measurement (frozen: a change starts a new statistics series)."""
    device_class: SensorDeviceClass | None
    deadband: float
    """A change this large is shown at once; smaller ones wait (``throttle.py``)."""
    valid: tuple[float, float] = (-math.inf, math.inf)
    """Readings the sensor can report; others are failed reads (``glitch.py``)."""
    diagnostic: bool = False
    """A diagnostic entity, disabled until the user enables it."""


ANALOG_IN = SensorKind(
    None,
    UnitOfElectricPotential.VOLT,
    SensorDeviceClass.VOLTAGE,
    VOLTAGE_DEADBAND,
)
"""Class 12 on an analog module: a real analog input."""
SUPPLY_VOLTAGE = SensorKind(
    None,
    UnitOfElectricPotential.VOLT,
    SensorDeviceClass.VOLTAGE,
    VOLTAGE_DEADBAND,
    diagnostic=True,
)
"""Class 12 on any other module: the module's power-supply voltage."""

SENSOR_KINDS: dict[int, SensorKind] = {
    ObjectClass.PANEL_SENS_TEMP: SensorKind(
        "Temperature",
        UnitOfTemperature.CELSIUS,
        SensorDeviceClass.TEMPERATURE,
        TEMPERATURE_DEADBAND,
        TEMPERATURE_RANGE,
    ),
    ObjectClass.ONEWIRE_SENSOR: SensorKind(
        "Temperature",
        UnitOfTemperature.CELSIUS,
        SensorDeviceClass.TEMPERATURE,
        TEMPERATURE_DEADBAND,
        TEMPERATURE_RANGE,
    ),
    ObjectClass.PANEL_SENS_LIGHT: SensorKind(
        "Light", PERCENTAGE, None, LIGHT_DEADBAND, LIGHT_RANGE
    ),
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: GrentonConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data.coordinator
    project = coordinator.project
    async_add_entities(
        GrentonSensor(coordinator, obj, _kind(project, obj))
        for obj in project.of_class(*SENSOR_KINDS, ObjectClass.ANALOG_IN)
    )


def _kind(project: Project, obj: GrentonObject) -> SensorKind:
    """How ``obj`` becomes a sensor.

    Class 12 is an AnalogIN on an analog module and a PowerSupplyVoltage on
    any other, so it is decided per object, not per class.
    """
    if obj.cls == ObjectClass.ANALOG_IN:
        module = project.module_of(obj)
        return ANALOG_IN if module is not None and module.is_analog else SUPPLY_VOLTAGE
    return SENSOR_KINDS[obj.cls]


class GrentonSensor(GrentonEntity, SensorEntity):
    """A measuring object. Unique ID: the object id (frozen).

    Temperatures and panel light are named ``<object name> <Temperature|Light>``
    and measured in ``°C`` or ``%``, exactly as before the rewrite; voltages
    (class 12) are named by the object alone, in ``V``. Readings outside the
    sensor's range are failed reads (``glitch.py``); the rest are throttled
    (``throttle.py``). Availability changes show at once.
    """

    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(
        self, coordinator: GrentonCoordinator, obj: GrentonObject, kind: SensorKind
    ) -> None:
        super().__init__(coordinator, obj, pairs=[(obj.id, VALUE)])
        if kind.suffix is not None:
            self._attr_name = f"{obj.name or obj.id} {kind.suffix}"
        if kind.diagnostic:
            self._attr_entity_category = EntityCategory.DIAGNOSTIC
            self._attr_entity_registry_enabled_default = False
        self._attr_native_unit_of_measurement = kind.unit
        self._attr_device_class = kind.device_class
        self._measured = MeasuredValue(kind.deadband, self.async_write_ha_state)
        self._valid = ValidReading(kind.valid, obj.id, self._async_read_failed)
        self._written_available: bool | None = None

    @property
    def available(self) -> bool:
        """Also unavailable while the sensor's reads keep failing."""
        return super().available and not self._valid.failed

    @property
    def native_value(self) -> float | None:
        return self._measured.value

    def _reading(self) -> float | None:
        value = self.feature(VALUE)
        if isinstance(value, bool) or not isinstance(value, int | float):
            return None
        return value

    def _accept(self, reading: float | None) -> bool:
        return self._valid.accept(
            self.hass, reading, holding=self._measured.value is not None
        )

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(self._measured.cancel)
        self.async_on_remove(self._valid.cancel)
        if self._accept(reading := self._reading()):
            self._measured.offer(self.hass, reading)
        self._written_available = self.available

    @callback
    def _handle_coordinator_update(self) -> None:
        reading = self._reading()
        accepted = self._accept(reading)
        if self.available != self._written_available:
            self._written_available = self.available
            if accepted:
                self._measured.publish(self.hass, reading)
            self.async_write_ha_state()
        elif accepted and self._measured.offer(self.hass, reading):
            self.async_write_ha_state()

    @callback
    def _async_read_failed(self) -> None:
        """Reads kept failing for ``GLITCH_HOLD``: show unavailable now."""
        self._written_available = self.available
        self.async_write_ha_state()

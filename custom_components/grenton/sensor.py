"""Sensors: touch-panel temperature and light, 1-Wire temperature."""

from __future__ import annotations

import math
from dataclasses import dataclass

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import PERCENTAGE, UnitOfTemperature
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import (
    LIGHT_DEADBAND,
    LIGHT_RANGE,
    TEMPERATURE_DEADBAND,
    TEMPERATURE_RANGE,
)
from .coordinator import GrentonConfigEntry, GrentonCoordinator
from .entity import GrentonEntity
from .glitch import ValidReading
from .objects import GrentonObject, ObjectClass
from .throttle import MeasuredValue

PARALLEL_UPDATES = 0

VALUE = 0
"""Feature 0 of every sensor class: the reading."""


@dataclass(frozen=True, slots=True)
class SensorKind:
    """How one object class becomes a sensor."""

    suffix: str
    """Appended to the object name, as before the rewrite (frozen)."""
    unit: str
    """Unit of measurement (frozen: a change starts a new statistics series)."""
    device_class: SensorDeviceClass | None
    deadband: float
    """A change this large is shown at once; smaller ones wait (``throttle.py``)."""
    valid: tuple[float, float] = (-math.inf, math.inf)
    """Readings the sensor can report; others are failed reads (``glitch.py``)."""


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
    async_add_entities(
        GrentonSensor(coordinator, obj, SENSOR_KINDS[obj.cls])
        for obj in coordinator.project.of_class(*SENSOR_KINDS)
    )


class GrentonSensor(GrentonEntity, SensorEntity):
    """A measuring object. Unique ID: the object id (frozen).

    Named ``<object name> <Temperature|Light>`` and measured in ``°C`` or
    ``%``, exactly as before the rewrite. Readings outside the sensor's
    range are failed reads (``glitch.py``); the rest are throttled
    (``throttle.py``). Availability changes show at once.
    """

    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(
        self, coordinator: GrentonCoordinator, obj: GrentonObject, kind: SensorKind
    ) -> None:
        super().__init__(coordinator, obj, pairs=[(obj.id, VALUE)])
        self._attr_name = f"{obj.name or obj.id} {kind.suffix}"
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

"""Lights: one dimmable light per channel of every LED RGBW output.

The RGBW modules drive separate single-colour strips, so each channel is its
own light, as before the rewrite.
"""

from __future__ import annotations

from typing import Any

from homeassistant.components.light import ATTR_BRIGHTNESS, ColorMode, LightEntity
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .client import GrentonError
from .coordinator import GrentonConfigEntry, GrentonCoordinator
from .entity import GrentonEntity
from .objects import GrentonObject, ObjectClass

PARALLEL_UPDATES = 0

CHANNEL_FEATURE = {"r": 3, "g": 4, "b": 5, "w": 15}
"""LEDRGB feature holding each channel's level, 0-255."""
CHANNEL_EXECUTE = {"r": 3, "g": 4, "b": 5, "w": 12}
"""LEDRGB ``execute`` index setting each channel's level: ``(level, ramp ms)``."""
RAMP_MS = 2000
"""Fade time of every change, as before the rewrite."""
FULL = 255


async def async_setup_entry(
    hass: HomeAssistant,
    entry: GrentonConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data.coordinator
    async_add_entities(
        GrentonLight(coordinator, obj, channel)
        for obj in coordinator.project.of_class(ObjectClass.LEDRGB)
        for channel in CHANNEL_FEATURE
    )


class GrentonLight(GrentonEntity, LightEntity):
    """One channel of an LED RGBW output.

    Unique ID ``<object id>_<channel>``, name ``<object name>_<channel>``
    (both frozen), channel one of ``r``, ``g``, ``b``, ``w``.
    """

    _attr_color_mode = ColorMode.BRIGHTNESS

    def __init__(
        self, coordinator: GrentonCoordinator, obj: GrentonObject, channel: str
    ) -> None:
        self._pair = (obj.id, CHANNEL_FEATURE[channel])
        super().__init__(coordinator, obj, pairs=[self._pair])
        self._channel = channel
        self._attr_supported_color_modes = {ColorMode.BRIGHTNESS}
        self._attr_unique_id = f"{obj.id}_{channel}"
        self._attr_name = f"{obj.name or obj.id}_{channel}"

    @property
    def brightness(self) -> int | None:
        value = self.coordinator.value(self._pair)
        if isinstance(value, bool) or not isinstance(value, int | float):
            return None
        return max(0, min(FULL, round(value)))

    @property
    def is_on(self) -> bool | None:
        brightness = self.brightness
        return None if brightness is None else brightness > 0

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._async_set_level(kwargs.get(ATTR_BRIGHTNESS) or FULL)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._async_set_level(0)

    async def _async_set_level(self, level: int) -> None:
        """Fade the channel to ``level`` and show it at once.

        No read-back: during the fade the CLU would report a level on the way,
        so the light would flicker off and on in Home Assistant. The level is
        assumed, as before the rewrite, until the next read of the channel.
        """
        method = f"execute({CHANNEL_EXECUTE[self._channel]}, {level}, {RAMP_MS})"
        try:
            await self.coordinator.client.write(f"{self._object_id}:{method}")
        except GrentonError as err:
            raise HomeAssistantError(
                f"The CLU did not confirm {self._object_id}:{method}: {err}"
            ) from err
        self.coordinator.async_set_values({self._pair: level})

"""Covers: Grenton roller shutters (ROLLER_SHUTTER).

Grenton's Position runs 0 (closed, fully down) to 100 (fully up, open), the
same as Home Assistant's, so it is shown as-is. Motion comes from State.
"""

from __future__ import annotations

from typing import Any

from homeassistant.components.cover import (
    ATTR_POSITION,
    CoverDeviceClass,
    CoverEntity,
    CoverEntityFeature,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import GrentonConfigEntry, GrentonCoordinator
from .entity import GrentonEntity
from .objects import GrentonObject, ObjectClass

PARALLEL_UPDATES = 0

# Features.
STATE = 0
"""0 stop, 1 up, 2 down, 3 blocked."""
POSITION = 7
"""0-100 %, 100 = fully up (open)."""
MAX_TIME = 9
"""ms the motor runs on one move."""

STATE_UP = 1
STATE_DOWN = 2

# ``execute`` indices.
MOVE_UP = 0
MOVE_DOWN = 1
STOP = 3
SET_POSITION = 10


async def async_setup_entry(
    hass: HomeAssistant,
    entry: GrentonConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data.coordinator
    async_add_entities(
        GrentonCover(coordinator, obj)
        for obj in coordinator.project.of_class(ObjectClass.ROLLER_SHUTTER)
    )


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return value


class GrentonCover(GrentonEntity, CoverEntity):
    """A roller shutter. Unique ID: the object id (frozen)."""

    _attr_device_class = CoverDeviceClass.SHUTTER
    _attr_supported_features = (
        CoverEntityFeature.OPEN
        | CoverEntityFeature.CLOSE
        | CoverEntityFeature.STOP
        | CoverEntityFeature.SET_POSITION
    )

    def __init__(self, coordinator: GrentonCoordinator, obj: GrentonObject) -> None:
        super().__init__(
            coordinator,
            obj,
            pairs=[(obj.id, STATE), (obj.id, POSITION), (obj.id, MAX_TIME)],
        )

    @property
    def current_cover_position(self) -> int | None:
        position = _number(self.feature(POSITION))
        return None if position is None else round(min(100, max(0, position)))

    @property
    def is_closed(self) -> bool | None:
        position = self.current_cover_position
        return None if position is None else position == 0

    @property
    def is_opening(self) -> bool:
        return self.feature(STATE) == STATE_UP

    @property
    def is_closing(self) -> bool:
        return self.feature(STATE) == STATE_DOWN

    def _max_time(self) -> int:
        """The shutter's MaxTime (ms), passed to a full move."""
        max_time = _number(self.feature(MAX_TIME))
        if max_time is None or max_time <= 0:
            raise HomeAssistantError(
                f"{self._object_id} has not reported its MaxTime (feature "
                f"{MAX_TIME}), so it cannot be moved fully"
            )
        return round(max_time)

    async def async_open_cover(self, **kwargs: Any) -> None:
        await self._async_call(f"execute({MOVE_UP}, {self._max_time()})")

    async def async_close_cover(self, **kwargs: Any) -> None:
        await self._async_call(f"execute({MOVE_DOWN}, {self._max_time()})")

    async def async_stop_cover(self, **kwargs: Any) -> None:
        await self._async_call(f"execute({STOP})")

    async def async_set_cover_position(self, **kwargs: Any) -> None:
        position = round(min(100, max(0, kwargs[ATTR_POSITION])))
        await self._async_call(f"execute({SET_POSITION}, {position})")

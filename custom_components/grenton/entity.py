"""Base entity: coordinator wiring and writes to the CLU."""

from __future__ import annotations

from collections.abc import Iterable

from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .client import GrentonError
from .coordinator import GrentonCoordinator
from .objects import GrentonObject
from .protocol import LuaValue, Pair, check_identifier


class GrentonEntity(CoordinatorEntity[GrentonCoordinator]):
    """An entity backed by one Grenton object.

    Names are the object's name from ``om.lua``, exactly as before the rewrite.
    Entities belong to no device: Home Assistant prefixes a device's name onto
    the friendly name of every entity on it, whatever ``has_entity_name`` says,
    and the names must not change.
    The unique ID defaults to the object id; subclasses that need another one
    set ``_attr_unique_id`` after calling this constructor.
    """

    _attr_has_entity_name = False

    def __init__(
        self,
        coordinator: GrentonCoordinator,
        obj: GrentonObject,
        pairs: Iterable[Pair] | None = None,
    ) -> None:
        super().__init__(coordinator)
        self._object = obj
        self._object_id = check_identifier(obj.id)
        self._pairs: tuple[Pair, ...] = tuple(
            pairs if pairs is not None else ((obj.id, f) for f in obj.features)
        )
        self._attr_unique_id = obj.id
        self._attr_name = obj.name or obj.id

    @property
    def available(self) -> bool:
        """Unavailable while the subscription carrying its values is unanswered."""
        return super().available and self.coordinator.pairs_available(self._pairs)

    def feature(self, index: int) -> LuaValue:
        """The object's last value of feature ``index``; ``None`` if none."""
        return self.coordinator.value((self._object.id, index))

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(self.coordinator.async_add_pairs(self._pairs))
        if not self.coordinator.has_values(self._pairs):
            await self.coordinator.async_request_refresh()

    async def _async_call(self, method: str) -> None:
        """Run ``<object>:<method>`` on the CLU (never retried), then read back.

        ``method`` is the call after the colon, e.g. ``set(0, 1)``.
        """
        try:
            await self.coordinator.client.write(f"{self._object_id}:{method}")
        except GrentonError as err:
            raise HomeAssistantError(
                f"The CLU did not confirm {self._object_id}:{method}: {err}"
            ) from err
        try:
            await self.coordinator.async_refresh_pairs(self._pairs)
        except GrentonError as err:
            # The write went through; the CLU pushes the new value.
            self.coordinator.logger.debug(
                "Read-back after %s:%s failed: %s", self._object_id, method, err
            )

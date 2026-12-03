"""One coordinator per CLU: it reads every value the integration's entities need.

Entities declare the ``(object, feature)`` pairs they read; the coordinator
reads them together in as few ``fetchValues`` calls as the CLU's request size
allows, every ``POLL_INTERVAL``. A value the CLU reports as ``nil`` (a removed
object, an unknown feature) is stored as ``None``: "no value", never a reading.

The client releases its lock between ``fetchValues`` chunks, so a write and its
read-back can land in the middle of a poll. Every value set outside the poll is
stamped with a generation number, and a poll keeps any value stamped after it
started instead of the older one it read itself.
"""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .client import GrentonClient, GrentonError
from .const import CLU_PORT, POLL_INTERVAL, TFTP_PORT
from .objects import Project
from .protocol import GrentonCipher, LuaValue, Pair
from .tftp import read_clu_file

_LOGGER = logging.getLogger(__name__)

type GrentonValues = dict[Pair, LuaValue]
type GrentonConfigEntry = ConfigEntry[GrentonRuntimeData]


@dataclass(slots=True)
class GrentonRuntimeData:
    """What a loaded config entry holds."""

    client: GrentonClient
    project: Project
    coordinator: GrentonCoordinator


def create_client(host: str, key_b64: str, iv_b64: str) -> GrentonClient:
    """A client for the CLU at ``host``, not yet connected.

    Raises ``ValueError`` if the key or IV is not base64 of 16 bytes.
    """
    return GrentonClient(
        host, GrentonCipher.from_base64(key_b64, iv_b64), port=CLU_PORT
    )


async def async_read_clu_file(client: GrentonClient, path: str) -> bytes:
    """Read one file from the CLU over TFTP (``TftpError`` on failure)."""
    return await read_clu_file(client, path, port=TFTP_PORT)


class GrentonCoordinator(DataUpdateCoordinator[GrentonValues]):
    """Polls the values entities have declared, through one shared client."""

    config_entry: GrentonConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: GrentonConfigEntry,
        client: GrentonClient,
        project: Project,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"Grenton CLU {project.clu.serial}",
            update_interval=POLL_INTERVAL,
        )
        self.client = client
        self.project = project
        self._pairs: Counter[Pair] = Counter()
        self._primed = False
        self._generation = 0
        self._stamps: dict[Pair, int] = {}
        """Generation at which each pair was last set outside the poll."""

    @property
    def pairs(self) -> list[Pair]:
        """Pairs some entity currently reads, in the order first declared."""
        return [pair for pair, count in self._pairs.items() if count > 0]

    def value(self, pair: Pair) -> LuaValue:
        """The last value read for ``pair``; ``None`` when there is none."""
        return self.data.get(pair) if self.data else None

    @callback
    def async_add_pairs(self, pairs: Iterable[Pair]) -> CALLBACK_TYPE:
        """Read ``pairs`` from now on; returns a callback that stops reading them."""
        added = list(pairs)
        self._pairs.update(added)

        @callback
        def remove() -> None:
            self._pairs.subtract(added)
            for pair in added:
                if self._pairs[pair] <= 0:
                    del self._pairs[pair]

        return remove

    def has_values(self, pairs: Iterable[Pair]) -> bool:
        """Whether every pair has been read at least once (even as ``None``)."""
        return self.data is not None and all(p in self.data for p in pairs)

    @callback
    def async_set_values(self, values: Mapping[Pair, LuaValue]) -> None:
        """Merge values obtained outside the poll and update listeners.

        A poll already in flight will not overwrite them with what it read
        before they were set.
        """
        self._generation += 1
        for pair in values:
            self._stamps[pair] = self._generation
        self.async_set_updated_data({**(self.data or {}), **values})

    async def async_refresh_pairs(self, pairs: Iterable[Pair]) -> None:
        """Read ``pairs`` now (e.g. after a write) and update listeners."""
        wanted = list(pairs)
        values = await self.client.fetch_values(wanted)
        self.async_set_values(dict(zip(wanted, values, strict=True)))

    async def _async_update_data(self) -> GrentonValues:
        started = self._generation
        pairs = self.pairs
        if not self._primed:
            # The first refresh runs during setup, before any entity has
            # declared its pairs: read everything in scope, so entities have
            # their values the moment they are added.
            pairs = [
                (obj.id, feature)
                for obj in self.project.objects.values()
                for feature in obj.features
            ]
        try:
            if not pairs:
                await self.client.check_alive()
                return {}
            values = await self.client.fetch_values(pairs)
        except GrentonError as err:
            raise UpdateFailed(f"Error reading values from the CLU: {err}") from err
        self._primed = True
        polled = dict(zip(pairs, values, strict=True))
        if self.data:
            for pair, stamp in self._stamps.items():
                if stamp > started and pair in polled and pair in self.data:
                    polled[pair] = self.data[pair]
        return polled

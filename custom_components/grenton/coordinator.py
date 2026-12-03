"""One coordinator per CLU: it holds every value the integration's entities need.

Entities declare the ``(object, feature)`` pairs they read. Values arrive by
push: the coordinator subscribes every declared pair with ``clientRegister``,
in chunks that fit the CLU's request size budget, one cookie per chunk, and
the CLU then pushes a chunk's values whenever one of them changes. A
subscription lapses after about a minute, so each chunk is registered again
with the same cookie every ``RENEW_INTERVAL``; the reply carries the chunk's
current values, so renewal is also the poll. A chunk whose renewal fails
``UNAVAILABLE_AFTER`` times in a row makes its entities unavailable until it
answers again.

A full read (``fetchValues``) happens only at setup, before any entity has
declared its pairs, and when an entity asks for a refresh. A value the CLU
reports as ``nil`` (a removed object, an unknown feature) is stored as
``None``: "no value", never a reading.

The client releases its lock between ``fetchValues`` chunks, so a push or a
write's read-back can land in the middle of a full read. Every value set
outside a full read is stamped with a generation number, and a full read keeps
any value stamped after it started instead of the older one it read itself.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .client import GrentonClient, GrentonError, GrentonTimeout
from .const import CLU_PORT, RENEW_INTERVAL, TFTP_PORT, UNAVAILABLE_AFTER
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


@dataclass(slots=True)
class Subscription:
    """One ``clientRegister`` chunk: a cookie and the pairs registered under it."""

    cookie: int
    pairs: tuple[Pair, ...]
    failures: int = 0
    """Renewals in a row that got no valid answer."""

    @property
    def available(self) -> bool:
        return self.failures < UNAVAILABLE_AFTER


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
    """Keeps the values entities have declared, pushed by the CLU."""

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
            update_interval=None,
        )
        self.client = client
        self.project = project
        self._pairs: Counter[Pair] = Counter()
        self._primed = False
        self._generation = 0
        self._stamps: dict[Pair, int] = {}
        """Generation at which each pair was last set outside a full read."""
        self._subscriptions: dict[int, Subscription] = {}
        """Live chunks by cookie."""
        self._subscription_of: dict[Pair, Subscription] = {}
        self._subscribe_lock = asyncio.Lock()
        self._unsub_renew: CALLBACK_TYPE | None = None
        self._renewing = False
        client.on_push = self._handle_push

    @property
    def pairs(self) -> list[Pair]:
        """Pairs some entity currently reads, in the order first declared."""
        return [pair for pair, count in self._pairs.items() if count > 0]

    @property
    def subscriptions(self) -> list[Subscription]:
        """The current ``clientRegister`` chunks."""
        return list(self._subscriptions.values())

    def value(self, pair: Pair) -> LuaValue:
        """The last value read for ``pair``; ``None`` when there is none."""
        return self.data.get(pair) if self.data else None

    def pairs_available(self, pairs: Iterable[Pair]) -> bool:
        """False if any of ``pairs`` sits in a chunk that stopped answering."""
        return all(
            sub.available
            for pair in pairs
            if (sub := self._subscription_of.get(pair)) is not None
        )

    @callback
    def async_add_pairs(self, pairs: Iterable[Pair]) -> CALLBACK_TYPE:
        """Read ``pairs`` from now on; returns a callback that stops reading them.

        Subscriptions follow at the next renewal (setup subscribes once every
        entity has been added).
        """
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
        """Merge values obtained outside a full read and update listeners.

        A full read already in flight will not overwrite them with what it
        read before they were set.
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

    # --- Push subscriptions ---------------------------------------------------

    async def async_start_push(self) -> None:
        """Subscribe every declared pair and renew the subscriptions from now on.

        Called once the platforms have added their entities.
        """
        if self._unsub_renew is None:
            self._unsub_renew = async_track_time_interval(
                self.hass,
                self._async_renew_tick,
                RENEW_INTERVAL,
                name=f"{self.name} subscription renewal",
            )
        await self.async_renew()

    async def async_renew(self) -> None:
        """Bring the chunks in line with the declared pairs and register each.

        A chunk whose pairs are unchanged keeps its cookie, so registering it
        again renews the CLU's subscription (or recreates it after a CLU
        restart). Chunks that no longer match are destroyed and replaced under
        new cookies, rather than re-registering a cookie with other pairs.
        """
        async with self._subscribe_lock:
            if self.client.on_push is None:
                return  # shut down
            wanted = self.client.chunk_for_register(self.pairs) if self.pairs else []
            current = {sub.pairs: sub for sub in self._subscriptions.values()}
            subscriptions: dict[int, Subscription] = {}
            for chunk in wanted:
                pairs = tuple(chunk)
                sub = current.pop(pairs, None)
                if sub is None:
                    sub = Subscription(self._new_cookie(subscriptions), pairs)
                subscriptions[sub.cookie] = sub
            # From here on, pushes for the dropped cookies are ignored.
            self._subscriptions = subscriptions
            self._subscription_of = {
                pair: sub for sub in subscriptions.values() for pair in sub.pairs
            }
            await self._async_destroy(current.values())
            for sub in subscriptions.values():
                await self._async_register(sub)

    async def async_shutdown(self) -> None:
        """Stop renewing and end every subscription on the CLU."""
        if self._unsub_renew is not None:
            self._unsub_renew()
            self._unsub_renew = None
        async with self._subscribe_lock:
            if self.client.on_push == self._handle_push:
                self.client.on_push = None
            subscriptions = list(self._subscriptions.values())
            self._subscriptions = {}
            self._subscription_of = {}
            await self._async_destroy(subscriptions)
        await super().async_shutdown()

    @callback
    def _async_renew_tick(self, _now: datetime) -> None:
        if self._renewing:
            return  # the previous renewal is still waiting on the CLU
        self._renewing = True

        async def renew() -> None:
            try:
                await self.async_renew()
            finally:
                self._renewing = False

        self.config_entry.async_create_background_task(
            self.hass, renew(), f"{self.name} subscription renewal"
        )

    async def _async_register(self, sub: Subscription) -> None:
        try:
            values = await self.client.client_register(sub.cookie, sub.pairs)
            if len(values) != len(sub.pairs):
                raise GrentonError(
                    f"{len(values)} values for {len(sub.pairs)} registered pairs"
                )
        except GrentonError as err:
            sub.failures += 1
            if sub.failures == UNAVAILABLE_AFTER:
                _LOGGER.warning(
                    "The CLU did not renew a subscription of %d values (%s); "
                    "their entities are unavailable until it answers",
                    len(sub.pairs),
                    err,
                )
                self.async_update_listeners()
            else:
                _LOGGER.debug("Subscription %d not renewed: %s", sub.cookie, err)
            return
        self._async_answered(sub, values)

    @callback
    def _async_answered(self, sub: Subscription, values: list[LuaValue]) -> None:
        if not sub.available:
            _LOGGER.info("The CLU answers a lapsed subscription again")
        sub.failures = 0
        self.async_set_values(dict(zip(sub.pairs, values, strict=True)))

    @callback
    def _handle_push(self, cookie: int, values: list[LuaValue]) -> None:
        sub = self._subscriptions.get(cookie)
        if sub is None:
            _LOGGER.debug("Ignored a push for cookie %d", cookie)
            return
        if len(values) != len(sub.pairs):
            _LOGGER.warning(
                "Ignored a push of %d values for %d registered pairs",
                len(values),
                len(sub.pairs),
            )
            return
        self._async_answered(sub, values)

    async def _async_destroy(self, subscriptions: Iterable[Subscription]) -> None:
        """End subscriptions on the CLU; give up at the first silence.

        A subscription left behind lapses on its own within a minute.
        """
        for sub in subscriptions:
            try:
                await self.client.client_destroy(sub.cookie)
            except GrentonTimeout:
                _LOGGER.debug("The CLU did not answer clientDestroy; giving up")
                return
            except GrentonError as err:
                _LOGGER.debug("clientDestroy %d failed: %s", sub.cookie, err)

    def _new_cookie(self, taken: Mapping[int, Subscription]) -> int:
        while True:
            cookie = secrets.randbelow(2**31 - 1) + 1
            if cookie not in taken and cookie not in self._subscriptions:
                return cookie

"""Coordinator: a read-back that lands mid-poll is not overwritten by the poll."""

from __future__ import annotations

import asyncio

import pytest
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.grenton.protocol import Pair
from tests.lib.fake_clu import FakeClu, Request


async def test_poll_keeps_values_refreshed_since_it_started(
    hass: HomeAssistant,
    fake_clu: FakeClu,
    loaded_entry: MockConfigEntry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    coordinator = loaded_entry.runtime_data.coordinator
    # One pair per fetchValues, so the poll releases the client between pairs.
    monkeypatch.setattr(
        coordinator.client, "chunk", lambda pairs, call: [[p] for p in pairs]
    )
    first: Pair = coordinator.pairs[0]
    object_id, index = first
    fake_clu.objects.setdefault(object_id, {})[index] = 1
    fake_clu.reply_delay = 0.02
    fake_clu.requests.clear()
    first_read = asyncio.Event()

    def on_reply(request: Request) -> list[str]:
        first_read.set()
        return []

    fake_clu.before_reply = on_reply

    poll = asyncio.ensure_future(coordinator.async_refresh())
    # The fake has read the poll's first chunk (``first``) and is about to reply.
    await first_read.wait()
    # A write lands right after that read; its read-back queues for the client.
    fake_clu.objects[object_id][index] = 2
    await coordinator.async_refresh_pairs([first])
    assert coordinator.value(first) == 2
    await poll

    assert len(fake_clu.requests) > 2  # the poll did span several chunks
    assert coordinator.last_update_success
    assert coordinator.value(first) == 2


async def test_later_poll_reads_again(
    hass: HomeAssistant, fake_clu: FakeClu, loaded_entry: MockConfigEntry
) -> None:
    """A value set outside the poll is only protected from polls already running."""
    coordinator = loaded_entry.runtime_data.coordinator
    pair = ("DOU0001", 0)
    coordinator.async_set_values({pair: 0})
    assert coordinator.value(pair) == 0

    await coordinator.async_refresh()

    assert coordinator.value(pair) == 1  # what the fake CLU holds

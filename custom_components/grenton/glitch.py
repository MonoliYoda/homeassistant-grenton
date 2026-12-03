"""Readings a sensor cannot physically report are failed reads, not values.

A 1-Wire sensor that fails a read reports -255 for a minute or so, then its
real value again. Showing -255 would put a spike into history and long-term
statistics, so a reading outside the sensor's valid range is rejected before
the throttle (``throttle.py``) ever sees it:

- the entity keeps showing the last value it published;
- if no valid reading arrives within ``GLITCH_HOLD`` of the first rejected
  one, the reading counts as failed (the entity shows unavailable, or the
  thermostat no current temperature) until a valid reading arrives;
- with nothing published to hold, a rejected reading counts as failed at once.

A ``None`` reading (no value at all) is not a glitch: it passes through, and
ends a hold like a valid reading does.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime

from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.event import async_call_later

from .const import GLITCH_HOLD

_LOGGER = logging.getLogger(__name__)


class ValidReading:
    """Range check with a timed hold for one measured reading.

    ``accept`` takes every new reading and says whether it may be offered to
    the throttle. ``failed`` turns true when a rejected reading has lasted
    ``GLITCH_HOLD`` (``on_failed`` is then called so the owner can write state)
    or when there was nothing to hold; ``cancel`` drops a pending hold.
    """

    def __init__(
        self,
        valid: tuple[float, float],
        name: str,
        on_failed: Callable[[], None],
    ) -> None:
        self.low, self.high = valid
        self._name = name
        self._on_failed = on_failed
        self.failed = False
        """No valid reading for ``GLITCH_HOLD``, or none to hold."""
        self._in_episode = False
        self._cancel_hold: CALLBACK_TYPE | None = None

    @callback
    def accept(
        self, hass: HomeAssistant, reading: float | None, *, holding: bool
    ) -> bool:
        """True if ``reading`` is a value; False if it is a failed read.

        ``holding`` says whether the entity shows a value it could keep.
        """
        if reading is None or self.low <= reading <= self.high:
            self.cancel()
            self._in_episode = False
            self.failed = False
            return True
        if not self._in_episode:
            self._in_episode = True
            _LOGGER.debug(
                "%s read %s, outside %s … %s: ignored as a failed read",
                self._name,
                reading,
                self.low,
                self.high,
            )
            if holding:
                self._cancel_hold = async_call_later(
                    hass, GLITCH_HOLD, self._async_hold_over
                )
            else:
                self.failed = True
        return False

    @callback
    def cancel(self) -> None:
        """Drop the pending end of the hold: nothing is called after this."""
        if self._cancel_hold is not None:
            self._cancel_hold()
            self._cancel_hold = None

    @callback
    def _async_hold_over(self, _now: datetime) -> None:
        self._cancel_hold = None
        self.failed = True
        self._on_failed()

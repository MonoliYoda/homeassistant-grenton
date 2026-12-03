"""When a measured value is worth a new state.

The CLU pushes every change, and its temperatures dither by 0.1 about once a
second (20.7, 20.8, 20.7, …). Writing each one makes a recorder row, so a
measured value is published to the state machine only when it says something
new:

- the first reading is published at once;
- a reading at least ``deadband`` away from the last published one is
  published at once;
- a reading that differs by less is held; ``MEASURED_INTERVAL`` after the last
  publish the latest held reading is published (trailing edge), so the shown
  value is never more than that stale and the last value of a burst is never
  lost;
- a reading arriving when nothing has been published for
  ``MEASURED_INTERVAL`` is published at once.

``None`` ("no value") is a change in its own right: a reading becoming or
ceasing to be ``None`` is always published at once.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.event import async_call_later

from .const import MEASURED_INTERVAL

_TOLERANCE = 1e-9
"""Float slack, so 20.7 → 20.2 counts as a 0.5 step."""


class MeasuredValue:
    """The published value of one measured reading.

    ``offer`` takes every new reading and says whether the caller should write
    state now. A held reading is published later by calling ``on_publish``
    (which writes state); ``cancel`` drops any pending publish.
    """

    def __init__(self, deadband: float, on_publish: Callable[[], None]) -> None:
        self.deadband = deadband
        self._on_publish = on_publish
        self.value: float | None = None
        """The reading shown in Home Assistant."""
        self._started = False
        self._held: float | None = None
        self._holding = False
        self._cancel_window: CALLBACK_TYPE | None = None
        """Pending end of the interval since the last publish."""
        self._hass: HomeAssistant | None = None

    @callback
    def offer(self, hass: HomeAssistant, reading: float | None) -> bool:
        """Take a new reading; True if it is published now."""
        if self._started and reading == self.value:
            self._holding = False  # back to what is shown: nothing to publish
            return False
        if (
            not self._started
            or self._cancel_window is None
            or self._significant(reading)
        ):
            self.publish(hass, reading)
            return True
        self._held, self._holding = reading, True
        return False

    @callback
    def publish(self, hass: HomeAssistant, reading: float | None) -> None:
        """Show ``reading`` now and start a new interval."""
        self.value = reading
        self._started = True
        self._holding = False
        self._held = None
        self.cancel()
        self._hass = hass
        self._cancel_window = async_call_later(
            hass, MEASURED_INTERVAL, self._async_interval_over
        )

    @callback
    def cancel(self) -> None:
        """Drop the pending end of the interval: nothing is published after this."""
        if self._cancel_window is not None:
            self._cancel_window()
            self._cancel_window = None

    def _significant(self, reading: float | None) -> bool:
        if reading is None or self.value is None:
            return True  # reading != value, checked by the caller
        return abs(reading - self.value) >= self.deadband - _TOLERANCE

    @callback
    def _async_interval_over(self, _now: datetime) -> None:
        self._cancel_window = None
        if not self._holding or self._hass is None:
            return
        self.publish(self._hass, self._held)
        self._on_publish()

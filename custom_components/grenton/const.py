"""Constants for the Grenton integration."""

from __future__ import annotations

import re
from datetime import timedelta
from typing import Final

from .protocol import DEFAULT_PORT
from .tftp import TFTP_PORT as DEFAULT_TFTP_PORT

DOMAIN: Final = "grenton"

# Config entry data keys. The production entry already stores these; never rename.
CONF_ENCRYPTION_KEY: Final = "encryption_key"
CONF_INIT_VECTOR: Final = "init_vector"

CLU_PORT: Final = DEFAULT_PORT
"""UDP port of the CLU's command interface."""
TFTP_PORT: Final = DEFAULT_TFTP_PORT
"""UDP port of the CLU's TFTP server."""

RENEW_INTERVAL: Final = timedelta(seconds=40)
"""How often each push subscription is registered again; the CLU drops one
after about 60 s without renewal."""
UNAVAILABLE_AFTER: Final = 2
"""Failed renewals in a row after which a subscription's entities are unavailable."""

MEASURED_INTERVAL: Final = 30.0
"""Seconds a measured value may be held back before its latest reading is
published (see ``throttle.py``)."""
TEMPERATURE_DEADBAND: Final = 0.5
"""°C a temperature must move from the shown value to be published at once."""
LIGHT_DEADBAND: Final = 5.0
"""Points (%) the panel light level must move to be published at once."""
VOLTAGE_DEADBAND: Final = 0.1
"""V an analog input or supply voltage must move to be published at once."""

TEMPERATURE_RANGE: Final = (-55.0, 125.0)
"""°C a temperature sensor can report (the DS18B20's range, inclusive); a
reading outside it is a failed read (see ``glitch.py``), e.g. 1-Wire's -255."""
LIGHT_RANGE: Final = (0.0, 100.0)
"""% the panel light sensor can report (inclusive)."""
GLITCH_HOLD: Final = 300.0
"""Seconds a failed read keeps the last value shown before the reading counts
as failed (unavailable, or no current temperature)."""

CONF_FANS: Final = "fans"
"""Options key: ids of the AnalogOUT objects shown as fans instead of numbers."""

SERVICE_CALL: Final = "call"
ATTR_LUA: Final = "lua"
CALL_PATTERN: Final = re.compile(
    r"[A-Za-z_][A-Za-z0-9_]*(:[A-Za-z_][A-Za-z0-9_]*)?\(.*\)"
)
"""What ``grenton.call`` accepts (whole string): one call such as ``Func()``
or ``OBJ:method(...)``, on a single line."""

STORAGE_VERSION: Final = 1
"""Version of the cached ``om.lua`` / ``CONFIG.JSON`` store."""

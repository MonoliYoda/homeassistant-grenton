"""Constants for the Grenton integration."""

from __future__ import annotations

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

POLL_INTERVAL: Final = timedelta(seconds=30)

STORAGE_VERSION: Final = 1
"""Version of the cached ``om.lua`` / ``CONFIG.JSON`` store."""

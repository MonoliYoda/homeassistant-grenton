"""Shared pytest configuration.

Two suites live under ``tests/``:

- ``tests/lib``: the protocol layer. Needs no Home Assistant and runs with a
  plain ``python -m pytest tests/lib``.
- ``tests/ha``: the integration, on ``pytest-homeassistant-custom-component``.
  Runs in the CI container (``bash scripts/ci.sh``), since Home Assistant does
  not run on Windows.

This file must stay importable without Home Assistant installed.
"""

from __future__ import annotations

import importlib.util
import os

# Import this repo's `custom_components` before any `hass` fixture runs. Home
# Assistant's loader imports `custom_components` from its test config directory
# only when the name is not imported yet, and pytest-homeassistant-custom-component
# ships one there that would otherwise shadow ours.
import custom_components  # noqa: F401

_HA_STACK = importlib.util.find_spec("pytest_homeassistant_custom_component")

# Without the Home Assistant test stack, skip collecting tests/ha rather than
# failing on its imports. The CI image sets GRENTON_CI, so CI never skips it.
collect_ignore_glob: list[str] = []
if _HA_STACK is None and not os.environ.get("GRENTON_CI"):
    collect_ignore_glob.append("ha/*")

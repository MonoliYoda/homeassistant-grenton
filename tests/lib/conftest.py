"""Library-suite bridges, so ``tests/lib`` runs the same locally and in CI.

Three environment differences are smoothed over here:

1. **Importing the protocol layer.** ``custom_components/grenton/__init__.py``
   imports Home Assistant (and, until the async rewrite's Stage 4, the legacy
   client's ``pycryptodome``). When that package cannot be imported, it is
   registered as a bare package so ``custom_components.grenton.protocol`` and
   friends import without running ``__init__.py``. When it can (CI, from
   Stage 4 on), the real package is used, so later HA tests and these share
   one copy of every module.
2. **Sockets.** In CI, pytest-homeassistant-custom-component loads
   pytest-socket and blocks INET sockets in every test, this suite included;
   tests that open one request the ``socket_enabled`` fixture. Locally
   pytest-socket is absent, so a no-op ``socket_enabled`` stands in.
3. **Async tests.** In CI, pytest-asyncio (``asyncio_mode = "auto"``) runs
   ``async def`` tests. Locally it is absent, so ``pytest_pyfunc_call`` below
   runs them with ``asyncio.run``. Without pytest-asyncio there are no async
   fixtures: tests set up the fake CLU and client inside the test body with
   ``async with``.
"""

from __future__ import annotations

import asyncio
import importlib
import importlib.machinery
import importlib.util
import inspect
import sys
import types
from pathlib import Path
from typing import Any

import pytest

_PACKAGE = "custom_components.grenton"
_PACKAGE_DIR = Path(__file__).parents[2] / "custom_components" / "grenton"


def _bare_package() -> None:
    spec = importlib.machinery.ModuleSpec(_PACKAGE, None, is_package=True)
    spec.submodule_search_locations = [str(_PACKAGE_DIR)]
    module = types.ModuleType(_PACKAGE)
    module.__spec__ = spec
    module.__path__ = [str(_PACKAGE_DIR)]
    module.__package__ = _PACKAGE
    sys.modules[_PACKAGE] = module


try:
    importlib.import_module(_PACKAGE)
except ImportError:
    _bare_package()


if importlib.util.find_spec("pytest_socket") is None:

    @pytest.fixture
    def socket_enabled() -> None:
        """Stand-in for pytest-socket's fixture: sockets are never blocked here."""


if importlib.util.find_spec("pytest_asyncio") is None:

    @pytest.hookimpl(tryfirst=True)
    def pytest_pyfunc_call(pyfuncitem: pytest.Function) -> bool | None:
        """Run ``async def`` tests on a fresh event loop."""
        func = pyfuncitem.obj
        if not inspect.iscoroutinefunction(func):
            return None
        names = pyfuncitem._fixtureinfo.argnames
        kwargs: dict[str, Any] = {n: pyfuncitem.funcargs[n] for n in names}
        asyncio.run(func(**kwargs))
        return True

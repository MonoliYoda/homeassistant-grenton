"""Smoke test for the library suite: runs with plain pytest, no Home Assistant."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

INTEGRATION = Path(__file__).parents[2] / "custom_components" / "grenton"


def test_custom_components_importable() -> None:
    """`pythonpath` in pyproject.toml puts the repo root on sys.path."""
    spec = importlib.util.find_spec("custom_components")
    assert spec is not None
    assert spec.submodule_search_locations is not None
    assert any(
        Path(p).resolve() == INTEGRATION.parent.resolve()
        for p in spec.submodule_search_locations
    )


def test_manifest_is_valid_json() -> None:
    manifest = json.loads((INTEGRATION / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["domain"] == "grenton"
    assert manifest["config_flow"] is True

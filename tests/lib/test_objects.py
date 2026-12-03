"""om.lua and CONFIG.JSON parsing against the synthetic fixtures."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from custom_components.grenton.objects import (
    IN_SCOPE_CLASSES,
    READ_FEATURES,
    GrentonObject,
    ObjectClass,
    ObjectsParseError,
    parse_config,
    parse_om_lua,
    parse_project,
)

FIXTURES = Path(__file__).parents[1] / "fixtures"
OM_BYTES = (FIXTURES / "om.lua").read_bytes()
CONFIG_BYTES = (FIXTURES / "CONFIG.JSON").read_bytes()
# The CLU serves om.lua with CRLF line endings; the repo stores LF.
OM_CRLF = OM_BYTES.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")

R1, IO, LED, ANALOG, TOUCH, ROLLER = range(100000001, 100000007)
ONEWIRE = 1500000001

EXPECTED_OBJECTS = {
    # id: (class, name, module, channel)
    "CLU000000001": (0, "CLU000000001", None, None),
    "THE0001": (18, "Thermostat_Living", None, None),
    "TIM0001": (6, "Boost30min", None, None),
    "SUN0001": (39, "SunCalendar", None, None),
    "THE0002": (18, "Thermostat_Bedroom", None, None),
    "DOU0001": (4, "Relay_Hall", R1, 0),
    "DOU0002": (4, "Pokój_Gościnny", R1, 1),
    "DOU0003": (4, "x100000001_DOUT_03", R1, 2),
    "DOU0004": (4, "x100000001_DOUT_04", R1, 3),
    "POW0001": (12, "x100000001_PowerSupplyVoltage_01", R1, 0),
    "DIN0001": (3, "Button_Hall", IO, 0),
    "DIN0002": (3, None, IO, 1),
    "DOU0005": (4, "Light_Porch", IO, 0),
    "POW0002": (12, "x100000002_PowerSupplyVoltage_01", IO, 0),
    "LED0001": (9, "x100000003_LEDRGB_01", LED, 0),
    "POW0003": (12, "x100000003_PowerSupplyVoltage_01", LED, 0),
    "ANA0001": (13, "Ventilation", ANALOG, 0),
    "ANA0002": (13, "x100000004_AnalogOUT_02", ANALOG, 1),
    "ANA0003": (12, "x100000004_AnalogIN_01", ANALOG, 0),
    "ANA0004": (12, "x100000004_AnalogIN_02", ANALOG, 1),
    "BUT0001": (7, "Touch4B_Hall_BUTTON_01", TOUCH, 0),
    "BUT0002": (7, "Touch4B_Hall_BUTTON_02", TOUCH, 1),
    "PAN0001": (20, "TEMP_AIR_Hall", TOUCH, 0),
    "PAN0002": (21, "Touch4B_Hall_PANELSENSLIGHT_01", TOUCH, 0),
    "PAN0003": (29, "Touch4B_Hall_PANEL_01", TOUCH, 0),
    "POW0005": (12, "Touch4B_Hall_PowerSupplyVoltage_01", TOUCH, 0),
    "ROL0001": (24, "Shutter_Living", ROLLER, 0),
    "ROL0002": (24, "Shutter_Kitchen", ROLLER, 1),
    "POW0006": (12, "x100000006_PowerSupplyVoltage_01", ROLLER, 0),
    "ONE0001": (23, "TEMP_Floor", ONEWIRE, 0),
}


def _summary(objects: dict[str, GrentonObject]) -> dict[str, tuple[object, ...]]:
    return {oid: (o.cls, o.name, o.module, o.channel) for oid, o in objects.items()}


@pytest.mark.parametrize(
    "source",
    [OM_BYTES, OM_CRLF, OM_BYTES.decode("utf-8"), OM_CRLF.decode("utf-8")],
    ids=["lf-bytes", "crlf-bytes", "lf-str", "crlf-str"],
)
def test_om_lua_objects(source: bytes | str) -> None:
    om = parse_om_lua(source)
    assert _summary(om.objects) == EXPECTED_OBJECTS
    # In file order.
    assert list(om.objects) == list(EXPECTED_OBJECTS)


def test_om_lua_skips_removed_and_user_code() -> None:
    objects = parse_om_lua(OM_BYTES).objects
    # `-- REMOVED` constructors, and their NAME comments, make no object.
    for removed in ("PID0001", "SCH0001", "DOU0009"):
        assert removed not in objects
    # Plain assignments and functions after the declarations are not objects.
    assert "press_total" not in objects
    assert "shutter_target" not in objects


def test_om_lua_modules() -> None:
    modules = parse_om_lua(OM_BYTES).modules
    assert {s: m.hw_type for s, m in modules.items()} == {
        R1: 0x15,
        IO: 0x1E,
        LED: 0x18,
        ANALOG: 0x19,
        TOUCH: 0x1C,
        ROLLER: 0x2A,
        ONEWIRE: 0xFF,
    }
    assert all(m.tfbus is None for m in modules.values())


def test_om_lua_with_nothing_declared() -> None:
    with pytest.raises(ObjectsParseError):
        parse_om_lua(b"-- FwType 00000003\r\npress_total = 0\r\n")


def test_io_object_on_undeclared_module_keeps_serial() -> None:
    om = parse_om_lua(' DOU0001 = OBJECT:new(4, mm_123, 2, "DOU0001")\n')
    assert om.objects["DOU0001"].module == 123
    assert om.modules == {}


def test_config() -> None:
    clu = parse_config(CONFIG_BYTES)
    assert clu.serial == 1
    assert clu.hw_type == 19
    assert clu.fw_version == "1.2.3-0001"
    assert sorted(clu.tfbus) == [*range(R1, ROLLER + 1), 100000099]
    roller = clu.tfbus[ROLLER]
    assert (roller.hw_type, roller.hw_version, roller.fw_version) == (0x2A, 1, "2.0.0")


def test_config_with_bom_and_crlf() -> None:
    text = CONFIG_BYTES.replace(b"\n", b"\r\n")
    assert parse_config(b"\xef\xbb\xbf" + text).serial == 1
    assert parse_config("﻿" + text.decode()).serial == 1


@pytest.mark.parametrize(
    "bad", [b"", b"not json", b"[1, 2]", b'{"mac": "x"}', b'{"sn": "abc"}']
)
def test_config_unusable(bad: bytes) -> None:
    with pytest.raises(ObjectsParseError):
        parse_config(bad)


def test_config_skips_malformed_tfbus_entries() -> None:
    data = json.loads(CONFIG_BYTES)
    data["tfbusDevices"] += [{"hwType": 21}, "junk", {"sn": 7, "hwType": "x"}]
    assert len(parse_config(json.dumps(data)).tfbus) == 7


def test_project_joins_modules_to_tfbus() -> None:
    project = parse_project(OM_CRLF, CONFIG_BYTES)
    assert project.clu.serial == 1
    assert _summary(project.objects) == EXPECTED_OBJECTS

    models = {s: (m.model, m.fw_version) for s, m in project.modules.items()}
    assert models == {
        R1: ("Relay X4", "1.0.0"),
        IO: ("Digital IN/OUT 8/8", "1.0.1"),
        LED: ("LED RGBW", "1.0.2"),
        ANALOG: ("Analog IN/OUT", "1.0.3"),
        TOUCH: ("Touch Panel 4B", "1.0.4"),
        ROLLER: ("Roller Shutter X3", "2.0.0"),
        # 1-Wire sensors are declared as modules but are not on the TF-bus.
        ONEWIRE: ("1-Wire sensor", None),
    }
    # A TF-bus device that om.lua does not declare is not a module.
    assert 100000099 not in project.modules
    assert [s for s, m in project.modules.items() if m.is_analog] == [ANALOG]

    dout = project.objects["DOU0001"]
    module = project.module_of(dout)
    assert module is not None and module.tfbus is not None
    assert module.tfbus.serial == R1
    assert project.module_of(project.objects["THE0001"]) is None


def test_project_of_class_and_features() -> None:
    project = parse_project(OM_BYTES, CONFIG_BYTES)
    assert [o.id for o in project.of_class(ObjectClass.ROLLER_SHUTTER)] == [
        "ROL0001",
        "ROL0002",
    ]
    assert [
        o.id for o in project.of_class(ObjectClass.PANEL_SENS_TEMP, ObjectClass.DIN)
    ] == ["DIN0001", "DIN0002", "PAN0001"]
    assert project.objects["LED0001"].features == (3, 4, 5, 15)
    assert project.objects["SUN0001"].features == ()
    assert project.objects["PAN0003"].features == ()


def test_unknown_class_is_kept() -> None:
    om = parse_om_lua('XYZ0001 = OBJECT:new(77, "XYZ0001")\n')
    assert om.objects["XYZ0001"].cls == 77
    assert om.objects["XYZ0001"].features == ()


def test_read_features_match_design() -> None:
    """The class table of the async-rewrite design, written out literally."""
    assert READ_FEATURES == {
        3: (0, 2),
        4: (0,),
        7: (0, 2),
        9: (3, 4, 5, 15),
        12: (0,),
        13: (0, 4, 5),
        18: (3, 6, 8, 12, 13, 14),
        20: (0,),
        21: (0,),
        23: (0,),
        24: (0, 7, 9),
    }
    assert set(IN_SCOPE_CLASSES) == set(READ_FEATURES)

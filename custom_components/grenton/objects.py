"""The CLU's object model, parsed from its ``om.lua`` and ``CONFIG.JSON``.

``om.lua`` declares every object the CLU knows::

    mm_<serial> = OBJECT:new(2, 0x<serial hex>, 0x<hwType>, "<serial hex>") -- ...
    DOU0001 = OBJECT:new(4, mm_<serial>, <channel>, "DOU0001")   -- module I/O
    -- NAME_IO <name>=DOU0001
    THE0001 = OBJECT:new(18, "THE0001")                          -- virtual object
    -- NAME_PERIPHERY <name>=THE0001

``CONFIG.JSON`` describes the CLU (serial, firmware) and the TF-bus modules
behind it (``tfbusDevices``: serial, hwType, firmware). ``parse_project`` joins
the two. No Home Assistant imports.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from dataclasses import dataclass
from enum import IntEnum
from typing import Any

OM_LUA_PATH = "a:\\om.lua"
CONFIG_JSON_PATH = "a:\\CONFIG.JSON"


class ObjectClass(IntEnum):
    """Grenton object class numbers (the first argument of ``OBJECT:new``)."""

    CLU = 0
    MODULE = 2
    DIN = 3
    DOUT = 4
    TIMER = 6
    BUTTON = 7
    LEDRGB = 9
    ANALOG_IN = 12
    """AnalogIN on an analog module; PowerSupplyVoltage on any other module."""
    ANALOG_OUT = 13
    PID = 14
    SCHEDULER = 16
    THERMOSTAT = 18
    PANEL_SENS_TEMP = 20
    PANEL_SENS_LIGHT = 21
    ONEWIRE_SENSOR = 23
    ROLLER_SHUTTER = 24
    PANEL = 29
    PUSH = 31
    SUN = 39


READ_FEATURES: dict[int, tuple[int, ...]] = {
    ObjectClass.DIN: (0, 2),  # Value, HoldDelay
    ObjectClass.DOUT: (0,),  # Value
    ObjectClass.BUTTON: (0, 2),  # Value, HoldDelay
    ObjectClass.LEDRGB: (3, 4, 5, 15),  # Red, Green, Blue, White
    ObjectClass.ANALOG_IN: (0,),  # Value (V)
    ObjectClass.ANALOG_OUT: (0, 4, 5),  # Value (V), MinValue, MaxValue
    # PointValue, State, Mode, TargetTemp, ControlOutValue, CurrentTemp
    ObjectClass.THERMOSTAT: (3, 6, 8, 12, 13, 14),
    ObjectClass.PANEL_SENS_TEMP: (0,),  # Value (°C)
    ObjectClass.PANEL_SENS_LIGHT: (0,),  # Value (%)
    ObjectClass.ONEWIRE_SENSOR: (0,),  # Value (°C)
    ObjectClass.ROLLER_SHUTTER: (0, 7, 9),  # State, Position, MaxTime
}
"""Features the integration reads, per in-scope object class."""

IN_SCOPE_CLASSES = frozenset(READ_FEATURES)

HW_ANALOG_IO = 0x19
"""hwType of the analog module, whose class-12 objects are real analog inputs."""
HW_ONEWIRE = 0xFF
"""hwType ``om.lua`` gives a 1-Wire sensor; it is not on the TF-bus."""

# Inferred from which object classes each hwType carries in a real om.lua.
MODULE_MODELS: dict[int, str] = {
    0x15: "Relay X4",
    0x18: "LED RGBW",
    HW_ANALOG_IO: "Analog IN/OUT",
    0x1B: "Touch Panel 8B",
    0x1C: "Touch Panel 4B",
    0x1E: "Digital IN/OUT 8/8",
    0x2A: "Roller Shutter X3",
    HW_ONEWIRE: "1-Wire sensor",
}


class ObjectsParseError(ValueError):
    """``om.lua`` or ``CONFIG.JSON`` could not be read."""


@dataclass(frozen=True, slots=True)
class GrentonObject:
    """One object declared in ``om.lua``."""

    id: str
    """The Lua variable, e.g. ``DOU0001``; what ``fetchValues`` and calls use."""
    cls: int
    """Object class; compare with ``ObjectClass``. Unknown classes are kept."""
    name: str | None
    """From the ``-- NAME_IO|NAME_PERIPHERY|NAME_CLU`` comment, if any."""
    module: int | None = None
    """Serial of the module the object lives on; ``None`` for virtual objects."""
    channel: int | None = None
    """Channel on that module; ``None`` for virtual objects."""

    @property
    def features(self) -> tuple[int, ...]:
        """Feature indices the integration reads; empty if out of scope."""
        return READ_FEATURES.get(self.cls, ())


@dataclass(frozen=True, slots=True)
class TfbusDevice:
    """One entry of ``CONFIG.JSON``'s ``tfbusDevices``."""

    serial: int
    hw_type: int
    hw_version: int | None
    fw_version: str | None


@dataclass(frozen=True, slots=True)
class CluConfig:
    """``CONFIG.JSON``: the CLU itself and its TF-bus modules."""

    serial: int
    hw_type: int | None
    hw_version: int | None
    fw_version: str | None
    tfbus: dict[int, TfbusDevice]
    """By serial."""


@dataclass(frozen=True, slots=True)
class Module:
    """A hardware module declared in ``om.lua`` (``mm_<serial> = OBJECT:new(2, …)``).

    ``tfbus`` is its ``CONFIG.JSON`` entry, ``None`` when it has none (1-Wire
    sensors, or a module missing from the bus).
    """

    serial: int
    hw_type: int
    tfbus: TfbusDevice | None = None

    @property
    def model(self) -> str:
        return MODULE_MODELS.get(self.hw_type, f"Module 0x{self.hw_type:02X}")

    @property
    def is_analog(self) -> bool:
        return self.hw_type == HW_ANALOG_IO

    @property
    def fw_version(self) -> str | None:
        return self.tfbus.fw_version if self.tfbus else None

    @property
    def hw_version(self) -> int | None:
        return self.tfbus.hw_version if self.tfbus else None


@dataclass(frozen=True, slots=True)
class OmLua:
    """What ``om.lua`` declares: objects by id, modules by serial."""

    objects: dict[str, GrentonObject]
    modules: dict[int, Module]


@dataclass(frozen=True, slots=True)
class Project:
    """Everything discovered about one CLU."""

    clu: CluConfig
    objects: dict[str, GrentonObject]
    """By object id, in ``om.lua`` order."""
    modules: dict[int, Module]
    """By serial, each joined to its ``tfbusDevices`` entry."""

    def of_class(self, *classes: int) -> Iterator[GrentonObject]:
        """Objects of the given classes, in ``om.lua`` order."""
        return (o for o in self.objects.values() if o.cls in classes)

    def module_of(self, obj: GrentonObject) -> Module | None:
        return None if obj.module is None else self.modules.get(obj.module)


# --- om.lua -------------------------------------------------------------------

# `<ident> = OBJECT:new(<args>)`, anywhere whitespace may vary. Lines starting
# with `--` (e.g. `-- REMOVED ...`) never match.
_CONSTRUCTOR = re.compile(
    r"^\s*([A-Za-z_]\w*)\s*=\s*OBJECT\s*:\s*new\s*\(([^)]*)\)", re.ASCII
)
_NAME = re.compile(
    r"^\s*--\s*NAME_(?:IO|PERIPHERY|CLU)[ \t]+([^=]*?)\s*=\s*([A-Za-z_]\w*)\s*$"
)
_MODULE_VAR = re.compile(r"^mm_(\d+)$")


def parse_om_lua(text: str | bytes) -> OmLua:
    """Parse ``om.lua``. Raises ``ObjectsParseError`` if it declares nothing."""
    if isinstance(text, bytes):
        text = text.decode("utf-8", "replace")
    lines = text.splitlines()

    modules: dict[int, Module] = {}
    module_vars: dict[str, int] = {}
    declared: dict[str, tuple[int, str | None, int | None]] = {}
    names: dict[str, str] = {}

    for line in lines:
        if match := _NAME.match(line):
            names[match.group(2)] = match.group(1)
            continue
        match = _CONSTRUCTOR.match(line)
        if match is None:
            continue
        var = match.group(1)
        args = [a.strip() for a in match.group(2).split(",")]
        try:
            cls = _lua_int(args[0])
        except ValueError:
            continue
        if cls == ObjectClass.MODULE:
            if len(args) < 3:
                continue
            try:
                serial, hw_type = int(args[1], 16), int(args[2], 16)
            except ValueError:
                continue
            modules[serial] = Module(serial=serial, hw_type=hw_type)
            module_vars[var] = serial
            continue
        if len(args) == 4 and _MODULE_VAR.match(args[1]):
            try:
                channel = _lua_int(args[2])
            except ValueError:
                continue
            declared[var] = (cls, args[1], channel)
        else:
            declared[var] = (cls, None, None)

    objects: dict[str, GrentonObject] = {}
    for obj_id, (cls, var, channel) in declared.items():
        module = None
        if var is not None:
            module = module_vars.get(var)
            if module is None and (m := _MODULE_VAR.match(var)):
                module = int(m.group(1))
        objects[obj_id] = GrentonObject(
            id=obj_id, cls=cls, name=names.get(obj_id), module=module, channel=channel
        )

    if not objects and not modules:
        raise ObjectsParseError("om.lua declares no objects")
    return OmLua(objects=objects, modules=modules)


def _lua_int(text: str) -> int:
    """A Lua integer literal: decimal, or hex with ``0x``."""
    return int(text, 16) if text[:2].lower() == "0x" else int(text)


# --- CONFIG.JSON --------------------------------------------------------------


def parse_config(text: str | bytes) -> CluConfig:
    """Parse ``CONFIG.JSON``. Raises ``ObjectsParseError`` if it is unusable."""
    if isinstance(text, bytes):
        text = text.decode("utf-8-sig", "replace")
    try:
        data = json.loads(text.lstrip("\ufeff"))
        if not isinstance(data, dict):
            raise TypeError("not a JSON object")
        serial = int(data["sn"])
    except (ValueError, KeyError, TypeError) as err:
        raise ObjectsParseError(f"bad CONFIG.JSON: {err}") from err

    tfbus: dict[int, TfbusDevice] = {}
    for entry in data.get("tfbusDevices") or []:
        if not isinstance(entry, dict):
            continue
        try:
            device = TfbusDevice(
                serial=int(entry["sn"]),
                hw_type=int(entry["hwType"]),
                hw_version=_opt_int(entry.get("hwVer")),
                fw_version=_opt_str(entry.get("fwVer")),
            )
        except (KeyError, TypeError, ValueError):
            continue
        tfbus[device.serial] = device

    return CluConfig(
        serial=serial,
        hw_type=_opt_int(data.get("hwType")),
        hw_version=_opt_int(data.get("hwVer")),
        fw_version=_opt_str(data.get("fwVer")),
        tfbus=tfbus,
    )


def _opt_int(value: Any) -> int | None:
    try:
        return None if value is None else int(value)
    except (TypeError, ValueError):
        return None


def _opt_str(value: Any) -> str | None:
    return None if value is None else str(value)


# --- Both ---------------------------------------------------------------------


def parse_project(om_lua: str | bytes, config_json: str | bytes) -> Project:
    """Parse both files and join each module to its ``tfbusDevices`` entry."""
    om = parse_om_lua(om_lua)
    clu = parse_config(config_json)
    modules = {
        serial: Module(serial=serial, hw_type=m.hw_type, tfbus=clu.tfbus.get(serial))
        for serial, m in om.modules.items()
    }
    return Project(clu=clu, objects=om.objects, modules=modules)

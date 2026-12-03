"""Read-only check that a release kept every Grenton entity's identity and history.

Run through ``bash scripts/verify_deploy.sh``, which runs this file on Hades in
a throwaway container from the Home Assistant image, with Home Assistant's
config directory mounted read-only at ``/config`` and a snapshot directory
mounted read-write at ``/out``. Standard library only.

    verify_deploy.py snapshot <name>          before a release
    verify_deploy.py verify --snapshot <name> after it (>= 2 min after start)
    verify_deploy.py rates                    recorder write rate per entity

``snapshot`` records, for every ``grenton`` entity in the entity registry, its
domain, entity_id, friendly name and units (from the latest recorder state, the
registry and ``statistics_meta``) into ``/out/<name>.json``. That file holds
house data and must never leave the host.

``verify`` lists every ``grenton`` entity with its latest recorder state and
fails (exit 1) if, compared with the snapshot:

- a unique ID is missing, or now belongs to another domain;
- an entity_id or friendly name differs;
- a unit differs (state attribute or registry; ``statistics_meta`` when both
  sides have one);
- an entity has been ``unavailable`` at any time from two minutes after Home
  Assistant started (the open recorder run) until now, or has no state
  recorded since the start.

Entities disabled in the registry (``disabled_by`` set, such as the
disabled-by-default diagnostics) record no state: they are listed as
``(disabled)`` and skip the last check (state), while the identity and unit
checks still apply. Unique IDs not in the snapshot are listed as new, not
failures. ``unknown`` states are warnings. Running ``verify`` less than two
minutes after the start exits 2 without a verdict.

``rates`` prints, for every ``grenton`` entity, the state rows the recorder
wrote from two minutes after Home Assistant started until now, per minute,
busiest first (exits 2 within those two minutes).

Everything is read-only: the recorder database is opened with ``mode=ro``.
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

CONFIG = Path("/config")
OUT = Path("/out")
REGISTRY = CONFIG / ".storage" / "core.entity_registry"
DATABASE = CONFIG / "home-assistant_v2.db"
PLATFORM = "grenton"
GRACE = 120.0
"""Seconds after Home Assistant's start during which unavailability is allowed."""
NAME = re.compile(r"^[A-Za-z0-9._-]+$")

EXIT_OK, EXIT_FAILED, EXIT_NOT_YET = 0, 1, 2


def registry_entries() -> dict[str, dict[str, Any]]:
    """Return the registry's ``grenton`` entries by unique ID."""
    data = json.loads(REGISTRY.read_text())["data"]["entities"]
    return {str(e["unique_id"]): e for e in data if e.get("platform") == PLATFORM}


def connect() -> sqlite3.Connection:
    return sqlite3.connect(f"file:{DATABASE}?mode=ro", uri=True)


def latest_state(db: sqlite3.Connection, entity_id: str) -> dict[str, Any] | None:
    row = db.execute(
        """
        SELECT s.state, s.last_updated_ts, a.shared_attrs
        FROM states s
        JOIN states_meta m ON m.metadata_id = s.metadata_id
        LEFT JOIN state_attributes a ON a.attributes_id = s.attributes_id
        WHERE m.entity_id = ?
        ORDER BY s.last_updated_ts DESC
        LIMIT 1
        """,
        (entity_id,),
    ).fetchone()
    if row is None:
        return None
    attrs = json.loads(row[2]) if row[2] else {}
    return {"state": row[0], "updated": row[1], "attrs": attrs}


def states_since(db: sqlite3.Connection, entity_id: str, since: float) -> list[str]:
    """States in force from ``since`` until now: the one at ``since`` and later."""
    before = db.execute(
        """
        SELECT s.state FROM states s
        JOIN states_meta m ON m.metadata_id = s.metadata_id
        WHERE m.entity_id = ? AND s.last_updated_ts < ?
        ORDER BY s.last_updated_ts DESC LIMIT 1
        """,
        (entity_id, since),
    ).fetchall()
    after = db.execute(
        """
        SELECT s.state FROM states s
        JOIN states_meta m ON m.metadata_id = s.metadata_id
        WHERE m.entity_id = ? AND s.last_updated_ts >= ?
        ORDER BY s.last_updated_ts
        """,
        (entity_id, since),
    ).fetchall()
    return [r[0] for r in before + after]


def stats_unit(db: sqlite3.Connection, entity_id: str) -> str | None:
    row = db.execute(
        "SELECT unit_of_measurement FROM statistics_meta WHERE statistic_id = ?",
        (entity_id,),
    ).fetchone()
    return row[0] if row else None


def ha_start(db: sqlite3.Connection) -> float:
    """Unix time of the current recorder run's start (Home Assistant's start)."""
    row = (
        db.execute(
            'SELECT start FROM recorder_runs WHERE "end" IS NULL '
            "ORDER BY run_id DESC LIMIT 1"
        ).fetchone()
        or db.execute(
            "SELECT start FROM recorder_runs ORDER BY run_id DESC LIMIT 1"
        ).fetchone()
    )
    start = datetime.fromisoformat(str(row[0]))
    if start.tzinfo is None:
        start = start.replace(tzinfo=UTC)
    return start.timestamp()


def rows_since(db: sqlite3.Connection, entity_id: str, since: float) -> int:
    """Number of state rows recorded for ``entity_id`` from ``since`` on."""
    row = db.execute(
        """
        SELECT COUNT(*) FROM states s
        JOIN states_meta m ON m.metadata_id = s.metadata_id
        WHERE m.entity_id = ? AND s.last_updated_ts >= ?
        """,
        (entity_id, since),
    ).fetchone()
    return int(row[0])


def describe(db: sqlite3.Connection, entry: dict[str, Any]) -> dict[str, Any]:
    entity_id = entry["entity_id"]
    state = latest_state(db, entity_id)
    attrs = state["attrs"] if state else {}
    return {
        "domain": entity_id.split(".", 1)[0],
        "entity_id": entity_id,
        "friendly_name": attrs.get("friendly_name"),
        "unit_state": attrs.get("unit_of_measurement"),
        "unit_registry": entry.get("unit_of_measurement"),
        "unit_stats": stats_unit(db, entity_id),
    }


def snapshot_path(name: str) -> Path:
    if not NAME.match(name):
        raise SystemExit(f"bad snapshot name {name!r}")
    return OUT / f"{name}.json"


def cmd_snapshot(name: str) -> int:
    path = snapshot_path(name)
    entries = registry_entries()
    with connect() as db:
        snap = {uid: describe(db, e) for uid, e in sorted(entries.items())}
    path.write_text(json.dumps(snap, indent=1, ensure_ascii=False))
    print(f"snapshot: {len(snap)} {PLATFORM} entities written to {path.name}")
    return EXIT_OK


def cmd_verify(name: str) -> int:
    path = snapshot_path(name)
    snap: dict[str, dict[str, Any]] = json.loads(path.read_text())
    entries = registry_entries()
    now = time.time()
    failures: list[str] = []
    warnings: list[str] = []
    disabled: list[str] = []

    with connect() as db:
        start = ha_start(db)
        if now < start + GRACE:
            wait = start + GRACE - now
            print(
                f"too early: Home Assistant started {now - start:.0f} s ago; "
                f"run again in {wait:.0f} s"
            )
            return EXIT_NOT_YET
        started = datetime.fromtimestamp(start, UTC).isoformat(timespec="seconds")
        print(f"Home Assistant started {started} ({(now - start) / 60:.1f} min ago)")
        print(f"{'unique_id':<14} {'entity_id':<48} {'state':<14} age")

        for uid in sorted(entries):
            entity_id = entries[uid]["entity_id"]
            tag = "" if uid in snap else "  NEW"
            if entries[uid].get("disabled_by"):
                # A disabled entity records no state: check its identity only.
                print(f"{uid:<14} {entity_id:<48} {'(disabled)':<14}{tag}")
                disabled.append(uid)
            else:
                state = latest_state(db, entity_id)
                if state is None:
                    print(f"{uid:<14} {entity_id:<48} {'(no state)':<14}")
                    failures.append(f"{uid}: no recorded state")
                    continue
                age = now - state["updated"]
                print(
                    f"{uid:<14} {entity_id:<48} {state['state']:<14} {age:>7.0f} s{tag}"
                )

                if state["updated"] < start:
                    failures.append(f"{uid}: no state recorded since the start")
                seen = states_since(db, entity_id, start + GRACE)
                if "unavailable" in seen:
                    failures.append(
                        f"{uid}: unavailable more than {GRACE:.0f} s after the start"
                    )
                elif state["state"] == "unknown":
                    warnings.append(f"{uid}: state is unknown")

            if uid not in snap:
                continue
            before, after = snap[uid], describe(db, entries[uid])
            for key in ("domain", "entity_id", "friendly_name"):
                if before[key] != after[key]:
                    failures.append(
                        f"{uid}: {key} changed {before[key]!r} -> {after[key]!r}"
                    )
            for key in ("unit_state", "unit_registry"):
                if before[key] != after[key]:
                    failures.append(
                        f"{uid}: {key} changed {before[key]!r} -> {after[key]!r}"
                    )
            b, a = before["unit_stats"], after["unit_stats"]
            if b is not None and a is not None and b != a:
                failures.append(f"{uid}: statistics unit changed {b!r} -> {a!r}")

    for uid in sorted(set(snap) - set(entries)):
        failures.append(f"{uid}: missing from the registry ({snap[uid]['entity_id']})")

    new = sorted(set(entries) - set(snap))
    print(
        f"\n{len(entries)} entities: {len(snap)} in snapshot {name!r}, "
        f"{len(new)} new, {len(disabled)} disabled"
    )
    for line in warnings:
        print(f"WARN {line}")
    for line in failures:
        print(f"FAIL {line}")
    print("FAILED" if failures else "PASSED")
    return EXIT_FAILED if failures else EXIT_OK


def cmd_rates() -> int:
    entries = registry_entries()
    now = time.time()
    with connect() as db:
        start = ha_start(db)
        since = start + GRACE
        if now < since:
            print(
                f"too early: Home Assistant started {now - start:.0f} s ago; "
                f"run again in {since - now:.0f} s"
            )
            return EXIT_NOT_YET
        minutes = (now - since) / 60
        counts = {
            uid: rows_since(db, e["entity_id"], since) for uid, e in entries.items()
        }
    started = datetime.fromtimestamp(start, UTC).isoformat(timespec="seconds")
    print(
        f"Home Assistant started {started}; counting rows over the last "
        f"{minutes:.1f} min (from {GRACE:.0f} s after the start)"
    )
    print(f"{'unique_id':<14} {'entity_id':<48} {'rows':>6} {'rows/min':>9}")
    for uid in sorted(counts, key=lambda u: (-counts[u], u)):
        rate = counts[uid] / minutes if minutes else 0.0
        print(
            f"{uid:<14} {entries[uid]['entity_id']:<48} {counts[uid]:>6} {rate:>9.1f}"
        )
    total = sum(counts.values())
    rate = total / minutes if minutes else 0.0
    print(f"\n{len(counts)} entities, {total} rows, {rate:.1f} rows/min in all")
    return EXIT_OK


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="verify_deploy.py")
    sub = parser.add_subparsers(dest="command", required=True)
    snap = sub.add_parser("snapshot", help="record entities before a release")
    snap.add_argument("name")
    ver = sub.add_parser("verify", help="compare entities with a snapshot")
    ver.add_argument("--snapshot", required=True)
    sub.add_parser("rates", help="recorder state rows per minute per entity")
    args = parser.parse_args(argv)
    if args.command == "snapshot":
        return cmd_snapshot(args.name)
    if args.command == "rates":
        return cmd_rates()
    return cmd_verify(args.snapshot)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

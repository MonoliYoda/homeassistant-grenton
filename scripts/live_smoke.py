"""Read-only smoke check of the protocol layer against the real CLU.

Run through ``bash scripts/live.sh``, which copies the protocol modules into a
throwaway ``grenton`` package next to this file and runs it on Hades in a
container from the Home Assistant image, with Home Assistant's ``.storage``
mounted read-only at ``/storage``.

It never calls ``set`` or ``execute``. The only state it creates on the CLU is
one ``clientRegister`` subscription, destroyed before it exits. It prints
counts only: no object IDs, names, values, addresses or keys. Errors are
reported by exception type alone, because client error messages quote the
Lua call (object IDs) and the CLU address.

Exit code 0 means every step passed.
"""

from __future__ import annotations

import asyncio
import json
import secrets
import sys
import time
from collections import Counter
from pathlib import Path

from grenton.client import GrentonClient
from grenton.objects import (
    CONFIG_JSON_PATH,
    IN_SCOPE_CLASSES,
    OM_LUA_PATH,
    parse_project,
)
from grenton.protocol import GrentonCipher, Pair, fetch_values_call
from grenton.tftp import read_clu_file

STORAGE = Path("/storage/core.config_entries")


def _entry() -> dict[str, str]:
    entries = json.loads(STORAGE.read_text())["data"]["entries"]
    return next(e for e in entries if e["domain"] == "grenton")["data"]


class Smoke:
    def __init__(self) -> None:
        self.failed = 0

    def check(self, label: str, ok: bool, detail: str = "") -> bool:
        print(f"{'PASS' if ok else 'FAIL'}  {label}{': ' + detail if detail else ''}")
        if not ok:
            self.failed += 1
        return ok

    def error(self, label: str, err: BaseException) -> None:
        self.check(label, False, type(err).__name__)


async def run(smoke: Smoke) -> None:
    data = _entry()
    cipher = GrentonCipher.from_base64(data["encryption_key"], data["init_vector"])
    async with GrentonClient(data["host"], cipher) as client:
        try:
            await client.check_alive()
            smoke.check("checkAlive", True)
        except Exception as err:
            smoke.error("checkAlive", err)
            return

        files: dict[str, bytes] = {}
        for path in (OM_LUA_PATH, CONFIG_JSON_PATH):
            label = f"TFTP {path.split(chr(92))[-1]}"
            try:
                files[path] = await read_clu_file(client, path)
                smoke.check(label, True, f"{len(files[path])} bytes")
            except Exception as err:
                smoke.error(label, err)
        if len(files) < 2:
            return

        try:
            project = parse_project(files[OM_LUA_PATH], files[CONFIG_JSON_PATH])
        except Exception as err:
            smoke.error("parse", err)
            return
        classes = Counter(o.cls for o in project.objects.values())
        smoke.check(
            "objects per class",
            bool(project.objects),
            ", ".join(f"{c}:{n}" for c, n in sorted(classes.items())),
        )
        unnamed = sum(o.name is None for o in project.objects.values())
        smoke.check("objects without a NAME comment", True, str(unnamed))
        on_bus = sum(m.tfbus is not None for m in project.modules.values())
        models = Counter(m.model for m in project.modules.values())
        smoke.check(
            "modules",
            bool(project.modules),
            f"{len(project.modules)} ({on_bus} on the TF-bus, "
            f"{len(project.clu.tfbus)} in CONFIG.JSON); "
            + ", ".join(f"{m}:{n}" for m, n in sorted(models.items())),
        )
        orphans = sum(
            o.module is not None and o.module not in project.modules
            for o in project.objects.values()
        )
        smoke.check("objects on undeclared modules", orphans == 0, str(orphans))

        pairs: list[Pair] = [
            (o.id, f)
            for o in project.objects.values()
            if o.cls in IN_SCOPE_CLASSES
            for f in o.features
        ]
        classes_of = {o.id: o.cls for o in project.objects.values()}
        fetch_chunks = client.chunk(pairs, fetch_values_call)
        started = time.monotonic()
        try:
            values = await client.fetch_values(pairs)
        except Exception as err:
            smoke.error("fetchValues", err)
            return
        elapsed = (time.monotonic() - started) * 1000
        smoke.check(
            "fetchValues of every in-scope feature",
            len(values) == len(pairs),
            f"{len(pairs)} pairs in {len(fetch_chunks)} chunks, {elapsed:.0f} ms",
        )
        if len(values) != len(pairs):
            return
        nils = Counter(
            classes_of[oid]
            for (oid, _), v in zip(pairs, values, strict=True)
            if v is None
        )
        smoke.check(
            "nil values by class",
            True,
            ", ".join(f"{c}:{n}" for c, n in sorted(nils.items())) or "none",
        )

        chunks = client.chunk_for_register(pairs)
        chunk = chunks[0]
        cookie = secrets.randbelow(2**31 - 1) + 1
        registered = False
        try:
            current = await client.client_register(cookie, chunk)
            registered = True
            smoke.check(
                "clientRegister",
                len(current) == len(chunk),
                f"{len(chunk)} pairs in the first of {len(chunks)} chunks",
            )
        except Exception as err:
            smoke.error("clientRegister", err)
        finally:
            try:
                await client.client_destroy(cookie)
                smoke.check("clientDestroy", True)
            except Exception as err:
                # Not fatal if nothing was registered; the CLU stays silent.
                if registered:
                    smoke.error("clientDestroy", err)


def main() -> int:
    smoke = Smoke()
    try:
        asyncio.run(run(smoke))
    except Exception as err:
        smoke.error("run", err)
    print("smoke: PASS" if smoke.failed == 0 else f"smoke: FAIL ({smoke.failed})")
    return 0 if smoke.failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())

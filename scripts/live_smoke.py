"""Read-only smoke check of the protocol layer against the real CLU.

Run through ``bash scripts/live.sh``, which copies the protocol modules into a
throwaway ``grenton`` package next to this file and runs it on Hades in a
container from the Home Assistant image, with Home Assistant's ``.storage``
mounted read-only at ``/storage``.

It never calls ``set`` or ``execute``. The only state it creates on the CLU is
two ``clientRegister`` subscriptions, one after the other, each destroyed
before the next step. The second is watched for about 80 s to prove that a
renewal with the same cookie keeps pushes coming past the CLU's 60 s lapse
without starting a second stream; it includes the CLU's clock (feature 13 of
the CLU object, Unix time), so it pushes once a second. It prints counts and
timings only: no object IDs, names, values, addresses or keys. Errors are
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
from itertools import pairwise
from pathlib import Path

from grenton.client import GrentonClient
from grenton.objects import (
    CONFIG_JSON_PATH,
    IN_SCOPE_CLASSES,
    OM_LUA_PATH,
    ObjectClass,
    Project,
    parse_project,
)
from grenton.protocol import GrentonCipher, Pair, fetch_values_call
from grenton.tftp import read_clu_file

STORAGE = Path("/storage/core.config_entries")

CLU_CLOCK = 13
"""Feature of the CLU object holding its Unix time; changes every second."""
LAPSE = 60.0
"""Seconds after which the CLU drops a subscription that is not renewed."""
RENEW_AT = 30.0
WATCH_FOR = 75.0
AFTER_DESTROY = 3.0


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

        await watch_push(smoke, client, project, pairs)


async def watch_push(
    smoke: Smoke, client: GrentonClient, project: Project, pairs: list[Pair]
) -> None:
    """Register one chunk, renew it once with the same cookie, watch, destroy."""
    clu = next(project.of_class(ObjectClass.CLU), None)
    if not smoke.check("CLU object in om.lua", clu is not None):
        return
    clock: Pair = (clu.id, CLU_CLOCK)
    try:
        first = (await client.fetch_values([clock]))[0]
        await asyncio.sleep(1.5)
        second = (await client.fetch_values([clock]))[0]
    except Exception as err:
        smoke.error("CLU clock", err)
        return
    ticking = isinstance(first, int | float) and isinstance(second, int | float)
    if not smoke.check("CLU clock ticks", ticking and second > first):
        return

    chunk = client.chunk_for_register([clock, *pairs])[0]
    cookie = secrets.randbelow(2**31 - 1) + 1
    pushes: list[float] = []
    bad_length = 0
    strays = 0

    def on_push(push_cookie: int, values: list[object]) -> None:
        nonlocal bad_length, strays
        if push_cookie != cookie:
            strays += 1
            return
        pushes.append(time.monotonic())
        if len(values) != len(chunk):
            bad_length += 1

    client.on_push = on_push
    started = time.monotonic()
    destroyed: float | None = None
    try:
        try:
            await client.client_register(cookie, chunk)
        except Exception as err:
            smoke.error("push: clientRegister", err)
            return
        await asyncio.sleep(max(0.0, started + RENEW_AT - time.monotonic()))
        renewed = time.monotonic()
        try:
            current = await client.client_register(cookie, chunk)
            smoke.check(
                "push: renewal with the same cookie",
                len(current) == len(chunk),
                f"at {renewed - started:.1f} s, {len(chunk)} pairs",
            )
        except Exception as err:
            smoke.error("push: renewal", err)
            return
        await asyncio.sleep(max(0.0, started + WATCH_FOR - time.monotonic()))
    finally:
        try:
            await client.client_destroy(cookie)
            destroyed = time.monotonic()
        except Exception as err:
            smoke.error("push: clientDestroy", err)
        await asyncio.sleep(AFTER_DESTROY)
        client.on_push = None

    def rate(start: float, end: float) -> float:
        n = sum(start <= t < end for t in pushes)
        return n / (end - start)

    times = [t - started for t in pushes]
    gaps = [b - a for a, b in pairwise(pushes)]
    smoke.check(
        "push: pushes arrive",
        len(times) >= RENEW_AT / 2,
        f"{len(times)} in {WATCH_FOR:.0f} s, max gap {max(gaps, default=0):.1f} s",
    )
    past_lapse = [t for t in times if t > LAPSE + 2]
    smoke.check(
        "push: pushes continue past the 60 s lapse",
        len(past_lapse) >= (WATCH_FOR - LAPSE - 2) / 2,
        f"{len(past_lapse)} after {LAPSE + 2:.0f} s, last at "
        f"{max(times, default=0):.1f} s",
    )
    before = rate(started + 2, renewed)
    after = rate(renewed + 2, started + WATCH_FOR)
    smoke.check(
        "push: no duplicate stream after renewal",
        0 < after <= 1.5 and after <= before * 1.5,
        f"{before:.2f}/s before, {after:.2f}/s after",
    )
    smoke.check("push: every push carries the whole chunk", bad_length == 0)
    if destroyed is not None:
        late = sum(t > destroyed + 1.0 for t in pushes)
        smoke.check("push: pushes stop after clientDestroy", late == 0, str(late))
    smoke.check("push: pushes for other cookies", True, str(strays))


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

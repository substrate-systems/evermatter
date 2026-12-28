set -u
cd "$W" || exit 1
PY="$W/.venv/bin/python"
if [ -e /proc/sys/kernel/apparmor_restrict_unprivileged_userns ]; then sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0; fi
M=native/read-engine/Cargo.toml
RELEASE="$W/native/read-engine/target/release/evermatter-read"
export PYTHONPATH="$W/src:$W/tests:$W/native"
stage() { echo "== $(date +%H:%M:%S) $*"; }

stage "the engine"
cargo build --release --locked --manifest-path $M 2>&1 | tail -1
[ -x "$RELEASE" ] || { echo "STOP: no engine"; exit 3; }
export EVERMATTER_READ_ENGINE_BINARY="$RELEASE"

# Every process of the service loads this file when it starts. The product code stays as it is, but for the pause between
# two comparisons. It writes down what a comparison saw, and when the worker wrote the row of a recall.
cat > "$T/door_probe.py" <<'PROBE'
import json, os, pathlib, sqlite3, sys, time
from contextlib import closing

OUT = pathlib.Path(__file__).with_name("door-probe.jsonl")


def told(**line):
    with OUT.open("a") as out:
        out.write(json.dumps({"at": round(time.time(), 3), **line}, default=repr) + "\n")


if "PROBE" in os.environ:
    from evermatter import read_door_shadow, served_context

    if "evermatter.read_door_process" in sys.orig_argv:
        verify, compare = served_context.comparison_receipt, read_door_shadow.compare

        def comparison_receipt(root, identifier, evidence, *, attempt=None):
            found = verify(root, identifier, evidence, attempt=attempt)
            if attempt is None or attempt.shadow:
                return found
            waited, began = None, time.monotonic()
            if not found:
                while time.monotonic() - began < 3 and not verify(root, identifier, evidence, attempt=attempt):
                    time.sleep(0.01)
                if verify(root, identifier, evidence, attempt=attempt):
                    waited = round((time.monotonic() - began) * 1000)
            told(what="engine_receipt", id=identifier, found=found, came_after_ms=waited)
            return found

        def compared(worker, door, *args, **how):
            verdict = compare(worker, door, *args, **how)
            line = {"what": "compared", "verdict": verdict.verdict, "classes": verdict.classes}
            if verdict.verdict not in ("same", "store_moved"):
                rest = how.get("rest", False)
                line["worker"], line["engine"] = (
                    read_door_shadow.Answer.read(side, rest=rest).result for side in (worker, door))
                line["marks"] = args[0] if args else None
            told(**line)
            return verdict

        served_context.comparison_receipt, read_door_shadow.compare = comparison_receipt, compared
    else:
        from evermatter import read_door_ingress

        read_door_ingress.SAMPLE_PAUSE = 0.5
        record = served_context.record

        def recorded(root, **row):
            began = time.monotonic()
            result = record(root, **row)
            told(what="row", id=row["identifier"], written=result is not None, ms=round((time.monotonic() - began) * 1000))
            return result

        served_context.record = recorded
PROBE

cat > native/test_probe_recall_samples.py <<'TEST'
"""How the served recalls of a service that has just started compare with the worker's own. A probe, not a test of the suite."""

import collections
import json
import os
import pathlib
import shutil
import subprocess
import sys
import time

import pytest
import test_read_door_recall as base
import test_read_door_service as pages
from test_read_door_recall import built_engine, coordinator_url, engine, places, release, runtime_dir, service, vault_root  # noqa: F401

pytestmark = pytest.mark.timeout(3300, method="signal")


def paths(mine, its, at="$"):
    """Each place where two replies differ, with both values."""
    if isinstance(mine, dict) and isinstance(its, dict):
        for name in sorted({*mine, *its}):
            yield from paths(mine.get(name, "<none>"), its.get(name, "<none>"), f"{at}.{name}")
    elif isinstance(mine, list) and isinstance(its, list) and len(mine) == len(its):
        for number, pair in enumerate(zip(mine, its, strict=True)):
            yield from paths(*pair, f"{at}[{number}]")
    elif mine != its:
        yield f"{at}: worker {json.dumps(mine)[:260]} | engine {json.dumps(its)[:260]}"


def test_probe(service):  # noqa: F811
    packages = next(service.python.parents[1].glob("lib/python*/site-packages"))
    shutil.copy(os.environ["PROBE_FILE"], packages / "door_probe.py")
    (packages / "zz_door_probe.pth").write_text("import door_probe\n")
    out = packages / "door-probe.jsonl"
    service.environment["PROBE"] = "1"
    seen, totals = 0, collections.Counter()
    for number in range(int(os.environ["PROBE_ROUNDS"])):
        kind = ("quiet", "busy", "saves", "busy saves")[number % 4]
        burners = [subprocess.Popen([sys.executable, "-c", "while True: pass"])
                   for _ in range(2 * (os.cpu_count() or 2) if "busy" in kind else 0)]
        try:
            service.stop()
            service.running(**base.ON)
            began, asked = time.monotonic(), 0
            while time.monotonic() - began < float(os.environ["PROBE_SECONDS"]):
                for name, (way, call) in base.recalls(service).items():
                    if way == "served":
                        call()
                        asked += 1
                if "saves" in kind:
                    pages.created(service, f"Mooring note {number} {asked}", "A line that nobody asks for #reliability")
            time.sleep(4)
        finally:
            for burner in burners:
                burner.kill()
        lines = out.read_text().splitlines() if out.exists() else []
        fresh, seen = [json.loads(line) for line in lines[seen:]], len(lines)
        verdicts = collections.Counter(line["verdict"] for line in fresh if line["what"] == "compared")
        receipts = [line for line in fresh if line["what"] == "engine_receipt"]
        rows = [line for line in fresh if line["what"] == "row"]
        late = [line["came_after_ms"] for line in receipts if not line["found"]]
        for verdict, count in verdicts.items():
            totals[kind, verdict] += count
        print(f"== round {number} {kind}: asked {asked}, passes {json.dumps(service.door()['ingress']['passes'])}")
        print("   verdicts", dict(verdicts), "| engine rows not there at the comparison:", len(late), "of", len(receipts),
              "came after ms", late, "| rows", len(rows), "not written", sum(not row["written"] for row in rows),
              "longest ms", max((row["ms"] for row in rows), default=None))
        for line in fresh:
            if line["what"] == "compared" and line["verdict"] not in ("same", "store_moved"):
                print("   --", line["verdict"], json.dumps(line["classes"]))
                for place in list(paths(line["worker"], line["engine"]))[:14]:
                    print("        ", place)
                print("         marks", [mark for mark in (line["marks"] or [[]])[0] if len(mark) < 60][:12])
        print("   shadow", json.dumps(service.shadow(base.COMMAND)["this_release"])[:1500], flush=True)
    print("== totals", {" / ".join(key): count for key, count in sorted(totals.items())})
TEST

stage "the served recalls after a start, compared"
PROBE_FILE="$T/door_probe.py" PROBE_ROUNDS=16 PROBE_SECONDS=45 timeout 3400 "$PY" -m pytest -q -s -rfE --tb=short -p conftest \
  native/test_probe_recall_samples.py > "$T/probe.txt" 2>&1; echo "probe: exit $?"
cut -c1-1700 "$T/probe.txt" | tail -1200

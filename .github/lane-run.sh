set -u
cd "$W" || exit 1
PY="$W/.venv/bin/python"
if [ -e /proc/sys/kernel/apparmor_restrict_unprivileged_userns ]; then sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0; fi
M=native/read-engine/Cargo.toml
RELEASE="$W/native/read-engine/target/release/evermatter-read"
export PYTHONPATH="$W/src:$W/tests:$W/native"
bad=""
stage() { echo "== $(date +%H:%M:%S) $*"; }
said() { echo "$1: exit $2"; [ "$2" = 0 ] || bad="$bad $1"; }
shown() { grep -E "^[0-9]+ (passed|failed)|^(FAILED|ERROR) |^=.*(passed|failed|error).*=$" "$1" | cut -c1-300; }
tests() {  # NAME SECONDS ARGS
  local name=$1 limit=$2; shift 2
  timeout "$limit" "$PY" -m pytest -q -rfE --tb=short "$@" > "$T/$name.txt" 2>&1; said "$name" $?
  shown "$T/$name.txt"; grep -E "^(E  |_____)" "$T/$name.txt" | cut -c1-900 | head -80
}
swap() {  # FILE OLD NEW: replace a text that is in the file once
  "$PY" - "$@" <<'SWAP'
import pathlib, sys
path, old, new = pathlib.Path(sys.argv[1]), sys.argv[2], sys.argv[3]
text = path.read_text()
assert text.count(old) == 1, (str(path), text.count(old))
path.write_text(text.replace(old, new))
SWAP
}
planted() {  # NAME FILE OLD NEW TESTS...: a mistake that these tests must find
  local name=$1 file=$2 old=$3 new=$4 code; shift 4
  cp "$file" "$T/before"
  if swap "$file" "$old" "$new"; then
    timeout 600 "$PY" -m pytest -q -rfE --tb=line "$@" > "$T/$name.txt" 2>&1; code=$?
    echo "planted $name: exit $code"; shown "$T/$name.txt"
    [ "$code" = 1 ] || bad="$bad planted-$name"
  else bad="$bad planted-$name"; fi
  cp "$T/before" "$file"
}
PARTS=tests/test_read_door_judge_parts.py ON=tests/test_read_door_on.py
ROWS="$PARTS::test_the_row_of_a_served_recall_is_waited_for_and_never_taken_for_granted"

stage "the Python tests of the door, the judge and the receipts"
tests python 1500 -n auto tests/test_read_door_*.py tests/test_recall_*.py $(grep -lE "served_context|reply_judge" tests/*.py | grep -v test_read_door_ | grep -v test_recall_)
stage "the guards of the repository"
tests guards 1200 -n auto $(grep '^tests/' tests/pr_guard_modules.txt)

stage "without the repair"
planted no-wait src/evermatter/served_context.py "until = time.monotonic() + (0 if attempt is None else DOOR_ROW_SECONDS)" "until = 0" "$ROWS"
planted short-write src/evermatter/read_door_control.py ", timeout=served_context.DOOR_INSERT_TIMEOUT_SECONDS)" ")" \
  "$PARTS::test_the_row_of_a_served_recall_outlasts_another_writer_of_the_file"
stage "planted mistakes in the judge"
planted a-row-that-never-came-passes src/evermatter/served_context.py "            return False
        time.sleep(" "            return True
        time.sleep(" "$ROWS"
planted a-wrong-row-passes src/evermatter/served_context.py "return witness == _receipt_mark(identifier, values, persisted=True)" "return True" "$ROWS"
planted stale-needs-no-reason src/evermatter/read_door_shadow.py 'if moved and (notice or verdict in ("differs", WORKER_BEHIND)):' \
  'if (moved or "$.reply.map.stale:value" in classes) and (notice or verdict in ("differs", WORKER_BEHIND)):' "$ON" -k "calls_its_rows_older"
planted a-build-excuses-a-hidden-page src/evermatter/read_door_shadow.py "if not at_once and moved and not compared.independent_release:" "if moved:" \
  "$ON" -k "calls_its_rows_older"
planted the-count-of-the-whole-reply src/evermatter/read_door_shadow.py "if receipts[1]:  # only" "if False:  # only" \
  "$PARTS" -k "worker_could_not_write"

stage "the engine"
cargo build --release --locked --manifest-path $M 2>&1 | tail -1
[ -x "$RELEASE" ] || { echo "STOP: no engine"; exit 3; }
export EVERMATTER_READ_ENGINE_BINARY="$RELEASE"
RECALL=native/test_read_door_recall.py::test_a_recall_is_the_workers_reply_in_the_shadow_and_through_the_door
stage "the test that failed once"
tests recall 1500 -p conftest "$RECALL"
stage "an engine that calls its rows older in every reply"
cp native/read-engine/src/recall/map.rs "$T/map.rs"
if swap native/read-engine/src/recall/map.rs "(&recall.graph, recall.trail.is_some())" "(&recall.graph, true)" \
  && cargo build --release --locked --manifest-path $M 2>&1 | tail -1; then
  timeout 1500 "$PY" -m pytest -q -rfE --tb=short -p conftest "$RECALL" > "$T/planted.txt" 2>&1; code=$?
  echo "planted engine: exit $code"; shown "$T/planted.txt"; grep -E "^E  " "$T/planted.txt" | cut -c1-900 | head -12
  [ "$code" = 1 ] || bad="$bad planted-engine"
else bad="$bad planted-engine"; fi
cp "$T/map.rs" native/read-engine/src/recall/map.rs
cargo build --release --locked --manifest-path $M 2>&1 | tail -1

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
[ -z "$bad" ] || { echo "RED:$bad"; exit 1; }
echo GREEN

# Why does the worker's own copy of a served recall differ right after a start? Print both turn slices of each pair that differs.
set -u
cd "$W" || exit 1
export LOOK=/tmp/judge-look.jsonl; : > $LOOK
PY="$W/.venv/bin/python"; [ -x "$PY" ] || PY=$(command -v python)
if [ -e /proc/sys/kernel/apparmor_restrict_unprivileged_userns ]; then sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0; fi
cat > src/evermatter/_judge_look.py <<'PY'
import json
def look(event, **more):
    with open("/tmp/judge-look.jsonl", "a") as out:
        out.write(json.dumps({"event": event, **more}, default=str) + "\n")
def slices(value, found=None):
    """Each turn slice and each block of states that a reply holds, wherever it stands."""
    found = [] if found is None else found
    if isinstance(value, dict):
        for name, held in value.items():
            if name in ("turn_slice", "generation", "budget", "missing", "timings"):
                found.append({name: held})
            slices(held, found)
    elif isinstance(value, list):
        for held in value:
            slices(held, found)
    return found
PY
"$PY" - <<'PY'
from pathlib import Path
file = Path("src/evermatter/read_door_process.py"); text = file.read_text()
behind = "                if compared is not None:\n                    behind = "
assert text.count(behind) == 1
text = text.replace(behind, """                if command == read_door.RECALL or command == "activate_context":
                    from ._judge_look import look, slices
                    from .read_door_shadow import Answer
                    said = {"verdict": None if compared is None else compared.verdict, "classes": None if compared is None else compared.classes}
                    if compared is not None and compared.verdict not in ("same",) and worker is not None and worker.body:
                        try:
                            said["worker"] = slices(Answer.read(worker.body, rest=False).result)
                            said["engine"] = slices(Answer.read(self._body(reply), rest=False).result)
                            said["marks"] = marks
                        except Exception as error:
                            said["error"] = repr(error)
                    look("compared", **said)
""" + behind)
file.write_text(text)
PY
[ $? = 0 ] || exit 9
cat > native/test_probe_after_start.py <<'PY'
import time
import pytest
from test_read_door_recall import ON, places, recalls, release, runtime_dir, service, vault_root  # noqa: F401
from test_read_door_recall import built_engine, coordinator_url, engine  # noqa: F401
from evermatter._judge_look import look

pytestmark = pytest.mark.timeout(1500, method="signal")


def test_each_recall_right_after_a_start(service):  # noqa: F811
    for round in range(6):
        for name in ("a page", "every detail"):
            service.stop()
            service.process = None
            service.running(**ON)
            look("start", round=round, name=name)
            for _ in range(4):
                recalls(service)[name][1]()
                time.sleep(1.5)
PY
cargo build --release --locked --manifest-path native/read-engine/Cargo.toml 2>&1 | tail -2
export EVERMATTER_READ_ENGINE_BINARY="$W/native/read-engine/target/release/evermatter-read"
export PYTHONPATH="$W/src:$W/tests"
uv sync --frozen --extra embeddings-onnx 2>&1 | tail -1
echo "== after a start"; timeout 1100 "$PY" -m pytest -q -rf --tb=short -p conftest native/test_probe_after_start.py 2>&1 | tail -15 | cut -c1-400
for n in 1 2 3 4; do
  echo "== the red test, $n"; echo '{"event": "again"}' >> $LOOK
  timeout 400 "$PY" -m pytest -q -rf --tb=short -p conftest native/test_read_door_recall.py::test_a_recall_is_the_workers_reply_in_the_shadow_and_through_the_door 2>&1 | grep -E "passed|failed" | cut -c1-600
done
"$PY" - <<'PY'
import collections, json
rows = [json.loads(line) for line in open("/tmp/judge-look.jsonl")]
count = collections.Counter((row["event"], row.get("verdict"), str(row.get("classes"))) for row in rows)
for key, number in sorted(count.items(), key=str):
    print(number, *key)
seen = collections.Counter()
for row in rows:
    if row.get("verdict") in (None, "same"):
        continue
    seen[row["verdict"], str(row["classes"])] += 1
    if seen[row["verdict"], str(row["classes"])] <= 2:
        print(json.dumps(row)[:7000])
PY

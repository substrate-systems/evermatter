# The tests of two repairs of the read door's judge, the same tests without each repair, and the real engine right after a start.
set -u
cd "$W" || exit 1
PY="$W/.venv/bin/python"; [ -x "$PY" ] || PY=$(command -v python)
if [ -e /proc/sys/kernel/apparmor_restrict_unprivileged_userns ]; then sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0; fi

part() {  # part NAME SECONDS PYTEST-ARGS: the counts, and each red test with the first lines of its reason
  local name=$1 limit=$2 from=$SECONDS; shift 2
  timeout "$limit" "$PY" -m pytest -q -rfE --tb=short "$@" > /tmp/part.txt 2>&1
  echo "== $name: exit $? after $((SECONDS - from)) s"
  grep -E "^(FAILED|ERROR) |^[0-9]+ (passed|failed|skipped|error).* in " /tmp/part.txt | cut -c1-500
  grep -E "^(_{3,} .* _{3,}|E  )" /tmp/part.txt | cut -c1-240 | awk '/^___/ {n = 0} n++ < 6' | head -60
}

echo "== openspec"
. infra/tool-versions.env
node scripts/openspec_strict_gate.mjs -- npm exec --yes "@fission-ai/openspec@$OPENSPEC_VERSION" -- 2>&1 | tail -3; echo "openspec gate ${PIPESTATUS[0]}"

export PYTHONPATH="$W/src:$W/tests:$W/benchmarks:$W/native"
FIVE="a_right_engine_keeps_its_command_when_the_person or a_worker_that_has_just_started_does_not_take"
part "the five without an engine" 600 -p conftest native/test_review_H1.py -k "$FIVE"
part "judge and release step" 900 -n 4 --dist loadfile -o timeout=180 tests/test_read_door_recall.py tests/test_read_door_judge_parts.py tests/test_read_door_release_store.py
part "judge of all commands" 900 -n 4 --dist loadfile -o timeout=180 tests/test_read_door_shadow.py

echo "== the same without the repairs"
cp src/evermatter/read_door_release.py /tmp/release.py; cp src/evermatter/read_door_shadow.py /tmp/shadow.py
"$PY" - <<'PY'
from pathlib import Path
for name, old, new in (
    ("read_door_release", "        if not every and not ids:\n", "        if False:\n"),
    ("read_door_shadow", "(_with_quote_cost if rest else _with_detailed_quote_cost)(mine, quoted)", "_with_quote_cost(mine, quoted) if rest else quoted"),
):
    file = Path(f"src/evermatter/{name}.py"); text = file.read_text()
    assert text.count(old) == 1, name
    file.write_text(text.replace(old, new))
PY
part "RED EXPECTED: the five" 600 -p conftest native/test_review_H1.py -k "$FIVE"
part "RED EXPECTED: every detail" 300 tests/test_read_door_recall.py -k "every_detail_of_a_recall_over_mcp"
cp /tmp/release.py src/evermatter/read_door_release.py; cp /tmp/shadow.py src/evermatter/read_door_shadow.py
git diff --stat HEAD -- src | tail -1

echo "== the real engine"
cargo build --release --locked --manifest-path native/read-engine/Cargo.toml 2>&1 | tail -1
export EVERMATTER_READ_ENGINE_BINARY="$W/native/read-engine/target/release/evermatter-read"
uv sync --frozen --extra embeddings-onnx 2>&1 | tail -1
part "review tests of the door" 1200 -p conftest native/test_review_H1.py
part "recalls through the door" 1200 -p conftest native/test_read_door_recall.py

echo "== each recall right after a start, as it was counted"
cat > native/test_probe_after_start.py <<'PY'
import json
import time

import pytest
from test_read_door_recall import (  # noqa: F401
    COMMAND, ON, SHADOW, built_engine, coordinator_url, engine, places, recalls, release, runtime_dir, service, vault_root)

pytestmark = pytest.mark.timeout(1500, method="signal")


def test_each_recall_right_after_a_start(service):  # noqa: F811
    for number in range(10):
        for settings in (SHADOW, ON):
            service.stop()
            service.process = None
            service.running(**settings)
            for _ in range(3):
                recalls(service)["every detail" if number % 2 else "a page"][1]()
                time.sleep(1.5)
        found = service.shadow(COMMAND)
        print("counted", number, json.dumps({name: held for name, held in found.items()
                                              if isinstance(held, (int, dict)) and name != "handed_back"})[:1500])
PY
timeout 1100 "$PY" -m pytest -q -s --tb=short -p conftest native/test_probe_after_start.py > /tmp/probe.txt 2>&1; echo "probe: exit $?"
grep -E "^counted" /tmp/probe.txt | tail -2; grep -E "passed|failed|^E  " /tmp/probe.txt | tail -4 | cut -c1-600

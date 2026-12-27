# The tests of the read door's judge, the same tests without each of its repairs, and the real engine.
set -u
cd "$W" || exit 1
PY="$W/.venv/bin/python"; [ -x "$PY" ] || PY=$(command -v python)
if [ -e /proc/sys/kernel/apparmor_restrict_unprivileged_userns ]; then sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0; fi

part() {  # part NAME SECONDS PYTEST-ARGS: the counts, and each red test with the first lines of its reason
  local name=$1 limit=$2 from=$SECONDS; shift 2
  timeout "$limit" "$PY" -m pytest -q -rfE --tb=short "$@" > /tmp/part.txt 2>&1
  echo "== $name: exit $? after $((SECONDS - from)) s"
  grep -E "^(FAILED|ERROR) |^[0-9]+ (passed|failed|skipped|error).* in " /tmp/part.txt | cut -c1-400
  grep -E "^(_{3,} .* _{3,}|E  )" /tmp/part.txt | cut -c1-240 | awk '/^___/ {n = 0} n++ < 4' | head -40
}

echo "== openspec"
. infra/tool-versions.env
node scripts/openspec_strict_gate.mjs -- npm exec --yes "@fission-ai/openspec@$OPENSPEC_VERSION" -- 2>&1 | tail -3; echo "openspec gate ${PIPESTATUS[0]}"

export PYTHONPATH="$W/src:$W/tests:$W/benchmarks:$W/native"
part "judge, release step and vocabulary" 900 -n 4 --dist loadfile -o timeout=180 tests/test_read_door_recall.py \
  tests/test_read_door_judge_parts.py tests/test_read_door_release_store.py tests/test_vocabulary_delta.py tests/test_read_door_on.py \
  tests/test_read_door_serve.py tests/test_read_door_search.py tests/test_recall_reply_fits.py
part "judge of all commands" 900 -n 4 --dist loadfile -o timeout=180 tests/test_read_door_shadow.py

part "guards that read the repository" 600 tests/test_scaffold_no_leak.py tests/test_ci_reliability_contract.py tests/test_vault_store_table_registry.py

cat > /tmp/without.py <<'PY'
import sys
from pathlib import Path

CHANGES = {
    "vocabulary": (
        ("vocabulary_delta", "if read_door.asked_again() and read_door.VOCABULARY_REPLAY.get() is None:", "if False:"),
        ("read_door_recall", "        if attempt.vocabulary is None:\n", "        if attempt.vocabulary is None:\n            return True\n        if False:\n"),
        ("read_engine_recall_day", "attempt.vocabulary = told, attempt.shadow", "attempt.vocabulary = told, False"),
    ),
    "witness": (("read_door", 'AFTER_THE_TOOL = ("reporting_detail",)', "AFTER_THE_TOOL = ()"),),
    "leads": (("read_door_shadow", "waits = [] if not (recall and both and (cold or led)) else", "waits = [] if True else"),),
    "beside": (("read_door_shadow", "return changed if beside else []", "return changed"),),
}
for name, old, new in CHANGES[sys.argv[1]]:
    file = Path(f"src/evermatter/{name}.py")
    text = file.read_text()
    assert text.count(old) == 1, name
    file.write_text(text.replace(old, new))
PY
for repair in vocabulary witness leads beside; do
  "$PY" /tmp/without.py $repair && git diff --stat HEAD -- src | tail -1
  part "RED EXPECTED without: $repair" 900 -n 4 --dist loadfile -o timeout=180 tests/test_read_door_recall.py \
    tests/test_read_door_judge_parts.py tests/test_vocabulary_delta.py tests/test_read_door_shadow.py
  git checkout -q HEAD -- src
done
echo "left changed: $(git status --short -- src | wc -l)"

echo "== the real engine"
cargo build --release --locked --manifest-path native/read-engine/Cargo.toml 2>&1 | tail -1
export EVERMATTER_READ_ENGINE_BINARY="$W/native/read-engine/target/release/evermatter-read"
uv sync --frozen --extra embeddings-onnx 2>&1 | tail -1
part "review tests of the door" 1200 -p conftest native/test_review_H1.py
part "recalls through the door" 1200 -p conftest native/test_read_door_recall.py

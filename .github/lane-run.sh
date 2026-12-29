set -u
cd "$W" || exit 1
PY="$W/.venv/bin/python"
if [ -e /proc/sys/kernel/apparmor_restrict_unprivileged_userns ]; then sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0; fi
export PYTHONPATH="$W/src:$W/tests:$W/native"
bad=""
said() { echo "$1: exit $2"; [ "$2" = 0 ] || bad="$bad $1"; }
tests() {  # NAME SECONDS ARGS
  local name=$1 limit=$2 code; shift 2
  echo "== $(date +%H:%M:%S) $name: $# arguments"
  timeout "$limit" "$PY" -m pytest -q -rfE --tb=short --durations=8 "$@" > "$T/$name.txt" 2>&1; code=$?
  said "$name" "$code"
  grep -E "^[0-9]+ (passed|failed)|^(FAILED|ERROR) |^=.*(passed|failed|error).*=$" "$T/$name.txt" | cut -c1-300
  grep -E "^(E  |_____)" "$T/$name.txt" | cut -c1-900 | head -60
  grep -E "^[0-9.]+s (call|setup|teardown)" "$T/$name.txt" | cut -c1-200
  [ "$code" != 124 ] || tail -c 1500 "$T/$name.txt"
}
git show HEAD^:.github/workflows/cell-memory-profile.yml > .github/workflows/cell-memory-profile.yml  # this run's own workflow stands there
tests workflows 300 tests/test_ci_reliability_contract.py
tests judge 300 tests/test_read_door_judge_parts.py
tests door 1500 -n 4 --dist worksteal tests/test_read_door_*.py
tests recall 1500 -n 4 --dist worksteal tests/test_recall_*.py tests/test_late_recall.py tests/test_reply_volatile.py tests/test_read_engine_gate.py \
  tests/test_reserved_admin_paths.py tests/test_recorded_positions.py tests/test_windows_read_engine_absent.py tests/test_stance_context.py
tests guards 900 -n auto $(grep '^tests/' tests/pr_guard_modules.txt)

echo "== $(date +%H:%M:%S) lint and spec"
uv run --frozen ruff check src tests native > "$T/ruff.txt" 2>&1; said ruff $?; tail -5 "$T/ruff.txt"
( . infra/tool-versions.env && timeout 600 node scripts/openspec_strict_gate.mjs -- npm exec --yes "@fission-ai/openspec@$OPENSPEC_VERSION" -- ) \
  > "$T/spec.txt" 2>&1; said spec $?; tail -8 "$T/spec.txt" | cut -c1-300

echo "== $(date +%H:%M:%S) the engine and the recalls through it"
M=native/read-engine/Cargo.toml
cargo build --release --locked --manifest-path $M 2>&1 | tail -1
export EVERMATTER_READ_ENGINE_BINARY="$W/native/read-engine/target/release/evermatter-read"
if [ -x "$EVERMATTER_READ_ENGINE_BINARY" ]; then
  tests native 1500 -p conftest native/test_read_door_recall.py
else
  echo "no engine"; bad="$bad engine"
fi
echo "== $(date +%H:%M:%S) ${bad:+RED:}${bad:-GREEN}"
[ -z "$bad" ]

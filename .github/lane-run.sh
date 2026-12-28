set -u
cd "$W" || exit 1
if [ -e /proc/sys/kernel/apparmor_restrict_unprivileged_userns ]; then sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0; fi
uv sync --frozen --extra embeddings-onnx 2>&1 | tail -1
export CARGO_TARGET_DIR="$RUNNER_TEMP/native-target"
bad=0
part() { local name=$1 from=$SECONDS; shift; "$@" > /tmp/part.txt 2>&1; local rc=$?; [ $rc = 0 ] || bad=1
  echo "== $name: exit $rc after $((SECONDS - from)) s"
  grep -E "^(test result|warning:|error|FAILED|ERROR) ?|passed|failed" /tmp/part.txt | cut -c1-500 | tail -40
  [ $rc = 0 ] || tail -90 /tmp/part.txt | cut -c1-700; }
part "python" timeout 2400 python -m pytest -q -rfE --tb=short -n 4 --dist loadfile -o timeout=300 -p no:cacheprovider $(grep -rlE "query_compat|query_data|timeline_query|\"lte\"|date_to|\"read_page\"" tests/test_*.py) $(sed 's/#.*//' tests/pr_guard_modules.txt | grep -E '^tests/' )
part "unused lint" timeout 1500 bash native/lint.sh
part "cargo test" timeout 1500 cargo test --locked --manifest-path native/read-engine/Cargo.toml
part "release build" timeout 1500 cargo build --release --locked --manifest-path native/read-engine/Cargo.toml
export EVERMATTER_READ_ENGINE_BINARY="$CARGO_TARGET_DIR/release/evermatter-read"
PYTHONPATH=tests part "records parity" timeout 1500 python -m pytest -q -rfE -p conftest --tb=short native/test_query_records_parity.py
PYTHONPATH=tests part "doors and pages" timeout 1500 python -m pytest -q -rfE -p conftest --tb=short native/test_read_door_service.py native/test_read_page_parity.py
exit $bad

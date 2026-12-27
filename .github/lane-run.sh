# Build the read engine and compare its page reads with Python's.
set -u
cd "$W" || exit 1
if [ -e /proc/sys/kernel/apparmor_restrict_unprivileged_userns ]; then sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0; fi
uv sync --frozen --extra embeddings-onnx 2>&1 | tail -1
export CARGO_TARGET_DIR="$RUNNER_TEMP/native-target" PYTHONPATH=tests
bad=0
part() { local name=$1 from=$SECONDS; shift; "$@" > /tmp/part.txt 2>&1; local rc=$?; [ $rc = 0 ] || bad=1
  echo "== $name: exit $rc after $((SECONDS - from)) s"
  grep -E "^(test result|warning:|error|FAILED|ERROR) ?|passed|failed|^seed |seed=|seed [0-9]" /tmp/part.txt | cut -c1-600 | tail -40
  [ $rc = 0 ] || tail -120 /tmp/part.txt | cut -c1-900; }
rustc --version
part "cargo test" timeout 1500 cargo test --locked --manifest-path native/read-engine/Cargo.toml
part "debug build" timeout 900 cargo build --locked --manifest-path native/read-engine/Cargo.toml
part "release build" timeout 1500 cargo build --release --locked --manifest-path native/read-engine/Cargo.toml
export EVERMATTER_READ_ENGINE_BINARY="$CARGO_TARGET_DIR/release/evermatter-read"
ls -la "$EVERMATTER_READ_ENGINE_BINARY"
PT="python -m pytest -q -rfE -s -p conftest --tb=short"
part "page parity" timeout 1200 $PT native/test_read_page_parity.py native/test_cited_by_parity.py native/test_page_links_parity.py native/test_page_roles_parity.py native/test_read_units_parity.py --deselect native/test_page_roles_parity.py::test_the_files_of_a_skill_are_listed_as_python_lists_them
part "door service" timeout 1200 $PT native/test_read_door_service.py
EVERMATTER_PAGE_HUNT="20270104 900" part "page hunt 1" timeout 1500 $PT native/test_read_page_hunt.py
EVERMATTER_PAGE_HUNT="511 900" part "page hunt 2" timeout 1500 $PT native/test_read_page_hunt.py
part "door tests" timeout 600 python -m pytest -q -rfE tests/test_read_door_serve.py
PYTHONPATH=benchmarks part "scoreboard" timeout 900 python -m read_conformance --compare benchmarks/read_conformance/baseline.json
exit $bad

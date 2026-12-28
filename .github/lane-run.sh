set -u
cd "$W" || exit 1
PY="$W/.venv/bin/python"
if [ -e /proc/sys/kernel/apparmor_restrict_unprivileged_userns ]; then sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0; fi
M=native/read-engine/Cargo.toml
export PYTHONPATH="$W/src:$W/tests"
echo "== 1. main's code, the new test of the listing (red)"
git show HEAD^:native/read-engine/src/listing/tree.rs > native/read-engine/src/listing/tree.rs
cargo test --locked --manifest-path $M a_folder_that_is_closed_before_its_watch 2>&1 | tail -12
git checkout -q HEAD -- native
echo "== 2. repaired: every test of the engine"
cargo test --locked --manifest-path $M 2>&1 | grep -E "^test result|FAILED|failed|panicked|error" | tail -20
cargo clippy --locked --manifest-path $M --all-targets 2>&1 | grep -E "^(warning|error)" | sort | uniq -c | tail -5
cargo build --release --locked --manifest-path $M 2>&1 | tail -2
export EVERMATTER_READ_ENGINE_BINARY="$W/native/read-engine/target/release/evermatter-read"
echo "== 3. repaired: the listing under drawn changes, six times"
for turn in 1 2 3 4 5 6; do
  timeout 600 "$PY" -m pytest -q -rfE --tb=short -p conftest native/test_review_L1.py native/test_recheck_L1.py 2>&1 | cut -c1-2500 | tail -6
done
echo "== 4. repaired: the door, its faults and the heap"
timeout 1500 "$PY" -m pytest -q -rfE --tb=short tests/test_read_door_*.py tests/test_read_engine*.py tests/test_runtime_heap.py tests/test_foreground_priority.py tests/test_server_transport.py 2>&1 | cut -c1-600 | tail -30
echo "== 5. repaired: the door in the real service"
timeout 2400 "$PY" -m pytest -q -rfE --tb=short -p conftest native/test_read_door_faults.py native/test_read_door_service.py native/test_read_engine_store_swap.py 2>&1 | cut -c1-2000 | tail -40

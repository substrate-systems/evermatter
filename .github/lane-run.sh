set -u
cd "$W" || exit 1
PY="$W/.venv/bin/python"
if [ -e /proc/sys/kernel/apparmor_restrict_unprivileged_userns ]; then sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0; fi
cargo build --release --locked --manifest-path native/read-engine/Cargo.toml 2>&1 | tail -3
export EVERMATTER_READ_ENGINE_BINARY="$W/native/read-engine/target/release/evermatter-read"
export PYTHONPATH="$W/src:$W/tests"
fast() { timeout 600 "$PY" -m pytest -q -rA --tb=short tests/test_read_door_faults.py 2>&1 | cut -c1-600 | tail -170; }
real() { timeout 1500 "$PY" -m pytest -q -rA --tb=short -p conftest native/test_read_door_faults.py 2>&1 | cut -c1-2500 | tail -130; }

git checkout -q HEAD^ -- src
echo "== 1. main's code: the new fast tests (red for each fault)"
fast
echo "== 2. main's code: the real service"
real
git checkout -q HEAD -- src
git status --short | head
echo "== 3. repaired: the new fast tests"
fast
echo "== 4. repaired: the real service"
real
echo "== 5. repaired: the other tests of the door and the engine"
timeout 1500 "$PY" -m pytest -q -rfE --tb=short tests/test_read_door_*.py tests/test_read_engine*.py 2>&1 | cut -c1-600 | tail -80
echo "== 6. repaired: the door in the real service"
timeout 1800 "$PY" -m pytest -q -rfE --tb=short -p conftest native/test_read_door_service.py native/test_read_engine_store_swap.py 2>&1 | cut -c1-2000 | tail -80

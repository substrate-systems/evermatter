set -u
cd "$W" || exit 1
PY="$W/.venv/bin/python"; [ -x "$PY" ] || PY=$(command -v python)
if [ -e /proc/sys/kernel/apparmor_restrict_unprivileged_userns ]; then sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0; fi
cargo build --release --locked --manifest-path native/read-engine/Cargo.toml 2>&1 | grep -E "^(error|warning)|-->|Finished" | head -30
export EVERMATTER_READ_ENGINE_BINARY="$W/native/read-engine/target/release/evermatter-read"
export PYTHONPATH="$W/src:$W/tests"
ruff check src/evermatter/read_door_serve.py native/test_read_door_service.py 2>&1 | tail -5
part() { timeout "$1" "$PY" -m pytest -q -rfE --tb=short "${@:2}" 2>&1 | grep -E "^E  |passed|failed|^FAILED|^ERROR|error" | cut -c1-600 | head -40; }
echo "== service"; part 1500 -p conftest native/test_read_door_service.py
echo "== parity"; part 1200 -p conftest native/test_read_page_parity.py native/test_read_units_parity.py
echo "== door"; part 900 -n 4 tests/test_read_door_serve.py tests/test_read_door_shadow.py

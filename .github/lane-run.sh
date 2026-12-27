set -u
cd "$W" || exit 1
PY="$W/.venv/bin/python"; [ -x "$PY" ] || PY=$(command -v python)
if [ -e /proc/sys/kernel/apparmor_restrict_unprivileged_userns ]; then sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0; fi
cargo build --release --locked --manifest-path native/read-engine/Cargo.toml 2>&1 | grep -E "^(error|warning)|-->|Finished" | head -30
export EVERMATTER_READ_ENGINE_BINARY="$W/native/read-engine/target/release/evermatter-read"
export PYTHONPATH="$W/src:$W/tests"
timeout 1200 "$PY" -m pytest -q -rfE --tb=short -p conftest native/test_read_door_service.py -k "collection" 2>&1 | grep -vE "^\s*$" | tail -60 | cut -c1-900

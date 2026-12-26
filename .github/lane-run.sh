# The tests of the read door and of the engine's answers, without any change to the source.
set -u
cd "$W" || exit 1
PY="$W/.venv/bin/python"; [ -x "$PY" ] || PY=$(command -v python)
if [ -e /proc/sys/kernel/apparmor_restrict_unprivileged_userns ]; then sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0; fi
cargo build --release --locked --manifest-path native/read-engine/Cargo.toml 2>&1 | tail -3
export EVERMATTER_READ_ENGINE_BINARY="$W/native/read-engine/target/release/evermatter-read"
export PYTHONPATH="$W/src:$W/tests"
uv sync --frozen --extra embeddings-onnx 2>&1 | tail -2
echo "== door"; timeout 2700 "$PY" -m pytest -q -rf --tb=short -p conftest native/test_read_door_search.py native/test_read_door_recall.py 2>&1 | tail -90 | cut -c1-400
echo "== parity"; timeout 1500 "$PY" -m pytest -q -rf --tb=short -p conftest native/test_search_parity.py native/test_recall_parity.py 2>&1 | tail -60 | cut -c1-400
echo "== page reads"; timeout 1200 "$PY" -m pytest -q -rf --tb=short -p conftest native/test_read_door_service.py native/test_recall_behind.py native/test_page_roles_parity.py 2>&1 | tail -40 | cut -c1-400
echo "== related"; mapfile -t near < <(grep -lE "read_door|read_engine_recall_day|recall_fit|comparison_gaps|served_context|vocabulary_delta|find_referents" tests/test_*.py)
timeout 1500 "$PY" -m pytest -q -rf --tb=short -p conftest "${near[@]}" 2>&1 | tail -40 | cut -c1-400

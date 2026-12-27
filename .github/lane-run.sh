set -eu
export CARGO_TARGET_DIR="$T/target" EVERMATTER_DISABLE_EMBEDDINGS=1 PYTHONDONTWRITEBYTECODE=1
export PYTHONPATH="$W/src:$W/tests:$W/native:$W/benchmarks"
export EVERMATTER_READ_ENGINE_BINARY="$CARGO_TARGET_DIR/debug/evermatter-read"
cargo build --locked --manifest-path native/read-engine/Cargo.toml > "$T/cargo.log" 2>&1 || { tail -30 "$T/cargo.log"; exit 1; }
python scripts/validate-public-artifacts.py --repository
export TMPDIR=$(mktemp -d /tmp/read-tests.XXXXXX)
code=0
python -m pytest -q --tb=short tests/test_read_gate.py tests/test_read_engine_gate.py tests/test_read_door*.py tests/test_cloud_cell.py tests/test_session_emission.py tests/test_container_distribution.py tests/test_ci_reliability_contract.py tests/test_log_events.py || code=1
python -m pytest -q -p no:cacheprovider -p conftest --tb=short -rfEs native/test_cell_read_engine.py native/test_read_engine.py || code=1
red() {  # NAME FILE SED TEST...: the test must fail once only this repair is taken out
    name=$1 file=$2 change=$3; shift 3
    sed -i "$change" "$file"
    if git diff --quiet -- "$file"; then echo "NOTHING TAKEN OUT: $name"; code=1; fi
    if python -m pytest -q --tb=line "$@"; then echo "NOT RED: $name"; code=1; else echo "RED WITHOUT $name"; fi
    git checkout -q -- "$file"
}
red stderr src/evermatter/cell_read_engine.py 's/STDERR = subprocess.PIPE/STDERR = None/' tests/test_cloud_cell.py -k place_of_a_panic
red lock src/evermatter/writer_lease.py 's/timeout=-1 if wait_seconds is None else max(0.0, wait_seconds)/timeout=-1/' tests/test_read_gate.py -k busy_manager
red lock_call src/evermatter/read_door_serve.py 's/wait_seconds=attempt.remaining_ms() \/ 1000/wait_seconds=1e9/' tests/test_read_door_serve.py -k bulk_work
red stop src/evermatter/read_engine_supervisor.py 's/asyncio.wait({exited}, timeout=STOP_SECONDS)/asyncio.wait({exited})/' tests/test_cloud_cell.py -k outlasts_its_kill
exit "$code"

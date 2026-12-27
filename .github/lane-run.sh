set -eu
export CARGO_TARGET_DIR="$T/target" EVERMATTER_DISABLE_EMBEDDINGS=1 PYTHONDONTWRITEBYTECODE=1
export PYTHONPATH="$W/src:$W/tests:$W/native:$W/benchmarks"
export EVERMATTER_READ_ENGINE_BINARY="$CARGO_TARGET_DIR/debug/evermatter-read"
cargo build --locked --manifest-path native/read-engine/Cargo.toml > "$T/cargo.log" 2>&1 || { tail -30 "$T/cargo.log"; exit 1; }
"$EVERMATTER_READ_ENGINE_BINARY" --version
python scripts/validate-public-artifacts.py --repository
export BASE="$T/base"
mkdir -p "$BASE"
git archive HEAD^ src/evermatter | tar -xf - -C "$BASE"
export TMPDIR=$(mktemp -d /tmp/read-tests.XXXXXX)
code=0
python -m pytest -q --tb=short tests/test_read_gate.py tests/test_read_engine_gate.py tests/test_read_door*.py tests/test_cloud_cell.py tests/test_session_emission.py tests/test_container_distribution.py tests/test_ci_reliability_contract.py || code=1
# The repair's own test must fail when only the repair is taken out.
sed -i 's/with foreground_priority.request_foreground(), state_paths.resolution_scope():/with nullcontext():/' src/evermatter/read_door_serve.py
git diff --stat
if python -m pytest -q --tb=short tests/test_read_door_serve.py -k bulk_work; then echo "NOT RED"; code=1; else echo "RED WITHOUT THE REPAIR"; fi
git checkout -q -- src/evermatter/read_door_serve.py
exit "$code"

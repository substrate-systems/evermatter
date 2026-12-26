set -x
export CARGO_TARGET_DIR="$RUNNER_TEMP/native-target"
rc=0
cargo test --locked --manifest-path native/read-engine/Cargo.toml 2>&1 | grep -vE "^test .* ok$|Compiling|Download" || rc=1
[ "${PIPESTATUS[0]}" = 0 ] || rc=1
cargo build --release --locked --manifest-path native/read-engine/Cargo.toml 2>&1 | tail -3
export EVERMATTER_READ_ENGINE_BINARY="$CARGO_TARGET_DIR/release/evermatter-read"
ls -l "$EVERMATTER_READ_ENGINE_BINARY" || rc=1
PYTHONPATH=tests python -m pytest -q -p conftest -rf --tb=short native/test_search_parity.py native/test_read_units_parity.py native/test_search_hunt.py native/test_recall_parity.py native/test_read_door_search.py || rc=1
PYTHONPATH=benchmarks python -m read_conformance --compare benchmarks/read_conformance/baseline.json || rc=1
python -m pytest -q -n 4 --timeout=600 -rf --tb=short -p no:cacheprovider tests/test_search_excerpt_links.py tests/test_dataset_value_search.py tests/test_find.py tests/test_find_timings_compact.py tests/test_find_transcript_match.py tests/test_read_conformance.py tests/test_governance_egress.py tests/test_scaffold_no_leak.py || rc=1
exit $rc

export CARGO_TARGET_DIR="$RUNNER_TEMP/native-target"
rc=0
python -m pytest -q -n 4 --timeout=600 -rf --tb=short -p no:cacheprovider tests/test_domain_packs_export.py tests/test_memory_refs.py tests/test_name_pages_by_title.py tests/test_page_row_derivation.py tests/test_read_page_title_budget.py tests/test_relayout_drill.py tests/test_relayout_plan_store.py tests/test_skill_address.py tests/test_vault_store_bypass_writers.py tests/test_vault_store_derivation_queue.py || rc=1
cargo test --locked --manifest-path native/read-engine/Cargo.toml read:: 2>&1 | grep -E "test result|FAILED|panicked|error" || rc=1
cargo build --release --locked --manifest-path native/read-engine/Cargo.toml 2>&1 | tail -3
export EVERMATTER_READ_ENGINE_BINARY="$CARGO_TARGET_DIR/release/evermatter-read"
ls -l "$EVERMATTER_READ_ENGINE_BINARY" || rc=1
PYTHONPATH=tests python -m pytest -q -p conftest -rf --tb=short native/test_read_page_parity.py || rc=1
exit $rc

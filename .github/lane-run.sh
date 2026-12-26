set -x
export CARGO_TARGET_DIR="$RUNNER_TEMP/native-target"
rc=0
cargo test --locked --manifest-path native/read-engine/Cargo.toml 2>&1 | grep -vE "^test .* ok$|Compiling|Download" || rc=1
[ "${PIPESTATUS[0]}" = 0 ] || rc=1
cargo build --release --locked --manifest-path native/read-engine/Cargo.toml 2>&1 | tail -3
export EVERMATTER_READ_ENGINE_BINARY="$CARGO_TARGET_DIR/release/evermatter-read"
ls -l "$EVERMATTER_READ_ENGINE_BINARY" || rc=1
PYTHONPATH=tests python -m pytest -q -p conftest -rf --tb=short native/test_search_parity.py native/test_recall_parity.py native/test_read_door_search.py || rc=1
python -m pytest -q -n 4 --timeout=600 -rf --tb=short -p no:cacheprovider $(git ls-files 'tests/test_hidden_folder*.py' 'tests/test_reconcile*.py' 'tests/test_backfill*.py' 'tests/test_audit*.py' 'tests/test_media_store*.py' 'tests/test_media_worker*.py' 'tests/test_original_fixity*.py' 'tests/test_scene_frames*.py' 'tests/test_move*.py' 'tests/test_semantic_writes*.py' 'tests/test_corpus_walks.py' 'tests/test_corpus_context_cache.py' 'tests/test_graph_handoff_convergence.py' 'tests/test_scaffold_no_leak.py') || rc=1
exit $rc

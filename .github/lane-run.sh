export RUNNER_TEMP=${RUNNER_TEMP:-$T} CARGO_TARGET_DIR=$T/native-target; rc=0
if [ -e /proc/sys/kernel/apparmor_restrict_unprivileged_userns ]; then sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0; fi
set -eo pipefail
cargo test --locked --manifest-path native/read-engine/Cargo.toml
bash native/notices.sh native/read-engine
uv build --wheel native/read-engine --out-dir "$RUNNER_TEMP/wheels"
wheel=$(echo "$RUNNER_TEMP"/wheels/evermatter_core-*.whl)
uv run --no-project --script native/check_wheel.py native/read-engine "$wheel"
uv sync --frozen --extra embeddings-onnx
# The engine goes into its own folder beside the release, by the step that docs/release.md gives.
folder=$(.venv/bin/python -c 'from evermatter import read_engine_client as c; print(c.engine_binary().parents[1])')
uv pip install --python .venv/bin/python --target "$folder" --no-deps --no-index "$wheel"
export EVERMATTER_READ_ENGINE_BINARY="$folder/bin/evermatter-read"
# The vector comparison builds its small encoders with onnx, at the version that the lock names.
uv export --frozen --extra embeddings --no-hashes --no-emit-project > "$RUNNER_TEMP/locked.txt"
uv pip install --python .venv/bin/python onnx --constraints "$RUNNER_TEMP/locked.txt"
EVERMATTER_READ_ENGINE=on EVERMATTER_READ_ENGINE_MEMORY_MB=64 .venv/bin/python -c \
  'from evermatter import read_engine_client as c; a = c.availability(); assert a.state is None, a'
.venv/bin/python -m pytest -q native/test_read_engine.py || rc=1
# The installed engine is a release build and has the real clock alone. These two end a read at a chosen look at the
# clock (`store.rs`), so they run on a debug build.
timed=(native/test_query_records_parity.py::test_a_read_whose_time_ends_is_refused_whole
       native/test_page_roles_parity.py::test_the_files_of_a_skill_are_listed_as_python_lists_them)
cargo build --locked --manifest-path native/read-engine/Cargo.toml
EVERMATTER_READ_ENGINE_BINARY="$CARGO_TARGET_DIR/debug/evermatter-read" PYTHONPATH=tests \
    .venv/bin/python -m pytest -q -p conftest "${timed[@]}" || rc=1
# The comparisons with Python build their stores and vaults with the service tests' fixtures.
PYTHONPATH=tests .venv/bin/python -m pytest -q -p conftest "${timed[@]/#/--deselect=}" native/test_read_page_parity.py native/test_cited_by_parity.py native/test_title_parity.py \
    native/test_operand_proof.py native/test_query_records_parity.py native/test_page_links_parity.py native/test_page_roles_parity.py \
    native/test_read_units_parity.py native/test_search_parity.py native/test_vector_search_parity.py \
    native/test_recall_*parity.py native/test_folded_names_parity.py native/test_search_hunt.py native/test_recall_hunt.py \
    native/test_recall_day_hunt.py native/test_review_R1.py native/test_review_R2.py native/test_review_R3.py native/test_review_R4.py \
    native/test_review_L1.py native/test_recheck_L1.py native/test_recall_behind.py native/test_review_B1.py || rc=1
# The read door in the real service, and the owner steps that replace a store the engine holds open.
PYTHONPATH=tests .venv/bin/python -m pytest -q -p conftest native/test_read_door_service.py native/test_read_door_search.py \
    native/test_read_door_recall.py native/test_review_H1.py native/test_recheck_H1.py native/test_read_engine_store_swap.py || rc=1
PYTHONPATH=benchmarks .venv/bin/python -m read_conformance --compare benchmarks/read_conformance/baseline.json 2>&1 | tail -30 || rc=1
exit $rc

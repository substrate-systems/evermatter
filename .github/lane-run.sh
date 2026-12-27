set -eu
export M=native/read-engine/Cargo.toml CARGO_BUILD_JOBS=2 CARGO_TARGET_DIR="$T/target"
export PYTHONPATH=src:tests:benchmarks:native HF_HUB_OFFLINE=1 OPENBLAS_NUM_THREADS=1
export EVERMATTER_DISABLE_EMBEDDINGS=1 EVERMATTER_READ_ENGINE_BINARY="$CARGO_TARGET_DIR/release/evermatter-read"
mkdir -p "$T" /tmp/ct
export TMPDIR=/tmp/ct
uv sync --frozen --extra embeddings-onnx
uv pip install onnx==1.23.0
python scripts/validate-public-artifacts.py --repository
cargo build --locked --manifest-path "$M" --release
fail=0
run() {
    local name=$1 status=0
    shift
    echo "RUN $name"
    "$@" || status=$?
    echo "END $name exit=$status"
    if [ "$status" -ne 0 ]; then fail=1; fi
}
native() { python -m pytest -p conftest -q -s --tb=short -rfs "$@"; }
run crate cargo test --locked --manifest-path "$M"
run door python -m pytest -q --tb=short -rfs tests/test_read_door_serve.py tests/test_read_door_search.py tests/test_read_door_recall.py tests/test_read_door_on.py tests/test_read_door_shadow.py tests/test_reply_volatile.py tests/test_read_engine_settings.py
run native-door native native/test_read_door_service.py native/test_read_door_search.py native/test_read_door_recall.py
run cell native native/test_cell_meaning.py native/test_recall_parity.py native/test_query_records_parity.py -k 'test_cell_search_draws or test_one_query or test_a_save or test_the_list_of_collections_is_pythons_list or (test_the_engine_adds_each_part_of_a_recall_as_python_does and cell)'
run resident native native/test_recall_parity.py native/test_vector_search_parity.py -k 'vectors_that_tell_chance or test_the_engine_ranks_by_vectors_as_python_does or test_two_copies_of_one_text'
target=src/evermatter/read_engine_query.py
cp "$target" "$T/query.py"
restore() { cp "$T/query.py" "$target"; }
trap restore EXIT
sed -i 's/elif worker_root is not None:/elif False:/' "$target"
if native native/test_cell_meaning.py -k test_a_save > "$T/worker-red.log" 2>&1; then
    echo "Worker regression did not go red"
    fail=1
else
    tail -25 "$T/worker-red.log"
    if ! grep -Eq 'FAILED native/test_cell_meaning.py::test_a_save.*vector_lane' "$T/worker-red.log"; then fail=1; fi
fi
restore
trap - EXIT
source infra/tool-versions.env
run openspec node scripts/openspec_strict_gate.mjs -- npm exec --yes @fission-ai/openspec@"$OPENSPEC_VERSION" --
exit "$fail"

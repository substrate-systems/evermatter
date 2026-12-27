export CARGO_TARGET_DIR=$T/target
uv sync --frozen --extra embeddings-onnx && uv pip install onnx==1.23.0
(cd native/read-engine && cargo test --locked) > $T/a.txt 2>&1; echo "cargo test $?"
(cd native/read-engine && cargo clippy --locked --all-targets -- -D warnings) > $T/clippy.txt 2>&1; echo "clippy $?"
(cd native/read-engine && cargo build --locked && cargo build --locked --release) > $T/build.txt 2>&1; echo "build $?"
export EVERMATTER_READ_ENGINE_BINARY=$CARGO_TARGET_DIR/debug/evermatter-read
PYTHONPATH=tests python -m pytest -q -p conftest --timeout=600 --tb=short -rfs --durations=12 native/test_search_relations.py > $T/b.txt 2>&1; echo "relations $?"
tail -n 40 $T/a.txt; tail -n 60 $T/clippy.txt; tail -n 15 $T/build.txt; tail -n 200 $T/b.txt

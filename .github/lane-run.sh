export CARGO_TARGET_DIR=$T/target
uv sync --frozen --extra embeddings-onnx && uv pip install onnx==1.23.0
build() { (cd native/read-engine && cargo build --locked) > $T/build.txt 2>&1; echo "build $?"; cp $CARGO_TARGET_DIR/debug/evermatter-read $T/$1; export EVERMATTER_READ_ENGINE_BINARY=$T/$1; }
native() { PYTHONPATH=tests python -m pytest -q -p conftest --timeout=900 --tb=short -rfs "$@" 2>&1 | grep -E "^(E  |FAILED|ERROR|native/test_.*: in|[0-9]+ (passed|failed))" | cut -c1-400 | tail -n 40; }
build after
echo "== after"; native native/test_search_relations.py

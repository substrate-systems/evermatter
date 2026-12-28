export CARGO_TARGET_DIR=$T/target
uv sync --frozen --extra embeddings-onnx && uv pip install onnx==1.23.0
build() { (cd native/read-engine && cargo build --locked) > $T/build.txt 2>&1; echo "build $?"; cp $CARGO_TARGET_DIR/debug/evermatter-read $T/$1; export EVERMATTER_READ_ENGINE_BINARY=$T/$1; }
native() { PYTHONPATH=tests python -m pytest -q -p conftest --timeout=900 --tb=short -rfs "$@" 2>&1 | grep -E "^(E  |FAILED|ERROR|native/test_.*: in|[0-9]+ (passed|failed))" | cut -c1-400 | tail -n 14; }
build after
echo "== after"; native native/test_search_relations.py
python -m pytest -q --timeout=600 --tb=short -rfs tests/test_find_relation_filter.py tests/test_epistemic_graph_relation_filter.py tests/test_read_door_serve.py 2>&1 | tail -n 3
echo "== no record of the page at the other end"
python - native/read-engine/src/search/mod.rs <<'EOF'
import sys
text = open(sys.argv[1], encoding="utf-8").read()
start = text.index("                if !selected.iter().any(|held| held.path == related.counterpart) {")
end = text.index('                hit.push(("relation_match"')
open(sys.argv[1], "w", encoding="utf-8").write(text[:start] + text[end:])
EOF
build without; native native/test_search_relations.py -k beside_the_page_of_a_collection

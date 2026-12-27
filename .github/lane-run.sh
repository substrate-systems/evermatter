export CARGO_TARGET_DIR=$T/target
uv sync --frozen --extra embeddings-onnx && uv pip install onnx==1.23.0
(cd native/read-engine && cargo test --locked) > $T/a.txt 2>&1; echo "cargo test $?"
(cd native/read-engine && cargo build --locked) > $T/build.txt 2>&1; echo "build $?"
export EVERMATTER_READ_ENGINE_BINARY=$CARGO_TARGET_DIR/debug/evermatter-read
native() { PYTHONPATH=tests python -m pytest -q -p conftest --timeout=900 --tb=short -rfs --durations=5 "$@"; }
grep -E "^(warning|error)" $T/build.txt | head
for name in search_relations search_parity search_hunt read_door_search; do
  native native/test_$name.py > $T/$name.txt 2>&1; echo "$name $?"
done
python -m pytest -q --timeout=600 --tb=short -rfs tests/test_find_relation_filter.py tests/test_epistemic_graph_relation_filter.py tests/test_read_door_serve.py > $T/python.txt 2>&1; echo "python $?"
grep "test result" $T/a.txt; tail -n 3 $T/build.txt
grep -E "^(warning|error)" $T/build.txt | head
for name in search_relations search_parity search_hunt read_door_search python; do echo "== $name"; tail -n 14 $T/$name.txt; done
S=native/read-engine/src
R=native/test_search_relations.py
native() { PYTHONPATH=tests python -m pytest -q -p conftest --timeout=900 --tb=line -rfs "$@" 2>&1 | grep -E "^(E  |FAILED|ERROR|[0-9]+ (passed|failed)|/.*(Error|assert))" | cut -c1-400 | tail -n 12; }
build() { (cd native/read-engine && cargo build --locked --release) > $T/build.txt 2>&1 || { echo "BUILD FAILED"; tail -n 30 $T/build.txt; }; cp $CARGO_TARGET_DIR/release/evermatter-read $T/$1; export EVERMATTER_READ_ENGINE_BINARY=$T/$1; }
back() { git checkout -q HEAD -- native; }
change() { python - "$@" <<'EOF'
import sys
path, old, new = sys.argv[1:]
text = open(path, encoding="utf-8").read()
assert text.count(old) == 1, (path, old, text.count(old))
open(path, "w", encoding="utf-8").write(text.replace(old, new))
EOF
}

echo "=== after: the state as handed over"; build after
native $R native/test_read_door_search.py -k "refus or goes_back or relation"

echo "=== before: the engine's sources of the commit before"
git checkout -q HEAD^ -- native/read-engine/src; build before; git checkout -q HEAD -- native/read-engine/src
native $R -k "large_vault or cannot_filter"

echo "=== peak memory and time, three of each"
sed -i 's/^PAGES, LINKS, MOST_MB = .*/PAGES, LINKS, MOST_MB = 20_000, 10, 1/' $R
for round in 1 2 3; do for which in before after; do
  export EVERMATTER_READ_ENGINE_BINARY=$T/$which; echo "$which: $(native $R -k large_vault | grep -o 'the engine took.*' | head -n 1)"
done; done
back

echo "=== point 3 alone: the reason of a page that only waits"
change $S/search/related.rs "Err(Reason::DerivationFailed)" "Err(Reason::DerivationBehind)"; build three; native $R -k cannot_filter; back

echo "=== point 1 alone: the names are looked up after the store"
change $S/search/mod.rs "Some(related::Plan::of(&query.relations, &search.graph)?)" "related::Plan::of(&query.relations, &search.graph).ok()"
change $S/search/mod.rs "    if let Some(plan) = relations {" "    if query.relations.any() { related::Plan::of(&query.relations, &search.graph)?; }
    if let Some(plan) = relations {"
build one; native $R -k cannot_filter; back

echo "=== point 4: no record of the page at the other end"
python - $S/search/mod.rs <<'EOF'
import sys
text = open(sys.argv[1], encoding="utf-8").read()
start = text.index("                if !selected.iter().any(|held| held.path == related.counterpart) {")
end = text.index('                hit.push(("relation_match"')
open(sys.argv[1], "w", encoding="utf-8").write(text[:start] + text[end:])
EOF
build four; native native/test_read_door_search.py -k other_end; native $R -k "beside_the_page_of_a_collection or named_relation"; back

echo "=== a stored relationship that names a unit counts as one that names the page"
change $S/search/graph.rs "if holds(&written.target_fragment) {" "if false && holds(&written.target_fragment) {"; build unit; native $R -k relationship_that_the_store; back

echo "=== no stored relationship counts"
change $S/search/graph.rs "        let Some(source) = &self.pages[&paths[0]] else { return Ok(None) };" "        if stored { return Ok(None); }
        let Some(source) = &self.pages[&paths[0]] else { return Ok(None) };"
build stored; native $R -k relationship_that_the_store; back

echo "=== the other filters do not count beside a relation"
change $S/search/mod.rs "Eligible::among(&reader, related.keys(), eligible)" "Eligible::among(&reader, related.keys(), None)"; build filters; native $R -k kinds_of_files; back

echo "=== the lane of pictures does not hear of the relation"
change $S/search/mod.rs "            let held = held(path)?;
            if held && !only_visual" "            let held = pages.recalled(path)?;
            if held && !only_visual"
build pictures; native $R -k pictures_that_rank; back

echo "=== an edge that comes later replaces one that comes before"
change $S/search/related.rs "held.place() <= place" "held.place() >= place"; build order; native $R -k "drawn_vaults or named_relation"; back
echo done

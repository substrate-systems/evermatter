set -u
cd "$W" || exit 1
PY="$W/.venv/bin/python"
if [ -e /proc/sys/kernel/apparmor_restrict_unprivileged_userns ]; then sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0; fi
M=native/read-engine/Cargo.toml
export PYTHONPATH="$W/src:$W/tests"
echo "== 0. it compiles"
if ! cargo check --locked --manifest-path $M --all-targets > "$T/check.txt" 2>&1; then
  grep -E -A14 "^error" "$T/check.txt" | cut -c1-240 | head -400
  echo "STOP: does not compile"; exit 3
fi
grep -E -A9 "^warning" "$T/check.txt" | cut -c1-200 | head -60
tests() {  # NAME SECONDS ARGS: the counts, each red test by name, and what it said
  local name=$1 limit=$2; shift 2
  timeout "$limit" "$PY" -m pytest -q -rfEs --tb=short "$@" > "$T/$name.txt" 2>&1; echo "exit $?"
  grep -E "^[0-9]+ (passed|failed|skipped)|^(FAILED|ERROR|SKIPPED) " "$T/$name.txt" | cut -c1-260
  grep -E "^(E  |_____)" "$T/$name.txt" | cut -c1-1500 | head -200
}
engine() {
  cargo build --release --locked --manifest-path $M 2>&1 | tail -1
  export EVERMATTER_READ_ENGINE_BINARY="$W/native/read-engine/target/release/evermatter-read"
  [ -x "$EVERMATTER_READ_ENGINE_BINARY" ] || { echo "STOP: no engine"; exit 3; }
}
planted() {  # FILE SED-EXPRESSION TEST...: one mistake in the engine, which must turn the test red
  local file=$1 change=$2; shift 2
  cp "$file" "$T/before.rs"
  sed -i "$change" "$file"
  if cmp -s "$file" "$T/before.rs"; then echo "NOT PLANTED: $change"; return; fi
  if cargo build --release --locked --manifest-path $M > "$T/planted.txt" 2>&1; then
    timeout 900 "$PY" -m pytest -q --tb=line -p conftest "$@" > "$T/planted.txt" 2>&1; echo "planted '$change': exit $? (1 is a red test, as it must be)"
    grep -E "^[0-9]+ (passed|failed|skipped)|^FAILED" "$T/planted.txt" | cut -c1-200
  else echo "PLANTED DOES NOT COMPILE: $change"; grep -E -A6 "^error" "$T/planted.txt" | head -20; fi
  cp "$T/before.rs" "$file"
}
board() {  # the scoreboard, of the named cases or whole
  PYTHONPATH="$W/src:$W/benchmarks" timeout 1800 "$PY" -m read_conformance --out "$T/board" "$@" 2>&1 | cut -c1-1800 | tail -90
}
echo "== 1. the engine's own tests and its lint"
cargo test --locked --manifest-path $M --bins 2>&1 | grep -E "^test result|FAILED|failed|panicked|error" | tail -40
bash native/lint.sh 2>&1 | grep -E -A8 "^(warning|error)" | grep "search/" | head -40
engine
echo "== 2. searches against Python"
tests t1 3300 -p conftest native/test_search_hunt.py native/test_search_parity.py native/test_search_paging_parity.py
echo "== 3. the door"
tests t2 1500 tests/test_read_door_search.py tests/test_read_engine_*.py tests/test_empty_query_category_recall.py
tests t3 1500 -p conftest native/test_read_door_search.py
echo "== 4. the scoreboard"
board --compare benchmarks/read_conformance/baseline.json
echo "== 5. planted mistakes"
S=native/read-engine/src/search
P=native/test_search_paging_parity.py
H=native/test_search_hunt.py
Q=native/test_search_parity.py
planted $S/listing.rs 's/fold::lower(&query).ok_or(Reason::ArgsUnported)?/query.to_ascii_lowercase()/' $P::test_every_page_of_a_list_of_units_has_pythons_bytes
planted $S/unit_search.rs 's/("filters", value) => asked.list.filters.express(value).map_err(|_| UNPORTED)?,/("filters", _) => {}/' $P::test_every_page_of_a_list_of_units_has_pythons_bytes
planted $S/listing.rs 's/(key.tier, key.demoted)/key.demoted/;s/&(mark.tier, mark.demoted)/\&mark.demoted/' $P::test_a_list_names_the_categories_near_it_and_adds_the_tied_ones_as_python_does
planted $S/unit_search.rs 's/&search.ranking, kept)/\&search.ranking, depth)/' $H::test_generated_vaults_and_the_searches_of_units_agree
planted $S/mod.rs 's/let spare = search.release_gate.unwrap_or(0);/let spare = 0;/' $P::test_every_page_of_a_search_has_pythons_bytes $P::test_the_deepest_page_is_a_hundred_hits
planted $S/mod.rs 's/rest::name_links(&mut links, &page.title)?;//' $Q::test_drawn_rest_searches_match_python
planted $S/unit_search.rs 's/referents::resolve(reader, pages, &search.referents, cue, &\[\], &\[\], gated)/referents::resolve(reader, pages, \&search.referents, cue, \&[], \&[], !gated)/' $Q::test_a_search_for_someone_names_the_entities_that_python_names
echo "== 6. the vectors"
uv sync --frozen --extra embeddings-onnx -q
uv export --frozen --extra embeddings --no-hashes --no-emit-project > "$T/locked.txt" 2>/dev/null
uv pip install -q --python "$PY" onnx --constraints "$T/locked.txt"
engine
tests t4 1800 -p conftest native/test_vector_search_parity.py
V=native/test_vector_search_parity.py::test_the_statements_of_a_category_rank_by_vectors_as_python_does
planted $S/unit_search.rs 's/\[by_vector, by_words, 0.0\]/[by_vector, by_words, by_vector]/' $V
planted $S/unit_search.rs 's/any(|(stems, unit)| holds(stems) != unit.words.is_some())/any(|(stems, unit)| holds(stems) \&\& unit.words.is_some() \&\& false)/' $V
planted $S/unit_rank.rs 's/rank::borrowed(weights\[2\], at, config)/0.0/' $V

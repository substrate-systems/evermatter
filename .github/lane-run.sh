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
planted_unit() {  # FILE SED-EXPRESSION TEST: the same for a test of the engine's own
  local file=$1 change=$2 name=$3
  cp "$file" "$T/before.rs"
  sed -i "$change" "$file"
  if cmp -s "$file" "$T/before.rs"; then echo "NOT PLANTED: $change"; return; fi
  cargo test --locked --manifest-path $M --bins "$name" > "$T/planted.txt" 2>&1; echo "planted '$change': exit $? (101 is a red test, as it must be)"
  grep -E "^test result|^test .*FAILED|^error" "$T/planted.txt" | cut -c1-200 | head -8
  cp "$T/before.rs" "$file"
}
echo "== 1. the engine's own tests and its lint"
cargo test --locked --manifest-path $M --bins > "$T/bins.txt" 2>&1; echo "bins exit $?"
grep -E "^test result|^test .*FAILED|panicked|^error" "$T/bins.txt" | head -40; grep -A6 "panicked" "$T/bins.txt" | cut -c1-300 | head -80
bash native/lint.sh > "$T/lint.txt" 2>&1; echo "lint exit $?"; grep -E -A9 "^(error|warning)" "$T/lint.txt" | head -120
engine
echo "== 2. what the worker sends, and the searches by page"
tests t2 1500 tests/test_read_door_search.py tests/test_read_engine_*.py tests/test_empty_query_category_recall.py tests/test_user_notes.py
tests t1 1500 -p conftest native/test_search_paging_parity.py "native/test_search_hunt.py::test_generated_vaults_and_the_searches_with_an_expression_agree"
echo "== 3. planted mistakes in the engine's own tests"
S=native/read-engine/src/search
R=native/read-engine/src/resident
planted_unit $S/filters.rs 's/self.named \* EACH/0 * self.named/' the_names_of_categories_and_kinds
planted_unit $S/expression.rs 's/super::filters::VALUES)/super::filters::VALUES * 2)/' any_other_expression_is_left_to_python
planted_unit $R/matrix.rs 's/\["semantic_unit_generation", /["generation", /' a_unit_keeps_its_exact_score
planted_unit $R/matrix.rs 's/last\.filter(alike)/last/' a_unit_keeps_its_exact_score
planted_unit $R/mod.rs 's/over > 0 \&\& over <= spare/over > 0/' the_vectors_of_the_units_make_room
echo "== 4. planted mistakes against Python"
P=native/test_search_paging_parity.py
planted $S/unit_rank.rs 's/is_some_and(|held| moved(held, path, &reading.own, anchor))/is_some_and(|_| false)/' $P::test_the_numbers_of_the_categories_are_pythons
planted $S/category_counts.rs 's/place < limits.most_used/place < 0/' $P::test_a_list_names_the_categories_near_it_and_adds_the_tied_ones_as_python_does
echo "== 5. the vectors"
uv sync --frozen --extra embeddings-onnx -q
uv export --frozen --extra embeddings --no-hashes --no-emit-project > "$T/locked.txt" 2>/dev/null
uv pip install -q --python "$PY" onnx --constraints "$T/locked.txt"
engine
tests t4 1800 -p conftest native/test_vector_search_parity.py
V=native/test_vector_search_parity.py::test_the_statements_of_a_category_rank_by_vectors_as_python_does
planted $S/unit_rank.rs 's/self.scores\[first + at\]/self.scores[at]/' $V
planted $S/unit_rank.rs 's/if same && text.proven/if text.proven/' $V

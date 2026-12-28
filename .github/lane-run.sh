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
  timeout "$limit" "$PY" -m pytest -q -rfE --tb=short "$@" > "$T/$name.txt" 2>&1; echo "exit $?"
  grep -E "^[0-9]+ (passed|failed)|^(FAILED|ERROR) " "$T/$name.txt" | cut -c1-260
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
    grep -E "^[0-9]+ (passed|failed)|^FAILED" "$T/planted.txt" | cut -c1-200
  else echo "PLANTED DOES NOT COMPILE: $change"; grep -E -A6 "^error" "$T/planted.txt" | head -20; fi
  cp "$T/before.rs" "$file"
}
board() {  # the scoreboard, of the named cases or whole
  PYTHONPATH="$W/src:$W/benchmarks" timeout 1800 "$PY" -m read_conformance --out "$T/board" "$@" 2>&1 | cut -c1-1800 | tail -90
}
echo "== 1. the engine's own tests and its lint"
cargo test --locked --manifest-path $M --bins 2>&1 | grep -E "^test result|FAILED|failed|panicked|error" | tail -40
bash native/lint.sh 2>&1 | grep -E -A8 "^(warning|error)" | grep -v "recall/" | head -90
engine
echo "== 2. searches against Python"
tests t1 2700 -p conftest native/test_search_hunt.py native/test_search_parity.py native/test_search_paging_parity.py
echo "== 3. the door"
tests t2 1500 tests/test_read_door_search.py tests/test_read_engine_*.py
tests t3 1500 -p conftest native/test_read_door_search.py
echo "== 4. the scoreboard"
board --compare benchmarks/read_conformance/baseline.json
echo "== 5. planted mistakes"
S=native/read-engine/src/search
planted $S/filters.rs 's/ AND p.projects_json IS NULL{wanted}/{wanted}/' native/test_search_parity.py::test_a_search_within_a_project_counts_the_matches_of_none
planted $S/paging.rs '181s/DifferentSearch/NotReturned/' native/test_search_paging_parity.py::test_a_drawn_value_gets_pythons_page_or_its_refusal
planted $S/expression.rs '133s/<>/=/' native/test_search_hunt.py::test_generated_vaults_and_the_searches_with_an_expression_agree

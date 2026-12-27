export CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$PWD/native/read-engine/target}" T=$(mktemp -d) M=native/read-engine/Cargo.toml S=native/read-engine/src; mkdir -p /tmp/ct
export EVERMATTER_READ_ENGINE_BINARY=$CARGO_TARGET_DIR/debug/evermatter-read EVERMATTER_DISABLE_EMBEDDINGS=1 LEFT=0
ulimit -Sn 8192 || ulimit -Sn "$(ulimit -Hn)"
cargo --version && cargo build --locked --manifest-path $M > $T/build.txt 2>&1 || { tail -20 $T/build.txt; echo "NO ENGINE"; exit 1; }
# mutant NAME FILE FROM TO TESTS...: the rule changed in one place must make one of these tests fail.
mutant() {
  local name=$1 file=$S/$2 from=$3 to=$4; shift 4; cp "$file" $T/kept.rs
  FROM=$from TO=$to python - "$file" <<'E' || { echo "MUTANT $name: THE TEXT IS NOT THERE ONCE"; LEFT=1; return; }
import os, sys
text = open(sys.argv[1]).read()
if text.count(os.environ["FROM"]) != 1:
    sys.exit(1)
open(sys.argv[1], "w").write(text.replace(os.environ["FROM"], os.environ["TO"]))
E
  if cargo build --locked --manifest-path $M > $T/build.txt 2>&1; then
    TMPDIR=/tmp/ct PYTHONPATH=src:tests:benchmarks:native python -m pytest -p conftest -q -x --timeout=900 --tb=short -rf -n 3 "$@" > $T/out.txt 2>&1
    local code=$?
    if [[ $code = [12] ]] && grep -qaE "^FAILED" $T/out.txt; then echo "MUTANT $name: red as it must be, at $SECONDS s"; grep -aE "^FAILED|^E  " $T/out.txt | cut -c1-260 | sort -u | head -4
    else echo "MUTANT $name: exit $code, NOT CAUGHT, at $SECONDS s"; tail -3 $T/out.txt | cut -c1-300; LEFT=1; fi
  else echo "MUTANT $name: DOES NOT BUILD"; grep -aE -A6 "^error" $T/build.txt | head -12; LEFT=1; fi
  cp $T/kept.rs "$file"
}
L=native/test_page_links_parity.py R=native/test_page_roles_parity.py P=native/test_search_parity.py
Q="native/test_query_records_parity.py -k statement"
# The unchanged code first: a test that is red without a mutant would make each mutant look caught.
TMPDIR=/tmp/ct PYTHONPATH=src:tests:benchmarks:native python -m pytest -p conftest -q --timeout=900 --tb=short -rf -n 3 $Q > $T/control.txt 2>&1; code=$?
echo "CONTROL exit $code, at $SECONDS s"; grep -aE "^FAILED|^E  | passed| failed" $T/control.txt | cut -c1-400 | head -20
[ $code = 0 ] || { echo "RED WITHOUT A MUTANT: THE RUN ENDS HERE"; exit 1; }
mutant "a combined SELECT has no unit" records/statement.rs "declared(token).filter(|_| !compound)?" "declared(token)?" $Q
mutant "a collection that is not released whole" records/statement.rs "if !query.released_whole(&collection)? {" "if false {" $Q
mutant "a join in another release" records/statement.rs "if opened > 1 && !policy.compared && policy.sqlite != rusqlite::version() {" "if false {" $Q
mutant "the row that a reference names" records/statement.rs "if relation.columns[place].from == Origin::Target {" "if false {" $Q
mutant "a list that shows no link" records/statement.rs "let shown = if spec.links() { visible(value, Some(spec), &query.links) } else { Some(value) };" "let shown = Some(spec.project(value, &query.links, false));" $Q
mutant "a link as JSON text" records/statement.rs "Kind::Enum | Kind::Link, J::Str(text)) => Some" "Kind::Enum, J::Str(text)) => Some" $Q
mutant "a dead link in a cell" records/statement.rs "query.proved(&rows)?;" "" $Q
mutant "a dead link in a list" records/statement.rs 'kind == "array" || kind == "object"' 'kind == "object"' $Q
mutant "the room for Python's note" records/statement.rs "if links && used + policy.links_note > policy.result_bytes {" "if false {" $Q
mutant "a Z where another field holds the offset" records/statement.rs "Some(J::Null) if text.ends_with('Z') => None," "" $Q
mutant "an offset that nobody knows" records/statement.rs 'matches!(text, "Z" | "-00:00")' 'matches!(text, "Z")' $Q
mutant "a Z as an offset" records/statement.rs 'matches!(text, "Z" | "-00:00")' 'matches!(text, "-00:00")' $Q
mutant "the offset of another field" records/statement.rs "Some(J::Str(offset)) => supplied(offset)," "Some(J::Str(_)) => own," $Q
mutant "the rows of two collections" records/statement.rs "left -= part.0;" "" $Q
mutant "two columns with other units" records/statement.rs "*known = None," "*known = unit.as_deref()," $Q
if [ $LEFT = 0 ]; then echo "ALL MUTANTS CAUGHT"; else echo "SOME MUTANTS LEFT"; exit 1; fi

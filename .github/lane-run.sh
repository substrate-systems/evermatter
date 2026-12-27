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
mutant "the order of the list" search/browse.rs "p.updated DESC, p.path DESC" "p.updated DESC, p.path" $P
mutant "the newest page of a file" search/browse.rs "if !own || (day, member) > (&updated, &path)" "if !own" $P
mutant "the last scene of a video" search/browse.rs "ORDER BY updated DESC, path DESC" "ORDER BY updated, path" $P
mutant "a page of a file in the list" search/browse.rs "source.filter(|_| recalled || holds)" "source.filter(|_| false)" $P
mutant "a page for navigation" search/browse.rs "own && pages.admissible(&path)?" "own" $P
mutant "a filter on the list" search/browse.rs "IS NOT NULL{wanted} " "IS NOT NULL AND (1=1 OR (1=1{wanted})) " $P
if [ $LEFT = 0 ]; then echo "ALL MUTANTS CAUGHT"; else echo "SOME MUTANTS LEFT"; exit 1; fi

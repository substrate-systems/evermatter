export CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$PWD/native/read-engine/target}" T=$(mktemp -d) M=native/read-engine/Cargo.toml S=native/read-engine/src; mkdir -p /tmp/ct
export EVERMATTER_READ_ENGINE_BINARY=$CARGO_TARGET_DIR/debug/evermatter-read EVERMATTER_DISABLE_EMBEDDINGS=1 LEFT=0
ulimit -Sn 8192 || ulimit -Sn "$(ulimit -Hn)"
cargo --version && cargo build --locked --manifest-path $M > $T/build.txt 2>&1 || { tail -20 $T/build.txt; echo "NO ENGINE"; exit 1; }
# The tests below `tests/` load their own conftest.
tested() { local with="-p conftest"; case $1 in tests/*) with=;; esac; TMPDIR=/tmp/ct PYTHONPATH=src:tests:benchmarks:native python -m pytest $with -q --timeout=900 --tb=short -rf -n 3 "$@"; }
# mutant NAME FILE FROM TO TESTS...: the rule changed in one place must make one of these tests fail.
mutant() {
  local name=$1 file=$2 from=$3 to=$4; shift 4; cp "$file" $T/kept
  FROM=$from TO=$to python - "$file" <<'E' || { echo "MUTANT $name: THE TEXT IS NOT THERE ONCE"; LEFT=1; return; }
import os, sys
text = open(sys.argv[1]).read()
if text.count(os.environ["FROM"]) != 1:
    sys.exit(1)
open(sys.argv[1], "w").write(text.replace(os.environ["FROM"], os.environ["TO"]))
E
  if cargo build --locked --manifest-path $M > $T/build.txt 2>&1; then
    tested "$@" -x > $T/out.txt 2>&1
    local code=$?
    if [[ $code = [12] ]] && grep -qaE "^FAILED" $T/out.txt; then echo "MUTANT $name: red as it must be, at $SECONDS s"; grep -aE "^FAILED|^E  " $T/out.txt | cut -c1-260 | sort -u | head -4
    else echo "MUTANT $name: exit $code, NOT CAUGHT, at $SECONDS s"; tail -3 $T/out.txt | cut -c1-300; LEFT=1; fi
  else echo "MUTANT $name: DOES NOT BUILD"; grep -aE -A6 "^error" $T/build.txt | head -12; LEFT=1; fi
  cp $T/kept "$file"
}
L="native/test_page_links_parity.py -k links_of_a_page_are_the_ones" R="native/test_page_roles_parity.py -k shows_a_part_of"
D="tests/test_read_door_serve.py -k decided"
# The unchanged code first: a test that is red without a mutant would make each mutant look caught.
for set in "$L" "$R" "$D"; do
  tested $set > $T/control.txt 2>&1; code=$?
  echo "CONTROL $set: exit $code, at $SECONDS s"; grep -aE "^FAILED|^E  | passed| failed" $T/control.txt | cut -c1-400 | head -20
  [ $code = 0 ] || { echo "RED WITHOUT A MUTANT: THE RUN ENDS HERE"; exit 1; }
done
mutant "a link outside the shown part names its code" $S/shown.rs "if masked[from + at] == b' ' { ' ' } else { letter };" "if masked[from + at] == 0 { ' ' } else { letter };" $R
mutant "the bound refuses the last page that it allows" $S/backlinks.rs "sources.len() > reader.state.store.linking_pages" "sources.len() >= reader.state.store.linking_pages" $L
mutant "no bound" $S/backlinks.rs "sources.len() > reader.state.store.linking_pages" "sources.len() > 10 * reader.state.store.linking_pages" $L
mutant "a failed derivation reads as a short wait" $S/backlinks.rs "Some(true) => Err(Reason::DerivationFailed)" "Some(true) => Err(Reason::DerivationBehind)" $L
W=src/evermatter/read_door_serve.py
mutant "a part of the pages leaves undecided" $W "        released |= egress.release_among(" "        released |= set(paths) if len(paths) > 1 else egress.release_among(" $D
mutant "a page that may leave shortened is held back" $W "level=egress.LEVEL_FULL if whole else egress.RELEASE_FLOOR)" "level=egress.LEVEL_FULL)" $D
mutant "each page is decided alone" $W "RELEASE_PAGES = 50" "RELEASE_PAGES = 1" $D
mutant "no look at the time between two parts" $W "        if start:" "        if start < 0:" $D
mutant "no look at the time between two sources" $W "            continue
        _in_time(attempt)" "            continue" $D
if [ $LEFT = 0 ]; then echo "ALL CAUGHT"; else echo "NOT ALL CAUGHT"; exit 1; fi

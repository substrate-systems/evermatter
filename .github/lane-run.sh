export CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$PWD/native/read-engine/target}" T=$(mktemp -d) RED= M=native/read-engine/Cargo.toml; mkdir -p /tmp/ct
export EVERMATTER_READ_ENGINE_BINARY=$CARGO_TARGET_DIR/debug/evermatter-read EVERMATTER_DISABLE_EMBEDDINGS=1
[ ! -e /proc/sys/kernel/apparmor_restrict_unprivileged_userns ] || sudo -n sysctl -w kernel.apparmor_restrict_unprivileged_userns=0 || true
unshare -Urm true && echo 'user namespaces: yes' || echo 'user namespaces: NO'
. infra/tool-versions.env; ruff() { uvx --from "ruff==$RUFF_VERSION" ruff "$@"; }
# Clippy judges the files that this change touches; the ones before it have their own findings.
own() { printf '%s\n' src/backlinks.rs src/main.rs src/protocol.rs src/read.rs src/records.rs src/search/mod.rs src/shown.rs  > $T/own.txt; test -s $T/own.txt && grep -aF -f $T/own.txt $1; }
ulimit -Sn 8192 || ulimit -Sn "$(ulimit -Hn)"
cargo build --locked --manifest-path $M > $T/build.txt 2>&1 && test -x $EVERMATTER_READ_ENGINE_BINARY || { grep -aE -A12 "^(error|warning)" $T/build.txt | head -90; tail -5 $T/build.txt; echo "RED: NO ENGINE, THE RUN ENDS HERE"; exit 1; }
grep -aE -A8 "^warning" $T/build.txt | head -40
said() { echo "$1 exit $2, at $SECONDS s"; grep -qaE " passed| failed|^test result" $T/$1.txt || tail -8 $T/$1.txt | cut -c1-300; grep -aE "^FAILED|^ERROR|^SKIPPED| passed| failed|^test result" $T/$1.txt | cut -c1-400 | head -60; grep -aE "^E  |panicked" $T/$1.txt | cut -c1-900 | head -80; }
native() { local name=$1 with="-p conftest"; shift; case $1 in tests/*) with=;; esac; TMPDIR=/tmp/ct PYTHONPATH=src:tests:benchmarks:native python -m pytest $with -q --timeout=1500 --tb=short -rfs -n 4 "$@" > $T/$name.txt 2>&1; local code=$?; said $name $code; return $code; }
ruff check native/test_page_links_parity.py native/test_page_roles_parity.py native/test_query_records_parity.py native/test_read_door_search.py native/test_read_door_service.py native/test_read_page_parity.py native/test_read_units_parity.py native/test_search_parity.py src/evermatter/read_door_serve.py src/evermatter/read_engine_client.py tests/test_read_door_serve.py  || RED="$RED ruff"
cargo clippy --locked --manifest-path $M --all-targets --message-format=short > $T/clippy.txt 2>&1; echo "clippy exit $?, $(grep -acE '^src/.*(warning|error)' $T/clippy.txt) findings in all"; own $T/clippy.txt | sort -u | head -20
cargo test --locked --manifest-path $M > $T/crate.txt 2>&1; code=$?; said crate $code; [ $code = 0 ] || RED="$RED crate"
native reads native/test_page_links_parity.py native/test_read_units_parity.py native/test_page_roles_parity.py native/test_read_page_parity.py native/test_query_records_parity.py native/test_search_parity.py || RED="$RED reads"
group() { local name=$1; shift; TMPDIR=/tmp/ct PYTHONPATH=src:tests:benchmarks:native python -m pytest -q --timeout=900 --tb=short -rfs -n 4 "$@" > $T/$name.txt 2>&1; local code=$?
  echo "$name exit $code, at $SECONDS s"; grep -qaE " passed| failed" $T/$name.txt || tail -8 $T/$name.txt | cut -c1-300
  grep -aE "^FAILED|^ERROR|^SKIPPED|^E  | passed| failed" $T/$name.txt | cut -c1-400 | sort -u | head -60; [ $code = 0 ] || RED="$RED $name"; }
group guards $(grep -v '^#' tests/pr_guard_modules.txt)
group doors tests/test_read_door_serve.py tests/test_read_door_search.py tests/test_read_door_on.py tests/test_read_door_shadow.py
native door native/test_read_door_service.py || RED="$RED door"
native conformance tests/test_read_conformance.py tests/test_every_reading_mode_and_a_closed_folder.py tests/test_reading_modes_are_named.py || RED="$RED conformance"
B=benchmarks/read_conformance/baseline.json; PYTHONPATH=benchmarks python -m read_conformance --write-baseline $T/new.json --compare $B > $T/board.txt 2>&1; code=$?; echo "board exit $code, at $SECONDS s"; tail -30 $T/board.txt | cut -c1-300; [ $code = 0 ] || RED="$RED board"
# The baseline in the commit is the one that this run writes.
diff $B $T/new.json || RED="$RED baseline"
if [ -n "$RED" ]; then echo "RED:$RED"; exit 1; fi; echo "ALL GREEN: links alone"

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

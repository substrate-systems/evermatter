export CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$PWD/native/read-engine/target}" T=$(mktemp -d) RED= M=native/read-engine/Cargo.toml; mkdir -p /tmp/ct
export EVERMATTER_READ_ENGINE_BINARY=$CARGO_TARGET_DIR/debug/evermatter-read EVERMATTER_DISABLE_EMBEDDINGS=1
[ ! -e /proc/sys/kernel/apparmor_restrict_unprivileged_userns ] || sudo -n sysctl -w kernel.apparmor_restrict_unprivileged_userns=0 || true
unshare -Urm true && echo 'user namespaces: yes' || echo 'user namespaces: NO'
. infra/tool-versions.env; ruff() { uvx --from "ruff==$RUFF_VERSION" ruff "$@"; }
# Clippy judges the files that this change touches; the ones before it have their own findings.
own() { printf '%s\n' src/backlinks.rs src/json.rs src/main.rs src/protocol.rs src/read.rs src/recall/mod.rs src/records.rs src/records/statement.rs src/sandbox.rs src/search/browse.rs src/search/filters.rs src/search/mod.rs src/search/query.rs src/shown.rs  > $T/own.txt; test -s $T/own.txt && grep -aF -f $T/own.txt $1; }
ulimit -Sn 8192 || ulimit -Sn "$(ulimit -Hn)"
cargo build --locked --manifest-path $M > $T/build.txt 2>&1 && test -x $EVERMATTER_READ_ENGINE_BINARY || { grep -aE -A12 "^(error|warning)" $T/build.txt | head -90; tail -5 $T/build.txt; echo "RED: NO ENGINE, THE RUN ENDS HERE"; exit 1; }
grep -aE -A8 "^warning" $T/build.txt | head -40
said() { echo "$1 exit $2, at $SECONDS s"; grep -qaE " passed| failed|^test result" $T/$1.txt || tail -8 $T/$1.txt | cut -c1-300; grep -aE "^FAILED|^ERROR|^SKIPPED| passed| failed|^test result" $T/$1.txt | cut -c1-400 | head -60; grep -aE "^E  |panicked" $T/$1.txt | cut -c1-900 | head -80; }
native() { local name=$1 with="-p conftest"; shift; case $1 in tests/*) with=;; esac; TMPDIR=/tmp/ct PYTHONPATH=src:tests:benchmarks:native python -m pytest $with -q --timeout=1500 --tb=short -rfs -n 4 "$@" > $T/$name.txt 2>&1; local code=$?; said $name $code; return $code; }
ruff check benchmarks/read_conformance/engine.py native/test_page_links_parity.py native/test_page_roles_parity.py native/test_query_records_parity.py native/test_read_door_search.py native/test_read_door_service.py native/test_read_page_parity.py native/test_read_units_parity.py native/test_search_parity.py src/evermatter/query_engine/governed_sql.py src/evermatter/read_door_records.py src/evermatter/read_door_serve.py src/evermatter/read_engine_client.py src/evermatter/read_engine_search_state.py src/evermatter/reply_volatile.py tests/test_read_door_serve.py  || RED="$RED ruff"
cargo fmt --manifest-path $M -- --check > $T/fmt.txt 2>&1 || true; cargo clippy --locked --manifest-path $M --all-targets --message-format=short > $T/clippy.txt 2>&1; echo "clippy exit $?"; grep -aE "statement.rs|sandbox.rs" $T/clippy.txt | head -8
native serve tests/test_read_door_serve.py || RED="$RED serve"
native records native/test_query_records_parity.py || RED="$RED records"
native door native/test_read_door_service.py -k "records or shadowed or sample" || RED="$RED door"
# A test that is red without a mutant would make each mutant look caught.
if [ -n "$RED" ]; then echo "RED WITHOUT A MUTANT:$RED"; exit 1; fi
LEFT=0
# mutant NAME FILE FROM TO TESTS...
mutant() {
  local name=$1 file=$2 from=$3 to=$4; shift 4; cp "$file" $T/kept.src
  FROM=$from TO=$to python - "$file" <<'E' || { echo "MUTANT $name: THE TEXT IS NOT THERE ONCE"; LEFT=1; return; }
import os, sys
text = open(sys.argv[1]).read()
if text.count(os.environ["FROM"]) != 1:
    sys.exit(1)
open(sys.argv[1], "w").write(text.replace(os.environ["FROM"], os.environ["TO"]))
E
  if ! cargo build --locked --manifest-path $M > $T/build.txt 2>&1; then echo "MUTANT $name: DOES NOT BUILD"; grep -aE -A6 "^error" $T/build.txt | head; LEFT=1
  elif native mutant "$@" > $T/mutant.out; then echo "MUTANT $name: NOT CAUGHT, at $SECONDS s"; LEFT=1
  elif grep -qaE "^FAILED" $T/mutant.txt; then echo "MUTANT $name: red as it must be, at $SECONDS s"; grep -aE "^FAILED|^E  " $T/mutant.txt | cut -c1-200 | sort -u | head -3
  else echo "MUTANT $name: NO TEST FAILED, IT DID NOT RUN"; tail -3 $T/mutant.txt | cut -c1-200; LEFT=1; fi
  cp $T/kept.src "$file"
}
K="native/test_query_records_parity.py -k kept_copy" S=native/read-engine/src/records/statement.rs G=src/evermatter/query_engine/governed_sql.py
mutant "the engine names no copy" $S 'J::Bool(relation.kept())' 'J::Bool(false)' $K
mutant "the copy of a day" $S 'matches!(column.from, Origin::Key | Origin::Field)' 'column.from != Origin::Target' $K
mutant "the door serves without a copy" src/evermatter/read_door_serve.py 'raise Pass("copy_absent")' 'pass' tests/test_read_door_serve.py -k "new_copy"
mutant "a copy that is not there" $G 'slots is not None and cache.holds(slots) is None' 'False' $K
mutant "a wrong word on a copy" $G 'source["cached"] is not (slots is not None) or ' '' $K
if [ $LEFT = 0 ]; then echo "ALL GREEN, ALL MUTANTS CAUGHT: the kept copies"; else echo "SOME MUTANTS LEFT"; exit 1; fi

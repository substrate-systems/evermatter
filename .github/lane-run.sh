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
native door native/test_read_door_service.py native/test_read_door_search.py native/test_read_door_recall.py native/test_read_engine_store_swap.py || RED="$RED door"
native conformance tests/test_read_conformance.py tests/test_every_reading_mode_and_a_closed_folder.py tests/test_reading_modes_are_named.py || RED="$RED conformance"
B=benchmarks/read_conformance/baseline.json; PYTHONPATH=benchmarks python -m read_conformance --write-baseline $T/new.json --compare $B > $T/board.txt 2>&1; code=$?; echo "board exit $code, at $SECONDS s"; tail -30 $T/board.txt | cut -c1-300; [ $code = 0 ] || RED="$RED board"
# The baseline in the commit is the one that this run writes.
diff $B $T/new.json || RED="$RED baseline"
if [ -n "$RED" ]; then echo "RED:$RED"; exit 1; fi; echo "ALL GREEN: read coverage"

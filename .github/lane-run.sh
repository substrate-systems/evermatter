export CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$PWD/native/read-engine/target}" T=$(mktemp -d) RED= M=native/read-engine/Cargo.toml; mkdir -p /tmp/ct
export EVERMATTER_READ_ENGINE_BINARY=$CARGO_TARGET_DIR/debug/evermatter-read EVERMATTER_DISABLE_EMBEDDINGS=1
[ ! -e /proc/sys/kernel/apparmor_restrict_unprivileged_userns ] || sudo -n sysctl -w kernel.apparmor_restrict_unprivileged_userns=0 || true
unshare -Urm true && echo 'user namespaces: yes' || echo 'user namespaces: NO'
. infra/tool-versions.env; ruff() { uvx --from "ruff==$RUFF_VERSION" ruff "$@"; }
# Clippy judges the files that this change touches; the ones before it have their own findings.
own() { printf '%s\n' src/backlinks.rs src/json.rs src/main.rs src/protocol.rs src/read.rs src/recall/mod.rs src/records.rs src/records/statement.rs src/sandbox.rs src/search/browse.rs src/search/filters.rs src/search/mod.rs src/search/query.rs src/shown.rs  > $T/own.txt; test -s $T/own.txt && grep -aF -f $T/own.txt $1; }
# One finding stood in records.rs before this change.
known() { grep -v '^src/records.rs:.*use of `Some(x).filter'; }
ulimit -Sn 8192 || ulimit -Sn "$(ulimit -Hn)"
python -c "import sys,sqlite3; print(sys.version.split()[0], 'SQLite', sqlite3.sqlite_version)"
cargo build --locked --manifest-path $M > $T/build.txt 2>&1 && test -x $EVERMATTER_READ_ENGINE_BINARY || { grep -aE -A14 "^(error|warning)" $T/build.txt | head -260; tail -5 $T/build.txt; echo "RED: NO ENGINE, THE RUN ENDS HERE"; exit 1; }
grep -aE -A8 "^warning" $T/build.txt | head -40
said() { echo "$1 exit $2, at $SECONDS s"; grep -qaE " passed| failed|^test result" $T/$1.txt || tail -8 $T/$1.txt | cut -c1-300; grep -aE "^FAILED|^ERROR|^SKIPPED| passed| failed|^test result" $T/$1.txt | cut -c1-400 | head -60; grep -aE "^E  |panicked" $T/$1.txt | cut -c1-900 | head -80; }
native() { local name=$1 with="-p conftest"; shift; case $1 in tests/*) with=;; esac; TMPDIR=/tmp/ct PYTHONPATH=src:tests:benchmarks:native python -m pytest $with -q --timeout=900 --tb=short -rfs -n 4 "$@" > $T/$name.txt 2>&1; local code=$?; said $name $code; return $code; }
ruff check benchmarks/read_conformance/engine.py native/test_page_links_parity.py native/test_page_roles_parity.py native/test_query_records_parity.py native/test_read_door_search.py native/test_read_door_service.py native/test_read_page_parity.py native/test_read_units_parity.py native/test_search_parity.py src/evermatter/read_door_records.py src/evermatter/read_door_serve.py src/evermatter/read_engine_client.py src/evermatter/read_engine_search_state.py src/evermatter/reply_volatile.py tests/test_read_door_serve.py  || RED="$RED ruff"
cargo clippy --locked --manifest-path $M --all-targets --message-format=short > $T/clippy.txt 2>&1; echo "clippy exit $?, $(grep -acE '^src/.*(warning|error)' $T/clippy.txt) findings in all"; if own $T/clippy.txt | known; then RED="$RED clippy"; fi
cargo test --locked --manifest-path $M > $T/crate.txt 2>&1; code=$?; said crate $code; [ $code = 0 ] || { grep -aE -A14 "^---- |panicked at" $T/crate.txt | head -60; RED="$RED crate"; }
native records native/test_query_records_parity.py || RED="$RED records"
native reads native/test_page_links_parity.py native/test_page_roles_parity.py native/test_read_page_parity.py || RED="$RED reads"
native search native/test_search_parity.py || RED="$RED search"
native door native/test_read_door_search.py native/test_read_door_service.py -k "search or records or shadowed or sample" || RED="$RED door"
native serve tests/test_read_door_serve.py || RED="$RED serve"
B=benchmarks/read_conformance/baseline.json; PYTHONPATH=benchmarks python -m read_conformance --write-baseline $T/new.json --compare $B > $T/board.txt 2>&1; code=$?; echo "board exit $code, at $SECONDS s"; tail -30 $T/board.txt | cut -c1-300; [ $code = 0 ] || RED="$RED board"
# The baseline in the commit is the one that this run writes.
diff $B $T/new.json || RED="$RED baseline"
if [ -n "$RED" ]; then echo "RED:$RED"; exit 1; fi; echo "ALL GREEN: links, the newest pages and statements"

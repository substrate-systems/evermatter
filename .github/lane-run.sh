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
ruff check src/evermatter/read_door_records.py src/evermatter/read_door_serve.py tests/test_read_door_serve.py native/test_query_records_parity.py || RED="$RED ruff"
native serve tests/test_read_door_serve.py || RED="$RED serve"
native records native/test_query_records_parity.py || RED="$RED records"
native door native/test_read_door_service.py -k "records or shadowed or sample" || RED="$RED door"
# The door must neither know a call that the engine answers, nor miss one that it knows today.
D=src/evermatter/read_door_records.py; cp $D $T/kept.py
sed -i 's/"continuation", "detail"/"detail"/' $D; cmp -s $D $T/kept.py && RED="$RED mutant-1-not-made"
if native knows-too-much native/test_query_records_parity.py -k "walk" > $T/m1.txt; then RED="$RED mutant-1"; else echo "MUTANT 1: red as it must be"; fi; cp $T/kept.py $D
sed -i 's/    if beyond := .*/    if beyond := []:/' $D; cmp -s $D $T/kept.py && RED="$RED mutant-2-not-made"
if native knows-nothing native/test_query_records_parity.py -k "never" > $T/m2.txt || native waits tests/test_read_door_serve.py -k "never" >> $T/m2.txt; then RED="$RED mutant-2"; else echo "MUTANT 2: red as it must be"; fi; cp $T/kept.py $D
grep -aE " passed| failed" $T/m1.txt $T/m2.txt | cut -c1-200
if [ -n "$RED" ]; then echo "RED:$RED"; exit 1; fi; echo "ALL GREEN: the door's early refusal"

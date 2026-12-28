export PYTHONPATH=src:tests:benchmarks EVERMATTER_DISABLE_EMBEDDINGS=1
export T=/tmp/ct; mkdir -p "$T"
export XDG_STATE_HOME="$T/state" XDG_CONFIG_HOME="$T/config" XDG_DATA_HOME="$T/data" TMPDIR="$T"
ulimit -Sn 8192 || ulimit -Sn "$(ulimit -Hn)"
# Each failed test is written down when it fails, so that a step which reaches its time limit still names them.
mkdir -p "$T/plugin"
cat > "$T/plugin/lane_failures.py" <<'PY'
import os


def pytest_runtest_logreport(report):
    if not report.failed or "PYTEST_XDIST_WORKER" in os.environ:
        return
    with open(os.environ["LANE_FAILED"], "a", encoding="utf-8") as names:
        names.write(report.nodeid + "\n")
    with open(os.environ["LANE_FAILED"] + ".text", "a", encoding="utf-8") as text:
        last = "\n".join(report.longreprtext.splitlines()[-45:])
        text.write(f"--- {report.nodeid} [{report.when}]\n{last}\n")
PY
worst=0
step() {  # step NAME SECONDS COMMAND...
    local name=$1 seconds=$2 code; shift 2
    echo "=== $name $(date +%T)"
    timeout -k 20 "$seconds" "$@"; code=$?
    echo "EXIT $name $code"
    [ "$code" = 0 ] || worst=1
}
run() {  # run NAME SECONDS PYTEST-ARGS...
    local name=$1 seconds=$2; shift 2
    export LANE_FAILED="$T/failed-$name"
    step "$name" "$seconds" env PYTHONPATH="$PYTHONPATH:$T/plugin" python -m pytest -p lane_failures -q --tb=short -rs "$@"
    [ -f "$LANE_FAILED" ] || return 0
    sed "s/^/RED $name /" "$LANE_FAILED"
    head -c 60000 "$LANE_FAILED.text"
}
again() {  # again NAME: the failed tests of the step NAME alone, one after another, then the same against the source of HEAD^
    [ -s "$T/failed-$1" ] || return 0
    local kept=$worst
    sort -u "$T/failed-$1" | head -40 > "$T/again-$1"
    mapfile -t names < "$T/again-$1"
    run "$1-alone" 900 --timeout 300 "${names[@]}"
    git checkout -q HEAD^ -- src
    run "$1-on-the-public-source" 900 --timeout 300 "${names[@]}"
    git checkout -q HEAD -- src
    worst=$kept
}
export CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$PWD/native/read-engine/target}"
manifest=native/read-engine/Cargo.toml
if ! command -v strace >/dev/null; then
    sudo -n apt-get install -y strace || echo 'No strace for the directory-entry probes'
fi
cargo test --locked --no-run --manifest-path "$manifest" > "$T/build.log" 2>&1
built=$?
grep -E '^(error|warning)' -A 12 "$T/build.log" | head -200
echo "EXIT build-tests $built"
# Where the crate's own tests do not build, the tests against the program still say what they can.
[ "$built" = 0 ] || worst=1
if [ "$built" = 0 ]; then
    export EVERMATTER_SAVE_TEST_BINARY=$(sed -n 's/.*unittests src.main.rs (\(.*\)).*/\1/p' "$T/build.log" | tail -1)
    [ -x "$EVERMATTER_SAVE_TEST_BINARY" ] || exit 2
    step crate 900 cargo test --locked --manifest-path "$manifest" -- save:: record:: note:: source::
fi
cargo build --release --locked --manifest-path "$manifest" || exit 2
export EVERMATTER_READ_ENGINE_BINARY="$CARGO_TARGET_DIR/release/evermatter-read"
# The service sends no save to the core on the SQLite of a hosted runner.
library=$(bash native/shared_store_sqlite.sh "$T") || { echo "RED no SQLite"; exit 2; }
[ -z "$library" ] || export LD_PRELOAD=$library
python -c 'import sqlite3; print("SQLITE", sqlite3.sqlite_version)'
part() {  # part NAME SECONDS PYTEST-ARGS...: one of four beside each other, its output kept until all are done
    local name=$1 seconds=$2; shift 2
    while [ "$(jobs -rp | wc -l)" -ge 4 ]; do wait -n; done
    ( worst=0; run "$name" "$seconds" -p conftest --timeout 1500 --basetemp "$T/base-$name" "$@"; exit "$worst" ) > "$T/out-$name" 2>&1 &
}
saves=native/test_served_saves.py
part once 1200 native/test_save_once.py
part route 3600 native/test_save_route.py
part hostile 1800 native/test_save_commit_hostile.py
part chain-note 2400 native/test_save_chain.py -k "note or recap"
part chain-text 2400 native/test_save_chain.py -k "remark or edit"
part chain-row 2400 native/test_save_chain.py -k "row or plan"
part commit 1200 native/test_save_commit.py
part protocol 1200 native/test_save_protocol.py native/test_review_SA1.py native/test_review_SA2.py native/test_review_SA3.py
part served-remark 1800 "$saves" -k "add_observation and root"
part served-note 2400 "$saves" -k "create_note and root"
part served-edit 1800 "$saves" -k "edit_note and root"
part served-row 1800 "$saves" -k "add_record and root"
wait
for out in "$T"/out-*; do cat "$out"; done
grep -q "^RED\|^EXIT .* [1-9]" "$T"/out-* && worst=1
exit "$worst"

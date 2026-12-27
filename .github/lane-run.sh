#!/usr/bin/env bash
set -euo pipefail
cd "$W"
export CARGO_TARGET_DIR="$T/target"
export PYTHONPATH=src:tests:benchmarks:native
manifest=native/read-engine/Cargo.toml
uv sync --frozen --python 3.13 -q
python --version

status=0
run() {
    local label=$1 rc=0
    shift
    echo "BEGIN $label"
    "$@" || rc=$?
    echo "END $label exit=$rc seconds=$SECONDS"
    if (( rc != 0 )); then status=1; fi
}

cargo build --locked --manifest-path "$manifest"
export EVERMATTER_READ_ENGINE_BINARY="$CARGO_TARGET_DIR/debug/evermatter-read"
part() {
    local label=$1 lines=$2 rc=0
    shift 2
    python -m pytest -p conftest -q -rfE --tb=short "$@" > "$T/$label.txt" 2>&1 || rc=$?
    if (( rc != 0 )); then status=1; fi
    grep -aE "^[=0-9 ].*(passed|failed|error).* in " "$T/$label.txt" || true
    grep -aE "^(FAILED|ERROR) " "$T/$label.txt" | cut -c1-290 | head -6 || true
    grep -aE "^E  " "$T/$label.txt" | cut -c1-900 | awk '!seen[$0]++' | fold -w 270 | tail -"$lines" | sed "s/^/FAILED why $label: /" || true
}
part bin 10 -n 3 --dist worksteal native/test_save_bin.py
part classify 4 -n 3 --dist worksteal native/test_note_classify.py
part lifecycle 6 -n 3 --dist worksteal native/test_lifecycle_saves.py
exit "$status"

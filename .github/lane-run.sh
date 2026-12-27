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
    python -m pytest -p conftest -q -rN --tb=short "$@" > "$T/$label.txt" 2>&1 || rc=$?
    if (( rc != 0 )); then status=1; fi
    grep -aE "^[=0-9 ].*(passed|failed|error).* in " "$T/$label.txt" || true
    grep -aE "^E  |^ *Diff\(|[A-Za-z]+Error: |^\| .state|^\| .store|refused_by|AssertionError" "$T/$label.txt" | cut -c1-900 |
        awk '!seen[$0]++' | fold -w 270 | head -"$lines" | sed "s/^/FAILED why $label: /"
}
part bin 14 -n 3 --maxfail=4 native/test_save_bin.py -k 'gone_for_the_service or leaves_the_rows_and_files'
part classify 8 'native/test_note_classify.py' -k 'goes_back_by_name and nested'
part lifecycle 16 native/test_lifecycle_saves.py -k 'nested-2'
exit "$status"

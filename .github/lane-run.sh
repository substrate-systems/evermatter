SHARD=b
set -uo pipefail

MANIFEST=native/read-engine/Cargo.toml
SAVE=native/read-engine/src/save
SCRATCH=$(mktemp -d /tmp/save-lineage.XXXXXX)
export CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$PWD/native/read-engine/target}"
export EVERMATTER_DISABLE_EMBEDDINGS=1 PYTHONPATH="$PWD/src:$PWD/tests:$PWD/benchmarks:$PWD/native"
export CARGO_PROFILE_RELEASE_INCREMENTAL=true CARGO_PROFILE_TEST_INCREMENTAL=true
export XDG_STATE_HOME="$SCRATCH/state" XDG_CONFIG_HOME="$SCRATCH/config" XDG_DATA_HOME="$SCRATCH/data"
export TMPDIR="$SCRATCH"
ulimit -Sn 8192 || ulimit -Sn "$(ulimit -Hn)"
cp "$SAVE/lineage.rs" "$SAVE/lease.rs" "$SCRATCH/"
(while sleep 90; do echo "matrix still running"; done) &
heartbeat=$!
restore() { cp "$SCRATCH/lineage.rs" "$SCRATCH/lease.rs" "$SAVE/"; }
trap 'restore; kill "$heartbeat" 2>/dev/null || true' EXIT

LD_PRELOAD=$(bash native/shared_store_sqlite.sh "$SCRATCH" 2>"$SCRATCH/sqlite.txt") || {
    tail -40 "$SCRATCH/sqlite.txt"
    exit 2
}
export LD_PRELOAD

compile() {
    local label=$1
    cargo test --no-run --locked --message-format=json --manifest-path "$MANIFEST" \
        >"$SCRATCH/test-build.json" 2>"$SCRATCH/test-build.txt" || {
        echo "$label RUST BUILD FAILED"
        tail -40 "$SCRATCH/test-build.txt"
        return 1
    }
    EVERMATTER_SAVE_TEST_BINARY=$(python - "$SCRATCH/test-build.json" <<'PY'
import json
import sys
with open(sys.argv[1]) as messages:
    print(next(m["executable"] for m in map(json.loads, messages)
               if m.get("executable") and m["profile"]["test"]))
PY
    ) || return 1
    export EVERMATTER_SAVE_TEST_BINARY
    test -x "$EVERMATTER_SAVE_TEST_BINARY"
}

engine() {
    local label=$1
    cargo build --release --locked --manifest-path "$MANIFEST" >"$SCRATCH/engine-build.txt" 2>&1 || {
        echo "$label PYTHON ENGINE BUILD FAILED"
        tail -30 "$SCRATCH/engine-build.txt"
        return 1
    }
    export EVERMATTER_READ_ENGINE_BINARY="$CARGO_TARGET_DIR/release/evermatter-read"
    test -x "$EVERMATTER_READ_ENGINE_BINARY"
}

rust_tests() {
    local label=$1 filter=$2 result
    (cd native/read-engine && timeout 180 "$EVERMATTER_SAVE_TEST_BINARY" "$filter") >"$SCRATCH/rust.txt" 2>&1
    result=$?
    echo "$label RUST exit $result"
    grep -aE '^test result:|^test .* FAILED' "$SCRATCH/rust.txt" || tail -30 "$SCRATCH/rust.txt"
    if [ "$label" = control ] && [ "$result" -ne 0 ]; then tail -45 "$SCRATCH/rust.txt"; fi
    return "$result"
}

python_tests() {
    local label=$1 stage=$2 result
    shift 2
    timeout -s INT -k 30 1800 python -m pytest -p conftest -n 4 -q --tb=short -rfs --timeout=720 \
        "$@" >"$SCRATCH/python.txt" 2>&1
    result=$?
    echo "$label PYTHON $stage exit $result"
    grep -aE '^FAILED |^ERROR |^SKIPPED |[0-9]+ (passed|failed|skipped|errors?)' "$SCRATCH/python.txt" | tail -40
    if ! grep -qaE '[0-9]+ (passed|failed|skipped|errors?)' "$SCRATCH/python.txt"; then tail -30 "$SCRATCH/python.txt"; fi
    if [ "$result" = 1 ] && grep -qaE '^FAILED .*' "$SCRATCH/python.txt" && ! grep -qaE '^ERROR .*' "$SCRATCH/python.txt"; then
        return 1
    fi
    if [ "$result" != 0 ] || ! grep -qaE '[1-9][0-9]* passed' "$SCRATCH/python.txt"; then
        tail -35 "$SCRATCH/python.txt"
        return 2
    fi
}

plant() {
    local file=$1 before=$2 after=$3
    python - "$SAVE/$file.rs" "$before" "$after" <<'PY'
import re
import sys
from pathlib import Path
path = Path(sys.argv[1])
before, after = sys.argv[2:]
text = path.read_text()
if before.startswith("body:"):
    function = before.removeprefix("body:")
    pattern = rf"((?:pub )?fn {re.escape(function)}\([^\n]*\) -> [^\n]* \{{\n).*?^\}}"
    text, changed = re.subn(pattern, lambda match: match[1] + f"    {after}\n}}", text, flags=re.M | re.S)
    assert changed == 1, (function, changed)
else:
    assert text.count(before) == 1, (before, text.count(before))
    text = text.replace(before, after)
path.write_text(text)
PY
}

failed=0
fault() {
    local label=$1 file=$2 before=$3 after=$4 rust_rc python_rc
    echo "BEGIN $label"
    restore
    if ! plant "$file" "$before" "$after" || ! compile "$label"; then
        failed=1
        return
    fi
    rust_tests "$label" "save::${file}::tests::"
    rust_rc=$?
    if [ "$rust_rc" != 101 ] || ! grep -qaE '^test result: FAILED.*[1-9][0-9]* failed' "$SCRATCH/rust.txt"; then
        echo "$label RUST NOT PROVEN"
        failed=1
    fi
    engine "$label" || { failed=1; return; }
    if [ "$file" = lease ]; then
        python_tests "$label" focused -x native/test_save_protocol.py native/test_save_once.py
    else
        python_tests "$label" focused -x native/test_save_commit_hostile.py native/test_save_sensitivity.py
    fi
    python_rc=$?
    if [ "$python_rc" = 0 ]; then
        python_tests "$label" full -x native/test_save_*.py
        python_rc=$?
    fi
    if [ "$python_rc" = 2 ]; then failed=1; fi
    echo "END $label RUST=$rust_rc PYTHON=$python_rc"
}

echo "BEGIN control"
compile control && rust_tests control save:: || exit 2
engine control || exit 2
if [ "$SHARD" = a ]; then
    python_tests control full native/test_save_*.py
    control=$?
    if [ "$control" -ne 0 ]; then
        echo "PYTHON CONTROL FAILED: compare mutant failures with control before counting"
        failed=1
    fi
fi
echo "END control"

if [ "$SHARD" = a ]; then
    fault no-naming-proof lineage body:keep_naming 'Ok(())'
    fault no-lineage-write lineage body:write 'Ok(())'
    fault no-names lineage body:names 'Ok(())'
    fault no-citation lineage body:cite 'Ok(())'
    fault no-retirement-guard lineage body:takes_no_retired_class 'Ok(())'
    fault item-zero lineage body:item 'Ok(0)'
    fault item-one lineage body:item 'Ok(1)'
    fault item-negative lineage body:item 'Ok(-1)'
    fault wrong-row-table lineage 'row.table == table' 'row.table != table'
    fault wrong-claim-direction lineage 'row.cell("reverse") == Some(&Cell::Int(1))' 'row.cell("reverse") != Some(&Cell::Int(1))'
    fault wrong-name-priority lineage '*is_prior == names.contains(key.as_str())' '*is_prior != names.contains(key.as_str())'
    fault only-self-citations lineage 'edges.retain(|(citer, target, ..)| citer != target)' 'edges.retain(|(citer, target, ..)| citer == target)'
else
    fault wrong-class-change lineage 'if !held.iter().map' 'if held.iter().map'
    fault wrong-prior-class lineage 'if !held.is_empty()' 'if held.is_empty()'
    fault only-existing-names lineage 'filter(|key| !held.contains_key(*key))' 'filter(|key| held.contains_key(*key))'
    fault only-existing-claims lineage 'filter(|((key, is_reverse), _)| !is_held(key, *is_reverse))' 'filter(|((key, is_reverse), _)| is_held(key, *is_reverse))'
    fault covering-includes-expiry lease '&& boot_ns() < self.expires_ns' '&& boot_ns() <= self.expires_ns'
    fault held-includes-expiry lease '|(_, grant)| boot_ns() < grant.expires_ns' '|(_, grant)| boot_ns() <= grant.expires_ns'
    fault boot-zero lease body:boot_ns '0'
    fault boot-one lease body:boot_ns '1'
    fault boot-scale-plus lease 'now.tv_sec as u64 * 1_000_000_000' 'now.tv_sec as u64 + 1_000_000_000'
    fault boot-scale-divide lease 'now.tv_sec as u64 * 1_000_000_000' 'now.tv_sec as u64 / 1_000_000_000'
    fault boot-fraction-minus lease '+ now.tv_nsec as u64' '- now.tv_nsec as u64'
    fault boot-fraction-multiply lease '+ now.tv_nsec as u64' '* now.tv_nsec as u64'
fi
restore
git diff --exit-code HEAD -- "$SAVE/lease.rs" "$SAVE/lineage.rs" || failed=1
exit "$failed"

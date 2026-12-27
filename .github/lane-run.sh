set -eu
export CARGO_TARGET_DIR="$T/target" PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$W/src"
export EVERMATTER_READ_ENGINE_BINARY="$CARGO_TARGET_DIR/release/evermatter-read"
cargo build --release --locked --manifest-path native/read-engine/Cargo.toml > "$T/cargo.log" 2>&1 || { tail -30 "$T/cargo.log"; exit 1; }
python scripts/validate-public-artifacts.py --repository
export TMPDIR=$(mktemp -d /tmp/r.XXXXXX)
# First a small one, so that a fault of the script shows in a minute.
python -u native/rehearse_cell_engine.py "$TMPDIR/small" --pages 200
rc=0; python -u native/rehearse_cell_engine.py "$TMPDIR/full" || rc=$?
code=$rc
red() {  # NAME FILE SED: the test must fail once only this line is taken out
    sed -i "$3" "$2"
    if git diff --quiet -- "$2"; then echo "NOTHING TAKEN OUT: $1"; code=1; fi
    if PYTHONPATH="$W/src:$W/tests" python -m pytest -q --tb=line tests/test_cloud_cell.py -k no_second_child; then echo "NOT RED: $1"; code=1; else echo "RED WITHOUT $1"; fi
    git checkout -q -- "$2"
}
S=src/evermatter/read_engine_supervisor.py
red state "$S" '/No read goes to a child/d'
red loop "$S" 's/while self.process is process:/while False:/'
exit "$code"

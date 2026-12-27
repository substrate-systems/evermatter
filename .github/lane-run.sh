set -eu
failed=0
run() {
    label=$1
    shift
    echo "RUN $label"
    if "$@"; then
        echo "EXIT $label 0"
    else
        code=$?
        echo "EXIT $label $code"
        failed=1
    fi
}
M=native/read-engine/Cargo.toml
proof=$(mktemp -d)
export CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$PWD/native/read-engine/target}"
export EVERMATTER_DISABLE_EMBEDDINGS=1 PYTHONPATH=src:benchmarks:tests:native
export XDG_STATE_HOME="$proof/state" XDG_CONFIG_HOME="$proof/config" XDG_DATA_HOME="$proof/data"
export EVERMATTER_READ_ENGINE_BINARY="$CARGO_TARGET_DIR/release/evermatter-read"
run replies python -m pytest -q --tb=short -rfs tests/test_save_reply_contract.py
run crate cargo test --locked --manifest-path "$M"
cargo build --release --locked --manifest-path "$M"
export LD_PRELOAD
LD_PRELOAD=$(bash native/shared_store_sqlite.sh "$proof")
run wire python -m pytest -q -p conftest --tb=short -rfs native/test_save_protocol.py
run fallback python -m pytest -q -p conftest --tb=short -rfs native/test_save_route.py -k 'test_a_core_that_fails and bad_frame'
run served python -m pytest -v -p conftest --tb=short -rfs native/test_served_saves.py \
    -k 'test_a_save_of_the_engine_stores and (create_note or edit_note or add_record)' --basetemp="$proof/served"
python - "$proof/served" <<'PY'
import json
import sys
from pathlib import Path

reports = list(Path(sys.argv[1]).rglob("conformance.json"))
assert reports, "No served comparisons ran."
for report in sorted(reports):
    board = json.loads(report.read_text())
    for name in ("create_note", "edit_note", "add_record"):
        if name in board["by_save"]:
            print(report.parent.name, name, board["by_save"][name])
    print("SERVED", report.parent.name, {name: board[name] for name in ("steps", "matched", "different", "uncompared")})
PY
exit "$failed"

set -eu
export CARGO_TARGET_DIR="$T/target" EVERMATTER_DISABLE_EMBEDDINGS=1 PYTHONDONTWRITEBYTECODE=1
export PYTHONPATH="$W/src:$W/tests:$W/native:$W/benchmarks"
cargo build --locked --manifest-path native/read-engine/Cargo.toml > "$T/cargo.log" 2>&1 || { tail -30 "$T/cargo.log"; exit 1; }
cat > "$T/pairs.py" <<'PY'
"""Run the pair script from a release directory, as a cell has one. The script's last line of output goes on."""
import json
import os
import subprocess
import sys
from pathlib import Path

from read_door_service import make_release
from test_cell_read_engine import ADMITS

tree, work, engine = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
work.mkdir()
python = make_release(work / "release", engine)
# This machine may swap and may set no memory limit, so the one check of a container's limits is replaced, as in the native tests.
(work / "site").mkdir()
(work / "site/sitecustomize.py").write_text(ADMITS)
env = {"PATH": os.environ["PATH"], "HOME": str(work), "TMPDIR": str(work), "PYTHONDONTWRITEBYTECODE": "1",
       "PYTHONPATH": f"{work / 'site'}:{tree / 'tests'}"}
passed = 0
for shape, pairs, expected in (("small", 40, 1), ("small", 300, 0), ("middle", 300, 0)):
    done = subprocess.run([python, tree / "scripts/rehearse_cell_read_comparison.py", shape, "--pairs", str(pairs)],
                          env=env, capture_output=True, text=True, timeout=900)
    print(f"--- {shape}, {pairs} pairs: exit {done.returncode}, expected {expected}", flush=True)
    try:
        said = json.loads(done.stdout.splitlines()[-1])
        for name in ("different_requests_equal", "equal_forms", "not_equal", "counts", "after_restart_equal", "child_restarted",
                     "python_asked_again_while_busy", "paced_and_yielded", "missing_refused_by", "withheld_refused_by"):
            print(name, json.dumps(said[name]), flush=True)
        passed += done.returncode == expected
    except (IndexError, ValueError):
        print(done.stdout[-2000:], done.stderr[-5000:], flush=True)
print(f"{passed} passed, {3 - passed} failed")
sys.exit(passed != 3)
PY
python "$T/pairs.py" "$W" "$T/pairs" "$CARGO_TARGET_DIR/debug/evermatter-read"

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

WHO = """
import re, sys, threading, time, traceback
from evermatter.collection_store import runtime
_inner = next(kind for kind in vars(runtime).values() if isinstance(kind, type) and "_prepare_snapshot_attempt" in vars(kind))
_real, _said = _inner._prepare_snapshot_attempt, [0]
def _look(self, until):
    entry = time.monotonic()
    try:
        return _real(self, until)
    except Exception as error:
        _said[0] += 1
        if _said[0] <= 2:
            lock = repr(self.manager._lock)
            print("WHO", type(error).__name__, f"allowed {until - entry:.3f} waited {time.monotonic() - entry:.3f}", lock, file=sys.stderr)
            owner = re.search(r"owner=(\\d+)", lock)
            names = {thread.ident: thread.name for thread in threading.enumerate()}
            print("WHO threads", sorted(names.values()), file=sys.stderr)
            frame = sys._current_frames().get(int(owner[1])) if owner else None
            if frame:
                print("WHO holds", names.get(int(owner[1])), "".join(traceback.format_stack(frame)[-14:]), file=sys.stderr)
        raise
_inner._prepare_snapshot_attempt = _look
"""

tree, work, engine = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
work.mkdir()
python = make_release(work / "release", engine)
# This machine may swap and may set no memory limit, so the one check of a container's limits is replaced, as in the native tests.
(work / "site").mkdir()
(work / "site/sitecustomize.py").write_text(ADMITS + WHO)
env = {"PATH": os.environ["PATH"], "HOME": str(work), "TMPDIR": str(work), "PYTHONDONTWRITEBYTECODE": "1",
       "PYTHONPATH": f"{work / 'site'}:{tree / 'tests'}"}
passed = 0
for shape, pairs, expected in (("small", 300, 0),):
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
        print(done.stdout[-2000:], done.stderr[done.stderr.find("WHO"):][:6000], flush=True)
print(f"{passed} passed, {1 - passed} failed")
sys.exit(passed != 1)
PY
python "$T/pairs.py" "$W" "$T/pairs" "$CARGO_TARGET_DIR/debug/evermatter-read"

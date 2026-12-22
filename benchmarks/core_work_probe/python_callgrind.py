"""Python under Callgrind against the normal reply. argv: work outdir shim calls case:warm,... Prints one line per case."""

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

from read_conformance import coordinator

work, folder, shim, calls, names = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve(), sys.argv[3], sys.argv[4], sys.argv[5]
folder.mkdir(parents=True)
child = [sys.executable, "-m", "core_work_probe.under_callgrind", str(work)]
with coordinator.store_mode(work):
    env = {**os.environ, "EVERMATTER_WRITER_LEASE_TTL": "3600", "PYTHONHASHSEED": "0", "PYTHONDONTWRITEBYTECODE": "1", "LD_PRELOAD": shim}
    subprocess.run([*child, str(folder / "normal.json"), shim, calls, re.sub(r":\d+", ":3", names)], env=env, check=True)
    start = time.monotonic()
    subprocess.run(["setarch", "-R", "valgrind", "--tool=callgrind", "--quiet", "--instr-atstart=no",
                    f"--callgrind-out-file={folder}/cg.out", *child, str(folder / "counted.json"), shim, calls, names], env=env, check=True)
    minutes = (time.monotonic() - start) / 60
normal, counted = (json.loads((folder / name).read_text()) for name in ("normal.json", "counted.json"))
totals = {}
for dump in folder.glob("cg.out.*"):
    text = dump.read_text(errors="replace")
    trigger = re.search(r"^desc: Trigger: .*?([\w-]+)#(-?\d+)", text, re.M)
    if trigger and int(trigger[2]) >= 0:
        totals.setdefault(trigger[1], {})[int(trigger[2])] = int(re.search(r"^(?:totals|summary): (\d+)", text, re.M)[1])
for name, found in totals.items():
    counts = [found[turn] for turn in sorted(found)]
    low, high = min(counts), max(counts)
    same = sum(reply == normal[name]["replies"][-1] for reply in counted[name]["replies"])
    print(json.dumps({"python under callgrind": name, "vault": work.name, "counts": counts, "spread": round((high - low) / low, 4),
                      "same reply": f"{same}/{len(counts)}", "child minutes": round(minutes, 1)}), flush=True)
sys.stdout.flush()
os._exit(0)

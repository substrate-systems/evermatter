"""Run one hook command, record its native input and output, and pass both through unchanged.

usage: python tap.py LOG -- COMMAND

Standalone on purpose: the client runs it once per hook event, so it imports nothing from the benchmark.
"""

import json
import subprocess
import sys

log, command = sys.argv[1], sys.argv[3]
raw = sys.stdin.buffer.read()
proc = subprocess.run(["bash", "-c", command], input=raw, capture_output=True)
try:
    native = json.loads(raw.decode("utf-8"))
except ValueError:
    native = raw.decode("utf-8", "replace")
with open(log, "a", encoding="utf-8") as sink:
    record = {"command": command, "stdin": native, "stdout": proc.stdout.decode("utf-8", "replace"), "exit": proc.returncode}
    sink.write(json.dumps(record) + "\n")
sys.stdout.buffer.write(proc.stdout)
sys.stderr.buffer.write(proc.stderr)
sys.exit(proc.returncode)

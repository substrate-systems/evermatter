"""The Rust read engine and its door are Linux processes. An installation on Windows must not notice them.

The child is a process of its own, so that ``conftest`` cannot turn a missing ``fcntl`` into a skip. On another
platform it first loads every library as that platform does, then loads this package again as Windows would.
"""

from __future__ import annotations

import json
import subprocess
import sys

import pytest

# The child imports the whole package, twice where it plays Windows. A busy machine takes its time over that.
pytestmark = pytest.mark.timeout(600)

MODULES = (
    "read_gate", "foreground_signal", "writer_lease", "collection_store.reader_gate", "collection_store.runtime",
    "foreground_activity", "read_engine_client", "commands", "server", "__main__",
)

CHILD = """
import importlib, json, os, pathlib, socket, sys, time, types

folder, modules = pathlib.Path(sys.argv[1]), json.loads(sys.argv[2])
if os.name != "nt":
    for name in modules:
        importlib.import_module(f"evermatter.{name}")
    for name in [name for name in sys.modules if name.partition(".")[0] == "evermatter"]:
        del sys.modules[name]
    sys.modules["fcntl"] = None
    sys.modules["msvcrt"] = types.ModuleType("msvcrt")
    for paths in (pathlib, sys.modules.get("pathlib._local", pathlib)):
        paths.WindowsPath = pathlib.PosixPath  # the files stay on this platform
    os.name, sys.platform = "nt", "win32"
    for name in ("O_CLOEXEC", "O_DIRECTORY", "O_NOATIME", "O_NOFOLLOW", "fork", "geteuid", "getuid", "register_at_fork"):
        if hasattr(os, name):
            delattr(os, name)
    del socket.AF_UNIX

failed = {}
for name in modules:
    try:
        importlib.import_module(f"evermatter.{name}")
    except Exception as error:
        failed[name] = repr(error)
if failed:
    print(json.dumps({"failed": failed}))
    sys.exit()

from evermatter import (
    foreground_activity, foreground_signal, read_door, read_door_control, read_engine_client, read_gate, runtime_state,
    session_emission,
)

vault, runtime = folder / "vault", folder / "runtime"
vault.mkdir()
runtime.mkdir()
runtime_state.join(runtime)  # even in a process that was given a runtime directory
served = ("store", "instance", 1)
read_gate.reset(vault)
read_gate.publish(vault, served)
move = read_gate.transition(vault, lambda: served)
move.begin(time.monotonic() + 3600)
ready = move.ready()
move.bump()
move.end()
os.environ[read_door.CONTROL_ENV] = str(runtime / "door.sock")  # no manager set it, but somebody may
print(json.dumps({
    "failed": {},
    "door": read_door_control.listen(None, lambda: vault),
    "writer_waits": not ready,
    "foreground": [foreground_signal.active(vault), foreground_signal.idle_seconds(vault),
                   foreground_activity.foreground_active(vault)],
    "emission": session_emission.shared(vault),
    "files": sorted(str(path.relative_to(folder)) for path in folder.rglob("*")),
    "status": read_engine_client.status(),
}))
"""


def test_windows_imports_the_package_and_has_no_gate_no_signal_no_door_and_no_engine(tmp_path) -> None:
    child = subprocess.run(
        [sys.executable, "-c", CHILD, str(tmp_path), json.dumps(MODULES)], capture_output=True, text=True, check=False)

    assert child.returncode == 0, child.stderr
    found = json.loads(child.stdout.splitlines()[-1])
    assert found["failed"] == {}
    assert found == {
        "failed": {},
        "door": None,
        "writer_waits": False,
        "foreground": [False, None, False],
        "emission": None,
        "files": ["runtime", "vault"],
        "status": {
            "state": "absent", "reason": "platform", "summary": "engine absent: not available on this platform"},
    }

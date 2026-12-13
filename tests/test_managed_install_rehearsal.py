"""The copied-install rehearsal must refuse before it copies, and must never lose a failed run's evidence.

The script runs for real against a fake host in temporary state: `uv`, `systemctl`, `restic` and the
interpreters are shims on PATH, and `systemctl start` launches a small stand-in service that answers
`/health/ready` and `/mcp`. Nothing here touches a real unit, `~/.local/share/exomem` or `~/.config/exomem`,
and no test runs the real upgrade script or a real release.
"""

# Release boundary: every module string here stays `exomem`; its stubs and assertions name the modules that the operator scripts keep as `exomem`; the D5 removal review flips it.
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import sqlite3
import stat
import sys
import textwrap
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "managed_install_rehearsal.py"
RUNBOOK = ROOT / "docs" / "managed-service-upgrades.md"

pytestmark = pytest.mark.skipif(
    sys.platform != "linux", reason="the managed service runs on Linux and WSL"
)


def _load():
    spec = importlib.util.spec_from_file_location("managed_install_rehearsal", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules["managed_install_rehearsal"] = module
    spec.loader.exec_module(module)
    return module


rehearsal = _load()

# One interpreter shim stands in for the live launcher and for the copy's launcher and worker.
PYTHON_SHIM = f"""#!{sys.executable}
import hashlib, json, sys
from pathlib import Path

args = sys.argv[1:]
scratch = Path(__file__).resolve().parents[2]
if args[:1] == ["-I"] and args[1].endswith("install_info.py"):
    print(scratch / "pylock.standard.toml")
elif args[:1] == ["-I"] and "importlib.metadata" in args[2]:
    print("0.213.0")
elif args[:1] == ["-I"] and "PROFILES" in args[2]:
    print("standard-extras")
elif args[:1] == ["-I"] and "vault_state_key" in args[2]:
    print("key-" + hashlib.sha1(args[3].encode()).hexdigest()[:8])
elif "exomem.service_upgrade" in args and "--status" in args:
    print((scratch / "status.json").read_text())
elif args[:3] == ["-m", "exomem", "backup"]:
    pass
else:
    sys.exit("unexpected shim call: " + repr(args))
"""

EXOMEM_SHIM = f"""#!{sys.executable}
import sys
from pathlib import Path

args = sys.argv[1:]
if args[:2] == ["auth", "issue-local"]:
    Path(args[args.index("--output") + 1]).write_text("token")
else:
    sys.exit("unexpected exomem call: " + repr(args))
"""

UV_SHIM = f"""#!{sys.executable}
import shutil, sys
from pathlib import Path

args = sys.argv[1:]
shim_dir = Path(__file__).resolve().parent
with (shim_dir / "uv.log").open("a") as log:
    log.write(" ".join(args) + "\\n")
if args[:1] == ["venv"]:
    target = Path(args[-1])
    (target / "bin").mkdir(parents=True)
    for name in ("python", "exomem"):
        shutil.copy2(shim_dir / ("python-shim" if name == "python" else "exomem-shim"), target / "bin" / name)
    if target.name == "launcher":
        (target.parent / "status.json").write_text(
            '{{"phase": "ready", "pending": null, "transition": null, "last_transition": null}}'
        )
"""

# `start` launches the stand-in service on the unit's ports and logs a finished repair, as a first start does.
# `reset-failed` always fails, in a language the script does not read, as it does for a run that never failed.
# A file `stop-fails` beside the shim makes `stop` fail and leave the stand-in service running.
SYSTEMCTL_SHIM = f"""#!{sys.executable}
import json, os, re, signal, subprocess, sys, time
from pathlib import Path

args = sys.argv[1:]
shim_dir = Path(__file__).resolve().parent
with (shim_dir / "systemctl.log").open("a") as log:
    log.write(" ".join(args) + "\\n")
verb = args[1] if len(args) > 1 else ""
if verb == "show-environment":
    print("SOME_LIVE_TOKEN=secret")
    print("PATH=/usr/bin")
elif verb == "link":
    (shim_dir / "linked").write_text(args[-1])
elif verb == "start":
    unit = Path((shim_dir / "linked").read_text())
    port = re.search(r"--port (\\d+)", unit.read_text()).group(1)
    env = re.search(r"^EnvironmentFile=(.*)$", unit.read_text(), re.M).group(1)
    local = re.search(r"^EVERMATTER_LOCAL_PORT=(\\d+)$", Path(env).read_text(), re.M).group(1)
    logs = unit.parent / "logs"
    stamp = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()) + ".000+00:00"
    with (logs / "exomem.log").open("a") as log:
        for event in ("lexical_repair_started", "lexical_repair_finished"):
            fields = {{"kind": "full"}} | ({{"result": "published"}} if event.endswith("finished") else {{}})
            log.write(json.dumps({{"ts": stamp, "event": event, "fields": fields}}) + "\\n")
    service = subprocess.Popen(
        [sys.executable, str(shim_dir / "service.py"), port, local], start_new_session=True,
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    (shim_dir / "service.pid").write_text(str(service.pid))
elif verb == "stop":
    pid = shim_dir / "service.pid"
    if (shim_dir / "stop-fails").exists():
        sys.exit("Der Auftrag ist fehlgeschlagen.")
    if pid.exists():
        os.kill(int(pid.read_text()), signal.SIGTERM)
        pid.unlink()
elif verb == "show":
    print("active" if (shim_dir / "service.pid").exists() else "inactive")
elif verb == "reset-failed":
    sys.exit("Die Unit ist nicht geladen.")
"""

SERVICE = """
import json, sys, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

READY = {"status": "ready", "retrieval": {"state": "ready", "admitted": True, "repair": {"phase": "idle"}}}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, body):
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self.reply(READY)

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["content-length"])))
        if request["params"]["name"] == "save_episode":
            self.reply({"result": {"structuredContent": {"episode": "ep-1"}}})
        else:
            self.reply({"result": {"isError": False, "content": []}})


servers = [ThreadingHTTPServer(("127.0.0.1", int(port)), Handler) for port in sys.argv[1:3]]
for server in servers[1:]:
    threading.Thread(target=server.serve_forever, daemon=True).start()
servers[0].serve_forever()
"""

UPGRADE_PASSES = """#!/usr/bin/env bash
dir=$(dirname "$2")
cat > "$dir/status.json" <<'JSON'
{"phase": "ready", "pending": null, "transition": null, "upgrade_blocker": null,
 "last_transition": {"ok": true, "handoff": {"ready_after_ms": 4200, "standby": "promoted"}}}
JSON
"""

UPGRADE_FAILS = """#!/usr/bin/env bash
echo "managed worker upgrade failed" >&2
exit 1
"""


def _executable(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


def _free_port() -> int:
    return rehearsal.isolation.free_port()


class World:
    """A fake host: a live install under `live/`, shims under `shims/`, and short paths for the copy."""

    def __init__(self, base: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.base = base
        shims = base / "shims"
        shims.mkdir()
        _executable(shims / "python-shim", PYTHON_SHIM)
        _executable(shims / "exomem-shim", EXOMEM_SHIM)
        _executable(shims / "uv", UV_SHIM)
        _executable(shims / "systemctl", SYSTEMCTL_SHIM)
        _executable(shims / "restic", "#!/bin/sh\nexit 0\n")
        (shims / "service.py").write_text(SERVICE, encoding="utf-8")
        self.shims = shims
        monkeypatch.setenv("PATH", f"{shims}:/usr/bin:/bin")
        monkeypatch.setenv("HOME", str(base / "home"))
        monkeypatch.setenv("UV_CACHE_DIR", str(base / "uv-cache"))
        monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)

        live = base / "live"
        self.live_vault = live / "vault"
        self.live_vault.mkdir(parents=True)
        (self.live_vault / "note.md").write_text("A note.\n", encoding="utf-8")
        launcher = live / "launcher"
        (launcher / "bin").mkdir(parents=True)
        (launcher / "bin" / "python").write_bytes((shims / "python-shim").read_bytes())
        (launcher / "bin" / "python").chmod(0o755)
        self.live_state_root = live / "state"
        key = "key-" + hashlib.sha1(str(self.live_vault).encode()).hexdigest()[:8]
        self.live_state = self.live_state_root / key
        self.live_state.mkdir(parents=True)
        with sqlite3.connect(self.live_state / "catalog.sqlite") as database:
            database.execute("create table pages (path text)")
            database.execute("insert into pages values ('note.md')")
        (self.live_state / ".state-migration.json").write_text(
            '{"vault_identity": "live"}', encoding="utf-8"
        )
        runtime = live / "runtime"
        runtime.mkdir()
        (runtime / "active.json").write_text('{"version": "0.220.0"}', encoding="utf-8")
        env_file = live / "service.env"
        env_file.write_text(
            f"EVERMATTER_VAULT_PATH={self.live_vault}\nEVERMATTER_STATE_ROOT={self.live_state_root}\n"
            "EVERMATTER_COLD_START_SECONDS=300\n",
            encoding="utf-8",
        )
        self.live_unit = live / "exomem.service"
        self.live_unit.write_text(
            f"[Service]\nEnvironmentFile={env_file}\n"
            f'ExecStart="{launcher / "bin" / "python"}" -m exomem.service_manager serve --runtime-dir "{runtime}" '
            f'--worker-python "{launcher / "bin" / "python"}" --host 127.0.0.1 --port 8765 --unit-name exomem.service\n',
            encoding="utf-8",
        )
        self.scratch = base / "r"
        self.out = base / "out"

    def args(self, *extra: str) -> list[str]:
        return [
            "--live-unit-file", str(self.live_unit), "--scratch", str(self.scratch), "--out", str(self.out),
            "--target-version", "0.221.0", "--memory-max", "2G",
            "--port", str(_free_port()), "--local-port", str(_free_port()),
            "--observation-seconds", "2", "--probe-interval", "1", "--poll-interval", "0.5", "--step-timeout", "30",
            *extra,
        ]  # fmt: skip

    def calls(self, name: str) -> list[str]:
        log = self.shims / f"{name}.log"
        return log.read_text(encoding="utf-8").splitlines() if log.exists() else []


@pytest.fixture
def world(tmp_path_factory, monkeypatch):
    world = World(tmp_path_factory.mktemp("w"), monkeypatch)
    # A probe loop that does not stop is ended inside a test's own time limit, never left to outlive the test.
    monkeypatch.setattr(rehearsal, "PROBE_STOP_SECONDS", 5)
    yield world
    pid = world.shims / "service.pid"
    if pid.exists():  # a run that ended without stopping the stand-in service
        os.kill(int(pid.read_text(encoding="utf-8")), 15)


# --- The refusals start nothing --------------------------------------------------------------


def test_a_disk_without_room_for_the_copy_is_refused_before_anything_is_built(
    world, monkeypatch, capsys
):
    monkeypatch.setattr(rehearsal, "free_bytes", lambda path: 1024)

    status = rehearsal.main(world.args())

    refusal = capsys.readouterr().err
    assert status == 2
    assert "1024 bytes free" in refusal and "vault copy" in refusal and "state copy" in refusal
    assert not world.scratch.exists() and not world.out.exists()
    assert world.calls("uv") == [] and world.calls("systemctl") == []


@pytest.mark.parametrize("flag", ["--scratch", "--out"])
def test_a_path_inside_the_live_install_is_refused(world, capsys, flag):
    inside = {"--scratch": world.live_vault / "copy", "--out": world.live_state / "report"}[flag]
    arguments = world.args()
    arguments[arguments.index(flag) + 1] = str(inside)

    status = rehearsal.main(arguments)

    assert status == 2
    assert "--never" in capsys.readouterr().err
    assert world.calls("uv") == [] and not inside.exists()


def test_a_unit_that_this_release_installs_is_read_as_a_managed_unit(world):
    """The shipped unit starts its launcher with `-I`. Fails when the rehearsal refuses every unit that this
    release installs as not managed."""
    text = world.live_unit.read_text(encoding="utf-8")
    world.live_unit.write_text(text.replace('" -m exomem.service_manager', '" -I -m exomem.service_manager'),
                               encoding="utf-8")

    live = rehearsal.read_live(world.live_unit)

    assert live.launcher_python == world.live_unit.parent / "launcher" / "bin" / "python"
    assert (live.runtime_dir, live.port) == (world.live_unit.parent / "runtime", 8765)


# --- The copy goes with a pass and stays with a failure ---------------------------------------


def test_a_passing_run_judges_four_checks_and_removes_the_copy(world, monkeypatch):
    monkeypatch.setattr(
        rehearsal, "UPGRADE_SH", _executable(world.base / "upgrade-passes.sh", UPGRADE_PASSES)
    )

    status = rehearsal.main(world.args())

    report = json.loads((world.out / "report.json").read_text(encoding="utf-8"))
    assert status == 0 and report["verdict"] == "pass"
    assert set(report["checks"]) == {
        "handoff_ready_after", "ready_through_window", "recovery", "read_write_during_repair",
    }  # fmt: skip
    assert all(check["passed"] for check in report["checks"].values())
    assert report["checks"]["ready_through_window"]["observations"] >= 2
    assert report["copy"]["state"] == "removed" and not world.scratch.exists()
    assert any(" stop " in c for c in world.calls("systemctl"))
    assert any(c.endswith("daemon-reload") for c in world.calls("systemctl"))
    assert report["unit_stop_problems"] == [], "a failed reset of a run that never failed is no problem"


def test_a_failed_run_keeps_the_copy_and_names_its_path(world, monkeypatch, capsys):
    monkeypatch.setattr(
        rehearsal, "UPGRADE_SH", _executable(world.base / "upgrade-fails.sh", UPGRADE_FAILS)
    )

    status = rehearsal.main(world.args())

    report = json.loads((world.out / "report.json").read_text(encoding="utf-8"))
    assert status == 1 and report["verdict"] == "hold" and "upgrade.sh exited 1" in report["error"]
    assert report["copy"] == {"state": "kept as evidence", "path": str(world.scratch)}
    assert str(world.scratch) in capsys.readouterr().out
    assert (world.out / "upgrade.log").read_text(
        encoding="utf-8"
    ).strip() == "managed worker upgrade failed"
    # The kept state is a consistent copy of the live database, and the copy's environment is private.
    (state_leaf,) = (world.scratch / "state").iterdir()
    with sqlite3.connect(state_leaf / "catalog.sqlite") as database:
        assert database.execute("select path from pages").fetchall() == [("note.md",)]
    assert (
        json.loads((state_leaf / ".state-migration.json").read_text(encoding="utf-8"))[
            "vault_identity"
        ]
        == state_leaf.name
    )
    assert stat.S_IMODE((world.scratch / "rehearsal.env").stat().st_mode) == 0o600
    assert not (world.scratch / "vault" / "note.md").samefile(world.live_vault / "note.md")
    assert any(" stop " in call for call in world.calls("systemctl"))
    assert (world.scratch / "stop-probes").exists(), "the probe loop must not remove the marker that stops it"


# --- A launcher from a local wheel -------------------------------------------------------------


def test_a_launcher_wheel_is_what_the_copys_launcher_installs(world, monkeypatch):
    """A supervisor change is rehearsed before its release is on the package index. Fails when the copy's
    launcher installs a published release instead, so the rehearsal passes without running the change, or
    when the report hides which build it ran."""
    monkeypatch.setattr(
        rehearsal, "UPGRADE_SH", _executable(world.base / "upgrade-fails.sh", UPGRADE_FAILS)
    )
    wheel = world.base / "dist" / "evermatter-0.300.0-py3-none-any.whl"
    wheel.parent.mkdir()
    wheel.write_bytes(b"a wheel built from the checkout")

    rehearsal.main(world.args("--launcher-wheel", str(wheel), "--serving-version", "0.215.0"))

    # A lock probe installs the same artifact into its own scratch venv first; pick each target's install.
    launcher, worker = (
        next(
            call for call in world.calls("uv")
            if "--no-deps" in call and f"--python {world.scratch / which / 'bin' / 'python'} " in call
        )
        for which in ("launcher", "worker")
    )
    for which in ("launcher", "worker"):
        assert any(
            str(world.scratch / which / "bin" / "python") in call and "pylock.standard.toml" in call
            for call in world.calls("uv")
        )
    assert f"evermatter[standard-extras] @ {wheel.as_uri()}" in launcher
    assert "exomem[standard-extras]==0.215.0" in worker, (
        "the worker stays the serving release from the index"
    )
    report = json.loads((world.out / "report.json").read_text(encoding="utf-8"))
    assert report["versions"] == {"launcher": "0.300.0", "serving": "0.215.0"}
    assert report["launcher_wheel"] == {
        "file": wheel.name,
        "sha256": hashlib.sha256(b"a wheel built from the checkout").hexdigest(),
    }


def test_a_launcher_wheel_that_is_no_wheel_of_this_package_is_refused_before_anything_is_built(
    world, capsys
):
    other = world.base / "other-1.0-py3-none-any.whl"
    other.write_bytes(b"another package")

    assert rehearsal.main(world.args("--launcher-wheel", str(other))) == 2
    assert rehearsal.main(world.args("--launcher-wheel", str(world.base / "missing.whl"))) == 2

    refusals = capsys.readouterr().err
    assert (
        "other-1.0-py3-none-any.whl is not one" in refusals and "missing.whl is not one" in refusals
    )
    assert world.calls("uv") == [] and not world.scratch.exists()


def test_a_unit_that_still_runs_after_the_stop_is_reported(world, monkeypatch):
    """Fails when the report hides a copy that still runs, or judges the stop by the words of an error text."""
    monkeypatch.setattr(
        rehearsal, "UPGRADE_SH", _executable(world.base / "upgrade-fails.sh", UPGRADE_FAILS)
    )
    (world.shims / "stop-fails").touch()

    rehearsal.main(world.args())

    report = json.loads((world.out / "report.json").read_text(encoding="utf-8"))
    state, *failed = report["unit_stop_problems"]
    assert "exomem-rehearsal.service is not stopped" in state and "active" in state
    assert any(problem.startswith("stop exomem-rehearsal.service") for problem in failed)


def test_a_probe_loop_that_does_not_stop_is_ended_with_its_children(world, monkeypatch):
    """A run that fails at once writes the stop marker before the loop has read it once. Fails when a loop that
    misses the marker, or one whose call hangs, leaves its `curl` or `sleep` running after the run ended."""
    monkeypatch.setattr(
        rehearsal, "UPGRADE_SH", _executable(world.base / "upgrade-fails.sh", UPGRADE_FAILS)
    )
    monkeypatch.setattr(rehearsal, "PROBE_LOOP", "sleep 600 & echo $! > /tmp/xr/child.pid; wait")

    rehearsal.main(world.args())

    child = int((world.scratch / "child.pid").read_text(encoding="utf-8"))
    try:
        deadline = time.monotonic() + 10
        while _runs(child) and time.monotonic() < deadline:
            time.sleep(0.05)
        assert not _runs(child), "the loop's child outlived the run"
    finally:
        if _runs(child):
            os.kill(child, 9)


def _runs(pid: int) -> bool:
    """Whether the process still runs. A process that ended and waits for its parent to collect it does not."""
    try:
        return Path(f"/proc/{pid}/stat").read_text(encoding="utf-8").rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return False


@pytest.mark.reads_repository_docs
def test_the_probe_loop_equals_the_runbooks():
    runbook = RUNBOOK.read_text(encoding="utf-8")
    block = runbook[runbook.index("TOKEN=$(cat /tmp/xr/home/local-token)") :].split("\n```", 1)[0]
    assert textwrap.dedent(rehearsal.PROBE_LOOP).strip() == block.strip()

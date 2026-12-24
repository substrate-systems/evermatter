"""The start file that lets the hook wrappers run compiled code.

Every case starts a real process, the way a client does. The state home, the hook copies and `HOME` are
temporary, so no credential or live service is read.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from evermatter import install_hook

HOOKS = Path(install_hook.__file__).parent / "_hooks"
START = "evermatter_hook_start.py"
RETRIEVE = "evermatter_retrieve_nudge"
CAPTURE = "evermatter_capture_nudge"
CHECKPOINT = "evermatter_continuation_checkpoint"
SESSION = "session-hook-start"
#: Each hook that a wrapper starts through the start file, with the arguments its client registration passes.
STARTED = {RETRIEVE: (), CAPTURE: (), CHECKPOINT: ("--client", "claude")}
#: A module that says it was imported and then says what reached its `main`.
PROBE = (
    "import json, sys\n"
    "print('imported')\n"
    "def main(argv=None):\n"
    "    print(json.dumps([argv, sys.stdin.read()]))\n"
    "    return 3\n"
)

pytestmark = pytest.mark.skipif(os.name == "nt", reason="the wrappers are started with a POSIX shell here")


def _run(command: list[str], payload: str, home: Path, cwd: Path | None = None) -> tuple[int, str, str]:
    home.mkdir(exist_ok=True)
    done = subprocess.run(
        command,
        input=payload,
        capture_output=True,
        text=True,
        env={
            "PATH": os.pathsep.join((str(Path(sys.executable).parent), os.environ["PATH"])),
            "HOME": str(home),
            "EVERMATTER_HOOK_HOME": str(home / "state"),
            "EVERMATTER_CONFIG_PATH": str(home / "config.json"),
            "EVERMATTER_PROMINENCE": "balanced",
        },
        cwd=cwd or home,
        timeout=30,
        check=False,
    )
    return done.returncode, done.stdout, done.stderr


def _wrapper(module: str, hooks: Path = HOOKS) -> list[str]:
    return ["bash", str(hooks / f"{module.replace('_', '-')}.sh")]


def _start(hooks: Path, *args: str) -> list[str]:
    return [sys.executable, str(hooks / START), *args]


def _copy(tmp_path: Path, module: str, source: str | None = None) -> Path:
    """A hook folder with the start file, one wrapper and its module, or `source` in the module's place."""
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    for name in (START, f"{module.replace('_', '-')}.sh", f"{module}.py"):
        shutil.copyfile(HOOKS / name, hooks / name)
    if source is not None:
        (hooks / f"{module}.py").write_text(source, encoding="utf-8")
    return hooks


def _payload(module: str, tmp_path: Path) -> dict:
    """An event that the hook answers with text."""
    if module == RETRIEVE:
        return {"session_id": SESSION, "prompt": "Please look at how the depot ledger reconciles and what changed."}
    call = {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "git push"}}
    rows = [
        {"type": "user", "message": {"role": "user", "content": [{"type": "text", "text": "q"}]}},
        {"type": "assistant", "message": {"role": "assistant", "content": [call]}},
    ]
    transcript = tmp_path / "turn.jsonl"
    transcript.write_text("\n".join(map(json.dumps, rows)), encoding="utf-8")
    event = {"session_id": SESSION, "transcript_path": str(transcript)}
    if module == CHECKPOINT:
        return {**event, "hook_event_name": "SessionStart", "source": "compact", "cwd": str(tmp_path)}
    return {**event, "last_assistant_message": "Pushed."}


@pytest.mark.parametrize("module", STARTED)
def test_the_wrapper_answers_as_the_module_does(tmp_path: Path, module: str) -> None:
    payload = json.dumps(_payload(module, tmp_path))
    args = STARTED[module]
    commands = {"direct": [sys.executable, str(HOOKS / f"{module}.py"), *args], "wrapper": [*_wrapper(module), *args]}
    homes = {name: tmp_path / name for name in commands}  # apart, because a nudge is given once
    if module == CHECKPOINT:  # it restores what an earlier event of the session saved in the same home
        event = {**json.loads(payload), "hook_event_name": "PreCompact", "trigger": "auto"}
        del event["source"]
        _run(commands["direct"], json.dumps(event), homes["direct"])
        homes["wrapper"] = homes["direct"]

    results = {name: _run(command, payload, homes[name]) for name, command in commands.items()}

    assert results["wrapper"] == results["direct"]
    assert results["direct"][0] == 0 and results["direct"][1].strip()


@pytest.mark.parametrize(
    ("args", "payload", "imported"),
    [
        (["--repository-switch"], '{"agent_id": "a1"}', False),
        (["--repository-switch"], '{"agent_id": null, "cwd": "/caf\u00e9"}', True),
        (["--repository-switch"], '{"agent_id": "a1"', True),
        (["--repository-switch", "--session-start"], '{"agent_id": "a1"}', True),
        ([], '{"agent_id": "a1"}', True),
    ],
)
def test_only_a_subagents_repository_switch_ends_before_the_import(
    tmp_path: Path, args: list[str], payload: str, imported: bool
) -> None:
    hooks = _copy(tmp_path, RETRIEVE, PROBE)
    expected = (3, f"imported\n{json.dumps([args, payload])}\n", "") if imported else (0, "", "")
    assert _run([*_wrapper(RETRIEVE, hooks), *args], payload, tmp_path / "home") == expected


@pytest.mark.parametrize("source", ["raise RuntimeError('broken')\n", "def main(\n", "def main(argv):\n    raise SystemExit(2)\n"])
def test_a_broken_module_never_breaks_the_session_and_leaves_its_error(tmp_path: Path, source: str) -> None:
    hooks = _copy(tmp_path, CAPTURE, source)
    code, out, err = _run(_wrapper(CAPTURE, hooks), "{}", tmp_path / "home")
    assert (code, out) == (0, "")
    assert "evermatter_capture_nudge.py" in err


@pytest.mark.parametrize("args", [[], ["json"], ["evermatter_unknown"], ["../evermatter_capture_nudge"]])
def test_an_unknown_module_name_ends_silently(tmp_path: Path, args: list[str]) -> None:
    hooks = _copy(tmp_path, CAPTURE, PROBE)
    (hooks / "evermatter_unknown.py").write_text(PROBE, encoding="utf-8")
    assert _run(_start(hooks, *args), "{}", tmp_path / "home") == (0, "", "")


def test_the_working_folders_json_module_is_not_imported(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    (project / "json.py").write_text("print('hijacked')\n", encoding="utf-8")
    hooks = _copy(tmp_path, RETRIEVE, PROBE)
    code, out, _ = _run([*_wrapper(RETRIEVE, hooks), "--repository-switch"], "{}", tmp_path / "home", cwd=project)
    assert code == 3 and "hijacked" not in out


def test_the_module_runs_from_compiled_code_the_second_time(tmp_path: Path) -> None:
    hooks = _copy(tmp_path, CAPTURE, PROBE)
    first = _run(_wrapper(CAPTURE, hooks), "{}", tmp_path / "home")
    assert list((hooks / "__pycache__").glob(f"{CAPTURE}.*.pyc"))
    assert _run(_wrapper(CAPTURE, hooks), "{}", tmp_path / "home") == first


@pytest.mark.parametrize("module", STARTED)
def test_without_the_start_file_the_wrapper_starts_the_module(tmp_path: Path, module: str) -> None:
    hooks = _copy(tmp_path, module, f"{PROBE}if __name__ == '__main__':\n    sys.exit(main(sys.argv[1:]))\n")
    (hooks / START).unlink()
    result = _run([*_wrapper(module, hooks), "--flag", "two words"], "{}", tmp_path / "home")
    assert result == (3, f"imported\n{json.dumps([['--flag', 'two words'], '{}'])}\n", "")


def test_the_installer_writes_checks_and_removes_the_start_file(tmp_path: Path) -> None:
    hooks, settings = tmp_path / "hooks", tmp_path / "settings.json"
    install_hook.install_hook(hook_dir=hooks, settings_path=settings)
    assert (hooks / START).read_bytes() == (HOOKS / START).read_bytes()

    (hooks / START).write_text("changed\n", encoding="utf-8")
    report = install_hook.check_hooks(clients=("claude",), hook_dir=hooks, settings_path=settings)
    assert report["success"] is False

    install_hook.uninstall_hook(hook_dir=hooks, settings_path=settings)
    assert not (hooks / START).exists()

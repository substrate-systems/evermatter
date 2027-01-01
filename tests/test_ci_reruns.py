"""A shard's single rerun lets a flake through and nothing else.

Runs real pytest with the shard's xdist flags, `--reruns 1` and the reran-tests
recorder in a scratch project, then scripts/ci_rerun_check.py as CI does. A flake
passes both. A failure from state that an earlier test left behind and a crashed
worker fail the shard; a failure that only a test's first call in a process shows
fails the fresh-process check. The merge queue relies on all of these: it exists
to catch breakage, and only flakes may pass on a second try.
"""

from __future__ import annotations

import os
import re
import shlex
import string
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest
import yaml

REPOSITORY = Path(__file__).resolve().parents[1]
WORKFLOW = REPOSITORY / ".github" / "workflows" / "ci.yml"
WINDOWS = "windows-held-filesystem"

# The scratch project's conftest registers the repository's own recorder.
CONFTEST = f"""
import sys
sys.path.insert(0, {str(REPOSITORY / "tests")!r})
import ci_reruns

def pytest_addoption(parser):
    ci_reruns.add_option(parser)

def pytest_configure(config):
    ci_reruns.register(config)
"""

FLAKY = """
import os
from pathlib import Path

def test_flaky():
    flag = Path(os.environ["FLAKE_FLAG"])
    if not flag.exists():
        flag.write_text("failed once")
        assert False, "first run fails"
"""

ORDER_DEPENDENT = """
import os

def test_a_leaks_state():
    os.environ["LEAKED"] = "1"

def test_b_breaks_on_the_leak():
    assert "LEAKED" not in os.environ
"""

COLD_START = """
_index = {}

def lookup(key):
    if not _index:
        _index["answer"] = 42
        return None  # the bug: a cold index answers nothing
    return _index[key]

def test_lookup():
    assert lookup("answer") == 42
"""

CRASH = """
import os

def test_a_crashes_its_worker():
    os._exit(1)

def test_b_passes():
    # Passes, so only the crash itself can fail the shard: under --dist load or worksteal
    # the crashed test moves to another worker, reruns, and the shard would pass.
    pass
"""


def _words(job: str, step_name: str) -> list[str]:
    """A step's command as shell words, with the workflow's env values filled in, also where an expression names one."""
    workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    command = next(step["run"] for step in workflow["jobs"][job]["steps"] if step_name in step.get("name", ""))
    if job == WINDOWS:
        # PowerShell reads `$NAME` as its own, empty variable: the recorder would be off, and nothing would fail.
        assert not re.search(r"\$(?!\{\{)", command), f"{job}: the {step_name} step names a variable that PowerShell does not have"
    reran = workflow["env"]["EXOMEM_RERAN_TESTS"]
    command = command.replace("\\\n", " ").replace("${{ env.EXOMEM_RERAN_TESTS }}", reran)
    # GitHub's `format('text {0}', env.EXOMEM_RERAN_TESTS)` becomes its text.
    command = re.sub(
        r"format\(('[^']*'), env\.EXOMEM_RERAN_TESTS\)", lambda call: call[1].replace("{0}", reran), command)
    return [string.Template(word).safe_substitute(workflow["env"]) for word in shlex.split(command)]


def _shard_flags(job: str) -> list[str]:
    """The shard's own -n, --dist, --max-worker-restart and rerun flags, read from ci.yml.

    pytest-rerunfailures moves a crashed test to another worker when xdist can; only
    file-scoped distribution keeps a crash failing, so these flags are part of the gate.
    The rerun flags sit in a quoted string of a GitHub expression, which shlex keeps whole. The Windows job runs its
    tests in one process, so it has the rerun flags alone.
    """
    words = _words(job, "Native held-filesystem gate" if job == WINDOWS else "Run tests")
    reruns = [word.split() for word in words if "--reruns" in word.split()]
    assert len(reruns) == 1, f"{job}: the test step no longer names its rerun flags once"
    flags: list[str] = []
    for at, word in enumerate(words):
        if word in ("-n", "--dist"):
            flags += [word, words[at + 1]]
        elif word.startswith("--max-worker-restart="):
            flags.append(word)
    distributed = 0 if job == WINDOWS else 5
    assert len(flags) == distributed, f"{job}: the test step no longer names -n, --dist and --max-worker-restart as expected"
    # In CI an undefined variable expands to nothing, which turns the recorder off without failing.
    assert not any("$" in word for word in reruns[0]), f"{job}: the workflow env no longer defines the reran-tests path"
    return flags + reruns[0]


def _project(tmp_path: Path, module: str) -> tuple[Path, dict[str, str]]:
    project = tmp_path / "project"
    project.mkdir()
    # Its own ini file makes the scratch project the rootdir, whatever lies above it. It carries the
    # repository's addopts, which block the rerun plugin, so the shard's flags must enable it.
    addopts = tomllib.loads((REPOSITORY / "pyproject.toml").read_text(encoding="utf-8"))["tool"]["pytest"]["ini_options"]["addopts"]
    (project / "pytest.ini").write_text(f"[pytest]\naddopts = {addopts}\n", encoding="utf-8")
    (project / "conftest.py").write_text(CONFTEST, encoding="utf-8")
    (project / "test_module.py").write_text(module, encoding="utf-8")
    env = {**os.environ, "FLAKE_FLAG": str(tmp_path / "flag")}
    env.pop("LEAKED", None)
    env.pop("GITHUB_STEP_SUMMARY", None)
    return project, env


def _shard(tmp_path: Path, module: str, job: str = "core-tests") -> int:
    project, env = _project(tmp_path, module)
    command = [
        sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
        *_shard_flags(job), "-o", "timeout=60",
    ]
    return subprocess.run(command, cwd=project, env=env, capture_output=True, timeout=120).returncode


def _check_path(job: str) -> str:
    """The reran-tests file that the job's fresh-process step reads."""
    words = _words(job, "new process")
    path = words[words.index("scripts/ci_rerun_check.py") + 1]
    assert "$" not in path, f"{job}: the workflow env no longer defines the reran-tests path"
    return path


def _fresh_check(tmp_path: Path, job: str) -> subprocess.CompletedProcess[str]:
    project, env = tmp_path / "project", {**os.environ, "FLAKE_FLAG": str(tmp_path / "flag")}
    env.pop("GITHUB_STEP_SUMMARY", None)
    command = [
        sys.executable, str(REPOSITORY / "scripts" / "ci_rerun_check.py"), _check_path(job), "junit",
        "--", sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
    ]
    return subprocess.run(command, cwd=project, env=env, capture_output=True, text=True, timeout=120)


@pytest.mark.parametrize("job", ["core-tests", "harness-tests", WINDOWS])
def test_a_flake_passes_the_shard_and_the_fresh_process_check(tmp_path: Path, job: str) -> None:
    assert _shard(tmp_path, FLAKY, job) == 0
    check = _fresh_check(tmp_path, job)
    assert check.returncode == 0, check.stdout
    assert "passed only on their rerun (1)" in check.stdout


@pytest.mark.parametrize("job", ["core-tests", "harness-tests", WINDOWS])
def test_a_failure_only_a_cold_process_shows_fails_the_fresh_process_check(tmp_path: Path, job: str) -> None:
    assert _shard(tmp_path, COLD_START, job) == 0
    check = _fresh_check(tmp_path, job)
    assert check.returncode != 0, check.stdout
    assert "failed in a new process" in check.stdout


@pytest.mark.parametrize("job", ["core-tests", "harness-tests", WINDOWS])
@pytest.mark.parametrize("module", [ORDER_DEPENDENT, CRASH], ids=["persisting-state", "worker-crash"])
def test_a_breakage_still_fails_the_shard(tmp_path: Path, module: str, job: str) -> None:
    assert _shard(tmp_path, module, job) != 0

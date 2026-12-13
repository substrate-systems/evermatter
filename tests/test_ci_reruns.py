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
import shlex
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REPOSITORY = Path(__file__).resolve().parents[1]
WORKFLOW = REPOSITORY / ".github" / "workflows" / "ci.yml"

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


def _shard_flags(job: str) -> list[str]:
    """The shard's own -n, --dist, --max-worker-restart and rerun flags, read from ci.yml.

    pytest-rerunfailures moves a crashed test to another worker when xdist can; only
    file-scoped distribution keeps a crash failing, so these flags are part of the gate.
    The rerun flags sit in a quoted string of a GitHub expression, which shlex keeps whole.
    """
    steps = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"][job]["steps"]
    command = next(step["run"] for step in steps if step.get("name", "").startswith("Run tests"))
    words = shlex.split(command.replace("\\\n", " "))
    reruns = [word.split() for word in words if word.startswith("--reruns ")]
    assert len(reruns) == 1, f"{job}: the test step no longer names its rerun flags once"
    flags: list[str] = []
    for at, word in enumerate(words):
        if word in ("-n", "--dist"):
            flags += [word, words[at + 1]]
        elif word.startswith("--max-worker-restart="):
            flags.append(word)
    assert len(flags) == 5, f"{job}: the test step no longer names -n, --dist and --max-worker-restart once each"
    return flags + reruns[0]


def _project(tmp_path: Path, module: str) -> tuple[Path, dict[str, str]]:
    project = tmp_path / "project"
    project.mkdir()
    # Its own ini file makes the scratch project the rootdir, whatever lies above it.
    (project / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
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


def _check_paths() -> list[str]:
    """The reran-tests file that ci.yml's fresh-process step reads."""
    steps = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]["core-tests"]["steps"]
    command = next(step["run"] for step in steps if "new process" in step.get("name", ""))
    return [shlex.split(command)[2]]


def _fresh_check(tmp_path: Path) -> subprocess.CompletedProcess[str]:
    project, env = tmp_path / "project", {**os.environ, "FLAKE_FLAG": str(tmp_path / "flag")}
    env.pop("GITHUB_STEP_SUMMARY", None)
    command = [
        sys.executable, str(REPOSITORY / "scripts" / "ci_rerun_check.py"), *_check_paths(), "junit",
        "--", sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
    ]
    return subprocess.run(command, cwd=project, env=env, capture_output=True, text=True, timeout=120)


def test_a_flake_passes_the_shard_and_the_fresh_process_check(tmp_path: Path) -> None:
    assert _shard(tmp_path, FLAKY) == 0
    check = _fresh_check(tmp_path)
    assert check.returncode == 0, check.stdout
    assert "passed only on their rerun (1)" in check.stdout


def test_a_failure_only_a_cold_process_shows_fails_the_fresh_process_check(tmp_path: Path) -> None:
    assert _shard(tmp_path, COLD_START) == 0
    check = _fresh_check(tmp_path)
    assert check.returncode != 0, check.stdout
    assert "failed in a new process" in check.stdout


@pytest.mark.parametrize("job", ["core-tests", "harness-tests"])
@pytest.mark.parametrize("module", [ORDER_DEPENDENT, CRASH], ids=["persisting-state", "worker-crash"])
def test_a_breakage_still_fails_the_shard(tmp_path: Path, module: str, job: str) -> None:
    assert _shard(tmp_path, module, job) != 0

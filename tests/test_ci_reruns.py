"""A shard's single rerun lets a flake through and nothing else.

Runs real pytest with the core shard's xdist flags and `--reruns 1` in a scratch
project. A flake that passes on its rerun passes the shard; a failure that depends
on state an earlier test left behind that is still there, and a crashed worker, still fail it. The merge queue relies
on all three: it exists to catch breakage, and only flakes may pass on a second try.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

WORKFLOW = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "ci.yml"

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

CRASH = """
import os

def test_a_crashes_its_worker():
    os._exit(1)

def test_b_passes():
    # Passes, so only the crash itself can fail the shard: under --dist load or worksteal
    # the crashed test moves to another worker, reruns, and the shard would pass.
    pass
"""


def _distribution_flags(job: str) -> list[str]:
    """The shard's own -n, --dist and --max-worker-restart, read from ci.yml.

    pytest-rerunfailures moves a crashed test to another worker when xdist can; only
    file-scoped distribution keeps a crash failing, so these flags are part of the gate.
    """
    steps = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"][job]["steps"]
    command = next(step["run"] for step in steps if step.get("name", "").startswith("Run tests"))
    flags = re.search(r"(-n \d+)\s+(--dist \S+)\s+(--max-worker-restart=\d+)", command)
    assert flags, f"{job}: the test step no longer names -n, --dist and --max-worker-restart together"
    return " ".join(flags.groups()).split()


def _shard(tmp_path: Path, module: str, job: str = "core-tests") -> int:
    project = tmp_path / "project"
    project.mkdir()
    # Its own ini file makes the scratch project the rootdir, whatever lies above it.
    (project / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    (project / "test_module.py").write_text(module, encoding="utf-8")
    env = {**os.environ, "FLAKE_FLAG": str(tmp_path / "flag")}
    env.pop("LEAKED", None)
    command = [
        sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
        *_distribution_flags(job), "-o", "timeout=60",
        "--reruns", "1",
    ]
    return subprocess.run(command, cwd=project, env=env, capture_output=True, timeout=120).returncode


def test_a_flake_that_passes_its_rerun_passes_the_shard(tmp_path: Path) -> None:
    assert _shard(tmp_path, FLAKY) == 0


@pytest.mark.parametrize("job", ["core-tests", "harness-tests"])
@pytest.mark.parametrize("module", [ORDER_DEPENDENT, CRASH], ids=["persisting-state", "worker-crash"])
def test_a_breakage_still_fails_the_shard(tmp_path: Path, module: str, job: str) -> None:
    assert _shard(tmp_path, module, job) != 0

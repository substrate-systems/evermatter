"""The Cloud cell id format keeps one definition: the key custodian's.

Helm, Terraform, Ansible, shell and the runbooks cannot import Python, so they hold copies; Python code
imports keycustodian.cells.CELL_ID_RE instead.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "infra" / "key-custodian" / "src"))

from keycustodian.cells import CELL_ID_RE  # noqa: E402

# The runbooks and the contracts hold copies too, so a docs-only pull request runs this check.
pytestmark = pytest.mark.reads_repository_docs

# A copy is the base32 character class with a length. The page id format shares the class with other
# lengths, so the search covers only the trees that hold cell ids, not src/ or tests/.
_COPY = re.compile(rb"\[a-z2-7\]\{\d+\}")
_CELL_ID_TREES = ("infra", "docs/runbooks", "docs/contracts", "scripts")


def test_every_copy_of_the_cell_id_format_is_the_custodians() -> None:
    """Defect: one layer's copy drifts, so it admits or refuses ids that the custodian mints differently."""
    listed = subprocess.run(["git", "-C", str(ROOT), "ls-files", "-z", "--", *_CELL_ID_TREES],
                            check=True, capture_output=True).stdout
    copies, drifted = 0, []
    for name in filter(None, listed.decode().split("\0")):
        for found in _COPY.findall((ROOT / name).read_bytes()):
            copies += 1
            if found.decode() != CELL_ID_RE.pattern:
                drifted.append(f"{name}: {found.decode()}")

    assert copies, "no copy found: the search no longer reaches the chart, so it proves nothing"
    assert drifted == []

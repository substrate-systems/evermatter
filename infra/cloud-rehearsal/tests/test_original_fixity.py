"""The original-fixity rehearsal runs the restore runbook's blocks as written, so it must find exactly those blocks.

The run itself needs a K3s cell and is exercised by the `original-fixity` workflow mode.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys

import pytest

from cloud_rehearsal import images, original_fixity
from cloud_rehearsal.report import StepFailure


def test_the_shipped_runbook_yields_the_two_blocks_whose_lines_the_rehearsal_reads():
    # A runbook edit that adds, drops or reorders a block would otherwise surface only in a cluster run.
    check, restore = original_fixity.runbook_blocks(original_fixity.RUNBOOK.read_text())

    assert original_fixity.HASH_MATCHES in check and original_fixity.ORIGINAL_RESTORED not in check
    assert original_fixity.ORIGINAL_RESTORED in restore


def test_a_heading_inside_a_fence_does_not_end_the_section():
    text = (
        "## Restore one original\n\n```bash\n## a shell comment, not a heading\necho first\n```\n\n"
        "```bash\necho second\n```\n\n## Record\n\n```bash\necho another section\n```\n"
    )

    assert original_fixity.runbook_blocks(text) == ["## a shell comment, not a heading\necho first\n", "echo second\n"]


def test_a_section_with_another_block_count_stops_the_rehearsal():
    text = "## Restore one original\n\n```bash\necho only\n```\n\n## Record\n"

    with pytest.raises(StepFailure, match="1 closed bash blocks"):
        original_fixity.runbook_blocks(text)


def test_the_first_block_reaches_kubectl_with_only_the_variables_the_rehearsal_sets(tmp_path):
    # A runbook edit that guards a new variable would otherwise fail only after a 90-minute cluster run.
    stub = tmp_path / "bin"
    stub.mkdir()
    (stub / "kubectl").write_text("#!/bin/sh\necho kubectl-reached >&2\nexit 9\n")
    (stub / "kubectl").chmod(0o755)
    cell_id = "a" * 16
    variables = {"CELL_ID": cell_id, "SNAPSHOT": "0" * 64, "SCRATCH": f"exo-scratch-{cell_id}-1",
                 "ORIGINAL": "Evidence/a.bin", "KIND": "file", "EXPECTED": "1" * 64}
    env = original_fixity.runbook_env(variables, tmp_path / "kubeconfig")
    env["PATH"] = f"{stub}{os.pathsep}{env['PATH']}"
    blocks = original_fixity.runbook_blocks(original_fixity.RUNBOOK.read_text())

    result = subprocess.run(["bash", "-c", original_fixity.runbook_script(blocks)], cwd=images.REPO_ROOT,
                            env=env, capture_output=True, text=True, timeout=120, check=False)

    assert result.returncode == 3, result.stderr
    assert "kubectl-reached" in result.stderr


# What `exomem.originals.original_state` returns, as far as the FACTS script reads it. The real function needs a
# cell's vault, so the script runs here against this stand-in; the `original-fixity` mode runs it on the real one.
FAKE_ORIGINALS = """
import json, os
from pathlib import Path
from types import SimpleNamespace

def original_state(vault, relative):
    spec = json.loads(os.environ["FAKE_SNAPSHOT"])
    pooled = spec.get("local_path")
    return SimpleNamespace(state="local", local_path=Path(pooled) if pooled else None,
                           binary_sha256=spec["sha256"], reference=spec.get("reference"),
                           replicas=tuple(spec.get("replicas", ())))
"""
ORIGINAL = "Knowledge Base/Evidence/a.bin"


def _facts(tmp_path, snapshot: dict) -> dict:
    fake = tmp_path / "fake" / "exomem"
    fake.mkdir(parents=True)
    (fake / "__init__.py").write_text("")
    (fake / "originals.py").write_text(FAKE_ORIGINALS)
    env = {**os.environ, "PYTHONPATH": str(fake.parent), "EXOMEM_VAULT_PATH": str(tmp_path / "vault"),
           "FAKE_SNAPSHOT": json.dumps(snapshot)}
    result = subprocess.run([sys.executable, "-c", original_fixity.FACTS, ORIGINAL], env=env,
                            capture_output=True, text=True, timeout=60, check=True)
    [fact] = json.loads(result.stdout)
    return fact


def test_a_pooled_filing_is_hashed_in_the_pool_where_it_keeps_no_file(tmp_path):
    # Before the fix the script opened the filing path, which a pooled filing does not have, so it chose nothing.
    vault = (tmp_path / "vault").resolve()
    data = b"pooled bytes"
    digest = hashlib.sha256(data).hexdigest()
    blob = vault / "Knowledge Base" / "_Originals" / "sha256" / digest[:2] / f"{digest}.blob"
    blob.parent.mkdir(parents=True)
    blob.write_bytes(data)

    fact = _facts(tmp_path, {"sha256": digest, "local_path": str(blob)})

    assert (fact["file_sha256"], fact["size"]) == (digest, len(data))
    assert (fact["layout"], fact["location"]) == ("pooled", blob.relative_to(vault).as_posix())
    assert original_fixity.restorable([fact]) == [fact]


def test_a_filed_original_is_hashed_at_its_path(tmp_path):
    data = b"filed bytes"
    path = tmp_path / "vault" / ORIGINAL
    path.parent.mkdir(parents=True)
    path.write_bytes(data)

    fact = _facts(tmp_path, {"sha256": hashlib.sha256(data).hexdigest()})

    assert (fact["layout"], fact["location"], fact["file_sha256"]) == ("filed", ORIGINAL, hashlib.sha256(data).hexdigest())
    assert original_fixity.restorable([fact]) == [fact]


@pytest.mark.parametrize("copy", [{"reference": {"store": "cache"}}, {"replicas": [{"store": "archive"}]}])
def test_an_original_with_a_store_copy_or_a_replica_is_left_to_fixity(tmp_path, copy):
    # Fixity restores from either itself; the runbook is for an original that has neither.
    data = b"copied bytes"
    path = tmp_path / "vault" / ORIGINAL
    path.parent.mkdir(parents=True)
    path.write_bytes(data)

    fact = _facts(tmp_path, {"sha256": hashlib.sha256(data).hexdigest(), **copy})

    assert fact["store_copy"] is True
    assert original_fixity.restorable([fact]) == []

"""The media child runs in a process of its own, which binds no layout until the child binds it.

The ledger, the child and parent handoff and the atomic commit are real (the pattern of
`test_speech_attach_running_job`); the original is a shared pool object (`test_pooled_media_processing`).
"""

from __future__ import annotations

import os

import pytest
from test_shared_originals import _pooled_capture

from evermatter import init, kbdir, layout, media_jobs, media_processing, media_worker


@pytest.fixture(autouse=True)
def _isolated_runtime(tmp_path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("EVERMATTER_WRITER_LEASE_STATE_DIR", str(tmp_path / "writer-state"))
    monkeypatch.delenv("EVERMATTER_DISABLE_MEDIA_EXTRACTION", raising=False)


def test_the_media_child_extracts_a_pooled_original_in_a_root_vault(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A new vault is `root`. A child that never bound it looked for the pool under the `nested` root, so every job
    of a pooled original ended "input identity unavailable" and nothing attached to a new vault was extracted."""
    vault = tmp_path / "flat"
    init.init_vault(vault, vault_layout="root")
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(vault))
    added = _pooled_capture(vault, tmp_path, monkeypatch, "minutes.txt", b"the minutes of the quarterly meeting")
    worker = media_worker.MediaWorker(vault, execution_mode="process")
    media_processing.reconcile_media(vault, added.artifact_path)
    # The child starts as a fresh process, with no layout bound.
    kbdir.unbind()

    media_worker.run_child(vault, parent_pid=os.getpid(), idle_seconds=0.1)
    # The serving parent binds its vault when it resolves it.
    layout.bind(vault)
    worker._drain_parent_results()

    assert "quarterly meeting" in (vault / (added.artifact_path + ".md")).read_text(encoding="utf-8")
    assert media_jobs.MediaJobStore(vault).counts()["pending"] == 0

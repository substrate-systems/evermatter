import asyncio
import hashlib
import mailbox
import time
from types import SimpleNamespace

from cloud_rehearsal import mailbox_import
from cloud_rehearsal.large_import import IMPORT_JOB_PHASE, Sampler
from cloud_rehearsal.mailbox_import import write_mailbox
from cloud_rehearsal.report import StepFailure


def test_fixture_is_one_mailbox_with_distinct_messages(tmp_path):
    path = tmp_path / "archive.mbox"
    fixture = write_mailbox(path, 5)
    box = mailbox.mbox(path, create=False)
    try:
        assert [message["Subject"] for message in box] == [f"Volume rehearsal message {n}" for n in range(1, 6)]
        assert len({message["Message-ID"] for message in box}) == 5
    finally:
        box.close()
    data = path.read_bytes()
    assert fixture == {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(), "messages": 5, "photos": 1}


def test_transfer_sampler_reads_the_import_job_instead_of_prepare_or_cleanup(tmp_path):
    class Context:
        stack = SimpleNamespace(workdir=tmp_path)
        a = SimpleNamespace(cell_id="test-cell")

        def namespace(self, cell_id):
            return f"exo-cell-{cell_id}"

        def kube_json(self, *args):
            assert args[-1].endswith("=import")
            return {"items": [{
                "metadata": {"name": f"{owner}-pod", "ownerReferences": [{"name": owner, "kind": "Job"}]},
                "status": {"containerStatuses": [{"name": "import", "state": {"running": {}}}]},
            } for owner in ("job-prepare", "job-cleanup", "job-import")]}

        def kubectl(self, *args):
            assert args[0] == "exec" and "job-import-pod" in args
            return SimpleNamespace(stdout="2048 4096\n")

    sampler = Sampler(Context(), sample_import_job=True)
    sampler.label = IMPORT_JOB_PHASE
    row = sampler.read()
    assert (row["volume_reader"], row["import_job"], row["volume_used"], row["volume_total"]) == (
        "import_job", "job-import", 2048, 4096)


def test_index_observation_retains_retries_and_needs_three_successful_empty_reads(monkeypatch):
    empty = {"semantic": 0, "full": 0, "graph": 0, "graph_rebuild": 0}
    readings = iter([
        {"counts": {**empty, "semantic": 2},
         "semantic_retries": {"embedding_failed": {"count": 1, "max_attempts": 2}}},
        {"counts": {**empty, "graph_rebuild": 1}},
        {"counts": empty},
        StepFailure("the pod did not answer"),
        {"counts": empty},
        {"counts": empty},
        {"counts": empty},
    ])

    def read(_ctx, _script, *, attempts):
        assert attempts == 1
        result = next(readings)
        if isinstance(result, Exception):
            raise result
        return result

    async def skip_wait(seconds):
        assert seconds > 0

    monkeypatch.setattr(mailbox_import, "exec_json", read)
    monkeypatch.setattr(mailbox_import.asyncio, "sleep", skip_wait)
    result = asyncio.run(mailbox_import.observe_index(None, deadline=None))

    assert result["state"] == "drained" and result["polls"] == 7
    assert result["observations"][0]["semantic_retries"]["embedding_failed"]["max_attempts"] == 2
    assert result["observations"][1]["counts"]["graph_rebuild"] == 1
    assert result["observations"][3]["counts"] == {"unread": None}
    assert result["last_counts"] == empty


def test_index_observation_does_not_open_a_poll_after_its_deadline(monkeypatch):
    def unexpected_poll(*args, **kwargs):
        raise AssertionError("the observer started a poll after its deadline")

    monkeypatch.setattr(mailbox_import, "exec_json", unexpected_poll)
    result = asyncio.run(mailbox_import.observe_index(None, deadline=time.monotonic() - 1))

    assert result["state"] == "timed_out"
    assert result["polls"] == 0 and result["last_counts"] is None

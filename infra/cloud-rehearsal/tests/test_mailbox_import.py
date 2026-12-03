import hashlib
import mailbox
from types import SimpleNamespace

from cloud_rehearsal.large_import import IMPORT_JOB_PHASE, Sampler
from cloud_rehearsal.mailbox_import import write_mailbox


def test_fixture_is_one_mailbox_with_distinct_messages(tmp_path):
    path = tmp_path / "archive.mbox"
    fixture = write_mailbox(path, 3)
    box = mailbox.mbox(path, create=False)
    try:
        assert [message["Subject"] for message in box] == [f"Volume rehearsal message {n}" for n in (1, 2, 3)]
        assert len({message["Message-ID"] for message in box}) == 3
    finally:
        box.close()
    data = path.read_bytes()
    assert fixture == {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(), "messages": 3}


def test_transfer_sampler_reads_the_import_job_instead_of_prepare_or_cleanup(tmp_path):
    class Context:
        stack = SimpleNamespace(workdir=tmp_path)
        a = SimpleNamespace(cell_id="test-cell")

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

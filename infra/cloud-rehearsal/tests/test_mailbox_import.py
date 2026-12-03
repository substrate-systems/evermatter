import hashlib
import mailbox
from types import SimpleNamespace

from cloud_rehearsal.large_import import Sampler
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


def test_sampler_reads_the_job_when_the_runtime_releases_the_volume(tmp_path):
    class Context:
        stack = SimpleNamespace(workdir=tmp_path)
        a = SimpleNamespace(cell_id="test-cell")

        def runtime_pod(self, cell_id):
            return None

        def kube_json(self, *args):
            return {"items": [
                {"metadata": {"name": "job-finished"}, "status": {"containerStatuses": [
                    {"name": "import", "state": {"terminated": {}}}]}},
                {"metadata": {"name": "job-active"}, "status": {"containerStatuses": [
                    {"name": "import", "state": {"running": {}}}]}},
            ]}

        def kubectl(self, *args):
            assert args[0] == "exec" and "job-active" in args
            return SimpleNamespace(stdout="2048 4096\n")

    row = Sampler(Context(), sample_import_job=True).read()
    assert (row["volume_reader"], row["volume_used"], row["volume_total"]) == ("import_job", 2048, 4096)

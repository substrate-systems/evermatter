"""Two busy answers in a row, then a free store: does one held upload still save?"""
import io
import pytest
from evermatter import add, client_artifacts, held_uploads
from evermatter.cli_ops import OpError
from evermatter.governance import principal
from test_one_step_upload import *  # noqa: F403
from test_one_step_upload import _save_source


@pytest.mark.parametrize("where", ["before", "after"])
def test_two_busy_answers_leave_the_hold(upload_env, source_schema, monkeypatch, where):  # noqa: F811
    root, who = upload_env[0], upload_env[1]
    with principal.request_scope(who):
        handle = held_uploads.hold(root, io.BytesIO(b"sample bytes"), lane="source", filename="recording.bin",
                                   content_type="application/octet-stream", max_bytes=1 << 20)["file"]
    module, name = (client_artifacts, "_earlier_source") if where == "before" else (add, "add")

    def busy(*a, **k):
        raise OpError("COLLECTION_STORE_BUSY", "busy", details={"status": "retryable", "committed": False})

    for turn in (1, 2):
        with monkeypatch.context() as refusal, pytest.raises(OpError) as caught:
            refusal.setattr(module, name, busy)
            _save_source(upload_env, source_schema, files=[handle])
        print("ANSWER", where, turn, caught.value.code)
        assert caught.value.code == "COLLECTION_STORE_BUSY"
        with principal.request_scope(who):
            assert held_uploads.live(root, handle["download_url"]) is not None, turn
    saved = _save_source(upload_env, source_schema, files=[handle])
    assert saved["files"][0]["outcome"] == "stored"

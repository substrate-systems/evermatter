"""An old queued Source keeps its file failures when its raw download expires."""

import test_write_intake
from test_client_artifacts import _Connection, _Response
from test_write_intake import _command, _hold_and_queue, _send, _wait_for_state

from evermatter import client_artifacts

drainer = test_write_intake.drainer
managers = test_write_intake.managers


def test_old_source_receipt_fails_when_its_only_handle_expires(vault, source_schema, managers, drainer, monkeypatch):
    _, holder = managers
    monkeypatch.setenv("EVERMATTER_WIDE_MUTATION_BOUNDARY", "1")
    monkeypatch.setenv("EVERMATTER_BUSY_INTAKE_AFTER_SECONDS", "0.1")
    fetches = []

    def expired(*_args, **_kwargs):
        fetches.append(True)
        response = _Response(content_length="0", blocks=[b""], content_type="text/plain")
        response.status = 403
        return _Connection(response)

    monkeypatch.setattr(client_artifacts, "resolve_public_addresses", lambda *_args, **_kwargs: ("8.8.8.8",))
    monkeypatch.setattr(client_artifacts, "_PinnedHTTPSConnection", expired)
    arguments = {"title": "Expired fixture Source", "source_kind": "session", "files": [{
        "file_id": "fixture-file", "file_name": "expired.txt", "download_url": "https://files.example/expired",
    }]}
    (accepted,) = _hold_and_queue(holder, vault, lambda: _send(
        _command("capture_source"), vault, arguments, injected=(source_schema,),
    ))
    ref = accepted["queued_write"]["ref"]
    settled = _wait_for_state(vault, ref, "failed")
    assert settled["status"] == "failed"
    assert settled["error"]["code"] == "SOURCE_ATTACHMENTS_FAILED"
    assert settled["error"]["committed"] is False
    (failed,) = settled["error"]["files"]
    assert (failed["file_id"], failed["code"]) == ("fixture-file", "SAFE_FETCH_FAILED")
    assert fetches == [True]
    assert not list((vault / "Knowledge Base" / "Sources").rglob("*expired-fixture-source.txt"))


def test_old_source_receipt_with_one_expired_handle_fails_naming_it_and_keeps_its_files(
    vault, source_schema, managers, drainer, monkeypatch,
):
    """Defect: the batch stored its fresh file and settled as applied with its arguments dropped, so the file whose
    link had expired was gone from the receipt and nothing named it to send again."""
    _, holder = managers
    monkeypatch.setenv("EVERMATTER_WIDE_MUTATION_BOUNDARY", "1")
    monkeypatch.setenv("EVERMATTER_BUSY_INTAKE_AFTER_SECONDS", "0.1")
    expired = _Response(content_length="0", blocks=[b""], content_type="text/plain")
    expired.status = 403
    responses = iter([_Response(content_length="8", blocks=[b"figures\n", b""], content_type="text/plain"), expired])
    monkeypatch.setattr(client_artifacts, "resolve_public_addresses", lambda *_args, **_kwargs: ("8.8.8.8",))
    monkeypatch.setattr(client_artifacts, "_PinnedHTTPSConnection", lambda *_args, **_kwargs: _Connection(next(responses)))
    arguments = {"title": "Partly expired fixture Source", "source_kind": "session", "files": [
        {"file_id": "fresh-file", "file_name": "fresh.txt", "download_url": "https://files.example/fresh"},
        {"file_id": "expired-file", "file_name": "expired.txt", "download_url": "https://files.example/expired"},
    ]}
    (accepted,) = _hold_and_queue(holder, vault, lambda: _send(
        _command("capture_source"), vault, arguments, injected=(source_schema,),
    ))
    settled = _wait_for_state(vault, accepted["queued_write"]["ref"], "failed")
    assert settled["error"]["unapplied"] == {"count": 1, "positions": [1]}
    assert settled["error"]["committed"] is True
    assert [(file["file_id"], file["outcome"]) for file in settled["error"]["files"]] == [
        ("fresh-file", "stored"), ("expired-file", "failed")]
    assert [file["file_id"] for file in settled["arguments"]["files"]] == ["fresh-file", "expired-file"]

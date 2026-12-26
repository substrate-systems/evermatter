"""An old queued Source keeps its file failures when its raw download expires."""

import pytest
import test_write_intake
from test_client_artifacts import _Connection, _Response
from test_write_intake import _command, _Hold, _hold_and_queue, _send, _wait_for_state

from evermatter import client_artifacts, write_intake, write_intake_pins, writer_lease
from evermatter.cli_ops import OpError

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


def _answering(monkeypatch, *statuses: int) -> None:
    """Every download gets the next status, and the last one again after that."""
    left = list(statuses)

    def connect(*_args, **_kwargs):
        status = left.pop(0) if len(left) > 1 else left[0]
        body = b"figures\n" if status == 200 else b""
        response = _Response(content_length=str(len(body)), blocks=[body, b""] if body else [b""],
                             content_type="text/plain")
        response.status = status
        return _Connection(response)

    monkeypatch.setattr(client_artifacts, "resolve_public_addresses", lambda *_args, **_kwargs: ("8.8.8.8",))
    monkeypatch.setattr(client_artifacts, "_PinnedHTTPSConnection", connect)


def _kept_source(vault, source_schema, holder, monkeypatch, *names: str, **fields) -> str:
    """A Source that a busy vault refused, kept with its links and without the bytes, as when no file could be pinned."""
    _answering(monkeypatch, 200)
    monkeypatch.setenv("EVERMATTER_CAPTURE_WAIT_SECONDS", "0")
    arguments = {"title": "Kept fixture Source", "source_kind": "session", "files": [
        {"file_id": name, "file_name": f"{name}.txt", "download_url": f"https://files.example/{name}"}
        for name in names], **fields}
    monkeypatch.setenv("EVERMATTER_BUSY_INTAKE", "0")
    with monkeypatch.context() as unpinned, _Hold(holder, vault), pytest.raises(OpError) as refused:
        unpinned.setattr(write_intake_pins, "plan", lambda *_args: None)
        _send(_command("capture_source"), vault, arguments, injected=(source_schema,))
    return refused.value.kept["ref"]


def _redeem(vault, ref: str, overrides: dict | None = None) -> dict:
    return _send(_command("triage_memory"), vault, {
        "ref": ref, "action": "redeem-save", **({"overrides": overrides} if overrides else {})})


def test_a_redeem_whose_only_link_expired_returns_the_save_to_kept_and_says_that_no_file_was_stored(
    vault, source_schema, managers, monkeypatch,
):
    """Defect: the redeem ended the row as MUTATION_OUTCOME_UNKNOWN, so the person read that the file may have landed
    although every file of the call had failed."""
    ref = _kept_source(vault, source_schema, managers[1], monkeypatch, "expired")
    _answering(monkeypatch, 403)

    with pytest.raises(OpError) as refused:
        _redeem(vault, ref)

    error = refused.value
    assert error.code == "SOURCE_ATTACHMENTS_FAILED"
    assert error.details["committed"] is False
    assert [(file["file_id"], file["code"]) for file in error.details["files"]] == [("expired", "SAFE_FETCH_FAILED")]
    assert error.details["files"][0]["reason"] in error.message
    assert "obtain a fresh one" in error.remediation
    assert error.kept["ref"] == ref
    assert write_intake.read(vault, ref)["queued_write"]["state"] == "kept"
    assert not list((vault / "Knowledge Base" / "Sources").rglob("*kept-fixture-source*"))

    _answering(monkeypatch, 200)
    landed = _redeem(vault, ref)
    assert landed["redeemed"] == {"ref": ref, "state": "applied"}


def test_a_redeem_that_stored_one_of_two_files_still_ends_incomplete(
    vault, source_schema, managers, monkeypatch,
):
    ref = _kept_source(vault, source_schema, managers[1], monkeypatch, "fresh", "expired")
    _answering(monkeypatch, 200, 403)

    reply = _redeem(vault, ref)

    assert reply["redeemed"] == {"ref": ref, "state": "failed"}
    row = write_intake.read(vault, ref)["queued_write"]
    assert (row["state"], row["error"]["code"]) == ("failed", write_intake.INCOMPLETE_SAVE)
    assert row["error"]["unapplied"] == {"count": 1, "positions": [1]}


def test_a_redeem_that_reached_its_commit_never_says_that_nothing_was_stored(
    vault, source_schema, managers, monkeypatch,
):
    ref = _kept_source(vault, source_schema, managers[1], monkeypatch, "expired")
    _answering(monkeypatch, 403)
    invoke = writer_lease.invoke_command

    def note_running(command, *args, **kwargs):
        if (current := write_intake._REDEEM.get()) is not None:
            write_intake.mark_replay_reached_commit()
            assert current.commit_reached
        return invoke(command, *args, **kwargs)

    monkeypatch.setattr(writer_lease, "invoke_command", note_running)

    with pytest.raises(OpError) as refused:
        _redeem(vault, ref)

    assert refused.value.code == "MUTATION_OUTCOME_UNKNOWN"
    assert write_intake.read(vault, ref)["queued_write"]["state"] == "failed"


@pytest.mark.parametrize("overrides", [None, {"files": [{
    "file_id": "expired", "file_name": "expired.txt", "download_url": "https://files.example/again"}]}])
def test_a_failed_redeem_after_a_part_was_stored_never_stores_that_part_twice(
    vault, source_schema, managers, monkeypatch, overrides,
):
    """Defect of a first repair: the refusal let the whole batch run again and stored its protected file twice."""
    ref = _kept_source(vault, source_schema, managers[1], monkeypatch, "fresh", "expired", raw_protection=True)
    _answering(monkeypatch, 200, 403)
    first = {"files": [{
        "file_id": "fresh", "file_name": "fresh.txt", "download_url": "https://files.example/fresh"}]}
    assert _redeem(vault, ref, first)["redeemed"]["state"] == "failed"

    def originals():
        return sorted(path for path in (vault / "Knowledge Base").rglob("*")
                      if path.is_file() and path.read_bytes() == b"figures\n")

    stored = originals()
    assert len(stored) == 1
    for status in (403, 200, 200):
        _answering(monkeypatch, status)
        with pytest.raises(OpError) as refused:
            _redeem(vault, ref, overrides)
        assert refused.value.code != write_intake.NO_FILE_STORED

    assert originals() == stored


@pytest.mark.parametrize("protected", ["kept so", "by the override"])
def test_a_refused_redeem_leaves_a_partly_stored_save_as_it_was(
    vault, source_schema, managers, monkeypatch, protected,
):
    """Defect: any refusal returned the row to kept and dropped its partial answer, so the whole batch was offered
    again and its protected file was stored twice."""
    override = {"raw_protection": True} if protected == "by the override" else {}
    ref = _kept_source(vault, source_schema, managers[1], monkeypatch, "fresh", "expired",
                       **({} if override else {"raw_protection": True}))
    _answering(monkeypatch, 200)
    assert _redeem(vault, ref, {**override, "files": [{
        "file_id": "fresh", "file_name": "fresh.txt", "download_url": "https://files.example/fresh"}]}
    )["redeemed"]["state"] == "failed"
    with pytest.raises((OpError, ValueError)):
        _redeem(vault, ref, {"no_such_field": True})
    row = write_intake.read(vault, ref)["queued_write"]
    assert (row["state"], row["error"]["code"]) == ("failed", write_intake.INCOMPLETE_SAVE)

    for status in (403, 200):
        _answering(monkeypatch, status)
        with pytest.raises(OpError) as refused:
            _redeem(vault, ref)
        assert refused.value.code != write_intake.NO_FILE_STORED

    assert len([path for path in (vault / "Knowledge Base").rglob("*")
                if path.is_file() and path.read_bytes() == b"figures\n"]) == 1


@pytest.mark.parametrize("code", ["ADOPTION_REPLAY_UNVERIFIABLE", "IMPORT_RECEIPT_UNAVAILABLE"])
def test_a_file_whose_earlier_copy_could_not_be_checked_is_no_proof_that_nothing_is_stored(code):
    failed = {"files": [{"outcome": "failed", "code": "SAFE_FETCH_FAILED"}], "summary": {"stored": 0, "failed": 1}}
    unproven = {**failed, "files": [{"outcome": "failed", "code": code}]}

    assert write_intake.all_source_files_failed("capture_source", {"files": [{}]}, failed)
    assert not write_intake.all_source_files_failed("capture_source", {"files": [{}]}, unproven)

"""A save that landed closes its kept row later, when its landing could not close it in time.

The landing gives that settlement a short bound. Past it the row stayed open: its sender heard of a failed save that
is saved, and a redeem of the row wrote it a second time. The completed claim of the landed call proves the landing
(OpenSpec keep-every-write-attempt, decision 15).
"""

from __future__ import annotations

import hashlib
import json
import os
import pickle
import sqlite3
import tempfile
import threading
from collections.abc import Callable, Mapping
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from test_write_intake import _command, _Hold, _send, _wait_for_state
from test_write_intake import drainer as drainer  # noqa: F401 - the fixture, by name
from test_write_intake import managers as managers  # noqa: F401 - the fixture, by name
from test_write_intake_files import _kept_row, _lose_the_next_reply, _pinned_files
from test_write_intake_files import (
    ready_intake as ready_intake,  # noqa: F401 - the fixture, by name
)

from evermatter import (
    agent_refusal,
    cli_ops,
    client_artifacts,
    write_intake,
    write_intake_redeem,
    write_intake_sweep,
    write_intake_unknown,
    writer_lease,
)
from evermatter import write_intake_kept as kept
from evermatter.cli_ops import OpError
from evermatter.governance.principal import local_owner_principal, request_scope

PAGE = "Knowledge Base/Notes/Insights/percentage-based-feature-flag-rollout.md"
LINE = "A second check of the cohort runs at noon."
#: Two saves of the line. An observation is added again each time it is sent, and an edit reaches the dispatcher in
#: another shape than the one it was sent in.
SAVES = {
    "observation": ("observe_memory", {"path": PAGE, "operation": "add", "category": "fact", "content": LINE}),
    "edit": ("edit_memory", {"path": PAGE, "why": "Add the noon check.", "operation": {
        "kind": "edit_section", "heading": "Where it applies", "new_string": f"\n{LINE}\n"}}),
}


@pytest.fixture(autouse=True)
def _refuse_when_busy(monkeypatch: pytest.MonkeyPatch) -> None:
    """A busy save is refused with its input kept, never queued."""
    monkeypatch.setenv("EVERMATTER_BUSY_INTAKE", "0")
    monkeypatch.setenv("EVERMATTER_CAPTURE_WAIT_SECONDS", "0")


def _row(vault: Path) -> dict:
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        conn.row_factory = sqlite3.Row
        (row,) = conn.execute("SELECT * FROM intake WHERE kept_custody = 1").fetchall()
    return dict(row)


def _refused(vault: Path, holder: writer_lease.LeaseManager, save: str = "observation", **send) -> str:
    """Send the save while another save holds the vault; return the reference of the row that keeps it."""
    command, sent = SAVES[save]
    with _Hold(holder, vault), pytest.raises(OpError) as refused:
        _send(_command(command), vault, sent, **send)
    assert refused.value.code == "MUTATION_BUSY"
    return refused.value.kept["ref"]


@contextmanager
def _settles_too_slowly(monkeypatch: pytest.MonkeyPatch):
    """The write that settles a landed save's kept row runs out of its bound."""
    @contextmanager
    def too_slow(*_args, **_kwargs):
        raise TimeoutError
        yield  # pragma: no cover - makes this a context manager

    with monkeypatch.context() as patch:
        patch.setattr(kept, "_transaction", too_slow)
        yield


def _landed_without_settling(vault: Path, monkeypatch: pytest.MonkeyPatch, save: str = "observation", **send) -> None:
    """Send the save again: it lands, and the write that settles its kept row runs out of its bound."""
    command, sent = SAVES[save]
    with _settles_too_slowly(monkeypatch):
        _send(_command(command), vault, sent, **send)
    assert _times_written(vault) == 1
    assert _row(vault)["state"] == kept.KEPT


def _resend_as(vault: Path, around: Callable[[Callable[[], Any]], Any]) -> None:
    """Send the observation again, with its leaf run inside `around`."""
    name, sent = SAVES["observation"]
    command = _command(name)
    _send(replace(command, leaf=lambda *args, **kwargs: around(lambda: command.leaf(*args, **kwargs))), vault, sent)


def _redeem(vault: Path, ref: str, overrides: Mapping[str, Any] | None = None) -> dict:
    with request_scope(local_owner_principal(surface="mcp")):
        return write_intake_redeem.redeem(vault, ref, overrides or {})


def _times_written(vault: Path) -> int:
    return (vault / PAGE).read_text(encoding="utf-8").count(LINE)


@pytest.mark.parametrize("save", SAVES)
def test_the_sweep_closes_a_kept_save_whose_resend_landed_and_could_not_settle_it(
    vault: Path, managers, monkeypatch: pytest.MonkeyPatch, save: str,
) -> None:
    """Defect: nothing ever settled the row, so each later reply named a failed save that is saved."""
    writer, holder = managers
    ref = _refused(vault, holder, save)
    assert write_intake_sweep.sweep(vault, writer) == 0  # nothing has landed yet
    _landed_without_settling(vault, monkeypatch, save)

    assert write_intake_sweep.sweep(vault, writer) == 1

    row = _row(vault)
    assert (row["state"], row["arguments"], row["error_code"]) == (write_intake.APPLIED, None, None)
    with request_scope(local_owner_principal(surface="mcp")):
        assert write_intake.read(vault, ref)["queued_write"]["status"] == write_intake.COMMITTED
        assert "unsettled_writes" not in write_intake.with_unsettled_writes(vault, {"user_summary": "Updated."})
    assert write_intake_sweep.sweep(vault, writer) == 0


@pytest.mark.parametrize("save", SAVES)
def test_a_redeem_of_a_kept_save_whose_resend_landed_writes_nothing(
    vault: Path, managers, monkeypatch: pytest.MonkeyPatch, save: str,
) -> None:
    """Defect: before any sweep, the redeem added the observation a second time, or said that the page had changed."""
    _writer, holder = managers
    ref = _refused(vault, holder, save)
    _landed_without_settling(vault, monkeypatch, save)

    reply = _redeem(vault, ref)

    assert (reply["outcome"], reply["mutated"]) == ("already_applied", False)
    assert _times_written(vault) == 1
    assert _row(vault)["state"] == write_intake.APPLIED


def test_a_redeem_that_cannot_check_for_a_landing_sends_nothing_and_keeps_the_save(
    vault: Path, managers, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _writer, holder = managers
    ref = _refused(vault, holder)
    _landed_without_settling(vault, monkeypatch)

    def unreadable(*_args, **_kwargs):
        raise TimeoutError("the landed calls could not be checked in time")

    with monkeypatch.context() as patch:
        patch.setattr(writer_lease.IdempotencyStore, "standings", unreadable)
        with pytest.raises(OpError) as refused:
            _redeem(vault, ref)

    assert (refused.value.code, refused.value.details["status"]) == ("MUTATION_BUSY", "retryable")
    assert _times_written(vault) == 1
    assert (_row(vault)["state"], _row(vault)["arguments"] is not None) == (kept.KEPT, True)
    assert _redeem(vault, ref)["outcome"] == "already_applied"


@pytest.mark.parametrize("send", [{"scope": "principal:session-b"}, {"scope": None}])
def test_a_kept_save_stays_open_without_the_claim_of_its_own_call(
    vault: Path, managers, monkeypatch: pytest.MonkeyPatch, send: dict,
) -> None:
    """Another caller's identical save, or one that took no claim, proves nothing about the caller's own call."""
    writer, holder = managers
    _refused(vault, holder)
    _landed_without_settling(vault, monkeypatch, **send)

    assert write_intake_sweep.sweep(vault, writer) == 0

    assert (_row(vault)["state"], _row(vault)["arguments"] is not None) == (kept.KEPT, True)


def test_a_save_refused_again_after_an_identical_one_landed_stays_open(
    vault: Path, managers, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The person may add the same observation again later. An earlier landing never closes that later refusal."""
    writer, holder = managers
    ref = _refused(vault, holder)
    _landed_without_settling(vault, monkeypatch)
    landed_at = writer.idempotency.clock()
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        conn.execute("UPDATE intake SET updated_at = ?", (landed_at + 1,))  # the later refusal of the same call

    assert write_intake_sweep.sweep(vault, writer) == 0

    assert (_row(vault)["state"], _row(vault)["arguments"] is not None) == (kept.KEPT, True)
    assert _redeem(vault, ref)["redeemed"]["state"] == write_intake.APPLIED
    assert _times_written(vault) == 2


def _refused_since(vault: Path) -> None:
    """The kept row is refused once more, after the landing that is about to settle."""
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        conn.execute("UPDATE intake SET updated_at = updated_at + 3600 WHERE kept_custody = 1")


@pytest.mark.parametrize("more", [{}, {"context": "Counted at noon."}], ids=["same-call", "another-call"])
def test_a_landing_settles_no_refusal_that_came_after_it(vault: Path, managers, more: dict[str, str]) -> None:
    """Defect: a save that landed, and settled only after the same content had been refused once more, closed the later
    refusal too. The sweep has always left it open."""
    _writer, holder = managers
    ref = _refused(vault, holder)
    name, sent = SAVES["observation"]
    command = _command(name)

    def refused_while_it_settles(*args, **kwargs):
        landed = command.leaf(*args, **kwargs)
        _refused_since(vault)
        return landed

    _send(replace(command, leaf=refused_while_it_settles), vault, {**sent, **more})

    row = _row(vault)
    assert (row["state"], row["superseded_at"], row["arguments"] is not None) == (kept.KEPT, None, True)
    assert _redeem(vault, ref)["redeemed"]["state"] == write_intake.APPLIED
    assert _times_written(vault) == 2


def test_a_queued_save_settles_no_refusal_that_came_after_it_landed(
    vault: Path, managers, drainer, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A repeated call that gets the receipt of a queued save reports a landing in the past."""
    _writer, holder = managers
    monkeypatch.setenv("EVERMATTER_BUSY_INTAKE", "1")
    name, sent = SAVES["observation"]
    with _Hold(holder, vault):
        queued = _send(_command(name), vault, sent)["queued_write"]["ref"]
    _wait_for_state(vault, queued, write_intake.APPLIED)
    monkeypatch.setenv("EVERMATTER_BUSY_INTAKE", "0")
    _refused(vault, holder, scope="principal:session-b")
    _refused_since(vault)

    again = _send(_command(name), vault, sent)

    assert again["queued_write"]["ref"] == queued, again
    assert (_row(vault)["state"], _row(vault)["superseded_at"]) == (kept.KEPT, None)


def _person(name: str, **extra: Any) -> dict[str, Any]:
    return {"operation": "create-entity", "entity_type": "person", "name": name, "summary": f"{name} keeps the harbour.",
            **extra}


@pytest.mark.parametrize(("kind", "route", "change", "closes"), [
    ("observation", "same", {}, True),
    ("observation", "queued", {}, True),
    ("observation", "lost-sweep", {}, True),
    ("observation", "lost-redeem", {}, True),
    ("observation", "lost-send", {}, True),
    ("observation", "redeem", {"content": "The check moved indoors."}, True),
    ("observation", "another", {"until": "2020-01-31"}, False),
    ("entity", "same", {}, False),
    ("entity", "queued", {}, False),
    ("note", "same", {}, False),
    ("recap", "another", {"subject": "Tool racks"}, False),
    ("unchanged", "same", {}, True),
    ("entity", "lost-sweep", {}, False),
    ("entity", "lost-redeem", {}, False),
    ("entity", "lost-send", {}, False),
    ("entity", "redeem", {}, False),
    ("entity", "redeem-loses-reply", {}, False),
    ("record", "another", {"word_count": ("£900", 900)}, False),
    ("record", "another", {"word_count": ("Oak,Ash,Elm", 3)}, False),
    ("record", "another", {"word_count": ("not-paid", 1)}, False),
    ("record", "another", {"word_count": ("2026-03-01/2026-03-09", 2)}, False),
    ("record", "another", {"word_count": ("twelve", 12)}, True),
    ("record", "another", {"word_count": ("twelve", 12), "channels": (None, ["print"])}, True),
], ids=[
    "same-observation", "queued-observation", "sweep-observation", "redeem-after-lost-observation",
    "send-after-lost-observation", "explicit-override", "expiry-added", "same-entity", "queued-entity",
    "ignored-note-project", "recap-subject-case", "already-satisfied-observation",
    "sweep-entity", "redeem-after-lost-entity", "send-after-lost-entity", "redeem-entity", "reply-lost-during-redeem",
    "currency", "names", "hyphen", "date-range", "plain-word", "extra-row-field",
])
def test_a_kept_save_closes_only_when_its_input_is_accounted_for(
    vault: Path, managers, monkeypatch, request, kind: str, route: str, change: dict, closes: bool,
) -> None:
    """Run each route on the store. A closed row requires the whole save, including its relations and qualifiers."""
    writer, holder = managers
    replies = []
    if kind == "record":
        from record_fixtures import ledger_item, setup_ledger_collection
        from test_write_intake_carried import _Client

        from evermatter import record_formats, structured_collections

        collection = setup_ledger_collection(vault)
        client = _Client(vault, monkeypatch)
        arguments = {"collection": collection.relative_to(vault).as_posix(), "why": "Log the entry.", "hold": False}
        original = ledger_item(**{name: pair[0] for name, pair in change.items()})
        original = {name: value for name, value in original.items() if value is not None}
        corrected = {**original, **{name: pair[1] for name, pair in change.items()}}
        client.refuse("SCHEMA_FIELD_TYPE", "add_record", {**arguments, "item": original})
        refused = _row(vault)
        assert "word_count" in json.loads(refused["refused_arguments"])
        before = refused["arguments"]
        replies.append(client.land("add_record", {**arguments, "item": corrected}))
        manifest = structured_collections.load_manifest(vault, collection)
        (saved,) = record_formats.load_adapter(vault, manifest).read().records
        assert saved.values == corrected
        carried = original["word_count"].isalpha()
    else:
        injected = ()
        if kind == "entity":
            command = _command("connect_memory")
            _send(command, vault, _person("River Pilot", slug="river-pilot"))
            (target,) = vault.glob("Knowledge Base/Entities/**/river-pilot.md")
            link = target.relative_to(vault).with_suffix("").as_posix()
            sent = _person("Harbour Guide", slug="harbour-guide", connections=[f"[[{link}]]"])
        elif kind == "note":
            command = _command("remember")
            sent = {"title": "Tool racks", "content": "# Tool racks\n\n## Observations\n\n- [fact] The rack is oak.\n",
                    "project": "orchard", "projects": ["harbor"], "relation_disposition": "reviewed-none",
                    "relation_review_reason": "It stands alone."}
        elif kind == "recap":
            from evermatter.schema import load_source_schema

            command = _command("episode_memory")
            injected = (load_source_schema(vault),)
            sent = {"action": "record", "subject": "Tool Racks", "summary": "Workshop storage.",
                    "said": ["The racks are oak."]}
        else:
            name, sent = SAVES["observation"]
            command = _command(name)
            if kind == "unchanged":
                added = _send(command, vault, sent)
                sent = {**sent, "operation": "update", "unit": added["unit_id"]}
        if kind == "unchanged":
            # The leaf checks for a no-op before it asks for the writer lease. Seed the prior refusal
            # at the custody boundary, then send the unchanged edit through the real command.
            with request_scope(local_owner_principal(surface="mcp")):
                capture = kept.capture(vault, command, sent)
            assert capture is not None
            kept.keep(vault, capture.attempted({"code": "MUTATION_BUSY", "message": "The writer was busy."}))
            ref = write_intake.ref_for(_row(vault)["id"])
        else:
            with _Hold(holder, vault), pytest.raises(OpError) as refused:
                _send(command, vault, sent, injected=injected)
            ref = refused.value.kept["ref"]
        before = _row(vault)["arguments"]

        def lost(*args, **kwargs):
            command.leaf(*args, **kwargs)
            raise RuntimeError("The reply was lost after commit.")

        if route == "queued":
            request.getfixturevalue("drainer")
            monkeypatch.setenv("EVERMATTER_BUSY_INTAKE", "1")
            with _Hold(holder, vault):
                reply = _send(command, vault, sent)
            receipt = reply["queued_write"]["ref"]
            state = write_intake.FAILED if kind == "entity" else write_intake.APPLIED
            settled = _wait_for_state(vault, receipt, state)
            if kind == "entity":
                assert settled["arguments"]["connections"] == sent["connections"]
            else:
                replies.append(_send(command, vault, sent))
        elif route.startswith("lost-"):
            with pytest.raises(OpError) as error:
                _send(replace(command, leaf=lost), vault, sent)
            assert error.value.details["committed"] is True
            if route == "lost-sweep":
                write_intake_sweep.sweep(vault, writer)
            elif route == "lost-redeem":
                try:
                    replies.append(_redeem(vault, ref))
                except OpError as blocked:
                    assert blocked.code == "KEPT_SAVE_NEEDS_OWNER"
            else:
                try:
                    replies.append(_send(command, vault, sent))
                except OpError as blocked:
                    assert blocked.details["committed"] is True
                # The second send wrote nothing and its reply is lost too, so the sweep settles the row.
                write_intake_sweep.sweep(vault, writer)
        elif route == "redeem-loses-reply":
            _lose_the_next_reply(monkeypatch)
            try:
                replies.append(_redeem(vault, ref))
            except OpError as error:
                assert error.details["committed"] is True
        elif route == "redeem":
            replies.append(_redeem(vault, ref, change))
        else:
            replies.append(_send(command, vault, {**sent, **change}, injected=injected))

        if kind == "entity":
            (saved,) = vault.glob("Knowledge Base/Entities/**/harbour-guide*.md")
            words = saved.read_text(encoding="utf-8")
            assert sent["name"] in words
            assert sent["summary"] in words
            carried = all(connection in words for connection in sent["connections"])
        elif kind == "note":
            words = (vault / replies[-1]["path"]).read_text(encoding="utf-8")
            assert "harbor" in words and "ignored" in " ".join(replies[-1]["warnings"])
            carried = "orchard" in words
        elif kind == "recap":
            assert replies[-1]["source"]["title"] == change["subject"]
            carried = replies[-1]["source"]["title"] == sent["subject"]
        else:
            words = (vault / PAGE).read_text(encoding="utf-8")
            expected = change.get("content", LINE)
            assert words.count(expected) == 1
            if kind == "unchanged":
                assert replies[-1]["input_already_present"] is True
                assert replies[-1]["mutated"] is False
            carried = "2020-01-31" not in words

    row = _row(vault)
    closed = row["state"] == write_intake.APPLIED or row["superseded_at"] is not None
    assert not closed or carried, (row["state"], replies)
    assert closed is closes
    if not closed:
        assert row["arguments"] == before


@pytest.mark.parametrize(("route", "command", "sent", "answer"), [
    ("queue", "connect_memory", _person("Harbour Guide", connections=["[[River Pilot]]"]),
     {"relations_left_out": [{"target": "[[River Pilot]]", "title": "River Pilot"}]}),
    ("dead-claim", "connect_memory", _person("Harbour Guide", connections=["[[River Pilot]]"]), None),
    ("queue", "record_memory", {"action": "append", "collection": "Stock", "effective_at": "2025-03-02"},
     {"input_omitted": ["effective_at"]}),
    ("queue", "replace_memory", {"old_path": "Workshop", "project": "orchard", "projects": ["harbor"]},
     {"input_omitted": ["project"]}),
], ids=["queue-entity", "dead-claim-entity", "queue-record-date", "queue-note-replacement"])
def test_an_attempt_ending_with_incomplete_input_keeps_its_arguments(tmp_path, monkeypatch, route, command, sent, answer):
    recorded = []
    if route == "queue":
        claim = write_intake._Claim("test", command, sent, {}, None, 1, 0, None, None)
        monkeypatch.setattr(write_intake, "_replay",
                            lambda *args, **kwargs: (write_intake.APPLIED, {"committed": True, **answer}))
        monkeypatch.setattr(write_intake, "_finish_applied", lambda *args: recorded.append(None))
        monkeypatch.setattr(write_intake, "_prune_applied", lambda *args: None)
        monkeypatch.setattr(write_intake, "_finish_failed",
                            lambda root, row, *args, **kwargs: recorded.append(row.arguments))
        write_intake._apply_in_context(tmp_path, claim)
    else:
        from types import SimpleNamespace

        capture = kept.Capture(command, sent, "leaf", None, {}, None, "", "Harbour Guide", "test")
        monkeypatch.setattr(kept, "keep", lambda root, attempt: (
            recorded.append(attempt.arguments if attempt.keeps_input else None) or SimpleNamespace(intake_id="test")))
        assert write_intake_sweep._keep_claim(tmp_path, "key", capture.encode(), True, within_window=lambda: True)
    assert recorded == [sent]


def test_a_recap_subject_is_compared_as_authored():
    from evermatter import commands, write_intake_carried

    original = {"action": "record", "subject": "Tool Racks", "summary": "Workshop storage."}
    custody = commands.save_custody(_command("episode_memory"), original)
    assert not write_intake_carried.carries(custody, {**original, "subject": "Tool racks"}, original)


def test_a_satisfied_observation_reply_confirms_the_input_is_present():
    from evermatter.observe_memory import _nothing_changed_reply

    answer = _nothing_changed_reply({"mutated": False}, links=0, kept=False)
    assert answer.get("input_already_present") is True


@pytest.mark.parametrize("again", [True, False], ids=["sent-again", "redeemed"])
def test_a_save_that_lands_without_one_of_its_relations_keeps_its_input(vault: Path, managers, again: bool) -> None:
    """Defect: a new page was saved without a plain link to another person, its reply said so, and the kept row of the
    same call lost the only copy of that link."""
    writer, holder = managers
    connect = _command("connect_memory")
    _send(connect, vault, _person("Ben Quay", slug="ben-quay"))
    (ben,) = vault.glob("Knowledge Base/Entities/**/ben-quay.md")
    sent = _person("Cy Dock", slug="cy-dock", connections=[f"[[{ben.relative_to(vault).with_suffix('').as_posix()}]]"])
    with _Hold(holder, vault), pytest.raises(OpError) as refused:
        _send(connect, vault, sent)
    ref, before = refused.value.kept["ref"], _row(vault)["arguments"]
    assert "ben-quay" in before

    if again:
        _send(connect, vault, sent)
        (saved,) = vault.glob("Knowledge Base/Entities/**/cy-dock*.md")
        assert "ben-quay" not in saved.read_text(encoding="utf-8")
    else:
        reply = _redeem(vault, ref)
        assert reply["redeemed"]["state"] == write_intake.FAILED, reply
        error = write_intake.read(vault, ref)["queued_write"]["error"]
        assert (error["code"], error["committed"]) == ("SAVE_INCOMPLETE", True), error
        assert "Ben Quay" in error["message"], error
    assert write_intake_sweep.sweep(vault, writer) == 0

    row = _row(vault)
    assert (row["state"], row["superseded_at"]) == (kept.KEPT if again else write_intake.FAILED, None)
    assert row["arguments"] == before
    if again:
        with pytest.raises(OpError) as stays:
            _redeem(vault, ref)
        assert stays.value.code == "KEPT_SAVE_NEEDS_OWNER"
    assert len(list(vault.glob("Knowledge Base/Entities/**/cy-dock*.md"))) == 1


@pytest.mark.parametrize("then", ["sweep", "redeem"])
def test_a_landing_whose_reply_was_lost_closes_its_kept_row(vault: Path, managers, then: str) -> None:
    """Defect: the claim of a save that committed and lost its reply counted as no landing, so the row stayed open
    and a redeem wrote the save a second time."""
    writer, holder = managers
    ref = _refused(vault, holder)

    def lose_the_reply(save: Callable[[], Any]) -> None:
        save()
        raise RuntimeError("the reply was lost after the commit")

    with pytest.raises(OpError) as lost:
        _resend_as(vault, lose_the_reply)
    assert (lost.value.details["committed"], _row(vault)["state"]) == (True, kept.KEPT)

    if then == "sweep":
        assert write_intake_sweep.sweep(vault, writer) == 1
    else:
        assert _redeem(vault, ref)["outcome"] == "already_applied"

    assert (_row(vault)["state"], _row(vault)["arguments"]) == (write_intake.APPLIED, None)
    assert _times_written(vault) == 1


def test_a_redeem_while_the_resend_still_runs_writes_nothing(vault: Path, managers) -> None:
    """Defect: the redeem waited for the running resend and then wrote the save a second time."""
    writer, holder = managers
    ref = _refused(vault, holder)
    writer._mutation_timeout_seconds = 20.0  # noqa: SLF001 - an ordinary wait for the vault
    inside, go = threading.Event(), threading.Event()

    def wait_first(save: Callable[[], Any]) -> Any:
        inside.set()
        assert go.wait(30)
        return save()

    resend = threading.Thread(target=_resend_as, args=(vault, wait_first))
    resend.start()
    try:
        assert inside.wait(30)
        threading.Timer(1.5, go.set).start()  # a redeem that waits for the vault ends too
        with pytest.raises(OpError) as refused:
            _redeem(vault, ref)
    finally:
        go.set()
        resend.join(60)

    assert (refused.value.code, refused.value.details["status"]) == ("MUTATION_BUSY", "retryable")
    assert _redeem(vault, ref)["outcome"] == "already_applied"
    assert _times_written(vault) == 1


@pytest.mark.parametrize("save", SAVES)
def test_a_resend_that_lands_while_its_redeem_starts_is_not_written_again(
    vault: Path, managers, monkeypatch, save: str,
) -> None:
    """The redeem and the same call sent again have one claim, so the redeem answers with the save that the call made."""
    _writer, holder = managers
    ref = _refused(vault, holder, save)
    command, sent = SAVES[save]
    merged = write_intake_redeem._merged_call  # noqa: SLF001

    def overtaken(*arguments, **options):
        found = merged(*arguments, **options)
        _send(_command(command), vault, sent)
        return found

    monkeypatch.setattr(write_intake_redeem, "_merged_call", overtaken)
    if save == "edit":
        # The page holds the edit of the other call by now, so this redeem has nothing to compare and gives the row back.
        with pytest.raises(OpError) as refused:
            _redeem(vault, ref)
        assert (refused.value.code, refused.value.details["committed"]) == ("MUTATION_BUSY", False)

    assert _redeem(vault, ref)["redeemed"] == {"ref": ref, "state": "applied"}

    assert _times_written(vault) == 1
    assert _row(vault)["state"] == write_intake.APPLIED


@pytest.mark.parametrize("save", SAVES)
def test_the_same_call_after_its_redeem_reads_that_save(vault: Path, managers, save: str) -> None:
    """The redeem ends the claim of the call that was kept, so that call reads the redeem's save."""
    _writer, holder = managers
    ref = _refused(vault, holder, save)
    command, sent = SAVES[save]
    first = _redeem(vault, ref)

    reply = _send(_command(command), vault, sent)

    assert reply["replayed"] is True, reply
    assert _redeem(vault, ref) == first, "the redeem sent twice has one outcome"
    assert _times_written(vault) == 1


def test_a_redeem_beside_a_running_resend_gives_the_save_back_to_it(vault: Path, managers, monkeypatch) -> None:
    """The resend takes the claim after the redeem has read it as free: the redeem runs nothing, its row stays kept until
    the resend lands, and never reads as a save whose outcome nobody knows."""
    writer, holder = managers
    ref = _refused(vault, holder)
    refused_at = _row(vault)["updated_at"]
    writer._mutation_timeout_seconds = 20.0  # noqa: SLF001 - an ordinary wait for the vault
    writer.idempotency.wait_seconds = 0.5
    inside, go = threading.Event(), threading.Event()

    def wait_first(save: Callable[[], Any]) -> Any:
        inside.set()
        assert go.wait(30)
        return save()

    resend = threading.Thread(target=_resend_as, args=(vault, wait_first))
    move = write_intake_redeem._move_claim  # noqa: SLF001

    def overtaken(*arguments, **options):
        move(*arguments, **options)
        resend.start()
        assert inside.wait(30)

    monkeypatch.setattr(write_intake_redeem, "_move_claim", overtaken)
    try:
        with pytest.raises(OpError) as refused:
            _redeem(vault, ref)
        assert (_row(vault)["state"], _row(vault)["updated_at"]) == (kept.KEPT, refused_at)
    finally:
        go.set()
        resend.join(60)

    assert (refused.value.code, refused.value.details["status"]) == ("MUTATION_BUSY", "retryable")
    assert _redeem(vault, ref)["outcome"] == "already_applied"
    assert _times_written(vault) == 1


@pytest.mark.parametrize("save", SAVES)
@pytest.mark.parametrize("lands", ["before-the-redeem-runs", "after-it"])
def test_a_redeem_and_the_queue_make_the_same_save_once(
    vault: Path, managers, drainer, monkeypatch, save: str, lands: str,
) -> None:
    """The queue may take the same call at any moment of the redeem. The later of the two finds the earlier one."""
    _writer, holder = managers
    ref = _refused(vault, holder, save)
    monkeypatch.setenv("EVERMATTER_BUSY_INTAKE", "1")
    command, sent = SAVES[save]
    queued: list[str] = []

    def resend() -> None:
        with _Hold(holder, vault):
            queued.append(_send(_command(command), vault, sent)["queued_write"]["ref"])
            if lands == "after-it":
                write_intake.stop(vault)
        if lands != "after-it":
            _wait_for_state(vault, queued[0], write_intake.APPLIED)

    if lands == "after-it":
        # The queue took the call before the redeem had its claim, and the redeem read the queue too early to see it.
        monkeypatch.setattr(kept, "queued_since", lambda *_row: False)
    move = write_intake_redeem._move_claim  # noqa: SLF001

    def overtaken(*arguments, **options):
        move(*arguments, **options)
        if not queued:
            resend()

    monkeypatch.setattr(write_intake_redeem, "_move_claim", overtaken)
    if lands == "after-it":
        assert _redeem(vault, ref)["redeemed"] == {"ref": ref, "state": "applied"}
        write_intake.start(vault)
        _wait_for_state(vault, queued[0], write_intake.APPLIED)
    else:
        with pytest.raises(OpError) as refused:
            _redeem(vault, ref)
        assert (refused.value.code, refused.value.details["status"]) == ("MUTATION_BUSY", "retryable")
        assert _row(vault)["state"] == kept.KEPT
        assert _redeem(vault, ref)["outcome"] == "already_applied"

    assert _times_written(vault) == 1
    assert _row(vault)["state"] == write_intake.APPLIED


@pytest.mark.parametrize("change", ["overrides", "a-claim-that-keeps-a-refusal"])
def test_a_redeem_that_cannot_use_the_first_claim_has_one_of_its_own(vault: Path, managers, monkeypatch, change) -> None:
    _writer, holder = managers
    ref = _refused(vault, holder)
    first = _row(vault)["resend_claim"].partition(":")[2]
    if change != "overrides":
        monkeypatch.setattr(writer_lease.IdempotencyStore, "standings",
                            lambda _store, claims: {claim: ("uncommitted", 0.0, None) for claim in claims})

    saved = _redeem(vault, ref, {"context": "Counted at noon."} if change == "overrides" else None)

    assert saved["redeemed"] == {"ref": ref, "state": "applied"}
    assert _row(vault)["redeem_key"] not in (None, first)
    assert _times_written(vault) == 1


@pytest.mark.parametrize(("save", "again"), [
    ("observation", {}), ("edit", {}), ("observation", {"idempotency_key": "sent-again-under-its-own-key"}),
], ids=["observation", "edit", "observation-under-its-own-key"])
def test_a_redeem_while_the_same_save_waits_in_the_queue_writes_nothing(
    vault: Path, managers, drainer, monkeypatch, save: str, again: dict,
) -> None:
    """A queued save takes its claim only when it runs, so the redeem saw no resend and both were written."""
    _writer, holder = managers
    ref = _refused(vault, holder, save)
    monkeypatch.setenv("EVERMATTER_BUSY_INTAKE", "1")
    command, sent = SAVES[save]
    with _Hold(holder, vault):
        queued = _send(_command(command), vault, {**sent, **again})["queued_write"]
        assert queued["status"] == "accepted"
        write_intake.stop(vault)  # the vault is free before the queue gets to this save
    with sqlite3.connect(write_intake.store_path(vault)) as conn:  # a damaged row in front of it
        conn.execute("INSERT INTO intake (seq, id, command, arguments, principal, state, accepted_at, updated_at, "
                     "next_attempt_at) VALUES (0, 'damaged', ?, '{', '{', 'queued', 0, 0, 0)", (command,))
    try:
        with pytest.raises(OpError) as refused:
            _redeem(vault, ref)
    finally:
        with sqlite3.connect(write_intake.store_path(vault)) as conn:
            conn.execute("DELETE FROM intake WHERE id = 'damaged'")
        write_intake.start(vault)

    assert (refused.value.code, refused.value.details["status"]) == ("MUTATION_BUSY", "retryable")
    _wait_for_state(vault, queued["ref"], write_intake.APPLIED)
    assert _redeem(vault, ref)["outcome"] == "already_applied"
    assert _times_written(vault) == 1


@pytest.mark.parametrize("stands", ["unknown", "partial"])
def test_a_redeem_after_a_resend_that_may_have_landed_writes_nothing(
    vault: Path, managers, monkeypatch: pytest.MonkeyPatch, stands: str,
) -> None:
    """A claim that proves neither a whole landing nor none closes nothing and lets no redeem write.

    Defect: the reply said "may have landed" and then "Nothing was saved.", and advised a dismissal, which not every
    memory takes, where the same call sent again closes the row."""
    writer, holder = managers
    ref = _refused(vault, holder)
    _landed_without_settling(vault, monkeypatch)
    with sqlite3.connect(writer.idempotency.path) as conn:
        ((key, stored),) = conn.execute("SELECT key, result FROM mutations WHERE state = 'completed'").fetchall()
        terminal = pickle.loads(stored)  # noqa: S301 - this test's own claim
        terminal["leaf_result"]["unapplied"] = {"count": 1, "positions": [0]}
        result = writer_lease._OUTCOME_UNKNOWN_PAYLOAD if stands == "unknown" else pickle.dumps(terminal)  # noqa: SLF001
        conn.execute("UPDATE mutations SET result = ? WHERE key = ?", (result, key))
    assert writer.idempotency.dead_redeem_claim(key, None)[0] == stands

    assert write_intake_sweep.sweep(vault, writer) == 0
    with pytest.raises(OpError) as refused:
        _redeem(vault, ref)

    assert (refused.value.code, refused.value.details["committed"]) == ("KEPT_SAVE_NEEDS_OWNER", False)
    assert (_row(vault)["state"], _row(vault)["arguments"] is not None) == (kept.KEPT, True)
    assert _times_written(vault) == 1
    said = agent_refusal.reply(
        cli_ops.public_refusal(refused.value), refused.value, command="triage_memory", called={"ref": ref},
        parameters=(), write=True, full=False, envelope={})["error"]["message"]
    assert "This redeem wrote nothing." in said and "Nothing was saved" not in said, said
    # The rest of a save that landed in part is another call.
    assert ("send the same call again, unchanged" in said) == (stands == "unknown"), said
    assert ("send only what is missing" in said) == (stands == "partial"), said


def test_a_redeem_of_a_replaced_save_whose_own_call_landed_since_writes_nothing(vault: Path, managers) -> None:
    """Defect: a later save had replaced the row, so its own call's landing did not close it and the redeem of the
    old reference wrote the observation once more."""
    _writer, holder = managers
    ref = _refused(vault, holder)
    command, sent = SAVES["observation"]
    _send(_command(command), vault, {**sent, "context": "Counted at noon."})
    assert _row(vault)["superseded_at"] is None
    # An earlier release counted the fact with more beside it as the same save, and its rows stand.
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        conn.execute("UPDATE intake SET superseded_at = updated_at + 1 WHERE kept_custody = 1")
    _send(_command(command), vault, sent)
    assert (_row(vault)["state"], _times_written(vault)) == (kept.KEPT, 2)

    reply = _redeem(vault, ref)

    assert (reply["outcome"], reply["mutated"], _times_written(vault)) == ("already_applied", False, 2)
    assert (_row(vault)["state"], _row(vault)["arguments"]) == (write_intake.APPLIED, None)


@pytest.mark.usefixtures("ready_intake")
@pytest.mark.parametrize("name", [{}, {"file_name": "card.png"}], ids=["its-name-is-free", "its-name-is-taken"])
def test_a_kept_file_stays_until_its_own_bytes_land(
    vault: Path, managers, monkeypatch: pytest.MonkeyPatch, name: dict[str, str],
) -> None:
    """Defect: the same link served other bytes to the resend. The claim names the link, not the bytes, so the sweep
    closed the row and removed the only copy of the first file."""
    writer, holder = managers
    monkeypatch.setenv("EVERMATTER_CAPTURE_WAIT_SECONDS", "0.3")
    first, second = (b"\x89PNG\r\n\x1a\n" + page * 64 for page in (b"first page ", b"another page "))
    served = [first]

    def fetch(file: Mapping[str, Any], budget: Any, **_options: Any) -> client_artifacts.StagedArtifact:
        handle, staged_as = tempfile.mkstemp(suffix=".png")
        with os.fdopen(handle, "wb") as staged:
            staged.write(served[0])
        budget.consume(len(served[0]))
        sha256 = hashlib.sha256(served[0]).hexdigest()
        return client_artifacts.StagedArtifact(str(file["file_id"]), Path(staged_as), len(served[0]), sha256, "image/png",
                                               name.get("file_name") or f"{sha256[:12]}.png")

    def stored(data: bytes) -> bool:
        return any(path.read_bytes() == data for path in vault.rglob("*.png"))

    monkeypatch.setattr(client_artifacts, "stage_direct_artifact", fetch)
    owner = local_owner_principal(surface="mcp")
    sent = {"scope": "Clinic", "category": "Appointments", "files": [
        {"file_id": "att-1", "download_url": "https://files.example/latest/card.png", **name}]}
    with _Hold(holder, vault), pytest.raises(OpError) as busy:
        _send(_command("preserve_artifacts"), vault, sent, principal=owner)
    ref = busy.value.kept["ref"]
    served[0] = second
    with _settles_too_slowly(monkeypatch):
        _send(_command("preserve_artifacts"), vault, sent, principal=owner)
    assert (stored(first), stored(second)) == (False, True)

    write_intake_sweep.sweep(vault, writer)

    assert (_kept_row(vault, ref)["state"], len(_pinned_files(vault))) == (kept.KEPT, 1)
    if name:  # the other bytes hold the name, so the redeem stores nothing
        with pytest.raises(OpError):
            _redeem(vault, ref)
        # The row waits for the owner's settlement with its file.
        assert (stored(first), len(_pinned_files(vault))) == (False, 1)
        assert _kept_row(vault, ref)["state"] == write_intake.FAILED
    else:
        assert _redeem(vault, ref)["redeemed"]["state"] == write_intake.APPLIED
        assert (stored(first), _pinned_files(vault)) == (True, [])


def test_a_claim_read_past_its_bound_does_not_stop_the_other_sweep_steps(
    vault: Path, managers, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Defect: one slow read of the claims ended the pass, so every later step waited while the row was open."""
    writer, holder = managers
    _refused(vault, holder)
    ran: list[str] = []
    for step in ("sweep_claims", "sweep_unclassified"):
        monkeypatch.setattr(write_intake_unknown, step, lambda *_args, _step=step: ran.append(_step) or 0)

    def unreadable(*_args, **_kwargs):
        raise TimeoutError("the landed saves could not be checked in time")

    monkeypatch.setattr(writer_lease.IdempotencyStore, "landed", unreadable)

    write_intake_sweep.sweep(vault, writer)

    assert ran == ["sweep_claims", "sweep_unclassified"]


@pytest.mark.parametrize("closed", ["by-the-redeem", "by-the-landing"])
def test_a_correction_of_a_save_that_landed_says_that_it_was_not_saved(
    vault: Path, managers, monkeypatch: pytest.MonkeyPatch, closed: str,
) -> None:
    """Defect: the reply said "Already saved" and dropped the correction."""
    _writer, holder = managers
    ref = _refused(vault, holder)
    if closed == "by-the-redeem":
        _landed_without_settling(vault, monkeypatch)
    else:
        _send(_command("observe_memory"), vault, SAVES["observation"][1])
    assert _row(vault)["state"] == (kept.KEPT if closed == "by-the-redeem" else write_intake.APPLIED)

    reply = _redeem(vault, ref, {"content": "A second check of the cohort runs at one."})

    assert (reply["outcome"], reply["mutated"]) == ("already_applied", False)
    assert reply["user_summary"].startswith("This correction was not saved")
    assert "new save" in reply["next_step"]
    assert "correction" not in str(_redeem(vault, ref))
    assert "runs at one." not in (vault / PAGE).read_text(encoding="utf-8")

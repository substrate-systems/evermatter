"""A queued save whose name moved to another page is refused, and never written to that page."""

import json
import logging
import sqlite3
import threading
import time
from concurrent.futures import wait
from contextlib import closing, contextmanager
from dataclasses import replace
from types import SimpleNamespace

import pytest
import test_write_intake as intake_tests
from test_derived_identifier_egress import NOTES, WITHHELD_DIR, _materialize, _page, _principal
from test_write_intake import (
    _command,
    _failed_and_drained,
    _Hold,
    _read_past_busy,
    _send,
    _send_after_deadline,
    _warm_the_corpus,
)

from evermatter import (
    commands,
    find,
    freshness,
    memory_refs,
    operation_entries,
    reserved_paths,
    save_answer,
    write_intake,
    write_intake_bound_target,
)
from evermatter.cli_ops import OpError
from evermatter.governance.principal import local_owner_principal, request_scope

_short_intake_wait = intake_tests._short_intake_wait
drainer = intake_tests.drainer
managers = intake_tests.managers

_PAGE = "Knowledge Base/Notes/Insights/fern-care.md"
_MOVED = "Knowledge Base/Notes/Insights/fern-watering.md"
_FIRST_ID = "9f7d8f6c-08a4-4d24-94ef-734902993b5e"
_SECOND_ID = "15c94f10-eb7c-4faa-980d-fb9695af2763"
_TITLE = "Fern care"
_TAG = "queued-fern-edit"
_EDIT = {"path": _TITLE, "why": "Mark the rule", "operation": {
    "kind": "patch_frontmatter", "field": "tags", "value": [_TAG],
}}


def _note(title, identity):
    identity_line = f"exomem_id: {identity}\n" if identity else ""
    return f"---\ntitle: {title}\ntype: insight\n{identity_line}---\n\n# {title}\n\nKeep ferns moist.\n"


def _terminal(vault, ref):
    until = time.monotonic() + 40
    while time.monotonic() < until:
        row = _read_past_busy(vault, ref)["queued_write"]
        if row["state"] in {"applied", "failed"}:
            return row
        time.sleep(0.05)
    pytest.fail(f"The queued save did not settle: {row}")


def _initial_page(vault, *, identity=_FIRST_ID):
    (vault / _PAGE).write_text(_note(_TITLE, identity), encoding="utf-8")
    freshness.rebaseline(vault)
    _warm_the_corpus(vault)
    reserved_paths._baseline_identity_catalogue(vault)  # as a start does


def _publish_file_changes(vault):
    freshness.rebaseline(vault)
    find.evict_resolver_caches(vault)


@pytest.fixture
def paused_replay(drainer, monkeypatch):
    claim = write_intake._claim_head
    resume = threading.Event()
    monkeypatch.setattr(write_intake, "_claim_head", lambda root: claim(root) if resume.is_set() else 0.05)
    yield resume
    resume.set()


def _swap(vault):
    """Rename the page, and give its old name and title to another page."""
    (vault / _MOVED).write_text(_note("Fern watering", _FIRST_ID), encoding="utf-8")
    (vault / _PAGE).write_text(_note(_TITLE, _SECOND_ID), encoding="utf-8")
    _publish_file_changes(vault)


def _refused_and_nothing_written(vault, row):
    assert (row["state"], row["error"]["code"]) == ("failed", write_intake_bound_target.MOVED_CODE), row
    assert row["error"]["committed"] is False
    assert (vault / _PAGE).read_text(encoding="utf-8") == _note(_TITLE, _SECOND_ID)
    assert (vault / _MOVED).read_text(encoding="utf-8") == _note("Fern watering", _FIRST_ID)


@pytest.mark.parametrize("name", [_TITLE, _PAGE], ids=["title", "path"])
@pytest.mark.parametrize("field", ["path", "old_path"])
def test_a_queued_save_is_refused_after_another_page_takes_the_name(
    vault, corpus_cache_on, managers, paused_replay, field, name,
):
    command, call = (
        ("edit_memory", dict(_EDIT)) if field == "path" else
        ("replace_memory", {
            "content": "# Fern guide\n\n## Observations\n\n- [operating constraint] Keep the soil moist.\n",
            "title": "Fern guide",
        })
    )
    call[field] = name
    _initial_page(vault)
    with _Hold(managers[1], vault):
        queued = _send(_command(command), vault, call)["queued_write"]
        _swap(vault)
        assert _send(_command(command), vault, call)["queued_write"]["ref"] == queued["ref"]

    paused_replay.set()
    row = _terminal(vault, queued["ref"])
    _refused_and_nothing_written(vault, row)
    assert row["arguments"][field] == name and name in row["error"]["message"]
    meant = memory_refs.memory_ref(_FIRST_ID)
    assert meant in row["error"]["remediation"]
    again = _send(_command(command), vault, {**call, field: meant})  # What the refusal says to do.
    if "queued_write" in again:
        assert _terminal(vault, again["queued_write"]["ref"])["state"] == "applied"
    assert (vault / _PAGE).read_text(encoding="utf-8") == _note(_TITLE, _SECOND_ID)
    assert (_TAG if field == "path" else "status: superseded") in (vault / _MOVED).read_text(encoding="utf-8")


_SUPERSEDE = {  # What `supersede_note` sends for `note`, `title` and `content`.
    "old_path": _TITLE, "title": "Fern guide",
    "content": "# Fern guide\n\n## Observations\n\n- [operating constraint] Keep the soil moist.\n",
}


def test_a_queued_supersede_by_a_title_that_two_pages_hold_by_then_is_ambiguous(
    vault, corpus_cache_on, managers, paused_replay,
):
    _initial_page(vault)
    with _Hold(managers[1], vault):
        queued = _send(_command("replace_memory"), vault, _SUPERSEDE)["queued_write"]
    second = vault / "Knowledge Base/Notes/Insights/fern-care-indoors.md"
    second.write_text(_note(_TITLE, _SECOND_ID), encoding="utf-8")  # The first page keeps the title too.
    _publish_file_changes(vault)
    paused_replay.set()
    row = _terminal(vault, queued["ref"])
    assert (row["state"], row["error"]["code"]) == ("failed", "AMBIGUOUS_REFERENCE"), row
    assert (vault / _PAGE).read_text(encoding="utf-8") == _note(_TITLE, _FIRST_ID)
    assert second.read_text(encoding="utf-8") == _note(_TITLE, _SECOND_ID)


def test_a_save_that_spent_its_call_time_is_still_bound_to_its_page(vault, corpus_cache_on, managers, paused_replay):
    _initial_page(vault)
    queued = _send_after_deadline(_command("edit_memory"), vault, _EDIT)["queued_write"]
    _swap(vault)
    paused_replay.set()
    _refused_and_nothing_written(vault, _terminal(vault, queued["ref"]))


@pytest.fixture
def held_lookup(monkeypatch):
    """Each lookup stops before it reads a page until `release` is set. `started` lists the lookups."""
    held = SimpleNamespace(release=threading.Event(), started=[])
    page_key, start = write_intake_bound_target.page_key, write_intake_bound_target.PageLookup.__init__

    def held_page_key(*args, **kwargs):
        if kwargs.get("resident_only"):  # The replay reads its page without this limit.
            assert held.release.wait(60)
        return page_key(*args, **kwargs)

    def recorded(self, *args):
        held.started.append(self)
        start(self, *args)

    monkeypatch.setattr(write_intake_bound_target, "page_key", held_page_key)
    monkeypatch.setattr(write_intake_bound_target.PageLookup, "__init__", recorded)
    yield held
    held.release.set()


def test_an_ordinary_save_does_not_wait_for_the_lookup_of_its_page(
    vault, corpus_cache_on, managers, drainer, monkeypatch, held_lookup, caplog,
):
    _initial_page(vault)
    monkeypatch.setattr(write_intake_bound_target.PageLookup, "keys", lambda _self: pytest.fail("the save waited"))
    reply = _send(_command("edit_memory"), vault, _EDIT)
    assert "queued_write" not in reply
    assert _TAG in (vault / _PAGE).read_text(encoding="utf-8")
    lookup, = held_lookup.started
    assert not lookup._reading.done()

    caplog.clear()
    held_lookup.release.set()
    wait((lookup._reading,), timeout=30)
    assert lookup._reading.done()
    assert lookup._keys == {"path": None}  # The save had ended, so its lookup stopped without a reading.
    assert not [record for record in caplog.records
                if record.threadName.startswith("evermatter-intake-page-binding") and record.levelno >= logging.WARNING]


def test_a_lookup_that_never_ends_holds_up_no_acceptance(
    vault, corpus_cache_on, managers, paused_replay, monkeypatch, held_lookup,
):
    _initial_page(vault)
    monkeypatch.setattr(write_intake_bound_target, "_BIND_SECONDS", 0.01)
    monkeypatch.setattr(write_intake_bound_target, "_READ_SECONDS", 60.0)
    with _Hold(managers[1], vault):
        queued = _send(_command("edit_memory"), vault, _EDIT)["queued_write"]
        lookup, = held_lookup.started
        assert not lookup._reading.done()
    assert bound_pages(vault) == [{"path": None}]
    paused_replay.set()
    assert _terminal(vault, queued["ref"])["state"] == "applied"
    assert _TAG in (vault / _PAGE).read_text(encoding="utf-8")  # The save ran by the name of its page.


def test_a_slow_lookup_that_ends_before_the_acceptance_binds_the_save(
    vault, corpus_cache_on, managers, paused_replay, monkeypatch, held_lookup,
):
    _initial_page(vault)
    monkeypatch.setattr(write_intake_bound_target, "_BIND_SECONDS", 0.0)
    monkeypatch.setattr(write_intake_bound_target, "_READ_SECONDS", 60.0)
    accept = write_intake.Admission._accept

    def end_the_lookup_first(self, **kwargs):
        assert not self.page_lookup._reading.done()
        held_lookup.release.set()
        wait((self.page_lookup._reading,), timeout=30)
        return accept(self, **kwargs)

    monkeypatch.setattr(write_intake.Admission, "_accept", end_the_lookup_first)
    with _Hold(managers[1], vault):
        queued = _send(_command("edit_memory"), vault, _EDIT)["queued_write"]
    _swap(vault)
    paused_replay.set()
    _refused_and_nothing_written(vault, _terminal(vault, queued["ref"]))


def send_together(count, send):
    """Send `count` saves from as many threads at one moment."""
    gate, replies = threading.Barrier(count), []

    def one(number):
        gate.wait()
        replies.append(send(number))

    threads = [threading.Thread(target=one, args=(number,)) for number in range(count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(90)
    assert len(replies) == count
    return replies


def bound_pages(root):
    with closing(sqlite3.connect(write_intake.store_path(root))) as conn:
        return [json.loads(keys)["keys"] for keys, in conn.execute("SELECT page_keys FROM intake")]


def test_saves_that_queue_together_are_all_bound(vault, corpus_cache_on, managers, paused_replay, monkeypatch):
    """The allowance is long, so only a lookup that gives up beside another one leaves its save without a page."""
    _initial_page(vault)
    monkeypatch.setattr(write_intake_bound_target, "_BIND_SECONDS", 30.0)
    monkeypatch.setattr(write_intake_bound_target, "_READ_SECONDS", 30.0)
    with _Hold(managers[1], vault):
        send_together(12, lambda number: _send(_command("edit_memory"), vault, {**_EDIT, "why": f"Mark rule {number}"}))
    assert bound_pages(vault) == [{"path": memory_refs.memory_ref(_FIRST_ID)}] * 12


def test_a_save_beside_the_first_private_path_check_is_still_bound_to_its_page(vault, corpus_cache_on, monkeypatch):
    """After a start, a lookup waits for the check that another call runs, within the lookup's own time."""
    _initial_page(vault)
    build, follow = reserved_paths._build_baseline_identity_catalogue, reserved_paths._await_baseline_flight
    started, resume, waits = threading.Event(), threading.Event(), []

    def held_build(*args, **kwargs):
        started.set()
        assert resume.wait(30)
        return build(*args, **kwargs)

    def followed(flight, timeout):
        waits.append(timeout)
        resume.set()
        return follow(flight, timeout)

    monkeypatch.setattr(reserved_paths, "_build_baseline_identity_catalogue", held_build)
    monkeypatch.setattr(reserved_paths, "_await_baseline_flight", followed)
    monkeypatch.setattr(write_intake_bound_target, "_BIND_SECONDS", 30.0)
    # An ordinary follower keeps more than this for the write after it, so it would not wait at all.
    monkeypatch.setattr(write_intake_bound_target, "_READ_SECONDS", 5.0)
    monkeypatch.setattr(reserved_paths, "_BASELINE_IDENTITY_CATALOGUES", {})
    leader = threading.Thread(target=reserved_paths._baseline_identity_catalogue, args=(vault,))
    leader.start()
    try:
        assert started.wait(30)
        with request_scope(local_owner_principal(surface="mcp")):
            keys = write_intake_bound_target.PageLookup(vault, _command("edit_memory"), _EDIT).keys()
    finally:
        resume.set()
        leader.join(30)
    assert waits and waits[0] > 0
    assert keys == {"path": memory_refs.memory_ref(_FIRST_ID)}


def test_a_save_beside_another_reader_of_the_titles_is_still_bound_to_its_page(vault, corpus_cache_on, monkeypatch):
    """Saves that start together read the titles at one moment, and none of them may lose its page for that."""
    _initial_page(vault)

    class Held:
        """A lock that another reader holds for a moment: only a caller that waits gets it."""

        def acquire(self, blocking=True, timeout=-1):
            return blocking and timeout != 0

        def release(self):
            pass

    monkeypatch.setattr(write_intake_bound_target, "_BIND_SECONDS", 5.0)
    monkeypatch.setattr(find, "_RESOLVER_LOCK", Held())
    with request_scope(local_owner_principal(surface="mcp")):
        keys = write_intake_bound_target.PageLookup(vault, _command("edit_memory"), _EDIT).keys()
    assert keys == {"path": f"evermatter://memory/{_FIRST_ID}"}


def test_a_page_renamed_while_its_save_waits_to_be_accepted_refuses_the_save(
    vault, corpus_cache_on, managers, paused_replay, monkeypatch,
):
    _initial_page(vault)
    accept = write_intake.Admission._accept

    def rename_before_acceptance(self, **kwargs):
        wait((self.page_lookup._reading,), timeout=30)
        _swap(vault)
        find.shared_resolver(vault)
        return accept(self, **kwargs)

    monkeypatch.setattr(write_intake.Admission, "_accept", rename_before_acceptance)
    with _Hold(managers[1], vault):
        queued = _send(_command("edit_memory"), vault, _EDIT)["queued_write"]
    paused_replay.set()
    _refused_and_nothing_written(vault, _terminal(vault, queued["ref"]))


def test_an_edit_queued_behind_a_replace_of_its_page_lands_on_the_successor(
    vault, corpus_cache_on, managers, paused_replay,
):
    _initial_page(vault)
    with _Hold(managers[1], vault):
        replaced = _send(_command("replace_memory"), vault, {
            "old_path": _TITLE, "title": _TITLE,
            "content": "# Fern care\n\n## Observations\n\n- [operating constraint] Keep the soil moist.\n",
        })["queued_write"]
        edited = _send(_command("edit_memory"), vault, _EDIT)["queued_write"]
    paused_replay.set()
    assert _terminal(vault, replaced["ref"])["state"] == "applied"
    row = _terminal(vault, edited["ref"])
    assert row["state"] == "applied", row
    tagged = [page for page in (vault / _PAGE).parent.glob("*.md") if _TAG in page.read_text(encoding="utf-8")]
    assert len(tagged) == 1 and tagged[0] != vault / _PAGE, tagged


@pytest.mark.parametrize("retitled", [None, "bound", "other"], ids=["new-page", "bound-page-renamed", "other-page-renamed"])
def test_an_edit_means_its_name_as_the_saves_ahead_of_it_leave_it(
    vault, corpus_cache_on, managers, paused_replay, retitled,
):
    other = (vault / _PAGE).with_name("moss-care.md")
    if retitled == "other":
        other.write_text(_note("Moss care", _SECOND_ID), encoding="utf-8")
    _initial_page(vault)
    new = {"title": _TITLE, "slug": "fern-care-new", "suggestions": False,
           "content": "# Fern care\n\n## Observations\n\n- [operating constraint] Repot ferns in spring.\n"}
    seen = commands.op_remember(vault, validate_only=True, **new)
    new |= {**{key: seen[key] for key in ("draft_id", "draft_hash", "draft_token")},
            "relation_disposition": "reviewed_none", "relation_review_hash": seen["draft_hash"],
            "relation_review_reason": "No honest relation exists in the isolated fixture."}
    sent = []
    with _Hold(managers[1], vault):
        if retitled is not None:
            page, title = (_PAGE, "Old fern notes") if retitled == "bound" else (other.relative_to(vault).as_posix(), _TITLE)
            sent.append(_send(_command("edit_memory"), vault, {"path": page, "why": "Rename", "operation": {
                "kind": "patch_frontmatter", "field": "title", "value": title}}))
        if retitled != "other":
            sent.append(_send(_command("remember"), vault, new))
        sent.append(_send(_command("edit_memory"), vault, _EDIT))
    paused_replay.set()
    *ahead, edit = [_terminal(vault, each["queued_write"]["ref"]) for each in sent]

    assert [row["state"] for row in ahead] == ["applied"] * len(ahead), ahead
    tagged = [page.name for page in (vault / _PAGE).parent.glob("*.md") if _TAG in page.read_text(encoding="utf-8")]
    if retitled == "bound":  # Only the new page holds the name by then.
        assert (edit["state"], tagged) == ("applied", ["fern-care-new.md"]), edit
    else:  # Two pages hold it, and the save says so.
        assert (edit["state"], edit["error"]["code"], tagged) == ("failed", "AMBIGUOUS_REFERENCE", []), edit


@pytest.mark.parametrize("identity", [_SECOND_ID, _FIRST_ID], ids=["own-id", "copy-of-a-live-page"])
def test_a_queued_edit_of_a_page_outside_the_reference_scan_lands_by_its_path(
    vault, corpus_cache_on, managers, paused_replay, identity,
):
    page = vault / "Knowledge Base/_archive/fern-care.md"
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text(_note(_TITLE, identity), encoding="utf-8")
    _initial_page(vault)
    with _Hold(managers[1], vault):
        queued = _send(_command("edit_memory"), vault, {**_EDIT, "path": page.relative_to(vault).as_posix()})["queued_write"]
    paused_replay.set()

    row = _terminal(vault, queued["ref"])
    assert row["state"] == "applied", row
    assert _TAG in page.read_text(encoding="utf-8")
    assert _TAG not in (vault / _PAGE).read_text(encoding="utf-8")


def test_a_save_behind_another_save_reads_its_name_at_the_replay(vault, corpus_cache_on, managers, paused_replay):
    other = (vault / _PAGE).with_name("moss-care.md")
    other.write_text(_note("Moss care", "0b6b6c3e-4a53-4f0e-9d6c-5a0f1a2b3c4d"), encoding="utf-8")
    _initial_page(vault)
    with _Hold(managers[1], vault):
        refs = [_send(_command("edit_memory"), vault, call)["queued_write"]["ref"]
                for call in ({**_EDIT, "path": other.relative_to(vault).as_posix()}, _EDIT)]
        _swap(vault)  # From outside the queue, which the replay cannot tell from the work of a save ahead.
    paused_replay.set()
    assert [_terminal(vault, ref)["state"] for ref in refs] == ["applied", "applied"]
    assert _TAG in (vault / _PAGE).read_text(encoding="utf-8")
    assert _TAG not in (vault / _MOVED).read_text(encoding="utf-8")


def test_a_save_ahead_that_wrote_nothing_does_not_excuse_a_moved_name(vault, corpus_cache_on, managers, paused_replay):
    other = (vault / _PAGE).with_name("moss-care.md")
    other.write_text(_note("Moss care", "0b6b6c3e-4a53-4f0e-9d6c-5a0f1a2b3c4d"), encoding="utf-8")
    _initial_page(vault)
    with _Hold(managers[1], vault):
        ahead, queued = (_send(_command("edit_memory"), vault, call)["queued_write"]["ref"]
                         for call in ({**_EDIT, "path": other.relative_to(vault).as_posix()}, _EDIT))
        other.unlink()  # So the save ahead fails without a write.
        _swap(vault)
    paused_replay.set()
    assert _terminal(vault, ahead)["state"] == "failed"
    _refused_and_nothing_written(vault, _terminal(vault, queued))


def test_a_moved_name_waits_while_the_queue_cannot_be_read(vault, corpus_cache_on, managers, paused_replay, monkeypatch):
    query, unread = write_intake._declaration_query, []

    def unreadable_once(root, seconds, sql, *args, **kwargs):
        if "intake ahead" in sql and not unread:
            unread.append(sql)
            return None
        return query(root, seconds, sql, *args, **kwargs)

    monkeypatch.setattr(write_intake, "_declaration_query", unreadable_once)
    _initial_page(vault)
    with _Hold(managers[1], vault):
        queued = _send(_command("edit_memory"), vault, _EDIT)["queued_write"]
        _swap(vault)
    paused_replay.set()
    _refused_and_nothing_written(vault, _terminal(vault, queued["ref"]))
    assert unread


def test_a_chain_of_queued_renames_leads_the_last_edit_to_the_page_that_took_the_name(
    vault, corpus_cache_on, managers, paused_replay,
):
    first, second = ((vault / _PAGE).with_name(name) for name in ("reed.md", "blue.md"))
    first.write_text(_note("Amber", _FIRST_ID), encoding="utf-8")
    second.write_text(_note("Blue", _SECOND_ID), encoding="utf-8")
    _publish_file_changes(vault)

    def rename(page, title):
        return {"path": page, "why": f"Rename to {title}", "operation": {
            "kind": "patch_frontmatter", "field": "title", "value": title}}

    calls = (rename(first.relative_to(vault).as_posix(), "Green"), rename(second.relative_to(vault).as_posix(), "Amber"),
             rename("Amber", "reed"), {**_EDIT, "path": "reed"})
    with _Hold(managers[1], vault):
        refs = [_send(_command("edit_memory"), vault, call)["queued_write"]["ref"] for call in calls]
    paused_replay.set()
    assert [_terminal(vault, ref)["state"] for ref in refs] == ["applied"] * 4
    assert _TAG in second.read_text(encoding="utf-8")
    assert _TAG not in first.read_text(encoding="utf-8")


def test_a_copy_with_the_same_id_does_not_stop_a_queued_edit_by_path(vault, corpus_cache_on, managers, paused_replay):
    _initial_page(vault)
    with _Hold(managers[1], vault):
        queued = _send(_command("edit_memory"), vault, {**_EDIT, "path": _PAGE})["queued_write"]
        copy = (vault / _PAGE).with_name("fern-care-copy.md")
        copy.write_bytes((vault / _PAGE).read_bytes())
        _publish_file_changes(vault)
    paused_replay.set()
    row = _terminal(vault, queued["ref"])
    assert row["state"] == "applied", row
    assert _TAG in (vault / _PAGE).read_text(encoding="utf-8")
    assert _TAG not in copy.read_text(encoding="utf-8")


def test_two_queued_edits_of_one_page_both_land(vault, corpus_cache_on, managers, paused_replay):
    _initial_page(vault)
    second = {**_EDIT, "why": "Name the season", "operation": {
        "kind": "patch_frontmatter", "field": "summary", "value": "Water less in winter.",
    }}
    with _Hold(managers[1], vault):
        refs = [_send(_command("edit_memory"), vault, call)["queued_write"]["ref"] for call in (_EDIT, second)]
    paused_replay.set()
    assert [_terminal(vault, ref)["state"] for ref in refs] == ["applied", "applied"]
    text = (vault / _PAGE).read_text(encoding="utf-8")
    assert _TAG in text and "Water less in winter." in text


def test_queued_edit_runs_when_its_title_still_names_the_same_page_after_a_move(
    vault, corpus_cache_on, managers, drainer,
):
    _initial_page(vault)
    with _Hold(managers[1], vault):
        queued = _send(_command("edit_memory"), vault, _EDIT)["queued_write"]
        (vault / _PAGE).rename(vault / _MOVED)
        _publish_file_changes(vault)

    assert _terminal(vault, queued["ref"])["state"] == "applied"
    assert _TAG in (vault / _MOVED).read_text(encoding="utf-8")
    assert not (vault / _PAGE).exists()


def test_a_save_whose_page_is_gone_keeps_its_input_and_shows_no_hidden_page(vault, corpus_cache_on, managers, paused_replay):
    private = vault / "Knowledge Base/Private/fern-care.md"
    refusals = []
    for name_holder in (None, vault / _PAGE, private):
        _initial_page(vault)
        with _Hold(managers[1], vault):
            queued = _send(_command("edit_memory"), vault, {**_EDIT, "why": f"Mark the rule {len(refusals)}"})["queued_write"]
        (vault / _PAGE).unlink()
        if name_holder is not None:
            name_holder.parent.mkdir(exist_ok=True)
            name_holder.write_text(_note(_TITLE, _SECOND_ID), encoding="utf-8")
        if name_holder == private:
            (vault / "Knowledge Base/_access.yaml").write_text("excluded:\n  - Private\n", encoding="utf-8")
        _publish_file_changes(vault)
        paused_replay.set()
        row = _terminal(vault, queued["ref"])
        paused_replay.clear()
        assert row["state"] == "failed", row
        assert row["error"]["committed"] is False
        assert row["arguments"]["path"] == _TITLE
        if name_holder is not None:
            assert name_holder.read_text(encoding="utf-8") == _note(_TITLE, _SECOND_ID)
        refusals.append({key: row["error"].get(key) for key in ("code", "message", "remediation")})
        if name_holder == vault / _PAGE:  # A later save of the page that took the name is told of no failure.
            with closing(sqlite3.connect(write_intake.store_path(vault))) as conn:
                target, = conn.execute("SELECT target_collection FROM intake ORDER BY seq DESC LIMIT 1").fetchone()
            assert target is None

    assert refusals[0] == refusals[2]
    assert refusals[1]["code"] == write_intake_bound_target.MOVED_CODE != refusals[0]["code"]
    with request_scope(local_owner_principal(surface="mcp")):
        keys = write_intake_bound_target.PageLookup(
            vault, _command("edit_memory"), {**_EDIT, "path": private.relative_to(vault).as_posix()},
        ).keys()
    assert keys == {"path": None}


@pytest.mark.parametrize("legacy", [False, True], ids=["unknown-identity", "legacy-row"])
def test_queued_edit_with_no_binding_uses_the_previous_replay(
    vault, corpus_cache_on, managers, paused_replay, caplog, legacy,
):
    _initial_page(vault, identity=_FIRST_ID if legacy else None)
    caplog.set_level(logging.INFO, logger=write_intake_bound_target.__name__)
    with _Hold(managers[1], vault):
        queued = _send(_command("edit_memory"), vault, _EDIT)["queued_write"]
        with closing(sqlite3.connect(write_intake.store_path(vault))) as conn, conn:
            encoded, = conn.execute("SELECT page_keys FROM intake").fetchone()
            if legacy:
                conn.execute("ALTER TABLE intake DROP COLUMN page_keys")
            else:
                assert json.loads(encoded)["keys"] == {"path": None}
        (vault / _PAGE).write_text(_note(_TITLE, _SECOND_ID), encoding="utf-8")
        _publish_file_changes(vault)

    binding_logs = [record for record in caplog.records if record.name == write_intake_bound_target.__name__]
    if not legacy:
        assert len(binding_logs) == 1
        assert _TITLE not in binding_logs[0].getMessage()
    paused_replay.set()
    assert _terminal(vault, queued["ref"])["state"] == "applied"
    assert _TAG in (vault / _PAGE).read_text(encoding="utf-8")


def test_an_additional_declared_page_field_has_its_own_binding(vault, corpus_cache_on, monkeypatch):
    _initial_page(vault)
    (vault / _MOVED).write_text(_note("Fern watering", _SECOND_ID), encoding="utf-8")
    _publish_file_changes(vault)
    command = _command("replace_memory")
    arguments = {"old_path": _PAGE, "by": _MOVED}
    original = commands.save_custody(command, arguments)
    extended = replace(original, target=(*original.target, ("by",)),
                       page_targets=(*original.page_targets, operation_entries.PageTarget("by", "editable")))
    monkeypatch.setattr(commands, "save_custody", lambda *_args: extended)
    monkeypatch.setattr(write_intake_bound_target, "_BIND_SECONDS", 1.0)
    with request_scope(local_owner_principal(surface="mcp")):
        keys = write_intake_bound_target.PageLookup(vault, command, arguments).keys()
        assert keys == {"old_path": memory_refs.memory_ref(_FIRST_ID), "by": memory_refs.memory_ref(_SECOND_ID)}
        write_intake_bound_target.refuse_another_page(vault, command, arguments, keys, "none")
        with pytest.raises(OpError, match="by \u201c") as refused:
            write_intake_bound_target.refuse_another_page(
                vault, command, arguments, {**keys, "by": memory_refs.memory_ref(_FIRST_ID)}, "none")
        assert refused.value.code == write_intake_bound_target.MOVED_CODE


@contextmanager
def _direct_create(holder, vault, title):
    """A direct save that creates a page with `title`: it holds the boundary and is listed in flight, as in the service."""
    listed, done = threading.Event(), threading.Event()

    def save():
        with save_answer.listed(save_answer.InFlight(False, (), True, (title,))):
            listed.set()
            assert done.wait(60)

    thread = threading.Thread(target=save)
    with _Hold(holder, vault):
        thread.start()
        assert listed.wait(10)
        try:
            yield
        finally:
            done.set()
            thread.join(10)


def test_no_page_is_kept_for_an_edit_by_a_title_that_only_a_source_holds(vault, corpus_cache_on):
    source = vault / "Knowledge Base/Sources/fern-care-capture.md"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text(_note(_TITLE, _FIRST_ID).replace("type: insight", "type: source"), encoding="utf-8")
    freshness.rebaseline(vault)
    _warm_the_corpus(vault)
    reserved_paths._baseline_identity_catalogue(vault)
    with request_scope(local_owner_principal(surface="mcp")):
        keys = write_intake_bound_target.PageLookup(vault, _command("edit_memory"), _EDIT).keys()
        assert keys == {"path": None}  # A note that gets this title meanwhile is the page that the edit means.
        source.unlink()
        _initial_page(vault)
        keys = write_intake_bound_target.PageLookup(vault, _command("edit_memory"), _EDIT).keys()
        assert keys == {"path": memory_refs.memory_ref(_FIRST_ID)}


def test_an_edit_behind_a_direct_create_of_the_same_title_is_ambiguous(vault, corpus_cache_on, managers, paused_replay):
    _initial_page(vault)
    with _direct_create(managers[1], vault, _TITLE):
        queued = _send(_command("edit_memory"), vault, _EDIT)["queued_write"]
        (vault / _MOVED).write_text(_note(_TITLE, _SECOND_ID), encoding="utf-8")
        _publish_file_changes(vault)
    paused_replay.set()
    row = _terminal(vault, queued["ref"])
    assert (row["state"], row["error"]["code"]) == ("failed", "AMBIGUOUS_REFERENCE"), row
    assert _TAG not in (vault / _PAGE).read_text(encoding="utf-8") + (vault / _MOVED).read_text(encoding="utf-8")


def test_a_resend_after_a_give_up_names_the_page_that_holds_the_title_when_it_is_sent_again(
    vault, corpus_cache_on, managers, drainer, monkeypatch,
):
    monkeypatch.setenv("EVERMATTER_WRITE_INTAKE_HEAD_WAIT_SECONDS", "1")
    invoke, available = write_intake.invoke_in_background, threading.Event()

    def busy_until_available(principal, descriptor, command, *args, **kwargs):
        if command.name == "edit_memory" and not available.is_set():
            raise OpError("COLLECTION_STORE_BUSY", "the dependency is busy", "Retry shortly.",
                          details={"committed": False, "status": "retryable"})
        return invoke(principal, descriptor, command, *args, **kwargs)

    monkeypatch.setattr(write_intake, "invoke_in_background", busy_until_available)
    _initial_page(vault)
    with _Hold(managers[1], vault):
        ref = _send(_command("edit_memory"), vault, _EDIT)["queued_write"]["ref"]
    _failed_and_drained(vault, ref)
    _swap(vault)
    available.set()
    assert _send(_command("edit_memory"), vault, _EDIT)["queued_write"]["ref"] == ref
    row = _terminal(vault, ref)
    assert row["state"] == "applied", row
    assert _TAG in (vault / _PAGE).read_text(encoding="utf-8")
    assert _TAG not in (vault / _MOVED).read_text(encoding="utf-8")


def test_a_withheld_copy_changes_nothing_in_the_refusal_of_a_restricted_caller(tmp_path):
    refusals = []
    for hidden_copy in (False, True):
        moved = _page("Fern watering", "Keep ferns moist.", type="insight", exomem_id=_FIRST_ID)
        present = _page(_TITLE, "Repot ferns in spring.", type="insight", exomem_id=_SECOND_ID)
        files = {f"{NOTES}/fern-watering.md": moved, f"{NOTES}/fern-care.md": present}
        if hidden_copy:
            files |= {f"{WITHHELD_DIR}/fern-copy.md": moved, f"{WITHHELD_DIR}/care-copy.md": present}
        vault = _materialize(tmp_path / f"vault-{hidden_copy}", files, "external")
        with request_scope(_principal("external")), pytest.raises(OpError) as refused:
            write_intake_bound_target.refuse_another_page(
                vault, _command("edit_memory"), {**_EDIT, "path": f"{NOTES}/fern-care.md"},
                {"path": memory_refs.memory_ref(_FIRST_ID)}, "none")
        refusals.append((refused.value.code, str(refused.value)))
    assert refusals[0] == refusals[1]
    assert refusals[0][0] == write_intake_bound_target.MOVED_CODE

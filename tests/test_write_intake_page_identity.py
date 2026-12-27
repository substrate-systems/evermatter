"""A queued save keeps the page it named even when its old name is reused."""

import json
import logging
import sqlite3
import threading
import time
from contextlib import closing
from dataclasses import replace

import pytest
import test_write_intake as intake_tests
from test_write_intake import (
    _command,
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
    write_intake,
    write_intake_bound_target,
)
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
    until = time.monotonic() + 15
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


def _landed_on_the_moved_page(vault):
    assert (vault / _PAGE).read_text(encoding="utf-8") == _note(_TITLE, _SECOND_ID)
    assert _TAG in (vault / _MOVED).read_text(encoding="utf-8")


@pytest.mark.parametrize("name", [_TITLE, _PAGE], ids=["title", "path"])
@pytest.mark.parametrize("field", ["path", "old_path"])
def test_a_queued_save_lands_on_the_page_it_named_after_another_page_takes_the_name(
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
    assert row["state"] == "applied", row
    if field == "path":
        _landed_on_the_moved_page(vault)
    else:
        assert (vault / _PAGE).read_text(encoding="utf-8") == _note(_TITLE, _SECOND_ID)
        assert "status: superseded" in (vault / _MOVED).read_text(encoding="utf-8")


def test_a_save_that_spent_its_call_time_is_still_bound_to_its_page(vault, corpus_cache_on, managers, paused_replay):
    _initial_page(vault)
    queued = _send_after_deadline(_command("edit_memory"), vault, _EDIT)["queued_write"]
    _swap(vault)
    paused_replay.set()
    assert _terminal(vault, queued["ref"])["state"] == "applied"
    _landed_on_the_moved_page(vault)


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
        keys = write_intake_bound_target.capture(vault, _command("edit_memory"), _EDIT)
    assert keys == {"path": f"evermatter://memory/{_FIRST_ID}"}


def test_a_page_renamed_while_its_save_waits_is_still_the_page_it_named(
    vault, corpus_cache_on, managers, paused_replay, monkeypatch,
):
    _initial_page(vault)
    accept = write_intake.Admission._accept

    def rename_before_acceptance(self, **kwargs):
        _swap(vault)
        find.shared_resolver(vault)
        return accept(self, **kwargs)

    monkeypatch.setattr(write_intake.Admission, "_accept", rename_before_acceptance)
    with _Hold(managers[1], vault):
        queued = _send(_command("edit_memory"), vault, _EDIT)["queued_write"]
    paused_replay.set()
    assert _terminal(vault, queued["ref"])["state"] == "applied"
    _landed_on_the_moved_page(vault)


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


def test_a_save_whose_page_is_gone_keeps_its_input_and_shows_no_other_page(vault, corpus_cache_on, managers, paused_replay):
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
        with closing(sqlite3.connect(write_intake.store_path(vault))) as conn:
            target, = conn.execute("SELECT target_collection FROM intake ORDER BY seq DESC LIMIT 1").fetchone()
        assert target is None  # A later save of the page that took the name is told of no failure.

    assert refusals[0] == refusals[1] == refusals[2]
    with request_scope(local_owner_principal(surface="mcp")):
        keys = write_intake_bound_target.capture(
            vault, _command("edit_memory"), {**_EDIT, "path": private.relative_to(vault).as_posix()},
        )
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
                assert json.loads(encoded) == {"path": None}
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
    command = _command("replace_memory")
    arguments = {"old_path": _PAGE, "by": _MOVED}
    original = commands.save_custody(command, arguments)
    extended = replace(original, target=(*original.target, ("by",)),
                       page_targets=(*original.page_targets, operation_entries.PageTarget("by", "editable")))
    monkeypatch.setattr(commands, "save_custody", lambda *_args: extended)
    monkeypatch.setattr(write_intake_bound_target, "_BIND_SECONDS", 1.0)
    with request_scope(local_owner_principal(surface="mcp")):
        keys = write_intake_bound_target.capture(vault, command, arguments)
        assert keys == {"old_path": memory_refs.memory_ref(_FIRST_ID), "by": memory_refs.memory_ref(_SECOND_ID)}
        assert write_intake_bound_target.rebind(vault, command, arguments, keys) == keys

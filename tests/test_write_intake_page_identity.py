"""A queued save keeps the page it named even when its old name is reused."""

import json
import logging
import sqlite3
import threading
import time
from contextlib import closing
from dataclasses import replace
from types import SimpleNamespace

import pytest
import test_write_intake as intake_tests
from test_write_intake import _command, _Hold, _read_past_busy, _send, _warm_the_corpus

from evermatter import (
    commands,
    find,
    freshness,
    memory_refs,
    operation_entries,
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


@pytest.mark.parametrize("field", ["path", "old_path"])
def test_queued_page_name_cannot_hit_its_replacement(vault, corpus_cache_on, managers, paused_replay, field):
    command, call = (
        ("edit_memory", dict(_EDIT)) if field == "path" else
        ("replace_memory", {
            "content": "# Fern guide\n\n## Observations\n\n- [operating constraint] Keep the soil moist.\n",
            "title": "Fern guide",
        })
    )
    call[field] = _TITLE
    _initial_page(vault)
    with _Hold(managers[1], vault):
        queued = _send(_command(command), vault, call)["queued_write"]
        moved = _note("Fern watering", _FIRST_ID)
        replacement = _note(_TITLE, _SECOND_ID)
        (vault / _MOVED).write_text(moved, encoding="utf-8")
        (vault / _PAGE).write_text(replacement, encoding="utf-8")
        _publish_file_changes(vault)
        assert _send(_command(command), vault, call)["queued_write"]["ref"] == queued["ref"]

    paused_replay.set()
    row = _terminal(vault, queued["ref"])
    assert (vault / _PAGE).read_text(encoding="utf-8") == replacement
    assert (vault / _MOVED).read_text(encoding="utf-8") == moved
    assert row["state"] == "failed", row
    assert row["error"]["code"] == "QUEUED_PAGE_CHANGED", row
    assert row["arguments"][field] == _TITLE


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


@pytest.mark.parametrize("withheld", [False, True], ids=["unclaimed-name", "withheld-replacement"])
def test_queued_name_with_no_visible_page_gives_the_same_refusal(vault, corpus_cache_on, managers, drainer, withheld):
    _initial_page(vault)
    private = vault / "Knowledge Base/Private/fern-care.md"
    with _Hold(managers[1], vault):
        queued = _send(_command("edit_memory"), vault, _EDIT)["queued_write"]
        (vault / _PAGE).unlink()
        (vault / _MOVED).write_text(_note("Fern watering", _FIRST_ID), encoding="utf-8")
        if withheld:
            private.parent.mkdir()
            private.write_text(_note(_TITLE, _SECOND_ID), encoding="utf-8")
            (vault / "Knowledge Base/_access.yaml").write_text("excluded:\n  - Private\n", encoding="utf-8")
        _publish_file_changes(vault)

    row = _terminal(vault, queued["ref"])
    assert row["state"] == "failed"
    assert row["error"]["code"] == "QUEUED_PAGE_UNAVAILABLE"
    assert row["error"]["message"] == "The name no longer leads to an available page."
    assert row["error"]["remediation"] == "Name the intended page by its memory reference and send the save again."
    assert row["error"]["committed"] is False
    assert _TAG not in (vault / _MOVED).read_text(encoding="utf-8")
    if withheld:
        assert private.read_text(encoding="utf-8") == _note(_TITLE, _SECOND_ID)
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
        (vault / _MOVED).write_text(_note("Fern watering", "3ca656fa-c46a-4177-a608-fb6d59fadaf8"), encoding="utf-8")
        with pytest.raises(OpError) as refused:
            write_intake_bound_target.check_replay(vault, command, SimpleNamespace(arguments=arguments, page_keys=keys))
        assert refused.value.code == "QUEUED_PAGE_CHANGED"

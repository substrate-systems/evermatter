"""A redeem keeps the parent, predecessor and container versions of the refused save."""

from __future__ import annotations

import json
import sqlite3

import pytest
from record_fixtures import LEDGER_COLLECTION_PATH, ledger_item, setup_ledger_collection
from test_collection_store_writer import CID, KEY, OTHER, create, manifest_path
from test_collection_store_writer import store as store  # noqa: F401 - the fixture, by name
from test_governance_egress import _external
from test_observe_memory import PAGE, _page_hash, _page_source, _write_page
from test_records_bulk_upsert import EVIDENCE, _evidence, _hash
from test_replace import _compact_content, _make_insight
from test_write_intake import _send
from test_write_intake_redeem import _redeem
from test_write_intake_supersede import _kept_rows
from test_write_no_loss import _command, _mcp, _mcp_call

from evermatter import (
    add,
    collection_refs,
    commands,
    observe_memory,
    record_memory,
    semantic_index,
    source_corrections,
    write_intake,
    write_intake_guard,
    write_intake_kept,
    write_intake_target,
)
from evermatter.cli_ops import OpError
from evermatter.collection_store.preview import preview_store
from evermatter.governance.principal import local_owner_principal, request_scope


def _retained(vault) -> tuple:
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        return conn.execute("SELECT state, attempt_count, resolved_guard FROM intake").fetchone()


@pytest.mark.parametrize("reader", [local_owner_principal(surface="mcp"), _external()], ids=["owner", "external"])
def test_a_kept_store_row_guard_binds_the_key_past_the_scan_limit(store, monkeypatch, reader):
    create(store)
    store.append_record(CID, item={"title": "First", "count": 2}, item_key=KEY, why="capture")
    store.append_record(CID, item={"title": "Second", "count": 4}, item_key=OTHER, why="capture")
    leaf = {"action": "update", "collection": manifest_path(), "item_key": KEY,
            "changes": {"count": 5}, "why": "Correct the count"}
    custody = commands.save_custody(_command("record_memory"), leaf)
    with preview_store(store.root, store.handle), request_scope(reader):
        [current] = record_memory.record_memory(store.root, "query", collection=manifest_path(), item_key=KEY)["rows"]
        # A collection larger than the permitted scan would lose even a match on its first page.
        monkeypatch.setattr(collection_refs, "_SCAN_LIMIT", 1)
        monkeypatch.setattr(collection_refs, "_MAX_SCAN_PAGES", 1)
        guard = write_intake_guard.recorded(store.root, custody, leaf)
        found = write_intake_target.find_row(store.root, custody, leaf, ["count"])

    assert guard == {"item_id": current["id"]}
    assert collection_refs.row_id("records", found) == current["id"]
    assert found["count"] == current["count"] == 2


def test_an_update_whose_values_match_is_not_applied_while_it_deletes_a_field(store):
    """Defect: a kept update whose values already matched was marked applied although its deletion may not have
    landed, since a read shows a deleted field and one that holds null alike."""
    create(store)
    store.append_record(CID, item={"title": "First", "count": None}, item_key=KEY, why="capture")
    sent = {"action": "update", "collection": manifest_path(), "item_key": KEY, "changes": {"title": "First"},
            "why": "Remove the count"}

    def verdict(**more):
        leaf = sent | more
        custody = commands.save_custody(_command("record_memory"), leaf)
        with preview_store(store.root, store.handle), request_scope(local_owner_principal(surface="mcp")):
            return write_intake_target.check(store.root, custody, leaf)

    assert verdict() == "match"
    assert verdict(delete_fields=["count"]) == "unknown"


@pytest.mark.parametrize("changed_parent", [False, True])
def test_a_kept_unit_id_cannot_rebind_the_changed_parent(vault, monkeypatch, changed_parent):
    """The observation id survives an unrelated edit, but the parent's kept content hash does not."""
    mcp = _mcp(monkeypatch)
    page = _write_page(vault, source=_page_source("# Observe\n\n## Observations\n\n- [rule] Use a tray ^first\n"))
    unit = next(unit for unit in semantic_index.current_parent_index_state(vault, PAGE).document.units
                if unit.anchor == "first")
    original_hash = _page_hash(page)
    with pytest.raises((ValueError, OpError)) as refused:
        _send(_command("observe_memory"), vault, {
            "path": PAGE, "operation": "update", "unit": observe_memory.unit_id(unit),
            "content": "Use a tray under the filters", "category": "Decision", "verdict": "confirmed",
        })
    ref = refused.value.kept["ref"]
    (state, attempts, guard) = _retained(vault)
    current_source = page.read_text(encoding="utf-8")
    if changed_parent:
        current_source = current_source.replace("type: insight", "type: 'insight'")
        page.write_text(current_source, encoding="utf-8")
        assert _page_hash(page) != original_hash
    current = next(unit for unit in semantic_index.current_parent_index_state(vault, PAGE).document.units
                   if unit.anchor == "first")
    assert observe_memory.unit_id(current) == observe_memory.unit_id(unit)

    reply = _mcp_call(mcp, "manage_memory", _redeem(ref, {"verdict": None}))

    if changed_parent:
        assert reply.get("error", {}).get("code") == "KEPT_SAVE_TARGET_CHANGED", reply
        assert "retry" not in reply["error"]
        # No save superseded the row, and its keep recorded the target that a new edit matches.
        assert "A new edit that makes the same change for the same reason replaces it." in reply["error"]["message"]
        assert page.read_text(encoding="utf-8") == current_source
        assert _retained(vault) == (state, attempts, guard)
    else:
        assert reply["redeemed"] == {"ref": ref, "state": "applied"}
        assert "Use a tray under the filters" in page.read_text(encoding="utf-8")
    assert json.loads(guard)["expected_hash"] == original_hash


@pytest.mark.parametrize("changed_page", [False, True], ids=["same-page", "changed-page"])
@pytest.mark.parametrize("states", ["page-id", "page-hash"])
def test_a_kept_edit_whose_page_went_unread_redeems_only_onto_the_version_that_it_stated(
    vault, monkeypatch, states, changed_page,
):
    """Defect: a keep with no time left to read the page recorded no target, so no redeem of the edit could land,
    although the edit itself stated the version of the page that it was meant for."""
    mcp = _mcp(monkeypatch)
    page = _write_page(vault, source=_page_source("# Observe\n\n## Observations\n\n- [rule] Use a tray ^first\n"))
    with monkeypatch.context() as loaded:
        loaded.setattr(write_intake_kept, "_KEY_SHARE", 0.0)
        if states == "page-id":
            wrong, corrected = {"old_text": "No such line."}, {"old_text": "Use a tray"}
            ref = _mcp_call(mcp, "edit_note", {
                "note": _mcp_call(mcp, "read_page", {"page": PAGE})["id"], "action": "replace_text", **wrong,
                "new_text": "Use a tray under the filters", "why": "it leaks", "unlinked_reason": "a page of its own",
            })["error"]["kept"]["ref"]
        else:
            wrong, corrected = {"verdict": "confirmed"}, {"verdict": None}
            unit = next(unit for unit in semantic_index.current_parent_index_state(vault, PAGE).document.units
                        if unit.anchor == "first")
            with pytest.raises((ValueError, OpError)) as refused:
                _send(_command("observe_memory"), vault, {
                    "path": PAGE, "operation": "update", "unit": observe_memory.unit_id(unit), **wrong,
                    "expected_hash": _page_hash(page), "content": "Use a tray under the filters",
                    "category": "Decision",
                })
            ref = refused.value.kept["ref"]
    before = _retained(vault)
    assert before[2] is None
    if changed_page:
        page.write_text(page.read_text(encoding="utf-8").replace("type: insight", "type: 'insight'"), encoding="utf-8")
    source = page.read_text(encoding="utf-8")

    reply = _mcp_call(mcp, "manage_memory", _redeem(ref, corrected))

    if changed_page:
        # A short id holds only a part of the hash, so it proves the page's version or nothing.
        code = "KEPT_SAVE_TARGET_UNVERIFIED" if states == "page-id" else "KEPT_SAVE_TARGET_CHANGED"
        assert reply["error"]["code"] == code, reply
        assert page.read_text(encoding="utf-8") == source
        assert _retained(vault) == before
    else:
        assert "error" not in reply, reply["error"]["message"]
        assert reply["redeemed"] == {"ref": ref, "state": "applied"}
        assert page.read_text(encoding="utf-8").count("Use a tray under the filters") == 1


def test_a_checked_redeem_cannot_replace_a_newer_predecessor_with_a_fresh_preview(vault, monkeypatch):
    """New draft validation can authorize a different replacement, but cannot move the retained version."""
    mcp = _mcp(monkeypatch)
    old_path = _make_insight(vault, "Existing filter note")
    page = vault / old_path
    sent = {"old_path": old_path, "content": _compact_content("Revised filter note", body="Use a finer filter."),
            "title": "Revised filter note"}
    replace = _command("replace_memory")
    with pytest.raises((ValueError, OpError), match="DRAFT_HASH_MISMATCH") as refused:
        _send(replace, vault, {**sent, "draft_hash": "a" * 64})
    ref = refused.value.kept["ref"]
    before = _retained(vault)
    original_hash = _page_hash(page)
    changed = page.read_text(encoding="utf-8") + "\nThe other filter still works.\n"
    page.write_text(changed, encoding="utf-8")
    preview = _send(replace, vault, {**sent, "validate_only": True})
    refreshed = {name: preview[name] for name in ("draft_id", "draft_token", "draft_hash")}
    refreshed.update(relation_disposition="reviewed_none", relation_review_hash=preview["draft_hash"],
                     relation_review_reason="This standalone fixture establishes no other relationship.")

    reply = _mcp_call(mcp, "manage_memory", _redeem(ref, refreshed))

    assert reply.get("error", {}).get("code") == "KEPT_SAVE_TARGET_CHANGED", reply
    assert "retry" not in reply["error"]
    assert page.read_text(encoding="utf-8") == changed
    assert not list(page.parent.glob("Revised filter note*.md"))
    assert _retained(vault) == before
    assert json.loads(before[2])["old_path"] == original_hash


def test_a_batch_redeem_cannot_advance_its_recorded_container_guard(vault, monkeypatch):
    """A collection-level save has no item ID, but its original container guard still binds it."""
    setup_ledger_collection(vault)
    _evidence(vault)
    mcp = _mcp(monkeypatch)
    old_hash = _hash(vault)
    record = _command("record_memory")
    with pytest.raises((ValueError, OpError)) as refused:
        _send(record, vault, {"action": "bulk_upsert", "collection": LEDGER_COLLECTION_PATH,
                              "rows": [{"item": ledger_item(slug="retained")}], "why": " ", "source": EVIDENCE,
                              "expected_container_hash": old_hash})
    ref = refused.value.kept["ref"]
    before = _retained(vault)
    _send(record, vault, {"action": "append", "collection": LEDGER_COLLECTION_PATH,
                          "item": ledger_item(slug="newer"), "why": "Record the newer entry"})
    fresh_hash = _hash(vault)
    assert fresh_hash != old_hash

    reply = _mcp_call(mcp, "manage_memory", _redeem(ref, {
        "why": "Record the retained batch", "expected_container_hash": fresh_hash,
    }))

    assert reply.get("error", {}).get("code") == "KEPT_SAVE_TARGET_CHANGED", reply
    assert "retry" not in reply["error"]
    assert _hash(vault) == fresh_hash
    assert _retained(vault) == before
    assert json.loads(before[2])["expected_container_hash"] == old_hash


def test_a_direct_source_correction_supersedes_the_retained_correction(vault, source_schema):
    """Source capture's success gives the successor, so matching the retained save uses its original selector."""
    original = add.add(vault, source_schema, source_type="session", title="Original transcript",
                       content="The valve opens at five.")
    correction = {"supersedes": original.path, "reason": "Restore the recorded time"}
    sent = {"title": "Corrected transcript", "source_kind": "session", "content": "The valve opens at six."}
    capture = _command("capture_source")
    with pytest.raises((ValueError, OpError), match="SOURCE_CORRECTION_STALE"):
        _send(capture, vault, {**sent, "correction": {**correction, "expected_hash": "0" * 64}},
              injected=(source_schema,))
    assert _kept_rows(vault) == [("kept", 0, 1)]

    _send(capture, vault, {
        **sent, "correction": {**correction, "expected_hash": _page_hash(vault / original.path)},
    }, injected=(source_schema,))

    assert "The valve opens at six." in source_corrections.resolve_current(vault, original.path).source
    assert _kept_rows(vault) == [("kept", 1, 1)]


def _as_an_earlier_release_recorded_it(vault) -> None:
    """Drop the unit id from the kept row's recorded guards, as a release before the `unit` guard recorded them."""
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        (guard,) = conn.execute("SELECT resolved_guard FROM intake").fetchone()
        recorded = json.loads(guard)
        assert "unit" in recorded
        del recorded["unit"]
        conn.execute("UPDATE intake SET resolved_guard = ?", (json.dumps(recorded),))


@pytest.mark.parametrize("changed_parent", [False, True])
def test_a_kept_unit_id_edit_that_an_earlier_release_recorded_redeems_once_and_refuses_a_changed_note(
    vault, monkeypatch, changed_parent,
):
    """Defect: once the custody declared the unit id, a kept edit that an earlier release recorded without it read
    as stating another version, so its redeem could never land (OpenSpec settle-unknown-save-outcomes, task 2.2)."""
    mcp = _mcp(monkeypatch)
    page = _write_page(vault, source=_page_source("# Observe\n\n## Observations\n\n- [rule] Use a tray ^first\n"))
    unit = next(unit for unit in semantic_index.current_parent_index_state(vault, PAGE).document.units
                if unit.anchor == "first")
    with pytest.raises((ValueError, OpError)) as refused:
        _send(_command("observe_memory"), vault, {
            "path": PAGE, "operation": "update", "unit": observe_memory.unit_id(unit),
            "content": "Use a tray under the filters", "category": "Decision", "verdict": "confirmed",
        })
    ref = refused.value.kept["ref"]
    _as_an_earlier_release_recorded_it(vault)
    before = _retained(vault)
    current_source = page.read_text(encoding="utf-8")
    if changed_parent:
        current_source = current_source.replace("type: insight", "type: 'insight'")
        page.write_text(current_source, encoding="utf-8")

    reply = _mcp_call(mcp, "manage_memory", _redeem(ref, {"verdict": None}))

    if changed_parent:
        assert reply.get("error", {}).get("code") == "KEPT_SAVE_TARGET_CHANGED", reply
        assert page.read_text(encoding="utf-8") == current_source
        assert _retained(vault) == before
    else:
        assert reply["redeemed"] == {"ref": ref, "state": "applied"}, reply
        assert page.read_text(encoding="utf-8").count("Use a tray under the filters") == 1


def test_a_kept_collection_edit_with_sent_guards_refuses_a_redeem_that_states_another_row_id(vault, monkeypatch):
    """The skip of a missing unit id stays on the observation path: a collection edit kept under its sent versions
    still refuses a redeem that names a newer version of its row (task 2.2)."""
    from test_write_intake import _ledger_declaring_a_status, _record_a_draft_entry, _status_call

    mcp = _mcp(monkeypatch)
    collection = _ledger_declaring_a_status(vault)
    guards, _row_id = _record_a_draft_entry(vault, collection)
    record = _command("record_memory")
    refusal = OpError("ITEM_NOT_ALLOWED", "refused for this test", details={"committed": False})
    with request_scope(local_owner_principal(surface="mcp")):
        ref = write_intake_kept.keep_exit(vault, record, _status_call(collection, "update", "draft", **guards),
                                          refusal).kept["ref"]
    recorded = json.loads(_retained(vault)[2])
    assert "item_id" not in recorded and recorded["expected_item_version"] == guards["expected_item_version"]
    newer = _send(record, vault, _status_call(collection, "update", "published", **guards))
    (row,) = _send(record, vault, {"action": "query", "collection": collection})["rows"]
    assert row["status"] == "published" and newer

    # A row id replaces the key and both explicit version guards in a valid Records update.
    reply = _mcp_call(mcp, "manage_memory", _redeem(ref, {
        "item_id": row["id"], "item_key": None, "expected_container_hash": None, "expected_item_version": None,
    }))

    assert reply.get("error", {}).get("code") == "KEPT_SAVE_TARGET_CHANGED", reply
    (after,) = _send(record, vault, {"action": "query", "collection": collection})["rows"]
    assert after["status"] == "published"

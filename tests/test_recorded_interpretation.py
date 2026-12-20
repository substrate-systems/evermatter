"""Only an admitted chain of committed writes proves an earlier interpretation."""

import pytest
from test_consolidated_tools import _build, _tool
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_observe_memory import PAGE, _page_source, _write_page
from test_vault_store_migration import ALPHA, vault  # noqa: F401
from test_vault_store_read_write import put, stored, writer  # noqa: F401
from test_vault_store_rederive import project, store_writer
from test_vault_store_write_path import served  # noqa: F401

from evermatter import commands, compiled_history, record_history, registry_history, semantic_index
from evermatter.collection_store import preview, runtime
from evermatter.governance.principal import library_scope
from evermatter.vault_store import derivation, read, write

FIRST = _page_source("- [rule] Same anonymous rule.\n\n## Claim\n- category: rule\n- id: tide\n\nOriginal.")
EARLY = "2026-03-31T23:59:59Z"
LATE = "2026-05-10T00:01:00Z"


@pytest.fixture(autouse=True)
def owner():
    with library_scope():
        yield


def _known(root, value, path=PAGE):
    return commands.op_read_memory(root, path=path, known_at=value)


def _correct(root, value):
    page = commands.op_read_memory(root, path=PAGE)
    state = semantic_index.current_parent_index_state(root, PAGE)
    unit = next(u for u in state.document.units if u.anchor == "tide")
    change = dict(
        path=PAGE, unit_ref=unit.unit_ref,
        category="rule", kind="claim", content=value, as_of="2026-03-01",
        expected_hash=page["content_hash"], expected_fingerprint=unit.fingerprint,
        reason="A later correction.",
    )
    preview = commands.op_observe_memory(root, **change, operation="validate")["semantic"]
    answer = commands.op_observe_memory(
        root, **change, operation="update", transition_token=preview["transition_token"], relation_disposition="reviewed_none",
        relation_review_hash=preview["transition_hash"], relation_review_reason="The update changes wording alone.",
    )
    assert not answer.get("error"), answer


def test_cutoff_tracks_committed_audit_not_effective_or_preview_time(served, writer, monkeypatch):  # noqa: F811
    monkeypatch.setattr(write, "timestamp", lambda: EARLY)
    write.commit(writer, put(PAGE, FIRST.encode()))
    monkeypatch.setattr(write, "timestamp", lambda: LATE)
    _correct(served, "Intermediate.")
    _correct(served, "Last correction.")
    before = _known(served, "2026-04-30")
    assert before["source"] == FIRST
    assert before["recorded_at"] == EARLY
    assert before["coverage"] == "unverified"
    assert "later correction" not in str(before)
    assert _known(served, EARLY) == {**before, "known_at": EARLY}
    after = _known(served, LATE)
    assert "Last correction." in after["source"]
    assert "Same anonymous rule." in after["source"] and after["revision"] > before["revision"]
    assert "unit_ref" not in str(after)
    assert _known(served, "2026-03-30")["status"] == "unavailable"

    with monkeypatch.context() as denied:
        admit = registry_history._require_snapshot_admission

        def withhold_middle(root, path, raw, **options):
            if b"Intermediate." in raw:
                raise registry_history.HistoryAdmissionRefused
            return admit(root, path, raw, **options)

        denied.setattr(registry_history, "_require_snapshot_admission", withhold_middle)
        # Even a readable first image cannot leap over a withheld transition.
        assert _known(served, EARLY) == _known(served, EARLY, "Knowledge Base/Notes/Missing.md")
        assert _known(served, EARLY)["status"] == "unavailable"

    with read.snapshot(served) as view:
        prefix = compiled_history.history_dir(before["parent_ref"]) + "/"
        leaf, image = next(view.page_bodies_before(prefix, before=None, limit=1))
    # Reinstall the same prior bytes in a different transaction. The original transition is now missing.
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "remove", deletes=(write.PageDelete(leaf),)))
    write.commit(writer, put(leaf, image))
    missing = _known(served, EARLY)
    assert missing["status"] == "unavailable" and "source" not in missing


def test_reuse_and_an_import_without_a_retained_image_break_the_chain(served, writer, monkeypatch):  # noqa: F811
    monkeypatch.setattr(write, "timestamp", lambda: EARLY)
    write.commit(writer, put(PAGE, FIRST.encode()))
    monkeypatch.setattr(write, "timestamp", lambda: LATE)
    write.commit(writer, write.StoreChange(
        write.Origin.OUTSIDE_EDITOR, "replacement", puts=(write.PagePut(PAGE, FIRST.replace("Original", "New").encode()),),
    ))
    assert _known(served, EARLY)["status"] == "unavailable"
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "remove", deletes=(write.PageDelete(PAGE),)))
    write.commit(writer, put(PAGE, FIRST.encode()))
    assert _known(served, EARLY)["status"] == "unavailable"
    assert _known(served, LATE)["source"] == FIRST


def test_migration_and_file_times_cannot_establish_a_store_write(served, tmp_path_factory):  # noqa: F811
    assert _known(served, LATE, ALPHA)["status"] == "unavailable"
    root = tmp_path_factory.mktemp("files")
    _write_page(root, source=FIRST)
    assert _known(root, LATE)["status"] == "unavailable"


def test_uncommitted_image_cannot_move_a_pinned_read_across_midnight(served, writer, monkeypatch):  # noqa: F811
    monkeypatch.setattr(write, "timestamp", lambda: "2026-03-30T00:00:00Z")
    write.commit(writer, put(PAGE, FIRST.encode()))
    clock = [EARLY]
    monkeypatch.setattr(write, "timestamp", lambda: clock[0])
    during = []

    def advance_at_commit(sql):
        if sql == "COMMIT":
            clock[0] = "2026-04-01T00:00:01Z"
            during.append(_known(served, EARLY))

    writer.connection.set_trace_callback(advance_at_commit)
    try:
        write.commit(writer, put(PAGE, FIRST.replace("Original.", "Revised before midnight.").encode()))
    finally:
        writer.connection.set_trace_callback(None)
    assert during[0]["source"] == FIRST
    result = _known(served, "2026-03-31")
    assert "Revised before midnight." in result["source"]
    assert result["recorded_at"] == EARLY and result["time_basis"] == "transaction_audit"
    assert "visibility" in result["limitation"]


def test_examination_limit_and_clock_reversal_do_not_fall_back_to_the_head(served, writer, monkeypatch):  # noqa: F811
    monkeypatch.setattr(record_history, "PAGE_MAX", 1)
    monkeypatch.setattr(write, "timestamp", lambda: LATE)
    for i in range(5):
        write.commit(writer, put(PAGE, FIRST.replace("Original", str(i)).encode()))
    partial = _known(served, EARLY)
    assert partial["status"] == "incomplete" and "source" not in partial
    monkeypatch.setattr(write, "timestamp", lambda: EARLY)
    write.commit(writer, put(PAGE, FIRST.encode()))
    assert _known(served, EARLY)["status"] == "unavailable"


@pytest.mark.parametrize("cutoff", ["yesterday", "2026-02-29", "2026-01-01T10:00:00"])
def test_a_non_utc_cutoff_cannot_silently_change_the_day(tmp_path, cutoff):
    with pytest.raises(ValueError, match="INVALID_KNOWN_AT"):
        _known(tmp_path, cutoff)


def test_mcp_historical_read_excludes_current_content_and_citations(stored, monkeypatch):  # noqa: F811
    with store_writer(stored) as handle, monkeypatch.context() as clock:
        clock.setattr(write, "timestamp", lambda: EARLY)
        write.commit(handle, put(PAGE, FIRST.encode()))
        clock.setattr(write, "timestamp", lambda: LATE)
        token = preview._BOUND.set((stored.resolve(), handle, False))
        try:
            _correct(stored, "Later correction.")
        finally:
            preview._BOUND.reset(token)
        # Finish the fixture writes before the server takes over its store thread.
        project(handle, stored)
        derivation.drain(stored, handle)

    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(stored))
    reply = _tool(_build(monkeypatch), "read_page", {"page": PAGE, "known_at": "2026-04-30"})
    assert reply.get("source") == FIRST, reply
    assert "Later correction." not in str(reply)
    runtime.flush_for_export(stored)

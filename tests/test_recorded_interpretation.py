"""Only an admitted chain of committed writes proves an earlier interpretation."""

import pytest
from test_consolidated_tools import _build, _tool
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_observe_memory import PAGE, _page_source, _write_page
from test_vault_store_migration import ALPHA, vault  # noqa: F401
from test_vault_store_read_write import put, stored, writer  # noqa: F401
from test_vault_store_rederive import project, store_writer
from test_vault_store_write_path import served  # noqa: F401

from evermatter import (
    commands,
    compiled_history,
    record_history,
    registry_history,
    semantic_index,
    semantic_units,
)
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
        withheld = _known(served, EARLY)
        # The same answer as a version that was never kept: no hint that one was withheld.
        assert withheld["status"] == "unavailable" and withheld["diagnostics"]["reason"] == "no_servable_version"
        assert "Intermediate." not in str(withheld) and "source" not in withheld
        assert _known(served, EARLY)["status"] == "unavailable"

    with read.snapshot(served) as view:
        prefix = compiled_history.history_dir(before["parent_ref"]) + "/"
        leaf, image = next(view.page_bodies_before(prefix, before=None, limit=1))
    # Reinstall the same prior bytes in a different transaction. The original transition is now missing.
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "remove", deletes=(write.PageDelete(leaf),)))
    write.commit(writer, put(leaf, image))
    missing = _known(served, EARLY)
    assert missing["status"] == "unavailable" and "source" not in missing
    assert missing["diagnostics"]["reason"] == "no_servable_version"


def test_an_owner_refused_by_the_scrubber_is_told_so_not_that_nothing_was_kept(served, writer, monkeypatch):  # noqa: F811
    # The credential scrubber refuses every caller, owners included, so this answer cannot stay bare.
    monkeypatch.setattr(write, "timestamp", lambda: EARLY)
    write.commit(writer, put(PAGE, FIRST.replace("Original.", "Key AKIAIOSFODNN7EXAMPLE.").encode()))
    current = _known(served, EARLY)
    assert current["status"] == "unavailable" and current["diagnostics"]["reason"] == "text_withheld"
    assert current["next_action"] and "AKIA" not in str(current)
    monkeypatch.setattr(write, "timestamp", lambda: LATE)
    _correct(served, "Rotated.")
    earlier = _known(served, EARLY)
    assert earlier["diagnostics"]["reason"] == "no_servable_version" and "kept no" not in earlier["next_action"]
    assert "AKIA" not in str(earlier)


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


def seed_late_correction(stored, monkeypatch):  # noqa: F811
    with store_writer(stored) as handle, monkeypatch.context() as clock:
        clock.setattr(write, "timestamp", lambda: EARLY)
        write.commit(handle, put(PAGE, FIRST.encode()))
        clock.setattr(write, "timestamp", lambda: LATE)
        token = preview._BOUND.set((stored.resolve(), handle, False))
        try:
            _correct(stored, "Later correction.")
        finally:
            preview._BOUND.reset(token)
        decision = (
            "---\ntype: insight\ntitle: Sailing\n---\n# Sailing\n\n## Decision\n- id: ferry\n"
            "- as_of: 2026-05-01\n- relations: depends_on: [[Observe#tide]]\n\nUse the ferry.\n"
        )
        write.commit(handle, put("Knowledge Base/Notes/Sailing.md", decision.encode()))
        # Finish the fixture writes before the server takes over its store thread.
        project(handle, stored)
        derivation.drain(stored, handle)


def test_mcp_historical_read_excludes_current_content_and_citations(stored, monkeypatch):  # noqa: F811
    seed_late_correction(stored, monkeypatch)
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(stored))
    service = _build(monkeypatch)
    reply = _tool(service, "read_page", {"page": PAGE, "known_at": "2026-04-30"})
    assert reply.get("source") == FIRST, reply
    assert "Later correction." not in str(reply)
    effective = _tool(service, "read_page", {"page": PAGE, "valid_at": "2026-04-30"})
    assert effective.get("status") == "available", effective
    assert effective["parent_ref"] == reply["parent_ref"]
    anonymous, corrected = effective["units"]
    assert anonymous["interval"] == "indeterminate"
    assert corrected["interval"] == "applicable" and corrected["text"] == "Later correction."
    runtime.flush_for_export(stored)


def test_store_only_alternative_inherits_its_own_dates_without_a_chosen_outcome(served, writer):  # noqa: F811
    from test_vault_store_migration import BETA

    from evermatter import vault as pages
    from evermatter.vault_store import relationships

    choice = b"# Alpha\n\n## Open question\n- category: question\n- id: route\n\nWhich route?\n"
    option = b"# Beta\n\n## Claim\n- id: west\n- category: fact\n- as_of: 2026-03-01\n\nUse the west gate.\n"
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Describe the crossing.",
        puts=(write.PagePut(ALPHA, choice), write.PagePut(BETA, option)),
    ))
    pages.batch_atomic_write(
        (), vault_root=served,
        _relationship_change=relationships.Change(
            actor="owner",
            identities=(relationships.UnitIdentity("question-id", ALPHA, "route"),
                        relationships.UnitIdentity("option-id", BETA, "west")),
            added=(relationships.Relationship("alternative", "option-id", "considered_by", "question-id"),),
            reason="Name an alternative.",
        ),
    )
    project(writer, served)
    derivation.drain(served, writer)
    result = commands.op_read_memory(served, path=ALPHA, trajectory=True)
    assert result.get("status") == "available", result
    [question] = result["steps"]
    assert question["outcomes"] == [] and "decision_text" not in question
    [alternative] = question["alternatives"]
    assert alternative["text"] == "Use the west gate."
    current = commands.op_read_memory(served, path=BETA, valid_at="2026-02-01")
    [link] = current["units"][0]["relationships"]
    assert link["interval"] == "outside" and link["as_of"] == "2026-03-01"


def test_reversal_separates_the_requested_day_from_the_store_cutoff(served, writer, monkeypatch):  # noqa: F811
    from datetime import timedelta

    from membench import oracle
    from membench.templates import t01_temporal_reversal as reversal
    from membench.templates.base import BuildContext

    case = BuildContext(reversal.TEMPLATE_ID, 0, 20261218)
    reversal.build(case)
    old, new = case.graph.claims
    start = old.status_timeline[0].valid_from
    change = new.status_timeline[0].valid_from
    # A store can prove a full path. Resolving a historical title through today's aliases would be unsafe.
    first = _page_source(f"See [[{ALPHA}]].\n\n## Claim\n- category: fact\n- id: host\n- as_of: {start}\n\n{old.object.value}")
    monkeypatch.setattr(write, "timestamp", lambda: f"{start}T01:00:00Z")
    write.commit(writer, put(PAGE, first.encode()))
    monkeypatch.setattr(write, "timestamp", lambda: f"{change}T01:00:00Z")

    def record(action, why, **fields):
        first_unit = commands.op_read_memory(served, path=PAGE, units=True)["units"][0]
        kwargs = dict(path=PAGE, unit=first_unit["id"], reason=why, **fields)
        preview = commands.op_observe_memory(
            served, **kwargs, operation="validate" if action == "update" else action,
            validate_only=action != "update",
        )["semantic"]
        commands.op_observe_memory(
            served, operation=action, **kwargs, transition_token=preview["transition_token"],
            relation_disposition="reviewed_none", relation_review_hash=preview["transition_hash"],
            relation_review_reason="The change relates only to the same page.",
        )

    record("update", "Close the previous period.", until=str(change - timedelta(days=1)))
    record(
        "supersede", "The hosting provider changed.",
        content=new.object.value, category="fact", kind="claim", as_of=str(change),
    )
    project(writer, served)
    derivation.drain(served, writer)

    def expected(world, known):
        [active] = [claim for claim in (old, new) if oracle.truth_at(
            claim, oracle.world_cutoff(world), knowledge_week=known,
        ).is_active]
        return active.object.value

    # Vary knowledge at one world day. Inspect the retained bytes without following today's links.
    for known in (4, 9):
        image = _known(served, str(oracle.world_cutoff(known)))
        assert image["status"] == "available", image
        units = semantic_units.parse_semantic_units(image["source"], path=PAGE).units
        assert units[-1].content == expected(8, known)

    # Now hold the current interpretation fixed and vary the world day.
    for world in (3, 8):
        result = commands.op_read_memory(served, path=PAGE, valid_at=str(oracle.world_cutoff(world)))
        assert result["status"] == "available", result
        assert [row["text"] for row in result["units"] if row["interval"] == "applicable"] == [expected(world, 9)]

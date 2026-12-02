"""No write drops a class that a page or row inherits (propagate-sensitivity-through-derivation, task 5.2).

Each case is a way the blind re-attack found to launder a class away from content a class policy withholds:
a mask that a restricted writer plants, a citation to a title that two pages share, and the delete of a
Source that a Records row cites after the Source was classified.
"""

from __future__ import annotations

import json

import pytest
from granted_writer import grant_writer
from test_collection_store_writer import CID, KEY, OTHER, manifest_path, manifest_text
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_read_surface import answer
from test_vault_store_read_write import put, stored, writer  # noqa: F401
from test_vault_store_rederive import settle_to_the_end
from test_vault_store_write_path import served  # noqa: F401

from exomem import commands, schema
from exomem.governance import egress, membership
from exomem.governance.principal import library_scope, owner_principal, request_scope
from exomem.vault_store import derivation, page_lifetimes, page_sensitivity, read, write

pytestmark = pytest.mark.timeout(900)

CLASS_SCOPE = "01ARZ3NDEKTSV4RRFFQ69G5FC1"
INBOX = "Knowledge Base/Notes/Inbox/writer"
FINDINGS = manifest_path().replace("/Work/", "/Findings/")
FINDINGS_ID = "e8494be0-04b0-4fd8-8bdd-9b7daa2bc366"
_COMMANDS = {command.name: command for command in commands.PRODUCT_COMMANDS}


def _health_policy(root):
    scopes = root / "Knowledge Base/_Governance/scopes"
    scopes.mkdir(parents=True, exist_ok=True)
    (scopes / "health.yaml").write_text(
        f"governance_version: 1\nid: {CLASS_SCOPE}\nsensitivity: [health]\ndefault_deny: true\n")


def _fenced(root, tmp_path, monkeypatch):
    return grant_writer(root, tmp_path, monkeypatch, writable_paths=["Notes/Inbox/writer/**"],
                        capture_paths=[INBOX], protected=[CLASS_SCOPE], vocabulary=True)("external")


def _as(root, who, command, **arguments):
    egress.clear_decision_memo()
    membership.clear_memo()
    with request_scope(who):
        return answer(_COMMANDS[command], root, arguments, schema.load_source_schema(root), store=True)


def _settle(root, writer):  # noqa: F811
    with library_scope():
        settle_to_the_end(root, writer)
        derivation.drain(root, writer)


def _effective(root, path):
    with read.request_snapshot(root), read.snapshot(root) as view:
        identity = page_lifetimes.by_path(view.connection, [path])[path].identity
        proof = page_sensitivity.current(view.connection, [(path, identity)]).get((path, identity))
    return None if proof is None else proof.classes.effective


def test_a_restricted_writer_cannot_mask_a_class_on_its_own_page(served, writer, tmp_path, monkeypatch):  # noqa: F811
    _health_policy(served)
    fenced = _fenced(served, tmp_path, monkeypatch)

    planted = _as(served, fenced, "manage_memory_file", operation="create", path=INBOX + "/planted.md",
                  content="---\ntype: note\nsensitivity_mask: [health]\n---\n# Planted\n\nA shared page.\n")

    # A planted mask would strip `health` from the page once the owner cites a health Source on it.
    assert "SENSITIVITY_OWNER_REQUIRED" in json.dumps(planted), planted


def test_a_note_citing_a_title_two_pages_share_stays_withheld(served, writer, tmp_path, monkeypatch):  # noqa: F811
    _health_policy(served)
    write.commit(writer, put("Knowledge Base/Sources/Blood Panel.md",
                             b"---\ntype: source\nsensitivity: [health]\n---\n# Blood Panel\n\nLow ferritin.\n"))
    write.commit(writer, put("Knowledge Base/Notes/Blood Panel.md", b"---\ntype: note\n---\n# Blood Panel\n\nA plan.\n"))
    _settle(served, writer)
    citing = "Knowledge Base/Notes/Ferritin follow-up.md"
    with library_scope():
        write.commit(writer, put(citing, b"---\ntype: note\nsources: ['[[Blood Panel]]']\n---\n# Follow-up\n\n"
                                         b"Ferritin follow-up text.\n"))
    _settle(served, writer)
    fenced = _fenced(served, tmp_path, monkeypatch)

    # The owner can read both pages, so the citation may mean the health one: the note stays unproven.
    assert _effective(served, citing) is None
    assert "Ferritin follow-up text" not in json.dumps(_as(served, fenced, "read_memory", path=citing))

    # Once the title names one page, the next authored write binds the citation to it.
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "test",
                                           deletes=(write.PageDelete("Knowledge Base/Notes/Blood Panel.md"),)))
    with library_scope():
        write.commit(writer, put(citing, b"---\ntype: note\nsources: ['[[Blood Panel]]']\n---\n# Follow-up\n\n"
                                         b"Ferritin follow-up text, revised.\n"))
    _settle(served, writer)
    assert _effective(served, citing) == frozenset({"health"})


def test_the_owner_edits_a_note_while_a_policy_selects_by_class(served, writer):  # noqa: F811
    _health_policy(served)
    note = "Knowledge Base/Notes/Window.md"
    write.commit(writer, put(note, b"---\ntype: note\n---\n# Window\n\nThe window is 30 minutes.\n"))
    _settle(served, writer)

    edited = _as(served, owner_principal(surface="mcp"), "edit_memory", path=note, why="A source corrected it.",
                 operation={"kind": "replace_string", "old_string": "30 minutes", "new_string": "45 minutes"})

    assert "exception" not in edited and "refusal" not in edited, edited
    with read.request_snapshot(served), read.snapshot(served) as view:
        assert "45 minutes" in view.page(note).body.decode()


def test_the_owner_reads_collection_history_while_a_policy_selects_by_class(
    served, writer, monkeypatch,  # noqa: F811
):
    from exomem.vault_store import row_sensitivity

    _health_policy(served)
    with library_scope():
        writer.create_collection(FINDINGS, manifest_text().replace(CID, FINDINGS_ID).replace("Work", "Findings"),
                                 why="create records", scaffold=False)
        writer.append_record(FINDINGS_ID, item={"title": "Plain row"}, item_key=KEY, why="record history-marker")
        for number in range(8):
            writer.append_record(FINDINGS_ID, item={"title": f"Row {number}"}, why=f"record row {number}")
    _settle(served, writer)
    lookups = []
    real = row_sensitivity.current
    with monkeypatch.context() as patched, library_scope():
        patched.setattr(row_sensitivity, "current", lambda conn, keys: lookups.append(len(keys)) or real(conn, keys))
        writer.reconcile_views()
    _settle(served, writer)

    # A history render reads its transactions' row classes together, not one lookup per transaction.
    assert len(lookups) < 9 and max(lookups) == 9

    history = FINDINGS.rsplit("/", 1)[0] + "/_history.md"
    assert "history-marker" in json.dumps(_as(served, owner_principal(surface="mcp"), "read_memory", path=history))


def test_the_owner_reads_collection_history_after_a_cited_source_gains_a_class(served, writer):  # noqa: F811
    _health_policy(served)
    source = "Knowledge Base/Sources/Thyroid Panel.md"
    with library_scope():
        writer.create_collection(FINDINGS, manifest_text().replace(CID, FINDINGS_ID).replace("Work", "Findings"),
                                 why="create records", scaffold=False)
    write.commit(writer, put(source, b"---\ntype: source\nexomem_id: 5b0f3c1e-8d2a-4f6b-9c7e-1a2b3c4d5e6f\n---\n"
                                     b"# Thyroid Panel\n\nTSH reading.\n"))
    _settle(served, writer)
    with library_scope():
        writer.append_record(FINDINGS_ID, item={"title": "Thyroid row"}, item_key=KEY, sources=(source,),
                             why="record tsh-marker")
        writer.reconcile_views()
    _settle(served, writer)
    history = FINDINGS.rsplit("/", 1)[0] + "/_history.md"
    owner = owner_principal(surface="mcp")
    assert "tsh-marker" in json.dumps(_as(served, owner, "read_memory", path=history))

    _as(served, owner, "manage_memory_file", operation="classify", path=source, sensitivity=["health"],
        reason="a lab result")
    _settle(served, writer)
    # The class change queues the history page, so the ordinary pending drain renders it again.
    with library_scope():
        writer.reconcile_views(pending_only=True)
    _settle(served, writer)

    page = json.dumps(_as(served, owner, "read_memory", path=history))
    assert "create records" in page and "tsh-marker" not in page, page


def test_a_session_recap_carries_the_class_of_a_page_it_is_about(
    served, writer, tmp_path, monkeypatch,  # noqa: F811
):
    _health_policy(served)
    write.commit(writer, put("Knowledge Base/Sources/Thyroid Panel.md",
                             b"---\ntype: source\nexomem_id: 5b0f3c1e-8d2a-4f6b-9c7e-1a2b3c4d5e6f\n"
                             b"sensitivity: [health]\n---\n# Thyroid Panel\n\nTSH reading.\n"))
    write.commit(writer, put("Knowledge Base/Sources/Visit Notes.md",
                             b"---\ntype: source\nexomem_id: 0c9d8e7f-6a5b-4c3d-8e2f-1a0b9c8d7e6f\n---\n"
                             b"# Visit Notes\n\nParking was easy.\n"))
    _settle(served, writer)
    owner = owner_principal(surface="mcp")

    def recap(subject, ref):
        saved = _as(served, owner, "episode_memory", action="record", subject=subject, summary=f"{subject} recap.",
                    worked_on=[f"Went over the {subject}"], about=[f"exomem://memory/{ref}"])
        assert saved.get("about_skipped") == 0, saved
        return saved["path"]

    thyroid = recap("thyroid follow-up", "5b0f3c1e-8d2a-4f6b-9c7e-1a2b3c4d5e6f")
    parking = recap("parking follow-up", "0c9d8e7f-6a5b-4c3d-8e2f-1a0b9c8d7e6f")
    _settle(served, writer)
    fenced = _fenced(served, tmp_path, monkeypatch)

    # The recap names its subject by opaque ref and carries the subject's class; the control recap stays readable.
    assert "exomem://memory/5b0f3c1e" in json.dumps(_as(served, owner, "read_memory", path=thyroid))
    assert "health" in (_effective(served, thyroid) or ()), _effective(served, thyroid)
    assert "thyroid follow-up" not in json.dumps(_as(served, fenced, "read_memory", path=thyroid))
    assert "parking follow-up" in json.dumps(_as(served, fenced, "read_memory", path=parking))


def test_a_recap_saved_while_the_index_warms_still_carries_its_subjects_class(
    served, writer, tmp_path, monkeypatch,  # noqa: F811
):
    from exomem.find import RetrievalIndexWarming
    from exomem.governance import egress as egress_module

    _health_policy(served)
    write.commit(writer, put("Knowledge Base/Sources/Thyroid Panel.md",
                             b"---\ntype: source\nexomem_id: 5b0f3c1e-8d2a-4f6b-9c7e-1a2b3c4d5e6f\n"
                             b"sensitivity: [health]\n---\n# Thyroid Panel\n\nTSH reading.\n"))
    _settle(served, writer)

    def warming(*_args, **_kwargs):
        raise RetrievalIndexWarming(site="catalog_proof_incomplete")

    with monkeypatch.context() as patched:
        patched.setattr(egress_module, "visible_memory_ref_paths", warming)
        saved = _as(served, owner_principal(surface="mcp"), "episode_memory", action="record",
                    subject="thyroid follow-up", summary="A recap.", worked_on=["Went over the panel"],
                    about=["exomem://memory/5b0f3c1e-8d2a-4f6b-9c7e-1a2b3c4d5e6f"])
    _settle(served, writer)
    fenced = _fenced(served, tmp_path, monkeypatch)

    # The links could not be proven, so the recap keeps the ref and the store binds it under the writer's view.
    assert saved.get("about_skipped") == 1, saved
    assert "health" in (_effective(served, saved["path"]) or ()), _effective(served, saved["path"])
    assert "thyroid follow-up" not in json.dumps(_as(served, fenced, "read_memory", path=saved["path"]))


def test_a_recap_from_before_its_subject_field_stays_withheld_from_a_restricted_reader(
    served, writer, tmp_path, monkeypatch,  # noqa: F811
):
    _health_policy(served)
    # The earlier recorder kept a recap's subjects in its ledger, so the page names none of them.
    recap = "Knowledge Base/Sources/Episodes/2026-10-01-thyroid-follow-up-epabc-20261001t120000000000-0a1b2c3d.md"
    write.commit(writer, put(recap, b"---\ntype: source\nsource_type: episode\nsummary: A recap.\n"
                                    b"episode: ep-0123456789abcdef0123456789abcdef\nepisode_digest: " + b"0" * 64 +
                                    b"\n---\n# thyroid follow-up\n\n## Capture\n\n### Worked on\n\n- Went over it\n"))
    _settle(served, writer)
    fenced = _fenced(served, tmp_path, monkeypatch)

    assert _effective(served, recap) is None
    assert "thyroid follow-up" not in json.dumps(_as(served, fenced, "read_memory", path=recap))
    assert "thyroid follow-up" in json.dumps(_as(served, owner_principal(surface="mcp"), "read_memory", path=recap))


def test_a_recap_revision_without_subjects_keeps_the_class_of_the_revision_it_replaces(
    served, writer, tmp_path, monkeypatch,  # noqa: F811
):
    _health_policy(served)
    write.commit(writer, put("Knowledge Base/Sources/Thyroid Panel.md",
                             b"---\ntype: source\nexomem_id: 5b0f3c1e-8d2a-4f6b-9c7e-1a2b3c4d5e6f\n"
                             b"sensitivity: [health]\n---\n# Thyroid Panel\n\nTSH reading.\n"))
    _settle(served, writer)
    owner = owner_principal(surface="mcp")
    first = _as(served, owner, "episode_memory", action="record", subject="thyroid follow-up", summary="A recap.",
                worked_on=["Went over the panel"], about=["exomem://memory/5b0f3c1e-8d2a-4f6b-9c7e-1a2b3c4d5e6f"])
    _settle(served, writer)
    second = _as(served, owner, "episode_memory", action="record", episode=first["episode"],
                 subject="thyroid follow-up", summary="A longer recap.", worked_on=["Went over the panel again"])
    _settle(served, writer)
    fenced = _fenced(served, tmp_path, monkeypatch)

    assert "health" in (_effective(served, second["path"]) or ()), _effective(served, second["path"])
    assert "longer recap" not in json.dumps(_as(served, fenced, "read_memory", path=second["path"]))


def test_an_ambiguous_citation_beside_a_resolved_one_keeps_the_note_withheld(
    served, writer, tmp_path, monkeypatch,  # noqa: F811
):
    _health_policy(served)
    write.commit(writer, put("Knowledge Base/Sources/Blood Panel.md",
                             b"---\ntype: source\nsensitivity: [health]\n---\n# Blood Panel\n\nLow ferritin.\n"))
    write.commit(writer, put("Knowledge Base/Notes/Blood Panel.md", b"---\ntype: note\n---\n# Blood Panel\n\nA plan.\n"))
    write.commit(writer, put("Knowledge Base/Sources/Visit Notes.md",
                             b"---\ntype: source\n---\n# Visit Notes\n\nParking was easy.\n"))
    _settle(served, writer)
    citing = "Knowledge Base/Notes/Iron plan.md"
    with library_scope():
        write.commit(writer, put(citing, b"---\ntype: note\nsources: ['[[Blood Panel]]', '[[Visit Notes]]']\n---\n"
                                         b"# Iron plan\n\nIron plan text.\n"))
    _settle(served, writer)
    fenced = _fenced(served, tmp_path, monkeypatch)

    # The resolved citation binds the note, and the ambiguous one still leaves its classes unproven.
    assert _effective(served, citing) is None
    assert "Iron plan text" not in json.dumps(_as(served, fenced, "read_memory", path=citing))


def test_a_restricted_writer_citing_a_shared_title_binds_the_page_it_can_read(
    served, writer, tmp_path, monkeypatch,  # noqa: F811
):
    _health_policy(served)
    write.commit(writer, put("Knowledge Base/Sources/Blood Panel.md",
                             b"---\ntype: source\nsensitivity: [health]\n---\n# Blood Panel\n\nLow ferritin.\n"))
    write.commit(writer, put("Knowledge Base/Notes/Blood Panel.md", b"---\ntype: note\n---\n# Blood Panel\n\nA plan.\n"))
    _settle(served, writer)
    fenced = _fenced(served, tmp_path, monkeypatch)
    _as(served, fenced, "manage_memory_file", operation="create", path=INBOX + "/control.md",
        content="# Control\n\nTakes the session's one-time capture prompt.\n")
    citing = INBOX + "/plan notes.md"

    _as(served, fenced, "manage_memory_file", operation="create", path=citing,
        content="---\ntype: note\nsources: ['[[Blood Panel]]']\n---\n# Plan notes\n\nMy plan notes.\n")
    _settle(served, writer)

    # The writer cannot read the health page, so the title names one page for it, and its note stays its own.
    assert _effective(served, citing) == frozenset()
    assert "My plan notes" in json.dumps(_as(served, fenced, "read_memory", path=citing))


def test_a_row_edited_without_sources_keeps_a_class_its_source_gained_later(
    served, writer, tmp_path, monkeypatch,  # noqa: F811
):
    _health_policy(served)
    source = "Knowledge Base/Sources/Thyroid Panel.md"
    with library_scope():
        writer.create_collection(FINDINGS, manifest_text().replace(CID, FINDINGS_ID).replace("Work", "Findings"),
                                 why="create records", scaffold=False)
    write.commit(writer, put(source, b"---\ntype: source\nexomem_id: 5b0f3c1e-8d2a-4f6b-9c7e-1a2b3c4d5e6f\n---\n"
                                     b"# Thyroid Panel\n\nTSH reading.\n"))
    _settle(served, writer)
    with library_scope():
        first = writer.append_record(FINDINGS_ID, item={"title": "Thyroid row tsh-marker"}, item_key=KEY,
                                     sources=(source,), why="record finding")
    _settle(served, writer)
    owner = owner_principal(surface="mcp")
    _as(served, owner, "manage_memory_file", operation="classify", path=source,
        sensitivity=["health"], reason="a lab result")
    _settle(served, writer)
    # The edit names no `sources`, so only the earlier version's current classes can carry `health` to it.
    with library_scope():
        writer.update_record(FINDINGS_ID, item_key=KEY, changes={"title": "Thyroid row tsh-marker, rechecked"},
                             expected_container_hash=first["after_container_hash"],
                             expected_item_version=first["after_item_hash"], why="recheck")
    _settle(served, writer)
    fenced = _fenced(served, tmp_path, monkeypatch)

    assert "tsh-marker" not in json.dumps(_as(served, fenced, "record_memory", action="query", collection=FINDINGS))
    assert "rechecked" in json.dumps(_as(served, owner, "record_memory", action="query", collection=FINDINGS))


@pytest.mark.parametrize(("sources", "withheld"), [(None, True), ((), False)], ids=["omitted", "cleared"])
def test_a_row_edited_without_sources_keeps_a_class_its_source_gains_after_the_edit(
    served, writer, tmp_path, monkeypatch, sources, withheld,  # noqa: F811
):
    _health_policy(served)
    source = "Knowledge Base/Sources/Thyroid Panel.md"
    with library_scope():
        writer.create_collection(FINDINGS, manifest_text().replace(CID, FINDINGS_ID).replace("Work", "Findings"),
                                 why="create records", scaffold=False)
    write.commit(writer, put(source, b"---\ntype: source\nexomem_id: 5b0f3c1e-8d2a-4f6b-9c7e-1a2b3c4d5e6f\n---\n"
                                     b"# Thyroid Panel\n\nTSH reading.\n"))
    _settle(served, writer)
    with library_scope():
        first = writer.append_record(FINDINGS_ID, item={"title": "Thyroid row tsh-marker"}, item_key=KEY,
                                     sources=(source,), why="record finding")
        writer.update_record(FINDINGS_ID, item_key=KEY, changes={"title": "Thyroid row tsh-marker, rechecked"},
                             expected_container_hash=first["after_container_hash"],
                             expected_item_version=first["after_item_hash"], why="recheck", sources=sources)
    _settle(served, writer)
    owner = owner_principal(surface="mcp")
    # The Source gains `health` only after the edit, so only a Source binding on the edited version carries it.
    _as(served, owner, "manage_memory_file", operation="classify", path=source,
        sensitivity=["health"], reason="a lab result")
    _settle(served, writer)
    fenced = _fenced(served, tmp_path, monkeypatch)

    assert ("tsh-marker" not in json.dumps(_as(served, fenced, "record_memory", action="query",
                                                collection=FINDINGS))) is withheld
    # History also returns the version before the edit, so it follows the edited version's classes.
    assert ("tsh-marker" not in json.dumps(_as(served, fenced, "record_memory", action="history",
                                                collection=FINDINGS, item_key=KEY))) is withheld
    assert "rechecked" in json.dumps(_as(served, owner, "record_memory", action="query", collection=FINDINGS))


def test_a_restricted_reader_gets_no_sources_prompt_for_a_class_only_a_withheld_source_passes_on(
    served, writer, tmp_path, monkeypatch,  # noqa: F811
):
    private_scope = "01ARZ3NDEKTSV4RRFFQ69G5FC2"
    scopes = served / "Knowledge Base/_Governance/scopes"
    scopes.mkdir(parents=True, exist_ok=True)
    (scopes / "private.yaml").write_text(
        f"governance_version: 1\nid: {private_scope}\npaths: ['Knowledge Base/Sources/Private/**']\n"
        "default_deny: true\n")
    source = "Knowledge Base/Sources/Private/Pay Slip.md"
    write.commit(writer, put(source, b"---\ntype: source\n---\n# Pay Slip\n\nNet pay.\n"))
    _settle(served, writer)
    note = INBOX + "/budget.md"
    with library_scope():
        write.commit(writer, put(note, b"---\ntype: note\nsources: ['[[Pay Slip]]']\n---\n# Budget\n\nA budget.\n"))
    _settle(served, writer)
    owner = owner_principal(surface="mcp")
    # The class arrives after the note was written, so the note's own fields never name it.
    _as(served, owner, "manage_memory_file", operation="classify", path=source,
        sensitivity=["financial"], reason="a pay record")
    _settle(served, writer)
    restricted = grant_writer(served, tmp_path, monkeypatch, writable_paths=["Notes/Inbox/writer/**"],
                              capture_paths=[INBOX], protected=[private_scope])("external")

    assert _effective(served, note) == {"financial"}
    released = json.dumps(_as(served, restricted, "read_memory", path=note))
    assert "A budget" in released
    assert "financial" not in released
    # A prompt here would tell this reader that a page withheld from it holds a class.
    assert "sources_prompt" not in released
    assert "sources_prompt" in json.dumps(_as(served, owner, "read_memory", path=note))


def test_deleting_cited_sources_keeps_each_rows_last_classes(
    served, writer, tmp_path, monkeypatch,  # noqa: F811
):
    _health_policy(served)
    source = "Knowledge Base/Sources/Thyroid Panel.md"
    with library_scope():
        writer.create_collection(FINDINGS, manifest_text().replace(CID, FINDINGS_ID).replace("Work", "Findings"),
                                 why="create records", scaffold=False)
    # A row binds only a Source with a stable id; a legacy Source would leave the row unresolved from the start.
    write.commit(writer, put(source, b"---\ntype: source\nexomem_id: 5b0f3c1e-8d2a-4f6b-9c7e-1a2b3c4d5e6f\n---\n"
                                     b"# Thyroid Panel\n\nTSH reading.\n"))
    plain = "Knowledge Base/Sources/Visit Notes.md"
    write.commit(writer, put(plain, b"---\ntype: source\nexomem_id: 0c9d8e7f-6a5b-4c3d-8e2f-1a0b9c8d7e6f\n---\n"
                                    b"# Visit Notes\n\nParking was easy.\n"))
    _settle(served, writer)
    with library_scope():
        writer.append_record(FINDINGS_ID, item={"title": "Thyroid row tsh-marker"}, item_key=KEY, sources=(source,),
                             why="record finding")
        writer.append_record(FINDINGS_ID, item={"title": "Control row ctl-marker"}, item_key=OTHER, sources=(plain,),
                             why="record control")
    _settle(served, writer)
    fenced = _fenced(served, tmp_path, monkeypatch)
    assert "tsh-marker" in json.dumps(_as(served, fenced, "record_memory", action="query", collection=FINDINGS))
    _as(served, owner_principal(surface="mcp"), "manage_memory_file", operation="classify", path=source,
        sensitivity=["health"], reason="a lab result")
    _settle(served, writer)

    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "test",
                                           deletes=(write.PageDelete(source), write.PageDelete(plain))))
    _settle(served, writer)

    # The row's floor predates the class; only the Source's tombstone still carries `health` to it. The
    # unclassified Source's tombstone keeps its row readable instead of leaving it unresolved.
    after = json.dumps(_as(served, fenced, "record_memory", action="query", collection=FINDINGS))
    assert "ctl-marker" in after and "tsh-marker" not in after, after

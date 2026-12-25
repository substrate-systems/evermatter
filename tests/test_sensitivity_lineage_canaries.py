"""Canaries for sensitivity lineage: each fails on the tree before the lineage engine and passes with it.

OpenSpec derive-sensitivity-lineage tasks 2.1 and 6.1. Under a policy whose one scope selects the health class
and withholds it from the external caller, the note "Visit Summary" cites "Clinic Visit". Each route canary runs
twice: `inherited` labels the cited page `Health`, so the note holds the class through one hop only; `unproven`
labels it with a class that no registry names, so the store cannot prove the note's classes. The route must keep
the note from the restricted caller and still hand that caller the unclassified note "Harbour Walk", so a route
that hands over nothing cannot pass. A Records canary does the same with a row that binds a labelled Source.

The module imports no lineage code at module level, so the same file runs on the tree before the engine. The
Records row ticks are its one lineage call. Names, titles and classes are invented.
"""

from __future__ import annotations

import json
from pathlib import PurePosixPath

import pytest
from granted_writer import grant_writer
from test_collection_store_writer import CID, OTHER, manifest_text
from test_deferred_write_advisory import encoder  # noqa: F401
from test_governance_egress import SCOPE_ID
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import build_indexes, migrate_apply, vault  # noqa: F401
from test_vault_store_read_write import rows, stored, stored_body, writer  # noqa: F401
from test_vault_store_readers import EXTERNAL, restrict_external
from test_vault_store_scope_sets import commit
from test_vault_store_write_path import served  # noqa: F401

from evermatter import commands, lexstore, memory_refs
from evermatter import structured_collections as collections
from evermatter.governance import connector_boundary, egress, inspection, policy
from evermatter.governance.principal import OWNER_AUDIENCE, owner_principal, request_scope
from evermatter.record_memory import record_memory
from evermatter.vault_store import derivation, read

pytestmark = pytest.mark.timeout(400)

HEALTH = 'sensitivity: ["health"]'
CLINIC = "Knowledge Base/Notes/Clinic Visit.md"
SUMMARY = "Knowledge Base/Notes/Visit Summary.md"
OPEN = "Knowledge Base/Notes/Harbour Walk.md"
SCAN = "Knowledge Base/Sources/Clinic Scan.md"  # a row's source is a preserved Sources page
SCAN_ID = memory_refs.new_id()
FOLLOW_UP = "33333333-3333-4333-8333-333333333333"
OWNER = owner_principal()

#: The cited page's label in each case: a registered class as a person writes it, or a label no registry names.
LABELS = {"inherited": "sensitivity: [Health]\n", "unproven": "sensitivity: [not-a-registered-class]\n"}


def note(frontmatter: str, body: str = "A note.\n") -> bytes:
    return f"---\n{frontmatter}---\n\n{body}".encode()


def clinic(label: str = "") -> bytes:
    return note(f"title: Clinic Visit\ntype: note\n{label}")


CITING = note('title: Visit Summary\ntype: note\nsources: ["[[Clinic Visit]]"]\n', "The visit went smoothly.\n")
WALK = note("title: Harbour Walk\ntype: note\n", "The walk went smoothly.\n")


def scan(label: str) -> bytes:
    return note(f"title: Clinic Scan\ntype: source\nexomem_id: {SCAN_ID}\n{label}")


def withheld_from_external(root, paths):
    """The paths that the external caller's release decision withholds, read as a request reads them."""
    with request_scope(EXTERNAL), policy.request_policy_snapshot(), read.request_snapshot(root):
        levels = egress.path_levels(root, egress.release_basis(root), list(paths))
    return {path for path, level in levels.items() if level < egress.RELEASE_FLOOR}


def settle_rows(root, bound):
    """Run the store thread's lineage ticks, which derive Records rows, until nothing is due."""
    from evermatter.vault_store import rederive, sensitivity_lineage

    for _ in range(60):
        if sensitivity_lineage.settle(root, bound) != rederive.ADVANCED:
            return
    raise AssertionError("lineage still had work due after 60 ticks")


def fence(root, tmp_path, monkeypatch, folder):
    """The owner through a client that can write `folder` and cannot see the health scope."""
    # Existing notes can carry lineage. The empty inbox can prove the capture namespace's path-only floor.
    inbox = f"Knowledge Base/{folder}/Inbox"
    (root / inbox).mkdir(parents=True, exist_ok=True)
    return grant_writer(root, tmp_path, monkeypatch, writable_paths=[f"{folder}/**"],
                        capture_paths=[inbox], protected=[SCOPE_ID],
                        assign_public_vocabulary=True)(OWNER_AUDIENCE)


# ------------------------------------------------------------------------------------------- task 6.1: routes


@pytest.mark.parametrize("variant", sorted(LABELS))
def test_the_connector_deny_list_keeps_a_note_that_inherits_a_denied_class_from_a_fenced_client(
    stored, writer, tmp_path, monkeypatch, variant,  # noqa: F811
):
    """Defect: the host denies a client the health scope, and the client still reads a note that only cites a
    health page."""
    restrict_external(stored, HEALTH)
    commit(writer, {CLINIC: clinic(LABELS[variant]), SUMMARY: CITING, OPEN: WALK})
    fenced = fence(stored, tmp_path, monkeypatch, "Notes")

    assert not connector_boundary.permits(stored, SUMMARY, fenced)
    assert connector_boundary.permits(stored, OPEN, fenced)


def move_into_inbox(root, path):
    page = PurePosixPath(path)
    return commands.op_move_file(root, path, (page.parent / "Inbox" / page.name).as_posix())


DOORS = {
    "overwrite": lambda root, path: commands.op_create_file(root, path, "Replaced.\n", overwrite=True),
    "move": move_into_inbox,
    "trash": lambda root, path: commands.op_delete(root, path, confirm=True),
}


@pytest.mark.parametrize("door", sorted(DOORS))
@pytest.mark.parametrize("variant", sorted(LABELS))
def test_a_confined_writer_cannot_overwrite_move_or_trash_a_note_that_inherits_a_denied_class(
    served, writer, tmp_path, monkeypatch, variant, door,  # noqa: F811
):
    """Defect: a client that may write the Notes tree overwrites, moves or trashes a note that holds the health
    class only through what it cites, as if the note held nothing but the Notes scope."""
    restrict_external(served, HEALTH)
    commit(writer, {CLINIC: clinic(LABELS[variant]), SUMMARY: CITING, OPEN: WALK})
    if door == "overwrite":
        from evermatter.vault_store import projector

        # The existing overwrite path checks the file view before opening the stored page.
        projector.Projector(served, run=lambda step: step(writer)).run_pass()
    fenced = fence(served, tmp_path, monkeypatch, "Notes")

    with request_scope(fenced):
        with pytest.raises(ValueError, match="WRITE_REFUSED: target is unavailable"):
            DOORS[door](served, SUMMARY)
        DOORS[door](served, OPEN)  # the same door admits a note that the client may write

    assert stored_body(served, SUMMARY) == CITING


def test_a_confined_writer_cannot_trash_an_inbox_note_after_its_source_gains_a_class(
    served, writer, tmp_path, monkeypatch,  # noqa: F811
):
    """The inbox's path allowance can outlive a class inherited after capture."""
    inbox_note = "Knowledge Base/Notes/Inbox/Visit Summary.md"
    restrict_external(served, HEALTH)
    commit(writer, {CLINIC: clinic(), inbox_note: CITING})
    fenced = fence(served, tmp_path, monkeypatch, "Notes")
    with request_scope(fenced):
        assert connector_boundary.permits(served, inbox_note, fenced)

    commit(writer, {CLINIC: clinic(LABELS["inherited"])})
    with request_scope(fenced), pytest.raises(ValueError, match="WRITE_REFUSED: target is unavailable"):
        commands.op_delete(served, inbox_note, confirm=True)

    assert stored_body(served, inbox_note) == CITING


@pytest.mark.parametrize("variant", sorted(LABELS))
def test_a_records_aggregate_leaves_out_a_row_that_binds_a_withheld_source(served, writer, variant):  # noqa: F811
    """Defect: a count or a distinct-value aggregate shows the restricted caller a row whose source is withheld."""
    restrict_external(served, HEALTH)
    commit(writer, {SCAN: scan(LABELS[variant])})
    with request_scope(OWNER):  # the owner writes; a write outside a request is the filtered floor's
        writer.append_record(CID, item={"title": "Clinic follow-up"}, item_key=FOLLOW_UP, sources=(SCAN,),
                             why="capture")
    settle_rows(served, writer)

    with request_scope(OWNER):
        everything = record_memory(served, "query", collection=CID, aggregate="distinct:title")["aggregate"]
    with request_scope(EXTERNAL):
        released = record_memory(served, "query", collection=CID, aggregate="distinct:title")["aggregate"]

    assert "Clinic follow-up" in json.dumps(everything)
    assert "Clinic follow-up" not in json.dumps(released)
    assert released != everything and json.dumps(released) != json.dumps({}), "the caller reads the other rows"


def test_a_class_policy_decides_a_summary_once_for_each_kind_of_row(served, writer, monkeypatch):  # noqa: F811
    """Defect: under a class policy, a Records query decides each row several times and visits it twice, so a large
    summary collection times out for a restricted caller and exceeds the visit limit for its owner."""
    from test_collection_store_summary import sqlite_text

    from evermatter.collection_store import governance
    from evermatter.query_engine import runtime

    restrict_external(served, HEALTH)
    walk = "Knowledge Base/Sources/Harbour Scan.md"
    commit(writer, {SCAN: scan(LABELS["inherited"]),
                    walk: note(f"title: Harbour Scan\ntype: source\nexomem_id: {memory_refs.new_id()}\n")})
    with request_scope(OWNER):
        summary = "7d3f0c52-1b7e-4c7a-9a55-2f6f3f1f0a11"
        text = sqlite_text(manifest_text()).replace(CID, summary).replace("title: Work", "title: Clinic Log")
        writer.create_collection("Knowledge Base/Records/Clinic Log/_collection.md", text, why="log", scaffold=False)
        after = writer.inspect_collection(summary)["lifecycle_guards"]["expected_container_hash"]
        for source, titles in ((SCAN, ("Withheld 0", "Withheld 1")), (walk, [f"Open {n}" for n in range(6)])):
            after = writer.bulk_upsert_records(
                summary, rows=[{"item": {"title": title, "count": n}} for n, title in enumerate(titles)],
                why="capture", source=source, expected_container_hash=after,
            )["after_container_hash"]
    settle_rows(served, writer)
    decided = []
    decide = governance.OperationAuthorization.decision
    monkeypatch.setattr(governance.OperationAuthorization, "decision", lambda self, subject, **options: (
        decided.append(subject) if subject.basis.domain == "row" else None, decide(self, subject, **options))[1])
    monkeypatch.setitem(runtime.PROFILES["records"], "max_row_visits", 8)  # the collection's own rows

    answers = {}
    for name, caller in (("owner", OWNER), ("external", EXTERNAL)):
        decided.clear()
        with request_scope(caller):
            found = record_memory(served, "query", collection=summary, columns=["title"], limit=8)
        answers[name] = sorted(row["title"] for row in found["rows"])
        assert len({subject.row_id for subject in decided}) <= 2, "the rows are of two kinds"
    assert answers["external"] == [f"Open {n}" for n in range(6)]
    assert answers["owner"] == [*answers["external"], "Withheld 0", "Withheld 1"]


@pytest.mark.parametrize("variant", sorted(LABELS))
def test_the_collection_history_page_names_no_row_that_binds_a_withheld_source(
    served, writer, monkeypatch, variant,  # noqa: F811
):
    """Defect: the history page that every reader of the collection reads lists the version of a row whose
    source is withheld from one of them."""
    from evermatter.collection_store import governance, history

    restrict_external(served, HEALTH)
    commit(writer, {SCAN: scan("")})
    with request_scope(OWNER):
        writer.append_record(CID, item={"title": "Clinic follow-up"}, item_key=FOLLOW_UP, sources=(SCAN,),
                             why="capture")
        writer.append_record(CID, item={"title": "Harbour follow-up"}, item_key=OTHER, why="capture")
    settle_rows(served, writer)

    manifest = writer._projection_manifest(CID)
    cache = governance.ReleaseCache(writer.connection)

    def render():
        return history.render_page(writer.connection, served, manifest, history.main_path(manifest), cache=cache)[1]

    before = render()
    assert FOLLOW_UP in before and OTHER in before
    with monkeypatch.context() as waiting:
        waiting.setattr(derivation, "committed", lambda *_arguments: None)
        commit(writer, {SCAN: scan(LABELS[variant])})
        pending = render()
    assert FOLLOW_UP not in pending and OTHER in pending

    derivation.drain(served, writer)
    settle_rows(served, writer)
    after = render()
    assert FOLLOW_UP not in after and OTHER in after


@pytest.mark.parametrize("variant", sorted(LABELS))
def test_a_kept_admission_withholds_a_note_whose_cited_page_gained_a_class(
    served, writer, monkeypatch, variant,  # noqa: F811
):
    """Defect: the admission memo keeps the note's verdict because the note's bytes did not move, though the page
    it cites now holds a class."""
    restrict_external(served, HEALTH)
    commit(writer, {CLINIC: clinic(), SUMMARY: CITING, OPEN: WALK})

    def admit():
        with request_scope(EXTERNAL):
            return egress.admitted(egress.restricted_release_filter(served), [SUMMARY, OPEN], kept=True)

    assert admit() == {SUMMARY, OPEN}  # the memo now holds both verdicts
    with monkeypatch.context() as waiting:
        waiting.setattr(derivation, "committed", lambda *_arguments: None)
        commit(writer, {CLINIC: clinic(LABELS[variant])})
        assert withheld_from_external(served, [SUMMARY, OPEN]) == {SUMMARY}
        assert admit() == {OPEN}
    derivation.drain(served, writer)

    assert admit() == {OPEN}


@pytest.mark.parametrize("variant", sorted(LABELS))
def test_a_published_search_verdict_withholds_a_note_whose_cited_page_gained_a_class(
    stored, writer, tmp_path, monkeypatch, variant,  # noqa: F811
):
    """Defect: the catalogue keeps a fenced client's search verdict for the note, whose row did not change, after
    the page that the note cites gained a class that the host denies the client."""
    from evermatter.vault_store import governed_views

    restrict_external(stored, HEALTH)
    commit(writer, {CLINIC: clinic(), SUMMARY: CITING, OPEN: WALK})
    fenced = fence(stored, tmp_path, monkeypatch, "Notes")
    # After an upgrade, until the store writes its admission rows, a search takes no store cut: the catalogue's
    # published verdicts decide its candidates.
    monkeypatch.setattr(governed_views, "admission_rows_behind", lambda conn: True)
    answers = []
    published = lexstore.LexicalStore.published_admitted_paths

    def recording(self, *arguments, **keywords):
        answers.append(answer := published(self, *arguments, **keywords))
        return answer

    monkeypatch.setattr(lexstore.LexicalStore, "published_admitted_paths", recording)

    def search():
        with request_scope(fenced):
            hits = commands.op_find(stored, query="smoothly", mode="keyword", scope="kb-only", graph=False, limit=50)
        return {hit["path"] for hit in hits}

    assert search() >= {SUMMARY, OPEN}
    commit(writer, {CLINIC: clinic(LABELS[variant])})
    answers.clear()
    found = search()

    assert OPEN in found
    assert SUMMARY not in found
    verdicts = [answer for answer in answers if answer is not None]
    assert verdicts, "the published verdicts must answer, or this proves nothing"
    assert all(OPEN in answer and SUMMARY not in answer for answer in verdicts)


@pytest.mark.parametrize("variant", sorted(LABELS))
def test_a_write_advisory_names_no_counterpart_that_cites_a_withheld_page(
    stored, writer, encoder, monkeypatch, variant,  # noqa: F811
):
    """Defect: a deferred write advisory hands the restricted caller a near-duplicate that only cites a health
    page."""
    from test_deferred_write_advisory import _prepare_custody, _run, _wire_candidates

    from evermatter import corpus_aware, deferred_write_advisory, derived_receipts
    from evermatter.vault_store import projector

    target = "Knowledge Base/Notes/Visit Draft.md"
    draft = note("title: Visit Draft\ntype: note\n", "The draft went smoothly.\n")
    restrict_external(stored, HEALTH)
    commit(writer, {CLINIC: clinic(LABELS[variant]), SUMMARY: CITING, OPEN: WALK, target: draft})
    # The advisory worker reads projected endpoints before release checks the stored classes.
    projector.Projector(stored, run=lambda step: step(writer)).run_pass()
    _wire_candidates(monkeypatch, [corpus_aware.DupCandidate(path=SUMMARY, title="Visit Summary", cosine=0.95),
                                   corpus_aware.DupCandidate(path=OPEN, title="Harbour Walk", cosine=0.93)])
    receipt, _ = _prepare_custody(stored, batch_id="b-lineage", target_rel=target)
    assert _run(stored)[0].outcome == "published"
    ref = derived_receipts.advisory_result_ref(stored, receipt)

    with request_scope(EXTERNAL):
        result = deferred_write_advisory.resolve_result(stored, ref)

    assert result["status"] == "ready", result
    assert SUMMARY not in json.dumps(result)
    assert OPEN in json.dumps(result)


@pytest.mark.parametrize("variant", sorted(LABELS))
def test_explain_answers_a_note_that_cites_a_withheld_page_as_a_missing_one(stored, writer, variant):  # noqa: F811
    """Defect: `explain` tells the restricted caller that the note exists and what ceiling it holds."""
    restrict_external(stored, HEALTH)
    commit(writer, {CLINIC: clinic(LABELS[variant]), SUMMARY: CITING, OPEN: WALK})

    with pytest.raises(inspection.InspectionError) as withheld:
        inspection.inspect_operation(stored, "explain", principal=EXTERNAL, audience="external", path=SUMMARY)
    released = inspection.inspect_operation(stored, "explain", principal=EXTERNAL, audience="external", path=OPEN)

    assert withheld.value.code == "INVALID_INSPECTION_PATH"
    assert released["effective_ceiling"] == egress.LEVEL_FULL


@pytest.mark.parametrize("variant", sorted(LABELS))
def test_an_owner_simulation_counts_a_note_that_cites_a_withheld_page_as_withheld(stored, writer, variant):  # noqa: F811
    """Defect: the owner simulates the external audience and is told the note reaches it."""
    restrict_external(stored, HEALTH)
    commit(writer, {CLINIC: clinic(LABELS[variant]), SUMMARY: CITING, OPEN: WALK})

    with request_scope(OWNER):
        simulated = inspection.inspect_operation(stored, "simulate", audience="external", paths=[SUMMARY, OPEN])

    assert (simulated["withheld_count"], simulated["released_count"]) == (1, 1)


@pytest.mark.parametrize("variant", sorted(LABELS))
def test_a_video_whose_source_page_cites_a_withheld_page_neither_downloads_nor_yields_frames(
    stored, writer, variant,  # noqa: F811
):
    """Defect: the recording behind a Source page that cites a health page downloads, or hands over frames, to a
    caller from whom the Source page is withheld."""
    video = "Knowledge Base/Evidence/Video/clinic.mp4"
    walk = "Knowledge Base/Evidence/Video/harbour.mp4"
    frame = f"{video}.frames/scene-001.jpg.md"
    restrict_external(stored, HEALTH)
    for path in (video, walk):
        (stored / path).parent.mkdir(parents=True, exist_ok=True)
        (stored / path).write_bytes(b"\x00\x00\x00\x18ftypmp42")
    commit(writer, {
        CLINIC: clinic(LABELS[variant]),
        f"{video}.md": note('title: Clinic Recording\ntype: source\nsources: ["[[Clinic Visit]]"]\n'),
        f"{walk}.md": note("title: Harbour Recording\ntype: source\n"),
        frame: note(f"title: Frame\ntype: source\nparent_media: {video}\n"),
    })

    for allows in (egress.release_allows_download, egress.release_allows_frames):
        assert not allows(stored, video, principal=EXTERNAL), allows.__name__
        assert allows(stored, walk, principal=EXTERNAL), allows.__name__
    assert withheld_from_external(stored, [frame, f"{walk}.md"]) == {frame}


# --------------------------------------------------------------------------------------- task 2.1: claim forms


def test_a_store_held_relationship_gives_its_page_the_class_of_the_page_it_cites(served, writer):  # noqa: F811
    """Defect: a relationship that an assessment stores beside the page, not in its bytes, carries no class."""
    from evermatter import observe_memory, semantic_index

    # An insight lives in a folder of the Notes tree.
    cited_path = "Knowledge Base/Notes/Insights/Clinic Visit.md"
    claim_path = "Knowledge Base/Notes/Insights/Visit Summary.md"
    restrict_external(served, HEALTH)
    commit(writer, {
        cited_path: note("title: Clinic Visit\ntype: insight\nstatus: active\n"
                         "exomem_id: 6b0d5a52-1c1e-4c43-9a51-3f1f0c9b7a10\nsensitivity: [Health]\n",
                         "# Clinic\n\n- [rule] Rest the knee for a week.\n"),
        claim_path: note("title: Visit Summary\ntype: insight\nstatus: active\n"
                         "exomem_id: 0f6f2b4e-8d0a-4f43-b1d2-5c2e7a9d3e21\n",
                         "# Summary\n\n## Claim\n- category: rule\n- id: rest\n\nRest before walking again.\n"),
        OPEN: WALK,
    })
    cited = semantic_index.selected_parent_index_state(served, cited_path).document.units[0]
    claim = semantic_index.selected_parent_index_state(served, claim_path).document.units[0]
    assert withheld_from_external(served, [claim_path, OPEN]) == set()

    with request_scope(OWNER):
        commands.op_observe_memory(
            served, path=claim_path, operation="assess", unit=observe_memory.unit_id(claim),
            relations=[{"kind": "cites", "target": f"[[Clinic Visit#{cited.unit_ref.partition('#')[2]}]]"}],
            reason="Record where the claim comes from.",
        )

    assert withheld_from_external(served, [claim_path, OPEN]) == {claim_path}


def test_a_one_line_observation_that_cites_a_labelled_source_gives_its_page_the_class_at_that_save(
    served, writer,  # noqa: F811
):
    """A one-line observation in a store vault lifts the Source it cites to the page's `sources`, so the page holds
    that Source's class from the same save on, as a page that names the Source in its bytes does."""
    claim_path = "Knowledge Base/Notes/Insights/Visit Summary.md"
    restrict_external(served, HEALTH)
    commit(writer, {
        SCAN: scan("sensitivity: [Health]\ningested_into: []\n"),
        claim_path: note("title: Visit Summary\ntype: insight\nstatus: active\n"
                         "exomem_id: 0f6f2b4e-8d0a-4f43-b1d2-5c2e7a9d3e22\n", "# Summary\n\nThe visit went smoothly.\n"),
        OPEN: WALK,
    })
    assert withheld_from_external(served, [claim_path, OPEN]) == set()

    observation = dict(
        path=claim_path, category="finding", content="The scan shows a healed knee.",
        relations=[{"kind": "derived_from", "target": f"[[{SCAN.removesuffix('.md')}]]"}],
    )
    with request_scope(OWNER):
        # A cited Source is no link to another note, so the page states why it stands alone.
        semantic = commands.op_observe_memory(served, **observation, operation="validate")["semantic"]
        saved = commands.op_observe_memory(
            served, **observation, operation="add", transition_token=semantic["transition_token"],
            relation_disposition="reviewed_none", relation_review_hash=semantic["transition_hash"],
            relation_review_reason="A standalone reading of the scan.",
        )

    assert saved["mutated"] and saved["relations_cited"], saved
    assert withheld_from_external(served, [claim_path, OPEN]) == {claim_path}


@pytest.mark.parametrize("citation", ["row ref", "view page"])
def test_a_note_that_cites_a_row_holds_the_class_of_the_source_the_row_binds(served, writer, citation):  # noqa: F811
    """Defect: a note that cites a Records row, by its ref or by its view page, escapes the class that the row
    holds from its source."""
    restrict_external(served, HEALTH)
    commit(writer, {SCAN: scan("sensitivity: [Health]\n")})
    with request_scope(OWNER):
        writer.append_record(CID, item={"title": "Clinic follow-up"}, item_key=FOLLOW_UP, sources=(SCAN,),
                             why="capture")
    settle_rows(served, writer)
    [(view,)] = rows(served, "SELECT view_path FROM item_rows WHERE item_key = ?", FOLLOW_UP)
    cited = collections.record_ref(CID, FOLLOW_UP) if citation == "row ref" else f"[[{view.removesuffix('.md')}]]"
    commit(writer, {SUMMARY: note(f'title: Visit Summary\ntype: note\nsources: ["{cited}"]\n'), OPEN: WALK})

    assert withheld_from_external(served, [SUMMARY, OPEN]) == {SUMMARY}


VISITS = "5c3f8e7a-2b1d-4e6f-9a8b-7c6d5e4f3a2b"


def released_visits(served, writer, clinic_page, declaration, clinic_link, walk_link, encoding="json-v1"):  # noqa: F811
    """What the external caller's Records query releases of two rows whose `about` link names the clinic page or
    the walk."""
    text = manifest_text().replace(CID, VISITS).replace("title: Work", "title: Visits").replace(
        "    count: {type: integer}\n", f"    count: {{type: integer}}\n    about: {declaration}\n")
    restrict_external(served, HEALTH)
    commit(writer, {CLINIC: clinic_page, OPEN: WALK})
    with request_scope(OWNER):
        writer.create_collection("Knowledge Base/Records/Visits/_collection.md", text, why="track visits",
                                 scaffold=False)
        if encoding != "json-v1":
            assert writer.migrate_typed_encoding(VISITS, encoding=encoding) == "ready"
        writer.append_record(VISITS, item={"title": "Knee check", "about": clinic_link}, item_key=FOLLOW_UP,
                             why="capture")
        writer.append_record(VISITS, item={"title": "Harbour check", "about": walk_link}, item_key=OTHER,
                             why="capture")
    settle_rows(served, writer)
    with request_scope(EXTERNAL):
        return json.dumps(record_memory(served, "query", collection=VISITS))


@pytest.mark.parametrize(("shape", "encoding"), [
    ("link", "json-v1"), ("array", "json-v1"), ("array", "typed-v2"),
])
def test_a_row_whose_link_field_names_a_labelled_page_by_title_holds_its_class(
    served, writer, shape, encoding,  # noqa: F811
):
    """Records queries withhold the whole row when a declared link names a restricted title."""
    field = "{type: link, relation: cites}"
    declaration = f"{{type: array, items: {field}}}" if shape == "array" else field
    clinic_link = ["[[Clinic Visit]]"] if shape == "array" else "[[Clinic Visit]]"
    walk_link = ["[[Harbour Walk]]"] if shape == "array" else "[[Harbour Walk]]"
    released = released_visits(served, writer, clinic("sensitivity: [Health]\n"), declaration, clinic_link,
                               walk_link, encoding)

    assert "Knee check" not in released
    assert "Harbour check" in released


def test_a_row_whose_link_field_names_a_unit_of_a_labelled_page_holds_its_class(served, writer):  # noqa: F811
    """Defect: a link value that names a unit of a labelled page through the page's ref names nothing, so the row
    escapes the class that the page holds."""
    identity = memory_refs.new_id()
    unit = f"{memory_refs.memory_ref(identity)}#unit-{'ab' * 32}"
    released = released_visits(
        served, writer, clinic(f"sensitivity: [Health]\nexomem_id: {identity}\n"),
        "{type: link, relation: cites}", unit, "[[Harbour Walk]]",
    )

    assert "Knee check" not in released
    assert "Harbour check" in released


@pytest.mark.parametrize("encoding", ["json-v1", "typed-v2"])
def test_a_pending_symmetric_record_link_withholds_its_new_target(vault, encoding):  # noqa: F811
    import yaml

    from evermatter import relation_registry
    from evermatter.collection_store import connection
    from evermatter.collection_store.writer import CollectionWriter
    from evermatter.vocabulary import registry as vocabulary_registry

    current = vocabulary_registry.load(relation_registry.SPEC, vault)
    proposal = yaml.safe_load(current.overlay_text) if current.overlay_text is not None else {"schema_version": 1}
    proposal.setdefault("extensions", {})["vault.record_duplicate"] = {
        "parent": "duplicates", "description": "Names a duplicate from a Records link",
        "direction": "symmetric", "origins": ["collection_link"],
    }
    relation_registry.save_registry(vault, proposal, expected_hash=current.content_hash)
    assert migrate_apply(vault) == 0
    text = manifest_text().replace(CID, VISITS).replace("title: Work", "title: Visits").replace(
        "    count: {type: integer}\n",
        "    count: {type: integer}\n    related: {type: link, relation: vault.record_duplicate}\n",
    )
    restrict_external(vault, HEALTH)
    with connection.open_writer(connection.store_path(vault), lease_check=lambda: True) as handle:
        bound = CollectionWriter(vault, handle)
        commit(bound, {SCAN: scan("sensitivity: [Health]\n"), CLINIC: clinic(), SUMMARY: CITING, OPEN: WALK})
        with request_scope(OWNER):
            bound.create_collection("Knowledge Base/Records/Visits/_collection.md", text, why="track visits",
                                    scaffold=False)
            if encoding != "json-v1":
                assert bound.migrate_typed_encoding(VISITS, encoding=encoding) == "ready"
        settle_rows(vault, bound)
        assert withheld_from_external(vault, [CLINIC, SUMMARY, OPEN]) == set()

        with request_scope(OWNER):
            bound.append_record(VISITS, item={"title": "Knee check", "related": "[[Clinic Visit]]"}, item_key=FOLLOW_UP,
                                sources=(SCAN,), why="capture")

        assert withheld_from_external(vault, [CLINIC, SUMMARY, OPEN]) == {CLINIC, SUMMARY}
        settle_rows(vault, bound)
        assert withheld_from_external(vault, [CLINIC, SUMMARY, OPEN]) == {CLINIC, SUMMARY}


@pytest.mark.parametrize("label", ("null", '["!"]'))
def test_an_unreadable_explicit_label_withholds_its_page_and_its_citer(served, writer, label):  # noqa: F811
    restrict_external(served, HEALTH)
    commit(writer, {CLINIC: clinic(f"sensitivity: {label}\n"), SUMMARY: CITING, OPEN: WALK})

    assert withheld_from_external(served, [CLINIC, SUMMARY, OPEN]) == {CLINIC, SUMMARY}


def test_a_binary_citation_inherits_from_the_page_that_embeds_it(served, writer, monkeypatch):  # noqa: F811
    import hashlib

    from evermatter.vault_store import sensitivity_lineage, write

    binary = "Knowledge Base/Notes/chart.png"
    raw = b"fixture image"
    path = served / binary
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "record chart",
        binaries=(write.BinaryRecord(binary, hashlib.sha256(raw).hexdigest(), len(raw)),),
    ))
    restrict_external(served, HEALTH)
    commit(writer, {
        CLINIC: clinic("sensitivity: [Health]\n"),
        SUMMARY: note(f'title: Visit Summary\ntype: note\nsources: ["[[{binary}]]"]\n'),
        OPEN: WALK,
    })
    settle_rows(served, writer)
    assert withheld_from_external(served, [SUMMARY, OPEN]) == set()

    with monkeypatch.context() as waiting:
        waiting.setattr(derivation, "committed", lambda *_arguments: None)
        commit(writer, {CLINIC: note("title: Clinic Visit\ntype: note\nsensitivity: [Health]\n", f"![[{binary}]]\n")})
        assert withheld_from_external(served, [SUMMARY, OPEN]) == {SUMMARY}
    derivation.drain(served, writer)
    settle_rows(served, writer)

    assert sensitivity_lineage.file_classes(served, binary) == ("health",)
    assert withheld_from_external(served, [SUMMARY, OPEN]) == {SUMMARY}
    assert sensitivity_lineage.compare_with_fresh(served)["missing_count"] == 0

    commit(writer, {CLINIC: clinic("sensitivity: [Health]\n")})
    settle_rows(served, writer)
    assert sensitivity_lineage.file_classes(served, binary) == ()
    assert withheld_from_external(served, [SUMMARY, OPEN]) == set()

    with monkeypatch.context() as waiting:
        waiting.setattr(derivation, "committed", lambda *_arguments: None)
        commit(writer, {binary + ".md": note("title: Chart Source\ntype: source\nsensitivity: [Health]\n")})
        assert withheld_from_external(served, [SUMMARY, OPEN]) == {SUMMARY}
    derivation.drain(served, writer)
    settle_rows(served, writer)
    assert sensitivity_lineage.file_classes(served, binary) == ("health",)
    assert withheld_from_external(served, [SUMMARY, OPEN]) == {SUMMARY}


def test_a_trash_and_a_recovery_in_one_derivation_batch_keep_the_citer_classified(served, writer, monkeypatch):  # noqa: F811
    """Defect: one derivation batch that sees the cited page leave for the trash and come back drops the class of
    the note that cites it. No policy covers the page while it leaves and comes back, so its deletion is not
    governed and the recovery goes ahead inside the held batch; the policy that reads the class comes after."""
    commit(writer, {CLINIC: clinic("sensitivity: [Health]\n"), SUMMARY: CITING, OPEN: WALK})

    with monkeypatch.context() as waiting:
        waiting.setattr(derivation, "committed", lambda *_arguments: None)  # both commits wait for one batch
        with request_scope(OWNER):
            trashed = commands.op_delete(served, CLINIC, confirm=True, force_orphan=True)
            commands.op_recover_from_trash(served, trashed["trash_path"])
    derivation.drain(served, writer)
    restrict_external(served, HEALTH)

    assert stored_body(served, CLINIC) == clinic("sensitivity: [Health]\n")
    assert withheld_from_external(served, [CLINIC, SUMMARY, OPEN]) == {CLINIC, SUMMARY}


def test_a_governed_recovery_after_its_deletion_settles_keeps_the_citer_classified(served, writer, monkeypatch):  # noqa: F811
    """A governed recovery is refused while its deletion's derived rows still wait in the batch, so the page leaves
    and comes back in two batches. The retry after the batch must keep the class of the note that cites it."""
    restrict_external(served, HEALTH)
    commit(writer, {CLINIC: clinic("sensitivity: [Health]\n"), SUMMARY: CITING, OPEN: WALK})

    with monkeypatch.context() as waiting:
        waiting.setattr(derivation, "committed", lambda *_arguments: None)  # the deletion waits in the batch
        with request_scope(OWNER):
            trashed = commands.op_delete(served, CLINIC, confirm=True, force_orphan=True)
            with pytest.raises(ValueError, match="GOVERNED_DELETION_PENDING"):
                commands.op_recover_from_trash(served, trashed["trash_path"])
    derivation.drain(served, writer)
    with request_scope(OWNER):
        commands.op_recover_from_trash(served, trashed["trash_path"])
    derivation.drain(served, writer)

    assert stored_body(served, CLINIC) == clinic("sensitivity: [Health]\n")
    assert withheld_from_external(served, [CLINIC, SUMMARY, OPEN]) == {CLINIC, SUMMARY}


def test_a_view_write_on_a_vault_with_a_class_scope_is_judged_by_its_own_bytes(stored):  # noqa: F811
    """Defect: on a vault whose policy holds a class scope, every write under a read view was refused as outside
    the view. The view check read the proposed bytes' classes from stored lineage, which new bytes do not have."""
    from evermatter.cli_ops import OpError

    restrict_external(stored, HEALTH)
    (policy.governance_root(stored) / "scopes" / "memory.yaml").write_text(
        'governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FB2\nname: Memory\npaths: ["Notes/**"]\n'
        "serves_view: owner_memory\n", encoding="utf-8",
    )
    inside, outside = "Knowledge Base/Notes/Tide Table.md", "Knowledge Base/Entities/Concepts/Tide Table.md"

    with request_scope(OWNER.with_read_view("owner_memory")):
        connector_boundary.require_in_view(stored, inside, content=note("title: Tide Table\ntype: note\n"))
        with pytest.raises(OpError) as refused:
            connector_boundary.require_in_view(stored, outside, content=note("title: Tide Table\ntype: note\n"))
    assert refused.value.code == "READ_VIEW_WRITE_OUTSIDE"

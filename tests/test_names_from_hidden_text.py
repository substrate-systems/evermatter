"""No file name is made from a text in which the caller reads the marker (OpenSpec gate-withheld-links-in-restricted-reads).

A file name is plain text that every answer about the page repeats. `test_root_unique_names.py` covers renames, created
pages and the plan of an import; this file covers collection rows, stored proposals and the ways to continue a run.
"""

from __future__ import annotations

import ast
import datetime as dt
import json
import re
import sys
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

import pytest
from _hidden_by import hidden_by as hidden_by
from test_adoption_proposals import (
    _applied_run,
    _imported_paths,
    _legacy_vault,
    _submit_compilation,
)
from test_area_folders import _save_note_type
from test_artifact_census_publication import _withhold_from_external
from test_collection_store_structured_files import _apply as _apply_filenames
from test_collection_store_structured_files import _drifted, _views
from test_collection_store_writer import CID, KEY, OTHER, create, manifest_path, manifest_text
from test_collection_store_writer import store as store
from test_root_unique_names import (
    ADOPTION_DAY,
    LINKED_TITLE,
    MAINTAIN,
    RESTRICTED_WRITER,
    UNIT,
    _apply,
    _apply_journal,
    _plan_journal,
    _relocation,
    _retitled,
    _write,
)
from test_root_unique_names import journal_vault as journal_vault
from test_root_unique_names import root_vault as root_vault
from test_structured_file_migration import FIRST_ID, _seed, _update_title

from evermatter import (
    access,
    adoption_plan,
    adoption_proposals,
    adoption_run,
    attention,
    curation,
    due_state,
    find,
    note,
    note_types,
    records,
    relocate,
    structured_files,
    vault,
    writer_lease,
)
from evermatter import structured_collections as collections
from evermatter.cli_ops import OpError
from evermatter.collection_store import bulk_inputs
from evermatter.governance import egress
from evermatter.governance.principal import library_scope, request_scope

HIDDEN = "Insights/Harbour budget.md"


def test_a_restricted_caller_renames_no_store_row_whose_name_field_hides_something(store) -> None:
    _drifted(store, [(KEY, LINKED_TITLE, ""), (OTHER, "Write the runbook", "")])
    owners = store.preview_filenames(CID)
    before = _views(store)
    _withhold_from_external(store.root, HIDDEN)

    with request_scope(RESTRICTED_WRITER):
        planned = store.preview_filenames(CID)
        with pytest.raises(collections.CollectionError) as refused:
            _apply_filenames(store, planned)
        with pytest.raises(collections.CollectionError):
            _apply_filenames(store, owners)
    assert [blocker["code"] for blocker in planned["blockers"]] == [collections.HIDDEN_NAME]
    assert [move["item_key"] for move in planned["moves"]] == [OTHER]
    assert "arbour" not in str(planned) and "arbour" not in str(refused.value)
    assert _views(store) == before
    assert _apply_filenames(store, owners)["outcome"] == "committed"


def test_a_restricted_caller_still_renames_store_rows_that_they_read_whole(store) -> None:
    _drifted(store, [(KEY, "Ship the importer", "")])
    _withhold_from_external(store.root, HIDDEN)

    with request_scope(RESTRICTED_WRITER):
        assert _apply_filenames(store, store.preview_filenames(CID))["outcome"] == "committed"


def test_a_restricted_caller_renames_no_file_row_whose_name_field_hides_something(tmp_path: Path) -> None:
    collection, _first, _second = _seed(tmp_path)
    _update_title(tmp_path, collection, FIRST_ID, LINKED_TITLE)
    owners = structured_files.preview(tmp_path, collection)
    assert owners["blockers"] == [] and "Harbour" in str(owners["moves"])
    _withhold_from_external(tmp_path, HIDDEN)

    with request_scope(RESTRICTED_WRITER):
        planned = structured_files.preview(tmp_path, collection)
    assert [blocker["code"] for blocker in planned["blockers"]] == [collections.HIDDEN_NAME]
    assert FIRST_ID not in [move["item_key"] for move in planned["moves"]] and "arbour" not in str(planned["moves"])


def test_a_restricted_caller_finishes_no_held_row_whose_name_field_hides_something(store) -> None:
    """The caller that finishes a held row sends only the corrected field. The rest is what another caller held."""
    create(store, "planning")
    manifest = replace(
        collections.load_manifest(store.root, manifest_path("planning")), item_filename=collections.ItemFilename(1, ("title",)))
    held = {"title": LINKED_TITLE, "status": "open"}
    _withhold_from_external(store.root, HIDDEN)
    with request_scope(RESTRICTED_WRITER):
        with pytest.raises(collections.CollectionError) as refused:
            records._held_item(store.root, manifest, held, {"status": "done"})
        assert records._held_item(store.root, manifest, held, {"title": "Own words"})["title"] == "Own words"
    assert refused.value.code == collections.HIDDEN_NAME and "arbour" not in str(refused.value)
    assert records._held_item(store.root, manifest, held, {"status": "done"})["title"] == LINKED_TITLE


def test_a_restricted_import_makes_no_row_page_whose_name_field_hides_something(store) -> None:
    """The rows of an import are a stored file's text. A direct bulk write brings the caller's own words."""
    manifest = replace(
        collections.parse_manifest_bytes(store.root, store.root / manifest_path("planning"), manifest_text("planning").encode()),
        item_filename=collections.ItemFilename(1, ("title",)))

    def rows() -> list[bulk_inputs.Candidate]:
        return [bulk_inputs.Candidate(0, values={"title": LINKED_TITLE}), bulk_inputs.Candidate(1, values={"title": "Plain"}),
                bulk_inputs.Candidate(2, values={"title": LINKED_TITLE}, before={"view_path": "Items/Old.md"})]

    _withhold_from_external(store.root, HIDDEN)
    with request_scope(RESTRICTED_WRITER):
        judged = rows()
        bulk_inputs._refuse_hidden_names(store.root, manifest, judged)
    assert [row.error and row.error["code"] for row in judged] == [collections.HIDDEN_NAME, None, None]
    assert "arbour" not in str(judged[0].error)
    judged = rows()
    bulk_inputs._refuse_hidden_names(store.root, manifest, judged)
    assert [row.error for row in judged] == [None, None, None]


@pytest.mark.parametrize("audience, asked", [("external", False), ("owner", True)])
def test_an_episode_is_asked_only_where_its_audience_has_restricted_clients(
    root_vault: Path, monkeypatch, audience: str, asked: bool
) -> None:
    """A restricted client of the owner can go on with an episode that a client with a full view prepared."""
    monkeypatch.setattr(relocate, "names_a_hidden_title", lambda _root, _steps: True)
    token = curation._ACTIVE_EPISODE_INVOCATION.set((root_vault, "run", "operation", None))
    try:
        with request_scope(replace(RESTRICTED_WRITER, audience_id=audience)):
            if asked:
                with pytest.raises(curation.CurationError):
                    curation._require_readable_names(root_vault, [])
            else:
                curation._require_readable_names(root_vault, [])
    finally:
        curation._ACTIVE_EPISODE_INVOCATION.reset(token)


def test_a_restricted_caller_applies_no_proposal_whose_title_hides_something(tmp_path: Path) -> None:
    vault = _legacy_vault(tmp_path)
    applied = _applied_run(vault)
    submitted = _submit_compilation(
        vault, applied["run_id"], applied["inventory_fingerprint"], _imported_paths(applied), title=LINKED_TITLE)
    _withhold_from_external(vault, HIDDEN)

    def approve() -> dict:
        proposal = adoption_run.AdoptionRunStore(vault).load_proposals(applied["run_id"])["proposals"][0]
        return adoption_proposals.apply_proposal(
            vault, ref=submitted["ref"], expected_fingerprint=proposal["fingerprint"], why="Approved")

    with request_scope(RESTRICTED_WRITER), pytest.raises(adoption_proposals.AdoptionProposalError) as refused:
        approve()
    assert refused.value.code == "WRITE_REFUSED" and "arbour" not in str(refused.value)
    stored = adoption_run.AdoptionRunStore(vault).load_proposals(applied["run_id"])["proposals"][0]
    assert stored["status"] == "proposed"
    with library_scope():
        assert approve()["applied"] is True


@pytest.mark.parametrize("status", ["failed", "source-applied"])
def test_a_restricted_caller_continues_no_import_whose_title_hides_something(journal_vault: Path, status: str) -> None:
    """A failed item and a Source whose note is still owed have an outcome already, so the check passed over both."""
    entry = "Coll/Journal/entry.md"
    (journal_vault / entry).write_text(f'---\ntitle: "{LINKED_TITLE}"\n---\n# Entry\n\nText.\n', encoding="utf-8")
    with library_scope():
        run_id, planned = _plan_journal(journal_vault)
    store = adoption_run.AdoptionRunStore(journal_vault)
    run = store.load(run_id)
    run["outcomes"] = {entry: {"status": status}}
    store.save(run)
    _withhold_from_external(journal_vault, HIDDEN)
    pages = sorted(journal_vault.rglob("*.md"))

    with request_scope(RESTRICTED_WRITER), pytest.raises(adoption_run.AdoptionRunError) as refused:
        adoption_run.apply(journal_vault, run_id=run_id, plan_id=planned["plan"]["plan_id"], today=ADOPTION_DAY,
                           retry_failed=status == "failed")
    assert egress.TITLE_NOT_READABLE in str(refused.value)
    assert store.load(run_id)["outcomes"] == {entry: {"status": status}}
    assert sorted(journal_vault.rglob("*.md")) == pages


def test_a_restricted_caller_still_retries_an_import_that_they_read_whole(journal_vault: Path) -> None:
    with library_scope():
        run_id, planned = _plan_journal(journal_vault)
    _withhold_from_external(journal_vault, HIDDEN)

    with request_scope(RESTRICTED_WRITER):
        assert _apply_journal(journal_vault, run_id, planned["plan"]["plan_id"])["outcomes"]


def _import_old_notes(vault: Path, day: dt.date) -> tuple[dict, dict]:
    """The plan and the outcomes of an import of `Old Notes`, each file as a Source and a note."""
    find.clear_cache()
    run_id = adoption_run.start(vault, path="Old Notes", today=day)["run_id"]
    adoption_run.select(
        vault, run_id=run_id, include=[{"path": "Old Notes", "adopt_as": "note", "note_type": "insight"}]
    )
    planned = adoption_run.plan(vault, run_id=run_id, today=day)
    while planned.get("continuation"):
        planned = adoption_run.plan(vault, run_id=run_id, continuation=planned["continuation"], today=day)
    plan = planned["plan"]
    applied = adoption_run.apply(vault, run_id=run_id, plan_id=plan["plan_id"], today=day)
    while applied.get("continuation"):
        applied = adoption_run.apply(
            vault, run_id=run_id, plan_id=plan["plan_id"], continuation=applied["continuation"], today=day
        )
    return plan, applied["outcomes"]


def _import_answers(vault: Path, day: dt.date) -> list:
    """What an import tells a restricted caller about each file, with the random suffix of a new name left out."""
    with request_scope(RESTRICTED_WRITER):
        plan, outcomes = _import_old_notes(vault, day)
    rows = [
        [
            {key: item.get(key) for key in ("action", "target_path", "previous_import", "existing_note", "previous_note")},
            {key: (item.get("note") or {}).get(key) for key in ("target_path", "name_number")},
            item["links"],
            outcomes[item["original_path"]]["status"],
            outcomes[item["original_path"]]["target_path"],
        ]
        for item in plan["items"]
    ]
    # A busy machine can leave a file without its check for an earlier copy, in either vault.
    skipped = [row for row in plan["skipped"] if row["code"] != "DUPLICATE_CHECK_UNAVAILABLE"]
    return json.loads(re.sub(r" \([0-9a-f]{16}\)", "", json.dumps([*rows, plan["warnings"], skipped])))


@pytest.mark.parametrize("changed", [False, True], ids=["same-bytes", "changed-bytes"])
def test_an_import_that_a_withheld_page_records_never_happened_for_a_restricted_caller(
    tmp_path: Path, changed: bool, hidden_by: str
) -> None:
    """The earlier Source and its note carry the original's path, so `already-imported` would tell of a withheld page."""

    def answers(held: str) -> list:
        legacy = _legacy_vault(tmp_path / held)
        (legacy / "Old Notes/b.md").write_text("# B\n\nSee [[a]] and [[c]].\n", encoding="utf-8")
        gone = legacy / "Old Notes/c.md"
        gone.write_text("# C\n\nThird imported note about gauges.\n", encoding="utf-8")
        with library_scope():
            _plan, outcomes = _import_old_notes(legacy, ADOPTION_DAY)
        made = [path for row in outcomes.values() for path in (row["target_path"], row["note"]["target_path"])]
        _withhold_from_external(legacy, *(path.removeprefix("Knowledge Base/") for path in made))
        # The third file was imported once and is no longer in the folder, so only its import could still answer a link.
        gone.unlink()
        if changed:
            (legacy / "Old Notes/a.md").write_text("# A\n\nThe same note, edited since.\n", encoding="utf-8")
        if held == "absent":
            for path in made:
                (legacy / path).unlink()
        return _import_answers(legacy, ADOPTION_DAY + dt.timedelta(days=1))

    withheld = answers("withheld")
    assert withheld == answers("absent")
    # No import goes to a place that the access file closes, whether a file is there or not.
    assert hidden_by == "excluded" or [row[0]["action"] for row in withheld[:2]] == ["copy-as-source"] * 2


def test_an_import_plan_shows_a_restricted_caller_no_number_that_a_withheld_file_decides(
    tmp_path: Path, hidden_by: str
) -> None:
    """The plan names a Source and a note beside files of the folder that the caller may not see."""
    holders = ("Sources/Imported/2026-07-14-a.md", "Notes/Insights/A.md")

    def answers(held: str) -> list:
        legacy = _legacy_vault(tmp_path / held)
        for holder in holders:
            page = legacy / "Knowledge Base" / holder
            page.parent.mkdir(parents=True, exist_ok=True)
            if held == "withheld":
                page.write_text("---\ntype: insight\ntitle: Harbour\n---\n# Harbour\n\nText.\n", encoding="utf-8")
        _withhold_from_external(legacy, *holders)
        return _import_answers(legacy, ADOPTION_DAY)

    withheld = answers("withheld")
    assert withheld == answers("absent")
    if hidden_by == "excluded":
        return  # No import goes to a place that the access file closes, whether a file is there or not.
    row, note_plan = withheld[0][:2]
    assert row["target_path"] == "Knowledge Base/Sources/Imported/2026-07-14-a.md"
    assert note_plan == {"target_path": "Knowledge Base/Notes/Insights/A.md", "name_number": None}


def test_the_owner_of_a_nested_vault_applies_the_import_that_a_restricted_caller_planned(tmp_path: Path) -> None:
    legacy = _legacy_vault(tmp_path / "owner")
    _withhold_from_external(legacy, "Private/**")
    find.clear_cache()
    with request_scope(RESTRICTED_WRITER):
        run_id = adoption_run.start(legacy, path="Old Notes", today=ADOPTION_DAY)["run_id"]
        adoption_run.select(
            legacy, run_id=run_id, include=[{"path": "Old Notes", "adopt_as": "note", "note_type": "insight"}])
        plan = adoption_run.plan(legacy, run_id=run_id, today=ADOPTION_DAY)["plan"]
    with library_scope():
        outcomes = adoption_run.apply(legacy, run_id=run_id, plan_id=plan["plan_id"], today=ADOPTION_DAY)["outcomes"]

    made = {row["original_path"]: (outcomes[row["original_path"]]["target_path"],
                                   outcomes[row["original_path"]]["note"].get("target_path")) for row in plan["items"]}
    assert made == {row["original_path"]: (row["target_path"], row["note"]["target_path"]) for row in plan["items"]}, outcomes
    assert all((legacy / path).is_file() for pair in made.values() for path in pair)


def test_an_import_asks_once_what_its_caller_may_see_whatever_the_vault_holds(tmp_path: Path, monkeypatch) -> None:
    """The filter was made again for each file that an earlier import holds, so the time told of such an import."""
    legacy = _legacy_vault(tmp_path / "owner")
    _withhold_from_external(legacy, "Private/**")
    find.clear_cache()
    make, made = egress.restricted_release_filter, []

    def counted(*args, **kwargs):
        if sys._getframe(1).f_globals["__name__"] == adoption_plan.__name__:
            made.append(args)
        return make(*args, **kwargs)

    monkeypatch.setattr(egress, "restricted_release_filter", counted)

    def imported() -> tuple[int, int, set[str]]:
        """How often a plan and its application make the filter, and what the plan does with the files."""
        with request_scope(RESTRICTED_WRITER):
            run_id = adoption_run.start(legacy, path="Old Notes", today=ADOPTION_DAY)["run_id"]
            adoption_run.select(
                legacy, run_id=run_id, include=[{"path": "Old Notes", "adopt_as": "note", "note_type": "insight"}])
            made.clear()
            plan = adoption_run.plan(legacy, run_id=run_id, today=ADOPTION_DAY)["plan"]
            planned = len(made)
            made.clear()
            adoption_run.apply(legacy, run_id=run_id, plan_id=plan["plan_id"], today=ADOPTION_DAY)
        assert len(plan["items"]) > 1
        return planned, len(made), {row["action"] for row in plan["items"]}

    first, again = imported(), imported()
    assert (first[2], again[2]) == ({"copy-as-source"}, {"already-imported"})
    assert (first[:2], again[:2]) == ((1, 1), (1, 1))


def test_a_restricted_caller_resumes_no_run_that_would_make_a_hidden_name(root_vault: Path, monkeypatch) -> None:
    """The owner approved the plan and its budget ended after one page. The rest took the hidden names on a resume."""

    class OneStep:
        def can_afford(self, _seconds: float) -> bool:
            return False

        def remaining(self) -> float:
            return 0.0

    with library_scope():
        first = _retitled(root_vault, "Old plan", "Retry budget")
        second = _retitled(root_vault, "Older plan", "Placeholder")
        page = root_vault / second
        page.write_text(
            page.read_text(encoding="utf-8").replace("title: Placeholder", f'title: "{LINKED_TITLE}"'), encoding="utf-8")
        find.clear_cache()
        plan = _relocation(root_vault, first, second)
        with monkeypatch.context() as patch:
            patch.setattr(curation, "_call_budget", OneStep)
            assert _apply(root_vault, plan)["phase"] == "executing"
    _withhold_from_external(root_vault, HIDDEN)

    def resume() -> dict:
        return writer_lease.invoke_command(MAINTAIN, root_vault, mode="curation", curation_action="resume",
                                           run_id=plan["run_id"], plan_id=plan["plan_id"])

    with request_scope(RESTRICTED_WRITER):
        try:
            answer = str(resume())
        except (OpError, ValueError) as error:
            answer = str(error)
    assert egress.TITLE_NOT_READABLE in answer and "arbour" not in answer
    assert page.is_file()
    with library_scope():
        assert resume()["phase"] == "completed"
    assert not page.is_file()


#: The shared helpers that turn a text into a file name.
NAMING = {"resolve_filename_slug", "title_filename", "sanitize_title_filename", "slugify_title",
          "slugify_with_truncation_check", "corrected_title_name", "render_item_path", "title_stem", "planned_path",
          "planned_destination", "fit_filename", "unique_path", "unique_vault_path"}
#: A format string that ends in ``.md`` and holds a value with one of these words in its name makes a file name too.
NAME_WORDS = ("title", "slug", "stem", "filename")

#: Every function that calls one, by why a restricted caller gets no hidden name through it. A new caller is added
#: here with its reason: whose text it is, and what asks `egress.title_hider` when the text is a stored one.
CALLERS = {
    "asks before it names": {
        "adoption_plan.py:allocate_source",
        "adoption_plan.py:plan_note",
        "collection_store/filenames.py:_targets",
        "name_drift.py:judge",
        "relocate.py:_derive",
        "relocate.py:planned_path",
        "structured_files.py:_build_plan",
    },
    "the caller's own argument": {
        "adopt.py:_resolve_manifest_path",
        "automatic_collection.py:minimal_manifest",
        "automatic_collection.py:usable_title",
        "episode_capture.py:_subject_slug",
        "openai_added_tools.py:_new_plan",
        "openai_added_tools.py:_save_skill_file",
        "project_keys.py:require_portable_folder",
        "source_capture.py:capture_digest",
        "title_occupancy.py:TitleCheck.__init__",
        "workflow_contracts.py:prepare_contract_save",
    },
    # `curation._require_readable_names` asks for a stored plan, `adoption_run.apply` for an import of files and
    # `adoption_proposals.apply_proposal` for a proposal.
    "a direct write's own argument, or a title that the stored operation above it asked about": {
        "add.py:add",
        "add.py:admit_source_destination",
        "add.py:artifact_pair",
        "add.py:prepare_source_metadata",
        "link.py:link",
        "note.py:_legacy_note",
        "note.py:_numbered_slug",
        "note.py:_resolve_path",
        "note.py:note",
        "note.py:planned_destination",
        "skill_notes.py:_name",
    },
    # `curation._require_readable_names` asks for a stored plan, `records._held_item` for a held row and
    # `bulk_inputs._refuse_hidden_names` for an import of rows.
    "a direct write's own row, or values that the stored operation above it asked about": {
        "collection_store/bulk_inputs.py:acquire",
        "collection_store/writer.py:CollectionWriter._append",
        "records.py:_new_item_path",
    },
    "makes no file; the answer shows the name as a path, which the gate marks": {
        "collection_store/import_draft.py:_create_draft",
        "collection_store/import_draft.py:_unused_title",
    },
    "compares a name and shows only the one that the page has": {
        "page_names.py:may_answer_to",
        "page_names.py:may_answer_to.may",
        "record_formats.py:inspection_contribution",
        "relayout/alternatives.py:drift",
    },
    "judges the name that a save gave its page, and reports a fixed word and never a name": {
        "save_audit_bin.py:Bin._place",
        "save_audit_files.py:_in_each_style",
        "save_audit_names.py:Names.in_the_way",
        "save_audit_names.py:Places._numbered",
        "save_audit_names.py:Places._place",
    },
    "the relayout, which only the operator of the vault's machine runs": {"layout.py:allocate", "layout.py:place"},
    "the file name that a page or a file has already": {
        "commands.py:_link_target_pages",
        "export_expansion.py:_free_stem",
        "export_expansion.py:_write",
        "extraction_parts.py:source_page_for",
        "kind_move.py:_unknown_kind",
        "kind_move.py:refuse_kind_change",
        "page_names.py:_spellings_by_root",
        "recover_from_trash.py:_vault_unique_page",
        "skill_block.py:_trashed_path",
    },
    "a name from a collection's manifest, for a page that lists its rows": {"collection_store/summary.py:view_pages"},
    "a title that the package ships": {"source_refresh.py:_create"},
    "a helper of these helpers": {
        "relocate.py:title_stem",
        "structured_collections.py:_item_path_candidate",
        "structured_collections.py:disambiguate_item_path",
        "structured_collections.py:render_item_path",
        "title_occupancy.py:TitleCheck.unique_page_path",
        "vault.py:corrected_title_name",
        "vault.py:filename_adjusted_warning",
        "vault.py:numbered_stem",
        "vault.py:resolve_filename_slug",
        "vault.py:safe_name_parts",
        "vault.py:slugify_with_truncation_check",
        "vault.py:title_filename",
        "vault.py:unique_vault_path",
    },
}


def _formats_a_name(node: ast.AST) -> bool:
    if not isinstance(node, ast.JoinedStr) or not node.values:
        return False
    end = node.values[-1]
    values = " ".join(ast.unparse(part.value) for part in node.values if isinstance(part, ast.FormattedValue))
    return isinstance(end, ast.Constant) and str(end.value).endswith(".md") and any(word in values for word in NAME_WORDS)


def _naming_callers() -> set[str]:
    source = Path(collections.__file__).parent
    found: set[str] = set()

    def visit(node: ast.AST, inside: tuple[str, ...], file: str) -> None:
        for child in ast.iter_child_nodes(node):
            named = isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef)
            if isinstance(child, ast.Call):
                called = child.func.attr if isinstance(child.func, ast.Attribute) else getattr(child.func, "id", None)
                if called in NAMING:
                    found.add(f"{file}:{'.'.join(inside)}")
            elif _formats_a_name(child):
                found.add(f"{file}:{'.'.join(inside)}")
            visit(child, (*inside, child.name) if named else inside, file)

    for path in source.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        if ".md" in text or any(name in text for name in NAMING):
            visit(ast.parse(text), (), path.relative_to(source).as_posix())
    return found


def test_each_function_that_makes_a_file_name_is_in_the_list() -> None:
    listed = set().union(*CALLERS.values())
    found = _naming_callers()
    assert (found - listed, listed - found) == (set(), set())


#: The pages that a stored plan can name before they exist, by note type.
PLANNED_TYPES = ("insight", "failure", "pattern", "playbook")


@pytest.mark.parametrize("note_type", PLANNED_TYPES)
@pytest.mark.parametrize("held", ["withheld", "absent"])
def test_a_stored_plan_shows_a_restricted_caller_no_page_name_that_it_only_plans(
    root_vault: Path, note_type: str, held: str
) -> None:
    """The preview and the status of the owner's plan printed the planned name in fields named `path`, which say what an
    answer is about. The folder of the new page held nothing that the caller sees."""
    step = {"step_id": "s1", "kind": "create-note", "args": {
        "title": LINKED_TITLE, "note_type": note_type, "content": UNIT, "relation_disposition": "reviewed_none",
        "relation_review_reason": "The fixture has no page to relate it to."}}

    def ask(action: str) -> dict:
        return writer_lease.invoke_command(
            MAINTAIN, root_vault, mode="curation", curation_action=action, run_id=plan["run_id"])

    with library_scope():
        if note_type == "playbook":  # A folder name with a space in it reads as the start of a sentence elsewhere.
            _save_note_type(root_vault, note_type, {"role": "compiled", "folder": "Harbour Works"})
        if held == "withheld":
            hidden = root_vault / HIDDEN
            hidden.parent.mkdir(parents=True, exist_ok=True)
            hidden.write_text("---\ntype: insight\ntitle: Harbour budget\n---\n\nText.\n", encoding="utf-8")
        plan = writer_lease.invoke_command(
            MAINTAIN, root_vault, mode="curation", curation_action="propose",
            plan={"version": 1, "title": "Add a page", "steps": [step]})
        planned = ask("preview")["binding_manifest"][0]["path"]
        assert planned.endswith("/Review of Insights Harbour budget.md")
    _withhold_from_external(root_vault, HIDDEN)

    with request_scope(RESTRICTED_WRITER):
        answers = {action: str(ask(action)) for action in ("preview", "status")}
    assert {action: "arbour" in answer for action, answer in answers.items()} == {"preview": False, "status": False}
    assert egress.UNAVAILABLE_REFERENCE in answers["preview"]
    assert f"'note_type': '{note_type}'" in answers["preview"]  # The caller may read the place, so the step shows.

    # The plan is stale now: its blockers, and the refusal to apply it, tell about the same place.
    with library_scope():
        (root_vault / planned).parent.mkdir(parents=True, exist_ok=True)
        (root_vault / planned).write_text("---\ntype: insight\ntitle: Taken\n---\n\nText.\n", encoding="utf-8")
        assert ask("preview")["binding_health"] == "stale"
    _withhold_from_external(root_vault, HIDDEN, planned)
    with request_scope(RESTRICTED_WRITER):
        stale = ask("preview")
        with pytest.raises((OpError, ValueError)) as refused:
            _apply(root_vault, plan)
    assert stale["binding_health"] == "stale"
    assert "arbour" not in str(stale) and "arbour" not in str(refused.value)


@pytest.mark.parametrize("title", [LINKED_TITLE, "Plain successor"], ids=["link", "plain"])
@pytest.mark.parametrize("held", ["withheld", "absent"])
def test_a_plan_that_replaces_a_page_the_caller_cannot_see_names_no_part_of_it(
    root_vault: Path, held: str, title: str, hidden_by: str
) -> None:
    """The refusal repeated the replaced page's path, and only its last word became the marker."""
    with library_scope():
        old = _write(root_vault, "Zebra quorum lantern", note_type="insight")
        plan = writer_lease.invoke_command(
            MAINTAIN, root_vault, mode="curation", curation_action="propose",
            plan={"version": 1, "title": "Replace a page", "steps": [{"step_id": "s1", "kind": "supersede", "args": {
                "old_path": old, "title": title, "note_type": "insight", "content": UNIT,
                "reason": "The reviewed conclusion changed.", "relation_disposition": "reviewed_none",
                "relation_review_reason": "The fixture has no page to relate it to."}}]})
        if held == "absent":
            (root_vault / old).unlink()
    find.clear_cache()
    _withhold_from_external(root_vault, "Insights/**")

    with request_scope(RESTRICTED_WRITER):
        shown = writer_lease.invoke_command(
            MAINTAIN, root_vault, mode="curation", curation_action="preview", run_id=plan["run_id"])
        with pytest.raises((OpError, ValueError)) as refused:
            _apply(root_vault, plan)
    for text in (str(shown), str(refused.value)):
        assert not any(word in text.lower() for word in ("zebra", "quorum", "arbour"))
    # The question about the title comes before the approval, so the plan stays open. The access file hides the folder
    # from the owner too, so only a rule leaves the owner a plan to finish.
    if held == "withheld" and title == LINKED_TITLE and hidden_by == "rule":
        with library_scope():
            assert _apply(root_vault, plan)["phase"] == "completed"


def _curate(root: Path, action: str, **sent: object) -> dict:
    return writer_lease.invoke_command(MAINTAIN, root, mode="curation", curation_action=action, **sent)


def _edit_args(root: Path, page: str) -> dict:
    return {"path": page, "why": "The order changed.", "operation": {
        "kind": "replace_string", "old_string": "restart order", "new_string": "stop order",
        "expected_hash": vault.content_hash((root / page).read_text(encoding="utf-8")),
        "relation_disposition": "reviewed_none", "relation_review_reason": "No relation changes."}}


def _planned_edit(root: Path) -> tuple[str, dict]:
    page = _write(root, "Zebra quorum lantern", note_type="insight")
    return page, _curate(root, "propose", plan={"version": 1, "title": f"Correct {page}, the lantern page", "steps": [
        {"step_id": "s1", "kind": "edit", "args": _edit_args(root, page)}]})


def test_a_plan_on_a_withheld_page_answers_as_one_on_a_page_that_is_gone(root_vault: Path, hidden_by: str) -> None:
    """The preview told them apart by the health of the plan, and the run by its code. Neither refusal ends the run."""
    with library_scope():
        page, plan = _planned_edit(root_vault)
    find.clear_cache()
    _withhold_from_external(root_vault, "Insights/**")

    def asked() -> tuple[object, str]:
        with request_scope(RESTRICTED_WRITER):
            shown = _curate(root_vault, "preview", run_id=plan["run_id"])
            with pytest.raises((OpError, ValueError)) as refused:
                _apply(root_vault, plan)
        return shown, str(refused.value)

    withheld, text = asked(), (root_vault / page).read_bytes()
    (root_vault / page).unlink()
    assert withheld == asked()
    assert withheld[0]["binding_health"] == "stale"
    (root_vault / page).write_bytes(text)
    if hidden_by == "rule":
        with library_scope():
            assert _apply(root_vault, plan)["phase"] == "completed"


NAME = ("zebra", "quorum", "lantern")
TEXT = ("runbook", "restart", "stop order", "order changed")


@pytest.mark.parametrize("held", ["withheld", "absent", "namesake"])
def test_a_stored_step_shows_nothing_of_a_page_the_caller_cannot_see(
    root_vault: Path, hidden_by: str, held: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The writer's own refusal repeated the path of the page to edit, and only its last word became the marker. The
    preview repeated that path in the plan's title, and the text that the plan holds of the page. A visible page with
    the same name in another folder made the step count as visible."""
    with library_scope():
        page, plan = _planned_edit(root_vault)
        if held != "withheld":
            (root_vault / page).unlink()
        if held == "namesake":
            (root_vault / "Archive" / page).parent.mkdir(parents=True)
            (root_vault / "Archive" / page).write_text("---\ntitle: Another page\n---\n\nNothing.\n", encoding="utf-8")
    find.clear_cache()
    _withhold_from_external(root_vault, "Insights/**")
    # A plan can say which entity it is about, and the check of that entity can refuse with its name.
    store = curation.CurationStore
    load, sealed = store.load_plan, store(root_vault).identities(plan["run_id"])
    stale = curation.CurationError("CURATION_BINDING_STALE", "the entity Zebra restart lantern changed")
    with monkeypatch.context() as about:
        about.setattr(store, "load_plan", lambda self, run_id: {
            **load(self, run_id), "entity_candidate": {"identity": "Zebra restart lantern", "target_refs": []}})
        about.setattr(store, "identities", lambda self, run_id: sealed)
        about.setattr(curation, "_validate_entity_candidate_plan", Mock(side_effect=stale))
        with library_scope():
            owned = str(_curate(root_vault, "preview", run_id=plan["run_id"]))
        assert ("Zebra restart lantern" in owned) is (hidden_by == "rule")  # A closed folder is closed to the owner too.
        with request_scope(RESTRICTED_WRITER):
            shown = _curate(root_vault, "preview", run_id=plan["run_id"])

    with request_scope(RESTRICTED_WRITER):
        with pytest.raises((OpError, ValueError)) as refused:
            _apply(root_vault, plan)
    hidden = TEXT if held == "namesake" else NAME + TEXT
    for text in (str(shown), str(refused.value)):
        assert not any(word in text.lower() for word in hidden)
    assert [step["kind"] for step in shown["actions"]] == [step["kind"] for step in shown["binding_manifest"]] == ["edit"]
    assert (shown["title"], "entity_candidate" in shown) == (egress.UNAVAILABLE_REFERENCE, False)
    assert {"code": "CURATION_BINDING_STALE"} in shown["blockers"]


@pytest.mark.parametrize("since", ["nothing", "applied", "edited"])
def test_a_stored_step_on_a_readable_page_shows_until_the_page_changes(root_vault: Path, since: str) -> None:
    """A page can be opened to a caller because a line was taken out of it. The plan still holds that line."""
    with library_scope():
        page, plan = _planned_edit(root_vault)
        if since == "applied":
            _apply(root_vault, plan)
        elif since == "edited":
            (root_vault / page).write_text("---\ntitle: Zebra quorum lantern\n---\n\nCleaned.\n", encoding="utf-8")
    find.clear_cache()
    _withhold_from_external(root_vault, HIDDEN)

    with request_scope(RESTRICTED_WRITER):
        shown = _curate(root_vault, "preview", run_id=plan["run_id"])
    (step,) = shown["actions"]
    if since == "nothing":
        assert (step["args"]["path"], step["args"]["operation"]["old_string"]) == (page, "restart order")
    else:
        assert step["args"] == egress.UNAVAILABLE_REFERENCE
        assert not any(word in str(shown).lower() for word in TEXT)


def _refusal(call) -> tuple[object, str]:
    with pytest.raises((OpError, ValueError)) as refused:
        call()
    return getattr(refused.value, "code", None), str(refused.value)


@pytest.mark.parametrize("kind", ["edit", "move"])  # A stored plan holds no delete: its rename cannot be proved.
def test_a_step_on_a_withheld_page_answers_like_one_on_a_page_that_is_gone(root_vault: Path, kind: str) -> None:
    """Catches a preview that calls the withheld page current, an approval left behind, and a proposal that tells how
    the withheld page differs from what the caller guessed."""
    with library_scope():
        pages = [_write(root_vault, title, note_type="insight") for title in ("Zebra quorum lantern", "Zebra harbour lantern")]
        steps = [{"edit": _edit_args(root_vault, page),
                  "move": {"old_path": page, "new_path": page.replace("lantern", "beacon")}}[kind] for page in pages]
        drafts = [{"version": 1, "title": "Change", "steps": [{"step_id": "s1", "kind": kind, "args": args}]} for args in steps]
        plans = [curation.propose(root_vault, draft) for draft in drafts]
        (root_vault / pages[1]).unlink()
    find.clear_cache()
    _withhold_from_external(root_vault, "Insights/**")

    def answers(page: str, draft: dict, plan: dict) -> list[object]:
        run = {"run_id": plan["run_id"]}
        shown = curation.preview(root_vault, **run)
        found = [
            {key: shown[key] for key in ("title", "actions", "binding_manifest", "binding_health", "blockers")},
            _refusal(lambda: curation.apply(root_vault, **run, plan_id=plan["plan_id"], why="Approved.",
                                            expected_plan_fingerprint=plan["plan_fingerprint"])),
            {key: value for key, value in curation.status(root_vault, **run).items() if key not in ("run_id", "plan_id", "plan_fingerprint")},
            _refusal(lambda: curation.propose(root_vault, draft)),
        ]
        assert not curation.CurationStore(root_vault).approval_path(plan["run_id"]).exists()
        return json.loads(json.dumps(found).replace(page, "PAGE"))

    with request_scope(RESTRICTED_WRITER):
        withheld, gone = (answers(*each) for each in zip(pages, drafts, plans, strict=True))
    assert withheld == gone
    assert withheld[0]["binding_health"] == "stale"


def test_a_restricted_resume_leaves_the_run_open_for_the_owner(root_vault: Path, hidden_by: str) -> None:
    """Catches a refusal that ends the approved run of an owner who may read the page. A page that the access file
    excludes is gone for the owner too, so the run goes on when the page opens again."""
    with library_scope():
        pages = [_write(root_vault, title, note_type="insight") for title in ("Zebra quorum lantern", "Zebra harbour lantern")]
        plan = curation.propose(root_vault, {"version": 1, "title": "Correct", "steps": [
            {"step_id": f"s{index}", "kind": "edit", "args": _edit_args(root_vault, page)}
            for index, page in enumerate(pages)]})
        run = {"run_id": plan["run_id"], "plan_id": plan["plan_id"]}
        store = curation.CurationStore(root_vault)
        store.create_approval(run["run_id"], plan_id=run["plan_id"], fingerprint=plan["plan_fingerprint"], why="Approved.")
    _withhold_from_external(root_vault, "Insights/**")
    with request_scope(RESTRICTED_WRITER):
        assert _refusal(lambda: curation.resume(root_vault, **run))[0] == "CURATION_BINDING_STALE"
        assert curation.status(root_vault, run_id=run["run_id"])["receipts"] == []
    if hidden_by == "excluded":
        access.access_config_path(root_vault).unlink()
    with library_scope():
        done = curation.resume(root_vault, **run)
        while done["phase"] == "executing":
            done = curation.resume(root_vault, **run)
    assert done["phase"] == "completed"


def test_the_entity_of_a_plan_shows_to_no_restricted_caller(root_vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Its name can come from pages that no step binds, so a readable step does not make it readable."""
    with library_scope():
        page, plan = _planned_edit(root_vault)
    store = curation.CurationStore
    load, sealed = store.load_plan, store(root_vault).identities(plan["run_id"])
    monkeypatch.setattr(store, "load_plan", lambda self, run_id: {
        **load(self, run_id), "entity_candidate": {"identity": "Meadow tide gauge", "target_refs": []}})
    monkeypatch.setattr(store, "identities", lambda self, run_id: sealed)
    monkeypatch.setattr(curation, "_validate_entity_candidate_plan", Mock())
    _withhold_from_external(root_vault, "Archive/**")
    with library_scope():
        assert "Meadow tide gauge" in str(curation.preview(root_vault, run_id=plan["run_id"]))
    with request_scope(RESTRICTED_WRITER):
        shown = curation.preview(root_vault, run_id=plan["run_id"])
    assert shown["actions"][0]["args"]["path"] == page
    assert "Meadow tide gauge" not in str(shown)


def test_the_answer_to_a_planned_move_names_no_hidden_file_beside_the_page(root_vault: Path) -> None:
    """The plan keeps the endings of neighbour names that start with the page's name, to tell its links apart. The
    short answer leaves the plan out, so ask the module that builds the long one."""
    steps = [{"step_id": "move", "kind": "move", "args": {
                 "old_path": "Insights/Quay runbook.md", "new_path": "Insights/Pier runbook.md"}},
             {"step_id": "repoint", "kind": "repoint-links", "args": {}}]
    with library_scope():
        moved = _write(root_vault, "Quay runbook", note_type="insight")
        (root_vault / f"{moved} zebra.md").write_text("---\ntitle: Zebra\n---\n\nText.\n", encoding="utf-8")
        with (root_vault / _write(root_vault, "Tide table", note_type="insight")).open("a", encoding="utf-8") as page:
            page.write(f"\nSee [[{moved.removesuffix('.md')}]].\n")
        find.clear_cache()
        whole = curation.propose(root_vault, {"version": 1, "title": "Rename", "steps": steps})
    _withhold_from_external(root_vault, "Insights/Quay runbook.md zebra.md")

    with request_scope(RESTRICTED_WRITER):
        planned = curation.propose(root_vault, {"version": 1, "title": "Rename it", "steps": steps})
    assert "zebra" in str(whole)
    assert "zebra" not in str(planned)
    sealed = curation.CurationStore(root_vault).load_plan(planned["run_id"])
    assert "zebra" in str(sealed["binding_manifest"])


def test_a_stored_plan_names_no_page_of_a_folder_that_closed_after_it_was_sealed(root_vault: Path) -> None:
    """The owner too: a closed page is absent for everybody, and a plan can wait for months."""
    with library_scope():
        shut = _write(root_vault, "Quay runbook", note_type="insight")
        opened = _write(root_vault, "Harbour budget", note_type="insight")
        plan = curation.propose(root_vault, {"version": 1, "title": "Rename the quay runbook", "steps": [
            {"step_id": "shut", "kind": "move", "args": {"old_path": shut, "new_path": "Insights/Quay handbook.md"}},
            {"step_id": "open", "kind": "move", "args": {"old_path": opened, "new_path": "Insights/Pier budget.md"}}]})
        whole = curation.preview(root_vault, run_id=plan["run_id"])
        (root_vault / "_access.yaml").write_text(f"excluded:\n  - {shut}\n", encoding="utf-8")
        find.clear_cache()
        shown = curation.preview(root_vault, run_id=plan["run_id"])
    assert "uay" in str(whole) and "uay" not in str(shown), shown
    assert shown["binding_health"] == "stale" and shown["title"] == egress.UNAVAILABLE_REFERENCE
    assert [step["args"] for step in shown["actions"]] == [egress.UNAVAILABLE_REFERENCE, whole["actions"][1]["args"]]


def test_a_review_item_of_a_folder_that_closed_after_the_check_is_gone_for_the_owner(
    root_vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with library_scope():
        page = _write(root_vault, "Quay runbook", note_type="insight")
        asked = []
        monkeypatch.setattr(due_state, "stored_identity", lambda _root, _ref: ("print", "stale_review", page))
        monkeypatch.setattr(due_state, "recheck_page", lambda _root, _category, path, **_when: asked.append(path) or [])
        attention._item_from_projection(root_vault, "ref", None)
        assert asked == [page]
        (root_vault / "_access.yaml").write_text(f"excluded:\n  - {page}\n", encoding="utf-8")
        assert attention._item_from_projection(root_vault, "ref", None) is None
    assert asked == [page]


def test_a_proposed_undo_shows_a_restricted_caller_no_line_that_it_puts_back(root_vault: Path) -> None:
    """The answer to a proposed undo holds the whole plan of the undo, with the lines to put back. A page that is hidden
    from the caller is gone for a plan, so the undo is refused as when the page was deleted."""
    with library_scope():
        moved = _write(root_vault, "Quay runbook", note_type="insight")
        with (root_vault / _write(root_vault, "Harbour budget", note_type="insight")).open("a", encoding="utf-8") as page:
            page.write(f"\nThe zebra lantern costs more than [[{moved.removesuffix('.md')}]].\n")
        plan = curation.propose(root_vault, {"version": 1, "title": "Rename", "steps": [
            {"step_id": "move", "kind": "move", "args": {
                "old_path": moved, "new_path": "Insights/Pier runbook.md"}},
            {"step_id": "repoint", "kind": "repoint-links", "args": {}}]})
        done = curation.apply(
            root_vault, run_id=plan["run_id"], plan_id=plan["plan_id"], why="Approved.",
            expected_plan_fingerprint=plan["plan_fingerprint"])
        while done["phase"] == "executing":
            done = curation.resume(root_vault, run_id=plan["run_id"], plan_id=plan["plan_id"])
        whole = curation.propose_compensation(root_vault, run_id=plan["run_id"])["plan"]
    find.clear_cache()
    _withhold_from_external(root_vault, "Insights/Another page.md")
    # The dispatcher's own check leaves out most of it too, so ask the module that builds the answer.
    with request_scope(RESTRICTED_WRITER):
        undo = curation.propose_compensation(root_vault, run_id=plan["run_id"])["plan"]
    assert "zebra lantern" in str(whole["steps"])
    assert "zebra lantern" not in str([undo["steps"], undo["binding_manifest"]])
    # Both pages are readable, but the owner can have opened them because the plan took a line out.
    assert [(step["kind"], step["args"]) for step in undo["steps"]] == [
        ("unrepoint-links", egress.UNAVAILABLE_REFERENCE), ("unmove", egress.UNAVAILABLE_REFERENCE)]

    def refusal() -> str:
        with request_scope(RESTRICTED_WRITER), pytest.raises(curation.CurationError) as refused:
            writer_lease.invoke_command(
                MAINTAIN, root_vault, mode="curation", curation_action="propose-compensation", run_id=plan["run_id"])
        return str(refused.value)

    _withhold_from_external(root_vault, HIDDEN)
    find.clear_cache()
    hidden = refusal()
    assert hidden.startswith("CURATION_BINDING_STALE") and "Harbour" not in hidden
    (root_vault / HIDDEN).unlink()
    find.clear_cache()
    assert refusal() == hidden


@pytest.mark.parametrize("identity, moves", [("01" * 16, False), (None, True)])
def test_a_move_that_would_add_to_a_hidden_name_is_refused_when_it_is_planned(
    root_vault: Path, monkeypatch, identity: str | None, moves: bool
) -> None:
    """The name followed the title already, so the plan was made and only its application was refused, for every page."""
    page = "Research/Review of Insights Harbour budget.md"
    note_type = note_types.Basis(root_vault).resolve("research-note").require()
    monkeypatch.setattr(note, "planned_destination", lambda *_args, **_kwargs: "Research/Meadow/Any.md")
    _withhold_from_external(root_vault, HIDDEN)

    def planned() -> str | None:
        return relocate.planned_path(
            root_vault, page, note_type, LINKED_TITLE, relocate.Names(root_vault), project="meadow", identity=identity)

    with request_scope(RESTRICTED_WRITER):
        if moves:  # A page without an identity keeps its name in the other folder.
            assert planned() == "Research/Meadow/Review of Insights Harbour budget.md"
        else:
            with pytest.raises(ValueError, match=egress.TITLE_NOT_READABLE):
                planned()
    with library_scope():
        assert planned() == "Research/Meadow/Review of Insights Harbour budget.md"
        taken = root_vault / "Research/Meadow/Review of Insights Harbour budget.md"
        taken.parent.mkdir(parents=True, exist_ok=True)
        taken.write_text("---\ntype: research-note\n---\n\nText.\n", encoding="utf-8")
    with request_scope(RESTRICTED_WRITER), pytest.raises(ValueError, match=egress.TITLE_NOT_READABLE):
        planned()


def test_a_place_can_have_a_space_in_its_folder_or_no_folder() -> None:
    """Elsewhere such a text can be a sentence. A stored plan names a page with it."""
    for place in ("Harbour Works/Plan of the quay.md", "Plan of the quay.md"):
        assert egress._names_a_file(place) is None
        assert egress._names_a_file(place, place=True) == place


def test_a_save_of_a_page_that_a_note_links_answers_alike_beside_a_withheld_page_of_its_name(tmp_path: Path) -> None:
    """The visible note's link connects the new page. A withheld namesake made it ambiguous, so the save was refused."""

    def answer(held: str) -> tuple[str, list[str]]:
        legacy = _legacy_vault(tmp_path / held)
        notes = legacy / "Knowledge Base/Notes"
        text = "---\ntype: insight\ntitle: {0}\nstatus: active\n---\n\n# {0}\n\n" + UNIT
        for page, body in (("Insights/a.md", text.format("Tide log") + "\n## Relations\n\n- supports [[guess]]\n"),
                           ("Patterns/guess.md", text.format("Quarry"))):
            if held == "withheld" or page != "Patterns/guess.md":
                (notes / page).parent.mkdir(exist_ok=True)
                (notes / page).write_text(body, encoding="utf-8")
        _withhold_from_external(legacy, "Notes/Patterns/guess.md")
        find.clear_cache()
        with request_scope(RESTRICTED_WRITER):
            preview = note.note(legacy, validate_only=True, content=UNIT, note_type="insight", title="Guess", slug="guess")
        return preview.destination, [finding.code for finding in preview.contract_result.findings]

    assert answer("withheld") == answer("absent")

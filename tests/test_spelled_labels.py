"""A label in another spelling, or with a slip of the keyboard, never stops a save.

Defect: a source sent with the plural of its kind was refused, although the refusal itself named the kind it meant.
Each test sends words through the public tools, so the check of the call and the writer are both on the way.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import re

import pytest
import yaml
from fastmcp import Client
from test_collection_store_service import service as service  # noqa: F401
from test_collection_store_summary import sqlite_text
from test_collection_store_writer import CID, manifest_path, manifest_text
from test_download_files_is_a_read import _server
from test_records_receipt_names_the_row import served as served  # noqa: F401

from evermatter import (
    add,
    adoption_run,
    document_forms,
    note,
    note_types,
    observe_memory,
    project_keys,
    relation_registry,
    semantic_labels,
    semantic_language_registry,
    semantic_units,
    sensitivity_classes,
    set_frontmatter_field,
    source_taxonomy,
    word_match,
    write_intake,
)
from evermatter import server as server_module
from evermatter.vocabulary import registry

KB = "Knowledge Base"
OPTIONS = "    count: {type: integer}\n    hull: {type: enum, enum: [wood, glass-fibre]}\n"


def _plural(word: str) -> str:
    return f"{word[:-1]}ies" if word.endswith("y") else word if word.endswith("s") else f"{word}s"


#: The usual spellings of a listed word, each as one function of the word.
SPELLINGS = {
    "plural": _plural,
    "capitals and spaces": lambda word: re.sub(r"[-_]", " ", word).upper(),
    "the other separator": lambda word: word.replace("-", "_") if "-" in word else word.replace("_", "-").title(),
    "no separator": lambda word: re.sub(r"[-_]", "", word),
}
#: What a person's own list takes, such as projects and the options of a record field.
OWN_SPELLINGS = {name: SPELLINGS[name] for name in ("capitals and spaces", "the other separator")}


def _call(mcp, *calls, refused: int | None = None):
    """The replies to `calls`, each a tool name with its arguments, sent by one client in order; only `refused` may fail."""
    async def run():
        async with Client(mcp) as client:
            return [(await client.call_tool(tool, arguments, raise_on_error=False)).structured_content
                    for tool, arguments in calls]

    replies = asyncio.run(run())
    for at, ((_tool, arguments), reply) in enumerate(zip(calls, replies, strict=True)):
        assert ("error" in reply) == (at == refused), (arguments, reply)
    return replies


def _page(vault, title: str) -> str:
    """The stored text of the page saved under `title`; a source's file name starts with its date."""
    (path,) = [path for path in (vault / KB).rglob("*.md")
               if path.stem.casefold().replace("-", " ").endswith(title.casefold())]
    return path.read_text(encoding="utf-8")


def _fields(vault, title: str) -> dict:
    """The stored fields of the page saved under `title`."""
    return yaml.safe_load(_page(vault, title).split("\n---\n", 1)[0].removeprefix("---\n"))


def _dealt(words, count: int) -> list[str]:
    """`count` words, each of `words` in turn."""
    words = list(words)
    return [words[at % len(words)] for at in range(count)]


@pytest.mark.parametrize("spell", SPELLINGS.values(), ids=SPELLINGS)
def test_every_shipped_kind_of_source_and_label_takes_its_usual_spellings(vault, monkeypatch, spell) -> None:
    taxonomy = source_taxonomy.core_taxonomy()
    kinds = [key for key, kind in taxonomy.kinds.items() if not kind.reserved_path and not kind.unchosen]
    domains = _dealt(taxonomy.domains, len(kinds))
    forms = _dealt(registry.load(document_forms.SPEC, vault).entries, len(kinds))
    classes = _dealt(sensitivity_classes.active_keys(None), len(kinds))
    replies = _call(_server(vault, monkeypatch), *(("save_source", {
        "title": f"Harbour {at}", "content": f"Tide {at} came in.", "url": f"https://example.org/{at}",
        "source_kind": spell(kind), "domain": spell(domains[at]), "document_form": spell(forms[at]),
        "sensitivity": [spell(classes[at])],
    }) for at, kind in enumerate(kinds)))

    for at, kind in enumerate(kinds):
        stored = _fields(vault, f"Harbour {at}")
        assert (stored["source_type"], stored["domain"], stored["document_form"], stored["sensitivity"]) == (
            kind, domains[at], forms[at], [classes[at]])
        # A plain other spelling needs no remark.
        assert "read from" not in replies[at]["user_summary"] and "close to" not in replies[at]["user_summary"]
    assert not source_taxonomy.load_taxonomy(vault).kinds.keys() - taxonomy.kinds.keys()


@pytest.mark.parametrize("spell", SPELLINGS.values(), ids=SPELLINGS)
def test_a_note_takes_the_usual_spellings_of_its_type_status_and_project(vault, monkeypatch, spell) -> None:
    project_keys.register_project_key(vault, "harbour-works")
    sent = [("research-note", "active"), ("research-note", "draft"), ("insight", "active"), ("insight", "draft")]
    replies = _call(_server(vault, monkeypatch), *(("create_note", {
        "title": f"Tide table {at}", "content": f"Tide {at} rises at noon.\n\n## Observations\n\n- [fact] Tide {at} rises at noon.",
        "type": spell(kind), "project": (spell if spell in OWN_SPELLINGS.values() else str)("harbour-works"), "fields": {"status": spell(status)},
        "unlinked_reason": "The first note about tides.",
    }) for at, (kind, status) in enumerate(sent)))

    for at, (kind, status) in enumerate(sent):
        stored = _fields(vault, f"Tide table {at}")
        assert (stored["type"], stored["status"]) == (kind, status)
        assert (stored.get("project") or stored["projects"][0]) == "harbour-works"
        assert "read from" not in replies[at]["user_summary"]


@pytest.mark.parametrize("spell", SPELLINGS.values(), ids=SPELLINGS)
def test_a_line_takes_the_usual_spellings_of_its_kind_relation_and_verdict(vault, monkeypatch, spell) -> None:
    language = semantic_language_registry.core_registry()
    kinds = observe_memory._admitted_kind_keys(language, projects=(), page_type="insight")
    relations = [key for key, item in relation_registry.core_registry().core.items()
                 if not (item.source_kinds or item.target_kinds or item.page_types or item.projects or item.origins)
                 and item.status != "deprecated"]
    verdicts = language.label_keys(semantic_labels.VERDICTS)
    count = max(len(kinds), len(verdicts), 6)
    mcp = _server(vault, monkeypatch)
    _call(mcp, ("create_note", {
        "title": "Harbour gate", "type": "insight", "unlinked_reason": "The first note about the gate.",
        "content": "The harbour has one gate.\n\n## Observations\n\n- [fact] The harbour has one gate."}))
    _call(mcp, *(("add_observation", {
        "note": "Harbour gate", "category": "fact", "text": f"The gate opened {at} times.",
        "kind": spell(_dealt(kinds, count)[at]),
    }) for at in range(count)), *(("add_observation", {
        "note": "Harbour gate", "category": "fact", "text": f"The gate closed {at} times.", "kind": "hypothesis",
        "verdict": spell(verdict),
    }) for at, verdict in enumerate(verdicts)))

    text = _page(vault, "Harbour gate")
    units = semantic_units.parse_semantic_units(text.split("\n---\n", 1)[1]).rich_units
    assert {unit.kind for unit in units} == set(kinds)
    for verdict in verdicts:
        assert f"verdict: {verdict}" in text
    core = relation_registry.core_registry()
    assert {observe_memory._canonical_relations([{"kind": spell(key), "target": "x"}], core)[0][0]
            for key in relations} == set(relations)


@pytest.mark.parametrize("sent, kept, says", [
    ("invioce", "invoice-receipt", "Its kind is invoice-receipt, read from 'invioce'"),
    ("correspondance", "correspondance", "Its kind is the new correspondance, close to the known correspondence"),
    ("recipe", "recipe", "Its kind is the new recipe, close to the known invoice-receipt"),
    ("plan", "plan", None),
])
def test_a_word_near_a_known_kind_is_saved_and_the_first_line_says_as_what(vault, monkeypatch, sent, kept, says) -> None:
    """`recipe` is a word of its own, so nothing decides for the caller; the reply names the call that does."""
    (reply,) = _call(_server(vault, monkeypatch), ("save_source", {
        "title": "Harbour paper", "content": "The tide came in.", "source_kind": sent, "url": "https://example.org/a"}))

    assert _fields(vault, "Harbour paper")["source_type"] == kept
    first = reply["user_summary"]
    if says is None:
        assert "close to" not in first and "read from" not in first
    else:
        assert says in first and "files.reclassify" in first


def test_a_new_kind_near_one_with_a_privacy_label_keeps_that_label(vault, monkeypatch) -> None:
    """A letter too few must not file private material as open, on this save or the next one of that word."""
    overlay = vault / KB / "_Schema/source-taxonomy.yaml"
    overlay.write_text("schema_version: 1\nsource_kinds:\n  payslip:\n    label: Payslip\n    path_label: Payslips\n"
                        "    sensitivity: [financial]\ndomains: {}\n", encoding="utf-8")
    first, _second = _call(_server(vault, monkeypatch), *(("save_source", {
        "title": f"Harbour pay {at}", "content": f"Pay of month {at}.", "source_kind": "paylip"}) for at in (1, 2)))

    assert [_fields(vault, f"Harbour pay {at}")["sensitivity"] for at in (1, 2)] == [["financial"], ["financial"]]
    assert "close to the known payslip" in first["user_summary"] and "financial" in first["user_summary"]


@pytest.mark.parametrize("sent", [
    "medcal-letter", "emdical-letter", "edical-letter", "medical-recort", "medical-repord", "therapy-2027", "daery"])
def test_every_near_private_kind_gives_its_label(vault, sent: str) -> None:
    """Defect: a slip in the first letter, in a number or between two private kinds filed private material as open."""
    (vault / KB / "_Schema/source-taxonomy.yaml").write_text(
        "schema_version: 1\nsource_kinds:\n" + "".join(
            f"  {key}:\n    label: {key}\n    path_label: {key}\n    sensitivity: [health]\n"
            for key in ("medical-letter", "medical-report", "medical-record", "therapy-2026", "diary")) + "domains: {}\n", encoding="utf-8")

    resolution = source_taxonomy.load_taxonomy(vault).resolve_kind(sent)
    assert resolution.sensitivity == ("health",) and resolution.key == sent
    assert "the privacy label of the kinds close to it (health)" in source_taxonomy.read_as(resolution)


@pytest.mark.parametrize("sent, near", [("rticle", "article"), ("orrespondence", "correspondence")])
def test_a_new_kind_near_an_open_one_always_says_so(sent: str, near: str) -> None:
    """Defect: a slip in the first letter became a kind of its own and the reply did not say it."""
    resolution = source_taxonomy.core_taxonomy().resolve_kind(sent)

    assert resolution.key == sent and f"close to the known {near}" in source_taxonomy.read_as(resolution)


@pytest.mark.parametrize("own, sent", [
    ("screenshot", "screenshots"), ("custom", "customs"), ("glass", "glasses"), ("good", "goods"), ("new", "news"), ("arm", "arms"), ("co-op", "coop")])
def test_another_form_of_a_word_that_a_person_added_is_read_and_named(vault, own: str, sent: str) -> None:
    """Defect: a source about `customs` was filed under the person's own `custom`, and the reply did not say it."""
    entry = f"  {own}:\n    label: {own}\n"
    (vault / KB / "_Schema/source-taxonomy.yaml").write_text(
        f"schema_version: 1\nsource_kinds:\n{entry}    path_label: {own}\ndomains:\n{entry}", encoding="utf-8")
    taxonomy = source_taxonomy.load_taxonomy(vault)

    read, corrected = taxonomy.resolve_kind(sent), taxonomy.resolve_kind(sent, own)
    assert (read.key, read.slip_from) == (own, sent) and f"read from {sent!r}" in source_taxonomy.read_as(read)
    assert (corrected.key, corrected.close_match) == (sent, own), "a correction takes the word as it was sent"
    subject = taxonomy.resolve_domain(sent)
    assert (subject.key, subject.close_match) == (sent, own), "a subject was never refused, so it stays as sent"
    exact = taxonomy.resolve_kind(own.upper())
    assert (exact.key, exact.slip_from) == (own, None), "case alone is no other word"


def test_only_a_shipped_word_is_read_in_the_plural_without_a_remark() -> None:
    spellings = word_match.known(["custom", "insight"])

    assert word_match.same_word("customs", spellings, ["insight"]) is None
    assert word_match.same_word("insights", spellings, ["insight"]) == "insight"
    assert word_match.meant_word("customs", spellings, ["insight"]) == "custom"


def test_a_slip_of_a_shipped_kind_near_an_own_private_one_is_not_filed_as_open(vault) -> None:
    (vault / KB / "_Schema/source-taxonomy.yaml").write_text(
        "schema_version: 1\nsource_kinds:\n  correspondents:\n    label: Correspondents\n"
        "    path_label: Correspondents\n    sensitivity: [health]\ndomains: {}\n", encoding="utf-8")

    read = source_taxonomy.load_taxonomy(vault).resolve_kind("correspondenc")
    assert (read.key, read.sensitivity) == ("correspondenc", ("health",))


@pytest.mark.parametrize("sent, kind, labels", [
    ("lab-notes", "lab-note", {"health"}), ("wills", "will", {"identity"}), ("lab-nota", "lab-nota", {"health", "identity"})])
def test_a_word_near_two_private_kinds_keeps_the_label_of_the_one_it_means(vault, sent, kind, labels) -> None:
    """Defect: the plural of a private kind became a new kind with the label of the other private kind only."""
    own = {"lab-note": "health", "law-note": "identity", "will": "identity", "bill": "financial"}
    (vault / KB / "_Schema/source-taxonomy.yaml").write_text("schema_version: 1\nsource_kinds:\n" + "".join(
        f"  {key}:\n    label: {key}\n    path_label: {key}\n    sensitivity: [{label}]\n"
        for key, label in own.items()) + "domains: {}\n", encoding="utf-8")

    read = source_taxonomy.load_taxonomy(vault).resolve_kind(sent)
    assert (read.key, set(read.sensitivity or read.close_sensitivity)) == (kind, labels)


def test_the_correction_that_the_reply_names_takes_the_word_as_sent(vault, monkeypatch) -> None:
    """Defect: the call that the reply gave read `customs` as `custom` again, so the source could not get its kind."""
    (vault / KB / "_Schema/source-taxonomy.yaml").write_text(
        "schema_version: 1\nsource_kinds:\n  custom:\n    label: Custom\n    path_label: Custom\ndomains: {}\n",
        encoding="utf-8")
    mcp = _server(vault, monkeypatch)
    (saved,) = _call(mcp, ("save_source", {"title": "Harbour form", "source_kind": "customs", "content": "The tide came in."}))
    assert _fields(vault, "Harbour form")["source_type"] == "custom" and "read from 'customs'" in saved["user_summary"]

    _call(mcp, ("manage_memory", {"operation": "files.reclassify", "arguments": {
        "path": saved["cite_as"][0], "source_kind": "customs", "reason": "It is a customs form"}}))
    assert _fields(vault, "Harbour form")["source_type"] == "customs"


def test_a_plural_of_a_persons_own_privacy_label_is_not_that_label(vault) -> None:
    (vault / KB / "_Schema/sensitivity-classes.yaml").write_text(
        "schema_version: 1\nentries:\n  partner:\n    label: Partner\n    description: About a partner.\n", encoding="utf-8")

    assert sensitivity_classes.validated(vault, ["Partner"]) == ("partner",)
    with pytest.raises(sensitivity_classes.SensitivityError):
        sensitivity_classes.validated(vault, ["partners"])


@pytest.mark.parametrize("fields, refused", [
    ({"check_by": "2026-03-01"}, True), ({"verdict": "refuted"}, True),
    ({"relations": [{"kind": "contradicts", "target": "Harbour wall"}]}, True), ({"verdict": "untested"}, False), ({}, False)])
def test_an_unknown_kind_beside_a_field_that_needs_one_is_refused_before_it_waits(vault, fields, refused) -> None:
    """Defect: the save waited in the queue and then failed, because a line without a kind holds no such field."""
    page = vault / KB / "Notes/Insights/harbour-gate.md"
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text("---\ntype: insight\n---\n\n# Harbour gate\n", encoding="utf-8")

    refusal = observe_memory.new_unit_kind_refusal(
        vault, page.relative_to(vault).as_posix(), {"type": "insight"}, kind="panorama", category="fact", **fields)
    assert (getattr(refusal, "code", None) == "UNSUPPORTED_SEMANTIC_KIND") is refused


def test_a_near_word_of_a_privacy_label_is_named_and_not_taken(vault) -> None:
    """Another class has other readers: `personal` beside `personnel` is no slip that a save may decide."""
    with pytest.raises(sensitivity_classes.SensitivityError, match="health"):
        sensitivity_classes.validated(vault, ["helth"])


def test_a_slip_of_a_shipped_word_saves_and_says_what_it_was_read_as(vault, monkeypatch) -> None:
    (note,) = _call(
        _server(vault, monkeypatch),
        ("create_note", {"title": "Harbour slip", "type": "inisght", "fields": {"status": "atcive"},
                         "content": "The tide rises.\n\n## Observations\n\n- [fact] The tide rises.",
                         "unlinked_reason": "The first note about tides."}))

    stored = _fields(vault, "Harbour slip")
    assert (stored["type"], stored["status"]) == ("insight", "active")
    assert "Its type is insight" in note["user_summary"] and "Its status is active, read from 'atcive'" in note["user_summary"]


def test_a_word_that_is_no_kind_of_claim_does_not_stop_a_line_that_has_its_category(vault, monkeypatch) -> None:
    mcp = _server(vault, monkeypatch)
    _created, reply = _call(
        mcp,
        ("create_note", {"title": "Harbour gate", "type": "insight", "unlinked_reason": "The first note about the gate.",
                         "content": "The harbour has one gate.\n\n## Observations\n\n- [fact] The harbour has one gate."}),
        ("add_observation", {"note": "Harbour gate", "category": "fact", "kind": "panorama", "text": "The gate is green."}))

    assert "- [fact] The gate is green." in _page(vault, "Harbour gate")
    assert "'panorama' is no kind of claim" in reply["user_summary"]


def test_a_status_that_the_type_does_not_list_is_refused_with_the_list(vault, monkeypatch) -> None:
    """`finished` must not become `active`: the page would say the opposite of what was said."""
    (reply,) = _call(_server(vault, monkeypatch), ("create_note", {
        "title": "Harbour slip", "type": "insight", "fields": {"status": "finished"},
        "content": "The tide rises.\n\n## Observations\n\n- [fact] The tide rises.",
        "unlinked_reason": "The first note about tides."}), refused=0)

    assert "must be one of" in str(reply) and "finished" in str(reply)


@pytest.mark.parametrize("sent, entry", [
    ("report", "record"), ("figure", "failure"), ("contacts", "contracts"), ("recoding", "recording"), ("funding", "finding"),
    ("collection", "correction"), ("product", "project"), ("cause", "case"), ("plain", "plan"), ("matrix", "metric"),
    ("contact_list", "contract_list"), ("patient_record", "patent_record"), ("lighting-plan", "lightning-plan"),
    ("moral_notes", "morale_notes"), ("trial", "trail"), ("phase-10", "phase-1-0"), ("unconfirmed", "confirmed"),
])
def test_a_word_of_its_own_is_never_read_as_a_near_entry(sent: str, entry: str) -> None:
    """A wrong label that nobody notices is worse than a question, so nearness alone reads nothing."""
    spellings = word_match.known([entry])

    assert word_match.same_word(sent, spellings) is word_match.typed_slip(sent, spellings, [entry]) is None


def test_a_slip_is_read_only_as_an_entry_that_evermatter_ships() -> None:
    """Defect: a word one letter from a person's own entry took that entry, such as `marital` beside `martial`."""
    spellings = word_match.known(["martial", "screenshot"])

    assert word_match.typed_slip("screnshot", spellings, ["screenshot"]) == "screenshot"
    assert word_match.typed_slip("marital", spellings, ["screenshot"]) is None


@pytest.mark.parametrize("sent, options", [
    ("<10", ["5-10", ">10"]), (">18", ["<18", "18-65"]), ("B-", ["A+", "A-", "B+"]), ("O-", ["O+"]), ("-5", ["0", "5"]),
    ("1.5", ["1", "15"]), ("€100", ["$100"]), ("re-signed", ["resigned"]), ("C#", ["C"]), ("Ms", ["M", "F"]), ("uses", ["US"]),
    ("level -1", ["level 1"]), ("10²", ["102"]), ("mW", ["MW"]), ("Mb", ["MB"]), ("williams", ["william"]), ("atlas-1-2", ["atlas-12"]), ("release-11", ["release-1-1"]), ("canvas", ["canva"]),
])
def test_two_entries_of_a_person_are_never_one_word(sent: str, options: list[str]) -> None:
    """Defect: signs, decimal points and a final `s` were dropped, so a row stored the opposite of what was said."""
    assert word_match.same_spelling(sent, word_match.known(options)) is None
    if not sent.isalpha() and sent != "re-signed":
        assert word_match.same_word(sent, word_match.known(options)) is None


def test_a_project_near_another_one_stays_its_own_project(vault) -> None:
    project_keys.register_project_key(vault, "william")

    with word_match.notes() as said:
        assert project_keys.meant_keys(vault, ["williams", "William"]) == ["williams", "william"]
    assert "the new williams, close to the known william" in said[0] and len(said) == 1


def _rule(vault, selector: str) -> None:
    scopes = vault / KB / "_Governance/scopes"
    scopes.mkdir(parents=True, exist_ok=True)
    (scopes / "harbour.yaml").write_text(
        f"governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FAV\n{selector}\n", encoding="utf-8")


def _closed_folder(vault, folder: str) -> None:
    (vault / KB / "_access.yaml").write_text(f"excluded:\n  - {folder}\n", encoding="utf-8")


@pytest.mark.parametrize("selector", [
    "projects: [harbour]", "exclude: {projects: [harbour]}\npaths: ['**']", "paths: ['Notes/Research/Harbour/**']",
    "paths: ['**/Harbour/**']", "paths: ['*Harbour*']", "paths: ['Notes/*/Harbour/**']",
    "paths: ['Notes/Research/[Hh]arbour/**']", None])
def test_a_slip_of_a_project_under_an_access_rule_is_refused_by_every_save(vault, owner_scope, selector) -> None:
    """Defect: `harbor` beside `harbour` became a project of its own, so the rule on `harbour` did not hold for the page."""
    project_keys.register_project_key(vault, "harbour")
    known = note.note(vault, content="# The tide\n\n- [fact] It came in.", title="The tide", note_type="insight", project="harbour")
    _closed_folder(vault, "Notes/Research/Harbour") if selector is None else _rule(vault, selector)
    before = (vault / known.path).read_bytes()

    with pytest.raises(note.NoteError, match="'harbour'") as refused:
        note.note(vault, content="# The ebb\n\n- [fact] It went out.", title="The ebb", note_type="insight", project="harbor")
    assert refused.value.code == "PROJECT_KEY_TYPO"
    with pytest.raises(add.AddError) as source:
        add.plan_projects(vault, ["harbor"])
    with pytest.raises(set_frontmatter_field.SetFrontmatterError) as edit:
        set_frontmatter_field.set_frontmatter_field(vault, path=known.path, field="project", value="harbor", why="a slip")
    assert edit.value.code == "PROJECT_KEY_TYPO" and "'harbour'" in edit.value.reason and "'harbour'" in source.value.reason
    # A curation plan edits a pointer field and moves a page with fields through these two.
    with pytest.raises(set_frontmatter_field.SetFrontmatterError, match="PROJECT_KEY_TYPO|'harbour'"):
        set_frontmatter_field.set_pointer_field(
            vault, path=known.path, field="project", value="harbor", why="a slip", expected_hash=None, validate_only=True)
    with pytest.raises(set_frontmatter_field.SetFrontmatterError, match="PROJECT_KEY_TYPO|'harbour'"):
        set_frontmatter_field.pointer_patch_writes(vault, {"project": "harbor"})
    with pytest.raises(project_keys.ProjectKeyTypoError):
        project_keys.plan_project_keys(vault, ["harbor"])
    for mixed in (["harbor", ""], ["", "harbor"], ["harbor", None], [None, "harbor"]):
        with pytest.raises(set_frontmatter_field.SetFrontmatterError):
            set_frontmatter_field.set_frontmatter_field(vault, path=known.path, field="projects", value=mixed, why="a slip")
        with pytest.raises(set_frontmatter_field.SetFrontmatterError):
            set_frontmatter_field.pointer_patch_writes(vault, {"projects": mixed})
    assert (vault / known.path).read_bytes() == before
    assert "harbor" not in project_keys.load_project_registry(vault).project_to_folder


def test_a_rule_that_judges_both_projects_alike_stops_no_new_project(vault) -> None:
    project_keys.register_project_key(vault, "harbour")
    _rule(vault, "projects: [quay]\npaths: ['Notes/**', '**/Private/**', '*.pdf', 'Notes/*/Quay/**']")
    _closed_folder(vault, "Notes/Private")
    assert project_keys.meant_keys(vault, ["harbor"]) == ["harbor"]


def test_a_rule_on_the_folder_of_a_type_of_the_vaults_own_counts_too(vault, monkeypatch) -> None:
    project_keys.register_project_key(vault, "harbour")
    own = dataclasses.replace(next(kind for kind in note_types.shipped() if kind.partition == "project"),
                              key="trial", folder="Notes/Trials")
    monkeypatch.setattr(note_types.Basis, "filed_by", lambda self, partition: (own,))
    _rule(vault, "paths: ['Notes/Trials/Harbour/**']")
    with pytest.raises(project_keys.ProjectKeyTypoError, match="'harbour'"):
        project_keys.meant_keys(vault, ["habor"])


def test_a_slip_of_a_source_kind_under_a_wildcard_rule_is_refused(vault) -> None:
    taxonomy = source_taxonomy.load_taxonomy(vault)
    _rule(vault, f"paths: ['**/{taxonomy.resolve_kind('receipt').path_label}/**']")
    with pytest.raises(source_taxonomy.KindTypoError):
        taxonomy.resolve_kind_for_write("recpt", vault)


def test_a_retired_source_kind_is_no_slip_of_itself(vault) -> None:
    """Defect: with a rule on a part of its folder the kind was refused, and the advice was to send the same word."""
    registry = vault / KB / "_Schema" / "source-taxonomy.yaml"
    front = yaml.safe_load(registry.read_text(encoding="utf-8")) if registry.exists() else {"version": 1}
    front.setdefault("source_kinds", {})["tidebook"] = {
        "description": "a book of tides", "path_label": "Tidebooks", "status": "deprecated"}
    registry.write_text(yaml.safe_dump(front), encoding="utf-8")
    _closed_folder(vault, "Sources/Tidebooks/Private")
    taxonomy = source_taxonomy.load_taxonomy(vault)

    assert taxonomy.resolve_kind_for_write("tidebook", vault).key == "tidebook"
    with pytest.raises(source_taxonomy.KindTypoError, match="'tidebook'"):
        taxonomy.resolve_kind_for_write("tidebok", vault)


def test_a_slip_of_a_source_kind_under_a_folder_rule_is_refused(vault) -> None:
    taxonomy = source_taxonomy.load_taxonomy(vault)
    assert taxonomy.resolve_kind_for_write("recipe", vault).key == "recipe"
    known = taxonomy.resolve_kind("receipt")
    _closed_folder(vault, f"Sources/{known.path_label}")
    with pytest.raises(source_taxonomy.KindTypoError, match=repr(known.key)):
        taxonomy.resolve_kind_for_write("recipe", vault)
    assert taxonomy.resolve_kind_for_write("receipt", vault).key == known.key


def test_a_verdict_that_nobody_gave_leaves_a_new_line_open(vault, monkeypatch) -> None:
    """Defect: a hypothesis sent with the verdict `unconfirmed` was refused, although the word says that there is none."""
    _created, reply = _call(
        _server(vault, monkeypatch),
        ("create_note", {"title": "Harbour gate", "type": "insight", "unlinked_reason": "The first note about the gate.",
                         "content": "The harbour has one gate.\n\n## Observations\n\n- [fact] The harbour has one gate."}),
        ("add_observation", {"note": "Harbour gate", "category": "fact", "kind": "hypothesis", "verdict": "unconfirmed",
                             "text": "The gate sticks at low tide."}))

    text = _page(vault, "Harbour gate")
    assert "The gate sticks at low tide." in text and "verdict:" not in text
    assert "The line has no verdict yet, because 'unconfirmed' says so" in reply["user_summary"]


@pytest.mark.parametrize("source_kind, domain", [("invioce", None), ("research-report", "helath")])
def test_a_folder_rule_is_never_read_from_a_slip(source_kind: str, domain: str | None) -> None:
    """A rule files a whole folder, so its caller confirms the word."""
    with pytest.raises(adoption_run.AdoptionRunError, match="close to 'invoice-receipt'|domain 'health'"):
        adoption_run._resolve_classification(source_taxonomy.core_taxonomy(), source_kind, domain)


def _rows_take_every_spelling_of_an_option(mcp, collection: str) -> None:
    sent = [(option, spell(option)) for option in ("wood", "glass-fibre") for spell in OWN_SPELLINGS.values()]
    # One client sends all: the store is served while its first client is connected.
    *added, found = _call(mcp, *(("add_record", {
        "collection": collection, "item": {"title": f"Boat {at}", "hull": word}, "why": "Track boats",
    }) for at, (_option, word) in enumerate([*sent, ("", "glass-fiber")])), ("query_records", {
        "collection": collection, "columns": ["title", "hull"], "filters": [{"column": "title", "op": "CONTAINS", "value": "Boat"}]}), refused=len(sent))

    stored = {row["title"]: row["hull"] for row in found["rows"]}
    assert stored == {f"Boat {at}": option for at, (option, _word) in enumerate(sent)}
    assert "glass-fibre" in json.dumps(added[-1]["error"])  # an option is the row's fact, so a near word is asked


@pytest.mark.parametrize("service", [
    sqlite_text(manifest_text().replace("    count: {type: integer}\n", OPTIONS))], indirect=True)
def test_a_row_in_the_store_takes_the_usual_spellings_of_an_option(served, service) -> None:  # noqa: F811
    try:
        _rows_take_every_spelling_of_an_option(server_module.build_server(require_auth=False), CID)
    finally:
        write_intake.stop(service.root)


def test_a_row_in_files_takes_the_usual_spellings_of_an_option(vault, monkeypatch) -> None:
    mcp = _server(vault, monkeypatch)
    _call(mcp, ("manage_memory", {"operation": "records.create", "arguments": {
        "manifest_path": manifest_path(), "why": "Track boats", "scaffold": True,
        "manifest_text": manifest_text().replace("    count: {type: integer}\n", OPTIONS)}}))
    _rows_take_every_spelling_of_an_option(mcp, CID)


def test_an_operation_in_another_spelling_runs_and_a_near_word_does_not(vault, monkeypatch) -> None:
    """A near word of an operation can name another one, so the caller decides."""
    mcp = _server(vault, monkeypatch)
    _call(mcp, ("inspect_memory", {"operation": "RECORDS.Describe"}), ("list_review_items", {"queue": "Unprocessed Source"}))

    async def near():
        async with Client(mcp) as client:
            return (await client.call_tool("inspect_memory", {"operation": "records.descibe"}, raise_on_error=False))

    assert "INVALID_OPERATION" in json.dumps(asyncio.run(near()).structured_content)


@pytest.mark.parametrize("sent", ["atlas-3", "latlas-1", "atlas"])
def test_a_digit_or_a_first_letter_is_never_a_slip(sent: str) -> None:
    spellings = word_match.known(["atlas-1", "atlas-2"])

    assert word_match.same_word(sent, spellings) is word_match.typed_slip(sent, spellings, ["atlas-1", "atlas-2"]) is None


def test_a_word_between_two_entries_is_read_as_neither() -> None:
    spellings = word_match.known(["supported", "supporter"])

    assert word_match.near_words("supportex", spellings) == ("supported", "supporter")
    assert word_match.typed_slip("supportex", spellings, ["supported", "supporter"]) is None


@pytest.mark.parametrize("kind", ["source_kind", "relation"])
def test_no_shipped_word_is_read_as_another_shipped_word(kind: str) -> None:
    taxonomy, relations = source_taxonomy.core_taxonomy(), relation_registry.core_registry()
    spellings = (word_match.known(taxonomy.kinds, taxonomy.kind_aliases) if kind == "source_kind"
                 else word_match.known(relations.keys, relations.aliases))
    for word, entry in spellings.items():
        others = {spelling: other for spelling, other in spellings.items() if other != entry}
        assert word_match.same_word(word, others) is word_match.typed_slip(word, others, set(others.values())) is None, word

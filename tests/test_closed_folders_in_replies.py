"""No reply names, counts or imports a file in a folder that `_access.yaml` excludes, for the owner too.

The vaults of a pair have the same rules. Only the first one holds the closed files.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest
from _vault_backend import coordinator_url as coordinator_url
from _vault_backend import delete_page
from _vault_backend import vault_backend as vault_backend
from test_access_doors import (
    _logged,
    _owner,
    _regraph,
    _told,
    _twins,
)
from test_derived_identifier_egress import KB, NOTES, _call, _govern, _page, _text
from test_domain_profiles import _refresh

from evermatter import (
    activation_conventions,
    commands,
    context_views,
    lexstore,
    media_jobs,
    unit_corrections,
)
from evermatter.governance.principal import owner_principal, request_scope
from evermatter.vault import content_hash

SECRET = "tidemarkword"
CLOSED = f"{NOTES}/Closed/harbour.md"
OPEN = f"{NOTES}/lantern.md"
RULES = "excluded:\n  - Notes/Closed\n  - Attic\n  - .attic\n  - .hold/Attic\n  - Loose/shut.md\n"


def _closed() -> dict[str, str]:
    return {CLOSED: _page("Harbour", f"{SECRET} is the first line.", type="entity", entity_type="organization", aliases=["Quay"])}


def _open() -> dict[str, str]:
    body = "See [[harbour]] and [[Notes/Closed/harbour]].\n\n## Relations\n\nIt follows [[Closed/harbour]]."
    return {OPEN: _page("Lantern", body, type="insight")}


def _hidden_twins(tmp_path: Path, by: str, hidden: dict[str, str], beside: dict[str, str]) -> tuple[Path, Path]:
    """Two vaults of which the first holds the `hidden` files. A rule or the access file hides their folders from a restricted caller."""
    folders = ("Loose/Closed", "Notes/Closed", "Evidence/Closed")
    vaults = _twins(tmp_path, "excluded:\n" + "".join(f"  - {folder}\n" for folder in folders) if by == "access file" else "readonly: []\n",
                    hidden, beside)
    if by == "rule":
        for vault in vaults:
            _govern(vault, "external", ",".join(f"{folder}/**" for folder in folders))
    return vaults


def _check(vaults: tuple[Path, Path], calls: list[tuple[str, dict[str, Any]]]) -> None:
    for caller in ("", "external"):
        faults = _told(vaults, calls, caller)
        assert not faults, f"caller {caller or 'owner'}\n" + "\n\n".join(faults)


def test_a_draft_or_a_page_gets_no_suggestion_that_leads_to_a_closed_page(tmp_path: Path) -> None:
    vaults = _twins(tmp_path, RULES, _closed(), _open())
    _check(vaults, [
        ("connect_memory", {"operation": "suggest-relations", "path": OPEN}),
        ("connect_memory", {"operation": "suggest-relations", "draft_title": "Pier", "draft_body": "See [[harbour]] and [[Quay]]."}),
        ("review_memory", {"mode": "relation-queue", "limit": 50}),
    ])


MAP = [
    *(("read_memory", {"path": ref}) for ref in (context_views.MAP_REF, context_views.UNFILED_REF)),
    ("activate_context", {"turn": "What about the harbour and the quay?"}),
]


def test_the_map_and_the_context_hold_no_page_of_a_folder_that_was_closed_later(tmp_path: Path) -> None:
    vaults = _twins(tmp_path, "readonly: []\n", _closed(), _open())
    for command, arguments in MAP:
        for vault in vaults:
            _owner(vault, command, arguments)
    assert SECRET in json.dumps([_owner(vaults[0], *call) for call in MAP]), "the map must know the page before"
    for vault in vaults:
        (vault / KB / "_access.yaml").write_text(RULES, encoding="utf-8")
        lexstore.ensure_fresh(vault)  # Else a busy machine answers one vault before its word index has caught up.
    _check(vaults, MAP)


@pytest.mark.parametrize("rebuilt", [False, True], ids=["closed-later", "rebuilt-after"])
@pytest.mark.parametrize("room", [4000, 1], ids=["served", "omitted"])
def test_no_profile_or_skill_of_a_closed_folder_is_offered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, room: int, rebuilt: bool
) -> None:
    """The profile is served, or listed as left out for room. The lists come from before the closing, or from a rebuild."""
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    monkeypatch.setattr(unit_corrections, "REPLACEMENT_SECONDS", 30.0)  # A busy machine overruns the shipped limit.
    line = f"\n## Rules\n\n- [rule] Weigh the {SECRET} before the oven. ^weigh\n"
    skill = f"---\nname: {SECRET}\ndescription: Use for the {SECRET} of the oven.\n---\n\n# Steps\n\nWeigh first.\n"
    closed = {
        f"{NOTES}/Closed/baking.md": _page("Baking", line, type="profile", status="active", topics=["health"]),
        f"{KB}/Skills/{SECRET}/SKILL.md": skill,
    }
    limits = json.dumps({"schema_version": 1, "budgets": {"profile_lexical_floor": 1.0, "profiles_max_chars": room}})
    # A word that most profiles hold scores below zero, so the profiles of other domains make the words of the turn rare.
    line = "\n## Rules\n\n- [rule] The tide turns. ^turns\n"
    others = {
        f"{NOTES}/{domain}.md": _page(domain.title(), line, type="profile", status="active", topics=[domain])
        for domain in ("travel", "finance", "legal", "equipment", "software", "photography")
    }
    settings = activation_conventions.override_path(tmp_path).name
    vaults = _twins(tmp_path, "readonly: []\n", closed, {**_open(), **others, f"{KB}/_Schema/{settings}": limits})
    activation_conventions.clear_cache()
    for vault in vaults:
        _refresh(vault)
    calls = [
        ("read_memory", {"path": context_views.topic_ref("health")}),
        ("read_memory", {"path": context_views.MAP_REF}),
        ("activate_context", {"turn": f"which health rule of the oven says {SECRET}?"}),
    ]
    before = {command: _owner(vaults[0], command, arguments) for command, arguments in calls}
    block = before["activate_context"]["domain_profiles"]
    assert "Closed/baking" in json.dumps(block["profiles" if room > 1 else "omitted"]), "the control: the profile is there before"
    assert f"Skills/{SECRET}" in json.dumps(before), "the control: the skill is offered before"
    for vault in vaults:
        (vault / KB / "_access.yaml").write_text(f"{RULES}  - Skills/{SECRET}\n", encoding="utf-8")
        if rebuilt:
            _refresh(vault)
        lexstore.ensure_fresh(vault)  # Else a busy machine answers one vault before its word index has caught up.
    _check(vaults, calls)


def test_the_whole_media_status_names_no_closed_picture_and_is_the_owners(tmp_path: Path) -> None:
    vaults = _twins(tmp_path, "readonly: []\n", _closed(), _open())
    for vault, folders in zip(vaults, (("Open", "Closed"), ("Open",)), strict=True):
        store = media_jobs.MediaJobStore(vault)
        for folder in folders:
            picture = vault / NOTES / folder / f"{SECRET}-{folder}.png"
            picture.parent.mkdir(exist_ok=True)
            picture.write_bytes(b"x")
            store.enqueue(media_jobs.MediaJob(picture, picture.with_name(f"{picture.name}.md"), "image", do_ocr=True))
            assert store.mark(store.claim_next(), media_jobs.FAILED, f"no text in {picture.name}")
    asked = ("process_media", {"operation": "status"})
    assert f"{SECRET}-Closed" in json.dumps(_owner(vaults[0], *asked)), "the control: the picture is named before"
    for vault in vaults:
        (vault / KB / "_access.yaml").write_text(RULES, encoding="utf-8")
    told = json.dumps(_owner(vaults[0], *asked))
    assert f"{SECRET}-Closed" not in told and f"{SECRET}-Open" in told
    assert not _told(vaults, [asked], "external")


def test_a_creation_names_no_closed_origin(tmp_path: Path) -> None:
    vaults = _twins(tmp_path, RULES, _closed(), _open())
    asked = {"operation": "create-entity", "entity_type": "organization", "name": "Pier", "summary": "A pier.", "ref": CLOSED}
    for vault in vaults:
        assert "__error__" not in (answer := _owner(vault, "connect_memory", asked)), answer
        assert "harbour" not in _logged(vault)


LISTS = [
    *(("review_memory", {"mode": mode, "limit": 50}) for mode in (
        "attention", "activation", "stale", "contradiction", "unprocessed-sources", "relation-debt", "relation-queue")),
    ("review_memory", {"mode": "audit", "detail": "full"}),
    ("review_memory", {"mode": "upkeep"}),
    ("review_memory", {"mode": "evolution", "query": "harbour"}),
    *(("maintain_memory", {"mode": mode, "dry_run": True}) for mode in ("fix", "backfill-ids")),
    *(("maintain_memory", {"mode": mode}) for mode in ("capture-metadata", "tag-variants", "path-variants")),
    ("manage_memory_file", {"operation": "list", "path": KB, "recursive": True}),
    ("adopt_vault", {"mode": "scan-only"}),
    ("adopt_vault", {"mode": "scan-only", "path": NOTES}),
]


def test_a_list_answers_for_a_page_closed_later_as_for_one_that_is_gone(tmp_path: Path) -> None:
    """Each list read the page before. An index row that is left behind may still name it, as for a deleted page."""
    link = "See [[missing-page]] and [[lantern]].\n\n- [decision] Tide is at noon. ^one"
    closed = {
        CLOSED: _page("Harbour", f"{SECRET}. {link}", type="insight", status="active", updated="2020-01-01", tags=["quays"]),
        f"{KB}/Sources/Articles/Closed/tide.md": _page("Tide", SECRET, type="source"),
    }
    rules = RULES + "  - Sources/Articles/Closed\n"
    vaults = tuple(_twins(tmp_path / name, "readonly: []\n", closed, _open())[0] for name in ("closed", "gone"))
    for vault in vaults:
        answers = [_owner(vault, *call) for call in LISTS]
        assert "Closed/" in json.dumps(answers), "the lists must know the page before"
        (vault / KB / "_access.yaml").write_text(rules, encoding="utf-8")
    for path in closed:
        delete_page(vaults[1], path)  # In a store the file is only a copy of the page.
    for vault in vaults:
        _regraph(vault)
    faults = _told(vaults, LISTS)
    assert not faults, "\n\n".join(faults)


def test_a_scan_names_no_closed_folder_that_it_skips(tmp_path: Path) -> None:
    """The scan names each hidden folder that it does not enter, and each empty file. `Way` is a link to the folder."""
    closed = {"Loose/.attic/draft.md": SECRET, "Loose/empty.md": ""}
    vaults = _twins(tmp_path, "excluded:\n  - Loose/.attic\n  - Loose/empty.md\n", closed, _open() | {"Loose/.shed/x.md": "Open.", "Loose/open.md": "Open."})
    shutil.rmtree(vaults[1] / "Loose/.attic")
    for vault in vaults:
        (vault / "Way").symlink_to(vault / "Loose", target_is_directory=True)
    calls = [*(("browse_memory", {"path": path}) for path in ("", "Loose", "Way")),
             *(("adopt_vault", {"mode": "scan-only", "path": path}) for path in ("Loose", "Way"))]
    assert not (faults := _told(vaults, calls)), "\n\n".join(faults)
    assert ".shed" in json.dumps(_owner(vaults[0], *calls[0]))


def test_a_protected_original_of_a_closed_folder_is_not_released(vault: Path) -> None:
    local = owner_principal(surface="library")
    with request_scope(local):
        saved = commands.op_preserve_evidence(
            vault, scope="Archive", category="Raw", filename="tides.csv", content="hour,height\n1,2\n", raw_protection=True,
        )
    asked = {
        "operation": "grant", "scope": "standing", "path": saved["path"], "audience": "external",
        "raw_release": {"version": 1, "surface": "mcp", "issuer_family": "test-issuer", "purpose": None, "includes_location": True},
    }

    def grant(number: int, path: str) -> str:
        return _text(_call(vault, local, "govern_memory", **{**asked, "path": path, "grant_id": f"01ARZ3NDEKTSV4RRFFQ69G5FB{number}"}))

    folder = Path(saved["path"]).parent.relative_to(KB).as_posix()
    absent = saved["path"].replace("tides", "nothing")
    rules = vault / KB / "_access.yaml"
    rules.write_text(f"excluded:\n  - {folder}\n", encoding="utf-8")
    assert "protected original is unavailable" in (refused := grant(0, saved["path"])), refused
    assert refused == grant(0, absent)
    rules.unlink()
    assert "__error__" not in (granted := grant(1, saved["path"])), granted


@pytest.mark.parametrize("change", ["move", "delete", "delete the folder"])
def test_a_closed_page_that_links_to_an_open_one_is_in_no_answer_about_it(tmp_path: Path, change: str) -> None:
    """The link was derived while the folder was open. A move or a delete changes nothing in the closed folder."""
    page, reason = f"{NOTES}/Lamps/lantern.md", {"reason": "Tidied away."}
    linked = _page("Harbour", f"{SECRET} [[lantern]] and [[Notes/Lamps/lantern]], also Notes/Lamps/lantern.md.", type="insight")
    vaults = _twins(tmp_path, "readonly: []\n", {CLOSED: linked}, {page: _page("Lantern", "Open words.", type="insight")})
    asked = [("connect_memory", {"operation": "inbound-links", "path": page}), ("read_memory", {"path": page, "links": True})]
    before = [json.dumps(_owner(vaults[0], *call)) for call in asked]
    assert SECRET in before[0], before  # A vault of files gives a page's own link list no inbound part before an index run.
    for vault in vaults:
        (vault / KB / "_access.yaml").write_text(RULES, encoding="utf-8")
    _check(vaults, asked)
    move = {"operation": "move", "old_path": page, "new_path": f"{NOTES}/Lamps/pier.md", **reason}
    calls = {
        "move": [{**move, "validate_only": True}, move],
        "delete": [{"operation": "delete", "path": page, "confirm": True, **reason}],
        "delete the folder": [
            {"operation": "delete", "path": f"{NOTES}/Lamps", "recursive": True, "confirm": True, **reason}],
    }[change]
    faults = _told(vaults, [("manage_memory_file", call) for call in calls])
    assert not faults, "\n\n".join(faults)
    left = _owner(vaults[0], "read_memory", {"path": page})
    assert left.get("path") != page, f"the control: the change ran: {_owner(vaults[0], 'manage_memory_file', calls[-1])}"
    assert (vaults[0] / CLOSED).read_text(encoding="utf-8") == linked


@pytest.mark.parametrize("by", ["rule", "access file"])
def test_a_hidden_file_answers_as_none_under_each_path_that_leads_to_it(tmp_path: Path, by: str) -> None:
    """A doubled slash, a step up and a link lead to the same file as its plain path."""
    vaults = _hidden_twins(tmp_path, by, {"Loose/Closed/plain.txt": f"{SECRET}\n", f"{KB}/Evidence/Closed/rows.csv": f"a,b\n{SECRET},2\n"},
                           _open() | {"Loose/Open/o.md": "# O\n\nopen\n", "Loose/Closed/.keep": "", f"{KB}/Evidence/Closed/.keep": ""})
    for vault in vaults:
        (vault / "Loose/Way").symlink_to("Closed", target_is_directory=True)
        (vault / "Loose/one.txt").symlink_to("Closed/plain.txt")
        (vault / KB / "Evidence/Way").symlink_to("Closed", target_is_directory=True)
        (vault / "Aside").symlink_to("Loose", target_is_directory=True)
    paths = ("Loose/Closed/plain.txt", "Loose//Closed/plain.txt", "Loose/Open/../Closed/plain.txt", "Loose/Way/plain.txt", "Loose/one.txt",
             f"{KB}/Evidence//Closed/rows.csv", f"{KB}/Evidence/Way/rows.csv")
    calls = [call for path in paths for call in (
        ("manage_memory_file", {"operation": "list", "path": path}), ("process_media", {"operation": "status", "path": path}),
        ("query_dataset", {"path": path}), ("compile_source", {"sources": [path]}),
        *(("read_media", {"media": media, "path": path}) for media in ("video", "audio", "preview")))]
    calls += [call for folder in ("Loose/Way", "Aside") for call in (
        ("browse_memory", {"path": folder}), ("adopt_vault", {"mode": "scan-only", "path": folder}),
        ("manage_memory_file", {"operation": "list", "path": folder, "recursive": True}))]
    assert not (faults := _told(vaults, calls, "external")), "\n\n".join(faults)


@pytest.mark.parametrize("by", ["rule", "access file"])
def test_a_proposed_plan_reads_a_hidden_page_as_one_that_is_gone(tmp_path: Path, by: str) -> None:
    """The proposal told by its code whether the page exists, whether a guessed text stands in it, and whether a hash is its own."""
    hidden, page = next(iter(_closed().items()))
    vaults = _hidden_twins(tmp_path, by, _closed(), _open())

    def edit(old: str, expected: str) -> dict[str, Any]:
        return {"kind": "edit", "args": {"path": hidden, "why": "w", "operation": {
            "kind": "replace_string", "old_string": old, "new_string": "new", "expected_hash": expected,
            "relation_disposition": "reviewed_none", "relation_review_reason": "No relation changes."}}}

    steps = [edit(SECRET, content_hash(page)), edit("not there", content_hash(page)), edit(SECRET, "0" * 64),
             {"kind": "delete", "args": {"path": hidden, "confirm": True}}, {"kind": "move", "args": {"old_path": hidden, "new_path": f"{NOTES}/z.md"}},
             {"kind": "fold-duplicate", "args": {"canonical": OPEN, "copy": hidden, "why": "w"}},
             {"kind": "supersede", "args": {"old_path": hidden, "title": "N", "content": "# N\n\nx"}}]
    calls = [("maintain_memory", {"mode": "curation", "curation_action": "propose",
                                  "plan": {"version": 1, "title": "t", "steps": [{"step_id": "s1", **step}]}}) for step in steps]
    assert not (faults := _told(vaults, calls, "external")), "\n\n".join(faults)


@pytest.mark.parametrize("by", ["rule", "access file"])
def test_the_audit_reads_a_link_to_a_hidden_file_as_one_to_no_file(tmp_path: Path, by: str) -> None:
    """A link to a file is broken when the file is gone. The words of the page that holds the link stay in the report."""
    scan, plan, tide = (f"{KB}/Evidence/Closed/{name}" for name in ("scan.pdf", "plan.txt", "tide"))
    body = f"See [[{scan}]], [[Evidence/Closed/scan.pdf]], [[Evidence/Closed/scan]] and [[Evidence/Closed/plan]]."
    beside = {f"{NOTES}/{name}.md": _page(name.title(), body, type="insight", status="active", sources=[f"[[{tide}.md]]", f"[[{tide}]]"])
              for name in ("lantern", "pier")}
    vaults = _hidden_twins(tmp_path, by, {scan: f"%PDF {SECRET}\n", plan: f"{SECRET}\n", f"{tide}.md": _page("Tide", SECRET, type="evidence")},
                           beside | {f"{KB}/Evidence/Closed/.keep": ""})
    audits = [("maintain_memory", {"mode": "audit", "detail": "full"}), ("review_memory", {"mode": "audit", "detail": "full"})]
    for caller in ("external", *([""] if by == "access file" else [])):
        assert not (faults := _told(vaults, audits, caller)), f"caller {caller or 'owner'}\n" + "\n\n".join(faults)
    if by == "access file":
        found = json.dumps(_owner(vaults[0], *audits[0]))
        assert f"[[{scan}]] points to a file that doesn't exist" in found and "unresolved_source_citation" in found

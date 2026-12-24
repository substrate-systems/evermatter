"""No reply names, counts or imports a file in a folder that `_access.yaml` excludes, for the owner too.

The vaults of a pair have the same rules. Only the first one holds the closed files.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from _vault_backend import coordinator_url as coordinator_url
from _vault_backend import vault_backend as vault_backend
from test_access_doors import (
    _from_the_difference,
    _logged,
    _owner,
    _regraph,
    _scrubbed,
    _told,
    _twins,
)
from test_derived_identifier_egress import KB, NOTES, _call, _page, _text

from evermatter import commands, context_views
from evermatter.governance.principal import owner_principal, request_scope

SECRET = "tidemarkword"
CLOSED = f"{NOTES}/Closed/harbour.md"
OPEN = f"{NOTES}/lantern.md"
RULES = "excluded:\n  - Notes/Closed\n  - Attic\n  - .attic\n  - .hold/Attic\n  - Loose/shut.md\n"


def _closed() -> dict[str, str]:
    return {CLOSED: _page("Harbour", f"{SECRET} is the first line.", type="entity", entity_type="organization", aliases=["Quay"])}


def _open() -> dict[str, str]:
    body = "See [[harbour]] and [[Notes/Closed/harbour]].\n\n## Relations\n\nIt follows [[Closed/harbour]]."
    return {OPEN: _page("Lantern", body, type="insight")}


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
    _check(vaults, MAP)


def test_a_creation_names_no_closed_origin(tmp_path: Path) -> None:
    vaults = _twins(tmp_path, RULES, _closed(), _open())
    asked = {"operation": "create-entity", "entity_type": "organization", "name": "Pier", "summary": "A pier.", "ref": CLOSED}
    for vault in vaults:
        assert "__error__" not in (answer := _owner(vault, "connect_memory", asked)), answer
        assert "harbour" not in _logged(vault)


def test_an_import_scan_lists_no_closed_file(tmp_path: Path) -> None:
    closed = {name: f"# Draft\n\n{SECRET}\n" for name in ("Attic/draft.md", ".attic/draft.md", ".hold/Attic/x.md", "Loose/shut.md")}
    vaults = _twins(tmp_path, RULES, closed, {"Loose/open.md": "# Open\n\nOpen words.\n"})
    _check(vaults, [
        ("adoption_studio", {"action": "start", "path": "", "response_detail": "full"}),
        ("adoption_studio", {"action": "start", "path": "Loose", "response_detail": "full"}),
    ])


def test_an_import_run_answers_for_a_file_closed_after_the_scan_as_for_one_that_is_gone(tmp_path: Path) -> None:
    draft = "Loose/shut.md"
    files = {draft: f"# Draft\n\n{SECRET}\n", "Loose/open.md": "# Open\n\nOpen words.\n"}
    vaults = tuple(_twins(tmp_path / name, "readonly: []\n", files)[0] for name in ("closed", "gone"))
    told: list[list[str]] = []
    for vault, gone in zip(vaults, (False, True), strict=True):
        answers: list[str] = []

        def ask(action: str, _vault: Path = vault, _answers: list[str] = answers, **arguments: Any) -> Any:
            answer = _owner(_vault, "adoption_studio", {"action": action, "response_detail": "full", **arguments})
            _answers.append(_scrubbed(json.dumps(answer, sort_keys=True)))
            details = answer.get("diagnostics", answer)
            return details.get("leaf_result", details)

        early = {"run_id": ask("start", path="Loose")["run_id"]}
        late = {"run_id": ask("start", path="Loose")["run_id"]}
        ask("select", **early, include=["Loose"])
        plan = ask("plan", **early)["plan"]["plan_id"]
        (vault / KB / "_access.yaml").write_text(RULES, encoding="utf-8")
        if gone:
            (vault / draft).unlink()
        answers.clear()
        ask("status", **early)
        ask("status", **early, view="stale")
        applied = ask("apply", **early, plan_id=plan)
        assert "__error__" not in applied, applied
        ask("select", **late, include=["Loose"])
        ask("plan", **late)
        ask("status", **late)
        for name, run in (("early", early), ("late", late)):  # A link holds the id in a spelling that the scrubber misses.
            answers = [answer.replace(run["run_id"], name) for answer in answers]
        told.append(answers)
    assert SECRET not in json.dumps(told)
    parted = [step for step, pair in enumerate(zip(*told, strict=True)) if pair[0] != pair[1]]
    assert not parted, "\n\n".join(f"step {step}: {_from_the_difference(told[0][step], told[1][step])}\n  gone: "
                                   f"{_from_the_difference(told[1][step], told[0][step])}" for step in parted)
    assert (vaults[0] / draft).read_text(encoding="utf-8") == files[draft]


LISTS = [
    *(("review_memory", {"mode": mode, "limit": 50}) for mode in (
        "attention", "activation", "stale", "contradiction", "unprocessed-sources", "relation-debt", "relation-queue")),
    ("review_memory", {"mode": "audit", "detail": "full"}),
    ("review_memory", {"mode": "upkeep"}),
    ("review_memory", {"mode": "evolution", "query": "harbour"}),
    *(("maintain_memory", {"mode": mode, "dry_run": True}) for mode in ("fix", "backfill-ids")),
    *(("maintain_memory", {"mode": mode}) for mode in ("capture-metadata", "tag-variants", "path-variants")),
    ("manage_memory_file", {"operation": "list", "path": KB, "recursive": True}),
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
        (vaults[1] / path).unlink()
    for vault in vaults:
        _regraph(vault)
    faults = _told(vaults, LISTS)
    assert not faults, "\n\n".join(faults)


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

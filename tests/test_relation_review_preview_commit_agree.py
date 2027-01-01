"""A profile-page preview that a connected agent can act on commits by its own `review_token`.

The workflow under test is an agent saving to a profile page through the typed tools: it previews the
change, then commits with the preview's `review` value. A profile page that needs a relation decision
must either refuse at the preview, naming the argument that settles it, or commit from that preview
with nothing the tool does not take. Each check names the break it catches.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from evermatter import activation_manifest, commands, curation, relation_review, server
from evermatter.vault import content_hash

KB = "Knowledge Base"
PROFILE = f"{KB}/Notes/Profiles/games.md"
PROFILE_ID = "00000000-0000-4000-8000-000000000091"
PLAIN = f"{KB}/Notes/Insights/plain.md"
SOURCE = f"{KB}/Sources/Articles/2026-05-04-rulebook.md"
REASON = "A personal goal that no other page covers."
CITED = f"\n## Relations\n- derived_from [[{SOURCE.removesuffix('.md')}]]\n"


def _profile(relations: str = "") -> str:
    return (
        "---\ntitle: Games\ntype: profile\nstatus: active\ntopics: [games]\n"
        f"exomem_id: {PROFILE_ID}\nupdated: 2026-07-15\n---\n\n"
        f"# Games\n\n- [rule] Tactical cooperative play only. ^coop\n{relations}"
    )


def _write_profile(vault: Path, relations: str = "") -> None:
    # The page lies past the activation boundary, so a write without a link needs a relation decision.
    (vault / KB / "Notes").mkdir(parents=True, exist_ok=True)
    activation_manifest.ensure_manifest(vault)
    if relations:
        (vault / SOURCE).parent.mkdir(parents=True, exist_ok=True)
        (vault / SOURCE).write_text(
            "---\ntype: source\nsource_type: article\ncaptured: 2026-05-04\ningested_into: []\n---\n\n# Rulebook\n",
            encoding="utf-8",
        )
    (vault / PROFILE).parent.mkdir(parents=True, exist_ok=True)
    (vault / PROFILE).write_text(_profile(relations), encoding="utf-8")


def _write_plain(vault: Path) -> None:
    # A page that is not a profile, past the activation boundary, so its preview hands out no `review_token`.
    (vault / KB / "Notes").mkdir(parents=True, exist_ok=True)
    activation_manifest.ensure_manifest(vault)
    (vault / PLAIN).parent.mkdir(parents=True, exist_ok=True)
    (vault / PLAIN).write_text(
        "---\ntitle: Plain\ntype: insight\nstatus: active\ntopics: [games]\n"
        "exomem_id: 00000000-0000-4000-8000-000000000092\nupdated: 2026-07-15\n---\n\n"
        "# Plain\n\n- [finding] Cooperative play wins. ^coop\n",
        encoding="utf-8",
    )


@pytest.fixture
def mcp(vault: Path, owner_scope: None, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(server, "load_dotenv", lambda *_a, **_k: None)
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(vault))
    monkeypatch.setenv("EVERMATTER_DISABLE_FILE_WATCHER", "1")
    return server.build_server(require_auth=False)


def _call(mcp, tool: str, **arguments: object) -> dict:
    """One call to a typed tool, as a connected agent sends it."""
    return asyncio.run(mcp.call_tool(tool, arguments, run_middleware=True)).structured_content


#: One change per public writer, each to the same profile page.
CHANGES = {
    "add_observation": {"note": PROFILE, "category": "goal", "text": "Finish one campaign a month."},
    "edit_note": {
        "note": PROFILE, "why": "the group changed", "action": "replace_text",
        "old_text": "Tactical", "new_text": "Slow",
    },
}
LANDED = {"add_observation": "Finish one campaign a month.", "edit_note": "Slow cooperative play only."}


def _stored_reasons(vault: Path) -> list[str]:
    folder = relation_review.lifecycle_prepared_path(vault, PROFILE_ID).parent
    decisions = [path for path in folder.glob("*.json") if path.name != "prepared.json"]
    return [json.loads(path.read_text(encoding="utf-8"))["reason"] for path in decisions]


@pytest.mark.parametrize(
    ("tool", "page"),
    [("add_observation", PROFILE), ("edit_note", PROFILE), ("add_observation", PLAIN)],
    ids=["add_observation", "edit_note", "plain-page"],
)
def test_a_preview_without_a_decision_commits_as_it_reads(
    vault: Path, mcp, tool: str, page: str
) -> None:
    """Catches a preview that reads as a success while its commit is refused, or that asks for a decision."""
    (_write_profile if page == PROFILE else _write_plain)(vault)

    change = {**CHANGES[tool], "note": page}

    preview = _call(mcp, tool, **change, preview=True)
    # A profile page commits only what its preview showed.
    shown = {"review": preview["semantic"]["review_token"]} if page == PROFILE else {}
    committed = _call(mcp, tool, **change, **shown)

    assert "error" not in preview, preview
    assert "error" not in committed, committed
    assert LANDED[tool] in (vault / page).read_text(encoding="utf-8")
    if page == PROFILE:
        assert _stored_reasons(vault) == []


@pytest.mark.parametrize("tool", CHANGES)
def test_a_preview_with_unlinked_reason_commits_by_its_review_token(vault: Path, mcp, tool: str) -> None:
    """Catches a commit that asks for a relation_review_hash the tool cannot send."""
    _write_profile(vault)
    change = {**CHANGES[tool], "unlinked_reason": REASON}
    review = _call(mcp, tool, **change, preview=True)["semantic"]["review_token"]

    committed = _call(mcp, tool, **change, review=review)

    assert "error" not in committed, committed
    assert LANDED[tool] in (vault / PROFILE).read_text(encoding="utf-8")
    assert _stored_reasons(vault) == [REASON]


@pytest.mark.parametrize("decision", [{}, {"unlinked_reason": REASON}], ids=["no-reason", "reason"])
def test_a_satisfied_preview_commits_by_its_review_token(vault: Path, mcp, decision: dict) -> None:
    """Catches a commit that refuses what its preview reported satisfied, with or without a reason."""
    _write_profile(vault, CITED)
    change = {**CHANGES["add_observation"], **decision}
    preview = _call(mcp, "add_observation", **change, preview=True, detail="full")["semantic"]
    disposition = preview["contract_result"]["relation_disposition"]
    # The cited Source connects the page; the typed lane alone would reject that fact.
    assert (disposition["satisfied"], disposition["qualifying_signal"]) == (True, "connectivity")

    committed = _call(mcp, "add_observation", **change, review=preview["review_token"])

    assert "error" not in committed, committed
    assert LANDED["add_observation"] in (vault / PROFILE).read_text(encoding="utf-8")
    # The page needed no decision, so none is written, even when the agent gave a reason.
    assert _stored_reasons(vault) == []


def test_a_reason_that_the_commit_leaves_out_is_not_recorded(vault: Path, mcp) -> None:
    """Catches a commit that is refused for the reason that only its preview carried, or that records it unasked."""
    _write_profile(vault)
    change = CHANGES["add_observation"]
    review = _call(mcp, "add_observation", **change, unlinked_reason=REASON, preview=True)["semantic"]["review_token"]

    committed = _call(mcp, "add_observation", **change, review=review)

    assert "error" not in committed, committed
    assert LANDED["add_observation"] in (vault / PROFILE).read_text(encoding="utf-8")
    assert _stored_reasons(vault) == []


def test_a_leaf_commit_drops_a_decision_its_page_does_not_need(vault: Path, owner_scope: None) -> None:
    """Catches a grouped caller refused for a missing hash on a page that needs no decision."""
    _write_profile(vault, CITED)
    line = {"path": PROFILE, "category": "goal", "content": "Finish one campaign a month."}
    decision = {"relation_disposition": "reviewed_none", "relation_review_reason": REASON}
    token = commands.op_observe_memory(vault, **line, **decision, operation="validate")["semantic"]["transition_token"]

    commands.op_observe_memory(vault, **line, **decision, operation="add", transition_token=token)

    assert LANDED["add_observation"] in (vault / PROFILE).read_text(encoding="utf-8")
    assert _stored_reasons(vault) == []


def test_curation_links_a_profile_page_to_a_page_an_earlier_step_creates(vault: Path, owner_scope: None) -> None:
    """Catches leaf validation that refuses a relation finding curation defers to the step that creates the target."""
    _write_profile(vault)
    old = "- [rule] Tactical cooperative play only. ^coop"
    steps = [
        {"step_id": "home", "kind": "create-note", "args": {
            "title": "Curation home", "slug": "curation-home",
            "content": "## Observations\n\n- [finding] The home keeps the record. ^home\n",
            "relation_disposition": "reviewed_none",
            "relation_review_reason": "The first page has nothing to link to yet."}},
        {"step_id": "link", "kind": "edit", "args": {
            "path": PROFILE, "why": "Link the new home.",
            "operation": {
                "kind": "replace_string", "old_string": old,
                "new_string": f"{old}\n\n## Connections\n\n- [[{KB}/Notes/Insights/curation-home]]",
                "expected_hash": content_hash((vault / PROFILE).read_text(encoding="utf-8")),
            }}},
    ]

    plan = curation.propose(vault, {"version": 1, "title": "Link", "steps": steps})
    curation.apply(
        vault, run_id=plan["run_id"], plan_id=plan["plan_id"],
        expected_plan_fingerprint=plan["plan_fingerprint"], why="Approved exact plan.",
    )

    assert "curation-home" in (vault / PROFILE).read_text(encoding="utf-8")

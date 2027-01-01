"""The owed standing lines and the references of a recall over a stored memory (OpenSpec
keep-owed-lines-longer-than-later-leads).

`test_recall_owed_lines.py` cuts packets written by hand. Here the engine compiles them from a small invented vault, and
the connector's tool returns them, so the token, the look-up of the references and the delivery records are the real ones.
"""
from __future__ import annotations

import json
import uuid
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import pytest
from conftest import initialize_vault_state_offline
from test_context_catalogue import _page
from test_domain_profiles import _refresh, _seed_profiles, _set_budgets, _write
from test_governance_egress import _external, _reset_caches
from test_recall_owed_lines import WISHES, _entries_of, _leads_of, _names_in_token, _stance_of
from test_recall_reply_fits_real import _recall
from test_working_set_withheld_twins import _withhold

from evermatter import context_refs, recall_fit, request_budget, served_context, unit_corrections
from evermatter.governance import egress, principal

TURN = "slow braises for friday"
#: A turn that reaches the cooking profile as well: only that page holds its last words.
BOTH = "slow braises for friday, thickened with roux"
NOTES = 8
INSIGHTS = "Knowledge Base/Notes/Insights"


def _id(name: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, name))


def _note(root: Path, n: int, *, held: str | None = None) -> str:
    """A note that a turn about braises finds; `held` names the page whose id it carries."""
    return _page(root, f"braise-{n}", f"evermatter_id: {_id(held or f'braise-{n}')}\n",
                 body=f"Slow braises, pot {n}: three hours at a low heat, for friday. " * 5 + "\n")


@pytest.fixture
def kitchen(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A vault with a global profile of three lines, a cooking profile and notes that a turn about cooking finds."""
    monkeypatch.setattr(unit_corrections, "REPLACEMENT_SECONDS", 30.0)
    _seed_profiles(tmp_path)
    profiles = "Knowledge Base/Notes/Profiles"
    lines = "".join(f"- [rule] {wish} ^wish-{n}\n" for n, wish in enumerate(WISHES))
    _write(tmp_path, f"{profiles}/global.md",
           f"---\ntype: profile\nstatus: active\nevermatter_id: {_id('global')}\n---\n\n# Every chat\n\n{lines}")
    _write(tmp_path, f"{profiles}/cooking.md",
           f"---\ntype: profile\nstatus: active\ntopics: [cooking]\nevermatter_id: {_id('cooking')}\n---\n\n# Cooking\n\n"
           "- [rule] Thickened with roux, never with starch. ^cooking\n")
    for n in range(NOTES):
        _note(tmp_path, n)
    _set_budgets(tmp_path)
    initialize_vault_state_offline(tmp_path, source="owed lines fixture")
    _refresh(tmp_path)
    return tmp_path


@pytest.fixture
def recall(kitchen: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[..., dict[str, Any]]:
    return _recall(kitchen, monkeypatch)


def _paths(root: Path, reply: dict[str, Any]) -> dict[str, str]:
    """The page that `read_page` opens for the reference of each lead that carries no path of its own."""
    with principal.request_scope(principal.owner_principal(surface="mcp")):
        return {lead["title"]: egress.resolve_visible_identifier(root, lead["ref"], serve_stale=True)
                for lead in reply["task_context"]["candidates"] if "read_ref" not in lead}


def _both(reply: dict[str, Any]) -> set[str]:
    """The leads that name their page twice."""
    return {lead["title"] for lead in reply["task_context"]["candidates"] if "read_ref" in lead}


# --------------------------------------------------------------------------- #
# 2.5 One reference per lead
# --------------------------------------------------------------------------- #


def test_a_lead_of_a_cut_reply_names_its_page_once(kitchen: Path, recall) -> None:
    whole, cut = recall(TURN, 8000), recall(TURN, 3000)

    paths = {lead["title"]: lead["read_ref"] for lead in whole["task_context"]["candidates"]}
    assert "a read ref from the task context" in whole["next_action"]["say"]
    assert _leads_of(cut) > 5 and not _both(cut)
    assert _paths(kitchen, cut).items() <= paths.items(), "the reference that stays opens the same page"
    assert "open a ref from the task context" in cut["next_action"]["say"] and cut["next_action"]["state"] == "task_read"


def test_a_reply_with_one_reference_a_lead_and_nothing_else_less_was_not_cut(recall) -> None:
    whole = recall(TURN, 8000)
    asked = {size: recall(TURN, size) for size in range(len(json.dumps(whole, ensure_ascii=False)) - 900, 8000, 100)}
    shorter = [reply for reply in asked.values() if not _both(reply) and recall_fit.OMITTED not in reply]

    assert shorter
    for reply in shorter:
        assert _leads_of(reply) == _leads_of(whole) and reply["user_summary"] == whole["user_summary"]
        assert reply.get("limits") == whole.get("limits")


def _refuses(monkeypatch: pytest.MonkeyPatch) -> None:
    def spent(*_: Any, **__: Any) -> dict[str, str]:
        raise request_budget.ReadBudgetExhausted("the request's time is spent")

    monkeypatch.setattr(egress, "visible_memory_ref_paths", spent)


@pytest.mark.parametrize("change, keeps", (
    # Another page of the vault carries the same id, so the reference names no single page.
    (lambda root, _: (_note(root, 40, held="braise-0"), _refresh(root)), {"braise-0", "braise-40"}),
    # The look-up itself fails.
    (lambda _, monkeypatch: _refuses(monkeypatch), {f"braise-{n}" for n in range(NOTES)} | {"Cooking"}),
), ids=("two pages with one id", "no look-up"))
def test_a_lead_keeps_its_path_where_its_reference_does_not_open_the_page(
    kitchen: Path, recall, monkeypatch, change: Callable[..., Any], keeps: set[str],
) -> None:
    change(kitchen, monkeypatch)

    cut = recall(TURN, 3000)

    shown = {lead["title"] for lead in cut["task_context"]["candidates"]}
    assert _both(cut) == keeps & shown and "braise-0" in shown
    words = "the read ref of a lead that has one, or the ref of any other" if shown - keeps else "open a read ref from"
    assert words in cut["next_action"]["say"]


def _alone(root: Path, who: principal.RequestPrincipal, names: Sequence[str]) -> set[str]:
    """The pages whose reference may stand without their path; each opens its page through the resolver of `read_page`."""
    leads = [{"title": name, "ref": f"{context_refs.SCHEME}://memory/{_id(name)}", "read_ref": f"{INSIGHTS}/{name}.md"}
             for name in names]
    with principal.request_scope(who):
        opened = recall_fit.refs_that_open(root, {"task_context": {"candidates": leads}}, None)
        kept = [lead for lead in leads if lead["ref"] in opened]
        assert [egress.resolve_visible_identifier(root, lead["ref"], serve_stale=True) for lead in kept] == [
            lead["read_ref"] for lead in kept]
    return {lead["title"] for lead in kept}


def test_a_reference_stands_alone_only_where_the_caller_opens_that_page_by_it(kitchen: Path) -> None:
    names, owner = [f"braise-{n}" for n in range(4)], principal.owner_principal(surface="mcp")
    assert _alone(kitchen, owner, names) == set(names)

    # An editor takes the id off one page and moves another, and the index does not know it yet.
    _page(kitchen, "braise-0", body="Slow braises, for friday.\n")
    (kitchen / INSIGHTS / "braise-1.md").rename(kitchen / INSIGHTS / "braise-moved.md")
    assert _alone(kitchen, owner, names) == {"braise-2", "braise-3"}

    # A page that the caller may not see, and the hidden twin of one that it may see.
    _note(kitchen, 41, held="braise-3")
    _withhold(kitchen, f"{INSIGHTS}/braise-2.md", f"{INSIGHTS}/braise-41.md", ceiling=0)
    _reset_caches()
    _refresh(kitchen)
    assert _alone(kitchen, _external(), names) == {"braise-3"}, "the twin tells the caller nothing"
    assert _alone(kitchen, owner, names) == {"braise-2"}, "the owner sees two pages with one id"


def test_one_look_up_answers_for_all_leads_and_a_reply_that_fits_makes_none(recall, monkeypatch) -> None:
    asked: list[tuple[int, int]] = []
    find = recall_fit.refs_that_open

    def counted(root: Path, packet: dict[str, Any], purpose: str | None) -> frozenset[str]:
        found = find(root, packet, purpose)
        asked.append((len(found), sum("read_ref" in lead for lead in packet["task_context"]["candidates"])))
        return found

    monkeypatch.setattr(recall_fit, "refs_that_open", counted)
    recall(TURN, 8000)
    assert not asked
    recall(TURN, 2500)
    # The key `durable` of the saving policy takes room of the leads here, so fewer arrive than there are notes. Each that does is asked for.
    (opened, leads), = asked
    assert opened == leads > 1


def test_the_delivery_row_lists_the_page_of_each_lead_and_the_line_of_each_wish(kitchen: Path, recall) -> None:
    """The reply names a page once, and the row, whose reader takes the path of a lead, still names all."""
    reply = recall(TURN, 2500)
    with principal.request_scope(principal.owner_principal(surface="library")):
        record = served_context.read(kitchen, served_context_id=reply["served_context_id"])["record"]

    assert not _both(reply) and _leads_of(reply) < NOTES + 1
    assert [item["read_ref"] for item in record["task_context"]["candidates"]] == list(_paths(kitchen, reply).values())
    assert len(record["stance_refs"]) == len(set(record["stance_refs"])) == len(_stance_of(reply)) == 3
    assert all("#" in ref for ref in record["stance_refs"])


# --------------------------------------------------------------------------- #
# 2.3 The token over the calls of one chat
# --------------------------------------------------------------------------- #


def test_a_wish_that_a_reply_lacked_comes_with_the_next_and_one_that_it_held_does_not(recall) -> None:
    first = recall(BOTH, 1450, grows=True)
    assert len(_stance_of(first)) < 3 or not _entries_of(first)
    assert _names_in_token(first) != {"stance_generation", "profile_generations"}

    second = recall(BOTH, 6000, continuity=first["continuity"])
    assert _stance_of(second) == [f"[rule] {wish}" for wish in WISHES] and _entries_of(second)
    assert _names_in_token(second) == {"stance_generation", "profile_generations"}

    for size in (1450, 2500, 8000):
        third = recall(BOTH, size, grows=size == 1450, continuity=second["continuity"])
        assert not _stance_of(third) and not _entries_of(third), size
        assert not any("standing line" in limit for limit in third.get("limits", ())), size
        assert _names_in_token(third) == {"stance_generation", "profile_generations"}, size

"""What a short recall of a real memory holds (OpenSpec fit-recall-replies-to-their-size).

Every case compiles its packet with the engine, from a small invented vault, and reads what the connector's tool
returns. A packet built by hand hides what an engine leaves out: it always held a saving policy and a rule in force,
and a real one often holds neither.
"""
from __future__ import annotations

import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from agent_surface import read_by_an_agent  # noqa: F401 - binds the surface for each test here
from fastmcp.tools.base import default_serializer
from test_agenda import AGREED, CID, follow_work, item
from test_agenda import (
    vault as agenda_store,  # noqa: F401 - the fixture of a store that holds a plan
)
from test_capture_scopes import HEALTH_ADVISORY, write_domains
from test_context_catalogue import _built, _page
from test_method_fit_activation import SKILL_BODY, _judge
from test_method_fit_activation import _seed as _seed_skill
from test_records_digest import depot
from test_standing_rules import SCHEDULE, _schedule
from test_standing_rules import TURN as SCHEDULE_TURN
from test_working_set_index import _seed_structure

from evermatter import (
    agenda,
    capture_sweep,
    command_surface,
    commands,
    context_fit,
    disk_report,
    lexstore,
    prominence,
    recall_fit,
    recall_summary,
    working_set,
    working_set_currency,
    working_set_index,
    working_set_runtime,
)
from evermatter.governance import principal

KILN = "when was the kiln glaze fired"
#: A turn that this memory holds nothing for, so its reply has room to spare.
ELSEWHERE = "tell me about zzxq plorv"
ROWS = "what is in the Depot stock and the kiln glaze log"


def _fill(root: Path) -> None:
    """Notes and skills: enough that a recall finds several leads and its skills list alone passes a small size."""
    for n in range(14):
        folder = root / "Knowledge Base" / "Notes" / "Skills" / f"kiln-check-{n}"
        folder.mkdir(parents=True)
        (folder / "SKILL.md").write_text(
            f"---\nname: kiln-check-{n}\ndescription: Checks shelf {n} before a firing. {'It logs cones. ' * 14}\n---\n\nSteps.\n",
            encoding="utf-8")
        _page(root, f"kiln-note-{n}", body=f"The kiln glaze log {n}: fired at cone 6, shelf {n}. " * 6 + "\n")


def _recall(root: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[..., dict[str, Any]]:
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    monkeypatch.setattr(disk_report, "warning", lambda vault_root: None)
    command = command_surface.resolve_command("activate_context", commands.PRODUCT_COMMANDS)
    bound = command_surface.bind_vault(command.leaf, root, command=command)

    def call(turn: str, size: int | None, *, grows: bool = False, **arguments: Any) -> dict[str, Any]:
        """`grows` says that this size holds no answer to this turn, so the reply is longer than asked."""
        with principal.request_scope(principal.owner_principal(surface="mcp")):
            text = default_serializer(bound(turn=turn, max_chars=size, **arguments))
        reply = json.loads(text)
        # A size that holds no answer gets a larger one, and no size named bounds nothing below the ceiling.
        small = grows or size is None or size < 1000
        assert "error" in reply or arguments.get("response_detail") == "full" or small or len(text) <= size
        return reply

    return call


@pytest.fixture
def recall(vault: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[..., dict[str, Any]]:
    """The connector's recall over a file vault with notes, skills, a collection and a domain that asks first."""
    _fill(vault)
    depot(vault, rows=tuple((f"2026-11-{day:02}", f"sled-{day}", "in depot after a long repair") for day in range(1, 8)))
    write_domains(vault, **HEALTH_ADVISORY)
    lexstore.ensure_fresh(vault)
    return _recall(vault, monkeypatch)


@pytest.fixture
def agenda_recall(agenda_store, monkeypatch: pytest.MonkeyPatch) -> Callable[..., dict[str, Any]]:  # noqa: F811
    """The same over a store whose plan holds dated items and two agreed follow-ups with no date."""
    root, writer = agenda_store
    follow_work(writer)
    _fill(root)
    _built(root).close()
    for n, title in enumerate(("Sort the glaze shelf", "Oil the kiln hinges"), start=1):
        item(writer, CID, n, title, who="me", **AGREED)
    for n in range(3, 9):
        item(writer, CID, n, f"Load kiln {n} and note the order of its shelves", who="me", status="active",
             kind="outcome", commitment="committed", horizon="week", window_start="2026-12-11", window_end="2026-12-11")
    lexstore.ensure_fresh(root)
    return _recall(root, monkeypatch)


def _digests(reply: dict[str, Any]) -> dict[str, Any]:
    return working_set_runtime.decode_continuity(reply["continuity"]) or {}


def _leads(reply: dict[str, Any]) -> int:
    return len((reply.get("task_context") or {}).get("candidates", ()))


def test_the_line_on_later_questions_comes_with_the_first_reply_of_any_size(recall, monkeypatch) -> None:
    """The engine writes it once per conversation, so a chat client that got a cut first reply never heard of it."""
    monkeypatch.setenv(prominence._SURFACE_ENV, "claude-ai")
    for size in (2500, 6000):
        first = recall(KILN, size)
        assert first["later_turns"] and _leads(first), size
        assert "later_turns" not in recall(ROWS, size, continuity=first["continuity"]), size


def test_a_larger_reply_never_gives_its_leads_for_a_skill(recall) -> None:
    """Between two sizes that held leads, a reply said that memory found some and held one or two loose skills instead."""
    lost, unsaid, held_one = [], [], False
    for size in range(1650, 2501, 25):
        reply = recall(KILN, size)
        assert "error" not in reply, size
        if held_one and not _leads(reply):
            lost.append((size, reply.get("omitted"), sorted(reply)))
        held_one = held_one or bool(_leads(reply))
        # This recall was incomplete, and a status of one sentence each still says to check the rows.
        if not any("check query_records before saying" in text for text in reply.get("limits", ())):
            unsaid.append(size)
    assert held_one and not lost, lost
    assert not unsaid, unsaid


def test_a_selected_skill_leaves_the_first_lead_its_place(vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """With a skill selected for the turn, a reply held its steps and no lead, and still said to open the lead."""
    _fill(vault)
    _seed_skill(vault, SKILL_BODY + "".join(
        f"{n + 4}. Write the reading of cone {n} in the log before the next step.\n" for n in range(6)))
    # The model that selects a skill is planted: `_judge` answers for it.
    config = tmp_path / "method-fit.json"
    config.write_text(json.dumps({
        "placement": "local", "runtime": "ollama", "endpoint": "http://127.0.0.1:11434", "model": "planted",
        "model_revision": "r1", "runtime_version": "v1", "timeout_seconds": 5, "max_input_chars": 32000,
        "max_output_tokens": 256, "resource_allowance_gib": 1,
    }), encoding="utf-8")
    monkeypatch.setenv(context_fit.METHOD_FIT_ENV, str(config))
    _judge(monkeypatch, {"methods": ["kiln-firing"]})
    call = _recall(vault, monkeypatch)

    without, held, selected = [], 0, 0
    for size in (*range(1500, 2501, 125), *range(3000, 3601, 50)):
        released = call(KILN, size, response_detail="full")
        reply = call(KILN, size)
        selected += bool((released["task_context"].get("methods") or {}).get("items"))
        assert _leads(reply) or "with read_page" not in reply.get("user_summary", ""), size
        # At some sizes the engine gives the whole room to the skill and releases no lead.
        if not _leads(released):
            continue
        held += 1
        if not _leads(reply):
            without.append((size, reply.get("omitted"), reply.get("user_summary")))
    assert held > 5 and selected and not without, without


@pytest.mark.parametrize("rules", ("two", "none", "unread"))
def test_a_rule_of_a_reached_page_is_shown_or_the_reply_says_that_one_may_exist(
    vault: Path, monkeypatch: pytest.MonkeyPatch, rules: str,
) -> None:
    """The packet held two rules for the turn, and small replies held neither and did not say so."""
    _fill(vault)
    _schedule(vault, "Glaze firing schedule for the kiln.\n\nThe kiln fires glaze loads.\n" if rules == "none" else SCHEDULE)
    _built(vault).close()
    lexstore.ensure_fresh(vault)
    if rules == "unread":
        def write_landed(*args, **kwargs):
            raise working_set_currency.CurrencyUnavailable("a write landed while the units were read")

        monkeypatch.setattr(working_set_currency, "annotate", write_landed)
    call = _recall(vault, monkeypatch)

    seen = set()
    for size in (*range(1500, 3126, 125), 4000, 6000):
        released = call(SCHEDULE_TURN, size, response_detail="full")
        reply = call(SCHEDULE_TURN, size)
        if "error" in reply:
            continue
        found = len(released["standing_rules"]["items"])
        block = reply.get("standing_rules") or {}
        assert found == (2 if rules == "two" else 0)
        shown = len(block.get("items", ()))
        told = any("Rules in force may exist that this reply does not show" in line for line in reply["limits"])
        assert told is (shown < found or (rules == "unread" and "about" not in block)), (size, shown, reply["limits"])
        assert _leads(reply) or not _leads(released), size
        seen.add((shown, told))
    assert {"two": {(0, True), (2, False)}, "none": {(0, False)}, "unread": {(0, True)}}[rules] <= seen, seen


def test_advice_that_was_cut_is_offered_at_the_next_miss(vault: Path, recall, monkeypatch) -> None:
    """The engine advises on a page's misses once a day for each two, so advice on a reply that cut it was lost."""
    _seed_structure(vault)
    working_set_index.WorkingSetIndex(vault).rebuild()
    monkeypatch.setattr(capture_sweep, "_proactive_capture_permitted", lambda: True)
    # The packet of the `maps` mode resolves no pick, so only this one advises.
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "anchors")
    missed = {"turn": "wie geht es dem Schlitten", "anchor": "Knowledge Base/Products/Cargo Sled.md"}

    assert recall(size=8000, **missed)["learning"]["observed"]["misses"] == 1
    assert "learning" not in recall(size=1500, grows=True, **missed)
    assert recall(size=8000, **missed)["learning"]["observed"]["misses"] == 3


def test_every_reply_says_what_may_be_saved_unasked(recall) -> None:
    """A chat client may learn only here what it may save without asking, and the block was too long for any reply."""
    whole = recall(ELSEWHERE, 8000, response_detail="full")
    policy, quieted = whole["capture_policy"], whole["capture_scopes"]
    placed = set()
    assert policy["disposition"] == "silent" and policy["rules"] and "health" in quieted["say"]
    for size in (1650, 2500, 3000, 6000, 8000):
        reply = recall(KILN, size)
        held = reply["capture_policy"]
        assert held["disposition"] == policy["disposition"], size
        # Only the shortest form, which names no setting for relations in a field of its own, can lack the sentence.
        assert held.get("durable") == policy["durable"] or ("durable" not in held and "link_acceptance" not in held), size
        lead, _, rest = held["say"].partition(" Rest: ")
        assert lead and policy["say"].startswith(lead), size
        # What was left out has a place, in words, where that place holds it: the same recall in full.
        full = recall(KILN, None, response_detail="full").get("capture_policy")
        assert ("response_detail='full'" in rest) is (held != policy and full == policy), size
        placed.add(full == policy)
        # What the owner lowered for a subject outranks the policy, so it never stays behind.
        assert reply["capture_scopes"] == quieted, size
        assert ("capture_policy" in reply.get("omitted", ())) is (held != policy), size
        assert ("capture_policy" in _digests(reply)) is (held == policy), size
    # A recall in full that names no size holds the whole policy.
    assert placed == {True}


def test_a_caller_that_got_a_short_policy_gets_the_rest_when_there_is_room(recall) -> None:
    """The token names the policy only once the whole of it was sent."""
    short = recall(KILN, 2500)
    assert "rules" not in short["capture_policy"]

    whole = recall(ELSEWHERE, 8000, continuity=short["continuity"])
    assert whole["capture_policy"]["rules"] and "capture_policy" in _digests(whole)

    held = recall(KILN, 2500, continuity=whole["continuity"])
    assert "capture_policy" not in held and "capture_scopes" not in held
    assert "capture_policy" in _digests(held)


def test_an_agenda_does_not_push_the_policy_out(agenda_recall) -> None:
    """The agenda reserves a quarter of the size, so an engine leaves the policy out of a short packet, unsaid."""
    for size in (2500, 3000, 6000):
        reply = agenda_recall(KILN, size)
        assert reply["capture_policy"]["disposition"] == "silent", size
        assert reply["capture_policy"]["say"].startswith("proactive_capture is silent"), size


def test_a_short_reply_keeps_its_leads_and_thread_when_no_rule_is_in_force(recall) -> None:
    """The text that explains the rules outlived the leads and the thread, in a memory that has no rule."""
    reply = recall(KILN, 2500)

    # "Checked, none" keeps its empty list: without it, it reads as a list that is missing.
    assert reply["standing_rules"] == {
        "state": "empty", "supersession": "unchecked", "items": [], "overflow_refs": [], "omitted": 0}
    assert re.match(r"Memory found \d+ leads for this message", reply["user_summary"])
    assert len(reply["task_context"]["candidates"]) > 1
    assert _digests(reply)["identity"] and reply["served_context_id"]


def test_rows_that_were_cut_are_asked_for_by_the_tool_that_finds_them(recall) -> None:
    """A page search never finds a row, so an empty one after a cut read as "you have none"."""
    cut = 0
    for size in (1500, 2500, 3000, 6000, 8000):
        reply = recall(ROWS, size, grows=size == 1500)
        if "records" in reply.get("omitted", ()):
            cut += 1
            assert any("query_records" in sentence and "search_memory" in sentence for sentence in reply["limits"]), size
    assert cut


def test_the_summary_counts_the_agenda_that_the_reply_holds(agenda_recall) -> None:
    """The agenda lost the count of agreed follow-ups with the rule on when to raise them; the summary kept it."""
    counted = set()
    for size in (2500, 3000, 4000, 6000):
        reply = agenda_recall(KILN, size)
        held = "agreed_undated" in reply["agenda"]["counts"]
        assert ("agreed follow-ups" in reply["user_summary"]) is held, size
        assert reply["user_summary"].count("Agenda for") <= 1
        counted.add(held)
    assert counted == {True, False}


def test_a_reply_that_cuts_the_agenda_keeps_what_the_agent_must_raise(agenda_recall) -> None:
    """The rows left all at once, so on a busy day the reply of the usual size warned of nothing that was about to end."""
    whole = agenda_recall(KILN, 12000)["agenda"]
    marked = [row for part in agenda.PARTS for row in whole.get(part, ()) if row.get("raise")]
    assert marked and len(marked) < whole["counts"]["today"]

    # The marked rows stay whole at each size. The others give up their dates first, and then leave.
    for size in (6000, 5000, 4300, 3500):
        reply = agenda_recall(KILN, size)
        block = reply["agenda"]
        rows = [row for part in agenda.PARTS for row in block.get(part, ())]
        assert [row for row in rows if row.get("raise")] == marked, size
        assert block["raise_rule"] == agenda.RAISE_RULE and reply["task_context"]["candidates"], size
    assert "agenda" in reply["omitted"] and len(rows) < whole["counts"]["today"]
    assert block["cut"]["rows"] == whole["counts"]["today"] - len(rows)

    # Here an own skill would fit in the place of the agenda's rows, and must not take it.
    block = agenda_recall(KILN, 4300)["agenda"]
    assert [row for part in agenda.PARTS for row in block.get(part, ()) if row.get("raise")] == marked
    assert "raise_rule" not in agenda_recall(KILN, 2500)["agenda"]


def test_the_limit_on_a_plan_says_which_of_its_rows_a_cut_agenda_shows() -> None:
    whole = recall_summary._LIMIT_PLANNING_AGENDA.replace("<names>", "Work")
    was = {"raise_rule": agenda.RAISE_RULE, "counts": {}, "next_days": [{"raise": True}, {"title": "later"}]}

    def said(now, form):
        return recall_fit._agenda_said(whole, recall_fit._agenda_shows(was, now, form))

    marked = said({**was, "next_days": [{"raise": True}]}, recall_fit._MARKED)
    assert "most urgent items of Work" in marked and "agreed follow-ups" not in marked
    assert "only counts for Work" in said({"counts": {}}, recall_fit._COUNTS)


def test_a_size_too_small_for_any_answer_still_answers(recall, agenda_recall) -> None:
    """The search has run: a refusal read to the agent as a memory that holds nothing."""
    for call in (recall, agenda_recall):
        reply = call(KILN, 500)
        assert "error" not in reply and _leads(reply)


def test_a_packet_compiled_above_the_lists_size_holds_no_more_agenda() -> None:
    """Catches an agenda that takes a share of the safety net, so that a busy day pushes the leads out of an ordinary reply."""
    assert agenda._cap(working_set.MAX_BUDGET_CHARS) == agenda._cap(working_set.LISTS_BUDGET_CHARS) == 1500  # noqa: SLF001
    assert (agenda._cap(3000), agenda._cap(12000)) == (750, 2000)  # noqa: SLF001
    # A size that the caller named keeps its share, although the packet is compiled at the ceiling for it.
    with working_set.named_size(3000):
        assert agenda._cap(working_set.MAX_BUDGET_CHARS) == 750  # noqa: SLF001

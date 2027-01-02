"""The lists of a recall in pages (`recall_pages`), on the invented memories of `test_recall_room`."""

from __future__ import annotations

import base64
import json
import random
import zlib
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from test_activation_conventions import _override
from test_context_catalogue import _built
from test_recall_room import SUBJECTS, Subject, connector

from evermatter import (
    cli_ops,
    commands,
    lexstore,
    product_invoke,
    recall_fit,
    recall_pages,
    working_set,
)
from evermatter._hooks import evermatter_retrieve_nudge as hook
from evermatter.governance import principal

RULES = 34
#: The rules of a first page, as shipped.
PAGE = 20


@pytest.fixture(params=SUBJECTS, ids=lambda subject: subject.page)
def subject(request) -> Subject:
    return request.param


@pytest.fixture
def recall(vault: Path, subject: Subject, monkeypatch: pytest.MonkeyPatch) -> Callable[..., dict[str, Any]]:
    return connector(vault, subject, monkeypatch, RULES)


def _through(recall: Callable[..., dict[str, Any]], reply: dict[str, Any], name: str, **arguments: Any) -> list[dict[str, Any]]:
    """Each page of a list from its first, read with nothing but `more`."""
    pages = [reply[name]]
    while more := pages[-1].get("more"):
        answer = recall(turn="", more=more, **arguments)
        assert "list_changed" not in answer, name
        pages.append(answer[name])
    return pages


def test_every_rule_is_reached_through_more_alone(recall, subject: Subject) -> None:
    """Rules past a fixed size were dropped, and the reply named no way to the rest."""
    first = recall()["standing_rules"]
    shown = len(first["items"])

    assert 14 <= shown <= PAGE, "only the size of the whole reply shortens a page"
    assert (first["total"], first["remaining"]) == (RULES, RULES - shown)
    pages = _through(recall, {"standing_rules": first}, "standing_rules")
    refs = [item["ref"] for page in pages for item in page["items"]]
    assert len(refs) == len(set(refs)) == RULES
    assert pages[-1]["remaining"] == 0


@pytest.mark.parametrize("name,items,total", [("skills", "items", 12), ("map", "items", 11)])
def test_what_does_not_follow_from_the_turn_is_read_to_its_end(recall, name: str, items: str, total: int) -> None:
    reply = recall(limit=4)

    assert len(reply[name][items]) == 4
    pages = _through(recall, reply, name)
    refs = [item["ref"] for page in pages for item in page[items]]
    assert len(refs) == len(set(refs)) == reply[name]["total"] >= total
    assert "reached" not in reply[name]["more"]


def test_a_default_page_holds_back_nothing_that_the_recall_chose(
    vault: Path, subject: Subject, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A first page of five leads and eight skills left out what the reply had room for."""
    recall = connector(vault, subject, monkeypatch, 10)  # Few enough that the whole reply has room.
    reply, chosen = recall(), recall(max_chars=6000, response_detail="full")

    for name in ("task_context", "map", "skills", "turn_slice", "stance", "positions", "standing_rules", "matching_lines"):
        assert len(recall_pages._rows(name, reply.get(name))) == len(recall_pages._rows(name, chosen.get(name))), name
    assert len(reply["task_context"]["candidates"]) > 5


def test_a_shorter_page_of_leads_says_that_more_may_match(recall) -> None:
    reply = recall(limit=5)
    leads = reply["task_context"]

    assert len(leads["candidates"]) == 5
    assert leads["more_may_match"] is True and "total" not in leads
    pages = _through(recall, reply, "task_context")
    refs = [lead["ref"] for page in pages for lead in page["candidates"]]
    assert len(refs) == len(set(refs)) > 5
    assert pages[-1]["more_may_match"] is True


def test_the_lines_that_match_go_on_past_their_first_page(recall, vault: Path, subject: Subject) -> None:
    """The block stops at a few lines of one page, and named no way to the ones behind them."""
    words = subject.page.replace("-", " ")
    page = next(vault.rglob(f"{subject.page}.md"))
    lines = "".join(f"\n- [fact] {words} detail number {n} is written here.\n" for n in range(9))
    page.write_text(page.read_text(encoding="utf-8") + lines, encoding="utf-8")
    _built(vault).close()
    lexstore.ensure_fresh(vault)
    reply = recall()

    assert 0 < len(reply["matching_lines"]["items"]) <= 6
    assert reply["matching_lines"]["more_may_match"] is True
    pages = _through(recall, reply, "matching_lines")
    items = [item for page in pages for item in page["items"]]
    assert len({item["ref"] for item in items}) == len(items)
    assert {n for n in range(9) if any(f"detail number {n} is" in item["text"] for item in items)} == set(range(9))


def test_a_page_holds_that_list_alone_and_says_what_is_left(recall) -> None:
    reply = recall()
    page = recall(turn="", more=reply["standing_rules"]["more"], limit=3)
    left = reply["standing_rules"]["remaining"] - 3

    assert set(page) <= {"user_summary", "standing_rules", "store"}
    assert len(page["standing_rules"]["items"]) == 3
    assert page["user_summary"].startswith(f"3 more rules in force; {left} of {RULES} still to read.")
    assert reply["paging"] == recall_pages.guide()


def test_the_caller_and_the_owner_set_the_first_page(recall, vault: Path) -> None:
    for limit in (2, 15):
        asked = recall(limit=limit)
        assert len(asked["standing_rules"]["items"]) == limit
        assert len(asked["task_context"]["candidates"]) == 2 if limit == 2 else len(asked["task_context"]["candidates"]) > 5
    _override(vault, {"schema_version": 1, "budgets": {"standing_rules_page": 4, "map_page": 2}})
    owned = recall()
    assert (len(owned["standing_rules"]["items"]), len(owned["map"]["items"])) == (4, 2)
    assert owned["standing_rules"]["remaining"] == RULES - 4


def test_a_bound_of_nothing_keeps_a_list_off(recall, vault: Path) -> None:
    more = recall()["standing_rules"]["more"]
    _override(vault, {"schema_version": 1, "budgets": {"standing_rules_max_chars": 0}})

    assert not recall()["standing_rules"]["items"]
    assert "could not read" in recall(turn="", more=more)["user_summary"]


def test_the_value_of_a_list_that_the_caller_holds_still_reads_on(recall) -> None:
    """A later recall sends a held list no second time, so its first value must outlive it."""
    first = recall(limit=4)
    again = recall(continuity=first["continuity"])

    assert "skills" not in again
    page = recall(turn="", more=first["skills"]["more"], continuity=again["continuity"])
    assert len(page["skills"]["items"]) == first["skills"]["remaining"]
    assert "list_changed" not in page


def test_a_list_that_changed_says_so(recall, vault: Path, subject: Subject) -> None:
    more = recall()["standing_rules"]["more"]
    page = next(vault.rglob(f"{subject.page}.md"))
    page.write_text(page.read_text(encoding="utf-8") + "\n- [decision] A new rule came after the first page.\n", encoding="utf-8")
    lexstore.ensure_fresh(vault)

    answer = recall(turn="", more=more)
    assert answer["list_changed"] is True
    assert "same turn" in answer["limits"][0]


def test_the_rest_of_the_skills_stay_named_beside_a_short_page(recall, subject: Subject) -> None:
    skills = recall(limit=4)["skills"]
    shown = [item["name"] for item in skills["items"]]
    assert sorted(name for name in [*shown, *skills["names"]["skill"]] if name.startswith(subject.skill)) == sorted(
        f"{subject.skill}-{n}" for n in range(12))


def test_a_small_reply_shortens_each_list_and_counts_what_it_cut(recall) -> None:
    reply = recall(max_chars=11000)

    assert recall_fit.text_chars(reply) <= 11000
    for name in ("standing_rules", "matching_lines", "task_context", "map"):
        block = reply[name]
        assert len(recall_pages._rows(name, block)) >= recall_pages.MIN_PAGE
        assert block.get("more") or not recall_pages._left(name, block)
    assert reply["map"]["more"] and reply["standing_rules"]["more"]
    rules = reply["standing_rules"]
    assert len(rules["items"]) + rules["remaining"] == rules["total"] == RULES
    refs = [item["ref"] for page in _through(recall, reply, "standing_rules") for item in page["items"]]
    assert len(refs) == len(set(refs)) == RULES


def test_a_reply_over_its_size_shortens_a_page_and_keeps_every_lead_and_skill(recall) -> None:
    """More long rules than the reply holds cost neither the leads nor the skills, and the reply says how to read on."""
    reply, chosen = recall(), recall(max_chars=6000, response_detail="full")

    for name in ("task_context", "skills"):
        assert len(recall_pages._rows(name, reply[name])) == len(recall_pages._rows(name, chosen[name])), name
    assert set(reply.get("omitted", ())) <= {"capture_policy"}
    assert reply["paging"] == recall_pages.guide()
    assert recall_fit.text_chars(reply) <= working_set.REPLY_CHARS


def test_the_shipped_pages_are_generous(vault: Path) -> None:
    sizes = {name: recall_pages.page_size(vault, name) for name in recall_pages.LISTS if name != "agenda"}
    assert {sizes.pop("map"), sizes.pop("skills")} == {recall_pages.MAX_PAGE}
    assert sizes.pop("matching_lines") == 6
    assert set(sizes.values()) == {PAGE}


def test_a_reader_that_prints_fewer_items_cuts_the_value(recall) -> None:
    """The prompt hook prints a part of a list. Its value must start behind the last item that it printed."""
    first = recall()["standing_rules"]
    page = recall(turn="", more=recall_pages.digests(first["more"], 2), limit=1)
    assert page["standing_rules"]["items"][0]["ref"] == first["items"][2]["ref"]


def test_a_local_recall_carries_the_value_of_each_list(recall, vault: Path, subject: Subject) -> None:
    """A value that the prompt hook prints, which asks over the local door, works through the connector."""
    command = next(c for c in commands.PRODUCT_COMMANDS if c.name == "activate_context")
    packet = product_invoke.invoke_prepared(
        command, {"turn": subject.turn, "max_chars": 6000}, vault_root=vault, principal=principal.owner_principal(surface="cli"))
    offered = packet["paging"]["standing_rules"]
    shown = packet["standing_rules"]["items"]

    assert offered["total"] == RULES and len(shown) < RULES
    page = recall(turn="", more=recall_pages.digests(offered["more"], 1), limit=1)
    assert page["standing_rules"]["items"][0]["ref"] == shown[1]["ref"]


def test_the_prompt_hook_names_the_next_page_of_what_it_cut(recall, vault: Path, subject: Subject) -> None:
    command = next(c for c in commands.PRODUCT_COMMANDS if c.name == "activate_context")
    packet = product_invoke.invoke_prepared(
        command, {"turn": subject.turn, "max_chars": 6000}, vault_root=vault, principal=principal.owner_principal(surface="cli"))
    block = hook._format_map_with_slice(packet, 6000, "")[0]
    lines = hook._paging_lines(packet, block, 4000)
    line = next(line for line in lines.splitlines() if line.startswith("  - rules in force"))
    printed = [item["ref"] for item in packet["standing_rules"]["items"] if f"[{item['ref']}]" in block]

    assert f"{RULES - len(printed)} of {RULES} not shown" in line
    page = recall(turn="", more=line.rpartition(": ")[2], limit=3)
    assert not {item["ref"] for item in page["standing_rules"]["items"]} & set(printed)
    assert page["standing_rules"]["remaining"] == RULES - len(printed) - 3
    assert len(lines) <= 1500
    assert hook._paging_lines(packet, block, 100) == ""
    assert hook._paging_lines({**packet, "paging": None}, block, 4000) == ""


@pytest.mark.parametrize("more", ["", "rl1.", "rl1.abc.", "rp1.abcd", "rl1." + "a" * 5000 + ".", "rl1.abcd.12345"])
def test_a_value_that_no_recall_returned_is_refused_in_words(recall, more: str) -> None:
    answer = recall(turn="", more=more)
    assert "INVALID_CONTINUATION" in json.dumps(answer)
    assert "unchanged" in json.dumps(answer)


def _written(content: str) -> str:
    return "rl1." + base64.b32encode(zlib.compress(content.encode())).decode().rstrip("=").lower() + "."


@pytest.mark.parametrize("content", [
    "[" * 15000, '{"l": ["map"], "q": {}}', '{"l": "map", "q": {"turn": 5}}', '{"l": "map", "q": {"client": "x"}}', " " * 90000,
])
def test_a_value_that_a_caller_wrote_is_refused(content: str) -> None:
    with pytest.raises(cli_ops.OpError) as refusal:
        recall_pages.Page.of(_written(content))
    assert refusal.value.code == "INVALID_CONTINUATION"


def test_a_value_holds_the_question_and_none_of_the_items_shown() -> None:
    pager = recall_pages.Pager.of(Path("/nowhere"), {"turn": "What holds here?", "max_chars": 900, "continuity": "x"})
    block = pager.stamped("standing_rules", {"items": [{"ref": "Folder/secret.md#1", "text": "Quiet."}]}, 2)
    held = recall_pages.Page.of(block["more"]).held
    assert held == {"l": "standing_rules", "q": {"turn": "What holds here?"}, "t": 3}


def test_a_request_too_long_for_a_value_is_sent_again_beside_it(recall, subject: Subject) -> None:
    rng = random.Random(4)
    conversation = " ".join(f"{rng.random():.12f}" for _ in range(200))
    first = recall(conversation=conversation)["standing_rules"]

    assert "same turn and conversation" in json.dumps(recall(turn="", more=first["more"]))
    page = recall(turn=subject.turn, conversation=conversation, more=first["more"])
    assert page["standing_rules"]["remaining"] == first["remaining"] - len(page["standing_rules"]["items"])
    assert "list_changed" not in page


@pytest.mark.parametrize("arguments", [{"limit": 0}, {"limit": 101}, {"limit": "4"}, {"limit": True}])
def test_a_wrong_size_is_refused_before_anything_is_read(arguments: dict[str, Any], vault: Path) -> None:
    command = next(c for c in commands.PRODUCT_COMMANDS if c.name == "activate_context")
    with pytest.raises(cli_ops.OpError) as refusal:
        recall_pages.dispatch(lambda *a, **k: pytest.fail("read"), command, vault, turn="x", **arguments)
    assert refusal.value.remediation


def test_one_item_longer_than_a_reply_is_cut_and_says_how_to_read_it_whole(tmp_path: Path) -> None:
    long = {"ref": "Folder/long.md#1", "text": "word " * 9000}
    page = recall_pages.Page("positions", {"l": "positions", "q": {}, "t": 2}, ())
    reply = page.reply(tmp_path, {"positions": {"state": "ready", "items": [long, {"ref": "b", "text": "short"}]}})

    assert recall_fit.text_chars(reply) <= working_set.REPLY_CHARS
    assert "Read it whole with" in reply["positions"]["items"][0]["text"]
    after = recall_pages.Page.of(reply["positions"]["more"])
    assert after.reply(tmp_path, {"positions": {"state": "ready", "items": [long, {"ref": "b", "text": "short"}]}})["positions"]["items"][0]["ref"] == "b"

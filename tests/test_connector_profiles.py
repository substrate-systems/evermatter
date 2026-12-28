"""A connector recall brings the whole profile of the product (OpenSpec show-the-whole-profile-through-the-connector).

An assistant with only the connector learns a person's goals from its recalls alone. The ordinary budget cut a long
profile after its first lines, the fit could cut what was left, and nothing said that a goal was missing. Each check
here reads a real vault through the connector's own seam, and the last ones read the text that the server sends.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import test_recall_reply_fits as fits
from fastmcp.tools.base import default_serializer
from test_context_catalogue import _page, _write
from test_domain_profiles import (
    BOTH_TURN,
    GAMES_TURN,
    KB,
    PARAPHRASE_TURN,
    PROFILES,
    TAXONOMY,
    _activate,
    _cost,
    _profile,
    _refresh,
    _rule,
    _set_budgets,
)
from test_domain_profiles import _roomy_replacement_deadline as _roomy_replacement_deadline
from test_domain_profiles import profiles_vault as profiles_vault
from test_domain_profiles import semantic_vault as semantic_vault
from test_governance_egress import _external
from test_working_set_withheld_twins import _withhold

from evermatter import (
    activation_conventions,
    command_surface,
    commands,
    connector_profiles,
    context_catalogue,
    context_views,
    disk_report,
    domain_profiles,
    recall_fit,
    recall_summary,
    reporting_detail,
    session_units,
    skills_context,
    working_set,
    write_intake,
    write_intake_notice,
)
from evermatter.governance import principal
from evermatter.vault_store import read as vault_read
from evermatter.writer_lease import invoke_command

SETTING = "connector_profiles_max_chars"
#: The goal that decides, in the last line of the profile. The ordinary budget passes over a line that does not fit, so
#: this one is as long as the others.
DECIDES = f"The table seats two people, {'whatever a guest may say ' * 9}so a game for four is never bought."
CHANGED = DECIDES.replace("two people", "six people")
NOTICE = "Two saves did not finish. " * 30


def _goals(name: str, last: str = DECIDES, count: int = 12) -> str:
    """A profile of more characters than the ordinary budget holds, whose last line decides."""
    goals = "".join(f"- [goal] Finish {name} plan {n} {'with the same crew ' * 9}first. ^{name}-goal-{n}\n"
                    for n in range(count))
    return _rule(name) + goals + f"- [goal] {last} ^{name}-last\n"


def _connector(root: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(disk_report, "warning", lambda root: None)
    command = command_surface.resolve_command("activate_context", commands.PRODUCT_COMMANDS)
    bound = command_surface.bind_vault(command.leaf, root, command=command)

    def recall(turn: str, *, who: Any = None, **arguments: Any) -> dict[str, Any]:
        with principal.request_scope(who or principal.owner_principal(surface="mcp")):
            return json.loads(default_serializer(bound(turn=turn, **arguments)))

    return recall


@pytest.fixture
def connector(profiles_vault: Path, monkeypatch: pytest.MonkeyPatch):
    """The connector's recall on the vault: the text that its tool returns, before the transport adds to it."""
    return _connector(profiles_vault, monkeypatch)


def _long_games(vault: Path, last: str = DECIDES, **budgets: int) -> None:
    _profile(vault, "games", ["games"], _goals("games", last))
    _set_budgets(vault, **budgets)
    _refresh(vault)


def _entry(reply: dict[str, Any], domain: str = "games") -> dict[str, Any]:
    return next(entry for entry in reply["domain_profiles"]["profiles"] if entry["domain"] == domain)


def _texts(reply: dict[str, Any], domain: str = "games") -> list[str]:
    return [line["text"] for line in _entry(reply, domain)["lines"]]


def test_the_ordinary_budget_cannot_hold_the_goal_that_decides(profiles_vault: Path, connector) -> None:
    """What the connector's reply was: the first lines of the profile and never the last one."""
    _long_games(profiles_vault, **{SETTING: 0})

    reply = connector(GAMES_TURN)

    assert _texts(reply) and DECIDES not in json.dumps(reply)


def test_a_first_default_recall_holds_every_goal_of_the_product(profiles_vault: Path, connector) -> None:
    _long_games(profiles_vault)

    reply = connector(GAMES_TURN)

    entry = _entry(reply)
    assert len(entry["lines"]) == 14 and entry["lines"][-1]["text"].endswith(DECIDES)
    assert entry["lines_shown"] == 14 and "omitted" not in entry
    assert [*reply][-1] == "domain_profiles" and [*reply["domain_profiles"]][-2:] == ["profiles", "omitted"]
    assert all([*each][-1] == "lines" for each in reply["domain_profiles"]["profiles"])


def test_a_whole_profile_keeps_the_condition_at_the_end_of_a_goal(profiles_vault: Path, connector) -> None:
    goal = "Use cooperative games on Fridays (except during a tournament)"
    _long_games(profiles_vault, last=goal)

    assert _texts(connector(GAMES_TURN))[-1] == goal


def test_a_small_recall_that_shows_part_of_a_profile_counts_the_missing_goals(
    profiles_vault: Path, connector,
) -> None:
    _long_games(profiles_vault)

    entry = _entry(connector(GAMES_TURN, max_chars=working_set.DEFAULT_BUDGET_CHARS - 1))

    assert entry["lines"] and len(entry["lines"]) + entry["omitted"] == 14


def test_each_recall_without_a_token_holds_the_profile_and_one_with_it_is_not_told_again(
    profiles_vault: Path, connector,
) -> None:
    _long_games(profiles_vault)

    first, again = connector(GAMES_TURN), connector(GAMES_TURN)
    held = connector(GAMES_TURN, continuity=first["continuity"])

    assert _texts(first) == _texts(again) and DECIDES in _texts(first)[-1]
    assert not any(entry.get("lines") for entry in held.get("domain_profiles", {}).get("profiles", ()))


def _many_shelves(vault: Path, count: int) -> None:
    """`count` products whose profiles all match one message."""
    shelves = [f"shelf-{n:02}" for n in range(count)]
    _write(vault, f"{KB}/_Schema/source-taxonomy.yaml",
           TAXONOMY + "".join(f"  {name}: {{label: {name.title()}}}\n" for name in shelves))
    for n, name in enumerate(shelves):
        _profile(vault, name, [name], f"- [goal] Every porcelain vase dries slowly {'and evenly ' * (n % 7)}first. ^{name}\n")
    _set_budgets(vault, profile_lexical_floor=0)
    _refresh(vault)


@pytest.mark.parametrize("size", (working_set.DEFAULT_BUDGET_CHARS - 1, working_set.DEFAULT_BUDGET_CHARS))
@pytest.mark.parametrize("count", (20, 80))
def test_the_names_of_profiles_without_room_are_few_and_stand_after_the_goals(
    profiles_vault: Path, connector, count: int, size: int,
) -> None:
    """Catches one name for each product that matched: the list then grew with the memory, and stood before the goals."""
    _many_shelves(profiles_vault, count)

    reply = connector("How does a porcelain vase dry", max_chars=size)

    block, text = reply["domain_profiles"], recall_summary.in_lines(reply)
    goals = [line["text"] for entry in block["profiles"] for line in entry["lines"]]
    assert len(goals) == 2 and len(block["omitted"]) == 3 and block["omitted_more"] == count - 5
    named = text.index('"omitted":[', text.index('"domain_profiles"'))
    assert max(text.index(json.dumps(goal)) for goal in goals) < named < text.index('"omitted_more"')
    whole = size == working_set.DEFAULT_BUDGET_CHARS
    setting = activation_conventions.load_conventions(profiles_vault).conventions.budget(SETTING)
    assert _beside(reply) <= size if whole else len(text) <= size
    assert len(text) <= size + setting * whole
    if whole:
        assert [*reply][-1] == "domain_profiles" and [*block][-3:] == ["profiles", "omitted", "omitted_more"]


def test_a_full_recall_and_the_other_surfaces_name_every_profile_without_room(profiles_vault: Path, connector) -> None:
    _many_shelves(profiles_vault, 20)
    turn = "How does a porcelain vase dry"

    for packet in (connector(turn, response_detail="full"), _activate(profiles_vault, turn)):
        assert len(packet["domain_profiles"]["omitted"]) == 18 and "omitted_more" not in packet["domain_profiles"]


def _two_products(vault: Path, **budgets: int) -> None:
    """Two products of one message. The larger budget holds the whole profile of one of them."""
    for name in ("games", "music"):
        _profile(vault, name, [name], _goals(name, count=6))
    _set_budgets(vault, **{SETTING: 2400, **budgets})
    _refresh(vault)


def _strongest(vault: Path) -> tuple[str, str]:
    """The two products in the order in which the message selects them."""
    first, second = [entry["domain"] for entry in _activate(vault, BOTH_TURN)["domain_profiles"]["profiles"]][:2]
    assert {first, second} == {"games", "music"}
    return first, second


def test_two_products_then_the_second_alone(profiles_vault: Path, connector) -> None:
    """Catches a second product that is only named: a client without the token then never got one of its goals."""
    _two_products(profiles_vault)
    first, second = _strongest(profiles_vault)

    both = connector(BOTH_TURN)

    assert len(_texts(both, first)) == 8 and _texts(both, first)[-1].endswith(DECIDES)
    short = _entry(both, second)
    assert short["lines"] and short["lines_shown"] + short["omitted"] == 8 and short["omitted"]
    assert second not in {entry["domain"] for entry in both["domain_profiles"]["omitted"]}

    turn = {"games": GAMES_TURN, "music": "Pick analogue warm albums"}[second]
    alone = connector(turn, continuity=both["continuity"])

    assert len(_texts(alone, second)) == 8 and _texts(alone, second)[-1].endswith(DECIDES)


def test_a_first_product_that_fills_the_larger_budget_leaves_the_second_its_short_form(
    profiles_vault: Path, connector,
) -> None:
    """Catches a short form that has only the rest of the larger budget: a longer first profile then left it nothing."""
    _two_products(profiles_vault)
    first, second = _strongest(profiles_vault)
    _set_budgets(profiles_vault, domain_profile_max_chars=600, profiles_max_chars=700, **{SETTING: 1500})

    reply = connector(BOTH_TURN)

    assert _entry(reply, first)["omitted"] and _entry(reply, first)["lines_shown"] > _entry(reply, second)["lines_shown"]
    assert _texts(reply, second) and _entry(reply, second)["omitted"]


def test_a_product_after_one_without_room_whole_gets_the_short_form_too(profiles_vault: Path, connector) -> None:
    """Catches a wider subject that is served whole after a product that was not: the weaker one then had more lines."""
    _profile(profiles_vault, "media", ["media"], _goals("media", count=2))
    _two_products(profiles_vault, domain_profile_max_chars=600, **{SETTING: 9000})
    first, second = _strongest(profiles_vault)
    room = connector(BOTH_TURN)
    assert not any("omitted" in entry for entry in room["domain_profiles"]["profiles"])
    # One character too few for both products, and enough for the first, a short second and the whole of the third.
    larger = _cost(room, first, second) - 1
    assert _cost(room, first, "media") + 600 < larger
    _set_budgets(profiles_vault, domain_profile_max_chars=600, **{SETTING: larger})

    reply = connector(BOTH_TURN)

    assert "omitted" not in _entry(reply, first)
    assert _entry(reply, second)["omitted"] and _entry(reply, "media")["omitted"]


def test_a_second_product_is_only_named_when_its_short_form_has_no_room(profiles_vault: Path, connector) -> None:
    _two_products(profiles_vault)
    first, second = _strongest(profiles_vault)
    _set_budgets(profiles_vault, profiles_max_chars=100, **{SETTING: 2400})

    reply = connector(BOTH_TURN)

    assert [entry["domain"] for entry in reply["domain_profiles"]["profiles"]] == [first]
    assert reply["domain_profiles"]["omitted"][0]["domain"] == second


def test_a_recall_in_full_detail_brings_the_whole_profile_and_keeps_what_the_conversation_holds(
    profiles_vault: Path, connector,
) -> None:
    """Catches full detail that serves the short form: the next recall then sent the whole profile once more."""
    _long_games(profiles_vault)
    first = connector(GAMES_TURN)

    full = connector(GAMES_TURN, response_detail="full", continuity=first["continuity"])
    after = connector(GAMES_TURN, continuity=full["continuity"])

    assert _entry(full)["state"] == "unchanged" and DECIDES not in json.dumps([full, after])
    assert DECIDES in _texts(connector(GAMES_TURN, response_detail="full"))[-1]


def test_an_edited_last_goal_arrives_with_the_next_recall(profiles_vault: Path, connector) -> None:
    _long_games(profiles_vault)
    first = connector(GAMES_TURN)
    _long_games(profiles_vault, last=CHANGED)

    reply = connector(GAMES_TURN, continuity=first["continuity"])

    assert len(_texts(reply)) == 14 and _texts(reply)[-1].endswith(CHANGED)


def test_an_edit_past_the_budget_leaves_the_count_of_missing_goals(profiles_vault: Path, connector) -> None:
    _long_games(profiles_vault, **{SETTING: 1500})
    first = connector(GAMES_TURN)
    entry = _entry(first)
    shown = len(entry["lines"])
    assert entry["lines_shown"] == shown < 14 and entry["omitted"] == 14 - shown
    assert [*entry].index("omitted") < [*entry].index("lines")

    _long_games(profiles_vault, last=CHANGED, **{SETTING: 1500})
    reply = connector(GAMES_TURN, continuity=first["continuity"])

    held = _entry(reply)
    assert held["state"] == "unchanged" and not held.get("lines") and held["omitted"] == 14 - shown


def test_a_small_recall_first_does_not_keep_the_whole_profile_away(profiles_vault: Path, connector) -> None:
    _long_games(profiles_vault)
    small = connector(GAMES_TURN, max_chars=4000)
    assert DECIDES not in json.dumps(small)

    reply = connector(GAMES_TURN, continuity=small["continuity"])

    assert len(_texts(reply)) == 14 and _texts(reply)[-1].endswith(DECIDES)


@pytest.mark.parametrize("off", ("domain_profile_max_chars", "profiles_max_chars"))
def test_profiles_that_the_owner_switched_off_stay_off(profiles_vault: Path, connector, off: str) -> None:
    _long_games(profiles_vault, **{off: 0})

    assert DECIDES not in json.dumps(connector(GAMES_TURN))


def test_the_setting_never_lowers_what_the_owner_set(profiles_vault: Path, connector) -> None:
    _long_games(profiles_vault, domain_profile_max_chars=5000, profiles_max_chars=5000, **{SETTING: 300})

    assert _texts(connector(GAMES_TURN))[-1].endswith(DECIDES)


def test_a_restricted_caller_sees_no_trace_of_a_withheld_goal(profiles_vault: Path, connector) -> None:
    """The withheld line stands past the ordinary budget, on the page that also holds the lines the caller may see."""
    hidden = _page(profiles_vault, "hidden", body="- [rule] Secret instruction. ^secret\n")
    _withhold(profiles_vault, hidden, ceiling=0)
    _long_games(profiles_vault)
    plain = connector(GAMES_TURN, who=_external())
    link = f"- [goal] Follow [[{hidden.removesuffix('.md')}]] for the last table. ^link\n"
    _profile(profiles_vault, "games", ["games"], _goals("games") + link)
    _refresh(profiles_vault)

    linked = connector(GAMES_TURN, who=_external())

    assert _texts(plain) and _entry(plain)["omitted"]
    assert linked["domain_profiles"] == plain["domain_profiles"] and "hidden" not in json.dumps(linked)
    # The owner, who may read the page, gets the line.
    assert _texts(connector(GAMES_TURN))[-1].startswith("Follow")


def _ordinary(root: Path, turn: str) -> dict[str, Any]:
    """The profiles of a caller with limited access as REST, the CLI and the hooks compile them: no connector scope."""
    return _activate(root, turn, who=_external(), max_chars=working_set.DEFAULT_BUDGET_CHARS)["domain_profiles"]


def _released(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """The profiles of each packet that a compact connector recall fits, as the release rules left them."""
    blocks: list[dict[str, Any]] = []
    fit = recall_fit.fit
    monkeypatch.setattr(recall_fit, "fit", lambda packet, *args, **more: (
        blocks.append(packet["domain_profiles"]) or fit(packet, *args, **more)))
    return blocks


def _chosen_and_served(block: dict[str, Any]) -> dict[str, Any]:
    """What a profiles block chose and serves, without the form of a reference, which follows the surface."""
    return {
        "selection": block["selection"],
        "profiles": [
            {**{key: entry.get(key) for key in ("domain", "basis", "generation", "state", "omitted", "expired")},
             "lines": [line["text"] for line in entry["lines"]]}
            for entry in block["profiles"]
        ],
        "omitted": [(entry["domain"], entry["basis"]) for entry in block["omitted"]],
        "omitted_more": block.get("omitted_more"),
    }


def test_a_caller_with_limited_access_gets_the_ordinary_profiles(
    profiles_vault: Path, connector, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Catches a whole form, a larger budget or an authored line in the reply of such a caller."""
    goal = "Use cooperative games on Fridays (except during a tournament)"
    _profile(profiles_vault, "games", ["games"], f"- [goal] {goal} ^friday\n" + _goals("games"))
    _set_budgets(profiles_vault)
    _refresh(profiles_vault)
    ordinary = _ordinary(profiles_vault, GAMES_TURN)
    released = _released(monkeypatch)

    compact = connector(GAMES_TURN, who=_external())

    assert _chosen_and_served(released[0]) == _chosen_and_served(ordinary)
    games = _entry({"domain_profiles": released[0]})
    assert games["omitted"] and games["lines"][0]["text"] == goal.split(" (")[0]
    assert DECIDES not in json.dumps(released[0])
    # Its profiles count in the size that it asked for, and the fit cuts them like every other block.
    assert recall_fit.text_chars(compact) <= working_set.DEFAULT_BUDGET_CHARS
    assert [*compact][-1] != "domain_profiles" and "lines_shown" not in json.dumps(compact)
    # The owner's same recall holds the goal that decides.
    assert DECIDES in json.dumps(connector(GAMES_TURN))


def test_a_caller_with_limited_access_gets_every_name_of_a_profile_without_room(
    profiles_vault: Path, connector,
) -> None:
    _many_shelves(profiles_vault, 20)
    turn = "How does a porcelain vase dry"
    ordinary = _ordinary(profiles_vault, turn)

    block = connector(turn, who=_external())["domain_profiles"]

    assert len(ordinary["omitted"]) == 18
    assert block["omitted"] == ordinary["omitted"] and "omitted_more" not in block


def test_a_caller_with_limited_access_gets_its_profiles_by_meaning(
    semantic_vault: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Catches a choice by keywords alone for such a caller: the turn shares no word with the profile it is about."""
    ordinary = _ordinary(semantic_vault, PARAPHRASE_TURN)
    released = _released(monkeypatch)

    _connector(semantic_vault, monkeypatch)(PARAPHRASE_TURN, who=_external())

    assert ordinary["selection"] == "semantic" and "games" in {entry["domain"] for entry in ordinary["profiles"]}
    assert _chosen_and_served(released[0]) == _chosen_and_served(ordinary)


def test_a_caller_with_limited_access_has_no_profile_page_read_beyond_the_chosen_ones(
    profiles_vault: Path, connector, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Catches a pass over every profile page before the choice, which makes each recall of such a caller slower."""
    read: list[str] = []
    real = session_units.vault.read_guarded_text

    def counted(root: Path, path: Path, *args: Any, **more: Any) -> Any:
        read.append(Path(path).relative_to(root).as_posix())
        return real(root, path, *args, **more)

    monkeypatch.setattr(session_units.vault, "read_guarded_text", counted)
    _ordinary(profiles_vault, GAMES_TURN)
    of_the_ordinary = sorted(path for path in read if path.startswith(PROFILES))
    read.clear()

    reply = connector(GAMES_TURN, who=_external(), response_detail="full")

    served = {entry["domain"] for entry in reply["domain_profiles"]["profiles"]}
    assert "games" in served and not {"music", "cooking"} & served
    assert sorted(path for path in read if path.startswith(PROFILES)) == of_the_ordinary
    assert not {f"{PROFILES}/music.md", f"{PROFILES}/cooking.md"} & set(read)


def test_a_terminal_release_proves_the_lines_it_counts(profiles_vault: Path) -> None:
    _profile(profiles_vault, "games", ["games"], _rule("games"))
    counted = _profile(profiles_vault, "workshop", ["games"],
                       "- [goal] " + "Keep one place clear. " * 80 + "^shelf\n")
    _set_budgets(profiles_vault, **{SETTING: 0})
    _refresh(profiles_vault)
    with (principal.request_scope(_external()), principal.invocation_scope(),
          connector_profiles.scope(compact=True, whole=True)):
        caller = context_views.CallerView.current(profiles_vault)
        reading = domain_profiles.read(profiles_vault, caller, subject_domains=("games",))
        block = domain_profiles.compile_block(profiles_vault, caller, reading=reading)
        assert _entry({"domain_profiles": block})["omitted"] == 1

        _withhold(profiles_vault, counted, ceiling=0)
        caller = context_views.CallerView.current(profiles_vault)
        released, _ = domain_profiles.guard_block(profiles_vault, caller, block)

    assert not released["profiles"]


def test_a_terminal_release_proves_the_skills_it_counts(profiles_vault: Path) -> None:
    _write(profiles_vault, f"{KB}/Notes/Skills/loom/SKILL.md",
           "---\nname: loom\ndescription: Check the loom.\n---\n\nCheck it before use.\n")
    counted = f"{KB}/Notes/Skills/spool/SKILL.md"
    _write(profiles_vault, counted, "---\nname: spool\ndescription: "
           + "Check the spool and record the result " * 8 + "\n---\n\nCheck it before use.\n")
    _set_budgets(profiles_vault, skills_names_max_chars=0, skills_max_chars=100)
    _refresh(profiles_vault)
    with principal.request_scope(_external()), principal.invocation_scope():
        caller = context_views.CallerView.current(profiles_vault)
        block = skills_context.compile_block(profiles_vault, caller)
        assert block["omitted"] == 1 and [item["name"] for item in block["items"]] == ["loom"]

        _withhold(profiles_vault, counted, ceiling=0)
        caller = context_views.CallerView.current(profiles_vault)
        released = skills_context.guard_block(profiles_vault, caller, block)

    assert not released["omitted"]


#: What differs between any two recalls, whatever the vault holds.
_OF_ONE_RECALL = ("served_context_id", "continuity", "generation")


@pytest.mark.parametrize("restricted", (False, True), ids=("owner", "restricted"))
def test_a_skill_in_a_closed_folder_is_neither_named_nor_counted(
    profiles_vault: Path, connector, restricted: bool,
) -> None:
    """Catches a skill of an `excluded` folder in a default recall that has nothing to do with it."""
    who = _external() if restricted else None
    _write(profiles_vault, f"{KB}/_access.yaml", "excluded:\n  - Notes/Closed\n")
    for n in range(40):
        _skill_page(profiles_vault, f"shelf-check-{n:02}")
    _refresh(profiles_vault)
    before = connector(GAMES_TURN, who=who)
    _write(profiles_vault, f"{KB}/Notes/Closed/divorce-papers-review/SKILL.md",
           "---\nname: divorce-papers-review\ndescription: Reads the drafts.\n---\n\nThe steps.\n")
    _refresh(profiles_vault)

    # Only a caller with unrestricted access gets the names; the other keeps the count and the way to the list.
    assert bool(before["skills"].get("names")) is not restricted and ("full" in before["skills"]["note"]) is restricted
    assert connector(GAMES_TURN, who=who)["skills"] == before["skills"]


@pytest.mark.parametrize("bound", (0, 120))
def test_the_vault_bound_on_skill_names_holds_in_a_connector_recall(profiles_vault: Path, connector, bound: int) -> None:
    """Catches a reply that names skills although the vault turned the names off, or allows fewer than the fixed bound."""
    names = [f"shelf-check-{n:02}" for n in range(30)]
    for name in names:
        _skill_page(profiles_vault, name)
    _set_budgets(profiles_vault, skills_names_max_chars=bound)
    _refresh(profiles_vault)

    skills = connector(GAMES_TURN)["skills"]

    listed = (skills.get("names") or {}).get("skill", [])
    assert len(json.dumps(skills.get("names", ""), ensure_ascii=False)) <= max(bound, 2)
    assert bool(listed) == bool(bound) and "generation" not in skills
    assert f"{30 - len(listed) - len(skills.get('turn_items', ()))} more" in skills["note"]
    assert ("opens a skill by its name" in skills["note"]) == bool(bound)


def _waits_on(monkeypatch: pytest.MonkeyPatch, source: str, path: str) -> None:
    """The write of `path` waits: in the catalogue's own list, on a fold of this process, or in the store's queue."""
    if source == "pending":
        real = context_catalogue.ContextCatalogue.pending
        monkeypatch.setattr(context_catalogue.ContextCatalogue, "pending",
                            lambda self: real(self) | {path: context_catalogue.PENDING_DEFERRED})
    elif source == "fold":
        monkeypatch.setattr(context_catalogue, "skill_rows_unconfirmed", lambda root, seen: seen(path))
    else:
        monkeypatch.setattr(vault_read, "request_held_back_file", lambda root, name, seen: seen(path))


@pytest.mark.parametrize("source", ("pending", "fold", "queue"))
@pytest.mark.parametrize("gone", (False, True), ids=("written", "deleted"))
def test_a_restricted_caller_never_learns_that_a_withheld_skill_was_just_written(
    profiles_vault: Path, connector, monkeypatch: pytest.MonkeyPatch, source: str, gone: bool,
) -> None:
    for n in range(3):
        _skill_page(profiles_vault, f"shelf-check-{n:02}")
    hidden = f"{KB}/Notes/Skills/divorce-papers-review/SKILL.md"
    _skill_page(profiles_vault, "divorce-papers-review")
    _withhold(profiles_vault, hidden, ceiling=0)
    if gone:
        (profiles_vault / hidden).unlink()
    _refresh(profiles_vault)
    before = connector(GAMES_TURN, who=_external())

    _waits_on(monkeypatch, source, hidden)

    after = connector(GAMES_TURN, who=_external())
    assert before["skills"] and _alike(after) == _alike(before)
    assert "may be behind" not in json.dumps(after)
    assert "may be behind" in connector(GAMES_TURN)["skills"]["note"]


@pytest.mark.parametrize("source", ("pending", "fold", "queue"))
@pytest.mark.parametrize("restricted", (False, True), ids=("owner", "restricted"))
def test_a_skill_just_written_is_noted_unless_its_folder_is_closed(
    profiles_vault: Path, connector, monkeypatch: pytest.MonkeyPatch, source: str, restricted: bool,
) -> None:
    who = _external() if restricted else None
    _write(profiles_vault, f"{KB}/_access.yaml", "excluded:\n  - Notes/Closed\n")
    _skill_page(profiles_vault, "shelf-check")
    closed = f"{KB}/Notes/Closed/divorce-papers-review/SKILL.md"
    _write(profiles_vault, closed, "---\nname: divorce-papers-review\ndescription: Reads the drafts.\n---\n\nThe steps.\n")
    _refresh(profiles_vault)
    before = connector(GAMES_TURN, who=who)["skills"]

    with monkeypatch.context() as patch:
        _waits_on(patch, source, closed)
        assert connector(GAMES_TURN, who=who)["skills"] == before
    _waits_on(monkeypatch, source, f"{KB}/Notes/Skills/shelf-check/SKILL.md")

    assert "may be behind" in connector(GAMES_TURN, who=who)["skills"]["note"]


@pytest.mark.parametrize("restricted", (False, True), ids=("owner", "restricted"))
def test_a_profile_without_room_never_points_at_a_page_in_a_closed_folder(
    profiles_vault: Path, connector, restricted: bool,
) -> None:
    """Catches the first page by path as the page to open when the owner closed its folder."""
    who = _external() if restricted else None
    _long_games(profiles_vault, domain_profile_max_chars=100, profiles_max_chars=100, **{SETTING: 0})
    before = connector(GAMES_TURN, who=who)["domain_profiles"]
    _write(profiles_vault, f"{KB}/_access.yaml", "excluded:\n  - Notes/Closed\n")
    _write(profiles_vault, f"{KB}/Notes/Closed/a-secret-game.md",
           "---\ntype: profile\nstatus: active\ntopics: [games]\n---\n\n# Secret\n\n"
           "- [goal] Never tell the others about this game. ^secret\n")
    _refresh(profiles_vault)

    assert "games" in {entry["domain"] for entry in before["omitted"]}
    assert connector(GAMES_TURN, who=who)["domain_profiles"]["omitted"] == before["omitted"]


def _alike(packet: dict[str, Any], *also: str) -> str:
    packet = json.loads(json.dumps(packet, default=str))
    return json.dumps({key: value for key, value in packet.items() if key not in (*_OF_ONE_RECALL, *also)})


def test_the_other_parts_of_the_packet_do_not_follow_the_budget_of_the_profiles(
    profiles_vault: Path, connector, monkeypatch: pytest.MonkeyPatch,
) -> None:
    packets: list[dict[str, Any]] = []
    fit = recall_fit.fit
    monkeypatch.setattr(recall_fit, "fit", lambda packet, *args, **more: packets.append(packet) or fit(packet, *args, **more))
    _long_games(profiles_vault, **{SETTING: 0})
    connector(GAMES_TURN)
    _long_games(profiles_vault)
    connector(GAMES_TURN)

    ordinary, larger = packets
    assert ordinary["domain_profiles"] != larger["domain_profiles"]
    for packet in packets:
        del packet["budget"]["serialized_chars"]
    also = ("domain_profiles", "domain_registers")
    assert _alike(ordinary, *also) == _alike(larger, *also)


@pytest.mark.parametrize("detail", ("full", "compact"))
def test_a_smaller_connector_reply_keeps_its_bytes(profiles_vault: Path, connector, detail: str) -> None:
    arguments = {"response_detail": detail, "max_chars": working_set.DEFAULT_BUDGET_CHARS - 1}
    _long_games(profiles_vault, **{SETTING: 0})
    before = connector(GAMES_TURN, **arguments)
    _long_games(profiles_vault)
    after = connector(GAMES_TURN, **arguments)

    assert _alike(before, "diagnostics") == _alike(after, "diagnostics")
    assert [*after][-1] != "domain_profiles" and "lines_shown" not in json.dumps(after)


def test_the_packet_of_rest_the_cli_and_the_hooks_keeps_its_bytes(profiles_vault: Path) -> None:
    _long_games(profiles_vault, **{SETTING: 0})
    command = command_surface.resolve_command("activate_context", commands.PRODUCT_COMMANDS)
    for surface in ("rest", "cli", "library"):
        packets = []
        for budgets in ({SETTING: 0}, {}):
            _long_games(profiles_vault, **budgets)
            with principal.request_scope(principal.owner_principal(surface=surface)):
                packets.append(invoke_command(command, profiles_vault, turn=GAMES_TURN))
        assert _alike(packets[0]) == _alike(packets[1]) and DECIDES not in json.dumps(packets[1], default=str)
    assert _activate(profiles_vault, GAMES_TURN)["domain_profiles"]["profiles"]


# --------------------------------------------------------------------------- #
# The text that the server sends
# --------------------------------------------------------------------------- #


@pytest.fixture
def sent(profiles_vault: Path, monkeypatch: pytest.MonkeyPatch):
    """The text of a tool call as the server's transport sends it."""
    from evermatter import server as server_module

    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(profiles_vault))
    monkeypatch.setattr(server_module, "load_dotenv", lambda *a, **k: None)
    monkeypatch.setattr(disk_report, "warning", lambda root: None)
    for name in ("EVERMATTER_DISABLE_EMBEDDINGS", "EVERMATTER_DISABLE_RELEVANCE_CHECK", "EVERMATTER_DISABLE_FILE_WATCHER"):
        monkeypatch.setenv(name, "1")
    mcp = server_module.build_server(require_auth=False)

    def call(tool: str, **arguments: Any) -> str:
        return asyncio.run(mcp.call_tool(tool, arguments, run_middleware=True)).content[0].text

    return call


def _skill_page(vault: Path, name: str) -> None:
    folder = vault / KB / "Notes" / "Skills" / name
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: Checks one shelf before the firing. {'It logs the cones used. ' * 8}\n---\n\n"
        f"The steps of {name}.\n", encoding="utf-8")


def _beside(reply: dict[str, Any]) -> int:
    """Characters of a reply without the two parts that stand beside the size: the profiles and the skills' names."""
    return fits._counted(reply)  # noqa: SLF001


@pytest.mark.parametrize("own", (0, 700), ids=("no_own_skill", "own_skills"))
def test_the_names_of_skills_cost_no_find(own: int) -> None:
    """In a tight reply the block of names took the place of a page that the turn reached."""
    packet = fits._packet()  # noqa: SLF001
    named = 0
    for limit in range(1500, 9000, 50):
        plain, whole = (recall_fit.fit(packet, {}, limit, turn=fits.TURN, own_chars=own, whole=names,
                                        names_chars=connector_profiles.SKILL_NAMES_CHARS)
                        for names in (False, True))
        assert command_surface._finds(whole) >= command_surface._finds(plain), limit  # noqa: SLF001
        named += bool(whole and "names" in (whole.reply.get("skills") or {}) and "skills" in whole.cut)
    assert named > 20


@pytest.mark.parametrize("failed", (0, 2), ids=("quiet", "save_notice"))
def test_the_server_sends_the_profile_whole_and_last(
    profiles_vault: Path, sent, monkeypatch: pytest.MonkeyPatch, failed: int,
) -> None:
    for number in range(40):
        _skill_page(profiles_vault, f"shelf-check-{number:02}")
        _page(profiles_vault, f"table-{number}", body=f'What "suits" tonight, evening {number}. ' * 12 + "\n")
    _long_games(profiles_vault)
    counts = write_intake_notice.Counts(failed=failed, full=bool(failed), past_window=failed, gather_past=bool(failed))
    monkeypatch.setattr(write_intake_notice, "caller_counts", lambda root, who: counts if failed else None)
    monkeypatch.setattr(write_intake, "drainer_for", lambda root: SimpleNamespace(unsettled_revision=lambda: 0))

    text = sent("recall_context", turn=GAMES_TURN)
    reply = json.loads(text)

    assert _texts(reply)[-1].endswith(DECIDES) and len(_texts(reply)) == 14
    assert [*reply][-1] == "domain_profiles" and {"reporting_detail", "user_summary", "continuity"} <= {*reply}
    assert ("save_notice" in reply) is bool(failed)
    assert reply.get("save_notice", "").startswith("2 saves failed; " if failed else "")
    assert _beside(reply) <= working_set.DEFAULT_BUDGET_CHARS
    # The list of the skills had no room, and each name opens its skill.
    names = reply["skills"]["names"]["skill"]
    assert len(names) > 5 and len(json.dumps(reply["skills"]["names"])) <= 600
    assert f"The steps of {names[-1]}." in sent("read_page", page=names[-1])
    assert "read_page(page=" in reply["skills"]["note"], reply["skills"]


def test_a_reply_that_drops_the_names_of_lists_keeps_the_profiles_whole(
    profiles_vault: Path, connector, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The names of the lists that hold a word go first, and that step cut the profiles to the ordinary size."""
    _long_games(profiles_vault)
    seen: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
    fit = recall_fit.fit
    monkeypatch.setattr(recall_fit, "fit", lambda *args, **options: seen.append((args, options)) or fit(*args, **options))
    connector(GAMES_TURN)
    (packet, added, _limit), options = seen[0]
    assert options["whole"]
    words = {"record_words_unshown": ["kiln"], "record_words_unshown_in": {"kiln": ["Firing log " * 9, "Glaze tests " * 9]}}
    packet = {key: value for key, value in packet.items() if key not in ("user_summary", "limits")} | {
        "generation": {**(packet.get("generation") or {}), **words}}
    recall_summary.attach(packet)
    counted = _beside(recall_summary.project(packet) | dict(added))
    assert "Firing log" in json.dumps(recall_summary.project(packet))

    reply = fit(packet, added, counted - 1, **options).reply

    assert _beside(reply) < counted
    assert len(_texts(reply)) == 14 and _texts(reply)[-1].endswith(DECIDES) and [*reply][-1] == "domain_profiles"


def test_a_reply_begins_with_its_outcome(profiles_vault: Path, connector) -> None:
    """A client that cuts a long reply then keeps the summary, the limits and the next step."""
    _long_games(profiles_vault)

    for arguments in ({}, {"max_chars": 4000}, {"response_detail": "full"}):
        reply = [*connector(GAMES_TURN, **arguments)]
        lead = [name for name in ("user_summary", "limits", "next_action") if name in reply]
        assert lead[0] == "user_summary" and reply[:len(lead)] == lead


def test_a_cut_at_a_line_end_loses_only_the_goals_after_it(profiles_vault: Path, connector) -> None:
    """Catches a profile in one single line: an app that cuts at a line end then drops every goal with the last one."""
    _long_games(profiles_vault)
    reply = connector(GAMES_TURN)
    sent = recall_summary.in_lines(reply)
    texts = _texts(reply)

    kept = sent[: sent.rfind("\n", 0, sent.index(json.dumps(texts[-1], ensure_ascii=False)))]

    assert json.loads(sent) == reply
    assert all(json.dumps(text, ensure_ascii=False) in kept for text in texts[:-1])
    assert '"lines_shown":' in kept


def test_the_line_ends_count_against_the_size(profiles_vault: Path, connector) -> None:
    """Catches a reply that fits in one line and is longer than the caller allowed once it is written in lines."""
    _long_games(profiles_vault)

    for size in range(1600, 4000, 60):
        assert len(recall_summary.in_lines(connector(GAMES_TURN, max_chars=size))) <= size, size


def test_every_part_that_the_transport_adds_stands_before_the_profiles(profiles_vault: Path, connector) -> None:
    _long_games(profiles_vault)
    reply = connector(GAMES_TURN)
    block = {"state": "unsettled", "summary": "One save is not settled."}

    for add in (
        lambda held: write_intake.render_unsettled_writes(block, held),
        lambda held: write_intake_notice.with_save_notice(held, NOTICE),
        lambda held: write_intake_notice.without_names(held, "One save did not finish."),
        lambda held: reporting_detail.with_guidance(held, "Say it in plain words."),
    ):
        reply = add(reply)
        assert [*reply][-1] == "domain_profiles"
    assert reply["user_summary"].endswith("One save is not settled.") and reply["save_notice"] == "One save did not finish."
    # Any other reply takes each at its end, as before.
    plain = reporting_detail.with_guidance(write_intake_notice.with_save_notice({"user_summary": "."}, "Late."), "Plain.")
    assert [*plain] == ["user_summary", "save_notice", "reporting_detail"]


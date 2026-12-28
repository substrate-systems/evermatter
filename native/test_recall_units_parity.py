"""Compare the recall parts that serve single units of a page with Python's: the stance, the rules in
force, the profiles and the registers.

``PYTHONPATH=tests pytest -p conftest native/test_recall_units_parity.py`` runs it.
"""

from __future__ import annotations

import sys
import time
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

REPOSITORY = Path(__file__).resolve().parents[1]
for entry in (REPOSITORY, REPOSITORY / "native"):
    sys.path.insert(0, str(entry))

from test_governance_egress import _external  # noqa: E402
from test_recall_parity import (  # noqa: E402
    NOTES,
    Unnamed,
    built_engine,  # noqa: F401
    coordinator_url,  # noqa: F401
    engine,  # noqa: F401
    packets,  # noqa: F401
    release,  # noqa: F401
    runtime_dir,  # noqa: F401
    same_parts,
    seed,
    vault_root,  # noqa: F401
)
from test_recall_work_parity import install_knowing  # noqa: E402
from test_search_parity import underived  # noqa: E402
from test_working_set_withheld_twins import _withhold  # noqa: E402

from evermatter import (  # noqa: E402
    init,
    kbdir,
    prominence_preferences,
    read_door_recall,
    unit_corrections,
)
from evermatter.governance.principal import request_scope  # noqa: E402
from evermatter.repository_identity import repository_key  # noqa: E402

pytestmark = pytest.mark.timeout(550)


def identity(name: str) -> str:
    return f"evermatter_id: {uuid.uuid5(uuid.NAMESPACE_URL, name)}\n"


def page(name: str, front: str, body: str) -> dict[str, str]:
    stem = name.lower().replace(" ", "-")
    return {f"{NOTES}/{stem}.md": f"---\n{identity(name)}{front}---\n\n# {name}\n\n{body}"}


#: Sentences long enough that not all of them fit the block, so some are named by reference alone.
LONG = "".join(
    f"- [decision] Crate number {number} rides on the left runner because {'the ramp tilts and ' * 9}it slid before."
    f" (2026-0{number}-02) ^crate{number}\n" for number in range(1, 10)
)
PAGES = {
    **page("House habits", "type: insight\nstatus: active\nupdated: 2026-08-02\nstance: true\n", (
        "- [rule] Keep a source for each claim. ^source\n"
        "- [preference] Plain words, \u201cquoted\u201d as said (2026-02-03)\n"
        "- [decision] An open line without an anchor\n\n"
        "## Claim\n- id: ended\n- until: 2020-01-01\n\nThis one has ended.\n\n"
        "## Claim\n- id: review\n- check_by: 2020-02-02\n\nCheck the lamp oil.\n"
    )),
    **page("Dropped habits", "type: insight\nstatus: superseded\nstance: true\n", "- [rule] An old habit. ^old\n"),
    **page("Quoted habits", 'type: insight\nstatus: active\nstance: "yes"\n', "- [rule] Not a habit. ^quoted\n"),
    **page("Person", "type: profile\nstatus: active\nupdated: 2026-08-03\n", "- [goal] Learn the harbour lights. ^lights\n"),
    **page("Depot person", "type: profile\nstatus: active\ntopics: [ops]\n", "- [goal] Sort the depot. ^depot\n"),
    **page("Slipway winter rules", "type: insight\nstatus: active\nupdated: 2026-09-05\n", (
        "Rules for the slipway. See [[Cargo Sled]].\n\n"
        "- [constraint] The sled runs on weekdays only (2026-03-01) ^weekdays\n\n"
        "- [decision] Runners are waxed overnight\n\n"
        "- [finding] Ice is no rule\n\n"
        "- [preference] A view is no rule ^view\n\n"
        "## Constraint\n- id: weekends\n- relations: supersedes: [[#weekdays]]\n\nThe sled runs on any day with a lamp.\n\n"
        "## Decision\n- id: dropped\n- until: 2021-01-01\n\nThe sled is painted red.\n"
    )),
    # Two pages say the turn's words, so neither carries the turn alone.
    **page("Slipway winter rules for loading", "type: insight\nstatus: active\nupdated: 2026-09-06\n",
           f"How the slipway is loaded. See [[Cargo Sled]].\n\n{LONG}"),
}
TURNS = (
    "slipway winter rules",
    {"turn": "What are the slipway winter rules?", "conversation": {"focus": "crate number 3"}},
    # The map leaves the turn's pages no room for a line, so nobody looks for their rules.
    {"turn": "What are the slipway winter rules?", "max_chars": 500},
    "Thanks!",
)


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
def test_the_stance_and_the_rules_in_force_are_python_s(vault_root, engine, tmp_path, packets):  # noqa: F811
    """Catches a unit that is served after it ended, an old rule served as the current one, another order or bound, a
    reply that says that no rule is in force when nobody looked, and a folder closed to writes that stops every recall
    or whose units are served."""
    folder = f"{NOTES}/Closed"
    [closed] = page("Closed habits", "type: insight\nstatus: active\nstance: true\n", "- [rule] A closed habit.\n").values()
    served = same_parts(vault_root, engine, tmp_path, packets, PAGES | {
        f"{folder}/closed-habits.md": closed,
        "Knowledge Base/_access.yaml":
            f"readonly:\n  - {folder.partition('/')[2]}/\n  - {NOTES.partition('/')[2][:-2]}\n",
    }, TURNS)
    stance = served[0]["stance"]
    assert "A closed habit" not in str(served) and stance["items"], stance
    assert stance["expired"] == 1 and any("review_due" in item for item in stance["items"]), stance
    rules = [packet["standing_rules"] for packet in served]
    assert any(item["replaced"] for block in rules for item in block["items"]), rules
    assert any(block["overflow_refs"] for block in rules), rules
    assert rules[-1]["state"] == "empty", rules[-1]
    assert rules[-2]["reason"] == "slice_unavailable", (served[-2]["turn_slice"], rules[-2])


PROFILES = "Knowledge Base/Notes/Profiles"


def profile(name: str, topics: str, *lines: str) -> dict[str, str]:
    front = f"type: profile\nstatus: active\nupdated: 2026-08-01\ntopics: [{topics}]\n"
    text = "".join(f"- {line} ^{name}{number}\n" for number, line in enumerate(lines))
    return {f"{PROFILES}/{name}.md": f"---\n{identity(name)}{front}---\n\n# {name}\n\n{text}"}


#: Domains with one above another, a project that works in two of them, keys that are tied to one, and small budgets.
SCHEMA = "Knowledge Base/_Schema"
VOCABULARY = {
    f"{SCHEMA}/source-taxonomy.yaml":
        "schema_version: 1\ndomains:\n  media: {label: Media}\n  games: {label: Games, parent: media}\n"
        "  music: {label: Music, parent: media}\n  cooking: {label: Cooking}\n  sailing: {label: Sailing}\n"
        "  dredging: {label: Dredging}\n",
    f"{SCHEMA}/activation-conventions.yaml":
        "schema_version: 1\nbudgets:\n  profile_lexical_floor: 1.0\n  domain_profile_max_chars: 700\n"
        "  profiles_max_chars: 1000\n  connector_profiles_max_chars: 0\n",
    f"{SCHEMA}/vocabulary-topics.yaml":
        "schema_version: 1\nentries:\n" + "".join(
            f"  {key}-tie: {{description: {key} belongs here, attributes: {{registry: {registry}, key: {key},"
            f" topics: [{domain}]}}}}\n"
            for registry, key, domain in (
                ("relations", "causes", "media"), ("relations", "mitigates", "media"),
                ("entity-types", "organization", "media"), ("relations", "supports", "games"),
                ("entity-types", "person", "cooking"),
            )
        ),
    f"{SCHEMA}/project-keys.yaml":
        "projects:\n  northern-corridor:\n    folder: Northern Corridor\n    category: logistics\n"
        "    label: Northern corridor\n    domain: [cooking, sailing, dredging]\n",
}
DOMAINS = {
    **profile("media", "media", "[rule] Finished stories beat endless series.", "[preference] \u201cQuiet\u201d rooms\tonly"),
    **profile("games", "games", "[rule] Tactical cooperative play only, never twitch shooters.",
              *(f"[goal] Finish tactical campaign {number} {'with the same crew ' * 9}first (2026-0{number}-02)"
                for number in range(1, 6))),
    **profile("more-games", "games", "[goal] Tactical boards travel in one bag."),
    **profile("music", "music", "[rule] Analogue warm albums only, never loudness masters.",
              f"[unheard] A word of its own {'and a long tail ' * 30}"),
    **profile("cooking", "cooking", "[rule] Slow braises only, never deep frying."),
    **profile("sailing", "sailing", "[rule] Reef the mainsail early."),
    **profile("dredging", "dredging", f"[rule] Dredge at {'very ' * 200}low water."),
    **profile("two", "games, music", "[rule] Tactical albums name two domains."),
    **profile("nowhere", "silent-cinema", "[rule] Tactical films name no domain."),
    # A second page says the same words, so that no profile carries a turn alone.
    **page("games again", "type: insight\nstatus: active\n",
           "- Tactical cooperative play only, never twitch shooters.\n- Reef the mainsail early.\n"),
}
TOPICS = (
    "Which tactical cooperative games suit tonight",
    "Pick analogue warm albums and tactical cooperative games",
    "Pick analogue warm albums, slow braises and tactical cooperative games",
    {"turn": "Which tactical cooperative games suit tonight", "workspace": "northern-corridor"},
    {"turn": "Reef the mainsail early", "workspace": "northern-corridor"},
    {"turn": "Thanks!", "workspace": "Northern-Corridor"},
    "Thanks!",
)


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
@pytest.mark.parametrize("meaning", [False, True], ids=["words", "vectors"])
def test_the_profiles_and_the_registers_are_python_s(
    vault_root, engine, tmp_path, monkeypatch, packets, meaning,  # noqa: F811
):
    """Catches a profile of a domain that the turn does not touch, and one that vanishes without a word when it is cut."""
    if meaning:
        install_knowing(tmp_path, monkeypatch, VOCABULARY | DOMAINS, TOPICS)
    served = same_parts(vault_root, engine, tmp_path, packets, VOCABULARY | DOMAINS, TOPICS, meaning=meaning)
    blocks = [packet["domain_profiles"] for packet in served]
    entries = [entry for block in blocks for entry in block["profiles"]]
    routes = {entry["basis"]["route"] for entry in entries}
    # A domain above the turn's own is taken only where the turn's words choose, and those choose more than fits.
    assert {"subject", "semantic"} <= routes if meaning else {"ancestor", "subject", "lexical"} <= routes, blocks
    if not meaning:
        assert any(block["omitted"] for block in blocks) and any(entry["omitted"] for entry in entries), blocks
    assert any("subjects" in entry for entry in entries), blocks
    registers = [entry for packet in served for entry in packet["domain_registers"]["registers"]]
    assert any(entry["keys"] for entry in registers) and any(not entry["keys"] for entry in registers), registers


#: A page that the turn finds, and the views that it and the pages it links hold. The block has room for some of them.
VIEWS = {
    f"{SCHEMA}/activation-conventions.yaml": "schema_version: 1\nbudgets:\n  positions_max_chars: 1400\n",
    **page("Glaze firing schedule", "type: insight\nstatus: active\nupdated: 2026-08-04\n", (
        "The glaze firing schedule of the kiln. See [[Studio equipment log]], [[Studio habits]] and [[Closed studio]].\n\n"
        "- [preference] A slow candle suits thick glaze (2026-03-01) ^candle\n"
        "- [finding] The kiln cools in nine hours ^hours\n"
    )),
    # Two pages say the turn's words, so neither carries the turn alone.
    **page("Glaze firing schedule of last year", "type: insight\nstatus: active\n", "The kiln had a glaze firing schedule.\n"),
    **page("Studio equipment log", "type: insight\nstatus: active\nupdated: 2026-08-05\n", (
        "- [fact, preference] A cone on each shelf reads better than one probe ^cones\n"
        "- [preference] \u201cCeladon\u201d cools slowly below 600 degrees (2026-03-02)\n\n"
        + "".join(
            f"- [preference] For glaze batch {number} hold at the peak {'and then hold on ' * 6}before the cool"
            f" (2026-04-0{number}) ^hold{number}\n" for number in range(1, 10)
        )
        + "\n## Claim\n- category: preference\n- id: closed\n- until: 2020-01-01\n\nThe kiln lid stays shut.\n\n"
        "## Claim\n- category: preference\n- id: due\n- check_by: 2020-02-02\n\nThe glaze that suits the kiln this week comes from one maker.\n"
    )),
    **page("Studio habits", "type: insight\nstatus: active\nstance: true\n",
           "- [preference] The kiln room stays below thirty degrees ^room\n"),
    **page("Closed studio", "type: insight\nstatus: superseded\n", "- [preference] The kiln glaze is bought ready ^bought\n"),
}
FIRINGS = (
    {"turn": "Which glaze firing schedule suits the kiln this week?", "initiator": "Claude  Code"},
    {"turn": "Which glaze firing schedule suits the kiln?", "conversation": {"focus": "celadon cones"}, "initiator": " "},
    {"turn": "Thanks!", "initiator": "studio-agent"},
    # No block names a next step, and the rules in force were not read: the step to search comes behind every block.
    *({"turn": "Which glaze firing schedule suits the kiln this week?", "max_chars": size} for size in (500, 600, 800)),
)


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
def test_the_positions_and_the_next_move_are_python_s(vault_root, engine, tmp_path, packets):  # noqa: F811
    """Catches a view served from a page that no longer speaks or that the stance serves, one served as current after
    it ended, and a next move for another state than the packet's."""
    served = same_parts(vault_root, engine, tmp_path, packets, VIEWS, FIRINGS)
    views = [packet["positions"] for packet in served]
    assert any(any("review_due" in item for item in block["items"]) for block in views), views
    assert any(block["overflow_refs"] for block in views) and views[2]["state"] == "empty", views
    assert len({packet.get("next_action", {}).get("state") for packet in served}) > 1, [
        packet.get("next_action") for packet in served]
    assert [packet.get("initiator") for packet in served][1:3] == [None, "studio-agent"], served[0].get("initiator")
    late = [[*packet].index("next_action") > [*packet].index("agenda") for packet in served if "next_action" in packet]
    assert {*late} == {False, True}, [(packet.get("next_action"), packet["user_summary"]) for packet in served]


#: What a conversation holds once it was served, beside the profiles and the registers.
STANDING = {
    **page("Working habits", "type: insight\nstatus: active\nstance: true\n", "- [rule] Keep a source for each claim. ^source\n"),
    "Knowledge Base/Skills/reefing/SKILL.md": (
        f"---\n{identity('reefing')}type: procedure\nstatus: active\nname: reefing\n"
        "description: Use when a sail must be reefed.\n---\n\n# Reefing\n\nLower the sail, tie the points.\n"
    ),
}


class _Conversation(list):
    """The recalls of one conversation, each with the token of the one before it, while the vault changes."""

    def __init__(self, root: Path, seen: list[dict]) -> None:
        super().__init__([TOPICS[0]])
        self.root, self.seen = root, seen

    def _next(self, turn: str = "", **args: Any) -> dict[str, Any]:
        token = self.seen[-1]["packet"]["continuity"]
        return {"turn": turn, "workspace": "northern-corridor", "continuity": token, **args}

    def _change(self, pages: dict[str, str]) -> None:
        saved = [path for path in seed(self.root, pages) if "/_Schema/" not in path]
        for _ in range(300):
            if not any(underived(self.root, path) for path in saved):
                return
            time.sleep(0.1)
        raise AssertionError("the derivation did not finish")

    def __iter__(self) -> Iterator[dict[str, Any]]:
        yield {"turn": "", "workspace": "northern-corridor"}
        # The first recall leaves its map less room, for the words on later turns, so its map is not the next one's.
        yield self._next()
        yield self._next(" ")
        yield self._next(TOPICS[1])
        ties = VOCABULARY[f"{SCHEMA}/vocabulary-topics.yaml"].splitlines(keepends=True)
        self._change({
            f"{SCHEMA}/vocabulary-topics.yaml": "".join(line for line in ties if "topics: [cooking]" not in line),
            **profile("cooking", "cooking", "[rule] Slow braises only, never deep frying.", "[goal] Bake one loaf a week."),
        })
        yield self._next("Thanks!")
        yield self._next()
        conventions = f"{SCHEMA}/activation-conventions.yaml"
        self._change({
            conventions: VOCABULARY[conventions] + "  domain_registers_max_chars: 40\n",
            f"{SCHEMA}/vocabulary-topics.yaml": "".join(ties),
        })
        yield self._next()
        yield {"turn": TOPICS[0], "continuity": "no token"}


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
def test_a_conversation_is_not_told_again_what_it_holds(vault_root, engine, tmp_path, packets):  # noqa: F811
    """Catches a block that is sent again at each turn, one that is called unchanged after a page behind it changed, and
    a token that forgets what an earlier recall served."""
    start, _, held, turned, changed, again, small, foreign = same_parts(
        vault_root, engine, tmp_path, packets, VOCABULARY | DOMAINS | STANDING, _Conversation(vault_root, packets))
    blocks = ("stance", "skills")
    assert {start[name]["state"] for name in blocks} == {"ready"}, start
    assert {held[name]["state"] for name in blocks} == {"unchanged"} and held["map"]["unchanged"], held

    def states(packet: dict, block: str, entries: str) -> dict[str, str]:
        return {entry["domain"]: "cleared" if entry.get("cleared") else entry["state"] for entry in packet[block][entries]}

    assert {*states(held, "domain_profiles", "profiles").values()} == {"unchanged"}, held["domain_profiles"]
    assert states(turned, "domain_profiles", "profiles")["games"] == "ready", turned["domain_profiles"]
    assert states(changed, "domain_profiles", "profiles")["cooking"] == "ready", changed["domain_profiles"]
    assert states(changed, "domain_registers", "registers")["cooking"] == "cleared", changed["domain_registers"]
    assert {*states(again, "domain_registers", "registers").values()} == {"unchanged"}, again["domain_registers"]
    assert any(entry.get("stale") for entry in small["domain_registers"]["omitted"]), small["domain_registers"]
    assert foreign["generation"]["continuity"] == "stale", foreign["generation"]


CONVENTIONS = f"{SCHEMA}/activation-conventions.yaml"
#: The same domains for a connector that brings whole profiles. Pages of the games follow past the ordinary budget: one of
#: them alone in its folder, whose lines link a page that nothing else of the reply names.
CREW = "with the same crew " * 9
LONG_GAMES = profile("more-games", "games", *(f"[goal] Pack tactical board {number} {CREW}last" for number in range(3)),
                     f"[goal] Seat two people {CREW}and never four, see [[Table plan]].")
WHOLE_VOCABULARY = VOCABULARY | {CONVENTIONS: VOCABULARY[CONVENTIONS].replace(
    "connector_profiles_max_chars: 0", "connector_profiles_max_chars: 4000")}
WHOLE_DOMAINS = DOMAINS | {
    f"{PROFILES}/Tables/more-games.md": text for text in LONG_GAMES.values()
} | page("Table plan", "type: insight\nstatus: active\n", "Where the two chairs stand.\n")
del WHOLE_DOMAINS[f"{PROFILES}/more-games.md"]


class _Connector(_Conversation):
    """A connector's conversation: a small recall, whole ones, an edited last goal, and one goal too many."""

    def _games(self, last: str, count: int = 3) -> None:
        [text] = profile("more-games", "games", *(f"[goal] Pack tactical board {number} {CREW}last" for number in range(count)),
                         last).values()
        self._change({self.placed(f"{PROFILES}/Tables/more-games.md"): text})

    def placed(self, path: str) -> str:
        return kbdir.managed_join(path.partition("/")[2])

    def __iter__(self) -> Iterator[dict[str, Any]]:
        yield {"turn": TOPICS[0], "max_chars": 2000}
        yield {"turn": TOPICS[0], "continuity": self.seen[-1]["packet"]["continuity"]}
        yield {"turn": TOPICS[0], "continuity": self.seen[-1]["packet"]["continuity"]}
        self._games(f"[goal] Seat six people {CREW}and never seven, see [[Table plan]]. (except during a tournament)")
        yield {"turn": TOPICS[0], "continuity": self.seen[-1]["packet"]["continuity"]}
        yield {"turn": TOPICS[1]}
        yield {"turn": TOPICS[0], "response_detail": "full"}
        yield {"turn": TOPICS[0], "continuity": self.seen[-1]["packet"]["continuity"]}
        yield {"turn": TOPICS[0], "response_detail": "full", "max_chars": 2000}
        self._games(f"[goal] Seat six people {CREW}and never seven, see [[Table plan]].", count=30)
        yield {"turn": TOPICS[0]}


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
@pytest.mark.parametrize("nested", [True, False], ids=["nested", "root"])
def test_a_connector_recall_brings_the_whole_profile_as_python_does(
    engine, tmp_path, monkeypatch, packets, request, nested,  # noqa: F811
):
    """Catches an engine that keeps the ordinary budget, one that takes the larger one for every caller, and a line past
    the ordinary budget whose page the engine does not record: the door could then not keep it back."""
    monkeypatch.setattr(unit_corrections, "REPLACEMENT_SECONDS", 30.0)
    monkeypatch.setattr(kbdir, "_BOUND", kbdir._BOUND)  # The layout of this vault ends with this test.
    monkeypatch.setattr(init, "NEW_VAULT_LAYOUT", kbdir.Layout.NESTED if nested else kbdir.Layout.ROOT)
    root = request.getfixturevalue("vault_root")
    answers, let_go = [], read_door_recall.let_go
    monkeypatch.setattr(read_door_recall, "let_go", lambda answer: answers.append(answer) or let_go(answer))
    talk = _Connector(root, packets)
    files = {talk.placed(path): text for path, text in (WHOLE_VOCABULARY | WHOLE_DOMAINS).items()}
    small, whole, held, edited, both, full, after, small_full, cut = same_parts(root, engine, tmp_path, packets, files, talk)

    def games(packet: dict) -> dict:
        return next(entry for entry in packet["domain_profiles"]["profiles"] if entry["domain"] == "games")

    def goals(packet: dict) -> str:
        return " ".join(line["text"] for line in games(packet).get("lines", ()))

    assert games(small)["omitted"] and "never four" not in str(small), small["domain_profiles"]
    assert "never four" in goals(whole) and not games(whole)["omitted"], whole["domain_profiles"]
    assert games(held)["state"] == "unchanged" and "never seven" in goals(edited)
    [edited_goal] = [line["text"] for line in games(edited)["lines"] if "never seven" in line["text"]]
    assert edited_goal.endswith("(except during a tournament)"), edited_goal
    assert not games(both)["omitted"], both["domain_profiles"]
    assert "never seven" in goals(full) and games(after)["state"] == "unchanged", full["domain_profiles"]
    assert games(small_full)["omitted"] and "never seven" not in str(small_full), small_full["domain_profiles"]
    assert games(cut)["omitted"] and games(cut)["lines"], cut["domain_profiles"]

    # The engine recorded the page behind an added line, so the door keeps the reply back when that page may not leave.
    hidden = talk.placed(f"{PROFILES}/Tables/more-games.md")
    named = [hidden in {record["path"] for record in answer.records} for answer in answers]
    assert any(named), named
    answer = next(answer for answer, found in zip(answers, named, strict=True) if found)
    if not nested:
        return  # The rules below are written for the nested layout. The record they rest on is shown for both.
    with request_scope(_external()):
        assert hidden not in read_door_recall.withheld(root, answer, {"turn": TOPICS[0]})
        _withhold(root, hidden, ceiling=0)
        assert read_door_recall.withheld(root, answer, {"turn": TOPICS[0]}) == [hidden]


class _TwoProducts(_Connector):
    """A connector's conversation that keeps naming two products, of which the larger budget holds one whole."""

    def __iter__(self) -> Iterator[dict[str, Any]]:
        yield {"turn": TOPICS[1]}
        yield {"turn": TOPICS[1], "continuity": self.seen[-1]["packet"]["continuity"]}
        yield {"turn": TOPICS[1], "response_detail": "full"}


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
@pytest.mark.parametrize("larger, together", [(3000, 1000), (1000, 400), (800, 60)], ids=["short", "filled", "named"])
def test_a_second_profile_without_room_whole_is_served_as_python_serves_it(
    vault_root, engine, tmp_path, packets, larger, together,  # noqa: F811
):
    """Catches an engine that only names the second product of a message while its short form has room, one that gives
    that form the rest of the larger budget alone, and one that serves it where even that has no room."""
    budgets = ("schema_version: 1\nbudgets:\n  profile_lexical_floor: 1.0\n  domain_profile_max_chars: 400\n"
               f"  profiles_max_chars: {together}\n  connector_profiles_max_chars: {larger}\n")
    files = WHOLE_VOCABULARY | WHOLE_DOMAINS | {CONVENTIONS: budgets}
    both, held, full = same_parts(vault_root, engine, tmp_path, packets, files, _TwoProducts(vault_root, packets))

    def served(packet: dict) -> dict[str, dict]:
        return {entry["domain"]: entry for entry in packet["domain_profiles"]["profiles"]}

    [first] = [name for name in ("games", "music") if name in served(both) and not served(both)[name]["omitted"]]
    [second] = {"games", "music"} - {first}
    for packet in (both, full):
        named = {entry["domain"] for entry in packet["domain_profiles"]["omitted"]}
        assert served(packet)[first]["lines"] and not served(packet)[first]["omitted"], packet["domain_profiles"]
        if together == 60:
            assert second in named and second not in served(packet), packet["domain_profiles"]
        else:
            assert second not in named and served(packet)[second]["lines"], packet["domain_profiles"]
            assert served(packet)[second]["omitted"], packet["domain_profiles"]
    # The first takes no room once the caller holds it, so the second has all of the larger budget.
    assert served(held)[first]["state"] == "unchanged" and served(held)[second]["lines"], held["domain_profiles"]
    assert bool(served(held)[second]["omitted"]) == (larger < 3000), held["domain_profiles"]


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
def test_a_goal_whose_category_the_engine_leaves_to_python_is_in_the_reply(
    vault_root, engine, tmp_path, packets,  # noqa: F811
):
    """A category for one kind of page alone is read by Python. The recall goes back whole, with the same larger budget."""
    kept = f"{PROFILES}/more-games.md"
    [text] = profile("more-games", "games", *(f"[goal] Pack tactical board {number} {CREW}last" for number in range(3)),
                     f"[house_aim] Seat two people {CREW * 2}and never four.").values()
    files = WHOLE_VOCABULARY | DOMAINS | {kept: text, f"{SCHEMA}/semantic-language-registry.yaml": (
        "schema_version: 1\ncategories:\n  house_aim:\n    description: What the house wants.\n"
        "    scope: {page_types: [profile]}\n")}
    small, whole = {"turn": TOPICS[0], "max_chars": 2000}, {"turn": f"{TOPICS[0]}?"}
    served = same_parts(vault_root, engine, tmp_path, packets, files, (small, whole),
                        carried=dict.fromkeys((small["turn"], whole["turn"]), "page_unported"))
    assert "never four" not in str(served[0]) and "never four" in str(served[1]["domain_profiles"]), served[1]["domain_profiles"]


#: More domains than a reply names, whose profiles all share the words of one message.
SHELVES = {
    f"{SCHEMA}/source-taxonomy.yaml":
        "schema_version: 1\ndomains:\n" + "".join(f"  shelf-{number}: {{label: Shelf {number}}}\n" for number in range(9)),
    f"{SCHEMA}/activation-conventions.yaml": "schema_version: 1\nbudgets:\n  profile_lexical_floor: 0\n",
    **{path: text for number in range(9) for path, text in profile(
        f"shelf-{number}", f"shelf-{number}", f"[goal] Each porcelain vase dries slowly {'and evenly ' * number}first.").items()},
    # The turn reaches a page beside the profiles, or the comparison calls it empty.
    **page("Porcelain vase kiln", "type: insight\nstatus: active\n", "The kiln shelf holds each porcelain vase.\n"),
}


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
def test_a_connector_recall_names_as_few_profiles_without_room_as_python_does(
    vault_root, engine, tmp_path, packets,  # noqa: F811
):
    """Catches an engine that names each product that matched, and one that also cuts the list of a reply in full detail."""
    asked = {"turn": "What does the porcelain vase kiln dry first"}
    turns = (asked, asked | {"max_chars": 2000}, asked | {"response_detail": "full"})
    blocks = [packet["domain_profiles"] for packet in same_parts(vault_root, engine, tmp_path, packets, SHELVES, turns)]

    assert [(len(block["omitted"]), block.get("omitted_more")) for block in blocks] == [(3, 4), (3, 4), (7, None)], blocks


class _Session(list):
    """What the hook of a coding agent fetches: the session's context, and again with the token of the fetch before. Its
    person saves a level before the last fetch."""

    def __init__(self, root: Path, seen: list[dict]) -> None:
        super().__init__([TOPICS[0]])
        self.root, self.seen = root, seen

    def __iter__(self) -> Iterator[dict[str, Any]]:
        sent = {"turn": "", "client": "claude-code", "session": "ep-" + "5a" * 16, "workspace": "northern-corridor",
                "native_skills": ["lantern-care"]}
        yield {**sent, "max_chars": 3000}
        yield {**sent, "max_chars": 3000, "continuity": self.seen[-1]["packet"]["continuity"]}
        with request_scope(self.seen[-1]["principal"]):
            prominence_preferences.set_preference(self.root, "light", "missing")
        yield {**sent, "turn": TOPICS[0], "continuity": self.seen[-1]["packet"]["continuity"]}
        elsewhere = {**sent, "session": "ep-" + "6b" * 16}
        # A folder whose repository is bound to one project, in a session that also worked in two others.
        yield {**elsewhere, "workspace": "somewhere-else", "repository": REPOSITORIES["harbour-books"],
               "repositories": [REPOSITORIES["night-kitchen"], "ab" * 12, REPOSITORIES["harbour-books"]]}
        # The turn itself, as the hook's other mode sends it, then with what an agent may ask for beside it.
        said = {"recent": [{"role": "user", "text": "Tell me about analogue warm albums."},
                           {"role": "assistant", "text": "Here they are."}]}
        yield Unnamed({**elsewhere, "turn": TOPICS[0], "conversation": said})
        yield Unnamed(turn="", client="claude-code", max_chars=3000)
        yield Unnamed({**elsewhere, "turn": TOPICS[0], "trigger": "task_refresh", "initiator": "studio-agent",
                       "conversation": {**said, "focus": TOPICS[1]}})
        yield Unnamed({**elsewhere, "turn": TOPICS[1], "response_detail": "full"})


#: The keys that a hook sends of two working copies, each bound to a project with domains of its own.
REPOSITORIES = {name: repository_key(f"example.test/crew/{name}") for name in ("harbour-books", "night-kitchen")}
BOUND = {f"{SCHEMA}/project-keys.yaml": VOCABULARY[f"{SCHEMA}/project-keys.yaml"] + "".join(
    f"  {name}:\n    folder: {name}\n    category: logistics\n    label: {label}\n    domain: [{domain}]\n"
    f"    repositories: [https://example.test/crew/{name}]\n"
    for name, label, domain in (("harbour-books", "Harbour books", "music"), ("night-kitchen", "Night kitchen", "cooking")))}


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
def test_a_hook_fetches_what_python_gives_it(vault_root, engine, tmp_path, packets, monkeypatch):  # noqa: F811
    """Catches a session fetch that goes to Python because it comes over REST, a call that is spelled as another door
    spells it, and a hook that never learns its person's saved level, or that there is none."""
    monkeypatch.setenv("EVERMATTER_REST_API_KEY", "an-invented-key")
    monkeypatch.setenv("EVERMATTER_CONFIG_PATH", str(tmp_path / "machine.json"))
    monkeypatch.delenv("EVERMATTER_PROMINENCE", raising=False)
    start, held, turned, bound, spoken, unnamed, refreshed, full = same_parts(
        vault_root, engine, tmp_path, packets, VOCABULARY | BOUND | DOMAINS | STANDING, _Session(vault_root, packets),
        hook=True)
    assert start["hook_cadence"] == held["hook_cadence"] == {"source": "none"}
    assert turned["hook_cadence"] == {"level": "light", "source": "preference"}
    assert start["stance"]["state"] == "ready" and held["stance"]["state"] == "unchanged", held
    served = {profile["domain"] for profile in bound["domain_profiles"]["profiles"]}
    assert {"music", "cooking"} <= served, bound["domain_profiles"]
    # Only the fetch that names itself is told the level, so none of these is one that the header would change.
    assert not any("hook_cadence" in packet for packet in (spoken, unnamed, refreshed, full)), unnamed
    assert "hook_cadence" in bound and unnamed["stance"]["state"] == "ready", unnamed
    assert spoken["generation"]["conversation"] == refreshed["generation"]["conversation"] == "applied", spoken
    assert refreshed["trigger"] == "task_refresh" and refreshed["initiator"] == "studio-agent", refreshed

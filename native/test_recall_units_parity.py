"""Compare the recall parts that serve single units of a page with Python's: the stance, the rules in
force, the profiles and the registers.

``PYTHONPATH=tests pytest -p conftest native/test_recall_units_parity.py`` runs it.
"""

from __future__ import annotations

import asyncio
import re
import sys
import time
import uuid
from collections.abc import Iterator
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest

REPOSITORY = Path(__file__).resolve().parents[1]
for entry in (REPOSITORY, REPOSITORY / "native"):
    sys.path.insert(0, str(entry))

from test_recall_parity import (  # noqa: E402
    NOTES,
    Unnamed,
    at_one_time,
    built_engine,  # noqa: F401
    call,
    compiled_at,
    coordinator_url,  # noqa: F401
    difference,
    engine,  # noqa: F401
    engine_recall,
    packets,  # noqa: F401
    release,  # noqa: F401
    runtime_dir,  # noqa: F401
    same_parts,
    seed,
    vault_root,  # noqa: F401
)
from test_recall_work_parity import install_knowing  # noqa: E402
from test_search_parity import underived  # noqa: E402

from evermatter import (  # noqa: E402
    domain_profiles,
    episode_nudge,
    prominence_preferences,
    working_set_currency,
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
        "- [decision] Runners are waxed overnight (except before the slipway winter rules change)\n\n"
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
    compiled_at("What are the slipway winter rules?", 500),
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
        # Room for some of the rules and not for all of them.
        f"{SCHEMA}/activation-conventions.yaml": "schema_version: 1\nbudgets:\n  standing_rules_max_chars: 2400\n",
        "Knowledge Base/_access.yaml":
            f"readonly:\n  - {folder.partition('/')[2]}/\n  - {NOTES.partition('/')[2][:-2]}\n",
    }, TURNS)
    stance = served[0]["stance"]
    assert "A closed habit" not in str(served) and stance["items"], stance
    assert stance["expired"] == 1 and any("review_due" in item for item in stance["items"]), stance
    rules = [packet["standing_rules"] for packet in served]
    assert any(item["replaced"] for block in rules for item in block["items"]), rules
    assert any(block["overflow_refs"] for block in rules), rules
    waxed = [item for block in rules for item in block["items"] if "waxed" in item["text"]]
    assert waxed and not any(item["shares_turn_terms"] for item in waxed), rules
    assert rules[-1]["state"] == "empty", rules[-1]
    assert rules[-2]["reason"] == "slice_unavailable", (served[-2]["turn_slice"], rules[-2])


def changes(name: str, *dates: tuple[int, int]) -> str:
    """A rule and the changes to it, each of which replaces the one before. Each has its start and its end in days from
    today, and 0 where it states none."""
    today, text = date.today(), ""
    for at, days in enumerate(dates):
        rows = [f"- id: {name}-{at}"]
        rows += [f"- {row}: {today + timedelta(days)}" for row, days in zip(("as_of", "until"), days, strict=True) if days]
        rows += [f"- relations: supersedes: [[#{name}-{at - 1}]]"] if at else []
        text += "## Constraint\n" + "\n".join(rows) + f"\n\nThe {name} rope has colour {at}.\n\n"
    return text


#: A change that is to come, one that ended, a planned one that was replaced early and that replacement ended, and a
#: planned one that was replaced by one that states no start.
DATED = (
    changes("bow", (0, 0), (5, 0)) + changes("stern", (0, 0), (-30, -10))
    + changes("mast", (0, 0), (9, 0), (-5, 0)) + changes("keel", (0, 0), (-2, 0), (-5, 0))
    + changes("deck", (0, 0), (9, 0), (-5, -3)) + changes("rail", (0, 0), (9, 0), (0, 0))
)


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
def test_a_change_with_dates_is_python_s(vault_root, engine, tmp_path, packets):  # noqa: F811
    """Catches a change that is served as in force before its day, and an earlier rule that is served as settled after its
    change ended or was replaced early."""
    front = "type: insight\nstatus: active\nupdated: 2026-09-05\n"
    served = same_parts(
        vault_root, engine, tmp_path, packets,
        page("Rope habits", f"{front}stance: true\n", DATED) | page("Mooring rope rules", front, DATED),
        ("mooring rope rules", "What are the mooring rope rules?"),
    )
    for block in ("stance", "standing_rules"):
        said = str([packet[block]["items"] for packet in served])
        for mark in ("[Not in force before ", "a change to this ran from ", "was itself replaced from an earlier day"):
            assert mark in said, (block, mark, said)


PROFILES = "Knowledge Base/Notes/Profiles"


def profile(name: str, topics: str, *lines: str, more: str = "") -> dict[str, str]:
    front = f"type: profile\nstatus: active\nupdated: 2026-08-01\ntopics: [{topics}]\n{more}"
    text = "".join(f"- {line} ^{name}{number}\n" for number, line in enumerate(lines))
    return {f"{PROFILES}/{name}.md": f"---\n{identity(name)}{front}---\n\n# {name}\n\n{text}"}


#: Domains with one above another, a project that works in two of them, keys that are tied to one, and small budgets.
SCHEMA = "Knowledge Base/_Schema"
VOCABULARY = {
    f"{SCHEMA}/source-taxonomy.yaml":
        "schema_version: 1\ndomains:\n  media: {label: Media}\n  games: {label: Games, parent: media}\n"
        "  music: {label: Music, parent: media}\n  cooking: {label: Cooking}\n  sailing: {label: Sailing}\n"
        "  dredging: {label: Dredging}\n  chartering: {label: Chartering}\n  piloting: {label: Piloting}\n",
    f"{SCHEMA}/activation-conventions.yaml":
        "schema_version: 1\nbudgets:\n  profile_lexical_floor: 1.0\n  domain_profile_max_chars: 700\n"
        "  profiles_max_chars: 1000\n",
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
        "    label: Northern corridor\n    domain: [cooking, sailing, dredging]\n"
        "  outer-pier:\n    folder: Outer Pier\n    category: logistics\n    label: Outer pier\n    tenant_scoped: true\n"
        "    domain: [piloting, cooking]\n",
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
    **profile("chartering", "chartering", "[rule] Charter tactical crews by the season.", more="project: outer-pier\n"),
    # No project of its own, but the registry gives its domain to that client alone.
    **profile("piloting", "piloting", "[rule] Pilot tactical crews at slack water."),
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
    # A profile by its name alone, and a client's in its project and by its name.
    "  Dredging? ",
    {"turn": "Which tactical cooperative games suit tonight", "workspace": "outer-pier"},
    "chartering",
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
    assert {"subject", "semantic", "named"} <= routes if meaning else {"ancestor", "subject", "lexical", "named"} <= routes, blocks
    assert all("others" in block for block in blocks) and not re.search("Chartering|Piloting", str(blocks[:8])), blocks
    assert all(name in str(blocks[8]) for name in ("Chartering", "Piloting")), blocks[8]
    assert blocks[9]["profiles"][0]["domain"] == "chartering", blocks[9]
    if not meaning:
        assert any(block["omitted"] for block in blocks) and any(entry["omitted"] for entry in entries), blocks
    assert any("subjects" in entry for entry in entries), blocks
    registers = [entry for packet in served for entry in packet["domain_registers"]["registers"]]
    assert any(entry["keys"] for entry in registers) and any(not entry["keys"] for entry in registers), registers


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
def test_what_lies_past_the_guards_of_the_profiles_is_counted_as_python_counts_it(
    vault_root, engine, tmp_path, monkeypatch, packets,  # noqa: F811
):
    """Catches names that end without a word about the rest."""
    monkeypatch.setattr(domain_profiles, "OTHERS_MAX_CHARS", 20)
    monkeypatch.setattr(domain_profiles, "OMITTED_MAX", 0)
    served = same_parts(vault_root, engine, tmp_path, packets, VOCABULARY | DOMAINS, TOPICS)
    blocks = [packet["domain_profiles"] for packet in served]
    assert any("more: call search_memory" in block["others"] for block in blocks), blocks
    assert any("more profiles fit and are not listed" in block.get("note", "") for block in blocks), blocks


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
    *(compiled_at("Which glaze firing schedule suits the kiln this week?", size) for size in (500, 600, 800)),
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


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
def test_a_warm_engine_follows_a_changed_deadline_word(vault_root, engine, tmp_path, packets, monkeypatch):  # noqa: F811
    path = f"{NOTES}/glaze-firing-schedule.md"
    pages = VIEWS | {path: VIEWS[path].replace("(2026-03-01)", "(zibble: 2026-03-01)")}
    args = FIRINGS[0]

    def candle(packet):
        return next(item for item in packet["positions"]["items"] if item["ref"].endswith("#candle"))

    async def changed(client, engine_client):
        cue = working_set_currency._DEADLINE_CUE
        changed_cue = re.compile(cue.pattern.replace(r"\bdue", r"\bzibble"), cue.flags)
        monkeypatch.setattr(working_set_currency, "_DEADLINE_CUE", changed_cue)
        episode_nudge.reset_state()
        await call(client, "recall_context", args)
        theirs = packets[-1]["packet"]
        assert "date" not in candle(theirs), candle(theirs)
        ours = await asyncio.to_thread(engine_recall, engine_client, vault_root, args)
        assert ours.status == "served", ours
        assert not (wrong := difference(theirs, at_one_time(theirs, ours.reply))), wrong

    [before] = same_parts(vault_root, engine, tmp_path, packets, pages, [args], then=changed)
    assert candle(before)["date"] == "2026-03-01"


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
        # The folder key as a hook derives it, with which the reply names the tools of its agent.
        yield {**sent, "turn": TOPICS[0], "workspace": "7c" * 12}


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
    start, held, turned, bound, spoken, unnamed, refreshed, full, derived = same_parts(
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
    assert "with read_page before" in derived["user_summary"], derived["user_summary"]
    assert "with read_memory before" in full["user_summary"], full["user_summary"]

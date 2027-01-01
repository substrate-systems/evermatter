"""Compare the saved lines that fit a turn with Python's (`fitting_lines.py`).

Each case holds Python's packet to what the case is about, so that two empty blocks prove nothing by being equal.

``PYTHONPATH=tests pytest -p conftest native/test_recall_lines_parity.py`` runs it.
"""

from __future__ import annotations

import asyncio
import dataclasses
import re
import sys
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest

REPOSITORY = Path(__file__).resolve().parents[1]
for entry in (REPOSITORY, REPOSITORY / "native"):
    sys.path.insert(0, str(entry))

from test_governance_egress import _external  # noqa: E402
from test_recall_parity import (  # noqa: E402
    NOTES,
    built_engine,  # noqa: F401
    compiled_at,
    coordinator_url,  # noqa: F401
    engine,  # noqa: F401
    engine_recall,
    packets,  # noqa: F401
    recall_frame,
    release,  # noqa: F401
    runtime_dir,  # noqa: F401
    same_parts,
    vault_root,  # noqa: F401
)
from test_recall_units_parity import SCHEMA, changes, identity, page  # noqa: E402
from test_recall_work_parity import install_knowing  # noqa: E402

from evermatter import (  # noqa: E402
    commands,
    context_refs,
    embeddings,
    fitting_lines,
    procedure_approval,
    ranking_config,
    working_set,
)
from evermatter.governance.principal import request_scope  # noqa: E402

pytestmark = pytest.mark.timeout(550)

FRONT = "type: insight\nstatus: active\nupdated: 2026-09-05\n"


def budgets(**room: int) -> dict[str, str]:
    lines = "".join(f"  {name}_max_chars: {most}\n" for name, most in room.items())
    return {f"{SCHEMA}/activation-conventions.yaml": f"schema_version: 1\nbudgets:\n{lines}"}


def blocks(served: list[dict]) -> list[dict[str, Any]]:
    return [packet["fitting_lines"] for packet in served]


def texts(block: dict[str, Any]) -> list[str]:
    return [item["text"] for item in block["items"]]


#: Four pages with more lines that fit than one page or the block may show. Two of them have words of their own, and one
#: line says what another page's line says.
SHELVES = {
    path: text for shelf, tail in (("north", "near the kiln"), ("south", ""), ("east", "under the sieve"), ("west", ""))
    for path, text in page(f"Clay trolley shelf {shelf}", FRONT, f"What stands on the {shelf} shelf.\n\n" + "".join(
        f"- [fact] The {shelf} trolley carries clay bag {number} {tail} (2026-03-0{number}) ^{shelf}{number}\n"
        for number in range(1, 5)
    ) + "- [tip] Glaze buckets stay shut ^shut\n- [fact] A trolley of clay needs two people ^people\n").items()
}
CLAY = "Which trolley has the clay?"
#: Near enough to the lines on the bags that their vectors clear the level of chance.
BAGS = "The trolley carries clay bag 2"
TURNS = (
    BAGS,
    CLAY,
    "Which trolley near the kiln has the clay, and is the sieve clean?",
    {"turn": CLAY, "conversation": {"focus": "glaze buckets"}},
    compiled_at(CLAY, 900),
    "clay",
    "Thanks!",
)


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
@pytest.mark.parametrize("meaning", ["", "ready", "uncalibrated"], ids=["words", "vectors", "vectors_that_tell_no_chance"])
def test_the_lines_that_fit_a_turn_are_python_s(
    vault_root, engine, tmp_path, monkeypatch, packets, meaning,  # noqa: F811
):
    """Catches a line in another place, one too many of a page or of the block, and a count that is off."""
    if meaning:
        install_knowing(tmp_path, monkeypatch, SHELVES, TURNS)
    if meaning == "uncalibrated":
        most = dataclasses.replace(ranking_config.DEFAULT_RANKING, working_set_semantic_min_population=100_000)
        monkeypatch.setattr(ranking_config, "DEFAULT_RANKING", most)
    by_meaning: list[bool] = []
    ranked = fitting_lines._ranked

    def watched(rows, message, scores):
        lines = ranked(rows, message, scores)
        by_meaning.append(bool(lines and scores and message.floor(len(rows)) is not None))
        return lines

    monkeypatch.setattr(fitting_lines, "_ranked", watched)
    served = same_parts(vault_root, engine, tmp_path, packets, SHELVES, TURNS, meaning=bool(meaning))
    assert any(by_meaning) is (meaning == "ready"), by_meaning
    found = blocks(served)
    full = found[0]
    assert full["state"] == "ready" and len(full["items"]) == fitting_lines.MOST and full["omitted"] > 0, full
    of_page = [item["title"] for item in full["items"]]
    assert max(map(of_page.count, of_page)) == fitting_lines.PER_PAGE, full
    # A turn on nothing that is saved.
    assert found[-1] == {"state": "empty", "supersession": "checked", "items": [], "omitted": 0}, found[-1]
    assert texts(found[1]) != texts(found[2]), "another turn ranks the lines otherwise"


#: Two pages, one of which has more lines that fit than its share.
FEW = page("Clay trolley log", FRONT, "The log.\n\n" + "".join(
    f"- [fact] On day {number} the trolley brought clay ^day{number}\n" for number in range(1, 6)
)) | page("Clay trolley repairs", FRONT, "- [fact] The trolley squeaks when clay is wet ^wet\n")


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
def test_the_places_that_stay_free_go_to_the_same_pages_as_in_python(vault_root, engine, tmp_path, packets):  # noqa: F811
    [served] = same_parts(vault_root, engine, tmp_path, packets, FEW, [CLAY])
    titles = [item["title"] for item in served["fitting_lines"]["items"]]
    assert titles.count("Clay trolley log") > fitting_lines.PER_PAGE, served["fitting_lines"]
    assert titles.index("Clay trolley repairs") < len(titles) - 1, "every page has its turn first"


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
def test_a_reply_that_also_names_a_project_shows_the_lines_as_in_python(vault_root, engine, tmp_path, packets):  # noqa: F811
    """A project has no page of its own, and both engines once left the whole block out for it."""
    keys = {f"{SCHEMA}/project-keys.yaml": "projects:\n  clay: {folder: Clay, category: domain, domain: crafts}\n"}
    member = page("Kiln log", FRONT + "projects: [clay]\n", "The kiln needs two days to cool.\n")
    [served] = same_parts(vault_root, engine, tmp_path, packets, FEW | member | keys, [CLAY])
    assert "project:clay" in [item["ref"] for item in served["turn_slice"]["items"]], served["turn_slice"]
    assert served["fitting_lines"]["items"], served["fitting_lines"]


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
def test_a_line_that_another_block_shows_is_left_out_as_in_python(vault_root, engine, tmp_path, packets):  # noqa: F811
    """Catches a rule that stands twice in one reply, and a line that is missing from both."""
    pages = page("Clay orders", FRONT, (
        "Orders.\n\n- [decision] The trolley brings clay from one supplier only ^rule\n\n- [tip] The trolley for clay is booked by noon ^tip\n"
    )) | page("Clay orders of last year", FRONT, "How clay orders went.\n")
    [served] = same_parts(vault_root, engine, tmp_path, packets, pages, ["clay orders and the clay trolley"])
    assert ["supplier" in item["text"] for item in served["standing_rules"]["items"]] == [True], served["standing_rules"]
    assert texts(served["fitting_lines"]) == ["The trolley for clay is booked by noon"], served["fitting_lines"]


#: Rules that the rules block has no room for: one in force, one that starts later and its earlier rule, one whose change
#: ran out. Then a corrected line, one that ended, and one whose review is due.
DATED = page("Kiln rope rules", FRONT, (
    "Rules.\n\n- [decision] The kiln rope has a knot at each end (except in winter) #rope ^knots\n\n"
    + changes("bow", (0, 0), (5, 0)) + changes("stern", (0, 0), (-30, -10)) + changes("keel", (4, 0))
)) | page("Kiln rope facts", FRONT, (
    "Facts.\n\n- [fact] The kiln rope costs nine crowns ^old\n\n"
    "## Finding\n- id: new\n- relations: supersedes: [[#old]]\n\nThe kiln rope costs twelve crowns.\n\n"
    f"## Finding\n- id: over\n- until: {date.today() - timedelta(3)}\n\nThe kiln rope is sold at half price.\n\n"
    "## Finding\n- id: due\n- check_by: 2020-02-02\n\nThe kiln rope is stored on the left hook.\n"
))


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
@pytest.mark.parametrize("turn", ["Which kiln rope colour?", "How many crowns for a kiln rope with a knot?"])
def test_a_line_is_as_current_as_in_python(vault_root, engine, tmp_path, packets, turn):  # noqa: F811
    """Catches a rule that is marked as in force before its day or after a change to it ran out, and a line served after
    another one replaced it."""
    pages = DATED | budgets(standing_rules=0, fitting_lines=8000)
    [served] = same_parts(vault_root, engine, tmp_path, packets, pages, [turn])
    items = served["fitting_lines"]["items"]
    said = str(items)
    assert "nine crowns" not in said and "half price" not in said, items
    marked = {item["text"] for item in items if item.get("rule_in_force")}
    unsure = [item for item in items if item["text"].startswith("[Not ")]
    assert not any("rule_in_force" in item for item in unsure), items
    if "crowns" in turn:
        assert any("knot" in text and "except in winter" in text for text in marked), items
        assert "twelve crowns" in said, items
    else:
        assert any("[Not in force before" in item["text"] for item in unsure), items
        assert any("a change to this ran from" in item["text"] for item in unsure), items


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
def test_a_line_whose_review_is_due_and_lines_without_a_name_are_python_s(vault_root, engine, tmp_path, packets):  # noqa: F811
    """A page without an identity of its own, a line without a name, two lines with one name, and a unit that the port does
    not read beside the ones that fit. None of them keeps the recall from the engine."""
    plain = f"{NOTES}/kiln-hook-log.md"
    pages = {
        plain: f"---\n{FRONT}---\n\n# Kiln hook log\n\n- [fact] The kiln hook bends\n- [fact] One kiln hook is spare ^spare\n",
    } | page("Kiln hook facts", FRONT, (
        "- [fact] Paint is dry ^twice\n\n- [fact] Paint is wet ^twice\n\n"
        "## Finding\n- id: due\n- check_by: 2020-02-02\n\nThe kiln hook is on the left.\n\n"
        "## Claim\n- id: held\n- asserted_by: source\n\nBuckets are blue.\n"
    ))
    [served] = same_parts(vault_root, engine, tmp_path, packets, pages, ["Where is the kiln hook?"])
    items = served["fitting_lines"]["items"]
    assert [item.get("review_due") for item in items if "on the left" in item["text"]] == ["2020-02-02"], items
    plain_refs = [item["ref"] for item in items if item["title"] == "Kiln hook log"]
    assert len(plain_refs) == 2 and all("vault/" in ref for ref in plain_refs), items


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
@pytest.mark.parametrize("replaced", ["cart", "broom"])
def test_a_line_that_another_page_replaces_is_left_to_python(vault_root, engine, tmp_path, packets, replaced):  # noqa: F811
    """Only the graph tells which unit of a page another page replaces. A change to a line that the turn does not ask for
    keeps no recall from the engine."""
    pages = page("Clay trolley parts", FRONT, (
        "- [fact] The clay trolley is a hand cart ^cart\n- [fact] The clay trolley has two wheels ^wheels\n"
        "- [fact] Brooms hang outside ^broom\n"
    )) | page("Later news", FRONT, (
        f"## Finding\n- id: later\n- relations: supersedes: [[clay-trolley-parts#{replaced}]]\n\nIt went to the yard.\n"
    ))
    refused = {CLAY: "page_unported"} if replaced == "cart" else {}
    [served] = same_parts(vault_root, engine, tmp_path, packets, pages, [CLAY], refused)
    said = texts(served["fitting_lines"])
    assert "The clay trolley has two wheels" in said, served["fitting_lines"]
    assert ("The clay trolley is a hand cart" in said) is (replaced == "broom"), served["fitting_lines"]


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
def test_a_word_that_the_engine_cannot_read_leaves_the_other_lines(vault_root, engine, tmp_path, packets):  # noqa: F811
    """One line in Greek or with a rare sign on a reached page would otherwise hand every recall of it to Python."""
    pages = page("Clay trolley signs", FRONT, (
        "- [fact] The trolley for clay has a \U0001f33f on it ^leaf\n- [fact] \u03a4\u03bf \u03b2\u03b9\u03b2\u03bb\u03af\u03bf ^greek\n"
        "- [fact] Clay trolley \u03a9 takes 10 \u00b5m clay ^mixed\n- [fact] \U0001e900\U0001e923 ^late\n"
        "- [fact] The \u0130ris trolley is for white clay ^iris\n"
    ))
    [served] = same_parts(vault_root, engine, tmp_path, packets, pages, [CLAY])
    assert len(served["fitting_lines"]["items"]) == 3, served["fitting_lines"]


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
@pytest.mark.parametrize("decided", [False, True], ids=["nobody-decided", "somebody-decided"])
def test_a_step_of_a_procedure_names_its_approval_as_python_does(
    vault_root, engine, tmp_path, packets, decided,  # noqa: F811
):
    """Whether an approval still stands depends on the text that it was given on, which Python alone compares."""
    category = working_set.method_unit_categories(vault_root)[0]
    pages = page("Clay wedging", FRONT, f"Mixing.\n\n- [{category}] Wedge the clay forty times on the trolley ^wedge\n") | page(
        "Clay wedging of last year", FRONT, "How clay was wedged on a trolley.\n")
    turn = "How do I wedge clay on the trolley?"

    async def then(_client, engine_client):
        # An entry for the page is enough: the engine does not read what it says.
        name = re.search("evermatter_id: (.+)", identity("Clay wedging"))
        (vault_root / procedure_approval._relative() / name[1]).mkdir(parents=True)
        assert procedure_approval.listed_refs(vault_root)
        ours = await asyncio.to_thread(engine_recall, engine_client, vault_root, {"turn": turn})
        # The page leads the turn too, so the task context refuses it before the lines do.
        assert (ours.status, ours.reason) == ("not_served", "not_ported"), ours

    [served] = same_parts(vault_root, engine, tmp_path, packets, pages, [turn], then=then if decided else None)
    [item] = [item for item in served["fitting_lines"]["items"] if "forty" in item["text"]]
    assert (item["category"], item["approval"]) == (category, "unapproved"), item


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
def test_a_line_that_turned_out_wrong_says_so_as_in_python(vault_root, engine, tmp_path, packets):  # noqa: F811
    """A refuted line ranks like any other, so a reply without the verdict would advise it."""
    pages = page("Clay firing", FRONT, (
        "Firing.\n\n- [fact] The trolley with clay stands still ^still\n\n## Prediction\n- id: fast\n- verdict: refuted\n\nClay from the trolley survives a fast firing.\n\n"
        "## Prediction\n- id: slow\n- verdict: Confirmed\n\nClay from the trolley survives a slow firing.\n"
    ))
    [served] = same_parts(vault_root, engine, tmp_path, packets, pages, [CLAY])
    items = served["fitting_lines"]["items"]
    verdicts = {item["ref"].rpartition("#")[2]: item.get("verdict") for item in items}
    assert verdicts == {"fast": "refuted", "slow": "confirmed", "still": None}, items
    [refuted] = [item for item in items if item.get("verdict") == "refuted"]
    assert [*refuted][-2:] == ["verdict", "ref"] and ", refuted (" in fitting_lines.item_line(refuted), refuted


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
@pytest.mark.parametrize("short", [0, 1], ids=["fits", "one-too-long"])
def test_a_verdict_counts_in_the_room_of_the_lines_as_in_python(vault_root, engine, tmp_path, packets, short):  # noqa: F811
    said = "Clay from the trolley survives a fast firing."
    name = re.search("evermatter_id: (.+)", identity("Clay firing"))[1]
    room = len(f"- prediction, refuted (Clay firing): {said} [evermatter://memory/{name}#fast]\n") - short
    pages = page("Clay firing", FRONT, f"Firing.\n\n## Prediction\n- id: fast\n- verdict: refuted\n\n{said}\n")
    [served] = same_parts(vault_root, engine, tmp_path, packets, pages | budgets(fitting_lines=room), [CLAY])
    block = served["fitting_lines"]
    assert (len(block["items"]), block["omitted"]) == (1 - short, short), block


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
@pytest.mark.parametrize(("room", "held"), [(0, 0), (100, 0), (117, 0), (118, 1), (260, 1), (261, 2), (641, 2), (642, 3)])
def test_the_room_of_the_lines_is_python_s(vault_root, engine, tmp_path, packets, room, held):  # noqa: F811
    """Catches a line that one side counts longer: it would stand in one reply and only be counted in the other."""
    long = page("Clay trolley weights", FRONT, (
        f"- [fact] The trolley with wet clay {'weighs more than one person can push and ' * 6}needs a brake ^long\n\n"
        "- [fact] The trolley with dry clay is light (2026-02-03) ^light\n\n- [fact] One clay trolley is red ^red\n"
    ))
    [served] = same_parts(vault_root, engine, tmp_path, packets, long | budgets(fitting_lines=room), [CLAY])
    block = served["fitting_lines"]
    if room == 0:
        assert block == {"state": "unavailable", "supersession": "unchecked", "reason": "disabled", "items": [], "omitted": 0}
        return
    assert (block["state"], len(block["items"]), block["omitted"]) == ("ready", held, 3 - held), block
    assert held == 0 or fitting_lines.chars(block["items"]) <= room, block
    assert ("about" in block) is bool(held), block


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
def test_nothing_that_fits_is_an_empty_block_on_both_sides(vault_root, engine, tmp_path, packets):  # noqa: F811
    """One shared word is not enough, and a word on most pages counts for nothing."""
    pages = page("Clay harvest", FRONT, "- [fact] Clay dries slowly ^slow\n") | page("Clay harvest notes", FRONT, "- [fact] Rivers rise ^rise\n")
    served = same_parts(vault_root, engine, tmp_path, packets, pages, ["Tell me of the clay harvest"])
    assert [item["title"] for item in served[0]["turn_slice"]["items"]], served[0]["turn_slice"]
    assert blocks(served) == [{"state": "empty", "supersession": "checked", "items": [], "omitted": 0}], served[0]["fitting_lines"]


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
def test_lines_without_a_vector_are_named_as_unread_as_in_python(
    vault_root, engine, tmp_path, monkeypatch, packets,  # noqa: F811
):
    """A line has no vector until the next pass over the vault. Its words may admit it until then, and the block says so."""
    install_knowing(tmp_path, monkeypatch, SHELVES, TURNS)

    async def then(client, engine_client):
        index = embeddings.peek_embedding_index(vault_root)
        with index._connect() as sidecar:
            sidecar.execute("DELETE FROM semantic_unit_vectors WHERE content LIKE '%south%'")
        packets.clear()
        reply = await client.call_tool("recall_context", {"turn": CLAY}, raise_on_error=False)
        assert not reply.is_error
        [kept] = packets
        block = kept["packet"]["fitting_lines"]
        assert (block["state"], block["reason"]) == ("partial", "meaning_unread"), block
        ours = await asyncio.to_thread(engine_recall, engine_client, vault_root, {"turn": CLAY})
        assert ours.status == "served", ours.reason
        assert ours.reply["fitting_lines"] == block

    same_parts(vault_root, engine, tmp_path, packets, SHELVES, [CLAY], meaning=True, then=then)


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
def test_a_caller_without_full_source_access_gets_no_line(vault_root, engine, tmp_path, packets):  # noqa: F811
    """Python leaves the block out for such a caller, and the engine answers none of them."""
    args = {"turn": CLAY}

    def limited() -> dict:
        with request_scope(_external()):
            return commands.op_activate_context(vault_root, **args)

    async def then(_client, engine_client):
        theirs = await asyncio.to_thread(limited)
        assert "map" in theirs and "fitting_lines" not in theirs, [*theirs]
        frame = await asyncio.to_thread(recall_frame, vault_root, args)
        for changed, reason in (({"is_owner": False}, "not_owner"), ({"unrestricted": False}, "connector_boundary")):
            asked = frame | {"principal": {**frame["principal"], **changed}}
            ours = await asyncio.to_thread(lambda asked=asked: engine_client.request("recall", args, **asked))
            assert (ours.status, ours.reason) != ("served", None) and ours.reason == reason, ours

    [served] = same_parts(vault_root, engine, tmp_path, packets, FEW, [CLAY], then=then)
    assert served["fitting_lines"]["items"], "control: the owner gets lines for this turn"


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
def test_each_shown_line_has_the_record_that_the_door_decides_by(vault_root, engine, tmp_path, packets):  # noqa: F811
    """The door releases a page by its record. A line without one would reach a caller whom its page is hidden from."""
    async def then(_client, engine_client):
        ours = await asyncio.to_thread(engine_recall, engine_client, vault_root, {"turn": CLAY})
        items = ours.reply["fitting_lines"]["items"]
        assert items
        recorded = {(context_refs.emitted(record["unit"] or ""), record["fragment"]) for record in ours.records}
        assert {(item["ref"], fitting_lines.item_line(item)) for item in items} <= recorded, ours.records

    same_parts(vault_root, engine, tmp_path, packets, FEW, [CLAY], then=then)

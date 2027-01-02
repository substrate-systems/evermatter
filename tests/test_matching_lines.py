"""A recall shows the lines of the pages it reached that match the message, whatever their kind.

The pages, the people and the subjects here are invented.
"""

import asyncio
import json
import sqlite3
from pathlib import Path

import pytest
from test_activate_context_maps import _activate
from test_context_catalogue import _built, _page, _write
from test_context_views import OWNER
from test_governance_egress import _external
from test_recorded_positions import _starve, _withhold_beside
from test_working_set_withheld_twins import _withhold

from evermatter import (
    activation_conventions,
    lexstore,
    positions,
    recall_summary,
    request_budget,
    served_context,
    session_units,
    unit_corrections,
    working_set,
    working_set_currency,
)
from evermatter._hooks import evermatter_retrieve_nudge as hook
from evermatter.governance import egress, principal

PROFILES = "Knowledge Base/Notes/Profiles"
FILLER = "Inventory of the shed: two crates, a ladder and a spare tarpaulin.\n\n"


@pytest.fixture(autouse=True)
def _maps(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    # These tests check which lines come, not how fast: a loaded runner overran the replacement lookup's own 0.1 s.
    monkeypatch.setattr(unit_corrections, "REPLACEMENT_SECONDS", 30.0)


def _recall(vault: Path, turn: str, caller=OWNER, **kwargs) -> dict:
    return _activate(vault, caller, turn=turn, **{"max_chars": 8000, **kwargs})


def _ready(vault: Path) -> None:
    _built(vault).close()
    lexstore.ensure_fresh(vault)


def _lines(packet: dict) -> list[str]:
    return [item["text"] for item in packet.get("matching_lines", {}).get("items", ())]


def _anchors(items: list[dict]) -> list[str]:
    return [item["ref"].rpartition("#")[2] for item in items]


#: A page with several preferences about its subject, and one line of another kind that answers the message.
SUBJECTS = {
    "bicycle": (
        "touring-bicycle", "Which spokes did the workshop lace into the rear wheel of the touring bicycle?",
        "I prefer wide tyres on the touring bicycle|I prefer a steel frame for touring|I like the saddle low",
        "[fact] The rear wheel was laced with double-butted spokes in crossed pairs (2026-04-11)",
    ),
    "beehive": (
        "orchard-beehive", "When did the queen in the orchard beehive start laying again?",
        "I prefer a shallow super on the orchard beehive|I like to inspect before noon|I prefer cedar boxes",
        "[observation] The queen was laying again nine days after the swarm left (2026-05-20)",
    ),
    "telescope": (
        "garden-telescope", "What did the collimation of the garden telescope need before the eclipse?",
        "I prefer a low eyepiece with the garden telescope|I like a red lamp|I prefer a heavy tripod",
        "[finding] Collimation held only after the secondary mirror screws were shimmed (2026-07-02)",
    ),
}


@pytest.mark.parametrize("subject", SUBJECTS)
def test_a_recall_shows_the_line_that_answers_whatever_its_kind(vault: Path, subject: str) -> None:
    """The recall reached the page and quoted its preferences, and never the line that gives the answer."""
    name, turn, views, answer = SUBJECTS[subject]
    page = _page(vault, name, body=(
        "".join(f"- [preference] {view} ^view-{n}\n" for n, view in enumerate(views.split("|")))
        + FILLER * 20 + f"- {answer} ^answer\n"
    ))
    _ready(vault)

    packet = _recall(vault, turn)

    assert _anchors(packet["positions"]["items"]) and "answer" not in _anchors(packet["positions"]["items"])
    line = packet["matching_lines"]["items"][0]
    text = answer.partition("] ")[2].rpartition(" (")[0]
    assert (line["text"], line["date"], line["title"]) == (text, answer[-11:-1], name)
    assert line["ref"] == f"{line['page_ref']}#answer" and page.removeprefix("Knowledge Base/") in line["page_ref"]
    assert packet["matching_lines"]["state"] == "ready"
    shown = [*_anchors(packet["positions"]["items"]), *_anchors(packet["matching_lines"]["items"])]
    assert len(shown) == len(set(shown)), "a line that the positions show is not shown again"


def test_a_misheard_name_does_not_decide_which_line_is_shown(vault: Path) -> None:
    """No line holds the name as it was heard, so the other words of the message choose the line."""
    _page(vault, "glasshouse-heating", body=(
        "Heating of the glasshouse through the winter.\n\n"
        "- [preference] I prefer vents that open by themselves ^vents\n"
        "- [fact] The Arvenholt thermostat was fitted to the north bench in the glasshouse ^thermostat\n"
        "- [fact] Seed trays live on the lower shelf ^trays\n"
    ))
    _ready(vault)

    packet = _recall(vault, "Was the Harbinhold thermostat in the glasshouse heating the north bench?")

    assert _anchors(packet["matching_lines"]["items"])[0] == "thermostat"


def test_a_long_block_does_not_win_by_its_size(vault: Path) -> None:
    """The long first block shares more words with the message than the short line that answers it."""
    long_block = (
        "The choir library keeps the parts of each concert in boxes by season, and the singers return the parts to the "
        "library after a concert. " + "Boxes are labelled by voice, counted by the librarian and stacked under the stairs. " * 12
    )
    answer = "The Advent parts came back short of two alto copies"
    _page(vault, "choir-library", body=f"- [context] {long_block} ^long\n\n" + FILLER + f"- [issue] {answer} ^answer\n")
    for n in range(4):
        _page(vault, f"concert-{n}", body=f"- [fact] The concert parts for the singers of season {n} ^c{n}\n")
    _ready(vault)
    turn = "After the concert, which alto copies did the singers in the choir library not return?"

    packet = _recall(vault, turn)

    shared = [
        len(set(turn.lower().replace("?", "").replace(",", "").split()) & set(text.lower().split()))
        for text in (long_block, answer)
    ]
    assert shared[0] > shared[1]
    assert _lines(packet)[0] == answer


def test_a_message_that_matches_no_line_adds_nothing(vault: Path) -> None:
    """The page is reached by its title and its links, and none of its lines holds a word of the message."""
    _page(vault, "lantern-repair", body="- [fact] Cotton burns cleaner than felt ^wick\n- [preference] I like brass ^brass\n")
    _ready(vault)

    packet = _recall(vault, "lantern repair")

    assert "lantern-repair" in json.dumps(packet["turn_slice"]["items"])
    assert "matching_lines" not in packet


def test_a_turn_without_words_runs_no_search(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _page(vault, "lantern-repair", body="- [fact] Cotton burns cleaner than felt ^wick\n")
    _ready(vault)

    assert "matching_lines" not in _recall(vault, "")
    assert "matching_lines" not in _recall(vault, "and what about it?")


def test_one_page_gives_three_lines_and_one_reply_six(vault: Path) -> None:
    """Without the bounds one page with many near lines would take the place of what the others say."""
    for n in range(4):
        _page(vault, f"pulley-log-{n}", body="".join(
            f"- [fact] The mill pulley {n} ran with belt tension mark {n}{line} ^p{n}-{line}\n\n" for line in range(5)
        ))
    _ready(vault)

    items = _recall(vault, "What belt tension did the mill pulley run with?")["matching_lines"]["items"]

    assert len(items) == 6
    assert max(sum(item["page_ref"] == page for item in items) for page in {item["page_ref"] for item in items}) == 3


def test_a_line_of_a_reached_profile_page_is_shown_once(vault: Path) -> None:
    """A profile serves as much of its page as fits, in the page's order, so the line that answers could be left out."""
    _write(
        vault, "Knowledge Base/_Schema/source-taxonomy.yaml",
        "schema_version: 1\ndomains:\n  sailing: {label: Sailing, path_label: Sailing, description: Boats and sails.}\n",
    )
    # One short page scores a matching word far below the shipped keyword floor of a profile.
    limits = activation_conventions.override_path(vault)
    limits.parent.mkdir(parents=True, exist_ok=True)
    limits.write_text("schema_version: 1\nbudgets: {profile_lexical_floor: 0.1}\n", encoding="utf-8")
    activation_conventions.clear_cache()
    habits = "".join(
        f"- [preference] Sailing habit {n}: {'keep the lines coiled, the fenders out and the log written. ' * 6}^habit-{n}\n"
        for n in range(12)
    )
    _write(
        vault, f"{PROFILES}/sailing.md",
        "---\ntype: profile\nstatus: active\ntopics: [sailing]\n---\n\n# Sailing\n\n"
        f"{habits}- [fact] The spinnaker halyard was replaced in the winter refit, {'and the old rope went to the school. ' * 9}^halyard\n",
    )
    _ready(vault)

    packet = _recall(vault, "Sailing: when was the spinnaker halyard replaced?")

    [profile] = packet["domain_profiles"]["profiles"]
    assert profile["lines"] and "halyard" not in _anchors(profile["lines"])
    shown = _anchors(packet["matching_lines"]["items"])
    assert shown[0] == "halyard" and not set(shown) & set(_anchors(profile["lines"]))


REPLACED = (
    "- [decision] The observatory dome opens toward the east ^first\n\n"
    "## Decision\n- id: second\n- relations: supersedes: [[#first]]\n\nThe observatory dome opens toward the south.\n\n"
    "## Claim\n- id: ended\n- until: 2020-01-01\n\nThe observatory dome is closed for paint.\n\n"
    "## Claim\n- id: review\n- check_by: 2020-02-02\n\nThe observatory dome motor needs its grease.\n"
)


def test_a_replaced_or_ended_line_is_not_shown_as_current(vault: Path) -> None:
    """`positions` and the rules drop such a line, and a search by words alone would bring it back as an answer."""
    _page(vault, "observatory", body=REPLACED)
    _page(vault, "old-observatory", "superseded_by: observatory\n", body="- [fact] The observatory dome opens by hand ^hand\n")
    _ready(vault)

    packet = _recall(vault, "Which way does the observatory dome open?")

    found = {item["ref"].rpartition("#")[2]: item for item in packet["matching_lines"]["items"]}
    rules = _anchors(packet["standing_rules"]["items"])
    assert set(found) | set(rules) == {"second", "review"}, (found, rules)
    assert found["review"]["review_due"] == "2020-02-02"
    assert not {"first", "ended", "hand"} & set(found)


def test_a_line_that_another_page_replaced_is_not_shown(vault: Path) -> None:
    _page(vault, "ferry-times", body="- [fact] The ferry leaves the north pier at noon ^noon\n- [fact] The ferry has a bar ^bar\n")
    _page(vault, "ferry-changes", body=(
        "## Decision\n- id: later\n- relations: supersedes: [[ferry-times#noon]]\n\nThe ferry leaves the north pier at two.\n"
    ))
    _ready(vault)

    packet = _recall(vault, "When does the ferry leave the north pier?")

    shown = {*_anchors(packet["matching_lines"]["items"]), *_anchors(packet["standing_rules"]["items"])}
    assert "noon" not in _anchors(packet["matching_lines"]["items"]) and "later" in shown


def test_a_line_too_long_for_the_block_is_named_and_costs_no_other_line(vault: Path) -> None:
    from evermatter import matching_lines

    long_line = "The quarry winch " + "was greased, tested and logged by the morning crew, " * 170 + "and then it held."
    _page(vault, "quarry-winch", body=f"- [fact] {long_line} ^long\n\n- [fact] The quarry winch drum holds forty turns ^drum\n")
    _ready(vault)

    block = _recall(vault, "How many turns does the quarry winch drum hold?")["matching_lines"]

    assert len(long_line) > matching_lines.MAX_CHARS
    assert _anchors(block["items"]) == ["drum"]
    assert [ref.rpartition("#")[2] for ref in block["overflow_refs"]] == ["long"]


# --------------------------------------------------------------------------- #
# Who may see a line
# --------------------------------------------------------------------------- #


def _reach(monkeypatch: pytest.MonkeyPatch, page: str, after_compile=None) -> None:
    """`page` joins the reach as a served lead's link would. `after_compile` runs before terminal egress decides."""
    from evermatter import matching_lines

    compile_block = matching_lines.compile_block

    def compile_with_page(root, caller, *, reach, **kwargs):
        block = compile_block(root, caller, reach={*reach, page}, **kwargs)
        if after_compile is not None:
            after_compile()
        return block

    monkeypatch.setattr(matching_lines, "compile_block", compile_with_page)


HIDDEN = "- [fact] The signal tower lamp was moved to the harbour office ^lamp\n"
LAMP = "Where did the signal tower lamp go?"


def test_a_withheld_page_gives_no_line(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The block must not tell a guest the text, the ref or the title of a page that the policy withholds."""
    hidden = _page(vault, "signal-tower", body=HIDDEN)
    _page(vault, "signal-flags", body="- [fact] The signal tower flags are in the loft ^flags\n")
    _withhold(vault, hidden, ceiling=0)
    _ready(vault)
    _reach(monkeypatch, hidden)

    owner = _recall(vault, LAMP)
    guest = _recall(vault, LAMP, _external())

    assert _anchors(owner["matching_lines"]["items"])[0] == "lamp"
    assert "harbour office" not in json.dumps(guest) and "signal-tower" not in json.dumps(guest)


def _excerpted(vault: Path, monkeypatch: pytest.MonkeyPatch, body: str, after_compile=None) -> str:
    page = _page(vault, "signal-tower", body=body)
    _withhold(vault, page, ceiling=egress.LEVEL_EXCERPT)
    _ready(vault)
    _reach(monkeypatch, page, after_compile)
    return page


def test_a_guest_served_excerpts_gets_no_more_of_a_page_than_one_excerpt(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Three lines fit the excerpt one by one, and together they would hand over more of the page than it allows."""
    line = "The signal tower lamp was cleaned in round {n}, " + "and the keeper wrote the hour in the book, " * 6
    _excerpted(vault, monkeypatch, "".join(f"- [fact] {line.format(n=n)}^r{n}\n\n" for n in range(3)))

    owner = _recall(vault, LAMP)["matching_lines"]
    guest = _recall(vault, LAMP, _external())["matching_lines"]

    assert sum(len(item["text"]) for item in owner["items"]) > egress.PAGE_EXCERPT_MAX
    assert 0 < sum(len(item["text"]) for item in guest["items"]) <= egress.PAGE_EXCERPT_MAX
    assert "overflow_refs" not in guest and guest["omitted"] == 3 - len(guest["items"])


def test_what_another_block_shows_of_the_page_counts_in_the_same_excerpt(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The positions of a page filled its excerpt, and the matching lines then gave as much again."""
    view = "I prefer the signal tower lamp lit before dusk, " + "with a full can beside it and a dry cloth, " * 9
    fact = "The signal tower lamp went to the harbour office, " + "after the keeper signed for it, " * 6
    page = _excerpted(vault, monkeypatch, f"- [preference] {view}^view\n\n- [fact] {fact}^fact\n")
    compile_positions = positions.compile_block
    monkeypatch.setattr(
        positions, "compile_block",
        lambda root, caller, *, reach, **kwargs: compile_positions(root, caller, reach={*reach, page}, **kwargs),
    )

    guest = _recall(vault, LAMP, _external())

    assert len(view.strip()) < egress.PAGE_EXCERPT_MAX and len(fact.strip()) < egress.PAGE_EXCERPT_MAX
    assert _anchors(guest["positions"]["items"]) == ["view"]
    assert guest["matching_lines"]["items"] == [] and guest["matching_lines"]["omitted"] == 1


@pytest.mark.parametrize("ceiling", [0, egress.LEVEL_EXCERPT])
def test_a_policy_that_tightens_before_the_reply_leaves_takes_the_block_back(
    vault: Path, monkeypatch: pytest.MonkeyPatch, ceiling: int,
) -> None:
    """The lines were chosen for a guest who could read the page whole, and the policy changed before the reply left."""
    line = "The signal tower lamp was cleaned in round {n}, " + "and the keeper wrote the hour in the book, " * 6
    page = _page(vault, "signal-tower", body="".join(f"- [fact] {line.format(n=n)}^r{n}\n\n" for n in range(3)))
    _withhold(vault, page, ceiling=egress.LEVEL_FULL)
    _ready(vault)
    _reach(monkeypatch, page, after_compile=lambda: _withhold(vault, page, ceiling=ceiling))

    guest = _recall(vault, LAMP, _external())

    assert guest["matching_lines"] == {"state": "unavailable", "reason": "guard", "items": []}
    assert "the keeper wrote" not in json.dumps(guest["matching_lines"])


def test_a_count_does_not_tell_of_a_line_hidden_since(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`omitted` counted a line that links a page which the policy had hidden since, so it told that the line exists."""
    shelf = _page(vault, "shelf-plan", body="Shelf plan.\n")
    body = f"- [fact] The signal tower lamp went away. {'The keeper signed for it. ' * 30}See [[shelf-plan]] ^lamp\n"
    page = _excerpted(vault, monkeypatch, body)

    released = _recall(vault, LAMP, _external())["matching_lines"]
    monkeypatch.undo()
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    _reach(monkeypatch, page, after_compile=lambda: _withhold_beside(vault, shelf))
    hidden = _recall(vault, LAMP, _external())["matching_lines"]

    assert released["omitted"] == 1
    assert hidden == {"state": "unavailable", "reason": "guard", "items": []}


# --------------------------------------------------------------------------- #
# When something fails
# --------------------------------------------------------------------------- #


def _two_pages(vault: Path) -> tuple[str, str]:
    bad = _page(vault, "weir-gate", body="- [fact] The weir gate sticks at the third notch of the rack ^gate\n")
    good = _page(vault, "weir-rack", body="- [fact] The weir gate rack was filed in spring ^rack\n")
    _ready(vault)
    return bad, good


WEIR = "At which notch of the rack does the weir gate stick?"


@pytest.mark.parametrize(("error", "reason"), [
    (OSError("unreadable"), "failed"), (working_set_currency.CurrencyUnavailable("graph"), "currency"),
])
def test_a_page_that_cannot_be_read_costs_no_line_of_another(
    vault: Path, monkeypatch: pytest.MonkeyPatch, error: Exception, reason: str,
) -> None:
    """The block says that it is not the whole, and the recall keeps everything else."""
    bad, _good = _two_pages(vault)
    admit = session_units.admit

    def reading(root, caller, paths, *args, **kwargs):
        if list(paths) == [bad]:
            raise error
        return admit(root, caller, paths, *args, **kwargs)

    monkeypatch.setattr(session_units, "admit", reading)

    packet = _recall(vault, WEIR)

    assert (packet["matching_lines"]["state"], packet["matching_lines"]["reason"]) == ("partial", reason)
    assert _anchors(packet["matching_lines"]["items"]) == ["rack"]
    assert packet["turn_slice"]["items"]


def test_a_recall_out_of_time_says_that_nobody_looked(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Without its reason an agent would read the missing block as "no line matches"."""
    _two_pages(vault)
    _starve(monkeypatch, "working_set.matching_lines")

    token = request_budget.set_current(request_budget.RequestBudget(seconds=50))
    try:
        packet = _recall(vault, WEIR)
        status = recall_summary.project(packet)
    finally:
        request_budget.reset_current(token)

    assert packet["matching_lines"] == {"state": "unavailable", "reason": "budget", "items": []}
    assert packet["turn_slice"]["items"], "what the recall had found stays"
    assert "the lines that match this message" in " ".join(status["limits"])


def test_a_store_that_cannot_be_searched_leaves_the_recall(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _two_pages(vault)
    search = lexstore.LexicalStore.search_semantic_units_result

    def failing(self, *args, **kwargs):
        if kwargs.get("allowed_parent_paths") is not None and args[1:2] == (512,):
            raise sqlite3.OperationalError("malformed")
        return search(self, *args, **kwargs)

    monkeypatch.setattr(lexstore.LexicalStore, "search_semantic_units_result", failing)

    packet = _recall(vault, WEIR)

    assert packet["matching_lines"] == {"state": "unavailable", "reason": "failed", "items": []}
    assert packet["turn_slice"]["items"]


# --------------------------------------------------------------------------- #
# What the reply does with them
# --------------------------------------------------------------------------- #


def test_the_lines_outlive_the_general_lists_at_a_small_size(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The whole path to the connector. A large list of skills rides on every call, and the answer must not go for it."""
    from evermatter import server as server_module

    for n in range(40):
        folder = vault / "Knowledge Base" / "Notes" / "Skills" / f"shop-routine-{n}"
        folder.mkdir(parents=True)
        (folder / "SKILL.md").write_text(
            f"---\nname: shop-routine-{n}\ndescription: Opens cupboard {n} and lists it. {'It counts the tins. ' * 8}\n---\n\nSteps.\n",
            encoding="utf-8")
    name, turn, views, answer = SUBJECTS["bicycle"]
    _page(vault, name, body="".join(f"- [preference] {view} ^view-{n}\n" for n, view in enumerate(views.split("|")))
          + FILLER * 20 + f"- {answer} ^answer\n")
    for n in range(12):
        _page(vault, f"touring-bicycle-trip-{n}", body=f"The touring bicycle went to valley {n}. " * 8 + "\n")
    _ready(vault)
    monkeypatch.setattr(server_module, "load_dotenv", lambda *a, **k: None)
    for switch in ("EVERMATTER_DISABLE_EMBEDDINGS", "EVERMATTER_DISABLE_RELEVANCE_CHECK", "EVERMATTER_DISABLE_FILE_WATCHER"):
        monkeypatch.setenv(switch, "1")
    mcp = server_module.build_server(require_auth=False)

    sent = asyncio.run(mcp.call_tool("recall_context", {"turn": turn, "max_chars": working_set.DEFAULT_BUDGET_CHARS}, run_middleware=True)).content[0].text
    reply = json.loads(sent)

    assert len(sent) <= working_set.DEFAULT_BUDGET_CHARS
    assert "skills" in reply["omitted"], "the case holds only while the general list is cut"
    assert "double-butted" in reply["matching_lines"]["items"][0]["text"]
    assert list(reply).index("matching_lines") < list(reply).index("turn_slice")


def _lead(title: str, match: str) -> dict:
    return {"title": title, "match": match, "ref": f"evermatter://memory/{title}", "description": "A page."}


def test_the_summary_names_the_page_that_the_message_names(vault: Path) -> None:
    """Three leads by other routes stood before it, so the summary never said that the named page was found."""
    leads = [_lead("Rope walk", "carried"), _lead("Sail loft", "carried"), _lead("Tar shed", "related"), _lead("Boat yard", "named")]
    packet = {"turn_slice": {"state": "ready", "items": leads}, "abstained": False}

    recall_summary.attach(packet)

    assert "found 4 leads" in packet["user_summary"] and "Boat yard, Rope walk and Sail loft" in packet["user_summary"]
    assert [item["title"] for item in packet["turn_slice"]["items"]] == [item["title"] for item in leads]


def test_the_summary_does_not_deny_a_match_beside_a_line(vault: Path) -> None:
    """A turn that reached only a profile page has no lead, and its reply said that nothing matches beside the line."""
    line = {"ref": "evermatter://memory/tides#high", "page_ref": "evermatter://memory/tides", "title": "Tides", "text": "High at six."}
    packet = {"matching_lines": {"about": "x", "state": "ready", "items": [line, {**line, "ref": line["ref"] + "-2"}]}, "abstained": False}

    recall_summary.attach(packet)

    assert "found one lead" in packet["user_summary"] and "Tides" in packet["user_summary"]


def test_the_served_record_names_the_lines_and_keeps_no_text(vault: Path) -> None:
    """The private record says which lines reached the agent, and must never keep what they say."""
    _two_pages(vault)

    packet = _recall(vault, WEIR)
    with principal.request_scope(OWNER):
        record = served_context.read(vault, served_context_id=packet["served_context_id"])["record"]
        none = served_context.append(vault, {"abstained": False, "map": {"generation": "m", "items": []}})
        absent = served_context.read(vault, served_context_id=none)["record"]

    assert record["matching_lines"]["refs"] == [item["ref"] for item in packet["matching_lines"]["items"]]
    assert "third notch" not in json.dumps(record)
    assert absent["matching_lines"]["state"] == "absent"


def test_the_hook_renders_the_lines_after_the_positions_and_before_the_leads() -> None:
    """The hook cannot import the service: a line that it drops or cuts never reaches an agent that recalls through it."""
    line = {"ref": "evermatter://memory/log#first", "text": "The weir gate sticks", "title": "Weir log", "date": "2026-03-02"}
    packet = {
        "map": {"generation": "map", "ref": "evermatter://map", "items": [{"title": "Weir log", "ref": "evermatter://memory/log"}]},
        "positions": {"state": "ready", "about": positions.ABOUT, "overflow_refs": [], "omitted": 0,
                      "items": [{**line, "ref": "evermatter://memory/log#view", "text": "I prefer oak"}]},
        "matching_lines": {"state": "ready", "about": "Lines that match.", "items": [line],
                           "overflow_refs": ["evermatter://memory/log#long"], "omitted": 1},
    }

    lines = hook._format_map_with_slice(packet, 4000, "")[0].splitlines()

    at = lines.index("- matching lines: Lines that match.")
    assert lines[at + 1] == "- line (2026-03-02, Weir log): The weir gate sticks [evermatter://memory/log#first]"
    assert "evermatter://memory/log#long" in lines[at + 2] and "1" in lines[at + 2]
    assert lines.index(next(line for line in lines if line.startswith("- positions:"))) < at
    assert at < lines.index(next(line for line in lines if line.startswith("- map:")))
    packet.pop("matching_lines")
    assert "matching lines" not in hook._format_map_with_slice(packet, 4000, "")[0], "an older service sends no block"


def test_the_hook_says_when_the_lines_could_not_be_read() -> None:
    text = hook._format_matching_lines_block({"state": "unavailable", "reason": "budget", "items": []})

    assert "matching lines unavailable (budget)" in text and "search" in text

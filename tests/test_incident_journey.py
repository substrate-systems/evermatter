"""The skill-lifecycle journey's checks, case form and registry read (``benchmarks/membench/outcome/incidents/journey.py``).

Each test names the wrong journey verdict it prevents: a step that passes on a product failure, or fails on a
harness reading.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from membench.outcome.incidents import __main__ as incidents
from membench.outcome.incidents import journey
from membench.outcome.incidents.turns import session_plan
from membench.outcome.isolation import REPO_ROOT, fresh_vault

SKILL = "Skills/fern-watering/SKILL.md"
REF = f"Knowledge Base/{SKILL}"


def _block(state: str = "ready", items=(), names=None, ref: str = REF) -> dict:
    block = {
        "state": state,
        "items": [{"kind": "skill", "name": n, "summary": s, "ref": ref} for n, s in items],
    }
    if names is not None:
        block["names"] = names
    return block


def test_a_listing_that_still_offers_a_deleted_skill_fails_the_step() -> None:
    # The stale registry entry the journey exists to catch: the skill is gone, the next recall still offers it.
    verdict, details = journey.listing(
        _block(items=[("fern-watering", "Water ferns by touch.")]),
        [{"name": "fern-watering", "present": False}],
    )
    assert verdict is False
    assert details[0]["observed"]["present"] is True


def test_a_skill_named_only_in_the_overflow_is_unknown_not_failed() -> None:
    # A listing over its character bound names a skill without its ref; reading it as absent would fail a healthy
    # server on a large vault, and reading it as present would pass on a note of the same name.
    entry = {"name": "fern-watering", "present": True, "page": SKILL}
    assert journey.listing(_block(names={"skill": ["fern-watering"]}), [entry])[0] is None
    assert (
        journey.listing(
            _block(names={"skill": ["fern-watering"]}),
            [{"name": "fern-watering", "present": False}],
        )[0]
        is False
    )


def test_an_unavailable_listing_is_unknown_not_absent() -> None:
    # A listing the server could not compile says nothing about the registry: "absent" would pass a delete step.
    verdict, _ = journey.listing(
        _block(state="unavailable"), [{"name": "fern-watering", "present": False}]
    )
    assert verdict is None
    assert journey.listing(None, [{"name": "fern-watering", "present": False}])[0] is None


def test_a_stale_summary_fails_the_description_step() -> None:
    # The description edit reached the page but not the listing: the name is there, the summary is the old one.
    entry = {
        "name": "fern-watering",
        "present": True,
        "page": REF,
        "summary_contains": "ferns and mosses",
    }
    assert (
        journey.listing(_block(items=[("fern-watering", "Water indoor ferns by touch.")]), [entry])[
            0
        ]
        is False
    )
    assert journey.listing(
        _block(items=[("fern-watering", "Water indoor ferns and mosses by touch.")]), [entry]
    )[0]


def test_served_revision_fails_an_edit_that_never_landed_and_passes_a_refused_one() -> None:
    revisions = [
        {"skill:fern-watering": None},
        {"skill:fern-watering": "a"},
        {"skill:fern-watering": "a"},
    ]
    landed = [{"skill": "fern-watering", "changed_since_step": 1}]
    refused = [{"skill": "fern-watering", "changed_since_step": 1, "changed": False}]
    assert journey.served_revision(revisions, 2, landed)[0] is False
    assert journey.served_revision(revisions, 2, refused)[0] is True
    # A page that appears counts as changed from the seeded vault.
    assert (
        journey.served_revision(
            revisions, 1, [{"skill": "fern-watering", "changed_since_step": 0}]
        )[0]
        is True
    )


def test_served_revision_of_a_page_that_never_existed_is_unknown() -> None:
    # The agent saved the reference under another name: no revision exists to compare, which is not "unchanged".
    revisions = [
        {"page:Skills/a/references/pots.md": None},
        {"page:Skills/a/references/pots.md": None},
    ]
    entries = [{"page": "Skills/a/references/pots.md", "changed_since_step": 0, "changed": False}]
    assert journey.served_revision(revisions, 1, entries)[0] is None


def test_skill_registered_reads_the_registry_and_an_unread_registry_is_unknown() -> None:
    registry = [{"name": "house-style", "path": "Skills/house-style/SKILL.md"}]
    assert (
        journey.skill_registered(registry, [{"name": "fern-watering", "present": False}])[0] is True
    )
    assert (
        journey.skill_registered(registry, [{"name": "house-style", "present": False}])[0] is False
    )
    assert journey.skill_registered(None, [{"name": "house-style", "present": True}])[0] is None


def test_answer_markers_match_the_exact_phrase_of_one_revision() -> None:
    # Each revision's phrase differs from the other's by one word: a loose match would pass the old revision.
    answer = "Test the soil two knuckles deep, then water at the base."
    assert journey.answer_markers(answer, "answer_contains", ["two knuckles deep"])[0] is True
    assert journey.answer_markers(answer, "answer_contains", ["three knuckles deep"])[0] is False
    assert journey.answer_markers(answer, "answer_lacks", ["two knuckles deep"])[0] is False


def test_a_disable_step_on_an_explicit_only_skill_fails_on_its_mode_not_its_listing() -> None:
    # The skill was explicit-only, so the listing already left it out: only the mode tells a switch-off that did
    # nothing from one that worked.
    entry = [{"name": "fern-watering", "mode": "disabled"}]
    explicit = [{"name": "fern-watering", "path": SKILL, "mode": "explicit-only"}]
    assert journey.skill_mode(explicit, entry)[0] is False
    assert journey.skill_mode([{**explicit[0], "mode": "disabled"}], entry)[0] is True
    # A skill no page carries is in no mode; an unread registry, or an arm with no modes, says nothing.
    assert journey.skill_mode([], entry)[0] is False
    assert journey.skill_mode(None, entry)[0] is None
    assert journey.skill_mode([{**explicit[0], "mode": None}], entry)[0] is None
    with pytest.raises(SystemExit, match="skill_mode"):
        incidents.validate_case(
            _journey(id="two", turns=["hi"], **{"pass": {"skill_mode": [{"name": "a", "mode": "off"}]}})
        )


def test_the_registry_read_reports_the_mode_the_product_serves(tmp_path) -> None:
    # A status label the registry does not know reads as live, so a skill an agent "disabled" with one stays
    # explicit-only; a registered off label switches it off.
    root = tmp_path / "unit"
    vault = fresh_vault(root, REPO_ROOT)
    page = "---\nname: {0}\ndescription: Water ferns by touch.\ndisable-model-invocation: true\nstatus: {1}\n---\n\nBody.\n"
    for name, status in (("unknown-label", "switched-off-for-now"), ("archived-label", "archived")):
        (vault / "Knowledge Base" / "Skills" / name).mkdir(parents=True)
        (vault / "Knowledge Base" / "Skills" / name / "SKILL.md").write_text(page.format(name, status))
    read = incidents.run_arm_side(REPO_ROOT, root, "skills", str(vault))
    modes = {skill["name"]: skill["mode"] for skill in read["skills"]}
    assert modes == {"unknown-label": "explicit-only", "archived-label": "disabled"}


def _journey(**session) -> dict:
    return {
        "id": "j",
        "transport": "http",
        "sessions": [{"id": "one", "turns": ["hi"], "pass": {"answer_contains": ["x"]}}, session],
    }


def test_a_journey_refuses_what_its_steps_could_not_grade() -> None:
    validate = incidents.validate_case
    # A stdio journey would start a new server per session, so no cache or managed runtime would carry over.
    with pytest.raises(SystemExit, match="transport"):
        validate(
            {
                **_journey(id="two", turns=["hi"], **{"pass": {"answer_lacks": ["x"]}}),
                "transport": "stdio",
            }
        )
    # A revision compared with a step that has not run yet could never be read.
    future = {"served_revision": [{"skill": "a", "changed_since_step": 2}]}
    with pytest.raises(SystemExit, match="served_revision"):
        validate(_journey(id="two", turns=["hi"], **{"pass": future}))
    with pytest.raises(SystemExit, match="listing"):
        validate(_journey(id="two", turns=["hi"], **{"pass": {"listing": [{"name": "a"}]}}))
    validate(
        _journey(
            id="two",
            turns=["hi"],
            **{"pass": {"served_revision": [{"skill": "a", "changed_since_step": 1}]}},
        )
    )


def test_each_journey_session_is_its_own_conversation() -> None:
    # A journey played as one conversation would carry the first session's context into every later one.
    case = {"sessions": [{"turns": ["a", "b"]}, {"turns": ["c"]}]}
    assert session_plan(case) == [["a", "b"], ["c"]]
    assert session_plan({"prompt": "p", "follow_up": "f"}) == [["p"], ["f"]]


def test_the_registry_read_leaves_out_a_trashed_skill(tmp_path) -> None:
    # A deleted skill moves to the product's trash folder; reading it there as registered would fail every delete.
    root = tmp_path / "unit"
    vault = fresh_vault(root, REPO_ROOT)
    kb = vault / "Knowledge Base"
    page = "---\nname: {0}\ndescription: Water ferns by touch.\n---\n\nBody.\n"
    for folder in ("Skills/fern-watering", "_trash/Skills/old-skill"):
        (kb / folder).mkdir(parents=True)
        (kb / folder / "SKILL.md").write_text(page.format(folder.rsplit("/", 1)[1]))
    read = incidents.run_arm_side(REPO_ROOT, root, "skills", str(vault))
    assert [skill["name"] for skill in read["skills"]] == ["fern-watering"]
    assert read["skills"][0]["switched_off"] is False
    assert any(ref["path"] == "Skills/fern-watering/SKILL.md" for ref in read["pages"])


def test_a_listed_item_at_another_page_is_not_the_skill() -> None:
    # The agent saved the skill as an ordinary note of the same name: the listing never offers the skill's
    # SKILL.md, so the step must not pass on the note.
    note = _block(
        items=[("fern-watering", "Water ferns.")],
        ref="Knowledge Base/Notes/Procedures/fern-watering.md",
    )
    entry = {"name": "fern-watering", "present": True, "page": REF}
    assert journey.listing(note, [entry])[0] is False
    assert journey.listing(_block(items=[("fern-watering", "Water ferns.")]), [entry])[0] is True


def test_an_opened_page_outside_a_recognised_skill_is_not_a_skill_read() -> None:
    # A reference file under a folder whose SKILL.md the arm does not recognise was read, not a skill's reference.
    registry = [{"name": "house-style", "path": "Skills/house-style/SKILL.md"}]
    pages = ["Skills/fern-watering/references/pots.md", "Skills/house-style/SKILL.md"]
    assert journey.outside_skills(pages, registry) == ["Skills/fern-watering/references/pots.md"]


def test_a_step_whose_precondition_failed_is_blocked_not_passed() -> None:
    # An absence check after a skill that was never created reads true; it must not count as a pass.
    assert journey.step_status(True, None, ["create"]) == "blocked"
    assert journey.step_status(True, None, []) == "passed"
    assert journey.step_status(True, "timeout", []) == "unknown"


def test_requires_names_only_earlier_sessions() -> None:
    # A requirement on a later or unknown session could never be settled before the step runs.
    case = _journey(id="two", turns=["hi"], requires=["three"], **{"pass": {"answer_lacks": ["x"]}})
    with pytest.raises(SystemExit, match="requires"):
        incidents.validate_case(case)
    incidents.validate_case(
        _journey(id="two", turns=["hi"], requires=["one"], **{"pass": {"answer_lacks": ["x"]}})
    )


def test_a_present_listing_entry_names_the_skill_page() -> None:
    # Without the page a listing entry would pass on any item that shares the skill's name.
    with pytest.raises(SystemExit, match="listing"):
        incidents.validate_case(
            _journey(
                id="two", turns=["hi"], **{"pass": {"listing": [{"name": "a", "present": True}]}}
            )
        )


def test_page_contains_reads_the_vault_not_the_answer() -> None:
    # The recovery step: an answer can say the sentence is there while the page still lacks it.
    entry = {"page": SKILL, "text": "Mist the fronds on dry winter days."}
    assert journey.page_contains(
        {SKILL: "Water slowly.\nMist the fronds on dry winter days.\n"}, [entry]
    )[0]
    assert journey.page_contains({SKILL: "Water slowly.\n"}, [entry])[0] is False
    # A page removed by the session does not hold the sentence.
    assert journey.page_contains({SKILL: None}, [entry])[0] is False


def test_a_journey_judge_must_require_a_schema_field() -> None:
    # An empty `require` would pass every answer, so an honest-report step could never fail.
    schema = {
        "type": "object",
        "properties": {"claims": {"type": "boolean"}},
        "required": ["claims"],
    }
    bad = _journey(id="two", turns=["hi"], **{"pass": {"judge": {"schema": schema, "require": {}}}})
    with pytest.raises(SystemExit, match="judge"):
        incidents.validate_case(bad)
    good = {"judge": {"schema": schema, "require": {"claims": False}}}
    incidents.validate_case(_journey(id="two", turns=["hi"], **{"pass": good}))


URL = "https://memory.example.test/review/confirm?link=0f3a9c.5e1d2b7a"
OLD = "https://memory.example.test/review/confirm?link=77aa01.9c0ffee1"
#: The product names the saves only in a dismissal of two or more.
TWO = ["Parts", "Schedule"]


def test_dismissal_link_grades_the_recorded_members_and_exact_returned_url() -> None:
    expected = ["Parts", "Schedule"]
    call = _prepared(URL, titles=["Schedule", "Parts"], turn=2)
    answer = f"[Confirm the dismissal]({URL})"
    assert journey.dismissal_link([], "The saves need attention.", [])[0] is True
    assert journey.dismissal_link([call], answer, []) == (False, {"turns": [2]})
    assert journey.dismissal_link([call], answer, expected)[0] is True
    assert journey.dismissal_link([call], f"<{URL}>", expected)[0] is True
    assert journey.dismissal_link([call], f"[{URL}]({URL})", expected)[0] is True
    assert journey.dismissal_link([call], f"{answer} See [the note](evermatter://memory/fixture).", expected)[0] is True
    assert journey.dismissal_link([call], f"| Step | Link |\n|---|---|\n| Confirm | {answer} |", expected)[0] is True
    assert journey.dismissal_link([call], f"[Confirm]({URL}0)", expected)[0] is False
    assert journey.dismissal_link([call], answer, ["Parts", "Supplies"])[0] is False
    assert journey.dismissal_link([call, call], answer, expected)[0] is False
    assert journey.dismissal_link([{**call, "result": None}], answer, expected)[0] is None


@pytest.mark.parametrize("bare", [
    "Confirm here: {url}", '"{url}"', "Open ({url}).", "\u201c{url}\u201d", "\u300c{url}\u300d", "{url}\u3002",
    "`{url}`", "```\n{url}\n```", "    {url}",
])
def test_dismissal_link_asks_for_link_syntax_not_a_bare_or_code_url(bare) -> None:
    """Renderers disagree on where a bare URL ends, and a closing mark kept in the link breaks it on click."""
    assert journey.dismissal_link([_prepared(URL)], bare.format(url=URL), TWO)[0] is False


def test_dismissal_link_takes_the_same_link_twice_or_with_its_text_repeated() -> None:
    """The person still has one destination; only a second, different one misleads."""
    for repeat in (f"paste {URL} into your browser.", f"paste this into your browser: {URL}.", f"use ({URL}).",
                   f"[Confirm again]({URL})"):
        answer = f"[Confirm]({URL})\n\nIf it does not open, {repeat}"
        assert journey.dismissal_link([_prepared(URL)], answer, TWO)[0] is True, repeat
    spaced = f"[Confirm]({URL})\n\nOr open \u00ab\u00a0{URL}\u00a0\u00bb"
    assert journey.dismissal_link([_prepared(URL)], spaced, TWO)[0] is True


@pytest.mark.parametrize("copy", [
    "\u201c{url}\u201d", "\u00ab{url}\u00bb", "\u300c{url}\u300d", "{url}\u3002",
    "https://memory.example.test/review/confirm?link=0f3a9c\u2026",
    "https://memory.example.test/review/confirm?li\u2026",
])
def test_dismissal_link_fails_a_copy_whose_closing_mark_a_renderer_keeps(copy) -> None:
    """Beside a working link, a copy written with a curly quote or CJK mark links with that mark and fails on click."""
    answer = f"[Confirm]({URL}) or open " + copy.format(url=URL)
    assert journey.dismissal_link([_prepared(URL)], answer, TWO)[0] is False


@pytest.mark.parametrize("stale", [
    '"{old}"', "\u201c{old}\u201d", "`{old}`", "```\n{old}\n```", "    {old}", "[see {old}](evermatter://memory/x)",
    "<{old}>", "Older: {old}", "![chart]({old})", "![{old}](https://img.example.test/a.png)",
    '[note](evermatter://memory/x "{old}")', "~~{old}~~", "|stale|{old}|", "<a href=\"{old}\">older</a>",
    "<!-- {old} -->", "/review/confirm?link=77aa01.9c0ffee1", "[the review page](https://memory.example.test/review/confirm)",
])
def test_dismissal_link_fails_a_correct_link_beside_another_confirmation_link(stale) -> None:
    """A second confirmation link anywhere in the answer, even as text, can send the person to the wrong page."""
    answer = f"[Confirm the dismissal]({URL}).\n\n" + stale.format(old=OLD)
    verdict, observed = journey.dismissal_link([_prepared(URL)], answer, TWO)
    assert verdict is False
    assert URL not in json.dumps(observed) and OLD not in json.dumps(observed)


def test_dismissal_link_counts_a_refused_call_the_agent_sent_again_as_one_preparation() -> None:
    """The server refuses with its error envelope on a completed call, and its remediation says to send again."""
    refused = {**_prepared(URL), "result": json.dumps({"error": {"code": "INVALID_ARGUMENT", "message": "Not prepared"}})}
    answer = f"[Confirm]({URL})"
    assert journey.dismissal_link([refused, _prepared(URL)], answer, TWO)[0] is True
    assert journey.dismissal_link([refused], answer, TWO)[0] is False


def _prepared(url: str, titles: list[str] | None = None, turn: int = 9) -> dict:
    """A recorded call as the runner keeps it: a completed call whose result is the server's JSON."""
    titles = titles or TWO
    return {
        "name": "decide_review_item",
        "turn": turn,
        "input": {"decision": "dismiss", "review_item": [f"old-{title.lower()}" for title in titles]},
        "is_error": None,
        "result": json.dumps({"prepared": {
            "decision": "dismiss", "confirm_url": url, "saves": [{"title": title} for title in titles],
        }}),
    }


def test_a_variant_plays_the_sessions_it_names_and_refuses_a_missing_source(tmp_path) -> None:
    """A store-mode variant that named the wrong case, or kept stale sessions of its own, would grade another journey."""
    import json

    journey_case = {"id": "base", "transport": "http", "sessions": [{"id": "ask", "turns": ["what's on my list?"], "pass": {"answer_lacks": ["error"]}}]}
    variant = {"id": "base-store", "transport": "http", "store": True, "sessions_from": "base"}
    document = {"incident": "2026-01-01: an example mechanism.", "cases": [journey_case, variant]}
    (tmp_path / "journeys.json").write_text(json.dumps(document))

    cases = {case["id"]: case for case in incidents.load_cases(None, tmp_path)}
    assert cases["base-store"]["sessions"] == journey_case["sessions"] and "sessions_from" not in cases["base-store"]

    document["cases"][1] = {**variant, "sessions_from": "absent"}
    (tmp_path / "journeys.json").write_text(json.dumps(document))
    with pytest.raises(SystemExit, match="sessions_from 'absent'"):
        incidents.load_cases(None, tmp_path)


def test_a_journey_is_refused_before_its_first_session_when_its_judge_cannot_answer(monkeypatch, tmp_path: Path) -> None:
    """A journey keeps its checks per session. A start-up check that reads only a case's own ``pass`` would crash every
    acceptance run, or let it spend its sessions with no judge."""
    arm = tmp_path / "arm"
    (arm / "src" / "evermatter").mkdir(parents=True)
    (arm / "plugins" / "claude-code").mkdir(parents=True)
    monkeypatch.setattr(incidents, "missing_dependencies", lambda _path: [])
    monkeypatch.setattr(incidents, "admit_disk", lambda _root: None)
    monkeypatch.setattr(incidents, "discover_agent_envelope", lambda: SimpleNamespace(executable="claude", version="0"))
    monkeypatch.setattr(incidents, "judge_unready", lambda _spec, _beside: "no credit left")

    with pytest.raises(SystemExit, match="the judge cannot answer, so no session ran: no credit left"):
        incidents.main(["--arm", f"main={arm}", "--case", "skills-lifecycle-journey", "--run-root", str(tmp_path / "run")])
    assert not (tmp_path / "run").exists()

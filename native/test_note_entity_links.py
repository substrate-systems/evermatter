"""The engine relates notes to Entity pages, and keeps the links in a context, as Python does.

Three proofs. The engine and `relation_endpoints` answer the same questions about each registered relation and type. The
engine plans the calls below as Python does, or gives each back by its name, in the way of `test_note_plans.py`. The
service then stores and answers the cases of `write_conformance/cases_entity_links.py` as Python does, in every table.

Run it as `test_note_plans.py`, with the engine that ``EVERMATTER_READ_ENGINE_BINARY`` names for the service.
"""

from __future__ import annotations

import json
import os
import subprocess
import unicodedata
from pathlib import Path
from typing import Any

import pytest
import test_note_plans as plans
from test_note_plans import (
    ADD,
    CREATE,
    EDIT,
    FOG,
    TIDE,
    UNIT,
    Step,
    add,
    binary,
    change,
    claimed,
    corrected,
    note,
    page,
    shown,
)
from write_conformance import cli, served
from write_conformance.cases import BY_ID
from write_conformance.cases_entity_links import CASES as OURS
from write_conformance.cases_entity_links import COOPERATIVE, VENUE

from evermatter import (
    entity_types,
    relation_endpoints,
    relation_registry,
    save_state_entities,
    save_state_notes,
)
from evermatter.vocabulary import instances

__all__ = ["binary"]  # a fixture of that module

pytestmark = pytest.mark.timeout(1500)
DRIVER = "note::entity::tests::answer_the_questions"
ROSTER = "Lighthouse keeper roster"
HALL, ANNEX = "Quarry bell hall", "Quarry bell annex"
#: The cases of a tool share a vault, so each has a person of its own.
KEEPER, RINGER, SAILOR, STRANGER, PORTER, DIVER = (
    "Wren Tarrow", "Osk Fennimore", "Ina Quillfeather", "Bram Oakshott", "Tess Larkmoor", "Hob Winterbourne")
ACCENTED = "Café dock notes"
#: Types that a vault adds: one below a shipped type, one of its own, and one below that. No chain can be longer.
_VENUE = VENUE["entity_types"]["venue"]
OWN = {**VENUE, "entity_types": {
    "venue": _VENUE,
    "mooring": {**{name: value for name, value in _VENUE.items() if name != "parent"}, "label": "Mooring", "folder": "Moorings",
                "aliases": ["tie-up place"]},
    "annex": {**_VENUE, "parent": "mooring", "label": "Annex", "folder": "Annexes", "aliases": ["side hall"]},
}}


def entity(kind: str, name: str, **more: Any) -> Step:
    return "manage_memory", {"operation": "connections.create_entity", "arguments": {
        "entity_type": kind, "name": name, "summary": "An invented name of the harbor.", **more}}, None


def related(page: str, text: str, *links: tuple[str, str], back: str | None = None, **more: Any) -> Step:
    links = [{"relation": relation, "page": target} for relation, target in links]
    return ADD, {"note": page, "category": "finding", "text": text, "links": links, **more}, back


def own_types() -> Step:
    return "manage_memory", {"operation": "schema.save_entity_types", "arguments": {
        "proposal": OWN, "why": "Three invented kinds of place."}}, None


#: What the engine makes of each call, by the tool: an equal plan, or the reason that it gives.
CALLS: dict[str, dict[str, list[Step]]] = {
    ADD: {
        "any_type": [
            note("Bell pier", "Seen from the pier."), entity("person", KEEPER), own_types(),
            entity("event venue", HALL), entity("annex", ANNEX),
            related("Bell pier", "The boats pass", ("about_entity", COOPERATIVE)),
            related("Bell pier", "The keeper waves", ("about_entity", KEEPER)),
            related("Bell pier", "The hall echoes", ("about_entity", HALL)),
            related("Bell pier", "The annex is dark", ("about_entity", ANNEX)),
            related("Bell pier", "The keeper sold it", ("supports", COOPERATIVE), ("about_entity", KEEPER), kind="hypothesis"),
            related("Bell pier", "The hall was sold", ("refines", TIDE), ("about_entity", HALL), ("about_entity", ANNEX)),
            add("Bell pier", "The bell is old"),
        ],
        "either_end": [
            note("Ring pier", "Seen from the pier."), entity("person", RINGER),
            related("Ring pier", "Two bells, not one", ("contradicts", RINGER)),
            related(RINGER, "One bell, not two", ("contradicts", "Ring pier"), back="page_unported"),
            related("Ring pier", "Both of them count", ("duplicates", RINGER)),
            add("Ring pier", "The count goes on"),
        ],
        # The relation stays on the page, and Python tells of it again with each later save.
        "misfits": [
            *(step for number, (relation, target) in enumerate((
                ("works_at", COOPERATIVE), ("kin_of", SAILOR), ("compatible_with", COOPERATIVE), ("about_entity", TIDE),
            )) for step in (
                *([entity("person", SAILOR)] if number == 0 else []),
                note(f"Pier {number}", "Seen from the pier."),
                related(f"Pier {number}", "It joins nothing", (relation, target), back="args_unported"),
                add(f"Pier {number}", "Said again", "args_unported"),
            )),
            note("Fifth pier", "Seen from the pier."),
            related("Fifth pier", "One fits", ("about_entity", SAILOR), ("member_of", COOPERATIVE), back="args_unported"),
        ],
        # Python writes no name that it does not know (`entity.rs` tests those).
        "named_otherwise": [
            note("Hazy pier", "Seen from the pier."), entity("person", STRANGER),
            change(STRANGER, "set_fields", "page_unported", fields={"entity_type": "Individuals"}),
            related("Hazy pier", "By another name", ("about_entity", STRANGER)),
        ],
        "given_back": [
            note("Lone pier", "Seen from the pier."),
            related("Lone pier", "Nobody there", ("about_entity", "No such keeper"), back="name_unresolved"),
            related("Lone pier", "A collection", ("supports", "Harbor deliveries"), back="name_unresolved"),
            entity("person", PORTER), related(PORTER, "A trait", ("supports", TIDE), kind="hypothesis", back="page_unported"),
            related("Lone pier", "A unit", ("supports", shown(4, "unit_ref")), back="name_unresolved"),
        ],
        "contexts": [
            note("Gauge pier", "Seen from the pier."), note(ACCENTED, "Seen from the dock."), entity("person", DIVER),
            add("Gauge pier", "First", context=f"at [[{TIDE}]]"),
            add("Gauge pier", "Second", context=f"  between [[{FOG.lower()}]] and [[{TIDE}]] "),
            add("Gauge pier", "Third", context=f"see [[{FOG}#Observations|the (long) watch]], twice"),
            add("Gauge pier", "Fourth", context=f"with [[ {COOPERATIVE} | the boats ]]", tags=["harbor"], anchor="fourth"),
            related("Gauge pier", "Fifth", ("about_entity", DIVER), context=f"by [[{DIVER}]] and [[{ROSTER}|its rota]]"),
            add("Gauge pier", "Sixth", context=f"near [[{ACCENTED}]]"),
            add("Gauge pier", "Seventh", context=f"near [[{unicodedata.normalize('NFD', ACCENTED)}]]"),
            add("Gauge pier", "Eighth", context="in `[[No link at all]]`"),
            add("Gauge pier", "Ninth", context="on [[Gauge pier]]"),
            add("Gauge pier", "Tenth", kind="decision", category="requirement", context=f"for [[{TIDE}#^one|the tide]]"),
        ],
        "lost_contexts": [
            note("Fog pier", "Seen from the pier."),
            add("Fog pier", "First", "name_unresolved", context="at [[No such gauge house]]"),
            add("Fog pier", "Second", "name_unresolved", context=f"at [[{TIDE}]] or [[No such gauge house|the house]]"),
            add("Fog pier", "Third", "name_unresolved", context="at [[ ]]"),
            add("Fog pier", "Fourth", "page_unported", context=f"at\n[[{TIDE}]]"),
            add("Fog pier", "Fifth", "args_unported", context="  "),
            add("Fog pier", "Sixth", context=f"at [[{TIDE}"),
        ],
    },
    EDIT: {
        "replaced": [
            note("Crane pier", "Seen from the pier.", UNIT + " ^one"), entity("person", KEEPER),
            claimed("Crane pier", "one", "The keeper rings it", links=[{"relation": "about_entity", "page": KEEPER}],
                    context=f"at [[{TIDE}|high tide]]", unlinked_reason=None),
            related("Crane pier", "The keeper hears it", ("about_entity", KEEPER), anchor="rung", context=f"at [[{TIDE}]]"),
            corrected("Crane pier", shown(3, "unit_ref"), "The keeper rang it"),
            corrected("Crane pier", shown(3, "unit_ref"), "Nobody rang it", context=f"at [[{FOG}]]"),
            change("Crane pier", "set_tags", tags=["quay"]),
            change("Crane pier", "replace_text", old_text="Seen", new_text=f"[[{KEEPER}]] has seen it"),
        ],
        "misfit": [
            note("Quiet pier", "Seen from the pier.", UNIT + " ^one"),
            claimed("Quiet pier", "one", "It works there", "args_unported",
                    links=[{"relation": "works_at", "page": COOPERATIVE}], unlinked_reason=None),
            change("Quiet pier", "set_tags", "args_unported", tags=["quay"]),
        ],
        "given_back": [
            note("Shut pier", "Seen from the pier.", UNIT + " ^one"), entity("person", PORTER),
            change(PORTER, "set_tags", "page_unported", tags=["quay"]),
            claimed("Shut pier", "one", "It rings there", "name_unresolved", context="at [[No such gauge house]]"),
        ],
    },
    CREATE: {
        "linked": [
            entity("person", KEEPER),
            page("Keeper's pier", f"[[{KEEPER}]] and [[{COOPERATIVE}|the boats]] share it.", why=None),
            page("Second pier", f"Beside [[{TIDE}]].", units=UNIT + f" (at [[{TIDE}]])\n- [finding] Two (by [[{KEEPER}|them]] at dusk)"),
            page("Third pier", units=UNIT + " (at [[No such gauge house]])"),
            page("Fourth pier", f"Body.\n\n## Relations\n- about_entity [[{KEEPER}]]", back="page_unported"),
        ],
    },
}
STEPS = {tool: {case: {at: back for at, (used, _, back) in enumerate(steps) if used == tool} for case, steps in calls.items()}
         for tool, calls in CALLS.items()}


@pytest.mark.parametrize("tool", CALLS)
@pytest.mark.parametrize("layout", plans.LAYOUTS)
def test_the_calls_are_planned_as_python_plans_them_or_given_back(
    binary: str, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch, layout: str, tool: str,
) -> None:
    """Catches a wrong byte or row of a save that relates to an Entity, one that Python would warn of, and a call that
    comes back under another name. One test for all of a tool's calls, since one recording serves them."""
    monkeypatch.setattr(plans, "CALLS", CALLS)
    monkeypatch.setattr(plans, "STEPS", STEPS)
    made = plans.recorded(binary, tmp_path_factory, layout, tool)

    def captures(_layout: str, _tool: str) -> dict[tuple[str, int], dict[str, Any]]:
        return made

    plans.test_every_call_of_the_cases_is_compared(captures, layout, tool)
    faults = []
    for (case, step), call in made.items():
        proofs = [plans.test_a_call_is_planned_as_python_plans_it_or_given_back]
        if STEPS[tool][case][step] is None:
            assert "plan" in call, f"Python itself saves nothing in {case} {step}: {call['error']} {call['reply']}"
            proofs.append(plans.test_the_stored_result_is_pythons_apart_from_its_advice)
        for proof in proofs:
            try:
                proof(captures, layout, tool, case, step)
            except (AssertionError, KeyError) as fault:
                faults.append(f"{case} {step} {call['args']}: {fault!r}")
                break
    assert not faults, "\n\n".join(faults)
    assert any("plan" in call["made"] for call in made.values())


@pytest.mark.parametrize("layout", plans.LAYOUTS)
@pytest.mark.parametrize(("command", "python_keeps"), [
    # The engine writes no remark on the page of an Entity: ``page_unported``.
    (ADD, {f"Python: add_observation {reason}" for reason in ("args_unported", "name_unresolved", "not_owner", "page_unported")}),
    (EDIT, {"Python: edit_note args_unported"}),
    (CREATE, set()),
])
@pytest.mark.skipif(served.BINARY not in os.environ, reason=f"{served.BINARY} names no engine")
def test_the_service_stores_and_answers_the_cases_as_python_does(
    layout: str, command: str, python_keeps: set[str], tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    """Catches a wrong count, backlink, review row or answer, which no plan shows."""
    assert all(BY_ID[case.id] is case for case in OURS)
    asked = [part for case in OURS if case.command == command for part in ("--case", case.id)]
    cli.main(["--candidate", "served", *asked, "--layout", layout, "--out", str(tmp_path)])
    board = json.loads((tmp_path / "conformance.json").read_text(encoding="utf-8"))
    assert (board["different"], board["broken"]) == (0, []), "\n".join(capsys.readouterr())
    made = board["layouts"][layout]["commits"]
    assert made.pop("core") > 0
    assert set(made) == python_keeps


def _own(vault: Path) -> None:
    path = instances.select(vault, entity_types.SPEC).overlay(vault)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(OWN), encoding="utf-8")


@pytest.mark.parametrize("has_own", [False, True])
def test_each_relation_takes_the_entities_that_python_lets_it_take(
    binary: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, has_own: bool,
) -> None:
    """Catches a type that the engine takes for a wider or a narrower one, a spelling that only one side knows, and an
    answer that Python leaves open and the engine gives. Every relation is asked of every two pages."""
    if has_own:
        _own(tmp_path)
    types = entity_types.load_entity_types(tmp_path)
    assert ("venue" in types.by_id) is has_own
    relations = relation_registry.load_registry(tmp_path)
    stated = save_state_entities.stated(tmp_path, relations)
    assert stated is not None
    declared = {key: (relation["endpoints"], relation["symmetric"])
                for key, relation in save_state_notes._relations(relations).items() if relation["endpoints"]}
    assert declared.keys() == stated["relations"].keys()
    spellings = {text for definition in types.by_id.values() for name in (definition.id, definition.folder, *definition.aliases)
                 for text in (name, name.upper(), f" {name} ", name.replace("-", " "))}
    sides = [("compiled", None), ("raw", None), ("collection", None), ("entity", None), ("entity", "barnacle lore"),
             ("entity", ""), *(("entity", definition.id) for definition in types.by_id.values())]
    asked = [(key, one, two) for key in declared for one in sides for two in sides]
    asked += [("about_entity", ("compiled", None), ("entity", text)) for text in sorted(spellings)]
    asked += [("works_at", ("entity", text), ("entity", "organization")) for text in sorted(spellings)]

    def answer(key: str, one: tuple[str, str | None], two: tuple[str, str | None]) -> str:
        kinds = [relation_endpoints.page_kind(*side, types) for side in (one, two)]
        ends = relations.endpoints_of(key)

        def judged(subject: Any, target: Any) -> list[bool | None]:
            return [relation_endpoints.fits(ends.subject, subject, types), relation_endpoints.fits(ends.object, target, types)]

        found = [judged(*kinds), *([judged(*reversed(kinds))] if declared[key][1] else [])]
        return "misfit" if all(False in each for each in found) else "open" if not any(all(each) for each in found) else "fits"

    questions = tmp_path / "questions.json"
    questions.write_text(json.dumps({"ends": stated, "relations": declared, "questions": asked}), encoding="utf-8")
    subprocess.run([binary, "--exact", DRIVER, "--ignored"], check=True,  # noqa: S603
                   env={**os.environ, "EVERMATTER_ENTITY_ENDS": str(questions)})
    ours = json.loads(questions.with_name("questions.json.answers").read_text(encoding="utf-8"))
    theirs = [answer(*question) for question in asked]
    assert set(theirs) == {"fits", "open", "misfit"}
    # A page that names no known type may still fit a relation that takes each Entity. The engine leaves that to Python.
    wrong = [(question, python, engine) for question, python, engine in zip(asked, theirs, ours, strict=True)
             if python != engine and not (python == "fits" and engine == "open"
                                          and any(relation_endpoints.page_kind(*side, types).entity_type is None and side[0] == "entity"
                                                  for side in question[1:]))]
    assert not wrong


def test_the_state_says_which_page_adds_types(tmp_path: Path) -> None:
    """Catches a state that the engine takes for current after another process gave the vault other types."""
    relations = relation_registry.load_registry(tmp_path)
    page, without = save_state_entities.stated(tmp_path, relations)["overlay"]
    _own(tmp_path)
    assert ((tmp_path / page).read_text(encoding="utf-8"), without) == (json.dumps(OWN), None)
    assert save_state_entities.stated(tmp_path, relations)["overlay"][1] is not None

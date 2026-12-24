"""The engine saves and restores the registries of the semantic language as Python does, and answers a proposal alike.

Seven registries live in one overlay, each in its own section. The frame of these tests, and how to run them, is that of
``test_schema_saves.py``.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import pytest
from read_door_service import Service
from test_read_engine import built_engine  # noqa: F401
from test_save_route import _made as _by_writer
from test_save_route import service  # noqa: F401
from test_schema_saves import (  # noqa: F401
    COMMAND,
    TRAPS,
    _frame,
    _made,
    _proposed,
    _upsert,
    binary,
    coordinator_url,
    inputs,
    needs_engine,
    owner,
    vault_root,
)
from write_conformance import cli, drawn
from write_conformance.cases import OPEN
from write_conformance.score import OPENING

from evermatter import save_state_schema
from evermatter import semantic_language_registry as language
from evermatter.vocabulary import registry, registry_specs

pytestmark = pytest.mark.timeout(1500)

CATEGORIES, KINDS = "categories", "kinds"
VERDICTS, BELIEFS, MODALITIES, MODES, DIMENSIONS = "verdicts", "belief-levels", "modalities", "inference-modes", "dimensions"
#: The registries that hold entries with labels alone.
LABELLED = (VERDICTS, BELIEFS, MODALITIES, MODES, DIMENSIONS)
EACH = (CATEGORIES, KINDS, *LABELLED)

#: The saves of each case that Python makes, by the command and the engine's name for the reason.
KEPT: dict[str, dict[str, int]] = {
    # The line of the keeper is of a category whose words the vault made, and Python alone writes such a one.
    "words": {"add_observation page_unported": 1},
    "labels": {"add_observation registry_skew": 1, "create_note registry_skew": 1},  # so are these of a new verdict and level
    "labels_taken_back": {},
    "headings": {"schema_memory args_unported": 3},  # each gives a kind more headings, which the owner reviews
    "words_by_hand": {},
    "many_words": {"schema_memory args_unported": 1},  # the oldest version is gone
    "words_refused": {"schema_memory args_unported": 13, "schema_memory page_unported": 1},
    "words_governed": {"schema_memory governance": 1},
}


@needs_engine
@pytest.mark.parametrize("layout", ["root", "nested"])
@pytest.mark.parametrize("cases", [
    ("words",), ("labels", "labels_taken_back"), ("headings", "words_by_hand"), ("many_words",), ("words_refused", "words_governed"),
], ids="+".join)
def test_a_save_of_the_engine_stores_and_answers_what_python_does(
    cases: tuple[str, ...], layout: str, tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    named = [part for case in cases for part in ("--case", f"{COMMAND}/{case}")]
    code = cli.main(["--candidate", "served", *named, "--layout", layout, "--out", str(tmp_path)])
    assert code == 0, "\n".join(capsys.readouterr())
    board = json.loads((tmp_path / "conformance.json").read_text(encoding="utf-8"))
    assert (board["different"], board["broken"]) == (0, [])
    made = board["layouts"][layout]["commits"]
    by_core = made.pop("core", 0)
    kept: dict[str, int] = {}
    for case in cases:
        for reason, count in KEPT[case].items():
            kept[f"Python: {reason}"] = kept.get(f"Python: {reason}", 0) + count
    assert made == kept
    assert by_core > 0


@needs_engine
def test_the_engine_makes_the_drawn_saves(tmp_path: Path) -> None:
    """Fourteen cases, which meet each registry. Only a new kind is Python's, since its owner reviews what it takes over. The
    drawer finds the notes of a store by the folder above theirs, which only the nested layout has."""
    layout = "nested"
    built = tmp_path / "built"
    cli._child(["--work", str(built), "--build", OPEN, "--layout", layout], tmp_path / "build.log", "0")  # noqa: SLF001
    vault, state = built / "vault", built / "state"
    draw = drawn._Draw(cli._copy_store(vault, state), 7)  # noqa: SLF001
    drawn_steps = [draw.semantic_language_saved(number) for number in range(1000, 1014)]
    asked = [steps[-1]["arguments"]["arguments"] for steps in drawn_steps]
    assert {each["subject"] for each in asked} == set(EACH)
    new_kinds = sum(each["subject"] == KINDS for each in asked)
    file = tmp_path / "cases.jsonl"
    file.write_text("".join(json.dumps({"id": f"manage_memory/{at}", "steps": steps}) + "\n" for at, steps in enumerate(drawn_steps)),
                    encoding="utf-8")

    run = cli.run_copy(["--saves", str(file)], vault, state, tmp_path, check=True, layout=layout, candidate=cli.SERVED)

    saves = [step for step in run.steps if step.at != OPENING and step.tool == "manage_memory"]
    assert not run.broken and len(saves) == len(asked), run.broken
    assert [(step.at, step.diffs) for step in run.steps if step.diffs] == []
    by_python = [step.python_made for step in saves if step.python_made is not None]
    assert len(by_python) == new_kinds and len(by_python) * 5 <= len(saves), by_python


def test_fifty_drawn_saves_differ_and_follow_from_the_seed(tmp_path: Path) -> None:
    built = tmp_path / "built"
    cli._child(["--work", str(built), "--build", OPEN, "--layout", "nested"], tmp_path / "build.log", "0")  # noqa: SLF001
    store = cli._copy_store(built / "vault", built / "state")  # noqa: SLF001

    def cases(seed: int) -> list[str]:
        draw = drawn._Draw(store, seed)  # noqa: SLF001
        return [json.dumps(draw.semantic_language_saved(number)) for number in range(50)]

    assert len(set(cases(7))) == 50
    assert cases(7) == cases(7) != cases(8)


def test_a_service_goes_on_from_a_save_of_the_engine(service: Service) -> None:  # noqa: F811
    """Catches a capture or a search that does not know the word that was saved a moment ago, and an engine that saves under
    rules of access that came after its plan."""
    def called(tool: str, **arguments: Any) -> dict[str, Any]:
        reply = service.mcp(tool, arguments, service.owner)
        assert "error" not in reply, (reply, service.tail())
        return reply

    def inspected() -> dict[str, Any]:
        return called("inspect_memory", operation="schema.inspect", arguments={"subject": CATEGORIES})

    def saved(key: str) -> dict[str, int]:
        """Who made the save of this key."""
        before = _by_writer(service, COMMAND)
        called("manage_memory", operation="schema.save", arguments={
            "subject": CATEGORIES, "expected_hash": inspected()["content_hash"], "why": "An invented word.",
            "proposal": _own(key, aliases=[f"{key} two"])})
        assert key in {row["key"] for row in inspected()["entries"]}
        return dict(_by_writer(service, COMMAND) - before)

    kept: list[str] = []

    def by_core() -> bool:
        kept.append(f"buoy_{'abcdefghijklmnopqrstuvwxyz'[len(kept)]}")
        return saved(kept[-1]) == {"core": 1} or bool(time.sleep(2))

    service.until(by_core, 120)
    called("create_note", title="Green buoy watch", type="insight", unlinked_reason="An invented page stands alone.",
           content=f"A green buoy.\n\n## Observations\n- [{kept[-1]} two] The green buoy rang\n")
    found = called("search_memory", query="green buoy", filters={"unit.category": {"$eq": kept[-1]}}, options={"result_level": "unit"})
    found = found["result"]
    assert [hit["category"] for hit in found["hits"]] == [kept[-1]], found

    (service.root / "fault").write_text("policy")
    assert saved("late_word") == {"conflict": 1}
    assert saved("later_word") == {"governance": 1}


#: An overlay that a person wrote: comments, line ends of another system, the sections in another order, spellings that are
#: not normalized, and no end of the last line.
WRITTEN = """# Our own words.
kinds:
  splice_note: # of the rigger
    description: >-
      What a rigger
      wrote of a splice.
    heading_aliases: [Splice notes, "Rope Joint"]
    aliases: [Splicing, 'long splice']
    labels: {fi: Pujos, EN: Splice note, pt-BR: Costura}
    traits: [standing]
    scope: {page_types: [insight], projects: [quay-ropes, " pier-tools "]}
  old_bend: {description: An old bend., status: deprecated, replaced_by: splice_note}
  spare_bend: {description: A spare bend., status: deprecated}
  claim: {labels: {fi: Väite}}
verdicts:
  confirmed: {labels: {fi: Vahvistettu, en: Held}}
  half_true: {description: "It held in part. ", labels: {en: Half true}}
  adrift: {description: Nobody looked., status: deprecated}
dimensions:
  rigging:
    display: [lead_with_current]
    members: {keys: [occurred_at], kinds: [splice_note, claim], families: [support]}
    description: What holds the mast.
belief_levels: {}
categories:
  rope_wear:
    aliases: [Wear and Tear, chafe, "Chafe"]
    description: "1_000"
    teach: 'where a rope is worn '
    scope: {projects: [quay-ropes]}
  tide_mark: {description: A mark., traits: [standing, question], skill: "", teach: null, status: active}
  old_mark: {description: An old mark., status: deprecated, replaced_by: decision}
  goal: {traits: [standing]}
  decision: {traits: [position]}
schema_version: 1""".replace("skill: \"\", ", "").replace("\n", "\r\n")
CHAINED = """schema_version: 1
categories:
  knot: {description: A knot.}
  hitch: {description: A hitch., status: deprecated, replaced_by: knot}
kinds:
  bend_log: {description: A log., traits: [standing, question], scope: {projects: [quay, pier]}}
"""
#: Overlays in which Python finds a fault, and those that the engine does not read.
_KNOT = "description: A knot."
FAULTS = (
    "- knots\n", "categories: {}\n", "schema_version: 1.0\n", "schema_version: true\n", "schema_version: 2\n",
    "schema_version: 1\nropes: {}\n", "schema_version: 1\ncategories:\n", "schema_version: 1\nkinds: []\n",
    "schema_version: 1\nverdicts:\n", "schema_version: 1\nschema_version: 1\n",
    *(f"schema_version: 1\ncategories:\n  {row}\n" for row in (
        "knot:", "knot: {}", "knot: A knot", "knot: {description: ' '}", "knot: {description: 5}", "5: {description: Five.}",
        f"Knot: {{{_KNOT}}}", f"_knot: {{{_KNOT}}}", f"on: {{{_KNOT}}}", f"knot: {{{_KNOT}, colour: red}}",
        f"knot: {{{_KNOT}, labels: {{en: Knot}}}}", f"knot: {{{_KNOT}, aliases: [facts]}}", f"facts: {{{_KNOT}}}",
        f"knot: {{{_KNOT}, aliases: [knot]}}", f"knot: {{{_KNOT}, aliases: ['1st']}}", f"knot: {{{_KNOT}, aliases: [5]}}",
        f"knot: {{{_KNOT}, status: resting}}", f"knot: {{{_KNOT}, status: null}}", f"knot: {{{_KNOT}, replaced_by: fact}}",
        f"knot: {{{_KNOT}, status: deprecated, replaced_by: bend}}", f"knot: {{{_KNOT}, status: deprecated, replaced_by: knot}}",
        f"knot: {{{_KNOT}, status: deprecated, replaced_by: ' '}}", f"knot: {{{_KNOT}, aliases: bend}}", f"knot: {{{_KNOT}, traits: [bold]}}",
        f"knot: {{{_KNOT}, scope: [quay]}}", f"knot: {{{_KNOT}, scope: {{places: [quay]}}}}", f"knot: {{{_KNOT}, scope: null}}",
        f"knot: {{{_KNOT}, scope: {{projects: [5]}}}}", f"knot: {{{_KNOT}, teach: {'a' * 161}}}",
        f"knot: {{{_KNOT}, teach: \"a\\nb\"}}", f"knot: {{{_KNOT}, teach: ''}}", f"knot: {{{_KNOT}, skill: {'a' * 65}}}",
        "fact: {}", "fact: {description: A fact.}", "fact: {traits: [bold]}", "fact: {traits: [standing], teach: a}",
        f"knot: &knot {{{_KNOT}}}", f"knot: {{{_KNOT}, {_KNOT}}}")),
    *(f"schema_version: 1\nkinds:\n  {row}\n" for row in (
        "knot: {}", f"knot: {{{_KNOT}, teach: a}}", f"claims: {{{_KNOT}}}", f"knot: {{{_KNOT}, aliases: [claims]}}",
        f"knot: {{{_KNOT}, heading_aliases: [Proof]}}", f"knot: {{{_KNOT}, aliases: [bend], heading_aliases: [bend], traits: [dated_default]}}",
        f"knot: {{{_KNOT}, labels: {{en: Claim}}}}", f"knot: {{{_KNOT}, labels: {{english: Knot}}}}", f"knot: {{{_KNOT}, labels: {{en: ''}}}}",
        f"knot: {{{_KNOT}, labels: {{en: Knot!}}}}", f"knot: {{{_KNOT}, labels: {{en: '12'}}}}", f"knot: {{{_KNOT}, labels: [Knot]}}",
        f"knot: {{{_KNOT}, labels: {{en: Knot, EN: Bend}}}}", f"knot: {{{_KNOT}, labels: {{en: 5}}}}", f"knot: {{{_KNOT}, labels: {{no: Knute}}}}",
        "claim: {}", "claim: {description: A claim.}", "claim: {labels: {fi: Belief}}", "claim: {labels: {fi: Proofs}}",
        f"knot: {{{_KNOT}, status: deprecated, replaced_by: claim}}")),
    *(f"schema_version: 1\nverdicts:\n  {row}\n" for row in (
        "sound:", "sound: {}", "Sound: {description: S.}", "sound: {description: S., aliases: [well]}",
        "sound: {description: S., members: {kinds: [claim]}}", "sound: {description: S., labels: {en: Confirmed}}",
        "sound: {description: S., labels: {en: refuted}}", "sound: {description: S., status: resting}", "confirmed: {status: deprecated}",
        "confirmed: {description: Held., labels: {fi: Totta}}", "confirmed: {labels: {fi: Refuted}}", "5: {description: Five.}")),
    "schema_version: 1\nbelief_levels: {sure: {description: S., labels: {en: '0.7'}}}\n",
    *(f"schema_version: 1\ndimensions:\n  rig: {{description: R., {row}}}\n" for row in (
        "labels: {en: Rig}", "members: {}", "members: {kinds: []}", "members: {kinds: [mast]}", "members: {families: [mast]}",
        "members: {keys: [mast]}", "members: {ropes: [mast]}", "members: {kinds: claim}", "members: {kinds: [claim]}, display: [loudly]",
        "members: {kinds: [claim]}, display: loudly", "members: {families: ['*']}")),
)
#: The faults that Python reads: the engine is stricter there, and Python makes the save.
READ_BY_PYTHON = (
    f"knot: {{{_KNOT}, status: deprecated, replaced_by: ' '}}", "&knot",
    "version: 1\nschema_version: 1", f"{_KNOT}, {_KNOT}")
#: The renderer does not prove that it writes this line end as Python does.
REFUSED = {"a\u0085b": "edge_check"}
#: Aliases that Python normalizes, and those of which it makes a word that no alias can be.
SPELLINGS = ("Größe der Boote", "wear AND tear", "x² boat", "Ｗｉｄｅ boat", "港口", "Ωmega", "rope-wear 2", "straße")
NO_WORDS = ("naïve  ½", "İzmir", "2nd bend", "it's")


def _own(key: str, description: str = "An invented thing.", **more: Any) -> dict[str, Any]:
    return _upsert(key, description=description, **more)


def _attributes(key: str, **attributes: Any) -> dict[str, Any]:
    return _own(key, attributes=attributes)


def _labelled(key: str, **labels: Any) -> dict[str, Any]:
    return _upsert(key, attributes={"labels": labels})


_GROUP = {"members": {"keys": ["occurred_at"], "families": ["support"], "kinds": ["claim", "belief"]}, "display": ["show_origin"]}
#: Each proposal with its registry and the overlay that it meets, and the reason of one that Python answers.
PROPOSALS: list[tuple[str, str | None, Any, str | None]] = [
    *((CATEGORIES, None, _own("knot", trap), REFUSED.get(trap)) for trap in TRAPS),
    *((name, WRITTEN, _upsert(key, description=trap), REFUSED.get(trap)) for trap in TRAPS
      for name, key in [(KINDS, "splice_note"), (VERDICTS, "half_true")]),
    *((name, None, _own("knot", aliases=[alias]), None) for alias in SPELLINGS for name in (CATEGORIES, KINDS)),
    *((name, None, _own("knot", aliases=[alias]), "args_unported") for alias in NO_WORDS for name in (CATEGORIES, KINDS)),
    # A new entry, one over another, and an empty call.
    *((name, text, _own("knot"), None) for name in (*EACH[:2], *LABELLED[:4]) for text in (None, WRITTEN, CHAINED, "schema_version: 1\n")),
    *((name, text, {"upsert": {}}, None) for name in EACH for text in (None, WRITTEN)),
    *((name, "schema_version: 1\nkinds: {}\n", _labelled(key, fi="Uusi", sv="Ny"), None) for name, key in [
        (KINDS, "claim"), (VERDICTS, "confirmed"), (BELIEFS, "likely"), (MODALITIES, "may"), (MODES, "analogy"), (DIMENSIONS, "order")]),
    # Categories.
    (CATEGORIES, None, _own("knot", aliases=["Zinc", "bend", "Älg", "bend"], attributes={
        "traits": ["standing", "question"], "teach": "a knot that holds", "scope": {"projects": ["quay", "pier"], "page_types": ["insight"]}}), None),
    (CATEGORIES, WRITTEN, {"alias": {"rope_wear": ["Abrasion"]}}, None),
    (CATEGORIES, WRITTEN, _upsert("rope_wear", attributes={"traits": ["position"]}), None),
    (CATEGORIES, WRITTEN, _upsert("tide_mark", attributes={"traits": []}), None),
    (CATEGORIES, WRITTEN, _upsert("rope_wear", attributes={"teach": None, "scope": {}}), None),
    (CATEGORIES, WRITTEN, {"deprecate": {"rope_wear": "tide_mark"}}, None),
    (CATEGORIES, WRITTEN, {"deprecate": {"rope_wear": "goal"}}, None),
    (CATEGORIES, WRITTEN, {"upsert": {"new_wear": {"description": "New wear."}}, "deprecate": {"rope_wear": "new_wear"},
                           "alias": {"tide_mark": ["ebb mark"]}}, None),
    (CATEGORIES, WRITTEN, {"deprecate": {"rope_wear": None}}, "args_unported"),
    (CATEGORIES, WRITTEN, _upsert("tide_mark", status="deprecated"), "args_unported"),
    (CATEGORIES, CHAINED, {"deprecate": {"knot": "fact"}}, "args_unported"),  # the hitch then leads to no active one
    (CATEGORIES, None, _attributes("knot", teach="a" * 160), None),
    (CATEGORIES, None, _attributes("knot", teach="a" * 161), "args_unported"),
    (CATEGORIES, None, _attributes("knot", teach="a\nb"), "args_unported"),
    (CATEGORIES, None, _attributes("knot", skill="rope-care"), "args_unported"),
    (CATEGORIES, None, _attributes("knot", traits=["bold"]), "args_unported"),
    (CATEGORIES, None, _attributes("knot", traits=["dated_default"]), None),
    (CATEGORIES, None, _attributes("knot", traits="standing"), "args_unported"),
    (CATEGORIES, None, _attributes("knot", scope={"places": ["quay"]}), "args_unported"),
    (CATEGORIES, None, _attributes("knot", labels={"en": "Knot"}), "args_unported"),
    # What the vault adds to a shipped category, and the same taken back.
    (CATEGORIES, None, _upsert("fact", attributes={"traits": ["standing"]}), None),
    (CATEGORIES, None, _upsert("decision", attributes={"traits": ["position", "standing"]}), None),
    (CATEGORIES, WRITTEN, _upsert("goal", attributes={"traits": []}), None),
    (CATEGORIES, WRITTEN, _upsert("decision", attributes={"traits": ["standing"]}), None),
    (CATEGORIES, WRITTEN, _upsert("decision", attributes={"traits": []}), "args_unported"),
    (CATEGORIES, None, _upsert("goal", attributes={"traits": ["standing"], "teach": None}), None),
    (CATEGORIES, None, _upsert("goal", attributes={"teach": "another"}), "args_unported"),
    (CATEGORIES, None, _upsert("fact", description="A fact."), "args_unported"),
    (CATEGORIES, None, {"alias": {"fact": ["truth"]}}, "args_unported"),
    (CATEGORIES, None, {"alias": {"fact": ["facts"]}}, None),
    (CATEGORIES, None, {"deprecate": {"fact": "finding"}}, "args_unported"),
    # Kinds.
    (KINDS, None, _own("knot", aliases=["bend"], attributes={
        "heading_aliases": ["Rope knots", "bends"], "labels": {"sv": "Knop", "en": "Knot", "de": "Knoten"}, "traits": ["standing", "question"],
        "scope": {"projects": ["quay", "pier"], "page_types": ["pattern", "insight"]}}), None),
    (KINDS, WRITTEN, {"alias": {"splice_note": ["short splice"]}}, None),
    (KINDS, WRITTEN, _upsert("splice_note", attributes={"traits": []}), None),
    (KINDS, WRITTEN, _upsert("splice_note", attributes={"scope": {"projects": ["quay-ropes"], "page_types": ["insight"]}}), None),
    (KINDS, WRITTEN, _upsert("splice_note", attributes={"heading_aliases": ["Tuck", "splice notes", "rope_joint"]}), None),
    (KINDS, WRITTEN, _upsert("splice_note", attributes={"heading_aliases": ["Tuck"]}), "args_unported"),
    (KINDS, WRITTEN, _upsert("splice_note", attributes={"labels": {"fi": "Pujos", "en": "Splice note", "pt-br": "Costura", "sv": "Splits"}}), None),
    (KINDS, WRITTEN, _upsert("splice_note", attributes={"labels": {"fi": "Pujos"}}), "args_unported"),
    (KINDS, WRITTEN, _upsert("spare_bend", description="A bend that nobody uses."), None),
    (KINDS, WRITTEN, {"deprecate": {"spare_bend": "splice_note"}}, "args_unported"),  # it is deprecated already
    (KINDS, WRITTEN, {"deprecate": {"spare_bend": None}}, "args_unported"),
    (KINDS, WRITTEN, {"deprecate": {"splice_note": "claim"}}, "args_unported"),  # no shipped kind stands for another
    (KINDS, CHAINED, {"upsert": {"rope_log": {"description": "Another."}}, "deprecate": {"bend_log": "rope_log"}}, None),
    (KINDS, None, _attributes("knot", traits=["dated_default"]), "args_unported"),
    (KINDS, None, _attributes("knot", labels={"en": "Knot", "fi": None}), "args_unported"),
    (KINDS, None, _attributes("knot", labels={"en": "Claims"}), "args_unported"),
    (KINDS, None, _attributes("knot", labels={"en": "Knot?"}), "args_unported"),
    (KINDS, None, _attributes("knot", heading_aliases=["Relations"]), "args_unported"),
    (KINDS, None, _own("knot", aliases=["relations"]), "args_unported"),
    (KINDS, None, _own("relations"), "args_unported"),
    (KINDS, None, _labelled("claim", fi="Väite", sv="Påstående"), None),
    (KINDS, None, _labelled("claim", en="Claim"), None),
    (KINDS, None, _labelled("claim", en="Statement"), "args_unported"),  # the shipped spelling goes
    (KINDS, WRITTEN, _labelled("claim", en="Claim"), "args_unported"),
    (KINDS, None, _upsert("claim", attributes={"traits": []}), "args_unported"),
    (KINDS, None, _upsert("claim", description="A claim."), "args_unported"),
    # The registries of labels.
    *((name, None, _own("knot", attributes={"labels": {"sv": "Knop", "en": "A knot", "de": "Knoten"}}), None) for name in LABELLED[:4]),
    *((name, None, _own("knot", aliases=["bend"]), "args_unported") for name in LABELLED),
    *((name, None, _upsert(key, description="Another."), "args_unported") for name, key in [(VERDICTS, "refuted"), (DIMENSIONS, "order")]),
    (VERDICTS, WRITTEN, _labelled("half_true", en="Half true", fi="Puoliksi"), None),
    (VERDICTS, WRITTEN, _labelled("half_true"), None),
    (VERDICTS, WRITTEN, _labelled("confirmed", en="Confirmed"), None),
    (VERDICTS, WRITTEN, _labelled("confirmed", fi="Totta"), None),
    (VERDICTS, "schema_version: 1\nverdicts: {confirmed: {labels: {fi: Totta}}}\n", _labelled("confirmed", en="Confirmed"), None),
    (VERDICTS, WRITTEN, {"deprecate": {"half_true": None}}, None),
    (VERDICTS, WRITTEN, {"deprecate": {"half_true": "refuted"}}, "args_unported"),
    (VERDICTS, WRITTEN, _upsert("adrift", description="Nobody looked yet."), None),
    (VERDICTS, None, {"deprecate": {"refuted": None}}, "args_unported"),
    (VERDICTS, None, _labelled("refuted", fi="Confirmed"), "args_unported"),
    (VERDICTS, None, _own("knot", attributes={"labels": {"en": "REFUTED"}}), "args_unported"),
    (VERDICTS, None, _own("knot", attributes={"labels": {"en": "a" * 65}}), "args_unported"),
    (VERDICTS, None, _own("knot", attributes={"labels": {"EN": " Knot "}}), None),
    (BELIEFS, None, _own("knot", attributes={"labels": {"en": "70%"}}), "args_unported"),
    (VERDICTS, None, _own("knot", attributes={"labels": {"en": "70%"}}), None),
    (VERDICTS, None, _attributes("knot", members={"kinds": ["claim"]}), "args_unported"),
    (DIMENSIONS, None, _own("rig", attributes=_GROUP), None),
    (DIMENSIONS, None, _own("rig", attributes={**_GROUP, "labels": {"en": "Rig", "de": "Takelage"}}), None),
    (DIMENSIONS, None, _attributes("rig", members={"kinds": ["*"]}), None),
    (DIMENSIONS, WRITTEN, _attributes("rig", members={"kinds": ["old_bend", "claim", "claim"]}), None),
    (DIMENSIONS, WRITTEN, _upsert("rigging", attributes={"display": []}), None),
    (DIMENSIONS, WRITTEN, _upsert("rigging", attributes={"members": {"keys": ["verdict"]}}), None),
    (DIMENSIONS, None, _attributes("rig", members={"kinds": ["mast"]}), "args_unported"),
    (DIMENSIONS, None, _own("rig"), "args_unported"),
    (DIMENSIONS, None, _attributes("rig", members={"kinds": ["claim"]}, display=["loudly"]), "args_unported"),
    (DIMENSIONS, None, _upsert("order", attributes={"members": {"kinds": ["claim"]}}), "args_unported"),
    # Keys, and what every registry gives back.
    *((name, None, _own(key), "args_unported") for name in EACH for key in ("Knot", "knot-list", "2nd_knot", "a" * 65, "", "knot ")),
    (CATEGORIES, None, _own("höfen"), None), (KINDS, None, _own("höfen"), None), (VERDICTS, None, _own("höfen"), "args_unported"),
    *((name, None, _own("knot", label="Knot"), "args_unported") for name in EACH),
    *((name, None, _upsert("knot"), "args_unported") for name in EACH),
    *((name, None, {"upsert": {"knot": {"description": "A."}, "bend": {"description": "B."}}}, "args_unported") for name in EACH),
    (CATEGORIES, WRITTEN, {"remove": ["rope_wear"]}, "args_unported"), (KINDS, WRITTEN, {"remove": ["spare_bend"]}, "args_unported"),
    (VERDICTS, WRITTEN, {"remove": ["half_true"]}, "args_unported"), (VERDICTS, None, {"remove": ["refuted"]}, "args_unported"),
    (CATEGORIES, None, _own("knot", aliases=["fact"]), "args_unported"), (CATEGORIES, WRITTEN, _own("chafe"), "args_unported"),
    (KINDS, WRITTEN, _own("knot", aliases=["Splicing"]), "args_unported"), (CATEGORIES, None, _own("findingz"), None),
    # The text holds a letter that this version of Python does not know.
    (CATEGORIES, None, _own("knot", "A \u088f mark."), "args_unported"),
    *((name, text, _own("knot"), "page_unported") for text in FAULTS for name in (CATEGORIES, VERDICTS)),
]


def _laid(folder: Path, texts: Any) -> dict[str | None, Path]:
    """A vault for each overlay, and one without."""
    roots: dict[str | None, Path] = {None: folder / "bare"}
    registry_specs()[KINDS].overlay(roots[None]).parent.mkdir(parents=True)
    for at, text in enumerate(dict.fromkeys(text for text in texts if text)):
        roots[text] = folder / f"written-{at}"
        overlay = registry_specs()[KINDS].overlay(roots[text])
        overlay.parent.mkdir(parents=True)
        overlay.write_bytes(text.encode())
    return roots


def test_a_proposal_is_answered_as_python_answers_it(binary, inputs, owner, tmp_path):  # noqa: F811
    roots = _laid(tmp_path, (text for _name, text, _proposal, _reason in PROPOSALS))
    made = _made(binary, tmp_path, [_frame(roots[text], inputs, name, proposal=proposal)
                                    for name, text, proposal, _reason in PROPOSALS])
    wrong = []
    for (name, text, proposal, reason), ours in zip(PROPOSALS, made, strict=True):
        theirs = {"refused": reason} if reason else _proposed(roots[text], name, proposal)
        # Text, since two objects are equal whose fields are in another order.
        if json.dumps(ours, ensure_ascii=False) != json.dumps(theirs, ensure_ascii=False):
            wrong.append((name, text, proposal, theirs, ours))
    assert not wrong, f"{len(wrong)} wrong\n" + "\n\n".join(
        f"{name} {proposal}\nover {text!r}\npython {theirs}\nengine {ours}" for name, text, proposal, theirs, ours in wrong)


def test_the_engine_gives_back_an_overlay_that_it_reads_otherwise_than_python(binary, inputs, owner, tmp_path):  # noqa: F811
    root = _laid(tmp_path, [WRITTEN])[WRITTEN]
    good = _frame(root, inputs, VERDICTS, proposal=_own("knot"))

    def changed(change: dict[str, Any], *path: Any) -> dict[str, Any]:
        frame = json.loads(json.dumps(good))
        held = frame["state"]["schema"]["registry"]
        for part in path:
            held = held[part]
        held.update(change)
        return frame

    asked = [
        ({**good, "text": good["text"] + "\n# more\n"}, "conflict"),
        (changed({"digest": "0"}), "page_unported"),
        *((changed({"digest": "0"}, "grammar_state", "sections", at), "page_unported") for at in range(len(EACH))),
        (changed({"is_clean": False}), "page_unported"),
        (changed({"grammar": "fixed"}), "registry_skew"),
        (changed({"more": 1}, "grammar_state"), "registry_skew"),
    ]
    made = _made(binary, tmp_path, [good, *(frame for frame, _reason in asked)])
    assert set(made[0]) == {"answer", "text"}
    assert made[1:] == [{"refused": reason} for _frame, reason in asked]


def test_the_state_names_each_registry_with_its_grammar(owner, tmp_path):  # noqa: F811
    def grammar(name: str) -> str | None:
        stated = save_state_schema.state(tmp_path, {"operation": "schema.save", "arguments": {"subject": name}})["registry"]
        return None if stated is None else stated["grammar"]

    assert {name for name in registry_specs() if grammar(name) == "semantic_language"} == set(EACH)


def test_python_finds_the_faults_of_this_file_too(owner, tmp_path):  # noqa: F811
    for text in FAULTS:
        try:
            findings = language._parse_overlay_text(text, "").findings  # noqa: SLF001
        except registry.RegistryError:
            continue
        assert bool(findings) != any(mark in text for mark in READ_BY_PYTHON), text
    assert not language._parse_overlay_text(WRITTEN, "").findings  # noqa: SLF001

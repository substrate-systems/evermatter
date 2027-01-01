"""The engine reads the `fields` of a new note as `note` does: which it takes, and the line of each in the header.

Each shipped type gets calls with every value of the lists below in each of its fields. The engine must give Python's
lines, or hand the call back. The served cases (`write_conformance/cases_typed_notes.py`) then compare whole saves.

Run it with ``PYTHONPATH=src:benchmarks pytest native/test_note_typed.py``. It needs the engine's test binary, as
`test_note_plans.py` does.
"""

from __future__ import annotations

import json
import os
import pickle
import random
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import Any

import pytest
from pydantic import TypeAdapter, ValidationError
from test_note_plans import binary  # noqa: F401

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "benchmarks"))

from write_conformance import cli, served  # noqa: E402

from evermatter import (  # noqa: E402
    note,
    note_types,
    public_tools,
    save_state_typed,
    vault,
    vocabulary_resolution,
)

DRIVER = "note::typed::tests::read_the_fields"
BACK = "args_unported"
TEXTS = ["oak", "a: b", 'say "so"', "back\\slash", "#mark", " led", "trail ", "Größe", "\U0001f6a2 ship", "[a, b]", "true",
         "12", "1.5", "null", "~", "- a", "a\nb", "a \n \t\n b", "a\tb", "a\u2028b", "a\vb", "a\x85b", "", " ", "2026-03-04",
         "it's", "@x", "%x", "yes", "&a", "*a", "!a", "a #b", "a, b", "x" * 1024, "x" * 1025, "{", "'", "a\x07b", "\ufeffa",
         "a\u00a0: b", "a: \u2013", "\u2013 a", "a\u0301: b", "\u0301a", "\uff12", "\u22123", "a\rb", "[\U0001f6f6]", "a \uff03b"]
DAYS = ["2026-03-04", "2024-02-29", "2026-02-29", "2026-13-01", "20260304", "2026-W10-3", " 2026-03-04", "2026-3-4", "", "soon",
        "2026-03-04\n", "\u0662026-03-04", "0001-01-01", "0000-01-01",
        "2026\u201303\u201304", "2026-03-0\uff14", "2026-03-04\u0301", "2026-03-04 09:30:05, approx \u2013 later", "2026-03-04T09:30:05,1\u2013",
        "\u22122026-03-04", "2026-W10\u20133", "2026-03-04\u00a0", "202\u00e9-03-4"]
NUMBERS = [1, 0, -3, 7.0, 7.5, True, False, "7", "-3", "07", " 7", "+7", "7.0", "true", "", 2**63 - 1, 2**63, -2**63, 2**64, [7]]
KEYS = ["Confirmed", " refuted ", "QUALIFIED", "no such verdict", "con firmed"]
OTHER = [None, 5, True, ["oak"], {"oak": 1}]
TOPICS = ["food", ["food"], [], ["travel", "food", "travel"], "Food", ["net mending"], [["food"]], "", [None], 4, {"food": 1}]


@pytest.fixture(scope="module")
def shipped() -> dict[str, note_types.NoteType]:
    basis = note_types.Basis(None)
    found = {key: basis.resolve(key).note_type for key in basis.keys(note_types.writable)}
    assert {name for made in found.values() for name in made.fields} == set(note_types.WRITER_FIELDS)
    return found


def _lines(root: Path, key: str, made: note_types.NoteType, call: dict[str, Any]) -> list[list[str]]:
    """Python's lines for a call, by their place, or an error where it refuses the call."""
    fields = dict(call["fields"])
    fields = public_tools._create_note({"title": "Oak hull", "content": "Oak.", "domain": call["domain"], "fields": fields},
                                       _Context())[1]
    for name in made.fields:
        kind = int if name == "n" else str
        fields[name] = TypeAdapter(kind | None).validate_python(fields.get(name))
    TypeAdapter(str | None).validate_python(fields.get("summary"))
    summary, topics = note.folded_summary(fields.get("summary")), fields.get("topics")
    if refused := note.summary_refusal(summary):
        raise refused
    if topics is not None:
        TypeAdapter(str | list[str]).validate_python(topics)
        topics, plan, told = vocabulary_resolution.plan_topic_registrations(root, topics)
        if plan.writes or told:
            raise ValueError("a registry changes")
    asked = {name: fields.get(name) for name in ("started", "duration", "severity", "pattern_type")}
    filed = {"domain": TypeAdapter(str | None).validate_python(fields.get("domain"))}
    if refused := note.type_field_refusal(key, made, project="harbor", medium="Posts", **filed, **asked):
        raise refused
    if "outcome" in made.fields:
        fields["outcome"] = note._outcome_key(root, "Oak hull.md", note_type=key, outcome=fields.get("outcome"), frontmatter={})
    # The page as Python writes it, from which the lines that the engine takes from elsewhere are cut out.
    page = note._render_note(
        definition=made, note_type=key, title="Oak hull", project="harbor", projects=["harbor"], status="active",
        date_iso="2026-03-10", sources=[], tags=[], content="Oak.", exomem_id="0" * 32, medium="Posts", **filed,
        summary=summary, topics=topics, **{name: fields.get(name) for name in made.fields})
    if not vault.parse_frontmatter(page)[0]:
        raise ValueError("the header does not read back")
    place = "project" if made.project_field == "single" else made.partition if made.partition in ("domain", "medium") else "status"
    top, rest = page.split("\ntitle: Oak hull", 1)[1].split(f"\n{place}: ", 1)
    files = [place, rest.split("\nstatus: active\n", 1)[0]] if place in filed else []
    if files and vault.parse_frontmatter(page)[0][place] != files[1]:
        raise ValueError("the value that files the page reads back as another")
    month = note._stem_prefix(made, started=asked["started"], date_iso="")[:-1] if made.stem == "started" else ""
    lead, tail = rest.split("\nupdated: 2026-03-10", 1)[1].split("\nsources: []", 1)
    tail = tail.split("\nprojects: [harbor]", 1)[1] if made.project_field == "list" else tail
    told = {"definition": made, "note_type": key, "title": "Oak hull", "project": None, "projects": None}
    listed = note._activity_summary(
        rel_note_no_ext="oak-hull", severity=asked["severity"], pattern_type=asked["pattern_type"], **told)
    logged = note._log_entry_body(tags=[], sources=[], **asked, **told)
    return [top.split("\n")[1:], lead.split("\n")[1:], tail.split("\ntags: []", 1)[0].split("\n")[1:],
            listed.split(f"({key}", 1)[1].split(", mobile via evermatter)", 1)[0].split(", ")[1:],
            [logged.split('"Oak hull".', 1)[1]], files, [month] if month else []]


class _Context:
    """The names that `fields` may hold: the ones of the command."""

    def params(self, _command: str) -> frozenset[str]:
        import inspect

        from evermatter import commands
        return frozenset(inspect.signature(commands.op_remember).parameters) - {"vault_root"}


def _calls(made: note_types.NoteType) -> list[dict[str, Any]]:
    """Each value of each field beside the values that the type needs, and some calls with many fields."""
    needed = {"started": "2026-02-03", "duration": "nine days", "domain": "equipment"}
    needed = {name: needed[name] for name in needed if name in made.required_fields or name == made.partition}
    values = {name: [*TEXTS, *DAYS, *NUMBERS, *KEYS, *OTHER, *(made.values_of(name) or ())] for name in made.fields}
    values |= {"domain": [*TEXTS, *NUMBERS, *OTHER, "equipment"]} if made.partition == "domain" else {}
    values |= {"summary": [*TEXTS, *OTHER], "topics": [*TOPICS, *OTHER], "no such field": ["oak", None]}
    calls = [{"fields": {**needed, name: value}, "domain": domain} for name, all_ in values.items() for value in all_
             for domain in ((None, "food", "net") if name == "topics" else (None,))]
    calls += [{"fields": {}, "domain": None}, {"fields": needed, "domain": "travel"}]
    draw = random.Random(3)
    sound = {"started": DAYS[:2], "concluded": DAYS[:2], "recorded": DAYS[:2], "published": DAYS[:2], "n": [3, "4", None],
             "outcome": KEYS[:3], "duration": TEXTS[:2], "hypothesis": ["a: b #c", "Größe"], "host": ["Quay Radio"],
             "editor": [None, "Ada Quill"], "summary": TEXTS[:12], "topics": TOPICS[:4],
             **{name: made.values_of(name) for name in made.fields if made.values_of(name)}}
    sound["domain"] = ["equipment", "food"]
    for _ in range(60):
        names = [name for name in dict.fromkeys((*made.fields, *needed, "summary", "topics"))
                 if name in needed or draw.random() < 0.7]
        draw.shuffle(names)
        calls.append({"fields": {name: draw.choice(sound[name]) for name in names}, "domain": draw.choice([None, "food"])})
    breaks = " \n\r\t\u2028\u2029ab"
    return calls + [{"fields": {**needed, "summary": "".join(draw.choices(breaks, k=9))}, "domain": None} for _ in range(200)]


@pytest.mark.timeout(900)  # without a named test binary, cargo makes one first
def test_typed_fields_have_the_lines_that_python_writes(binary, shipped, tmp_path):  # noqa: F811
    """Catches a value that the engine spells, places or folds otherwise, one that it takes and Python refuses, and a
    default that it leaves out."""
    known, outcomes = save_state_typed.topics(tmp_path), save_state_typed.verdicts(tmp_path)
    calls = [(key, made, {**call, "takes": save_state_typed.typed(made, known, outcomes)})
             for key, made in shipped.items() for call in _calls(made)]
    given = tmp_path / "typed.json"
    given.write_text(json.dumps([call for *_, call in calls]), encoding="utf-8")
    asked = [binary, "--exact", DRIVER, "--ignored", "--nocapture"]
    subprocess.run(asked, check=True, env={**os.environ, "EVERMATTER_NOTE_TYPED": str(given)})  # noqa: S603
    made = json.loads(given.with_suffix(".made").read_text(encoding="utf-8"))
    taken, differ, over_careful = Counter(), [], set()
    for (key, definition, call), ours in zip(calls, made, strict=True):
        try:
            theirs: Any = _lines(tmp_path, key, definition, call)
        except (ValueError, ValidationError, note.NoteError, public_tools.Refusal) as error:
            theirs = error
        if ours == BACK:
            if not isinstance(theirs, Exception):
                # One field beside the three that an experiment needs: a call with more says not which one the engine left.
                over_careful |= {(name, str(call["fields"][name])) for name in call["fields"] if len(call["fields"]) < 5}
            continue
        taken.update((key, *call["fields"]))
        if ours != theirs:
            differ.append((key, call["fields"], call["domain"], theirs, ours))
    assert not differ, f"{len(differ)} of {len(calls)}: {differ[:5]}"
    assert all(taken[name] > 9 for name in (*shipped, *note_types.WRITER_FIELDS, "summary", "topics", "domain")), taken
    # What the engine hands back although Python takes it.
    assert ("hypothesis", "a: b") not in over_careful and ("n", "7") not in over_careful and ("n", "-3") not in over_careful
    assert {("hypothesis", "a\nb"), ("published", "soon"), ("n", str(2**64)), ("n", "7.0")} <= over_careful


def test_typed_states_only_topics_that_change_no_registry(tmp_path):
    """Catches an alias or a retired topic, which Python stores under another key."""
    registry = tmp_path / vocabulary_resolution.source_taxonomy.KIND_SPEC.overlay(tmp_path).relative_to(tmp_path)
    registry.parent.mkdir(parents=True)
    registry.write_text("version: 1\ndomains:\n  nets: {label: Nets, aliases: [mesh]}\n"
                        "  cords: {label: Cords, status: deprecated, replaced_by: nets}\n", encoding="utf-8")
    known = save_state_typed.topics(tmp_path)
    assert {"nets", "food"} <= set(known) and not {"mesh", "cords"} & set(known)
    registry.write_text("domains: [", encoding="utf-8")
    assert save_state_typed.topics(tmp_path) == []


#: The steps that the engine saves. It hands back every other save of these cases for its arguments.
CORE = {
    "typed_summary": {0, 3, 5, 6, 8, 9, 11, 12, 13}, "typed_topics": {0, 3, 4, 5, 7, 8, 9, 10},
    "typed_types": {0, 1, 3, 4, 6, 8, 9, 10, 12, 13, 14, 15}, "typed_refused": {0, 1},
    "typed_filed": {0, 1, 2, 3, 4, 5, 10, 12, 14, 16},
}


#: Those of the types that a vault adds. In the nested layout Python makes them until each of these types has a page.
OF_OWN_TYPES = {"root": {2, 3, 4, 5, 6, 7, 8, 9}, "nested": {7, 8, 9}}


def _saves(case: str, layout: str, out: Path, capsys: pytest.CaptureFixture[str]) -> tuple[dict[int, str | None], int]:
    """Who made each note of a case that both services save alike, None for the engine or else why Python did, and how
    many commits are the engine's."""
    told = cli.main(["--candidate", "served", "--case", f"create_note/{case}", "--layout", layout, "--out", str(out)])
    said = "\n".join(capsys.readouterr())
    assert told == 0, said
    board = json.loads((out / "conformance.json").read_text(encoding="utf-8"))
    assert (board["different"], board["broken"]) == (0, [])
    steps = pickle.loads(next(out.rglob("candidate.pickle")).read_bytes())["steps"]
    made = {step["at"][1]: step["python_made"] for step in steps if (step["tool"], step["says"]) == ("create_note", "saved")}
    return made, board["layouts"][layout]["commits"]["core"]


@pytest.mark.timeout(1500)
@pytest.mark.skipif(served.BINARY not in os.environ, reason=f"{served.BINARY} names no engine")
@pytest.mark.parametrize("layout", ["root", "nested"])
@pytest.mark.parametrize("case", CORE)
def test_typed_notes_are_saved_as_python_saves_them(case, layout, tmp_path, capsys):
    """Catches a row, a byte or a word of the answer that differs, and a save that changes hands."""
    made, commits = _saves(case, layout, tmp_path, capsys)
    assert commits == len(CORE[case]) > 0
    assert {step for step, by in made.items() if by is None} == CORE[case], made
    assert {by for by in made.values() if by} <= {BACK}, made


@pytest.mark.timeout(1500)
@pytest.mark.skipif(served.BINARY not in os.environ, reason=f"{served.BINARY} names no engine")
@pytest.mark.parametrize("layout", OF_OWN_TYPES)
def test_a_note_of_a_type_that_the_vault_adds_is_saved_as_python_saves_it(layout, tmp_path, capsys):
    """Catches a new page of such a type that differs in its folder, its header, its row or its place in the index."""
    made, commits = _saves("own_type", layout, tmp_path, capsys)
    assert commits >= len(OF_OWN_TYPES[layout])
    assert {step for step, by in made.items() if by is None} == OF_OWN_TYPES[layout], made

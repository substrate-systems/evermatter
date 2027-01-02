"""The engine sets one field in the header of a note as Python does, on the write oracle's cases, or gives the call back.

`write_conformance --candidate served` serves each case twice: by Python, and by Python's door with the engine behind it.

Run it with the engine that ``EVERMATTER_READ_ENGINE_BINARY`` names:
``PYTHONPATH=src:tests:benchmarks:native pytest -p conftest native/test_note_fields.py``.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "benchmarks"))

from write_conformance import cli, served  # noqa: E402
from write_conformance.cases_note_fields import CASES  # noqa: E402
from write_conformance.score import READS  # noqa: E402

from evermatter import page_fields, save_route, save_state_fields_note, vault  # noqa: E402

needs_engine = pytest.mark.skipif(served.BINARY not in os.environ, reason=f"{served.BINARY} names no engine")

#: The steps that the engine gives back, by case, with the reason. It makes every other save of these cases.
GIVEN_BACK: dict[str, dict[int, str]] = {
    # A field that would stand below a folded text at the end of the header, which gains a line end by it; an old value that
    # is a date, a fraction, a mapping, a list of more than texts or a link; the number 1 that becomes `true`, which Python
    # takes for no change; and a folded text whose lines would stay behind.
    "fields_old_words": dict.fromkeys([1, 7, 8, 9, 10, 11, 12, 13, 15], "args_unported"),
    "fields_same_twice": {1: "args_unported"},  # Python keeps no history of it, and the engine's plan always does
    # A project key, for which Python also writes the registry of the projects; with a reason for no relation, a page
    # that is or becomes no current one; a page that becomes one whose relations are reviewed; and a status in capitals.
    "fields_places": {**dict.fromkeys([2, 3, 5, 6, 8, 9], "args_unported"), 7: "page_unported"},
    "fields_python_keeps": dict.fromkeys([1, 2, *range(4, 16)], "args_unported"),
    # A name that another page has, a field that is only spelled like that of the names, and names that the page has.
    "fields_names": dict.fromkeys([5, 6, 7, 8], "args_unported"),
    # Two fields in one call, and a word of another action, are refused before anybody asks the engine.
    "fields_other_values": {**dict.fromkeys(range(1, 8), "args_unported"), 8: READS, 9: READS, 10: "name_unresolved"},
    # A source, a reason for no relation of an entity, which needs none, and a life date of an entity, which Python checks.
    "fields_other_folders": dict.fromkeys([1, 2, 3], "args_unported"),
}
#: The cases in groups of about the same length, so that several processes share the work.
GROUPS = (
    ("fields_values", "fields_old_words"),
    ("fields_old_forms", "fields_same_twice", "fields_reviewed", "fields_meanwhile"),
    ("fields_on_a_save", "fields_places", "fields_archived", "fields_names"),
    ("fields_python_keeps", "fields_other_values", "fields_other_folders"),
)


def test_every_case_is_in_one_group():
    assert sorted(case for group in GROUPS for case in group) == sorted(case.id.partition("/")[2] for case in CASES)


@needs_engine
@pytest.mark.timeout(900)
@pytest.mark.parametrize("group", GROUPS, ids=lambda group: group[0])
@pytest.mark.parametrize("layout", ["root", "nested"])
def test_a_field_is_set_as_python_sets_it_or_given_back(
    group: tuple[str, ...], layout: str, tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    """Catches a row, a byte or a field of the answer that differs, and a call that is given back for a new reason."""
    chosen = [part for case in group for part in ("--case", f"edit_note/{case}")]
    assert cli.main(["--candidate", "served", *chosen, "--layout", layout, "--out", str(tmp_path)]) == 0, \
        "\n".join(capsys.readouterr())
    board = json.loads((tmp_path / "conformance.json").read_text(encoding="utf-8"))
    assert (board["different"], board["broken"]) == (0, [])

    saves = {(case, at): step for case in group for at, step in enumerate(steps(case))
             if step.tool == "edit_note" and step.expect != "read"}
    back = {(case, at): reason for case in group for at, reason in GIVEN_BACK.get(case, {}).items()}
    assert back.keys() <= saves.keys()
    found = {}
    for reason, names in board["uncompared_reasons"].items():
        for name in names:
            case, _, at = name.split()[0].removeprefix("edit_note/").partition("#")
            if (case, int(at)) in saves:
                found[case, int(at)] = reason.removeprefix("edit_note: ")
    assert found == back
    made = board["layouts"][layout]["commits"]["core"]
    assert made > 0 and made >= len(saves) - len(back)


def steps(case: str):
    return next(each for each in CASES if each.id == f"edit_note/{case}").steps


def test_the_state_names_every_field_that_python_refuses_works_out_or_files(tmp_path: Path) -> None:
    """Catches a field that Python checks and that the engine would set, because the state no longer names it."""
    kept = set(save_state_fields_note.kept(tmp_path))
    assert {"type", "entity_type", "aliases", "learned_aliases", "topics", "outcome", "sensitivity", "sources", "views",
            "title", "project", "projects", vault.UPDATED_FIELD} <= kept
    assert {*vault.EXCLUDED_FRONTMATTER_FIELDS, *page_fields.pointer_fields(tmp_path)} <= kept
    assert {"birth_date", "death_date"} <= kept
    assert not kept & {"severity", "status", "tags"}


def test_the_state_names_the_pages_that_have_a_name_which_a_call_gives(tmp_path: Path) -> None:
    """Catches a name of another page that the state leaves out, and a state that says a call gives no names when it does."""
    page = tmp_path / "Knowledge Base" / "Entities" / "Organizations" / "Tide Guild.md"
    page.parent.mkdir(parents=True)
    page.write_text("---\ntype: entity\nentity_type: organization\ntitle: Tide Guild\naliases: [Ebb Guild]\n---\n# Tide Guild\n",
                    encoding="utf-8")
    held = [page.relative_to(tmp_path).as_posix()]

    def claimed(value: object) -> list[str] | None:
        return save_state_fields_note.claimed(tmp_path, {"fields": {"aliases": value}})

    assert [claimed("Tide guild"), claimed(["Reed", " Ebb  Guild "])] == [held, held]
    assert [claimed("Reed"), claimed([]), claimed([" "]), claimed(None), claimed(["Reed", 7])] == [[]] * 5
    # Python judges the learned names by their words as well.
    calls = ({}, {"fields": None}, {"fields": {"severity": "low"}}, {"fields": {"learned_aliases": ["Ebb Guild"]}})
    assert [save_state_fields_note.claimed(tmp_path, call) for call in calls] == [None] * 4
    assert save_state_fields_note.name_fields() == ["aliases"]


def test_the_names_of_one_call_are_not_kept_for_the_next(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a call that is judged by the pages which the names of an earlier one belong to."""
    kept = {"inputs": {}, "note": {"fields": []}}

    class Kept:
        root = tmp_path

        def state(self, _owners: object, _asked: object) -> dict:
            return kept

    monkeypatch.setattr(save_state_fields_note.entity_candidates, "claimed_names", lambda _root, names: dict.fromkeys(names, ("a.md",)))
    names = {"action": "set_fields", "fields": {"aliases": ["Reed"]}}
    assert save_route._state(Kept(), "edit_note", (), names)["note"] == {"fields": [], "claimed": ["a.md"]}
    assert save_route._state(Kept(), "edit_note", (), {"action": "set_tags"}) is kept
    assert kept["note"] == {"fields": []}

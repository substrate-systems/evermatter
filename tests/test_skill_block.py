"""A vault skill arrives with how to follow it and the skills it links, and its status can switch it off."""
# Imported fixtures are requested by the tests.
# ruff: noqa: F401, F811

from __future__ import annotations

from pathlib import Path

import pytest
from test_context_catalogue import _write
from test_governance_egress import _external
from test_skills_context import (
    KB,
    _activate,
    _names,
    _refresh,
    skills_vault,
)
from test_working_set_withheld_twins import _withhold

from evermatter import (
    commands,
    lifecycle_statuses,
    operation_entries,
    read_next_action,
    reserved_paths,
    skill_block,
    skill_files,
    vault_skills,
)
from evermatter.cli_ops import OpError
from evermatter.governance import principal
from evermatter.writer_lease import invoke_command

MEETING = f"{KB}/Skills/meeting/SKILL.md"
CHECK = f"{KB}/Skills/check-earlier-notes/SKILL.md"
NOTE = f"{KB}/Notes/Insights/a-note.md"


def _skill_page(root: Path, rel: str, name: str, body: str = "1. Do the work.\n", status: str | None = None) -> str:
    state = f"status: {status}\n" if status else ""
    return _write(root, rel, f"---\nname: {name}\ndescription: Use when {name} is asked for.\n{state}---\n\n# {name}\n\n{body}")


def _read(root: Path, ref: str, caller=None) -> dict:
    command = next(command for command in commands.PRODUCT_COMMANDS if command.name == "read_memory")
    with principal.request_scope(caller or principal.owner_principal(surface="library")):
        return invoke_command(command, root, path=ref)


def _block(root: Path, rel: str, caller=None) -> dict | None:
    return _read(root, rel, caller).get("skill")


def test_a_skill_read_says_how_to_follow_it_and_lists_the_skill_a_step_links(skills_vault):
    _skill_page(skills_vault, CHECK, "check-earlier-notes")
    _skill_page(skills_vault, MEETING, "meeting", "1. Take notes.\n2. Run [[Skills/check-earlier-notes/SKILL]] on them.\n")
    _refresh(skills_vault)

    block = _block(skills_vault, MEETING)

    assert block == {
        "follow": skill_block.FOLLOW,
        "skills": [{"name": "check-earlier-notes", "ref": CHECK}],
        "mode": "default",
        "mode_change": skill_block.MODE_CHANGE,
    }


def test_a_page_that_is_no_skill_carries_no_block(skills_vault):
    _write(skills_vault, NOTE, "---\ntype: insight\nstatus: active\n---\n\n# a note\n\nSee [[Skills/meeting/SKILL]].\n")
    _refresh(skills_vault)

    assert "skill" not in _read(skills_vault, NOTE)


def test_a_bare_title_link_that_only_a_resolver_build_could_resolve_is_left_out(skills_vault):
    """A read never builds the title index, so a title the resident lookup cannot place names nothing."""
    _skill_page(skills_vault, CHECK, "check-earlier-notes")
    _skill_page(skills_vault, MEETING, "meeting", "1. Run [[check-earlier-notes]] and [[Skills/check-earlier-notes/SKILL]].\n")
    _refresh(skills_vault)

    block = _block(skills_vault, MEETING)

    assert block["skills"] == [{"name": "check-earlier-notes", "ref": CHECK}]


def test_a_skill_linked_twice_or_by_itself_or_through_a_plain_note_is_listed_once_or_not_at_all(skills_vault):
    _skill_page(skills_vault, CHECK, "check-earlier-notes")
    body = (
        "1. [[Skills/check-earlier-notes/SKILL]] then [[Skills/check-earlier-notes/SKILL|again]].\n"
        "2. [[Skills/meeting/SKILL]] and [[Notes/Insights/mooring-lines]].\n"
    )
    _skill_page(skills_vault, MEETING, "meeting", body)
    _refresh(skills_vault)

    assert _block(skills_vault, MEETING)["skills"] == [{"name": "check-earlier-notes", "ref": CHECK}]


def test_a_page_lists_every_skill_it_links(skills_vault):
    """Defect: a page that linked more than twenty skills listed the first twenty and told of no cut."""
    total = 25
    for number in range(total):
        _skill_page(skills_vault, f"{KB}/Skills/s{number:02d}/SKILL.md", f"s{number:02d}")
    links = "".join(f"{n}. [[Skills/s{n:02d}/SKILL]]\n" for n in range(total))
    _skill_page(skills_vault, MEETING, "meeting", links)
    _refresh(skills_vault)

    block = _block(skills_vault, MEETING)

    assert [item["name"] for item in block["skills"]] == [f"s{n:02d}" for n in range(total)]
    assert "links_unchecked" not in block


def test_links_that_were_not_looked_up_are_counted(skills_vault, monkeypatch):
    """A link by title costs file checks, so their number is bounded, and the block says how many it left."""
    monkeypatch.setattr(skill_block, "MAX_LOOKUPS", 3)
    _skill_page(skills_vault, CHECK, "check-earlier-notes")
    titles = "".join(f"- [[Unknown title {n}]]\n" for n in range(5))
    _skill_page(skills_vault, MEETING, "meeting", titles + "Last: [[Skills/check-earlier-notes/SKILL]].\n")
    _refresh(skills_vault)

    block = _block(skills_vault, MEETING)

    assert block["skills"] == [{"name": "check-earlier-notes", "ref": CHECK}]
    assert block["links_unchecked"] == skill_block.LINKS_UNCHECKED.format(count=2)


def test_a_path_to_an_ordinary_note_counts_as_no_lookup(skills_vault, monkeypatch):
    """A step list that cites many notes by path still lists the skills it links after them, and misses none."""
    monkeypatch.setattr(skill_block, "MAX_LOOKUPS", 3)
    _skill_page(skills_vault, CHECK, "check-earlier-notes")
    cited = "".join(f"- [[Notes/Insights/note-{n}]]\n" for n in range(8))
    _skill_page(skills_vault, MEETING, "meeting", cited + "Last: [[Skills/check-earlier-notes/SKILL]].\n")
    _refresh(skills_vault)

    block = _block(skills_vault, MEETING)

    assert block["skills"] == [{"name": "check-earlier-notes", "ref": CHECK}]
    assert "links_unchecked" not in block


def test_a_linked_skill_written_after_the_catalogue_was_built_is_listed_from_its_page(skills_vault):
    """The list never waits for the catalogue: a page it has no current row for is read as it stands."""
    _skill_page(skills_vault, MEETING, "meeting", "1. Run [[Skills/check-earlier-notes/SKILL]].\n")
    _refresh(skills_vault)
    _skill_page(skills_vault, CHECK, "check-earlier-notes")

    assert _block(skills_vault, MEETING)["skills"] == [{"name": "check-earlier-notes", "ref": CHECK}]


def test_a_linked_skill_switched_off_after_the_catalogue_was_built_is_left_out(skills_vault):
    """A row that the page has outrun is not trusted: the list follows the page, as a read of it does."""
    _skill_page(skills_vault, CHECK, "check-earlier-notes")
    _skill_page(skills_vault, MEETING, "meeting", "1. Run [[Skills/check-earlier-notes/SKILL]].\n")
    _refresh(skills_vault)
    _skill_page(skills_vault, CHECK, "check-earlier-notes", status="archived")

    assert _block(skills_vault, MEETING)["skills"] == []


def test_a_link_the_caller_cannot_read_is_not_listed(skills_vault):
    """A skill name must not leak to a caller whose release withholds the linked page."""
    _skill_page(skills_vault, CHECK, "check-earlier-notes")
    _skill_page(skills_vault, MEETING, "meeting", "1. Run [[Skills/check-earlier-notes/SKILL]].\n")
    _withhold(skills_vault, CHECK, ceiling=0)
    _refresh(skills_vault)

    external = _block(skills_vault, MEETING, _external())
    owner_view = _block(skills_vault, MEETING)

    assert external["skills"] == []
    assert owner_view["skills"] == [{"name": "check-earlier-notes", "ref": CHECK}]


@pytest.mark.parametrize("status", ["archived", "superseded"])
def test_a_switched_off_skill_a_live_skill_links_is_left_out_of_its_list(skills_vault, status):
    _skill_page(skills_vault, CHECK, "check-earlier-notes", status=status)
    _skill_page(skills_vault, MEETING, "meeting", "1. Run [[Skills/check-earlier-notes/SKILL]].\n")
    _refresh(skills_vault)

    assert _block(skills_vault, MEETING) == {
        "follow": skill_block.FOLLOW, "skills": [], "mode": "default", "mode_change": skill_block.MODE_CHANGE,
    }


def test_reading_a_switched_off_skill_by_its_path_says_it_is_off_and_lists_nothing(skills_vault):
    _skill_page(skills_vault, CHECK, "check-earlier-notes")
    _skill_page(skills_vault, MEETING, "meeting", "1. Run [[Skills/check-earlier-notes/SKILL]].\n", status="archived")
    _refresh(skills_vault)

    block = _block(skills_vault, MEETING)

    assert block == {
        "switched_off": skill_block.SWITCHED_OFF, "skills": [], "mode": "disabled", "mode_change": skill_block.MODE_CHANGE,
    }
    assert "follow" not in block


def test_a_skill_whose_files_cannot_be_listed_keeps_the_rest_of_its_block(skills_vault, monkeypatch):
    """Catches a read soon after a start that loses the follow text and the linked skills with the list of files."""
    def warming(*_args, **_options):
        raise OpError("MUTATION_WARMING", reserved_paths.IDENTITY_WARMING_MESSAGE)

    _skill_page(skills_vault, CHECK, "check-earlier-notes")
    _skill_page(skills_vault, MEETING, "meeting", "1. Run [[Skills/check-earlier-notes/SKILL]].\n")
    off = _skill_page(skills_vault, f"{KB}/Skills/old/SKILL.md", "old", status="archived")
    _refresh(skills_vault)
    whole, switched_off = _block(skills_vault, MEETING), _block(skills_vault, off)
    monkeypatch.setattr(skill_files, "list_files", warming)

    assert whole["skills"] and "files_unchecked" not in whole
    assert _block(skills_vault, MEETING) == {**whole, "files_unchecked": skill_block.FILES_UNCHECKED}
    assert _block(skills_vault, off) == switched_off


def test_a_skill_with_no_status_or_an_unregistered_status_stays_live(skills_vault):
    _skill_page(skills_vault, CHECK, "check-earlier-notes")
    _skill_page(skills_vault, MEETING, "meeting", status="kiln-ready")
    _refresh(skills_vault)

    assert "follow" in _block(skills_vault, CHECK)
    assert "follow" in _block(skills_vault, MEETING)
    assert {"meeting", "check-earlier-notes"} <= set(_names(_activate(skills_vault)["skills"]))


def test_every_registry_class_but_live_switches_a_skill_off_and_an_unreadable_class_does_not():
    off = {name for name in lifecycle_statuses.CLASSES if vault_skills.switched_off(name)}

    assert off == lifecycle_statuses.CLASSES - {"live"}
    assert not vault_skills.switched_off(None)


def test_the_catalogue_leaves_out_a_switched_off_skill_and_brings_it_back_when_set_live(skills_vault):
    _skill_page(skills_vault, MEETING, "meeting", status="archived")
    _refresh(skills_vault)
    hidden = _names(_activate(skills_vault)["skills"])

    _skill_page(skills_vault, MEETING, "meeting", status="active")
    _refresh(skills_vault)
    restored = _names(_activate(skills_vault)["skills"])

    assert "meeting" not in hidden
    assert "meeting" in restored


def test_a_task_that_reaches_a_switched_off_skill_page_admits_no_candidate_and_no_method(skills_vault):
    _skill_page(skills_vault, MEETING, "meeting", "1. Take minutes of the meeting.\n", status="archived")
    _refresh(skills_vault)

    task = _activate(skills_vault, turn="take minutes of the meeting")["task_context"]

    assert task["methods"]["items"] == []
    assert MEETING not in [lead["source_ref"] for lead in task["candidates"]]


def test_a_task_that_reaches_a_live_skill_page_still_leads_with_it_as_a_skill(skills_vault):
    """The control of the case above: the same turn and page, with no status, is a candidate marked as a skill."""
    _skill_page(skills_vault, MEETING, "meeting", "1. Take minutes of the meeting.\n")
    _refresh(skills_vault)

    task = _activate(skills_vault, turn="take minutes of the meeting")["task_context"]

    assert [(lead.get("kind"), lead.get("name")) for lead in task["candidates"] if lead["source_ref"] == MEETING] == [("skill", "meeting")]


@pytest.mark.parametrize("shape", operation_entries.TOOL_SHAPES)
def test_the_skills_clause_keeps_every_next_action_inside_its_bound_in_each_tool_spelling(shape):
    """A move over its bound is dropped whole, so the clause that adds a sentence must not push one over on a longer spelling."""
    spelled = {
        name: operation_entries.format_call(*operation_entries.spell_call(command, {}, shape))
        for name, command in (("activate", "activate_context"), ("read", "read_memory"), ("search", "search_memory"))
    }

    moves = read_next_action.templates(**spelled)

    assert all(len(text) <= read_next_action.MAX_CHARS for text in moves.values()), {
        state: len(text) for state, text in moves.items()
    }
    for state in ("method_selected", "skill_check"):
        assert "a skill's result says how to follow it" in moves[state]
    assert "a skill's result says" not in moves["task_read"]

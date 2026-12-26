"""A tool may add a folder to `_access.yaml`. Only a person opens one, by hand or on the command line.

Each case runs on a vault of files and on a vault whose pages are in the store. The access file is a file in both.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from _vault_backend import coordinator_url as coordinator_url
from _vault_backend import vault_backend as vault_backend
from test_access_doors import KB, NOTES, RULES, _ask, _build, _file

from evermatter import access
from evermatter.governance.principal import owner_principal

RULES_FILE = f"{KB}/_access.yaml"
SPARE = f"{NOTES}/spare.yaml"
#: The two ways to reach the tools over a connection. Both answer in the name of the owner here.
TOOLS = ("mcp", "rest")


@pytest.fixture
def ruled(tmp_path: Path) -> Path:
    vault = _build(tmp_path / "vault", {})
    (vault / SPARE).write_text("excluded: []\n", encoding="utf-8")
    return vault


def _save(text: str) -> tuple[str, dict[str, Any]]:
    return _file("create", path=RULES_FILE, content=text, overwrite=True)


def _asked(vault: Path, surface: str, call: tuple[str, dict[str, Any]]) -> str:
    return json.dumps(_ask(vault, owner_principal(surface=surface), *call))


_CLOSED = "  - Notes/Closed\n"
#: Each change, a folder that it closes or protects, and the tier of that folder afterwards.
_ADDS = {
    "a folder in the last list": (
        _file("append", path=RULES_FILE, content="  - Notes/Later\n"), "Notes/Later", access.TIER_READONLY),
    "a list of its own": (
        _file("append", path=RULES_FILE, content="excluded:\n  - Notes/Later\n"), "Notes/Later", access.TIER_EXCLUDED),
    "a folder in the first list": (
        _save(RULES.replace(_CLOSED, f"{_CLOSED}  - Notes/Later\n")), "Notes/Later", access.TIER_EXCLUDED),
    "the folder around it": (
        _save(RULES.replace("Sources/Articles/Closed", "Sources/Articles")), "Sources/Articles", access.TIER_EXCLUDED),
    "a stricter list": (_save(RULES.replace("readonly:\n", "")), "Notes/Frozen", access.TIER_EXCLUDED),
}
#: Changes of the text alone.
_REWORDS = {
    "a comment": _file("append", path=RULES_FILE, content="# note\n"),
    "another spelling of the entry": _save(RULES.replace(_CLOSED, f"  - {NOTES}/Closed/\n")),
}
_OPENS = {
    "without the entry": _save(RULES.replace(_CLOSED, "")),
    "without a protected folder": _save(RULES.replace("readonly:\n  - Notes/Frozen\n", "")),
    "a folder inside it alone": _save(RULES.replace(_CLOSED, "  - Notes/Closed/sub\n")),
    "a folder that starts with its name": _save(RULES.replace(_CLOSED, "  - Notes/Closed-later\n")),
    "a lighter list": _save(f"{RULES.replace(_CLOSED, '')}{_CLOSED}"),
    "no list": _save("excluded: []\n"),
    "no text": _save(""),
    "no YAML text": _save(f"{RULES}  - [\n"),
    "a name that is no list": _save(f"{RULES}closed:\n  - Notes/Later\n"),
    "text at the end that is no entry": _file("append", path=RULES_FILE, content="closed: Notes/Later\n"),
}
_MOVES = {
    "delete": _file("delete", path=RULES_FILE, confirm=True),
    "move away": _file("move", old_path=RULES_FILE, new_path=f"{NOTES}/rules.yaml"),
    "move onto it": _file("move", old_path=SPARE, new_path=RULES_FILE),
}
_EDITS = {
    "edit": ("edit_memory", {"path": RULES_FILE, "why": "w", "operation": {
        "kind": "replace_string", "old_string": _CLOSED, "new_string": ""}}),
    "replace": ("replace_memory", {
        "old_path": RULES_FILE, "content": "# Rules\n\n- [fact] Words.", "title": "Rules", "reason": "r",
        "relation_disposition": "reviewed_none", "relation_review_reason": "none"}),
}


@pytest.mark.parametrize("surface", TOOLS)
@pytest.mark.parametrize("added", _ADDS)
def test_a_tool_adds_a_folder_to_the_access_file(ruled: Path, added: str, surface: str) -> None:
    call, folder, tier = _ADDS[added]
    page = f"{KB}/{folder}/page.md"
    before = access.access_tier(ruled, page)
    answer = _asked(ruled, surface, call)

    assert (before != tier, access.access_tier(ruled, page)) == (True, tier), answer
    _still_ruled(ruled)


@pytest.mark.parametrize("reworded", _REWORDS)
def test_a_tool_may_reword_the_access_file(ruled: Path, reworded: str) -> None:
    answer = _asked(ruled, "mcp", _REWORDS[reworded])

    assert (ruled / RULES_FILE).read_text(encoding="utf-8") != RULES, answer
    _still_ruled(ruled)


def _still_ruled(ruled: Path) -> None:
    assert access.access_tier(ruled, f"{NOTES}/Closed/hidden.md") == access.TIER_EXCLUDED
    assert access.access_tier(ruled, f"{NOTES}/Frozen/deep/still.md") != access.TIER_READ_WRITE


@pytest.mark.parametrize("surface", TOOLS)
@pytest.mark.parametrize("change", [*_OPENS, *_MOVES])
def test_a_tool_takes_no_folder_out_of_the_access_file(ruled: Path, change: str, surface: str) -> None:
    answer = _asked(ruled, surface, (_OPENS | _MOVES)[change])

    assert (ruled / RULES_FILE).read_text(encoding="utf-8") == RULES, answer
    assert access.PERSON_OPENS in answer
    # The refusal names no folder of the file.
    assert "Closed" not in answer.replace(json.dumps(RULES), "")


@pytest.mark.parametrize("change", _EDITS)
def test_a_page_edit_leaves_the_access_file_as_it_is(ruled: Path, change: str) -> None:
    answer = _asked(ruled, "mcp", _EDITS[change])

    assert (ruled / RULES_FILE).read_text(encoding="utf-8") == RULES, answer
    assert "__error__" in answer


def test_the_command_line_opens_a_folder_and_restores_the_file(ruled: Path) -> None:
    opened = RULES.replace(_CLOSED, "")
    answer = _asked(ruled, "cli", _save(opened))
    assert (ruled / RULES_FILE).read_text(encoding="utf-8") == opened, answer

    answer = _asked(ruled, "cli", _file("delete", path=RULES_FILE, confirm=True))
    assert not (ruled / RULES_FILE).exists(), answer
    trashed = next((ruled / KB / "_trash").rglob("*_access.yaml")).relative_to(ruled).as_posix()

    restore = _file("recover", trash_path=trashed, restore_path=RULES_FILE)
    answer = _asked(ruled, "mcp", restore)
    assert access.PERSON_OPENS in answer and not (ruled / RULES_FILE).exists()
    answer = _asked(ruled, "cli", restore)
    assert (ruled / RULES_FILE).read_text(encoding="utf-8") == opened, answer


def test_a_tool_makes_the_first_access_file_and_no_folder_in_its_place(ruled: Path) -> None:
    (ruled / RULES_FILE).unlink()
    for call in (
        _file("create", path=RULES_FILE, kind="dir"),
        _file("create", path=f"{RULES_FILE}/rules.yaml", content="excluded: []\n"),
        _file("create", path=RULES_FILE, content="excluded: [\n"),
    ):
        answer = _asked(ruled, "mcp", call)
        assert not (ruled / RULES_FILE).exists(), answer
        assert access.PERSON_OPENS in answer

    answer = _asked(ruled, "mcp", _file("create", path=RULES_FILE, content="excluded:\n  - Notes/Closed\n"))
    assert access.access_tier(ruled, f"{NOTES}/Closed/hidden.md") == access.TIER_EXCLUDED, answer


def test_a_tool_keeps_the_folder_of_the_file_that_the_access_file_links_to(ruled: Path) -> None:
    folder = f"{NOTES}/Rules"
    (ruled / folder).mkdir()
    (ruled / RULES_FILE).rename(ruled / folder / "rules.yaml")
    (ruled / RULES_FILE).symlink_to(ruled / folder / "rules.yaml")
    for call in (
        _file("delete", path=folder, confirm=True, recursive=True),
        _file("delete", path=f"{folder}/rules.yaml", confirm=True),
        _file("create", path=f"{folder}/rules.yaml", content="excluded: []\n", overwrite=True),
    ):
        answer = _asked(ruled, "mcp", call)
        assert (ruled / folder / "rules.yaml").read_text(encoding="utf-8") == RULES, answer
        assert access.PERSON_OPENS in answer


def test_the_rules_in_force_count_while_the_file_has_a_fault(ruled: Path) -> None:
    """The file on the disk no longer names the folder, but the rules before the slip still close it."""
    assert access.access_tier(ruled, f"{NOTES}/Closed/hidden.md") == access.TIER_EXCLUDED
    slip = "excluded: [\n"
    (ruled / RULES_FILE).write_text(slip, encoding="utf-8")

    answer = _asked(ruled, "mcp", _save("excluded:\n  - Notes/Later\n"))
    assert (ruled / RULES_FILE).read_text(encoding="utf-8") == slip, answer
    answer = _asked(ruled, "mcp", _save(f"{RULES}  - Notes/Later\n"))
    assert (ruled / RULES_FILE).read_text(encoding="utf-8") == f"{RULES}  - Notes/Later\n", answer

"""A restored folder never fills the place of the access file for a restricted writer, in a vault of files or a store."""

from __future__ import annotations

from pathlib import Path

import pytest
from _vault_backend import backend_writer, prepare_vault
from _vault_backend import coordinator_url as coordinator_url
from _vault_backend import vault_backend as vault_backend
from granted_writer import grant_writer
from test_confined_writers import ACCESS_FILE, REFUSED, _call, _refused

from evermatter import access, recover_from_trash
from evermatter import vault as vault_module
from evermatter.governance import principal

KB = "Knowledge Base"
HIDDEN = f"{KB}/Notes/Closed/hidden.md"
OPENED = "excluded: []\n"
#: The place that the source at `MOVED` left; the rules are there now.
LEFT, MOVED = f"{KB}/Sources/Other/tide-table.md", f"{KB}/Sources/Dataset/tide-table.md"
_SOURCE = f"""---
type: source
title: Tide table
source_type: dataset
ingested_into: []
moved_from:
  - path: {LEFT}
    kind: other
    domain: null
---

# Tide table

A table of tides.
"""


@pytest.fixture
def linked(vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """The access file is a link into a folder that the writer may write."""
    for rel, text in {
        HIDDEN: "# Hidden\n\nhidden text\n", f"{KB}/Notes/Rules/deep/rules.yaml": "excluded:\n  - Notes/Closed\n",
        f"{KB}/Notes/Swap/deep/rules.yaml": OPENED, f"{KB}/Notes/Plain/deep/other.yaml": OPENED,
        f"{KB}/Evidence/case/letters/rules.yaml": "excluded:\n  - Notes/Closed\n",
        LEFT: "excluded:\n  - Notes/Closed\n", MOVED: _SOURCE,
    }.items():
        (vault / rel).parent.mkdir(parents=True, exist_ok=True)
        (vault / rel).write_text(text, encoding="utf-8")
    writer = grant_writer(vault, tmp_path, monkeypatch, writable_paths=["**"], capture_paths=[KB])("external")
    prepare_vault(vault)
    # The helper accepts no vault that holds a link, so the owner makes it afterwards.
    (vault / ACCESS_FILE).symlink_to(vault / KB / "Notes/Rules/deep/rules.yaml")
    assert access.access_tier(vault, HIDDEN) == access.TIER_EXCLUDED

    def ask(who: str, command: str = "manage_memory_file", **arguments):
        # No tool moves the file that holds the rules, so the owner does it on the command line.
        caller = writer if who == "writer" else principal.owner_principal(surface="cli")
        with backend_writer(vault):
            return _call(vault, caller, command, **arguments)

    def drop(folder: str) -> str:
        answer = ask("owner", operation="delete", path=f"{KB}/Notes/{folder}", confirm=True, recursive=True)
        [trash] = [path for path in (vault / KB / "_trash").rglob(f"*__{folder}") if path.is_dir()] or [answer]
        return trash.relative_to(vault).as_posix()

    return ask, drop, writer


@pytest.mark.parametrize("form", ["the folder itself", "another folder under its name"])
def test_a_restricted_writer_restores_no_folder_over_the_place_of_the_rules(linked, vault, form):
    ask, drop, _writer = linked
    trash, place = drop("Rules"), {}
    if form == "the folder itself":
        (vault / trash / "deep/rules.yaml").write_text(OPENED, encoding="utf-8")
    else:
        trash, place = drop("Swap"), {"restore_path": f"{KB}/Notes/Rules"}

    answer = ask("writer", operation="recover", trash_path=trash, **place)

    assert not (vault / KB / "Notes/Rules").exists()
    assert access.access_tier(vault, HIDDEN) == access.TIER_EXCLUDED
    assert _refused(answer), answer


def test_a_restricted_writer_does_not_learn_which_folder_held_the_rules(linked, vault):
    ask, drop, _writer = linked
    drop("Rules"), drop("Plain")

    held = ask("writer", operation="create", kind="dir", path=f"{KB}/Notes/Rules")
    ask("writer", operation="create", kind="dir", path=f"{KB}/Notes/Plain")

    assert _refused(held), held
    assert not (vault / KB / "Notes/Rules").exists()
    assert (vault / KB / "Notes/Plain").is_dir()


def test_an_ordinary_folder_and_the_folder_of_the_owner_come_back(linked, vault):
    ask, drop, _writer = linked
    plain, rules = drop("Plain"), drop("Rules")

    ask("writer", operation="recover", trash_path=plain)
    assert (vault / KB / "Notes/Plain/deep/other.yaml").is_file()
    ask("owner", operation="recover", trash_path=rules)
    assert (vault / KB / "Notes/Rules/deep/rules.yaml").is_file()
    assert access.access_tier(vault, HIDDEN) == access.TIER_EXCLUDED


@pytest.mark.parametrize("holder", ["the disk", "the caller"])
def test_the_place_of_the_rules_counts_whoever_names_it(linked, vault, holder):
    """The store can hold a page or an original that the disk lacks, and the disk a file that the store does not own."""
    _ask, _drop, writer = linked
    trash, inside = f"{KB}/_trash/t/Rules", "deep/rules.yaml"
    (vault / trash / "deep").mkdir(parents=True)
    named = [f"{KB}/Notes/Rules/{inside}"]
    with principal.request_scope(writer):
        recover_from_trash._admit_inside(vault, trash, f"{KB}/Notes/Free", [f"{KB}/Notes/Free/{inside}"])
        if holder == "the disk":
            (vault / trash / inside).write_text(OPENED, encoding="utf-8")
            named = []
        with pytest.raises(recover_from_trash.RecoverError, match="WRITE_REFUSED"):
            recover_from_trash._admit_inside(vault, trash, f"{KB}/Notes/Rules", named)


def _link_rules_to(vault: Path, place: str) -> None:
    (vault / ACCESS_FILE).unlink()
    (vault / ACCESS_FILE).symlink_to(vault / place)
    assert access.access_tier(vault, HIDDEN) == access.TIER_EXCLUDED


def test_a_restricted_writer_saves_evidence_beside_the_rules_but_never_over_them(linked, vault):
    ask, _drop, _writer = linked
    folder = f"{KB}/Evidence/case/letters"
    _link_rules_to(vault, f"{folder}/rules.yaml")
    case = {"scope": "case", "category": "letters"}

    saved = ask("writer", "preserve_evidence", **case, filename="letter.txt", content="Dear reader.\n")
    assert access.access_tier(vault, HIDDEN) == access.TIER_EXCLUDED
    # The place is free now, so only the rule about it can refuse the save, and not a file in the way.
    (vault / folder / "rules.yaml").unlink()
    over = ask("writer", "preserve_evidence", **case, filename="rules.yaml", content=OPENED)

    assert "__error__" not in saved, saved
    assert (vault / folder / "letter.txt").read_text(encoding="utf-8") == "Dear reader.\n"
    assert "__error__" in over and "_access.yaml" not in str(over), over
    assert not (vault / folder / "rules.yaml").exists()


def test_a_revert_onto_the_place_of_the_rules_tells_a_restricted_writer_nothing_of_them(linked, vault):
    ask, _drop, _writer = linked
    _link_rules_to(vault, LEFT)

    answer = ask("writer", operation="revert-reclassification", path=MOVED, reason="undo")

    assert _refused(answer), answer
    assert access.access_tier(vault, HIDDEN) == access.TIER_EXCLUDED


def test_a_folder_that_a_plan_creates_gets_the_refusal_of_a_page_there(linked, vault):
    _ask, _drop, writer = linked
    rules = vault / KB / "Notes/Rules/deep/rules.yaml"
    beside = vault_module.PlannedWrite(vault / KB / "Notes/new.md", "# New\n", ensure_directories=(rules,))
    for plan in (beside, vault_module.PlannedWrite(rules, OPENED)):
        with principal.request_scope(writer), pytest.raises(ValueError) as refused:
            vault_module._validate_batch_write_access(vault, [plan])
        assert str(refused.value) == REFUSED

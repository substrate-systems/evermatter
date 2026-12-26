"""A restored folder never fills the place of the access file for a restricted writer, in a vault of files or a store."""

from __future__ import annotations

from pathlib import Path

import pytest
from _vault_backend import backend_writer, prepare_vault
from _vault_backend import coordinator_url as coordinator_url
from _vault_backend import vault_backend as vault_backend
from granted_writer import grant_writer
from test_confined_writers import ACCESS_FILE, _call, _refused

from evermatter import access
from evermatter.governance import principal

KB = "Knowledge Base"
HIDDEN = f"{KB}/Notes/Closed/hidden.md"
OPENED = "excluded: []\n"


@pytest.fixture
def linked(vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """The access file is a link into a folder that the writer may write."""
    for rel, text in {
        HIDDEN: "# Hidden\n\nhidden text\n", f"{KB}/Notes/Rules/deep/rules.yaml": "excluded:\n  - Notes/Closed\n",
        f"{KB}/Notes/Swap/deep/rules.yaml": OPENED, f"{KB}/Notes/Plain/deep/other.yaml": OPENED,
    }.items():
        (vault / rel).parent.mkdir(parents=True, exist_ok=True)
        (vault / rel).write_text(text, encoding="utf-8")
    writer = grant_writer(vault, tmp_path, monkeypatch, writable_paths=["**"], capture_paths=[KB])("external")
    prepare_vault(vault)
    # The helper accepts no vault that holds a link, so the owner makes it afterwards.
    (vault / ACCESS_FILE).symlink_to(vault / KB / "Notes/Rules/deep/rules.yaml")
    assert access.access_tier(vault, HIDDEN) == access.TIER_EXCLUDED

    def ask(who: str, **arguments):
        # No tool moves the file that holds the rules, so the owner does it on the command line.
        caller = writer if who == "writer" else principal.owner_principal(surface="cli")
        with backend_writer(vault):
            return _call(vault, caller, "manage_memory_file", **arguments)

    def drop(folder: str) -> str:
        answer = ask("owner", operation="delete", path=f"{KB}/Notes/{folder}", confirm=True, recursive=True)
        [trash] = [path for path in (vault / KB / "_trash").rglob(f"*__{folder}") if path.is_dir()] or [answer]
        return trash.relative_to(vault).as_posix()

    return ask, drop


@pytest.mark.parametrize("form", ["the folder itself", "another folder under its name"])
def test_a_restricted_writer_restores_no_folder_over_the_place_of_the_rules(linked, vault, form):
    ask, drop = linked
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
    ask, drop = linked
    drop("Rules"), drop("Plain")

    held = ask("writer", operation="create", kind="dir", path=f"{KB}/Notes/Rules")
    ask("writer", operation="create", kind="dir", path=f"{KB}/Notes/Plain")

    assert _refused(held), held
    assert not (vault / KB / "Notes/Rules").exists()
    assert (vault / KB / "Notes/Plain").is_dir()


def test_an_ordinary_folder_and_the_folder_of_the_owner_come_back(linked, vault):
    ask, drop = linked
    plain, rules = drop("Plain"), drop("Rules")

    ask("writer", operation="recover", trash_path=plain)
    assert (vault / KB / "Notes/Plain/deep/other.yaml").is_file()
    ask("owner", operation="recover", trash_path=rules)
    assert (vault / KB / "Notes/Rules/deep/rules.yaml").is_file()
    assert access.access_tier(vault, HIDDEN) == access.TIER_EXCLUDED

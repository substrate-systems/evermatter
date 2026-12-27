"""A write is never led into a folder that its caller may not see, and no answer names that folder.

A new path takes the spelling of a folder that is already there: `Garden-Beds/x.md` lands in `garden_beds/`. For a
restricted caller a hidden folder counts as missing, so the answer is the one that a vault without it gives. The owner's
write beside a closed folder is refused: saved in an open folder, the text would be there for everybody to read.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import pytest
from _vault_backend import backend_writer
from _vault_backend import coordinator_url as coordinator_url
from _vault_backend import vault_backend as vault_backend
from test_derived_identifier_egress import KB, NOTES, _materialize, _page, _reset, _writer
from test_derived_identifier_egress import granted_writer as granted_writer

from evermatter import project_keys
from evermatter import vault as vault_module
from evermatter.create_directory import create_directory
from evermatter.create_file import create_file
from evermatter.governance.principal import owner_principal, request_scope
from evermatter.move_file import move_file
from evermatter.preserve import preserve

CLOSED, ASKED = "garden_beds", "Garden-Beds"
TEXT = "---\ntype: note\n---\n\nA page.\n"
GUEST = "external"
#: The guest is a client that may write the whole knowledge base but the hidden folders.
pytestmark = pytest.mark.usefixtures("granted_writer")


def _vault(root: Path, way: str, *, closed: str | None, below: str = "") -> Path:
    """The vault. `below` is added to each closed path, so that a rule can name the files of a folder and not the folder."""
    pages = {f"{NOTES}/open.md": _page("Open", "An open page."), f"{NOTES}/Shed/tools.md": _page("Tools", "A rake.")}
    if closed:
        pages |= {f"{NOTES}/{closed}/plan.md": _page("Plan", "Closed."), f"{KB}/Evidence/{closed}/shared/old.md": _page("Old", "Closed.")}
    if way == "excluded":
        pages[f"{KB}/_access.yaml"] = (
            f"excluded:\n  - Notes/{closed or CLOSED}{below and '/plan.md'}\n  - Evidence/{closed or CLOSED}{below and '/shared/old.md'}\n")
    scope = f"Notes/{closed or CLOSED}{below or '/**'},Evidence/{closed or CLOSED}{below and '/shared/old.md' or '/**'}" if way == "rule" else "Notes/Nowhere/**"
    return _materialize(root / "vault", pages, GUEST, scope)


WRITES: dict[str, Callable[[Path], object]] = {
    "create-taken": lambda vault: create_file(vault, path=f"{NOTES}/{ASKED}/plan.md", content=TEXT).path,
    "create-free": lambda vault: create_file(vault, path=f"{NOTES}/{ASKED}/new.md", content=TEXT).path,
    "move": lambda vault: move_file(vault, old_path=f"{NOTES}/open.md", new_path=f"{NOTES}/{ASKED}/plan.md").new_path,
    "folder": lambda vault: create_directory(vault, path=f"{NOTES}/{ASKED}/inner").path,
    "preserve": lambda vault: preserve(vault, scope=ASKED, category="shared", filename="old.txt", content="A rake.").path,
}


def _answer(vault: Path, who: object, write: Callable[[Path], object]) -> str:
    _reset()
    with backend_writer(vault), request_scope(who):
        try:
            return json.dumps(write(vault), default=str)
        except Exception as error:  # noqa: BLE001 - the refusal is part of the answer
            return f"{type(error).__name__}: {getattr(error, 'code', '')} {getattr(error, 'reason', error)}"


@pytest.mark.parametrize("write", list(WRITES))
@pytest.mark.parametrize("below", ["", "/plan.md"], ids=["folder", "its-only-file"])
@pytest.mark.parametrize("way", ["rule", "excluded"])
def test_a_write_beside_a_hidden_folder_answers_as_if_the_folder_were_missing(way, below, write, tmp_path) -> None:
    """A folder that holds only hidden files is in no listing, so it is hidden as one that the rules name."""
    caller = _writer(GUEST)
    with_it, without = (
        _vault(tmp_path / name, way, closed=closed, below=below) for name, closed in (("with", CLOSED), ("without", None)))
    before = sorted(path.name for path in (with_it / NOTES / CLOSED).iterdir())
    assert (told := _answer(with_it, caller, WRITES[write])) == _answer(without, caller, WRITES[write])
    assert CLOSED not in told and ASKED in told and "WRITE_REFUSED" not in told
    assert sorted(path.name for path in (with_it / NOTES / CLOSED).iterdir()) == before


@pytest.mark.parametrize("closed", [CLOSED, "GARDEN-BEDS"])
@pytest.mark.parametrize("write", list(WRITES))
def test_the_owner_saves_nothing_in_an_open_folder_beside_a_closed_one(write, closed, tmp_path) -> None:
    vault = _vault(tmp_path, "excluded", closed=closed)
    before = sorted(path.relative_to(vault).as_posix() for path in (vault / KB).rglob("*") if ".git" not in path.parts)
    told = _answer(vault, owner_principal(surface="library"), WRITES[write])
    assert "READONLY_PROTECTED" in told and closed not in told, told
    assert sorted(path.relative_to(vault).as_posix() for path in (vault / KB).rglob("*") if ".git" not in path.parts) == before


@pytest.mark.parametrize("way, who", [("rule", GUEST), ("excluded", GUEST), ("excluded", None)])
def test_a_hidden_folder_in_another_letter_case_is_neither_used_nor_named(way, who, tmp_path) -> None:
    caller = owner_principal(surface="library") if who is None else _writer(who)
    vault = _vault(tmp_path, way, closed="Orchard")
    for write in (
        lambda root: create_file(root, path=f"{NOTES}/orchard/plan.md", content=TEXT).path,
        lambda root: create_directory(root, path=f"{NOTES}/orchard/inner").path,
        lambda root: move_file(root, old_path=f"{NOTES}/open.md", new_path=f"{NOTES}/orchard/new.md").new_path,
        lambda root: create_file(root, path=f"{NOTES}/orchard/plan.md", content=TEXT, validate_only=True).path,
    ):
        assert "Orchard" not in _answer(vault, caller, write)
    assert [path.name for path in (vault / NOTES / "Orchard").iterdir()] == ["plan.md"]


@pytest.mark.parametrize("way, who", [("rule", GUEST), ("excluded", GUEST), ("excluded", None)])
def test_no_advice_names_a_hidden_folder_and_no_guest_gets_it_for_a_project(way, who, tmp_path) -> None:
    caller = owner_principal(surface="library") if who is None else _writer(who)
    vault = _vault(tmp_path, way, closed=CLOSED)
    (vault / NOTES / ASKED).mkdir()
    with request_scope(caller):
        assert not vault_module.folder_split_warnings(vault, vault / NOTES / ASKED)
        # The folder of a new project is a place to write in, so for the owner a closed one still counts.
        assert (CLOSED in project_keys.child_folder_names(vault, vault / NOTES, [ASKED])) is (who is None)


def test_the_refusal_of_a_project_folder_names_no_closed_folder(tmp_path) -> None:
    vault = _vault(tmp_path, "excluded", closed=CLOSED)
    closed = project_keys.project_folder_parent(vault) / CLOSED
    closed.mkdir(parents=True)
    rules = vault / KB / "_access.yaml"
    rules.write_text(rules.read_text(encoding="utf-8") + f"  - {closed.relative_to(vault / KB).as_posix()}\n", encoding="utf-8")
    with request_scope(owner_principal(surface="library")):
        with pytest.raises(ValueError) as refused:
            project_keys.plan_project_keys(vault, ["beds"], folders={"beds": ASKED})
        with backend_writer(vault), pytest.raises(ValueError) as written:
            vault_module.batch_atomic_write(
                [vault_module.PlannedWrite(vault / NOTES / CLOSED / "new.md", TEXT)], vault_root=vault)
    assert "choose another name" in str(refused.value) and "excluded" in str(written.value)
    assert CLOSED not in f"{refused.value} {written.value}"


def test_a_caller_who_sees_the_folder_still_lands_in_it(tmp_path) -> None:
    vault = _vault(tmp_path, "rule", closed=CLOSED)
    with request_scope(owner_principal(surface="library")):
        assert vault_module.respell_new_path(vault, f"{NOTES}/{ASKED}/new.md") == f"{NOTES}/{CLOSED}/new.md"
    with request_scope(_writer(GUEST)):
        assert vault_module.respell_new_path(vault, f"{NOTES}/shed/new.md") == f"{NOTES}/Shed/new.md"

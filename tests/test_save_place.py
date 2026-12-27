"""The files of a save get their names from Python, all of them or with a word on what stands, and go when it has no commit.

The engine's part of the exchange has its proof in ``native/test_save_original.py``. Here a file is staged as the engine
does it, and the question is the engine's.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import time
from functools import partial
from pathlib import Path
from typing import Any

import pytest

from evermatter import (
    _held_fs_posix,
    held_fs,
    request_budget,
    save_audit,
    save_place,
    save_protocol,
    save_settle,
    upload_stage,
)
from evermatter.collection_store import connection

T = save_protocol.new_token()
TEXT = b"Kelp was counted along the breakwater.\r\n\n"


class Vault:
    """A vault with an empty store, and the journal of a save that has files."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.made: list[Any] = []
        self.lines: list[dict[str, Any]] = [{"token": T, "command": "save_evidence", "args": {}}]
        self.stage = upload_stage.stage_root(root)
        self.stage.mkdir(parents=True, mode=0o700)
        self.store = sqlite3.connect(":memory:")
        self.store.execute("CREATE TABLE store_binaries(path TEXT)")

    def move(self, to: str, text: bytes = TEXT, **changes: Any) -> dict[str, Any]:
        """Stage ``text`` as the engine does, with its line in the journal, and name it for ``to``."""
        part = self.stage / f"{len(self.lines):032x}.part"
        part.write_bytes(text)
        part.chmod(0o600)
        sha256 = hashlib.sha256(text).hexdigest()
        self.lines.append({"original": to, "sha256": sha256, "inode": part.stat().st_ino})
        return {"from": {"staged": part.name}, "to": to, "sha256": sha256,
                "witness": list(held_fs.stat_witness(part.stat())), "over": None, **changes}

    def place(self, *moves: Any, seconds: float = 60.0) -> tuple[str, str | None]:
        return save_place.place(self.root, self.made, list(moves), time.monotonic() + seconds)

    def cancel(self) -> None:
        """What the transaction that cancels the token does with the files."""
        journal = connection.store_path(self.root).with_name(save_audit.JOURNAL_DIRNAME) / f"{T}.jsonl"
        journal.parent.mkdir(parents=True, exist_ok=True)
        journal.write_text("".join(json.dumps(line) + "\n" for line in self.lines), encoding="utf-8")
        save_settle._take_back(self.root, self.store, T, self.made)

    def seen(self) -> dict[str, bytes | None]:
        """Every file and folder outside the stage, a folder as None."""
        found = (path for path in self.root.rglob("*") if self.stage not in (path, *path.parents) and path not in self.stage.parents)
        return {path.relative_to(self.root).as_posix(): None if path.is_dir() else path.read_bytes() for path in found}


@pytest.fixture
def vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Vault:
    monkeypatch.setattr(connection, "store_path", lambda _root: tmp_path / "state" / "store.sqlite")
    held = Vault(tmp_path / "vault")
    # Asked once for each folder and kept, so that a test may put its own calls in the place of the system's.
    assert held_fs.probe(held.root).no_replace_rename
    return held


def test_files_are_placed_as_python_leaves_them_and_go_with_their_folders(vault: Vault) -> None:
    """Catches a file that others may read, and a folder or a file of a save that was not made."""
    (vault.root / "Evidence").mkdir()
    pier = vault.move("Evidence/Pier/logs/Tide.txt")
    assert vault.place(pier, vault.move("Lamp.txt", b"wicks\n")) == ("all", None)
    file = vault.root / "Evidence/Pier/logs/Tide.txt"
    assert (file.read_bytes(), file.stat().st_ino) == (TEXT, pier["witness"][1])
    assert (file.stat().st_mode & 0o777, file.parent.stat().st_mode & 0o777) == (0o600, 0o700)
    assert list(vault.stage.iterdir()) == []
    vault.cancel()
    assert vault.seen() == {"Evidence": None}


def test_the_second_of_two_files_that_cannot_be_placed_says_that_the_first_stands(vault: Vault) -> None:
    """Catches the answer that nothing stands: the engine would call the save refused, and the first file would stay."""
    (vault.root / "Lamp.txt").write_bytes(b"mine")
    assert vault.place(vault.move("Pier/Tide.txt"), vault.move("Lamp.txt")) == ("some", "conflict")
    assert vault.seen() == {"Lamp.txt": b"mine", "Pier": None, "Pier/Tide.txt": TEXT}
    vault.cancel()
    assert vault.seen() == {"Lamp.txt": b"mine"}


@pytest.mark.parametrize(("held", "to", "refused"), [
    ("Tide.txt", "Tide.txt", "conflict"),
    ("LOG.txt", "Log.txt", "case_twin"),
    ("Cafe\u0301.txt", "Caf\u00e9.txt", "case_twin"),
    ("pier/note.txt", "Pier/new/Tide.txt", "case_twin"),
])
def test_a_name_that_is_taken_or_differs_only_in_its_letters_is_refused_and_left(
    vault: Vault, held: str, to: str, refused: str,
) -> None:
    """Catches a person's file that is written over, and two names that other machines take for one."""
    (vault.root / held).parent.mkdir(exist_ok=True)
    (vault.root / held).write_bytes(b"mine")
    before = vault.seen()
    assert vault.place(vault.move(to)) == ("none", refused)
    vault.cancel()
    assert vault.seen() == before


def test_a_link_in_the_path_is_not_followed(vault: Vault, tmp_path: Path) -> None:
    """Catches a file that is placed outside the vault, and one that is removed there."""
    outside = tmp_path / "outside"
    outside.mkdir()
    (vault.root / "Pier").symlink_to(outside)
    move = vault.move("Pier/Tide.txt")
    assert vault.place(move) == ("none", "store_error")
    assert list(outside.iterdir()) == []
    (vault.stage / move["from"]["staged"]).rename(outside / "Tide.txt")
    vault.cancel()
    assert (outside / "Tide.txt").read_bytes() == TEXT


def test_a_part_that_changed_after_the_engine_read_it_is_not_placed(vault: Vault) -> None:
    """Catches a hash in the store that the file does not have."""
    move = vault.move("Tide.txt")
    with (vault.stage / move["from"]["staged"]).open("ab") as part:
        part.write(b"?")
    assert vault.place(move) == ("none", "conflict")
    gone = vault.move("Lamp.txt")
    (vault.stage / gone["from"]["staged"]).unlink()
    assert vault.place(gone) == ("none", "conflict"), "an engine that gave up takes its parts with it"
    assert vault.seen() == {}


def test_no_file_is_placed_after_the_time_of_the_engine(vault: Vault, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a file that appears while the store is free again, where another writer may have a file of that name."""
    assert vault.place(vault.move("Tide.txt"), seconds=0) == ("none", "deadline")
    place = save_place._place
    clock = [time.monotonic()]

    def slowly(*arguments: Any) -> None:
        place(*arguments)
        clock[0] += 100

    monkeypatch.setattr(save_place, "_place", slowly)
    monkeypatch.setattr(save_place, "time", type("Clock", (), {"monotonic": staticmethod(lambda: clock[0])}))
    until = clock[0] + 60
    assert save_place.place(vault.root, vault.made, [vault.move("Tide.txt"), vault.move("Lamp.txt")], until) == ("some", "deadline")
    assert vault.seen() == {"Tide.txt": TEXT}


@pytest.mark.parametrize("change", [
    {"over": "0" * 64}, {"from": {"vault": "Pier/Old tide.txt"}, "witness": None},
])
def test_a_move_that_no_save_needs_yet_is_refused_by_name(vault: Vault, change: dict[str, Any]) -> None:
    """Catches a move that an engine asks for and Python makes as if it were another one."""
    first = vault.move("Lamp.txt")
    assert vault.place(first, {**vault.move("Tide.txt"), **change}) == ("none", "args_unported")
    assert vault.seen() == {}


@pytest.mark.parametrize("change", [
    {"to": "../Tide.txt"}, {"to": "/Tide.txt"}, {"to": "Pier//Tide.txt"}, {"to": ""}, {"to": None}, {"sha256": "0"},
    {"from": {"staged": "Tide.txt"}}, {"from": {"staged": "../" + "0" * 32 + ".part"}}, {"from": {}}, {"from": "Tide.txt"},
    {"from": {"staged": "0" * 32 + ".lock"}}, {"from": {"vault": "../Tide.txt"}, "witness": None},
    {"witness": None}, {"witness": [1, 2, 3, 4]}, {"over": "none"}, {"more": 1},
])
def test_a_move_of_another_form_moves_nothing(vault: Vault, change: dict[str, Any]) -> None:
    first = vault.move("Lamp.txt")
    assert vault.place(first, {**vault.move("Tide.txt"), **change}) == ("none", "bad_frame")
    assert vault.seen() == {}


@pytest.mark.parametrize("theirs", [b"mine", TEXT])
def test_a_file_that_another_writer_put_under_the_name_stays(vault: Vault, theirs: bytes) -> None:
    """Catches a file of a person that goes with a save that was not made, one with the very same bytes too."""
    assert vault.place(vault.move("Tide.txt")) == ("all", None)
    other = vault.root / "other.txt"
    other.write_bytes(theirs)
    os.replace(other, vault.root / "Tide.txt")
    vault.cancel()
    assert vault.seen() == {"Tide.txt": theirs}


def test_a_file_that_a_row_names_or_that_someone_wrote_in_stays(vault: Vault) -> None:
    """Catches a file that is gone from under the save that has it since, and an edit that is lost."""
    assert vault.place(vault.move("Tide.txt"), vault.move("Lamp.txt"), vault.move("Rope.txt")) == ("all", None)
    vault.store.execute("INSERT INTO store_binaries VALUES ('Tide.txt')")
    with (vault.root / "Lamp.txt").open("ab") as file:
        file.write(b"wicks\n")
    vault.cancel()
    assert vault.seen() == {"Tide.txt": TEXT, "Lamp.txt": TEXT + b"wicks\n"}


def _first(monkeypatch: pytest.MonkeyPatch, act: Any) -> None:
    """``act`` runs directly before the next call that takes a name away, after everything that was looked at before it."""
    calls = {name: getattr(_held_fs_posix, name) for name in ("_rename_noreplace", "_unlink")}

    def meanwhile(name: str) -> Any:
        def call(*arguments: Any, **options: Any) -> Any:
            for other, usual in calls.items():
                monkeypatch.setattr(_held_fs_posix, other, usual)
            act()
            return calls[name](*arguments, **options)
        return call

    for name in calls:
        monkeypatch.setattr(_held_fs_posix, name, meanwhile(name))


@pytest.mark.parametrize("theirs", ["an edit", "another file", "an edit and a new file"])
def test_what_someone_writes_while_the_file_is_taken_back_stays(
    vault: Vault, monkeypatch: pytest.MonkeyPatch, theirs: str,
) -> None:
    """Only the save's own bytes are taken back. What a person wrote meanwhile stays."""
    assert vault.place(vault.move("Tide.txt")) == ("all", None)
    file, other = vault.root / "Tide.txt", vault.root / "other.txt"
    other.write_bytes(b"mine")

    def act() -> None:
        if theirs == "another file":
            os.replace(other, file)
            return
        file.write_bytes(b"edited")
        if theirs == "an edit and a new file":
            _first(monkeypatch, lambda: os.replace(other, file))

    _first(monkeypatch, act)
    vault.cancel()
    assert vault.seen()["Tide.txt"] == (b"edited" if theirs == "an edit" else b"mine")
    left = [part.read_bytes() for part in vault.stage.iterdir()]
    assert left == ([b"edited"] if theirs == "an edit and a new file" else []), "a name that is taken again keeps both"


@pytest.mark.parametrize("theirs", ["edited", "removed", "replaced", "linked"])
def test_a_first_file_that_changes_while_the_second_gets_its_name_is_said(
    vault: Vault, monkeypatch: pytest.MonkeyPatch, theirs: str,
) -> None:
    """A save stands only when each of its files is still the one that was hashed."""
    file, other = vault.root / "Tide.txt", vault.root / "other.txt"
    other.write_bytes(b"mine")
    act = {"edited": lambda: file.write_bytes(b"mine"), "removed": file.unlink,
           "replaced": lambda: os.replace(other, file), "linked": lambda: os.link(file, vault.root / "second.txt")}[theirs]
    moves = [vault.move("Tide.txt"), vault.move("Lamp.txt", b"wicks\n")]
    _first(monkeypatch, lambda: _first(monkeypatch, act))
    assert vault.place(*moves) == ("some", "store_error" if theirs == "removed" else "conflict")
    vault.cancel()
    seen = vault.seen()
    assert "Lamp.txt" not in seen
    assert seen.get("Tide.txt") == (b"mine" if theirs in ("edited", "replaced") else None)


def test_a_name_in_other_letters_that_comes_with_the_file_is_said(vault: Vault, monkeypatch: pytest.MonkeyPatch) -> None:
    """The names are read again after the file has its own, for some machines take two such names for one."""
    move = vault.move("Log.txt")
    _first(monkeypatch, lambda: (vault.root / "LOG.txt").write_bytes(b"mine"))
    assert vault.place(move) == ("some", "case_twin")
    vault.cancel()
    assert vault.seen() == {"LOG.txt": b"mine"}


@pytest.mark.parametrize(("stands", "decided", "answer"), [
    ("a policy", "a policy", (True, "all", None)),
    ("a policy", None, (True, "all", None)),
    ("another policy", "a policy", (True, "none", "conflict")),
    (None, "a policy", (True, "none", "conflict")),
    (OSError("the lease went to another machine"), "a policy", (False, "none", None)),
])
def test_no_file_is_placed_under_another_policy_or_without_the_lease(
    vault: Vault, stands: Any, decided: str | None, answer: tuple[bool, str, str | None],
) -> None:
    """Catches a file that is visible in the vault although the save may not be made any more."""
    def confirm(fencing_token: int) -> str | None:
        assert (fencing_token, vault.seen()) == (7, {}), "the save is confirmed before its files are placed"
        if isinstance(stands, Exception):
            raise stands
        return stands

    question = {"op": "confirm", "id": "s1", "token": T, "fencing_token": 7, "governance": decided, "within_ms": 60_000,
                "moves": [vault.move("Tide.txt")]}
    said = save_protocol._confirmed(question, confirm, partial(save_place.place, vault.root, vault.made))
    assert (said["holds"], said["placed"], said["refused"]) == answer
    assert vault.seen() == ({"Tide.txt": TEXT} if answer[1] == "all" else {})


def _once(vault: Vault, monkeypatch: pytest.MonkeyPatch, name: str, *, after: bool = False, spared: int = 0) -> None:
    """The vault's next call of the held filesystem's ``name`` fails as an overloaded machine lets it fail, with its work
    done where ``after`` says so. The first ``spared`` calls are not counted."""
    with held_fs.acquire(vault.root).require() as filesystem:
        kind = type(filesystem)
    right, calls = getattr(kind, name), []

    def failing(*arguments: Any, **options: Any) -> Any:
        calls.append(name)
        if len(calls) <= spared:
            return right(*arguments, **options)
        monkeypatch.setattr(kind, name, right)
        if after:
            right(*arguments, **options).require()
        return held_fs.HeldResult(error=held_fs.HeldFsError("IO_REFUSED", "invented"))

    monkeypatch.setattr(kind, name, failing)


@pytest.mark.parametrize(("name", "spared"), [("parent", 0), ("parent", 1), ("file", 0)], ids=["stage", "folder", "file"])
def test_a_file_that_cannot_be_opened_now_is_taken_back_later(
    vault: Vault, monkeypatch: pytest.MonkeyPatch, name: str, spared: int,
) -> None:
    """Catches a token that is cancelled while its file stays, which then has the name that the person's retry wants."""
    assert vault.place(vault.move("Pier/Tide.txt")) == ("all", None)
    _once(vault, monkeypatch, name, spared=spared)
    with pytest.raises(held_fs.HeldFsError):
        vault.cancel()
    assert vault.seen() == {"Pier": None, "Pier/Tide.txt": TEXT}
    vault.cancel()
    assert vault.seen() == {}


@pytest.mark.parametrize("path", ["t" * 300, "p" * 300 + "/Tide.txt"], ids=["file", "folder"])
def test_a_name_that_is_too_long_for_the_disk_does_not_keep_the_token_open(vault: Vault, path: str) -> None:
    """Catches a save that can never be settled: its file was never placed, and looking for it fails each time."""
    assert vault.place(vault.move("Tide.txt"), vault.move(path))[0] == "some"
    vault.cancel()
    assert vault.seen() == {}


@pytest.mark.parametrize("error", [OSError("invented"), request_budget.ReadBudgetExhausted("invented")])
def test_an_error_after_the_file_has_its_name_says_that_something_stands(
    vault: Vault, monkeypatch: pytest.MonkeyPatch, error: BaseException,
) -> None:
    """Catches the word that nothing stands, after which the engine drops the journal that names the file."""
    place = save_place._place

    def failing(*arguments: Any) -> None:
        place(*arguments)
        raise error

    monkeypatch.setattr(save_place, "_place", failing)
    assert vault.place(vault.move("Tide.txt")) == ("some", "store_error")
    vault.cancel()
    assert vault.seen() == {}


def test_a_file_whose_folder_could_not_be_synced_stands(vault: Vault, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a rename that was made and is told as one that was not."""
    _once(vault, monkeypatch, "rename", after=True)
    assert vault.place(vault.move("Tide.txt")) == ("some", "store_error")
    assert vault.seen() == {"Tide.txt": TEXT}


def test_a_folder_that_was_made_for_a_file_that_was_not_placed_goes(vault: Vault) -> None:
    """Catches an empty folder that stays because the engine was told that nothing stands."""
    move = vault.move("Pier/logs/Tide.txt")
    (vault.stage / move["from"]["staged"]).unlink()
    assert vault.place(move) == ("some", "conflict")
    assert vault.seen() == {"Pier": None, "Pier/logs": None}
    vault.cancel()
    assert vault.seen() == {}


def test_a_part_with_a_second_name_is_not_placed(vault: Vault, tmp_path: Path) -> None:
    """Catches a file of the vault whose bytes change with a file elsewhere."""
    move = vault.move("Tide.txt")
    part = vault.stage / move["from"]["staged"]
    os.link(part, tmp_path / "second.txt")
    assert vault.place({**move, "witness": list(held_fs.stat_witness(part.stat()))}) == ("none", "conflict")
    assert vault.seen() == {}


def test_the_folder_above_each_new_folder_is_on_the_disk_before_the_file(vault: Vault, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a committed save whose file is gone with its folder after a power cut."""
    with held_fs.acquire(vault.root).require() as filesystem:
        kind = type(filesystem)
    flush, flushed = kind.flush_directory, []

    def noted(self: Any, directory: Any) -> Any:
        flushed.append((directory.identity.inode, "Pier/logs/Tide.txt" in vault.seen()))
        return flush(self, directory)

    monkeypatch.setattr(kind, "flush_directory", noted)
    assert vault.place(vault.move("Pier/logs/Tide.txt")) == ("all", None)
    assert {(folder.stat().st_ino, False) for folder in (vault.root, vault.root / "Pier")} <= set(flushed)


@pytest.mark.parametrize("within", [None, "250", 250.0, True, [], {}])
def test_a_question_without_a_whole_number_for_its_time_is_not_confirmed(vault: Vault, within: Any) -> None:
    """Catches an error that ends the person's call, where Python should make the save."""
    question = {"op": "confirm", "id": "s1", "token": T, "fencing_token": 7, "governance": None, "within_ms": within,
                "moves": [vault.move("Tide.txt")]}
    said = save_protocol._confirmed(question, lambda _token: None, partial(save_place.place, vault.root, vault.made))
    assert (said["holds"], said["placed"], vault.seen()) == (False, "none", {})

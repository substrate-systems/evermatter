"""Every place that stays is named and unchanged (OpenSpec forget-a-statement-everywhere, tasks 3.9 and 3.10)."""
# Imported fixtures are requested by the tests.
# ruff: noqa: F811
from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path

import numpy as np
import pytest
from statement_scan import is_done
from test_collection_store_importer import manifest_text
from test_collection_store_writer import CID

from evermatter import face_store, logging_config, state_paths, voice_profiles, writer_lease
from evermatter.governance.policy import governance_root
from evermatter.governance.principal import owner_principal, request_scope
from evermatter.statement_removal import kept_places, originals, report
from evermatter.statement_removal.progress import Progress
from evermatter.statement_removal.wordings import Wordings

WORDS = Wordings(["Mira swims"])
SENTENCE = "Mira swims every Monday before work."
KB = "Knowledge Base"
NO_CLEANER = "no cleaner of this release takes it out"


@pytest.fixture(autouse=True)
def own_logs(tmp_path, monkeypatch) -> Path:
    folder = tmp_path / "logs"
    folder.mkdir()
    monkeypatch.setenv("EVERMATTER_LOG_DIR", str(folder))
    monkeypatch.setattr(logging_config, "resolve_log_dir", lambda default=None: folder)
    return folder


def look(vault: Path, progress: Progress | None = None) -> dict[str, report.Outcome]:
    with request_scope(owner_principal(surface="mcp")), writer_lease.active_manager().mutation_guard(vault):
        found = kept_places.named_places(vault, WORDS, progress=progress or Progress())
    assert not WORDS.holds([repr(outcome) for outcome in found])
    assert all(outcome.state == "stays" for outcome in found)
    return {outcome.place: outcome for outcome in found}


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, "utf-8")
    return path


def test_nothing_is_named_where_only_a_similar_name_stands(vault, own_logs) -> None:
    write(governance_root(vault) / "curation/runs/one/plan.json", json.dumps({"why": "John Smithson likes the lake."}))
    write(own_logs / "server.log", "John Smithson likes the lake.")
    assert look(vault) == {}


def test_a_clean_up_record_a_recap_journal_and_a_permission_receipt_stay_and_are_named(vault) -> None:
    root = governance_root(vault)
    run = write(root / "curation/runs/one/plan.json", json.dumps({"why": SENTENCE}))
    planned = write(root / "curation/episodes/two.json", json.dumps({"events": [{"plan_id": "x", "why": SENTENCE}]}))
    other = write(root / "curation/episodes/three.json", json.dumps({"events": [{"why": SENTENCE}]}))
    receipt = write(root / "events/host/four.json", json.dumps({"path": "Notes/mira-swims.md"}))
    before = {path: path.read_bytes() for path in (run, planned, other, receipt)}

    found = look(vault)

    needs = {path: found[path.relative_to(vault).as_posix()].need for path in before}
    assert "approval of a clean-up run" in needs[run]
    assert "carries the plan of a clean-up run" in needs[planned]
    assert needs.pop(other) == f"{NO_CLEANER}; {report.KEPT_UNSHOWN}"
    assert "legal trail" in needs[receipt]
    assert not any(report.KEPT_UNSHOWN in need for need in needs.values())
    assert {path: path.read_bytes() for path in before} == before


def test_a_store_copy_set_aside_after_a_conflict_is_named_with_when_it_may_be_deleted(vault) -> None:
    copy = state_paths.vault_state_dir(vault) / ".foreign-one-two"
    copy.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(copy)) as conn, conn:
        conn.execute("CREATE TABLE rows(body TEXT)")
        # A value of several pages: the words stand across a page border of the file.
        conn.executemany("INSERT INTO rows VALUES (?)", [("." * size + SENTENCE,) for size in range(4040, 4100)])
    before = copy.read_bytes()

    [outcome] = look(vault).values()

    assert outcome.place.endswith(".foreign-one-two") and "once the conflict is settled" in outcome.need
    assert copy.read_bytes() == before


def test_a_place_without_a_cleaner_is_named_and_a_file_that_cannot_be_read_is_named_apart(vault, own_logs) -> None:
    state = state_paths.vault_state_dir(vault)
    write(state / "some-new-store/one.json", json.dumps({"text": SENTENCE}))
    write(own_logs / "server.log", f"a line: {SENTENCE}")
    (state / "broken.sqlite").write_bytes(b"SQLite format 3\x00 broken")

    found = {place.partition(": ")[2]: outcome.need for place, outcome in look(vault).items()}

    assert found == {"some-new-store/one.json": f"{NO_CLEANER}; {report.KEPT_UNSHOWN}",
                     "server.log": NO_CLEANER,
                     "broken.sqlite": "it could not be read, so nobody knows whether it holds the words"}


def test_a_log_with_a_longer_name_is_named_as_holding_the_letters_only(vault, own_logs) -> None:
    write(own_logs / "server.log", "Mira swimsuits are blue.")
    write(own_logs / "access.log", "Mira swims.")

    found = {place.partition(": ")[2]: outcome.letters_only for place, outcome in look(vault).items()}

    assert found == {"server.log": True, "access.log": False}


@pytest.mark.parametrize("password", ["Mira swims", "Mira swimsuits"])
def test_a_dot_file_of_the_memory_folder_is_named_without_its_text(vault, password) -> None:
    """It can be a file of access data, which a removal compares and never shows: words and letters read the same."""
    write(vault / ".tool/access.json", json.dumps({"password": password}))

    [(place, outcome)] = look(vault).items()

    assert (place, outcome.letters_only, outcome.shown) == (".tool/access.json", False, None)
    assert outcome.need == f"{NO_CLEANER}; {report.KEPT_UNSHOWN}"


def person(vault: Path, name: str, page: str | None = None) -> int:
    with closing(face_store.connect_index(vault)) as index, closing(face_store.connect_people(vault)) as people:
        with people:
            identity = people.execute("INSERT INTO people (display_name, folded_name) VALUES (?, ?)",
                                      (name, face_store.fold_name(name))).lastrowid
            blob = face_store.pack_vector(np.ones(128))
            people.execute("INSERT INTO groups VALUES (?, 'embedder@digest', ?, 1)", (identity, blob))
            people.execute("INSERT INTO group_people VALUES (?, ?)", (identity, identity))
        if page is not None:
            with index:
                index.execute("INSERT INTO faces (page, x, y, width, height, score, model_id, vector, group_id) "
                              "VALUES (?, .1, .2, .3, .4, .9, 'embedder@digest', ?, ?)", (page, blob, identity))
    return identity


def names(vault: Path) -> tuple[list, bytes]:
    with closing(face_store.connect_people(vault)) as people:
        faces = people.execute("SELECT * FROM people ORDER BY id").fetchall()
    return [tuple(row) for row in faces], voice_profiles.voice_profiles_path(vault).read_bytes()


def test_a_face_and_a_voice_whose_name_holds_the_words_stay_with_their_command(vault) -> None:
    held = person(vault, "Mira swims")
    person(vault, "John Smithson")
    path = voice_profiles.voice_profiles_path(vault)
    for name in ("Mira swims", "John Smithson"):
        voice_profiles.save_profile(path, name, np.ones(8), vault_root=vault)
    before = names(vault)

    found = look(vault)

    assert len(found) == 2 and names(vault) == before
    assert "manage_faces" in found[f"face {held}"].need
    [voice] = [outcome for place, outcome in found.items() if place.startswith("voice ")]
    assert "remove-speaker" in voice.need and voice.shown == {"name": "Mira swims"}


def test_a_face_and_a_voice_that_may_come_from_a_removed_original_are_named(vault) -> None:
    picture, sound = f"{KB}/Evidence/Test/lake.jpg", f"{KB}/Evidence/Test/lake.m4a"
    for rel in (picture, sound):
        write(vault / rel, "bytes")
    ada = person(vault, "Ada Example", picture)
    person(vault, "John Smithson", f"{KB}/Evidence/Test/other.jpg")
    voice_profiles.save_profile(voice_profiles.voice_profiles_path(vault), "Harbour Example", np.ones(8), vault_root=vault)
    progress = Progress()
    assert look(vault, progress) == {}

    with request_scope(owner_principal(surface="mcp")), writer_lease.active_manager().mutation_guard(vault):
        assert is_done(originals.clean(
            vault, [picture, sound], WORDS, marked={picture: True, sound: True}, progress=progress))

    found = look(vault, progress)
    assert {place.partition(" ")[0] for place in found} == {"face", "voice"} and f"face {ada}" in found
    assert {outcome.shown["name"] for outcome in found.values()} == {"Ada Example", "Harbour Example"}


def test_a_collection_in_files_and_its_names_stay_and_are_named(vault) -> None:
    fields = ("  natural_key: [title]\n  fields:\n    title: {type: string, required: true}\n"
              "    mood: {type: enum, enum: [calm, Mira swims]}\n")
    folder = vault / KB / "Records/mira-swims"
    write(folder / "_collection.md", manifest_text(CID, "Swims", fields))
    row = write(folder / "Items/mira-swims.md", f"---\ntype: record\ntitle: One\n---\n{SENTENCE}\n")
    before = {path: path.read_bytes() for path in folder.rglob("*") if path.is_file()}

    found = look(vault)

    name = f"collection {CID}"
    assert "move the collection into the record store first" in found[name].need
    assert f"{name} field mood" in found and found[f"{name} folder"].shown["folder"].endswith("mira-swims")
    [file] = [outcome for place, outcome in found.items() if place.startswith(f"{name} file ")]
    assert file.shown == {"file": row.relative_to(vault).as_posix()}
    assert {path: path.read_bytes() for path in folder.rglob("*") if path.is_file()} == before


def test_a_collection_whose_description_cannot_be_read_is_named(vault) -> None:
    folder = vault / KB / "Records/Swims"
    write(folder / "_collection.md", manifest_text(CID, "Swims", "  fields: broken\n"))
    write(folder / "Items/one.md", f"---\ntype: record\n---\n{SENTENCE}\n")

    [(place, outcome)] = look(vault).items()

    assert place == f"collection at {KB}/Records/Swims" and "repair the description first" in outcome.need

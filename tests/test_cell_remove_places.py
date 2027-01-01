"""Every place that holds words of an item, and the list of what its removal takes (OpenSpec
remove-item-from-cloud-cell, task 3).

The account is made of files by hand, so each place is one thing that a reader of the test can see. `carry` runs on it,
because the list must say what the carry does and not what the plan believes.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from _cell_remove import (
    KEY,
    QUEUE,
    account,
    fresh,
    holds,
    number,
    put,
    put_file,
    put_in_trash,
    queue,
)

from evermatter import (
    cell_remove_carry,
    cell_remove_goes,
    cell_remove_places,
    compiled_history,
    memory_refs,
    relayout_record,
    source_corrections,
)
from evermatter.cell_remove_carry import Folders, Place
from evermatter.cell_remove_goes import Also, Settled
from evermatter.cell_remove_places import CitationForm, Findings, Line, Occurrence, PlaceKind, Why
from evermatter.cell_remove_set import Kind, PlanRefused, Refusal
from evermatter.state_families import Tree

CODE = bytes(range(16))
WORDS = "Nine grey boats lay in the harbour before the evening tide turned to the north."
QUOTE = "the harbour before the evening tide turned to the north"
ITEM = "Knowledge Base/Sources/Clinic Letter.md"
REFERENCE = memory_refs.memory_ref(number(1))


@pytest.fixture
def folders(tmp_path) -> Folders:
    """An account with the item alone."""
    made = account(tmp_path)
    put(made, "Sources/Clinic Letter.md", 1, "", WORDS)
    return made


def find(folders: Folders, **more) -> Findings:
    found = cell_remove_places.find(folders, number(1), code=CODE, **more)
    assert not found.blockers, "nothing but an answer may stand between this account and its carry"
    return found


def places_of(found: Findings) -> dict[str, Occurrence]:
    """Each place that the owner answers for, by its path."""
    return {place.path: each for each in found.occurrences() for place in each.places}


def history(folders: Folders, identity: int, path: str, source: str, moment: str = "20260102T000000000000Z") -> str:
    """One kept version of a page."""
    folder = compiled_history.history_dir(memory_refs.memory_ref(number(identity))).removeprefix("Knowledge Base/")
    return put_file(folders, f"{folder}/{moment}-00000001.json", json.dumps({
        "version": compiled_history.ENTRY_VERSION, "path": path, "prior": {"source": source}, "affected_units": []}))


def log_entry(date: str, operation: str, subject: str, body: str) -> str:
    return f"## [{date}] {operation} | {subject}\n\n> {body}\n\n"


def saves(folders: Folders, *rows: tuple[int, str, str, str]) -> None:
    """Accepted saves with their titles, in the columns that the search reads."""
    with closing(sqlite3.connect(folders.state / QUEUE)) as conn, conn:
        conn.execute("CREATE TABLE intake(seq INTEGER PRIMARY KEY, id TEXT, command TEXT, arguments TEXT, state TEXT, "
                     "accepted_at REAL, file_states TEXT)")
        conn.execute("CREATE TABLE intake_titles(seq INTEGER PRIMARY KEY, title TEXT)")
        for seq, title, text, state in rows:
            conn.execute("INSERT INTO intake VALUES (?, ?, 'create_note', ?, ?, 1767312000.0, NULL)",
                         (seq, f"save-{seq}", json.dumps({"title": title, "content": text}), state))
            conn.execute("INSERT INTO intake_titles VALUES (?, ?)", (seq, title))


@dataclass
class Everywhere:
    """An account with the same quote in each kind of place that files alone can make."""

    folders: Folders
    kinds: dict[str, PlaceKind] = field(default_factory=dict)


@pytest.fixture
def everywhere(folders) -> Everywhere:
    made = Everywhere(folders)
    made.kinds[put(folders, "Notes/Harbour Notes.md", 2, "", f"He wrote that {QUOTE}.")] = PlaceKind.PAGE
    made.kinds[put(folders, "Sources/Another Letter.md", 3, "", WORDS)] = PlaceKind.PAGE
    # JSON with an escape inside the quote, as some writers store every character beyond ASCII.
    made.kinds[put_file(folders, "Notes/Board.canvas", json.dumps({"nodes": [{"text": QUOTE.replace(" ", "\u00a0")}]}))] = \
        PlaceKind.FILE
    put(folders, "Notes/Edited.md", 4, "", "The quote is gone.")
    made.kinds[history(folders, 4, "Knowledge Base/Notes/Edited.md", f"---\ntitle: Edited\n---\n\nOnce: {QUOTE}.\n")] = \
        PlaceKind.HISTORY
    made.kinds[put_in_trash(folders, "Reply.md", "Knowledge Base/Notes/Reply.md", 5, text=f"Reply to: {QUOTE}.")] = \
        PlaceKind.TRASH_COPY
    made.kinds[put_file(folders, "_Governance/curation/runs/run-1/before.json",
                        json.dumps({"text": f"An old draft: {QUOTE}"}))] = PlaceKind.UNDO_BUNDLE
    made.kinds[put_file(folders, "log.md", "# Log\n\n---\n\n" + log_entry(
        "2026-01-04", "edit", "Notes/Harbour Notes", f"Quoted {QUOTE}.") + log_entry(
        "2026-01-03", "add", "Sources/Clinic Letter", "Saved a letter."))] = PlaceKind.LISTING_ENTRY
    put_file(folders, "Sources/index.md", "# Sources\n\n- [[Sources/Clinic Letter]] - a letter\n- [[Sources/Another Letter]]\n")
    made.kinds[put_file(folders, "_Sources/corrections/one.json", json.dumps({
        "version": 1, "old_ref": memory_refs.memory_ref(number(8)), "new_ref": memory_refs.memory_ref(number(3)),
        "new_path": "Knowledge Base/Sources/Another Letter.md", "expected_hash": "0" * 64, "reason": f"It says {QUOTE}.",
        "timestamp": "2026-01-03T00:00:00+00:00"}))] = PlaceKind.OTHER_STATE
    saves(folders, (1, "Kept reply", f"I quote: {QUOTE}", "failed"), (2, "Boat list", "Count the boats.", "failed"))
    made.kinds[QUEUE] = PlaceKind.KEPT_SAVE
    return made


def files(root: Path) -> dict[str, bytes]:
    return {file.relative_to(root).as_posix(): file.read_bytes() for file in root.rglob("*") if file.is_file()}


def run(folders: Folders, found: Findings, tmp_path: Path, goes: list[str]) -> tuple[Folders, Settled]:
    """Settle these answers and carry the account."""
    settled = cell_remove_goes.settle(folders, found, CODE, goes)
    assert not settled.blockers
    target = fresh(tmp_path)
    cell_remove_carry.carry(folders, target, settled.removal, KEY)
    return target, settled


# ------------------------------------------------------------------------------------------------------- the places


def test_each_kind_of_place_is_found_once(everywhere):
    """Defect: a kind of place that the search passes over, or one place that the owner has to answer twice."""
    found = find(everywhere.folders)
    assert {path: each.kind for path, each in places_of(found).items()} == everywhere.kinds
    assert len({each.id for each in found.occurrences()}) == len(everywhere.kinds)
    assert all(each.why is Why.PHRASE and QUOTE in " ".join(each.found.passages) for each in found.occurrences())
    can_go = {each.kind for each in found.occurrences() if each.can_go}
    assert can_go == {PlaceKind.HISTORY, PlaceKind.TRASH_COPY, PlaceKind.UNDO_BUNDLE, PlaceKind.LISTING_ENTRY,
                      PlaceKind.KEPT_SAVE}


def test_the_list_of_what_goes_is_what_the_new_account_lacks(everywhere, tmp_path):
    """Defect: the owner approves a list, and the carry drops or clears something that is not on it, or keeps a place
    that the owner let go."""
    folders = everywhere.folders
    found = find(folders)
    gone = [each.id for each in found.occurrences() if each.can_go]
    target, settled = run(folders, found, tmp_path, gone)

    old, new = files(folders.vault), files(target.vault)
    lost = {path for path in old if old[path] != new.get(path)}
    listed = {place.path for each in settled.goes for place in each.places if place.tree is Tree.VAULT}
    # The entries of the item on the listing pages are parts of the item and have no id of their own.
    assert lost == listed | {"Knowledge Base/Sources/index.md"} and not set(new) - set(old)
    assert queue(target, "SELECT seq FROM intake") == [(2,)] and queue(target, "SELECT title FROM intake_titles") == [
        ("Boat list",)]
    assert {each.id for each in settled.goes} >= set(gone) and len(settled.goes) == len(gone) + 1

    stays = {path for path, kind in everywhere.kinds.items() if kind in (PlaceKind.PAGE, PlaceKind.FILE, PlaceKind.OTHER_STATE)}
    assert set(holds(target.vault, QUOTE)) == stays - {"Knowledge Base/Notes/Board.canvas"}
    assert new["Knowledge Base/Sources/index.md"].decode() == "# Sources\n\n- [[Sources/Another Letter]]\n"
    assert new["Knowledge Base/log.md"].decode() == "# Log\n\n---\n\n"


def test_an_answer_that_a_place_stays_takes_nothing(everywhere, tmp_path):
    """Defect: a removal without an answer drops a copy, or changes a page that has nothing of the item."""
    found = find(everywhere.folders)
    target, settled = run(everywhere.folders, found, tmp_path, [])
    assert {each.kind for each in settled.goes} == {Kind.ITEM}
    old, new = files(everywhere.folders.vault), files(target.vault)
    assert {path for path in old if old[path] != new.get(path)} == {
        ITEM, "Knowledge Base/Sources/index.md", "Knowledge Base/log.md"}


def test_only_a_single_place_that_can_go_is_let_go(everywhere):
    """Defect: an answer for a group, or for a page that its owner can edit, removes text that nobody read."""
    put_in_trash(everywhere.folders, "Second.md", "Knowledge Base/Notes/Second.md", 6, text=f"Also: {QUOTE}.")
    found = find(everywhere.folders)
    group = next(line for line in found.lines if line.kind is PlaceKind.TRASH_COPY)
    assert len(group.members) == 2 and group.id not in {each.id for each in group.members}
    page = places_of(found)["Knowledge Base/Notes/Harbour Notes.md"]
    for wrong in (group.id, page.id, "0" * 64):
        with pytest.raises(ValueError, match="cannot go|no single place"):
            cell_remove_goes.settle(everywhere.folders, found, CODE, [wrong])
    settled = cell_remove_goes.settle(everywhere.folders, found, CODE, [group.members[0].id])
    assert group.members[0].id in {each.id for each in settled.goes}
    assert group.members[1].id not in {each.id for each in settled.goes}


def test_a_waiting_save_is_work_and_cannot_go(folders):
    """Defect: a save that the service still owes is dropped as a copy."""
    saves(folders, (1, "Waiting reply", f"I quote: {QUOTE}", "queued"))
    (each,) = find(folders).occurrences()
    assert each.kind is PlaceKind.OTHER_STATE and not each.can_go and each.title == "Waiting reply"


def test_a_kept_save_counts_by_what_was_sent(folders):
    """Defect: a retry changes the row, so the same save asks the owner again."""
    saves(folders, (1, "Kept reply", f"I quote: {QUOTE}", "failed"))
    (before,) = find(folders).occurrences()
    queue(folders, "UPDATE intake SET file_states = '[]' WHERE seq = 1")
    (after,) = find(folders).occurrences()
    assert before.id == after.id and before.known_by == "2026-01-02"


def test_a_place_that_nobody_can_read_is_named(folders):
    """Defect: an archive or a damaged file is passed over, and the owner believes that it holds nothing."""
    archive = put_file(folders, "Notes/backup.zip", b"PK\x03\x04\x00\xff\xfe packed")
    broken = put_file(folders, "_Governance/curation/runs/run-2/before.json", b"{not json")
    original = put_file(folders, "Sources/chart.png", b"\x89PNG\x00\xff chart")
    put(folders, "Sources/Chart.md", 7, f"evidence_file: {original}\n", "The text of the chart.")
    found = find(folders)
    assert set(found.unread) == {Place(Tree.VAULT, archive), Place(Tree.VAULT, broken)}


def test_a_file_with_the_same_bytes_is_shown_and_never_taken_unasked(folders):
    """Defect: a second copy of the removed file stays, and the owner never hears of it."""
    body = b"%PDF\x00 the letter"
    original = put_file(folders, "Sources/letter.pdf", body)
    put(folders, "Sources/Clinic Letter.md", 1, f"evidence_file: {original}\nbinary_sha256: "
        f"{hashlib.sha256(body).hexdigest()}\nbinary_size: {len(body)}\n", WORDS)
    same = put_file(folders, "Notes/letter copy.pdf", body)
    found = find(folders)
    each = places_of(found)[same]
    assert each.why is Why.SAME_FILE and each.kind is PlaceKind.FILE and each.found is None
    assert same not in cell_remove_goes.removal(folders, found).pages


def test_a_short_text_that_is_not_searched_is_named(folders):
    """Defect: the owner reads that nothing was found, and a text of two words was never looked for."""
    put(folders, "Sources/.Clinic Letter.parts/part-02.md", 9, f'part_of: "[[{ITEM.removesuffix(".md")}]]"\n', "Two words.")
    found = find(folders)
    assert found.unsearched == ("Knowledge Base/Sources/.Clinic Letter.parts/part-02.md",)


def test_a_short_transcript_behind_a_long_page_is_found(folders):
    """Defect: the page and its transcript are joined into one text, so a copy of the transcript alone is no phrase."""
    put(folders, "Sources/Clinic Letter.md", 1, "", f"{WORDS}\n\n## Extracted text\n\nPlease bring the blue chart along.")
    copy = put(folders, "Notes/Errand.md", 2, "", "She said: please bring the blue chart along.")
    assert set(places_of(find(folders))) == {copy}


@pytest.mark.parametrize("before", range(0, 90, 7))
def test_words_across_the_pieces_of_a_large_file_are_found(folders, monkeypatch, before):
    """Defect: a large file is read in pieces, and a phrase that runs over the end of one is in neither."""
    monkeypatch.setattr(cell_remove_places, "_WHOLE", 64)
    monkeypatch.setattr(cell_remove_places, "_PIECE", 80)
    monkeypatch.setattr(cell_remove_places, "_SHARED", 70)
    large = put_file(folders, "Notes/large.txt", f"{'.' * before} {QUOTE} {'.' * 90}")
    assert set(places_of(find(folders))) == {large}


# ------------------------------------------------------------------------------------------------- what only refers to it


def test_a_citation_stops_the_removal_and_a_plain_link_does_not(folders):
    """Defect: a page keeps an embed or a source that leads nowhere, or a link in prose blocks the removal."""
    linked = put(folders, "Notes/Plain.md", 2, "", "I keep the letter in [[Sources/Clinic Letter|a drawer]].")
    cites = put(folders, "Notes/Cites.md", 3, 'sources:\n  - "[[Sources/Clinic Letter]]"\n',
                f"![[Sources/Clinic Letter]]\nSee {REFERENCE}#visit for the rest.")
    source = put(folders, "Sources/Reply.md", 4, f'answers: "{REFERENCE}"\n', "My reply.")
    found = find(folders)
    assert {(each.page, each.form) for each in found.citations} == {
        (cites, CitationForm.FIELD), (cites, CitationForm.EMBED), (cites, CitationForm.ANCHOR)}
    assert {linked, cites, source} <= {each.place.path for each in found.mentions}


def test_a_title_that_another_page_bears_is_no_citation(folders):
    """Defect: a header field with the same words as the title of the item counts as a link to it."""
    put(folders, "Notes/Same Name.md", 2, "subject: Clinic Letter\n", "Nothing else.")
    assert find(folders).citations == ()


def test_state_about_the_item_goes_with_it_and_other_state_stays(folders, tmp_path):
    """Defect: the custody or the layout line of a removed page stays, or the entry of another page goes."""
    about = [put_file(folders, "_Sources/custody/one.json", json.dumps({"source_ref": REFERENCE})),
             put_file(folders, "_Sources/imports/one.json", json.dumps({"ref": REFERENCE, "page": ITEM}))]
    other = put_file(folders, "_Sources/custody/two.json", json.dumps({"source_ref": memory_refs.memory_ref(number(2))}))
    kept = put(folders, "Notes/Kept.md", 2)
    layout = put_file(folders, "_Schema/relayout-record.yaml", relayout_record.with_relayout(None, "layout-1", [
        (number(1), "Knowledge Base/Old Letter.md", ITEM), (number(2), "Knowledge Base/Kept.md", kept)]))

    found = find(folders)
    assert {place.path for place in found.item_state} == set(about)
    target, _settled = run(folders, found, tmp_path, [])

    new = files(target.vault)
    assert not set(about) & set(new) and other in new
    assert number(1) not in new[layout].decode() and "Old Letter" not in new[layout].decode()
    assert relayout_record.operation_rows(new[layout], "layout-1") == (
        relayout_record.OperationRow(number(2), "Knowledge Base/Kept.md", kept),)


def test_the_receipt_of_a_correction_follows_the_source_that_it_silences(folders):
    """Defect: the receipt of a replaced Source goes with its successor, and the replaced text is in replies again."""
    replaced = put(folders, "Sources/First Letter.md", 6, "", "The first wording.")
    cites = put(folders, "Notes/Cites First.md", 7, 'sources: "[[Sources/First Letter]]"\n')
    entry = {"version": 1, "new_path": ITEM, "expected_hash": "0" * 64, "reason": "A better copy.",
             "timestamp": "2026-01-03T00:00:00+00:00"}
    silences = put_file(folders, "_Sources/corrections/first.json", json.dumps(
        {**entry, "old_ref": memory_refs.memory_ref(number(6)), "new_ref": REFERENCE}))
    about = put_file(folders, "_Sources/corrections/second.json", json.dumps(
        {**entry, "old_ref": REFERENCE, "new_ref": memory_refs.memory_ref(number(8))}))
    found = find(folders)
    (each,) = found.replaced
    assert each.pages == (replaced,) and each.cited_by == (cites,)
    assert {place.path for place in found.item_state} == {about}
    assert silences in {mention.place.path for mention in found.mentions}


@pytest.mark.parametrize("order", [(1, 6), (6, 1)], ids=["the successor first", "the replaced Source first"])
def test_a_corrected_source_and_its_successor_go_in_both_orders(folders, tmp_path, order):
    """Defect: between the two removals the replaced text is in replies again, or a receipt stays after both."""
    page_of = {1: ITEM, 6: put(folders, "Sources/First Letter.md", 6, "", "The first wording.")}
    receipt = put_file(folders, f"_Sources/corrections/{number(6)}.json", json.dumps({
        "version": 1, "old_ref": memory_refs.memory_ref(number(6)), "new_ref": REFERENCE, "new_path": ITEM,
        "expected_hash": "0" * 64, "reason": "A better copy.", "timestamp": "2026-01-03T00:00:00+00:00"}))
    left = {1, 6}
    for identity in order:
        found = cell_remove_places.find(folders, number(identity), code=CODE)
        assert not found.blockers
        (place := tmp_path / f"run-{identity}").mkdir()
        folders, _settled = run(folders, found, place, [])
        left -= {identity}
        new = files(folders.vault)
        assert {each for each, path in page_of.items() if path in new} == left
        # The receipt is what silences the replaced page, so it stays as long as that page does.
        assert (receipt in new) == (6 in left)
        assert source_corrections.replaced_identities(folders.vault) == ({number(6)} if 6 in left else set())


def test_an_undo_bundle_with_the_item_in_it_goes_unasked(folders, tmp_path):
    """Defect: an undo writes the removed page back, or the owner does not hear that the undo is gone."""
    page = (folders.vault / ITEM).read_text()
    held = put_file(folders, "_Governance/curation/runs/run-1/before.json", json.dumps({"pages": [{"text": page}]}))
    plan = put_file(folders, "_Governance/curation/runs/run-1/plan.json", json.dumps({"steps": []}))
    other = put_file(folders, "_Governance/curation/runs/run-2/plan.json", json.dumps({"steps": []}))
    found = find(folders)
    assert not found.lines
    target, settled = run(folders, found, tmp_path, [])
    assert {place.path for each in settled.goes if each.kind is PlaceKind.UNDO_BUNDLE for place in each.places} == {held, plan}
    assert other in files(target.vault) and not {held, plan} & set(files(target.vault))


def test_served_context_with_the_item_goes_unasked_and_is_not_on_the_list(folders, tmp_path):
    """Defect: a kept reply still gives the removed text, or the list changes each time that an agent asks something."""
    served = ".served-context.sqlite"
    with closing(sqlite3.connect(folders.state / served)) as conn, conn:
        conn.execute("CREATE TABLE served_context(id TEXT PRIMARY KEY, slice_refs TEXT NOT NULL, task_context TEXT NOT NULL)")
        conn.executemany("INSERT INTO served_context VALUES (?, ?, ?)", [
            ("one", json.dumps([REFERENCE]), "{}"), ("two", "[]", json.dumps({"text": QUOTE})),
            ("three", json.dumps([memory_refs.memory_ref(number(2))]), "{}")])
    found = find(folders)
    assert not found.lines and not found.mentions and len(found.answers) == 2
    target, settled = run(folders, found, tmp_path, [])
    with closing(sqlite3.connect(target.state / served)) as conn:
        assert conn.execute("SELECT id FROM served_context").fetchall() == [("three",)]
    assert {each.kind for each in settled.goes} == {Kind.ITEM}


# --------------------------------------------------------------------------------------------------------- listing pages


def moved(old: str, new: str) -> str:
    return f"Moved {old!r} → {new!r} via evermatter Tier 2."


def test_entries_of_two_pages_at_one_path_are_told_apart(tmp_path):
    """Defect: the log entries of the page that took the item's old path go with the item, or the item's own stay."""
    folders = account(tmp_path)
    old, new = "Knowledge Base/Notes/Plan.md", "Knowledge Base/Notes/Tide Plan.md"
    put(folders, "Notes/Tide Plan.md", 1, f"moved_from:\n  - path: {old}\n", WORDS)
    put(folders, "Notes/Plan.md", 2, "", "A plan of something else.")
    entries = [log_entry("2026-01-04", "add", "Notes/Plan", "Made another plan."),
               log_entry("2026-01-03", "move", "Notes/Tide Plan", moved(old, new)),
               log_entry("2026-01-02", "edit", "Notes/Plan", "Changed the first plan.")]
    log = put_file(folders, "log.md", "# Log\n\n---\n\n" + entries[0])
    archive = put_file(folders, "_archive/logs/log-0a1b.md", "# Log archive\n\n---\n\n" + "".join(entries[1:]))
    found = find(folders)
    assert not found.lines
    assert {path: [entry.text for entry in cut] for path, cut in found.cut.items()} == {archive: entries[1:]}
    assert log not in found.cut

    # Without the entry of the move, nobody can tell who was at the path on that day.
    put_file(folders, "_archive/logs/log-0a1b.md", "# Log archive\n\n---\n\n" + entries[2])
    assert {each.why for each in find(folders).occurrences()} == {Why.UNSURE}


def test_log_entries_count_by_their_heading_and_text(folders):
    """Defect: one answer reaches two events, or the same event in the log and its archive asks twice."""
    first = log_entry("2026-01-04", "edit", "Notes/One", f"Quoted {QUOTE}.")
    second = log_entry("2026-01-05", "edit", "Notes/Two", f"Quoted {QUOTE}.")
    log = put_file(folders, "log.md", "# Log\n\n---\n\n" + second + first)
    archive = put_file(folders, "_archive/logs/log-0a1b.md", "# Log archive\n\n---\n\n" + first)
    found = {each.title: each for each in find(folders).occurrences()}
    assert set(found) == {"## [2026-01-04] edit | Notes/One", "## [2026-01-05] edit | Notes/Two"}
    one = found["## [2026-01-04] edit | Notes/One"]
    assert {place.path for place in one.places} == {log, archive} and one.known_by == "2026-01-04"

    changed = cell_remove_goes.removal(folders, find(folders), [one.id]).changed
    assert QUOTE not in changed[Place(Tree.VAULT, archive)].decode()
    assert changed[Place(Tree.VAULT, log)].decode() == "# Log\n\n---\n\n" + second


# ------------------------------------------------------------------------------------------------------- ids and groups


def ids(found: Findings) -> set[str]:
    return {line.id for line in found.lines} | {each.id for each in found.occurrences()}


def test_the_request_note_and_the_log_keep_their_ids_while_the_owner_answers(folders):
    """Defect: every answer that the owner writes opens the lines of the note and of the log again."""
    request = put(folders, "Notes/Request.md", 2, "", f"Please remove {REFERENCE}.\n\nIt says {QUOTE}.\n")
    event = log_entry("2026-01-04", "edit", "Notes/Request", f"Because it says {QUOTE}.")
    put_file(folders, "log.md", "# Log\n\n---\n\n" + event)
    before = find(folders, note=request)
    assert set(places_of(before)) == {request, "Knowledge Base/log.md"} and not before.citations

    history(folders, 2, request, (folders.vault / request).read_text())
    put(folders, "Notes/Request.md", 2, "",
        f"Please remove {REFERENCE}.\n\nIt says {QUOTE}.\n\nAnswers: {next(iter(ids(before)))[:10]} may stay\n")
    put(folders, "Notes/Unrelated.md", 3, "", "The weather was mild.")
    put_file(folders, "_archive/logs/log-0a1b.md", "# Log archive\n\n---\n\n" + event)
    put_file(folders, "log.md", "# Log\n\n---\n\n" + log_entry("2026-01-06", "add", "Notes/Unrelated", "A note."))
    after = find(folders, note=request)

    assert ids(after) == ids(before)
    removal = cell_remove_goes.removal(folders, after)
    assert request not in removal.pages and not any("history" in path for path in removal.pages), "the note and its history stay"


def test_an_id_changes_with_the_place_and_with_the_item_and_with_nothing_else(everywhere):
    """Defect: an old answer reaches a place that its owner never saw, or an unrelated save opens every line."""
    folders = everywhere.folders
    before = find(folders)
    put(folders, "Notes/Unrelated.md", 20, "", "The weather was mild.")
    assert ids(find(folders)) == ids(before)
    assert not ids(cell_remove_places.find(folders, number(1), code=bytes(16))) & ids(before), "the case code keys every id"

    put(folders, "Notes/Harbour Notes.md", 2, "", f"He wrote that {QUOTE}. And more.")
    changed = places_of(before)["Knowledge Base/Notes/Harbour Notes.md"].id
    assert {each.id for each in before.occurrences()} - {each.id for each in find(folders).occurrences()} == {changed}

    put(folders, "Sources/Clinic Letter.md", 1, "", f"{WORDS} Yes.")
    assert not ids(find(folders)) & ids(before)


def test_a_line_shows_the_place_that_holds_the_most(folders):
    """Defect: a long thread asks a question for each message, or a place hides in the line of one that lacks its words."""
    whole = put(folders, "Sources/Whole.md", 2, "", WORDS)
    part = put(folders, "Sources/Part.md", 3, "", f"> {QUOTE}")
    notes = [put(folders, f"Notes/{name}.md", at, "", QUOTE) for at, name in ((4, "One"), (5, "Two"))]
    found = find(folders)
    by_first: dict[str, Line] = {line.shown.places[0].path: line for line in found.lines}
    assert set(by_first) == {whole, *notes}, "a page that its owner can edit has a line of its own"
    assert [each.places[0].path for each in by_first[whole].members] == [whole, part]

    goes = cell_remove_goes.settle(folders, found, CODE).goes
    (folders.vault / part).unlink()
    smaller = find(folders)
    assert by_first[whole].id not in {line.id for line in smaller.lines}
    assert cell_remove_goes.settle(folders, smaller, CODE).goes == goes, "a smaller group adds nothing to the list"


def test_a_new_member_opens_its_group_again(folders):
    """Defect: the answer for a group also covers a place that came later, and its owner never saw it."""
    def copy(at: int) -> None:
        put_in_trash(folders, f"Mail {at}.md", f"Knowledge Base/Notes/Mail {at}.md", 20 + at, text=f"Mail {at}: {QUOTE}.")

    copy(0)
    copy(1)
    (before,) = find(folders).lines
    copy(2)
    (after,) = find(folders).lines
    assert after.id != before.id
    assert {each.id for each in before.members} < {each.id for each in after.members}, "each single answer still counts"


def test_a_page_and_its_earlier_versions_are_one_line(folders):
    """Defect: each kept version of a page asks the question of its page again."""
    page = put(folders, "Notes/Edited.md", 4, "", f"Now: {QUOTE}.")
    entry = history(folders, 4, page, f"Once: {QUOTE}.")
    (line,) = find(folders).lines
    assert [each.places[0].path for each in line.members] == [page, entry]
    assert line.members[1].can_go and line.members[1].known_by == "2026-01-02" and not line.shown.can_go


def test_two_ids_that_the_owner_would_write_alike_end_the_plan(everywhere, monkeypatch):
    """Defect: one short id answers for two places."""
    monkeypatch.setattr(cell_remove_places, "SHORT_ID", 0)
    with pytest.raises(PlanRefused) as stopped:
        cell_remove_places.find(everywhere.folders, number(1), code=CODE)
    assert set(stopped.value.refusals) == {Refusal.SAME_LINE_ID}


def test_a_short_case_code_refuses(folders):
    """Defect: a code that somebody can guess, so that an id can be tested against a path."""
    with pytest.raises(ValueError, match="128 random bits"):
        cell_remove_places.find(folders, number(1), code=b"short")


# ------------------------------------------------------------------------------------------- what goes beside the item


def test_an_earlier_restore_is_listed_with_its_date(folders):
    """Defect: the tree of an earlier restore ends with the old volume, and it held the only copy of a file."""
    tree = folders.vault.parent / ".restore-prior-drill"
    tree.mkdir()
    (restore,) = find(folders).earlier_restores
    settled = cell_remove_goes.settle(folders, find(folders), CODE)
    assert restore.name == tree.name and len(restore.date) == 10
    assert [each.id for each in settled.goes if each.kind is Also.EARLIER_RESTORE] == [restore.id]


def test_voice_profiles_are_listed_for_a_recording_alone(folders, tmp_path):
    """Defect: a share of a removed recording stays in a voice, and the owner never hears of it."""
    (folders.state / ".voice_profiles.json").write_text(json.dumps({
        name: {"centroid": [1.0], "threshold": 0.4, "samples": 2, "is_self": False, "updated": "2026-01-01T00:00:00+00:00"}
        for name in ("Keeper", "Visitor")}))
    assert find(folders).voices == ()
    put_file(folders, "Sources/visit.m4a", b"\x00\xff sound")
    put(folders, "Sources/Clinic Letter.md", 1, "evidence_file: Knowledge Base/Sources/visit.m4a\n", WORDS)
    found = find(folders)
    assert [voice.name for voice in found.voices] == ["Keeper", "Visitor"]
    target, settled = run(folders, found, tmp_path, [found.voices[0].id])
    assert set(json.loads((target.state / ".voice_profiles.json").read_text())) == {"Visitor"}
    assert found.voices[0].id in {each.id for each in settled.goes}


def test_a_copied_recording_page_and_a_proven_copy_are_on_the_list(folders, tmp_path):
    """Defect: the owner approves a list without the recording that loses its words or the copy that leaves the Trash."""
    recording = put(folders, "Sources/Visit.md", 2, 'text_from: "[[Sources/Clinic Letter]]"\n', f"## Extracted text\n\n{WORDS}")
    copy = put_in_trash(folders, "Clinic Letter.md", ITEM, 1, text=WORDS)
    found = find(folders)
    assert not found.lines, "the words that the run clears itself ask nothing"
    target, settled = run(folders, found, tmp_path, [])
    listed = {place.path: each.kind for each in settled.goes for place in each.places}
    assert listed[recording] is Also.COPIED_WORDS and listed[copy] is Kind.TRASH_COPY
    assert holds(target.vault, QUOTE) == []


def test_a_trash_copy_that_goes_takes_the_original_that_it_alone_files(folders, tmp_path):
    """Defect: the page of a deleted file goes, and the file with the same words stays in the Trash unseen."""
    body = f"%PDF {QUOTE}".encode()
    origin = "Knowledge Base/Sources/scan.pdf"
    page = put_in_trash(folders, "scan.pdf.md", f"{origin}.md", 6, f"evidence_file: {origin}\n", f"Scan: {QUOTE}.")
    lost = put_file(folders, "_trash/2026-01-05/scan.pdf", body)
    (folders.vault / f"{lost}.meta.json").write_text(json.dumps({"original_path": origin}))
    found = find(folders)
    each = places_of(found)[page]
    assert {place.path for place in each.goes} == {page, f"{page}.meta.json", lost, f"{lost}.meta.json"}
    target, _settled = run(folders, found, tmp_path, [each.id])
    assert holds(target.vault, QUOTE) == []


def test_something_that_the_list_does_not_name_ends_the_plan(everywhere, monkeypatch):
    """Defect: the check of the list against the carry passes whatever the list says."""
    found = find(everywhere.folders)
    monkeypatch.setattr(cell_remove_goes, "_list", lambda *_arguments: iter(()))
    with pytest.raises(PlanRefused) as stopped:
        cell_remove_goes.settle(everywhere.folders, found, CODE)
    assert stopped.value.refusals[Refusal.NOT_LISTED] == (Place(Tree.VAULT, ITEM),)

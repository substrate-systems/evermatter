"""The openings of a large backlog: what they hold, when the drain writes them, and that they replace nothing.

OpenSpec find-imported-pages-by-their-opening. The vault is in store mode, its vectors come from the drain, and the
encoder hashes words, so no model loads and a word counts as a token.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from types import SimpleNamespace

import pytest
import test_vault_store_embeddings as embedded
from test_managed_collections_migration import coordinator_url, loopback_coordinator  # noqa: F401
from test_vault_store_embeddings import (
    ALPHA,
    BETA,
    HARBOUR,
    MOVED,
    catch_up,
    chunk_texts,
    commit,
    foreign_rows,
    hit_paths,
    index_of,
    note,
    proven,
    watch_pages,
)

from evermatter import adopt, audit, embeddings, find_corpus
from evermatter.embedding_index import StoreOpening
from evermatter.vault_store import openings, vector_coverage, vectors, write

# The store-mode vault, its writer and the encoder are that suite's fixtures; a name here is how pytest finds them.
vault = embedded.vault
stored = embedded.stored
writer = embedded.writer
encoder = embedded.encoder

FILLER = " ".join(["Words that say and little here"] * 15)


@pytest.fixture
def small_turns(monkeypatch):
    """Five pages are a large backlog, and a turn makes eight openings in two publications."""
    monkeypatch.setattr(vectors, "PAGES_PER_TURN", 4)
    monkeypatch.setattr(vectors, "OPENINGS_PER_TURN", 8)
    monkeypatch.setattr(vectors, "OPENINGS_PER_PUBLICATION", 4)


def chat(number: int, late: str = "") -> bytes:
    """A chat that is longer than an opening: its subject stands first and `late` after many other words.

    The encoder hashes words, and `pump0` to `pump12` share a place with no other word here.
    """
    return note(f"Chat {number}", f"Repair of pump{number} in the greenhouse.\n\n{FILLER}\n\n{late or f'End {number}'}")


def path_of(number: int) -> str:
    return f"Knowledge Base/Notes/Chats/Chat {number:02}.md"


def import_pages(writer_, pages: dict[str, bytes], command: str = "import") -> list[str]:
    write.commit(writer_, write.StoreChange(
        write.Origin.GOVERNED, command, puts=tuple(write.PagePut(rel, body) for rel, body in pages.items())
    ))
    return list(pages)


def import_chats(writer_, numbers) -> list[str]:
    return import_pages(writer_, {path_of(number): chat(number) for number in numbers})


def opened(root) -> set[str]:
    with index_of(root).store_record() as record:
        return set(record.openings())


def passage(title: str, body: str, front: str = "") -> tuple[str, bool]:
    content = f"---\ntitle: {title}\ntype: source\n{front}---\n\n# {title}\n\n{body}".encode()
    page = find_corpus.parse_page(None, 1.0, None, content=content, resolved_relative="Knowledge Base/Sources/a.md")
    return openings.opening_of(page)


# --- What an opening holds -------------------------------------------------------------------


def test_the_opening_of_an_imported_chat_is_its_title_and_its_own_first_words(encoder):
    """The lines that say where the copy came from stood in every opening, so all chats of an import looked alike.
    A heading taken from between the words, or a changed space, leaves a search without the excerpt in the page."""
    text = f"## user\n\nHow do I  seal a pump?\n## assistant\nFirst,\nclose the valve.\n\n## Extracted text\n\n{FILLER}"
    fence = adopt.fence_for(text)
    page = f"> Copied from `a.md` by Evermatter adoption.\n\n## Original Metadata\n\n- Bytes: 9\n\n## Capture\n\n{fence}\n{text}\n{fence}\n"

    opening, whole = passage("Pump", page)
    title, _, words = opening.partition("\n\n")
    assert (title, whole) == ("Pump", False)
    assert words.startswith("How do I  seal a pump?\n## assistant\nFirst,") and words in page
    assert len(words.split()) == openings.OPENING_TOKENS


def test_a_saved_file_opens_with_its_extracted_text_and_has_no_opening_without_one(encoder):
    """A folder of photos would delay the chats, and each photo would be found by its file name alone."""
    front = "evidence_file: Knowledge Base/Evidence/a.pdf\n"
    lines = "## Capture\n\n- File: a.pdf\n- SHA-256: 0123\n"
    assert passage("Scan", lines, front) == ("", True)
    assert passage("Scan", f"{lines}\n## Extracted text\n\nInvoice for a pump.\n", front) == ("Scan\n\nInvoice for a pump.", True)


@pytest.mark.parametrize("fields", [
    "From: Ada <ada@example.org>\nTo: Ben <ben@example.org>, Cleo <cleo@example.org>\nDate: Mon, 5 May 2025 10:00\nSubject: Pump",
    "# Pump\n\nCreated: 2025-05-05 10:00 UTC\nTags: garden, water\nSource: https://example.org/" + "a-long-link/" * 30,
], ids=["mail", "note"])
def test_an_imported_mail_or_note_opens_with_its_text_and_not_with_its_fields(encoder, fields):
    """The sender and the date filled the opening, so a mail was found by neither its subject's words nor its own."""
    text = f"{fields}\n\nThe seal of the pump leaks since Monday. {FILLER}"
    fence = adopt.fence_for(text)
    opening, _whole = passage("Pump", f"## Capture\n\n{fence}\n{text}\n{fence}\n")
    assert opening.startswith("Pump\n\nThe seal of the pump leaks since Monday.")


def test_a_saved_mail_file_opens_with_its_text_and_any_other_file_with_its_first_line(encoder):
    """A folder of mail files keeps each mail as an extraction, whose opening held the addresses."""
    text = f"From: Ada <ada@example.org>\nTo: Ben <ben@example.org>\n\nThe seal of the pump leaks. {FILLER}"
    body = f"## Extracted text\n\n{text}\n"
    mail, _whole = passage("Pump", body, "evidence_file: Knowledge Base/Evidence/a.eml\n")
    letter, _whole = passage("Pump", body, "evidence_file: Knowledge Base/Evidence/a.pdf\n")
    assert mail.startswith("Pump\n\nThe seal of the pump leaks.")
    assert letter.startswith("Pump\n\nFrom: Ada")


@pytest.mark.parametrize(("title", "starts"), [
    ("1734", "1734\n\nBoiler repair invoice\n\nHi Ben, please find it attached."),
    ("Boiler repair invoice", "Boiler repair invoice\n\nHi Ben, please find it attached."),
], ids=["a-file-name", "the-subject"])
def test_a_saved_mail_keeps_its_subject_where_the_title_is_another(encoder, title, starts):
    """The page of a saved mail is named after its file, so its subject was nowhere in the opening."""
    text = f"From: Ada <ada@example.org>\nSubject: Boiler repair invoice\n\nHi Ben, please find it attached. {FILLER}"
    opening, _whole = passage(title, f"## Extracted text\n\n{text}\n", "evidence_file: Knowledge Base/Evidence/1734.eml\n")
    assert opening.startswith(starts)


def test_a_text_that_begins_with_a_name_of_its_own_keeps_its_first_line(encoder):
    text = f"Question: how do I seal a pump?\n\n{FILLER}"
    opening, _whole = passage("Pump", f"## Capture\n\n```\n{text}\n```\n")
    assert opening.startswith("Pump\n\nQuestion: how do I seal a pump?")


def test_a_photo_opens_with_the_caption_that_its_owner_wrote(encoder):
    """A caption of an imported photo waited for the full pass, though the chats beside it were found."""
    front = "evidence_file: Knowledge Base/Evidence/a.jpg\n"
    lines = "## Capture\n\n- File: a.jpg\n- SHA-256: 0123\n\n## Description\n\nThe new pump by the pond.\n"
    assert passage("IMG 1", lines, front) == ("IMG 1\n\nThe new pump by the pond.", True)


@pytest.mark.parametrize("letter", ["x", "泵"], ids=["blob", "script_without_spaces"])
def test_a_first_word_that_is_longer_than_an_opening_is_cut(encoder, monkeypatch, letter):
    """No word ends inside the limit there: without a cut it is encoded whole, or the page has no opening."""
    monkeypatch.setattr(embeddings, "_token_counts", lambda texts: [len(text) for text in texts])
    opening, whole = passage("Blob", letter * 5000)
    assert not whole and set(opening.removeprefix("Blob\n\n")) == {letter}
    assert len(opening.removeprefix("Blob\n\n")) <= openings.OPENING_TOKENS


# --- When an opening is written --------------------------------------------------------------


def test_a_chat_is_found_by_its_subject_before_its_full_pass(stored, writer, encoder, small_turns):
    """An imported chat stayed out of the search by meaning for the hours that the whole import takes."""
    catch_up(stored)
    pages = import_chats(writer, range(12))

    while len(opened(stored)) + sum(proven(stored, rel) for rel in pages) < len(pages):
        assert vectors.drain(stored).opened
    assert sum(proven(stored, rel) for rel in pages) <= 2, "the openings come before the full passes"
    assert [hit_paths(stored, f"pump{number}")[:1] for number in range(12)] == [[rel] for rel in pages]

    catch_up(stored)
    assert all(proven(stored, rel) for rel in pages) and opened(stored) == set()
    expected = embeddings.chunk_text("Chat 3", chat(3).decode().partition("---\n# Chat 3\n")[2])
    assert chunk_texts(stored, pages[3])[-2:] == expected[-2:], "the full pass replaced the opening"


def test_a_few_new_pages_get_no_opening(stored, writer, encoder, small_turns):
    """One saved note would be encoded twice."""
    catch_up(stored)
    pages = import_chats(writer, range(4))
    assert vectors.drain(stored).opened == 0
    assert all(proven(stored, rel) for rel in pages)


def test_a_short_chat_is_encoded_in_full_in_place_of_an_opening(stored, writer, encoder, monkeypatch, small_turns):
    """Its opening holds all that it says, so the same text would be encoded twice."""
    catch_up(stored)
    short = import_pages(writer, {path_of(number): note(f"Chat {number}", f"Seal pump{number}.") for number in range(6)})
    long = import_chats(writer, range(6, 12))
    tried = watch_pages(monkeypatch)

    vectors.drain(stored)
    assert all(proven(stored, rel) for rel in short) and opened(stored) <= set(long)
    catch_up(stored)
    assert sorted(tried) == sorted([*short, *long]), "each page is encoded in full once"


def test_photos_without_text_get_no_opening_and_do_not_delay_the_chats(stored, writer, encoder, small_turns):
    catch_up(stored)
    photos = import_pages(writer, {
        f"Knowledge Base/Notes/Photos/{number}.md": (
            f"---\ntitle: Photo {number}\ntype: source\nevidence_file: Knowledge Base/Evidence/{number}.jpg\n---\n"
            f"# Photo {number}\n\n## Capture\n\n- File: {number}.jpg\n"
        ).encode()
        for number in range(6)
    })
    chats = import_chats(writer, range(2))
    vectors.drain(stored)
    assert set(chats) <= opened(stored) | {rel for rel in chats if proven(stored, rel)}
    assert not set(photos) & opened(stored)


def test_an_opening_never_replaces_what_the_sidecar_holds(stored, writer, encoder):
    """A second drain that comes late would put the one passage in the place of all the passages of a page."""
    catch_up(stored)
    index = index_of(stored)
    foreign_rows(index, MOVED, "Rows of another writer.")
    known = {rel: chunk_texts(stored, rel) for rel in (ALPHA, MOVED)}
    vector = encoder(["late"])[0]

    def late(*paths):
        return index.write_openings(
            [StoreOpening(rel, "basis", "late", vector) for rel in paths], identity=index.identity, still_due=list
        )

    assert late(*known) == 0
    assert {rel: chunk_texts(stored, rel) for rel in known} == known and opened(stored) == set()
    assert (late(path_of(1)), late(path_of(1))) == (1, 0)
    assert proven(stored, ALPHA)


def test_a_page_that_changes_while_its_opening_is_encoded_gets_none(stored, writer, encoder, monkeypatch, small_turns):
    """The record would name bytes that the store no longer holds, and nothing would make a current opening."""
    catch_up(stored)
    pages = import_chats(writer, range(8))
    real = vectors._encode_openings
    edits = [pages[2]]

    def encode(index, passages):
        while edits:
            commit(writer, chat(99), edits.pop())
        return real(index, passages)

    monkeypatch.setattr(vectors, "_encode_openings", encode)
    vectors.drain(stored)
    assert pages[2] not in opened(stored) and pages[3] in opened(stored)


def test_a_page_moved_during_an_import_keeps_its_vectors(stored, writer, encoder, small_turns):
    """An opening at the new path would stand where the old path's vectors go, so all of them were made again."""
    commit(writer, chat(50), BETA)
    catch_up(stored)
    old_texts = chunk_texts(stored, BETA)
    import_chats(writer, range(8))
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "import", moves=(write.PageMove(BETA, MOVED),)))
    import_chats(writer, range(8, 16))
    encoder.texts.clear()

    vectors.drain(stored, pages=4, audit_rows=4)
    assert MOVED not in opened(stored)
    catch_up(stored)
    assert chunk_texts(stored, MOVED) == old_texts and not set(old_texts) & set(encoder.texts)


@pytest.mark.parametrize("opened_first", [True, False])
def test_chats_that_are_filed_into_a_folder_while_they_wait_keep_an_opening(
    stored, writer, encoder, small_turns, opened_first,
):
    """Each moved chat left the search by meaning until the full pass, though no old vectors stood for it."""
    catch_up(stored)
    pages = import_chats(writer, range(12))
    if opened_first:
        vectors.drain(stored, pages=4, audit_rows=4)
        assert opened(stored)
    moved = {rel: rel.replace("/Chats/", "/Filed/") for rel in pages}
    keeps = {moved[rel] for rel in pages if proven(stored, rel)}  # these take the vectors of their old path
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "move", moves=tuple(write.PageMove(old, new) for old, new in moved.items())))
    for _ in range(3):
        vectors.drain(stored, pages=4, audit_rows=4)
    ready = opened(stored) | {rel for rel in moved.values() if proven(stored, rel)}
    assert set(moved.values()) - keeps <= ready
    assert sum(proven(stored, rel) for rel in moved.values()) < len(moved) / 2, "the openings come before the full passes"
    catch_up(stored)
    assert all(proven(stored, rel) for rel in moved.values()) and not opened(stored)


def test_chats_that_are_edited_while_they_wait_get_an_opening_of_the_new_text(stored, writer, encoder, small_turns):
    """An edit withheld the opening and nothing made another, so a bulk edit after an import hid all its chats."""
    pages = open_all(stored, writer, 12)
    assert len(pages) > 4
    import_pages(writer, {rel: chat(int(rel[-5:-3]) + 20) for rel in pages}, "tag")
    for _ in range(3):
        vectors.drain(stored, pages=4, audit_rows=4)
    for rel in pages:
        texts = chunk_texts(stored, rel)
        assert f"pump{int(rel[-5:-3]) + 20}" in " ".join(texts)
        assert proven(stored, rel) or (rel in opened(stored) and len(texts) == 1)


def test_a_bulk_edit_of_known_pages_writes_no_opening_and_keeps_their_vectors(stored, writer, encoder, small_turns):
    """An opening in the place of a known page takes its passages out of the sidecar, and all are encoded again."""
    pages = import_chats(writer, range(8))
    catch_up(stored)
    encoder.texts.clear()
    import_pages(writer, {path_of(number): chat(number, late=f"Changed {number}.") for number in range(8)}, "edit")

    drained = vectors.drain(stored)
    assert (drained.opened, drained.embedded) == (0, len(pages))
    assert not [text for text in encoder.texts if "little here" in text], "the unchanged passages keep their vectors"


def test_one_refused_opening_does_not_cost_the_others_theirs(stored, writer, encoder, small_turns):
    catch_up(stored)
    pages = import_chats(writer, range(8))
    encoder.refuse = "pump2 "
    vectors.drain(stored)
    done = opened(stored) | {rel for rel in pages if proven(stored, rel)}
    assert set(pages) - done == {pages[2]}


def test_openings_that_cannot_be_encoded_are_tried_again(stored, writer, encoder, monkeypatch, small_turns):
    """The look-ahead would pass the pages by while the encoder is down, and no later turn would come back to them."""
    catch_up(stored)
    pages = import_chats(writer, range(40))
    encoder.refuse = "pump"
    assert vectors.drain(stored, pages=2).opened == 0
    encoder.refuse = None
    drained = vectors.drain(stored)
    assert drained.opened == 8 and not vectors.withheld(stored, index_of(stored)).openings - set(pages)


# --- The order of work ----------------------------------------------------------------------


@pytest.mark.parametrize("command", ["tidy", "import"], ids=["another_command", "the_command_of_the_backlog"])
def test_a_note_saved_while_openings_wait_is_encoded_before_the_next_ones(
    stored, writer, encoder, monkeypatch, small_turns, command
):
    """A note that carries the name of the command that left the backlog waited behind all of its openings."""
    catch_up(stored)
    import_chats(writer, range(40))
    vectors.drain(stored)
    import_pages(writer, {ALPHA: HARBOUR}, command)
    encoder.texts.clear()

    vectors.drain(stored)
    first = next(at for at, text in enumerate(encoder.texts) if "harbour pilot" in text)
    assert proven(stored, ALPHA) and not [text for text in encoder.texts[:first] if "pump" in text]


def test_a_note_saved_between_two_groups_of_openings_is_encoded_before_the_second(
    stored, writer, encoder, monkeypatch, small_turns
):
    catch_up(stored)
    import_chats(writer, range(40))
    real, groups = vectors._open, []

    def open_group(*args):
        groups.append(proven(stored, ALPHA))
        if len(groups) == 1:
            import_pages(writer, {ALPHA: HARBOUR})
        return real(*args)

    monkeypatch.setattr(vectors, "_open", open_group)
    vectors.drain(stored)
    assert groups[1]


def test_a_full_pass_gives_way_to_a_note_saved_during_the_openings_but_only_once(
    stored, writer, encoder, monkeypatch, small_turns
):
    """A note saved while the last openings of a turn were made waited for the whole of a long imported recording. If
    the recordings always gave way, a page that is saved again and again would keep them from their full pass."""
    catch_up(stored)
    pages = import_chats(writer, range(40))
    real = vectors._open

    def open_group(*args):
        commit(writer, note("Alpha", f"Saved {len(saved)}."), ALPHA)
        saved.append(ALPHA)
        return real(*args)

    saved: list[str] = []
    monkeypatch.setattr(vectors, "OPENINGS_PER_TURN", 4)
    monkeypatch.setattr(vectors, "_open", open_group)
    tried = watch_pages(monkeypatch)
    vectors.drain(stored)
    passes = [rel for rel in tried if rel in pages]
    assert passes, "a stream of saves stopped the full passes"
    assert tried.index(ALPHA) < tried.index(passes[0]), "the saved note waited for the pass"


def test_a_page_that_rests_after_its_failures_gets_no_opening_and_no_attempt(
    stored, writer, encoder, monkeypatch, small_turns
):
    """A page that fails for good after a long attempt: a large import would take it up again with the new pages."""
    catch_up(stored)
    commit(writer, chat(99), BETA)
    encoder.refuse = "pump99"
    for _ in range(vector_coverage.FAILED_ATTEMPTS):
        catch_up(stored)
    assert vector_coverage.unready(stored).failed == {BETA}
    monkeypatch.setitem(vectors._RESTS, index_of(stored), {BETA: float("inf")})
    encoder.refuse = None
    tried = watch_pages(monkeypatch)

    import_chats(writer, range(12))
    catch_up(stored)
    assert BETA not in tried and BETA not in opened(stored) and not proven(stored, BETA)


def test_a_backlogs_own_pages_do_not_fill_the_places_of_new_saves(stored, writer, encoder, monkeypatch, small_turns):
    """Four full passes in each turn took longer than all the openings of the turn."""
    catch_up(stored)
    import_chats(writer, range(40))
    tried = watch_pages(monkeypatch)
    vectors.drain(stored)
    import_chats(writer, range(40, 50))
    vectors.drain(stored)
    assert len(tried) <= 2


def test_full_passes_keep_a_share_of_the_time_and_no_more(stored, writer, encoder, monkeypatch, small_turns):
    """Without a share, a stream of imports stops them for good. Without a bound, each turn spends most of its time
    on one of them."""
    catch_up(stored)
    clock = [0.0]
    monkeypatch.setattr(vectors, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    real = embeddings._encode_chunks

    def encode(index, chunks, known):
        clock[0] += sum(len(text.split()) for text in chunks or ())
        return real(index, chunks, known)

    monkeypatch.setattr(embeddings, "_encode_chunks", encode)
    spent = {"full": 0.0}
    real_rows = embeddings.parent_rows_from_source

    def full_pass(*args, **kwargs):
        began = clock[0]
        rows = real_rows(*args, **kwargs)
        clock[0] += 400  # its statements
        spent["full"] += clock[0] - began
        return rows

    monkeypatch.setattr(embeddings, "parent_rows_from_source", full_pass)
    shares = []
    for turn in range(12):
        import_chats(writer, range(turn * 8, turn * 8 + 8))
        began = clock[0]
        vectors.drain(stored)
        assert clock[0] > began
        shares.append(spent["full"] / clock[0])
    assert 0 < shares[-1] < 0.3, shares


def test_the_first_pass_makes_openings_too_also_for_a_page_imported_behind_its_place(
    stored, writer, encoder, small_turns
):
    """A new library has no first pass behind it when the import comes, and the pass goes by path."""
    pages = import_chats(writer, range(20, 40))
    vectors.drain(stored)
    assert index_of(stored).store_cursor() is None and opened(stored)
    early = import_chats(writer, [1])
    while set(pages) - opened(stored) - {rel for rel in pages if proven(stored, rel)}:
        assert vectors.drain(stored).opened
    assert proven(stored, early[0]) or early[0] in opened(stored)
    catch_up(stored)
    assert opened(stored) == set() and index_of(stored).store_cursor() is not None


# --- What ends an opening -------------------------------------------------------------------


def open_all(root, writer_, count: int = 8) -> list[str]:
    catch_up(root)
    pages = import_chats(writer_, range(count))
    vectors.drain(root)
    return [rel for rel in pages if rel in opened(root)]


def test_an_edit_withholds_the_opening_until_the_page_is_encoded_again(stored, writer, encoder, small_turns):
    rel = open_all(stored, writer)[0]
    number = int(rel[-5:-3])
    assert rel in hit_paths(stored, f"pump{number}")
    commit(writer, chat(77), rel)
    assert rel not in hit_paths(stored, f"pump{number}")
    catch_up(stored)
    assert hit_paths(stored, "pump77")[0] == rel


def test_an_earlier_release_ends_the_opening_of_a_page_that_it_writes(stored, writer, encoder, small_turns):
    """An earlier release knows no record. One left beside its rows would serve them as the opening of the page."""
    first, second = open_all(stored, writer)[:2]
    with closing(sqlite3.connect(index_of(stored).path)) as database, database:
        database.execute("DELETE FROM chunks WHERE file_path = ?", (first,))
        database.execute(
            "INSERT INTO chunks SELECT ?, 1, chunk_text, vector, file_mtime FROM chunks WHERE file_path = ?",
            (second, second),
        )
    assert not {first, second} & opened(stored)
    withheld = vectors.withheld(stored, index_of(stored))
    assert {first, second} <= withheld.paths and not {first, second} & withheld.openings
    catch_up(stored)
    assert proven(stored, first) and proven(stored, second)
    assert len(chunk_texts(stored, second)) > 2


def test_a_failed_full_pass_leaves_the_opening_findable_and_the_page_reported(stored, writer, encoder, small_turns):
    """Its rows went with the failure, or the page counted as waiting for good."""
    encoder.refuse = "unreadable"
    catch_up(stored)
    bad = path_of(3)
    import_pages(writer, {path_of(n): chat(n, late="unreadable" if n == 3 else "") for n in range(8)})
    catch_up(stored)
    for attempt in range(vector_coverage.FAILED_ATTEMPTS):
        stamp = index_of(stored).store_stamps([bad], with_owed=True)[bad]
        assert stamp.owed and hit_paths(stored, "pump3")[0] == bad, attempt
        catch_up(stored)
    found = vector_coverage.unready(stored)
    assert found.failed == {bad} and not found.waiting
    assert hit_paths(stored, "pump3")[0] == bad


def test_the_audits_take_a_page_with_only_its_opening_for_one_without_vectors(
    stored, writer, encoder, monkeypatch, small_turns
):
    """Two chats that open alike read as a contradiction, and a page that waits as one that was edited by hand."""
    pages = open_all(stored, writer)[:2]
    eligible = {rel: find_corpus.parse_page(stored / rel, 1.0, stored, content=chat(1)) for rel in (ALPHA, *pages)}
    monkeypatch.setattr(audit, "_sweep_pairs", lambda _root, _rows, _matrix, swept, *_rest: seen.append(set(swept)) or {})
    seen: list[set[str]] = []
    coverage: dict[str, str] = {}
    audit._proximity_contradictions(stored, eligible, coverage=coverage, enrich_sensing=False)
    assert (seen, coverage) == ([{ALPHA}], {"corpus_contradictions": "unknown"})

    for rel in pages:
        (stored / rel).parent.mkdir(parents=True, exist_ok=True)
        (stored / rel).write_bytes(chat(int(rel[-5:-3])))
    details = {finding.path: finding.detail for finding in audit._check_embedding_drift(stored)}
    assert all("external edit" not in details[rel] for rel in pages)

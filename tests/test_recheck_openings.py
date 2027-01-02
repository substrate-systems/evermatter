"""Independent probes of the openings: mail and notes from the real readers, moves, edits and a second writer. All invented."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from email.message import EmailMessage

import pytest
import test_vault_store_embeddings as embedded
from test_managed_collections_migration import coordinator_url, loopback_coordinator  # noqa: F401
from test_vault_store_embeddings import ALPHA, catch_up, chunk_texts, commit, hit_paths, index_of, proven
from test_vault_store_openings import chat, import_chats, import_pages, open_all, opened, path_of, small_turns  # noqa: F401

from evermatter import adopt, export_notes, export_transcripts, find_corpus, mail_text, source_formats
from evermatter.vault_store import openings, vectors, write

vault = embedded.vault
stored = embedded.stored
writer = embedded.writer
encoder = embedded.encoder

LONG = " ".join(["and then some more plain words"] * 20)


def opening(title, body, front=""):
    content = f"---\ntitle: {title}\ntype: source\n{front}---\n\n# {title}\n\n{body}".encode()
    page = find_corpus.parse_page(None, 1.0, None, content=content, resolved_relative="Knowledge Base/Sources/a.md")
    text, _whole = openings.opening_of(page)
    own = text.removeprefix(f"{title}\n\n")
    assert own in page.search_body, ("the excerpt is not in the page", own)
    return own


def captured(text):
    fence = adopt.fence_for(text)
    return f"## Capture\n\n{fence}\n{text}\n{fence}\n"


MAILS = [
    ("Beehive inspection in May", "Hello Runa,\n\nthe second hive has no queen. "),
    ("Re: Cello strings, and the bow: two questions about the rehair before the concert in the old town hall", "The A string snapped. "),
    ("堆肥の温度", "温度が下がりました。 The compost is cold again. "),
]


@pytest.mark.parametrize(("subject", "text"), MAILS, ids=["bees", "cello", "compost"])
@pytest.mark.parametrize("copies", [0, 30])
def test_open_a_mail_of_the_real_reader(encoder, subject, text, copies):
    message = EmailMessage()
    message["From"] = "Runa Example <runa@example.invalid>"
    message["To"] = ", ".join(f"Person {n} <p{n}@example.invalid>" for n in range(1 + copies))
    if copies:
        message["Cc"] = "someone@example.invalid"
    message["Date"] = "Mon, 05 May 2025 10:00:00 +0000"
    message["Subject"] = subject
    message.set_content(text + LONG)
    whole = mail_text.message_text(message)
    first = text.split("\n")[0].strip()
    assert opening(subject, captured(f"# {subject}\n\n{whole}")).startswith(first)
    assert opening("mail-0042", f"## Extracted text\n\n{whole}\n", "evidence_file: Knowledge Base/Evidence/mail-0042.eml\n"
                   ).startswith(f"{subject}\n\n{first}")


def test_open_other_texts_keep_their_first_words(encoder):
    chats = export_transcripts._transcript("Kites", [("You", None, "From: which wind speed can I fly?\n\n" + LONG), ("Helper", None, "Four.")])
    assert "From: which wind speed" in opening("Kites", captured(chats))
    assert opening("List", captured(f"To: buy eggs\nAlso: milk\n\n{LONG}")).startswith("To: buy eggs")
    assert opening("Plain", captured(f"Subject matter of the talk\n\n{LONG}")).startswith("Subject matter of the talk")
    names = openings._field_names()
    assert set(mail_text.HEADERS) < names and len(names) < 12, sorted(names)


def raw(root, *statements):
    with closing(sqlite3.connect(index_of(root).path)) as database, database:
        for statement, arguments in statements:
            database.execute(statement, arguments)


def test_open_an_edit_never_takes_the_rows_that_another_process_wrote_meanwhile(stored, writer, encoder, monkeypatch, small_turns):  # noqa: F811
    """The opening of an edited page replaces its old one. Another process finishes the page in full just before that."""
    pages = open_all(stored, writer, 12)
    import_pages(writer, {rel: chat(int(rel[-5:-3]) + 20) for rel in pages}, "tag")
    real, taken = vectors._encode_openings, []

    def encode(index, passages):
        made = real(index, passages)
        for passage in passages:
            if passage.path not in taken and len(taken) < 3:
                taken.append(passage.path)
                vector, = index_rows(stored, passage.path)
                raw(stored, ("DELETE FROM chunks WHERE file_path = ?", (passage.path,)), *(
                    ("INSERT INTO chunks VALUES (?, ?, ?, ?, 5.0)", (passage.path, number, f"full {number}", vector)) for number in range(3)))
        return made

    monkeypatch.setattr(vectors, "_encode_openings", encode)
    for _ in range(6):
        if not taken:
            vectors.drain(stored, pages=1, audit_rows=4)
    assert taken
    for rel in taken:
        texts = chunk_texts(stored, rel)
        assert proven(stored, rel) or texts == ["full 0", "full 1", "full 2"], (rel, texts)
    monkeypatch.setattr(vectors, "_encode_openings", real)
    catch_up(stored)
    assert all(proven(stored, rel) and len(chunk_texts(stored, rel)) > 1 for rel in pages)


def index_rows(root, rel):
    with closing(sqlite3.connect(index_of(root).path)) as database:
        return [vector for (vector,) in database.execute("SELECT vector FROM chunks WHERE file_path = ? LIMIT 1", (rel,))]


def moved_to(writer_, pages, old, new):
    paths = {rel: rel.replace(old, new) for rel in pages}
    write.commit(writer_, write.StoreChange(
        write.Origin.GOVERNED, "move", moves=tuple(write.PageMove(a, b) for a, b in paths.items())))
    return list(paths.values())


@pytest.mark.parametrize("edited", [False, True])
def test_open_chats_moved_twice_while_they_wait(stored, writer, encoder, small_turns, edited):  # noqa: F811
    catch_up(stored)
    known = import_pages(writer, {"Knowledge Base/Notes/Chats/Known.md": chat(60)})
    catch_up(stored)
    encoder.texts.clear()
    pages = import_chats(writer, range(12))
    vectors.drain(stored, pages=1, audit_rows=4)
    done = {rel for rel in pages if proven(stored, rel)}
    pages = moved_to(writer, [*pages, *known], "/Chats/", "/Filed/")
    if edited:
        import_pages(writer, {rel: chat(int(rel[-5:-3]) + 20) for rel in pages[:-1]}, "tag")
    pages = moved_to(writer, pages, "/Filed/", "/Done/")
    for _ in range(4):
        vectors.drain(stored, pages=1, audit_rows=4)
    ready = opened(stored) | {rel for rel in pages if proven(stored, rel)}
    takes = {rel.replace("/Chats/", "/Done/") for rel in (*done, *known)}
    assert set(pages) - takes <= ready and pages[-1] not in opened(stored), sorted(set(pages) - takes - ready)
    catch_up(stored)
    assert all(proven(stored, rel) for rel in pages) and not opened(stored)
    shift = 20 if edited else 0
    for rel in pages[:-1]:
        assert rel in hit_paths(stored, f"pump{int(rel[-5:-3]) + shift}")
    if not edited:
        assert not [text for text in encoder.texts if "pump60" in text], "the known page kept its vectors"


def test_open_a_bulk_edit_during_the_first_pass(stored, writer, encoder, small_turns):  # noqa: F811
    """The first pass goes by path and not by the audit trail; a page before its place is edited then."""
    pages = import_chats(writer, range(12))
    vectors.drain(stored, pages=1, audit_rows=4)
    assert opened(stored)
    import_pages(writer, {rel: chat(int(rel[-5:-3]) + 20) for rel in pages}, "tag")
    for _ in range(4):
        vectors.drain(stored, pages=1, audit_rows=4)
    late = [rel for rel in pages if f"pump{int(rel[-5:-3]) + 20}" not in " ".join(chunk_texts(stored, rel))]
    assert not late, late
    catch_up(stored)
    assert all(proven(stored, rel) for rel in pages) and proven(stored, ALPHA)


def test_open_a_single_edit_of_an_opened_chat(stored, writer, encoder, small_turns):  # noqa: F811
    pages = open_all(stored, writer, 12)
    commit(writer, chat(88), pages[-1])
    for _ in range(3):
        vectors.drain(stored, pages=1, audit_rows=4)
    assert "pump88" in " ".join(chunk_texts(stored, pages[-1])) and path_of(0)


def test_open_notes_of_the_real_reader(encoder):
    fmt = next(one for one in source_formats.formats(None) if one.words.get("tags") and one.words.get("source"))
    fields = (f"{fmt.words['created']}: 2025-05-05 10:00 UTC\n{fmt.words['updated']}: 2025-05-06 10:00 UTC\n"
              f"{fmt.words['tags']}: loom, wool\n{fmt.words['source']}: https://example.invalid/weave")
    for title, text in (("Loom", "The warp is too loose. "), ("Kayak", "The skeg sticks. "), ("Ferment", "Salt: two percent. ")):
        assert opening(title, captured(f"# {title}\n\n{fields}\n\n{text}{LONG}")).startswith(text.strip())
    assert export_notes is not None

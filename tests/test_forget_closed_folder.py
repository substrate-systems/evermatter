"""A folder that the owner has closed to assistants stays closed to `forget.find`, whatever store holds the text."""

from __future__ import annotations

import json
import pickle
import shutil
import sqlite3
import uuid
from contextlib import closing
from pathlib import Path

import pytest
from forget_world import KB, NOTES, page, state, write
from test_collection_store_typed_storage import migrate
from test_collection_store_writer import CID, manifest_text
from test_forget_find import find, found, home, parts, to_read  # noqa: F401 - home is a fixture

from evermatter import compiled_history, memory_refs, stored_words, write_intake, writer_lease
from evermatter.collection_store import connection
from evermatter.collection_store.writer import CollectionWriter
from evermatter.forget import find as find_module
from evermatter.governance.principal import library_scope, owner_principal, request_scope

IDENTITY = "0a1b2c3d-0000-4000-8000-00000000abcd"
REF = memory_refs.memory_ref(IDENTITY)
CLOSED = f"{KB}/Health"
#: Collections stand below one folder of their own.
RECORDS = f"{KB}/Records/Private/Work"
#: Where a page stood before it came to the closed folder.
BEFORE = f"{NOTES}/before.md"
#: No reply may hold this word while the folder is closed.
QUIET = "lanternfish"
#: The guide that every assistant gets.
SCHEMA = Path(find_module.__file__).parents[1] / "_scaffold" / "_Schema"
#: One text with the words, and one that only names a page with the words.
TEXTS = (f"Mira swims, {QUIET} one", f"She was wet in [[pool]], {QUIET} two")


def close(root):
    (root / KB / "_access.yaml").write_text("excluded:\n  - Health\n  - Records/Private\n", encoding="utf-8")


def ask_everything(root, *wordings, **arguments):
    """Every reply of a search with each place asked for in full, whether or not the list offers that."""
    find_module._runs.clear()
    replies = parts(root, *wordings, **arguments)
    [name] = find_module._runs
    references = [reference for reply in replies for reference in reply["diagnostics"]["places"]]
    for reference in references:
        mark = f"{name}:p{reference['number'] - 1}:0:0:{reference['check'][:16]}"
        while mark:
            replies.append(find(root, *wordings, next=mark, **arguments))
            mark = replies[-1]["to_read"].get("next")
    return replies


def listed(replies):
    return [entry for reply in replies for entry in reply["found"]]


# Every store that an owner declares.


def documents(folder, *fields):
    """A store of JSON files whose fields lead to the page."""
    def plant(root):
        for number, text in enumerate(TEXTS):
            write(root, f"{KB}/{folder}/{number}.json", json.dumps({**dict(fields), "note": text}))
    return plant


def lines(folder, name, **fields):
    def plant(root):
        where = folder(root)
        write(where, name, "".join(json.dumps({**fields, "note": text}) + "\n" for text in TEXTS))
    return plant


def rows(path, table, row):
    def plant(root):
        where = path(root)
        where.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(where)) as conn:
            for number, text in enumerate(TEXTS, 1):
                values = row(number, text)
                conn.execute(f"CREATE TABLE IF NOT EXISTS {table}({', '.join(values)})")
                conn.execute(f"INSERT INTO {table} VALUES ({', '.join('?' * len(values))})", tuple(values.values()))
            conn.commit()
    return plant


def saves(root):
    with write_intake._write(root, create=True) as conn:
        for number, text in enumerate(TEXTS):
            conn.execute(
                "INSERT INTO intake(id, command, arguments, principal, state, accepted_at, updated_at, next_attempt_at)"
                " VALUES (?, 'edit', ?, '{}', 'failed', 1, 1, 1)",
                (str(uuid.uuid5(uuid.NAMESPACE_URL, f"save {number}")), json.dumps({"path": f"{CLOSED}/pool-notes.md", "content": text})))


def collection(root, copy=None, form=None):
    with request_scope(owner_principal()), connection.open_writer(
            connection.store_path(root), lease_check=lambda: True) as handle, library_scope():
        writer = CollectionWriter(root, handle)
        writer.create_collection(f"{RECORDS}/_collection.md", manifest_text(), why="work", scaffold=False)
        if form is not None:
            assert form(writer) == "ready"
        for text in TEXTS:
            writer.append_record(CID, why=text, item={"title": text})
    if copy is not None:
        copy.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(connection.store_path(root))) as store, closing(sqlite3.connect(copy)) as other:
            store.backup(other)


def archive(root):
    write(state(root), f".collection-archive/{CID}/1/manifest.json", json.dumps(
        {"files": [{"path": f"{CLOSED}/Work/one.md"}], "note": TEXTS[0]}))
    for number, text in enumerate(TEXTS):
        write(state(root), f".collection-archive/{CID}/1/files/{CLOSED}/Work/{number}.md", page("Row", text))


def helper(root):
    from evermatter._hooks import evermatter_continuation_checkpoint as checkpoint

    folder = checkpoint.client_state_root(checkpoint.resolve_home("claude"), "claude") / "session"
    for name, text in zip(("current.json", "previous.json"), TEXTS, strict=True):
        write(folder, name, json.dumps({"summary": text}))


PLANTED = {
    "compiled-history": documents(f"_compiled/{IDENTITY}", ("parent_ref", REF), ("path", BEFORE)),
    "source-corrections": documents("_Sources/corrections", ("old_ref", REF)),
    "source-imports": documents("_Sources/imports", ("ref", REF), ("page", BEFORE)),
    "generated-fragments": documents("_Sources/generated/copies", ("opaque_source_refs", [REF])),
    "store-relationships": lines(lambda root: root, f"{CLOSED}/trunks.md.evermatter-relations.jsonl"),
    "write-intake-store": saves,
    "media-jobs-store": rows(lambda root: state(root) / ".media-jobs.sqlite", "jobs", lambda number, text: {
        "id": number, "binary_rel": f"{CLOSED}/talk.m4a", "result": text}),
    "review-state": lambda root: write(state(root), ".review-state.json", json.dumps({"reasons": TEXTS})),
    "leases": rows(lambda root: writer_lease.get_manager().config.state_dir / "idempotency-x.sqlite", "mutations", lambda number, text: {
        "key": number, "arguments": json.dumps({"title": "Pool"}),
        "result": pickle.dumps({"path": BEFORE, "leaf_result": {"ref": REF, "slug": text}})}),
    "logs": lambda root: lines(lambda _root: root.parent / "logs elsewhere", "writes.jsonl", written_path=f"{CLOSED}/trunks.md")(root),
    "helpers": helper,
    "memory": documents("_Schema/relation-reviews", ("page_identity", IDENTITY)),
    "collection-store": collection,
    "collection-archive": archive,
    "collection-replica": lambda root: collection(root, copy=root / KB / "_collections" / "store.sqlite"),
}


@pytest.fixture
def world(home):  # noqa: F811
    """Pages with the words in an open folder and one without them in the folder that will be closed."""
    write(home, f"{NOTES}/pool.md", page("Pool", "Mira swims."))
    write(home, BEFORE, page("Before", "Mira swims here."))
    write(home, f"{CLOSED}/trunks.md", page("Trunks", "Nothing.", IDENTITY))
    return home


@pytest.mark.parametrize("words", stored_words._declared(), ids=lambda words: words.family or words.folder)
def test_no_store_shows_a_text_of_a_closed_folder(world, words):
    """Defect: rows, saves, recordings and stored replies of a page in a closed folder are shown.

    The stores come from the declarations, so a new one fails here until it says how its text leads to a page."""
    PLANTED[words.family or words.folder](world)
    open_ = ask_everything(world, "Mira swims")
    assert QUIET in json.dumps(listed(open_)) and any(
        QUIET in entry.get("text", "") for reply in open_ for entry in reply["to_read"]["texts"])

    close(world)
    closed = ask_everything(world, "Mira swims")

    assert QUIET not in json.dumps(closed)
    # A place with the words is still named, and a linked text is counted as not read.
    assert sorted(entry["kind"] for entry in listed(open_)) == sorted(entry["kind"] for entry in listed(closed))
    assert any(entry.get("not_shown") for entry in listed(closed))
    last = next(reply for reply in closed if not reply["to_read"].get("next"))
    assert last["to_read"]["not_read"] > 0 and any("closed to assistants" in note for note in last["notes"])


@pytest.mark.parametrize("form", [migrate, lambda writer: writer.migrate_typed_encoding(CID)], ids=["typed", "native"])
def test_a_row_in_every_form_stays_closed(world, form):
    collection(world, form=form)
    close(world)

    assert QUIET not in json.dumps(ask_everything(world, "Mira swims"))


# The present place decides.


def version(root, recorded, text=f"Mira swims, {QUIET}."):
    return write(root, f"{compiled_history.history_dir(REF)}/20260130T000000Z-page.json", json.dumps({
        "version": 1, "parent_ref": REF, "path": recorded, "operation": "edit", "prior": {"source": page("Trunks", text, IDENTITY)}}))


def shown(root, path):
    [entry] = [entry for entry in listed(ask_everything(root, "Mira swims"))[: len(find(root, "Mira swims")["found"])]
               if entry.get("path") == path]
    return entry


def test_an_earlier_version_goes_with_its_page_into_and_out_of_a_closed_folder(home):  # noqa: F811
    """Defect: a version is judged by the path of its time, and its page has moved since."""
    write(home, BEFORE, page("Before", "Nothing."))
    path = version(home, BEFORE)
    write(home, f"{CLOSED}/trunks.md", page("Trunks", "Nothing.", IDENTITY))
    close(home)
    assert shown(home, path)["not_shown"] and QUIET not in json.dumps(ask_everything(home, "Mira swims"))

    (home / CLOSED / "trunks.md").rename(home / NOTES / "trunks.md")
    assert QUIET in shown(home, path)["text"]


@pytest.mark.parametrize("recorded", [BEFORE, f"{CLOSED}/gone.md"])
def test_what_leads_to_no_page_that_stands_is_not_shown(home, recorded):  # noqa: F811
    path = version(home, recorded)
    close(home)

    assert shown(home, path)["not_shown"] and QUIET not in json.dumps(ask_everything(home, "Mira swims"))


@pytest.mark.parametrize(("folder", "is_shown"), [(NOTES, True), (CLOSED, False)])
def test_a_bin_entry_is_judged_by_its_old_path(home, folder, is_shown):  # noqa: F811
    entry = write(home, f"{KB}/_trash/2026-02-01/100000-letter.md", page("Letter", f"Mira swims, {QUIET}."))
    write(home, f"{entry}.meta.json", json.dumps({"original_path": f"{folder}/letter.md", "why": f"Mira swims, {QUIET}"}))
    close(home)

    replies = ask_everything(home, "Mira swims")

    assert len(replies[0]["found"]) == 2
    assert (QUIET in json.dumps(replies)) is is_shown and ("letter" in json.dumps(replies)) is is_shown
    assert all(("not_shown" in place) is not is_shown for place in listed(replies))


@pytest.mark.parametrize(("target", "is_shown"), [
    (f"{NOTES}/pool.md", True), (f"{NOTES}/never.md", False), (f"{NOTES}/Pool.md", False), (f"{CLOSED}/never.md", False), (None, False)])
def test_a_failed_save_is_shown_only_when_its_target_stands_in_an_open_folder(home, target, is_shown):  # noqa: F811
    write(home, f"{NOTES}/pool.md", page("Pool", "Nothing."))
    arguments = {"content": f"Mira swims, {QUIET}."} | ({"path": target} if target else {"title": "Never"})
    with write_intake._write(home, create=True) as conn:
        conn.execute(
            "INSERT INTO intake(id, command, arguments, principal, state, accepted_at, updated_at, next_attempt_at)"
            " VALUES ('one', 'edit', ?, '{}', 'failed', 1, 1, 1)", (json.dumps(arguments),))
    assert QUIET in json.dumps(find(home, "Mira swims")["found"])
    close(home)

    replies = ask_everything(home, "Mira swims")

    assert ".write-intake.sqlite" in found(replies[0])
    assert (QUIET in json.dumps(replies)) is is_shown


def test_a_collection_that_moved_into_a_closed_folder_takes_its_rows_along(home):  # noqa: F811
    with request_scope(owner_principal()), connection.open_writer(
            connection.store_path(home), lease_check=lambda: True) as handle, library_scope():
        writer = CollectionWriter(home, handle)
        writer.create_collection(f"{KB}/Records/Work/_collection.md", manifest_text(), why="work", scaffold=False)
        writer.append_record(CID, why="add", item={"title": f"Mira swims, {QUIET}"})
    write(home, f"{RECORDS}/_collection.md", manifest_text())
    close(home)

    assert QUIET not in json.dumps(ask_everything(home, "Mira swims"))


def test_a_line_of_the_activity_log_and_of_an_index_follows_the_page_it_is_about(home):  # noqa: F811
    write(home, f"{CLOSED}/trunks.md", page("Trunks", "Nothing."))
    write(home, f"{KB}/Notes/pool.md", page("Pool", "Nothing."))
    (home / KB / "log.md").write_text(
        f"# Log\n\n## [2026-01-02] edit | Health/trunks\n\nMira swims, {QUIET}\n\n## [2026-01-01] edit | Notes/pool\n\nMira swims, open\n")
    (home / KB / "index.md").write_text(f"# Index\n\n- [[trunks]] - Mira swims, {QUIET}\n")
    close(home)

    replies = ask_everything(home, "Mira swims")

    assert QUIET not in json.dumps(replies)
    [log] = [entry for entry in replies[0]["found"] if entry["path"].endswith("log.md")]
    assert "Mira swims, open" in log["text"] and log["other_entries_not_shown"]


def test_a_folder_that_is_closed_between_two_parts_is_closed_in_the_second(home):  # noqa: F811
    """Defect: the verdict of the reading is used for every later part of the lists."""
    for number in range(30):
        write(home, f"{CLOSED}/letter-{number:02d}.md", page("Letter", f"Mira swims, {QUIET}. " + "Water. " * 900))
    write(home, f"{NOTES}/pool.md", page("Pool", "Mira swims."))
    for number in range(60):
        write(home, f"{CLOSED}/linked-{number:02d}.md", page("Letter", "[[pool]]"))
    first = find(home, "Mira swims")
    assert QUIET in json.dumps(first)
    close(home)

    replies = [find(home, "Mira swims", next=first["to_read"]["next"])]
    while mark := replies[-1]["to_read"].get("next"):
        replies.append(find(home, "Mira swims", next=mark))

    assert QUIET not in json.dumps(replies)
    assert any(entry.get("not_shown") for reply in replies for entry in reply["found"])
    assert not set().union(*map(to_read, replies)) and replies[-1]["to_read"]["not_read"] == 60


def test_nothing_is_looked_up_while_no_folder_is_closed(world, monkeypatch):
    from evermatter.forget import databases, homes

    collection(world)
    monkeypatch.setattr(homes.Homes, "learn", lambda *_: pytest.fail("the pages were looked up"))
    monkeypatch.setattr(databases.Database, "asked", lambda *_: pytest.fail("the store was asked"))

    assert QUIET in json.dumps(parts(world, "Mira swims"))


# What a place that is not shown says.


def test_a_name_with_the_words_in_a_closed_folder_is_not_in_the_reply(home):  # noqa: F811
    write(home, f"{CLOSED}/mira-swims.md", page("Mira swims", f"{QUIET}", IDENTITY))
    write(home, f"{CLOSED}/Mira swims/week.txt", "nothing")
    write(home, f"{CLOSED}/plain.md", page("Plain", f"Mira swims, {QUIET}"))
    broken = home / CLOSED / "mira-swims.gz"
    broken.write_bytes(b"\x1f\x8b broken")
    close(home)

    replies = ask_everything(home, "Mira swims")

    said = json.dumps([[reply["found"], reply["to_read"], reply["diagnostics"], reply["not_checked"]] for reply in replies]).lower()
    assert "mira-swims" not in said and "mira swims" not in said and QUIET not in said
    first = replies[0]["found"]
    assert "plain" not in said and "week" not in said and not any("path" in entry for entry in first)
    [named] = [entry for entry in first if "memory_id" in entry]
    assert named["memory_id"] == IDENTITY and named["inside"] == CLOSED and named["kind"] == "page" and named["not_shown"]
    assert len(first) == 4 and all(entry["folder"] == "memory folder" for entry in first)


def test_a_linked_page_in_a_closed_folder_is_counted_as_not_read_and_not_named(home):  # noqa: F811
    write(home, f"{NOTES}/pool.md", page("Pool", "Mira swims. [[bag]]"))
    write(home, f"{NOTES}/open.md", page("Open", "[[pool]]"))
    write(home, f"{CLOSED}/bag.md", page("Bag", QUIET))
    write(home, f"{CLOSED}/letter.md", page("Letter", f"{QUIET} [[pool]]"))
    close(home)

    [reply] = parts(home, "Mira swims")

    assert to_read(reply) == {f"{NOTES}/open.md"}
    assert reply["to_read"]["not_read"] == 2
    assert "letter.md" not in json.dumps(reply) and "bag.md" not in json.dumps(reply)


def steps_of(reply):
    return " ".join(reply["next_steps"])


def test_the_reply_says_what_to_do_about_the_places_that_a_closed_folder_hides(home):  # noqa: F811
    """Defect: the steps ask to mark a sentence in each place, and nobody can read it in a hidden one."""
    write(home, f"{NOTES}/pool.md", page("Pool", "Mira swims."))
    write(home, ".env", "created=Mira swims\n")
    write(home, f"{CLOSED}/walk.md", page("Walk", "Nothing."))
    close(home)
    # The key file is hidden as well, and no folder that the owner opens would show it.
    [reply] = parts(home, "Mira swims")
    assert len(reply["found"]) == 2 and "closed" not in steps_of(reply)

    for name in ("a", "b"):
        write(home, f"{CLOSED}/{name}.md", page("Letter", f"Mira swims, {name}."))
    [reply] = parts(home, "Mira swims")

    said = steps_of(reply)
    assert "in each place whose text is shown" in said and "in each place." not in said
    assert "2 places are named without the text" in said and "no hidden sentence can be cut" in said
    assert "the owner opens the folder and you search again" in said and "every assistant that uses this memory can read" in said
    assert "marked whole, unseen" in said
    assert "never changes or deletes a file that stands in a closed or write-protected folder" in said

    (home / KB / "_access.yaml").unlink()
    [reply] = parts(home, "Mira swims")
    assert len(reply["found"]) == 4 and "closed" not in steps_of(reply)


def test_the_hidden_places_are_counted_over_all_parts_of_the_list(home):  # noqa: F811
    for number in range(500):
        write(home, f"{CLOSED if number % 2 else NOTES}/{number}.md", page("Letter", "Mira swims."))
    close(home)

    replies, hidden = parts(home, "Mira swims"), 0

    assert len(replies) > 1
    for reply in replies:
        hidden += sum("not_shown" in entry for entry in reply["found"])
        assert not hidden or f"{hidden} places {'so far ' if reply is not replies[-1] else ''}are named without the text" in steps_of(reply)
    assert hidden == 250


def test_the_strongest_answer_names_what_was_left_unmarked_and_the_guide_says_the_same(home):  # noqa: F811
    """Defect: a place that nobody marked still holds the words, and the answer says that they are gone wherever they were found."""
    answer = find(home, "Mira swims")["strongest_answer"]
    guide = " ".join((SCHEMA / "references" / "vault-care.md").read_text(encoding="utf-8").split())

    for said in ("the words are gone from the places that were marked, and as whole words from the logs and lists that the program "
                 "cleans itself.", "Each found place that was left unmarked still holds them, so name it.",
                 "could still be there and was not read."):
        assert said in answer and said in guide
    assert "wherever they were found" not in answer + guide
    assert "each found place that you left unmarked" in steps_of(find(home, "Mira swims"))
    assert "no sentence can be cut in a place that is named without its text" in guide.lower()


def test_the_check_number_of_a_text_that_is_not_shown_says_nothing_about_it(home):  # noqa: F811
    """Defect: the number is made from the text alone, so somebody who guesses the text can prove it."""
    write(home, f"{NOTES}/pool.md", page("Pool", "Mira swims."))
    write(home, f"{CLOSED}/pool.md", page("Pool", "Mira swims."))
    write(home, ".env", "Mira swims")
    close(home)

    def checks():
        reply = find(home, "Mira swims")
        return {entry.get("path"): reference["check"] for entry, reference in
                zip(reply["found"], reply["diagnostics"]["places"], strict=True)}

    one, two = checks(), checks()

    assert one[f"{NOTES}/pool.md"] == two[f"{NOTES}/pool.md"]
    for hidden in (None, ".env"):
        assert one[hidden] != two[hidden] and len(one[hidden]) == 64
    assert one[None] != one[f"{NOTES}/pool.md"]


def test_a_secret_of_the_store_is_a_secret_in_its_copy(home):  # noqa: F811
    """Defect: the copy of the store in the memory folder shows the key that the store itself hides."""
    collection(home)
    store = connection.store_path(home)
    with closing(sqlite3.connect(store)) as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS kept(query_cursor_key TEXT, note TEXT)")
        conn.execute("INSERT INTO kept VALUES ('Mira swims zq81Nv7TfKe20Lx', 'a note')")
        conn.commit()
    copy = home / KB / "_collections" / "store.sqlite"
    copy.parent.mkdir(parents=True)
    shutil.copy(store, copy)

    replies = ask_everything(home, "Mira swims")

    assert {"collections.sqlite", f"{KB}/_collections/store.sqlite"} <= set().union(*map(found, replies))
    assert "zq81Nv7TfKe20Lx" not in json.dumps(replies)

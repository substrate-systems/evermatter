"""When `forget.find` says that it read everything, nothing is missing unnamed, and no stored file ends or floods it."""

from __future__ import annotations

import base64
import gzip
import json
import os
import pickle
import sqlite3
import time
import zlib
from contextlib import closing
from pathlib import Path

import pytest
from forget_world import KB, NOTES, database, every_byte, page, state, write
from test_forget_find import find, found, home, parts, to_read  # noqa: F401 - home is a fixture
from test_forget_order_and_parts import steps  # noqa: F401 - steps is a fixture

from evermatter import write_intake
from evermatter.forget import databases, folders, letters, reply, scan, unpack
from evermatter.forget import find as find_module
from evermatter.governance.principal import owner_principal, request_scope

WORDS = b"Mira swims"
LIMIT = 64 * 1024


def unmarked(data: bytes, order: str = "le") -> bytes:
    return data.decode().encode(f"utf-16-{order}")


def export(root: Path, name: str, data: bytes) -> str:
    path = root / KB / "exports" / name
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(data)
    return f"{KB}/exports/{name}"


def store(root: Path) -> Path:
    state(root).mkdir(parents=True, exist_ok=True)
    return state(root) / "collections.sqlite"


def not_checked(reply_):
    return {entry["path"] for entry in reply_["diagnostics"]["not_checked_paths"]}


# "Complete" is true, or the reply names what is missing.


@pytest.mark.parametrize("where", ["memory", "state", "log"])
def test_a_folder_that_cannot_be_listed_is_counted(home, tmp_path, monkeypatch, where):  # noqa: F811
    """Defect: it is taken for a link into the same folder and skipped without a word."""
    parent = {"memory": home / NOTES, "state": state(home), "log": tmp_path / "logs elsewhere"}[where]
    shut = parent / "shut"
    shut.mkdir(parents=True)
    (shut / "a.md").write_text("Mira swims")
    real = os.scandir

    def scandir(path):
        if Path(path) == shut:
            raise PermissionError
        return real(path)

    monkeypatch.setattr(folders.os, "scandir", scandir)
    reply_ = find(home, "Mira swims")

    assert reply_["not_checked"]["files"] == 1
    assert any(path.endswith("shut") for path in not_checked(reply_))


@pytest.mark.parametrize("suffix", databases.SIDECARS)
def test_a_text_named_like_a_side_file_of_a_database_is_read(home, suffix):  # noqa: F811
    """Defect: beside a text of 512 bytes, `minutes.txt-wal` is taken for a file of SQLite and skipped uncounted."""
    export(home, "minutes.txt", b"x" * 512)
    path = export(home, f"minutes.txt{suffix}", WORDS)

    assert found(find(home, "Mira swims")) == {path}


def with_bytes_after(root, kind, rest):
    if kind == "database":
        path = database(root / KB / "budget.sqlite", "a row")
        with path.open("ab") as stream:
            stream.write(rest + b"\0" * (4096 - len(rest)))
        return f"{KB}/{path.name}"
    packed = {"gzip": gzip.compress, "zlib": zlib.compress, "stored object": pickle.dumps}[kind](b"another text")
    return export(root, "part.bin", packed + rest)


KINDS = ["gzip", "zlib", "stored object", "database"]


@pytest.mark.parametrize("kind", KINDS)
def test_bytes_after_the_end_of_a_packed_text_are_searched_and_counted(home, kind):  # noqa: F811
    path = with_bytes_after(home, kind, b"\nand Mira swims there")

    reply_ = find(home, "Mira swims")

    [entry] = reply_["found"]
    assert entry["path"] == path and "Mira swims" in entry["text"]
    assert path in not_checked(reply_)


@pytest.mark.parametrize("kind", KINDS)
def test_zero_bytes_after_the_end_only_fill_a_block(home, kind):  # noqa: F811
    with_bytes_after(home, kind, b"\0" * 16)

    assert find(home, "Mira swims")["not_checked"]["files"] == 0


SHORT = {
    "gzip": gzip.compress, "zlib": zlib.compress, "stored object": pickle.dumps, "two bytes": unmarked,
    "two bytes, other order": lambda data: unmarked(data, "be"), "no text": lambda data: b"\xff\x01" + data + b"\xfe\x9c",
}


@pytest.mark.parametrize("pack", SHORT.values(), ids=SHORT)
@pytest.mark.parametrize("place", ["cell", "base64 in a field", "base64 in a sentence"])
def test_a_short_packed_value_is_opened_before_it_is_taken_for_a_key(home, pack, place):  # noqa: F811
    """Defect: a value under 256 bytes that is no text is dropped unseen."""
    data = pack(WORDS)
    assert len(data) < unpack.OPAQUE_BYTES
    written = base64.b64encode(data).decode()
    if place == "cell":
        database(home / KB / "budget.sqlite", "nothing", blob=data)
    else:
        text = json.dumps({"kept": written}) if place == "base64 in a field" else f"It was {written} then."
        export(home, "kept.txt", text.encode())

    reply_ = find(home, "Mira swims")

    assert len(reply_["found"]) == 1 and "Mira swims" in reply_["found"][0]["text"]
    assert reply_["not_checked"]["files"] == 0


@pytest.mark.parametrize("order", ["le", "be"])
@pytest.mark.parametrize("text", ["On Monday\nMira swims.\n", "Вчера Мира плавает в море.\n"])
def test_a_text_in_two_bytes_without_a_mark_is_read(home, order, text):  # noqa: F811
    path = export(home, "old.txt", unmarked(text.encode(), order))

    reply_ = find(home, "Mira swims", "Мира плавает")

    assert found(reply_) == {path} and text.strip().splitlines()[-1] in reply_["found"][0]["text"]
    assert "\0" not in reply_["found"][0]["text"]


# Files that move or change while a search takes many calls.


def between_calls(steps, root, change, each=60):  # noqa: F811
    """All replies of a search, with `change` made after each call that did not end it."""
    replies = [steps(each, lambda: find(root, "Mira swims"))]
    while mark := replies[-1]["to_read"].get("next"):
        change(len(replies))
        replies.append(steps(each, lambda mark=mark: find(root, "Mira swims", next=mark)))
        assert len(replies) < 500
    assert len(replies) > 3
    return replies


@pytest.fixture
def weather(home):  # noqa: F811
    for number in range(40):
        write(home, f"{NOTES}/m-{number:02d}.md", page("Weather", "Rain."))
    (home / f"{NOTES}/a").mkdir()
    (home / f"{NOTES}/z").mkdir()
    return home


def test_a_page_that_moves_to_and_fro_during_the_search_is_found(weather, steps):  # noqa: F811
    """Defect: a page that moves from an unread folder into one that was read is in neither, and the search ends as complete."""
    early, late = weather / NOTES / "a" / "pool.md", weather / NOTES / "z" / "pool.md"
    late.write_text(page("Pool", "Mira swims."))
    moves = []

    def move(call):
        if call <= 6:
            here, there = (late, early) if late.exists() else (early, late)
            here.rename(there)
            moves.append(there)

    replies = between_calls(steps, weather, move)

    assert len(moves) >= 3
    here = (late if late.exists() else early).relative_to(weather).as_posix()
    assert here in set().union(*map(found, replies)) | not_checked(replies[-1])


def test_a_page_that_gets_the_words_after_it_was_read_is_found(weather, steps):  # noqa: F811
    first = weather / NOTES / "a" / "pool.md"
    first.write_text(page("Pool", "Nothing yet."))

    replies = between_calls(steps, weather, lambda call: call == 3 and first.write_text(page("Pool", "Now Mira swims.")))

    entries = [entry for reply_ in replies for entry in reply_["found"] if entry["path"].endswith("a/pool.md")]
    assert len(entries) == 1 and "Now Mira swims." in entries[0]["text"]


def test_the_newer_reading_replaces_the_older_one(weather, steps):  # noqa: F811
    """A page that lost its link to a found page is not listed for it, and one that got a link is."""
    write(weather, f"{NOTES}/z/pool.md", page("Pool", "Mira swims."))
    lost, got = weather / NOTES / "a" / "lost.md", weather / NOTES / "a" / "got.md"
    lost.write_text(page("Lost", "[[pool]]"))
    got.write_text(page("Got", "Nothing."))

    def change(call):
        if call == 3:
            lost.write_text(page("Lost", "Nothing."))
            got.write_text(page("Got", "She was wet. [[pool]]"))

    replies = between_calls(steps, weather, change)

    assert set().union(*map(to_read, replies)) == {f"{NOTES}/a/got.md"}


def test_a_waiting_save_that_becomes_a_page_is_found_as_the_page(weather, steps):  # noqa: F811
    with write_intake._write(weather, create=True) as conn:
        conn.execute(
            "INSERT INTO intake(id, command, arguments, principal, state, accepted_at, updated_at, next_attempt_at)"
            " VALUES ('one', 'remember', ?, '{}', 'queued', 1, 1, 1)", (json.dumps({"title": "Pool", "content": "Mira swims"}),))

    def save(call):
        if call == 3:
            with write_intake._write(weather, create=True) as conn:
                conn.execute("DELETE FROM intake")
            write(weather, f"{NOTES}/a/pool.md", page("Pool", "Mira swims"))

    replies = between_calls(steps, weather, save)

    assert f"{NOTES}/a/pool.md" in set().union(*map(found, replies))


def test_a_file_that_comes_between_two_halves_of_another_lists_no_text_twice(home, steps):  # noqa: F811
    write(home, f"{NOTES}/pool.md", page("Pool", "Mira swims."))
    linked = [f"[[pool]] {number}" for number in range(5)]
    database(home / KB / "budget.sqlite", *linked, *(f"row {number}" for number in range(400)))
    between = home / KB / "a.sqlite"
    find_module._runs.clear()

    def add(_call):
        [run] = find_module._runs.values()
        # A database of the person is read in the second pass, which has kept some of its rows by now.
        if run.rank == 1 and run.inside and not between.exists() and any(
            text.at.table and text.at.file == run.reading for text in run.ties.texts
        ):
            database(between, "nothing")

    replies = between_calls(steps, home, add)

    assert between.exists()
    texts = [entry["text"] for reply_ in replies for entry in reply_["to_read"]["texts"] if entry["path"].endswith("budget.sqlite")]
    assert len(texts) == len(set(texts)) == 5


def test_a_search_in_one_call_reads_nothing_twice_and_leaves_the_files_as_they_are(home, tmp_path, monkeypatch):  # noqa: F811
    write(home, f"{NOTES}/pool.md", page("Pool", "Nothing."))
    database(store(home), "a row", "another", wal=True)
    find(home, "Mira swims")  # makes the files of the process itself
    read = []
    unit, row = scan.Scan.unit, databases.Database._row
    monkeypatch.setattr(scan.Scan, "unit", lambda self, file, kind, at: read.append((file.path, at.start)) or unit(self, file, kind, at))
    monkeypatch.setattr(databases.Database, "_row", lambda self, table, number, cells: read.append(
        (self.path, table.name, number, repr(cells))) or row(self, table, number, cells))
    before = every_byte(tmp_path, state(home))
    with request_scope(owner_principal()):
        reply_ = find_module.find(home, ["Mira swims"])

    assert reply.LAST_LOOK in reply_["notes"]
    assert read and len(read) == len(set(read))
    assert every_byte(tmp_path, state(home)) == before


def test_the_last_look_leaves_out_what_the_program_builds_again(home, steps):  # noqa: F811
    """Defect: a running program changes its search files all the time, and each search reads them twice."""
    state(home).mkdir(parents=True, exist_ok=True)
    path = database(state(home) / ".lexical.sqlite", *(f"part {number}" for number in range(400)))
    opened, real = [], databases.opened

    def change(_call):
        os.utime(path, ns=(time.time_ns(), time.time_ns()))
        if ".lexical.sqlite" in opened and not (state(home) / "-late.sqlite").exists():
            database(state(home) / "-late.sqlite", "a row")

    def count(where, *rest, **named):
        opened.append(Path(where).name)
        return real(where, *rest, **named)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(databases, "opened", count)
        between_calls(steps, home, change)

    # Read once from its first to its last row: the last look comes after the page that is new in it.
    assert ".lexical.sqlite" in opened and ".lexical.sqlite" not in opened[opened.index("-late.sqlite") :]


# Rows and parts.


def test_rows_are_told_apart_whatever_names_and_keys_their_table_has(tmp_path):
    """Defect: a column named `rowid` hides the number of the row, so a reading that goes on skips or repeats rows."""
    path = tmp_path / "a.sqlite"
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("CREATE TABLE a(rowid TEXT, words TEXT)")
        conn.execute("CREATE TABLE b(RowID TEXT, _rowid_ TEXT, words TEXT)")
        conn.execute("CREATE TABLE c(name TEXT PRIMARY KEY, words TEXT)")
        conn.execute("CREATE TABLE d(name TEXT, part INTEGER, words TEXT, PRIMARY KEY(name, part)) WITHOUT ROWID")
        for number in range(6):
            conn.execute("INSERT INTO a VALUES ('same', ?)", (f"a{number}",))
            conn.execute("INSERT INTO b VALUES ('same', 'same', ?)", (f"b{number}",))
            conn.execute("INSERT INTO c VALUES (NULL, ?)", (f"c{number}",))
            conn.execute("INSERT INTO d VALUES ('one', ?, ?)", (number, f"d{number}"))
        conn.commit()

    with databases.opened(path, lambda: False) as contents:
        for table in contents.tables[1:]:
            whole = list(contents.rows(table))
            assert len({row.address for row in whole}) == len(whole) == 6
            for number, row in enumerate(whole):
                assert [later.address for later in contents.rows(table, row.after)] == [later.address for later in whole[number + 1 :]]
                assert contents.row(table.name, row.address).cells["words"] == row.cells["words"]
        assert not contents.partial


def test_a_table_whose_rows_nothing_tells_apart_is_searched_and_counted(home):  # noqa: F811
    with closing(sqlite3.connect(store(home))) as conn:
        conn.execute("CREATE TABLE odd(rowid TEXT, _rowid_ TEXT, oid TEXT, name TEXT PRIMARY KEY)")
        conn.executemany("INSERT INTO odd VALUES (?, 'x', 'x', NULL)", [("one",), ("two",)])
        conn.execute("INSERT INTO odd VALUES ('x', 'x', 'x', 'Mira swims')")
        conn.commit()

    reply_ = find(home, "Mira swims")

    assert found(reply_) == {"collections.sqlite"} == not_checked(reply_)


@pytest.mark.parametrize("gap", ["\n", " \r\n\n   \n", "\n" + "   \n" * 60])
def test_words_across_the_cut_between_two_parts_of_a_long_text_are_found_once(home, monkeypatch, gap):  # noqa: F811
    """Defect: a long text is read in parts, and "Mira" ends one part while "swims" begins the next."""
    monkeypatch.setattr(scan, "WINDOW_BYTES", 3000)
    line = "a line about the weather\n"
    for shift in range(0, 26, 5):
        ahead = 119
        text = line * ahead + "x" * shift + " then Mira" + gap + "swims away\n" + line * 200
        export(home, "long.log", text.encode())

        entries = [entry for reply_ in parts(home, "Mira swims") for entry in reply_["found"]]

        assert [number for entry in entries for number in entry["where"]][:1] == [f"line {ahead + 1}"], shift
        assert len(entries) == 1 and "Mira" in entries[0]["text"], shift


def test_a_place_where_two_parts_overlap_is_counted_once(home, monkeypatch):  # noqa: F811
    monkeypatch.setattr(scan, "WINDOW_BYTES", 3000)
    lines = [f"line {number} about Mira swims {base64.b64encode(b'Mira swims every week').decode()}" for number in range(300)]
    export(home, "long.log", "\n".join(lines).encode())

    entries = [entry for reply_ in parts(home, "Mira swims") for entry in reply_["found"]]

    where = [number for entry in entries for number in entry["where"]]
    assert len(entries) > 3 and len(where) == len(set(where))
    assert len(where) + sum(entry.get("where_left_out", 0) for entry in entries) == 300


@pytest.mark.parametrize("name", ["collections-derived.sqlite", "budget.sqlite"])
def test_a_database_of_the_person_is_read_as_an_ordinary_one(home, name):  # noqa: F811
    """Defect: a file with the name or with two table names of the record store is taken for the store."""
    path = home / KB / name
    with closing(sqlite3.connect(path)) as conn:
        if name == "budget.sqlite":
            conn.execute("CREATE TABLE collections(collection_id TEXT, encoding TEXT)")
            conn.execute(
                "CREATE TABLE typed_encoding_mappings(collection_id, generation, layout_json, layout_hash, state)")
            conn.execute("CREATE TABLE query_projection_mappings(collection_id, generation, plan_json, plan_hash, state)")
        conn.execute("CREATE TABLE cq_notes(words TEXT)")
        conn.execute("INSERT INTO cq_notes VALUES ('Mira swims')")
        conn.commit()

    [entry] = find(home, "Mira swims")["found"]

    assert entry["path"] == f"{KB}/{name}" and entry["text"] == "[words] Mira swims"


def test_deleted_rows_are_named_only_when_a_database_was_read_and_no_answer_denies_them(home, monkeypatch):  # noqa: F811
    write(home, f"{NOTES}/pool.md", page("Pool", "Mira swims."))

    def search():
        with request_scope(owner_principal()):
            return find_module.find(home, ["Mira swims"])

    with monkeypatch.context() as patch:
        patch.setattr(databases, "may_be_database", lambda *_: False)
        assert reply.DELETED_ROWS not in search()["notes"]
    database(store(home), "a row")
    after = search()
    assert after["notes"].count(reply.DELETED_ROWS) == 1
    assert "but for what the notes say can still be there" in after["strongest_answer"]


# No stored file ends the search.


def empty_store(root):
    with closing(sqlite3.connect(store(root))) as conn:
        conn.execute("CREATE TABLE collections(collection_id TEXT)")
        conn.execute("CREATE TABLE typed_encoding_mappings(collection_id TEXT, generation INTEGER, layout_json TEXT)")
        conn.execute("INSERT INTO typed_encoding_mappings VALUES (NULL, NULL, NULL)")
        conn.commit()


ODD = {
    "an object that is no list": lambda root: export(root, "odd.bin", b"\x80\x04\x7dK\x01a."),
    "a number of 5,000 digits": lambda root: export(root, "odd.bin", pickle.dumps(10**5000)),
    "tables of the store with nothing in them": empty_store,
    "a memo without an end": lambda root: export(root, "odd.bin", b"\x80\x04Nr\xff\xff\xff\x7f."),
    "a key of a million levels": lambda root: export(root, "odd.bin", b"\x80\x04}(N" + b"\x85" * 1_000_000 + b"K\x01u."),
    "a key that takes years to hash": lambda root: export(
        root, "odd.bin", b"\x80\x04}(N" + b"".join(b"q%ch%c\x86" % (n, n) for n in range(90)) + b"K\x01u."),
}


@pytest.mark.parametrize("plant", ODD.values(), ids=ODD)
def test_an_odd_file_does_not_end_the_search(home, plant):  # noqa: F811
    path = write(home, f"{NOTES}/pool.md", page("Pool", "Mira swims."))
    plant(home)

    assert found(find(home, "Mira swims")) == {path}


@pytest.mark.parametrize("failure", [ValueError, MemoryError, RecursionError, KeyError, sqlite3.Error])
@pytest.mark.parametrize("name", ["b.md", "b.sqlite", "b.gz", "b.bin", "b.jsonl"])
def test_whatever_one_file_makes_its_reader_raise_the_others_are_read(home, monkeypatch, failure, name):  # noqa: F811
    paths = {write(home, f"{NOTES}/{letter}.md", page("Pool", "Mira swims.")) for letter in "ac"}
    odd = home / NOTES / name
    if name.endswith("sqlite"):
        database(odd, "Mira swims")
    else:
        odd.write_bytes({"b.gz": gzip.compress, "b.bin": pickle.dumps}.get(name, bytes)(WORDS))
    real = unpack.texts

    def texts(text, *rest):
        if text == "Mira swims":
            raise failure("Mira swims")
        return real(text, *rest)

    monkeypatch.setattr(unpack, "texts", texts)
    reply_ = find(home, "Mira swims")

    assert found(reply_) == paths and f"{NOTES}/{name}" in not_checked(reply_)


def test_a_stored_object_is_read_and_runs_nothing(tmp_path, monkeypatch):
    """The stream names `os.system`; it drops one text and gives another one to an object of an unknown class."""
    monkeypatch.chdir(tmp_path)

    def text(value):
        return b"X" + len(value).to_bytes(4, "little") + value

    stream = (b"\x80\x02" + text(b"Mira swims") + b"0(" + b"cos\nsystem\n" + text(b"touch ran") + b"\x85R"
              + b"cinvented\nThing\n)\x81}" + text(b"said") + text(b"she is wet") + b"sbt.")
    allowance = unpack.Allowance()

    pieces = list(unpack.pieces(stream, allowance))

    texts = [piece.text for piece in pieces if not piece.binary]
    assert {"touch ran", "os.system", "said", "she is wet", "invented.Thing"} <= set(texts)
    assert not (tmp_path / "ran").exists() and not allowance.opaque
    assert any(letters.Wordings(["Mira swims"]).lines(piece.text) for piece in pieces)


@pytest.mark.parametrize("stream", [b"\x80\x02P1\n.", b"\x80\x02\x82\x01."], ids=["persistent id", "extension registry"])
def test_what_a_stored_object_asks_for_from_outside_is_refused(stream, monkeypatch):
    import copyreg

    monkeypatch.setitem(copyreg._inverted_registry, 1, ("os", "system"))
    monkeypatch.setitem(copyreg._extension_cache, 1, os.system)
    allowance = unpack.Allowance()

    assert [piece.binary for piece in unpack.pieces(stream, allowance)] == [True] and allowance.opaque


def test_rows_that_name_nothing_are_not_kept_and_one_file_cannot_flood_the_search(home, monkeypatch):  # noqa: F811
    """Defect: each of 300,000 rows of one letter stays in memory until the search ends."""
    kept, real = [], scan.Ties.add
    monkeypatch.setattr(scan.Ties, "add", lambda self, text: kept.append(text.at) or real(self, text))
    monkeypatch.setattr(scan, "MAX_TEXTS", 50)
    database(store(home), *("x" for _ in range(3000)), "Mira swims")
    reply_ = find(home, "Mira swims")
    assert found(reply_) == {"collections.sqlite"} and not_checked(reply_) == set()
    assert sum(at.table != 0 for at in kept) < 30

    database(state(home) / ".write-intake.sqlite", *(f"[[page {number}]]" for number in range(3000)), "Mira swims")
    kept.clear()
    reply_ = find(home, "Mira swims")
    assert ".write-intake.sqlite" in not_checked(reply_) and ".write-intake.sqlite" in found(reply_)
    assert sum(at.table != 0 for at in kept) < 80


def test_a_finished_search_keeps_only_what_its_lists_need(home):  # noqa: F811
    for number in range(80):
        write(home, f"{NOTES}/letter-{number}.md", page("Letter", f"[[pool]] [[other-{number}]]"))
    write(home, f"{NOTES}/pool.md", page("Pool", "Mira swims."))
    find_module._runs.clear()

    first = find(home, "Mira swims")

    [run] = find_module._runs.values()
    assert not (run.ties.texts or run.ties.said or run.looks or run.media or run.homes or run.done)
    assert len(run.ties._all.whole) < 5
    assert len(to_read(find(home, "Mira swims", next=first["to_read"]["next"]))) == 30


def test_a_finished_search_goes_after_half_an_hour_and_a_running_one_is_not_pushed_out(home, steps, monkeypatch):  # noqa: F811
    """Defect: four newer searches push out the one that is still running, and a finished one is kept for good."""
    for number in range(40):
        write(home, f"{NOTES}/m-{number:02d}.md", page("Weather", "Rain."))
    find_module._runs.clear()
    running = steps(60, lambda: find(home, "Mira swims"))
    for wording in ("one two", "three four", "five six", "seven eight"):
        find(home, wording)
    assert running["to_read"]["next"].partition(":")[0] in find_module._runs
    assert len(find_module._runs) == 4

    now = time.monotonic()
    monkeypatch.setattr(find_module.time, "monotonic", lambda: now + 1700)
    find_module._sweep()
    assert len(find_module._runs) == 4
    monkeypatch.setattr(find_module.time, "monotonic", lambda: now + 1900)
    find_module._sweep()
    assert list(find_module._runs) == [running["to_read"]["next"].partition(":")[0]]


# What is shown holds the words, and a reply stays under 64 KB.


def in_utf8(reply_) -> int:
    return len(json.dumps(reply_, ensure_ascii=False).encode())


LONG = "The river stood high that day. " * 200
FIELD = LONG[:3900]


@pytest.mark.parametrize("text", [
    json.dumps({"notes": [f"a short note of no weight {number}" for number in range(400)] + ["Mira swims"]}),
    json.dumps({"entry": {**{f"field {number}": f"{number} {FIELD}" for number in range(4)}, "note": "Mira swims"}}),
    json.dumps({"note": LONG + "Mira" + " " * 6000 + "swims" + LONG}),
    LONG + "\n\nHere Mira\n\nswims.\n\n" + LONG,
    json.dumps({"x" * 3000: "one", "note": "Mira swims"}),
], ids=["many short texts", "four long fields before", "a wide gap", "an empty line between", "a long name before"])
def test_the_shown_text_of_an_export_holds_the_words(home, text):  # noqa: F811
    """Defect: the first 12,000 signs of an export are shown, and the words come after them."""
    export(home, "all.json", text.encode())

    [entry] = find(home, "Mira swims")["found"]

    assert "mira swims" in " ".join(entry["text"].split()).lower()


def deep(name, count):
    def nest(number):
        value = f"Mira swims {number}"
        for level in range(7):
            value = {f"{number}-{level}{name}"[:90]: value}
        return value
    return json.dumps([nest(number) for number in range(count)], ensure_ascii=False)


@pytest.mark.parametrize("plant", [
    lambda root: export(root, "a.json", deep("длинноеимяполя" * 9, 60).encode()),
    lambda root: export(root, "a.json", deep("水" * 90, 60).encode()),
    lambda root: export(root, "a.json", json.dumps({str(number) + "水" * 80: f"Mira swims {number}" for number in range(300)}, ensure_ascii=False).encode()),
    lambda root: [write(root, f"{NOTES}/{number}{'水' * 70}/{'泳' * 70}.md", page("Pool", "Mira swims. " + "水が冷たい。" * 900)) for number in range(12)],
    lambda root: database(store(root), *(f"[[pool]] {'水が冷たい。' * 900}" for _ in range(20)), "Mira swims"),
    lambda root: [export(root, f"{number}{'水' * 70}.gz", b"\x1f\x8b broken") for number in range(60)],
], ids=["deep names", "deep names of three bytes", "names of three bytes", "long paths", "rows", "files that are not checked"])
def test_the_largest_reply_of_each_kind_stays_under_the_limit(home, plant):  # noqa: F811
    write(home, f"{NOTES}/pool.md", page("Pool", "Mira swims."))
    plant(home)

    replies = parts(home, "Mira swims")

    full = [entry["full"] for reply_ in replies for entry in reply_["found"] if "full" in entry]
    replies += [find(home, "Mira swims", next=mark) for mark in full[:20]]
    assert max(map(in_utf8, replies)) <= LIMIT


def test_many_unknown_pages_are_counted_in_the_note_and_not_all_named(home):  # noqa: F811
    write(home, f"{NOTES}/pool.md", page("Pool", "Mira swims."))

    reply_ = find(home, "Mira swims", known=[f"nowhere-{number}.md" for number in range(20_000)])

    [note] = [note for note in reply_["notes"] if note.startswith("Known page")]
    assert "19980 more" in note and in_utf8(reply_) <= LIMIT


def test_a_text_that_is_too_slow_to_show_is_named_at_once_with_its_place(home, monkeypatch):  # noqa: F811
    """Defect: it is listed as an unknown place without a path, and only after a second call."""
    paths = [write(home, f"{NOTES}/{name}.md", page("Pool", "Mira swims.")) for name in "ab"]
    real = scan.Scan.again

    def again(self, at, kind):
        if self.places.file(at.file).rel == paths[0]:
            raise unpack.Stopped
        return real(self, at, kind)

    monkeypatch.setattr(scan.Scan, "again", again)
    slow, other = [entry for reply_ in parts(home, "Mira swims") for entry in reply_["found"]]

    assert (slow["kind"], slow["folder"], slow["path"]) == ("page", "memory folder", paths[0])
    assert "too slow to show" in slow["not_shown"] and other["path"] == paths[1]

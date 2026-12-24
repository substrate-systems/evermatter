"""What the search for a statement can read: letters, packed text, databases, saved originals and bounds."""

from __future__ import annotations

import base64
import gzip
import json
import os
import sqlite3
import unicodedata
from contextlib import closing
from pathlib import Path

import pytest
from forget_world import KB, NOTES, database, every_byte, page, state, write
from test_forget_find import find, found, home  # noqa: F401 - home is a fixture

from evermatter import request_budget, writer_lease
from evermatter.forget import databases, folders, letters, unpack
from evermatter.forget.find import find as search
from evermatter.forget.folders import HELPERS_ELSEWHERE
from evermatter.governance.principal import owner_principal, request_scope


def places(reply):
    return {(entry["folder"], entry["path"]): entry for entry in reply["found"]}


def holds(text: str, *wordings: str) -> bool:
    return bool(letters.Wordings(wordings).lines(text))


# Letters.


@pytest.mark.parametrize(("text", "wording", "same"), [
    ("MIRA\nSWIMS on Monday", "Mira swims", True),
    ("Mira \t\r\n  swims", "mira  SWIMS", True),
    ("Míra swims", "Mira swims", False),
    ("Mira swims", "Míra swims", False),
    (unicodedata.normalize("NFD", "Míra swims"), "Míra swims", True),
    ("Míra swims", unicodedata.normalize("NFD", "Míra swims"), True),
    ("see mira-swims there", "Mira swims", True),
    ("Mira swam", "Mira swims", False),
    ("GROSSE STRASSE", "große Straße", True),
])
def test_letters_are_compared_without_case_and_line_breaks_and_with_accents(text, wording, same):
    assert holds(text, wording) is same


def test_a_line_number_names_the_line_on_which_the_words_start():
    assert letters.Wordings(["Mira swims"]).spans("one\ntwo Mira\nswims\nMira swims\n") == {(2, 3), (4, 4)}


def test_the_file_name_form_is_found_in_a_name_a_link_and_a_logged_path(home, tmp_path):  # noqa: F811
    named = write(home, f"{NOTES}/mira-swims.md", page("Notes", "Nothing else."))
    linking = write(home, f"{NOTES}/week.md", page("Week", "See [[mira-swims]]."))
    (tmp_path / "logs elsewhere" / "writes.jsonl").write_text(json.dumps({"path": named}) + "\n")

    entries = places(find(home, "Mira swims"))

    assert entries["memory folder", named]["where"] == ["file name"]
    assert "Nothing else." in entries["memory folder", named]["text"]
    assert ("memory folder", linking) in entries
    assert entries["log folder", "writes.jsonl"]["where"] == ["line 1"]


def test_a_name_that_lost_its_accent_counts_in_names_and_not_in_text(home):  # noqa: F811
    """Defect: the file name `mira.md` makes every text about Mira a finding for the wording `Míra`."""
    named = write(home, f"{NOTES}/mira.md", page("Someone", "Nothing."))
    linking = write(home, f"{NOTES}/week.md", page("Week", "See [[mira]]."))
    write(home, f"{NOTES}/other.md", page("Other", "Mira came by."))

    assert found(find(home, "Míra")) == {named, linking}


# Packed text.


def packed(text: str) -> str:
    return base64.b64encode(text.encode()).decode()


@pytest.mark.parametrize("data", [
    json.dumps({"note": "Mira\nswims", "n": 1}).encode(),
    json.dumps({"note": json.dumps({"inner": "Mira \u2003swims", "\u00e9": 0})}).encode(),
    b'{"note": "M\\u0069ra swims"}',
    b'{"a": 1}\n{"note": "Mira\\nswims"}\n',
    packed("Mira swims").encode(),
    json.dumps({"original": packed("a,b\nMira swims,2\n")}).encode(),
    f"saved as {packed('Mira swims every single week')} here".encode(),
    base64.encodebytes(b"The first line of a letter that is long enough to wrap. " * 3 + b"Mira swims."),
    b"head\n" + base64.encodebytes(b"Mira swims." + b" It is a long letter about her." * 4) + b"tail\n",
    gzip.compress(b"Mira swims"),
    gzip.compress(b"first ") + gzip.compress(b"Mira swims"),
    gzip.compress(json.dumps({"part": packed("Mira swims")}).encode()),
    json.dumps({"part": base64.b64encode(gzip.compress(b"Mira swims")).decode()}).encode(),
    "Mira swims".encode("utf-16"),
    b"\xef\xbb\xbfMira swims",
    b"[there](Mira%20swims.md)",
    b"\xff\xfe\x00\x01 junk \x9cMira swims\x00\xff",
], ids=[
    "json", "json in json", "escaped letter", "json lines", "base64", "base64 in json", "base64 in a sentence",
    "wrapped base64", "wrapped base64 between lines", "gzip", "gzip in parts", "base64 in json in gzip",
    "gzip in base64 in json", "utf-16", "byte order mark", "web link", "bytes that are no text",
])
def test_packed_text_is_opened_before_it_is_compared(data):
    pieces = list(unpack.pieces(data, unpack.Allowance()))

    assert any(letters.Wordings(["Mira swims"]).lines(piece.text) for piece in pieces)


def test_a_stored_reply_is_read_and_never_rebuilt():
    """Defect: a stored reply is loaded as an object, which runs whatever a hostile file puts in it."""
    import pickle

    class Trap:
        def __reduce__(self):
            return os.system, ("touch 'Mira swims'",)

    pieces = list(unpack.pieces(pickle.dumps({"reply": "Mira swims", "trap": Trap()}), unpack.Allowance()))

    assert "Mira swims" in [piece.text for piece in pieces]
    assert not Path("Mira swims").exists()


def test_an_original_in_a_record_store_and_a_packed_part_of_an_export_are_both_found(home):  # noqa: F811
    state(home).mkdir(parents=True, exist_ok=True)
    database(state(home) / "collections.sqlite", json.dumps({"original": packed("day,what\n1,Mira swims\n")}))
    export = home / KB / "exports" / "part-0001.gz"
    export.parent.mkdir()
    export.write_bytes(gzip.compress(b"day,what\n1,Mira swims\n"))

    entries = places(find(home, "Mira swims"))

    assert "1,Mira swims" in entries["program state folder", "collections.sqlite"]["text"]
    assert "1,Mira swims" in entries["memory folder", f"{KB}/exports/part-0001.gz"]["text"]


def nested(depth: int) -> bytes:
    text = "Mira\nswims"
    for _ in range(depth):
        text = json.dumps([text])
    return text.encode()


@pytest.mark.parametrize("data", [
    gzip.compress(gzip.compress(b"\0" * 80_000_000)),
    gzip.compress(b"a" * 80_000_000),
    gzip.compress(b"a") * 60_000,
    json.dumps([packed("a plain text of its own")] * 60_000).encode(),
    nested(12),
], ids=["packed twice", "large", "many parts", "many values", "deep"])
def test_a_bound_stops_a_hostile_file_and_says_so(data, monkeypatch):
    monkeypatch.setattr(unpack, "MAX_UNPACKED_BYTES", 4 * 1024 * 1024)
    allowance = unpack.Allowance(unpacked=4 * 1024 * 1024)

    read = sum(len(piece.text) for piece in unpack.pieces(data, allowance))

    assert allowance.cut
    assert read <= len(data) + 2 * 4 * 1024 * 1024


@pytest.mark.parametrize("text", [
    "A" * 3_000_000 + "!", ("A" * 60 + "\n") * 40_000 + "!", "\\" * 1_000_000, "[" * 1_000_000, "[[" * 1_000_000,
    "## [a] " * 200_000, "a.bc" * 200_000, "0" * 3_000_000,
], ids=["letters", "wrapped letters", "escapes", "brackets", "links", "headings", "file endings", "digits"])
def test_a_long_monotonous_text_costs_no_more_than_its_length(text):
    """Defect: a pattern that starts anew at every letter of one long run makes the search stand still."""
    from evermatter.forget.ties import Links

    for piece in unpack.texts(text, unpack.Allowance()):
        Links().add(piece.text)
        assert not holds(piece.text, "Mira swims")


def test_a_file_that_a_bound_cut_off_is_counted_as_not_checked(home):  # noqa: F811
    bomb = home / KB / "exports" / "bomb.gz"
    bomb.parent.mkdir()
    bomb.write_bytes(gzip.compress(b"a" * (unpack.MAX_UNPACKED_BYTES + 1)))

    assert find(home, "Mira swims")["not_checked"]["by_kind"] == {"unknown": 1}


# Places.


def test_a_file_of_a_kind_that_nothing_names_is_found_with_its_folder_path(home):  # noqa: F811
    write(home, f"{KB}/Notes/odd/thing.zzz", "Mira swims")

    entry = places(find(home, "Mira swims"))["memory folder", f"{KB}/Notes/odd/thing.zzz"]

    assert entry["kind"] == "unknown"


def test_a_program_log_in_a_folder_set_elsewhere_is_named(home, tmp_path):  # noqa: F811
    (tmp_path / "logs elsewhere" / "evermatter.log").write_text("start\nMira swims\nend\n")

    entry = places(find(home, "Mira swims"))["log folder", "evermatter.log"]

    assert entry["kind"] == "program log"
    assert entry["text"] == "[line 2] Mira swims"


def test_a_helper_file_is_found_and_without_a_helper_folder_the_reply_names_what_it_missed(home, tmp_path):  # noqa: F811
    without = find(home, "Mira swims")
    assert without["not_checked"]["not_searched"] == [HELPERS_ELSEWHERE]
    assert HELPERS_ELSEWHERE in without["summary"]

    cache = tmp_path / "helpers" / ".cache" / "exomem-continuation" / "claude" / "session"
    cache.mkdir(parents=True)
    (cache / "current.json").write_text(json.dumps({"summary": "Mira swims"}))
    (tmp_path / "helpers" / "chats.jsonl").write_text("Mira swims in a chat of the assistant's own\n")
    reply = find(home, "Mira swims")

    assert "not_searched" not in reply["not_checked"]
    [entry] = reply["found"]
    assert entry["kind"] == "helper file" and entry["path"].endswith("current.json")


def test_the_folders_of_another_memory_are_not_read(home):  # noqa: F811
    other = state(home).parent / "other-0123456789abcdef"
    other.mkdir(parents=True)
    (other / "notes.json").write_text('"Mira swims"')
    shared = state(home).parent / "link-save"
    shared.mkdir()
    (shared / "page.txt").write_text("Mira swims")

    assert {path for _folder, path in places(find(home, "Mira swims"))} == {"link-save/page.txt"}


def test_an_entry_of_the_activity_log_is_shown_whole_and_its_neighbours_are_not(home):  # noqa: F811
    log = home / KB / "log.md"
    log.write_text("# Log\n\n## [2026-01-02] edit | Notes/pool\n\nMira swims\n\nEvery week.\n\n"
                   "## [2026-01-01] edit | Notes/bread\n\nflour\n")

    [entry] = find(home, "Mira swims")["found"]

    assert entry["where"] == ["line 5"]
    assert "Every week." in entry["text"] and "flour" not in entry["text"]


def test_a_log_line_about_a_found_page_is_to_be_read_and_the_list_of_all_pages_ties_nothing(home):  # noqa: F811
    write(home, f"{NOTES}/pool.md", page("Pool", "Mira swims."))
    write(home, f"{NOTES}/bread.md", page("Bread", "Flour."))
    (home / KB / "index.md").write_text("# Index\n\n- [[pool]] - Mira swims\n- [[bread]]\n")
    (home / KB / "log.md").write_text(
        "# Log\n\n## [2026-01-02] edit | Notes/Insights/pool\n\nshe was wet\n\n## [2026-01-01] edit | Notes/Insights/bread\n\nrye\n")

    [entry] = find(home, "Mira swims")["to_read"]["texts"]

    assert entry["path"] == f"{KB}/log.md"
    assert "she was wet" in entry["text"] and "rye" not in entry["text"]


# Not checked.


def test_a_recording_without_text_a_removed_original_and_an_unreadable_file_are_counted_each(home):  # noqa: F811
    evidence = f"{KB}/Evidence/Family"
    (home / evidence).mkdir(parents=True)
    (home / evidence / "talk.m4a").write_bytes(b"\0\1 no text was read out of this")
    write(home, f"{evidence}/letter.pdf.md",
          f"---\ntype: evidence\nevidence_file: {evidence}/letter.pdf\nbinary_sha256: {'a' * 64}\nbinary_size: 5\n"
          f"stored_object: {{schema: 1, store: vault-a, key_version: k1, object: {'b' * 64}, version: v1, "
          f"ciphertext_size: 9, ciphertext_sha256: {'c' * 64}}}\n---\n\n## Extracted text\n\nHello.\n")
    database(state_file(home), "x")
    damaged = state_file(home).read_bytes()
    state_file(home).write_bytes(damaged[:100] + b"\xff" * (len(damaged) - 100))

    reply = find(home, "Mira swims")

    assert reply["not_checked"]["by_kind"] == {"audio file": 1, "collection store": 1, "pdf file": 1}
    assert reply["not_checked"]["files"] == 3
    assert "3 files could not be checked" in reply["summary"]


def state_file(root: Path) -> Path:
    state(root).mkdir(parents=True, exist_ok=True)
    return state(root) / "collections.sqlite"


def test_a_saved_document_is_judged_by_the_text_read_out_of_it(home):  # noqa: F811
    evidence = f"{KB}/Evidence/Family"
    (home / evidence).mkdir(parents=True)
    (home / evidence / "talk.m4a").write_bytes(b"\0\1")
    write(home, f"{evidence}/talk.m4a.md",
          f"---\ntype: evidence\nevidence_file: {evidence}/talk.m4a\n---\n\n## Extracted text\n\nMira swims, I heard.\n")

    reply = find(home, "Mira swims")

    assert found(reply) == {f"{evidence}/talk.m4a.md"}
    assert reply["not_checked"]["files"] == 0


@pytest.mark.skipif(os.name == "nt", reason="needs file links and pipes")
def test_a_link_out_of_the_memory_is_counted_and_a_pipe_does_not_hold_the_search_up(home, tmp_path):  # noqa: F811
    outside = tmp_path / "outside.md"
    outside.write_text("Mira swims")
    (home / NOTES).mkdir(parents=True, exist_ok=True)
    (home / NOTES / "away.md").symlink_to(outside)
    os.mkfifo(home / NOTES / "pipe.txt")
    write(home, f"{NOTES}/pool.md", page("Pool", "Mira swims."))
    (home / NOTES / "same.md").symlink_to(home / NOTES / "pool.md")

    reply = find(home, "Mira swims")

    assert found(reply) == {f"{NOTES}/pool.md"}
    assert reply["not_checked"]["by_kind"] == {"page": 1}


# Databases.


def words_in(path):
    with databases.opened(path, lambda: False) as contents:
        return [row.cells.get("words") for table in contents.tables for row in contents.rows(table)]


@pytest.mark.parametrize("wal", [False, True])
def test_a_closed_database_is_read_and_leaves_no_file_behind(tmp_path, wal):
    path = database(tmp_path / "a.sqlite", "Mira swims", wal=wal)
    before = every_byte(tmp_path)

    assert "Mira swims" in words_in(path)
    assert every_byte(tmp_path) == before


def test_an_open_database_shows_its_newest_rows_while_a_writer_holds_the_lock(tmp_path):
    path = database(tmp_path / "a.sqlite", "old", wal=True)
    with closing(sqlite3.connect(path, isolation_level=None)) as writer:
        writer.execute("INSERT INTO things(words) VALUES ('Mira swims')")
        writer.execute("BEGIN IMMEDIATE")
        words = words_in(path)
        writer.execute("INSERT INTO things(words) VALUES ('more')")
        writer.execute("COMMIT")

    assert "Mira swims" in words


def test_a_database_and_the_files_beside_it_are_one_place(home):  # noqa: F811
    path = state_file(home)
    database(path, "nothing", wal=True)
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("INSERT INTO things(words) VALUES ('Mira swims')")
        conn.commit()
        assert b"Mira swims" in Path(f"{path}-wal").read_bytes()
        reply = find(home, "Mira swims")

    assert [entry["path"] for entry in reply["found"]] == ["collections.sqlite"]
    assert reply["diagnostics"]["places"][0]["table"] == "things"
    assert reply["not_checked"]["files"] == 0


def test_changes_that_only_the_program_can_open_are_not_checked(home):  # noqa: F811
    """Defect: a store whose program stopped at once keeps its last rows in a side file, and the search calls it clean."""
    path = state_file(home)
    database(path, "nothing", wal=True)
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("INSERT INTO things(words) VALUES ('Mira swims')")
        conn.commit()
        left = Path(f"{path}-wal").read_bytes()
        main = path.read_bytes()
    path.write_bytes(main)
    Path(f"{path}-wal").write_bytes(left)
    Path(f"{path}-shm").unlink(missing_ok=True)

    with request_scope(owner_principal()):
        reply = search(home, ["Mira swims"])

    assert reply["not_checked"]["by_kind"] == {"collection store": 1}
    assert not Path(f"{path}-shm").exists()


def test_reading_does_not_drop_the_locks_that_this_process_holds(tmp_path):
    """Defect: the search opens a database as an ordinary file, and closing it frees the lock of an open write."""
    path = database(tmp_path / "a.sqlite", "one")
    script = (
        "import sqlite3, sys\n"
        "try: sqlite3.connect(sys.argv[1], timeout=0).execute('BEGIN IMMEDIATE')\n"
        "except sqlite3.OperationalError: print('locked')\n"
    )
    import subprocess
    import sys

    with closing(sqlite3.connect(path, isolation_level=None)) as writer:
        writer.execute("BEGIN IMMEDIATE")
        words_in(path)
        said = subprocess.run([sys.executable, "-c", script, str(path)], capture_output=True, encoding="utf-8", check=True)

    assert said.stdout.strip() == "locked"


# Early stop.


def test_a_search_that_runs_out_of_time_says_so_and_counts_what_it_did_not_read(home, monkeypatch):  # noqa: F811
    for number in range(5):
        write(home, f"{NOTES}/pool-{number}.md", page("Pool", "Mira swims."))
    read = []
    real = folders.kind
    monkeypatch.setattr(folders, "kind", lambda file: read.append(file) or real(file))
    budget = request_budget.RequestBudget(seconds=60.0)
    monkeypatch.setattr(request_budget.RequestBudget, "remaining", lambda _self: 0.0 if len(read) > 2 else 50.0)
    token = request_budget._BUDGET.set(budget)
    try:
        reply = find(home, "Mira swims")
    finally:
        request_budget._BUDGET.reset(token)

    assert reply["diagnostics"]["stopped_early"]
    assert reply["diagnostics"]["files_not_reached"] == reply["not_checked"]["files"] > 0
    assert "ran out of time" in reply["summary"]
    assert any("The search stopped early" in note for note in reply["notes"])


def test_the_search_runs_while_another_call_holds_the_write_lock(home, tmp_path, monkeypatch):  # noqa: F811
    manager = writer_lease.LeaseManager(
        writer_lease.LeaseConfig(state_dir=tmp_path / "lease"), mutation_timeout_seconds=0.0)
    monkeypatch.setattr(writer_lease, "get_manager", lambda: manager)
    write(home, f"{NOTES}/pool.md", page("Pool", "Mira swims."))

    with manager.mutation_guard(home):
        assert find(home, "Mira swims")["found"]


def test_numbers_of_an_entry_are_shown_with_it(home):  # noqa: F811
    write(home, f"{KB}/exports/lengths.json", json.dumps({"who": "Mira swims", "lengths": 40, "days": [1, 3]}))

    [entry] = find(home, "Mira swims")["found"]

    assert "[lengths] 40" in entry["text"] and "[days 2] 3" in entry["text"]

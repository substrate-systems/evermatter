"""While a folder is closed, a text is shown only when every page that it can belong to is known and open.

The cases do not name what is dangerous. They take every declared lead, every way to write a page's name and every kind
of place, and ask that whatever does not lead to an open page is kept back.
"""

from __future__ import annotations

import base64
import json
import pickle
import re
import shutil
import sqlite3
from contextlib import closing
from dataclasses import replace

import pytest
from forget_world import KB, NOTES, database, page, state, write
from test_collection_store_writer import manifest_text
from test_forget_closed_folder import (
    BEFORE,
    CLOSED,
    IDENTITY,
    PLANTED,
    QUIET,
    RECORDS,
    REF,
    TEXTS,
    ask_everything,
    close,
    collection,
    listed,
    world,  # noqa: F401 - a fixture
)
from test_forget_find import find, home  # noqa: F401 - home is a fixture
from test_forget_shown_text import plant_secrets, version_of

from evermatter import commands, memory_refs, query_log, stored_words
from evermatter.collection_store import connection
from evermatter.forget import folders
from evermatter.forget.homes import Homes
from evermatter.forget.unpack import Field, Piece
from evermatter.governance.principal import owner_principal, request_scope
from evermatter.init import init_vault
from evermatter.writer_lease import invoke_command

OPEN_ID = "0a1b2c3d-0000-4000-8000-00000000aaaa"
WALK_ID = "0a1b2c3d-0000-4000-8000-00000000bbbb"
NOBODY = "0a1b2c3d-0000-4000-8000-00000000cccc"
ROW = "0a1b2c3d-0000-4000-8000-00000000dddd"
STORES = [words for words in stored_words._declared()]


def named(words):
    return words.family or words.folder


@pytest.fixture
def places(home):  # noqa: F811
    """Two pages in open folders with the same file name, one alone, one that is closed and one that moved there."""
    write(home, f"{NOTES}/pool.md", page("Pool", "Nothing.", OPEN_ID))
    write(home, f"{NOTES}/{ROW}.md", page("Row", "Nothing."))
    write(home, f"{NOTES}/twin.md", page("Twin", "Nothing."))
    write(home, f"{KB}/Notes/Work/twin.md", page("Twin", "Nothing."))
    write(home, f"{CLOSED}/trunks.md", page("Week at the sea", "Nothing.", IDENTITY))
    write(home, f"{CLOSED}/walk.md", page("Walk", "Nothing.", WALK_ID).replace("---\n\n#", f"moved_from:\n- path: {NOTES}/walk.md\n---\n\n#", 1))
    close(home)
    return home


#: Every way in which a store writes which page it means, and whether that page is known and open.
KNOWN = {
    "its path": f"{NOTES}/pool.md", "its path below the managed folder": "Notes/Insights/pool.md", "a path without ending": "Notes/Insights/pool",
    "its id": OPEN_ID, "its reference": memory_refs.memory_ref(OPEN_ID), "a link": "[[Notes/Insights/pool]]", "a name that one page has": "pool.md",
    "the id of a row, which names its page": ROW,
}
UNKNOWN = {
    "a closed path": f"{CLOSED}/trunks.md", "a closed id": IDENTITY, "a closed reference": REF, "a closed name": "trunks.md", "a closed title": "Week at the sea",
    "a path that a closed page left": f"{NOTES}/walk.md", "a name that a closed page left": "walk", "a path at which nothing stands": f"{NOTES}/gone.md",
    "an id of no page": NOBODY, "a reference to no page": memory_refs.memory_ref(NOBODY), "a name of two pages": "twin.md", "another case": f"{NOTES}/Pool.md",
    "another case of a closed path": "health/trunks.md", "an escaped path": "Notes%2FInsights%2Fpool.md", "no path": "see above", "nothing": "",
    "a path out of the memory": "../pool.md", "a folder that is closed": "Health",
}


@pytest.mark.parametrize(("words", "name"), [(words, name) for words in STORES for name in words.home.fields], ids=lambda value: value if isinstance(value, str) else named(value))
def test_every_declared_field_leads_to_a_known_and_open_page_or_the_text_is_withheld(places, words, name):
    """The fields come from the declarations, so a new one is asked every form too."""
    where = None
    for part in name.split("."):
        where = Field(part, where)
    homes = Homes(folders.Places(places), {}, bool)
    file = folders.Places(places).file(next(file for file in folders.Places(places).walk(frozenset(), bool) if file.rel.endswith("pool.md")).address)
    words = replace(words, home=replace(words.home, named=None))

    def shown(*leads):
        return not homes.withheld(file, words, [Piece("Mira swims", Field("text")), *(Piece(lead, where) for lead in leads)])

    assert [form for form, lead in KNOWN.items() if not shown(lead)] == []
    assert [form for form, lead in UNKNOWN.items() if shown(lead)] == []
    # One lead that is known does not answer for another one.
    assert [form for form, lead in UNKNOWN.items() if shown(KNOWN["its path"], lead)] == []
    assert not shown()


def test_a_store_that_is_no_longer_declared_does_not_leave_these_tests_unseen():
    """Defect: the kept answers about relations stood in no declaration, so an unknown page did not withhold them."""
    assert set(PLANTED) == set(map(named, STORES))


@pytest.mark.parametrize("words", STORES, ids=named)
def test_a_store_shows_its_text_only_while_its_page_stands(world, words):  # noqa: F811
    """Defect: a text whose page nobody can find is shown beside a closed folder."""
    PLANTED[named(words)](world)
    write(world, f"{RECORDS}/_collection.md", manifest_text())
    for name in ("pool-notes.md", "talk.m4a", "Work/one.md", "Work/0.md", "Work/1.md"):
        write(world, f"{CLOSED}/{name}", "Nothing.")
    (world / KB / "_access.yaml").write_text("excluded:\n  - Elsewhere\n", encoding="utf-8")
    assert (QUIET in json.dumps(ask_everything(world, "Mira swims"))) is (words.home != stored_words.Home())

    (world / BEFORE).unlink()
    for folder in (CLOSED, RECORDS):
        for path in [*(world / folder).rglob("*.md"), *(world / folder).rglob("*.m4a")]:
            path.unlink()

    replies = ask_everything(world, "Mira swims")
    assert QUIET not in json.dumps(replies) and any(entry.get("not_shown") for entry in listed(replies))


# Entries of logs and lines of the index files.

OPEN_WAYS = (
    "[[pool]]", "[[Notes/Insights/pool|the water]]", "[the water](Notes/Insights/pool.md)", "[the water](<Notes/Insights/pool.md>)", "`Notes/Insights/pool.md`",
    "Notes/Insights/pool.md", f"{NOTES}/pool.md", "Notes/Insights/pool", OPEN_ID, memory_refs.memory_ref(OPEN_ID), "see https://example.org/water/week",
)
CLOSED_WAYS = (
    "[[trunks]]", "[[Health/trunks|the water]]", "[the water](Health/trunks.md)", "[the water](../Knowledge%20Base/Health/trunks.md)", "`Health/trunks.md`",
    "Health/trunks.md", f"{KB}/Health/trunks", "health/trunks.md", IDENTITY, IDENTITY.upper(), REF, "Week at the sea", "[[Notes/Insights/walk]]",
    "Notes/Insights/walk.md", "[[walk]]",
)
LOST_WAYS = (
    "[[gone]]", "[[twin]]", "[the water](Notes/Insights/gone.md)", "Notes/Insights/gone.md", "[[Notes/Insights/Pool]]", NOBODY, "[[pool]] and [[gone]]",
    "[[gone", "[the water](Notes/Insights/gone.md", "[[Notes/Insights/pool -> Notes/gone]]",
)
ENTRIES = {
    "log.md": "# Log\n\n## [2026-01-01] edit | Notes/Insights/pool\n\nMira swims, {quiet} {way}\n",
    "index.md": "# Index\n\n- [[Notes/Insights/pool]] - Mira swims, {quiet} {way}\n",
}


@pytest.mark.parametrize("name", ENTRIES)
@pytest.mark.parametrize(("ways", "is_shown"), [(OPEN_WAYS, True), (CLOSED_WAYS, False), (LOST_WAYS, False)], ids=["open", "closed", "lost"])
def test_an_entry_is_shown_only_when_each_page_that_it_names_is_known_and_open(places, name, ways, is_shown):
    """Defect: an entry that names a closed page by a Markdown link, a plain path or its title is shown."""
    wrong = []
    for way in ways:
        (places / KB / name).write_text(ENTRIES[name].format(quiet=QUIET, way=way), encoding="utf-8")
        if (QUIET in json.dumps(find(places, "Mira swims"))) is not is_shown:
            wrong.append(way)
    assert wrong == []


def test_a_program_log_is_read_through_the_fields_of_its_line(places, tmp_path):
    log = tmp_path / "logs elsewhere" / "writes.jsonl"
    log.write_text("".join(json.dumps({"written_path": path, "note": f"Mira swims, {word}"}) + "\n" for path, word in (
        (f"{NOTES}/pool.md", "in the open"), (f"{NOTES}/walk.md", QUIET), (f"{NOTES}/gone.md", QUIET))))

    [entry] = find(places, "Mira swims")["found"]

    assert "in the open" in entry["text"] and QUIET not in json.dumps(entry) and entry["other_entries_not_shown"]


# Any other file: an export, a file of the program, a page.


@pytest.mark.parametrize(("lead", "is_shown"), [
    ("Health/trunks.md", False), (f"see {KB}/Health/trunks for it", False), ("[[trunks]]", False), ("[[walk]]", False), (f"{NOTES}/walk.md", False), (REF, False),
    (IDENTITY, False), ("Health/a file that was never there.md", False), (f"{NOTES}/gone.md", True), ("[[gone]]", True), (NOBODY, True),
    ("healthy food", True), (f"{NOTES}/pool.md", True),
])
@pytest.mark.parametrize("name", ["exports/week.json", "exports/week.txt", "_Schema/week.json", "exports/week.sqlite"])
def test_an_export_is_withheld_when_one_path_link_or_id_in_it_leads_to_a_closed_page(places, name, lead, is_shown):
    """Defect: a file that nobody vouches for shows the text of a closed page beside its path."""
    path = places / KB / name
    path.parent.mkdir(parents=True, exist_ok=True)
    if name.endswith(".sqlite"):
        with closing(sqlite3.connect(path)) as conn:
            conn.execute("CREATE TABLE things(id INTEGER PRIMARY KEY, words TEXT)")
            conn.executemany("INSERT INTO things(words) VALUES (?)", [(f"Mira swims, {QUIET}",), (lead,)])
            conn.commit()
    else:
        path.write_text(json.dumps([f"Mira swims, {QUIET}", lead]) if name.endswith(".json") else f"Mira swims, {QUIET}\n\n{lead}\n", encoding="utf-8")

    assert (QUIET in json.dumps(ask_everything(places, "Mira swims"))) is is_shown


def test_an_export_that_cannot_be_read_whole_is_withheld(places):
    (places / KB / "exports").mkdir()
    (places / KB / "exports" / "week.bin").write_bytes(pickle.dumps(f"Mira swims, {QUIET}") + b"\xff\xfe\x81 rest")

    assert QUIET not in json.dumps(ask_everything(places, "Mira swims"))


def test_a_page_that_stands_is_judged_by_its_own_place(places):
    write(places, f"{NOTES}/letter.md", page("Letter", f"Mira swims, {QUIET}. See [[trunks]] and [[gone]]."))

    assert QUIET in json.dumps(find(places, "Mira swims"))


# The bin.


@pytest.mark.parametrize(("old", "identity", "is_shown"), [
    (f"{NOTES}/letter.md", None, True), (f"{NOTES}/letter.md", NOBODY, True), (f"{NOTES}/letter.md", OPEN_ID, True), (f"{NOTES}/letter.md", IDENTITY, False),
    (f"{NOTES}/walk.md", None, False), (f"{CLOSED}/letter.md", None, False), (f"{CLOSED}/letter.md", OPEN_ID, False), (None, None, False),
])
def test_a_bin_entry_goes_with_its_old_place_and_with_the_page_that_has_its_id(places, old, identity, is_shown):
    """Defect: a copy in the bin is shown although the page with its id now stands in a closed folder."""
    entry = write(places, f"{KB}/_trash/2026-02-01/100000-letter.md", page("Letter", f"Mira swims, {QUIET}.", identity))
    write(places, f"{entry}.meta.json", json.dumps({"original_path": old, "why": f"Mira swims, {QUIET}"}))

    replies = ask_everything(places, "Mira swims")

    assert (QUIET in json.dumps(replies)) is is_shown and len(replies[0]["found"]) == 2


# What the program itself writes when a page moves.


def run(root, name, **arguments):
    command = next(command for command in commands.PRODUCT_COMMANDS if command.name == name)
    with request_scope(owner_principal(surface="mcp")):
        return invoke_command(command, root, **arguments)


def test_a_page_that_the_program_moved_into_a_closed_folder_takes_everything_along(home):  # noqa: F811
    """Defect: the kept save, the version, the stored reply and the log entry record the path that the page has left."""
    facts = "\n\nSee [[open]].\n\n## Observations\n\n- [operating constraint] Keep retries bounded #reliability\n\n## Relations\n\n- supports [[open]]"
    write(home, f"{NOTES}/open.md", page("Open", "Water.", OPEN_ID))
    path = write(home, f"{NOTES}/walk.md", page("Walk", f"Mira swims, {QUIET} one.{facts}", WALK_ID))
    run(home, "edit_memory", path=path, why=f"Mira swims, {QUIET} why",
        operation={"kind": "replace_string", "old_string": f"{QUIET} one.", "new_string": f"{QUIET} two."})
    with pytest.raises(ValueError, match="STRING_NOT_FOUND"):
        run(home, "edit_memory", path=path, why=f"Mira swims, {QUIET} again",
            operation={"kind": "replace_string", "old_string": "no such text", "new_string": f"Mira swims, {QUIET} three."})
    run(home, "manage_memory_file", operation="move", old_path=path, new_path=f"{KB}/Notes/Private/walk.md", confirm=True)
    kinds = {entry["kind"] for entry in listed(ask_everything(home, "Mira swims")) if QUIET in entry["text"]}
    assert {"page", "compiled history", "index or activity log", "write intake store"} <= kinds

    (home / KB / "_access.yaml").write_text("excluded:\n  - Notes/Private\n", encoding="utf-8")

    replies = ask_everything(home, "Mira swims")
    assert QUIET not in json.dumps(replies) and "walk" not in json.dumps([entry.get("path") for entry in listed(replies)])
    assert kinds <= {entry["kind"] for entry in listed(replies)}


def test_a_page_that_the_program_moved_out_of_a_closed_folder_is_shown_with_its_versions(home):  # noqa: F811
    """The path that the version records is closed, so the version stays back. The page itself is open."""
    write(home, f"{NOTES}/walk.md", page("Walk", "Mira swims in the open.", WALK_ID).replace(
        "---\n\n#", f"moved_from:\n- path: {CLOSED}/walk.md\n---\n\n#", 1))
    write(home, f"{KB}/_Schema/relation-reviews/{WALK_ID}.json", json.dumps({"page_identity": WALK_ID, "note": "Mira swims, it says"}))
    close(home)

    shown = json.dumps(find(home, "Mira swims")["found"])

    assert "in the open" in shown and "it says" in shown


# Names, numbers and secrets.


def test_no_reply_names_a_file_of_a_closed_folder(home):  # noqa: F811
    """Defect: the paths of files that could not be read tell what stands in the closed folder."""
    write(home, f"{NOTES}/pool.md", page("Pool", "Mira swims."))
    write(home, f"{CLOSED}/letter-to-otto.md", page("Letter to Otto", f"Mira swims, {QUIET}. [[pool]]"))
    write(home, f"{CLOSED}/Otto/week.gz", "")
    (home / CLOSED / "Otto" / "week.gz").write_bytes(b"\x1f\x8b\x08 broken")
    (home / CLOSED / "otto-result.pdf").write_bytes(b"%PDF-1.4 of Otto")
    write(home, f"{CLOSED}/Otto/_collection.md", "Mira swims")
    close(home)

    for wording in ("Mira swims", "no such words"):
        replies = ask_everything(home, wording)
        assert "otto" not in json.dumps(replies).lower()
        assert replies[0]["not_checked"]["files"] == 2
        assert {entry["inside"] for entry in replies[0]["diagnostics"]["not_checked_paths"]} == {CLOSED}


def test_the_number_of_a_log_says_nothing_of_the_entries_that_are_not_shown(places):
    """Defect: whoever knows the shown entries can try guesses at a closed one on the number."""
    log = places / KB / "log.md"

    def numbers(pin):
        log.write_text(f"# Log\n\n## [2026-01-02] edit | Health/trunks\n\nMira swims, {pin}\n\n## [2026-01-01] edit | Notes/Insights/pool\n\nMira swims, open\n")
        reply = find(places, "Mira swims")
        [entry], [reference] = reply["found"], reply["diagnostics"]["places"]
        assert "open" in entry["text"] and entry["other_entries_not_shown"]
        return reference["check"], entry.get("full", "").rpartition(":")[2]

    assert numbers("0001") == numbers("0002")


@pytest.mark.parametrize("form", ["copy", "json", "pickle", "sentence", "table"])
def test_a_field_that_any_owner_calls_secret_is_secret_everywhere(home, form):  # noqa: F811
    """Defect: a copy of a store outside its usual place shows the keys that the store hides."""
    collection(home)
    names = sorted(stored_words.secret_names())
    assert names
    stands = home / KB / "backup" / {"copy": "collections.sqlite", "json": "a.json", "pickle": "a.bin", "sentence": "a.txt", "table": "a.csv"}[form]
    stands.parent.mkdir()
    row = {name: f"zq81Nv7TfKe20Lx{number}" for number, name in enumerate(names)} | {"note": "Mira swims"}
    if form == "copy":
        shutil.copy(connection.store_path(home), stands)
        with closing(sqlite3.connect(stands)) as conn:
            conn.execute(f"CREATE TABLE kept({', '.join(row)})")
            conn.execute(f"INSERT INTO kept VALUES ({', '.join('?' * len(row))})", tuple(row.values()))
            conn.commit()
    else:
        stands.write_bytes({
            "json": json.dumps([row, {"note": "Mira swims"}]).encode(), "pickle": pickle.dumps(row),
            "sentence": f"Mira swims\n{row}\n".encode(), "table": f"{','.join(row)}\n{','.join(row.values())}\n".encode()}[form])

    replies = [*ask_everything(home, "Mira swims"), *ask_everything(home, "zq81Nv7TfKe20Lx0")]

    assert f"{KB}/backup/{stands.name}" in {entry.get("path") for entry in listed(replies)}
    assert "zq81Nv7TfKe20Lx" not in json.dumps(replies)


def test_a_wording_and_a_text_of_a_closed_folder_are_in_no_stored_file(places, tmp_path):
    write(places, f"{CLOSED}/letter.md", page("Letter", TEXTS[0]))
    ask_everything(places, "Mira swims")

    assert not [path for path in (tmp_path, state(places)) for path in path.rglob("*.log*") if b"Mira swims" in path.read_bytes()]


# A key cannot be guessed letter by letter.

TOKEN = "zq81Nv7" + "TfKe20LxMw4"
BESIDE = "a word beside it"


def told(root, *wordings):
    """All that a search says, without the marks that each run makes anew and what only its time decides."""
    replies = ask_everything(root, *wordings)
    for reply in replies:
        reply["diagnostics"] |= {"seconds": 0, "files_read": 0}
        for place in reply["diagnostics"]["places"]:
            place["check"] = ""
    return re.sub(r'"(next|full)": "[^"]*"', r'"\1": ""', json.dumps(replies, sort_keys=True))


def in_a_table(path, row):
    with closing(sqlite3.connect(path)) as conn:
        conn.execute(f"CREATE TABLE kept({', '.join(row)})")
        conn.execute(f"INSERT INTO kept VALUES ({', '.join('?' * len(row))})", tuple(row.values()))
        conn.commit()


#: Every form in which a document can hold a field that an owner calls secret.
FORMS = {
    "a.sqlite": in_a_table,
    "a.json": lambda path, row: path.write_text(json.dumps(row), encoding="utf-8"),
    "many.json": lambda path, row: path.write_text(json.dumps([row, {"note": BESIDE}], indent=1), encoding="utf-8"),
    "a.bin": lambda path, row: path.write_bytes(pickle.dumps(row)),
    "a.txt": lambda path, row: path.write_text(f"{BESIDE}\n{row}\n", encoding="utf-8"),
    "packed.txt": lambda path, row: path.write_text(base64.b64encode(json.dumps(row).encode()).decode(), encoding="utf-8"),
    "a.csv": lambda path, row: path.write_text(f"{','.join(row)}\n{','.join(row.values())}\n", encoding="utf-8"),
    "a.jsonl": lambda path, row: path.write_text(f"{json.dumps(row)}\n{json.dumps({'note': BESIDE})}\n", encoding="utf-8"),
}


def plant_never_shown(root, tmp_path):
    """The invented key in every place whose text no reply shows, and in texts that are shown without it."""
    planted = plant_secrets(root, tmp_path, TOKEN) | {CLOSED}
    write(root, f"{CLOSED}/.env", f"created={TOKEN}\n")
    for field in sorted(stored_words.secret_names()):
        for name, keep in FORMS.items():
            path = root / KB / "backup" / field / name
            path.parent.mkdir(parents=True, exist_ok=True)
            keep(path, {field: TOKEN, "note": BESIDE})
            planted.add(path.relative_to(root).as_posix())
    other = tmp_path / "second"
    init_vault(other)
    for folder in (state(root), state(other)):
        folder.mkdir(parents=True, exist_ok=True)
    database(state(root) / "new-store.sqlite", f"created {TOKEN}")
    database(state(root) / ".lexical.sqlite", f"created {TOKEN}")
    for name, line in {
        "other": {"query": TOKEN, "vault_hash": query_log._vault_hash(other)}, "nobody": {"query": TOKEN},
        "own": {"query": BESIDE, "commit_token": TOKEN, "vault_hash": query_log._vault_hash(root)},
    }.items():
        write(tmp_path / "logs elsewhere", f"{name}.jsonl", json.dumps(line) + "\n")
    labelled = f"password: {TOKEN}"
    rain, snow = "Rain fell. " * 900, "Snow fell. " * 900
    # Written as an escape, the line break hides from the filter that a key follows.
    shed = json.dumps({"text": f"The shed:\n{labelled}"})
    # Packed over several lines, of which no line alone tells that a key stands in it.
    begin, end = (f"-----{word} PRIVATE KEY-----" for word in ("BEGIN", "END"))
    wrapped = base64.encodebytes(f"[[Pool]] - {begin}\n{TOKEN}\n{'ab12' * 15}\n{end}\n".encode()).decode()
    return planted | {
        "new-store.sqlite", ".lexical.sqlite", "other.jsonl", "nobody.jsonl", "own.jsonl",
        write(root, f"{NOTES}/pool.md", page("Pool", f"Mira swims.\n\nThe door has {labelled}\n\nThe end.", IDENTITY)),
        write(root, f"{NOTES}/long.md", page("Long", f"{rain}\n\nThe door has {labelled} today.\n\n{snow}")),
        # Both name the found page, so they are given to read.
        write(root, f"{NOTES}/week.md", page("Week", f"See [[Pool]].\n\nThe gate has {labelled}")),
        write(root, f"{KB}/exports/lines.log", f"[[Pool]] was read, {labelled}\n[[Pool]] was closed\n"),
        write(root, f"{KB}/exports/wrapped.log", f"The cellar\n{wrapped}the end\n"),
        write(root, f"{KB}/exports/shed.json", shed),
        write(root, f"{KB}/exports/shed.jsonl", f"{shed}\n{json.dumps({'text': BESIDE})}\n"),
        version_of(root, f"{NOTES}/pool.md", f"The old door had {labelled}\n\nThe old gate:\n\n{labelled}"),
    }


def test_no_guess_at_the_next_letter_of_a_key_is_answered(home, tmp_path):  # noqa: F811
    """Defect: each right letter finds the place of the key once more, so a key is read out in a few dozen searches."""
    planted = plant_never_shown(home, tmp_path)
    close(home)

    # Fewer letters than three stand in other texts too.
    guesses = [(TOKEN[:end], TOKEN[: end - 1] + "j") for end in range(3, len(TOKEN))]
    # Also from its end, from its middle, and with what is written before it.
    guesses += [(TOKEN[-5:], "j" + TOKEN[-4:]), (TOKEN[4:9], TOKEN[4:8] + "j")]
    guesses += [(before + TOKEN[:2], f"{before}zj") for before in ("password: ", "created=", '": "', "', '", "\n")]
    for right, wrong in guesses:
        for beside in ((), ("Mira swims",)):
            is_told = told(home, *beside, right) != told(home, *beside, wrong)
            assert not is_told, (*beside, right)

    replies = ask_everything(home, TOKEN)
    assert planted <= {entry.get("path", entry.get("inside")) for entry in listed(replies)}
    assert TOKEN not in json.dumps([*replies, *ask_everything(home, "Mira swims", BESIDE)])


def test_a_text_that_is_shown_beside_a_key_is_compared_by_letters(home, tmp_path):  # noqa: F811
    """Whole words count only where nothing is shown, so an ending in a shown field is still found."""
    plant_never_shown(home, tmp_path)

    paths = {entry["path"] for entry in listed(ask_everything(home, BESIDE[:-3]))}

    field = sorted(stored_words.secret_names())[0]
    assert {f"{KB}/backup/{field}/{name}" for name in ("a.sqlite", "a.json", "many.json", "a.jsonl")} <= paths
    assert f"{NOTES}/pool.md" in {entry["path"] for entry in listed(ask_everything(home, "Mira swi", "The do"))}

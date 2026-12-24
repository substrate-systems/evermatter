"""The order in which a search reads, how it goes on in a later call, and how large one reply is."""

from __future__ import annotations

import gzip
import json
import sys

import pytest
from forget_world import KB, NOTES, database, page, state, write
from test_forget_find import find, found, home, parts  # noqa: F401 - home is a fixture
from test_managed_collections_migration import coordinator_url  # noqa: F401 - a fixture
from test_vault_store_migration import build_indexes, migrate_apply
from test_vault_store_migration import vault as pages_vault  # noqa: F401 - a fixture

from evermatter import compiled_history, memory_refs, request_budget
from evermatter.cli_ops import OpError
from evermatter.forget import find as find_module
from evermatter.forget import ties, unpack
from evermatter.governance.principal import owner_principal, request_scope

IDENTITY = "0a1b2c3d-0000-4000-8000-00000000abcd"


@pytest.fixture
def steps(monkeypatch):
    """A request whose time is counted in looks at the clock. Every call of the search gets the same number."""
    left = {"looks": 0}

    def seconds(_budget):
        left["looks"] -= 1
        return max(0.0, 20.0 + left["looks"] / left["each"] * 20)

    monkeypatch.setattr(request_budget.RequestBudget, "remaining", seconds)

    def limited(each, call):
        left.update(looks=each, each=each)
        token = request_budget._BUDGET.set(request_budget.RequestBudget(seconds=60.0))
        try:
            return call()
        finally:
            request_budget._BUDGET.reset(token)

    return limited


def all_calls(steps, each, root, *wordings, **arguments):
    replies = [steps(each, lambda: find(root, *wordings, **arguments))]
    while mark := replies[-1]["to_read"].get("next"):
        replies.append(steps(each, lambda mark=mark: find(root, *wordings, **arguments | {"next": mark})))
        assert len(replies) < 2000
    return replies


def lists(replies):
    places = [(entry["folder"], entry["path"], entry.get("text", "")) for reply in replies for entry in reply["found"]]
    texts = [(entry["path"], entry["why"], entry.get("text", "")) for reply in replies for entry in reply["to_read"]["texts"]]
    return sorted(places), sorted(texts)


def plant_search_file(root, rows=4000):
    """A file that the program builds again from the pages, larger than everything else."""
    return database(state(root) / ".lexical.sqlite", *(f"part {number} Mira swims" for number in range(rows)))


def test_what_cannot_be_rebuilt_is_listed_although_a_large_search_file_takes_all_the_time(home, steps):  # noqa: F811
    """Defect: the first files read are the search files, and the reply says that the words were not found."""
    page_ = write(home, f"{NOTES}/pool.md", page("Pool", "Mira swims."))
    state(home).mkdir(parents=True, exist_ok=True)
    database(state(home) / "collections.sqlite", "Mira swims")
    database(state(home) / ".embeddings.sqlite", *("nothing" for _ in range(200_000)))

    reply = steps(2500, lambda: find(home, "Mira swims"))

    assert {page_, "collections.sqlite"} <= found(reply)
    assert reply["not_checked"]["by_kind"]["embeddings store"] == 1
    assert "not complete" in reply["summary"]


def test_a_file_that_can_be_rebuilt_is_one_place_without_a_text(home, monkeypatch):  # noqa: F811
    state(home).mkdir(parents=True, exist_ok=True)
    plant_search_file(home)
    from evermatter.forget import databases

    read = []
    real = databases.Database._row
    monkeypatch.setattr(databases.Database, "_row", lambda self, table, *rest: read.append(table.name) or real(self, table, *rest))

    [entry] = find(home, "Mira swims")["found"]

    assert entry["path"] == ".lexical.sqlite" and not entry["text"] and entry["not_shown"]
    assert read.count("things") == 1


def test_a_stopped_search_never_says_that_the_words_were_not_found(home, steps):  # noqa: F811
    for number in range(30):
        write(home, f"{NOTES}/a-{number}.md", page("Weather", "Rain."))
    write(home, f"{NOTES}/z.md", page("Pool", "Mira swims."))

    replies = all_calls(steps, 60, home, "Mira swims")

    assert len(replies) > 2
    for reply in replies[:-1]:
        assert "I did not find" not in reply["summary"]
    early = [reply for reply in replies if "not complete" in reply["summary"]]
    assert early and all(any("linked texts can still be missing" in note for note in reply["notes"]) for reply in early)
    assert early[0]["not_checked"]["files"] > 0
    assert f"{NOTES}/z.md" in set().union(*map(found, replies))


@pytest.mark.parametrize("each", [45, 120, 700])
def test_the_lists_of_all_calls_equal_those_of_one_search_without_a_limit(home, steps, each):  # noqa: F811
    """Defect: a text that links to a page found later is lost, or a place at the border of two calls is listed twice."""
    write(home, f"{NOTES}/a-letter.md", page("Letter", "She was wet. [[z-pool]]"))
    write(home, f"{NOTES}/z-pool.md", page("Pool", "Mira swims. [[b-plan]]", IDENTITY))
    write(home, f"{NOTES}/b-plan.md", page("Plan", "Monday, water."))
    for number in range(20):
        write(home, f"{NOTES}/weather-{number}.md", page(f"Weather {number}", f"Rain. [[weather-{number + 1}]]"))
    write(home, f"{KB}/exports/notes.txt", "nothing\n" * 50 + "Mira swims\n")
    state(home).mkdir(parents=True, exist_ok=True)
    database(state(home) / "collections.sqlite", *(f"row {number}" for number in range(40)), "Mira swims", "[[z-pool]] is wet")

    whole = lists(parts(home, "Mira swims"))
    replies = all_calls(steps, each, home, "Mira swims")

    assert lists(replies) == whole
    assert [path for path, *_rest in whole[1]].count(f"{NOTES}/a-letter.md") == 1
    if each < 700:
        assert "not complete" in replies[0]["summary"]


def test_a_long_log_is_read_on_from_the_middle(home, steps, tmp_path, monkeypatch):  # noqa: F811
    """Defect: each call starts the file again, so one that takes longer than a call never ends."""
    from evermatter.forget import scan

    monkeypatch.setattr(scan, "WINDOW_BYTES", 2000)
    lines = [json.dumps({"query": f"weather {number}"}) for number in range(3000)]
    lines[2990] = json.dumps({"query": "Mira swims"})
    (tmp_path / "logs elsewhere" / "queries.jsonl").write_text("\n".join(lines) + "\n")

    starts = []
    real = scan.Scan.unit
    monkeypatch.setattr(scan.Scan, "unit", lambda self, file, kind, at: starts.append((file.rel, at.start)) or real(self, file, kind, at))
    replies = all_calls(steps, 200, home, "Mira swims")

    entries = [entry for reply in replies for entry in reply["found"] if entry["path"] == "queries.jsonl"]
    assert [entry["where"] for entry in entries] == [["line 2991"]]
    assert "Mira swims" in entries[0]["text"] and "not read" in entries[0]["rest"]
    assert len(replies) > 2
    # Each part is read once, but for one at which a call stopped and the one with the words, which is shown.
    log = [start for rel, start in starts if rel == "queries.jsonl"]
    assert len(log) <= len(set(log)) + len(replies)


def test_a_search_that_the_program_no_longer_knows_says_to_start_again(home, steps):  # noqa: F811
    for number in range(40):
        write(home, f"{NOTES}/a-{number}.md", page("Weather", "Rain."))
    mark = steps(60, lambda: find(home, "Mira swims"))["to_read"]["next"]
    find_module._runs.clear()

    with pytest.raises(OpError) as refusal:
        steps(60, lambda: find(home, "Mira swims", next=mark))
    assert refusal.value.code == "FORGET_NEXT_OUTDATED" and "without `next`" in refusal.value.remediation


def test_what_a_search_keeps_between_its_calls_holds_no_wording_and_no_path(home, steps):  # noqa: F811
    write(home, f"{NOTES}/a-mira-swims.md", page("Mira swims", "Mira swims. [[mira-swims-too]]"))
    for number in range(400):
        write(home, f"{NOTES}/weather-{number}.md", page("Weather", "Rain."))
    reply = steps(400, lambda: find(home, "Mira swims"))

    assert reply["found"] and reply["to_read"]["next"]
    kept = repr(list(find_module._runs.values())).lower()
    assert "mira" not in kept and "weather" not in kept
    assert "mira" not in reply["to_read"]["next"]


# The size of a reply.


def paragraphs(count, words="Mira swims"):
    return "\n\n".join(f"Paragraph {number}. {words} here. " + f"Water and towels {number}. " * 12 for number in range(count))


def test_a_long_page_with_forty_versions_comes_in_parts_and_names_each_place_once(home):  # noqa: F811
    """Defect: one reply shows every version in full and is ten times as large as an assistant can take."""
    text = page("Pool", paragraphs(40), IDENTITY)
    current = write(home, f"{NOTES}/pool.md", text)
    ref = memory_refs.memory_ref(IDENTITY)
    for number in range(40):
        write(home, f"{compiled_history.history_dir(ref)}/20260130T0000{number:02d}Z-pool.json", json.dumps({
            "version": 1, "parent_ref": ref, "path": current, "operation": "edit", "before_hash": "0" * 64, "reason": None,
            "prior": {"source": text.replace("here.", f"there {number}.")}}))

    replies = parts(home, "Mira swims")

    assert all(len(json.dumps(reply)) <= 64 * 1024 for reply in replies)
    listed = [(entry["number"], entry["path"]) for reply in replies for entry in reply["found"]]
    assert len({path for _number, path in listed}) == len(set(listed)) == 41
    page_text = "".join(entry["text"] for reply in replies for entry in reply["found"] if entry["path"] == current)
    assert page_text == text
    assert [reply["found_not_shown"] for reply in replies][-1] == 0 < replies[0]["found_not_shown"]


def test_a_page_longer_than_one_part_goes_on_in_the_next(home):  # noqa: F811
    text = page("Pool", paragraphs(400))
    current = write(home, f"{NOTES}/pool.md", text)

    replies = parts(home, "Mira swims")

    assert len(replies) > 2 and all(len(json.dumps(reply)) <= 64 * 1024 for reply in replies)
    assert "".join(entry["text"] for reply in replies for entry in reply["found"]) == text
    assert {entry["path"] for reply in replies for entry in reply["found"]} == {current}


def test_the_list_to_read_keeps_the_limit_too(home):  # noqa: F811
    state(home).mkdir(parents=True, exist_ok=True)
    write(home, f"{NOTES}/pool.md", page("Pool", "Mira swims."))
    database(state(home) / "collections.sqlite", *(f"[[pool]] {number} " + "wet towel " * 1500 for number in range(20)))

    replies = parts(home, "Mira swims")

    assert all(len(json.dumps(reply)) <= 64 * 1024 for reply in replies)
    shown = "".join(entry.get("text", "") for reply in replies for entry in reply["to_read"]["texts"])
    assert shown.count("wet towel") == 20 * 1500


def test_one_listed_place_is_fetched_in_full_and_in_parts(home):  # noqa: F811
    state(home).mkdir(parents=True, exist_ok=True)
    text = "\n\n".join(["Mira swims.", *(f"Other line {number}. " + "wet " * 60 for number in range(400))])
    database(state(home) / "collections.sqlite", text)

    [entry] = find(home, "Mira swims")["found"]
    assert "Mira swims" in entry["text"] and "Other line" not in entry["text"]
    fetched, mark = "", entry["full"]
    while mark:
        reply = find(home, "Mira swims", next=mark)
        assert len(json.dumps(reply)) <= 64 * 1024
        fetched += reply["found"][0]["text"]
        mark = reply["to_read"].get("next")

    assert fetched == f"[id] 1\n[words] {text}"


def test_what_a_version_says_beyond_the_page_goes_to_the_list_to_read(home):  # noqa: F811
    """Defect: found texts are skipped in the list to read, so a second sentence that only a version has is in neither."""
    write(home, f"{NOTES}/pool.md", page("Pool", "Mira swims.\n\nThe water is cold today.", IDENTITY))
    ref = memory_refs.memory_ref(IDENTITY)
    before = page("Pool", "Mira swims.\n\nThe water is cold today.\n\nShe is in the pool every week.", IDENTITY)
    version = write(home, f"{compiled_history.history_dir(ref)}/20260130T000000Z-pool.json", json.dumps({
        "version": 1, "parent_ref": ref, "path": f"{NOTES}/pool.md", "operation": "edit", "before_hash": "0" * 64,
        "reason": None, "prior": {"source": before}}))

    reply = find(home, "Mira swims")

    [shown] = [entry for entry in reply["found"] if entry["path"] == version]
    [rest] = [entry for entry in reply["to_read"]["texts"] if entry["path"] == version]
    assert "Mira swims" in shown["text"] and "every week" not in shown["text"]
    assert "every week" in rest["text"] and "cold today" not in rest["text"]


# No work grows faster than the data, and each loop looks at the stop.


class Stop:
    def __init__(self, after):
        self.left = after
        self.looks = 0

    def __call__(self):
        self.looks += 1
        self.left -= 1
        return self.left < 0


def test_the_links_of_a_packed_text_look_at_the_stop():
    """Defect: a small packed file with millions of written names goes on long after its time."""
    look = Stop(2)

    def stop():
        if look():
            raise unpack.Stopped

    with pytest.raises(unpack.Stopped):
        ties.Links().add(" a.bc" * 1_000_000, stop)
    assert look.looks == 3


def test_reading_a_packed_text_stops_within_the_file(home):  # noqa: F811
    stop = Stop(3)
    allowance = unpack.Allowance(stop=stop)

    with pytest.raises(unpack.Stopped):
        for _piece in unpack.pieces(gzip.compress(json.dumps(["bc"] * 200_000).encode()), allowance):
            pass
    assert stop.looks == 4


def test_a_document_of_many_levels_keeps_no_path_for_each_of_them():
    """Defect: each level stores the whole path to it, so a few megabytes of brackets take gigabytes."""
    levels, text = 900, '"end"'
    for level in range(levels):
        text = f'{{"a rather long field name {level}": {text}, "beside": "b{level}"}}'

    pieces = list(unpack.texts(text, unpack.Allowance()))

    leaves = [piece for piece in pieces if piece.text.startswith("b") and piece.where is not None and piece.where.name == "beside"]
    assert len(leaves) == levels
    # Each label joins the one above it, and no label repeats the names over it.
    assert all(len(piece.where.name) < 40 for piece in leaves)
    assert max(len(str(piece.where)) for piece in leaves) < 400


def test_twice_as_many_values_take_about_twice_the_work(home):  # noqa: F811
    """Defect: each value is compared with every other one to tell which is the written form of which."""

    def calls(count):
        write(home, f"{KB}/exports/all.json", json.dumps([f"[Mira swims {number}" for number in range(count)]))
        counted = 0

        def count_call(_frame, event, _argument):
            nonlocal counted
            counted += event in ("call", "c_call")

        with request_scope(owner_principal()):
            sys.setprofile(count_call)
            try:
                assert find_module.find(home, ["Mira swims"])["found"]
            finally:
                sys.setprofile(None)
        return counted

    few, more, most = calls(10), calls(400), calls(800)
    assert most - few < 2.5 * (more - few)


def test_the_folders_that_were_not_walked_are_said_too(home, steps):  # noqa: F811
    for number in range(400):
        write(home, f"{NOTES}/deep-{number}/page.md", page("Weather", "Rain."))

    reply = steps(30, lambda: find(home, "Mira swims"))

    assert "not complete" in reply["summary"] and reply["not_checked"]["files"] > 0


def test_the_search_tables_of_a_store_are_listed_once(pages_vault):  # noqa: F811
    """Defect: a page titled with the words gives a place for each row that the store derives from it."""
    write(pages_vault, f"{NOTES}/pool.md", page("Mira swims", "Mira swims. [[pool]]"))
    build_indexes(pages_vault)
    assert migrate_apply(pages_vault) == 0

    entries = [entry for reply in parts(pages_vault, "Mira swims") for entry in reply["found"]
               if entry["path"] == "collections.sqlite"]

    row, derived = entries
    assert "# Mira swims" in row["text"] and derived["not_shown"] and not derived["text"]

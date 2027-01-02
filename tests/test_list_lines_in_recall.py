"""A list's line in a recall carries one of its rows only for an ask that names the list or something in the row."""

from __future__ import annotations

from collections import Counter
from contextlib import nullcontext
from pathlib import Path

import pytest
from test_activate_context_maps import _activate
from test_context_catalogue import _built, _page
from test_governance_egress import _external, write_rule, write_scope
from test_working_set_state import _write_collection, _write_item

from evermatter import (
    context_views,
    list_row_names,
    record_governance,
    record_item_cache,
    request_budget,
    working_set,
    working_set_state,
)
from evermatter import vault as vault_module
from evermatter.governance.principal import RequestPrincipal, owner_principal, request_scope

CID = "12345678-1234-4234-8234-123456789012"
MANIFEST = "  natural_key: [code]\n  fields:\n" + "".join(
    f"    {name}: {{type: {kind}}}\n"
    for name, kind in (("code", "string, required: true"), ("day", "date, required: true"), ("subject", "string"),
                       ("entry", "string"), ("status", "string"))
)
#: A list whose rows stand in one file.
DATASET = """---
type: collection
exomem_id: 6a1f0c3e-52b4-4f0e-8d7a-2c9e1b5d4a70
title: Glaze tests
semantic_profile: records
collection_version: 1
schema_version: 1
lifecycle: active
storage:
  strategy: dataset
  source: rows.csv
  format_version: 1
item_schema:
  natural_key: [code]
  fields:
    code: {type: string, required: true}
    glaze: {type: string}
    note: {type: string}
---
"""
#: The newest row is the pine's.
ROWS = [
    ("a", "2026-05-01", "Juniper", "The exposed chain stitch lay flat."),
    ("b", "2026-05-03", "Juniper", "The second signature sat proud."),
    ("c", "2026-05-05", "Juniper", "The cover board warped."),
    ("d", "2026-05-07", "[[Library/Notes/Walnut|Walnut]]", "The spine was rounded."),
    *((f"l{n}", f"2026-04-0{n}", "Lemon", f"Glue trial number {n}.") for n in range(1, 7)),
    ("p", "2026-05-09", "Pine", "The thread was waxed twice."),
]


def _bindery(vault: Path) -> str:
    coll = _write_collection(vault, "Bindery log", CID, MANIFEST)
    for number, (code, day, subject, entry) in enumerate(ROWS, 1):
        _write_item(
            coll / "Items" / f"{code}.md", type="record", collection_id=CID,
            record_id=f"aaaaaaaa-aaaa-4aaa-8aaa-{number:012d}", schema_version=1, code=code, day=day,
            subject=subject, entry=entry, status="open",
        )
    return (coll / "_collection.md").relative_to(vault).as_posix()


@pytest.fixture
def line(vault: Path) -> dict:
    """The list's line as the map holds it: its newest row."""
    path = _bindery(vault)
    return {"kind": context_views.KIND_COLLECTION, "title": "Bindery log", "ref": "x",
            "state": {"statement": "day: 2026-05-09 · subject: Pine", "source": "records", "path": path}}


def _state(
    vault: Path, turn: str, line: dict, *, uncut: bool = False, caller: RequestPrincipal | None = None,
) -> dict | None:
    """The line's state for the owner, or for `caller`, in a reply that the connector cuts afterwards, or `uncut`."""
    with request_scope(caller or owner_principal(surface="mcp")), (
        nullcontext() if uncut else working_set.named_size(None)
    ):
        (state,) = context_views._list_states(vault, [line], turn)  # noqa: SLF001
    return state


def test_the_line_shows_every_row_that_the_turn_names_newest_first(vault: Path, line: dict) -> None:
    state = _state(vault, "I'm binding Juniper for the exhibition. Which finish do I go with?", line)
    statement = state["statement"]
    assert statement.startswith("3 rows of this list name it: (1) ")
    places = [statement.index(entry) for entry in ("cover board", "sat proud", "chain stitch")]
    assert places == sorted(places)
    assert "waxed" not in statement and state["as_of"] == "2026-05-05"


def test_one_named_row_stands_alone_and_whole(vault: Path, line: dict) -> None:
    statement = _state(vault, "how did walnut go?", line)["statement"]
    assert statement.startswith("code: d · ") and "entry: The spine was rounded." in statement
    # A link finds its row by the name it shows, and a state never serves the link itself.
    assert "status: open" in statement and "[[" not in statement


def test_more_rows_than_the_line_holds_are_counted(vault: Path, line: dict) -> None:
    statement = _state(vault, "Lemon again today", line)["statement"]
    assert statement.startswith("6 rows of this list name it, 5 of them shown: ")
    assert "number 6." in statement and "number 1." not in statement


def test_a_packet_that_nobody_cuts_holds_the_newest_named_rows_that_fit_and_counts_the_rest(vault: Path, line: dict) -> None:
    statement = _state(vault, "I'm binding Juniper for the exhibition.", line, uncut=True)["statement"]
    assert len(statement) <= working_set_state.STATEMENT_MAX_CHARS
    shown = statement.count("code: ")
    assert shown and statement.startswith(f"3 rows of this list name it, {shown} of them shown: (1) code: c ")


@pytest.mark.parametrize("written", ["Field-maple", "[[Library/Notes/field-maple]]", "field maple"])
@pytest.mark.parametrize("said", ["Field maple", "field-maple"])
def test_a_hyphen_is_no_other_name(vault: Path, line: dict, written: str, said: str) -> None:
    row = (vault / line["state"]["path"]).parent / "Items" / "a.md"
    row.write_text(row.read_text(encoding="utf-8").replace("Juniper", f"'{written}'"), encoding="utf-8")
    assert "chain stitch" in _state(vault, f"How did {said} go?", line)["statement"]
    # A part of a hyphenated word names nothing, as a part of any longer word does.
    assert _state(vault, "Where do maple-trees grow?", line) is None
    assert _state(vault, "Is it pine-scented?", line) is None


def test_an_older_row_is_found_by_reading_only_the_files_that_name_it(
    vault: Path, line: dict, decided: list[str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Nobody reads a whole list for one row, and the row may be older than the newest that a read would return."""
    monkeypatch.setattr(working_set_state, "_SUBJECT_ROWS", 2)
    assert "The spine was rounded." in _state(vault, "how did walnut go?", line)["statement"]
    assert {Path(relative).name for relative in decided} == {"d.md"}
    many = _state(vault, "Lemon again today", line)["statement"]
    assert many.startswith("2 rows of this list name it, counted in 2 rows only: ") and "number 6." in many


@pytest.mark.parametrize("turn", ["what's newest in my bindery log?", "BINDERY LOG please"])
def test_an_ask_that_names_only_the_list_keeps_its_newest_row(vault: Path, line: dict, turn: str) -> None:
    assert _state(vault, turn, line) == line["state"]


@pytest.mark.parametrize("turn", [
    "What makes bread rise? One short sentence.",
    # A state is no name, and neither is a date or a one-letter code.
    "How do I open a jar that is stuck?",
    "What happened on 2026-05-09 in history?",
    "What does p stand for in physics?",
    # A part of a longer word names nothing.
    "Where do junipers grow?",
    "",
])
def test_an_ask_about_something_else_gets_the_line_without_a_row(vault: Path, line: dict, turn: str) -> None:
    assert _state(vault, turn, line) is None


def test_a_name_that_is_also_an_ordinary_word_still_counts_as_named(vault: Path, line: dict) -> None:
    """Accepted cost: people type names in lower case, so the word alone cannot be told from the name."""
    assert "glue trial" in _state(vault, "What makes a lemon taste sour?", line)["statement"].lower()


@pytest.mark.parametrize("other", [
    {"kind": context_views.KIND_ANCHOR},
    {"state": {"statement": "latest active note: Glue tests", "source": "note"}},
    {"state": dict(context_views.STATE_UNREAD_FOR_BUDGET)},
])
def test_a_line_that_carries_no_row_of_a_list_keeps_its_state(vault: Path, line: dict, other: dict) -> None:
    item = {**line, **other}
    assert _state(vault, "Tell me about Juniper", item) == item["state"]


def test_a_recall_carries_the_named_rows_and_none_for_another_ask(
    vault: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Through the whole recall: its guard serves the lines as they were recorded, not as a later step left them."""
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    _bindery(vault)
    _built(vault).close()

    def rows(turn: str) -> list[str | None]:
        packet = _activate(vault, turn=turn, max_chars=8000)
        return [
            (item.get("state") or {}).get("statement")
            for block in ("map", "turn_slice")
            for item in (packet.get(block) or {}).get("items", [])
            if item.get("title") == "Bindery log"
        ]

    unrelated = rows("What makes bread rise?")
    assert unrelated and not any(unrelated)
    assert any(row and row.startswith("code: p ") for row in rows("What is newest in my bindery log?"))
    named = [row for row in rows("In my bindery log, how did Walnut go?") if row]
    assert named and all("spine was rounded" in row and "code: p " not in row for row in named)


@pytest.fixture
def decided(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Each row file whose release is decided, in order."""
    seen: list[str] = []
    real = record_governance._authorize  # noqa: SLF001

    def counted(root: Path, relative: str, **kwargs: object) -> bool:
        if "/Items/" in relative:
            seen.append(relative)
        return real(root, relative, **kwargs)

    monkeypatch.setattr(record_governance, "_authorize", counted)
    return seen


@pytest.fixture
def settled(monkeypatch: pytest.MonkeyPatch) -> None:
    """A file counts as unchanged by its stat alone, as one that was written a while ago does."""
    monkeypatch.setattr(vault_module, "GENERATION_RACY_WINDOW_NS", -1)
    monkeypatch.setattr(record_item_cache, "RACY_WINDOW_NS", -1)


@pytest.mark.parametrize("turn", ["What makes bread rise?", "what's newest in my bindery log?"])
def test_a_turn_that_names_no_row_decides_none(vault: Path, line: dict, decided: list[str], turn: str) -> None:
    """The cost of a recall must not grow with the rows of lists that it does not need."""
    _state(vault, turn, line)
    assert decided == []
    _state(vault, "how did walnut go?", line)
    assert decided


def test_a_whole_recall_that_names_no_list_decides_no_row(
    vault: Path, monkeypatch: pytest.MonkeyPatch, decided: list[str],
) -> None:
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    _bindery(vault)
    _built(vault).close()
    _activate(vault, turn="What makes bread rise?", max_chars=8000)  # builds the map, whose lines read each newest row
    decided.clear()
    _activate(vault, turn="Why is the sky blue?", max_chars=8000)
    assert decided == []


def test_only_a_changed_file_is_read_again(
    vault: Path, line: dict, settled: None, monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert _state(vault, "What makes bread rise?", line) is None
    read: list[str] = []
    real = record_item_cache.read_item
    monkeypatch.setattr(
        record_item_cache, "read_item", lambda root, relative, **kw: read.append(relative) or real(root, relative, **kw)
    )
    assert _state(vault, "Why is the sky blue?", line) is None
    assert read == []
    changed = (vault / line["state"]["path"]).parent / "Items" / "a.md"
    changed.write_text(changed.read_text(encoding="utf-8").replace("Juniper", "Hornbeam"), encoding="utf-8")
    assert _state(vault, "Why is the sky blue?", line) is None
    assert [Path(relative).name for relative in read] == ["a.md"]


def test_a_row_is_found_as_soon_as_it_is_written_changed_or_removed(vault: Path, line: dict, settled: None) -> None:
    items = (vault / line["state"]["path"]).parent / "Items"
    assert _state(vault, "Any news on Hornbeam?", line) is None
    _write_item(
        items / "new" / "h.md", type="record", collection_id=CID, record_id="bbbbbbbb-bbbb-4bbb-8bbb-000000000001",
        schema_version=1, code="h", day="2026-05-11", subject="Hornbeam", entry="The boards were cut.", status="open",
    )
    assert "boards were cut" in _state(vault, "Any news on Hornbeam?", line)["statement"]
    written = items / "new" / "h.md"
    written.write_text(written.read_text(encoding="utf-8").replace("Hornbeam", "Rowan"), encoding="utf-8")
    assert _state(vault, "Any news on Hornbeam?", line) is None
    assert "boards were cut" in _state(vault, "Any news on Rowan?", line)["statement"]
    written.unlink()
    assert _state(vault, "Any news on Rowan?", line) is None


#: A list whose rows name other pages.
LINKED = "12345678-1234-4234-8234-123456789013"


@pytest.fixture
def shelf(vault: Path) -> dict:
    """The line of a second list, which a restricted caller reads in part: the link to one page is withheld, and some rows."""
    coll = _write_collection(vault, "Jam shelf", LINKED, MANIFEST)
    for number, (folder, subject) in enumerate(
        (("", "[[Quince]]"), ("", "[[Plum]]"), ("", "Medlar"), *([("hidden/", "Damson")] * 5)), 1,
    ):
        _write_item(
            coll / "Items" / f"{folder}j{number}.md", type="record", collection_id=LINKED,
            record_id=f"bbbbbbbb-bbbb-4bbb-8bbb-{number:012d}", schema_version=1, code=f"j-{number}",
            day=f"2026-06-0{number}", subject=subject, entry="Set well.", status="open",
        )
    for name in ("Quince", "Plum"):
        _page(vault, name)
    write_scope(vault, paths='Notes/Insights/Quince.md", "Records/Jam shelf/Items/hidden/**')
    write_rule(vault, ceiling=0)
    items = coll.relative_to(vault).as_posix() + "/Items"
    with request_scope(_external()):
        assert [record_governance.path_released(vault, path) for path in (
            f"{items}/j1.md", "Knowledge Base/Notes/Insights/Quince.md", f"{items}/hidden/j4.md",
        )] == [True, False, False]
    return {"kind": context_views.KIND_COLLECTION, "title": "Jam shelf", "ref": "y",
            "state": {"statement": "subject: Medlar", "source": "records",
                      "path": (coll / "_collection.md").relative_to(vault).as_posix()}}


@pytest.fixture
def work(monkeypatch: pytest.MonkeyPatch) -> Counter:
    """How often a recall asks for the names of a list, queries one, decides a path and reads an item."""
    done: Counter = Counter()

    def count(owner: object, name: str) -> None:
        real = getattr(owner, name)

        def counted(*args: object, **kwargs: object) -> object:
            done[name] += 1
            return real(*args, **kwargs)

        monkeypatch.setattr(owner, name, counted)

    count(record_governance, "query_collection_and_links")
    count(record_governance, "_authorize")
    count(record_item_cache, "read_item")
    count(list_row_names, "_now")
    return done


#: Names that no row of `shelf` holds, that a link to a withheld page holds, withheld rows, a row and a link for everyone.
NAMES = ("Durian", "Quince", "Damson", "Medlar", "Plum")


def test_no_work_tells_a_restricted_caller_that_a_name_stands_in_a_list(
    vault: Path, shelf: dict, settled: None, work: Counter,
) -> None:
    """The names are kept for every caller, so the time of a lookup would tell of a row or a link that is withheld."""
    assert [bool(_state(vault, f"Did the {name} jam set?", shelf)) for name in NAMES] == [False, True, True, True, True]
    for title, expected in (("", None), ("In my jam shelf, ", shelf["state"])):
        for name in NAMES:
            work.clear()
            assert _state(vault, f"{title}did the {name} jam set?", shelf, caller=_external()) == expected
            assert not work, name


def test_a_whole_recall_does_the_same_work_for_an_absent_and_a_withheld_name(
    vault: Path, shelf: dict, settled: None, work: Counter, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    _built(vault).close()
    _activate(vault, caller=_external(), turn="Did the Lychee jam set?", max_chars=8000)
    done = {}
    for name in NAMES[:3]:
        work.clear()
        packet = _activate(vault, caller=_external(), turn=f"Did the {name} jam set?", max_chars=8000)
        assert any(item["title"] == "Jam shelf" for item in packet["map"]["items"])
        done[name] = dict(work)
    assert done["Durian"] == done["Quince"] == done["Damson"]


@pytest.mark.parametrize("seconds", [0.0, request_budget.ACTIVATION_STAGE_RESERVE_SECONDS])
def test_a_lookup_without_time_says_so_and_keeps_the_newest_row_of_a_named_list(
    vault: Path, line: dict, seconds: float,
) -> None:
    with request_budget.bound_to(seconds):
        assert _state(vault, "how did walnut go?", line) == context_views.STATE_UNREAD_FOR_BUDGET
        assert _state(vault, "what's newest in my bindery log?", line) == line["state"]
    assert "spine was rounded" in _state(vault, "how did walnut go?", line)["statement"]


def test_a_lookup_that_was_cut_goes_on_in_the_next_turn(
    vault: Path, line: dict, settled: None, monkeypatch: pytest.MonkeyPatch,
) -> None:
    read: list[str] = []
    real = record_item_cache.read_item

    def slow(root: Path, relative: str, **kwargs: object) -> object:
        read.append(relative)
        if len(read) == 4:
            raise request_budget.ReadBudgetExhausted
        return real(root, relative, **kwargs)

    monkeypatch.setattr(record_item_cache, "read_item", slow)
    with request_budget.bound_to(30.0):
        assert _state(vault, "What makes bread rise?", line) == context_views.STATE_UNREAD_FOR_BUDGET
        assert _state(vault, "What makes bread rise?", line) is None
    assert len(read) == len(ROWS) + 1


def test_a_file_that_is_no_row_hides_no_name_of_the_others(vault: Path, line: dict) -> None:
    items = (vault / line["state"]["path"]).parent / "Items"
    (items / "note.md").write_text("No front matter, only Hornbeam.\n", encoding="utf-8")
    (items / "picture.png").write_bytes(b"\x89PNG")
    assert "spine was rounded" in _state(vault, "how did walnut go?", line)["statement"]
    assert _state(vault, "Any news on Hornbeam?", line) is None
    (items / "broken.md").write_text("---\nsubject: [Hornbeam\n---\n", encoding="utf-8")
    assert _state(vault, "Any news on Hornbeam?", line) is None
    assert "spine was rounded" in _state(vault, "how did walnut go?", line)["statement"]


def test_a_list_kept_in_one_file_shows_its_named_rows(vault: Path) -> None:
    folder = vault / "Knowledge Base" / "Records" / "Glaze tests"
    folder.mkdir(parents=True)
    rows = "".join(f"s{number},Shino,Trial {number}.\n" for number in range(120))
    (folder / "rows.csv").write_text(
        f"code,glaze,note\nt1,Celadon,Ran at the foot.\n{rows}t2,Tenmoku,Broke rust.\n", encoding="utf-8")
    (folder / "_collection.md").write_text(DATASET, encoding="utf-8")
    line = {"kind": context_views.KIND_COLLECTION, "title": "Glaze tests", "ref": "x",
            "state": {"statement": "code: t1", "source": "records",
                      "path": (folder / "_collection.md").relative_to(vault).as_posix()}}
    assert "Broke rust." in _state(vault, "how did Tenmoku do?", line)["statement"]
    assert _state(vault, "What makes bread rise?", line) is None

"""What a reply says about being behind speaks of the pages that its reader may see, and of no others.

An older index is said to be behind: the map abstains, a flag goes up or a sentence says that recent changes may be
missing. A restricted reader who is told so after a change that it may not see learns that something it may not see
changed. Each case here changes only withheld pages and compares whole replies. Each has its other half: the owner, and
the reader whose own pages changed, still hear that the reply is behind. Invented pages only.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from test_connections_leave_no_trace import (  # noqa: F401 - fixtures
    MOVED,
    NEW,
    NEW_PAGE,
    QUARRY,
    WAYS,
    WITHHELD_WORDS,
    WRITES,
    _change_files,
    _change_store,
    _recalls,
    _settled,
)
from test_deleted_pages_leave_recall import (  # noqa: F401 - fixtures
    KB,
    MILL,
    OWNER,
    WHEEL,
    WHEEL_TALK,
    Served,
    _apart,
    _delete,
    _set,
    _view,
    coordinator_url,
    served,
    stored,
    vault,
)
from test_governance_egress import _external

from evermatter import (
    context_catalogue,
    context_views,
    freshness,
    recall_summary,
    vault_skills,
    view_lag,
    working_set_index,
    working_set_runtime,
)
from evermatter.vault_store import derivation, read

pytestmark = pytest.mark.timeout(300)  # a vault with a store starts slowly on a busy machine

LOG = f"{KB}/log.md"
STORE = pytest.mark.parametrize("served", ["store"], indirect=True)
#: A page deleted from a vault in files is withheld only while an earlier search proves it, so those cases are elsewhere.
CHANGES = [("files", way) for way in WRITES] + [("store", way) for way in WAYS]


def _replies(served: Served, caller, monkeypatch) -> dict[str, dict]:  # noqa: F811 - the parameter is that fixture's value
    said = _recalls(served.root, caller, monkeypatch)
    return said | {ref: _view(served.root, ref, caller) for ref in ("evermatter://map", context_views.UNFILED_REF)}


def _change(served: Served, way: str) -> None:  # noqa: F811
    if served.writer is None:
        _change_files(served.root, way)
    else:
        _change_store(served, way)


def _forget() -> None:
    """The process starts again: what it kept in memory about its last folds and keys is gone, and its rows are not."""
    context_catalogue._CHECKPOINTS.clear()
    context_catalogue._STORE_POINTS.clear()
    working_set_runtime._STAMP_CHECKPOINTS.clear()


def _is_behind(reply: dict) -> bool:
    return recall_summary._LIMIT_STALE in str(reply)


@pytest.mark.parametrize("restarted", [False, True], ids=["same process", "restarted"])
@pytest.mark.parametrize("served, way", CHANGES, indirect=["served"])
def test_no_reply_moves_when_a_page_changes_that_its_reader_may_not_see(served, monkeypatch, way, restarted):  # noqa: F811
    _settled(served, monkeypatch)
    if restarted:
        _forget()
    caller = _external()
    before = _replies(served, caller, monkeypatch)
    assert "map" in before["maps"] and not _is_behind(before), "control: this reader is served, and nothing is behind"
    assert not (apart := _apart(before, _replies(served, caller, monkeypatch))), ("control", apart)

    _change(served, way)

    after = _replies(served, caller, monkeypatch)
    assert not (apart := _apart(before, after)), apart
    assert not [word for word in WITHHELD_WORDS if word in str(after)]


@pytest.mark.parametrize("served", ["files"], indirect=True)
@pytest.mark.parametrize("way", WRITES)
def test_the_line_that_a_save_adds_to_the_log_page_is_no_lag_of_the_index_or_the_map(served, monkeypatch, way):  # noqa: F811
    """The reader may see the log page, but no row of either is made of it. A store has the page in each case above."""
    root, caller = served.root, _external()
    (root / LOG).write_text("# Log\n", encoding="utf-8")
    _settled(served, monkeypatch)
    before = _replies(served, caller, monkeypatch)
    assert "map" in before["maps"] and "index_stale" not in before["anchors"]["generation"], "control"

    _change(served, way)
    (root / LOG).write_text("# Log\n\nA line.\n", encoding="utf-8")
    freshness.on_files_changed(root, changed=[root / LOG], deleted=[])

    after = _replies(served, caller, monkeypatch)
    assert after["maps"].get("map") == before["maps"]["map"]
    assert "index_stale" not in after["anchors"]["generation"]


@pytest.mark.parametrize("served", ["files"], indirect=True)
def test_the_first_change_after_the_first_build_is_folded_from_its_list(served, monkeypatch):  # noqa: F811
    """A build that keeps no point leaves its first change without a list, and that waits for a fold of the whole vault."""
    _settled(served, monkeypatch)
    _replies(served, OWNER, monkeypatch)

    _change(served, "edit")
    _replies(served, OWNER, monkeypatch)

    (entry,) = context_catalogue.ContextCatalogue(served.root).entries_by_id([QUARRY])
    assert "Cuts nothing" in entry.description


@STORE
@pytest.mark.parametrize("way", WAYS)
def test_a_change_before_the_first_recall_after_a_restart_is_not_told_either(served, monkeypatch, way):  # noqa: F811
    """A store names the pages from its own log, so nothing that a process remembers is needed for it."""
    _settled(served, monkeypatch)
    caller = _external()
    before = _replies(served, caller, monkeypatch)

    _change(served, way)
    _forget()

    assert not (apart := _apart(before, _replies(served, caller, monkeypatch))), apart


@pytest.mark.parametrize("way", WRITES)
def test_the_owner_still_hears_that_the_reply_is_behind(served, monkeypatch, way):  # noqa: F811
    _settled(served, monkeypatch)
    before = _replies(served, OWNER, monkeypatch)
    assert before["maps"]["map"]["stale"] is False and not _is_behind(before), "control"

    _change(served, way)

    after = _replies(served, OWNER, monkeypatch)
    assert after["maps"]["map"]["stale"] is True and _is_behind(after["maps"])
    assert after["anchors"]["generation"]["index_stale"] is True and _is_behind(after["anchors"])


@pytest.mark.parametrize("restarted", [False, True], ids=["same process", "restarted"])
def test_a_reader_still_hears_of_a_change_that_it_may_see(served, monkeypatch, restarted):  # noqa: F811
    _settled(served, monkeypatch)
    caller = _external()
    assert "map" in _replies(served, caller, monkeypatch)["maps"], "control"
    if restarted:
        _forget()

    _change(served, "edit")
    _set(served, MILL, "summary", "Grinds nothing now")

    after = _replies(served, caller, monkeypatch)
    assert after["maps"]["abstention"]["reason"] == "index_warming"
    assert after["anchors"]["generation"]["index_stale"] is True and _is_behind(after["anchors"])


@STORE
def test_a_page_that_the_reader_saw_and_that_is_gone_is_in_no_reply(served, monkeypatch):  # noqa: F811
    """The reader is told of the lag, by the page's copy in the trash, and no row of it is served from the older index."""
    _settled(served, monkeypatch)
    caller = _external()
    assert WHEEL in str(_replies(served, caller, monkeypatch)), "control"

    _delete(served, WHEEL_TALK)

    after = _replies(served, caller, monkeypatch)
    assert WHEEL not in str(after) and WHEEL_TALK not in str(after)


@STORE
def test_a_burst_of_changes_that_its_reader_may_not_see_is_not_told(served, monkeypatch):  # noqa: F811
    """Catches a store that stops at the number of pages that a vault of files decides one by one; and a bound that is
    gone, or a visible page that is lost among the hidden ones."""
    pits = [f"{KB}/Notes/gravel-pit-{number}.md" for number in range(view_lag.MAX_DECIDED_PATHS + 1)]
    _settled(served, monkeypatch, *pits)
    caller = _external()
    before = _replies(served, caller, monkeypatch)
    assert "map" in before["maps"] and not _is_behind(before), "control: this reader is served, and nothing is behind"

    fields, body = NEW_PAGE
    for number, pit in enumerate(pits):
        served.run("manage_memory_file", operation="create", path=pit, content=body,
                   frontmatter={**fields, "title": f"{fields['title']} {number}",
                                "exomem_id": f"00000000-0000-4000-8000-{900 + number:012d}"})

    after = _replies(served, caller, monkeypatch)
    assert not (apart := _apart(before, after)), apart
    assert not [word for word in WITHHELD_WORDS if word in str(after)]

    with monkeypatch.context() as shorter:
        shorter.setattr(view_lag, "MAX_DECIDED_STORE_PAGES", len(pits) - 1)
        told = _replies(served, caller, monkeypatch)["maps"]
        assert told.get("abstention", {}).get("reason") == "index_warming", "a burst past the bound is told, as the contract says"
    _set(served, MILL, "summary", "Grinds nothing now")
    told = _replies(served, caller, monkeypatch)["maps"]
    assert told.get("abstention", {}).get("reason") == "index_warming", "one page of the burst is the reader's own"


def test_a_store_decides_as_many_changed_pages_as_the_read_engine_follows():
    """Catches one of the two bounds that moves alone, after which the engine and Python answer one burst differently."""
    trail = Path(__file__).parents[1] / "native/read-engine/src/recall/trail.rs"
    assert f"const CHANGES: usize = {view_lag.MAX_DECIDED_STORE_PAGES};" in trail.read_text(encoding="utf-8")


def _index_state(root) -> tuple[str, str]:
    index = working_set_index.WorkingSetIndex(root)
    try:
        return index.built_at()
    finally:
        index.close()


@STORE
def test_the_log_answers_only_for_the_state_that_was_recorded(served, monkeypatch):  # noqa: F811
    """What the log cannot name counts as a lag that the reader may see."""
    _settled(served, monkeypatch)
    root = served.root
    key, entry = _index_state(root)
    assert read.recorded_revision(key) is not None and entry, "control: the build recorded its state"

    def withheld(key: str, entry: str | None, hidden=(QUARRY, NEW, MOVED)) -> bool:
        return working_set_runtime.lag_is_withheld(root, key, lambda path: path not in hidden, entry=entry)

    assert withheld(key, entry, hidden=()), "nothing changed yet"
    _change(served, "edit")
    assert read.pages_changed_after(root, key, entry) == {QUARRY, LOG}, "each command writes its line to the log page"
    assert withheld(key, entry) and withheld(key, None), "a key that the request read itself needs no entry"
    assert not withheld(key, entry, hidden=()), "a reader who may see the page is told"

    assert not withheld(key, "another entry"), "a store that went another way can have the same revision"
    assert not withheld(key, ""), "a build that recorded no entry"
    assert not withheld(key.replace(":parser:", ":parser:0"), entry), "the parser moved, so any row can have moved"
    assert not withheld(f"{key}0", entry), "the access policy moved"
    monkeypatch.setattr(view_lag, "MAX_DECIDED_STORE_PAGES", 0)
    assert not withheld(key, entry), "more pages than one request decides"


@STORE
def test_a_build_that_is_newer_than_the_request_is_compared_from_the_request_on(served, monkeypatch):  # noqa: F811
    """The build landed while the request read its own snapshot, so the index has a page that this request lacks."""
    _settled(served, monkeypatch)
    root = served.root
    older = read.recorded_revision(_index_state(root)[0])
    _set(served, MILL, "summary", "Grinds nothing now")
    newer = working_set_runtime._live_stamp(root)
    entry = read.log_entry_at(root, newer)
    asked = read.snapshot

    class Older:
        """The request's own snapshot, from before the change."""

        def __init__(self, view) -> None:
            self.view, self.revision, self.connection = view, older, view.connection

    class Opened:
        def __init__(self, root, *, join_request: bool = True, **how) -> None:
            self.opened, self.join = asked(root, join_request=join_request, **how), join_request

        def __enter__(self):
            view = self.opened.__enter__()
            return Older(view) if self.join else view

        def __exit__(self, *raised):
            return self.opened.__exit__(*raised)

    assert read.pages_changed_after(root, newer, entry) == frozenset(), "control: nothing came after that state"
    monkeypatch.setattr(read, "snapshot", Opened)
    assert MILL in read.pages_changed_after(root, newer, entry)


# The skill list ----------------------------------------------------------------------------------------------------- #

HIDDEN_SKILL = f"{QUARRY.rpartition('/')[0]}/slate/{vault_skills.SKILL_FILE}"
SHOWN_SKILL = f"{QUARRY.rpartition('/')[0]}/barley/{vault_skills.SKILL_FILE}"


def _seen(path: str) -> bool:
    return path != HIDDEN_SKILL


@pytest.mark.parametrize("served", ["files"], indirect=True)
def test_the_skill_list_waits_for_no_skill_that_its_reader_may_not_see(served, monkeypatch):  # noqa: F811
    root = served.root
    context_catalogue._mark_behind(root, [HIDDEN_SKILL])
    assert context_views._skill_rows_behind(root), "the owner hears it"
    assert not context_views._skill_rows_behind(root, _seen)
    context_catalogue._mark_behind(root, [SHOWN_SKILL])
    assert context_views._skill_rows_behind(root, _seen)


def test_a_derivation_that_a_request_left_behind_counts_for_the_reader_of_its_page():
    with sqlite3.connect(":memory:") as conn:
        conn.execute("CREATE TABLE store_derivation_queue (path TEXT, revision INTEGER)")
        conn.execute("INSERT INTO store_derivation_queue VALUES (?, 3)", (HIDDEN_SKILL,))
        assert derivation.holds_back_file(conn, 3, vault_skills.SKILL_FILE), "the owner hears it"
        assert not derivation.holds_back_file(conn, 3, vault_skills.SKILL_FILE, _seen)
        conn.execute("INSERT INTO store_derivation_queue VALUES (?, 4)", (SHOWN_SKILL,))
        assert not derivation.holds_back_file(conn, 3, vault_skills.SKILL_FILE, _seen), "a later write"
        assert derivation.holds_back_file(conn, 4, vault_skills.SKILL_FILE, _seen)

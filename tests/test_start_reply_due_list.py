"""A start reply takes the due list from the last build that the background finished.

It built the list itself, so a vault with a long list paid for it in the first reply of every conversation.
These tests run the real build against a real projection, and the release plane under a real policy.
"""

from __future__ import annotations

import datetime as dt
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_connector_boundary import configured_boundary  # noqa: F401
from test_due_state_stale_reuse import (  # noqa: F401 - the autouse fixture and the build counter
    REFRESH,
    _background_refresh,
    _prediction,
    _settle,
    builds,
)
from test_managed_collections_migration import (
    coordinator_url,  # noqa: F401 - the store fixture's dependency
)
from test_vault_store_importer import StoreThread
from test_vault_store_kept_admission import FRAME, VIDEO
from test_vault_store_migration import build_indexes, migrate_apply
from test_vault_store_migration import vault as store_profile_vault  # noqa: F401
from test_vault_store_readers import EXTERNAL, restrict_external

from evermatter import due_state, request_budget
from evermatter import find as find_module
from evermatter.collection_store import connection as store_connection
from evermatter.governance import egress, lifecycle, policy
from evermatter.governance.principal import local_owner_principal, request_scope
from evermatter.vault_store import write

LATE = "2026-08-01"


@pytest.fixture(autouse=True)
def _no_ownership_rotation(monkeypatch: pytest.MonkeyPatch) -> None:
    """The rotation's own save would make a list older than the newest change."""
    monkeypatch.setattr(due_state, "_schedule_ownership_rotation", lambda *_args, **_kwargs: None)


@pytest.fixture
def root(obligations_only: Path) -> Path:
    return obligations_only


def _reply(vault: Path, who=None, *, today: dt.date | None = None) -> dict | None:
    """The due list as a start reply reads it, for the owner unless `who` is given, with time enough for one build."""
    who = who or local_owner_principal(surface="mcp")
    with (
        request_scope(who), request_budget.bound_to(50),
        request_budget.optional_read("due list", at_most=30.0),
    ):
        return due_state.served(vault, principal=who, today=today, last_build=True)
    raise AssertionError("the read of the list was cut")


@contextmanager
def _nothing_built(monkeypatch: pytest.MonkeyPatch):
    """Whatever asks for a build meanwhile, none runs: a reply has only the list from before."""
    with monkeypatch.context() as patched:
        patched.setattr(due_state, "_refresh_soon", lambda *_args: None)
        yield


def _counts(reply: dict | None) -> dict[str, int]:
    return (reply or {}).get("categories") or {}


def test_a_start_reply_never_builds_and_names_the_time_of_an_older_list(
    root: Path, builds: list[str], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    _prediction(root, "one", check_by=LATE)
    due_state.reconcile(root)
    first = _reply(root)
    assert first["total"] == 1 and "as_of" not in first

    _prediction(root, "two", check_by="2026-08-02")
    due_state.reconcile(root)
    now = dt.datetime.now(dt.UTC)
    with _nothing_built(monkeypatch):
        second = _reply(root)
    assert second["top"] == first["top"], "the reply lost the list"
    named = dt.datetime.strptime(second["as_of"], "%Y-%m-%dT%H:%MZ").replace(tzinfo=dt.UTC)
    assert now - dt.timedelta(minutes=5) < named <= now

    third = _reply(root)
    assert third["total"] == 2 and "as_of" not in third, "a reply with time left waits for the new list"
    assert builds == [REFRESH, REFRESH], "a request built the list"


def test_an_item_that_was_finished_since_has_left_the_last_list(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _prediction(root, "open", check_by=LATE)
    _prediction(root, "finished", check_by="2026-07-01")
    due_state.reconcile(root)
    assert _reply(root)["total"] == 2

    _prediction(root, "finished", check_by="2026-07-01", verdict="confirmed")
    due_state.reconcile(root)
    with _nothing_built(monkeypatch):
        after = _reply(root)

    assert [row["due_since"] for row in after["top"]] == [LATE] and after["as_of"]


# ---- who may see what: every page behind the list is asked again, in one set, in every reply


def _page(root: Path, rel: str, frontmatter: str) -> bytes:
    body = f"---\n{frontmatter}---\n\nThe harbour at dawn.\n".encode()
    (root / rel).parent.mkdir(parents=True, exist_ok=True)
    (root / rel).write_bytes(body)
    return body


@pytest.mark.parametrize("change", ["its video is withheld", "the rule names its folder", "it is removed for good"])
def test_a_page_withheld_since_the_build_is_neither_listed_nor_counted(
    store_profile_vault: Path, monkeypatch: pytest.MonkeyPatch, change: str  # noqa: F811
) -> None:
    """Defect: a scene frame has the verdict of its video too, so a frame that did not change was not asked again."""
    root = store_profile_vault
    # The video waits for nothing itself, so the build asks about the frame alone.
    film = "title: Harbour film\ntype: source\nstatus: superseded\n"
    _page(root, VIDEO, film)
    _page(root, FRAME, "title: Harbour frame\ntype: source\ningested_into: []\n"
                       "parent_media: Knowledge Base/Evidence/Video/clip.mp4\n")
    _prediction(root, "one", check_by=LATE)
    restrict_external(root, "tags: [secret]")
    build_indexes(root)
    assert migrate_apply(root) == 0
    thread = StoreThread(root)
    removed: set[str] = set()
    kept = lifecycle.tombstoned_paths
    monkeypatch.setattr(lifecycle, "tombstoned_paths", lambda vault: kept(vault) | frozenset(removed))
    try:
        due_state.reconcile(root)
        before = _counts(_reply(root, EXTERNAL))
        if change == "its video is withheld":
            put = write.PagePut(VIDEO, _page(root, VIDEO, film + "tags: [secret]\n"))
            thread.run(lambda writing: write.commit(
                writing, write.StoreChange(write.Origin.GOVERNED, "test", puts=(put,))))
        elif change == "the rule names its folder":
            scope = policy.governance_root(root) / "scopes" / "secret.yaml"
            scope.write_text(scope.read_text().replace("tags: [secret]", 'paths: ["Evidence/**"]'))
        else:
            removed.add(FRAME)
        with _nothing_built(monkeypatch), pytest.raises(due_state.ListBeingBuilt):
            _reply(root, EXTERNAL)
        after = _counts(_reply(root, EXTERNAL))
    finally:
        _settle()
        thread.close()

    assert (before, after) == ({"prediction_window": 1, "unprocessed_source": 1}, {"prediction_window": 1})


def test_two_connectors_of_the_owner_never_share_a_list(
    configured_boundary, root: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    """Defect: both had one slot, so one got rows that its ceiling withholds, or each lost the list to the other."""
    _config, authenticate = configured_boundary
    page = root / _prediction(root, "private", check_by="2026-07-01")
    page.write_text(page.read_text(encoding="utf-8").replace("type: insight\n", "type: insight\nproject: private-project\n"),
                    encoding="utf-8")
    _prediction(root, "open", check_by=LATE)
    find_module.clear_cache()
    due_state.reconcile(root)
    full, limited = authenticate("full"), authenticate("limited")
    lists = {}
    for name, who in (("full", full), ("limited", limited)):
        lists[name] = _reply(root, who)

    assert (_counts(lists["full"]), _counts(lists["limited"])) == ({"prediction_window": 2}, {"prediction_window": 1})
    with _nothing_built(monkeypatch):
        assert (_reply(root, full), _reply(root, limited)) == (lists["full"], lists["limited"])
    # Recall reads the same builds.
    for who, count in ((limited, 1), (full, 2)):
        with request_scope(who):
            assert len(due_state.served_entries(root, principal=who)) == count


@pytest.mark.parametrize("reader", ["a start reply", "recall"])
def test_a_caller_who_lost_the_owners_queues_gets_no_list_built_with_them(
    root: Path, monkeypatch: pytest.MonkeyPatch, builds: list[str], reader: str  # noqa: F811
) -> None:
    """Defect: no page's verdict covers a queue that only the owner gets, so a kept build served it on."""
    _prediction(root, "one", check_by=LATE)
    due_state.reconcile(root)
    owner = local_owner_principal(surface="mcp")
    assert _reply(root)["total"] == 1
    monkeypatch.setattr(egress, "owner_only_aggregate", lambda *_args, **_kwargs: {"available": False})

    with _nothing_built(monkeypatch), request_scope(owner):
        if reader == "a start reply":
            with pytest.raises(due_state.ListBeingBuilt):
                _reply(root)
        else:
            due_state.served_entries(root, principal=owner)
            assert builds == [REFRESH, threading.current_thread().name], "recall took the kept build"


# ---- when the background builds


def test_a_build_opens_the_store_once_and_not_for_each_page(
    store_profile_vault: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    """Defect: a request holds one view of the store, and the build that left the request held none."""
    root, pages = store_profile_vault, 12
    for number in range(pages):
        _prediction(root, f"late-{number}", check_by=LATE)
    build_indexes(root)
    assert migrate_apply(root) == 0
    thread = StoreThread(root)
    opened: list[Path] = []
    kept = store_connection.store_reader

    def counted(path: Path, *args, **kwargs):
        if threading.current_thread().name == REFRESH:
            opened.append(path)
        return kept(path, *args, **kwargs)

    monkeypatch.setattr(store_connection, "store_reader", counted)
    try:
        due_state.reconcile(root)
        assert _reply(root)["total"] == pages
    finally:
        _settle()
        thread.close()

    assert 0 < len(opened) < pages


def _next_day(monkeypatch: pytest.MonkeyPatch) -> None:
    class Later(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return dt.datetime.now(tz) + dt.timedelta(days=1)

    monkeypatch.setattr(due_state, "dt", SimpleNamespace(**{**vars(dt), "datetime": Later}))


@pytest.mark.parametrize("asks", ["the clock", "the reply"])
def test_what_becomes_due_at_midnight_is_on_the_list_with_no_write(
    root: Path, monkeypatch: pytest.MonkeyPatch, asks: str
) -> None:
    today = dt.datetime.now(dt.UTC).date()
    _prediction(root, "tomorrow", check_by=(today + dt.timedelta(days=1)).isoformat())
    due_state.reconcile(root)
    assert _reply(root) is None, "nothing is due yet"
    _settle()
    due, timer = due_state._SERVE_TIMERS[due_state._serve_name(root)]
    assert 0 < due - time.monotonic() <= 24 * 3600 + 1

    _next_day(monkeypatch)
    if asks == "the clock":
        timer.cancel()
        timer.function(*timer.args)
        _settle()
        with _nothing_built(monkeypatch):
            reply = _reply(root)
    else:
        reply = _reply(root)

    assert _counts(reply) == {"prediction_window": 1} and "as_of" not in reply


def test_a_published_change_is_built_once_and_before_the_next_conversation(
    root: Path, monkeypatch: pytest.MonkeyPatch, builds: list[str]  # noqa: F811
) -> None:
    monkeypatch.setattr(due_state, "_SERVE_SETTLE_SECONDS", 1.0)
    _prediction(root, "one", check_by=LATE)
    due_state.reconcile(root)
    assert _reply(root)["total"] == 1
    _settle()
    due_state._SERVE_TOOK.clear()
    due_state._SERVE_TOOK[due_state._serve_name(root)] = 0.0

    for day in (2, 3, 4):
        _prediction(root, f"late-{day}", check_by=f"2026-08-0{day}")
        due_state.reconcile(root)
        due_state.projection_published(root)
    deadline = time.monotonic() + 60
    while len(builds) < 2 and time.monotonic() < deadline:
        time.sleep(0.02)
    _settle()

    with _nothing_built(monkeypatch):
        reply = _reply(root)
    assert reply["total"] == 4 and "as_of" not in reply
    assert set(builds) == {REFRESH} and len(builds) <= 3, "each change took a build of its own"


@pytest.mark.parametrize("stop", ["its time ends", "it fails"])
def test_reads_that_stop_leave_one_request_for_a_build(
    root: Path, monkeypatch: pytest.MonkeyPatch, builds: list[str], stop: str  # noqa: F811
) -> None:
    _prediction(root, "one", check_by=LATE)
    due_state.reconcile(root)
    _reply(root)
    _settle()
    _prediction(root, "two", check_by="2026-08-02")
    due_state.reconcile(root)
    builds.clear()

    build, started, go_on = due_state._build_served, threading.Event(), threading.Event()

    def held(*args, **kwargs):
        started.set()
        assert go_on.wait(30)
        return build(*args, **kwargs)

    def stops(*_args, **_kwargs):
        raise request_budget.ReadBudgetExhausted("due list") if stop == "its time ends" else OSError("a read failed")

    monkeypatch.setattr(due_state, "_build_served", held)
    try:
        with monkeypatch.context() as patched:
            patched.setattr(due_state, "_rows_still_due", stops)
            for _ in range(3):
                with pytest.raises((request_budget.ReadBudgetExhausted, OSError)):
                    with request_scope(local_owner_principal(surface="mcp")), request_budget.bound_to(50):
                        due_state._start_list(root, today=None, principal=None, purpose=None)
                assert started.wait(30)
    finally:
        go_on.set()
    _settle()

    assert builds == [REFRESH]
    with _nothing_built(monkeypatch):
        assert _reply(root)["total"] == 2


def test_a_build_that_failed_reads_as_failed_until_one_succeeds(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Defect: a list whose build fails each time was reported as being built for ever."""
    _prediction(root, "one", check_by=LATE)
    due_state.reconcile(root)

    def fails(*_args, **_kwargs):
        raise OSError("a read failed")

    with monkeypatch.context() as patched:
        patched.setattr(due_state, "_served_entries_uncached", fails)
        with pytest.raises(RuntimeError, match="failed") as raised:
            _reply(root)
        assert not isinstance(raised.value, due_state.ListBeingBuilt)
    assert _reply(root)["total"] == 1

    _prediction(root, "two", check_by="2026-08-02")
    due_state.reconcile(root)
    with monkeypatch.context() as patched:
        patched.setattr(due_state, "_served_entries_uncached", fails)
        older = _reply(root)
    assert older["total"] == 1 and older["as_of"], "the last good list was lost with the failed build"


def test_a_release_plane_that_cannot_decide_leaves_no_empty_list(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Defect: a build that could not ask who may see a page kept an empty list, which says that nothing is due."""
    _prediction(root, "one", check_by=LATE)
    due_state.reconcile(root)

    def undecided(*_args, **_kwargs):
        raise OSError("the policy cannot be read")

    with monkeypatch.context() as patched:
        patched.setattr(egress, "release_walk_filter", undecided)
        with pytest.raises(RuntimeError):
            _reply(root)
    assert _reply(root)["total"] == 1

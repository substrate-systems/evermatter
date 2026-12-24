"""A start reply takes the due list from the last build that the background finished.

It built the list itself, so a vault with a long list paid for it in the first reply of every conversation.
These tests run the real build against a real projection, and the release plane under a real policy.
"""

from __future__ import annotations

import datetime as dt
import json
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_connector_boundary import configured_boundary  # noqa: F401
from test_due_state_stale_reuse import (  # noqa: F401 - the autouse fixture and the build counter
    REFRESH,
    _background_refresh,
    _prediction,
    _principal,
    _settle,
    builds,
)
from test_managed_collections_migration import (
    coordinator_url,  # noqa: F401 - the store fixture's dependency
)
from test_recent_promotions import _as, _create_entity
from test_vault_store_importer import StoreThread
from test_vault_store_kept_admission import FRAME, VIDEO
from test_vault_store_migration import build_indexes, migrate_apply
from test_vault_store_migration import vault as store_profile_vault  # noqa: F401
from test_vault_store_readers import EXTERNAL, restrict_external

from evermatter import audit, due_state, due_state_queue, promotions, request_budget, review_state
from evermatter import find as find_module
from evermatter.collection_store import connection as store_connection
from evermatter.governance import egress, lifecycle, policy
from evermatter.governance.principal import local_owner_principal, request_scope
from evermatter.vault_store import read as store_read
from evermatter.vault_store import write

LATE = "2026-08-01"


@pytest.fixture(autouse=True)
def _no_ownership_rotation(monkeypatch: pytest.MonkeyPatch) -> None:
    """The rotation's own save would make a list older than the newest change."""
    monkeypatch.setattr(due_state, "_schedule_ownership_rotation", lambda *_args, **_kwargs: None)


@pytest.fixture
def root(obligations_only: Path) -> Path:
    return obligations_only


def _reply(
    vault: Path, who=None, *, today: dt.date | None = None, seconds: float = 30.0, margin: float = 10.0
) -> dict | None:
    """The due list as a start reply reads it, for the owner unless `who` is given.

    It has time enough for one build, and a slow machine may take `margin` longer for one than the last took.
    """
    who = who or local_owner_principal(surface="mcp")
    with (
        pytest.MonkeyPatch.context() as patched, request_scope(who), request_budget.bound_to(50),
        request_budget.optional_read("due list", at_most=seconds),
    ):
        patched.setattr(due_state, "_START_WAIT_MARGIN_SECONDS", margin)
        reply = due_state.served(vault, principal=who, today=today, last_build=True)
        request_budget.checkpoint()  # As the start reply asks it before it takes the list.
        return reply
    raise AssertionError("the read of the list was cut")


def _reply_with_limits(vault: Path, who) -> dict:
    """The due list of a reader that something is withheld from. He never waits, so his first reply has none."""
    with pytest.raises(due_state.ListBeingBuilt):
        _reply(vault, who)
    _settle()
    return _reply(vault, who)


@contextmanager
def _build_held(monkeypatch: pytest.MonkeyPatch):
    """Every build of the list stands still meanwhile."""
    build, go_on = due_state._build_served, threading.Event()

    def held(*args, **kwargs):
        assert go_on.wait(60)
        return build(*args, **kwargs)

    monkeypatch.setattr(due_state, "_build_served", held)
    try:
        yield
    finally:
        go_on.set()
        _settle()
        monkeypatch.setattr(due_state, "_build_served", build)


def _seconds(call) -> tuple[object, float]:
    began = time.monotonic()
    return call(), time.monotonic() - began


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
    assert not due_state._SERVE_TIMERS and not builds, "the background builds for a reader that it knows"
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


def test_a_list_that_is_only_old_says_nothing_and_asks_for_the_next(
    root: Path, builds: list[str], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    """Defect: with no change for five minutes, every start reply said that later changes may be missing."""
    _prediction(root, "one", check_by=LATE)
    due_state.reconcile(root)
    first = _reply(root)
    _settle()
    for build in due_state._SERVE_CACHE.values():
        build["built"] -= due_state._SERVE_CACHE_TTL_SECONDS
    monkeypatch.setattr(due_state, "_await_build", lambda *_args, **_kwargs: pytest.fail("the reply waits"))

    assert _reply(root) == first
    _settle()
    assert builds == [REFRESH], "the pause after the last build holds for a list that is only old"
    due_state._SERVE_RESTS.clear()
    assert _reply(root) == first and "as_of" not in first
    _settle()
    assert builds == [REFRESH, REFRESH]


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
        before = _counts(_reply_with_limits(root, EXTERNAL))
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
        after = _counts(_reply_with_limits(root, EXTERNAL))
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
    lists = {"full": _reply(root, full), "limited": _reply_with_limits(root, limited)}

    assert (_counts(lists["full"]), _counts(lists["limited"])) == ({"prediction_window": 2}, {"prediction_window": 1})
    with _nothing_built(monkeypatch):
        assert (_reply(root, full), _reply(root, limited)) == (lists["full"], lists["limited"])
    # A read of the whole list takes the same builds.
    for who, count in ((limited, 1), (full, 2)):
        with request_scope(who):
            assert len(due_state.served_entries(root, principal=who)) == count


@pytest.mark.parametrize("reader", ["a start reply", "a read of the whole list"])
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
            assert builds == [REFRESH, threading.current_thread().name], "it took the kept build"


def _hide(root: Path, rel: str) -> None:
    page = root / rel
    page.write_text(page.read_text(encoding="utf-8").replace("type: insight\n", "type: insight\ntags: [secret]\n"),
                    encoding="utf-8")
    find_module.clear_cache()


def test_a_reader_with_limits_learns_nothing_of_a_hidden_change(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Defect: his reply carried the time of its list once a page withheld from him had become due."""
    restrict_external(root, "tags: [secret]")
    _prediction(root, "seen", check_by="2099-01-01")
    due_state.reconcile(root)
    before = _reply_with_limits(root, EXTERNAL)
    assert before == {"total": 0, "categories": {}, "top": [], "incomplete": due_state.MAY_LACK_CHANGES}

    _hide(root, _prediction(root, "hidden", check_by=LATE))
    due_state.reconcile(root)
    with _build_held(monkeypatch):
        after, took = _seconds(lambda: _reply(root, EXTERNAL))
    assert json.dumps(after) == json.dumps(before)
    assert took < 5, "his reply took longer after the change"
    assert json.dumps(_reply(root, EXTERNAL)) == json.dumps(before), "the new build tells of it"
    assert _reply(root)["total"] == 1, "the owner has the item"


@pytest.mark.parametrize("change", ["of the withheld record", "of the record that he sees"])
def test_a_finding_over_several_pages_changes_for_a_reader_only_with_what_he_sees(
    root: Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    """Defect: a new record that is withheld from him took the item off his older list."""
    restrict_external(root, "tags: [secret]")
    item, seen, hidden = (_prediction(root, name, check_by="2099-01-01") for name in ("item", "seen", "hidden"))
    _hide(root, hidden)
    due_state.reconcile(root)

    def store(records: list[tuple[str, str]]) -> None:
        finding = audit.unreflected_component(
            {
                "item_path": item, "item_key": "crate-seven", "item_title": "Crate seven",
                "planning_collection_id": str(uuid.UUID(int=7)), "records_collection_id": str(uuid.UUID(int=8)),
            },
            records,
        )
        refs = {path: f"ref:{path}" for path in (item, seen, hidden)}
        payload = json.loads(due_state.state_path(root).read_text(encoding="utf-8"))
        payload["categories"]["unreflected_outcomes"] = {
            item: due_state._bucket([due_state._entry(root, finding, refs)], dt.datetime.now(dt.UTC).date())
        }
        due_state._replace_json(due_state.state_path(root), payload)

    monkeypatch.setattr(review_state, "refs_for_paths", lambda _root, paths: {path: f"ref:{path}" for path in paths})
    store([(seen, "one"), (hidden, "two")])
    before = _reply_with_limits(root, EXTERNAL)
    assert _counts(before) == {"unreflected_outcomes": 1}

    if change == "of the withheld record":
        store([(seen, "one"), (hidden, "two"), (hidden, "three")])
    else:
        store([(seen, "four"), (hidden, "two")])
    with _nothing_built(monkeypatch):
        after = _reply(root, EXTERNAL)
    assert _counts(after) == (_counts(before) if change == "of the withheld record" else {})


# ---- when a start reply waits

def test_a_reply_waits_only_for_a_build_that_fits_its_time(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Defect: a reply waited out its time for a build that never ends that soon, and had only the older list."""
    _prediction(root, "one", check_by=LATE)
    due_state.reconcile(root)
    assert _reply(root)["total"] == 1
    _settle()
    for build in due_state._SERVE_CACHE.values():
        build["took"] = 40.0
    _prediction(root, "two", check_by="2026-08-02")
    due_state.reconcile(root)

    with _build_held(monkeypatch):
        reply, took = _seconds(lambda: _reply(root))
    assert reply["total"] == 1 and reply["as_of"] and took < 5
    with _nothing_built(monkeypatch):
        assert _reply(root)["total"] == 2, "it asked for the build all the same"


@pytest.mark.parametrize("before", ["a list", "no list"])
def test_the_wait_ends_when_a_build_hangs_and_a_long_one_counts_as_failed(
    root: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, before: str
) -> None:
    _prediction(root, "one", check_by=LATE)
    due_state.reconcile(root)
    if before == "a list":
        _reply(root)
        _settle()
        _prediction(root, "two", check_by="2026-08-02")
        due_state.reconcile(root)

    def ends(limit: float) -> None:
        def reply():
            if before == "a list":
                return _reply(root, margin=0.2)
            with pytest.raises(RuntimeError) as raised:
                _reply(root, seconds=limit)
            return raised.value
        answer, took = _seconds(reply)
        assert took < 5
        if before == "a list":
            assert answer["total"] == 1 and answer["as_of"]
        else:
            assert isinstance(answer, due_state.ListBeingBuilt) == (limit < 30)

    with _build_held(monkeypatch):
        ends(1.0)
        monkeypatch.setattr(due_state, "_SERVE_LATE_SECONDS", 0.0)
        for _ in range(2):
            ends(30.0)
        assert sum("longer than ten minutes" in record.getMessage() for record in caplog.records) == 1
    assert _reply(root)["total"] == (2 if before == "a list" else 1)


def test_a_reply_that_is_cut_before_its_first_read_asks_for_a_build(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect: nobody asked for a build then, and nobody knew the reader, so the next replies were cut as well."""
    _prediction(root, "one", check_by=LATE)
    due_state.reconcile(root)

    def cut(*_args, **_kwargs):
        raise request_budget.ReadBudgetExhausted("due list")

    with monkeypatch.context() as patched:
        patched.setattr(due_state, "_start_key", cut)
        with pytest.raises(AssertionError, match="was cut"):
            _reply(root)
    _settle()
    with _nothing_built(monkeypatch):
        assert _reply(root)["total"] == 1


def test_a_read_that_is_cut_after_the_wait_leaves_the_older_list(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Defect: the reply lost the list that it had before the wait."""
    _prediction(root, "one", check_by=LATE)
    due_state.reconcile(root)
    _reply(root)
    _settle()
    _prediction(root, "two", check_by="2026-08-02")
    due_state.reconcile(root)
    newest, reads = due_state._newest_list, []

    def second_never_ends(*args, **kwargs):
        reads.append(True)
        while len(reads) == 2:
            request_budget.checkpoint()
            time.sleep(0.005)
        return newest(*args, **kwargs)

    monkeypatch.setattr(due_state, "_newest_list", second_never_ends)
    monkeypatch.setattr(due_state, "_START_REPLY_SECONDS", 1.0)
    reply = _reply(root, seconds=5.0)
    assert len(reads) == 2 and reply["total"] == 1 and reply["as_of"]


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
    assert 0 < due - time.monotonic() <= 24 * 3600 + due_state._SERVE_DAY_SPREAD_SECONDS + 1

    _next_day(monkeypatch)
    if asks == "the clock":
        due_state._SERVE_RESTS.clear()  # The pause after that build is long over.
        timer.cancel()
        timer.function(*timer.args)
        _settle()
        with _nothing_built(monkeypatch):
            reply = _reply(root)
    else:
        reply = _reply(root)

    assert _counts(reply) == {"prediction_window": 1} and "as_of" not in reply


def test_the_vaults_of_a_host_do_not_all_build_at_midnight(monkeypatch: pytest.MonkeyPatch) -> None:
    now = dt.datetime.now(dt.UTC)
    midnight = dt.datetime.combine(now.date() + dt.timedelta(days=1), dt.time(), dt.UTC)
    monkeypatch.setattr(due_state.random, "uniform", lambda _low, high: high)
    late = due_state._seconds_until_due(None) - (midnight - now).total_seconds()
    assert abs(late - due_state._SERVE_DAY_SPREAD_SECONDS) < 60 < due_state._SERVE_DAY_SPREAD_SECONDS
    # A due time of its own does not wait for that.
    soon = now + dt.timedelta(seconds=300)
    assert due_state._seconds_until_due(soon) < 302


def test_a_vault_that_closes_plans_no_more_builds(root: Path) -> None:
    _prediction(root, "one", check_by=LATE)
    due_state.reconcile(root)
    _reply(root)
    _settle()
    name = due_state._serve_name(root)
    _due, timer = due_state._SERVE_TIMERS[name]

    due_state_queue.stop(root)
    due_state.projection_published(root)
    assert timer.finished.is_set() and name not in due_state._SERVE_TIMERS


def _planned_soon(root: Path) -> bool:
    return due_state._SERVE_TIMERS[due_state._serve_name(root)][0] - time.monotonic() < 5


def test_a_change_of_the_review_state_is_on_the_list_before_the_next_conversation(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect: only a change of the projection planned a build, so the reply after a dismissal had to wait."""
    monkeypatch.setattr(due_state, "_SERVE_SETTLE_SECONDS", 3.0)
    monkeypatch.setattr(due_state, "_SERVE_PAUSE_FACTOR", 0)
    monkeypatch.setattr(due_state.random, "uniform", lambda _low, high: high)
    _prediction(root, "one", check_by=LATE)
    _prediction(root, "two", check_by="2026-08-02")
    due_state.reconcile(root)
    row = _reply(root)["top"][0]
    _settle()
    signal = (review_state.parse_review_ref(row["ref"]), row["fingerprint"])

    review_state.record_surfaced(root, [signal], surface=review_state.SURFACES[0])
    assert not _planned_soon(root), "a delivery stamp changes no list"
    review_state.ReviewStateStore(root).apply(*signal, action="dismiss", why="it is done")
    assert _planned_soon(root)
    built = dict(due_state._SERVE_CACHE)
    deadline = time.monotonic() + 60
    while due_state._SERVE_CACHE.keys() == built.keys() and time.monotonic() < deadline:
        time.sleep(0.02)
    _settle()

    with _nothing_built(monkeypatch):
        reply = _reply(root)
    assert reply["total"] == 1 and "as_of" not in reply


# ---- the promotion notices of a build

@pytest.fixture
def notices(root: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The pages of two entities that one conversation wrote, for the replies to another."""
    _as(monkeypatch, "session-a")
    pages = [_create_entity(root, name) for name in ("Tidal Ledger", "Lantern Register")]
    _as(monkeypatch, "session-b")
    due_state.reconcile(root)
    return pages


def test_a_build_that_settles_a_notice_is_current(
    root: Path, notices: list[str], builds: list[str], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    """Defect: the background settled a notice after its build, so that build was out of date and a second one
    followed."""
    (root / notices[0]).unlink()
    find_module.clear_cache()
    due_state.reconcile(root)
    settled, settle = [], promotions.settle
    monkeypatch.setattr(promotions, "settle", lambda *args: (settled.append(
        threading.current_thread().name), settle(*args)))
    _reply(root)
    _settle()

    assert settled == [REFRESH] and builds == [REFRESH]
    with _nothing_built(monkeypatch):
        reply = _reply(root)
    assert _counts(reply)[promotions.FAMILY] == 1 and "as_of" not in reply


def test_a_notice_written_during_the_proofs_is_on_the_list(
    root: Path, notices: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    proofs, written = promotions.holding_entries, []

    def one_more(*args, **kwargs):
        held = proofs(*args, **kwargs)
        if not written:
            _as(monkeypatch, "session-a")
            writer = threading.Thread(target=lambda: written.append(_create_entity(root, "Copper Almanac")))
            writer.start()
            writer.join(60)
            _as(monkeypatch, "session-b")
        return held

    monkeypatch.setattr(promotions, "holding_entries", one_more)
    _reply(root)
    _settle()
    with _nothing_built(monkeypatch):
        reply = _reply(root)
    assert written and _counts(reply)[promotions.FAMILY] == 3


def test_each_notice_is_proved_in_a_view_of_its_own(
    root: Path, notices: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect: one view over the build and all proofs kept every commit made meanwhile in the write-ahead log."""
    opens, holds = store_read.request_snapshot, promotions.subject_holds
    views, inside, proved = [], [], []

    @contextmanager
    def view(*args, **kwargs):
        with opens(*args, **kwargs):
            if threading.current_thread().name != REFRESH:
                yield
                return
            views.append(object())
            inside.append(views[-1])
            try:
                yield
            finally:
                inside.pop()

    monkeypatch.setattr(store_read, "request_snapshot", view)
    monkeypatch.setattr(promotions, "subject_holds", lambda *args: (proved.append(tuple(inside)), holds(*args))[1])
    _reply(root)
    _settle()
    assert [len(within) for within in proved] == [1, 1] and proved[0] != proved[1]


def test_a_published_change_is_built_once_and_before_the_next_conversation(
    root: Path, monkeypatch: pytest.MonkeyPatch, builds: list[str]  # noqa: F811
) -> None:
    monkeypatch.setattr(due_state, "_SERVE_SETTLE_SECONDS", 1.0)
    monkeypatch.setattr(due_state, "_SERVE_PAUSE_FACTOR", 0)
    _prediction(root, "one", check_by=LATE)
    due_state.reconcile(root)
    assert _reply(root)["total"] == 1
    _settle()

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


def test_the_background_pauses_after_a_build_and_a_reply_does_not_wait_for_that(
    root: Path, monkeypatch: pytest.MonkeyPatch, builds: list[str]  # noqa: F811
) -> None:
    """Defect: under steady saves the background built a long list again and again, with no conversation open."""
    monkeypatch.setattr(due_state, "_SERVE_SETTLE_SECONDS", 0.05)
    build = due_state._build_served

    def slow(*args, **kwargs):
        time.sleep(0.5)
        return build(*args, **kwargs)

    monkeypatch.setattr(due_state, "_build_served", slow)
    name = due_state._serve_name(root)
    _prediction(root, "one", check_by=LATE)
    due_state.reconcile(root)
    _reply(root)
    _reply_with_limits(root, _principal())
    _settle()

    _prediction(root, "two", check_by="2026-08-02")
    due_state.reconcile(root)
    due_state._SERVE_RESTS.clear()
    due_state._build_readers(name)
    _settle()
    assert builds == [REFRESH] * 4, "one build for each reader"
    assert due_state._SERVE_RESTS[name] - time.monotonic() > 8, "the pause is ten times as long as both builds"

    _prediction(root, "three", check_by="2026-08-03")
    due_state.reconcile(root)
    time.sleep(1.5)
    assert builds == [REFRESH] * 4, "the background built in its pause"
    assert due_state._SERVE_TIMERS[name][0] >= due_state._SERVE_RESTS[name], "the change is built after the pause"
    reply = _reply(root)
    assert reply["total"] == 3 and "as_of" not in reply and builds == [REFRESH] * 5


@pytest.mark.parametrize("second", ["succeeds", "fails"])
def test_a_failed_build_is_tried_once_more_with_no_reply_that_asks(
    root: Path, monkeypatch: pytest.MonkeyPatch, second: str
) -> None:
    """Defect: a build that failed left no timer, so the next conversation found no list."""
    monkeypatch.setattr(due_state, "_SERVE_SETTLE_SECONDS", 0.05)
    monkeypatch.setattr(due_state, "_SERVE_PAUSE_FACTOR", 0)
    monkeypatch.setattr(due_state, "_SERVE_RETRY_SECONDS", 0.5)
    _prediction(root, "one", check_by=LATE)
    due_state.reconcile(root)
    build, tries = due_state._served_entries_uncached, []

    def fails(*args, **kwargs):
        tries.append(True)
        if len(tries) == 1 or second == "fails":
            raise OSError("a read failed")
        return build(*args, **kwargs)

    monkeypatch.setattr(due_state, "_served_entries_uncached", fails)
    with pytest.raises(RuntimeError, match="failed"):
        _reply(root)
    deadline = time.monotonic() + 60
    while len(tries) < 2 and time.monotonic() < deadline:
        time.sleep(0.02)
    time.sleep(1.5)
    _settle()

    assert len(tries) == 2, "one more try, and no more"
    assert due_state._serve_name(root) in due_state._SERVE_TIMERS, "the next day has its build all the same"
    with _nothing_built(monkeypatch):
        if second == "succeeds":
            assert _reply(root)["total"] == 1
        else:
            with pytest.raises(RuntimeError, match="failed"):
                _reply(root)


def test_a_projection_whose_rebuild_fails_reads_as_failed_until_one_succeeds(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect: a projection whose rebuild fails each time was reported as a list that is being built, for ever."""
    _prediction(root, "one", check_by=LATE)

    def fails(*_args, **_kwargs):
        raise OSError("a page cannot be read")

    def reply_after_a_rebuild():
        with pytest.raises(RuntimeError):
            _reply(root)
        deadline = time.monotonic() + 60
        while due_state._WARMING and time.monotonic() < deadline:
            time.sleep(0.02)
        return _reply(root)

    with monkeypatch.context() as patched:
        patched.setattr(due_state, "recompute", fails)
        with pytest.raises(RuntimeError, match="projection failed"):
            reply_after_a_rebuild()
        while due_state._WARMING:
            time.sleep(0.02)
    assert reply_after_a_rebuild()["total"] == 1
    assert not due_state._PROJECTION_FAILED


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

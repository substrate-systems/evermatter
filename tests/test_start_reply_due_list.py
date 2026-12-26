"""A start reply takes the due list from the last build that the background finished, and builds one itself only
where no finished build can answer.

It built the list itself each time, so a vault with a long list paid for it in the first reply of every conversation.
These tests run the real build against a real projection, and the release plane under a real policy.
"""

from __future__ import annotations

import datetime as dt
import json
import threading
import time
import uuid
from contextlib import contextmanager, suppress
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_artifact_role_projection import write as experiment
from test_artifact_role_review import method
from test_connector_boundary import configured_boundary  # noqa: F401
from test_due_state_stale_reuse import (  # noqa: F401 - the autouse fixture and the build counter
    INSIGHTS,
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

from evermatter import __main__ as cli
from evermatter import (
    audit,
    due_state,
    due_state_queue,
    promotions,
    request_budget,
    review_state,
    server_runtime,
)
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
def own_build() -> None:
    """The reply's own build of the list has the time that it needs."""


@pytest.fixture(autouse=True)
def _a_long_list(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Without `own_build`, the reply's own build is cut, as on a vault whose list takes longer than a reply has."""
    if "own_build" in request.fixturenames:
        return
    build = due_state._refresh_served

    def cut(*args, **kwargs):
        if threading.current_thread().name != REFRESH:
            raise request_budget.ReadBudgetExhausted("due list")
        return build(*args, **kwargs)

    monkeypatch.setattr(due_state, "_refresh_served", cut)


@pytest.fixture
def root(obligations_only: Path) -> Path:
    return obligations_only


def _reply(vault: Path, who=None, *, today: dt.date | None = None, seconds: float = 30.0) -> dict | None:
    """The due list as a start reply reads it, for the owner unless `who` is given."""
    who = who or local_owner_principal(surface="mcp")
    with request_scope(who), request_budget.bound_to(50), request_budget.optional_read("due list", at_most=seconds):
        reply = due_state.served(vault, principal=who, today=today, last_build=True)
        request_budget.checkpoint()  # As the start reply asks it before it takes the list.
        return reply
    raise AssertionError("the read of the list was cut")


def _ask(vault: Path, who=None) -> None:
    """One start reply, whatever it says, and the end of the build that it asks for."""
    with suppress(RuntimeError):
        _reply(vault, who)
    _settle()


def _listed(vault: Path, who=None) -> dict | None:
    """The reply after that: the list of the newest build."""
    _ask(vault, who)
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


def _list_built() -> None:
    """Wait until the background has built a first list, and before it the projection that it needs."""
    end = time.monotonic() + 60
    while (not due_state._SERVE_RESTS or due_state._SERVE_REFRESHING) and time.monotonic() < end:
        time.sleep(0.01)
    assert due_state._SERVE_RESTS, "nothing built a list"


@pytest.mark.parametrize("projection", ["usable", "missing", "unreadable", "of an older version"])
def test_a_server_process_on_a_file_vault_builds_the_due_list_before_any_conversation(
    root: Path, projection: str
) -> None:
    """Defect: only the store's queue built at the start. A local client owns its server process, so in file mode the
    first start reply of each conversation found no list, and no later reply carries one."""
    _prediction(root, "one", check_by=LATE)
    state = due_state.state_path(root)
    if projection != "missing":
        due_state.reconcile(root)
    if projection == "unreadable":
        state.write_text("{", encoding="utf-8")
    elif projection == "of an older version":
        state.write_text(json.dumps({**json.loads(state.read_text(encoding="utf-8")), "version": 1}), encoding="utf-8")
    due_state.reset_serve_cache()

    server_runtime._build_due_list(root)
    _list_built()

    first = _reply(root)
    assert _counts(first) == {"prediction_window": 1} and "as_of" not in first


def test_a_server_process_on_a_store_vault_leaves_the_first_build_to_the_queue(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two rebuilds of one projection would run at once, and one before the store is open would fail."""
    asked: list[Path] = []
    monkeypatch.setattr(due_state, "build_after_start", asked.append)
    server_runtime._build_due_list(root)
    monkeypatch.setattr("evermatter.vault_store.mode.store_mode_active", lambda _root: True)
    server_runtime._build_due_list(root)
    assert asked == [root]


@pytest.mark.parametrize("command", [["bootstrap", "--json"], ["read_memory", f"{INSIGHTS}/one.md"], ["--version"]])
def test_a_command_that_runs_once_asks_for_no_build(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], command: list[str]
) -> None:
    """Its process ends before a background build could serve anybody. A start reply there builds its list itself."""
    _prediction(root, "one", check_by=LATE)
    due_state.reconcile(root)
    due_state.reset_serve_cache()
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(root))
    asked: list[str] = []
    for name in ("build_after_start", "_refresh_soon", "_remember_reader"):
        monkeypatch.setattr(due_state, name, lambda *_args, name=name: asked.append(name))
    with suppress(SystemExit):
        assert cli.main(command) == 0
    assert capsys.readouterr().out and asked == []


@contextmanager
def _nothing_built(monkeypatch: pytest.MonkeyPatch):
    """Whatever asks for a build meanwhile, none runs: a reply has only the list from before."""
    with monkeypatch.context() as patched:
        patched.setattr(due_state, "_refresh_soon", lambda *_args: None)
        yield


def _counts(reply: dict | None) -> dict[str, int]:
    return (reply or {}).get("categories") or {}


# ---- the reply's own build, where no finished build can answer


@pytest.mark.parametrize("reader", ["the owner", "a guest"])
def test_a_reply_builds_the_list_itself_where_no_finished_build_can_answer(
    pages: _Pages, own_build, builds: list[str], monkeypatch: pytest.MonkeyPatch, reader: str  # noqa: F811
) -> None:
    """Defect: only the background built, so a client with one process for each conversation had no list in any."""
    who, here = EXTERNAL if reader == "a guest" else None, threading.current_thread().name
    pages.begin("tags: [secret]")
    pages.due("seen", LATE)
    pages.withhold(pages.due("hidden", "2026-08-02"))
    due_state.reconcile(pages.root)
    due_state.reset_serve_cache()

    first = _reply(pages.root, who)
    _settle()
    assert first["total"] == (1 if who else 2) and "as_of" not in first
    # The background takes that build over: it makes no second one, and plans the next.
    assert builds == [here] and due_state._serve_name(pages.root) in due_state._SERVE_TIMERS
    with _nothing_built(monkeypatch):
        assert json.dumps(_reply(pages.root, who)) == json.dumps(first)
    due_state.reset_serve_cache()
    due_state._remember_reader(_reader(pages.root, who))
    due_state._refresh_soon(pages.root, _reader(pages.root, who))
    _settle()
    with _nothing_built(monkeypatch):
        assert json.dumps(_reply(pages.root, who)) == json.dumps(first), "the background builds another list"
    assert builds == [here, REFRESH]


def _reader(root: Path, who) -> due_state._Refresh:
    who, today = who or local_owner_principal(surface="mcp"), dt.datetime.now(dt.UTC).date()
    return due_state._Refresh(due_state._serve_key(root, who, None, today, None, None), today, None, who, None, who)


def test_a_reply_builds_a_list_again_that_cannot_answer_any_more(
    root: Path, own_build, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The kept list cannot say what is due on a page that its reader can read only now."""
    restrict_external(root, "tags: [secret]")
    _prediction(root, "stays", check_by="2026-08-02")
    page = root / _prediction(root, "opens", check_by=LATE)
    _hide(root, page.relative_to(root).as_posix())
    due_state.reconcile(root)
    assert _listed(root, EXTERNAL)["total"] == 1

    page.write_text(page.read_text(encoding="utf-8").replace("tags: [secret]\n", ""), encoding="utf-8")
    find_module.clear_cache()
    with _nothing_built(monkeypatch):
        assert _reply(root, EXTERNAL)["total"] == 2


@pytest.mark.parametrize("held", ["the background's build", "another reply's build"])
def test_a_reply_waits_for_no_other_build(
    root: Path, own_build, monkeypatch: pytest.MonkeyPatch, held: str
) -> None:
    _prediction(root, "one", check_by=LATE)
    due_state.reconcile(root)
    build, started, go_on = due_state._served_entries_uncached, threading.Event(), threading.Event()
    other = REFRESH if held == "the background's build" else "another reply"

    def stands_still(*args, **kwargs):
        if threading.current_thread().name == other:
            started.set()
            assert go_on.wait(60)
        return build(*args, **kwargs)

    monkeypatch.setattr(due_state, "_served_entries_uncached", stands_still)
    said: list = []
    try:
        if other == REFRESH:
            due_state._remember_reader(_reader(root, None))
            due_state._refresh_soon(root, _reader(root, None))
        else:
            threading.Thread(target=lambda: said.append(_reply(root)), name=other).start()
        assert started.wait(60)
        with _nothing_built(monkeypatch):
            began = time.monotonic()
            if other == REFRESH:
                assert _reply(root)["total"] == 1
            else:
                # One try for each reader: a second build beside the first would make both late.
                with pytest.raises(due_state.ListBeingBuilt):
                    _reply(root)
            assert time.monotonic() - began < 20, "the reply waited"
    finally:
        go_on.set()
    deadline = time.monotonic() + 60
    while other != REFRESH and not said and time.monotonic() < deadline:
        time.sleep(0.01)
    _settle()
    assert [reply["total"] for reply in said] == ([] if other == REFRESH else [1])


@pytest.mark.parametrize("end", ["its time is over", "it fails"])
def test_a_reply_leaves_a_build_that_it_cannot_end_to_the_background(
    root: Path, own_build, monkeypatch: pytest.MonkeyPatch, end: str
) -> None:
    """Otherwise each reply on a vault with a long list would spend all its time on a build again."""
    _prediction(root, "one", check_by=LATE)
    due_state.reconcile(root)
    build, tries = due_state._served_entries_uncached, []

    def long(*args, **kwargs):
        if threading.current_thread().name != REFRESH:
            tries.append(True)
            if end == "it fails":
                raise OSError("a read failed")
            while request_budget.current().remaining() > 0:
                time.sleep(0.05)
        return build(*args, **kwargs)

    def being_built() -> None:
        with pytest.raises(due_state.ListBeingBuilt):
            _reply(root, seconds=3.0)

    monkeypatch.setattr(due_state, "_served_entries_uncached", long)
    with _nothing_built(monkeypatch):
        if end == "it fails":
            with pytest.raises(OSError):
                _reply(root)
        else:
            being_built()
        being_built()
        assert len(tries) == 1, "a second reply tried it again"
        # A store that closes and opens again is a new start.
        due_state.end_builds(root)
        with suppress(OSError, due_state.ListBeingBuilt):
            _reply(root, seconds=3.0)
        assert len(tries) == 2
    _ask(root)
    with _nothing_built(monkeypatch):
        assert _reply(root)["total"] == 1
    assert len(tries) == 2


def test_a_start_reply_never_waits_and_names_the_time_of_an_older_list(
    root: Path, builds: list[str], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    _prediction(root, "one", check_by=LATE)
    due_state.reconcile(root)
    assert not due_state._SERVE_TIMERS and not builds, "the background builds for a reader that it knows"
    with pytest.raises(due_state.ListBeingBuilt):
        _reply(root)
    _settle()
    first = _reply(root)
    assert first["total"] == 1 and "as_of" not in first

    _prediction(root, "two", check_by="2026-08-02")
    due_state.reconcile(root)
    now = dt.datetime.now(dt.UTC)
    with _build_held(monkeypatch):
        second, took = _seconds(lambda: _reply(root))
    assert took < 5, "the reply waited for the build that it asked for"
    assert second["top"] == first["top"], "the reply lost the list"
    named = dt.datetime.strptime(second["as_of"], "%Y-%m-%dT%H:%MZ").replace(tzinfo=dt.UTC)
    assert now - dt.timedelta(minutes=5) < named <= now

    third = _reply(root)
    assert third["total"] == 2 and "as_of" not in third, "the reply after the change did not ask for the new list"
    assert builds == [REFRESH, REFRESH], "a request built the list"


def test_a_list_that_is_only_old_says_nothing_and_asks_for_the_next(
    root: Path, builds: list[str]  # noqa: F811
) -> None:
    """Defect: with no change for five minutes, every start reply said that later changes may be missing."""
    _prediction(root, "one", check_by=LATE)
    due_state.reconcile(root)
    first = _listed(root)
    for build in due_state._SERVE_CACHE.values():
        build["built"] -= due_state._SERVE_CACHE_TTL_SECONDS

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
    assert _listed(root)["total"] == 2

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
        before = _counts(_listed(root, EXTERNAL))
        if change == "its video is withheld":
            put = write.PagePut(VIDEO, _page(root, VIDEO, film + "tags: [secret]\n"))
            thread.run(lambda writing: write.commit(
                writing, write.StoreChange(write.Origin.GOVERNED, "test", puts=(put,))))
        elif change == "the rule names its folder":
            scope = policy.governance_root(root) / "scopes" / "secret.yaml"
            scope.write_text(scope.read_text().replace("tags: [secret]", 'paths: ["Evidence/**"]'))
        else:
            removed.add(FRAME)
        with _nothing_built(monkeypatch):
            at_once = _counts(_reply(root, EXTERNAL))
        after = _counts(_listed(root, EXTERNAL))
    finally:
        _settle()
        thread.close()

    assert before == {"prediction_window": 1, "unprocessed_source": 1}
    assert at_once == after == {"prediction_window": 1}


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
    lists = {"full": _listed(root, full), "limited": _listed(root, limited)}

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
    assert _listed(root)["total"] == 1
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
    page.write_text(page.read_text(encoding="utf-8").replace("status: active\n", "status: active\ntags: [secret]\n"),
                    encoding="utf-8")
    find_module.clear_cache()


def test_a_reader_with_limits_learns_nothing_of_a_hidden_change(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Defect: his reply carried the time of its list once a page withheld from him had become due."""
    restrict_external(root, "tags: [secret]")
    _prediction(root, "seen", check_by="2099-01-01")
    due_state.reconcile(root)
    before = _listed(root, EXTERNAL)
    assert before == {"total": 0, "categories": {}, "top": [], "incomplete": due_state.MAY_LACK_CHANGES}

    _hide(root, _prediction(root, "hidden", check_by=LATE))
    due_state.reconcile(root)
    with _build_held(monkeypatch):
        after, took = _seconds(lambda: _reply(root, EXTERNAL))
    assert json.dumps(after) == json.dumps(before)
    assert took < 5, "his reply took longer after the change"
    assert json.dumps(_reply(root, EXTERNAL)) == json.dumps(before), "the new build tells of it"
    assert _listed(root)["total"] == 1, "the owner has the item"


def _store_findings(root: Path, findings: dict[str, list[tuple[str, str]]]) -> None:
    """Store one finding for each item, about the records that are joined to it, as an audit would."""
    today, stored = dt.datetime.now(dt.UTC).date(), {}
    for number, (item, records) in enumerate(findings.items()):
        finding = audit.unreflected_component(
            {
                "item_path": item, "item_key": f"crate-{number}", "item_title": f"Crate {number}",
                "planning_collection_id": str(uuid.UUID(int=7)), "records_collection_id": str(uuid.UUID(int=8)),
            },
            records,
        )
        refs = {path: f"ref:{path}" for path in (item, *(path for path, _key in records))}
        stored[item] = due_state._bucket([due_state._entry(root, finding, refs)], today)
    payload = json.loads(due_state.state_path(root).read_text(encoding="utf-8"))
    payload["categories"]["unreflected_outcomes"] = stored
    due_state._replace_json(due_state.state_path(root), payload)


@pytest.mark.parametrize(("change", "he_keeps", "owner_keeps"), [
    ("the withheld record changes", True, False),
    ("the record that he sees changes", False, False),
    ("the withheld record is gone", True, False),
    ("the record that he sees is gone", False, False),
    ("the record that he sees is withheld", False, True),
    ("the page of the item is gone", False, False),
    ("the page of the item is withheld", False, True),
])
def test_a_finding_over_several_pages_changes_for_a_reader_only_with_what_he_sees(
    root: Path, monkeypatch: pytest.MonkeyPatch, change: str, he_keeps: bool, owner_keeps: bool
) -> None:
    """Defect: a new record that is withheld from him took the item off his older list."""
    restrict_external(root, "tags: [secret]")
    item, seen, hidden = (_prediction(root, name, check_by="2099-01-01") for name in ("item", "seen", "hidden"))
    _hide(root, hidden)
    due_state.reconcile(root)
    monkeypatch.setattr(review_state, "refs_for_paths", lambda _root, paths: {path: f"ref:{path}" for path in paths})
    records = [(seen, "one"), (hidden, "two")]
    _store_findings(root, {item: records})
    before, owners = _listed(root, EXTERNAL), _listed(root)
    assert _counts(before) == _counts(owners) == {"unreflected_outcomes": 1}

    page = hidden if change.startswith("the withheld record") else item if change.startswith("the page") else seen
    if change.endswith("changes"):
        _store_findings(root, {item: [*records, (page, "three")]})
    elif change.endswith("is gone"):
        (root / page).unlink()
        find_module.clear_cache()
    else:
        _hide(root, page)
    with _nothing_built(monkeypatch):
        after, owners_after = _reply(root, EXTERNAL), _reply(root)

    if he_keeps:
        assert json.dumps(after) == json.dumps(before)
    else:
        assert _counts(after) == {} and after["incomplete"] == due_state.MAY_LACK_CHANGES
    if owner_keeps:
        assert owners_after == owners
    else:
        assert _counts(owners_after) == {} and owners_after["as_of"], "the owner is not told of a known change"


class _Pages:
    """A vault in one storage mode, and how its pages change there. No change goes to the projection by itself."""

    def __init__(self, root: Path, *, stored: bool) -> None:
        self.root, self.stored, self.thread = root, stored, None

    def begin(self, rule: str | None) -> None:
        """Withhold what `rule` names from the external audience, if anything, and take the storage mode."""
        if rule is not None:
            restrict_external(self.root, rule)
        if self.stored:
            build_indexes(self.root)
            assert migrate_apply(self.root) == 0
            self.thread = StoreThread(self.root)

    def _commit(self, **change) -> None:
        self.thread.run(lambda writing: write.commit(
            writing, write.StoreChange(write.Origin.GOVERNED, "test", **change)))

    def due(self, slug: str, check_by: str) -> str:
        """A page with an item that is due since `check_by`."""
        return self._kept(_prediction(self.root, slug, check_by=check_by))

    def trial(self, slug: str) -> str:
        """An experiment with a method that no other page holds yet: a finding that the projection does not store."""
        body = method(cue=f"Reusable method: stir {slug} twice.")
        return self._kept(experiment(self.root, body, f"Knowledge Base/Notes/Experiments/{slug}.md"))

    def _kept(self, rel: str) -> str:
        """`rel`, taken into the store in store mode."""
        if self.thread is not None:
            body = (self.root / rel).read_bytes()
            (self.root / rel).unlink()
            self._commit(puts=(write.PagePut(rel, body),))
        return rel

    def withhold(self, rel: str) -> None:
        """Give the page the tag that the rule names."""
        if self.thread is None:
            _hide(self.root, rel)
            return
        body = store_read.owned_bytes(self.root, rel)
        assert b"status: active\n" in body
        self._commit(puts=(write.PagePut(rel, body.replace(b"status: active\n", b"status: active\ntags: [secret]\n")),))

    def delete(self, rel: str) -> None:
        if self.thread is None:
            (self.root / rel).unlink()
            find_module.clear_cache()
        else:
            self._commit(deletes=(write.PageDelete(rel),))

    def move(self, rel: str, to: str) -> None:
        if self.thread is None:
            (self.root / to).parent.mkdir(parents=True, exist_ok=True)
            (self.root / rel).rename(self.root / to)
            find_module.clear_cache()
        else:
            self._commit(moves=(write.PageMove(rel, to),))


@pytest.fixture(params=["files", "a store"])
def pages(request: pytest.FixtureRequest):
    stored = request.param == "a store"
    made = _Pages(request.getfixturevalue("store_profile_vault" if stored else "root"), stored=stored)
    yield made
    _settle()
    if made.thread is not None:
        made.thread.close()


CLOSED = "Knowledge Base/Notes/Closed"
ROLE = "artifact_role_promotion"


def test_full_owner_needs_no_release_decision_per_page(
    pages: _Pages, own_build, monkeypatch: pytest.MonkeyPatch
) -> None:
    pages.begin("tags: [secret]")
    paths = {pages.due(slug, LATE) for slug in ("first", "second")}
    due_state.reconcile(pages.root)
    due_state.reset_serve_cache()
    decide, asked = egress._decide_path, []

    def counted(root, path, **kwargs):
        asked.append(path)
        return decide(root, path, **kwargs)

    monkeypatch.setattr(egress, "_decide_path", counted)
    first = _reply(pages.root)
    _settle()
    assert first["total"] == len(paths)
    assert _reply(pages.root) == first
    assert paths.isdisjoint(asked), asked


@pytest.mark.parametrize("projection", ["does not know it yet", "knows it"])
@pytest.mark.parametrize("change", ["deleted", "moved", "moved into a closed folder", "withheld"])
def test_a_page_that_a_reader_lost_takes_only_its_own_items_off_his_list(
    pages: _Pages, monkeypatch: pytest.MonkeyPatch, change: str, projection: str
) -> None:
    """Defect: a page that was deleted or moved read as a changed release, so its reader, the owner too, had no list
    until the next build. A guest gets one reply for a page that is gone, one that is withheld and one that never was."""
    closed = change == "moved into a closed folder"
    pages.begin(f'paths: ["{CLOSED}/**"]' if closed else "tags: [secret]")
    pages.due("stays", "2026-08-02")
    due_state.reconcile(pages.root)
    never_there = _listed(pages.root, EXTERNAL)
    leaves = pages.due("leaves", LATE)
    due_state.reconcile(pages.root)
    assert _listed(pages.root, EXTERNAL)["total"] == _listed(pages.root)["total"] == 2

    if change == "deleted":
        pages.delete(leaves)
    elif change == "withheld":
        pages.withhold(leaves)
    else:
        pages.move(leaves, f"{CLOSED}/leaves.md" if closed else leaves.replace("leaves.md", "elsewhere.md"))
    if projection == "knows it":
        due_state.reconcile(pages.root)
    with _nothing_built(monkeypatch):
        guest, owner = _reply(pages.root, EXTERNAL), _reply(pages.root)

    assert never_there["total"] == 1 and json.dumps(guest) == json.dumps(never_there)
    if change == "withheld":
        assert owner["total"] == 2, "nothing is withheld from the owner"
        return
    assert [row["due_since"] for row in owner["top"]] == ["2026-08-02"] and owner["as_of"]
    # The reply asks for a new build, and that one is current.
    after = _listed(pages.root)
    due = 2 if change != "deleted" and projection == "knows it" else 1
    assert _counts(after)["prediction_window"] == due and "as_of" not in after


@pytest.mark.parametrize("rule", [None, "tags: [secret]"], ids=["no policy", "a policy"])
@pytest.mark.parametrize("change", ["deleted", "moved"])
@pytest.mark.parametrize("finding", ["prediction_window", ROLE])
def test_a_page_that_is_gone_is_a_known_change_with_and_without_a_policy(
    pages: _Pages, monkeypatch: pytest.MonkeyPatch, finding: str, change: str, rule: str | None
) -> None:
    """Defect: without a policy no page is asked again. The item of a page that was gone left the list, but the reply
    gave no `as_of` and asked for no build. And a build that was asked for kept the list with that page."""
    pages.begin(rule)
    pages.due("stays", "2026-08-02")
    pages.trial("holds")
    leaves = pages.trial("leaves") if finding == ROLE else pages.due("leaves", LATE)
    due_state.reconcile(pages.root)
    assert _listed(pages.root)["total"] == 3

    if change == "deleted":
        pages.delete(leaves)
    else:
        pages.move(leaves, leaves.replace("leaves.md", "elsewhere.md"))
    with _nothing_built(monkeypatch):
        reply = _reply(pages.root)
    assert _counts(reply) == {"prediction_window": 1, ROLE: 1} and reply["as_of"]
    # The next reply asks for a build, and that one is current, although the projection does not know of the change.
    after = _listed(pages.root)
    assert _counts(after) == {"prediction_window": 1, ROLE: 1} and "as_of" not in after


@pytest.mark.parametrize("projection", ["does not know it yet", "knows it"])
@pytest.mark.parametrize("change", ["deleted", "moved", "withheld"])
def test_a_page_with_a_role_finding_takes_only_its_own_finding_off_the_list(
    pages: _Pages, monkeypatch: pytest.MonkeyPatch, change: str, projection: str
) -> None:
    """Defect: a changed set of role findings took all of them off the older list, those of the other pages too."""
    pages.begin("tags: [secret]")
    pages.due("stays", "2026-08-02")
    pages.trial("holds")
    due_state.reconcile(pages.root)
    never_there = _listed(pages.root, EXTERNAL)
    leaves = pages.trial("leaves")
    due_state.reconcile(pages.root)
    for who in (EXTERNAL, None):
        assert _counts(_listed(pages.root, who)) == {"prediction_window": 1, ROLE: 2}

    if change == "deleted":
        pages.delete(leaves)
    elif change == "withheld":
        pages.withhold(leaves)
    else:
        pages.move(leaves, leaves.replace("leaves.md", "elsewhere.md"))
    if projection == "knows it":
        due_state.reconcile(pages.root)
    with _nothing_built(monkeypatch):
        guest, owner = _reply(pages.root, EXTERNAL), _reply(pages.root)

    assert _counts(never_there) == {"prediction_window": 1, ROLE: 1}
    assert json.dumps(guest) == json.dumps(never_there)
    if change != "withheld":
        assert _counts(owner) == _counts(never_there) and owner["as_of"]


@pytest.mark.parametrize("reader", ["a start reply", "a read of the whole list"])
def test_a_dismissed_role_finding_leaves_an_older_list_at_once(
    root: Path, monkeypatch: pytest.MonkeyPatch, reader: str
) -> None:
    """Defect: an older build did not know which review decision is about it, so the finding counted as open again."""
    _prediction(root, "stays", check_by="2026-08-02")
    experiment(root, method())
    due_state.reconcile(root)
    before = _listed(root)
    assert _counts(before) == {"prediction_window": 1, ROLE: 1}
    row = next(row for row in before["top"] if row["category"] == ROLE)
    review_state.ReviewStateStore(root).apply(
        review_state.parse_review_ref(row["ref"]), row["fingerprint"], action="dismiss", why="it is done")

    owner = local_owner_principal(surface="mcp")
    with _nothing_built(monkeypatch), request_scope(owner):
        if reader == "a start reply":
            after = _reply(root)
            assert (_counts(after), after["outstanding_total"]) == ({"prediction_window": 1}, 2)
        else:
            assert [row["category"] for row in due_state.served_entries(root, principal=owner)] == ["prediction_window"]


def test_a_withheld_page_that_is_deleted_changes_nothing_for_the_reader(
    pages: _Pages, monkeypatch: pytest.MonkeyPatch
) -> None:
    pages.begin("tags: [secret]")
    pages.due("stays", "2026-08-02")
    hidden = pages.due("hidden", LATE)
    pages.withhold(hidden)
    due_state.reconcile(pages.root)
    before = _listed(pages.root, EXTERNAL)
    assert before["total"] == 1

    pages.delete(hidden)
    with _nothing_built(monkeypatch):
        at_once = _reply(pages.root, EXTERNAL)
        due_state.reconcile(pages.root)
        assert json.dumps(at_once) == json.dumps(_reply(pages.root, EXTERNAL)) == json.dumps(before)


def test_a_page_that_becomes_readable_withholds_the_list_until_the_next_build(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The kept list cannot say what is due on it."""
    restrict_external(root, "tags: [secret]")
    _prediction(root, "stays", check_by="2026-08-02")
    page = root / _prediction(root, "opens", check_by=LATE)
    _hide(root, page.relative_to(root).as_posix())
    due_state.reconcile(root)
    assert _listed(root, EXTERNAL)["total"] == 1

    page.write_text(page.read_text(encoding="utf-8").replace("tags: [secret]\n", ""), encoding="utf-8")
    find_module.clear_cache()
    with _nothing_built(monkeypatch), pytest.raises(due_state.ListBeingBuilt):
        _reply(root, EXTERNAL)
    assert _listed(root, EXTERNAL)["total"] == 2


def test_a_recomposition_is_about_the_changed_items_and_ends_with_the_time_of_the_read(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect: one hidden change recomposed every finding of its category, and the read asked about all of their pages
    after its time was over."""
    restrict_external(root, "tags: [secret]")
    item, other, hidden, *seen = (
        _prediction(root, name, check_by="2099-01-01") for name in ("item", "other", "hidden", *"abcdefgh"))
    _hide(root, hidden)
    due_state.reconcile(root)
    looked_up = []
    monkeypatch.setattr(review_state, "refs_for_paths", lambda _root, paths: (
        looked_up.extend(paths), {path: f"ref:{path}" for path in paths})[1])
    findings = {
        item: [*((page, "one") for page in seen[:6]), (hidden, "two")],
        other: [(page, "one") for page in seen[6:]],
    }
    _store_findings(root, findings)
    before = _listed(root, EXTERNAL)
    assert _counts(before) == {"unreflected_outcomes": 2}

    _store_findings(root, {**findings, item: [*findings[item], (hidden, "three")]})
    composed, survivors, release, asked = [], due_state._survivors_only, egress.release_walk_filter, []

    def composes(vault, entry, *rest):
        composed.append(entry["path"])
        return survivors(vault, entry, *rest)

    def asks_of(*args, **kwargs):
        keep = release(*args, **kwargs)
        return lambda page: (asked.append(page), page != hidden)[1] if composed else keep(page)

    monkeypatch.setattr(due_state, "_survivors_only", composes)
    monkeypatch.setattr(egress, "release_walk_filter", asks_of)
    looked_up.clear()
    with _nothing_built(monkeypatch):
        assert json.dumps(_reply(root, EXTERNAL)) == json.dumps(before)
    assert composed == [item] and set(asked) <= {item, hidden, *seen[:6]}
    assert looked_up and set(looked_up) <= {item, *seen[:6]}

    look = request_budget.checkpoint

    def over_after_the_first_page():
        if asked:
            raise request_budget.ReadBudgetExhausted("due list")
        look()

    composed.clear()
    asked.clear()
    monkeypatch.setattr(request_budget, "checkpoint", over_after_the_first_page)
    with _nothing_built(monkeypatch), pytest.raises(AssertionError, match="was cut"):
        _reply(root, EXTERNAL)
    assert composed == [item] and len(asked) == 1
    # The lookup of all references is the same loop for a read of the whole list.
    asked.clear()
    lookup = due_state._refs_resolver(
        root, {"categories": {"prediction_window": {page: {} for page in seen}}},
        lambda page: (asked.append(page), True)[1])
    with pytest.raises(request_budget.ReadBudgetExhausted):
        lookup([item])
    assert len(asked) == 1


# ---- when no build ends


@pytest.mark.parametrize("before", ["a list", "no list"])
def test_a_build_that_does_not_end_in_ten_minutes_counts_as_failed(
    root: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, before: str
) -> None:
    _prediction(root, "one", check_by=LATE)
    due_state.reconcile(root)
    if before == "a list":
        _ask(root)
        _prediction(root, "two", check_by="2026-08-02")
        due_state.reconcile(root)

    def answers(kind: type[RuntimeError]) -> None:
        if before == "a list":
            answer = _reply(root)
            assert answer["total"] == 1 and answer["as_of"]
            return
        with pytest.raises(RuntimeError) as raised:
            _reply(root)
        assert type(raised.value) is kind

    with _build_held(monkeypatch):
        for _ in range(2):
            answers(due_state.ListBeingBuilt)
        monkeypatch.setattr(due_state, "_SERVE_LATE_SECONDS", 0.0)
        for _ in range(2):
            answers(RuntimeError)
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


# ---- when the background builds


def test_a_build_opens_the_store_once_and_not_for_each_page(
    store_profile_vault: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    """Defect: a request holds one view of the store, and the build that left the request held none."""
    root, count = store_profile_vault, 12
    for number in range(count):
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
        assert _listed(root)["total"] == count
    finally:
        _settle()
        thread.close()

    assert 0 < len(opened) < count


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
    assert _listed(root) is None, "nothing is due yet"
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
        reply = _listed(root)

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
    _ask(root)
    name = due_state._serve_name(root)
    _due, timer = due_state._SERVE_TIMERS[name]

    due_state_queue.stop(root)
    due_state.projection_published(root)
    assert timer.finished.is_set() and name not in due_state._SERVE_TIMERS


def _planned_soon(root: Path) -> bool:
    return due_state._SERVE_TIMERS[due_state._serve_name(root)][0] - time.monotonic() < 5


@pytest.mark.parametrize("ends", ["before the next start", "after the next start"])
def test_a_build_that_ends_after_its_store_closed_holds_up_no_later_start(
    root: Path, monkeypatch: pytest.MonkeyPatch, ends: str
) -> None:
    """Defect: that build began the pause of a vault that was closed, so the next start built a minute later."""
    _prediction(root, "one", check_by=LATE)
    due_state.reconcile(root)
    build, started, go_on = due_state._build_served, threading.Event(), threading.Event()

    def held(*args, **kwargs):
        started.set()
        assert go_on.wait(60)
        return build(*args, **kwargs)

    name = due_state._serve_name(root)
    monkeypatch.setattr(due_state, "_build_served", held)
    try:
        with suppress(due_state.ListBeingBuilt):
            _reply(root)
        assert started.wait(60)
        due_state_queue.stop(root)
        _prediction(root, "two", check_by="2026-08-02")
        due_state.reconcile(root)
        if ends == "after the next start":
            builds_readers = due_state._build_readers

            def after_that_build(vault: str) -> None:
                assert go_on.wait(60)
                _settle()
                builds_readers(vault)

            with monkeypatch.context() as patched:
                patched.setattr(due_state, "_build_readers", after_that_build)
                due_state.build_after_start(root)
    finally:
        go_on.set()
    if ends == "before the next start":
        _settle()
        assert name not in due_state._SERVE_RESTS, "the closed vault has a pause"
        due_state.build_after_start(root)
    _list_built()
    with _nothing_built(monkeypatch):
        reply = _reply(root)
    assert reply["total"] == 2 and "as_of" not in reply


def test_a_change_of_the_review_state_is_on_the_list_before_the_next_conversation(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect: only a change of the projection planned a build, so the reply after a dismissal had an old list."""
    monkeypatch.setattr(due_state, "_SERVE_SETTLE_SECONDS", 3.0)
    monkeypatch.setattr(due_state, "_SERVE_PAUSE_FACTOR", 0)
    monkeypatch.setattr(due_state.random, "uniform", lambda _low, high: high)
    _prediction(root, "one", check_by=LATE)
    _prediction(root, "two", check_by="2026-08-02")
    due_state.reconcile(root)
    row = _listed(root)["top"][0]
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
    _ask(root)

    assert settled == [REFRESH] and builds == [REFRESH]
    with _nothing_built(monkeypatch):
        reply = _reply(root)
    assert _counts(reply)[promotions.FAMILY] == 1 and "as_of" not in reply


@pytest.mark.parametrize("projection", ["does not know it yet", "knows it"])
@pytest.mark.parametrize("change", ["deleted", "withheld"])
def test_a_guest_cannot_tell_what_became_of_the_page_of_a_notice(
    root: Path, monkeypatch: pytest.MonkeyPatch, change: str, projection: str
) -> None:
    """One reply for a page that is gone, one that is withheld and one that never was."""
    restrict_external(root, "tags: [secret]")

    def created(name: str) -> str:
        _as(monkeypatch, "session-a")
        with request_scope(local_owner_principal(surface="mcp")):  # Under a rule only a known caller may write.
            page = _create_entity(root, name)
        _as(monkeypatch, "session-b")
        due_state.reconcile(root)
        return page

    created("Tidal Ledger")
    never_there = _listed(root, EXTERNAL)
    leaves = created("Lantern Register")
    assert _counts(never_there)[promotions.FAMILY] == 1 and _counts(_listed(root, EXTERNAL))[promotions.FAMILY] == 2

    if change == "deleted":
        (root / leaves).unlink()
    else:
        scope = policy.governance_root(root) / "scopes" / "secret.yaml"
        scope.write_text(scope.read_text().replace("tags: [secret]", f'paths: ["{leaves}"]'))
    find_module.clear_cache()
    if projection == "knows it":
        due_state.reconcile(root)
    with _nothing_built(monkeypatch):
        assert json.dumps(_reply(root, EXTERNAL)) == json.dumps(never_there)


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
    _ask(root)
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
    _ask(root)
    assert [len(within) for within in proved] == [1, 1] and proved[0] != proved[1]


def test_a_published_change_is_built_once_and_before_the_next_conversation(
    root: Path, monkeypatch: pytest.MonkeyPatch, builds: list[str]  # noqa: F811
) -> None:
    monkeypatch.setattr(due_state, "_SERVE_SETTLE_SECONDS", 1.0)
    monkeypatch.setattr(due_state, "_SERVE_PAUSE_FACTOR", 0)
    _prediction(root, "one", check_by=LATE)
    due_state.reconcile(root)
    assert _listed(root)["total"] == 1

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


def test_the_background_pauses_after_a_build_and_a_reply_ends_the_pause(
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
    _ask(root)
    _ask(root, _principal())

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
    reply = _listed(root)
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
    with pytest.raises(due_state.ListBeingBuilt):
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
        return _listed(root)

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
    _ask(root)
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
        _ask(root)
        with pytest.raises(RuntimeError, match="failed") as raised:
            _reply(root)
        assert not isinstance(raised.value, due_state.ListBeingBuilt)
        _settle()
    assert _listed(root)["total"] == 1

    _prediction(root, "two", check_by="2026-08-02")
    due_state.reconcile(root)
    with monkeypatch.context() as patched:
        patched.setattr(due_state, "_served_entries_uncached", fails)
        older = _listed(root)
        _settle()
    assert older["total"] == 1 and older["as_of"], "the last good list was lost with the failed build"


def test_a_release_plane_that_cannot_decide_leaves_no_empty_list(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Defect: a build that could not ask who may see a page kept an empty list, which says that nothing is due."""
    _prediction(root, "one", check_by=LATE)
    due_state.reconcile(root)

    def undecided(*_args, **_kwargs):
        raise OSError("the policy cannot be read")

    with monkeypatch.context() as patched:
        patched.setattr(egress, "due_list_filter", undecided)
        _ask(root)
        with pytest.raises(RuntimeError):
            _reply(root)
        _settle()
    assert _listed(root)["total"] == 1

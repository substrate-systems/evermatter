"""Review listings and decisions read one held review pass.

A listing that follows a completed pass reads no vault page, and it lists what an audit in the
request would list. Only the refresh worker runs a pass. A caller that something is withheld from
never reads a held pass. A stale answer never offers an item that a write resolved, moved or
deleted, and it marks an item whose page changed. Background passes keep their pace.
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from test_name_drift import without_scan_time

from evermatter import (
    activation,
    audit,
    commands,
    due_state,
    find,
    foreground_priority,
    request_budget,
    review_pass,
    review_state,
    writer_lease,
)
from evermatter import note as note_module
from evermatter.cli_ops import OpError
from evermatter.governance import egress, membership, policy
from evermatter.governance.principal import RequestPrincipal, owner_principal, request_scope
from tests.page_opens import pages_opened
from tests.test_consolidated_tools import _build, _tool

NOTES = "Knowledge Base/Notes/Insights"
SOURCES = "Knowledge Base/Sources/Articles"
OWNER = owner_principal(surface="mcp")
CLIENT = RequestPrincipal(audience_id="client-a", surface="mcp")


class _Passes:
    """Each audit and scan the review queues run: `(kind, start, end, thread)`, in monotonic seconds."""

    def __init__(self) -> None:
        self.runs: list[tuple[str, float, float, str]] = []
        self.failures = 0
        self.delay = 0.0
        self.fail = False
        self.fail_in_worker = False
        #: When each whole review audit of the refresh worker failed, in monotonic seconds.
        self.failed_passes: list[float] = []

    def background(self) -> list[tuple[str, float, float, str]]:
        """The whole review audits that the refresh worker ran."""
        return [run for run in self.runs if run[0] == "audit" and run[3] == "exomem-review-pass"]

    def in_requests(self) -> list[tuple[str, float, float, str]]:
        return [run for run in self.runs if run[3] != "exomem-review-pass"]


@pytest.fixture
def passes(monkeypatch: pytest.MonkeyPatch) -> _Passes:
    record = _Passes()

    def counted(kind: str, real: Callable) -> Callable:
        def run(*args, **kwargs):
            start = time.monotonic()
            if record.fail or (
                record.fail_in_worker and threading.current_thread().name == "exomem-review-pass"
            ):
                record.failures += 1
                if kind == "audit" and threading.current_thread().name == "exomem-review-pass":
                    record.failed_passes.append(time.monotonic())
                raise RuntimeError("a check failed")
            time.sleep(record.delay)
            result = real(*args, **kwargs)
            record.runs.append((kind, start, time.monotonic(), threading.current_thread().name))
            return result

        return run

    monkeypatch.setattr(audit, "audit", counted("audit", audit.audit))
    monkeypatch.setattr(activation, "scan", counted("scan", activation.scan))
    return record


@pytest.fixture(autouse=True)
def writer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    manager = writer_lease.LeaseManager(writer_lease.LeaseConfig(state_dir=tmp_path / "writer"))
    monkeypatch.setattr(writer_lease, "get_manager", lambda: manager)
    yield
    review_pass.stop()


def _command(name: str):
    return next(command for command in commands.PRODUCT_COMMANDS if command.name == name)


def _note(vault: Path, slug: str, body: str, *, updated: str = "2026-01-01") -> str:
    rel = f"{NOTES}/{slug}.md"
    (vault / rel).write_text(
        f"---\ntitle: {slug}\ntype: insight\nstatus: active\ncreated: {updated}\n"
        f"updated: {updated}\n---\n\n{body}",
        encoding="utf-8",
    )
    return rel


def _unlinked_notes(vault: Path, count: int) -> list[str]:
    """Notes with no outbound link: each is one relation-debt item."""
    return [_note(vault, f"fact-{index}", f"# Fact {index}\n\nA measured fact {index}.\n")
            for index in range(count)]


def _source(vault: Path, slug: str) -> str:
    rel = f"{SOURCES}/{slug}.md"
    (vault / rel).parent.mkdir(parents=True, exist_ok=True)
    (vault / rel).write_text(
        f"---\ntype: source\ningested_into: []\ncaptured: 2026-01-01\n---\n\n# {slug}\n\nImported text.\n",
        encoding="utf-8",
    )
    return rel


def _serve(vault: Path, warm_managed_cell) -> None:
    """Seed the change map, the catalogue and the due-state projection, as a live cell has them."""
    find.clear_cache()
    warm_managed_cell(vault)
    due_state.reconcile(vault)


def _list(vault: Path, *, mode: str = "attention", limit: int = 0, **options: object) -> dict:
    return writer_lease.invoke_command(
        _command("review_memory"), vault, mode=mode, limit=limit, state="all", **options
    )


def _dismiss(vault: Path, item_id: str) -> dict:
    return writer_lease.invoke_command(
        _command("triage_memory"), vault, item_id=item_id, action="dismiss", why="handled: resolved"
    )


def _edit(vault: Path, rel: str) -> None:
    writer_lease.invoke_command(
        _command("edit_memory"), vault,
        path=rel, why="tidy", operation={"kind": "replace_tags", "tags": ["tidy"]},
    )


def _paths(reply: dict) -> list[str]:
    return [item["path"] for item in reply["items"]]


def _item(reply: dict, rel: str) -> dict:
    return next(item for item in reply["items"] if item["path"] == rel)


def _from_held(reply: dict) -> bool:
    """Whether a listing read a held pass: its reply then names the pass time."""
    return '"as_of"' in json.dumps(reply)


def _listing_content(reply: dict) -> object:
    """A listing without the time of the pass it read: two passes state two honest times."""
    kept = {key: value for key, value in reply.items() if key not in ("as_of", "refreshing")}
    return without_scan_time(kept)


@contextmanager
def _request_in_flight() -> Iterator[Callable[[], None]]:
    """Hold a foreground request open on another thread until `release` is called or the block ends."""
    started, released = threading.Event(), threading.Event()

    def request() -> None:
        with foreground_priority.foreground():
            started.set()
            released.wait()

    thread = threading.Thread(target=request, name="held-request")
    thread.start()
    assert started.wait(5)
    try:
        yield released.set
    finally:
        released.set()
        thread.join(5)


def _wait_for(condition: Callable[[], bool], timeout: float = 30.0) -> None:
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.05)


def _hold(vault: Path) -> None:
    """Start the refresh worker, and wait until the owner's listings read its two held passes."""
    review_pass.start(vault)
    with request_scope(OWNER):
        _wait_for(lambda: _from_held(_list(vault)) and _from_held(_list(vault, mode="activation")))


def _keep(monkeypatch: pytest.MonkeyPatch) -> None:
    """Let the worker start no further pass, so a stale pass stays the held one."""
    monkeypatch.setenv("EVERMATTER_REVIEW_PASS_GAP_FACTOR", "1000000")


def _withhold_from(vault: Path, audience: str) -> None:
    """Withhold every note named `withheld-*` from `audience`."""
    root = vault / "Knowledge Base" / "_Governance"
    (root / "scopes").mkdir(parents=True, exist_ok=True)
    (root / "rules").mkdir(parents=True, exist_ok=True)
    (root / "scopes" / "withheld-notes.yaml").write_text(
        "governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FAC\nname: Withheld notes\n"
        'paths: ["Notes/Insights/withheld-*.md"]\n',
        encoding="utf-8",
    )
    (root / "rules" / "withheld-notes.yaml").write_text(
        "governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FAD\n"
        f'scope_ids: ["01ARZ3NDEKTSV4RRFFQ69G5FAC"]\naudience: {audience}\nceiling: 0\n',
        encoding="utf-8",
    )
    egress.clear_decision_memo()
    membership.clear_memo()
    policy._CACHE.clear()


@pytest.mark.parametrize("caller", [OWNER, CLIENT], ids=["owner", "restricted"])
def test_a_held_listing_equals_a_listing_computed_in_the_request(
    vault: Path, warm_managed_cell, caller: RequestPrincipal
) -> None:
    _unlinked_notes(vault, 3)
    # Two predictions on one page: two partitioned items on one path, and the page's relation
    # debt is a third, which the predictions do not absorb.
    _note(vault, "forecast", "## Prediction\n\n- id: p1\n- check_by: 2026-01-01\n\nThe queue drains.\n\n"
          "## Prediction\n\n- id: p2\n- check_by: 2026-02-01\n\nThe cache warms.\n")
    # An old page with two inbound links, one from a page the client may not see. For the
    # owner it is linked enough; for the client it is a stale-review candidate.
    old = _note(vault, "old-claim", "# Old claim\n\nA settled fact.\n", updated="2024-01-01")
    for linker in ("citing", "withheld-citing"):
        _note(vault, linker, f"# Citing\n\nSee [[{old.removesuffix('.md')}]].\n")
    _withhold_from(vault, "client-a")
    _serve(vault, warm_managed_cell)
    _hold(vault)
    with request_scope(OWNER):
        dismissed = _dismiss(vault, _item(_list(vault), f"{NOTES}/fact-1.md")["id"])
    with request_scope(caller):
        held = _list(vault)
        # With no worker, nothing reads a held pass: the next listing runs its own audit.
        review_pass.stop()
        fresh = _list(vault)

    # Nothing is withheld from the owner, so its listing reads the held pass. The client's
    # listing runs its own audit, while the owner's pass is held. The listing computed now
    # states a later name-drift scan than the held pass.
    assert _from_held(held) is (caller is OWNER)
    assert not _from_held(fresh)
    assert _listing_content(held) == _listing_content(fresh)
    assert _paths(fresh).count(f"{NOTES}/forecast.md") == 3
    assert _item(fresh, f"{NOTES}/fact-1.md")["item_id"] == dismissed["item_id"]
    assert _item(fresh, f"{NOTES}/fact-1.md")["state"] == "dismissed"
    assert ("stale_review" in _item(fresh, old)["categories"]) is (caller is CLIENT)


def test_a_warm_listing_and_decision_open_no_page(vault: Path, warm_managed_cell) -> None:
    notes = 30
    _unlinked_notes(vault, notes)
    _serve(vault, warm_managed_cell)
    _hold(vault)
    with request_scope(OWNER):
        with pages_opened(vault) as listing_opened:
            listed = _list(vault)
        with pages_opened(vault) as decision_opened:
            decided = _dismiss(vault, listed["items"][-1]["id"])

    assert len(listed["items"]) >= notes
    assert decided["state"] == "dismissed"
    assert listing_opened == set()
    assert decision_opened == set()


def test_a_store_mode_review_pass_is_keyed_on_the_store_revision(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A store-mode commit moves the pass key before its projection touches a file."""
    from evermatter import freshness
    from evermatter.vault_store import mode, read

    monkeypatch.setattr(mode, "store_mode_for_reads", lambda root: True)
    monkeypatch.setattr(read, "current_revision", lambda root: 91)
    monkeypatch.setattr(freshness, "generation", lambda root, scope: None)
    worker = review_pass._Worker(vault)
    key = (review_pass._canonical(vault), review_pass.AUDIT)
    worker.requested.add(key)

    assert review_pass._due(worker, key)


def test_a_listing_with_no_held_pass_runs_only_its_own_audit(
    vault: Path, warm_managed_cell, passes: _Passes
) -> None:
    _unlinked_notes(vault, 3)
    _serve(vault, warm_managed_cell)
    passes.runs.clear()  # the due-state projection's own audit
    passes.delay = 0.5   # the worker's pass is still running when the listing returns
    review_pass.start(vault)
    with request_scope(OWNER):
        listed = _list(vault, mode="relation-debt")

    assert len(listed["items"]) >= 3
    assert not _from_held(listed)
    assert len(passes.in_requests()) == 1
    _wait_for(lambda: len(passes.background()) == 1)


@pytest.mark.parametrize("finished", ["none", "some"])
def test_a_listing_whose_checks_did_not_finish_says_so_and_counts_nothing(
    vault: Path, warm_managed_cell, monkeypatch: pytest.MonkeyPatch, finished: str
) -> None:
    """Defect: a listing that ran out of time gave no item and a total of 0, which reads as nothing to review."""
    _unlinked_notes(vault, 3)
    _serve(vault, warm_managed_cell)
    real = audit.audit

    def cut_short(root, *, categories, budget, **kwargs):
        report = real(root, categories=["relation_debt"], budget=budget, **kwargs)
        done = {"relation_debt"} if finished == "some" else set()
        if not done:
            report.findings.clear()
        for name in set(categories) - done:
            budget.note_skipped(f"audit.{name}")
        report.skipped = frozenset(categories) - done
        report.metadata = {"coverage": {name: "unknown" for name in set(categories) - done}}
        return report

    # An unnarrowed listing also shows items from stored rows, which no check of this call has to find.
    only = {"categories": ["relation_debt"]} if finished == "none" else {}

    def listing() -> dict:
        token = request_budget.set_current(request_budget.RequestBudget(seconds=50))
        try:
            return _list(vault, **only)
        finally:
            request_budget.reset_current(token)

    with request_scope(OWNER):
        monkeypatch.setattr(audit, "audit", cut_short)
        listed = listing()
        monkeypatch.setattr(audit, "audit", real)
        whole = listing()

    assert bool(listed["items"]) == (finished == "some")
    assert listed["total"] is None and listed["truncated"] is None and not listed.get("state_summary")
    assert "could not be c" in listed["user_summary"]
    assert ("not complete" in listed["user_summary"]) == (finished == "some")
    assert "categories" in listed["note"]
    assert "user_summary" not in whole and whole["total"] >= 3


@contextmanager
def _a_pass_that_cannot_finish(
    monkeypatch: pytest.MonkeyPatch, cut: set[str] | None, *, requests_too: bool = False
) -> Iterator[None]:
    """The deadline of each background audit cuts the checks in `cut` (None: every check), as a slow check would."""
    real = audit.audit

    def run(*args, **kwargs):
        if threading.current_thread().name != "exomem-review-pass" and not requests_too:
            return real(*args, **kwargs)
        lost = set(kwargs["categories"]) & (set(kwargs["categories"]) if cut is None else cut)
        report = real(*args, **kwargs)
        report.findings = [finding for finding in report.findings if finding.category not in lost]
        report.interrupted = frozenset(lost)
        report.metadata = report.metadata or {}
        for name in lost:
            report.metadata.setdefault("coverage", {})[name] = "unknown"
            if kwargs.get("budget") is not None:
                kwargs["budget"].note_truncated(f"audit.{name}")
        return report

    with monkeypatch.context() as patched:
        patched.setattr(audit, "audit", run)
        yield


def test_a_pass_cut_at_its_deadline_keeps_the_checks_that_finished(
    vault: Path, warm_managed_cell, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect: a pass that ran out of time threw away the checks it had finished, and every list stayed empty."""
    debt = _unlinked_notes(vault, 3)[0]
    forecast = _note(vault, "forecast", FORECAST)
    _serve(vault, warm_managed_cell)
    _keep(monkeypatch)
    with request_scope(OWNER), _a_pass_that_cannot_finish(monkeypatch, {"relation_debt"}):
        _hold(vault)
        listed = _list(vault)
        finished = _list(vault, categories=["prediction_window"])
        unfinished = _list(vault, categories=["relation_debt"])

    assert _from_held(listed) and forecast in _paths(listed)
    assert listed["total"] is None and listed["truncated"] is None and not listed.get("state_summary")
    assert "not complete: 1 of its" in listed["user_summary"]
    # A list that asked only for finished checks is whole, and one that asked only for the other runs it itself.
    assert _from_held(finished) and "user_summary" not in finished and finished["total"] >= 1
    assert not _from_held(unfinished) and debt in _paths(unfinished)


def _decide(vault: Path, surface: str, item: dict) -> dict:
    if surface == "id":
        return _dismiss(vault, item["id"])
    return writer_lease.invoke_command(
        _command("triage_memory"), vault, ref=item["ref"], expected_fingerprint=item["fingerprint"],
        action="dismiss", why="handled: resolved",
    )


@pytest.mark.parametrize("surface", ["id", "ref"])
@pytest.mark.parametrize("cut", ["whole item", "one of its reasons"])
def test_an_item_that_only_an_unfinished_check_shows_can_be_decided(
    vault: Path, warm_managed_cell, monkeypatch: pytest.MonkeyPatch, cut: str, surface: str
) -> None:
    """Defect: a list of the unfinished check alone showed the item, and each decision on it was refused."""
    old = _note(vault, "old-claim", "# Old claim\n\nA settled fact.\n", updated="2024-01-01")
    _serve(vault, warm_managed_cell)
    _keep(monkeypatch)
    with request_scope(OWNER):
        reasons = set(_item(_list(vault), old)["categories"])
        assert {"relation_debt", "stale_review"} <= reasons
        lost = reasons if cut == "whole item" else {"relation_debt"}
        with _a_pass_that_cannot_finish(monkeypatch, lost):
            _hold(vault)
            assert (old in _paths(_list(vault))) is (cut != "whole item")
            shown = _item(_list(vault, categories=["relation_debt"]), old)
            decided = _decide(vault, surface, shown)
            debt = _item(_list(vault, categories=["relation_debt"]), old)
            stale = _item(_list(vault, categories=["stale_review"]), old)

    assert decided["state"] == "dismissed"
    # The decision puts down the signal that the list showed, and no other signal of the page.
    assert debt["state"] == "dismissed"
    assert stale["state"] == "open"


@pytest.mark.parametrize("surface", ["review_memory", "curation_work_item"])
def test_an_item_of_an_unfinished_check_opens(
    vault: Path, warm_managed_cell, monkeypatch: pytest.MonkeyPatch, surface: str
) -> None:
    debt = _unlinked_notes(vault, 3)[0]
    _serve(vault, warm_managed_cell)
    _keep(monkeypatch)
    with request_scope(OWNER):
        item = _item(_list(vault), debt)
        with _a_pass_that_cannot_finish(monkeypatch, set(item["categories"])):
            _hold(vault)
            opened = _open_item(vault, surface, item["ref"])

    assert debt in json.dumps(opened)


def test_an_id_that_names_nothing_is_missing_also_while_a_check_is_unfinished(
    vault: Path, warm_managed_cell, monkeypatch: pytest.MonkeyPatch
) -> None:
    debt = _unlinked_notes(vault, 3)[0]
    _serve(vault, warm_managed_cell)
    _keep(monkeypatch)
    with request_scope(OWNER), _a_pass_that_cannot_finish(monkeypatch, {"relation_debt"}):
        _hold(vault)
        head, _, tail = _item(_list(vault, categories=["relation_debt"]), debt)["id"].partition(".")
        with pytest.raises(OpError) as by_id:
            _dismiss(vault, f"{'0' * len(head)}.{tail}")
        with pytest.raises((OpError, ValueError), match="REVIEW_ITEM_NOT_FOUND"):
            _open_item(vault, "review_memory", review_state.review_ref("0" * 24))

    assert by_id.value.code == "ITEM_NOT_FOUND"


@pytest.mark.parametrize("surface", ["review_memory", "curation_work_item", "id", "ref"])
def test_an_item_that_an_unfinished_check_could_hold_is_never_called_missing(
    vault: Path, warm_managed_cell, monkeypatch: pytest.MonkeyPatch, surface: str
) -> None:
    """The look-up runs the unfinished check itself, and here its own time ends first too."""
    debt = _unlinked_notes(vault, 3)[0]
    _serve(vault, warm_managed_cell)
    _keep(monkeypatch)
    with request_scope(OWNER):
        item = _item(_list(vault), debt)
        with _a_pass_that_cannot_finish(monkeypatch, set(item["categories"]), requests_too=True):
            _hold(vault)
            token = request_budget.set_current(request_budget.RequestBudget(seconds=50))
            try:
                with pytest.raises(OpError) as refused:
                    if surface in ("id", "ref"):
                        _decide(vault, surface, item)
                    else:
                        _open_item(vault, surface, item["ref"])
            finally:
                request_budget.reset_current(token)

    assert refused.value.code == "REVIEW_QUEUES_WARMING"
    assert refused.value.details["diagnostics"]["review_pass"]["state"] == "partial"
    assert "did not finish every check" in str(refused.value)
    assert "can start in about" in refused.value.details["user_summary"]


def test_a_pass_in_which_no_check_finished_is_abandoned(
    vault: Path, warm_managed_cell, monkeypatch: pytest.MonkeyPatch
) -> None:
    _unlinked_notes(vault, 3)
    _serve(vault, warm_managed_cell)
    monkeypatch.setenv("EVERMATTER_REVIEW_PASS_QUIET_SECONDS", "0.1")
    _keep(monkeypatch)
    with _a_pass_that_cannot_finish(monkeypatch, None):
        review_pass.start(vault)
        _wait_for(lambda: review_pass.status(vault).state in ("abandoned", "held", "partial"))
        with request_scope(OWNER):
            listed = _list(vault)

    assert review_pass.status(vault).state == "abandoned"
    assert not _from_held(listed)


def test_a_pass_with_unfinished_checks_is_tried_again_after_the_ordinary_gap_when_a_listing_asks(
    vault: Path, warm_managed_cell, monkeypatch: pytest.MonkeyPatch, passes: _Passes
) -> None:
    monkeypatch.setenv("EVERMATTER_REVIEW_PASS_QUIET_SECONDS", "0.1")
    monkeypatch.setenv("EVERMATTER_REVIEW_PASS_GAP_FACTOR", "0.01")
    _unlinked_notes(vault, 3)
    _serve(vault, warm_managed_cell)
    key = (review_pass._canonical(vault), review_pass.AUDIT)
    with _a_pass_that_cannot_finish(monkeypatch, {"relation_debt"}):
        review_pass.start(vault)
        _wait_for(lambda: key in review_pass._HELD)
        time.sleep(1.0)
        unasked = len(passes.background())
        with request_scope(OWNER):
            partial = _list(vault)
        _wait_for(lambda: len(passes.background()) >= 2)
        _wait_for(lambda: review_pass.status(vault).state == "partial")
        failures = review_pass._LAST[key].failures
    with request_scope(OWNER):
        _wait_for(lambda: "user_summary" not in _list(vault))
        whole = _list(vault)

    assert unasked == 1
    assert "not complete" in partial["user_summary"]
    assert failures == 0  # so the gap never doubles
    assert _from_held(whole) and whole["total"] >= 3


def _slow(
    monkeypatch: pytest.MonkeyPatch, check: str, slow: Callable[[float], bool], *, requests_too: bool = False
) -> None:
    """Hold `check` in a background pass while `slow(seconds since it started)`. It heeds its deadline."""
    real = getattr(audit, check)

    def run(*args, **kwargs):
        began = time.monotonic()
        held = threading.current_thread().name == "exomem-review-pass" or requests_too and request_budget.current()
        while held and slow(time.monotonic() - began):
            request_budget.checkpoint()
            time.sleep(0.02)
        return real(*args, **kwargs)

    monkeypatch.setattr(audit, check, run)


def test_a_check_that_needs_most_of_the_limit_finishes(
    vault: Path, warm_managed_cell, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect: a check could use only half of the time left while others waited, so the pass never finished it."""
    _unlinked_notes(vault, 3)
    _serve(vault, warm_managed_cell)
    _keep(monkeypatch)
    monkeypatch.setenv("EVERMATTER_REVIEW_PASS_QUIET_SECONDS", "0.1")
    monkeypatch.setenv("EVERMATTER_REVIEW_PASS_LIMIT_SECONDS", "24")
    _slow(monkeypatch, "_check_stale_review", lambda seconds: seconds < 15)
    key = (review_pass._canonical(vault), review_pass.AUDIT)
    review_pass.start(vault)
    _wait_for(lambda: key in review_pass._HELD, timeout=60)

    assert not review_pass._HELD[key].unfinished


def _next_pass(vault: Path) -> review_pass._Pass:
    """Let a read ask for a pass, or start the worker for the first one, and wait until the pass has ended."""
    key = (review_pass._canonical(vault), review_pass.AUDIT)
    last = review_pass._LAST.get(key)
    if last is None:
        review_pass.start(vault)
    with request_scope(OWNER):
        review_pass.view(vault, review_pass.AUDIT)
    _wait_for(lambda: review_pass._LAST.get(key) is not last, timeout=60)
    _wait_for(lambda: review_pass._WORKERS[key[0]].running is None)
    assert review_pass._LAST[key].failures == 0
    return review_pass._HELD[key]


def _short_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EVERMATTER_REVIEW_PASS_QUIET_SECONDS", "0.1")
    monkeypatch.setenv("EVERMATTER_REVIEW_PASS_GAP_FACTOR", "0.001")
    monkeypatch.setenv("EVERMATTER_REVIEW_PASS_LIMIT_SECONDS", "12")


def test_two_checks_that_never_fit_cost_the_passes_only_themselves(
    vault: Path, warm_managed_cell, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect: the quick checks behind the second slow one ran in no pass."""
    _unlinked_notes(vault, 3)
    _serve(vault, warm_managed_cell)
    _short_passes(monkeypatch)
    stuck = threading.Event()
    stuck.set()
    for check in ("_check_stale_review", "_check_relation_debt"):
        _slow(monkeypatch, check, lambda _seconds: stuck.is_set())
    real, runs = audit.audit, []

    def run(*args, **kwargs):
        if threading.current_thread().name == "exomem-review-pass":
            runs.append(set(kwargs["categories"]))
        return real(*args, **kwargs)

    monkeypatch.setattr(audit, "audit", run)
    slow = {"stale_review", "relation_debt"}
    first = _next_pass(vault)
    assert len(runs) == 1 and first.unfinished & slow and first.unfinished - slow
    _next_pass(vault)  # each slow check has now been stopped once
    tried = []
    for _ in range(3):
        runs.clear()
        assert _next_pass(vault).unfinished == slow
        assert not slow & set().union(*runs[:-2]) and runs[-2] | runs[-1] == slow
        tried.append(runs[-2])
    # They take turns, so one that never fits does not keep the other from its try.
    assert tried[0] == tried[2] != tried[1]
    stuck.clear()
    assert not _next_pass(vault).unfinished
    with request_scope(OWNER):
        whole = _list(vault)
    assert "user_summary" not in whole and whole["total"] >= 3


@pytest.mark.parametrize("requests_too", [False, True], ids=["slow in passes", "slow everywhere"])
@pytest.mark.parametrize("stuck", [
    ("_check_relation_debt",), ("_check_stale_review", "_check_corpus_contradictions"),
], ids=["the check itself", "two checks before it"])
def test_a_check_that_no_longer_finishes_is_named_although_an_earlier_pass_finished_it(
    vault: Path, warm_managed_cell, monkeypatch: pytest.MonkeyPatch, stuck: tuple[str, ...], requests_too: bool
) -> None:
    """Defect: the list served the older findings with a total, and refused each decision on an edited item."""
    old = _note(vault, "old-fact", "# Old fact\n\nA measured fact.\n")
    _serve(vault, warm_managed_cell)
    _short_passes(monkeypatch)
    holds = threading.Event()
    for check in stuck:
        _slow(monkeypatch, check, lambda _seconds: holds.is_set(), requests_too=requests_too)
    assert not _next_pass(vault).unfinished
    holds.set()
    new = _unlinked_notes(vault, 3)
    _serve(vault, warm_managed_cell)
    with request_scope(OWNER):
        _edit(vault, old)
        for _ in range(3):
            held = _next_pass(vault)
            token = request_budget.set_current(request_budget.RequestBudget(seconds=20))
            try:
                listed = _list(vault, categories=["relation_debt"])
            finally:
                request_budget.reset_current(token)
            if requests_too and stuck == ("_check_relation_debt",):
                assert "could not be c" in listed["user_summary"] and listed["total"] is None
            else:
                assert {old, *new} <= set(_paths(listed)) and "user_summary" not in listed
        if len(stuck) == 2:
            assert "relation_debt" not in held.unfinished
        if old in _paths(listed):
            token = request_budget.set_current(request_budget.RequestBudget(seconds=30))
            try:
                decided = _decide(vault, "id", _item(listed, old))
            finally:
                request_budget.reset_current(token)
            assert decided["state"] == "dismissed"


@pytest.mark.parametrize("recorded", [True, False], ids=["the list was recorded", "not recorded"])
@pytest.mark.parametrize("held", [True, False], ids=["part of a pass", "no pass"])
@pytest.mark.parametrize("surface", ["id", "ref"])
def test_a_shown_item_can_be_decided_while_another_check_is_slow(
    vault: Path, warm_managed_cell, monkeypatch: pytest.MonkeyPatch, surface: str, held: bool, recorded: bool
) -> None:
    """Defect: the look-up refused an item that it had found, because time ended for a check that nobody asked for."""
    monkeypatch.setenv("EVERMATTER_MCP_REQUEST_BUDGET_SECONDS", "40")
    request_budget.reset_resolution_cache()
    mcp = _build(monkeypatch)
    debt = _unlinked_notes(vault, 3)[0]
    _serve(vault, warm_managed_cell)
    _keep(monkeypatch)
    real = audit._check_corpus_contradictions

    def slow(*args, **kwargs):
        while request_budget.current() is not None and threading.current_thread().name != "exomem-review-pass":
            request_budget.checkpoint()
            time.sleep(0.02)
        return real(*args, **kwargs)

    if not recorded:
        for name in ("surfaced_family", "surfaced_family_of"):
            monkeypatch.setattr(review_state, name, lambda *_args: None, raising=False)
    with _a_pass_that_cannot_finish(monkeypatch, {"relation_debt", "corpus_contradictions"}):
        if held:
            _hold(vault)
        monkeypatch.setattr(audit, "_check_corpus_contradictions", slow)
        listed = _tool(mcp, "list_review_items", {"categories": ["relation_debt"]})
        assert "user_summary" not in listed
        if surface == "id":
            shown = next(item for item in listed["items"] if debt in json.dumps(item))
            decided = _tool(mcp, "decide_review_item", {
                "review_item": shown["id"], "decision": "dismiss", "why": "handled: resolved", "detail": "full",
            })
        else:
            with request_scope(OWNER):
                shown = _item(_list(vault, categories=["relation_debt"]), debt)
                token = request_budget.set_current(request_budget.RequestBudget(seconds=40))
                try:
                    decided = _decide(vault, surface, shown)
                finally:
                    request_budget.reset_current(token)

    assert decided["state"] == "dismissed"


@pytest.mark.parametrize("surface", ["id", "ref"])
def test_a_look_up_runs_each_unfinished_check_once(
    vault: Path, warm_managed_cell, monkeypatch: pytest.MonkeyPatch, surface: str
) -> None:
    old = _note(vault, "old-claim", "# Old claim\n\nA settled fact.\n", updated="2024-01-01")
    _serve(vault, warm_managed_cell)
    _keep(monkeypatch)
    ran: list[str] = []
    real = audit.audit

    def run(*args, **kwargs):
        if threading.current_thread().name != "exomem-review-pass":
            ran.extend(kwargs["categories"])
        return real(*args, **kwargs)

    monkeypatch.setattr(audit, "audit", run)
    cut = {"relation_debt", "stale_review", "question_aging"}
    with request_scope(OWNER), _a_pass_that_cannot_finish(monkeypatch, cut):
        _hold(vault)
        # Two of the unfinished checks flag the page, so the look-up needs both, and the default union lacks the third.
        shown = _item(_list(vault, categories=["relation_debt", "stale_review"]), old)
        ran.clear()
        decided = _decide(vault, surface, shown)

    assert decided["state"] == "dismissed"
    assert {"relation_debt", "stale_review"} <= set(ran) and len(ran) == len(set(ran))


def test_a_list_that_is_not_complete_gives_no_number_of_all_its_items(
    vault: Path, warm_managed_cell, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect: the note kept "Showing top 2 of 7 review items (5 more not shown)" where the totals were left out."""
    _unlinked_notes(vault, 5)
    _serve(vault, warm_managed_cell)
    _keep(monkeypatch)
    with request_scope(OWNER), _a_pass_that_cannot_finish(monkeypatch, {"stale_review"}):
        _hold(vault)
        listed = _list(vault, limit=2)

    assert listed["shown"] == 2 and listed["total"] is None and listed["truncated"] is None
    assert "More are not shown; raise `limit`" in listed["note"]
    assert not any(character.isdigit() for character in listed["note"].replace("top 2 review", ""))


def test_a_list_that_no_background_review_covers_does_not_send_the_person_to_the_next_one(
    vault: Path, warm_managed_cell, monkeypatch: pytest.MonkeyPatch
) -> None:
    _unlinked_notes(vault, 3)
    _serve(vault, warm_managed_cell)
    _keep(monkeypatch)
    with request_scope(OWNER), _a_pass_that_cannot_finish(monkeypatch, {"duplicate_content"}, requests_too=True):
        _hold(vault)
        token = request_budget.set_current(request_budget.RequestBudget(seconds=50))
        try:
            listed = _list(vault, categories=["duplicate_content"])
        finally:
            request_budget.reset_current(token)

    assert "could not be checked" in listed["user_summary"]
    assert "background review" not in listed["user_summary"]


def test_a_stale_listing_marks_an_edited_page(
    vault: Path, warm_managed_cell, monkeypatch: pytest.MonkeyPatch
) -> None:
    edited, untouched = _unlinked_notes(vault, 2)
    _serve(vault, warm_managed_cell)
    _hold(vault)
    _keep(monkeypatch)
    with request_scope(OWNER):
        before = _list(vault)
        _edit(vault, edited)
        after = _list(vault)

    assert after["as_of"] == before["as_of"]
    assert after["refreshing"] is True
    assert _item(after, edited)["page_changed"] is True
    assert "page_changed" not in _item(after, untouched)


def test_a_stale_listing_drops_a_deleted_or_moved_page(
    vault: Path, warm_managed_cell, monkeypatch: pytest.MonkeyPatch
) -> None:
    deleted, kept = _unlinked_notes(vault, 2)
    moved = _source(vault, "moved-import")
    _serve(vault, warm_managed_cell)
    _hold(vault)
    _keep(monkeypatch)
    with request_scope(OWNER):
        before = _list(vault)
        writer_lease.invoke_command(
            _command("manage_memory_file"), vault,
            operation="delete", path=deleted, confirm=True, force_orphan=True,
        )
        writer_lease.invoke_command(
            _command("manage_memory_file"), vault,
            operation="move", old_path=moved, new_path=moved.replace("Articles", "Books"),
        )
        after = _list(vault)

    assert after["as_of"] == before["as_of"]
    assert {deleted, moved, kept} <= set(_paths(before))
    assert deleted not in _paths(after)
    assert moved not in _paths(after)
    assert kept in _paths(after)


def test_a_stale_listing_drops_a_source_that_a_note_compiled(
    vault: Path, warm_managed_cell, monkeypatch: pytest.MonkeyPatch
) -> None:
    compiled, waiting = _source(vault, "compiled-import"), _source(vault, "waiting-import")
    _serve(vault, warm_managed_cell)
    _hold(vault)
    _keep(monkeypatch)
    with request_scope(OWNER):
        before = _list(vault)
        arguments = {
            "content": "## Claim\n\nCompiled from the import.\n",
            "note_type": "insight",
            "title": "Compiled claim",
            "status": "active",
            "sources": [compiled.removesuffix(".md")],
        }
        draft = note_module.note(vault, validate_only=True, **arguments)
        note_module.note(
            vault, **arguments,
            draft_id=draft.draft_id, draft_hash=draft.draft_hash, draft_token=draft.draft_token,
            relation_disposition="reviewed_none", relation_review_hash=draft.draft_hash,
            relation_review_reason="No relation exists in this fixture.",
        )
        after = _list(vault)

    assert after["as_of"] == before["as_of"]
    assert {compiled, waiting} <= set(_paths(before))
    assert compiled not in _paths(after)
    assert waiting in _paths(after)


def test_a_stale_listing_keeps_due_items_when_the_projection_cannot_be_read(
    vault: Path, warm_managed_cell, monkeypatch: pytest.MonkeyPatch
) -> None:
    waiting = _source(vault, "waiting-import")
    edited = _unlinked_notes(vault, 1)[0]
    _serve(vault, warm_managed_cell)
    _hold(vault)
    _keep(monkeypatch)
    with request_scope(OWNER):
        before = _list(vault)
        _edit(vault, edited)
        due_state.state_path(vault).unlink()
        after = _list(vault)

    assert after["as_of"] == before["as_of"]
    assert waiting in _paths(before)
    assert waiting in _paths(after)


def test_a_serving_vault_holds_a_pass_before_the_first_listing(
    vault: Path, warm_managed_cell, monkeypatch: pytest.MonkeyPatch, passes: _Passes
) -> None:
    monkeypatch.setenv("EVERMATTER_REVIEW_PASS_QUIET_SECONDS", "0.1")
    _unlinked_notes(vault, 3)
    _serve(vault, warm_managed_cell)
    passes.runs.clear()  # the due-state projection's own audit
    review_pass.start(vault)
    _wait_for(lambda: len(passes.runs) == 2)
    with request_scope(OWNER):
        listed = _list(vault)
        _list(vault, mode="activation")

    assert len(listed["items"]) >= 3
    assert _from_held(listed)
    assert sorted(run[0] for run in passes.runs) == ["audit", "scan"]


def test_a_stale_pass_is_renewed_only_when_a_listing_reads_it(
    vault: Path, warm_managed_cell, monkeypatch: pytest.MonkeyPatch, passes: _Passes
) -> None:
    monkeypatch.setenv("EVERMATTER_REVIEW_PASS_QUIET_SECONDS", "0.1")
    edited = _unlinked_notes(vault, 3)[0]
    _serve(vault, warm_managed_cell)
    _hold(vault)
    held = len(passes.background())
    monkeypatch.setenv("EVERMATTER_REVIEW_PASS_MAX_AGE_SECONDS", "0.2")
    with request_scope(OWNER):
        _edit(vault, edited)
    # A page changed, the pass aged past its maximum, the vault is quiet, and the gap has passed.
    time.sleep(1.5)
    unread = len(passes.background())
    with request_scope(OWNER):
        _list(vault)
    _wait_for(lambda: len(passes.background()) == held + 1)

    assert unread == held


def test_a_failed_pass_is_tried_again_only_when_a_listing_asks(
    vault: Path, warm_managed_cell, monkeypatch: pytest.MonkeyPatch, passes: _Passes
) -> None:
    monkeypatch.setenv("EVERMATTER_REVIEW_PASS_QUIET_SECONDS", "0.1")
    monkeypatch.setenv("EVERMATTER_REVIEW_PASS_GAP_FACTOR", "0.05")
    _unlinked_notes(vault, 3)
    _serve(vault, warm_managed_cell)
    passes.fail_in_worker = True
    review_pass.start(vault)
    # The first audit pass and the first activation scan of the process, one failure each.
    _wait_for(lambda: passes.failures == 2)
    time.sleep(1.5)
    unasked = passes.failures
    with request_scope(OWNER):
        listed = _list(vault)
    _wait_for(lambda: passes.failures > unasked)

    assert unasked == 2
    assert len(listed["items"]) >= 3
    assert not _from_held(listed)


def test_many_stale_listings_start_one_background_pass(
    vault: Path, warm_managed_cell, monkeypatch: pytest.MonkeyPatch, passes: _Passes
) -> None:
    monkeypatch.setenv("EVERMATTER_REVIEW_PASS_QUIET_SECONDS", "0.1")
    edited = _unlinked_notes(vault, 3)[0]
    _serve(vault, warm_managed_cell)
    _hold(vault)
    held = len(passes.background())
    passes.delay = 0.3
    with request_scope(OWNER):
        _edit(vault, edited)
        for _ in range(5):
            _list(vault)
    _wait_for(lambda: len(passes.background()) == held + 1)
    # A further pass would start one gap (three pass durations) after this one ends.
    time.sleep(4 * passes.delay + 0.5)

    assert len(passes.background()) == held + 1


def test_two_background_passes_keep_the_minimum_gap(
    vault: Path, warm_managed_cell, monkeypatch: pytest.MonkeyPatch, passes: _Passes
) -> None:
    monkeypatch.setenv("EVERMATTER_REVIEW_PASS_QUIET_SECONDS", "0.1")
    edited = _unlinked_notes(vault, 3)[0]
    _serve(vault, warm_managed_cell)
    passes.delay = 0.3
    _hold(vault)
    with request_scope(OWNER):
        _edit(vault, edited)
        _list(vault)
    _wait_for(lambda: len(passes.background()) == 2)

    (_, first_start, first_end, _), (_, second_start, _, _) = passes.background()
    assert second_start - first_end >= review_pass.gap_factor() * (first_end - first_start)


def test_after_a_failed_pass_a_stale_listing_runs_its_own_audit(
    vault: Path, warm_managed_cell, monkeypatch: pytest.MonkeyPatch, passes: _Passes
) -> None:
    monkeypatch.setenv("EVERMATTER_REVIEW_PASS_QUIET_SECONDS", "0.1")
    monkeypatch.setenv("EVERMATTER_REVIEW_PASS_GAP_FACTOR", "0.05")
    edited = _unlinked_notes(vault, 3)[0]
    _serve(vault, warm_managed_cell)
    _hold(vault)
    passes.fail_in_worker = True
    with request_scope(OWNER):
        _edit(vault, edited)
        stale = _list(vault)
        # The refresh fails, so nothing will replace the stale pass. Once the worker has
        # recorded that, the listing answers as it did with no pass held, and the edited item
        # can be decided.
        _wait_for(lambda: not _from_held(_list(vault)))
        after = _list(vault)
        decided = _dismiss(vault, _item(after, edited)["id"])
        passes.fail_in_worker = False
        _wait_for(lambda: _from_held(_list(vault)))

    assert _item(stale, edited)["page_changed"] is True
    assert not _from_held(after)
    assert "page_changed" not in _item(after, edited)
    assert decided["state"] == "dismissed"


def test_each_failure_in_a_row_doubles_the_gap(
    vault: Path, warm_managed_cell, monkeypatch: pytest.MonkeyPatch, passes: _Passes
) -> None:
    monkeypatch.setenv("EVERMATTER_REVIEW_PASS_QUIET_SECONDS", "0.1")
    monkeypatch.setenv("EVERMATTER_REVIEW_PASS_GAP_FACTOR", "0.05")
    _unlinked_notes(vault, 3)
    _serve(vault, warm_managed_cell)
    passes.fail_in_worker = True
    review_pass.start(vault)
    with request_scope(OWNER):
        # Each listing asks for a pass, so only the gap spaces the attempts.
        _wait_for(lambda: _list(vault, mode="relation-debt") and len(passes.failed_passes) >= 6)

    fifth, sixth = passes.failed_passes[4:6]
    # A failed pass counts as one second long: the gap after five failures is 0.05 * 2**5 s.
    assert sixth - fifth >= 0.05 * 2**5


def test_a_failing_check_fails_only_the_queues_that_run_it(
    vault: Path, warm_managed_cell, monkeypatch: pytest.MonkeyPatch
) -> None:
    _unlinked_notes(vault, 3)
    _serve(vault, warm_managed_cell)
    real, failed = audit.audit, []

    def one_check_fails(root, *, categories=None, **kwargs):
        if "stale_review" in (categories or ()):
            failed.append(threading.current_thread().name)
            raise RuntimeError("a check failed")
        return real(root, categories=categories, **kwargs)

    monkeypatch.setattr(audit, "audit", one_check_fails)
    review_pass.start(vault)
    with request_scope(OWNER):
        first = _list(vault, mode="relation-debt")
        # The worker's pass runs every check, so it fails; the listing ran its own audit.
        _wait_for(lambda: "exomem-review-pass" in failed)
        second = _list(vault, mode="relation-debt")
        with pytest.raises(RuntimeError):
            _list(vault, mode="stale")

    assert len(first["items"]) >= 3
    assert not _from_held(second)
    assert _paths(second) == _paths(first)


def test_a_decision_on_an_item_whose_page_changed_is_refused(
    vault: Path, warm_managed_cell, monkeypatch: pytest.MonkeyPatch
) -> None:
    edited, untouched = _unlinked_notes(vault, 2)
    _serve(vault, warm_managed_cell)
    _hold(vault)
    _keep(monkeypatch)
    with request_scope(OWNER):
        before = _list(vault)
        _edit(vault, edited)
        # The held pass still lists the item with the signal of the page before the edit.
        with pytest.raises((ValueError, OpError), match="REVIEW_ITEM_CHANGED"):
            _dismiss(vault, _item(before, edited)["id"])
        decided = _dismiss(vault, _item(before, untouched)["id"])

    assert decided["state"] == "dismissed"


def test_an_item_ranked_past_two_hundred_binds(vault: Path, warm_managed_cell) -> None:
    _unlinked_notes(vault, 210)
    _serve(vault, warm_managed_cell)
    with request_scope(OWNER):
        listed = _list(vault)
        last = listed["items"][-1]
        decided = _dismiss(vault, last["id"])

    assert len(listed["items"]) > 200
    assert decided["item_id"] == last["item_id"]
    assert decided["state"] == "dismissed"


def test_a_decision_stamps_no_item_as_surfaced(vault: Path, warm_managed_cell) -> None:
    _unlinked_notes(vault, 5)
    _serve(vault, warm_managed_cell)

    def surfaced() -> set[str]:
        return set(review_state.ReviewStateStore(vault).load().get("surfaced") or {})

    with request_scope(OWNER):
        # An unlinked note has no stored due entry, so its id binds from the queues.
        shown = _list(vault, mode="relation-debt", limit=1)
        before = surfaced()
        _dismiss(vault, shown["items"][0]["id"])

    assert len(before) == 1
    assert surfaced() == before


def test_an_unknown_id_is_refused_without_an_audit(
    vault: Path, warm_managed_cell, passes: _Passes
) -> None:
    _unlinked_notes(vault, 3)
    _serve(vault, warm_managed_cell)
    _hold(vault)
    ran = len(passes.runs)
    with request_scope(OWNER), pytest.raises(OpError) as refused:
        _dismiss(vault, "missing.version")

    assert refused.value.code == "ITEM_NOT_FOUND"
    assert len(passes.runs) == ran


#: A prediction past its date: a page-level item that the due-state projection names.
FORECAST = "## Prediction\n\n- id: p1\n- check_by: 2026-01-01\n\nThe queue drains.\n"


@contextmanager
def _corpus_parse_that_cannot_finish(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[tuple]]:
    """Run a call whose whole-corpus parse runs until the call's deadline; yield the parses it started.

    The budget leaves the lookup two seconds: a large corpus on a starved host takes longer than any
    deadline, and a small fixture needs a parse that does the same.
    """
    started: list[tuple] = []
    real = audit._parse_all

    def parse(*args, **kwargs):
        if threading.current_thread().name == "exomem-review-pass":
            return real(*args, **kwargs)  # only the call's own parse is slow
        started.append(args)
        while True:
            request_budget.checkpoint()
            time.sleep(0.02)

    monkeypatch.setattr(audit, "_parse_all", parse)
    token = request_budget.set_current(request_budget.RequestBudget(seconds=7.0))
    try:
        yield started
    finally:
        request_budget.reset_current(token)


def _open_item(vault: Path, surface: str, ref: str) -> dict:
    """Open one review item on the review surface or as the curation work item's first step."""
    if surface == "review_memory":
        return writer_lease.invoke_command(_command("review_memory"), vault, mode="item", ref=ref)
    return writer_lease.invoke_command(
        _command("maintain_memory"), vault,
        mode="curation", curation_action="work-item", review_ref=ref,
    )


@pytest.mark.parametrize("surface", ["review_memory", "curation_work_item"])
def test_a_page_level_ref_opens_from_its_page_when_no_pass_is_held(
    vault: Path, warm_managed_cell, monkeypatch: pytest.MonkeyPatch, surface: str
) -> None:
    """With no held pass a lookup parsed the whole corpus, and a large corpus never finished: the
    item stayed unreachable for as long as the next pass was far off, while its page was one read."""
    forecast = _note(vault, "forecast", FORECAST)
    _unlinked_notes(vault, 3)
    _serve(vault, warm_managed_cell)
    with request_scope(OWNER):
        ref = next(
            item for item in _list(vault)["items"]
            if item["path"] == forecast and item["categories"] == ["prediction_window"]
        )["ref"]
        with _corpus_parse_that_cannot_finish(monkeypatch) as parses:
            opened = _open_item(vault, surface, ref)

    assert parses == []
    assert forecast in json.dumps(opened)


@pytest.mark.parametrize("surface", ["review_memory", "curation_work_item"])
def test_a_restricted_caller_gets_the_answer_it_got_before_for_a_page_it_may_not_see(
    vault: Path, warm_managed_cell, monkeypatch: pytest.MonkeyPatch, surface: str
) -> None:
    """The page's own check must not tell a caller that a page it may not see exists, or what it holds:
    the answer is the one of a ref that names nothing, and the one the whole-vault lookup gave."""
    from evermatter import attention

    withheld = _note(vault, "withheld-forecast", FORECAST)
    _serve(vault, warm_managed_cell)
    _withhold_from(vault, "client-a")
    with request_scope(OWNER):
        ref = next(item for item in _list(vault)["items"] if item["path"] == withheld)["ref"]
    unknown = review_state.review_ref("0" * 24)

    def refusal(asked: str) -> tuple[str, str]:
        with request_scope(CLIENT), pytest.raises((OpError, ValueError)) as refused:
            _open_item(vault, surface, asked)
        return type(refused.value).__name__, str(refused.value).replace(asked, "<ref>")

    with_the_page_check = refusal(ref)
    monkeypatch.setattr(attention, "_item_from_projection", lambda *args, **kwargs: None)
    before = refusal(ref)

    assert with_the_page_check == before == refusal(unknown)


@pytest.mark.parametrize("ended", ["failed", "abandoned"])
def test_a_lookup_cut_short_says_how_the_last_pass_ended_and_when_the_next_may_start(
    vault: Path, warm_managed_cell, monkeypatch: pytest.MonkeyPatch, passes: _Passes, ended: str
) -> None:
    """A lookup that no held pass answered asked its caller to retry "shortly" while the next pass
    was hours away, so a caller retried for nothing. It now names the pass and the wait."""
    monkeypatch.setenv("EVERMATTER_REVIEW_PASS_QUIET_SECONDS", "0.1")
    monkeypatch.setenv("EVERMATTER_REVIEW_PASS_GAP_FACTOR", "1000")
    debt = _unlinked_notes(vault, 3)[0]
    _serve(vault, warm_managed_cell)
    with request_scope(OWNER):
        ref = _item(_list(vault), debt)["ref"]
    if ended == "failed":
        passes.fail_in_worker = True
    else:
        monkeypatch.setenv("EVERMATTER_REVIEW_PASS_LIMIT_SECONDS", "0.2")
        passes.delay = 0.6
    review_pass.start(vault)
    _wait_for(lambda: review_pass.status(vault).state == ended)
    passes.delay = 0.0

    with request_scope(OWNER), _corpus_parse_that_cannot_finish(monkeypatch):
        with pytest.raises(OpError) as refused:
            _open_item(vault, "review_memory", ref)

    pass_state = refused.value.details["diagnostics"]["review_pass"]
    assert refused.value.code == "REVIEW_QUEUES_WARMING"
    assert pass_state["state"] == ended
    assert pass_state["next_pass_in_seconds"] > 600
    assert "next_pass_at" in pass_state
    assert "retry_after_ms" not in refused.value.details
    assert "shortly" not in str(refused.value).lower()
    assert "can start in about" in refused.value.details["user_summary"]


def test_a_lookup_cut_short_while_a_pass_runs_asks_for_a_retry(
    vault: Path, warm_managed_cell, monkeypatch: pytest.MonkeyPatch, passes: _Passes
) -> None:
    monkeypatch.setenv("EVERMATTER_REVIEW_PASS_QUIET_SECONDS", "0.1")
    debt = _unlinked_notes(vault, 3)[0]
    _serve(vault, warm_managed_cell)
    with request_scope(OWNER):
        ref = _item(_list(vault), debt)["ref"]
    passes.delay = 4.0
    review_pass.start(vault)
    _wait_for(lambda: review_pass.status(vault).state == "running")

    with request_scope(OWNER), _corpus_parse_that_cannot_finish(monkeypatch):
        with pytest.raises(OpError) as refused:
            _open_item(vault, "review_memory", ref)

    pass_state = refused.value.details["diagnostics"]["review_pass"]
    assert refused.value.code == "REVIEW_QUEUES_WARMING"
    assert pass_state["state"] == "running"
    assert pass_state["running_for_seconds"] >= 0
    assert refused.value.details["retry_after_ms"] > 0


def test_a_pass_waits_for_a_request_in_flight_and_finds_what_an_undisturbed_pass_finds(
    vault: Path, warm_managed_cell, passes: _Passes, monkeypatch: pytest.MonkeyPatch
) -> None:
    _unlinked_notes(vault, 3)
    _source(vault, "pending")
    _serve(vault, warm_managed_cell)
    monkeypatch.setenv("EVERMATTER_REVIEW_PASS_QUIET_SECONDS", "0.1")
    monkeypatch.setenv("EVERMATTER_REVIEW_PASS_GAP_FACTOR", "0.05")
    with _request_in_flight() as end_request:
        review_pass.start(vault)
        # The pass is due after 0.1 s. A request may hold it for 2 s at one yield, so it still waits at 0.6 s.
        time.sleep(0.6)
        request_ended = time.monotonic()
        end_request()
    with request_scope(OWNER):
        _hold(vault)
        disturbed = _list(vault), _list(vault, mode="activation")
    review_pass.stop()
    with request_scope(OWNER):
        _hold(vault)
        undisturbed = _list(vault), _list(vault, mode="activation")

    # The first audit entry is that of the pass that met the request.
    assert passes.background()[0][1] >= request_ended
    assert len(disturbed[0]["items"]) >= 4
    assert [_listing_content(reply) for reply in disturbed] == [
        _listing_content(reply) for reply in undisturbed
    ]


def test_stopping_the_worker_ends_a_pass_that_waits_for_a_request(
    vault: Path, warm_managed_cell, monkeypatch: pytest.MonkeyPatch
) -> None:
    _unlinked_notes(vault, 3)
    _serve(vault, warm_managed_cell)
    monkeypatch.setenv("EVERMATTER_REVIEW_PASS_QUIET_SECONDS", "0.1")
    with _request_in_flight():
        thread = review_pass.start(vault)
        time.sleep(0.6)
        stopped = time.monotonic()
        review_pass.stop()
        waited = time.monotonic() - stopped

    # A yield may hold a pass for 2 s. The stop ends the wait now, with the request still running.
    assert thread is not None and not thread.is_alive()
    assert waited < 1.0

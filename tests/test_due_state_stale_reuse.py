"""A served due-state block survives a key change: the newest build answers, a refresh follows.

The memo key holds the authorization session, the projection token and the review
token, so every new conversation, due-state write and dismissal missed it and the
request paid the whole build (a release decision per due item). A miss is now
answered from the newest build of the same vault, audience, resolution and purpose,
cut to what the current projection and review state still hold, and one background
refresh builds the new key. These tests run the real build against a real projection.
"""

from __future__ import annotations

import datetime as dt
import threading
import time
from pathlib import Path

import pytest

from evermatter import commands, due_state, request_budget, review_state
from evermatter import find as find_module
from evermatter.governance import egress
from evermatter.governance.principal import RequestPrincipal

# These tests count dated obligations; the fixture vault's Source backlog would shift every total.
pytestmark = pytest.mark.usefixtures("obligations_only")

TODAY = dt.date(2026, 8, 16)
NOW = dt.datetime(2026, 8, 16, 12, tzinfo=dt.UTC)
INSIGHTS = "Knowledge Base/Notes/Insights"
REFRESH = "exomem-due-state-serve-refresh"


def _settle() -> None:
    deadline = time.monotonic() + 60
    while due_state._SERVE_REFRESHING and time.monotonic() < deadline:
        time.sleep(0.01)
    assert not due_state._SERVE_REFRESHING, "a due-state refresh did not finish"


@pytest.fixture(autouse=True)
def _background_refresh(monkeypatch: pytest.MonkeyPatch):
    # The suite runs a refresh inside the call that scheduled it. The service runs it
    # on its own thread after the request, which is the behaviour under test.
    monkeypatch.delenv("EVERMATTER_SYNC_DUE_STATE_WARM", raising=False)
    due_state.reset_serve_cache()
    yield
    _settle()
    due_state.reset_serve_cache()


@pytest.fixture
def builds(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The name of the thread behind every build of the served rows."""
    real = due_state._served_entries_uncached
    seen: list[str] = []

    def counted(*args, **kwargs):
        seen.append(threading.current_thread().name)
        return real(*args, **kwargs)

    monkeypatch.setattr(due_state, "_served_entries_uncached", counted)
    return seen


def _principal(audience: str = "aud-1", session: str = "s-1") -> RequestPrincipal:
    return RequestPrincipal(
        audience_id=audience, authorization_session_id=session, issuer_family="test"
    )


def _prediction(vault: Path, slug: str, *, check_by: str, verdict: str | None = None) -> str:
    rows = ["- id: p1", f"- check_by: {check_by}"]
    if verdict is not None:
        rows.append(f"- verdict: {verdict}")
    page = vault / INSIGHTS / f"{slug}.md"
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text(
        f"---\ntitle: {slug}\ntype: insight\nstatus: active\ncreated: 2026-01-01\n"
        "updated: 2026-01-01\n---\n\n## Prediction\n\n"
        + "\n".join(rows)
        + "\n\nThe backlog clears within a week.\n",
        encoding="utf-8",
    )
    find_module.clear_cache()
    return f"{INSIGHTS}/{slug}.md"


def _serve(vault: Path, who: RequestPrincipal) -> list[dict]:
    return due_state.served_entries(vault, today=TODAY, now=NOW, principal=who)


def _inline(builds: list[str]) -> list[str]:
    return [name for name in builds if name != REFRESH]


def test_a_new_session_is_served_the_newest_build_and_one_refresh_follows(
    vault: Path, builds: list[str]
) -> None:
    _prediction(vault, "one", check_by="2026-08-01")
    due_state.reconcile(vault, today=TODAY)
    first = _serve(vault, _principal(session="s-1"))
    assert first and len(_inline(builds)) == 1

    builds.clear()
    second = _serve(vault, _principal(session="s-2"))
    assert second == first
    assert _inline(builds) == [], "the request thread rebuilt the block"
    _settle()
    assert builds == [REFRESH]

    # The refresh filed the new session's own build, so its next read is an exact hit.
    assert _serve(vault, _principal(session="s-2")) == first
    assert builds == [REFRESH]


def test_a_dismissal_is_never_served_from_the_older_build(vault: Path, builds: list[str]) -> None:
    _prediction(vault, "kept", check_by="2026-08-01")
    _prediction(vault, "dismissed", check_by="2026-07-01")
    due_state.reconcile(vault, today=TODAY)
    who = _principal()
    first = _serve(vault, who)
    target = next(row for row in first if row["due_since"] == "2026-07-01")
    review_state.ReviewStateStore(vault).apply(
        review_state.parse_review_ref(target["ref"]),
        target["fingerprint"],
        action="dismiss",
        why="done",
        now=NOW,
    )

    builds.clear()
    second = _serve(vault, who)

    assert [row["ref"] for row in second] == [row["ref"] for row in first if row is not target]
    assert _inline(builds) == []


def test_an_item_the_projection_no_longer_holds_is_not_served(
    vault: Path, builds: list[str]
) -> None:
    kept = _prediction(vault, "kept", check_by="2026-08-01")
    _prediction(vault, "resolved", check_by="2026-07-01")
    due_state.reconcile(vault, today=TODAY)
    who = _principal()
    assert len(_serve(vault, who)) == 2

    _prediction(vault, "resolved", check_by="2026-07-01", verdict="confirmed")
    due_state.reconcile(vault, today=TODAY)
    builds.clear()
    after = _serve(vault, who)

    assert [row["path"] for row in after] == [kept]
    assert _inline(builds) == []


def test_a_build_is_never_reused_across_audiences(vault: Path, builds: list[str]) -> None:
    _prediction(vault, "one", check_by="2026-08-01")
    due_state.reconcile(vault, today=TODAY)
    _serve(vault, _principal(audience="aud-1"))

    builds.clear()
    other = _serve(vault, _principal(audience="aud-2"))

    assert other
    assert len(_inline(builds)) == 1, "another audience was answered from a build it did not make"


def test_after_the_refresh_the_served_rows_equal_a_fresh_build(
    vault: Path, builds: list[str]
) -> None:
    _prediction(vault, "one", check_by="2026-08-01")
    due_state.reconcile(vault, today=TODAY)
    first = _serve(vault, _principal(session="s-1"))
    _prediction(vault, "two", check_by="2026-07-15")
    due_state.reconcile(vault, today=TODAY)

    during = _serve(vault, _principal(session="s-2"))
    assert during == first, "an item the older build never saw lands with the refresh"
    _settle()
    after = _serve(vault, _principal(session="s-2"))

    due_state.reset_serve_cache()
    fresh = _serve(vault, _principal(session="s-2"))
    assert after == fresh
    assert len(after) == 2


@pytest.mark.parametrize("step", ["a first build", "the kept list"])
def test_the_read_ends_at_the_next_page_once_its_time_is_over(
    vault: Path, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    """The page checks went on to the last row after the caller's time was over, however many rows there were."""
    for slug in ("first", "second", "third"):
        _prediction(vault, slug, check_by="2026-08-01")
    due_state.reconcile(vault, today=TODAY)
    who = _principal()
    if step == "the kept list":
        assert len(_serve(vault, who)) == 3
    asked: list[str] = []

    def last_page_in_time(*place) -> bool:
        asked.append(place[-1])
        request_budget.current().deadline = 0.0
        return True

    with monkeypatch.context() as patched, request_budget.bound_to(50) as budget:
        if step == "the kept list":
            patched.setattr(due_state, "_page_exists", last_page_in_time)
        else:
            patched.setattr(egress, "release_walk_filter", lambda *_args, **_kwargs: last_page_in_time)
        with request_budget.optional_read("due list", at_most=1.0) as run:
            assert run
            _serve(vault, who)
            raise AssertionError("the read went on after its time was over")

    assert len(asked) == 1
    assert budget.truncated == ["due list"]
    # The cut read left no half-built list behind for the next caller.
    assert len(_serve(vault, who)) == 3


def test_a_start_reply_still_carries_a_short_due_list(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # A loaded test machine gets more than the second.
    monkeypatch.setattr(request_budget, "DUE_LIST_MAX_SECONDS", 30.0)
    monkeypatch.setattr(due_state, "_schedule_ownership_rotation", lambda *_args, **_kwargs: None)
    _prediction(vault, "one", check_by="2026-08-01")
    due_state.reconcile(vault)

    unbounded = commands.op_bootstrap(vault, profile="full")
    due_state.reset_serve_cache()
    with request_budget.bound_to(50):
        reply = commands.op_bootstrap(vault, profile="full")

    assert reply["due_state"]["total"] >= 1
    assert reply["due_state"] == unbounded["due_state"]
    assert "budget" not in reply and "due_state_unavailable" not in reply


def test_a_start_reply_says_that_a_list_which_takes_longer_is_being_built(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(due_state, "_schedule_ownership_rotation", lambda *_args, **_kwargs: None)
    _prediction(vault, "one", check_by="2026-08-01")
    due_state.reconcile(vault)
    build = due_state._served_entries_uncached

    def long(*args, **kwargs):
        while (budget := request_budget.current()) is not None and budget.remaining() > 0:
            time.sleep(0.02)
        return build(*args, **kwargs)

    monkeypatch.setattr(due_state, "_served_entries_uncached", long)
    monkeypatch.setattr(request_budget, "DUE_LIST_MAX_SECONDS", 5.0)
    with request_budget.bound_to(50):
        first = commands.op_bootstrap(vault, profile="full")
        _settle()
        reply = commands.op_bootstrap(vault, profile="full")

    assert "due_state" not in first and first["due_state_unavailable"] == "being_built" and "budget" not in first
    assert reply["due_state"]["total"] >= 1 and "due_state_unavailable" not in reply

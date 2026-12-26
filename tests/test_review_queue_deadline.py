"""The relation queue and the activation listing stop at the request's deadline and say that they did.

Both measure every page of the vault inside the request. A listing that ran past the deadline answered after its
client had left; one that stopped without a word would read as a finished queue. The clock is a fake one that each
measured page moves on, so no case waits.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
from _vault_backend import coordinator_url as coordinator_url
from _vault_backend import initialize_backend, prepare_vault
from _vault_backend import vault_backend as vault_backend

from evermatter import (
    activation,
    command_surface,
    commands,
    epistemic_graph,
    request_budget,
    review_ids,
    review_turn,
)
from evermatter.governance import principal
from evermatter.vault_store import mode as store_mode

QUEUES = ("relation-queue", "activation")
NOTES = "Knowledge Base/Notes/Insights"


def _vault(tmp_path: Path, pages: int) -> Path:
    vault = tmp_path / "vault"
    initialize_backend(vault)
    folder = vault / NOTES
    folder.mkdir(parents=True, exist_ok=True)
    for number in range(pages):
        (folder / f"p{number:02d}.md").write_text(
            f"---\ntype: insight\nstatus: active\n---\n# p{number}\n\nSee [[{NOTES}/p{(number + 1) % pages:02d}]].\n",
            encoding="utf-8",
        )
    prepare_vault(vault)
    if not store_mode.store_mode_for_reads(vault):  # A store derives the graph itself.
        epistemic_graph.EpistemicGraphIndex(vault).rebuild_all()
    return vault


@pytest.fixture
def measuring(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """`cost(n)` seconds of the call's clock for the n-th measured page of a listing; `pages` counts them."""
    state = SimpleNamespace(cost=lambda _number: 0.0, pages=0, clock=0.0)
    monkeypatch.setattr(
        request_budget, "time", SimpleNamespace(monotonic=lambda: time.monotonic() + state.clock)
    )
    measure = activation.measure_document

    def slow(*args, **kwargs):
        state.pages += 1
        state.clock += state.cost(state.pages)
        return measure(*args, **kwargs)

    monkeypatch.setattr(activation, "measure_document", slow)
    monkeypatch.setattr(review_turn, "_NEXT", {})
    return state


@contextmanager
def _call():
    with principal.request_scope(principal.local_owner_principal(surface="mcp")):
        with command_surface.mcp_request_context("r", tool="review_memory"):
            yield


def _list(vault: Path, measuring: SimpleNamespace, mode: str, cost: Callable[[int], float]) -> dict:
    measuring.cost, measuring.pages = cost, 0
    with _call():
        return commands.op_review_memory(vault, mode=mode, limit=25)


def _paths(reply: dict) -> list[str]:
    rows = reply["groups"] if "groups" in reply else reply["items"]
    return [row["path"] for row in rows]


@pytest.mark.parametrize("mode", QUEUES)
def test_a_listing_stops_at_the_deadline_and_says_so_first(tmp_path, measuring, mode) -> None:
    vault = _vault(tmp_path, 12)

    reply = _list(vault, measuring, mode, lambda _number: 20.0)

    assert 1 <= measuring.pages <= 3
    assert next(iter(reply)) == "user_summary"
    assert reply["user_summary"].startswith("This list is not complete")
    assert "At least" in reply["user_summary"]
    assert reply["counts_are"] == "at least"
    assert reply["budget"]["truncated"] == [f"review.{mode}"]
    assert len(_paths(reply)) == measuring.pages
    if mode == "relation-queue":
        assert reply["pages_truncated"] is True
        assert reply["coverage"]["relation_scan_complete"] is False


@pytest.mark.parametrize("mode", QUEUES)
def test_a_listing_with_no_time_for_one_page_does_not_read_as_an_empty_queue(tmp_path, measuring, mode) -> None:
    vault = _vault(tmp_path, 3)
    measuring.pages = 0
    with _call():
        measuring.clock += request_budget.MCP_REQUEST_BUDGET_SECONDS
        reply = commands.op_review_memory(vault, mode=mode, limit=25)

    assert measuring.pages == 0
    assert "not complete" in reply["user_summary"]
    assert reply["budget"]["truncated"] == [f"review.{mode}"]
    if mode == "relation-queue":
        assert reply["pages_truncated"] is True
        assert reply["coverage"]["relation_scan_complete"] is False


@pytest.mark.parametrize("mode", QUEUES)
def test_listings_that_are_always_cut_reach_every_page(tmp_path, measuring, mode) -> None:
    vault = _vault(tmp_path, 7)
    seen: list[str] = []

    for _ in range(4):
        reply = _list(vault, measuring, mode, lambda _number: 20.0)
        assert reply["budget"]["truncated"] == [f"review.{mode}"]
        assert _paths(reply) == sorted(_paths(reply))
        seen += _paths(reply)

    assert len(set(seen)) == 7


@pytest.mark.parametrize("mode", QUEUES)
def test_a_finished_listing_is_the_same_with_and_without_a_deadline(tmp_path, measuring, mode) -> None:
    vault = _vault(tmp_path, 5)
    unbudgeted = json.dumps(commands.op_review_memory(vault, mode=mode, limit=25), default=str)

    finished = _list(vault, measuring, mode, lambda _number: 0.0)
    # The first listing after a cut one starts in the middle; once it reads every page its order is the usual one.
    _list(vault, measuring, mode, lambda _number: 20.0)
    after_a_cut = _list(vault, measuring, mode, lambda _number: 0.0)

    assert measuring.pages == 5
    assert "user_summary" not in finished and "budget" not in finished and "counts_are" not in finished
    assert json.dumps(finished, default=str) == unbudgeted
    assert json.dumps(after_a_cut, default=str) == unbudgeted
    assert not review_turn._NEXT


@pytest.mark.parametrize("mode", QUEUES)
def test_a_lookup_of_one_item_still_reads_the_whole_queue(tmp_path, measuring, mode) -> None:
    vault = _vault(tmp_path, 6)
    measuring.cost, measuring.pages = (lambda _number: 20.0), 0

    with _call(), review_ids.attention.lookup():
        reply = commands.op_review_memory(vault, mode=mode, limit=25)

    assert measuring.pages == 6
    assert "budget" not in reply


def test_a_suggestion_that_only_a_cut_listing_showed_binds_by_its_id_and_its_ref(tmp_path, measuring) -> None:
    """A whole read shows the first 50 pages in rank, so a suggestion of a later turn is not on it."""
    vault = _vault(tmp_path, 60)
    _list(vault, measuring, "relation-queue", lambda number: 45.0 if number == 55 else 0.0)
    reply = _list(vault, measuring, "relation-queue", lambda number: 45.0 if number == 2 else 0.0)
    group = reply["groups"][0]
    item = group["items"][0]
    whole = commands.op_review_memory(vault, mode="relation-queue", limit=50)
    assert group["path"] not in _paths(whole)

    bound = commands._bind_connect_arguments(
        vault, operation="accept-relation", item_id=review_ids.item_id(item)
    )
    assert (bound["ref"], bound["expected_fingerprint"], bound["path"], bound["expected_hash"]) == (
        item["ref"], item["fingerprint"], group["path"], group["content_hash"],
    )
    dismissed = commands.op_triage_memory(
        vault, ref=item["ref"], action="dismiss", why="not a link", expected_fingerprint=item["fingerprint"]
    )
    assert dismissed["path"] == group["path"]


@pytest.mark.parametrize("method", ["shared_sources", "shared_open_question", "retype"])
def test_cut_suggestion_binds_even_when_accept_cannot_check_a_typed_link(
    tmp_path, measuring, monkeypatch, method,
) -> None:
    import dreamer_fixture as fx
    import sensing_fixture as sf
    import test_relation_sensor_integration as sensor

    vault = tmp_path / "vault"
    initialize_backend(vault)
    fx.write(vault, f"{NOTES}/source.md", sf.note("Source", "2026-01-01", "A field report."))
    for name in ("a", "b"):
        extra = ""
        if method == "shared_open_question":
            extra = f"\n## Open Question\n- id: q-{name}\n\nWhy does the pressure fall?\n"
        if name == "b":
            extra += "\n## Relations\n\n- derived_from [[source]]\n"
            if method == "retype":
                extra += "- links_to [[Notes/Insights/a]]\n"
        note = sf.note(name, "2026-01-02", f"Pressure reading {name}.", extra=extra)
        if method == "shared_sources":
            note = note.replace("\n---\n", f"\nsources:\n  - {NOTES}/source.md\n---\n", 1)
        fx.write(vault, f"{NOTES}/{name}.md", note)
    fx.seed(vault)
    fx.publish_graph(vault)
    if method == "retype":
        sf.enable(monkeypatch)
        sensor._active(monkeypatch)
        sf.settle(vault)
        sensor._worker_and_ingest(vault, sensor.TypeStub())
    prepare_vault(vault)

    # Stop after a and b. A whole read of this tiny vault could mask a failed lookup.
    reply = _list(vault, measuring, "relation-queue", lambda n: 45.0 if n == 2 else 0.0)
    assert reply["budget"]["truncated"] == ["review.relation-queue"]
    items = [item for group in reply["groups"] for item in group["items"] if item["method"] == method]
    assert items
    for item in items:
        item_id = review_ids.item_id(item)
        assert review_ids.bind_shown(vault, item_id) == {
            "ref": item["ref"], "expected_fingerprint": item["fingerprint"], "source_path": item["from"],
        }
        with pytest.raises(ValueError, match="REVIEW_REFRESH_REQUIRED"):
            commands.op_connect_memory(vault, operation="accept-relation", item_id=item_id, why="Check link")
        dismissed = commands.op_triage_memory(vault, item_id=item_id, action="dismiss", why="Unrelated")
        assert dismissed["path"] == item["from"]

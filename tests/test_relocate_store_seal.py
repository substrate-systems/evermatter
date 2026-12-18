"""A relocation's seal visits the store thread of a served store-mode vault.

The relocation prepares its plan on its request's worker and seals it in one visit to the store thread
(`relocate._seal`). Each case drives the real dispatcher over the service's own store thread and a
store-mode vault, so the visit is the real one: a hold that the store thread takes without waiting for
the boundary and asks for again in its turn. The relocation's own clock stands in for work that took
time. Pages are the migration suite's.
"""

from __future__ import annotations

from contextlib import ExitStack

import pytest
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_relocate_store_calls import _relocate, clock  # noqa: F401
from test_vault_store_migration import ALPHA, BETA
from test_vault_store_served import service, stored, vault  # noqa: F401
from test_vault_store_write_path import held_elsewhere

from evermatter import curation, relocate, state_paths
from evermatter.cli_ops import OpError

pytestmark = pytest.mark.timeout(300)

RELOCATION = {"pages": [ALPHA, BETA], "to_project": "meadow"}


def _boundary_held_once_prepared(monkeypatch: pytest.MonkeyPatch, root, holds: ExitStack, *, seconds=None) -> None:
    """Another holder takes the boundary as the plan finishes preparing, so that the seal is the first to meet it.

    The validation of a step in a store-mode vault takes no boundary, so a hold taken earlier would not
    reach the call before its seal.
    """
    propose = curation.prepare_proposal

    def held_once_prepared(*arguments, **keywords):
        plan = propose(*arguments, **keywords)
        holds.enter_context(held_elsewhere(root, seconds=seconds))
        return plan

    monkeypatch.setattr(curation, "prepare_proposal", held_once_prepared)


def test_a_seal_that_meets_a_held_boundary_waits_its_turn_and_seals(
    stored, service, clock, monkeypatch  # noqa: F811
) -> None:
    """Failure caught: the seal took the boundary the way the store thread's own writes do, so it
    refused as busy at the first writer's turn, and a relocation whose preparation took minutes was
    lost to a save that held the boundary for a moment. The hold outlasts the store thread's first
    attempt, which never waits for the boundary."""
    with ExitStack() as holds:
        _boundary_held_once_prepared(monkeypatch, stored, holds, seconds=1.0)
        sealed = _relocate(stored, clock, **RELOCATION)

    assert sealed["sealed"] is True and sealed["next_action"] == "apply", sealed


def test_a_seal_that_finds_the_boundary_held_until_its_caller_stops_waiting_keeps_its_steps(
    stored, service, clock, monkeypatch  # noqa: F811
) -> None:
    """Failure caught: a seal that could not take the boundary before its call's wait ended refused
    without keeping what the call had prepared, so the repeat prepared every step again. The call
    refuses as busy and retryable, says that the same call goes on, and the repeat seals from the
    steps that were prepared."""
    prepared: list[str] = []
    prepare, propose = curation._prepare_step, curation.prepare_proposal  # noqa: SLF001

    def counted(*arguments, **keywords):
        prepared.append("step")
        return prepare(*arguments, **keywords)

    monkeypatch.setattr(curation, "_prepare_step", counted)

    with ExitStack() as holds, pytest.raises(OpError) as busy:
        _boundary_held_once_prepared(monkeypatch, stored, holds)
        # The relocation's clock is far behind, so that its wait for the boundary is over at once.
        _relocate(stored, clock, ahead=-1000.0, **RELOCATION)
    prepared_by_the_first = len(prepared)
    monkeypatch.setattr(curation, "prepare_proposal", propose)
    sealed = _relocate(stored, clock, ahead=-1000.0, **RELOCATION)

    public = busy.value.as_public_dict()
    assert (busy.value.code, public["status"], public["committed"]) == ("MUTATION_BUSY", "retryable", False)
    assert "same call" in public["remediation"]
    assert prepared_by_the_first == sealed["steps"] and len(prepared) == prepared_by_the_first, (
        "the repeat prepared the steps again"
    )
    assert sealed["sealed"] is True


def test_a_busy_seal_keeps_no_steps_for_a_caller_without_a_preparation_key(
    stored, service, clock, monkeypatch  # noqa: F811
) -> None:
    """Failure caught: a caller whose connector ceiling cannot be read has no preparation key, and a busy
    seal still wrote its prepared steps, with each page's text, to a file named for no key, then promised
    that the same call goes on from them. Such a caller keeps nothing and is told so."""
    monkeypatch.setattr(relocate, "reader_key", lambda _root: None)

    with ExitStack() as holds, pytest.raises(OpError) as busy:
        _boundary_held_once_prepared(monkeypatch, stored, holds)
        _relocate(stored, clock, ahead=-1000.0, **RELOCATION)

    kept = state_paths.vault_state_dir(stored) / relocate.PREPARATIONS_DIRNAME
    public = busy.value.as_public_dict()
    assert (busy.value.code, public["status"], public["committed"]) == ("MUTATION_BUSY", "retryable", False)
    assert list(kept.glob("*")) == [], "the call kept page text under no key"
    assert "steps it prepared" not in public["message"] + public["remediation"], "the refusal promised kept steps"


def test_a_relocation_seals_under_the_wide_boundary_switch(
    stored, service, clock, monkeypatch  # noqa: F811
) -> None:
    """Failure caught: with the wide-boundary switch set, the relocation ran on the request worker, which
    then holds the boundary for the whole call, so the seal's visit to the store thread refused
    (`HopUnderBoundary`, uncoded) and no relocation sealed in a served store-mode vault."""
    monkeypatch.setenv("EVERMATTER_WIDE_MUTATION_BOUNDARY", "1")

    sealed = _relocate(stored, clock, **RELOCATION)

    assert sealed["sealed"] is True and sealed["next_action"] == "apply", sealed

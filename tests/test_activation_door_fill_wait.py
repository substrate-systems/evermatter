"""The REST activation door keeps its budget while another request fills the store's recall rows.

A store-mode vault reads its recall projection from catalogue rows that one request fills and the others wait for
(`lexstore._bounded_fill`). The door binds its own budget, so a turn that meets a fill still running for another
request must stop waiting at that budget and say so, rather than hold the hook past its own timeout.
"""

from __future__ import annotations

import threading
from contextlib import contextmanager
from pathlib import Path

import pytest
from _vault_backend import _BACKEND, initialize_backend, prepare_vault
from _vault_backend import coordinator_url as coordinator_url
from test_vault_store_migration import _lease_environment

from evermatter import commands, lexstore, readiness, request_budget, working_set_index, working_set_runtime
from evermatter.governance.principal import library_scope
from evermatter.writer_lease import invoke_command

#: Short, so the test waits seconds; the door's shipped budget is the same mechanism at a longer bound.
DOOR_SECONDS = 1.5
#: How long the other request's fill runs: far past the door's budget, so only a bounded wait answers first.
OTHER_FILL_SECONDS = 20.0


@pytest.fixture
def store_vault(tmp_path, monkeypatch, coordinator_url):  # noqa: F811
    """A store-mode vault with three pages, served by a managed runtime so the door binds its own budget."""
    for key, value in _lease_environment(tmp_path, coordinator_url).items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    token = _BACKEND.set("store")
    vault = tmp_path / "vault"
    try:
        initialize_backend(vault)
        for name, body in {
            "kiln-firing": "Bisque firing reaches cone 04 before the glaze load.",
            "glaze-notes": "The celadon glaze crawls when the bisque is dusty.",
            "studio-hours": "The studio opens at nine on weekdays.",
        }.items():
            page = vault / "Knowledge Base" / "Notes" / f"{name}.md"
            page.parent.mkdir(parents=True, exist_ok=True)
            page.write_text(f"---\ntype: note\n---\n\n# {name}\n\n{body}\n", encoding="utf-8")
        prepare_vault(vault)
        lexstore.ensure_fresh(vault)
        working_set_runtime.reset_caches_for_tests()
        working_set_index.WorkingSetIndex(vault).rebuild()
        yield vault
    finally:
        _BACKEND.reset(token)


def _activate(vault: Path, turn: str) -> dict:
    command = next(command for command in commands.PRODUCT_COMMANDS if command.name == "activate_context")
    with library_scope():
        return invoke_command(command, vault, turn=turn, max_chars=4000)


def test_the_door_stops_waiting_for_another_requests_row_fill_at_its_budget(store_vault, monkeypatch) -> None:
    """Defect: the door's freshness stage waited on the single-flight row fill with no timeout, so a turn that met
    another request's slow fill held the hook until that fill ended. It now waits within the door's budget and
    abstains with the budget block that names the stage."""
    turn = "When does the bisque firing reach cone 04?"
    _activate(store_vault, turn)
    monkeypatch.setattr(readiness, "runtime_managed", lambda: True)
    monkeypatch.setattr(request_budget, "ACTIVATION_DOOR_BUDGET_SECONDS", DOOR_SECONDS)
    store = lexstore.get_store(store_vault)
    # Another request's fill, which ends long after the door's budget: a door that outwaits it answers after the release.
    held = threading.Lock()
    held.acquire()
    owner = threading.Timer(OTHER_FILL_SECONDS, held.release)
    fill = lexstore._bounded_fill  # noqa: SLF001
    request_thread = threading.get_ident()
    met_fill: list[bool] = []

    @contextmanager
    def fill_in_progress(owned, connection):
        if threading.get_ident() == request_thread and not met_fill:
            met_fill.append(True)
            owned = held
        with fill(owned, connection):
            yield

    monkeypatch.setattr(lexstore, "_bounded_fill", fill_in_progress)
    with store._term_frequency_cache_lock:  # noqa: SLF001
        store._admitted_recall_rows.clear()  # noqa: SLF001
    owner.start()
    try:
        packet = _activate(store_vault, turn)
        # The door answered while the other request still held its fill: its wait was bounded, not outlasted.
        still_held = held.locked()
    finally:
        owner.cancel()
        owner.join()
        if held.locked():
            held.release()

    assert met_fill
    assert still_held
    assert packet["abstained"] is True
    assert "working_set.freshness" in packet["request_budget"]["truncated"]

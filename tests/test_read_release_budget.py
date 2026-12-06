"""A read-only call's census walk stops at its request budget, and a startup publishes the census.

The terminal filter resolves the text it releases against a census of the vault's files. While no census is
published it walks the vault on the request thread, and that walk used to run past the request's deadline.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from test_governance_egress import _external, write_rule, write_scope

from exomem import commands, file_watcher, request_budget, writer_lease
from exomem.cli_ops import OpError, _AuditBudgetExhausted, _ReleaseBudgetExhausted, error_dict
from exomem.file_watcher import FileWatcher
from exomem.governance import artifact_census, egress
from exomem.governance.principal import request_scope
from exomem.vault_store.importer import Importer, ImportReport

WITHHELD_FILE = "Knowledge Base/Notes/Patterns/orchid-memo.txt"


@pytest.fixture
def governed_vault(vault: Path) -> Path:
    """A vault whose external readers are held back from one folder, with no census published yet."""
    write_scope(vault)
    write_rule(vault, ceiling=0)
    target = vault / WITHHELD_FILE
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b"memo")
    artifact_census.clear()
    yield vault
    artifact_census.clear()


def _read(vault: Path, monkeypatch: pytest.MonkeyPatch, budget: request_budget.RequestBudget, body=None):
    """Dispatch one read-only call whose body answers with free text that names the withheld file, or runs `body`."""
    command = next(item for item in commands.COMMANDS if item.name == "find")
    # A `handoff` field is one the filter reads as free text, so it resolves names against the census.
    payload = {"handoff": "See orchid-memo.txt for the memo."}
    monkeypatch.setattr(writer_lease.get_manager(), "invoke", body or (lambda *args, **kwargs: payload))
    token = request_budget.set_current(budget)
    try:
        with request_scope(_external()):
            return writer_lease.invoke_command(command, vault, query="orchid")
    finally:
        request_budget.reset_current(token)


def test_a_read_is_released_when_its_census_walk_finishes_within_the_budget(governed_vault, monkeypatch) -> None:
    result = _read(governed_vault, monkeypatch, request_budget.RequestBudget(seconds=50))

    assert egress.WITHHELD_REFERENCE in result["handoff"]


def test_a_read_whose_census_walk_reaches_the_deadline_is_refused_with_nothing_released(
    governed_vault, monkeypatch,
) -> None:
    budget = request_budget.RequestBudget(seconds=50)
    listed: list[str] = []
    list_directory = artifact_census._list_directory

    def list_then_run_out_of_time(path, *args, **kwargs):
        listing = list_directory(path, *args, **kwargs)
        listed.append(path)
        budget.deadline = 0
        return listing

    monkeypatch.setattr(artifact_census, "_list_directory", list_then_run_out_of_time)

    with pytest.raises(_ReleaseBudgetExhausted) as refused:
        _read(governed_vault, monkeypatch, budget)

    assert len(listed) == 1, "the walk went on after the deadline"
    assert not isinstance(refused.value, _AuditBudgetExhausted)
    assert error_dict(refused.value) == _ReleaseBudgetExhausted().as_public_dict()
    assert "egress.release" in budget.truncated


def test_an_error_raised_after_the_deadline_is_refused_when_its_text_needs_a_census_walk(
    governed_vault, monkeypatch,
) -> None:
    budget = request_budget.RequestBudget(seconds=50)

    def fail(*args, **kwargs):
        budget.deadline = 0
        raise OpError("COLLECTION_STORE_UNAVAILABLE", "Cannot read Knowledge Base/Notes/Patterns/orchid-memo.txt")

    with pytest.raises(_ReleaseBudgetExhausted):
        _read(governed_vault, monkeypatch, budget, body=fail)


def test_a_reply_cut_at_the_deadline_is_still_released_when_the_census_is_published(
    governed_vault, monkeypatch,
) -> None:
    """The stages stop at the deadline so that the reply they cut can be released; only a vault walk is refused."""
    assert artifact_census.rebuild_published(governed_vault, eager=True)

    result = _read(governed_vault, monkeypatch, request_budget.RequestBudget(seconds=0))

    assert egress.WITHHELD_REFERENCE in result["handoff"]


class _SettledImporter(Importer):
    def sweep(self) -> ImportReport:
        return ImportReport()


@pytest.mark.parametrize(("mode_name", "published_at_startup"), [("normal", True), ("quiet", False)])
def test_the_census_is_published_at_startup_except_in_quiet_mode(
    governed_vault, monkeypatch, mode_name, published_at_startup,
) -> None:
    monkeypatch.setenv("EXOMEM_MODE", mode_name)
    monkeypatch.setattr(file_watcher, "_CENSUS_STARTUP_CHECK_SECONDS", 0.05)
    watcher = FileWatcher(governed_vault, importer=_SettledImporter(governed_vault))
    assert watcher.start()
    try:
        # The order of the service's startup: the publisher starts at admission and recovery is armed last.
        watcher.start_census_publisher()
        watcher.arm_optional_recovery()
        until = time.monotonic() + (10 if published_at_startup else 1)
        while artifact_census.published_view(governed_vault) is None and time.monotonic() < until:
            time.sleep(0.02)

        assert (artifact_census.published_view(governed_vault) is not None) is published_at_startup
    finally:
        watcher.stop()

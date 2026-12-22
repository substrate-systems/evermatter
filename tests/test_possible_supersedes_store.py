"""The earlier-choice list of a save in store mode, where a service serves the vault from its collection store."""

import time
from contextlib import closing
from pathlib import Path
from typing import Any

import test_vault_store_read_write as read_write  # noqa: F401 - registers the store fixtures' helpers
from test_context_catalogue import KB, _built, _page, _write
from test_managed_collections_migration import (
    coordinator_url as coordinator_url,  # noqa: F401 - the fixture, by name
)
from test_possible_supersedes import _call, _decision_note
from test_vault_store_migration import build_indexes, migrate_apply
from test_vault_store_migration import vault as vault  # noqa: F401 - the fixture, by name
from test_vault_store_served import store_thread, worker_writes

from evermatter import (
    context_catalogue,
    lexstore,
    readiness,
    supersession_candidates,
    working_set_runtime,
)
from evermatter.collection_store import connection
from evermatter.governance import principal

FIRST = "Water the garden on weekdays only."


def test_a_store_mode_save_lists_the_rule_saved_a_moment_ago_and_reads_its_subject_in_one_view(
    vault: Path, monkeypatch: Any,  # noqa: F811 - the fixture
) -> None:
    """The catalogue had not folded the first save, so the second said nothing of it. And each page of the subject
    opened store connections of its own, so a busy subject always ended at the time limit with nothing listed."""
    _write(vault, f"{KB}/_Schema/source-taxonomy.yaml", "schema_version: 1\ndomains:\n  garden: {label: Garden, path_label: Garden}\n")
    for index in range(12):
        _page(vault, f"bed-{index}", "topics: [garden]\n", f"- [decision] Order clay batch {index} from the depot ^order\n")
    build_indexes(vault)
    assert migrate_apply(vault) == 0
    worker_writes(monkeypatch)
    monkeypatch.setattr(supersession_candidates, "MAX_SECONDS", 30.0)
    monkeypatch.setattr(supersession_candidates, "ANSWER_SHARE", 1000.0)
    monkeypatch.setattr(context_catalogue, "_managed", lambda: True)
    monkeypatch.setattr(readiness, "runtime_managed", lambda: True)
    opened: list[None] = []
    open_reader = connection._open_read_only

    def counting(*args: Any, **kwargs: Any) -> Any:
        opened.append(None)
        return open_reader(*args, **kwargs)

    with store_thread(vault):
        _built(vault).close()
        lexstore.ensure_fresh(vault)
        with closing(context_catalogue.ContextCatalogue(vault)) as catalogue:
            context_catalogue.unfolded(vault, catalogue)  # schedules the whole fold that a started service owes
        deadline = time.monotonic() + 60
        while vault.absolute() not in context_catalogue._STORE_POINTS:
            assert time.monotonic() < deadline, "the first whole fold did not run"
            working_set_runtime.join_builds(vault)
            time.sleep(0.05)

        _call(vault, "create_note", _decision_note("Garden first", FIRST, domain="garden"))
        second = _call(vault, "create_note", _decision_note("Garden second", "Water the garden any day.", domain="garden"))
        monkeypatch.setattr(connection, "_open_read_only", counting)
        with principal.request_scope(principal.owner_principal(surface="mcp")), principal.invocation_scope():
            reading = supersession_candidates._read_before_save(vault, "remember", {
                "title": "Garden third", "note_type": "insight", "domain": "garden",
                "content": "## Observations\n\n- [decision] Never water the garden.\n",
            })

    assert second["possible_supersedes"][0]["line"] == FIRST
    assert reading is not None and reading.whole
    # Without one view for the reading, the twelve pages it opens cost about nine connections each.
    assert len(opened) < 50, "the reading opened connections for each page"

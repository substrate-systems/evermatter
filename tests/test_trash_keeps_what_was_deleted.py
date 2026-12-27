"""A restricted writer deletes and restores, but puts no bytes of its own in the trash.

The owner restores an entry as the file that was deleted. An entry that a writer could change would
come back with the writer's text, under the owner's hand and in a place that the writer may not write.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from _vault_backend import backend_writer, prepare_vault
from _vault_backend import coordinator_url as coordinator_url
from _vault_backend import vault_backend as vault_backend
from granted_writer import grant_writer
from test_confined_writers import _call, _refused

from evermatter.collection_store import preview
from evermatter.governance.principal import owner_principal
from evermatter.vault_store import mode, projector

KB = "Knowledge Base"
PAGE = f"{KB}/Notes/tides.md"
MINE = f"{KB}/Notes/mine.md"
TEXT = "# Tides\n\nHigh water is at noon.\n"
CHANGED = TEXT.replace("noon", "midnight")

DOORS = {
    "overwrite": lambda entry: {"operation": "create", "path": entry, "content": CHANGED, "overwrite": True},
    "another case": lambda entry: {
        "operation": "create", "path": entry.replace("/_trash/", "/_TRASH/"), "content": CHANGED, "overwrite": True},
    "append": lambda entry: {"operation": "append", "path": entry, "content": "Midnight."},
    "new entry": lambda entry: {
        "operation": "create", "path": entry.replace("tides", "planted"), "content": CHANGED},
    "move in": lambda entry: {
        "operation": "move", "old_path": MINE, "new_path": entry.replace("tides", "moved")},
}


@pytest.fixture
def ask(vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    for path in (PAGE, MINE):
        (vault / path).parent.mkdir(parents=True, exist_ok=True)
        (vault / path).write_text(TEXT, encoding="utf-8")
    callers = {"writer": grant_writer(vault, tmp_path, monkeypatch, writable_paths=["**"], capture_paths=[KB])("external"),
               "owner": owner_principal(surface="mcp")}
    prepare_vault(vault)

    def call(who: str, command: str = "manage_memory_file", **arguments):
        with backend_writer(vault):
            return _call(vault, callers[who], command, **arguments)

    def trashed(who: str) -> str:
        deleted = call(who, operation="delete", path=PAGE, confirm=True)
        assert "__error__" not in deleted, deleted
        if mode.store_mode_for_reads(vault):
            with backend_writer(vault):
                projector.drain(vault, preview.bound_writer(vault))
        [entry] = (vault / KB / "_trash").rglob("*tides.md")
        return entry.relative_to(vault).as_posix()

    call.trashed = trashed
    return call


@pytest.mark.parametrize("door", sorted(DOORS))
def test_a_restricted_writer_changes_nothing_in_the_trash(ask, door: str) -> None:
    entry = ask.trashed("owner")

    answer = ask("writer", **DOORS[door](entry))

    assert _refused(answer), answer
    restored = ask("owner", operation="recover", trash_path=entry)
    assert restored.get("path") == PAGE, restored
    page = str(ask("owner", "read_memory", path=PAGE))
    assert "noon" in page and "midnight" not in page.casefold(), page


def test_a_restricted_writer_still_deletes_and_restores(ask) -> None:
    entry = ask.trashed("writer")

    restored = ask("writer", operation="recover", trash_path=entry)

    assert restored.get("path") == PAGE, restored


def test_the_owner_still_writes_in_the_trash(ask) -> None:
    entry = ask.trashed("owner")

    assert "__error__" not in (answer := ask("owner", **DOORS["overwrite"](entry))), answer

"""The saves of a day after `store-mode relayout --apply` moved a real vault to another layout."""

from __future__ import annotations

import datetime as dt
import json
import sqlite3
import sys
from contextlib import closing

import pytest
from relayout_fixture import KB
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_relayout_plan_store import settle_generated_collection
from test_vault_store_migration import (  # noqa: F401
    OPERATOR,
    OPERATOR_SECRET,
    build_indexes,
    migrate_apply,
    vault,
)

from evermatter import __main__ as cli
from evermatter import saves_of_days_reply
from evermatter import vault as vault_module
from evermatter.collection_store import admission
from evermatter.governance.principal import library_scope
from evermatter.vault_store import derivation, projector, read

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="The offline-owner lease is Linux-only")
NOW = dt.datetime(2026, 12, 26, 12, 0, tzinfo=dt.UTC)


@pytest.mark.timeout(240)
def test_a_save_from_before_a_relayout_is_shown_by_its_page_of_today(vault, tmp_path, monkeypatch, capsys):  # noqa: F811
    monkeypatch.setenv(OPERATOR, OPERATOR_SECRET)
    text = "# Log\n\n---\n"
    names = ("Harbour log", "Harbour chart", "Harbour pilot", "Shut/Letter", "Shut/Note")
    for name in names:
        page = vault / KB / "Notes" / f"{name}.md"
        page.parent.mkdir(parents=True, exist_ok=True)
        page.write_text(f"# {name}\n\nWords.\n", encoding="utf-8")

    def entry(at, op, path, body="Saved."):
        nonlocal text
        text = vault_module.prepend_log_entry(text, date_iso=f"2026-12-{at}Z", op=op, rel_path_no_ext=path, body=body)

    # The pilot was saved as a draft, which moved to its name later.
    for minute, name in enumerate(("Harbour log", "Harbour chart", "Shut/Letter", "Shut/Note", "Draft")):
        entry(f"24T08:0{minute}:00", "note", f"{KB}/Notes/{name}")
    entry("24T09:00:00", "move_file", f"{KB}/Notes/Harbour pilot",
          f"Moved {f'{KB}/Notes/Draft.md'!r} → {f'{KB}/Notes/Harbour pilot.md'!r} via the file tool.")
    for name in ("Harbour chart", "Shut/Note"):  # Headings from before they held the managed root.
        assert f"./{KB}/Notes/{name}\n" in text
        text = text.replace(f"./{KB}/Notes/{name}\n", f"Notes/{name}\n")
    (vault / KB / "log.md").write_text(text, encoding="utf-8", newline="\n")
    (vault / KB / "_access.yaml").write_text("excluded:\n  - Notes/Shut\n", encoding="utf-8")
    build_indexes(vault)
    assert migrate_apply(vault) == 0
    backup = tmp_path / "backup.sqlite3"

    def prepare(_session, _token, owner):
        settle_generated_collection(vault, owner)
        assert not projector.drain(vault, owner)
        assert not derivation.drain(vault, owner).failed
        return {"status": "ready"}

    assert admission.store_mode_route(vault, "relayout", prepare)["status"] == "ready"
    with read.snapshot(vault) as snapshot, closing(sqlite3.connect(backup)) as saved:
        snapshot.connection.backup(saved)

    def ask():
        with library_scope():
            said = saves_of_days_reply.reply(vault, "2026-12-24", now=NOW)
        return said["outcome"], sorted(item["name"] for item in said["items"]), json.dumps(said)

    before = ask()
    assert before[1] == ["Harbour chart", "Harbour log", "Harbour pilot"], before
    capsys.readouterr()
    status = cli.main(["store-mode", "relayout", "--vault", str(vault), "--apply", "--backup", str(backup),
                       "--why", "Move the vault to the root layout"])
    assert status == 0, capsys.readouterr().err
    with read.snapshot(vault) as snapshot:
        assert snapshot.page(f"{KB}/Notes/Harbour log.md") is None

    after = ask()

    assert after[:2] == before[:2]
    assert "Letter" not in after[2] and "Shut" not in after[2]

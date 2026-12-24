"""What a removal takes out of the journals and the results that the save core keeps, and what it leaves.

The store's own writer stands in for the core, as in `test_save_audit`. That a call which comes again after the cleaning
saves nothing twice is shown on the real service in `native/test_save_route.py`.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_save_audit import ALPHA, BETA, GAMMA, body, commit, core_save, spoil
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_read_write import rows, stored, writer  # noqa: F401

from evermatter import save_audit, save_clean, save_protocol, save_settle
from evermatter.collection_store import connection, preview
from evermatter.vault_store import projector

pytestmark = pytest.mark.timeout(600)

DAY_MS = 86_400_000


def holds(text: str) -> bool:
    """The whole words, whatever stands around them."""
    return re.search(r"\bsilver heron\b", text, re.IGNORECASE) is not None


@pytest.fixture
def at_store(stored, writer):  # noqa: F811
    """The store's own thread, on which a removal runs."""
    with preview.preview_store(stored, writer.handle):
        yield stored


def journals(root: Path) -> Path:
    return connection.store_path(root).with_name(save_audit.JOURNAL_DIRNAME)


def left(root: Path) -> set[str]:
    return {path.stem for path in journals(root).iterdir()}


def results(root: Path) -> dict[str, str]:
    return dict(rows(root, "SELECT substr(key, 13), value FROM store_meta WHERE key GLOB 'core.result.*'"))


def outcomes(root: Path) -> list[tuple[str, str]]:
    return rows(root, "SELECT key, value FROM store_meta WHERE key GLOB 'core.outcome.*' ORDER BY key")


def asked(root: Path, writer, outcome: str | None, *, result: str | None = None, days: int = 0) -> str:  # noqa: F811
    """A save whose request holds the words, with the ``outcome`` that it has reached. ``days`` ago."""
    token = save_protocol.new_token()
    token = f"{int(token[:12], 16) - days * DAY_MS:012x}{token[12:]}"
    folder = journals(root)
    folder.mkdir(mode=0o700, exist_ok=True)
    # JSON writes the line break before the words as two letters, the last of which touches them.
    arguments = {"note": "Alpha", "text": "Seen:\nsilver heron\nat dusk."}
    request = {"token": token, "command": "add_observation", "args": arguments}
    (folder / f"{token}.jsonl").write_text(json.dumps(request) + "\n", encoding="utf-8")
    kept = {save_settle.OUTCOME: outcome, save_settle.RESULT: result}
    spoil(writer, *(("INSERT INTO store_meta(key, value) VALUES (?, ?)", (prefix + token, value))
                    for prefix, value in kept.items() if value is not None))
    return token


def test_a_save_that_has_ended_loses_the_words_and_keeps_its_outcome(at_store, writer):  # noqa: F811
    """Catches words that outlive a removal beside the store, a save under way that loses its journal, and a cleaning
    that takes the outcome too: the save would then land a second time when its caller sends it again."""
    commit(writer, "a save of Python", ALPHA, body("Alpha", "The pier.\nsilver heron\nwaits."))
    replaced = core_save(at_store, writer, "edit_note", ALPHA, body("Alpha", "The pier waits."))
    untouched = core_save(at_store, writer, "edit_note", BETA, body("Beta", "The silver herons wait."))
    told = core_save(at_store, writer, "create_note", GAMMA, body("Gamma log", "The tide table."))
    reply = {"terminal": {"path": GAMMA, "leaf_result": {"silver heron": 1}}, "intents": [], "revision": 1}
    spoil(writer, ("UPDATE store_meta SET value = ? WHERE key = ?", (json.dumps(reply), save_settle.RESULT + told)))
    cancelled = asked(at_store, writer, save_settle.CANCELLED)
    by_python = asked(at_store, writer, save_settle.SAVED, result=save_settle.BY_PYTHON)
    running = asked(at_store, writer, None)
    before, saved = outcomes(at_store), results(at_store)

    assert save_clean.clean(at_store, holds) == (4, [running])

    assert left(at_store) == {untouched, told, running}
    assert outcomes(at_store) == before
    assert results(at_store) == {replaced: save_settle.CLEANED, told: save_settle.CLEANED, untouched: saved[untouched],
                                 by_python: save_settle.BY_PYTHON}
    assert cancelled not in results(at_store), "a save that never was has a result"

    assert save_clean.clean(at_store, holds) == (0, [running])
    spoil(writer, ("INSERT INTO store_meta(key, value) VALUES (?, ?)",
                   (save_settle.OUTCOME + running, save_settle.CANCELLED)))
    assert save_clean.clean(at_store, holds) == (1, [])
    assert left(at_store) == {untouched, told}


def test_the_name_of_a_removal_is_no_word_of_the_owner(at_store, writer):  # noqa: F811
    """Catches a removal that finds its own mark and never ends."""
    reply = {"terminal": {"title": "A removal by python"}, "intents": []}
    asked(at_store, writer, save_settle.SAVED, result=json.dumps(reply))
    asked(at_store, writer, save_settle.SAVED, result=save_settle.BY_PYTHON)
    assert save_clean.clean(at_store, lambda text: text in ("removal", "python") or "A removal" in text) == (1, [])
    assert save_clean.clean(at_store, lambda text: text in ("removal", "python") or "A removal" in text) == (0, [])


def test_what_does_not_read_goes_and_no_word_of_it_is_told(at_store, writer, monkeypatch, caplog):  # noqa: F811
    """Catches a torn journal that keeps the words, and an error or a log line that holds them. The parser of JSON and
    SQLite both put the text that they cannot read into their error."""
    torn, whole = (asked(at_store, writer, save_settle.SAVED) for _ in range(2))
    (journals(at_store) / f"{torn}.jsonl").write_bytes(b'{"args": {"text": "a silver her\xff')
    spoil(writer, ("INSERT INTO store_meta(key, value) VALUES (?, CAST(? AS TEXT))",
                   (save_settle.RESULT + torn, b"a silver heron \xff")))
    unlink = Path.unlink

    def refuses(path: Path, missing_ok: bool = False) -> None:
        if path.stem == whole:
            raise PermissionError(13, "a silver heron", str(path))
        unlink(path, missing_ok=missing_ok)

    with monkeypatch.context() as stuck:
        stuck.setattr(Path, "unlink", refuses)
        assert save_clean.clean(at_store, holds) == (1, [whole])
    assert (left(at_store), results(at_store)) == ({whole}, {torn: save_settle.CLEANED})
    assert "PermissionError" in caplog.text and "heron" not in caplog.text
    assert save_clean.clean(at_store, holds) == (1, [])


def test_a_journal_that_no_save_can_follow_any_more_goes_without_an_outcome(at_store, writer):  # noqa: F811
    """Catches a removal that waits for ever on a machine whose core is off: only the core's next save drops an old
    journal, and the outcome that the removal waits for never comes."""
    asked(at_store, writer, None, days=8)
    young = asked(at_store, writer, None, days=6)
    assert save_clean.clean(at_store, holds) == (1, [young])
    # A clock that ran ahead for a day makes every token look old. The store then still has older outcomes.
    asked(at_store, writer, save_settle.SAVED, days=10)
    waits = asked(at_store, writer, None, days=9)
    assert save_clean.clean(at_store, lambda text: False) == (0, [])
    assert save_clean.clean(at_store, holds) == (1, sorted([young, waits]))


def test_a_memory_without_a_store_has_nothing_and_a_store_that_is_not_served_is_refused(stored, tmp_path):  # noqa: F811
    """Catches a removal that hears that nothing holds the words, because it ran away from the store's thread."""
    assert save_clean.clean(tmp_path / "files only", holds) == (0, [])
    with pytest.raises(projector.StoreNotServed):
        save_clean.clean(stored, holds)

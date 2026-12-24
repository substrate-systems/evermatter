"""Stored replies and waiting saves after a removal (OpenSpec forget-a-statement-everywhere, task 3.8)."""
# Imported fixtures are requested by the tests.
# ruff: noqa: F811
from __future__ import annotations

import hashlib
import json
import pickle
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import pytest
from statement_scan import is_done, places
from test_capture_attempts import attempts  # noqa: F401
from test_source_result_custody import (  # noqa: F401
    A,
    _claim,
    _recipe,
    result_owner,
)
from test_write_intake import (  # noqa: F401
    _command,
    _Hold,
    _remember_kwargs,
    _send,
    _short_intake_wait,
    _wait_for_state,
    drainer,
    managers,
)
from test_write_intake_settle import _SERVICE, _link, _unknown_remember

from evermatter import cloud_cell, state_paths, write_intake, write_intake_settle, writer_lease
from evermatter.cli_ops import OpError
from evermatter.commands import op_remember
from evermatter.governance.principal import owner_principal, request_scope
from evermatter.statement_removal import replies, report, saves
from evermatter.statement_removal.progress import Progress
from evermatter.statement_removal.wordings import REMOVED, Wordings

WORDS = Wordings(["Mira swims"])
NEEDLES = ["mira swims", "mira-swims"]
SENTENCE = "Mira swims every Monday before work."


@contextmanager
def boundary(vault: Path):
    with request_scope(owner_principal(surface="mcp")), writer_lease.active_manager().mutation_guard(vault):
        yield


def folders(vault: Path) -> list[Path]:
    """The state of this memory: its own folder and the write ledger beside it."""
    return [state_paths.vault_state_dir(vault), Path(replies.store().path).parent]


def clean(vault: Path, part, progress: Progress | None = None) -> list[report.Outcome]:
    with boundary(vault):
        return part.clean(vault, WORDS, progress=progress or Progress())


def note(vault: Path, number: int) -> dict:
    """A save whose title, slug and text hold the words beside a line that must survive."""
    call = {
        "content": (f"# Mira swims {number}\n\n## Observations\n\n- [operating constraint] {SENTENCE} #pool\n\n"
                    "Ada walks to the pier.\n"),
        "title": f"Mira swims {number}", "slug": f"mira-swims-{number}", "suggestions": False,
    }
    checked = op_remember(vault, validate_only=True, **call)
    return {**call, **{name: checked[name] for name in ("draft_id", "draft_hash", "draft_token")},
            "relation_disposition": "reviewed_none", "relation_review_hash": checked["draft_hash"],
            "relation_review_reason": "No honest relation exists in the isolated fixture."}


def pages(vault: Path) -> list[Path]:
    return [page for page in vault.rglob("*.md") if SENTENCE in page.read_text("utf-8")]


def test_a_repeat_after_its_reply_lost_the_text_saves_nothing_twice(vault, managers) -> None:
    arguments = note(vault, 1)
    first = _send(_command("remember"), vault, arguments)
    assert "mira" in json.dumps(first).lower()
    for page in pages(vault):
        page.unlink()
    assert places(folders(vault), NEEDLES)

    assert is_done(clean(vault, replies))

    with sqlite3.connect(replies.store().path) as conn:
        assert not any(WORDS.holds(row) for row in conn.execute("SELECT * FROM mutations"))
        assert conn.execute("SELECT count(*) FROM mutations WHERE state='completed'").fetchone()[0] == 1
    again = _send(_command("remember"), vault, arguments)
    assert REMOVED in json.dumps(again) and not WORDS.holds(again)
    assert pages(vault) == [], "the repeat wrote the note again"


def ledger_rows() -> list[tuple]:
    with sqlite3.connect(replies.store().path) as conn:
        return conn.execute("SELECT * FROM mutations ORDER BY key").fetchall()


def test_a_reply_loses_its_text_and_keeps_the_secret_beside_it(vault, managers) -> None:
    _send(_command("remember"), vault, note(vault, 1))
    with sqlite3.connect(replies.store().path) as conn:
        secret = b"Mira swims, says a secret"
        conn.execute("UPDATE mutations SET commit_secret = ?", (secret,))
        columns = [row[1] for row in conn.execute("PRAGMA table_info(mutations)")]
    before = ledger_rows()

    assert is_done(clean(vault, replies))

    changed = {name for old, new in zip(before, ledger_rows(), strict=True)
               for name, was, now in zip(columns, old, new, strict=True) if was != now}
    assert changed == {"result"}


@pytest.mark.parametrize("seen_in", ["state folders", "counters"])
def test_a_reply_without_a_memory_is_cleaned_beside_another_memory_only_when_marked(vault, managers, seen_in) -> None:
    _send(_command("remember"), vault, note(vault, 1))
    other = vault.parent / "other"
    if seen_in == "state folders":
        (state_paths.state_store_root() / state_paths.vault_state_key(other)).mkdir(parents=True)
    else:
        counter = writer_lease._commit_generation_path(writer_lease.active_manager().config.state_dir, other)
        counter.parent.mkdir(parents=True, exist_ok=True)
        counter.write_text("1", "utf-8")
    before = ledger_rows()

    outcomes = {item.place: item for item in clean(vault, replies)}

    assert outcomes[replies.PLACE].state == "done" and outcomes[replies.SHARED].state == "stays"
    assert report.KEPT_UNSHOWN in outcomes[replies.SHARED].need and not outcomes[replies.SHARED].letters_only
    assert ledger_rows() == before
    with boundary(vault):
        assert is_done(replies.clean(vault, WORDS, marked=[replies.SHARED], progress=Progress()))
    assert not any(WORDS.holds(row) for row in ledger_rows())


def test_a_reply_that_names_another_memory_is_left_and_named(vault, managers) -> None:
    _send(_command("remember"), vault, note(vault, 1))
    with sqlite3.connect(replies.store().path) as conn:
        conn.execute("UPDATE mutations SET refusal_scope = 'another memory'")
    before = ledger_rows()

    with boundary(vault):
        outcomes = {item.place: item for item in replies.clean(
            vault, WORDS, marked=[replies.SHARED], progress=Progress())}

    others = outcomes[f"{replies.PLACE}:others"]
    assert (others.state, others.shown, others.letters_only) == ("stays", None, False)
    assert report.KEPT_UNSHOWN in others.need
    assert outcomes[replies.PLACE].state == "done" and ledger_rows() == before


def test_a_longer_name_in_a_reply_stays_and_is_counted(vault, managers) -> None:
    _send(_command("remember"), vault, note(vault, 1))
    before = ledger_rows()

    with boundary(vault):
        outcomes = {item.place: item for item in replies.clean(vault, Wordings(["Mira swim"]), progress=Progress())}

    letters = outcomes[f"{replies.PLACE}:letters"]
    assert letters.state == "stays" and letters.letters_only and "1 stored replies" in letters.need
    assert outcomes[replies.PLACE].state == "done" and ledger_rows() == before


def test_a_reply_bound_to_a_source_keeps_a_check_value_that_fits_its_new_text(vault, result_owner) -> None:
    pointer = _claim(result_owner)
    payload = {"path": "Notes/pool.md", "ok": True, "title": "Mira swims", "next": ["Ada walks to the pier."]}
    result_owner.publish(
        pointer, payload, recipe=_recipe(A), encode=pickle.dumps, prior_publication_id=None, encoding="pickle",
        write=lambda conn, raw: conn.execute(
            "UPDATE mutations SET result=?,state='completed' WHERE key=?", (raw, pointer.key)).rowcount)
    journal = result_owner.journal

    assert result_owner.rewrite("mutation", pointer.key, WORDS.redacted)

    with journal.store._connect() as conn:
        conn.execute("BEGIN")
        stored = conn.execute("SELECT result FROM mutations WHERE key=?", (pointer.key,)).fetchone()[0]
        selected = journal.selected(conn, "mutation", pointer.key)
    assert hashlib.sha256(stored).hexdigest() == selected.payload_sha256
    assert pickle.loads(stored) == {**payload, "title": REMOVED}
    assert selected.recipe.sources == (A,), "the reply still belongs to its Source"


def test_a_reply_that_cannot_lose_its_text_is_open_and_stays(vault, managers) -> None:
    _send(_command("remember"), vault, note(vault, 2))
    with replies.store()._connect() as conn:
        conn.execute("UPDATE mutations SET result = ?", (pickle.dumps({"code": "Mira swims", "ok": False}),))

    outcomes = clean(vault, replies)

    assert [item.state for item in outcomes if item.place == replies.PLACE] == ["open"]
    assert not any(WORDS.holds(repr(item)) for item in outcomes)


def test_a_failed_save_is_shown_in_full_and_dropped_only_by_the_persons_confirmation(vault, monkeypatch) -> None:
    monkeypatch.setenv("EVERMATTER_BASE_URL", _SERVICE)
    kept_words = note(vault, 3)
    ref = _unknown_remember(vault, 3, arguments=kept_words)
    progress = Progress()

    [shown] = clean(vault, saves, progress)

    assert (shown.place, shown.state) == (ref, "open")
    assert shown.shown["save"]["arguments"] == kept_words, "the save may hold the only copy of other lines"
    assert "Mira" not in repr(shown) and not WORDS.holds(progress.state)
    assert not is_done([shown])
    [again] = clean(vault, saves, progress)
    assert again.state == "open" and "confirmation" not in again.shown, "a second link would end the first one"
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        assert conn.execute("SELECT count(*) FROM intake").fetchone()[0] == 1

    # The rest is saved again without the sentence before the same confirmation drops the old save.
    rest = _remember_kwargs(vault, 4)
    _send(_command("remember"), vault, rest)
    write_intake_settle.confirm(vault, _link(shown.shown["confirmation"]))

    assert is_done(clean(vault, saves, progress))
    assert places([state_paths.vault_state_dir(vault)], NEEDLES) == []


def test_a_memory_that_cannot_take_the_confirmation_names_the_save(vault, monkeypatch) -> None:
    ref = _unknown_remember(vault, 5, arguments=note(vault, 5))
    monkeypatch.setattr(cloud_cell, "cloud_mode_enabled", lambda: True)

    [outcome] = clean(vault, saves)

    assert (outcome.place, outcome.state) == (ref, "stays")
    assert outcome.shown["save"]["arguments"]["title"] == "Mira swims 5"
    assert not is_done([outcome])


def test_a_removal_waits_for_a_save_under_way_or_refuses_to_start(vault, managers, drainer) -> None:
    _writer, holder = managers
    arguments = note(vault, 6)
    with _Hold(holder, vault):
        queued = _send(_command("remember"), vault, arguments)
        with pytest.raises(OpError) as refused:
            saves.wait_until_none_under_way(vault, WORDS, seconds=0.5)
        assert refused.value.code == "SAVE_UNDER_WAY" and not WORDS.holds(str(refused.value))
        waited = threading.Thread(target=saves.wait_until_none_under_way, args=(vault, WORDS), kwargs={"seconds": 60})
        waited.start()
        time.sleep(0.3)
        assert waited.is_alive()
    ref = queued["queued_write"]["ref"] if "queued_write" in queued else queued["ref"]
    _wait_for_state(vault, ref, "applied")
    waited.join(60)
    assert not waited.is_alive()

    assert is_done(clean(vault, saves))
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        assert not any(WORDS.holds(row) for row in conn.execute("SELECT * FROM intake"))
        assert conn.execute("SELECT count(*) FROM intake").fetchone()[0] == 1, "a repeat still finds its receipt"

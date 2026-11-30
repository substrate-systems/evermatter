"""No save is lost: a refused covered save keeps its input as a `kept` row in the intake.

The custody of each save (its effect kind, target and guard) is data on its operation entry, so the covered
set, the target check and the redeem guard read one registry.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from exomem import (
    commands,
    operation_entries,
    write_intake,
    write_intake_access,
    write_intake_capacity,
)
from exomem import write_intake_kept as kept
from exomem.governance.principal import local_owner_principal


def _command(name: str):
    return next(c for c in commands.product_commands_for("mcp") if c.name == name)


# --------------------------------------------------------------------------- 1.1 custody on operation entries


def test_the_registry_check_refuses_a_covered_update_with_no_guard_and_passes_on_todays_entries() -> None:
    """A covered update without a guard could be redeemed over a change made after it was kept."""
    unguarded = operation_entries.Custody("update", (("collection",), ("item_id",)))
    assert operation_entries.custody_problems("records update", unguarded) == [
        "records update is a covered update with no guard"
    ]
    assert operation_entries.custody_registry_problems() == []


def test_every_save_the_intake_can_queue_keeps_its_input_when_refused() -> None:
    """The covered set is read from custody; a queueable save outside it would lose its input on a refusal."""
    assert commands._BUSY_INTAKE_COMMANDS <= operation_entries.covered_commands()  # noqa: SLF001


def test_a_source_correction_is_an_update_guarded_by_the_hash_its_caller_read() -> None:
    capture = _command("capture_source")
    plain = commands.save_custody(capture, {"title": "Field notes", "url": "https://example.org/notes"})
    assert (plain.effect, plain.guard) == ("create", ())
    correction = commands.save_custody(capture, {
        "title": "Field notes",
        "correction": {"supersedes": "Sources/field-notes.md", "expected_hash": "a1b2"},
    })
    assert correction.effect == "update"
    assert correction.target_values({"correction": {"supersedes": "Sources/field-notes.md"}}) == (
        "Sources/field-notes.md",
    )
    assert [(g.path, g.reading, g.required) for g in correction.guard] == [
        (("correction", "expected_hash"), "as_sent", True)
    ]


def test_discarding_a_held_record_keeps_nothing() -> None:
    """A discard only drops a held candidate; keeping its call would hold nothing worth redeeming."""
    custody = commands.save_custody(
        _command("record_memory"), {"action": "discard", "collection": "Tasks", "held": "h-1", "why": "dropped"}
    )
    assert custody is None


def test_a_page_edit_is_guarded_by_the_hash_inside_its_operation() -> None:
    """Rows store `edit_memory` in its operation form, so the guard is read from inside `operation`."""
    custody = commands.save_custody(_command("edit_memory"), {
        "path": "Notes/plan.md",
        "operation": {"kind": "replace_string", "old": "a", "new": "b", "expected_hash": "c3d4"},
    })
    assert custody.effect == "update"
    assert [(g.path, g.reading) for g in custody.guard] == [(("operation", "expected_hash"), "content_hash")]


def test_a_record_update_names_the_arguments_its_guard_replaces() -> None:
    """A redeem writes the recorded versioned id and drops every other way the call named the row."""
    custody = commands.save_custody(
        _command("record_memory"),
        {"action": "update", "collection": "Tasks", "item_key": "write-report", "changes": {"done": True},
         "why": "finished"},
    )
    item = next(g for g in custody.guard if g.path == ("item_id",))
    assert item.reading == "item_ref"
    assert set(item.replaces) == {"item_key", "expected_item_version", "expected_container_hash"}


# --------------------------------------------------------------------------- 1.2 storage


def _owner_attempt(command: str = "remember", **arguments) -> kept.Attempt:
    principal = write_intake.principal_record(local_owner_principal(surface="mcp"))
    return kept.Attempt(
        command=command, arguments=arguments or {"title": "Field notes", "content": "# Field notes"}, form="wire",
        principal=principal, surface=None, scope=write_intake_access.recorded_scope(principal),
        error_code="INVALID_ARGUMENT", error={"code": "INVALID_ARGUMENT", "message": "title is required"},
    )


def _admission(conn: sqlite3.Connection) -> tuple[int, int]:
    usage = write_intake_capacity.usage(conn)
    return usage.open_saves, usage.envelope_bytes


def _admission_store(vault: Path) -> None:
    """A store in early receipts mode, its admission totals installed and enrolled."""
    with write_intake._attachment_intake_schema(vault) as conn:  # noqa: SLF001
        while not write_intake_capacity.advance(conn, write_intake._OPEN_STATES):  # noqa: SLF001
            pass


def test_a_mark_set_in_place_moves_the_charge_between_the_admission_and_kept_totals(vault: Path) -> None:
    """SQLite runs an update trigger only for a listed column; a mark left off the list would charge a row twice."""
    _admission_store(vault)
    arguments = '{"title":"Field notes"}'
    with write_intake._write(vault) as conn:  # noqa: SLF001
        conn.execute(
            "INSERT INTO intake (id, command, arguments, principal, state, accepted_at, updated_at, next_attempt_at, "
            "scope) VALUES ('row-1', 'remember', ?, '{}', 'queued', 0, 0, 0, 'scope-a')", (arguments,),
        )
        assert _admission(conn) == (1, len(arguments) + len("{}"))
        assert kept._totals(conn, "scope-a") == ((0, 0), (0, 0))  # noqa: SLF001

        conn.execute("UPDATE intake SET kept_custody = 1 WHERE id = 'row-1'")
        assert _admission(conn) == (0, 0)
        assert kept._totals(conn, "scope-a") == ((1, len(arguments)),) * 2  # noqa: SLF001

        conn.execute("UPDATE intake SET pinned_bytes = 100 WHERE id = 'row-1'")
        conn.execute("UPDATE intake SET superseded_at = 1 WHERE id = 'row-1'")
        assert kept._totals(conn, "scope-a") == ((0, len(arguments) + 100),) * 2  # noqa: SLF001

        conn.execute("UPDATE intake SET kept_custody = 0 WHERE id = 'row-1'")
        assert _admission(conn) == (1, len(arguments) + len("{}"))
        assert kept._totals(conn, "scope-a") == ((0, 0), (0, 0))  # noqa: SLF001


def test_the_kept_caps_hold_outside_early_receipts_mode(vault: Path, monkeypatch) -> None:
    """The admission totals are enrolled only in early receipts mode, so the kept caps keep their own totals."""
    monkeypatch.setenv("EXOMEM_KEPT_WRITE_MAX_ROWS", "1")
    first = kept.keep(vault, _owner_attempt(title="First"))
    second = kept.keep(vault, _owner_attempt(title="Second"))
    assert (first.not_kept, first.attempts) == (None, 1)
    assert (second.intake_id, second.not_kept) == (None, "scope_rows")
    with write_intake._write(vault) as conn:  # noqa: SLF001
        assert not write_intake_capacity._installed(conn)  # noqa: SLF001


def test_a_store_from_the_previous_release_upgrades_in_place(vault: Path) -> None:
    """An upgrade adds the kept schema and recounts the admission totals by the new formula, keeping every row."""
    legacy = write_intake.store_path(vault)
    legacy.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(legacy) as conn:
        conn.execute(
            "CREATE TABLE intake (seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT NOT NULL UNIQUE, origin TEXT, "
            "origin_ttl REAL, command TEXT NOT NULL, arguments TEXT, principal TEXT NOT NULL, surface TEXT, "
            "state TEXT NOT NULL, owner TEXT, attempts INTEGER NOT NULL DEFAULT 0, accepted_at REAL NOT NULL, "
            "updated_at REAL NOT NULL, next_attempt_at REAL NOT NULL, error_code TEXT, error TEXT, outcome TEXT, "
            "finished_at REAL, generation INTEGER NOT NULL DEFAULT 0, commit_reached INTEGER NOT NULL DEFAULT 0, "
            "named_at REAL, input_manifest TEXT)"
        )
        conn.execute("INSERT INTO intake (id, command, arguments, principal, state, accepted_at, updated_at, "
                     "next_attempt_at) VALUES ('old-1', 'remember', '{}', '{}', 'queued', 0, 0, 0)")
        # The previous release's admission totals: no formula version, already enrolled.
        conn.execute("CREATE TABLE intake_admission_totals (id INTEGER PRIMARY KEY CHECK(id = 1), "
                     "cursor INTEGER NOT NULL, ceiling INTEGER NOT NULL, open_states TEXT NOT NULL, "
                     "open_saves INTEGER NOT NULL CHECK(open_saves >= 0), "
                     "envelope_bytes INTEGER NOT NULL CHECK(envelope_bytes >= 0))")
        conn.execute("INSERT INTO intake_admission_totals VALUES (1, 1, 1, ?, 1, 4)",
                     (json.dumps(sorted(write_intake._OPEN_STATES)),))  # noqa: SLF001

    # The drainer's capacity step: the kept schema first, then the admission enrolment.
    assert write_intake._install_kept_schema(vault)  # noqa: SLF001
    _admission_store(vault)

    with write_intake._write(vault) as conn:  # noqa: SLF001
        assert kept.ready(conn) and write_intake_capacity.formula_current(conn)
        assert _admission(conn) == (1, 4)
        assert tuple(conn.execute("SELECT state, kept_custody FROM intake WHERE id = 'old-1'").fetchone()) == (
            "queued", 0,
        )


def test_the_readers_of_the_previous_release_ignore_a_kept_row(vault: Path) -> None:
    """Every earlier reader names the states it reads, so a kept row is neither counted nor replayed by it."""
    assert kept.keep(vault, _owner_attempt()).intake_id is not None
    status = write_intake.status(vault)
    assert (status["state"], status["queued"], status["applying"], status["failed"]) == ("ready", 0, 0, 0)

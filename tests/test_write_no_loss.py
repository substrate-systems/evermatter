"""No save is lost: a refused covered save keeps its input as a `kept` row in the intake.

The custody of each save (its effect kind, target and guard) is data on its operation entry, so the covered
set, the target check and the redeem guard read one registry.
"""

from __future__ import annotations

from exomem import commands, operation_entries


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

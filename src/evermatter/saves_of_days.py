"""How each operation of the operation log counts, and the fixed body of an `observe` entry.

`LOG_OPERATIONS` says what each operation of the log counts as. The names are the log's own protocol
names, never a vocabulary of the owner's. `vault.prepend_log_entry` takes them, and the test suite
refuses a name that the table does not hold.
"""

from __future__ import annotations

from . import page_ids

KEPT, CHANGED, REMOVED, NEITHER = "kept", "changed", "removed", "neither"
#: Entries whose body says what they did: a fact by its operation, a row by its audit event.
FACT, ROW = "fact", "row"
#: Entries that move a page, take it away or bring it back. None of them is a save.
MOVED, TRASHED, RESTORED = "moved", "trashed", "restored"

LOG_OPERATIONS = {  # nosemgrep: ep-word-dict -- the log protocol's closed operation names, each with how it counts.
    "note": KEPT,
    "add": KEPT,
    "preserve": KEPT,
    "link": KEPT,
    "create_file": KEPT,
    "adopt-copy": KEPT,
    "edit": CHANGED,
    "multi_edit": CHANGED,
    "replace": CHANGED,
    "append_to_file": CHANGED,
    "create_file (overwrite)": CHANGED,
    "set_frontmatter_field": CHANGED,
    "observe": FACT,
    "record_memory": ROW,
    "plan_memory": ROW,
    "move_file": MOVED,
    "delete_file (trash)": TRASHED,
    "delete_directory (trash)": TRASHED,
    "recover_from_trash": RESTORED,
    "create_directory": NEITHER,
    "schema": NEITHER,
    "schema_memory": NEITHER,
    "maintain_memory": NEITHER,
    "adopt": NEITHER,
}

#: What each operation of an `observe` entry counts as.
FACT_OPERATIONS = {  # nosemgrep: ep-word-dict -- the closed operation names of `observe_memory` that write an entry.
    "add": KEPT,
    "insert": KEPT,
    "update": CHANGED,
    "supersede": CHANGED,
    "assess": NEITHER,
    "remove": REMOVED,
}

_FACT_ENTRY = "Structured semantic-unit "
_FACT_ENTRY_END = " via observe_memory."
_FACT_HEAD = " Unit "


def fact_entry_body(operation: str, unit_ref: str | None) -> str:
    """The body of an `observe` entry: its operation and the head of the unit's short id, never its words."""
    body = f"{_FACT_ENTRY}{operation}{_FACT_ENTRY_END}"
    return body if unit_ref is None else f"{body}{_FACT_HEAD}{page_ids.part_head(unit_ref)}."


def fact_of_entry(body: str) -> tuple[str, str | None]:
    """The operation of an `observe` entry and the head of its unit, None in an entry written before heads."""
    operation, _, rest = body.removeprefix(_FACT_ENTRY).partition(_FACT_ENTRY_END)
    head = rest.removeprefix(_FACT_HEAD).removesuffix(".")
    return operation, head if page_ids.is_part_head(head) else None

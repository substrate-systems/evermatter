"""What a refused row edit says about the row, so that the next try needs no query.

An edit is refused for the id it was given: a stale id, or the row's permanent key, which names no version. The refusal
then names the row's id now and the values now of the fields that the edit sent. The caller sees whether its change
still fits, and sends it once more with that id. Nothing is written here.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from . import collection_profiles, collection_refs, operation_entries, request_budget
from .cli_ops import OpError

log = logging.getLogger(__name__)

#: How long the read behind one refusal may take. The refusal stands without it.
_READ_SECONDS = 0.5
#: The most characters of one shown value, and of all shown values together.
VALUE_CHARS = 300
_ALL_CHARS = 4000


def add_row_now(command: str, error: BaseException, vault_root: Path, arguments: Mapping[str, Any] | None) -> None:
    """Put the row's id now and its values now on `error`, the refusal of the id that the edit `arguments` names.

    The row is read as this caller's own query reads it, so a row, field or value that the caller may not see is not
    there. A sent field without a readable value is left out, whether it is empty, unknown or hidden. The refusal of a
    row that the caller cannot read, or that is not read in time, stays as it was. A queued save's replay also keeps
    its refusal as it was: the queue stores that text, and the row's values may not stay there.
    """
    if not isinstance(error, OpError) or error.code not in (collection_refs.ROW_STALE, collection_refs.KEY_NAMED):
        return
    entries = next((known for known in (operation_entries.RECORDS, operation_entries.PLANS) if known.command == command), None)
    if entries is None or arguments is None or "current_values" in error.details:
        return
    from . import write_intake, write_intake_guard

    custody = entries.custody(arguments.get("action"), arguments)
    item_id = arguments.get("item_id")
    if custody is None or not isinstance(item_id, str) or write_intake.intake_replay_running():
        return
    names = _sent_fields(arguments)
    try:
        budget = request_budget.RequestBudget(seconds=_READ_SECONDS)
        check = request_budget.ReadCheckpoint(
            budget, bound_store_reads=True, parent=request_budget.nearest_checkpoint())
        with request_budget.checking(check):
            row = write_intake_guard.current_row(vault_root, custody, arguments, names)
    # A spent budget is no `Exception`, and it must not replace the refusal.
    except (Exception, request_budget.ReadBudgetExhausted):  # noqa: BLE001 - the refusal stands without the row
        log.debug("a refused row edit could not read its row", exc_info=True)
        return
    if row is None:
        return
    values = {name: value for name, value in row.values.items() if value is not None}
    if error.code == collection_refs.ROW_STALE:
        moved = error.details.get("moved_fields") or ()
        reason, details = collection_refs.stale_row(item_id, row.id, moved, reread=False)
    else:
        label = collection_profiles.profile_for(custody.profile or "").item_id_property
        reason, details = collection_refs.key_reason(item_id, label), {"current_id": row.id}
        reason += f" The row now has id {row.id}."
    if names:
        reason += " `current_values` holds what the row has now in the fields that you sent."
        if len(values) < len(names):
            reason += " A field that is not there has no value that you can see."
        details["current_values"] = _shown(values)
    error.remediation = f"If your change still fits, send it again with id {row.id}."
    error.message = reason
    error.details.update(details)
    error.args = (f"{error.code}: {reason}",)


def _sent_fields(arguments: Mapping[str, Any]) -> tuple[str, ...]:
    """The fields that an edit sets or removes, in the order it names them."""
    sent = [arguments.get(name) for name in ("changes", "transition", "delete_fields")]
    return tuple(dict.fromkeys(name for part in sent if isinstance(part, (Mapping, list, tuple))
                               for name in part if isinstance(name, str)))


def _shown(values: Mapping[str, Any]) -> dict[str, Any]:
    """`values`, each long one cut to its first characters with a mark that says so."""
    most = max(20, min(VALUE_CHARS, _ALL_CHARS // max(1, len(values))))
    shown = {}
    for name, value in values.items():
        text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
        if len(text) > most:
            shown[name] = f"{text[:most]}… [cut: {most} of {len(text)} characters]"
        else:
            shown[name] = value if isinstance(value, str) else json.loads(text)
    return shown

"""What a refused row save says about the row, so that the caller decides from what the row holds now.

An edit is refused for the id it was given: a stale id, or the row's permanent key, which names no version, where the
edit writes what changed since the row was added. An add is
refused when its key's row holds other data. The refusal then shows the row's values now in the fields concerned, and
names the row's id now. It says "send it again" only when it shows whole everything that the edit would replace; for a
part that it does not show, it gives the call that reads the row first. Nothing is written here.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from . import (
    capabilities,
    collection_profiles,
    collection_refs,
    operation_entries,
    record_resend,
    request_budget,
)
from .cli_ops import OpError
from .collection_store.connection import STORE_BUSY
from .structured_collections import REFUSAL_MESSAGE_MAX_BYTES, listed_within

log = logging.getLogger(__name__)

#: How long the read behind one refusal may take. The refusal stands without it.
_READ_SECONDS = 0.5
#: How long that read waits before it asks a busy store again.
_BUSY_PAUSE_SECONDS = 0.05
#: The most characters of one shown value, and of all shown values together.
VALUE_CHARS = 300
_ALL_CHARS = 4000


def add_row_now(command: str, error: BaseException, vault_root: Path, arguments: Mapping[str, Any] | None) -> None:
    """Put the row's values now on `error`, the refusal of the save that `arguments` make.

    The row is read as this caller's own query reads it, so a row, field or value that the caller may not see is not
    there. The refusal of a row that the caller cannot read, or that is not read in time, shows nothing and asks for a
    read. So does a queued save's replay: the queue stores that text, and the row's values may not stay there.
    """
    if not isinstance(error, OpError) or arguments is None or "current_values" in error.details:
        return
    entries = next((known for known in (operation_entries.RECORDS, operation_entries.PLANS) if known.command == command), None)
    if entries is None:
        return
    if error.code in (collection_refs.ROW_STALE, collection_refs.KEY_NAMED):
        _add_to_edit(entries, error, vault_root, arguments)
    elif error.code in ADD_CONFLICTS and error.details.get("differing_fields"):
        _add_to_add(entries, error, vault_root, arguments)


#: The refusals of an add whose key a row has, from Records and from Planning.
# nosemgrep: ep-word-set -- the closed refusal codes that `cli_ops` registers for a taken key
ADD_CONFLICTS = ("RECORD_ID_CONFLICT", "PLAN_ID_CONFLICT")


def _add_to_edit(entries, error: OpError, vault_root: Path, arguments: Mapping[str, Any]) -> None:
    item_id = arguments.get("item_id")
    custody = entries.custody(arguments.get("action"), arguments)
    if custody is None or not isinstance(item_id, str):
        return
    names = _sent_fields(arguments)
    if arguments.get("body") is not None:
        # Stands where the row is not read: its rows in a query show no text.
        error.remediation = "Read the row's text too before you send yours: yours replaces all of it."
    seen = _seen(entries, vault_root, arguments, item_id, names, body=arguments.get("body") is not None)
    if seen is None:
        return
    row, shown, unshown, read = seen
    if error.code == collection_refs.ROW_STALE:
        moved = error.details.get("moved_fields") or ()
        reason, details = collection_refs.stale_row(item_id, row.id, moved, reread=False)
    else:
        label = collection_profiles.profile_for(custody.profile or "").item_id_property
        reason, details = collection_refs.moved_since_added(
            item_id, label, row.id, error.details.get("moved_fields") or ())
    if names:
        reason = _with(reason, "`current_values` holds what the row has now in the fields that you sent.")
        details["current_values"] = shown
    error.remediation = _advice(
        unshown, read, f"If your change still fits, send it again with id {row.id}.")
    error.message = reason
    error.details.update(details)
    error.args = (f"{error.code}: {reason}",)


def _add_to_add(entries, error: OpError, vault_root: Path, arguments: Mapping[str, Any]) -> None:
    """Show the row that a differing add found. Only a caller who may read the whole row gets that refusal."""
    current, collection = error.details.get("current_id"), arguments.get("collection")
    if not isinstance(current, str) or not isinstance(collection, str) or not isinstance(error.remediation, str):
        return
    names = tuple(name for name in error.details["differing_fields"] if name != record_resend.BODY)
    seen = _seen(entries, vault_root, {"action": "update", "collection": collection, "item_id": current}, current,
                 names, body=record_resend.BODY in error.details["differing_fields"], whole_row=True)
    if seen is None or seen[0].id != current:
        return  # A later save wrote the row, so the values are not the ones that this refusal compared.
    _row, shown, unshown, read = seen
    if names:
        error.message = _with(error.message, "`current_values` holds what the row has there.")
        error.details["current_values"] = shown
        error.args = (f"{error.code}: {error.message}",)
    error.remediation = _advice(unshown, read, error.remediation.removeprefix(record_resend.READ_FIRST))
    if "remediation" in error.details:  # The leaf's own advice, which the surfaces read before the other.
        error.details["remediation"] = error.remediation


def _seen(entries, vault_root: Path, leaf: Mapping[str, Any], item_id: str, names: tuple[str, ...], *, body: bool,
          whole_row: bool = False):
    """The row that `leaf` names, its shown values, the names of the parts not shown whole and the call that reads them.

    None where the caller reads no such row, or not in time. The row's text is never shown. A field without a value
    shows as null, but a restricted caller cannot tell it from a hidden one, so for that caller it counts as not shown,
    unless `whole_row` says that the caller may read every field.
    """
    from . import write_intake, write_intake_guard
    from .governance import egress

    custody = entries.custody("update", leaf) if whole_row else entries.custody(leaf.get("action"), leaf)
    if custody is None or write_intake.intake_replay_running():
        return None
    try:
        budget = request_budget.RequestBudget(seconds=_READ_SECONDS)
        check = request_budget.ReadCheckpoint(
            budget, bound_store_reads=True, parent=request_budget.nearest_checkpoint())
        with request_budget.checking(check):
            while True:
                try:
                    row = write_intake_guard.current_row(vault_root, custody, leaf, names)
                    break
                except OpError as busy:
                    # The store is taken for a moment while it publishes the save before this one.
                    if busy.code != STORE_BUSY or check.remaining() <= _BUSY_PAUSE_SECONDS:
                        raise
                    time.sleep(_BUSY_PAUSE_SECONDS)
            if row is None:
                return None
            hidden = row.withheld if not whole_row and egress.caller_restricted(vault_root) else ()
            shown, cut = _shown({name: row.values.get(name) for name in names if name not in hidden})
            unshown = [name for name in names if name in hidden or name in cut] + ([record_resend.BODY] if body else [])
            read = _read_call(entries.command, vault_root, str(leaf["collection"]), row.key) if unshown else ""
    # A spent budget is no `Exception`, and it must not replace the refusal.
    except (Exception, request_budget.ReadBudgetExhausted):  # noqa: BLE001 - the refusal stands without the row
        log.debug("a refused row save could not read its row", exc_info=True)
        return None
    return row, shown, unshown, read


def _read_call(command: str, vault_root: Path, collection: str, key: str) -> str:
    """The call that returns the row `key` whole, its text included: its page, or the query of one row in the store."""
    from . import record_formats, record_governance
    from .collection_store import runtime

    planned = command == operation_entries.PLANS.command

    def select():
        from .collection_store import preview

        found = collection_refs.resolve_collection(vault_root, collection, profile="planning" if planned else "records")
        return found, preview.selected_writer(vault_root, found) is not None

    selector, served = runtime.read_served(vault_root, select)
    if served:
        name = "plan_id" if planned else "item_key"
        return capabilities.active_call_text(command, {"action": "query", "collection": collection, name: key})
    manifest = record_governance.resolve_collection(vault_root, selector)
    path = next(record.source.path for record in record_formats.load_adapter(vault_root, manifest).read().records
                if record.identity.key == key)
    return capabilities.active_call_text("read_memory", {"path": path})


def _with(message: str, sentence: str) -> str:
    """`message` and `sentence`, or `message` alone where both pass the bound of a refusal."""
    both = f"{message} {sentence}"
    return both if len(both.encode("utf-8")) <= REFUSAL_MESSAGE_MAX_BYTES else message


def _advice(unshown: list[str], read: str, then: str) -> str:
    """`then`, after the call that reads the parts that the refusal does not show whole."""
    if not unshown:
        return then
    for named in (listed_within(unshown), f"{len(unshown)} parts"):
        advice = f"Not shown whole here: {named}. First read the row with {read}. {then}"
        if len(advice.encode("utf-8")) <= REFUSAL_MESSAGE_MAX_BYTES:
            return advice
    return f"First read the whole row. {then}"  # A very long path or name leaves no room for more.


def _sent_fields(arguments: Mapping[str, Any]) -> tuple[str, ...]:
    """The fields that an edit sets or removes, in the order it names them."""
    sent = [arguments.get(name) for name in ("changes", "transition", "delete_fields")]
    return tuple(dict.fromkeys(name for part in sent if isinstance(part, (Mapping, list, tuple))
                               for name in part if isinstance(name, str)))


def _shown(values: Mapping[str, Any]) -> tuple[dict[str, Any], set[str]]:
    """`values`, each long one cut to its first characters with a mark that says so, and the names of those."""
    most = max(20, min(VALUE_CHARS, _ALL_CHARS // max(1, len(values))))
    shown, cut = {}, set()
    for name, value in values.items():
        text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
        if len(text) > most:
            shown[name] = f"{text[:most]}… [cut: {most} of {len(text)} characters]"
            cut.add(name)
        else:
            shown[name] = value if isinstance(value, str) else json.loads(text)
    return shown, cut

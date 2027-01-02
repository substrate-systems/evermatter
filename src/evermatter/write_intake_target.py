"""The target of a covered save: its key, and the check of an unknown outcome against it.

A target key names what a save writes, so a later save to the same target finds a kept row with
one point lookup (OpenSpec keep-every-write-attempt, decision 15). A collection row's key is its
collection id and its row's head; any other target's key is its declared target values.

Does the target already hold what the save set?

A save whose outcome is unknown (`MUTATION_OUTCOME_UNKNOWN`) may or may not have committed. Where its operation entry
names a collection row and the argument that holds the values it sets (`operation_entries.Custody.profile`, `values`),
one read of that row can infer `applied` for an `update` or `append` whose sent values match. A sweep within its
create window can prove absence at a destination that was fixed before execution. An unreadable or unfixed target
leaves the outcome unknown.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, Literal

from . import collection_profiles, collection_refs, memory_refs, operation_entries, page_ids, vault
from .cli_ops import OpError

log = logging.getLogger(__name__)

Verdict = Literal["match", "absent", "unknown"]
#: A target key: the collection part and the item part. The item part is `WHOLE` where the target is
#: one value, and None where no item could be derived: no lookup matches that row.
Key = tuple[str, str | None]
WHOLE = ""
#: The collection part of an add that starts its own collection. A collection id is a UUID, so none begins so.
FIRST_ROW = "new:"
#: The collection part of a recap that names no episode, only its subject. The key of an episode begins with `ep-`.
SUBJECT = "subject:"


def key(vault_root: Any, custody: operation_entries.Custody, leaf: Mapping[str, Any],
        result: Mapping[str, Any] | None = None, *, for_resend: bool = False, waits: bool = False) -> Key | None:
    """The target key of the save `leaf` makes, from its committed `result` where that names a row.

    None where the call names no target. An unreadable collection gives no key; with `waits`, a read that only asks
    to be tried again (`soon`) raises, for a caller who can say so.
    """
    try:
        return _key(vault_root, custody, leaf, result or {}, for_resend=for_resend)
    except Exception as error:  # noqa: BLE001 - a key that cannot be read only leaves the row to the owner
        if waits and soon(error):
            raise
        log.debug("a save's target key could not be read", exc_info=True)
        return None


def soon(error: Exception) -> bool:
    """Whether a refused read says only that it cannot answer now: a busy store, or an index that is being built."""
    return isinstance(error, OpError) and (
        error.details.get("status") == "retryable" or "retry_after_ms" in error.details)


def _key(vault_root: Any, custody: operation_entries.Custody, leaf: Mapping[str, Any],
         result: Mapping[str, Any], *, for_resend: bool) -> Key | None:
    if custody.binding == "relation_review":
        # A committed acceptance names the canonical source and review ref. A kept
        # acceptance passes the same fields from the explicit binding it saved.
        path, ref = result.get("path"), result.get("ref")
        return (path, ref) if isinstance(path, str) and isinstance(ref, str) else None
    values = custody.target_values(leaf)
    # Whole-collection saves use the argument key for resend. A row save's key follows its identity
    # even when the operation does not supply row values, as in a retraction.
    if custody.profile is None or for_resend and custody.binding == "collection":
        if values[0] is None:
            # A recap that names no episode has its subject as its target, apart from the recaps of a named episode.
            subject = leaf.get(custody.names_itself) if custody.names_itself is not None else None
            return (SUBJECT, vault.title_key(subject)) if isinstance(subject, str) and subject else None
        rest = values[1:]
        item = WHOLE if not rest else _text(rest[0]) if len(rest) == 1 else _text(list(rest))
        return _text(values[0]), item
    named = dict(zip((path[0] for path in custody.target), values, strict=True))
    # A record's receipt names its row by `item_key`, a plan item's by `plan_id`. Without the name, the call's own
    # words are read, and a collection given by its title costs a walk of the whole vault.
    collection, item_key = result.get("collection_id"), result.get("item_key", result.get("plan_id"))
    if isinstance(collection, str) and isinstance(item_key, str):
        return collection, page_ids.part_head(item_key)
    return _row_key(vault_root, custody, leaf, named)


def _row_key(vault_root: Any, custody: operation_entries.Custody, leaf: Mapping[str, Any],
             named: Mapping[str, Any]) -> Key | None:
    """A collection row's key from the call alone: its collection's id and its row's head."""
    from . import record_governance, structured_collections
    from .collection_store import runtime
    from .governance import egress

    selector = named.get("collection")
    if not isinstance(selector, str) or not selector:
        return None
    kind, value = _named_row(named, custody.profile or "")
    if kind == "key":
        head: str | None = page_ids.part_head(value)
    elif kind == "item_id":
        head = collection_refs.id_head(value)
    else:
        head = None
    collection = memory_refs.normalize_id(selector.strip())
    if collection is not None and head is not None:
        return collection, head

    def declared() -> structured_collections.CollectionManifest:
        # The key stays in the intake, so the call's receipt names no release for it.
        with egress.decide_without_receipt(vault_root):
            path = collection_refs.resolve_collection(vault_root, selector, profile=custody.profile or "")
            return record_governance.resolve_collection_without_receipt(vault_root, path)

    # A store shows its collections only to a served read, by title or by path.
    manifest = runtime.read_served(vault_root, declared)
    if head is None:
        sent = leaf.get(custody.values) if custody.values else None
        # A row the call names by no key or id: the natural key its values derive, as the save does.
        derive = structured_collections.derived_item_key
        derived = derive(manifest, sent) if isinstance(sent, Mapping) else None
        head = page_ids.part_head(derived) if derived else None
    return manifest.collection_id, head


def first_row_key(custody: operation_entries.Custody, leaf: Mapping[str, Any]) -> Key | None:
    """The key of an add that starts its own collection: the title it gives, and the values of its declared natural key.

    A refused add of this kind has no collection id, because the collection does not exist. The add that lands has
    both keys, so it finds the refused one by this key.
    """
    title, item, declared = leaf.get("collection"), leaf.get("item"), leaf.get("new_collection")
    names = declared.get("natural_key") if isinstance(declared, Mapping) else None
    if (custody.effect != "append" or not isinstance(title, str) or not isinstance(item, Mapping)
            or not isinstance(names, list) or not names or any(item.get(str(name)) is None for name in names)):
        return None
    return f"{FIRST_ROW}{vault.title_key(title)}", _text(sorted([str(name), item[str(name)]] for name in set(map(str, names))))


def named_row_key(custody: operation_entries.Custody, leaf: Mapping[str, Any]) -> Key | None:
    """The key of an add by the name that it gives its collection, and its whole item.

    An add that is refused because no such collection exists has no other key. The same item, added by the same name
    with `new_collection` or once the collection exists, finds it by this one.
    """
    name, item = leaf.get("collection"), leaf.get("item")
    if custody.effect != "append" or not isinstance(name, str) or not name or not isinstance(item, Mapping):
        return None
    return f"{FIRST_ROW}{name}", _text([item, *custody.target_values(leaf)[1:]])


def _text(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)


def check(vault_root: Any, custody: operation_entries.Custody, leaf: Mapping[str, Any], *,
          allow_create_absence: bool = False) -> Verdict:
    """Read the target of `custody` once. Only a sweep inside its window may act on create absence."""
    try:
        if custody.effect == "create":
            return ("absent" if allow_create_absence and _proved_create_absent(Path(vault_root), custody, leaf)
                    else "unknown")
        return _check(vault_root, custody, leaf)
    except Exception:  # noqa: BLE001 - a failed read leaves the outcome for the owner
        log.debug("a kept save's target could not be checked", exc_info=True)
        return "unknown"


def _proved_create_absent(root: Path, custody: operation_entries.Custody, leaf: Mapping[str, Any]) -> bool:
    from . import access, request_budget, structured_collections, vault
    from .collection_store import ownership, preview
    from .governance import egress, lifecycle, policy
    from .governance.principal import current_principal
    from .vault_store import mode, read

    # A content-filtered reader cannot distinguish an absent destination from a withheld one.
    who = current_principal()
    if who is None or not policy.load(root).empty or not egress.unrestricted_content_access(root, who):
        return False
    manifest_target = custody.target == (("manifest_path",),)
    if manifest_target:
        raw = leaf.get("manifest_path")
        if not isinstance(raw, str) or preview.bound_writer(root) is not None or not ownership.file_only(root):
            return False  # A store manifest can commit before any file view exists.
        path = structured_collections._reference_key(root, raw)  # noqa: SLF001 - exact collection spelling
        if path is None or Path(path).name != structured_collections.MANIFEST_FILENAME or not ownership.relevant(path):
            return False
    elif custody.target == (("title",),) and leaf.get("draft_token") is not None:
        from .semantic_writes import DraftToken

        # A note's actual create uses this exact destination. Recomputing a title would choose a new collision slot.
        token = DraftToken.decode(leaf["draft_token"])
        path = token.destination
        if (token.writer, token.operation) != ("note", "create") or not read.owned_as_page(root, path):
            return False
    else:
        return False
    if access.refuse_if_excluded(root, path) or lifecycle.is_tombstoned(root, path):
        return False
    request_budget.checkpoint()
    current_mode = mode.state(root)
    if current_mode not in (mode.FILE_MODE, mode.STORE_MODE):
        return False
    if manifest_target:
        from . import records

        records._assert_portable_absent(root, root / path)  # noqa: SLF001 - the file creator's alias guard
    if current_mode == mode.STORE_MODE and not manifest_target:
        guard = vault.PathGuard.capture_store(root, path)
    else:
        guard = vault.PathGuard.capture(root, path, leaf_policy="absent")
        if guard.leaf_policy != "absent":
            return False
    if not guard.expects_absence:
        return False
    guard.recheck(root)
    request_budget.checkpoint()
    return True


def _check(vault_root: Any, custody: operation_entries.Custody, leaf: Mapping[str, Any]) -> Verdict:
    if custody.profile is None or custody.values is None:
        return "unknown"
    # A row read shows a field that the row never held and one that holds null alike, so no read proves a deletion landed.
    if custody.deletes and leaf.get(custody.deletes):
        return "unknown"
    sent = leaf.get(custody.values)
    if not isinstance(sent, Mapping) or not sent:
        return "unknown"
    from . import write_intake_carried

    # A text, a date or a link beside the values is not read here, so a match would drop it unseen.
    if not write_intake_carried.says_only_values(custody, leaf):
        return "unknown"
    wanted = [str(field) for field in sent]
    row = find_row(vault_root, custody, leaf, wanted)
    if row is None:
        return "unknown"
    return "match" if all(row.get(field) == sent[field] for field in wanted) else "unknown"


def find_row(vault_root: Any, custody: operation_entries.Custody, leaf: Mapping[str, Any],
             columns: list[str] | None) -> Mapping[str, Any] | None:
    """The row that `leaf` names, read with its key column and `columns` by the profile's own query.

    None where no readable row matches. An incomplete read or ambiguous match raises, as the row
    binder does. With no projection, the query returns only the fields the caller may read.
    """
    if custody.profile is None:
        return None
    named = dict(zip((path[0] for path in custody.target), custody.target_values(leaf), strict=True))
    collection = named.get("collection")
    kind, value = _named_row(named, custody.profile)
    if not isinstance(collection, str) or kind is None:
        return None
    answered, row = _store_row(vault_root, collection, kind, value, custody.profile, columns)
    if answered:
        return row
    is_row = _row_matcher(named, custody.profile)
    assert is_row is not None
    column = collection_profiles.profile_for(custody.profile).item_id_property
    query = _query(vault_root, custody.profile)
    projection = None if columns is None else list(dict.fromkeys((column, *columns)))
    limit = collection_refs._SCAN_LIMIT  # noqa: SLF001 - the page size used by bind_item
    found = None
    continuation: str | None = None
    for _ in range(collection_refs._MAX_SCAN_PAGES):  # noqa: SLF001 - the one scan bound `bind_item` uses
        reply = query(collection=collection, columns=projection, limit=limit,
                      continuation=continuation)
        rows = reply.get("rows")
        if reply.get("withheld") or not isinstance(rows, (list, tuple)):
            break
        for row in rows:
            if isinstance(row, Mapping) and isinstance(row.get(column), str) and is_row(row[column]):
                if found is not None:
                    raise OpError(
                        "AMBIGUOUS_ITEM", "The id names more than one row of this collection."
                    )
                found = row
        continuation = reply.get("continuation")
        if not continuation:
            if not reply.get("truncated"):
                return found
            break
    raise OpError("ITEM_SCAN_INCOMPLETE", "Evermatter could not finish reading the target row.")


def _store_row(vault_root, collection, kind, value, profile, columns):
    """Use a store point read only when the served collection owns this target."""
    from . import request_budget
    from .collection_store import ownership, preview, runtime

    if preview.bound_writer(vault_root) is None:
        # A file collection does not need to borrow the writer or wait for it to open.
        if collection_refs.names_a_manifest(collection.strip()):
            if ownership.current(vault_root).selected(vault_root, collection) is None:
                return False, None
        elif not runtime.writer_admitted(vault_root):
            return False, None

    def read():
        writer = preview.bound_writer(vault_root)
        if writer is None:
            return False, None
        with writer.read_snapshot():
            selector = collection_refs.resolve_collection(vault_root, collection, profile=profile)
            key = value
            if kind == "item_id":
                try:
                    bound = preview.bind_row(vault_root, selector, value, profile=profile, stale_ok=True)
                except OpError as error:
                    if error.code == collection_refs.ROW_NOT_FOUND:
                        return True, None
                    raise
                if bound is None:
                    return False, None
                key = bound["item_key"]
            return preview.read_keyed_row(vault_root, selector, key, profile=profile, columns=columns)

    answer = runtime.read_served(vault_root, read)
    request_budget.checkpoint()
    return answer


def _query(vault_root: Any, profile: str) -> Callable[..., Mapping[str, Any]]:
    """The profile command's own leaf query, as `collection_refs.bind_item` reads a row."""
    from . import plan_memory, record_memory

    if profile == "planning":
        return lambda **kw: plan_memory.plan_memory(vault_root, "query", lifecycle="all", **kw)
    return lambda **kw: record_memory.record_memory(vault_root, "query", **kw)


def _row_matcher(named: Mapping[str, Any], profile: str) -> Callable[[str], bool] | None:
    """Whether a row's key is the one the save named: by its key argument, else its id's head."""
    kind, value = _named_row(named, profile)
    if kind == "key":
        return lambda row_key: row_key == value
    if kind == "item_id":
        head = collection_refs.id_head(value)
        return lambda row_key: page_ids.part_head(row_key) == head
    return None


def _named_row(
    named: Mapping[str, Any], profile: str,
) -> tuple[Literal["key", "item_id", None], str]:
    """How the save names its row: as a row reference or an explicit key.

    The custody target of a row save is its collection, its versioned id and its key argument (`item_key` or
    `plan_id`), so any other string among them is the key.
    """
    item_id = named.get("item_id")
    if isinstance(item_id, str) and item_id:
        reference = collection_refs.row_reference(item_id, profile=profile)
        key = memory_refs.normalize_id(reference)
        return ("item_id", reference) if key is None else ("key", key)
    key = next((value for name, value in named.items()
                if name not in ("collection", "item_id") and isinstance(value, str) and value), None)
    if key is not None:
        return "key", key
    return None, ""

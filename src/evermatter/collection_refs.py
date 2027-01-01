"""How an agent names a collection and one of its rows: by title, and by a short id.

A collection is named by its title. A row is named by `<head>.<version>`: the head names the row
and survives edits, the version names the row as the caller read it. The row's key, version and the
container hash that the leaf guards need never reach the agent. The leaf binds the id here, after
admission and under the writer lease, by reading the collection once. A stale id is refused with
the current one, so the caller rereads nothing it does not need. The row's key (its record id) is
no row id: it names no version, so it guards no edit, and the leaf refuses it and says so.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
from collections.abc import Callable, Container, Mapping, Sequence
from pathlib import Path
from typing import Any, TypeVar

from . import (
    collection_profiles,
    memory_refs,
    page_ids,
    page_names,
    record_currency,
    record_governance,
    request_budget,
    save_answer,
    vault,
)
from . import structured_collections as collections
from .cli_ops import OpError
from .governance import egress

log = logging.getLogger(__name__)

_Decision = TypeVar("_Decision")

#: Pages of rows read to find one id. A collection larger than this refuses rather than guess.
_MAX_SCAN_PAGES = 20
_SCAN_LIMIT = 500
#: Where a reply puts a row's id, said once for each message that sends a caller to it.
ID_SLOT_RULE = (f"`{page_ids.ROW_ID_SLOTS[0]}` (`{page_ids.ROW_ID_SLOTS[1]}` where the collection declares "
                f"its own `{page_ids.ROW_ID_SLOTS[0]}` field)")
#: The query column that carries a row's version beside the profile's id property. The row id
#: joins the two (`row_id`), and JSON text of an object with exactly these two keys reads as that
#: id (`row_reference`). It is the store's own column name, not data.
ITEM_VERSION_COLUMN = "item_version"


def is_record_key(value: str) -> bool:
    """Whether `value` is a bare record key, which names no version of its row and so no edit's guard.

    This reads the value's shape alone and no page. Any other string, a row id that no row carries
    yet or a form that the commit binds, is left to the commit.
    """
    return memory_refs.normalize_id(value) is not None


def names_a_manifest(selector: str) -> bool:
    """Whether `selector` names a collection by reference, path or UUID. Any other spelling is a title."""
    return (
        memory_refs.names_reference(selector)
        or selector.endswith(".md")
        or "/" in selector
        or memory_refs.normalize_id(selector) is not None
    )


def names_a_title(selector: object) -> bool:
    """Whether `selector` is a collection title, which the catalogue resolves: a string that names no manifest."""
    return isinstance(selector, str) and not names_a_manifest(selector.strip())


def unspellable_path_refusal(selector: object) -> OpError | None:
    """The refusal for a collection path that no governed path can spell, as the leaves give it, or None.

    It reads no collection. A busy save is refused with this before it queues. A title, a reference, a UUID
    and an absolute path pass: the vault decides those.
    """
    if not isinstance(selector, str) or not names_a_manifest(selector.strip()):
        return None
    return _spelling_refusal(selector)


def _spelling_refusal(selector: str) -> OpError | None:
    """The leaves' refusal of a collection selector from its spelling alone, as the error a caller reads, or None."""
    refusal = collections.reference_spelling_refusal(selector)
    if refusal is None:
        return None
    return OpError(refusal.code, refusal.reason, collections.collection_remediation(refusal),
                   details=refusal.details or None)


def unknown_title_refusal(
    vault_root: Path, selector: object, budget: request_budget.RequestBudget, *, profile: str,
) -> OpError | None:
    """The refusal of a collection title that names no collection of `profile` that the caller may see, or None where
    that is not certain.

    The commit resolves the title against the connected catalogue and refuses one that no collection carries, one
    that the caller may not see included, with one error (`structured_collections._non_path_reference_error`). This
    reads the catalogue as a request thread does (`decide_on_declaration`) and gives that error. It answers None for a
    path, a reference or a UUID, which the vault decides, and wherever a collection that this thread does not serve
    may carry the title, since that title is then unknown. It does not say whether a queued save can add the title:
    the caller decides that (`commands._unknown_collection_title_refusal`).
    """
    if not names_a_title(selector) or (refusal := _spelling_refusal(selector)) is None:
        return None

    def absent() -> bool:
        matches, unread, _ = _titled(vault_root, selector, profile)
        return not matches and not unread

    return refusal if _read_on_declaration(vault_root, budget, absent, profile=profile) is True else None


def unmanifested_path_refusal(
    vault_root: Path, selector: object, budget: request_budget.RequestBudget, *, profile: str,
) -> OpError | None:
    """The refusal of a collection path that names no collection, as the commit gives it, or None where that is not certain.

    A path such as a collection's folder is no manifest path whatever the vault holds, so the commit refuses it with
    `INVALID_COLLECTION_PATH`; what it holds decides only the remediation, which names the folder's manifest where one
    exists. A manifest path that names no file is refused with `COLLECTION_NOT_FOUND`, and only that: a manifest that
    is there, readable or not, is the vault's to judge. This resolves the path as the commit does, beside the store
    thread, and gives that refusal. It answers None for a title, a reference or a UUID. It does not say whether a
    queued save can bring a manifest into being: the caller decides that (`commands._unknown_collection_title_refusal`).
    """
    if not isinstance(selector, str) or "/" not in selector or not names_a_manifest(selector.strip()):
        return None
    if memory_refs.names_reference(selector.strip()):
        return None
    is_manifest = Path(selector.strip()).name == collections.MANIFEST_FILENAME
    # Only the check of a name that no file holds pays for a resolution: the usual save names a manifest that exists.
    if is_manifest and os.path.lexists(Path(vault_root) / selector.strip()):
        return None
    refused_code = "COLLECTION_NOT_FOUND" if is_manifest else "INVALID_COLLECTION_PATH"

    def refused() -> OpError | None:
        try:
            record_governance.resolve_collection_without_receipt(vault_root, selector)
        except collections.CollectionError as error:
            if error.code == refused_code:
                return OpError(error.code, error.reason, collections.collection_remediation(error))
        return None

    return _read_on_declaration(vault_root, budget, refused, profile=profile)


def selected_collection_id(vault_root: Path, selector: str | None) -> str | None:
    """The id of the existing collection `selector` names, or None when it names none this caller can read."""
    if selector is None:
        return None
    named = memory_refs.normalize_id(selector.strip())
    if named is not None:
        return named
    try:
        return record_governance.resolve_collection(vault_root, selector).collection_id
    except Exception:  # noqa: BLE001 - an unresolved selector gets the leaf's own refusal
        return None


class TitleAmbiguity(OpError):
    """The resolver's candidate reply, optionally released by a snapshot preflight.

    `titles` maps each candidate to the title it was found under, which the release checks again.
    """

    released = False
    #: With fewer candidates than this, the refusal is not the one that the catalogue earns.
    fewest = 2

    def __init__(
        self, selector: str, candidates: Sequence[str], *, titles: Mapping[str, str] | None = None,
        reason: str | None = None,
    ) -> None:
        super().__init__(
            "AMBIGUOUS_COLLECTION",
            reason or f"{len(candidates)} collections are titled {selector!r}; name one by its manifest path.",
            details={"candidates": list(candidates)},
        )
        self.titles = dict(titles) if titles is not None else dict.fromkeys(candidates, selector)


class NearCollections(TitleAmbiguity):
    """The refusal of a read by a title that no collection has, which names the collections with the nearest titles.

    It keeps the code of an unknown title, so a caller that reads the code hears the same as before.
    """

    fewest = 1

    def __init__(self, candidates: Sequence[tuple[str, str]], *, complete: bool) -> None:
        paths = [path for _title, path in candidates]
        super().__init__("", paths, titles={path: title for title, path in candidates})
        self.code = "INVALID_COLLECTION_PATH"
        self.message = "No collection has that title. " + page_names.nearest_sentence(
            candidates, complete=complete, with_path=True)
        self.args = (f"{self.code}: {self.message}",)


def resolve_collection(
    vault_root: Path, selector: str | None, *, profile: str, unserved: Callable[[], str | None] | None = None,
    certain: bool = False, unfinished: Callable[[str], str | None] | None = None,
) -> str | None:
    """The manifest path of the collection `selector` names by title; `selector` otherwise.

    A path, a reference or a UUID passes unchanged. A title that names no visible collection of this
    profile also passes unchanged, so the leaf's own refusal for an unknown collection still answers:
    a collection that the caller may not see answers as one that does not exist. Titles compare as
    the vault compares every title (`vault.title_key`: trimmed, normalized and case-insensitive).
    `unserved` answers instead where no readable collection carries the title but a visible one lives
    in a store this thread does not serve, so whether it carries the title is unknown here. With
    `certain`, it answers there even when one readable collection carries the title, because an
    unread one may carry it too.

    A collection whose create or import has not finished carries its title too, so the call that names
    it goes on as one that names its path, and hears that path's refusal. `unfinished` answers instead
    of the path for such a collection, for a call that must do more first.

    A save that names a collection which another save in flight creates hears that it is busy, and not that the
    collection is unknown: a create reads the vault's files before its turn, so nothing holds it yet.
    """
    if selector is None:
        return selector
    # Before the look-up, so that a create that ends between the two is found by one of them.
    awaited = awaits_create(Path(vault_root), selector)
    if names_a_manifest(selector.strip()):
        if awaited and not _is_there(Path(vault_root), selector.strip()):
            raise create_running()
        return selector
    matches, unread, being_made = _titled(vault_root, selector, profile)
    if len(matches) > 1:
        # The refusal names these manifests, so each is recorded as released, as the inventory records it.
        released = record_governance.released_manifest_paths(
            vault_root, [path for path in matches if path not in being_made],
            unfinished=being_made.intersection(matches))
        raise TitleAmbiguity(selector, sorted(released))
    if unread and unserved is not None and (certain or not matches):
        return unserved()
    if unfinished is not None and matches and matches[0] in being_made:
        return unfinished(matches[0])
    if awaited and not matches:
        raise create_running()
    return matches[0] if matches else selector


def loosely_named(vault_root: Path, selector: str, *, profile: str) -> str | None:
    """The manifest path of the one visible collection that a title which no collection carries still names.

    Only a read asks, after `resolve_collection` left the title as it was. The exact name of one collection's folder
    comes first, then a title or a folder name that differs only in case or in its separators
    (`vault.folder_lookalike_key`). Several refuse as ambiguous. Where none fits, the collections with the nearest
    titles are named (`NearCollections`), and None means that there is none of those either.
    It reads each visible manifest of the profile once. A collection that the caller may not see is neither read nor
    named, so it answers as one that does not exist.
    """
    titles, unread, _ = record_governance.visible_collection_titles(vault_root, semantic_profile=profile)
    if unread:  # A collection whose title is unknown here could be the one meant.
        return None
    if (by_view := egress.stored_values_by_view(vault_root)) is not None:
        # A title that names something hidden from this caller would confirm letters of it, as a page's would.
        titles = tuple((title, path) for title, path in titles if by_view([title]) == [title])
    name, wanted = selector.strip(), vault.folder_lookalike_key(selector.strip())
    folders = {path: Path(path).parent.name for _title, path in titles}
    found = [(title, path) for title, path in titles if folders[path] == name]
    if len(found) != 1:
        found = [(title, path) for title, path in titles
                 if wanted and wanted in (vault.folder_lookalike_key(title), vault.folder_lookalike_key(folders[path]))]
    complete = True
    if len(found) == 1:
        title, path = found[0]
        page_names.note_read_as(f"No collection is titled \u201c{name}\u201d. This is \u201c{title}\u201d ({path}).")
        return path
    if not (ambiguous := bool(found)):
        by_key: dict[str, list[tuple[str, str]]] = {}
        for title, path in titles:
            by_key.setdefault(vault.title_key(title), []).append((title, path))
        ranked, complete = page_names.titles_nearest(vault.title_key(name), by_key)
        found = [named for key in ranked for named in sorted(by_key[key], key=lambda item: item[1])]
        found = found[:page_names.MAX_NEAR_TITLES]
    # The refusal names these manifests, so each is recorded as released, as for an ambiguous title.
    released = set(record_governance.released_manifest_paths(vault_root, [path for _title, path in found]))
    found = [(title, path) for title, path in found if path in released]
    if ambiguous and len(found) > 1:
        paths = sorted(path for _title, path in found)
        raise TitleAmbiguity(
            selector, paths, titles={path: title for title, path in found},
            reason=f"{len(paths)} collections could be {name!r}; name one by its manifest path.",
        )
    if found:
        raise NearCollections(found, complete=complete)
    return None


def awaits_create(root: Path, selector: str, *, queued: bool = True) -> bool:
    """Whether another save in flight creates the collection that this save names by `selector`.

    Without `queued`, a create that the queue applies does not count: a save can queue behind it.
    """
    name = selector.strip()
    key = collections._reference_key(root, name) or name if names_a_manifest(name) else vault.title_key(name)
    return save_answer.awaits_create(key, queued=queued)


def create_running() -> OpError:
    """The refusal of a save into a collection whose create still runs. It names no collection, as every busy answer."""
    from .collection_store import connection

    return connection.busy("another save is still running; retry shortly")


def _is_there(root: Path, manifest_path: str) -> bool:
    from .collection_store import ownership

    return os.path.lexists(root / manifest_path) or ownership.fresh_proof(root).selected(root, manifest_path) is not None


def _titled(vault_root: Path, title: str, profile: str) -> tuple[list[str], int, frozenset[str]]:
    """The manifest paths of the visible collections of `profile` that carry `title`, how many more live in a store
    this thread does not serve, and which paths name an unfinished collection. Titles compare as the vault compares
    every title (`vault.title_key`)."""
    key = vault.title_key(title)
    titles, unread, being_made = record_governance.visible_collection_titles(
        vault_root, semantic_profile=profile, title=title)
    return sorted(path for found, path in titles if vault.title_key(found) == key), unread, being_made


def row_id(profile: str, row: Mapping[str, Any]) -> str | None:
    """The id of a query row that carries its key and version, else None."""
    key = row.get(collection_profiles.profile_for(profile).item_id_property)
    version = row.get(ITEM_VERSION_COLUMN)
    return page_ids.part_id(key, version) if isinstance(key, str) and isinstance(version, str) else None


def row_reference(item_id: str, *, profile: str) -> str:
    """The row reference that the binder reads for `item_id`.

    An agent sometimes spells the row as the JSON text of the query row's key and version. A
    JSON parser reads it: an object whose keys are exactly the profile's id property and
    `ITEM_VERSION_COLUMN` reads as the versioned row id those two make, under the same strict
    guard; one with the id property alone reads as that key, so it gets the bare key's answer.
    Any other object is refused with the accepted form. Text that is no JSON object, such as a
    row id, is returned as it is.
    """
    try:
        named = json.loads(item_id)
    except ValueError:
        return item_id
    if not isinstance(named, dict):
        return item_id
    column = collection_profiles.profile_for(profile).item_id_property
    key, version = named.get(column), named.get(ITEM_VERSION_COLUMN)
    both = set(named) == {column, ITEM_VERSION_COLUMN}
    if both and isinstance(key, str) and isinstance(version, str):
        return page_ids.part_id(key, version)
    if set(named) == {column} and isinstance(key, str):
        return key
    raise OpError(
        "INVALID_ARGUMENT",
        f"{item_id} is not a row id. Name the row by its {ID_SLOT_RULE} from the query or the "
        "last add or edit reply, as text.",
    )


def mark_rows(result: Any, *, profile: str) -> Any:
    """`result` with an `id` on each row that carries its key and version.

    A field the collection declares is stored data and stays. The id goes under the first of
    `ROW_ID_SLOTS` that the collection does not declare, and a row that declares both has no short id.
    The one row of a Records `latest` aggregate, which comes back outside the page, carries its id too.
    """
    if not isinstance(result, Mapping):
        return result
    rows = record_currency.returned_rows(result) if profile == "records" else result.get("rows") or ()
    for row in rows:
        if isinstance(row, dict) and (found := row_id(profile, row)) is not None:
            place_row_id(row, found)
    return result


def place_row_id(row: dict[str, Any], found: str, *, declared: Container[str] = ()) -> None:
    """Put a row's id under the first of `ROW_ID_SLOTS` that neither the row nor a ``declared`` field holds.

    ``declared`` names the collection's fields where a row can leave one out, as a version-1 row does.
    """
    slot = next((name for name in page_ids.ROW_ID_SLOTS if name not in row and name not in declared), None)
    if slot is not None:
        # The edit id leads the row, so a caller meets it before the record key, which no edit takes.
        rest = dict(row)
        row.clear()
        row[slot] = found
        row.update(rest)


def mark_receipt(receipt: dict[str, Any], key: object, version: object) -> None:
    """Put on a committed row write's reply the id that the next edit of the row takes, under `id`.

    The id is the row's key at the version this write committed, which the reply already carries as
    `item_key` and `after_item_hash`. A reply carries no collection columns, so `id` cannot collide
    with one and `row_id` is never needed. A write that leaves no row at a version (a retraction) or
    commits no single row names none.
    """
    if isinstance(key, str) and isinstance(version, str):
        receipt[page_ids.ROW_ID_SLOTS[0]] = page_ids.part_id(key, version)


def id_head(item_id: str) -> str:
    """The head that `item_id` asks for: a record id is a row's key, whose head is the key's own."""
    key = memory_refs.normalize_id(item_id)
    return page_ids.part_head(key) if key is not None else item_id.partition(".")[0]


def no_such_row(item_id: str) -> OpError:
    """The refusal of an id that names no row of the collection."""
    return OpError(
        ROW_NOT_FOUND,
        f"id {item_id} names no row of this collection; query it again for the current ids.",
    )


def unbindable_row_refusal(item_id: object, *, profile: str) -> OpError | None:
    """The refusal that `item_id` gets whatever the collection holds, or None where the rows decide.

    The binder finds a row by the head of its id (`id_head`), and every row's head has the shape
    that `page_ids.part_head` mints. An id with another head, such as a page path, a memory or
    queued-write reference or a word, names no row of any collection, and no earlier save can
    make one. A bare record key never binds either, so it is refused here. An id with a head's shape
    is left to the binder, which answers from the rows: `STALE_ITEM` or `ITEM_NOT_FOUND`. A page id and a
    unit id share a row id's shape, so they pass. This reads no collection, so a busy save is
    refused with it before it queues.
    """
    if not isinstance(item_id, str):
        return None
    try:
        named = row_reference(item_id, profile=profile)
    except OpError as error:
        return error
    if is_record_key(named):
        # The binder refuses a bare key whatever the rows hold (`bound_row`), so a busy save must not queue one.
        label = collection_profiles.profile_for(profile).item_id_property
        return OpError(
            "ITEM_ID_IS_KEY",
            f"{item_id} is shaped like a {label}, not a row id. A {label} names no version of its row, so it cannot guard an edit. "
            f"Edit by the row's {ID_SLOT_RULE}. A query returns it beside {label}, and it changes with each edit.",
        )
    if page_ids.is_part_head(id_head(named)):
        return None
    return no_such_row(named)


def stale_row(item_id: str, current: str, moved: Sequence[str] = ()) -> tuple[str, dict[str, Any]]:
    """The reason and the details of the `STALE_ITEM` refusal of `item_id`, whose row now has the id `current`.

    `moved` names what an edit by that id writes and a later change also wrote, where the store can tell.
    """
    if not moved:
        return (f"id {item_id} is stale: the row has changed and now has id {current}. "
                "Query it again and retry with the current id."), {"current_id": current}
    return (f"id {item_id} is stale: a later change also wrote {', '.join(moved)}, which this edit writes, and the "
            f"row now has id {current}. Query it again and retry with the current id."
            ), {"current_id": current, "moved_fields": list(moved)}


def bound_row(
    item_id: str, matches: Sequence[tuple[str, str]], snapshot: str | None, *, profile: str, stale_ok: bool = False
) -> dict[str, str]:
    """The binding `item_id` stands for among the readable rows that carry its head (`id_head`).

    `matches` are `(item_key, item_version)` of the rows the caller may read, never of withheld
    ones, so a withheld row answers as an absent one. `snapshot` is the container hash the
    query of that read returned. A row's key is no row id: it is refused for a row the caller may
    read, and answers as no row otherwise. A stale id is refused unless `stale_ok`: a reader of the
    row, which needs no version guard, takes the head's row at its current version.
    """
    key_named = memory_refs.normalize_id(item_id)
    if key_named is not None:
        if any(key == key_named for key, _ in matches):
            label = collection_profiles.profile_for(profile).item_id_property
            raise OpError(
                "ITEM_ID_IS_KEY",
                f"{item_id} is the row's {label}. It names the row but no version of it, so it cannot guard an "
                f"edit. Edit by the row's {ID_SLOT_RULE}. A query returns it beside {label}, and it changes "
                "with each edit.",
            )
        matches = []
    if not matches:
        raise no_such_row(item_id)
    if len(matches) > 1 or snapshot is None:
        raise OpError("AMBIGUOUS_ITEM", f"id {item_id} names more than one row of this collection.")
    key, version = matches[0]
    current = page_ids.part_id(key, version)
    if current != item_id and not stale_ok:
        reason, details = stale_row(item_id, current)
        raise OpError(ROW_STALE, reason, details=details)
    return {"item_key": key, "expected_item_version": version, "expected_container_hash": snapshot}


def bind_item(
    query: Callable[..., Mapping[str, Any]], *, collection: str, item_id: str, profile: str, stale_ok: bool = False
) -> dict[str, str]:
    """The `item_key`, `expected_item_version` and `expected_container_hash` that `item_id` stands for.

    `query` is the leaf's own query, so a file collection and a store collection answer alike.
    A store collection binds by `collection_store.preview.bind_row` first and reaches this scan
    only where that cannot answer.
    """
    column = collection_profiles.profile_for(profile).item_id_property
    head = id_head(item_id)
    found: list[Mapping[str, Any]] = []
    snapshot: str | None = None
    continuation: str | None = None
    for _ in range(_MAX_SCAN_PAGES):
        reply = query(
            collection=collection, columns=[column, ITEM_VERSION_COLUMN], limit=_SCAN_LIMIT,
            continuation=continuation,
        )
        snapshot = snapshot or reply.get("snapshot")
        found += [
            row for row in reply.get("rows", ())
            if isinstance(row.get(column), str) and isinstance(row.get(ITEM_VERSION_COLUMN), str)
            and page_ids.part_head(row[column]) == head
        ]
        continuation = reply.get("continuation")
        if not continuation:
            break
    else:
        raise OpError(
            "ITEM_SCAN_INCOMPLETE",
            "this collection is too large to find a row by its id; filter the query to the row and use its key.",
        )
    return bound_row(
        item_id, [(row[column], row[ITEM_VERSION_COLUMN]) for row in found], snapshot,
        profile=profile, stale_ok=stale_ok,
    )


#: The binder's refusals of a row id that the served snapshot proves before a save runs
#: (`bound_row`), unless an open save names a row of the same head. A key or an ambiguous head is
#: left to the save itself.
ROW_NOT_FOUND = "ITEM_NOT_FOUND"
ROW_STALE = "STALE_ITEM"


def snapshot_row_refusal(
    vault_root: Path, selector: str, item_id: str, *, profile: str, stale_ok: bool = False
) -> tuple[OpError | None, dict[str, str] | None]:
    """The refusal or the binding of `item_id` in the served snapshot, read by the store's binder.

    Run inside `decide_on_declaration`'s read. `(None, None)` where the binder cannot answer or its
    refusal is not one the snapshot proves. `stale_ok` binds a stale id, for a caller that holds the edit to the
    version it names.
    """
    from .collection_store import preview

    try:
        named = row_reference(item_id, profile=profile)
        bound = preview.bind_row(vault_root, selector, named, profile=profile, stale_ok=stale_ok)
    except OpError as error:
        return (error if error.code in (ROW_NOT_FOUND, ROW_STALE) else None), None
    return None, bound


def file_row_binding(
    vault_root: Path, manifest: collections.CollectionManifest, item_id: str, *, profile: str,
) -> dict[str, str] | None:
    """The binding that `item_id` stands for in a file-backed collection's snapshot, or None.

    The leaf binds such an id by a query of the collection (`bind_item`), which records what it reads. This reads
    the collection as the file writer does and answers only the clean case: one readable row of the id's head,
    at the version that the id names. Every refusal of the binder, a missing, stale or ambiguous row, is left to
    the save, so it answers None for each of them.
    """
    try:
        named = row_reference(item_id, profile=profile)
    except OpError:
        return None
    from . import record_formats

    snapshot = record_formats.load_adapter(
        vault_root, manifest, authorize_path=record_governance.full_release_filter(vault_root),
    ).read()
    head = id_head(named)
    found = [record for record in snapshot.records if page_ids.part_head(record.identity.key) == head]
    if len(found) != 1 or found[0].ambiguous:
        return None
    key, version = found[0].identity.key, found[0].source.hash
    if page_ids.part_id(key, version) != named:
        return None
    return {"item_key": key, "expected_item_version": version, "expected_container_hash": snapshot.snapshot}


class DeclaredValueError(OpError):
    """A busy save's value refusal that the declaration and the supplied values decide, whatever row the save edits.

    No queued save can change a value this refuses except by changing the declaration, so the busy intake gives it once
    no queued save may change the declaration, whether or not other saves are open
    (`commands._declared_value_refusal`). A refusal of the row itself, a stale version, a missing row or a required
    field that the row may hold, is a plain `OpError` and waits for every earlier save.
    """


# The optional proof cannot spend work proportional to a store's holdings.
_DECLARATION_SQL_STEPS = 16_000


@contextlib.contextmanager
def optional_tail(budget: request_budget.RequestBudget):
    """Run an optional step of a decided check on its own time allowance, half of what `budget` has left.

    The check's final read check (`_read_on_declaration`) and the caller's own (`commands._declared_value_refusal`) drop
    a decided refusal once the read's allowance is gone. A step that only adds a next step to the refusal therefore
    stops on a separate allowance, so its `ReadBudgetExhausted` leaves the read's allowance whole. Time alone bounds
    it: the steps run so far (the next-step route of an undeclared field) spend no store steps.
    """
    own = request_budget.RequestBudget(seconds=budget.remaining() / 2)
    with request_budget.checking(request_budget.ReadCheckpoint(own, bound_store_reads=True)):
        yield


def decide_on_declaration(
    vault_root: Path,
    collection: str,
    budget: request_budget.RequestBudget,
    *,
    profile: str,
    decide: Callable[[str, collections.CollectionManifest], _Decision],
) -> _Decision | None:
    """`decide` over the manifest that `collection` names, as a request thread reads it now; None where that is unknown.

    A title, path, UUID or reference resolves as a read of `profile` resolves it. A collection that the store
    owns is read from the store's last commit beside the store thread (`read_served`): it never queues behind
    that thread and never reads the projected `_collection.md`, which can lag the store. `decide` runs inside the
    same read, so whatever else it reads comes from that snapshot too. The read stops at `budget` and answers
    None for any refusal, such as a busy or unserved store or a title that several collections carry. It records
    no release: a refusal it answers None for reaches no caller, and a mutation's own resolution of its
    collection records none either. Its decisions go to a collector that nothing emits, which a nested read with
    its own receipt boundary joins instead of opening one that it would emit.
    """

    def read() -> _Decision:
        path = resolve_collection(vault_root, collection, profile=profile)
        return decide(path, record_governance.resolve_collection_without_receipt(vault_root, path))

    return _read_on_declaration(vault_root, budget, read, profile=profile)


def _read_on_declaration(
    vault_root: Path, budget: request_budget.RequestBudget, read: Callable[[], _Decision], *, profile: str,
) -> _Decision | None:
    """`read`, as a request thread reads a collection's declaration now; None where that is unknown.

    The caller's read runs beside the store thread (`read_served`) within `budget`, with no release recorded
    (`decide_on_declaration` says why), and answers None for any refusal.
    """
    from .collection_store import runtime as store_runtime
    from .governance import egress

    def within_the_boundary() -> _Decision:
        with egress.disclosure_boundary(vault_root, "record_value_check", sink=True):
            return read()

    try:
        check = request_budget.ReadCheckpoint(budget, bound_store_reads=True, store_sql_steps=_DECLARATION_SQL_STEPS)
        with request_budget.checking(check):
            result = store_runtime.read_served(vault_root, within_the_boundary)
            check()
            return result
    except request_budget.ReadBudgetExhausted:
        return None
    except Exception as error:  # noqa: BLE001 - an unknown, withheld or unreadable collection keeps the replay's own refusal
        log.debug("a busy %s save could not read its collection's declaration: %s", profile, type(error).__name__)
        return None

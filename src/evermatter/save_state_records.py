"""What a door states of the vault with the save of a record or a plan item, as `src/record/mod.rs` reads it.

Each rule of Planning comes from the function that applies it to Python's own saves, so the engine names no value of the
registry. A release is decided for the caller of one save, so nothing here is kept for the next, except the titles of
files (`save_state_notes.Titles`), in which no caller has a part.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Iterable, Mapping
from itertools import product
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

from . import (
    automatic_collection,
    collection_profiles,
    collection_refs,
    context_refs,
    envelope,
    kbdir,
    planning,
    read_engine_client,
    relation_review,
    save_state_create,
    save_state_fields,
    save_state_links,
    save_state_rows,
    save_watch,
    vault,
)
from . import structured_collections as collections
from .collection_store import ownership, runtime
from .governance import artifact_census
from .planning_values import PlanningValues
from .vault_store import read

if TYPE_CHECKING:
    from . import save_state_notes

# nosemgrep: ep-word-set -- the three standing fields of the planning schema, no words of a person
STANDING = ("lifecycle", "commitment", "horizon")


def names_its_collection(call: Mapping[str, Any] | None) -> bool:
    """Whether the call says by a path, a reference or an id which collection it is for, and makes none.

    No collection that is kept in files has a part in such a save, in Python as in the core: a file can only take a title,
    and then the title names two. Every other call rests on those files, also one whose shape is not known here."""
    call = call or {}
    inner = call.get("arguments")  # `change_records` gives those of its operation there
    given = inner if isinstance(inner, Mapping) else call
    named = given.get("collection")
    return isinstance(named, str) and collection_refs.names_a_manifest(named.strip()) \
        and call.get("new_collection") is None and given.get("new_collection") is None


def state(
    vault_root: Path, *, plans: bool, call: Mapping[str, Any] | None = None, titles: save_state_notes.Titles | None = None,
    listing: artifact_census.VaultListing | None = None, loose: bool = True,
) -> dict[str, Any]:
    """The parts of the frame's ``state``, for the caller of this request: ``plans`` only for a plan item.

    ``call`` is the save's own arguments as its public tool has them, and ``titles`` are those of the last save.
    ``listing`` is the one that the `watch` of this save began with, so a file that came or went since is found by its next
    look. Without ``loose`` the core hears that nobody looked for the files that a link may name, and a caller that asks it
    once more adds them (`with_loose`): few rows have such a link, and to find them takes a walk of the vault."""
    # One view for all of it. Each part would open its own, and the store's schema is read again with each new reader.
    with runtime.one_reads_pool(vault_root), read.request_snapshot(vault_root, holder="row_state"):
        with read.snapshot(vault_root) as view:
            after = view.audit_point()  # first, so that everything below is at least as new
        owned = ownership.current(vault_root)
        if names_its_collection(call):
            found = read_engine_client.FileCollections(owned, None, None, [])
        else:
            listing = artifact_census.vault_listing(vault_root) if listing is None else listing
            found = read_engine_client.file_collections(vault_root, owned, listing)
        excluded = vault.EXCLUDED_FRONTMATTER_FIELDS | (planning._SYSTEM_FIELDS if plans else frozenset())  # noqa: SLF001
        return {
            "records": read_engine_client.records_frame_state(vault_root, {}, flat=True, pending_saves=0, found=found),
            "record": {"vault": str(vault_root), "excluded": sorted(excluded),
                       "unicode": unicodedata.unidata_version, "trail": save_state_rows.trail(vault_root, after)},
            "fields": save_state_fields.state(),
            "links": save_state_links.state(vault_root, save_state_links.loose(vault_root, titles) if loose else None),
            **({"plans": _plans(vault_root, found.files)} if plans else {}),
            **_declaring(vault_root, call or {}, listing),
        }


def with_loose(
    vault_root: Path, stated: Mapping[str, Any], titles: save_state_notes.Titles | None = None,
) -> dict[str, Any]:
    """A `state` that was made without the files that a link may name, with them. They are newer than the rest, whose
    ``trail`` still tells of each page that changed since."""
    return {**stated, "links": {**stated["links"], "loose": save_state_links.loose(vault_root, titles)}}


def stamps(vault_root: Path, files: Iterable[str]) -> dict[str, tuple[int, int, int]]:
    """What tells that one of these files was written or put there again."""
    found = {name: (vault_root / name).lstat() for name in files}
    return {name: (stamp.st_ino, stamp.st_mtime_ns, stamp.st_size) for name, stamp in found.items()}


def standing(vault_root: Path, files: Iterable[str]) -> dict[str, tuple[int, int, int]] | None:
    """`stamps`, or None once one of the files has gone."""
    try:
        return stamps(vault_root, files)
    except FileNotFoundError:
        return None


def _reviews() -> str:
    """The folder of the relation reviews. It lies beside the registries and holds none, and each review of a page adds a
    folder there, so a look that entered it would take longer with each one."""
    return kbdir.managed_join("/".join(relation_review.REVIEW_FOLDER))


def registry_files(listing: artifact_census.VaultListing) -> list[str]:
    others = f"{_reviews()}/"
    return [name for name in listing.files_under(kbdir.managed_join("_Schema"))
            if name.endswith(".yaml") and not name.startswith(others)]


def registry_folders(listing: artifact_census.VaultListing) -> list[str]:
    """The folders in which a new registry shows by their stamps. The first one counts also before it is there."""
    top, reviews = kbdir.managed_join("_Schema"), _reviews()
    return [top, *(name for name in listing.listings
                   if name.startswith(f"{top}/") and name != reviews and not name.startswith(f"{reviews}/"))]


def watch(vault_root: Path, call: Mapping[str, Any] | None = None) -> save_watch.Watch:
    """A check that what `state` reads beside the store is as it is now: what this caller lets start unasked, the
    registries of the vault, and the collections that are kept in files. No commit moves with any of them. For a ``call``
    that `names_its_collection` the last ones do not count, and only the folder of the registries is looked at.

    The check takes no boundary, because the core holds the vault's while it asks. What the store holds is told by the
    state's ``trail`` and by the core's own reads, so the manifests of its collections, which it writes again after a
    save, are left out. A collection that the store got since then counts as a change, and that save is Python's.
    """
    is_short = names_its_collection(call)
    ours = {collections._portable_path_key(entry["manifest_path"])  # noqa: SLF001
            for entry in (() if is_short else ownership.current(vault_root).entries)}

    files: list[str] = []
    folders: list[str] = []
    first: list[artifact_census.VaultListing] = []

    def look() -> dict[str, tuple[int, int, int]]:
        listing = artifact_census.vault_listing(vault_root, kbdir.managed_join("_Schema"), without=(_reviews(),)) \
            if is_short else artifact_census.vault_listing(vault_root)
        first[:] = first or [listing]
        found = registry_files(listing)
        if not is_short:
            found += [name for name in listing.files_named(collections.MANIFEST_FILENAME)
                      if collections._portable_path_key(name) not in ours]  # noqa: SLF001
        files[:], folders[:] = files or found, folders or registry_folders(listing)
        return stamps(vault_root, found)

    made = save_watch.Watch(vault_root, look, lambda: (
        automatic_collection.allows_automatic(envelope.active()["proactive_capture"]), standing(vault_root, files)),
        lambda: standing(vault_root, folders), is_short=is_short)
    made.listing = None if is_short else first[0]
    return made


def _declaring(
    vault_root: Path, call: Mapping[str, Any], listing: artifact_census.VaultListing | None,
) -> dict[str, object]:
    """For a row that declares fields: the fields as its caller wrote them, whose order the engine's JSON does not keep,
    and what a collection of its own is made from."""
    item, options, creates = call.get("item"), call.get("options"), call.get("new_collection") is not None
    if not isinstance(item, Mapping) or not (creates or isinstance(options, Mapping) and options.get("new_fields")):
        return {}
    return {"fields_in_order": list(item), **({"create": save_state_create.state(vault_root, listing)} if creates else {})}


def _registered(values: PlanningValues, name: str) -> list[str]:
    """Every value of a field, one that the registry has given up too."""
    return [key.removeprefix(f"{name}.") for key in values._registered(name) if key.startswith(f"{name}.")]  # noqa: SLF001


def _plans(vault_root: Path, files: Iterable[collections.CollectionManifest] | None) -> dict[str, object]:
    values, shipped = PlanningValues(vault_root), PlanningValues(None)
    defaults = planning.normalize_item({"title": "."}, vault_root=vault_root, validate_motivation=False)
    kinds, statuses = _registered(values, "kind"), _registered(values, "status")
    done = [status for status in statuses if values.planning_class(status) == "done"]
    asks_for_a_result = SimpleNamespace(schema=SimpleNamespace(fields={"results": None}))

    def parents(known: PlanningValues) -> dict[str, list[str]]:
        found = {kind: known.find("kind", kind) for kind in _registered(known, "kind")}
        return {kind: list(entry.attributes["parents"]) for kind, entry in found.items()}

    return {
        "file_titles": None if files is None else _file_titles(files),
        "prefixes": [context_refs.stored(collections.PLAN_REF_PREFIX), collections.PLAN_REF_PREFIX],
        "defaults": {name: value for name, value in defaults.items() if name != "title"},
        "governed": {name: list(values.values(name)) for name in values.fields()},
        "required": sorted(planning._AREA_FORBIDDEN & set(values.fields())),  # noqa: SLF001
        "standings": {status: _standing(values, status) for status in statuses},
        "areas": [kind for kind in kinds if planning._is_area({"kind": kind})],  # noqa: SLF001
        "parents": parents(values),
        "shipped_parents": parents(shipped),
        "committed": [value for value in _registered(values, "commitment")
                      if planning._committed({"commitment": value})],  # noqa: SLF001
        "inbox": [value for value in _registered(values, "horizon") if planning._in_inbox({"horizon": value})],  # noqa: SLF001
        "done": done,
        "no_result": planning.completion_advisory(vault_root, asks_for_a_result, {}, {"status": done[0]}),
    }


def _standing(values: PlanningValues, status: str) -> dict[str, list[str]]:
    """What an item of a status may be, asked of the rule for each combination of values."""
    named = (sorted(planning._LIFECYCLES), _registered(values, "commitment"), _registered(values, "horizon"))  # noqa: SLF001
    allowed = set()
    for standing in product(*named):
        item = {"status": status, **dict(zip(STANDING, standing, strict=True))}
        if not planning._status_needs(values, item, {}, None):  # noqa: SLF001
            allowed.add(standing)
    parts = [sorted({standing[at] for standing in allowed}) for at in range(len(STANDING))]
    if allowed != set(product(*parts)):
        raise ValueError(f"no list for each field says what an item of status {status} may be")
    return dict(zip(STANDING, parts, strict=True))


def _file_titles(files: Iterable[collections.CollectionManifest]) -> list[str]:
    """The folded title of each plan that is kept in files, as `records_frame_state` gives them for records."""
    return sorted(vault.title_key(manifest.title) for manifest in files
                  if manifest.semantic_profile == collection_profiles.PLANNING_PROFILE.name)

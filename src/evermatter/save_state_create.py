"""What a door states of the vault with a row that makes its own collection, as `src/record/create.rs` reads it.

Each fact comes from the function or the constant that Python's own create uses. The two texts of the manifest are cut
from a draft of `automatic_collection`, so the engine holds no value of the registry.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import uuid
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import yaml

from . import (
    automatic_collection,
    envelope,
    kbdir,
    memory_refs,
    planning,
    record_formats,
    records,
    vault,
)
from . import structured_collections as collections
from .collection_profiles import PLANNING_PROFILE, RECORDS_PROFILE, CollectionProfile
from .collection_store import (
    admission,
    authority,
    capability,
    index_migrations,
    link_declarations,
    ownership,
    replica,
    runtime,
    summary,
    types,
    views,
)
from .governance import artifact_census, connector_boundary
from .vault_store import sensitivity_lineage

logger = logging.getLogger(__name__)

#: Plain words that stand in the draft where the engine puts the id and the title of the new collection.
_ID, _TITLE = "IdOfTheCollection", "TitleOfTheCollection"
#: The same, where the engine puts the stamp of a page.
_STAMP = "StampOfThePage"


def state(vault_root: Path) -> dict[str, Any] | None:
    """None where only Python can make the collection: no store that this process serves, a fence that is not enrolled,
    or a vault that cannot be read whole."""
    try:
        return _state(Path(vault_root).resolve())
    except Exception:  # noqa: BLE001 - Python makes the save then, and gives the caller its own refusal
        logger.debug("a new collection's state could not be read", exc_info=True)
        return None


def declared(vault_root: Path, call: Mapping[str, Any]) -> dict[str, Any]:
    """The parts of the state for a collection that its caller declares with a whole manifest, as
    `src/record/declared.rs` reads them. ``declared`` is None where only Python can make this collection, and ``create``
    where only Python can make any."""
    root, create = Path(vault_root).resolve(), None
    try:
        profile = RECORDS_PROFILE if call["operation"] == "records.create" else PLANNING_PROFILE
        create = _state(root, profile)
        return {"create": create, "declared": _declared(root, profile, call["arguments"])}
    except Exception:  # noqa: BLE001 - Python makes the save then, and gives the caller its own refusal
        logger.debug("a declared collection's state could not be read", exc_info=True)
        return {"create": create, "declared": None}


def _declared(root: Path, profile: CollectionProfile, given: Mapping[str, Any]) -> dict[str, Any]:
    path, text, is_scaffolded = given["manifest_path"], given["manifest_text"], given.get("scaffold") is not False
    # The engine draws the id of a manifest that names none. This one keeps its place, and is in no text of the caller.
    placeholder = str(uuid.uuid4())
    text, assigned = collections.assign_missing_id(text)
    if assigned is not None:
        text = text.replace(assigned, placeholder)
    asked, supplied = text, ()
    if profile is PLANNING_PROFILE and is_scaffolded:
        text, supplied = planning._with_core_fields(text)  # noqa: SLF001
        manifest = collections.parse_manifest_bytes(root, path, text.encode("utf-8"))
        text = planning._with_default_scaffold(text, manifest, vault_root=root)  # noqa: SLF001
    manifest = collections.parse_manifest_bytes(root, path, text.encode("utf-8"))
    _require_sound(root, manifest, profile)
    # The engine makes the tables of a collection without an index. A field that a type's rule follows has one unasked.
    if index_migrations._declared(  # noqa: SLF001
            vault.parse_frontmatter(text, strict=True)[0], types.type_for_manifest(manifest))[1]:
        raise ValueError("the rows of this collection have an index")
    if given.get("automatic"):
        automatic_collection.require_bounds(root, path, text)
    rules = sensitivity_lineage.claim_rules(root)
    stamp = f"{record_formats.VIEW_STAMP_FIELD}:\n  s: {_STAMP}\n"
    head, tail = views._manifest_view(text, {"s": _STAMP}).split(stamp)  # noqa: SLF001
    return {
        "profile": profile.name,
        "folder": kbdir.managed_join(profile.placement_layer),
        "leaf": collections.MANIFEST_FILENAME,
        "source": manifest.storage.source,
        "id_key": memory_refs.ID_FIELD,
        "text": None if text == asked else text.split(placeholder),
        "view": head.split(placeholder),
        "tail": tail,
        "pages": list(summary.page_paths(manifest)),
        "core": {name: {"type": spec["type"], "required": bool(spec.get("required"))}
                 for name, spec in planning.PLANNING_CORE_FIELDS.items()},
        "heirs": sorted([link.dotted, link.relation] for link in collections.declared_links(manifest.schema)
                        if rules.inherits(link.relation)),
        "warnings": [f"{warning['code']}: {warning['message']}"
                     for warning in (*records.ignored_recipe_warnings(manifest),
                                     *planning.core_fields_warnings(supplied))],
    }


def _require_sound(root: Path, manifest: collections.CollectionManifest, profile: CollectionProfile) -> None:
    """What `writer._prepare_create` and its caller refuse without a read of the store."""
    if manifest.semantic_profile != profile.name or manifest.view_diagnostics or manifest.sql_views:
        raise ValueError("Python refuses this manifest")
    if profile is PLANNING_PROFILE:
        planning.require_planning_profile(manifest)
    records._refuse_excluded_manifest_fields(manifest)  # noqa: SLF001
    collections.require_valid_subject(manifest)
    collections.require_valid_dated(manifest)
    collections.require_valid_follow_up(manifest)
    record_formats.validate_storage_contract(manifest)
    link_declarations.require_relations(root, manifest)
    connector_boundary.require_create(root, manifest.path)
    connector_boundary.require_create(root, manifest.storage.source)


def _state(root: Path, declaring: CollectionProfile | None = None) -> dict[str, Any] | None:
    if not _is_served(root):
        return None
    marker, proof = authority.read_marker(root), ownership.current(root)
    if marker is None or proof.marker is None:
        return None
    before, after = automatic_collection.manifest_path("*").split("*")
    connector_boundary.require_create(root, f"{before}{_TITLE}{after}")
    unreadable: list[Any] = []
    files = collections.discover_file_manifests(
        root, proof, lambda path: True, unreadable, listing=artifact_census.vault_listing(root))
    if unreadable:
        return None
    since = dt.datetime.now(dt.UTC) - automatic_collection.WINDOW
    old = {**proof.marker, "authority_epoch": authority.parse_marker(root, marker)["authority_epoch"]}
    profile = _draft()["semantic_profile"] if declaring is None else declaring.name
    of = types.type_for_profile(profile)
    return {
        "is_silent": automatic_collection.allows_automatic(envelope.active()["proactive_capture"]),
        "made": [made["at"] for made in automatic_collection._file_creates(root, since=since)[0]],  # noqa: SLF001
        "bounds": {"fields": automatic_collection.MAX_FIELDS, "creates": automatic_collection.MAX_PER_WINDOW,
                   "window_seconds": int(automatic_collection.WINDOW.total_seconds()),
                   "entries": records._MAX_ITEM_FILES},  # noqa: SLF001
        "names": {"reserved": "".join(sorted(vault._RESERVED_FILENAME_CHARS)),  # noqa: SLF001
                  "devices": sorted(vault._RESERVED_DEVICE_NAMES), "max_length": vault.SLUG_MAX_LENGTH},  # noqa: SLF001
        "path": [before, after],
        "text": _cut(automatic_collection.manifest_text(_draft())),
        "view": _cut("---\n" + vault.serialize_frontmatter(_draft()) + "\n"),
        "stamp": record_formats.VIEW_STAMP_FIELD,
        "type": {"name": of.name, "version": of.version},
        "types": [_type(name, each.version) for name, each in types.builtin_types().items()],
        "marker": {
            "path": authority.marker_path(root).relative_to(root).as_posix(), "text": marker.decode("utf-8"),
            "target": admission.target_marker(root, old, old["store_id"], [], fence=None),
            "entry": authority.marker_entry("", "", old["store_id"], profile, "", collections.SQLITE_STORAGE),
        },
        "files": [[manifest.path, manifest.storage.source] for manifest in files],
        "held": replica._HELD,  # noqa: SLF001
    }


def _is_served(root: Path) -> bool:
    """Whether a create here is a routine one (`admission.create_new`): its service keeps the store while it publishes."""
    capability.require_records_summary(root)
    server = runtime._SERVERS.get(root)  # noqa: SLF001
    if server is None or server.session is None or server.runtime is None or server.pending_create is not None:
        return False
    token = server.manager._fencing_token  # noqa: SLF001
    return (token is not None and server.runtime._admitted_token == token  # noqa: SLF001
            and server.session.fence_client.collection_store_fence().enrolled)


def _draft() -> dict[str, Any]:
    return automatic_collection._minimal_front(_TITLE, _ID, collections.SQLITE_STORAGE, (), {})  # noqa: SLF001


def _cut(text: str) -> list[str]:
    """The text before the id, up to the title, and up to the collection's own natural key and fields."""
    before, rest = text.split(_ID)
    between, rest = rest.split(_TITLE)
    after, _own = rest.split("  natural_key:")
    return [before, between, after]


def _type(name: str, version: int) -> dict[str, Any]:
    """A shipped type as `types.register_builtins` compares it with the stored one."""
    text = types.declaration_text(name)
    declaration = json.dumps(
        yaml.safe_load(text), ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return {"name": name, "version": version, "text_hash": hashlib.sha256(text.encode("utf-8")).hexdigest(),
            "declaration_hash": hashlib.sha256(declaration.encode("utf-8")).hexdigest()}

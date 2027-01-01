"""What a door states of the vault with a row that makes its own collection, as `src/record/create.rs` reads it.

Each fact comes from the function or the constant that Python's own create uses. The two texts of the manifest are cut
from a draft of `automatic_collection`, so the engine holds no value of the registry.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
from pathlib import Path
from typing import Any

from . import automatic_collection, bounded_yaml, envelope, record_formats, vault
from . import structured_collections as collections
from .collection_store import admission, authority, capability, ownership, replica, runtime, types
from .governance import artifact_census, connector_boundary

logger = logging.getLogger(__name__)

#: Plain words that stand in the draft where the engine puts the id and the title of the new collection.
_ID, _TITLE = "IdOfTheCollection", "TitleOfTheCollection"


def state(vault_root: Path, listing: artifact_census.VaultListing | None = None) -> dict[str, Any] | None:
    """None where only Python can make the collection: no store that this process serves, a fence that is not enrolled,
    or a vault that cannot be read whole."""
    try:
        return _state(Path(vault_root).resolve(), listing)
    except Exception:  # noqa: BLE001 - Python makes the save then, and gives the caller its own refusal
        logger.debug("a new collection's state could not be read", exc_info=True)
        return None


def _state(root: Path, listing: artifact_census.VaultListing | None) -> dict[str, Any] | None:
    if not _is_served(root):
        return None
    marker, proof = authority.read_marker(root), ownership.current(root)
    if marker is None or proof.marker is None:
        return None
    before, after = automatic_collection.manifest_path("*").split("*")
    connector_boundary.require_create(root, f"{before}{_TITLE}{after}")
    unreadable: list[Any] = []
    files = collections.discover_file_manifests(
        root, proof, lambda path: True, unreadable, listing=listing)
    if unreadable:
        return None
    since = dt.datetime.now(dt.UTC) - automatic_collection.WINDOW
    old = {**proof.marker, "authority_epoch": authority.parse_marker(root, marker)["authority_epoch"]}
    profile = _draft()["semantic_profile"]
    declared = types.type_for_profile(profile)
    return {
        "is_silent": automatic_collection.allows_automatic(envelope.active()["proactive_capture"]),
        "made": [made["at"] for made in automatic_collection._file_creates(root, since=since)[0]],  # noqa: SLF001
        "bounds": {"fields": automatic_collection.MAX_FIELDS, "creates": automatic_collection.MAX_PER_WINDOW,
                   "window_seconds": int(automatic_collection.WINDOW.total_seconds()),
                   "entries": record_formats._MAX_ITEM_FILES},  # noqa: SLF001
        "names": {"reserved": "".join(sorted(vault._RESERVED_FILENAME_CHARS)),  # noqa: SLF001
                  "devices": sorted(vault._RESERVED_DEVICE_NAMES), "max_length": vault.SLUG_MAX_LENGTH},  # noqa: SLF001
        "path": [before, after],
        "text": _cut(automatic_collection.manifest_text(_draft())),
        "view": _cut("---\n" + vault.serialize_frontmatter(_draft()) + "\n"),
        "stamp": record_formats.VIEW_STAMP_FIELD,
        "type": {"name": declared.name, "version": declared.version},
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
    """A shipped type. The core makes no collection in a store that holds another text of it, as a store of an earlier
    release does: `types.register_builtins` takes such a store when the contract is the same, so Python makes it."""
    text = types.declaration_text(name)
    declaration = json.dumps(
        bounded_yaml.safe_load(text), ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return {"name": name, "version": version, "text_hash": hashlib.sha256(text.encode("utf-8")).hexdigest(),
            "declaration_hash": hashlib.sha256(declaration.encode("utf-8")).hexdigest()}

"""The frame's ``state.browse``: every rule and constant that Python answers `browse_memory` by.

The read engine names, orders and counts the entries of a vault as Python does. A value here comes from the function
or the constant that Python's own answer uses. Where that code writes the value in place and has no constant for it,
the value is repeated here under a comment that names the code, and the two must change together. The engine holds no
copy of a reserved name, a layout rule or a limit; ``native/read-engine/src/browse`` names what it does with each.
"""

from __future__ import annotations

import datetime as dt
import os
import time
from pathlib import Path
from typing import Any


class _ProcessZone(dt.tzinfo):
    """The zone that `datetime.fromtimestamp` reads without a zone, as a zone that can be asked for its offsets.

    Two of them are equal while the process keeps its zone, so the offsets are found once for each.
    """

    def __init__(self) -> None:
        self._key = (os.environ.get("TZ"), time.tzname, time.timezone, time.altzone)

    def __eq__(self, other: object) -> bool:
        return isinstance(other, _ProcessZone) and self._key == other._key

    def __hash__(self) -> int:
        return hash(self._key)

    def fromutc(self, moment: dt.datetime) -> dt.datetime:
        return moment.replace(tzinfo=dt.UTC).astimezone()

    def utcoffset(self, _moment: dt.datetime | None) -> None:
        return None

    def dst(self, _moment: dt.datetime | None) -> None:
        return None

    def tzname(self, _moment: dt.datetime | None) -> None:
        return None


def _local_days() -> dict[str, Any]:
    """The offsets of the process's zone, and the Unix time that they are known to."""
    from . import read_engine_client

    today = dt.datetime.now(dt.UTC).date()
    ends = dt.datetime(today.year, today.month, today.day, tzinfo=dt.UTC) + dt.timedelta(days=2)
    return {
        "offsets": read_engine_client._zone_offsets(_ProcessZone(), today),  # noqa: SLF001
        "until": round(ends.timestamp()),
    }


def _families() -> list[dict[str, Any]]:
    """The registry of reserved names, one entry for each descriptor, in its order."""
    from . import reserved_paths

    return [
        {
            "stored": descriptor.vault_store,
            "replica": descriptor.id == reserved_paths.REPLICA_DESCRIPTOR_ID,
            "exact": list(descriptor.exact),
            "trees": list(descriptor.trees),
            "patterns": [pattern.pattern for pattern in descriptor.patterns],
            "tree_patterns": [pattern.pattern for pattern in descriptor.tree_patterns],
            "leaf_patterns": [pattern.pattern for pattern in descriptor.leaf_patterns],
            "component_patterns": [pattern.pattern for pattern in descriptor.component_tree_patterns],
        }
        for descriptor in reserved_paths.internal_state_registry()
    ]


def _owned(root: Path) -> list[dict[str, Any]] | None:
    """Each collection of the store with the paths that are its own, in the order that Python looks for an owner.

    None where Python itself cannot tell, and then the engine answers nothing.
    """
    from .cli_ops import OpError
    from .collection_store import authority, ownership

    try:
        proof = ownership.current(root)
    except OpError:
        return None
    return [
        {
            "id": entry["collection_id"],
            "admitted": entry["collection_id"] in proof.admitted,
            "regions": [[path, tree] for path, tree in authority._owned_regions(entry)],  # noqa: SLF001
        }
        for entry in proof.entries
    ]


def browse_frame_state(vault_root: str | os.PathLike[str]) -> dict[str, Any]:
    """The configuration and the constants of one `browse_memory` call, for the caller that asks now."""
    from . import commands, kbdir, list_directory, mutation_terminal, overview, privacy_log, vault
    from .collection_store import authority
    from .governance import connector_boundary, egress, policy, principal, raw_protection

    root = Path(vault_root)
    bound = kbdir.bound()
    asks = egress.release_walk_filter(root) is not None
    return {
        "layout": {
            "kind": bound.layout.value,
            "wrapper": kbdir.managed_root_rel(layout=kbdir.Layout.NESTED),
            "outside": [kbdir.IMPORT_STAGE_DIRNAME, *bound.unmanaged],
        },
        "families": _families(),
        "names": {
            "governance": policy.GOVERNANCE_DIRNAME,
            "overlay": vault.SCHEMA_OVERLAY_DIRNAME,
            # `find_corpus.is_sync_conflict_copy`.
            "conflict_copy": ".sync-conflict-",
            # `list_directory._listable`.
            "attachments": "_attachments",
            "raw": raw_protection.PREFIX,
            # `document_containers.in_payload_tree`.
            "payload": ".asice.documents",
            # `document_containers`: the key of a page whose file belongs to a container, which then decides its release.
            "claim": "container_member",
        },
        "release": {
            # RAW authority and the connector's ceiling both leave the caller everything.
            "whole": egress.unrestricted_content_access(root, principal.effective_principal()),
            # Whether the overview asks for the release of each file, as it does beside a collection in the store.
            "asks": asks,
            # No registry is bound, so each registry table is its caller's to read (`contract.raw_registry_refusal`).
            "tables_open": connector_boundary.read_requirement(root) is None,
            "pending_key": authority.PENDING_CREATE,
            # The files of a collection are counted by what the store holds, which only its owners' paths tell apart.
            "owned": _owned(root) if asks else [],
        },
        # Such a process hides further names (`privacy_log.is_reserved_hosted_vault_path`).
        "private_names": privacy_log.content_private_logging_enabled(),
        "list": {
            "default_limit": commands._BROWSE_LIST_DEFAULT_LIMIT,  # noqa: SLF001
            "max_limit": commands._BROWSE_LIST_MAX_LIMIT,  # noqa: SLF001
            "cursor_chars": list_directory._MAX_CURSOR_CHARS,  # noqa: SLF001
        },
        "days": _local_days(),
        "overview": {
            "scope_note": overview.scope_note(),
            "max_depth": overview.DEFAULT_MAX_DEPTH,
            # The default of `overview.overview`.
            "samples": 5,
            "breadth": overview.BREADTH_CAP,
            "junk": overview.JUNK_LIST_CAP,
            "top_files": overview.TOP_FILES_CAP,
            "patterns": overview.PATTERN_CAP,
            "read_cap": overview.CONTENT_READ_CAP,
            "skip_always": sorted(overview._SKIP_ALWAYS),  # noqa: SLF001
            "skip_default": sorted(overview._SKIP_DEFAULT),  # noqa: SLF001
            "conflict_tokens": list(overview._CONFLICT_TOKENS),  # noqa: SLF001
        },
        # The operations that no page of a collection's history shows (`history.PageContext._project`).
        "controls": sorted(mutation_terminal.CONTROL_OPERATIONS),
    }

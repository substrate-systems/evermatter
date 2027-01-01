"""Answer the core's write question for one plan, using the Python writers' own path checks.

A capture write needs the proposed membership of the whole batch. A restricted caller can need both the
stored text and the proposed text. Leave those decisions to Python, including aliases of capture paths.
"""

from __future__ import annotations

from contextvars import Context
from pathlib import Path
from typing import Any

from . import access, preserve, reserved_paths, save_place, writer_lease
from .collection_store import governance
from .governance import connector_boundary, egress, lifecycle, policy, principal, raw_protection
from .query_engine import sql_views


def allowed(root: Path, targets: list[dict[str, str]]) -> list[dict[str, str]]:
    """Return just the targets that this owner may write. The core needs the entire list in order."""
    who = principal.effective_principal()
    if (not raw_protection.is_owner(who) or egress.caller_restricted(root, principal=who)
            or connector_boundary.write_ceiling(root, who) is not None
            or access.unread_rules(root) is not None):
        return []
    # The request may still hold the host configuration from before this save's digest.
    if connector_boundary.snapshot(root) != Context().run(connector_boundary.snapshot, root):
        return []
    state = access.unbounded_policy_state(root)
    _, rules, blocked = state
    if blocked or rules["excluded"]:
        return []
    tombstones = lifecycle.tombstoned_paths(root)

    def admits(target: dict[str, Any]) -> bool:
        kind, path = target["kind"], target["path"]
        if not save_place._is_path(path) or "\\" in path:  # noqa: SLF001
            return False
        if kind in ("row", "collection"):
            # Summary rows use the manifest as their policy path, even on a first append. A nontrivial
            # scope can depend on the row's fields, its history and the collection's other rows.
            compiled = policy.load(root)
            if (not governance.content_available(path, None, rules, blocked, tombstones)
                    or governance.write_withheld(rules, path)
                    or connector_boundary.capture_membership(root, path, compiled) is not None
                    or not compiled.empty):
                return False
            if kind == "collection":
                connector_boundary.require_create(root, path)
            return True
        if lifecycle.is_tombstoned_in(tombstones, path) or connector_boundary.capture_namespace(root, path):
            return False
        if kind != "original" and access.writable_reason(root, path) is not None:
            return False
        match kind:
            case "folder":
                connector_boundary.require_create(root, path, directory=True)
            case "original":
                if reserved_paths.classify_logical(path).blocked:
                    return False  # A reserved name is Python's to judge.
                preserve.admit_destination(root, root / path)
                # Python also asks about a page name that a Source with a file never gets (`add.admit_source_destination`).
                if access.protects_below(root, path.rpartition("/")[0]):
                    return False
                connector_boundary.require_write(root, path, content=None)
            case "page" | "projection":
                if sql_views.on_manifest(path):
                    return False  # The statement of a saved view needs the proposed text.
                connector_boundary.require_write(root, path, content=None)
            case _:
                return False
        return True

    with access.bind_bounded_policy(root, state):
        permitted = [target for target in targets if admits(target)]
    # Only the collection producer may put a projection in a folder the store owns.
    generic = [root / target["path"] for target in permitted if target["kind"] in ("page", "original")]
    if generic:
        writer_lease.validate_active_collection_file_paths(root, generic)
    return permitted

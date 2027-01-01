"""The `list_inbound_links` Tier 2 op: find files wikilinking to a target.

Read-only. Useful before `move_file` (to know what update_wikilinks will
touch) or `delete_file` (to know what would break). Matches three forms,
the two paths also in another letter case:
- `[[<managed root>/Notes/Insights/foo]]`  (full path)
- `[[Notes/Insights/foo]]`                 (KB-stripped path)
- `[[foo]]`                                (bare basename, only when unique)
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from .vault import (
    VaultPathError,
    find_inbound_wikilinks,
    resolve_under_vault,
)

log = logging.getLogger(__name__)


@dataclass
class ListInboundLinksResult:
    target: str
    inbound: list[dict]
    count: int

    def as_dict(self) -> dict:
        return {
            "target": self.target,
            "inbound": self.inbound,
            "count": self.count,
        }


@dataclass
class ListInboundLinksError(Exception):
    code: str
    reason: str

    def as_dict(self) -> dict:
        return {"code": self.code, "reason": self.reason}


def list_inbound_links(
    vault_root: Path,
    *,
    target: str,
    visible: Callable[[str], bool] | None = None,
) -> ListInboundLinksResult:
    return list_for_target(vault_root, normalize_target(vault_root, target), visible=visible)


def list_for_target(
    vault_root: Path, target: str, *, visible: Callable[[str], bool] | None = None,
    governed: bool = False, lineage: bool = True,
) -> ListInboundLinksResult:
    """List inbound links after the caller validates and admits the normalized target.

    `lineage` reads the places that the target left, so it is off for a target that the caller may not see.
    """
    # A hub's list for a restricted caller must not refuse for a backlog of waiting pages, so it omits them.
    matches = find_inbound_wikilinks(
        vault_root, target, visible=visible, lineage=lineage, governed=governed, omit_waiting=governed,
    )
    return ListInboundLinksResult(
        target=target,
        inbound=[m.as_dict() for m in matches],
        count=len(matches),
    )


def normalize_target(vault_root: Path, target: str) -> str:
    """Validate the target spelling without looking up the sources that link to it."""
    if not target or not target.strip():
        raise ListInboundLinksError(
            code="INVALID_TARGET", reason="target is required"
        )

    # If target looks path-like, resolve it (existence not required — caller
    # may be checking "what links to this file I'm about to delete?").
    raw = str(target).strip()
    if "/" not in raw and not raw.endswith(".md"):
        return raw
    try:
        _abs, target_norm = resolve_under_vault(vault_root, raw)
    except VaultPathError as e:
        raise ListInboundLinksError(code=e.code, reason=e.reason) from e
    return target_norm

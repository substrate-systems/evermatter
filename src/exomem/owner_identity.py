"""The owner's own page: the one live page that carries the self mark.

The mark is a page field with the `identity` role (`page_fields`), and the context catalogue indexes it
(`Entry.self_mark`), so a request thread reads the owner's page from stored rows without a scan. This module
turns those rows into one answer for the owner: `identified` with the page, or `unidentified`, `ambiguous` or
`unknown`, never an empty value. It reads the catalogue as it stands and never builds, folds or schedules it, so
a bootstrap pays three small reads. A caller that something could be withheld from gets no answer at all.

`unknown` means the rows cannot say: the catalogue is off, unreadable or not built yet, a page is waiting to
be folded, or a marked page has no usable lifecycle class. It asks the agent for nothing. Two live marked pages
are `ambiguous`, and neither is the owner's page: Evermatter never picks one.
"""

from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import capabilities, context_catalogue, lifecycle_statuses, page_fields

log = logging.getLogger(__name__)

#: The closed `owner_page` states. `identified` carries one page, `ambiguous` carries every claimant.
IDENTIFIED = "identified"
UNIDENTIFIED = "unidentified"
AMBIGUOUS = "ambiguous"
UNKNOWN = "unknown"

#: An `ambiguous` report names this many claimants and counts the rest: a bad import can mark many pages, and the
#: block rides every recall. The audit finding names them all.
MAX_NAMED = 5


@dataclass(frozen=True, slots=True)
class OwnerPage:
    """One resolution: its state, and the live pages that carry the mark (one when identified, two or more when ambiguous)."""

    state: str
    pages: tuple[context_catalogue.Entry, ...] = ()

    def wire(self, vault_root: Path) -> dict[str, Any]:
        """The `owner_page` block: a short outcome the agent can repeat, then the state's own fields."""
        if self.state == IDENTIFIED:
            (page,) = self.pages
            return {"summary": f"The owner's own page is {page.title}.", "state": IDENTIFIED, **_page(page)}
        if self.state == AMBIGUOUS:
            claimants = self._claimants()
            names = ", ".join(page["title"] for page in claimants["pages"])
            if "pages_total" in claimants:
                names += f" and {claimants['pages_total'] - len(claimants['pages'])} more"
            return {
                "summary": (
                    f"Several pages claim to be the owner's own: {names}. "
                    "Ask the owner which one is theirs, then remove the mark from the others."
                ),
                "state": AMBIGUOUS,
                **claimants,
            }
        if self.state == UNIDENTIFIED:
            return {
                "summary": (
                    "No page is marked as the owner's own. Offer to mark one, "
                    "and write the mark only after the owner confirms that exact page."
                ),
                "state": UNIDENTIFIED,
                "set_with": mark_call(vault_root, "<the owner's page path>", True),
            }
        return {"summary": "The owner's own page is not loaded yet.", "state": UNKNOWN}

    def compact(self) -> dict[str, Any]:
        """The per-turn form for a recall packet: the state, and only the page or pages that it names.

        The route that sets the mark and the sentences the agent repeats stay in the bootstrap block.
        """
        if self.state == IDENTIFIED:
            (page,) = self.pages
            return {"state": IDENTIFIED, "title": page.title, **({"ref": page.ref} if page.ref else {})}
        if self.state == AMBIGUOUS:
            return {"state": AMBIGUOUS, **self._claimants()}
        return {"state": self.state}

    def _claimants(self) -> dict[str, Any]:
        """The capped list of claimant pages, with their total when the cap cut it."""
        named = self.pages[:MAX_NAMED]
        return {
            "pages": [_page(page) for page in named],
            **({"pages_total": len(self.pages)} if len(self.pages) > len(named) else {}),
        }


def _page(entry: context_catalogue.Entry) -> dict[str, Any]:
    return {"title": entry.title, "path": entry.path, **({"ref": entry.ref} if entry.ref else {})}


def mark_call(vault_root: Path, path: str, value: bool) -> str:
    """The call that sets the owner's self mark on `path`, spelled for the serving surface."""
    (field,) = sorted(page_fields.identity_fields(vault_root))
    return capabilities.active_call_text(
        "edit_memory",
        {"path": path, "why": "<why>", "operation": {"kind": "patch_frontmatter", "field": field, "value": value}},
    )


def resolve(vault_root: Path) -> OwnerPage:
    """The owner's page as the context catalogue's stored rows state it, with no side effect."""
    root = Path(vault_root)
    if context_catalogue.disabled() or len(page_fields.identity_fields(root)) != 1:
        # A vault that retired the shipped identity field has no mark to read.
        return OwnerPage(UNKNOWN)
    catalogue = context_catalogue.ContextCatalogue(root)
    try:
        if not catalogue.built():
            return OwnerPage(UNKNOWN)
        marked = catalogue.entries_by_id(catalogue.self_mark_ids())
        waiting = bool(catalogue.pending())
    except sqlite3.Error:
        log.debug("owner page unavailable: the context catalogue could not be read", exc_info=True)
        return OwnerPage(UNKNOWN)
    finally:
        catalogue.close()
    # A page waiting to be folded may carry a mark the rows do not show yet, or have lost the one they show.
    if waiting or any(entry.lifecycle_class is None for entry in marked):
        return OwnerPage(UNKNOWN)
    live = tuple(
        sorted(
            (entry for entry in marked if lifecycle_statuses.Classification(entry.lifecycle_class).live),
            key=lambda entry: entry.path,
        )
    )
    if len(live) > 1:
        return OwnerPage(AMBIGUOUS, live)
    return OwnerPage(IDENTIFIED, live) if live else OwnerPage(UNIDENTIFIED)


def block_for_caller(vault_root: Path, *, compact: bool = False) -> dict[str, Any] | None:
    """The `owner_page` block for the calling audience, or None for a caller that something could be withheld from.

    `compact` is the form a recall packet carries on every turn; the default is the bootstrap block.
    """
    from .governance import egress

    root = Path(vault_root)
    if egress.caller_restricted(root):
        return None
    resolved = resolve(root)
    return resolved.compact() if compact else resolved.wire(root)

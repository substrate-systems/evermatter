"""Resolve and report the pages that a direct save links from its own page."""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

from . import duplicates, memory_refs, page_names, request_budget, reserved_paths, transcript_links, vault
from .cli_ops import OpError
from .governance import egress
from .vault_store import read as store_read

log = logging.getLogger(__name__)
FIELD = "belongs_to"
MAX_PAGES = 8
DESCRIPTION = (
    "Pages this file belongs to, such as the person or job it is about: "
    "titles or ids from recall_context or search_memory. Counts for every file in the call. "
    "Leave out what has no page; never guess."
)
REPLY_FIELDS = ("linked_to", "not_linked")
UNSUPPORTED = "BELONGS_TO_UNSUPPORTED"
_VALUE_LIMIT = 120


def unsupported(route: str) -> OpError:
    return OpError(UNSUPPORTED, f"belongs_to is not supported yet for {route}.")


def unsupported_route(arguments: Mapping[str, object]) -> OpError | None:
    if arguments.get(FIELD) is None:
        return None
    for field, route in (
        ("upload", "uploads"),
        ("adoption", "adoption"),
        ("correction", "corrections"),
        ("archive", "archive members"),
    ):
        if arguments.get(field) is not None:
            return unsupported(route)
    return unsupported("link fetches") if arguments.get("fetch_link") else None


@dataclass(frozen=True)
class Resolution:
    pages: tuple[page_names.PageIdentity, ...]
    missed: tuple[str, ...]

    @property
    def links(self) -> tuple[str, ...]:
        return tuple(transcript_links.link_to(page.path) for page in self.pages)

    def report(self, root: Path, saved_paths: Iterable[str | None]) -> dict[str, list[str]]:
        if not (self.pages or self.missed):
            return {}
        try:
            saved = next((path for path in saved_paths if path and not duplicates.withheld(root, path)), None)
            if saved is None:
                return {}
            titles = [page.title for page in self.pages if not duplicates.withheld(root, page.path)]
            if titles and (by_view := egress.stored_values_by_view(root)) is not None:
                titles = by_view(titles)
        except (Exception, request_budget.ReadBudgetExhausted):  # noqa: BLE001 - a reply lookup cannot undo a save
            log.debug("Could not verify the saved page's links for the reply", exc_info=True)
            return {}
        result = {"linked_to": titles} if titles else {}
        if self.missed:
            link = transcript_links.link_to(saved) if not transcript_links.WIKILINK_DELIMITERS.intersection(saved) else None
            step = f"add {link} to the right page later" if link else "link the saved page by its id later"
            result["not_linked"] = [f"{reason}, so {step}." for reason in self.missed]
        return result


def _display(value: str) -> str:
    line = " ".join(value.split())
    return f"“{line[:_VALUE_LIMIT]}{'…' if len(line) > _VALUE_LIMIT else ''}”"


def resolve(root: Path, values: list[str] | None) -> Resolution:
    """Resolve each exact name in the caller's view, in call order, once per page."""
    found: dict[str, page_names.PageIdentity] = {}
    missed: list[str] = []
    if values is not None and (not isinstance(values, list) or len(values) > MAX_PAGES
                               or not all(isinstance(value, str) for value in values)):
        raise OpError("INVALID_ARGUMENT", f"Give belongs_to as a list of up to {MAX_PAGES} page names.")

    def linkable(path: str) -> bool:
        return (not transcript_links.WIKILINK_DELIMITERS.intersection(path)
                and vault.in_append_only_tree(path) is None
                # A stale title index must not count a deleted page towards ambiguity.
                and store_read.holds_file(root, path)
                and not duplicates.withheld(root, path))

    for value in values or ():
        named = value.strip()
        if named.startswith("[[") and named.endswith("]]"):
            named = named[2:-2].strip()
        shown = _display(value)
        missing = f"{shown} named no page that could take a link"
        try:
            path = page_names.resolve_page(root, named, field=FIELD, prefer=page_names.prefer_editable, admit=linkable)
            if not path.endswith(".md"):
                path += ".md"
            # An unresolved name comes back as a path. Read the actual Markdown from the file or the store.
            if not linkable(path):
                missed.append(missing)
                continue
            raw = reserved_paths.read_generic_bytes(root, path).data
            identity = page_names.identity_from_bytes(root, path, raw)
            if identity is None:
                missed.append(missing)
            else:
                found.setdefault(path, identity)
        except page_names.AmbiguousTitle as error:
            candidates = ", ".join(
                f"{_display(row['title'])} ({row['id']})" for row in error.details.get("candidates", [])
            )
            missed.append(f"{shown} matched several pages ({candidates})" if candidates else missing)
        except page_names.PageTitlesWarming:
            missed.append(f"{shown} could not be checked while page titles load")
        except page_names.PageLookupDeadline:
            missed.append(f"{shown} could not be checked in time")
        except (FileNotFoundError, IsADirectoryError, reserved_paths.ReservedPathLeafError, OpError):
            missed.append(missing)
        except ValueError as error:
            if isinstance(error.__cause__, memory_refs.ReferenceError) or reserved_paths.classify_logical(named).blocked:
                missed.append(missing)
            else:
                missed.append(f"{shown} could not be checked")
        except (Exception, request_budget.ReadBudgetExhausted):  # noqa: BLE001 - the save survives lookup faults
            log.debug("Could not check a page named in belongs_to", exc_info=True)
            missed.append(f"{shown} could not be checked")
    return Resolution(tuple(found.values()), tuple(missed))

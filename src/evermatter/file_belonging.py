"""Resolve and report the pages that a save links from its own page."""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from . import (
    duplicates,
    memory_refs,
    page_names,
    request_budget,
    reserved_paths,
    transcript_links,
    vault,
)
from .cli_ops import OpError
from .governance import egress
from .kbdir import managed_join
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
_VALUE_LIMIT = 120
#: The longest name that is looked up: the bound of a page path. A longer value names no page.
_NAME_LIMIT = 1024


def archive_refusal(arguments: Mapping[str, object]) -> OpError | None:
    if arguments.get(FIELD) is not None and arguments.get("archive") == "members":
        return OpError(
            "INVALID_PRESERVE", "Archive members have no shared page. Remove belongs_to or keep the archive whole."
        )
    return None


@dataclass(frozen=True)
class Resolution:
    pages: tuple[page_names.PageIdentity, ...]
    missed: tuple[str, ...]
    bindings: dict[str, str | list[str]]
    #: The caller's words for each page, as the reply shows them.
    shown: tuple[str, ...] = ()

    def rechecked(self, root: Path) -> Resolution:
        """This resolution inside the write hold, when the names were looked up before it.

        A page that was removed or hidden since then links nothing. This reads each page's own state and no
        title index, so it never waits for one.
        """
        kept: list[int] = []
        missed = list(self.missed)
        for index, page in enumerate(self.pages):
            shown = self.shown[index] if index < len(self.shown) else _display(page.path)
            try:
                if _linkable(root, page.path):
                    kept.append(index)
                else:
                    missed.append(_missing(shown))
            except (Exception, request_budget.ReadBudgetExhausted):  # noqa: BLE001 - the save survives lookup faults
                log.debug("Could not check a page named in belongs_to again", exc_info=True)
                missed.append(f"{shown} could not be checked")
        if len(kept) == len(self.pages):
            return self
        return replace(
            self, pages=tuple(self.pages[index] for index in kept), missed=tuple(missed),
            shown=tuple(self.shown[index] for index in kept if index < len(self.shown)),
        )

    def for_write(self, requested: list[str] | None) -> tuple[str, ...] | None:
        # Only an explicit empty list clears a correction. A failed lookup carries the old links.
        return self.links if self.pages or requested == [] else None

    @property
    def links(self) -> tuple[str, ...]:
        return tuple(transcript_links.link_to(page.path) for page in self.pages)

    def report_adoption(self, root: Path, result: dict) -> dict:
        def pages(outcome: str) -> list[str]:
            return [row["adoption"]["page_path"] for row in result["files"]
                    if row.get("adoption") and row.get("outcome") == outcome]

        result.update(self.report(root, pages("stored"), held_paths=pages("replayed")))
        return result

    def report(
        self, root: Path, saved_paths: Iterable[str | None], *, held_paths: Iterable[str | None] = (),
    ) -> dict[str, list[str]]:
        """What the reply says of the links: the linked titles of a page that this call wrote, and one sentence for
        each name that linked nothing. A page that held the file or text already (`held_paths`) took no link, so
        a repeat gets the sentences alone, with that page as the one to link later."""
        if not (self.pages or self.missed):
            return {}
        try:
            wrote = next((path for path in saved_paths if path and not duplicates.withheld(root, path)), None)
            saved = wrote or next((path for path in held_paths if path and not duplicates.withheld(root, path)), None)
            if saved is None:
                return {}
            titles = [page.title for page in self.pages if wrote and not duplicates.withheld(root, page.path)]
            if titles and (by_view := egress.stored_values_by_view(root)) is not None:
                titles = by_view(titles)
        except (Exception, request_budget.ReadBudgetExhausted):  # noqa: BLE001 - a reply lookup cannot undo a save
            log.debug("Could not verify the saved page's links for the reply", exc_info=True)
            return {}
        result = {"linked_to": titles} if titles else {}
        if self.missed:
            link = transcript_links.link_to(saved) if transcript_links.reads_back(saved) else None
            step = f"add {link} to the right page later" if link else "link the saved page by its id later"
            result["not_linked"] = [f"{reason}, so {step}." for reason in self.missed]
        return result


def _display(value: str) -> str:
    line = " ".join(value.split())
    return f"“{line[:_VALUE_LIMIT]}{'…' if len(line) > _VALUE_LIMIT else ''}”"


def _bound_words(entry: object) -> tuple[str, str | None] | None:
    """The caller's words that a ticket bound, and the page's title then when the ticket bound a path."""
    if isinstance(entry, str):
        return entry, None
    if isinstance(entry, list | tuple) and len(entry) == 2 and all(isinstance(part, str) for part in entry):
        return entry[0], entry[1]
    return None


def _missing(shown: str) -> str:
    return f"{shown} named no page that could take a link"


def _linkable(root: Path, path: str) -> bool:
    # A link that no read shows as this page is no link: the reply then has the words for a missing page.
    return (transcript_links.reads_back(path)
            and vault.in_append_only_tree(path) is None
            # A stale title index must not count a deleted page towards ambiguity.
            and store_read.holds_file(root, path)
            and not duplicates.withheld(root, path))


def _title_index(root: Path) -> Callable[[], Any]:
    """One answer of the title index for all names of a call.

    A name by path or id never asks for it. The first title does, and an index that still loads gives every
    later title of the call the same answer without another wait: a text save holds the write boundary
    meanwhile, and every other save waits for that hold.
    """
    answer: list[Any] = []

    def titles() -> Any:
        if not answer:
            try:
                answer.append(page_names.title_index(root))
            except (page_names.PageTitlesWarming, page_names.PageLookupDeadline) as error:
                answer.append(error)
        if isinstance(answer[0], Exception):
            raise answer[0]
        return answer[0]

    return titles


def resolve(root: Path, values: list[str] | dict[str, str] | None, *, ticket: bool = False) -> Resolution:
    """Resolve each exact name in the caller's view, in call order, once per page."""
    found: dict[str, page_names.PageIdentity] = {}
    missed: list[str] = []
    bindings: dict[str, str | list[str]] = {}
    # Bound refs and stored paths have already been chosen. Only a new list can name pages by title.
    bound = isinstance(values, dict) and not ticket

    if values is not None and (
        not (bound or isinstance(values, list))
        or len(values) > MAX_PAGES
        or not all(isinstance(value, str) for value in values)
        or (bound and not all(_bound_words(entry) for entry in values.values()))
    ):
        raise OpError("INVALID_ARGUMENT", f"Give belongs_to as a list of up to {MAX_PAGES} page names.")

    def linkable(path: str) -> bool:
        return _linkable(root, path)

    titles = _title_index(root)
    words: dict[str, str] = {}

    for value in values or ():
        named = value.strip()
        if named.startswith("[[") and named.endswith("]]"):
            named = named[2:-2].strip()
        # A page without a stored id is bound by its path, with the title that it had at the ticket.
        said, titled = _bound_words(values[value]) if bound else (value, None)
        shown = _display(said)
        missing = _missing(shown)
        if len(named) > _NAME_LIMIT:
            missed.append(f"{shown} is too long to name a page (over {_NAME_LIMIT} characters)")
            continue
        try:
            # A path stays literal, even if another page has that title.
            if bound and not memory_refs.names_reference(named):
                path = named
            else:
                path = page_names.resolve_page(
                    root, named, field=FIELD, prefer=page_names.prefer_editable, admit=linkable, resolver_for=titles,
                )
            if not path.endswith(".md"):
                path += ".md"
            # An unresolved name comes back as a path. Read the actual Markdown from the file or the store.
            if not linkable(path):
                missed.append(missing)
                continue
            raw = reserved_paths.read_generic_bytes(root, path).data
            identity = page_names.identity_from_bytes(root, path, raw)
            if identity is None or titled is not None and vault.title_key(identity.title) != vault.title_key(titled):
                # No page, or another page at the bound path: the one that was named is gone.
                missed.append(missing)
            else:
                if ticket:
                    ref = memory_refs.ref_from_markdown(raw.decode("utf-8"))
                    bindings.setdefault(ref or path, value if ref else [value, identity.title])
                found.setdefault(path, identity)
                words.setdefault(path, shown)
        except page_names.AmbiguousTitle as error:
            if bound:
                missed.append(missing)
                continue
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
    return Resolution(tuple(found.values()), tuple(missed), bindings, tuple(words[path] for path in found))


def prepare_upload(root: Path, *, command: str, values: list[str] | None, arguments: dict, **upload) -> dict:
    """Bind the names that resolved. The upload receipt may repeat only the sender's words for a miss."""
    from . import upload_handoff

    links = resolve(root, values, ticket=True)
    if links.bindings or values == []:
        arguments[FIELD] = links.bindings or []
    reply = upload_handoff.prepare_upload(root, save={"command": command, "arguments": arguments}, **upload)
    if links.missed:
        reply["not_linked"] = [
            f"{reason}, so link the saved file on the right page after sending it." for reason in links.missed
        ]
    return reply


def differences(root: Path, requested: Sequence[str] | None, fields: Mapping[str, object]) -> list[dict[str, str]]:
    """Compare by page. A stored pointer is never itself evidence of permission to name the target."""
    if not requested:
        return []
    held = transcript_links.links_in(fields.get(FIELD))[:MAX_PAGES]
    with egress.decide_without_receipt(root):
        visible = resolve(root, {_stored_path(root, link): link for link in held}).links
    if set(requested).issubset(visible):
        return []
    # True for an empty field, for a hidden page and for a link that names no page by its path.
    return [{"field": FIELD, "provided": ", ".join(requested), "kept": ", ".join(visible) or _NO_PAGE_TO_NAME}]


_NO_PAGE_TO_NAME = "no page that this reply can name"


def _stored_path(root: Path, link: str) -> str:
    """The vault path that a stored link names: as written, or under the managed folder when only that page exists."""
    target = link.strip()
    if target.startswith("[[") and target.endswith("]]"):
        target = target[2:-2].strip()
    inside = managed_join(target)
    if inside != target and not store_read.holds_file(root, f"{target}.md") and store_read.holds_file(root, f"{inside}.md"):
        return inside
    return target

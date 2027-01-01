"""Pointers from a note to the pictures its prose links, decided for one reader.

A search that finds a note shows the photos the note embeds without a second call, and a read of the
note shows them the same way (`for_note`). Each pointer names the picture's page, its label and its
file. Pointers are per reader: they are built on the copies the release step keeps, after the shared
cache, and each passes the reader's release check on its own (`egress.pointer_release`), so a
withheld picture is left out and nothing else on the hit or the page changes.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, NamedTuple

from . import read_door

log = logging.getLogger(__name__)


class Budget(NamedTuple):
    """What one surface spends on pictures: pointers kept, and the links of a body that it resolves."""

    pointers: int
    links: int


#: A result page shares its pointers among its note hits in rank order. Under a policy each pointer
#: costs a full release decision, and every one costs the agent context, so the bound holds everywhere.
#: A pointer more is a page read, so a hit shows few and says that the page has the others; its links cost a lookup each.
SEARCH_BUDGET = Budget(pointers=3, links=200)
#: A read is of the one note the caller asked for, and each pointer is small.
READ_BUDGET = Budget(pointers=12, links=200)

#: What a hit says when its page links more than the search showed or looked at. It gives no number, because a picture that
#: was not decided can be one that the reader may not see.
MORE = "This page can link more pictures than a search shows. Read the page to see them."
#: What a read says when it could not tell which pictures a note links, so the agent does not take none for known.
NOT_READY = (
    "linked pictures were not all checked because the index is not ready, so this list may be short or empty; "
    "read this page again shortly"
)
#: What a read says when a check failed or the page catalogue is switched off: no later read cures it, so it advises none.
FAILED = "linked pictures could not be checked, so this list may be short or empty"
TOO_MANY_LINKS = f"this page links more than {READ_BUDGET.links} pages, and the pictures past the first {READ_BUDGET.links} links were not checked"


class Pointed(NamedTuple):
    """What one group of linked pages kept: the released pointers, whether the budget cut its pictures,
    why the pointers may be short (None when nothing is in doubt), and how many links name several pages
    the reader may see, at least one of them a picture, and so point at none."""

    pictures: list[dict[str, str]]
    truncated: bool
    unchecked: str | None
    ambiguous: int


class Resolved(NamedTuple):
    """The pages a body's links name for one reader: the vault paths of the unambiguous ones, and for
    each link that names several pages, those pages. A replaced page is left out of both."""

    paths: list[str]
    ambiguous: list[tuple[str, ...]]


def attach(vault_root: Path, hits: Sequence[Any], *, purpose: str | None = None) -> None:
    """Set `pictures` on each note hit whose released prose links stored pictures this reader may receive.

    Optional enrichment: a resolver or catalogue that is not ready leaves every hit without pointers.
    """
    from . import find_corpus
    from .find_types import Hit
    from .governance import egress

    root = Path(vault_root)
    linking: list[tuple[Hit, str, list[str]]] = []
    for hit in hits:
        if not isinstance(hit, Hit) or hit.media_type is not None or hit.dataset_value:
            continue
        if not egress.releases_body(getattr(hit, "decision", None)):
            # The links come from the whole body. A reader given less, an excerpt or a stripped page,
            # gets no links from `read_page(links=true)` either, so the hit carries no pointers.
            continue
        page = find_corpus.CACHE.resident(root, hit.path, hit.snapshot_hash) or find_corpus.CACHE.get(root / hit.path, root)
        if page is None or (hit.snapshot_hash and page.snapshot_hash != hit.snapshot_hash):
            continue
        links, cut = _released_links(root, page.body, page.rel_path, SEARCH_BUDGET)
        if cut:
            hit.pictures_note = MORE
        if links:
            linking.append((hit, page.rel_path, links))
    if not linking:
        return
    from . import find

    visible = egress.reader_view(root, purpose=purpose)
    resolver = find.borrow_query_resolver(root, visible)
    if resolver is None:
        return
    resolved_by_hit = [
        (hit, resolved)
        for hit, owner, links in linking
        if (resolved := _resolved(root, owner, links, resolver=resolver, visible=visible)).paths
    ]
    kept = _released(
        root, [resolved for _hit, resolved in resolved_by_hit], purpose=purpose, budget=SEARCH_BUDGET, diagnose=False,
    )
    for (hit, _resolved_links), found in zip(resolved_by_hit, kept, strict=True):
        hit.pictures = found.pictures or None
        hit.pictures_truncated = found.truncated
        if found.truncated:
            hit.pictures_note = MORE


def for_note(vault_root: Path, note: str, body: str, *, purpose: str | None = None) -> Pointed:
    """The pointers of the pictures a note's `body` links for this reader, and what is in doubt about them.

    A reader who does not receive the whole note gets an empty answer: the links come from the whole body.
    `purpose` is the one the request declared: the whole-note decision is taken under it, as the read's own is.
    """
    from . import find
    from .governance import egress, principal

    root = Path(vault_root)

    def whole() -> bool:
        with principal.declared_purpose_scope(purpose):
            return note in egress.full_release_among(root, [note], require_unstripped=True)

    try:
        links, cut = _released_links(root, body, note, READ_BUDGET)
    except Exception:
        # The caller tells a failure as "could not be checked"; a reader without the whole note learns nothing of its links.
        if whole():
            raise
        log.debug("links of a note this reader does not receive whole could not be read", exc_info=True)
        return Pointed([], False, None, 0)
    if not links and not cut:
        return Pointed([], False, None, 0)  # nothing is linked, so no release decision is owed
    if not whole():
        return Pointed([], False, None, 0)
    pointed = Pointed([], False, None, 0)
    if links:
        visible = egress.reader_view(root, purpose=purpose)
        resolver = find.borrow_page_titles(root, visible)
        if resolver is None:
            read_door.left_to_record(read_door.COLD_TITLES)
            pointed = Pointed([], False, NOT_READY, 0)
        else:
            resolved = _resolved(root, note, links, resolver=resolver, visible=visible)
            pointed = _released(root, [resolved], purpose=purpose, budget=READ_BUDGET, diagnose=True)[0]
    # Every cause that holds is told, the lasting one first: a note past the link budget stays short on every read.
    reasons = [reason for reason in (TOO_MANY_LINKS if cut else None, pointed.unchecked) if reason]
    return pointed._replace(unchecked="; ".join(reasons) or None)


def _released(
    root: Path, groups: Sequence[Resolved], *, purpose: str | None, budget: Budget, diagnose: bool,
) -> list[Pointed]:
    """The pointers each group of resolved pages keeps, one budget shared in order, and what is in doubt.

    The page cache's memory and one catalogue lookup tell which linked pages are pictures. Each of those is read
    from its current bytes (`CACHE.get`) until the slots run out, and the release check re-reads a governed page
    against that pin. `diagnose` is
    for the surface that tells its reader what is in doubt: it also looks up the pages that ambiguous links
    name and checks each page the catalogue lacks, and a surface that does not asks for none of that.
    """
    from . import find_corpus, lexstore, picture_terms
    from .governance import egress

    named = list(dict.fromkeys(path for group in groups for path in (_named(group) if diagnose else group.paths)))
    if not named:
        return [Pointed([], False, None, 0) for _ in groups]
    held = {path: page for path in named if (page := find_corpus.CACHE.resident(root, path)) is not None}
    unheld = [path for path in named if path not in held]
    # One catalogue lookup for the whole result, for the linked pages the cache does not hold.
    file_types = lexstore.page_file_types(root, unheld) if unheld else {}
    releasable: Callable[[str, str | None], bool] | None = None  # built at the first picture, so a note that links none pays no policy read
    slots = budget.pointers
    out: list[Pointed] = []
    for group in groups:
        pointers: list[dict[str, str]] = []
        truncated = False
        for index, path in enumerate(group.paths):
            if slots == 0:
                # The agent learns that these pages hold more pictures than it was shown.
                truncated = any(_candidate(rest, held, file_types) for rest in group.paths[index:])
                break
            if not _candidate(path, held, file_types):
                continue
            # The file-checked read, never the memory copy: a page edited outside Evermatter is read as it is now,
            # so its pin matches its bytes and the release check below can pass. Only links the cache or the
            # catalogue marks as pictures are read, and the reads stop when the slots run out.
            picture = find_corpus.CACHE.get(root / path, root)
            if picture is None or not picture_terms.is_picture(picture.frontmatter) or not picture.media_file:
                continue
            # A refused picture spends its slot too: the slot bounds the decisions, not the pointers kept.
            slots -= 1
            if releasable is None:
                releasable = egress.pointer_release(root, purpose=purpose)
            if not releasable(path, picture.snapshot_hash):
                continue
            pointer = {"path": path, "media_type": picture_terms.PICTURE_KIND, "media_file": picture.media_file}
            if label := picture.picture_label:
                pointer["label"] = label
            pointers.append(pointer)
        unchecked, ambiguous = _in_doubt(root, group, held, file_types) if diagnose else (None, 0)
        out.append(Pointed(pointers, truncated, unchecked, ambiguous))
    return out


def _named(group: Resolved) -> list[str]:
    """Every page a group's links name, the pages that an ambiguous link names included."""
    return [*group.paths, *(name for names in group.ambiguous for name in names)]


def _in_doubt(root: Path, group: Resolved, held: dict[str, Any], file_types: dict[str, str]) -> tuple[str | None, int]:
    """Why a group's pointers may be short (None when nothing is in doubt), and how many of its links name several
    pages the reader may see, at least one of them a picture."""
    from . import lexstore

    # A catalogue row that is owed and missing leaves the page's kind unknown. Pages the catalogue
    # never holds (a suppressed Record, a reserved directory) are known not to be pictures.
    unknown = any(
        path not in held and path not in file_types and lexstore.owes_custody_row(root, path) for path in _named(group)
    )
    ambiguous = sum(1 for names in group.ambiguous if any(_candidate(name, held, file_types) for name in names))
    # Only a configuration change brings back a switched-off catalogue, so then the read advises no retry.
    cause = NOT_READY if lexstore.page_catalogue_kept() else FAILED
    return (cause if unknown else None), ambiguous


def _candidate(path: str, held: dict[str, Any], file_types: dict[str, str]) -> bool:
    """Whether a resolved link may name a picture, from the page cache or the catalogue alone."""
    from . import picture_terms

    page = held.get(path)
    if page is not None:
        return picture_terms.is_picture(page.frontmatter)
    return file_types.get(path) == picture_terms.PICTURE_KIND


def _released_links(root: Path, body: str, owner: str, budget: Budget) -> tuple[list[str], bool]:
    """The link targets of a note's body as `link_summary` reads it for this caller, at most `budget.links`,
    and whether the body links more."""
    from . import link_summary
    from .governance import egress

    prose = egress.prose_for_caller(root, body, owner_path=owner)
    targets = link_summary.outbound_link_targets(prose)
    return [target for target in targets[: budget.links] if not target.endswith("/")], len(targets) > budget.links


def _resolved(root: Path, owner: str, links: list[str], *, resolver: Any, visible: Any) -> Resolved:
    """The pages `links` name, resolved over the reader's view; a link that names several pages is listed apart."""
    from . import source_corrections
    from .vault import AmbiguousWikilinkError, normalize_wikilink

    replaced = source_corrections.silence(root)
    paths: list[str] = []
    ambiguous: list[tuple[str, ...]] = []
    for target in links:
        try:
            # Strict, so an ambiguous name raises its own error, which a warning's wording could not tell apart.
            canonical, _warning = normalize_wikilink(target, root, resolver=resolver, strict=True, visible=visible)
        except AmbiguousWikilinkError as error:
            if names := tuple(name for name in error.candidates if not replaced.covers(name)):
                ambiguous.append(names)
            continue
        except Exception:  # noqa: BLE001 - a link no page carries, or a malformed one, points at nothing; the page stands
            continue
        rel = canonical.split("#", 1)[0].strip()
        if not rel:
            continue
        path = rel if rel.endswith(".md") else rel + ".md"
        if path != owner and path not in paths and not replaced.covers(path):
            paths.append(path)
    return Resolved(paths, ambiguous)

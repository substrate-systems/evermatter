"""Pointers from a note to the pictures its prose links, decided for one reader.

A search that finds a note shows the photos the note embeds without a second call, and a read of the
note shows them the same way (`for_note`). Each pointer names the picture's page, its label and its
file. Pointers are per reader: they are built on the copies the release step keeps, after the shared
cache, and each passes the reader's release check on its own (`egress.pointer_release`), so a
withheld picture is left out and nothing else on the hit or the page changes.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, NamedTuple

#: Pictures pointed at from one result page, shared by its note hits in rank order. Under a policy each
#: costs a full release decision, and every pointer costs the agent context, so the bound holds everywhere.
MAX_POINTERS = 3
#: Links of one note's body that are resolved: a long index note costs no more than this.
MAX_TARGETS = 20
#: What a read says when it could not tell which pictures a note links, so the agent does not take none for known.
UNCHECKED = (
    "linked pictures were not checked because the index is not ready, so this list may be short or empty; "
    "read this page again shortly"
)


class Pointed(NamedTuple):
    """What one group of linked pages kept: the released pointers, whether the budget cut its pictures,
    and whether a linked page could not be told from a picture, so the pointers may be short."""

    pictures: list[dict[str, str]]
    truncated: bool
    unchecked: bool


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
        if links := _released_links(root, page.body, page.rel_path):
            linking.append((hit, page.rel_path, links))
    if not linking:
        return
    from . import find

    visible = egress.reader_view(root, purpose=purpose)
    resolver = find.borrow_query_resolver(root, visible)
    if resolver is None:
        return
    targets_by_hit = [
        (hit, targets)
        for hit, owner, links in linking
        if (targets := _resolved(root, owner, links, resolver=resolver, visible=visible))
    ]
    kept = _released(root, [targets for _hit, targets in targets_by_hit], purpose=purpose)
    for (hit, _targets), found in zip(targets_by_hit, kept, strict=True):
        hit.pictures = found.pictures or None
        hit.pictures_truncated = found.truncated


def for_note(vault_root: Path, note: str, body: str, *, purpose: str | None = None) -> Pointed | None:
    """The pointers of the pictures a note's `body` links for this reader, or None when there is nothing to say.

    None: the reader does not receive the whole note, or the note links no page. `unchecked` is set when the
    links could not be resolved (no resident resolver) or a linked page could not be told from a picture.
    `purpose` is the one the request declared: the whole-note decision is taken under it, as the read's own is.
    """
    from . import find
    from .governance import egress, principal

    root = Path(vault_root)
    with principal.declared_purpose_scope(purpose):
        # The links come from the whole body, so a note the reader receives only in part points at nothing.
        if note not in egress.full_release_among(root, [note], require_unstripped=True):
            return None
    if not (links := _released_links(root, body, note)):
        return None
    visible = egress.reader_view(root, purpose=purpose)
    resolver = find.borrow_query_resolver(root, visible)
    if resolver is None:
        return Pointed([], False, True)
    if not (targets := _resolved(root, note, links, resolver=resolver, visible=visible)):
        return None
    return _released(root, [targets], purpose=purpose)[0]


def _released(root: Path, groups: Sequence[Sequence[str]], *, purpose: str | None) -> list[Pointed]:
    """The pointers each group of resolved pages keeps, one budget shared in order, and what it cut.

    Pages come from the page cache's memory where it holds them, and one catalogue lookup serves the rest;
    a held row needs no read, and the release check re-reads a governed page against its pin.
    """
    from . import find_corpus, lexstore, picture_terms
    from .governance import egress

    if not any(groups):
        return [Pointed([], False, False) for _ in groups]
    held = {
        path: page
        for targets in groups for path in targets
        if (page := find_corpus.CACHE.resident(root, path)) is not None
    }
    unheld = [path for targets in groups for path in targets if path not in held]
    # One catalogue lookup for the whole result, for the linked pages the cache does not hold.
    file_types = lexstore.page_file_types(root, unheld) if unheld else {}
    releasable: Callable[[str, str | None], bool] | None = None  # built at the first picture, so a note that links none pays no policy read
    budget = MAX_POINTERS
    out: list[Pointed] = []
    for targets in groups:
        pointers: list[dict[str, str]] = []
        truncated = False
        for index, path in enumerate(targets):
            if budget == 0:
                # The agent learns that these pages hold more pictures than it was shown.
                truncated = any(_candidate(rest, held, file_types) for rest in targets[index:])
                break
            if not _candidate(path, held, file_types):
                continue
            picture = held.get(path) or find_corpus.CACHE.get(root / path, root)
            if picture is None or not picture_terms.is_picture(picture.frontmatter) or not picture.media_file:
                continue
            # A refused picture spends its slot too: the slot bounds the decisions, not the pointers kept.
            budget -= 1
            if releasable is None:
                releasable = egress.pointer_release(root, purpose=purpose)
            if not releasable(path, picture.snapshot_hash):
                continue
            pointer = {"path": path, "media_type": picture_terms.PICTURE_KIND, "media_file": picture.media_file}
            if label := picture.picture_label:
                pointer["label"] = label
            pointers.append(pointer)
        # A page with neither a held row nor a catalogue row is of unknown kind: no row is not "not a picture".
        unchecked = any(path not in held and path not in file_types for path in targets)
        out.append(Pointed(pointers, truncated, unchecked))
    return out


def _candidate(path: str, held: dict[str, Any], file_types: dict[str, str]) -> bool:
    """Whether a resolved link may name a picture, from the page cache or the catalogue alone."""
    from . import picture_terms

    page = held.get(path)
    if page is not None:
        return picture_terms.is_picture(page.frontmatter)
    return file_types.get(path) == picture_terms.PICTURE_KIND


def _released_links(root: Path, body: str, owner: str) -> list[str]:
    """The link targets of a note's body as `link_summary` reads it for this caller, at most `MAX_TARGETS`."""
    from . import link_summary
    from .governance import egress

    prose = egress.prose_for_caller(root, body, owner_path=owner)
    return [target for target in link_summary.outbound_link_targets(prose)[:MAX_TARGETS] if not target.endswith("/")]


def _resolved(root: Path, owner: str, links: list[str], *, resolver: Any, visible: Any) -> list[str]:
    """The vault paths of the pages `links` name, resolved over the reader's view."""
    from .vault import normalize_wikilink

    out: list[str] = []
    for target in links:
        try:
            canonical, warning = normalize_wikilink(target, root, resolver=resolver, strict=False, visible=visible)
        except Exception:  # noqa: BLE001 - a malformed link points at nothing; the hit stands
            continue
        if warning:
            continue
        rel = canonical.split("#", 1)[0].strip()
        if not rel:
            continue
        path = rel if rel.endswith(".md") else rel + ".md"
        if path != owner and path not in out:
            out.append(path)
    return out

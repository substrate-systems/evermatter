"""Pointers from a note hit to the pictures its prose links, decided for one reader.

A search that finds a note shows the photos the note embeds without a second call. Each pointer
names the picture's page, its label and its file. Pointers are per reader: they are built on the
copies the release step keeps, after the shared cache, and each passes the
reader's release check on its own (`egress.pointer_release`), so a withheld picture is left out and
nothing else on the hit changes.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

#: Pictures pointed at from one result page, shared by its note hits in rank order. Under a policy each
#: costs a full release decision, and every pointer costs the agent context, so the bound holds everywhere.
MAX_POINTERS = 3
#: Links of one note's body that are resolved: a long index note costs no more than this.
MAX_TARGETS = 20


def attach(vault_root: Path, hits: Sequence[Any], *, purpose: str | None = None) -> None:
    """Set `pictures` on each note hit whose released prose links stored pictures this reader may receive.

    Optional enrichment: a resolver or catalogue that is not ready leaves every hit without pointers.
    Pages come from the page cache's memory where it holds them; a held row needs no read, and the
    release check re-reads a governed page against its pin.
    """
    from . import find_corpus, picture_terms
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
        if links := _released_links(root, page):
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
    held = {
        path: page
        for _hit, targets in targets_by_hit for path in targets
        if (page := find_corpus.CACHE.resident(root, path)) is not None
    }
    unheld = [path for _hit, targets in targets_by_hit for path in targets if path not in held]
    from . import lexstore

    # One catalogue lookup for the whole result page, for the linked pages the cache does not hold.
    file_types = lexstore.page_file_types(root, unheld) if unheld else {}
    releasable = egress.pointer_release(root, purpose=purpose)
    budget = MAX_POINTERS
    for hit, targets in targets_by_hit:
        pointers: list[dict[str, str]] = []
        for index, path in enumerate(targets):
            if budget == 0:
                # The agent learns that this note links more pictures than it was shown.
                hit.pictures_truncated = any(_candidate(rest, held, file_types) for rest in targets[index:])
                break
            if not _candidate(path, held, file_types):
                continue
            picture = held.get(path) or find_corpus.CACHE.get(root / path, root)
            if picture is None or not picture_terms.is_picture(picture.frontmatter) or not picture.media_file:
                continue
            # A refused picture spends its slot too: the slot bounds the decisions, not the pointers kept.
            budget -= 1
            if not releasable(path, picture.snapshot_hash):
                continue
            pointer = {"path": path, "media_type": picture_terms.PICTURE_KIND, "media_file": picture.media_file}
            if label := picture.picture_label:
                pointer["label"] = label
            pointers.append(pointer)
        hit.pictures = pointers or None


def _candidate(path: str, held: dict[str, Any], file_types: dict[str, str]) -> bool:
    """Whether a resolved link may name a picture, from the page cache or the catalogue alone."""
    from . import picture_terms

    page = held.get(path)
    if page is not None:
        return picture_terms.is_picture(page.frontmatter)
    return file_types.get(path) == picture_terms.PICTURE_KIND


def _released_links(root: Path, page: Any) -> list[str]:
    """The link targets of the note's body as `link_summary` reads it for this caller, at most `MAX_TARGETS`."""
    from . import link_summary
    from .governance import egress

    prose = egress.prose_for_caller(root, page.body, owner_path=page.rel_path)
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

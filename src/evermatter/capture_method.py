"""A Records collection's declared capture method: the one vault page that says how to capture into it.

The manifest keeps the author's reference (`capture.method`). This resolves it, for the caller asking, to a
page that caller may read. A reference that names nothing and a page the caller may not read both resolve to
nothing, and nothing here tells the two apart, so no answer shows that a withheld page exists. A skill page whose
status switches it off resolves to nothing too, and `resolution` tells a caller who may read the page why. A resolution
is advisory: routing never depends on it, so a failure is an omitted pointer, never an error.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import find_corpus, get_page, memory_refs, page_names, reserved_paths, vault, vault_skills
from .governance import egress

# The compact write terminal validates what this module produces, so it owns the bounds: a method that
# met them here is never the reason the terminal drops the whole advisory.
from .mutation_terminal import _MAX_ROUTING_COLLECTION_CHARS as REF_MAX_CHARS
from .mutation_terminal import _MAX_ROUTING_TITLE_CHARS as TITLE_MAX_CHARS
from .vault_store import read

log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class CaptureMethod:
    """The page a collection's `capture.method` names, as the caller asking may read it.

    `ref` is the page's memory ref, which survives a move or a rename; a page that holds no id is named by
    its path.
    """

    path: str
    ref: str
    title: str


@dataclass(frozen=True, slots=True)
class Resolution:
    """What a reference resolves to for one caller.

    `switched_off` is true only for a skill page that the caller may read, so it never tells a withheld page from a
    missing one: both leave `method` and `switched_off` empty.
    """

    method: CaptureMethod | None
    switched_off: bool = False


def locate(
    vault_root: Path, reference: str, *, resolver_for: Callable[[], Any | None] | None = None
) -> str | None:
    """The vault path of the page `reference` names, or None; it decides nothing about who may read it.

    Only the page's release decision for the caller asking admits it to anyone, so a caller of this
    function owns that decision. A path or a memory ref needs no resolver. A title or a stem needs the
    broad resolver, which `resolver_for` supplies (see `page_names.resolve_page`); a read on a request
    path passes a lookup that never builds it, and a title it cannot resolve names nothing.
    """
    root = Path(vault_root)
    try:
        page, _anchor = vault.split_wikilink_target(reference)
        if not page:
            return None
        resolved = page_names.resolve_page(root, page, serve_stale=True, resolver_for=resolver_for)
        vault_root = root.resolve()
        # A direct read's spellings: the path as written, then under the Knowledge Base, so a link that names a page
        # from the Knowledge Base root (`Skills/check/SKILL`) finds it as the read does. The same missing suffix applies.
        for path in get_page.spellings(resolved):
            # The cheap stat first: the spelling a page does not have fails here, before any path is resolved.
            if not path.endswith(".md") or not read.holds_file(root, path):
                continue
            confined = (root / path).resolve()
            # A path that leaves the vault, or that a link spelled around, is no page of this vault.
            if (
                confined.is_relative_to(vault_root)
                and confined.relative_to(vault_root).as_posix() == path
                and not reserved_paths.classify_logical(path).blocked
            ):
                return path
        return None
    except Exception:  # noqa: BLE001 -- a pointer that cannot be resolved is omitted, never an error
        log.debug("capture method resolution failed (non-fatal)", exc_info=True)
        return None


def resolve(
    vault_root: Path, reference: str, *, readable: Callable[[str], bool] | None = None
) -> CaptureMethod | None:
    """The page `reference` names when `readable` admits it and it is not a switched-off skill, else None.

    `readable` decides one vault path for the caller asking; left out, it is the release decision that
    every page read makes. A page whose reference does not fit the write terminal's bound resolves to
    nothing, so the advisory it would ride on is never dropped for it.
    """
    return resolution(vault_root, reference, readable=readable).method


def resolution(
    vault_root: Path, reference: str, *, readable: Callable[[str], bool] | None = None
) -> Resolution:
    """`resolve`, with the reason a skill the caller may read resolved to nothing.

    The one place that decides a capture method: every caller of `resolve` gets the switched-off check here.
    """
    root = Path(vault_root)
    path = locate(root, reference)
    if path is None or not (readable(path) if readable is not None else egress.quick_page_visible(root, path)):
        return Resolution(None)
    try:
        # Only a skill file is read for its status: any other page stays a method whatever its status says.
        if vault_skills.is_skill_file(path) and _switched_off(root, path):
            return Resolution(None, switched_off=True)
        # The page's bytes as the vault holds them: a store vault keeps a page that has no file.
        raw = vault.read_bytes_without_pinning(root / path, root)
        identity = page_names.identity_from_bytes(root, path, raw)
        if identity is None:
            return Resolution(None)
        owner = memory_refs.reference_owner_from_bytes(root, path, raw)
        title = " ".join(egress.without_wikilinks(identity.title).split())
        if not title:
            return Resolution(None)
        ref = memory_refs.memory_ref(owner) if owner else path
        if len(ref) > REF_MAX_CHARS:
            return Resolution(None)
        return Resolution(
            CaptureMethod(
                path=path,
                ref=ref,
                title=title if len(title) <= TITLE_MAX_CHARS else f"{title[: TITLE_MAX_CHARS - 1].rstrip()}\u2026",
            )
        )
    except Exception:  # noqa: BLE001 -- a pointer that cannot be resolved is omitted, never an error
        log.debug("capture method resolution failed (non-fatal)", exc_info=True)
        return Resolution(None)


def _switched_off(root: Path, path: str) -> bool:
    """Whether the skill page at `path` carries a status that switches it off, as the catalogue reads it."""
    from . import skill_block  # deferred: skill_block resolves its links through this module

    page = find_corpus.CACHE.get(root / path, root)
    return page is not None and skill_block.identify(root, path, page.frontmatter)[1]

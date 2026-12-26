"""A voice profile's link to a person page (design D9).

The profile store keeps the page's memory ref, never its path or title, so a rename keeps the link and a
speaker filter reads the page's current title and aliases. A ref that no longer names a page is a removed
page: `drop_gone` removes the link and keeps the profile's name and centroids. Until it runs, a gone link
matches nothing.
"""
from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from . import entity_types, memory_refs, note_types, page_names, reserved_paths, voice_profiles
from .entity_candidates import identity_key
from .vault import parse_frontmatter, read_guarded_text

log = logging.getLogger(__name__)


class LinkRefused(ValueError):
    """The page cannot be a profile's person; `code` names the cause for the command that reports it."""

    def __init__(self, message: str, code: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class LinkedPage:
    path: str
    title: str
    aliases: tuple[str, ...]


def _page(vault_root: Path, path: str) -> tuple[dict, str]:
    content, _guard = read_guarded_text(vault_root, vault_root / path)
    frontmatter, _body, _raw = parse_frontmatter(content.replace("\r\n", "\n"))
    title = str(frontmatter.get("title") or Path(path).stem).strip()
    return frontmatter, title


def person_ref(vault_root: Path, page: str) -> str:
    """The ref of the person page `page` names (a title, path or ref), checked before anything is stored.

    Raises `LinkRefused` when no page has that name, when its type lacks the `person` trait, or when it has
    no ref to follow through a rename.
    """
    try:
        path = page_names.resolve_page(vault_root, page, field="person")
        frontmatter, title = _page(vault_root, path)
    except (OSError, UnicodeError, ValueError) as error:
        raise LinkRefused(f"no page {page!r} to link: {error}", "LINK_PAGE_NOT_FOUND") from error
    entity_type = str(frontmatter.get("entity_type") or "")
    if not note_types.entity_hub(frontmatter.get("type")) or not entity_types.load_entity_types(
        vault_root
    ).has_trait(entity_type, entity_types.TRAIT_PERSON):
        raise LinkRefused(
            f"{title!r} is not a person: its type has no {entity_types.TRAIT_PERSON!r} trait, so a voice "
            "cannot link to it. Link a page of a person type, such as one in the people folder.",
            "LINK_NOT_A_PERSON",
        )
    identity = memory_refs.read_identity(frontmatter).id
    if identity is None:
        raise LinkRefused(
            f"{title!r} has no memory id, so the link could not follow a rename. Give the page an id first.",
            "LINK_PAGE_WITHOUT_ID",
        )
    return memory_refs.memory_ref(identity)


def set_link(vault_root: Path, name: str, ref: str | None) -> None:
    """Store `ref` (from `person_ref`) on the profile `name`, or remove its link with None."""
    store = voice_profiles.voice_profiles_path(vault_root)
    if not voice_profiles.set_entity(store, name, ref, vault_root=vault_root):
        raise LinkRefused(f"no voice profile is named {name!r}", "LINK_PROFILE_NOT_FOUND")


def linked_page(vault_root: Path, ref: str) -> LinkedPage | None:
    """The page that `ref` names now, as the caller may see it; None when it names no such page."""
    try:
        path = page_names.resolve_reference(vault_root, ref, serve_stale=True)
        frontmatter, title = _page(vault_root, path)
    except (OSError, UnicodeError, ValueError):
        return None
    aliases = frontmatter.get("aliases")
    listed = (aliases,) if isinstance(aliases, str) else tuple(aliases) if isinstance(aliases, list) else ()
    return LinkedPage(path=path, title=title, aliases=tuple(item for item in listed if isinstance(item, str)))


def with_linked_names(vault_root: Path, speakers: Sequence[str]) -> list[str]:
    """`speakers` and each profile name whose linked page has one of them as its title or an alias."""
    out = list(speakers)
    try:
        links = voice_profiles.entities(voice_profiles.voice_profiles_path(vault_root), vault_root=vault_root)
    except (OSError, ValueError, RuntimeError):
        return out  # a vault without a state root has no profiles
    if not links:
        return out
    wanted = {identity_key(name) for name in speakers}
    known = {identity_key(name) for name in out}
    for name, ref in links.items():
        if identity_key(name) in known:
            continue
        page = linked_page(vault_root, ref)
        if page is not None and wanted & {identity_key(text) for text in (page.title, *page.aliases)}:
            out.append(name)
            known.add(identity_key(name))
    return out


def ref_gone(vault_root: Path, ref: str) -> bool:
    """Whether `ref` names no page: not found, or a page in the trash. Any other failure is not proof."""
    return _gone(lambda value: memory_refs.resolve_identifier_read_only(vault_root, value), ref)


def _gone(resolve: Callable[[str], str], ref: str) -> bool:
    try:
        path = resolve(ref)
    except memory_refs.ReferenceError as error:
        return error.code == "REFERENCE_NOT_FOUND"
    except (OSError, ValueError, RuntimeError):
        return False
    return reserved_paths.classify_logical(path).blocked


def refs_gone(vault_root: Path, refs: Sequence[str]) -> frozenset[str]:
    """Those of `refs` that name no page (`ref_gone`), over one identity census."""
    try:
        resolve = memory_refs.identifier_resolver_read_only(vault_root, refs)
    except (memory_refs.ReferenceError, OSError, ValueError, RuntimeError):
        return frozenset()  # an unread census proves nothing gone
    return frozenset(ref for ref in refs if _gone(resolve, ref))


def drop_gone(vault_root: Path) -> list[str]:
    """Remove each link whose page was removed, keeping the profile; the names whose link went."""
    store = voice_profiles.voice_profiles_path(vault_root)
    dropped = []
    for name, ref in voice_profiles.entities(store, vault_root=vault_root).items():
        if ref_gone(vault_root, ref) and voice_profiles.set_entity(store, name, None, vault_root=vault_root):
            dropped.append(name)
    if dropped:
        log.info("voice profiles: dropped %d link(s) to removed pages", len(dropped))
    return dropped

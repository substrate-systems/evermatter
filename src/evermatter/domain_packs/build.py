"""From a pack's parts to the text the vault receives: install order, resolved manifests and skill pages."""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .. import automatic_collection, find, kbdir, memory_refs, record_memory, vault
from ..structured_collections import MANIFEST_FILENAME
from . import canonical, symbols, yaml_text
from . import record as record_mod
from .format import (
    KIND_COLLECTION,
    KIND_SKILL,
    KIND_VOCABULARY,
    SKILL_FILE_NAME,
    STORAGE_KEY,
    SYSTEM_KEYS,
    Pack,
    Part,
)

#: Namespace of the placeholder identities that preview validates against, so a plan never mints a real one.
_PLACEHOLDER = uuid.UUID("5b0f0f6e-7a6f-4c64-8a39-0f1d6a7f2f10")


def manifest_page(part: Part) -> str:
    """The vault path of a collection part's manifest."""
    return kbdir.managed_join(f"{part.path}/{MANIFEST_FILENAME}")


def skill_page(part: Part) -> str:
    """The vault path of a skill part's page."""
    return kbdir.managed_join(f"{part.path}/{SKILL_FILE_NAME}")


def managed_page(path: str) -> str:
    """A vault path or a path below the managed root as the vault path, so a mapping accepts either."""
    parts = path.strip().strip("/").split("/")
    below = kbdir.managed_split_parts(parts, key=str.casefold)
    return kbdir.managed_join("/".join(parts if below is None else below))


def link_target(page: str) -> str:
    """The target a wiki link names for a page: below the managed root, without ``.md``."""
    return symbols.below_managed_root(page)


def placeholder_identity(pack_id: str, part_id: str) -> str:
    return str(uuid.uuid5(_PLACEHOLDER, f"{pack_id}/{part_id}"))


def new_identity() -> str:
    return memory_refs.new_id()


@dataclass(frozen=True, slots=True)
class Order:
    """Install order: vocabulary, skills, then collections where each reference target comes first."""

    vocabulary: tuple[str, ...]
    skills: tuple[str, ...]
    collections: tuple[str, ...]
    #: Per collection, the part ids whose references close a cycle: create leaves them out, a guarded revise adds them.
    closing: Mapping[str, frozenset[str]] = field(default_factory=dict)


def order(parts: Sequence[Part], *, created: frozenset[str]) -> Order:
    """The order in which the ``created`` parts install, with the references that close each cycle.

    A depth-first walk over reference symbols, in the pack's own order so the result is the same each time. A
    reference to a part still being visited, itself included, closes a cycle. Only created collections are nodes:
    a mapped target already exists and a skipped one leaves the plan incomplete.
    """
    by_id = {part.id: part for part in parts}
    state: dict[str, int] = {}
    visited: list[str] = []
    closing: dict[str, set[str]] = {}

    def visit(part: Part) -> None:
        state[part.id] = 1
        for target in part.references:
            if target not in created or by_id[target].kind != KIND_COLLECTION:
                continue
            if state.get(target) == 1:
                closing.setdefault(part.id, set()).add(target)
            elif target not in state:
                visit(by_id[target])
        state[part.id] = 2
        visited.append(part.id)

    for part in parts:
        if part.kind == KIND_COLLECTION and part.id in created and part.id not in state:
            visit(part)
    return Order(
        vocabulary=tuple(part.id for part in parts if part.kind == KIND_VOCABULARY and part.id in created),
        skills=tuple(part.id for part in parts if part.kind == KIND_SKILL and part.id in created),
        collections=tuple(visited),
        closing={key: frozenset(value) for key, value in closing.items()},
    )


def resolved_front(part: Part, identities: Mapping[str, str], methods: Mapping[str, str],
                   links: Mapping[str, str], *, leave_out: frozenset[str] = frozenset()) -> dict[str, Any]:
    return symbols.resolve_manifest(part.frontmatter, identities, methods, links, leave_out=leave_out)


def collection_text(
    root: Path, part: Part, *, identity: str | None, identities: Mapping[str, str], methods: Mapping[str, str],
    links: Mapping[str, str], leave_out: frozenset[str] = frozenset(), strategy: str | None = None,
) -> str:
    """The manifest a create writes: symbols resolved and the vault's storage block. ``identity`` None lets the vault assign it."""
    front = resolved_front(part, identities, methods, links, leave_out=leave_out)
    front[STORAGE_KEY] = automatic_collection.storage_block(strategy or automatic_collection.create_storage(root))
    if identity is not None:
        key, value = memory_refs.identity_entry(identity)
        front[key] = value
    return symbols.render_document(front, part.body, links)


def revision_text(
    part: Part, current_text: str, *, identities: Mapping[str, str], methods: Mapping[str, str], links: Mapping[str, str],
) -> str:
    """The pack's manifest as a revision of the collection that holds ``current_text``: the pack's keys over the vault's own.

    Storage, the identity and every other system-written key stay as the vault holds them, because a revise
    refuses a change of storage and the vault alone assigns the rest.
    """
    current, _body = page_parts(current_text)
    front = resolved_front(part, identities, methods, links)
    for key in (*SYSTEM_KEYS, STORAGE_KEY):
        front.pop(key, None)
        if key in current:
            front[key] = current[key]
    return symbols.render_document(front, part.body, links)


def collection_hash(part: Part, identities: Mapping[str, str], methods: Mapping[str, str], links: Mapping[str, str]) -> str:
    """The canonical hash of the part with every symbol resolved: the base that a later comparison uses."""
    return canonical.collection(resolved_front(part, identities, methods, links), symbols.resolve_prose(part.body, links))


def skill_content(part: Part, links: Mapping[str, str], *, status: str | None) -> tuple[dict[str, Any], str]:
    """A skill page's frontmatter and body, with ``status`` as the status that the page carries (None: none)."""
    front = symbols.map_prose(dict(part.frontmatter), lambda text: symbols.resolve_prose(text, links))
    front.pop(canonical.STATUS_KEY, None)
    if status is not None:
        front[canonical.STATUS_KEY] = status
    return front, symbols.resolve_prose(part.body, links)


def skill_fields(part: Part) -> list[str]:
    """The fields governed by a skill's confirmed content, independent of status."""
    return sorted(part.frontmatter.keys() - {canonical.STATUS_KEY})


def skill_hash(part: Part, links: Mapping[str, str]) -> str:
    return canonical.skill(*skill_content(part, links, status=None))


def skill_hashes(root: Path, part: Part, links: Mapping[str, str], *, read_only: bool = False) -> set[str]:
    """The canonical hashes that a landed skill page can have: the text as the pack wrote it, and as the page writer stores it.

    The writer rewrites a link to a page that exists when it writes, so one install can store two spellings of the same step.
    """
    front, body = skill_content(part, links, status=None)
    return {canonical.skill(front, text) for text in body_spellings(root, body, read_only=read_only)}


def body_spellings(root: Path, body: str, *, read_only: bool = False) -> set[str]:
    """The body as the pack wrote it and as the page writer stores it, which rewrites a link to a page that exists."""
    resolver = find.borrow_preview_resolver(root, schedule_rebuild=False) if read_only else find.writer_resolver_snapshot(root)
    if resolver is None:
        # The installed hash still recognises the original bytes. A cold comparison never builds a resolver.
        return {body}
    stored, _warnings = vault.normalize_body_wikilinks(body, root, resolver=resolver)
    return {body, stored}


def declared_status(part: Part) -> str | None:
    """The status a skill's pack file declares, or None."""
    status = part.frontmatter.get(canonical.STATUS_KEY)
    return status if isinstance(status, str) and status.strip() else None


def page_parts(text: str) -> tuple[dict[str, Any], str]:
    front, body, _block = yaml_text.frontmatter(text, strict=True)
    return dict(front), body


def symbols_from_record(root: Path, pack: Pack, entry: record_mod.PackRecord) -> tuple[dict[str, str], dict[str, str], dict[str, str]]:
    """The identities, method links and prose links that an installed pack's record gives each part, as install resolved them."""
    identities: dict[str, str] = {}
    methods: dict[str, str] = {}
    links: dict[str, str] = {}
    # The plan that install recorded names each part's page, so a caller outside the store thread needs no store read.
    pages = entry.part_pages()
    for part_record in entry.parts.values():
        if part_record.target is None or part_record.disposition == record_mod.SKIPPED or not part_record.in_pack:
            continue
        # A part that this version of the pack no longer carries names no symbol that its parts can use.
        part = pack.find(part_record.id)
        if part is None:
            continue
        if part.kind == KIND_COLLECTION:
            identities[part.id] = part_record.target
            # The recorded plan names the page the collection landed on, which a later version of the pack may spell differently.
            page = pages.get(part.id) or (manifest_page(part) if part_record.disposition == record_mod.CREATED
                                          else record_memory.collection_manifest(root, part_record.target)[0].path)
            links[part.id] = link_target(page)
        elif part.kind == KIND_SKILL:
            methods[part.id] = f"[[{link_target(part_record.target)}]]"
            links[part.id] = link_target(part_record.target)
    return identities, methods, links

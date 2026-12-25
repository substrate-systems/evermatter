"""Bounded collision lookups for the destinations and names in a pack."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from functools import cached_property, partial
from itertools import islice
from pathlib import Path
from typing import Any

from .. import (
    access,
    context_catalogue,
    find,
    find_corpus,
    kbdir,
    memory_refs,
    record_memory,
    vault,
    vault_skills,
)
from .. import structured_collections as collections
from ..cli_ops import OpError
from ..collection_store import ownership, preview
from .errors import PackError, raise_if_busy

# These are hints for preview. An explicit path or identity still resolves a named collection directly.
_MAX_MATCHES = 8
# A vault with more pages than this is left to its catalogue: the walk exists to recognise a fresh vault, not to replace the catalogue.
_SKILL_WALK_PAGES = 200
COLLECTION_UNCHECKED = "PACK_COLLECTION_UNCHECKED"


class Inventory:
    def __init__(self, root: Path) -> None:
        self.root = root

    @cached_property
    def proof(self):
        writer = preview.bound_writer(self.root)
        if writer is None:
            return ownership.current(self.root)
        return ownership.current(self.root, conn=writer.connection, private=not preview.production_bound(self.root))

    @cached_property
    def resolver(self):
        return find.borrow_preview_resolver(self.root, schedule_rebuild=False)

    def at_path(self, page: str) -> dict[str, Any] | None:
        selected = self.proof.selected(self.root, page)
        if selected is not None:
            return {"collection_id": selected["collection_id"], "manifest_path": selected["manifest_path"]}
        if not (self.root / page).exists():
            return None
        try:
            manifest, _ = record_memory.collection_manifest(self.root, page)
        except (collections.CollectionError, OpError):
            return {"manifest_path": page}
        return {"collection_id": manifest.collection_id, "manifest_path": manifest.path, "title": manifest.title}

    def mapped_store_texts(self, targets: Iterable[str]) -> dict[str, str | None]:
        """Only store-owned targets. A refused batch must never fall back to projected files."""
        selected = [target for target in dict.fromkeys(targets) if self.proof.selected(self.root, target) is not None]
        if not selected:
            return {}
        try:
            manifests = record_memory.collection_manifests_for_export(
                self.root, selected, proof=self.proof, limit=collections._MAX_MANIFEST_BYTES,
            )
        except (collections.CollectionError, OpError) as error:
            raise_if_busy(error)
            return dict.fromkeys(selected)
        return {target: text for target, (_, text) in zip(selected, manifests, strict=True)}

    def resolve(self, reference: str, *, recorded_page: str | None = None, limit: int | None = None):
        read_manifest = (partial(record_memory.collection_manifest, self.root) if limit is None else
                         partial(record_memory.bounded_file_manifest, self.root, limit=limit))
        identity = memory_refs.parse_memory_ref(reference) or memory_refs.normalize_id(reference)
        if identity:
            selected = self.proof.selected(self.root, identity)
            if selected is not None:
                if limit is None:
                    return read_manifest(identity)
                return preview.review_manifest(self.root, self.proof, identity, limit=limit)
            if recorded_page is not None:
                result = self._manifest_at(recorded_page, identity, read_manifest)
                if result is not None:
                    return result
            owners = memory_refs.owners_without_walk(self.root, memory_refs.memory_ref(identity))
            path = owners[0] if owners is not None and len(owners) == 1 else None
            if path is not None and path != recorded_page:
                result = self._manifest_at(path, identity, read_manifest)
                if result is not None:
                    return result
            if recorded_page is not None and owners != ():
                raise collections.CollectionError(COLLECTION_UNCHECKED, "the current collection path could not be verified")
        elif Path(reference).name == collections.MANIFEST_FILENAME:
            return read_manifest(reference)
        raise collections.CollectionError("COLLECTION_NOT_FOUND", "no collection matched this identity or manifest path")

    @staticmethod
    def _manifest_at(path: str, identity: str, read_manifest):
        if Path(path).name != collections.MANIFEST_FILENAME:
            return None
        try:
            manifest, source = read_manifest(path)
        except collections.CollectionError as error:
            if error.code == "COLLECTION_NOT_FOUND":
                return None
            raise
        return (manifest, source) if manifest.collection_id == identity else None

    def titled(self, title: str) -> tuple[list[dict[str, str]], bool]:
        opened = access.indexable_filter(self.root)[1] or vault.every_page
        candidates = [row for row in self.proof.titled_records(title) if opened(row[1])]
        matches = {path: {"collection_id": cid, "title": stored_title, "path": path}
                   for cid, path, stored_title in candidates[:_MAX_MATCHES] if cid in self.proof.admitted}
        if self.resolver is None:
            return list(matches.values()), False
        key = vault.title_key(title)
        paths = self.resolver.titles.get(key, ())
        complete = len(matches) == len(candidates) and len(paths) <= _MAX_MATCHES
        for path_key in islice(paths, _MAX_MATCHES):
            indexed = self.resolver.candidates_by_key.get(path_key, ())
            complete = complete and len(indexed) <= _MAX_MATCHES
            for candidate in islice(indexed, _MAX_MATCHES):
                path = candidate.path
                if candidate.title_key != key or Path(path).name != collections.MANIFEST_FILENAME or path in matches or not opened(path):
                    continue
                try:
                    manifest, _ = record_memory.collection_manifest(self.root, path)
                except (collections.CollectionError, OpError):
                    complete = False
                    continue
                if vault.title_key(manifest.title) == key:
                    if len(matches) == _MAX_MATCHES:
                        return list(matches.values()), False
                    matches[path] = {"collection_id": manifest.collection_id, "title": manifest.title, "path": path}
        return list(matches.values()), complete


@dataclass(frozen=True, slots=True)
class SkillNames:
    names: dict[str, list[str] | None]
    checked: bool

    def paths(self, name: str) -> list[str]:
        # A skipped or mapped skill needs no new name, even if the previous index cannot check it.
        matches = self.names.get(name, [])
        if matches is None:
            raise PackError("PACK_SKILL_INDEX_UPGRADE", f"The previous catalogue cannot check all skills named {name!r}.",
                            "Open the vault with the updated service to refresh the catalogue, then retry the pack operation.")
        return matches


def live_skill_names(root: Path, names: list[str]) -> SkillNames:
    if not names:
        return SkillNames({}, True)
    found, complete = context_catalogue.ContextCatalogue(root).skills_named(names, limit=_MAX_MATCHES)
    # A catalogue that is not built, or lags, says nothing about the pages it has not seen. A vault that holds no skill page
    # has no name to clash with, and the vault itself proves that, so a fresh vault is not reported as unchecked. A store-mode
    # vault holds pages that are not on disk yet, so only a file-mode vault's walk can prove the absence.
    if not complete and all(paths == [] for paths in found.values()) and not find_corpus.store_serves(root) and _holds_no_skill_page(root):
        return SkillNames(dict.fromkeys(names, []), True)
    return SkillNames(found, complete)


def _holds_no_skill_page(root: Path) -> bool:
    """Whether the managed pages, all read within a small bound and without an unreadable folder, include no skill page."""
    unreadable: list[OSError] = []
    pages = list(islice(find_corpus.walk_md(kbdir.managed_root(root), on_error=unreadable.append), _SKILL_WALK_PAGES + 1))
    return (len(pages) <= _SKILL_WALK_PAGES and not unreadable
            and not any(vault_skills.is_skill_file(vault.relative_posix(page, root)) for page in pages))

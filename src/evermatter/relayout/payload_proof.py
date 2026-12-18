"""Bind existing carrier bytes and check that their projected pointers keep that binding."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from contextlib import AbstractContextManager
from pathlib import Path, PurePosixPath

from .. import (
    document_containers,
    extraction_parts,
    kbdir,
    note_types,
    originals,
    reserved_paths,
    scene_frames,
)
from ..governance import companions, membership
from .facts import COMPANION_FIELDS, CONTAINER_MEMBER, CONTAINER_PATH_KEYS, PageFact
from .pointers import PointerEdit


class Proofs:
    """Share held binary and container evidence across the source and projected membership runs."""

    def __init__(
        self, root: Path, facts: Mapping[str, PageFact], moved: Mapping[str, str], edits: Sequence[PointerEdit],
        *, source: kbdir.Layout, target: kbdir.Layout | None = None,
    ) -> None:
        self._root = root
        self._facts = facts
        self._moved = moved
        self._edits = {(edit.page, edit.field): edit.new for edit in edits}
        self._dataset_pages: dict[str, list[str]] = defaultdict(list)
        self._projected_datasets: dict[str, list[str]] = defaultdict(list)
        type_basis = note_types.Basis(root)
        for path, fact in facts.items():
            artifact = next((value for field, value in fact.pointers if field == "data_file"), None)
            if (artifact is None or reserved_paths.classify_logical(path).blocked
                    or not companions.declares_dataset(type_basis, fact.type_value, fact.source_type)):
                continue
            # The live classifier searches from the managed root. In root layout this includes unmanaged folders.
            if source is kbdir.Layout.ROOT or kbdir.managed_split(path, layout=source) is not None:
                self._dataset_pages[artifact].append(path)
            new = moved.get(path)
            if new is not None and (target is kbdir.Layout.ROOT or kbdir.managed_split(new, layout=target) is not None):
                self._projected_datasets[self._edits.get((path, "data_file"), artifact)].append(path)
        self._companions: dict[str, companions.BoundCompanion | str] = {}
        self._containers: dict[str, tuple[str, str] | None] = {}

    def prefetch(self, items: Iterable[str]) -> AbstractContextManager[None]:
        paths = []
        for item in items:
            fact = self._facts.get(item)
            if fact is None:
                paths.extend((item, *originals.companion_paths(item), *self._dataset_pages.get(item, ())))
            elif fact.container_member:
                paths.append(item)
                fields = dict(fact.pointers)
                paths.extend(value for key in CONTAINER_PATH_KEYS if (value := fields.get(f"{CONTAINER_MEMBER}.{key}")))
        return reserved_paths.prefetch_generic_pages(self._root, paths, max_bytes=8 * 1024 * 1024)

    def companion(self, item: str, *, projected: bool) -> companions.BoundCompanion:
        if item not in self._companions:
            try:
                self._companions[item] = companions.classify(
                    self._root, item, dataset_pages=tuple(self._dataset_pages.get(item, ())),
                )
            except companions.CompanionClassificationError as error:
                self._companions[item] = error.reason
        found = self._companions[item]
        if isinstance(found, str):
            raise companions.CompanionClassificationError(found)
        if projected:
            self._check_companion(item, found)
        return found

    def _check_companion(self, item: str, found: companions.BoundCompanion) -> None:
        moved = self._moved
        target = moved[item]
        if self._dataset_pages.get(item) != self._projected_datasets.get(target):
            raise membership.MembershipUnresolved("the projected dataset reaches different descriptors")
        roles = {proof.role: proof.path for proof in (*found.identities, *found.stored_originals)}
        carrier = roles.get("companion")
        fact = self._facts.get(carrier or "")
        if carrier is None or carrier not in moved or roles.get("artifact") != item or fact is None:
            raise membership.MembershipUnresolved("the companion is outside the projected files")
        old_fields = dict(fact.pointers)
        references = [field for field in COMPANION_FIELDS if old_fields.get(field) == item]
        if not references or any(self._edits.get((carrier, field), item) != target for field in references):
            raise membership.MembershipUnresolved("the companion no longer names the same binary")
        old_sibling = originals.sidecar_path(Path(item)).as_posix()
        new_sibling = originals.sidecar_path(Path(target)).as_posix()
        if carrier == old_sibling and moved[carrier] != new_sibling:
            raise membership.MembershipUnresolved("the companion no longer sits beside the same binary")
        parent = roles.get("parent")
        if parent is not None and (
            parent not in moved or Path(target).parent != scene_frames.frames_dir_for(Path(moved[parent]))
        ):
            raise membership.MembershipUnresolved("the frame no longer sits with the same original")

    def container(self, item: str, *, projected: bool) -> tuple[str, str] | None:
        page = document_containers.claim_page_path(item)
        if (source := extraction_parts.source_page_for(PurePosixPath(page))) is not None:
            page = source.as_posix()
        fact = self._facts.get(page)
        if not document_containers.in_payload_tree(item) and (fact is None or not fact.container_member):
            return None
        if page not in self._containers:
            try:
                self._containers[page] = document_containers.parent_for_path(self._root, page)
            except (OSError, ValueError, reserved_paths.ReservedPathLeafError) as error:
                raise membership.MembershipUnresolved("the container parent is unavailable") from error
        parent = self._containers[page]
        if parent is None:
            raise membership.MembershipUnresolved("the container parent is unavailable")
        if projected:
            self._check_container(page, parent, fact)
        return parent

    def _check_container(self, page: str, parent: tuple[str, str], fact: PageFact | None) -> None:
        moved = self._moved
        artifact = page.removesuffix(".md")
        if fact is None or any(path not in moved for path in (*parent, page, artifact)):
            raise membership.MembershipUnresolved("the container binding is outside the projected files")
        fields = dict(fact.pointers)
        for key, old in zip(CONTAINER_PATH_KEYS, (*parent, artifact), strict=True):
            field = f"{CONTAINER_MEMBER}.{key}"
            if fields.get(field) != old or self._edits.get((page, field), old) != moved[old]:
                raise membership.MembershipUnresolved("the projected container binding names a different file")
        child = moved[artifact]
        if (document_containers.container_of(child) != moved[parent[0]] or moved[page] != child + ".md"
                or PurePosixPath(child).name != PurePosixPath(artifact).name
                or originals.sidecar_path(Path(moved[parent[0]])).as_posix() != moved[parent[1]]):
            raise membership.MembershipUnresolved("the projected payload no longer belongs to the same container")

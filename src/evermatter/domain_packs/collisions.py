"""What the vault already holds where a pack part would land: by target path and by live skill name, never by search."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .. import context_catalogue, record_memory, vault_skills
from ..governance import egress


@dataclass(slots=True)
class Inventory:
    """The vault's collections as the collection inventory lists them."""

    collections: list[dict[str, Any]] = field(default_factory=list)
    #: False when the inventory cut its list, so a title match that it lacks is unknown, not absent.
    complete: bool = True

    def at_path(self, page: str) -> dict[str, Any] | None:
        return next((item for item in self.collections if item.get("manifest_path") == page), None)

    def titled(self, title: str) -> list[dict[str, Any]]:
        wanted = " ".join(title.split()).casefold()
        return [item for item in self.collections if " ".join(str(item.get("title", "")).split()).casefold() == wanted]


def inventory(root: Path) -> Inventory:
    """One inventory read: the path and title of every collection, with no row read."""
    listed = record_memory.record_memory(Path(root), action="inspect")
    truncated = listed.get("truncated") or {}
    return Inventory(list(listed.get("collections", [])), complete=not truncated.get("collections", False))


@dataclass(frozen=True, slots=True)
class SkillNames:
    """The live skills' names with their pages, or ``checked`` False when the catalogue cannot answer."""

    names: dict[str, list[str]]
    checked: bool
    #: Pages the catalogue has not read yet: a clash among them goes unseen, so the check is partial.
    behind: int = 0


def live_skill_names(root: Path) -> SkillNames:
    """Each live skill's name, from the catalogue; a vault whose catalogue is not built is reported as not checked."""
    root = Path(root)
    if egress.owner_only_aggregate(root) is not None or not context_catalogue.sidecar_path(root).exists():
        return SkillNames({}, False)
    catalogue = context_catalogue.ContextCatalogue(root)
    try:
        if not catalogue.built():
            return SkillNames({}, False)
        pending = catalogue.pending()
        rows = [row for row in catalogue.skill_file_rows() if row[0] not in pending and vault_skills.is_skill_file(row[0])]
        behind = sum(1 for path in pending if vault_skills.is_skill_file(path))
    finally:
        catalogue.close()
    names: dict[str, list[str]] = {}
    for path, name, lifecycle_class in rows:
        if name and not vault_skills.switched_off(lifecycle_class):
            names.setdefault(name, []).append(path)
    return SkillNames(names, True, behind)

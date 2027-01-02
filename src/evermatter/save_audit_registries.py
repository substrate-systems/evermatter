"""Whether a save changed a registry of the vault as its request asked, and nothing else (design D12).

The overlay of a registry and the registry of projects are pages of the store, and Python's own functions make the new text of
each from the text before the save and the request alone. The version that a save of a registry replaces is kept as a page of its
own, whose header says which one it was and why it went.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from typing import Any

from . import bounded_yaml, project_binding, project_keys, registry_history, vault
from .save_audit_names import OTHER_VERSION
from .save_audit_others import OTHER_PAGE, OtherPages
from .save_audit_pages import EARLIER_UNSAID, PYTHON_REFUSES, REPLACED_TEXT, Unsettled, Wrong
from .save_audit_saves import Save
from .vocabulary import registry, registry_specs

#: The version that the save replaced is not kept, or not as it was, or its header says something else of the save.
KEPT, KEPT_TEXT, KEPT_HEADER = "registry.kept:missing", "registry.kept:text", "registry.kept:header"
#: The reply names another registry, text or version than the save left.
SAID = "reply.registry:value"
#: What the log has of a hash.
_SHORT = 8


class Registries:
    """Judges the saves of a registry and the bindings of a project."""

    def __init__(
        self, conn: sqlite3.Connection, root: Path | None, others: OtherPages, left: Callable[..., str | None],
        stood: Callable[[str, str, int], bool],
    ) -> None:
        self._conn, self._root, self._others, self._left, self._stood = conn, root, others, left, stood

    # --- the overlay of a registry ------------------------------------------------------------------------------------

    def save(
        self, save: Save, args: Mapping[str, Any], left: list[str], earlier: Mapping[str, str], revision: int | None,
    ) -> Iterator[str]:
        spec, page = self._named(args)
        before, now = self._sides(save, page, earlier, revision)
        try:
            held = registry._build(spec, before)  # noqa: SLF001 - as the loader reads it
            document, touched, _reverted = registry.apply_delta(spec, held, args.get("proposal"))
            after = spec.adapter.parse_document(document)
            if registry.new_findings(held.findings, spec.adapter.findings(after)):
                raise Wrong(PYTHON_REFUSES)
            wanted = spec.adapter.render(document)
        except registry.RegistryError as refusal:
            raise Wrong(PYTHON_REFUSES) from refusal
        if save.leaf.get("changed_keys") != list(touched):
            yield SAID
        yield from self._changed(save, args, spec, held, (wanted, now), left, revision)

    def restore(
        self, save: Save, args: Mapping[str, Any], left: list[str], earlier: Mapping[str, str], revision: int | None,
    ) -> Iterator[str]:
        spec, page = self._named(args)
        before, now = self._sides(save, page, earlier, revision)
        kept = self._page(self._kept(spec, str(args.get("version")).strip()))
        if kept is None:
            raise Unsettled("changed_since")  # Python keeps the newest versions alone
        _header, wanted = registry_history._split(kept)  # noqa: SLF001 - the two parts of a kept version
        try:
            held = registry._build(spec, before)  # noqa: SLF001
        except registry.RegistryError as refusal:
            raise Wrong(PYTHON_REFUSES) from refusal
        yield from self._changed(save, args, spec, held, (wanted, now), left, revision)

    def _named(self, args: Mapping[str, Any]) -> tuple[registry.RegistrySpec, str]:
        """The registry that the request names, and the page of its overlay."""
        spec = registry_specs().get(str(args.get("subject")))
        if spec is None:
            raise Wrong(PYTHON_REFUSES)
        root = self._vault()
        return spec, spec.overlay(root).relative_to(root).as_posix()

    def _kept(self, spec: registry.RegistrySpec, version: Any) -> str:
        """The page of a kept ``version``."""
        root = self._vault()
        return f"{registry_history.history_dir(root, spec.stem).relative_to(root).as_posix()}/{version}.yaml"

    def _changed(
        self, save: Save, args: Mapping[str, Any], spec: registry.RegistrySpec, held: registry.Snapshot, texts: tuple[str, str],
        left: list[str], revision: int | None,
    ) -> Iterator[str]:
        """What sets the overlay that the save left, the version that it kept and its reply apart from what it was asked for."""
        wanted, now = texts
        if args.get("expected_hash") != held.content_hash:
            yield OTHER_VERSION  # the caller had read another text, and Python refuses the save
        if now != wanted:
            yield REPLACED_TEXT
        said = save.leaf.get("saved") or {}
        after = registry._build(spec, now)  # noqa: SLF001
        found = (save.leaf.get("subject"), *(said.get(name) for name in ("path", "content_hash", "previous_hash", "effective_digest")))
        if found != (spec.name, self._named(args)[1], after.content_hash, held.content_hash, after.effective_digest):
            yield SAID
        history = said.get("history") or {}
        kept = self._kept(spec, history.get("version"))
        if history.get("snapshot") != kept or kept not in save.wrote:
            yield KEPT
        elif (text := self._left(kept, revision)) is None:
            left.append("changed_since")
        else:
            yield from self._is_kept(text, save, args, held, after, now)
        if {*self._others.of(save, revision)} - {self._named(args)[1], kept}:
            yield OTHER_PAGE

    @staticmethod
    def _is_kept(
        text: str, save: Save, args: Mapping[str, Any], held: registry.Snapshot, after: registry.Snapshot, now: str,
    ) -> Iterator[str]:
        """What sets the kept version with ``text`` apart from the one that the save replaced."""
        header, body = registry_history._split(text)  # noqa: SLF001
        before = registry_history.NO_OVERRIDE if held.overlay_text is None else held.overlay_text
        if body != before:
            yield KEPT_TEXT
        added = registry_history._added_field({held.registry: registry.added_keys(held.entries, after.entries)})  # noqa: SLF001
        told = {
            "operation": str(args.get("version") and "restore" or "save"), "why": " ".join(str(args.get("why") or "").split()),
            "before": held.content_hash[:_SHORT], "after": after.content_hash[:_SHORT],
            "before_source_hash": vault.content_hash(before), "after_source_hash": vault.content_hash(now), **added,
        }
        if {**header, **told} != header or ("added" in header) != bool(added):
            yield KEPT_HEADER

    # --- the folders and repositories of a project ----------------------------------------------------------------------

    def bind(
        self, save: Save, args: Mapping[str, Any], _left: list[str], earlier: Mapping[str, str], revision: int | None,
    ) -> Iterator[str]:
        yield from self._bound(save, args, earlier, revision, project=str(args.get("project")))

    def unbind(
        self, save: Save, args: Mapping[str, Any], _left: list[str], earlier: Mapping[str, str], revision: int | None,
    ) -> Iterator[str]:
        yield from self._bound(save, args, earlier, revision, project=None)

    def _bound(
        self, save: Save, args: Mapping[str, Any], earlier: Mapping[str, str], revision: int | None, *, project: str | None,
    ) -> Iterator[str]:
        """What sets a binding of ``project``, or the end of one where that is None, apart from what was asked for."""
        page = project_keys.registry_relpath(self._vault())
        before, now = self._sides(save, page, earlier, revision)
        try:
            target = project_binding.parse_target(str(args.get("target")))
            wanted, projects = self._with_binding(before, project, target)
        except project_binding.ProjectBindingError as refusal:
            raise Wrong(PYTHON_REFUSES) from refusal
        if now != wanted:
            yield REPLACED_TEXT
        told = {"changed": True, "applied": True, "target": {"kind": target.kind, "label": target.label}, "projects": projects}
        if any(save.leaf.get(name) != value for name, value in told.items()):
            yield SAID
        if {*self._others.of(save, revision)} - {page}:
            yield OTHER_PAGE

    @staticmethod
    def _with_binding(text: str | None, project: str | None, target: project_binding.Target) -> tuple[str, list[str]]:
        """The registry of projects with the binding added or removed, as Python writes it, and the projects that change."""
        held = None if text is None else project_keys._registry_from_data(bounded_yaml.safe_load(text))  # noqa: SLF001
        if text is None or held is None:
            raise Wrong(PYTHON_REFUSES)
        named = list(held.binding_listings(target.field).get(target.value, ()))
        if project is not None:
            if named or project not in held.project_to_folder:
                raise Wrong(PYTHON_REFUSES)  # a target has one project, and a binding that stands is no change
            return project_binding._with_value(text, project, target), [project]  # noqa: SLF001
        if not named:
            raise Wrong(PYTHON_REFUSES)
        for each in named:
            text = project_binding._without_value(text, each, target)  # noqa: SLF001
        return text, named

    # --- the texts -------------------------------------------------------------------------------------------------------

    def _vault(self) -> Path:
        if self._root is None:
            raise Unsettled("vault_unknown")
        return self._root

    def _page(self, path: str) -> str | None:
        """The text of a page that no save changes."""
        held = self._conn.execute("SELECT body FROM store_pages WHERE path = ?", (path,)).fetchone()
        return held and held[0].decode("utf-8")

    def _was_there(self, page: str, revision: int | None) -> bool:
        """Whether the trail has ``page`` before the commit of ``revision``."""
        last = self._conn.execute(
            "SELECT operation FROM store_audit WHERE path = ? AND revision < ? ORDER BY revision DESC, seq DESC LIMIT 1",
            (page, revision or 0)).fetchone()
        return last is not None and last[0] != "delete"

    def _sides(self, save: Save, page: str, earlier: Mapping[str, str], revision: int | None) -> tuple[str | None, str]:
        """The text of ``page`` before the save, or None for a page that the save made, and the text after it. The core does not
        say of a registry which page is new, so the trail does."""
        before = earlier.get(page)
        if page not in save.wrote:
            raise Wrong(OTHER_PAGE)
        if before is None and self._was_there(page, revision):
            raise Wrong(EARLIER_UNSAID)
        if before is not None:
            self._stood(before, page, save.replaced[page][0])
        if (now := self._left(page, revision, before)) is None:
            raise Unsettled("changed_since")
        return before, now

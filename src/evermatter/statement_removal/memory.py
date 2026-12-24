"""Read and write pages and kept versions the same way in a vault of files and in a single store."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Iterator, Sequence
from pathlib import Path
from typing import Any

from .. import compiled_history, memory_refs, reserved_paths, vault
from ..kbdir import managed_join
from ..trash_metadata import is_trash_path
from ..vault_store import availability, held, mode, projector
from ..vault_store import read as store_read

Guard = vault.PathGuard | vault.DirectoryCensusGuard


def read(root: Path, rel: str) -> tuple[str, vault.PathGuard] | None:
    """One page's exact text and its guard; None when no readable text page is there."""
    try:
        return vault.read_guarded_text(root, root / rel)
    except (FileNotFoundError, UnicodeDecodeError, vault.PathGuardError):
        return None


def holds(root: Path, rel: str) -> bool:
    if store_read.serves(root, rel):
        with store_read.snapshot(root) as view:
            return view.page_meta(rel) is not None
    return (root / rel).is_file()


def pages(root: Path) -> Iterator[str]:
    """Every Markdown page that a reader can be handed; what lies in the bin is not one."""
    if mode.store_mode_active(root):
        with store_read.snapshot(root) as view:
            stored = [page.path for page in view.pages()]
        found: Iterable[str] = stored
    else:
        found = [path.relative_to(root).as_posix() for path in vault.walk_vault_md(root)]
    for rel in found:
        if rel.lower().endswith(".md") and not is_trash_path(rel):
            yield rel


def outside_edits(root: Path) -> Iterator[tuple[str, str | None]]:
    """Each page of a single store whose file was changed outside and waits for a choice, with that file's text.

    None stands for a file that cannot be read whole.
    """
    for item in held.list_held(root):
        if item.kind == projector.HELD_EDIT:
            body = held.person_file_bytes(root, item.path)
            yield item.path, None if body is None else body.decode("utf-8", errors="replace")


def is_activity_log(rel: str) -> bool:
    """Whether ``rel`` is the activity log or a part of it that was put away; its entries have their own cleaner."""
    return rel == managed_join("log.md") or rel.startswith(managed_join("_archive/logs/"))


def versions(root: Path, reference: str) -> list[str]:
    """The path of every kept version of the page with ``reference``, oldest first."""
    return _entries(root, compiled_history.history_dir(reference))


def all_versions(root: Path) -> list[str]:
    return _entries(root, compiled_history.history_root())


def _entries(root: Path, directory: str) -> list[str]:
    if mode.store_mode_active(root):
        with store_read.snapshot(root) as view:
            return [page.path for page in view.pages(f"{directory}/") if page.path.endswith(".json")]
    return sorted(path.relative_to(root).as_posix() for path in (root / directory).rglob("*.json"))


def version_of(root: Path, path: str) -> tuple[dict[str, Any], str] | None:
    """One kept version, parsed, with its stored text; None when it does not parse as one."""
    text = compiled_history.read_entry(root, path=path)
    try:
        entry = json.loads(text) if text is not None else None
    except ValueError:
        return None
    if not isinstance(entry, dict) or not isinstance(entry.get("prior"), dict):
        return None
    if text is None or not isinstance(entry["prior"].get("source"), str):
        return None
    return entry, text


def reference_of(text: str) -> str | None:
    try:
        return memory_refs.ref_from_markdown(text)
    except ValueError:
        return None


def commit(
    root: Path, writes: Sequence[vault.PlannedWrite], *, guards: Iterable[Guard] = (),
    validate: Callable[[], None] | None = None,
) -> None:
    if writes:
        vault.batch_atomic_write(
            writes, vault_root=root, required_guards=tuple(guards), _validate_prepared_bindings=validate,
        )


def delete_versions(root: Path, paths: Sequence[str]) -> None:
    """Delete kept versions. Their owner has no other caller that may."""
    writer = availability.page_writer(root)
    if writer is not None:
        from ..vault_store import batch, write

        if paths:
            batch.commit_batch(writer, [], vault_root=root, lifecycle=batch.Lifecycle(
                deletes=tuple(write.PageDelete(path, absent_ok=True) for path in paths),
            ))
        return
    with reserved_paths._subsystem_authority_scope("compiled_history"):  # noqa: SLF001 - the owner's scope
        for path in paths:
            if (root / path).exists():
                reserved_paths._remove_owner_file(root, root / path, "compiled-history")  # noqa: SLF001
    for directory in dict.fromkeys(path.rpartition("/")[0] for path in paths):
        compiled_history._remove_if_empty(root, directory)  # noqa: SLF001 - the owner's own removal

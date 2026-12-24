"""Clean the receipts of corrections and imports: the reason, and the paths. Links and check numbers stay."""

from __future__ import annotations

from pathlib import Path

from pydantic import ValidationError

from .. import (
    memory_refs,
    privacy_log,
    reserved_paths,
    source_corrections,
    source_imports,
    upload_sessions,
    vault,
)
from . import memory
from .progress import Progress
from .report import Outcome
from .rewriting import CHANGED_MEANWHILE, Paths, commit, records
from .wordings import REMOVED, Wordings

PLACE = "correction and import receipts"
#: Why the words can still stand in a receipt after this ran.
KEPT = "the receipt names a page or file that keeps its name, so it stays as well"


def clean(root: Path, wordings: Wordings, progress: Progress) -> list[Outcome]:
    """Take the words out of every receipt. ``progress`` is that of the removal, whose pages have their new paths."""
    with privacy_log.withholding(wordings.holds):
        paths = Paths(root, wordings, progress)
        waiting = [*_corrections(root, wordings, paths), *_imports(root, paths)]
    return [Outcome(rel, "open", CHANGED_MEANWHILE) for rel in waiting] or [Outcome(PLACE, "done")]


def _corrections(root: Path, wordings: Wordings, paths: Paths) -> list[str]:
    waiting = []
    for identity in sorted(source_corrections.replaced_identities(root)):
        reference = memory_refs.memory_ref(identity)
        try:
            entry, guard = source_corrections._receipt(root, reference)  # noqa: SLF001 - the owner's parser
        except (OSError, ValueError, TypeError, KeyError):
            continue  # A receipt that its owner cannot read is named at the end, if it holds the words.
        if entry is None:
            continue
        reason = REMOVED if wordings.stand_in(entry["reason"]) else entry["reason"]
        new = {**entry, "reason": reason, "new_path": paths.now(entry["new_path"])}
        if new == entry:
            continue
        rel = source_corrections._receipt_path(root, reference).relative_to(root).as_posix()  # noqa: SLF001
        if not _replace(root, "source_corrections", rel, guard, source_corrections.receipt_text(new)):
            waiting.append(rel)
    return waiting


def _imports(root: Path, paths: Paths) -> list[str]:
    """An import receipt has no title and no reason: it names the page, its original and what it was made from."""
    waiting = []
    folder = source_imports.receipt_root(root).relative_to(root).as_posix()
    with reserved_paths._subsystem_authority_scope(source_imports.OWNER):  # noqa: SLF001 - the owner's scope
        found = [(rel, memory.read(root, rel)) for rel in records(root, folder)]
    for rel, read in found:
        if read is None:
            continue
        text, guard = read
        try:
            receipt = source_imports.Receipt.model_validate_json(text)
        except ValidationError:
            continue
        new = receipt.model_copy(update={
            "page": paths.now(receipt.page), "artifact": paths.now(receipt.artifact),
            "derivative": paths.value(receipt.derivative),
        })
        if new == receipt:
            continue
        # The proof of an upload holds the number of the receipt's bytes. It goes first: a run that stops in between
        # finds the old receipt again and ends the same.
        upload_sessions.rebind_commit_witnesses(
            root, vault.content_hash(text), vault.content_hash(new.serialized()),
        )
        if not _replace(root, source_imports.OWNER, rel, guard, new.serialized()):
            waiting.append(rel)
    return waiting


def _replace(root: Path, owner: str, rel: str, guard: vault.PathGuard, text: str) -> bool:
    with reserved_paths._subsystem_authority_scope(owner):  # noqa: SLF001 - the owner's scope
        return commit(root, [vault.PlannedWrite(root / rel, text, guard=guard)])

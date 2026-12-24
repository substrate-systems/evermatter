"""Name what pointed at a check number that a removal changed, and so no longer finds its version."""

from __future__ import annotations

from collections.abc import Collection
from pathlib import Path

from .. import (
    memory_refs,
    originals,
    procedure_approval,
    provenance,
    source_corrections,
    vault,
)
from ..governance import policy as access_policy
from . import memory
from .report import (
    LOST_APPROVAL,
    LOST_CORRECTION,
    LOST_EPISODE_TEXT,
    LOST_GRANT,
    LOST_ORIGIN_NOTES,
    LOST_ORIGINAL,
    LOST_UNDO_PROOF,
    LOST_VERSION_NUMBERS,
    Report,
)


def of_page(root: Path, rel: str, text: str, kept_versions: int, report: Report) -> None:
    """The losses of one page whose own number, or that of a kept version, changed."""
    report.add(report.lost, rel, LOST_VERSION_NUMBERS)
    front = _front(text)
    reference = memory.reference_of(text)
    if kept_versions:
        report.add(report.lost, rel, LOST_UNDO_PROOF)
    if front.get("episode_digest") is not None:
        report.add(report.lost, rel, LOST_EPISODE_TEXT)
    if originals.note_original(front) is not None:
        report.add(report.lost, rel, LOST_ORIGINAL)
    if any(grant.path == rel for grant in access_policy.load(root).release_grants):
        report.add(report.lost, rel, LOST_GRANT)
    if reference is None:
        return
    if (approved := procedure_approval.page_ref(front)) and procedure_approval.ledger(root, approved).held:
        report.add(report.lost, rel, LOST_APPROVAL)
    if source_corrections._receipt_path(root, reference).exists():  # noqa: SLF001
        report.add(report.lost, rel, LOST_CORRECTION)


def origin_changed(before: str, after: str) -> bool:
    """Whether a note that binds the page as its source now finds another version of it."""
    try:
        return provenance.evidence_version(before) != provenance.evidence_version(after)
    except ValueError:
        return True


def of_origins(root: Path, changed: Collection[str], report: Report) -> None:
    """Name each page whose origin notes, now or in a kept version, bind a changed source.

    ``changed`` names each such source by its identity. The bytes of those pages stay.
    """
    if not changed:
        return
    for rel in memory.pages(root):
        found = memory.read(root, rel)
        if found is None:
            continue
        reference = memory.reference_of(found[0])
        texts = [found[0]]
        for path in memory.versions(root, reference) if reference is not None else ():
            version = memory.version_of(root, path)
            if version is not None:
                texts.append(version[0]["prior"]["source"])
        count = sum(1 for text in texts if not _bound(text).isdisjoint(changed))
        if count:
            report.add(report.lost, rel, LOST_ORIGIN_NOTES, count)


def _bound(text: str) -> set[str]:
    payload = provenance.parse_origin(text, managed=True).payload
    inputs = payload.get("inputs", {}).values() if payload is not None else ()
    return {
        identity for spec in inputs
        if (identity := memory_refs.parse_memory_ref(str(spec.get("reference") or "").split("#", 1)[0])) is not None
    }


def _front(text: str) -> dict:
    try:
        return vault.parse_frontmatter(text)[0]
    except ValueError:
        return {}

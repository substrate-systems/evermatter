"""A service's erasure of one captured Source in store mode (``sources.erase``).

The removal does the work: one commit deletes the page and writes a marker, and the service then clears the places that
the registries name (``removal``, ``removal_work``). This module holds only what the service's call adds to that: the
proof that the page is the capture that the call names, the refusal while anything that stays depends on it, and the
answer that a repeated call reads. Unlike the owner on the confirmation page, a service never takes other pages along.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from pathlib import Path
from sqlite3 import Connection
from typing import Any

from .. import access, context_refs, memory_refs, privacy_log, source_capture, source_custody, vault
from ..cli_ops import OpError
from . import read as store_read
from . import removal, removal_set, removal_stays, removal_work

#: When a repeat can see progress: the service looks at an unfinished removal this often.
RETRY_AFTER_MS = int(removal_work.POLL_SECONDS * 1000)


class Unproven(Exception):
    """The evidence for an erasure is missing. Nothing was removed, and the answer says why."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def removed(root: Path, reference: str) -> bool:
    """Whether the store holds the marker of this reference, so an operation that began can finish its cleanup."""
    return _marker(root, reference) is not None


def _marker(root: Path, reference: str) -> removal.Marker | None:
    with removal.reader(root) as conn:
        return None if conn is None else removal.find(conn, reference)


def copies_stay(root: Path, reference: str) -> dict[str, int]:
    """Report the kinds from the same checked list as owner replies, without names from its entries."""
    with removal.reader(root) as conn:
        marker = None if conn is None else removal.find(conn, reference)
        if marker is None:
            return {}
        view = removal_stays.View(root, conn, marker.work["where"], marker.removed_at, marker.work.get("cleaned"),
                                  access.indexable_filter(root)[1], removal_stays.closed_now(root))
        return dict(Counter(kind for kind, _ in removal_stays.checked(view, marker.work["stays"])))


def _dependent(reason: str) -> OpError:
    return OpError("SOURCE_ERASURE_DEPENDENT", reason)


def _linking(conn: Connection, pages: Iterable[str]) -> set[str]:
    """The pages that stay and link to a page that goes, or state a relationship to one."""
    going = set(pages)
    try:
        links = vault.store_inbound_wikilinks(conn, going)
    except OpError as error:
        if error.code != store_read.DERIVED_BEHIND:
            raise
        raise Unproven("inbound_references_unavailable") from None
    linking = {link.path for found in links.values() for link in found}
    return (linking | set(removal.related_pages(conn, going, incoming=True))) - going


class Eraser:
    """One call's view of one capture. The caller holds the vault boundary and has checked authority and policy."""

    def __init__(self, root: Path, reference: str, identity: dict, fence: source_custody.RetirementFence,
                 attempts, stale: OpError) -> None:
        self.root, self.reference, self.identity, self.fence = root, reference, identity, fence
        self.attempts, self.stale = attempts, stale

    def custody(self) -> source_custody.Manifest | None:
        manifest, _guard = source_custody.read_manifest(self.root, self.reference)
        if manifest is None:
            return None
        retired = manifest.retirement
        if manifest.allocated_hash != self.fence.source_hash or (
            retired is not None and retired.source_hash != self.fence.source_hash
        ):
            raise self.stale
        return manifest

    def independent(self, conn: Connection) -> removal.Confirmed | None:
        """The page alone, once nothing that stays depends on it. None when the capture never became a page."""
        manifest = self.custody()
        if manifest is None:
            raise Unproven("custody_missing")
        if manifest.dependency.state == "present":
            raise _dependent("retained knowledge depends on this Source incarnation")
        if manifest.dependency.state == "uncertain":
            raise Unproven("dependency_uncertain")
        try:
            found = removal_set.read(self.root, conn, self.reference)
        except KeyError:
            # An absent page is eligible only through the attempt that allocated this exact reference, or once this
            # call's own cutoff is written. A published page that went without a marker went before the vault moved
            # to the store, and nothing here can prove what is left of it.
            allocated = manifest.retirement is not None or (
                self.attempts.allocated_identity(self.reference) == self.identity)
            if manifest.publication == "published" or not allocated:
                raise Unproven("custody_missing") from None
            return None
        except removal_set.NotASource:
            raise Unproven("canonical_page_invalid") from None
        self._same_capture(conn, found.page)
        self._stands_alone(conn, found)
        return found.confirmed

    def _same_capture(self, conn: Connection, page: str) -> None:
        held = store_read.page_source(conn, self.root, page)
        if held is None:
            raise Unproven("canonical_page_unavailable")
        text = held[0].decode("utf-8")
        try:
            fields, _body, _raw = vault.parse_frontmatter(text, reject_invalid_values=True)
        except vault.FrontmatterError:
            raise Unproven("canonical_page_invalid") from None
        # `self.reference` is in the stored spelling; the page emits its own.
        if (context_refs.stored(memory_refs.ref_from_markdown(text)) != self.reference
                or vault.content_hash(text) != self.fence.source_hash):
            raise self.stale
        try:
            stored = dict(source_capture.validate_identity(fields.get("source_identity")))
        except source_capture.SourceCaptureError:
            stored = None
        if stored != self.identity:
            raise OpError("SOURCE_ERASURE_TARGET_MISMATCH", "the Source reference belongs to another identity")

    def _stands_alone(self, conn: Connection, found: removal_set.SourceSet) -> None:
        confirmed = found.confirmed
        own = memory_refs.parse_memory_ref(self.reference)
        if found.identities - {own} or any(identity not in (None, own) for _sha256, identity in confirmed.parts.values()):
            raise _dependent("another page belongs to the same Source, such as a correction or its comments")
        if confirmed.rewrites:
            raise _dependent("another page holds a copy of this Source's text")
        if found.shared:
            raise _dependent("another Source files the same original")
        if _linking(conn, (*confirmed.pages, *confirmed.parts)):
            raise _dependent("another page links to this Source incarnation")

    def run(self) -> tuple[str, dict[str, Any], str | None]:
        """Advance the erasure and return its status, its components and the reason of a missing proof."""
        manifest = self.custody()
        marker = _marker(self.root, self.reference)
        if manifest is None:
            if marker is None and self._held():
                raise OpError("SOURCE_ERASURE_NOT_ENROLLED", "this Source is outside erasure custody")
            return "unknown", {}, "custody_missing"
        retired = manifest.retirement
        if retired is not None and retired.complete:
            return "complete", self._components(cleared=True, attempts=True, logs=True), None
        if marker is None:
            try:
                self._remove()
            except Unproven as missing:
                return "unknown", {}, missing.reason
            marker = _marker(self.root, self.reference)
        if retired is None:
            # After the commit: a stop between the two leaves the marker, and the next call comes here again.
            source_custody.retire(self.root, self.reference, self.fence)
        components = self._components(
            cleared=marker is None or marker.state == removal.REMOVED,
            attempts=self.attempts.retire_allocations(self.reference),
            # Without content-private logging, process logs may name the page; no owner can prove their absence.
            logs=privacy_log.content_private_logging_enabled(),
        )
        states = {item["state"] for item in components.values()}
        status = "pending" if "pending" in states else "unknown" if "unknown" in states else "complete"
        if status == "complete":
            source_custody.retire(self.root, self.reference, self.fence.model_copy(update={"complete": True}))
        return status, components, None

    def _held(self) -> bool:
        identity = memory_refs.parse_memory_ref(self.reference)
        held = memory_refs.paths_for_ids_read_only(self.root, [identity])
        return held is not None and bool(held.get(identity))

    def _remove(self) -> None:
        with removal.reader(self.root) as conn:
            assert conn is not None
            confirmed = self.independent(conn)
        if confirmed is None:
            return

        def reread(tx: Connection) -> removal.Confirmed:
            # The commit asks everything again, so a link that another writer saved in between is a refusal.
            if (now := self.independent(tx)) is None:
                raise Unproven("custody_missing")
            return now

        removal.remove(self.root, confirmed, reread=reread)

    @staticmethod
    def _components(*, cleared: bool, attempts: bool, logs: bool) -> dict[str, Any]:
        def one(done: bool) -> dict[str, Any]:
            return {"state": "acknowledged" if done else "pending"}

        return {
            "canonical": one(True), "copies": one(cleared), "attempts": one(attempts), "derived": one(cleared),
            "caches": one(cleared),
            "host_logs": one(True) if logs else {"state": "unknown", "reason": "logs_not_content_private"},
        }

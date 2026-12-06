"""Give a Markdown original that an earlier release stored as `.md.bin` its searchable text.

An earlier release stored a captured `.md` original under `<name>.md.bin` and declared no media type, so the
media worker never extracted it and search saw only the page's title. New captures store `.md.txt` and
declare text. The owner starts this job to repair the pages the older rule left. It adds `media_type: text`
and `extracted_by: pending` to each page in place, through the writer that the media pipeline uses, and queues
one text extraction job per page. The stored bytes, the stored name and the page path never change, so every
link and path-keyed row stays valid.

Before it writes a page the job appends the page's earlier `media_type` and `extracted_by` to
`markdown-original-repair.jsonl` in the vault's state folder, and after the commit it appends a marker line.
The record holds no page text, because it lies outside the erasure of a captured Source. The file only grows:
a page keeps the one line it was first recorded with, so a rerun never replaces the earlier state with a
repaired one. A run that finds a line with no marker settles it from the page's current state. A page that
declares text but is still pending with no live job, or whose job failed, is repaired again, so a rerun
finishes what a crash or a failed extraction left.
"""

from __future__ import annotations

import json
import os
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import (
    access,
    foreground_priority,
    maintenance_jobs,
    media_bindings,
    media_jobs,
    media_processing,
    memory_refs,
    originals,
    preserve,
    reserved_paths,
    state_paths,
    vault,
)
from .capture_backfill import CHANGED_WHILE_READ, FOLDER_MOVED, RETIREMENT_UNCONFIRMED
from .cli_ops import OpError
from .vault_store import read

MODE = "markdown-originals"
_OPERATION = "markdown_original_repair_chunk"
RECORD_FILE = "markdown-original-repair.jsonl"
#: Pages that a preview lists by path, for the pages to repair and for the skipped pages each. The report
#: always carries the exact counts.
LISTED_PAGES = 200

#: The stored name that captures gave a Markdown original before `.md.txt`. A closed historical naming rule:
#: the capture path no longer writes it, and no registry or vault defines it.
LEGACY_SUFFIX = ".md.bin"
_PAGE_SUFFIX = LEGACY_SUFFIX + ".md"
#: The media kind that `media_types.media_type_for` gives a `.txt` file, which the worker extracts by its bytes.
TEXT_KIND = "text"

ORIGINAL_NOT_AVAILABLE = "the original is not available on this server"
UNREPAIRABLE_STATE = "the page declares a media type or extraction state that this repair does not change"
JOB_NOT_RESETTABLE = "the failed extraction job is one that the media job store does not reset"

#: What a page's `extracted_by` says about its text.
EXTRACTED, PENDING, FAILED = "extracted", "pending", "failed"
#: What the repair does about the job of a page it writes: queue a new row, or reset the failed one.
QUEUE, RESET = "queue", "reset"
_BEFORE, _COMMITTED = "before", "committed"
_PROGRESS_PAGES = 50
_FIELD_LIMIT = 120


@dataclass(frozen=True)
class _Evidence:
    """What the record keeps about a page besides its text."""

    exomem_id: str | None
    evidence_file: str
    original_sha256: str | None
    #: The page's `media_type` and `extracted_by` before the repair; None when the page declares none.
    media_type: str | None
    extracted_by: str | None


@dataclass
class _Held:
    """One page's first record line: the page's text hash then, and whether a commit marker settles it."""

    run_id: str
    page_sha256: str
    committed: bool = False


@dataclass
class _Plan:
    """What one pass over the pages found: the pages to repair, and every other legacy page with its reason."""

    pages: list[tuple[str, Path, str]] = field(default_factory=list)
    actions: dict[str, str] = field(default_factory=dict)
    evidence: dict[str, _Evidence] = field(default_factory=dict)
    already_extracted: int = 0
    in_progress: int = 0
    skipped: dict[str, int] = field(default_factory=dict)
    listed: list[tuple[str, str]] = field(default_factory=list)
    to_repair_listed: list[str] = field(default_factory=list)
    #: The recorded pages by their current `extracted_by`, and what each unsettled line's page looks like now.
    recorded: dict[str, int] = field(default_factory=dict)
    unsettled: dict[str, tuple[str, str | None]] = field(default_factory=dict)

    def skip(self, page: str, reason: str) -> None:
        self.skipped[reason] = self.skipped.get(reason, 0) + 1
        if len(self.listed) < LISTED_PAGES:
            self.listed.append((page, reason))

    def entries(self) -> list[tuple[str, str, str]]:
        """What the `plan_id` binds: each page to repair, the text it is repaired from and what happens to its job."""
        return [(rel, digest, self.actions[rel]) for rel, _path, digest in self.pages]


class _Record:
    """The append-only record of the pages this job has written, in the vault's state folder."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.path = state_paths.vault_state_dir(root) / RECORD_FILE

    def held(self) -> dict[str, _Held]:
        """Each recorded page's first line and whether a marker settles it; an unreadable line is no line."""
        held: dict[str, _Held] = {}
        try:
            lines = self.path.read_text(encoding="utf-8").splitlines()
        except FileNotFoundError:
            return held
        for text in lines:
            try:
                line = json.loads(text)
            except ValueError:
                continue  # a line that a crash cut short
            if not isinstance(line, dict) or not isinstance(line.get("path"), str):
                continue
            if line.get("kind") == _BEFORE:
                held.setdefault(line["path"], _Held(str(line.get("run_id")), str(line.get("page_sha256_before"))))
            elif line.get("kind") == _COMMITTED and line["path"] in held:
                held[line["path"]].committed = True
        return held

    def append(self, lines: list[dict[str, Any]]) -> None:
        """Append the lines and reach the disk before returning, so a line exists before the page it describes changes."""
        state_paths.ensure_vault_state_dir(self.root)
        payload = "".join(json.dumps(line, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n" for line in lines)
        descriptor = os.open(self.path, os.O_RDWR | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            if os.fstat(descriptor).st_size:
                os.lseek(descriptor, -1, os.SEEK_END)
                if os.read(descriptor, 1) != b"\n":
                    payload = "\n" + payload  # a line cut short by a crash must not swallow the first new one
            os.write(descriptor, payload.encode("utf-8"))
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


def repair(vault_root: Path, *, dry_run: bool = True, plan_id: str | None = None) -> dict:
    """Preview, or give each Markdown original stored as `.md.bin` its text.

    The owner alone runs it. A write that names a `plan_id` refuses a plan that changed since its preview.
    """
    root = Path(vault_root).resolve()
    maintenance_jobs.require_owner(root)
    maintenance_jobs.checkpoint("planning")
    held = _Record(root).held()
    try:
        plan = _plan(root, held)
    except reserved_paths.ReservedPathLeafError as error:
        # A page that changed is a skip, not this: what is left is a folder that moved, a linked item, or a failed read.
        if error.code in reserved_paths.CHANGE_CODES:
            message, fix = (
                "a folder was moved or removed while this run read the pages, so it stopped and changed no page",
                "Run the preview again.",
            )
        elif error.code in ("UNSAFE_PATH", "RESERVED_PATH"):  # a linked item, or a name the walk must not read
            message, fix = (
                "the vault holds a linked file or folder, or a name this run cannot read safely, "
                "so it stopped and changed no page",
                "Replace any linked file or folder in the vault with the item itself, then run the preview again.",
            )
        else:
            message, fix = (
                f"the file system refused a read of the vault ({error.code}), so this run stopped and changed no page",
                "Run the preview again. If it stops the same way, check that this service can read every vault folder.",
            )
        raise OpError(error.code, message, fix, details={"status": "terminal", "committed": False}) from error
    fresh = maintenance_jobs.plan_identity(MODE, {}, plan.entries())
    report: dict[str, Any] = {
        "dry_run": dry_run,
        "plan_id": fresh,
        "to_repair": len(plan.pages),
        "to_repair_listed": plan.to_repair_listed,
        "already_extracted": plan.already_extracted,
        "in_progress": plan.in_progress,
        "skipped": dict(plan.skipped),
        "skipped_listed": [{"path": page, "reason": reason} for page, reason in plan.listed],
        "recorded": _recorded_report(plan, held),
    }
    if dry_run:
        maintenance_jobs.record_planned((rel, plan.actions[rel]) for rel, _path, _digest in plan.pages)
        maintenance_jobs.record_planned(plan.listed, kind=maintenance_jobs.SKIPPED_PAGE)
        return report
    if plan_id is not None:
        maintenance_jobs.require_current_plan(MODE, plan_id, fresh, "the Markdown originals that lack their text")
    return {**report, "plan_id": plan_id or fresh, **_write(root, plan, held)}


def _plan(root: Path, held: dict[str, _Held]) -> _Plan:
    # One store snapshot answers the page census and each original's state, so the plan names one revision.
    with read.request_snapshot(root, holder="markdown_original_repair"):
        return _read_plan(root, held)


def _read_plan(root: Path, held: dict[str, _Held]) -> _Plan:
    plan = _Plan()
    archive = originals.ArchiveReads(root)
    jobs = media_jobs.MediaJobStore(root, create=False) if media_jobs.job_store_path(root).is_file() else None
    # Only pages named like the legacy ones are read: a store-mode vault selects them by path, a file-mode walk by name.
    pages = media_bindings._pages(  # noqa: SLF001 - the census's page source
        root, join_request=True, name_suffix=_PAGE_SUFFIX,
        changed=lambda rel, kind: plan.skip(rel, FOLDER_MOVED if kind == "directory" else CHANGED_WHILE_READ),
    )
    for read_so_far, (rel, body) in enumerate(foreground_priority.yielding_in_bulk(pages)):
        if read_so_far % _PROGRESS_PAGES == 0:
            maintenance_jobs.checkpoint("reading pages", read_so_far)
        data = bytes(body)
        try:
            text = data.decode("utf-8")
            fields, _body, marker = vault.parse_frontmatter(text, custody=True)
        except (UnicodeError, vault.FrontmatterError):
            continue
        if rel in held:
            state = _extraction(text, fields)
            plan.recorded[state or "not_repaired"] = plan.recorded.get(state or "not_repaired", 0) + 1
            if not held[rel].committed:
                plan.unsettled[rel] = (vault.content_hash(text), fields.get("media_type"))
        original = originals.bound_path(fields) if marker is not None else None
        # The page owns a `.md.bin` file that a `.md` original became; a user's own `x.md.bin` records no `.md` original.
        if original is None or not original.endswith(LEGACY_SUFFIX):
            continue
        if not str(fields.get("original_filename") or "").lower().endswith(".md"):
            continue
        try:
            snapshot = originals.original_state(root, original, companions={rel: data}, archive=archive)
        except originals.RetirementUnconfirmed as error:
            if error.companion == rel:
                plan.skip(rel, RETIREMENT_UNCONFIRMED)
            continue
        except (ValueError, reserved_paths.ReservedPathLeafError):
            continue  # an unsafe or unreadable binding is no companion here; the media store reports it
        if snapshot.sidecar_path != root / rel:
            continue  # the page names an original whose companion is another page: a history or copy
        _plan_page(root, plan, rel, text, fields, original, jobs)
    return plan


def _plan_page(
    root: Path, plan: _Plan, rel: str, text: str, fields: dict[str, Any], original: str, jobs: media_jobs.MediaJobStore | None,
) -> None:
    declared = fields.get("media_type")
    state = _extraction(text, fields) if declared else None
    if declared and not (declared == TEXT_KIND and state in (PENDING, FAILED)):
        if declared == TEXT_KIND and state == EXTRACTED:
            plan.already_extracted += 1
        else:
            plan.skip(rel, UNREPAIRABLE_STATE)
        return
    # Only a page that already declares text has a row to wait for or to reset. A live row is the worker's; a failed one is reset.
    job = jobs.get_by_binary(root / original, media_type=TEXT_KIND, readonly=True) if declared and jobs is not None else None
    if job is not None and job.state != media_jobs.FAILED:
        plan.in_progress += 1
        return
    # The write resets a failed row through `retry`, so the plan asks `retry`'s own rule before it promises the reset.
    if job is not None and not jobs.can_retry(root / original, media_type=TEXT_KIND, include_failed=True):
        plan.skip(rel, JOB_NOT_RESETTABLE)
        return
    if not originals.available(root, root / original):
        plan.skip(rel, ORIGINAL_NOT_AVAILABLE)
        return
    if (reason := access.writable_reason(root, rel)) is not None:
        plan.skip(rel, reason)
        return
    plan.pages.append((rel, root / rel, vault.content_hash(text)))
    if len(plan.to_repair_listed) < LISTED_PAGES:
        plan.to_repair_listed.append(rel)
    plan.actions[rel] = QUEUE if job is None else RESET
    identity = memory_refs.read_identity(fields)
    plan.evidence[rel] = _Evidence(
        identity.raw if identity.status in ("valid", "malformed") else None,
        original, _original_sha256(fields),
        _earlier_value(fields.get("media_type")), _earlier_value(fields.get("extracted_by")),
    )


def _extraction(text: str, fields: dict[str, Any]) -> str | None:
    """What the page holds: extracted text, a pending or a failed extraction; None when it holds none of these."""
    if media_processing.has_completed_transcript(text, media_type=TEXT_KIND):
        return EXTRACTED
    engine = str(fields.get("extracted_by") or "").strip().lower()
    if engine == "pending":  # the sidecar schema's own closed state: the worker has not run
        return PENDING
    return FAILED if engine.startswith("failed") else None


def _earlier_value(value: object) -> str | None:
    """A field's value as the record keeps it: null when the page declares none, and cut short as a token never is."""
    return None if value is None else str(value)[:_FIELD_LIMIT]


def _original_sha256(fields: dict[str, Any]) -> str | None:
    digest = fields.get("binary_sha256")
    return digest if isinstance(digest, str) else None


def _recorded_report(plan: _Plan, held: dict[str, _Held]) -> dict[str, Any]:
    """For the pages this job recorded: how many hold text, wait or failed, now; and the pages it cannot see now."""
    seen = sum(plan.recorded.values())
    return {
        "pages": len(held),
        EXTRACTED: plan.recorded.get(EXTRACTED, 0),
        PENDING: plan.recorded.get(PENDING, 0),
        FAILED: plan.recorded.get(FAILED, 0),
        "not_repaired": plan.recorded.get("not_repaired", 0),
        "page_not_found": len(held) - seen,
    }


def _write(root: Path, plan: _Plan, held: dict[str, _Held]) -> dict[str, int]:
    record = _Record(root)
    _settle(record, plan, held)
    applying = _Apply(root, plan, held, record)
    committed, moved = maintenance_jobs.commit_pages(
        root, _OPERATION, plan.pages, applying.rewrite, commit=applying.commit,
    )
    return {
        "updated": len(committed), "skipped_changed": len(moved),
        "queued": applying.queued, "reset": applying.reset, "job_not_reset": applying.not_reset,
    }


def _settle(record: _Record, plan: _Plan, held: dict[str, _Held]) -> None:
    """Mark the lines of an earlier run whose page changed and now declares text: its commit happened."""
    marks = []
    for rel, (digest, declared) in plan.unsettled.items():
        if digest != held[rel].page_sha256 and declared == TEXT_KIND:
            marks.append({"kind": _COMMITTED, "committed": True, "path": rel, "run_id": held[rel].run_id})
            held[rel].committed = True
    if marks:
        record.append(marks)


class _Apply:
    """One write's page rewrite and commit: record the earlier text, commit, mark the record, then queue the jobs."""

    def __init__(self, root: Path, plan: _Plan, held: dict[str, _Held], record: _Record) -> None:
        self.root, self.plan, self.held, self.record = root, plan, held, record
        self.run_id = maintenance_jobs.current_run_id() or uuid.uuid4().hex
        self.before: dict[str, str] = {}
        self.store: media_jobs.MediaJobStore | None = None
        self.queued = self.reset = self.not_reset = 0

    def rewrite(self, rel: str, text: str) -> str:
        self.before[rel] = text
        text = preserve._set_frontmatter_field(text, "media_type", TEXT_KIND)  # noqa: SLF001 - the sidecar's own field writer
        return preserve._set_frontmatter_field(text, "extracted_by", PENDING)  # noqa: SLF001

    def commit(self, writes: list[vault.PlannedWrite]) -> object:
        pages = {write.path.relative_to(self.root).as_posix(): write for write in writes}
        changing = [rel for rel, write in pages.items() if write.content != self.before[rel]]
        # A page is recorded once, with the text it had before this job first changed it.
        first = [rel for rel in changing if rel not in self.held]
        if first:
            self.record.append([self._before_line(rel) for rel in first])
            for rel in first:
                self.held[rel] = _Held(self.run_id, vault.content_hash(self.before[rel]))
        written = None
        if changing:
            written = preserve.commit_media_sidecar_writes(self.root, tuple(pages[rel] for rel in changing))
        unmarked = [rel for rel in pages if rel in self.held and not self.held[rel].committed]
        if unmarked:
            self.record.append([
                {"kind": _COMMITTED, "committed": True, "path": rel, "run_id": self.held[rel].run_id} for rel in unmarked
            ])
            for rel in unmarked:
                self.held[rel].committed = True
        for rel in pages:
            self._queue(rel)
        return written

    def _before_line(self, rel: str) -> dict[str, Any]:
        evidence = self.plan.evidence[rel]
        return {
            "kind": _BEFORE, "committed": False, "run_id": self.run_id, "path": rel,
            "exomem_id": evidence.exomem_id, "evidence_file": evidence.evidence_file,
            "original_sha256": evidence.original_sha256,
            "page_sha256_before": vault.content_hash(self.before[rel]),
            "media_type_before": evidence.media_type, "extracted_by_before": evidence.extracted_by,
        }

    def _queue(self, rel: str) -> None:
        action = self.plan.actions[rel]
        if self.store is None:
            self.store = media_jobs.MediaJobStore(self.root)
        binary = self.root / self.plan.evidence[rel].evidence_file
        if action == RESET:
            # The store merges an enqueue into a failed row without leaving it failed's state, so the row is reset by binary.
            if self.store.retry(include_failed=True, binary_path=binary, media_type=TEXT_KIND):
                self.reset += 1
            else:
                self.not_reset += 1
            return
        self.store.enqueue(media_jobs.MediaJob(binary_path=binary, sidecar_path=self.root / rel, media_type=TEXT_KIND))
        self.queued += 1

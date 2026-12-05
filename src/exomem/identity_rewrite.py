"""The governed rename of every note's stored identity key, and the same job in reverse.

`rewrite-identity` renames `exomem_id` to `evermatter_id` in each note and evidence sidecar; a note
that holds both keys with one value loses the old key. `rollback-identity` renames the key back,
only in the pages that a rewrite wrote and only while they are still as that rewrite left them.
Both follow `backfill-ids`: a preview lists the pages and gives a `plan_id`, and a start with that
`plan_id` commits them through `maintenance_jobs.commit_pages`, which reads each page again under
the boundary and skips one that changed. Only the key's name changes; the value, and so every
reference to the note, keeps the bytes it had.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import maintenance_jobs, memory_refs, originals, preserve, record_formats, state_paths
from . import vault as vault_module

REWRITE_MODE = "rewrite-identity"
ROLLBACK_MODE = "rollback-identity"
RECORD_FILE = "identity-rewrite.jsonl"

#: What the job does to one page: rename its key, or drop the old key beside an equal new one.
RENAME, DROP = "rename", "drop"
EDITED_SINCE_REWRITE = "edited since the rewrite"
GONE_SINCE_REWRITE = "no longer in the vault since the rewrite"
NOT_CHANGEABLE_IN_PLACE = "the identity key cannot be changed in place"


@dataclass(frozen=True)
class _Direction:
    """One of the two jobs: the key a page holds before, the key it holds after."""

    mode: str
    source: str
    destination: str
    operation: str
    #: A rollback acts only on pages that the record names.
    recorded: bool = False


_REWRITE = _Direction(
    REWRITE_MODE, memory_refs.LEGACY_ID_FIELD, memory_refs.ID_FIELD, "identity_rewrite_chunk"
)
_ROLLBACK = _Direction(
    ROLLBACK_MODE,
    memory_refs.ID_FIELD,
    memory_refs.LEGACY_ID_FIELD,
    "identity_rollback_chunk",
    recorded=True,
)


@dataclass(frozen=True)
class _Held:
    """What the record holds about a page a rewrite wrote: the text hash it read and wrote."""

    before: str
    after: str


class _Record:
    """The append-only record of the pages a rewrite wrote, in the vault's state folder.

    A rollback keeps no copy of any page, so this record is how it tells a page still as the
    rewrite left it from one edited since. It does not depend on a job, so a rewrite that the
    local command ran has one too.
    """

    def __init__(self, root: Path) -> None:
        self.root = root
        self.path = state_paths.vault_state_dir(root) / RECORD_FILE

    def held(self) -> dict[str, _Held]:
        """Each page's latest rewrite that no rollback settled; a cut-short line is no line."""
        held: dict[str, _Held] = {}
        try:
            lines = self.path.read_text(encoding="utf-8").splitlines()
        except FileNotFoundError:
            return held
        for text in lines:
            try:
                line = json.loads(text)
            except ValueError:
                continue
            if not isinstance(line, dict) or not isinstance(line.get("path"), str):
                continue
            if line.get("kind") == "rewrite":
                held[line["path"]] = _Held(str(line.get("before")), str(line.get("after")))
            elif line.get("kind") == "rollback":
                held.pop(line["path"], None)
        return held

    def append(self, lines: list[dict[str, Any]]) -> None:
        """Append the lines and reach the disk first, so a line precedes its page change."""
        state_paths.ensure_vault_state_dir(self.root)
        payload = "".join(
            json.dumps(line, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
            for line in lines
        )
        descriptor = os.open(self.path, os.O_RDWR | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            if os.fstat(descriptor).st_size:
                os.lseek(descriptor, -1, os.SEEK_END)
                if os.read(descriptor, 1) != b"\n":
                    # A line that a crash cut short must not swallow the first new one.
                    payload = "\n" + payload
            os.write(descriptor, payload.encode("utf-8"))
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


@dataclass
class _Plan:
    """What one pass over the pages found: the pages to change, and every page it names or skips."""

    pages: list[tuple[str, Path, str]] = field(default_factory=list)
    actions: dict[str, str] = field(default_factory=dict)
    sidecars: set[str] = field(default_factory=set)
    #: Notes whose body names the key this job changes, such as a saved query. The job leaves
    #: their text alone.
    naming: list[str] = field(default_factory=list)
    skipped: list[dict[str, str]] = field(default_factory=list)
    #: Recorded pages that still have the text they had before the rewrite reached them.
    not_rewritten: int = 0

    def entries(self) -> list[tuple[str, str, str]]:
        """What the `plan_id` binds: each page to change, its current text hash and its action."""
        return [(rel, digest, self.actions[rel]) for rel, _path, digest in self.pages]


def _action(frontmatter: dict[str, Any], direction: _Direction) -> tuple[str | None, str | None]:
    """`(action, None)` for a page to change, `(None, reason)` to list one, else `(None, None)`."""
    source, destination = direction.source, direction.destination
    if source not in frontmatter:
        return None, None
    held = memory_refs.read_identity(frontmatter)
    # Two different values are an identity conflict that only the owner can settle: never pick one.
    if held.status == "conflict":
        return None, "conflicting identity keys"
    if held.status == "malformed":
        return None, "malformed identity"
    destination_empty = destination in frontmatter and frontmatter[destination] is None
    if frontmatter[source] is None or destination_empty:
        return None, f"empty {source}"
    return (DROP if destination in frontmatter else RENAME), None


def _edited(
    raw: str, frontmatter: dict[str, Any], direction: _Direction, action: str
) -> str | None:
    """The page text with its identity key renamed or dropped and every other byte as written.

    None when the key cannot be changed in place, or when the result would not hold exactly the
    frontmatter that the page held with the key renamed or dropped.
    """
    source, destination = direction.source, direction.destination
    try:
        if action == DROP:
            text = record_formats.splice_markdown_frontmatter(raw, {}, delete_fields=(source,))
        else:
            text = _renamed(raw, source, destination)
    except record_formats.FrontmatterSpliceError:
        return None
    if text is None:
        return None
    expected = {
        (destination if key == source else key): value
        for key, value in frontmatter.items()
        if not (action == DROP and key == source)
    }
    return text if vault_module.parse_frontmatter(text)[0] == expected else None


def _renamed(raw: str, source: str, destination: str) -> str | None:
    """`raw` with the key `source` spelled `destination`, at the span the parser reports for it."""
    match = vault_module._FM_PATTERN.match(raw)  # noqa: SLF001 - the frontmatter parser's own block pattern
    if match is None:
        return None
    block = match.group(1)
    start = record_formats.frontmatter_entry_spans(block)[source][0]
    if not block.startswith(source, start):
        return None  # a quoted key: its bytes are not the name
    at = match.start(1) + start
    return raw[:at] + destination + raw[at + len(source) :]


def _plan(root: Path, direction: _Direction, held: dict[str, _Held]) -> _Plan:
    plan = _Plan()
    seen: set[str] = set()
    for page in memory_refs.governed_pages(root, plan.skipped):
        rel, frontmatter = page.rel, page.frontmatter
        # A literal search for the closed key name this job changes, not a reading of meaning.
        if direction.source in page.body:
            plan.naming.append(rel)
        if frontmatter is None:
            continue
        digest = vault_module.content_hash(page.raw)
        if direction.recorded:
            entry = held.get(rel)
            if entry is None:
                continue
            seen.add(rel)
            if digest == entry.before:
                plan.not_rewritten += 1
                continue
            if digest != entry.after:
                plan.skipped.append({"path": rel, "reason": EDITED_SINCE_REWRITE})
                continue
        action, reason = _action(frontmatter, direction)
        if action is not None:
            reason = memory_refs.write_refusal(root, rel)
            if reason is None and _edited(page.raw, frontmatter, direction, action) is None:
                reason = NOT_CHANGEABLE_IN_PLACE
        if reason is not None:
            plan.skipped.append({"path": rel, "reason": reason})
        if action is None or reason is not None:
            continue
        plan.pages.append((rel, page.path, digest))
        plan.actions[rel] = action
        if originals.bound_path(frontmatter) is not None:
            plan.sidecars.add(rel)
    if direction.recorded:
        listed = {item["path"] for item in plan.skipped}
        plan.skipped.extend(
            {"path": rel, "reason": GONE_SINCE_REWRITE} for rel in sorted(set(held) - seen - listed)
        )
    return plan


class _Apply:
    """One job's page rewrite and commit: record the rewrite, write the pages, settle a rollback."""

    def __init__(self, root: Path, direction: _Direction, plan: _Plan, record: _Record) -> None:
        self.root, self.direction, self.plan, self.record = root, direction, plan, record
        self.run_id = maintenance_jobs.current_run_id() or ""

    def rewrite(self, rel: str, text: str) -> str:
        frontmatter = vault_module.parse_frontmatter(text)[0]
        edited = _edited(text, frontmatter, self.direction, self.plan.actions[rel])
        # The page has the text it was planned from, so the edit that planning proved exists.
        return text if edited is None else edited

    def commit(self, writes: list[vault_module.PlannedWrite]) -> object:
        changing = [
            write
            for write in writes
            if vault_module.content_hash(write.content) != write.expected_hash
        ]
        if not changing:
            return None
        rels = {write.path: write.path.relative_to(self.root).as_posix() for write in changing}
        if not self.direction.recorded:
            # The line exists before the page changes: a crash leaves a line for a page that kept
            # its old text, which a rollback reads as not reached, never as edited.
            self.record.append(
                [
                    {
                        "kind": "rewrite",
                        "run_id": self.run_id,
                        "path": rels[write.path],
                        "before": write.expected_hash,
                        "after": vault_module.content_hash(write.content),
                    }
                    for write in changing
                ]
            )
        sidecars = tuple(write for write in changing if rels[write.path] in self.plan.sidecars)
        notes = [write for write in changing if rels[write.path] not in self.plan.sidecars]
        if notes:
            vault_module.batch_atomic_write(notes, vault_root=self.root)
        written = None
        if sidecars:
            # An evidence sidecar publishes through its catalog tuple, as every other writer does.
            written = preserve.commit_media_sidecar_writes(self.root, sidecars)
        if self.direction.recorded:
            self.record.append(
                [
                    {"kind": "rollback", "run_id": self.run_id, "path": rels[write.path]}
                    for write in changing
                ]
            )
        return written


def run(vault_root: Path, mode: str, *, dry_run: bool = True, plan_id: str | None = None) -> dict:
    """Preview, or apply, the rewrite or its rollback.

    A write that names a `plan_id` refuses a plan that changed since its preview.
    """
    direction = _ROLLBACK if mode == ROLLBACK_MODE else _REWRITE
    root = Path(vault_root).resolve()
    maintenance_jobs.checkpoint("planning")
    record = _Record(root)
    plan = _plan(root, direction, record.held() if direction.recorded else {})
    fresh = maintenance_jobs.plan_identity(direction.mode, {}, plan.entries())
    report: dict[str, Any] = {
        "dry_run": dry_run,
        "plan_id": fresh,
        "would_update": [rel for rel, _path, _digest in plan.pages],
        "updated": [],
        "body_names_key": plan.naming,
        "skipped": plan.skipped,
    }
    if direction.recorded:
        report["not_rewritten"] = plan.not_rewritten
    if dry_run:
        maintenance_jobs.record_planned(
            (rel, plan.actions[rel]) for rel, _path, _digest in plan.pages
        )
        maintenance_jobs.record_planned(
            ((rel, None) for rel in plan.naming), kind=maintenance_jobs.BODY_NAMES_KEY
        )
        maintenance_jobs.record_planned(
            ((item["path"], item["reason"]) for item in plan.skipped),
            kind=maintenance_jobs.SKIPPED_PAGE,
        )
        return report
    if plan_id is not None:
        maintenance_jobs.require_current_plan(
            direction.mode, plan_id, fresh, f"the pages that hold {direction.source}"
        )
    applying = _Apply(root, direction, plan, record)
    # Each batch's write fan-out refreshes the reference index for the pages it wrote.
    committed, changed = maintenance_jobs.commit_pages(
        root,
        direction.operation,
        plan.pages,
        applying.rewrite,
        receipt_value=plan.actions.__getitem__,
        commit=applying.commit,
    )
    return {**report, "updated": committed, "skipped_changed": changed}

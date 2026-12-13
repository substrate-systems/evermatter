"""The governed rename of every note's stored identity key, and the same job in reverse.

`rewrite-identity` renames `exomem_id` to `evermatter_id` in each note and evidence sidecar; a note
that holds both keys with one value loses the old key. `rollback-identity` renames the key back,
only in the notes that a rewrite wrote on this machine for this vault folder, and only while they
are still as that rewrite left them. A page that holds only `evermatter_id` and has no record line
is listed as not recorded, never counted as nothing to undo.
Both follow `backfill-ids`: a preview lists the pages and gives a `plan_id`, and a start with that
`plan_id` commits them through `maintenance_jobs.commit_pages`, which reads each page again under
the boundary and skips one that changed. Only the key's name changes; the value, and so every
reference to the note, keeps the bytes it had.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import (
    cloud_cell,
    foreground_priority,
    maintenance_jobs,
    memory_refs,
    originals,
    preserve,
    record_formats,
)
from . import vault as vault_module
from .cli_ops import OpError
from .page_journal import PageJournal

REWRITE_MODE = "rewrite-identity"
ROLLBACK_MODE = "rollback-identity"
RECORD_FILE = "identity-rewrite.jsonl"

_CLOUD_OPERATOR_WRITE: ContextVar[bool] = ContextVar("cloud_operator_identity_rewrite", default=False)
CLOUD_OPERATOR_SURFACE = "cloud-identity-operator"


@contextmanager
def cloud_operator_write() -> Iterator[None]:
    """Admit the leaf of the cell-local operator job for this invocation."""
    scope = _CLOUD_OPERATOR_WRITE.set(True)
    try:
        yield
    finally:
        _CLOUD_OPERATOR_WRITE.reset(scope)

#: What the job does to one page: rename its key, or drop the old key beside an equal new one.
RENAME, DROP = "rename", "drop"
EDITED_SINCE_REWRITE = "edited since the rewrite"
GONE_SINCE_REWRITE = (
    "no page holds its identity now: it was deleted, or its identity key changed since the rewrite"
)
NOT_CHANGEABLE_IN_PLACE = "the identity key cannot be changed in place"
DUPLICATE_ID = "another note holds the same id; fix the duplicate first"
HOLDS_OLD_KEY = (
    "holds exomem_id only: the rewrite never renamed it, or an earlier rollback restored it"
)
NOT_RECORDED = (
    "the rewrite on this machine has no record of this page: another computer may have "
    "rewritten it, the vault folder may have moved, the state folder may have been reset, "
    "or a writer may have created it with the new key; the rollback leaves it as it is"
)
CLOUD_START_REFUSED = (
    "A start of this plan is refused on a Cloud vault: Evermatter runs this rename on each "
    "Cloud vault itself, after it sends a notice to the vault's users. Do not start it."
)
RELEASE_PRECONDITION = (
    "Run the rewrite only after every computer that shares this vault runs the Evermatter "
    "release that writes evermatter_id, or a later one. An older computer does not read "
    "evermatter_id: it sees every renamed note as having no identity, and its backfill-ids "
    "would stamp a second, different exomem_id on it."
)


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
    """What the record holds about a note a rewrite wrote: its path then, and the text hashes."""

    #: The path at the rewrite. The note may have moved since, so the identity finds it, not this.
    path: str
    before: str
    after: str


class _Record(PageJournal):
    """The append-only record of the notes a rewrite wrote, in the vault's state folder.

    A rollback keeps no copy of any page, so this record is how it tells a page still as the
    rewrite left it from one edited since. It does not depend on a job, so a rewrite that the
    local command ran has one too. Each line names the note by its identity value, which a move
    does not change, and the state folder is keyed by the vault folder's path on one machine:
    a rollback elsewhere has no record.
    """

    def __init__(self, root: Path) -> None:
        super().__init__(root, RECORD_FILE)

    def held(self) -> dict[str, _Held]:
        """Each note's latest rewrite that no rollback settled, by the note's identity."""
        held: dict[str, _Held] = {}
        for line in self.lines():
            identity = line.get("id")
            if not isinstance(identity, str):
                continue  # not a line this reader wrote
            if line.get("kind") == "rewrite":
                held[identity] = _Held(
                    line["path"], str(line.get("before")), str(line.get("after"))
                )
            elif line.get("kind") == "rollback":
                held.pop(identity, None)
        return held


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
    #: Files or directories the key-reference scan could not read.
    body_scan_unreadable: set[str] = field(default_factory=set)
    #: Recorded pages that still have the text they had before the rewrite reached them.
    not_rewritten: list[str] = field(default_factory=list)
    #: A rollback's pages that hold only `evermatter_id` while no record line names their note.
    not_recorded: list[str] = field(default_factory=list)

    def withdraw(self, rels: set[str]) -> None:
        """Drop what the pass decided for these pages, so the caller lists each once."""
        self.pages = [page for page in self.pages if page[0] not in rels]
        for rel in rels:
            self.actions.pop(rel, None)
            self.sidecars.discard(rel)
        self.skipped = [item for item in self.skipped if item["path"] not in rels]
        self.not_recorded = [rel for rel in self.not_recorded if rel not in rels]
        self.not_rewritten = [rel for rel in self.not_rewritten if rel not in rels]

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
    empty = [
        key for key in (source, destination) if key in frontmatter and frontmatter[key] is None
    ]
    if empty:
        return None, "empty " + " and ".join(empty)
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
    span = record_formats.frontmatter_entry_spans(block).get(source)
    if span is None:
        return None  # the parser reads the key but no entry spells it: a YAML merge key supplies it
    if not block.startswith(source, span[0]):
        return None  # a quoted key: its bytes are not the name
    at = match.start(1) + span[0]
    return raw[:at] + destination + raw[at + len(source) :]


def _outside_notes_naming(root: Path, key: str, unreadable: set[str]) -> Iterator[str]:
    """The notes outside the managed root whose body names `key`, such as a Dataview dashboard.

    The job leaves them alone, but a query in one stops matching once the key is renamed. This is
    the walk of the whole vault that the link scans use, and it yields to a foreground read. A
    file that cannot be read is counted in `unreadable`, not listed as a skipped page: the job
    never writes outside the managed root.
    """
    from .vault_store import mode, ownership

    skip = None
    if mode.store_mode_for_reads(root):
        owns_page = ownership.page_classifier()

        # The store supplied the governed bytes. Its projections can be absent or stale.
        def skip_projection(path: Path) -> bool:
            return owns_page(vault_module.relative_posix(path, root))

        skip = skip_projection

    def report_unreadable(path: Path) -> None:
        unreadable.add(vault_module.relative_posix(path, root))

    for path in foreground_priority.yielding_in_bulk(
        vault_module.walk_vault_md(root, skip=skip, on_unreadable=report_unreadable)
    ):
        rel = vault_module.relative_posix(path, root)
        if memory_refs.managed_split(rel) is not None:
            continue
        try:
            raw, _guard = vault_module.read_guarded_text(root, path)
        except (OSError, UnicodeDecodeError, vault_module.PathGuardError):
            report_unreadable(path)
            continue
        # A literal search for the closed key name this job changes, not a reading of meaning.
        if key in vault_module.parse_frontmatter(raw)[1]:
            yield rel


def _settled_by_record(
    plan: _Plan,
    page: memory_refs.GovernedPage,
    identity: str | None,
    digest: str,
    held: dict[str, _Held],
    seen: set[str],
    direction: _Direction,
) -> bool:
    """For a rollback: whether the record names this note and the page is as the rewrite left it.

    A page that fails the test is counted or listed here with the reason, and is not changed.
    """
    frontmatter = page.frontmatter or {}
    source, destination = direction.source, direction.destination
    entry = held.get(identity) if identity else None
    if entry is None:
        if identity and source in frontmatter and destination not in frontmatter:
            plan.not_recorded.append(page.rel)
        return False
    seen.add(identity)
    if digest == entry.before:
        plan.not_rewritten.append(page.rel)
    elif source not in frontmatter:
        plan.skipped.append({"path": page.rel, "reason": HOLDS_OLD_KEY})
    elif digest != entry.after:
        plan.skipped.append({"path": page.rel, "reason": EDITED_SINCE_REWRITE})
    else:
        return True
    return False


def _plan(root: Path, direction: _Direction, held: dict[str, _Held]) -> _Plan:
    plan = _Plan()
    seen: set[str] = set()
    holders: dict[str, list[str]] = {}
    for page in memory_refs.governed_pages(root, plan.skipped, on_unreadable=plan.body_scan_unreadable.add):
        rel, frontmatter = page.rel, page.frontmatter
        # A literal search for the closed key name this job changes, not a reading of meaning.
        if direction.source in page.body:
            plan.naming.append(rel)
        if frontmatter is None:
            continue
        identity = memory_refs.read_identity(frontmatter).id
        if identity:
            holders.setdefault(identity, []).append(rel)
        digest = vault_module.content_hash(page.raw)
        if direction.recorded and not _settled_by_record(
            plan, page, identity, digest, held, seen, direction
        ):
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
    plan.naming.extend(_outside_notes_naming(root, direction.source, plan.body_scan_unreadable))
    # Notes that share an id are one ambiguity that only the owner can settle, as `backfill-ids`
    # holds: the job changes neither of them, and the rollback cannot tell which one it wrote.
    shared = {rel for rels in holders.values() if len(rels) > 1 for rel in rels}
    plan.withdraw(shared)
    plan.skipped.extend({"path": rel, "reason": DUPLICATE_ID} for rel in sorted(shared))
    if direction.recorded:
        listed = {item["path"] for item in plan.skipped}
        gone = sorted(entry.path for identity, entry in held.items() if identity not in seen)
        plan.skipped.extend(
            {"path": rel, "reason": GONE_SINCE_REWRITE} for rel in gone if rel not in listed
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
        # Both spellings hold one value, so the rewritten text names the note as the old text did.
        ids = {write.path: memory_refs.identity_from_markdown(write.content) for write in changing}
        if not self.direction.recorded:
            # The line exists before the page changes: a crash leaves a line for a page that kept
            # its old text, which a rollback reads as not reached, never as edited.
            self.record.append(
                [
                    {
                        "kind": "rewrite",
                        "run_id": self.run_id,
                        "id": ids[write.path],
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
                    {
                        "kind": "rollback",
                        "run_id": self.run_id,
                        "id": ids[write.path],
                        "path": rels[write.path],
                    }
                    for write in changing
                ]
            )
        return written


def _on_cloud() -> bool:
    return cloud_cell.cloud_mode_enabled() or cloud_cell.hosted_mode_enabled()


def require_operator_start() -> None:
    # Design D3 and task 3.4: on Cloud the operator runs the rewrite, one cell at a time after a
    # notice to its users. Only the serving process's break-glass control wraps the job leaf.
    if _on_cloud() and not _CLOUD_OPERATOR_WRITE.get():
        raise OpError(
            "IDENTITY_REWRITE_OPERATOR_ONLY",
            "rewrite-identity does not start from a Cloud vault's own tools",
            "Do not retry, and change nothing in the vault: Evermatter runs this rename on each "
            "Cloud vault itself, after it sends a notice to the vault's users. "
            "A preview, and rollback-identity, stay available here.",
            details={"status": "terminal", "committed": False},
        )


def run(vault_root: Path, mode: str, *, dry_run: bool = True, plan_id: str | None = None) -> dict:
    """Preview, or apply, the rewrite or its rollback.

    A write that names a `plan_id` refuses a plan that changed since its preview.
    """
    direction = _ROLLBACK if mode == ROLLBACK_MODE else _REWRITE
    if direction is _REWRITE and not dry_run:
        require_operator_start()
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
        "body_scan_unreadable": len(plan.body_scan_unreadable),
        # The paths, so the owner can find the files the query scan could not read.
        "body_scan_unreadable_paths": sorted(plan.body_scan_unreadable),
        "skipped": plan.skipped,
    }
    if direction.recorded:
        report["not_rewritten"] = len(plan.not_rewritten)
        # Flat keys: a receipt that omits the long path list still keeps the count and the reason.
        report["not_recorded"] = len(plan.not_recorded)
        report["not_recorded_reason"] = NOT_RECORDED
        report["not_recorded_paths"] = plan.not_recorded
    else:
        warnings = {"release_precondition": RELEASE_PRECONDITION}
        if dry_run and _on_cloud():
            warnings["start_refused"] = CLOUD_START_REFUSED
        report["diagnostics"] = warnings
        if dry_run:
            # A compact job reply drops the diagnostics part, so the job status notes them too.
            maintenance_jobs.note(**warnings)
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
        maintenance_jobs.record_planned(
            ((rel, NOT_RECORDED) for rel in plan.not_recorded),
            kind=maintenance_jobs.NOT_RECORDED_PAGE,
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

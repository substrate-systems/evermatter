"""Carry classes into a write's planned pages, then stage their lineage (D5, interim boundary).

Until `one-write-pipeline` builds its plan function, two places see a write whole: the store batch path,
which plans before its access gates so validation and commit judge the same bytes, and `write.commit`,
which plans any change that arrives unplanned (an outside edit, a held item kept, a repair). Both run the
same plan, amend and staging here, so no class change commits without its lineage work.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from itertools import islice
from pathlib import Path

from .. import epistemic_graph, page_fields, vault
from ..cli_ops import OpError
from . import lineage_plan, mode, page_sensitivity, read


class LineagePending(OpError):
    """An input of the write has unfinished lineage work, or staging ran out of budget; retry shortly."""

    CODE = "VAULT_STORE_LINEAGE_PENDING"

    def __init__(self, message: str) -> None:
        super().__init__(self.CODE, message, "Retry the write in a moment; it resumes where it stopped.")


class FloorRefused(OpError):
    """A mechanical rewrite changed the floor it must keep."""

    CODE = "SENSITIVITY_FLOOR_CHANGED"

    def __init__(self, rel: str) -> None:
        super().__init__(
            self.CODE,
            f"{rel} must keep its {page_fields.INHERITED_SENSITIVITY_FIELD} unchanged in a link repair or move.",
            "Keep the field as it was.",
        )


@dataclass(frozen=True)
class Carried:
    writes: list[vault.PlannedWrite]
    plan: lineage_plan.LineagePlan | None


def active(root: Path) -> bool:
    if not mode.store_mode_active(root):
        return False
    with read.snapshot(root) as view:
        return view.connection.execute(
            "SELECT 1 FROM sqlite_schema WHERE type = 'table' AND name = ?", (page_sensitivity.TABLE,),
        ).fetchone() is not None


def carry(
    root: Path, writes: Sequence[vault.PlannedWrite], *, deletes: Sequence[str] = (),
    moves: Sequence[tuple[str, str]] = (), sealed: frozenset[str] = frozenset(),
) -> Carried:
    """Plan a store batch and add each authored page's missing floor classes to its planned bytes.

    A page in `sealed` keeps its bytes: a vocabulary auxiliary manifest binds them, and its derived history is
    built from them. Its citations still bind, so it inherits the classes through them once derived, and a
    class policy withholds it until then; the floor joins its bytes at its next unsealed write.
    """
    out = list(writes)
    pages = {}
    for index, write in enumerate(out):
        rel = _relative(root, write)
        if rel is not None and isinstance(write.content, str) and epistemic_graph._is_graph_page(rel):
            pages[index] = rel
    plan, amended = plan_and_amend(root, {rel: out[index].content for index, rel in pages.items()},
                                   deletes=deletes, moves=moves)
    for index, rel in pages.items():
        if rel in amended and rel not in sealed:
            out[index] = replace(out[index], content=amended[rel])
    return Carried(out, plan)


def plan_and_amend(
    root: Path, pages: Mapping[str, str], *, deletes: Sequence[str] = (), moves: Sequence[tuple[str, str]] = (),
) -> tuple[lineage_plan.LineagePlan | None, dict[str, str]]:
    """Plan the write and return the pages whose bytes gain floor classes, with their new text.

    A mechanical rewrite keeps its floor; one that changed it is refused. An input with pending lineage work
    raises `LineagePending`, so the write retries rather than guessing a class.
    """
    pages = {rel: text for rel, text in pages.items() if epistemic_graph._is_graph_page(rel)}
    if not pages and not deletes and not moves:
        return None, {}
    moved = dict(moves)
    arriving = {dst: src for src, dst in moved.items()}
    removed = [*deletes, *(src for src, dst in moved.items()
                           if epistemic_graph._is_graph_page(src) and not epistemic_graph._is_graph_page(dst))]
    with read.request_snapshot(root), read.snapshot(root) as view:
        held = _bodies(view, [arriving.get(rel, rel) for rel in pages])
        planned = [
            lineage_plan.PageWrite(rel, _decoded(held.get(arriving.get(rel, rel))), text, moved_from=arriving.get(rel))
            for rel, text in pages.items()
        ]
        plan = lineage_plan.plan(view.connection, root, planned, removed=removed, moves=moved,
                                 visibility=_visibility(root))
    if plan.pending:
        raise LineagePending("A page this write draws on is still settling its classes.")
    amended = {}
    for rel, text in pages.items():
        page = plan.pages.get(rel)
        if page is None or not page.missing:
            continue
        if page.mechanical:
            raise FloorRefused(rel)
        amended[rel] = _with_floor(text, page.floor_after | page.missing)
    return plan, amended


def stage(writer, root: Path, plan: lineage_plan.LineagePlan | None):
    """Stage the plan within the staging budget and return its preparation, or None when it needs none."""
    if plan is None or not plan.needs_preparation:
        return None
    from . import lineage_stage

    with read.snapshot(root) as view:
        base, = view.connection.execute("SELECT generation FROM lineage_head WHERE singleton = 1").fetchone()
    commit_paths = sorted({*plan.births, *(path for path, page in plan.pages.items() if page.identity is not None)})
    try:
        staged = lineage_stage.prepare(writer.handle.transaction, plan, base_generation=base,
                                       commit_paths=commit_paths)
    except lineage_stage.SlotBusy as busy:
        raise LineagePending(str(busy)) from None
    if not staged.sealed:
        raise LineagePending("This write changes which pages inherit classes, and that work is still running.")
    return staged.preparation


def inputs_of(plan: lineage_plan.LineagePlan | None) -> tuple[tuple[str, str | None, int, int | None], ...]:
    if plan is None:
        return ()
    return tuple((item.identity, item.path, item.revision, item.generation) for item in plan.inputs)


def prepare_unplanned(writer, change):
    """Plan, amend and stage a store change that no batch planned, or return it unchanged.

    A page an outside editor wrote keeps its disk bytes as the witness, so the projector rewrites the file
    with the floor the store adds.
    """
    from . import write as store_write

    root = Path(writer.root)
    puts = {put.rel: put for put in change.puts if put.rel.endswith(".md") and epistemic_graph._is_graph_page(put.rel)}
    graph_moves = [(move.src, move.dst) for move in change.moves
                   if epistemic_graph._is_graph_page(move.src) or epistemic_graph._is_graph_page(move.dst)]
    deletes = [page.rel for page in change.deletes if epistemic_graph._is_graph_page(page.rel)]
    if not (puts or graph_moves or deletes) or not active(root):
        return replace(change, lineage_planned=True)
    texts = {rel: put.body.decode("utf-8", "replace") for rel, put in puts.items()}
    plan, amended = plan_and_amend(root, texts, deletes=deletes, moves=graph_moves)
    new_puts, seen = [], {item.rel: item for item in change.files_seen}
    for put in change.puts:
        if put.rel not in amended:
            new_puts.append(put)
            continue
        body = amended[put.rel].encode("utf-8")
        canonical = hashlib.sha256(body).hexdigest()
        if put.rel in seen:
            seen[put.rel] = replace(seen[put.rel], canonical_sha256=canonical)
        elif put.on_disk_mtime_ns is not None:
            seen[put.rel] = store_write.FileSeen(put.rel, hashlib.sha256(put.body).hexdigest(), len(put.body),
                                                 put.on_disk_mtime_ns, canonical)
        new_puts.append(replace(put, body=body, on_disk_mtime_ns=None))
    return replace(
        change, puts=tuple(new_puts), files_seen=tuple(seen.values()),
        lineage_preparation=stage(writer, root, plan), lineage_inputs=inputs_of(plan),
        lineage_guard=plan.guard if plan is not None else None,
        lineage_subject=next(iter(plan.pages), None) if plan is not None else None, lineage_planned=True,
    )


def _with_floor(text: str, classes: frozenset[str]) -> str:
    from ..record_formats import splice_markdown_frontmatter

    field = page_fields.INHERITED_SENSITIVITY_FIELD
    if vault.parse_frontmatter(text)[2] is None:
        return f"---\n{field}: [{', '.join(sorted(classes))}]\n---\n{text}"
    return splice_markdown_frontmatter(text, {field: sorted(classes)})


def _visibility(root: Path) -> lineage_plan.Visibility:
    from .. import find, record_governance, source_closure

    readable = record_governance.full_release_filter(root)
    resolver = []

    def locate(reference):
        # A write whose pages cite nothing builds no resolver: a cold one walks every page in the vault.
        if not resolver:
            resolver.append(find.writer_resolver_snapshot(root))
        return source_closure.locate(root, reference, resolver=resolver[0], visible=readable, raise_ambiguous=True)

    return lineage_plan.Visibility(locate=locate, readable=readable)


def _relative(root: Path, write: vault.PlannedWrite) -> str | None:
    try:
        rel = Path(write.path).resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return None
    return rel if rel.endswith(".md") else None


def _bodies(view, rels: Sequence[str]) -> dict[str, bytes]:
    held: dict[str, bytes] = {}
    paths = iter(dict.fromkeys(rels))
    while batch := list(islice(paths, read.KEYS_PER_QUERY)):
        held.update(view.bodies(batch))
    return held


def _decoded(body: bytes | None) -> str | None:
    return None if body is None else body.decode("utf-8", "replace")

"""Carry classes into a store batch's planned pages, then stage their lineage (D5, interim boundary).

Until `one-write-pipeline` builds its plan function, the store batch path is the one place that sees every
planned page, delete and move of a write. It applies the carry-over to each authored graph page before the
access gates run, so validation and commit judge the same bytes, and it stages the plan just before commit.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from itertools import islice
from pathlib import Path

from .. import epistemic_graph, page_fields, vault
from . import lineage_plan, mode, page_sensitivity, read


class LineagePending(RuntimeError):
    """An input of the write has unfinished lineage work; the write may retry shortly."""

    code = "VAULT_STORE_LINEAGE_PENDING"


class FloorRefused(ValueError):
    """A mechanical rewrite changed the floor it must keep."""

    code = "SENSITIVITY_FLOOR_CHANGED"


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
    moves: Sequence[tuple[str, str]] = (),
) -> Carried:
    """Plan the batch and add each authored page's missing floor classes to its planned bytes.

    A mechanical rewrite keeps its floor; one that changed it is refused. An input with pending lineage work
    raises `LineagePending`, so the write retries rather than guessing a class.
    """
    out = list(writes)
    rels = {index: _relative(root, write) for index, write in enumerate(out)}
    pages = {index: rel for index, rel in rels.items()
             if rel is not None and isinstance(out[index].content, str) and epistemic_graph._is_graph_page(rel)}
    if not pages and not deletes:
        return Carried(out, None)
    moved = dict(moves)
    arriving = {dst: src for src, dst in moved.items()}
    removed = [*deletes, *(src for src, dst in moved.items() if not epistemic_graph._is_graph_page(dst))]
    with read.request_snapshot(root), read.snapshot(root) as view:
        held = _bodies(view, [arriving.get(rel, rel) for rel in pages.values()])
        planned = [
            lineage_plan.PageWrite(rel, _decoded(held.get(arriving.get(rel, rel))), out[index].content,
                                   moved_from=arriving.get(rel))
            for index, rel in pages.items()
        ]
        plan = lineage_plan.plan(view.connection, root, planned, removed=removed, moves=moved,
                                 visibility=_visibility(root))
    if plan.pending:
        raise LineagePending(
            f"{LineagePending.code}: a page this write draws on is still settling its classes. "
            "Retry the write in a moment."
        )
    for index, rel in pages.items():
        page = plan.pages.get(rel)
        if page is None or not page.missing:
            continue
        if page.mechanical:
            raise FloorRefused(
                f"{FloorRefused.code}: {rel} must keep its {page_fields.INHERITED_SENSITIVITY_FIELD} "
                "unchanged in a link repair or move. Keep the field as it was."
            )
        out[index] = replace(out[index], content=_with_floor(out[index].content, page.floor_after | page.missing))
    return Carried(out, plan)


def _with_floor(text: str, classes: frozenset[str]) -> str:
    from ..record_formats import splice_markdown_frontmatter

    field = page_fields.INHERITED_SENSITIVITY_FIELD
    if vault.parse_frontmatter(text)[2] is None:
        return f"---\n{field}: [{', '.join(sorted(classes))}]\n---\n{text}"
    return splice_markdown_frontmatter(text, {field: sorted(classes)})


def _visibility(root: Path) -> lineage_plan.Visibility:
    from .. import find, record_governance, source_closure

    resolver = find.writer_resolver_snapshot(root)
    return lineage_plan.Visibility(
        locate=lambda reference: source_closure.locate(root, reference, resolver=resolver),
        readable=record_governance.full_release_filter(root),
    )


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

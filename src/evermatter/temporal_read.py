"""What today's admitted evidence says about a date, or about a choice on one page."""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from contextlib import closing
from datetime import date
from pathlib import Path
from typing import Any

from . import (
    context_refs,
    context_views,
    date_precision,
    find,
    lifecycle_statuses,
    memory_refs,
    relation_registry,
    request_budget,
    semantic_units,
    temporal,
    unit_subjects,
    vault,
)
from . import epistemic_graph as graph
from .cli_ops import OpError
from .governance import egress
from .vault_store import read

# The relationship page bounds both the list at each step and expansion beyond it.
_WINDOW = unit_subjects._PAGE


def _bound_lists(entry, reasons):
    """Limit the selected response, including the references on each linked target."""
    for field, value in entry.items():
        if isinstance(value, dict):
            _bound_lists(value, reasons)
        elif isinstance(value, list):
            if len(value) > _WINDOW:
                entry[field] = value[:_WINDOW]
                reasons.add(f"{field} truncated")
            for item in entry[field]:
                if isinstance(item, dict):
                    _bound_lists(item, reasons)


def _facts(unit, evidence, day, *, asserts=True):
    facts = {**evidence, "verdict": unit.verdict}
    if "history" in facts:
        facts["historical_today"] = facts.pop("history")
    if unit.modality:
        facts["modality"] = unit.modality
    if unit.context:
        facts["context"] = unit.context
    if day is not None:
        # A question or a decision has no truth interval.
        facts["interval"] = (date_precision.interval_at(day, facts, lifecycle=facts.get("lifecycle"))
                             if asserts else "not_an_assertion")
    return facts


def _page_links(view, path, page):
    """Only the page's own declarations matter. A popular page can have many inbound links."""
    if view.keep is not None and (derived := view.authored_edges(path)) is not None:
        for row in derived:
            if row["src_key"] == page and row["origin"] in {"frontmatter", "markdown_relation"}:
                yield view.edge(row)
        return
    edges = graph.trusted_source(view.conn, "graph_edges")
    for row in view.conn.execute(
        f"SELECT {graph.EDGE_COLUMNS} FROM {edges} e WHERE source_path = ? AND src_key = ? "
        "AND origin IN ('frontmatter', 'markdown_relation') ORDER BY edge_key LIMIT ?",
        (path, page, _WINDOW + 1),
    ):
        yield view.edge_row(row)


def _links(view, pages, units, path, keys, caller, basis, reasons, include_page, by_ref):
    """Land both directions through the selected registry. Never release a graph edge as text."""
    page = graph.file_node_key(path)
    frontier = set(keys)
    bound = _WINDOW * 2
    edges, overflow = view.neighbor_edges(
        frontier, limit=bound, row_limit=bound,
        # The structural unit-to-page edge is not an authored citation.
        accept=lambda row: row["origin"] == "semantic_relation",
    ) if frontier else ([], False)
    if overflow:
        reasons.add("relationship search truncated")
    if include_page:
        frontier.add(page)
        for index, edge in enumerate(_page_links(view, path, page)):
            if index == _WINDOW:
                reasons.add("page relationships truncated")
                break
            if edge:
                edges.append(edge)
    edges = [
        row for row in edges if row.get("relation_type")
        and relation_registry.traversable_resolution_status(row.get("registry_status"))
    ]
    # An unresolved target is a missing page or one this caller cannot see: show the link, never a name.
    unresolved = {id(row) for row in edges if row["metadata"].get("target_resolution") == "unresolved"}
    ends = {}
    for row in edges:
        for key in (row["src_key"],) if id(row) in unresolved else (row["src_key"], row["dst_key"]):
            if key not in ends:
                ends[key] = view.node_path(key)
    paths = {p for p in ends.values() if p and p not in pages}
    if paths:
        added = unit_subjects.admitted_units(view, sorted(paths), caller, basis, reasons, pages=pages)
        units.update(added)
        if by_ref is not None:
            by_ref.update((pair[1]["unit_ref"], pair) for pair in added.values())
    links = defaultdict(list)
    for row in edges:
        src, dst = row["src_key"], row["dst_key"]
        if id(row) in unresolved:
            if src in frontier:
                links[src].append((view.behaviours(row), {"relation": row["relation_type"], "target": "unresolved"}, None))
            continue
        for key, other, inverse in ((src, dst, False), (dst, src, True)):
            if key not in frontier or not (other_path := ends[other]):
                continue
            if inverse and not (view.has(row, "alternative_for") or view.has(row, "settles")):
                continue
            target = units.get((other_path, other))
            if target is None:
                if other != graph.file_node_key(other_path) or other_path not in pages:
                    continue
                value = {"path": other_path}
                if view.has(row, "sources"):
                    for field in ("published", "captured"):
                        if stamp := pages[other_path].frontmatter.get(field):
                            value[field] = str(stamp)
            else:
                value = _facts(*target, None)
            link = {"relation": row["relation_type"], **value}
            # A fragment that named no unit kept the page edge. Say so rather than pass it off as the page.
            if (landing := row["metadata"].get("fragment_resolution")) not in (None, "unit"):
                link["fragment_resolution"] = landing
            if assessment := row["metadata"].get("verdict"):
                link["relation_verdict"] = assessment
            if inverse:
                link["inverse"] = True
            links[key].append((view.behaviours(row), link, target))
    return links


def _steps_from(view, unit, path):
    language = view.language_for(path)
    return language.unit_has(unit, "records_choice") or language.unit_has(unit, "question")


def _step(view, unit, facts, edges):
    language = view.language_for(facts["parent"])
    decision = language.unit_has(unit, "records_choice")
    if not decision and not language.unit_has(unit, "question"):
        return None
    alternatives, evidence, dependencies, outcomes, resolves = [], [], [], [], []
    for roles, link, target in edges:
        if link.get("inverse"):
            if "alternative_for" in roles:
                alternatives.append(link)
            if "settles" in roles and target and view.language_for(link["parent"]).unit_has(target[0], "records_choice"):
                outcomes.append(link)
            continue
        if "names_alternative" in roles:
            alternatives.append(link)
        if "sources" in roles:
            evidence.append(link)
        if "requires_target" in roles:
            # A link can have several roles. Only its dependency projection expands replacements.
            dependencies.append(link.copy())
        if "settles" in roles:
            resolves.append(link)
    if not decision and not alternatives:
        return None
    entry = {
        **facts, "alternatives": alternatives, "evidence": evidence, "dependencies": dependencies,
        "outcomes": outcomes, "resolves": resolves,
    }
    if decision:
        entry["decision_text"] = entry.pop("text")
    else:
        entry["choice"] = "recorded" if outcomes else "no recorded choice in admitted evidence"
    return entry


def _relationships(facts, edges):
    """Only an outgoing assertion supplies an interval. Keep the target's own dates apart."""
    links = []
    for _, link, _ in edges:
        if link.get("inverse"):
            continue
        relationship = {
            "relation": link["relation"], "target": link, "interval": facts.get("interval", "indeterminate"),
            **{key: facts[key] for key in date_precision.DATE_FIELDS if key in facts},
            "source_verdict": facts.get("verdict"), "lifecycle": facts.get("lifecycle"),
            "verdict": link.get("relation_verdict"),
        }
        links.append(relationship)
    return links


def _chronology(steps):
    """Only explicit day-precision starts establish order. The display stays in authored order."""
    days = defaultdict(list)
    uncertain = []
    for step in steps:
        if step.get("as_of") and date_precision.precisions()[step["as_of_precision"]].grain == "day":
            days[step["as_of"]].append(step["unit_ref"])
        else:
            uncertain.append(step["unit_ref"])
    return {
        "by_start": [{"day": day, "unit_refs": refs} for day, refs in sorted(days.items())],
        "uncertain": uncertain,
    }


def _project(view, current, caller, day, limit, after):
    path = current["path"]
    reasons: set[str] = set()
    basis = lifecycle_statuses.Basis(view.vault_root)
    pages = {}
    units = unit_subjects.admitted_units(view, [path], caller, basis, reasons, pages=pages, report_unreadable=[path])
    if path not in pages or pages[path].parent_source_hash != current["content_hash"]:
        return {"status": "incomplete", "reasons": ["page interpretation unavailable"]}
    identity = memory_refs.read_identity(current["frontmatter"]).id
    ref = memory_refs.memory_ref(identity) if identity else context_refs.vault_ref(path)
    answer: dict[str, Any] = {"status": "available", "parent_ref": ref}
    timeline = day is None
    if day is not None:
        answer.update(
            valid_at=day.isoformat(),
            basis="This page only. Check each verdict and lifecycle. For edit dates and reasons, read history separately.",
        )
    entries: list[dict[str, Any]] = []
    answer["steps" if timeline else "units"] = entries
    keys = list(units)
    if after is not None:
        if tuple(after) not in units:
            raise ValueError("INVALID_RELATIONSHIP_CURSOR: read the first page again")
        keys = keys[keys.index(tuple(after)) + 1:]
    # Index admitted successors once. A long page may have no decision until the final window.
    by_ref = {pair[1]["unit_ref"]: pair for pair in units.values()} if timeline else None
    last = None
    for start in range(0, max(1, len(keys)), _WINDOW):
        request_budget.checkpoint()
        batch = keys[start:start + _WINDOW]
        # A continuation page already carried the page's own relationships.
        include_page = not timeline and after is None and "relationships" not in answer
        # Only a choice or a question becomes a step, so only their links are worth admitting.
        linked = [pair[1] for pair in batch if not timeline or _steps_from(view, units[pair][0], path)]
        links = _links(view, pages, units, path, linked, caller, basis, reasons, include_page, by_ref)
        if include_page:
            answer["relationships"] = _relationships({}, links[graph.file_node_key(path)])
        for pair in batch:
            unit, evidence = units[pair]
            # Only a question or a recorded choice is declared to assert nothing. Facts and constraints
            # written as other kinds (a dated Record, a Constraint) still say what held.
            facts = _facts(unit, evidence, day, asserts=not _steps_from(view, unit, path))
            edges = links[pair[1]]
            if timeline:
                entry = _step(view, unit, facts, edges)
                if entry is None:
                    continue
            else:
                entry = {**facts, "relationships": _relationships(facts, edges)}
            if len(entries) == limit:
                answer["next_after"] = list(last)
                break
            entries.append(entry)
            last = pair
        if "next_after" in answer:
            break
    if read.request_memo(view.vault_root) is None:
        for name, state in pages.items():
            request_budget.checkpoint()
            content, _ = vault.read_guarded_text(view.vault_root, view.vault_root / name)
            if vault.content_hash(content) != state.parent_source_hash:
                return {"status": "incomplete", "reasons": ["page changed during the read"]}
    # Bound both levels before expanding. A continuation witness must not add work or truncation.
    _bound_lists(answer, reasons)
    if timeline:
        for step in entries:
            for dependency in step["dependencies"]:
                successors = []
                for ref in dependency.get("superseded_by", ()):
                    if ref in by_ref:
                        replacement = _facts(*by_ref[ref], None)
                        _bound_lists(replacement, reasons)
                        successors.append(replacement)
                dependency["successors"] = successors
        answer["chronology"] = _chronology(entries)
    if reasons:
        answer.update(status="incomplete", reasons=sorted(reasons))
    return answer


def read_page(
    root: Path, *, path: str, valid_at: str | None, limit: int | None, after: tuple[str, str] | list[str] | None,
) -> dict[str, Any]:
    """Answer one date or decision question against an admitted current page."""
    from . import commands

    day = None
    if valid_at is not None:
        value = semantic_units.calendar_date(valid_at)
        if value is None:
            raise ValueError("INVALID_SEMANTIC_DATE: supply a calendar day for valid_at")
        day = date.fromisoformat(value)
        # valid_at is retrospective: an open interval would otherwise read "applicable" on any future day.
        if day > temporal.latest_day():
            raise ValueError(
                f"INVALID_SEMANTIC_DATE: valid_at {value} has not begun anywhere yet. Ask about a day up to "
                "today; read plans and predictions without valid_at."
            )
    size = _WINDOW if limit is None else limit
    unit_subjects.validate_window(size, after)
    try:
        if egress.caller_restricted(root):
            # A restricted caller must not tell a missing page from a withheld one.
            return {"status": "unavailable"}
        with read.request_snapshot(root), egress.release_decision_context(root):
            caller = context_views.CallerView.current(root)
            # An owner gets the same NOT_FOUND as a plain read, never a history gap for a typo.
            current = commands.read_memory_stored(root, path=path, follow_corrections=False)
            # The plain read above already showed this caller the page exists.
            if not caller.sees(current["path"]):
                return _unanswered(
                    "unavailable", "outside_view",
                    "This page is outside the active view; read it without valid_at or trajectory.",
                )
            if not current.get("content_hash"):
                return _unanswered("unavailable", "not_a_note", "valid_at and trajectory read notes only; read this file without them.")
            index = graph.EpistemicGraphIndex(root)
            refused = []
            conn = index._open_read_snapshot(check=request_budget.checkpoint, refusal_out=refused)
            if conn is None:
                if "graph_disabled" in refused:
                    return _unanswered(
                        "unavailable", "graph_disabled",
                        "This vault has the relationship index switched off; read the page without valid_at or trajectory.",
                    )
                return _unanswered("pending", "index_not_ready", _RETRY)
            with closing(conn):
                if read.derived_registry(conn) is not None and read.parser_withheld(conn):
                    return _unanswered("pending", "parser_pass_running", _RETRY)
                view = graph.GraphView(root, conn, keep=caller.visible, check=request_budget.checkpoint)
                return _with_next_action(_project(view, current, caller, day, size, after))
    except request_budget.ReadBudgetExhausted:
        return _with_next_action({"status": "incomplete", "reasons": ["read budget exhausted"]})
    except find.RetrievalIndexWarming:
        # Keep the resolver's retry hint. The page may be available as soon as the title index is ready.
        raise
    except (OSError, sqlite3.Error, graph.GraphSnapshotUnavailable, OpError):
        return _unanswered("unavailable", "read_failed", "Retry once; if it fails again, say this read is unavailable.")


_RETRY = "The index is catching up with recent changes; retry in a minute."
_PARTIAL = "Treat this answer as partial and say what the reasons leave out; read again to retry."


def _unanswered(status: str, reason: str, action: str) -> dict[str, Any]:
    return {"status": status, "next_action": action, "diagnostics": {"reason": reason}}


def _with_next_action(answer: dict[str, Any]) -> dict[str, Any]:
    if answer.get("status") == "incomplete":
        answer["next_action"] = _PARTIAL
    return answer

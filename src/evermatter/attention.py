"""The `attention` review surface — one ranked "what needs your review today" list.

Composes the eight default measurement-only queues that `audit` already produces —
`bridge_review`, `prediction_window`, `supersession_integrity`,
`corpus_contradictions`, `stale_review`,
`unprocessed_source`, `relation_debt`, and `entity_type_unregistered` — into a
single ranked list while retaining
opt-in registered semantic and epistemic-lifecycle categories. The composition is pure
measurement: each queue already emits its findings
in intra-queue rank order, and this module fuses those ranks with Reciprocal Rank Fusion
(the same `fusion` utility `find` uses) and dedups by anchor path. No note content is
read, embedded, or compared here; nothing is mutated; `find` ordering is untouched. The
caller decides what to do with each surfaced item.

The line: surfacing + deterministic rank arithmetic over already-computed measurements is
MEASUREMENT (in bounds, like `find`'s weighted RRF and the contradiction queue's dormancy
sort). Cross-item synthesis/judgment would be the brain's job and is deliberately absent.
"""

from __future__ import annotations

import copy
import datetime as dt
import functools
import logging
import os
from collections import Counter
from collections.abc import Collection, Iterator, Mapping, Sequence
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import activation as activation_module
from . import audit as audit_module
from . import call_spans, context_refs, fusion, request_budget, review_lookup, review_pass
from . import contradiction_stance as contradiction_stance_module
from . import review_state as review_state_module
from .audit import AuditFinding
from .cli_ops import OpError
from .domain_packs import HOLD_REVIEW_CATEGORY, HOLD_REVIEW_NAMESPACE

log = logging.getLogger(__name__)

# The default queues in deterministic tiebreak-preference order (highest first).
#
# The load-bearing rule is only about the top two: `bridge_review` and
# `prediction_window` fire on DATES A HUMAN WROTE DOWN — a governance review date
# and an epistemic check date — so an authored deadline outranks every queue that
# infers its candidates. Ranking a guess above a promise would be the wrong way
# round. `bridge_review` leads because its commitment is owed to another
# audience, where a check date is owed to yourself.
#
# `supersession_integrity` sits third for a reason of the same kind rather than
# by seniority: it is the only DEFECT queue in the union. The two above it report
# an authored obligation that has come due, which is work; a dangling supersession
# pointer or a two-headed chain reports state that is already WRONG, and a reader
# who fixes one is repairing the record rather than deciding something. It ranks
# below the dated queues because a broken pointer does not expire while a check
# date does, and above the inferential ones because nothing about it is inferred.
#
# Below that line the order is HISTORICAL, not principled: `unprocessed_source`
# and `relation_debt` are deterministic scans over authored state and are in that
# sense less inferential than `corpus_contradictions` above them. Do not read a
# gradient into it, and do not use one to justify inserting a queue mid-list.
DEFAULT_ATTENTION_CATEGORIES: tuple[str, ...] = (
    "bridge_review",
    "prediction_window",
    "supersession_integrity",
    "corpus_contradictions",
    "stale_review",
    "unprocessed_source",
    "relation_debt",
    audit_module.RELATIONSHIP_ORPHAN,
    "entity_type_unregistered",
    # Last, and deliberately not mid-list: this queue fires on a binding a person
    # authored in a manifest, which is the `prediction_window` argument for being
    # in the default union at all, but it is the newest and the least-evidenced of
    # them. A vault that declares no binding never sees it.
    "unreflected_outcomes",
    "unreflected_observations",
    # Same authored-binding argument as `unreflected_outcomes`, newest of them:
    # a vault with no `recurrence` declaration never sees it.
    "recurring_outcomes",
    "artifact_role_promotion",
    "transient_state_review",
    # An owner edit of a store collection view that edit-back held instead of applying. It
    # is authored work waiting on its author, so it is in the default union; a vault with
    # no store collection never sees it.
    "collection_view_corrections",
    # A write that a collection refused: the fact is in no row, and only its saved copy holds it.
    # A vault whose collections took every write never sees it.
    "held_record_writes",
    # A person's outside edit keeps its own bytes; this is the one place that says which
    # registered spelling a governed write would have used, without changing the edit.
    audit_module.OUTSIDE_NAME_ADVICE,
    # Held files that a store-mode vault's import of a file collection did not take. The
    # files stay on disk, and only the owner's acknowledgement closes the item; a vault whose
    # imports took every file never sees it.
    "collection_import_gaps",
    # A domain pack part that an install or upgrade holds, because the owner changed it or mapped it onto a collection that
    # differs. The pack's skills stay off until the owner resolves it; a vault with no held part never sees it.
    HOLD_REVIEW_CATEGORY,
    # A stored original that fixity found missing or damaged, or restored. Its bytes
    # are what every note citing it rests on, so the owner sees it unasked; a vault
    # whose originals all verify never sees it.
    "original_fixity",
    # A captured document whose own metadata or opening shows a DOI other than the one its Source
    # claims, and that nobody corrected. Everything citing it rests on that identity, so the owner
    # sees it unasked; a vault whose captures agree with their documents never sees it.
    "source_identity_conflict",
    # Last: a backlog, not an obligation, so every queue above it ranks first. It is in the
    # default union because the rotation bounds its intake (`rotation_daily` a day), so no
    # vault meets its whole population at once, and a client that lists review items without
    # naming a queue is the only reader many sessions have; `note_cohesion` has no such bound.
    "ownership_review",
    # After the page-level backlogs: one item for the whole vault, however many pages drift,
    # so it cannot flood the queue it joins.
    "name_drift",
    # Raised only from the owner's opted-in voice prints, one item per recurring voice; a vault with prints off
    # never sees it.
    audit_module.RECURRING_UNKNOWN_VOICE,
)
# Registered — selectable via `categories` — but deliberately NOT default,
# because these read old fields that a long-lived vault can already hold a large
# backlog of. See `audit.EPISTEMIC_REVIEW_CATEGORIES` for why their sibling
# `prediction_window` sits in the default union above instead.
ATTENTION_CATEGORIES: tuple[str, ...] = (
    *DEFAULT_ATTENTION_CATEGORIES,
    *audit_module.TYPED_SEMANTIC_CATEGORIES,
    *audit_module.EPISTEMIC_REVIEW_CATEGORIES,
    *audit_module.DUPLICATE_CATEGORIES,
    # Listed only by name, never in the default union or the due block: a custody Source
    # waits by choice, so nothing pushes it.
    audit_module.CUSTODY_SOURCE,
    # Listed only by name: many `relationship` values (colleague, source-author) are deliberately not family roles,
    # so in the default union an upgrade would fill the Inbox.
    audit_module.RELATIONSHIP_ROLE_UNMAPPED,
)
_SEVERITY_RANK: dict[str, int] = {"info": 0, "warn": 1, "error": 2}
_SEVERITY_BY_RANK: dict[int, str] = {v: k for k, v in _SEVERITY_RANK.items()}
_RRF_K: int = 60  # the conventional default `fusion` and `find` use

_PROPOSED_FIX: str = (
    "Surfaced for REVIEW only — this ranking is a deterministic measurement, not a "
    "judgment that anything conflicts or is wrong. You decide per reason: keep, "
    "supersede with `supersede_note`, reconcile, compile the sources, connect the pages "
    "or archive. Nothing is auto-acted; search order is unchanged."
)

_ACTIVATION_FIX: str = (
    "Surfaced for REVIEW only. Coverage and ranking measure explicit Markdown "
    "structure; they do not judge truth or quality. Follow a reason's `next_actions` "
    "only after review. Nothing is auto-written or auto-registered."
)


@dataclass
class AttentionItem:
    path: str                 # the anchor note
    score: float              # fused RRF score (higher = more attention)
    severity: str             # max severity over the contributing reasons
    categories: list[str]     # queues that flagged this note, in preference order
    reasons: list[dict]       # one per contributing finding: {category, rank, detail, related_paths?, meta?}
    proposed_fix: str
    item_id: str | None = None
    ref: str | None = None
    target_ref: str | None = None
    related_refs: list[str] | None = None
    fingerprint: str | None = None
    state: str | None = None
    state_detail: dict | None = None
    # `(category, fingerprint)` pairs for signals that share this item's identity
    # but are NOT folded into `categories`/`fingerprint` above, because they come
    # from registered-but-opt-in queues the default surface does not show.
    # Populated only by `item_by_ref`, never projected onto the wire (`as_dict`),
    # and used solely so a triage decision quiets everything the ref actually
    # names. The CATEGORY rides along because the decision recorded for each one
    # carries its family, and a bare fingerprint cannot say which family it is.
    triage_components: list[tuple[str, str]] | None = None
    # The family disposition that put this item on an EXPLICITLY requested
    # surface it would otherwise have left. Present only where it explains the
    # item's presence, so an absence never has to be read as "normal".
    disposition: str | None = None
    # When this signal first reached a served surface, from the first-surfaced
    # ledger. Absent until the ledger holds a record — it is never backfilled.
    first_surfaced_at: str | None = None
    # True when the item's page, or a page a reason relates, changed after the
    # pass this listing ranks. The item may no longer hold; read the page first.
    page_changed: bool = False

    def as_dict(self) -> dict:
        out = {
            "path": self.path,
            "score": self.score,
            "severity": self.severity,
            "categories": self.categories,
            "reasons": self.reasons,
            "proposed_fix": self.proposed_fix,
        }
        if self.disposition is not None:
            out["disposition"] = self.disposition
        if self.first_surfaced_at is not None:
            out["first_surfaced_at"] = self.first_surfaced_at
        if self.page_changed:
            out["page_changed"] = True
        if self.item_id is not None:
            out.update(
                {
                    "item_id": self.item_id,
                    "ref": self.ref,
                    "target_ref": self.target_ref,
                    "related_refs": self.related_refs or [],
                    "fingerprint": self.fingerprint,
                    "state": self.state or "open",
                }
            )
            if self.state_detail is not None:
                out["state_detail"] = self.state_detail
        return out


@dataclass
class AttentionReport:
    items: list[AttentionItem]
    summary: dict[str, int]       # contributing-finding count per category (pre-dedup, pre-cap)
    shown: int
    total: int | None             # distinct anchors after dedup, before the cap, if known
    truncated: int | None         # anchors beyond `limit` not shown, if known
    upstream_truncated: int       # contradiction pairs the upstream cap omitted (folded in)
    note: str | None
    all_total: int | None = None
    state_summary: dict[str, int] | None = None
    coverage: dict[str, int] | None = None
    meta: dict | None = None
    # At most one per family, ever: three manual dismissals in one family earn
    # the family's next surfacing a single offer to quiet it. Present only when
    # an offer was armed on THIS surfacing, so a client never has to read an
    # empty list as "nothing to say".
    quiet_offers: list[dict] | None = None
    # When the whole-vault pass this listing ranks started (UTC), and whether a
    # newer pass is due or running. Absent when the listing ran its own pass.
    as_of: str | None = None
    refreshing: bool = False
    # What to tell the person when a check did not finish. Its queue may hold items, so the totals are None.
    user_summary: str | None = None

    def as_dict(self) -> dict:
        out = {
            **({"user_summary": self.user_summary} if self.user_summary else {}),
            "items": [it.as_dict() for it in self.items],
            "summary": self.summary,
            "shown": self.shown,
            "total": self.total,
            "truncated": self.truncated,
            "upstream_truncated": self.upstream_truncated,
            "note": self.note,
        }
        if self.all_total is not None:
            out["all_total"] = self.all_total
            out["state_summary"] = self.state_summary or {}
        if self.meta is not None:
            out["meta"] = self.meta
        if self.coverage is not None:
            out["coverage"] = self.coverage
        if self.quiet_offers:
            out["quiet_offers"] = self.quiet_offers
        if self.as_of is not None:
            out["as_of"] = self.as_of
            out["refreshing"] = self.refreshing
        return out


def _held_pass(vault_root: Path, part: str, **selection: Any) -> review_pass.View | None:
    """The held pass that answers this read, or None where the read runs its own."""
    held = review_pass.view(vault_root, part, **selection)
    if held is not None and (held.refreshing and not held.fresh or held.changed):
        # A page written after the pass can hold an item that the pass does not list.
        review_lookup.note_unread(review_lookup.Unread())
    lookup = review_lookup.current()
    if held is not None and held.unfinished and lookup is not None:
        lookup.unfinished |= held.unfinished
    return held


def _run_checks(vault_root: Path, checks: set[str], **options: Any) -> audit_module.AuditReport:
    """The report of `checks`, run in this request. A look-up of one item runs each check once."""
    lookup, budget = review_lookup.current(), request_budget.current()
    if lookup is None:
        return audit_module.audit(vault_root, categories=sorted(checks), budget=budget, **options)
    if left := checks - lookup.ran.keys():
        if budget is not None:
            # A budget of its own: a check that it cuts is no reason to refuse the version that another check shows.
            call, budget = budget, request_budget.RequestBudget(seconds=budget.remaining())
            budget.request = call.request
        report = audit_module.audit(vault_root, categories=sorted(left), budget=budget, **options)
        lookup.cut |= bool(report.unfinished) or budget is not None and budget.yielded()
        lookup.ran.update(dict.fromkeys(sorted(left), report))
    ran = {id(report): report for name, report in lookup.ran.items() if name in checks}.values()
    return audit_module.AuditReport(
        # Ranking and review state write into a finding's meta, so each read takes its own copies.
        findings=[copy.deepcopy(found) for report in ran for found in report.findings if found.category in checks],
        summary={},
        metadata={"coverage": {k: v for report in ran for k, v in ((report.metadata or {}).get("coverage") or {}).items()}},
        interrupted=frozenset().union(*(report.interrupted for report in ran)) & checks,
        skipped=frozenset().union(*(report.skipped for report in ran)) & checks,
    )


def _from_pass(report: AttentionReport, held: review_pass.View | None) -> AttentionReport:
    """Name the held pass a report ranked, and mark each item whose pages changed after it."""
    if held is None:
        return report
    report.as_of = held.as_of
    report.refreshing = held.refreshing
    if held.changed:
        for item in report.items:
            item.page_changed = item.path in held.changed or any(
                path in held.changed
                for reason in item.reasons
                for path in reason.get("related_paths") or ()
            )
    return report


def _reason(category: str, rank: int, finding: AuditFinding) -> dict:
    """Build one reason dict from a contributing finding, preserving its pair + meta."""
    reason: dict = {"category": category, "rank": rank, "detail": finding.detail}
    if finding.paths:
        reason["related_paths"] = list(finding.paths)
    if finding.meta:
        reason["meta"] = finding.meta
    return reason


def _build_note(shown: int, total: int | None, truncated: int, upstream_truncated: int) -> str | None:
    """Explicit truncation note — never a silent cap (mirrors the contradiction queue).

    With no `total`, as of a list that is not complete, it gives no number of the items that are not shown.
    """
    if truncated <= 0 and upstream_truncated <= 0:
        return None
    parts: list[str] = []
    if total is None:
        if truncated > 0:
            parts.append(f"Showing the top {shown} review items. More are not shown; raise `limit`.")
    elif truncated > 0:
        parts.append(
            f"Showing top {shown} of {total} review items "
            f"({truncated} more not shown; raise `limit`)."
        )
    else:
        parts.append(f"Showing all {total} review item(s).")
    if upstream_truncated > 0:
        parts.append(
            f"(+{upstream_truncated} contradiction pair(s) capped upstream by "
            f"EVERMATTER_CONTRADICTION_TOP_N; raise it to surface more.)"
        )
    return " ".join(parts)


def _rank(
    findings: list[AuditFinding],
    *,
    categories: set[str] | None = None,
    limit: int = 25,
    weights: dict[str, float] | None = None,
    category_order: tuple[str, ...] = ATTENTION_CATEGORIES,
    proposed_fix: str = _PROPOSED_FIX,
) -> AttentionReport:
    """Compose findings into one ranked, deduped review surface. Pure — no vault access.

    Fuse each finding's intra-queue rank (emission order == rank) via weighted RRF, dedup
    by anchor path (votes add → multi-flagged notes rise; a finding with a
    `review_partition` anchors on its partition, so it never dedups with another queue's
    findings), drop+fold the contradiction queue's trailing summary finding, then cap at
    `limit` with an explicit count.
    """
    selected = set(category_order) if categories is None else (
        set(categories) & set(category_order)
    )
    weights = ({c: 1.0 for c in category_order} if weights is None else weights)
    category_rank = {category: rank for rank, category in enumerate(category_order)}

    per_cat: dict[str, list[AuditFinding]] = {c: [] for c in category_order}

    def _anchor(finding: AuditFinding) -> str:
        partition = str((finding.meta or {}).get("review_partition") or "")
        return f"{finding.path}\0{partition}" if partition else finding.path
    upstream_truncated = 0
    for f in findings:
        if f.category not in selected:
            continue
        # The contradiction queue appends a trailing summary finding for the pairs it
        # capped upstream — not a reviewable item; fold its count, don't surface it.
        if f.category == "corpus_contradictions" and f.meta and "truncated" in f.meta:
            upstream_truncated += int(f.meta["truncated"])
            continue
        per_cat[f.category].append(f)

    # One best-first anchor-path list per populated category, plus aligned weights.
    result_lists: list[list[str]] = []
    weight_list: list[float] = []
    for c in category_order:
        if c in selected and per_cat[c]:
            result_lists.append([_anchor(f) for f in per_cat[c]])
            weight_list.append(float(weights.get(c, 1.0)))

    # Reuse the house RRF for the scores; an anchor's score uses its best rank per list.
    fused = (
        fusion.reciprocal_rank_fusion_weighted(result_lists, weight_list, k=_RRF_K)
        if result_lists else []
    )
    scores: dict[str, float] = dict(fused)

    # All reasons (every contributing finding) + max severity per anchor path.
    reasons_by_path: dict[str, list[dict]] = {}
    severity_by_path: dict[str, int] = {}
    display_path: dict[str, str] = {}
    pack_fixes: dict[str, str] = {}
    for c in category_order:
        if c not in selected:
            continue
        for rank, f in enumerate(per_cat[c], start=1):
            anchor = _anchor(f)
            display_path[anchor] = f.path
            if c == HOLD_REVIEW_CATEGORY and f.proposed_fix:
                pack_fixes[anchor] = f.proposed_fix
            reasons_by_path.setdefault(anchor, []).append(_reason(c, rank, f))
            severity_by_path[anchor] = max(
                severity_by_path.get(anchor, 0), _SEVERITY_RANK.get(f.severity, 0)
            )

    # A partitioned finding keeps its own row, id and fingerprint: it anchors on
    # `path\0partition`, so it is never merged with the same page's page-level findings.
    # The partition promises one item per page with its own id. Merging made the page-level
    # queue's own ref match no row, and a decision on the merged row settled signals the
    # person never saw.

    # Order: score desc, then category preference of the item's best reason, then path.
    ordered = sorted(
        scores,
        key=lambda p: (
            -scores[p],
            min(category_rank[r["category"]] for r in reasons_by_path[p]),
            display_path[p],
            p,
        ),
    )
    total = len(ordered)
    shown_paths = ordered[:limit] if (limit and limit > 0) else ordered

    items: list[AttentionItem] = []
    for p in shown_paths:
        reasons = sorted(
            reasons_by_path[p],
            key=lambda r: (r["rank"], category_rank[r["category"]]),
        )
        cats = sorted({r["category"] for r in reasons}, key=lambda c: category_rank[c])
        items.append(AttentionItem(
            path=display_path[p],
            score=round(scores[p], 6),
            severity=_SEVERITY_BY_RANK[severity_by_path[p]],
            categories=cats,
            reasons=reasons,
            proposed_fix=pack_fixes.get(p, proposed_fix),
        ))

    truncated = total - len(items)
    summary = {
        c: len(per_cat[c])
        for c in category_order
        if c in selected and per_cat[c]
    }
    note = _build_note(len(items), total, truncated, upstream_truncated)
    return AttentionReport(
        items=items,
        summary=summary,
        shown=len(items),
        total=total,
        truncated=truncated,
        upstream_truncated=upstream_truncated,
        note=note,
    )


def attention(
    vault_root: Path,
    *,
    categories: list[str] | None = None,
    limit: int = 25,
    today=None,
    now: dt.datetime | None = None,
    state: str = "open",
    record_surfacing: bool = True,
    continuation: str | None = None,
) -> AttentionReport:
    """Compose the selected epistemic queues into one ranked review surface. Read-only.

    `record_surfacing=False` is for callers that list in order to LOOK SOMETHING
    UP rather than to show a review surface — `item_by_ref` resolves one
    reference by scanning every queue at `state="all"`, and stamping that scan
    would record a first surfacing for every item in the vault on a request that
    shows exactly one. The first-surfaced ledger measures what reached a person.

    Runs a single `audit` pass over the selected categories, then ranks/dedups via
    `_rank`. `today` is threaded through for deterministic ACT-R dormancy in tests.
    Defaults to `DEFAULT_ATTENTION_CATEGORIES`; the opt-in registered categories
    in `ATTENTION_CATEGORIES` are reachable only by naming them.
    """
    if continuation is not None:
        if not isinstance(continuation, str) or (categories and set(categories) != {HOLD_REVIEW_CATEGORY}):
            raise ValueError(f"A held pack continuation requires categories=[{HOLD_REVIEW_CATEGORY!r}].")
        categories = [HOLD_REVIEW_CATEGORY]
    resolved = set(DEFAULT_ATTENTION_CATEGORIES) if not categories else set(categories)
    invalid = resolved - set(ATTENTION_CATEGORIES)
    if invalid:
        raise ValueError(
            f"unknown attention categories: {sorted(invalid)}. "
            f"Valid: {list(ATTENTION_CATEGORIES)}"
        )
    state = str(state or "open").strip().lower()
    if state not in review_state_module.VALID_VIEWS:
        raise ValueError(
            f"INVALID_REVIEW_STATE: state must be one of "
            f"{sorted(review_state_module.VALID_VIEWS)}"
        )
    state_payload = _review_state_payload(vault_root)
    excluded, annotations = _excluded_families(
        state_payload,
        requested=(set(categories) if categories else None),
        state=state,
    )
    # A pinned day or moment asks for its own pass, and the held pass covers the
    # triageable queues only.
    held = (
        _held_pass(vault_root, review_pass.AUDIT, categories=resolved)
        if today is None and now is None and resolved <= set(_TRIAGEABLE_CATEGORIES)
        else None
    )
    effective_now = now or dt.datetime.now(dt.UTC)
    if effective_now.tzinfo is None:
        effective_now = effective_now.replace(tzinfo=dt.UTC)
    effective_now = effective_now.astimezone(dt.UTC)
    today = today or effective_now.date()
    audited, stored = _stored_rows(vault_root, resolved)
    pack_coverage: dict[str, str] = {}
    next_pack = None
    pack_other_states: Counter[str] = Counter()
    if HOLD_REVIEW_CATEGORY in audited:
        from .domain_packs import held as pack_review
        from .domain_packs import record as pack_record
        from .governance import egress

        # A background pass has no serving principal and can outlive a resolved hold.
        if HOLD_REVIEW_CATEGORY not in excluded and os.path.lexists(vault_root / pack_record.directory()):
            pack_states = review_state_module.ReviewStateStore(vault_root)
            visible = egress.visible_page_filter(vault_root)

            def select(hold: pack_review.HeldPart) -> bool:
                if visible is not None and not visible(hold.path):
                    return False
                if state == "all":
                    return True
                _, review_id, fingerprint = pack_review.triage_identity(hold.signal())
                current, _decision = pack_states.effective_state(review_id, fingerprint, today=today, payload=state_payload)
                if current == state:
                    return True
                pack_other_states[current] += 1
                return False

            pack_findings, status, next_pack = pack_review.review_page(
                vault_root, limit=limit, select=select, continuation=continuation,
            )
            stored.extend(pack_findings)
            if status:
                pack_coverage[HOLD_REVIEW_CATEGORY] = status
        audited = audited - {HOLD_REVIEW_CATEGORY}
    found, coverage = list(stored), {}
    lookup = review_lookup.current()
    own, unfinished = audited, set()
    if held is not None:
        # The held pass ran every triageable queue; its coverage is keyed by queue. Its worker
        # spells each finding's call with no serving surface bound, so a family that a stored row
        # serves is built here instead, spelled for this caller's surface.
        found = [*(finding for finding in held.findings if finding.category in audited), *stored]
        coverage = {k: v for k, v in (held.coverage or {}).items() if k in audited}
        own = set() if lookup is None else audited & (held.unfinished if lookup.finish else lookup.only)
    if own:
        # What no held pass answers the request audits itself: it stops at its own deadline,
        # and a check it could not finish reads as coverage "unknown", never as no findings.
        report = _run_checks(vault_root, own, today=today, now=effective_now)
        unfinished = own & report.unfinished
        # Keyed by queue, as the held pass's is, so a budget that was not hit changes nothing.
        raw = (report.metadata or {}).get("coverage") or {}
        found = [*report.findings, *found]
        coverage = {k: v for k, v in coverage.items() if k not in own} | {k: v for k, v in raw.items() if k in resolved}
    coverage = {**coverage, **pack_coverage} or None
    # BEFORE fusion, deliberately. Dropping an excluded family's reasons at the
    # report edge would leave its RRF votes in the scores, so an item flagged
    # only by a quiet family would still occupy a row with no reason on it, and
    # a doubly-flagged item would keep a rank it earned from a signal the user
    # asked not to hear about.
    findings = _reviewable(vault_root, found, excluded=excluded, now=effective_now)
    ranked = _rank(findings, categories=resolved, limit=0)
    if coverage is not None:
        ranked.meta = {"coverage": coverage}
    report = _from_pass(
        _apply_review_state(
            vault_root,
            ranked,
            state=state,
            limit=limit,
            today=today,
            payload=state_payload,
            annotations=annotations,
            record_surfacing=record_surfacing and review_lookup.current() is None,
        ),
        held,
    )
    # Coverage is "unknown" also for a check that has nothing to compare with yet. Only one that the time of the call,
    # or of the held pass, cut short or left out makes the listing incomplete.
    if held is not None:
        unfinished |= (audited & held.unfinished) - own
    if unfinished:
        more = _build_note(report.shown, None, report.truncated or 0, report.upstream_truncated)
        report.total = report.truncated = report.all_total = report.state_summary = None
        report.user_summary = _unfinished_summary(
            vault_root, len(unfinished), len(audited), report.shown,
            in_pass=resolved <= set(_TRIAGEABLE_CATEGORIES),
        )
        report.note = ("meta.coverage names each check that could not be completed. To read one of them alone, pass its name "
                       f"in categories. {more or ''}").strip()
    pack_status = pack_coverage.get(HOLD_REVIEW_CATEGORY)
    # State filtering runs before ranking for holds. A mixed queue can hide even the last hold below its limit.
    pack_count = report.summary.get(HOLD_REVIEW_CATEGORY, 0)
    hidden_holds = pack_count > 0 and pack_count > sum(HOLD_REVIEW_CATEGORY in item.categories for item in report.items)
    if pack_status:
        report.total = report.truncated = report.all_total = None
        report.state_summary = None
        report.summary.pop(HOLD_REVIEW_CATEGORY, None)
        report.note = ("A pack record could not be read in full. Restore it from a backup, then refresh the worklist."
                       if pack_status == "unknown" else "This page covers only part of the installed packs.")
    elif pack_other_states:
        others = pack_other_states.total()
        if report.all_total is not None and report.state_summary is not None:
            report.all_total += others
            for other_state, count in pack_other_states.items():
                report.state_summary[other_state] += count
        report.summary[HOLD_REVIEW_CATEGORY] = report.summary.get(HOLD_REVIEW_CATEGORY, 0) + others
    if resolved == {HOLD_REVIEW_CATEGORY}:
        if next_pack:
            report.meta = {**(report.meta or {}), "continuation": next_pack}
            report.note = f"{report.note or ''} Pass meta.continuation as continuation to list_review_items for the next page.".strip()
    elif next_pack or hidden_holds:
        # Start the dedicated worklist at its first hold, including any the mixed queue ranked out.
        report.meta = {**(report.meta or {}), "pack_worklist": HOLD_REVIEW_CATEGORY}
        instruction = f'Use list_review_items with categories=["{HOLD_REVIEW_CATEGORY}"] for the paged worklist.'
        report.note = f"{report.note or ''} {instruction}".strip()
    return report


def _unfinished_summary(vault_root: Path, unfinished: int, checks: int, shown: int, *, in_pass: bool) -> str:
    """Say that a listing is not complete, and when a fuller one can be expected.

    `in_pass`: a background review runs every check of this listing, so the next one can complete it.
    """
    lead = (
        f"This review list is not complete: {unfinished} of its {checks} checks could not be completed."
        if shown or unfinished < checks
        else "Your memory could not be checked for review items, so some may be waiting that this list does not show."
    )
    reading = review_pass.status(vault_root)
    if not in_pass or not reading.serves_caller:
        return lead
    if reading.running_for is not None:
        return f"{lead} A background review is running now. Ask again in a few minutes."
    if reading.next_pass_in is not None:
        return f"{lead} The next background review can start in {_about(reading.next_pass_in)}. Ask again after it."
    return lead


def _stored_rows(vault_root: Path, resolved: set[str]) -> tuple[set[str], list[AuditFinding]]:
    """The categories this request audits, and the findings it serves from stored rows instead.

    The name-drift family judges every page, which a listing would pay on each request, so the
    listing rebuilds its item from the due-state row (`due_state.name_drift_reading`). A caller that
    may not see every page, and a vault whose projection holds no such row, audit it as before.
    """
    from . import due_state, name_drift
    from .governance import egress

    if name_drift.CATEGORY not in resolved or egress.owner_only_aggregate(vault_root) is not None:
        return resolved, []
    meta = due_state.name_drift_reading(vault_root)
    if meta is None:
        return resolved, []
    found = name_drift.stored_finding(vault_root, meta)
    return resolved - {name_drift.CATEGORY}, [found] if found is not None else []


def _reviewable(
    vault_root: Path,
    findings: list[AuditFinding],
    *,
    excluded: frozenset[str],
    now: dt.datetime,
) -> list[AuditFinding]:
    """The findings a review may rank: no excluded family, observations past their
    grace, and only what this audience may see."""
    kept = [
        finding
        for finding in findings
        if finding.category not in excluded
        and (
            finding.category != "unreflected_observations"
            or ((due_at := _observation_due_at(finding)) is not None and due_at <= now)
        )
    ]
    return _decided_findings(vault_root, kept)


def _decided_findings(vault_root: Path, findings: list[AuditFinding]) -> list[AuditFinding]:
    """The findings the caller may be ranked over.

    For the owner, and for a call no surface bound, this is every finding and
    nothing changes. For another audience a finding on a page it may not see,
    or one relating such a page, is dropped BEFORE `_rank`, so ranks, scores,
    totals and the summary are computed over what it receives, exactly as if
    the withheld pages were absent. The contradiction queue's trailing
    summary counts pairs capped before any decision, so it is not folded in
    for such a caller. A bound store filters the owner's walk too, so it is
    the caller that decides whether the summary is dropped, not the filter.
    """
    from .governance import egress
    from .governance.principal import effective_principal

    # The same whole-corpus test as every other pack gate: raw authority and the connector ceiling.
    if any(finding.category == HOLD_REVIEW_CATEGORY for finding in findings) and not egress.unrestricted_content_access(vault_root, effective_principal()):
        findings = [finding for finding in findings if finding.category != HOLD_REVIEW_CATEGORY]

    if any(finding.category == audit_module.RELATIONSHIP_ORPHAN for finding in findings):
        if not egress.unrestricted_content_access(vault_root, effective_principal()):
            findings = [finding for finding in findings if finding.category != audit_module.RELATIONSHIP_ORPHAN]
            findings.extend(audit_module._unit_referrer_findings(vault_root, owner=False))

    visible = egress.visible_page_filter(Path(vault_root))
    if visible is None:
        return findings
    visible = functools.cache(visible)  # Many findings name the same page.
    restricted = egress.caller_restricted(Path(vault_root))
    return [
        finding
        for finding in findings
        if not (
            restricted
            and finding.category == "corpus_contradictions"
            and finding.meta
            and "truncated" in finding.meta
        )
        # Relationship roles are the owner's alone, and the item's count and examples span pages a restricted
        # caller may not see.
        and not (restricted and finding.category == audit_module.RELATIONSHIP_ROLE_UNMAPPED)
        # The check resolves each pointer over every page, so its report would tell a withheld page from an absent one.
        and not (restricted and finding.category == "supersession_integrity")
        and visible(finding.path)
        and all(visible(path) for path in finding.paths or ())
    ]


def _observation_due_at(finding: AuditFinding) -> dt.datetime | None:
    raw = (finding.meta or {}).get("due_since")
    try:
        parsed = dt.datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.UTC)
    return parsed.astimezone(dt.UTC)


def _review_state_payload(vault_root: Path) -> dict:
    """The review state. Raises `REVIEW_STATE_INVALID` rather than answering empty.

    Loaded once per request so the disposition filter, the state view and the
    ledger annotation all read the same snapshot. It deliberately does NOT
    swallow the failure: this payload is what tells attention which items were
    dismissed, and an unreadable store answered as an empty one reports every
    standing dismissal in the vault as open — the precise regression this slice
    exists to prevent, delivered silently. The LEDGER write is best-effort
    (losing a measurement is cheap); the DECISION read is not, and never was.
    """
    return review_state_module.ReviewStateStore(vault_root).load()


def _excluded_families(
    payload: dict,
    *,
    requested: set[str] | None,
    state: str,
) -> tuple[frozenset[str], dict[str, str]]:
    """``(families to drop, family -> disposition to annotate)`` for one request.

    Named and separate so it is a mechanism a test can remove: patching it to
    return nothing must put every quieted family straight back on the surface,
    which is what makes the filter's presence provable rather than asserted.

    The asymmetry between the default union and an explicit request is the whole
    point of `quiet` versus prominence `off`. The daily surface honours the
    decision without argument; asking for the category by name is asking anyway,
    and the answer says so with an annotation rather than pretending the family
    is clean.
    """
    dispositions = review_state_module.disposition_map(payload)
    if not dispositions:
        return frozenset(), {}
    explicit = requested is not None
    excluded: set[str] = set()
    annotated: dict[str, str] = {}
    for family, disposition in dispositions.items():
        if explicit and family in requested:
            if disposition == "quiet" or state == "all":
                annotated[family] = disposition
                continue
        excluded.add(family)
    return frozenset(excluded), annotated


def activation(
    vault_root: Path,
    *,
    categories: list[str] | None = None,
    limit: int = 25,
    today=None,
    state: str = "open",
    record_surfacing: bool = True,
) -> AttentionReport:
    """Rank deterministic existing-corpus activation measurements. Read-only."""
    resolved = (
        set(activation_module.ACTIVATION_CATEGORIES)
        if not categories
        else set(categories)
    )
    invalid = resolved - set(activation_module.ACTIVATION_CATEGORIES)
    if invalid:
        raise ValueError(
            f"unknown activation categories: {sorted(invalid)}. "
            f"Valid: {list(activation_module.ACTIVATION_CATEGORIES)}"
        )
    state = str(state or "open").strip().lower()
    if state not in review_state_module.VALID_VIEWS:
        raise ValueError(
            f"INVALID_REVIEW_STATE: state must be one of "
            f"{sorted(review_state_module.VALID_VIEWS)}"
        )
    # Activation is a SERVED review surface, not an internal measurement: it
    # ranks, it is reachable through `review_memory`, and it shares
    # `_apply_review_state` — so it also shares the ledger write. A disposition
    # therefore binds it exactly as it binds attention, and for the same two
    # reasons: a silenced family must not come back on another surface, and the
    # ledger must not record a first surfacing for a signal nobody was shown.
    # Filtering before `_rank` for the same reason attention does: an excluded
    # family's votes would otherwise still move a wanted item's position.
    state_payload = _review_state_payload(vault_root)
    excluded, annotations = _excluded_families(
        state_payload,
        requested=(set(categories) if categories else None),
        state=state,
    )
    # The scan reads no date, so a pinned `today` still ranks the held pass.
    held = _held_pass(vault_root, review_pass.ACTIVATION)
    scan = activation_module.scan(vault_root) if held is None else held
    findings = [f for f in scan.findings if f.category not in excluded]
    findings = _decided_findings(vault_root, findings)
    ranked = _rank(
        findings,
        categories=resolved,
        limit=0,
        category_order=activation_module.ACTIVATION_CATEGORIES,
        proposed_fix=_ACTIVATION_FIX,
    )
    # Coverage is a reduction over every eligible page, so no filter applied
    # to it can remove what a withheld page contributed: it is the owner's
    # under a policy. The scan admits each page through RAW, so with no
    # policy it is served.
    from .governance import egress

    refusal = egress.owner_only_aggregate(Path(vault_root), raw_admitted=True)
    ranked.coverage = scan.coverage if refusal is None else refusal
    return _from_pass(
        _apply_review_state(
            vault_root,
            ranked,
            state=state,
            limit=limit,
            today=today,
            identity_namespace="activation",
            payload=state_payload,
            annotations=annotations,
            record_surfacing=record_surfacing and review_lookup.current() is None,
        ),
        held,
    )


#: What a ref may be resolved against when the default union does not hold it.
#:
#: The default union plus the registered-but-opt-in epistemic queues — exactly the
#: categories a due-state count can hand a reference out for, and deliberately NOT
#: `audit.ALL_CATEGORIES`, which is full of expensive structural checks that were
#: never review items. Being opt-in is a statement about what belongs on the daily
#: surface; it was never meant to be a statement about what a user is allowed to
#: put down.
_TRIAGEABLE_CATEGORIES: tuple[str, ...] = (
    *DEFAULT_ATTENTION_CATEGORIES,
    *audit_module.EPISTEMIC_REVIEW_CATEGORIES,
    # Opt-in, and dismissable by design: a value that is no family role is put down here.
    audit_module.RELATIONSHIP_ROLE_UNMAPPED,
)


#: The attention queues that a look-up of one item reads: every family a decision can put down. A
#: held pack part is found by its own reference (`_resolve_item_by_ref`), never by a queue read.
DECIDABLE_CATEGORIES: tuple[str, ...] = tuple(
    category for category in _TRIAGEABLE_CATEGORIES if category != HOLD_REVIEW_CATEGORY
)


def decidable(categories: Collection[str]) -> bool:
    """Whether a decision can put down an item of these queues."""
    return set(categories) <= {*_TRIAGEABLE_CATEGORIES, *activation_module.ACTIVATION_CATEGORIES}


def _item_by_ref_fallback(
    vault_root: Path, wanted: str, *, today=None
) -> AttentionItem | None:
    """Resolve one ref over the default union PLUS the opt-in epistemic queues.

    Separate and named so it is a mechanism a test can remove.

    Two distinct failures live behind one ref, and both are this queue's problem:

    1. The default union holds NO item at that identity — a `question_aging` item,
       whose partition puts it on an id nothing else occupies. `triage_memory`
       raised `REVIEW_ITEM_NOT_FOUND`.
    2. The default union holds a DIFFERENT item at that identity — an
       `unfinished_experiments` page with no wikilinks also earns `relation_debt`,
       which carries no partition, so both land on the bare `target_ref` id. Triage
       "succeeded" and dismissed the relation-debt signal instead, leaving the
       count exactly where it was and quietly putting down something else.

    The second is why this is consulted even when the default union hits: the
    caller keeps the default item (identity untouched, see `item_by_ref`) and only
    borrows the component fingerprints it could not see.
    """
    report = attention(
        vault_root,
        categories=list(_TRIAGEABLE_CATEGORIES),
        limit=0,
        state="all",
        today=today,
        # A lookup, not a served surface: nothing here is shown to anybody.
        record_surfacing=False,
    )
    for item in report.items:
        if item.item_id == wanted:
            return item
    return None


def _item_from_projection(
    vault_root: Path, wanted: str, expected_fingerprint: str | None, *, today=None
) -> AttentionItem | None:
    """The review item a due-state row published, from its stored entry and its page.

    Separate and named so it is a mechanism a test can remove. The whole-vault
    path answers the same item, but only after attention, activation and a wider
    attention pass: whole-vault audits for one item, so no agent could act on a
    due item before its client timed out, and a lookup on a large vault ended in
    `REVIEW_QUEUES_WARMING` for as long as no review pass was held.

    The stored entry names the page. A caller that round-trips the fingerprint a
    due row published asks for that one signal (`item_by_ref` narrows to the
    matching component on the whole-vault path); a caller with the bare ref asks
    for the item the review surface lists, and `expected_fingerprint=None` takes
    the item as its page stands now, because a ref that a page-level check
    partitions per finding is shared with no other queue.

    It answers only when the page's own re-check yields the stored entry's
    id and one category, with the fingerprint a caller expects. Anything else
    returns None, and the caller takes the whole-vault path. A page that this
    caller may not see is not read: the caller's own whole-vault lookup answers,
    as it did before.
    """
    from . import access, due_state
    from .governance import egress

    stored = due_state.stored_identity(vault_root, wanted)
    if stored is None:
        return None
    _, category, rel_path = stored
    # The entry can be older than the closing of the folder, and a page of a closed folder has no item for anybody.
    visible = access.outside_excluded(vault_root, egress.visible_page_filter(Path(vault_root)))
    if visible is not None and not visible(rel_path):
        return None
    now = dt.datetime.now(dt.UTC)
    today = today or now.date()
    findings = due_state.recheck_page(vault_root, category, rel_path, today=today, now=now)
    if not findings:
        return None
    payload = _review_state_payload(vault_root)
    # Named, as the wider lookup names every triageable queue: a quiet or off
    # family's item stays reachable for a decision.
    excluded, annotations = _excluded_families(payload, requested={category}, state="all")
    findings = _reviewable(vault_root, findings, excluded=excluded, now=now)
    report = _apply_review_state(
        vault_root,
        _rank(findings, categories={category}, limit=0),
        state="all",
        limit=0,
        today=today,
        payload=payload,
        annotations=annotations,
        record_surfacing=False,
    )
    for item in report.items:
        if item.item_id == wanted and item.categories == [category]:
            # A bare ref asks for the item as the page stands now, as the whole-vault path answers it.
            return item if not expected_fingerprint or item.fingerprint == expected_fingerprint else None
    return None


def item_from_page(
    vault_root: Path, reference: str, *, expected_fingerprint: str | None = None
) -> AttentionItem | None:
    """The item of a stored entry, checked again on its own page now, or None. It reads no queue."""
    return _item_from_projection(
        vault_root, review_state_module.parse_review_ref(reference), expected_fingerprint
    )


def entity_candidate_by_ref(
    vault_root: Path,
    reference: str,
    *,
    expected_fingerprint: str | None = None,
    today=None,
) -> AttentionItem:
    """Resolve one current recurring-identity row without folding page signals.

    Entity lifecycle plans bind the category's own material signal, not whatever
    unrelated page-level reasons happen to share its anchor.  One explicit
    category pass preserves that boundary and still uses the ordinary review
    state/fingerprint machinery.
    """
    wanted = review_state_module.parse_review_ref(reference)
    # An entity candidate's id is partitioned by its identity, so a ref that a page's own check
    # reproduces is no candidate: say so without the whole-vault pass that would say the same.
    with whole_lookup(vault_root):  # the page check reads under the budget too, so its stop refuses as warming
        if _item_from_projection(vault_root, wanted, None, today=today) is not None:
            raise _no_entity_candidate(reference)
        return _entity_candidate(vault_root, wanted, reference, expected_fingerprint, today)


def _entity_candidate(
    vault_root: Path, wanted: str, reference: str, expected_fingerprint: str | None, today
) -> AttentionItem:
    report = attention(
        vault_root,
        categories=["entity_recurrence"],
        limit=0,
        state="all",
        today=today,
        record_surfacing=False,
    )
    for item in report.items:
        if item.item_id != wanted:
            continue
        if expected_fingerprint and item.fingerprint != expected_fingerprint:
            raise ValueError(
                "REVIEW_ITEM_CHANGED: the entity candidate changed; refresh the "
                f"work item and inspect {item.ref} again"
            )
        return item
    raise _no_entity_candidate(reference)


def _no_entity_candidate(reference: str) -> ValueError:
    return ValueError(f"REVIEW_ITEM_NOT_FOUND: no current entity candidate for {reference}")


def pages_of_item(vault_root: Path, reference: str) -> list[str] | None:
    """The pages a vault-wide family's review item stands for now, else None for any other ref.

    A vault-wide family anchors its one item on a page that no action on it moves, but the item
    stands for many pages, which the family reads afresh: an action on the item (a relocation by
    its `review_ref`) acts on that batch, not on the anchor. Its identity is that anchor and its
    family, so the family recognises its ref without the whole-vault passes of `item_by_ref`.
    A page-level item stands for its own page, which its caller reads from the item.
    """
    from . import name_drift

    # Review families are implemented in code, not authored data; each vault-wide one names its
    # resolver here.
    for resolve in (name_drift.pages_for_ref,):
        batch = resolve(vault_root, reference)
        if batch is not None:
            return batch
    return None


def record_refused(vault_root: Path, reference: str, refused: Sequence[Mapping[str, str]]) -> None:
    """Tell a vault-wide family which pages of its batch an action on its item refused.

    Each row names a `page` and the refusal's `code`. The family that owns the reference keeps
    them out of its next batches until they change, so its item can close while they wait for
    repair. A reference no vault-wide family owns records nothing.
    """
    from . import name_drift

    # The same families as `pages_of_item`; each one says whether the reference is its own.
    for record in (name_drift.record_refused,):
        if record(vault_root, reference, refused):
            return


#: How long a caller waits before it asks again for an item the request could not finish looking up.
QUEUES_WARMING_RETRY_MS = 5000


def item_by_ref(
    vault_root: Path,
    reference: str,
    *,
    expected_fingerprint: str | None = None,
    today=None,
) -> AttentionItem:
    """Resolve one current review item by its stable review reference, within the request budget.

    The held pass can have checks that it did not finish. When its other checks do not hold the item, or
    hold it with another fingerprint than the caller's, the look-up runs those checks and reads again
    (`Lookup.read_more`). The version that the caller names is taken as soon as a read shows it, also when
    time ended for another check.
    """
    resolve = functools.partial(
        _resolve_item_by_ref, vault_root, reference, expected_fingerprint=expected_fingerprint, today=today
    )
    outer = review_lookup.current()
    with whole_lookup(vault_root), review_lookup.lookup() if outer is None else nullcontext(outer) as seen:
        while True:
            missing = None
            try:
                item = resolve()
            except ValueError as error:
                if not str(error).startswith("REVIEW_ITEM_NOT_FOUND"):
                    raise
                missing = error
            else:
                if expected_fingerprint == item.fingerprint or expected_fingerprint is None and not seen.cut:
                    return item
            if seen.read_more(lambda: review_state_module.surfaced_family(
                _review_state_payload(vault_root), review_state_module.parse_review_ref(reference),
                expected_fingerprint or "",
            )):
                continue
            if seen.cut:
                raise queues_warming(vault_root)
            if missing is not None:
                raise missing
            return item


def continue_unit_referrers(vault_root: Path, reference: str, continuation: str) -> dict:
    """Continue the referring links or pages of an already admitted unit review item."""
    from .governance import egress
    from .governance.principal import effective_principal
    from .vault_store import block_names, read, referrer_review

    if (cursor := referrer_review.cursor_subject(continuation)) is not None:
        subject, after = cursor
        wanted = review_state_module.parse_review_ref(reference)
        owner = egress.unrestricted_content_access(vault_root, effective_principal())
        family = audit_module.RELATIONSHIP_ORPHAN
        excluded, _ = _excluded_families(_review_state_payload(vault_root), requested={family}, state="all")
        with whole_lookup(vault_root), read.request_snapshot(vault_root), read.snapshot(vault_root) as snapshot:
            if not referrer_review.ready(snapshot.connection):
                raise OpError(read.DERIVED_BEHIND, "the unit references are being derived", "Retry this review read.")
            page = next(referrer_review.pages(
                vault_root, snapshot.connection, owner=owner, subject=subject, after=after,
            ), None)
            if page is None or family in excluded:
                raise OpError("REVIEW_ITEM_NOT_FOUND", f"no current review item for {reference}")
            target_ref = review_state_module.refs_for_paths(vault_root, [subject.path])[subject.path]
            if review_state_module.item_id(target_ref, partition=subject.partition) != wanted:
                raise OpError("INVALID_CURSOR", "use the continuation from this unit reference review item")
        return {
            "ref": review_state_module.review_ref(wanted), "unit_fragment": subject.fragment,
            "referring_pages": page.as_dict(),
        }
    item = item_by_ref(vault_root, reference)
    name = next((
        (reason.get("meta") or {}).get("block_name") for reason in item.reasons
        if (reason.get("meta") or {}).get("block_name") is not None
    ), None)
    if not isinstance(name, str):
        raise OpError("INVALID_CURSOR", "use the continuation from a block-name review item")
    with read.snapshot(vault_root) as snapshot:
        if not block_names.review_current(snapshot.connection):
            raise OpError(read.DERIVED_BEHIND, "the block-name references are being derived", "Retry this review read.")
        links = block_names.review_link_page(snapshot.connection, item.path, name, continuation)
    return {"ref": item.ref, "block_name": name, "referring_links": links}


#: The budget of the whole lookup that runs now.
_LOOKUP_BUDGET: ContextVar[request_budget.RequestBudget | None] = ContextVar("review_lookup_budget", default=None)


@contextmanager
def whole_lookup(vault_root: Path) -> Iterator[None]:
    """Run a lookup of one item over the review queues inside the request budget, or refuse it.

    With no held review pass a lookup reads every queue itself. A lookup whose read the deadline
    stopped, or whose audit could not finish a check, has not seen every item. Whatever it then
    found, missed or refused, it refuses with the retryable REVIEW_QUEUES_WARMING instead, so it
    never calls a present item missing or decides on one it saw in part. The lookup runs under its
    own child budget, ending a delivery reserve before the call's, so only its own stops count.
    A lookup inside another is a part of it: the reserve is held back once, and the outer one refuses.
    """
    budget = request_budget.current()
    if budget is None or budget is _LOOKUP_BUDGET.get():
        yield
        return
    with request_budget.leaving(request_budget.DELIVERY_RESERVE_SECONDS):
        lookup = request_budget.current()
        assert lookup is not None
        token = _LOOKUP_BUDGET.set(lookup)
        try:
            with request_budget.checking_budget(lookup):
                yield
        except request_budget.ReadBudgetExhausted:
            raise queues_warming(vault_root) from None
        except ValueError:
            if lookup.yielded():
                raise queues_warming(vault_root) from None
            raise
        finally:
            _LOOKUP_BUDGET.reset(token)
        if lookup.yielded():
            raise queues_warming(vault_root)


def _about(seconds: float) -> str:
    """A wait in the unit a person reads, after "in": minutes up to two hours, then hours."""
    minutes = round(seconds / 60)
    if minutes < 1:
        return "under a minute"
    if minutes < 120:
        return f"about {minutes} minute{'' if minutes == 1 else 's'}"
    return f"about {round(seconds / 3600)} hours"


def queues_warming(vault_root: Path, unread: review_lookup.Unread | None = None) -> OpError:
    """The refusal of a lookup that could not read every queue, with what is true of the review pass.

    `unread` names a cause other than the pass, and what helps where a retry does not.

    A retry advice is promised only where a retry can find the lookup faster: a pass runs or is due
    within the retry wait, or no pass serves this call and its lookup is its own. After a failed or
    abandoned pass the next one may be hours away, and the refusal says so instead.
    """
    reading = review_pass.status(vault_root)
    pass_state: dict[str, object] = {
        "state": reading.state,
        "serves_this_caller": reading.serves_caller,
        "limit_seconds": round(reading.limit),
    }
    if reading.running_for is not None:
        pass_state["running_for_seconds"] = round(reading.running_for)
    if reading.next_pass_in is not None:
        pass_state["next_pass_in_seconds"] = round(reading.next_pass_in)
        pass_state["next_pass_at"] = (
            (dt.datetime.now(dt.UTC) + dt.timedelta(seconds=reading.next_pass_in))
            .isoformat(timespec="seconds")
            .replace("+00:00", "Z")
        )
    lead = "This review item could not be opened in time, so nothing was decided."
    coming = reading.running_for is not None or (
        reading.next_pass_in is not None and reading.next_pass_in * 1000 <= QUEUES_WARMING_RETRY_MS
    )
    if unread is not None and unread.why:
        why = unread.why
        summary = "That review item could not be opened. Nothing was decided."
        fix = unread.fix or "Retry the same call with the same arguments."
        retry = None if unread.fix else QUEUES_WARMING_RETRY_MS
    elif not reading.serves_caller or reading.state in (review_pass.UNAVAILABLE, review_pass.HELD):
        # No pass answers this call, so its own lookup is all there is, as before.
        why = "No review pass answered this call, so it read every page itself."
        summary, fix, retry = (
            "That review item could not be opened in time.",
            "Retry the same call once: this call left the pages that it read ready, so the next can get "
            "further. If that ends the same way, list the review items again and use an id from that list.",
            QUEUES_WARMING_RETRY_MS,
        )
    elif coming:
        why = "A review pass is running or due now, and the lookup answers at once when it finishes."
        summary = "That review item could not be opened yet. A background review of your memory is under way."
        fix, retry = "Retry the same call with the same arguments.", QUEUES_WARMING_RETRY_MS
    else:
        wait = _about(reading.next_pass_in or 0.0)
        ended = {
            review_pass.ABANDONED: "The last review pass was abandoned at its time limit",
            review_pass.FAILED: "The last review pass failed",
            review_pass.STALE: "The held review pass predates the latest change",
            review_pass.PARTIAL: "The last review pass did not finish every check",
        }.get(reading.state, "No review pass is held")
        why = f"{ended}. The next can start in {wait}."
        summary = (
            "That review item could not be opened yet. "
            f"The next background review of your memory can start in {wait}."
        )
        fix = "Retry the same call with the same arguments after that time."
        # A pass due within a minute is worth one timed retry; an agent is not asked to wait out a longer one.
        due = reading.next_pass_in
        retry = max(QUEUES_WARMING_RETRY_MS, round(due * 1000)) if due is not None and due < 60 else None
    return OpError(
        "REVIEW_QUEUES_WARMING",
        f"{lead} {why}",
        fix,
        details={
            "user_summary": summary,
            "diagnostics": {"review_pass": pass_state},
            **({"retry_after_ms": retry} if retry is not None else {}),
        },
    )


def _resolve_item_by_ref(
    vault_root: Path,
    reference: str,
    *,
    expected_fingerprint: str | None = None,
    today=None,
) -> AttentionItem:
    """Resolve one current review item by its stable review reference.

    The default union is searched first, then activation, and only then the opt-in
    epistemic queues. That order is the contract, not an optimisation: a counter
    that hands out a reference an agent is told to act on must hand out one the
    triage surface can resolve, and a `question_aging` or `unfinished_experiments`
    item was reachable by no path at all — read on every carrier, impossible to
    dismiss. Widening the search only after a miss buys that without moving a
    single existing item's identity.

    A ref that a due-state row published names one page, and its item comes from
    that page's own check first (`_item_from_projection`): the same item the
    whole-vault passes below return, without them. Only a ref no stored entry
    names, or one whose page no longer reproduces the entry, takes those passes.
    """
    if context_refs.parse_ref(reference, HOLD_REVIEW_NAMESPACE) is not None:
        from .domain_packs import held

        return held_pack_item(vault_root, held.lookup(vault_root, reference).finding(), today=today)
    wanted = review_state_module.parse_review_ref(reference)
    bounded = _item_from_projection(vault_root, wanted, expected_fingerprint, today=today)
    if bounded is not None:
        return bounded
    found: AttentionItem | None = None
    for resolver in (attention, activation):
        # A scan to resolve ONE reference. Stamping it would record a first
        # surfacing for every item in the vault on a request that shows one.
        report = resolver(
            vault_root, limit=0, state="all", today=today, record_surfacing=False
        )
        for item in report.items:
            if item.item_id == wanted:
                found = item
                break
        if found is not None:
            break

    wider = _item_by_ref_fallback(vault_root, wanted, today=today)
    if expected_fingerprint and wider is not None and wider.fingerprint != expected_fingerprint:
        # Page-level queues that share the bare `target_ref` id fuse into one item, so the
        # fused fingerprint differs from a due row's component fingerprint.  When a
        # caller round-trips the exact component fingerprint it was shown, resolve that
        # category alone instead of converting the request into a different fused
        # decision.
        refs = review_state_module.refs_for_paths(
            vault_root, review_state_module.component_paths(wider)
        )
        for reason in wider.reasons:
            category = str(reason.get("category") or "")
            if category not in ATTENTION_CATEGORIES:
                continue
            related_paths = sorted(
                {
                    path
                    for path in (reason.get("related_paths") or [])
                    if path != wider.path and path in refs
                }
            )
            component = review_state_module.component_fingerprint(
                target_ref=str(wider.target_ref or refs.get(wider.path) or ""),
                reason=reason,
                related_refs=[refs[path] for path in related_paths],
            )
            if component != expected_fingerprint:
                continue
            narrowed = attention(
                vault_root,
                categories=[category],
                limit=0,
                state="all",
                today=today,
                record_surfacing=False,
            )
            for item in narrowed.items:
                if item.item_id == wanted and item.fingerprint == expected_fingerprint:
                    return item
    if found is None:
        if wider is None:
            raise ValueError(
                f"REVIEW_ITEM_NOT_FOUND: no current review item for {reference}"
            )
        return wider

    # The default union answered, so its item is the answer — same `item_id`,
    # same `fingerprint`, same `categories` as before this fallback existed. The
    # wider view only contributes the component identities the default surface
    # cannot see, so a decision on this ref also quiets the opt-in signal that
    # shares it. One extra pass on an explicit, infrequent triage call.
    # A caller that names the fingerprint of a one-family item was shown that signal alone.
    shown_alone = expected_fingerprint == found.fingerprint and len(found.categories) == 1
    if wider is not None and wider is not found and not shown_alone:
        extra = [
            (category, value)
            for category, value in review_state_module.component_fingerprints(
                vault_root, wider, with_category=True
            )
            if value != found.fingerprint
        ]
        if extra:
            found.triage_components = extra
    return found


def held_pack_item(vault_root: Path, finding: AuditFinding, *, today=None) -> AttentionItem:
    item = item_for_finding(vault_root, finding, today=today)
    if item is None:
        raise ValueError("REVIEW_ITEM_NOT_FOUND: no current held part for this review item")
    return item


def item_for_finding(vault_root: Path, finding: AuditFinding, *, today=None) -> AttentionItem | None:
    """The review item of one finding, with its id and review state, without a whole-vault pass; None when hidden."""
    now = dt.datetime.now(dt.UTC)
    payload = _review_state_payload(vault_root)
    categories = {finding.category}
    excluded, annotations = _excluded_families(payload, requested=categories, state="all")
    report = _apply_review_state(
        vault_root, _rank(_reviewable(vault_root, [finding], excluded=excluded, now=now), categories=categories, limit=1),
        state="all", limit=1, today=today or now.date(), payload=payload, annotations=annotations, record_surfacing=False,
    )
    return report.items[0] if report.items else None


def _quiet_offers(
    vault_root: Path, items: list[AttentionItem], *, payload: dict | None
) -> list[dict]:
    """Arm the once-only quiet offer for any family this surfacing actually shows.

    Only the families of the items being RETURNED, and only when this is a real
    surfacing (`record_surfacing`) rather than an internal lookup — an offer made
    to nobody would be spent, and the offer is made once.

    Failure-isolated, exactly like the first-surfaced ledger and for the same
    reason: a read surface must not fail, slow past its budget, or change its
    content because an advisory could not be written. An unwritable store simply
    makes the offer on a later surfacing.
    """
    if not items:
        return []
    families: list[str] = []
    for item in items:
        for category in item.categories:
            if category not in families:
                families.append(category)
    store = review_state_module.ReviewStateStore(vault_root)
    offers: list[dict] = []
    for family in families:
        try:
            offer = store.arm_quiet_offer(family, known=payload)
        except (OSError, ValueError) as error:
            log.debug("quiet offer not armed for %s: %s", family, error)
            continue
        if offer:
            offers.append(offer)
    return offers


def _stamp_first_surfaced(
    vault_root: Path, items: list[AttentionItem], *, known: dict | None = None
) -> None:
    """Record, and then annotate, the first time each RETURNED item was shown.

    Only the items this report actually returns: an item the state view filtered
    out, or one an excluded family removed before fusion, was never composed
    onto a served surface, and a ledger that recorded it would be measuring the
    runtime's internals rather than what a person saw.

    Egress is consulted first, and separately from the report. Attention itself
    is not the disclosure boundary — the governance plane projects this payload
    after it is returned — so without this the ledger would record a page the
    requesting audience is about to be told nothing about. It fails CLOSED:
    a release plane that cannot decide records nothing, because a ledger entry
    is cheap to miss and impossible to unsee.
    """
    if not items:
        return
    entries = _recordable(vault_root, items)
    if not entries:
        return
    stamps = review_state_module.record_surfaced(
        vault_root, entries, surface="review", known=known
    )
    for item in items:
        value = stamps.get(f"{item.item_id}:{item.fingerprint}")
        if value:
            item.first_surfaced_at = value


def _recordable(
    vault_root: Path, items: list[AttentionItem]
) -> list[tuple[str, str, str | None]]:
    """The `(item_id, fingerprint, family)` rows this audience may have a ledger row for.

    The family is the item's one category. A fused item two families flag has
    none, as in `review_state.apply_for_item`: charging either family would
    count a surfacing the other one made.

    The egress consult runs inside its OWN disclosure boundary, mirroring
    `due_state.block_for_write` and for the same reason: `release_walk_filter`
    records one decision per page it judges, and judging them inside an
    enclosing collector would attach N pages the caller never touched to that
    caller's governance receipt. A write's receipt would then list every item
    on the review surface. Those decisions are real and are collected; they
    belong to this ledger write rather than to whatever ran around it.
    """
    from .governance import egress as egress_module

    with egress_module.disclosure_boundary(Path(vault_root), "review_ledger"):
        keep = _egress_keep(vault_root)
        return [
            (
                item.item_id,
                item.fingerprint,
                item.categories[0] if len(item.categories) == 1 else None,
            )
            for item in items
            if item.item_id
            and item.fingerprint
            and (keep is None or keep(item.path))
        ]


def _egress_keep(vault_root: Path):
    """The release filter for this audience, or `None` when nothing to record.

    `None` means "record nothing", which is the fail-closed direction. An
    unconfigured vault takes the release plane's own empty-policy fast path and
    returns a filter that keeps everything, so the ordinary case costs one call.
    """
    try:
        from .governance import egress as egress_module

        return egress_module.stored_row_filter(Path(vault_root))
    except Exception:  # noqa: BLE001 — an undecidable release plane records nothing
        log.debug("release filter unavailable; not recording first-surfaced", exc_info=True)
        return lambda _path: False


@call_spans.timed("attention.review_state")
def _apply_review_state(
    vault_root: Path,
    report: AttentionReport,
    *,
    state: str,
    limit: int,
    today=None,
    identity_namespace: str | None = None,
    payload: dict | None = None,
    annotations: dict[str, str] | None = None,
    record_surfacing: bool = True,
) -> AttentionReport:
    from .domain_packs import held

    all_paths: list[str] = []
    for item in report.items:
        if item.categories == [HOLD_REVIEW_CATEGORY]:
            continue
        all_paths.append(item.path)
        for reason in item.reasons:
            all_paths.extend(reason.get("related_paths") or [])
    refs = review_state_module.refs_for_paths(vault_root, all_paths)
    store = review_state_module.ReviewStateStore(vault_root)
    state_payload = payload if payload is not None else store.load()
    annotations = annotations or {}
    state_summary = {state: 0 for state in review_state_module.VALID_STATES}

    for item in report.items:
        pack_item = item.categories == [HOLD_REVIEW_CATEGORY]
        target_ref = held.reference(item.reasons[0]["meta"]) if pack_item else refs[item.path]
        identity = (
            # A reference inside a longer key keeps its stored spelling (`review_state.item_id`).
            f"{identity_namespace}:{context_refs.stored(target_ref)}"
            if identity_namespace
            else target_ref
        )
        partitions = {
            str((reason.get("meta") or {}).get("review_partition") or "")
            for reason in item.reasons
            if (reason.get("meta") or {}).get("review_partition")
        }
        partition = next(iter(partitions)) if len(partitions) == 1 else None
        review_id = review_state_module.item_id(identity, partition=partition)
        related_paths = sorted(
            {
                path
                for reason in item.reasons
                for path in (reason.get("related_paths") or [])
                if path != item.path
            }
        )
        related_refs = [refs[path] for path in related_paths if path in refs]
        signal_fingerprint = review_state_module.fingerprint(
            target_ref=target_ref,
            categories=item.categories,
            reasons=item.reasons,
            related_refs=related_refs,
        )
        effective, decision = store.effective_state(
            review_id,
            signal_fingerprint,
            today=today,
            payload=state_payload,
        )
        state_resolved_only = "entity_type_unregistered" in item.categories
        if effective == "open":
            # No item-level decision APPLIES (none recorded, or a snooze that has
            # since lapsed), so a competing-alternatives stance recorded on the
            # contradiction pair itself still governs. The item-level record is
            # checked first because it is the more specific decision about this
            # exact signal composite.
            # Annotating here also makes a partially-stanced item legible: a reader
            # sees which reason is already dispositioned, and the `pair_ref` that
            # addresses it, instead of an ordinary-looking open item.
            stances = contradiction_stance_module.annotate_reasons(
                vault_root,
                item.reasons,
                store=store,
                payload=state_payload,
                refs=refs,
            )
            # EVERY conflict on the anchor must be dispositioned before the item is:
            # one un-stanced rival — a newly drifted pair, say — is still open
            # review work, so the item honestly reopens.
            if stances and all(stance is not None for stance in stances.values()):
                effective = "competing"
                decision = stances[min(stances)]
        if state_resolved_only:
            effective = "open"
        for reason in item.reasons:
            if reason.get("category") == "entity_type_unregistered":
                reason["state_resolved_only"] = True
                reason["decision"] = None
            else:
                reason["decision"] = decision.action if decision is not None else None
        item.item_id = review_id
        item.ref = target_ref if pack_item else review_state_module.review_ref(review_id)
        item.target_ref = target_ref
        item.related_refs = related_refs
        item.fingerprint = signal_fingerprint
        item.state = effective
        item.state_detail = decision.as_dict() if decision is not None else None
        for category in item.categories:
            if category in annotations:
                item.disposition = annotations[category]
                break
        state_summary[effective] += 1

    if state == "all":
        eligible = list(report.items)
    else:
        eligible = [item for item in report.items if item.state == state]
    shown_items = eligible[:limit] if limit > 0 else eligible
    offers: list[dict] = []
    if record_surfacing:
        _stamp_first_surfaced(vault_root, shown_items, known=payload)
        offers = _quiet_offers(vault_root, shown_items, payload=state_payload)
    total = len(eligible)
    truncated = total - len(shown_items)
    note = _build_note(
        len(shown_items),
        total,
        truncated,
        report.upstream_truncated,
    )
    return AttentionReport(
        items=shown_items,
        summary=report.summary,
        shown=len(shown_items),
        total=total,
        truncated=truncated,
        upstream_truncated=report.upstream_truncated,
        note=note,
        all_total=len(report.items),
        state_summary=state_summary,
        coverage=report.coverage,
        meta=report.meta,
        quiet_offers=offers or None,
    )

"""Private writer-neutral semantic creation preflight and commit routing."""

from __future__ import annotations

import base64
import binascii
import contextlib
import contextvars
import datetime as dt
import functools
import hashlib
import json
import logging
import os
import re
import time
import uuid
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from . import (
    activation_manifest,
    call_spans,
    capabilities,
    find_corpus,
    freshness,
    header_links,
    lifecycle_statuses,
    memory_schema,
    metrics,
    note_types,
    obsidian_links,
    origin_bindings,
    page_lineage,
    prior_claims,
    project_membership,
    promotions,
    provenance,
    relation_barrier,
    relation_registry,
    relation_review,
    request_budget,
    semantic_authoring,
    semantic_contract,
    semantic_index,
    semantic_language_registry,
    semantic_units,
    source_closure,
    source_custody,
    temporal,
    trash_metadata,
    unit_edges,
    unit_references,
    vault,
    vault_skills,
    write_advice,
)
from . import (
    find as find_module,
)
from .cli_ops import target_unavailable
from .kbdir import is_in_managed_root, managed_form, managed_relative, managed_split
from .mutation_timings import MutationTimings, mutation_timing_span
from .vault_store import read

if TYPE_CHECKING:
    from . import profile_lines
    from .vault_store.unit_anchors import AnchorLanding
    from .vault_store.write import Expect as StoreExpectation
    from .vocabulary_auxiliaries import PrimaryAdmission

log = logging.getLogger(__name__)
DUPLICATE_SEMANTIC_ANCHOR = "DUPLICATE_SEMANTIC_ANCHOR"

# v2 froze the authored *instant* alongside the authored day. v1 tokens are
# rejected: a token minted before the bump carries no knowledge-time stamp,
# and inferring one at commit is exactly the non-determinism the freeze exists
# to prevent. Clients mid validate->commit re-validate once at the boundary.
_TOKEN_VERSION = 3
_MAX_TOKEN_BYTES = 12 * 1024
_EXISTING_OPERATIONS = frozenset({"edit", "observe", "tier2_overwrite", "tier2_append"})
_FEEDBACK_FINDING_LIMIT = 32
_FEEDBACK_RELATION_FACT_LIMIT = 16
_FEEDBACK_ITEM_LIMIT = 32
_FEEDBACK_COUNT_LIMIT = 32
_FEEDBACK_STRING_BYTE_LIMIT = 256
_FEEDBACK_NESTED_ITEM_LIMIT = 8
_FEEDBACK_BYTE_BUDGET = 120 * 1024
_RECOVERY_REVIEW_LIMIT = 256
_RECOVERY_FEEDBACK_ENTRY_LIMIT = 32
_POSTHOC_FINDING_LIMIT = 256
_POSTHOC_PATH_LIMIT = 64
_POSTHOC_SUMMARY_LIMIT = 64
_POSTHOC_BYTE_BUDGET = 120 * 1024
# The wikilink shape a move rewrites; `structured_files` rewrites the same links through it.
MOVE_WIKILINK_PATTERN = re.compile(r"\[\[([^\]\|\n]+?)(\|[^\]\n]*)?\]\]")
_MAX_REVIEWED_STAMP_AGE = dt.timedelta(hours=24)
_MAX_REVIEWED_STAMP_SKEW = dt.timedelta(minutes=5)


def _structured_item_product_route(source: str) -> str | None:
    """Return the owning mutation surface for an exact structured-item identity."""
    try:
        frontmatter, _body, marker = vault.parse_frontmatter(source, strict=True)
    except vault.FrontmatterError:
        return None
    if marker is None or type(frontmatter.get("schema_version")) is not int:
        return None
    item_type = frontmatter.get("type")
    identity_field, route = (
        ("plan_id", "plan_memory")
        if item_type == "plan"
        else ("record_id", "record_memory")
        if item_type == "record"
        else (None, None)
    )
    if identity_field is None:
        return None
    try:
        uuid.UUID(str(frontmatter.get("collection_id", "")))
        uuid.UUID(str(frontmatter.get(identity_field, "")))
    except (ValueError, AttributeError, TypeError):
        return None
    return route


def _reject_generic_structured_item_write(path: str, source: str) -> None:
    route = _structured_item_product_route(source)
    if route is None:
        return
    # The route is a grouped command; the message names the tool the active surface lists for its writes.
    owner = capabilities.active_tools_text(route, "write")
    raise SemanticWriteError(
        "STRUCTURED_ITEM_REQUIRES_PRODUCT_ROUTE",
        f"{path} is owned by {owner}; use that product route so its schema and audit chain remain valid",
    )


def rewrite_wikilinks_for_move(
    text: str, old_rel: str, new_rel: str, spellings: Collection[str] = (),
) -> tuple[str, int]:
    """Pure canonical path-only rewrite shared by move staging and review carry.

    It rewrites the links a write reads as live (`vault.rewritable_link_ranges`): a link in code,
    in a fence or in an origin carrier keeps its bytes. The pointer-write proof counts links by
    the same grammar, so a page it must admit changes only inside link targets.
    The count covers only links whose bytes change. A bare-name link to a file
    that keeps its basename resolves as before and keeps its bytes, so a page
    holding only such links is neither rewritten nor, when append-only, refused.
    `spellings` are the link keys that name the old path in another letter case
    (`vault.case_link_keys`, `vault.case_spellings`); they count as its exact path.
    A link in the header is read and written through its value's YAML quoting (`header_links`), so
    the header reads as before with the new link; an unquoted value that cannot hold it is quoted.
    """
    old_no_ext = obsidian_links.without_suffix(old_rel)
    # The extensionless original stays distinct from a companion ending in .md.md.
    new_text = obsidian_links.page_text(new_rel)
    old_full = managed_form(old_no_ext)
    new_full = managed_form(new_text)
    old_stripped = managed_relative(old_full)
    new_stripped = managed_relative(new_full)
    old_basename = old_no_ext.rsplit("/", 1)[-1]
    quoting = header_links.LinkQuoting(text)
    if not (
        any(form in text for name in (old_basename, *spellings) for form in header_links.written_forms(name))
        or quoting.holds_escape()
    ):
        # Each target this move rewrites ends in the old basename, so a text without it holds none, unless
        # the header spells it with an escape (`Caf\u00e9`).
        # A batch asks this of every referring page for every move, and the link grammar below
        # costs more than this check.
        return text, 0
    new_basename = new_text.rsplit("/", 1)[-1]
    renamed = obsidian_links.without_suffix(new_rel).rsplit("/", 1)[-1] != old_basename
    edits: list[tuple[int, int, str]] = []
    for start, end in vault.rewritable_link_ranges(text):
        # A link's target holds no `|`, so the first one starts its alias.
        raw_target = text[start + 2 : end - 2].partition("|")[0]
        target = quoting.read(start, raw_target).strip()
        target_path, marker, anchor = target.partition("#")
        anchor_suffix = f"#{anchor}" if marker else ""
        target_path = target_path.rstrip()
        target_no_ext = obsidian_links.without_suffix(target_path)
        if target_no_ext in {old_full, old_stripped}:
            replacement = new_full if managed_split(target_path) is not None else new_stripped
        elif target_no_ext in spellings:
            replacement = new_full if target_no_ext.casefold() == old_full.casefold() else new_stripped
        elif (
            "/" not in target_no_ext
            and target_no_ext == old_basename
            and renamed
        ):
            replacement = new_basename
        else:
            continue
        if replacement + anchor_suffix != quoting.read(start, raw_target):
            edits.append((start + 2, start + 2 + len(raw_target), replacement + anchor_suffix))
    return (quoting.splice(edits) if edits else text), len(edits)


def _bounded_feedback_text(value: str, truncation: dict[str, int]) -> str:
    raw = value.encode("utf-8", errors="replace")
    if len(raw) <= _FEEDBACK_STRING_BYTE_LIMIT:
        return raw.decode("utf-8")
    ellipsis = "…"
    prefix = raw[: _FEEDBACK_STRING_BYTE_LIMIT - len(ellipsis.encode("utf-8"))]
    text = prefix.decode("utf-8", errors="ignore")
    retained = len(text.encode("utf-8"))
    truncation["strings_truncated"] += 1
    truncation["string_bytes_omitted"] += len(raw) - retained
    return text + ellipsis


def _bounded_feedback_value(value: Any, truncation: dict[str, int]) -> Any:
    if isinstance(value, str):
        return _bounded_feedback_text(value, truncation)
    if isinstance(value, (list, tuple)):
        retained = value[:_FEEDBACK_NESTED_ITEM_LIMIT]
        truncation["nested_items_omitted"] += len(value) - len(retained)
        return [_bounded_feedback_value(item, truncation) for item in retained]
    if isinstance(value, dict):
        bounded: dict[str, Any] = {}
        for raw_key, item in value.items():
            key = _bounded_feedback_text(str(raw_key), truncation)
            if key in bounded:
                suffix = f"#{len(bounded)}"
                key = _bounded_feedback_text(
                    key + suffix,
                    truncation,
                )
            bounded[key] = _bounded_feedback_value(item, truncation)
        return bounded
    return value


def _feedback_serialized_size(value: dict[str, Any]) -> int:
    return len(json.dumps(value, ensure_ascii=True, sort_keys=True).encode("utf-8"))


def _fit_feedback_byte_budget(value: dict[str, Any]) -> dict[str, Any]:
    """Deterministically omit retained items until canonical JSON is bounded."""
    relation = value.get("relation_disposition")
    top_omitted = value["omitted_counts"]
    candidates: list[tuple[dict[str, Any], str, dict[str, int]]] = [
        (value, "warnings", top_omitted),
        (value, "errors", top_omitted),
        (value, "blocking_findings", top_omitted),
        (value, "findings", top_omitted),
        (value, "actions", top_omitted),
    ]
    if isinstance(relation, dict):
        relation_omitted = relation["omitted_counts"]
        candidates.extend(
            (
                (relation, "rejected_facts", relation_omitted),
                (relation, "qualifying_facts", relation_omitted),
                (relation, "qualifying_directions", relation_omitted),
                (relation, "actions", relation_omitted),
            )
        )

    while _feedback_serialized_size(value) >= _FEEDBACK_BYTE_BUDGET:
        removed_total = 0
        for container, key, omitted in candidates:
            items = container[key]
            if not items:
                continue
            keep = len(items) // 2
            removed = len(items) - keep
            del items[keep:]
            omitted[key] = omitted.get(key, 0) + removed
            removed_total += removed
        if removed_total == 0:
            break
        value["truncation"]["budget_items_omitted"] += removed_total
    value["omitted_counts"] = dict(sorted(top_omitted.items()))
    if isinstance(relation, dict):
        relation["omitted_counts"] = dict(sorted(relation["omitted_counts"].items()))
    return value


_ERROR_FINDING_LIMIT = semantic_contract.ERROR_FINDING_LIMIT

# Single renderer, shared with relation_review via semantic_contract. Keeping a
# second copy here would let the two blocking paths drift apart, which is the
# whole failure this reporting was added to prevent.
_blocking_finding_text = semantic_contract.blocking_finding_text
_blocking_reason = semantic_contract.blocking_reason


def _blocking_reason_for_evaluations(
    evaluations: Sequence[Any],
    prefix: str = "semantic contract has blocking findings",
) -> str:
    """Same as `_blocking_reason` for multi-page operations (move, recovery).

    `should_block` on these preflights is an `any()` across evaluations, so the
    blocking findings are spread over several pages. Naming the page each
    finding came from is what makes a multi-page rejection actionable.
    """
    findings = tuple(
        finding for item in evaluations for finding in item.contract_result.blocking_findings
    )
    if not findings:
        return prefix
    shown = findings[:_ERROR_FINDING_LIMIT]
    rendered = "; ".join(_blocking_finding_text(item) for item in shown)
    omitted = len(findings) - len(shown)
    if omitted:
        rendered += f"; +{omitted} more ({semantic_contract.VALIDATE_FORM} returns the full set)"
    return f"{prefix}: {rendered}"


def _bounded_semantic_feedback(
    result: semantic_contract.SemanticContractResult,
) -> dict[str, Any]:
    """Project a full internal result into deterministic bounded writer feedback."""
    omitted: dict[str, int] = {}
    truncation = {
        "strings_truncated": 0,
        "string_bytes_omitted": 0,
        "nested_items_omitted": 0,
    }

    def findings(
        name: str, values: tuple[semantic_contract.ContractFinding, ...]
    ) -> list[dict[str, Any]]:
        if len(values) > _FEEDBACK_FINDING_LIMIT:
            omitted[name] = len(values) - _FEEDBACK_FINDING_LIMIT
        return [
            _bounded_feedback_value(item.as_dict(), truncation)
            for item in values[:_FEEDBACK_FINDING_LIMIT]
        ]

    def items(name: str, values: tuple[str, ...]) -> list[str]:
        if len(values) > _FEEDBACK_ITEM_LIMIT:
            omitted[name] = len(values) - _FEEDBACK_ITEM_LIMIT
        return [_bounded_feedback_text(item, truncation) for item in values[:_FEEDBACK_ITEM_LIMIT]]

    kind_counts = result.kind_counts[:_FEEDBACK_COUNT_LIMIT]
    category_counts = result.category_counts[:_FEEDBACK_COUNT_LIMIT]
    if len(result.kind_counts) > _FEEDBACK_COUNT_LIMIT:
        omitted["kind_counts"] = len(result.kind_counts) - _FEEDBACK_COUNT_LIMIT
    if len(result.category_counts) > _FEEDBACK_COUNT_LIMIT:
        omitted["category_counts"] = len(result.category_counts) - _FEEDBACK_COUNT_LIMIT

    relation_value: dict[str, Any] | None = None
    disposition = result.relation_disposition
    if disposition is not None:
        relation_omitted: dict[str, int] = {}

        def relation_items(name: str, values: tuple[str, ...]) -> list[str]:
            if len(values) > _FEEDBACK_ITEM_LIMIT:
                relation_omitted[name] = len(values) - _FEEDBACK_ITEM_LIMIT
            return [
                _bounded_feedback_text(item, truncation) for item in values[:_FEEDBACK_ITEM_LIMIT]
            ]

        if len(disposition.qualifying_facts) > _FEEDBACK_RELATION_FACT_LIMIT:
            relation_omitted["qualifying_facts"] = (
                len(disposition.qualifying_facts) - _FEEDBACK_RELATION_FACT_LIMIT
            )
        if len(disposition.rejected_facts) > _FEEDBACK_RELATION_FACT_LIMIT:
            relation_omitted["rejected_facts"] = (
                len(disposition.rejected_facts) - _FEEDBACK_RELATION_FACT_LIMIT
            )
        relation_value = {
            "kind": disposition.kind,
            "satisfied": disposition.satisfied,
            "current": disposition.current,
            "qualifying_directions": relation_items(
                "qualifying_directions", disposition.qualifying_directions
            ),
            "qualifying_facts": [
                _bounded_feedback_value(fact.as_dict(), truncation)
                for fact in disposition.qualifying_facts[:_FEEDBACK_RELATION_FACT_LIMIT]
            ],
            "rejected_facts": [
                _bounded_feedback_value(item.as_dict(), truncation)
                for item in disposition.rejected_facts[:_FEEDBACK_RELATION_FACT_LIMIT]
            ],
            "actions": relation_items("actions", disposition.actions),
            "omitted_counts": dict(sorted(relation_omitted.items())),
        }
        if disposition.kind == "qualifying_relation":
            # A fact that only the weaker connectivity lane accepts is also listed as rejected by the typed lane.
            relation_value["qualifying_signal"] = disposition.qualifying_signal

    value = {
        "mode": _bounded_feedback_text(result.mode, truncation),
        "operation": _bounded_feedback_text(result.operation, truncation),
        "findings": findings("findings", result.findings),
        "errors": findings("errors", result.errors),
        "warnings": findings("warnings", result.warnings),
        "blocking_findings": findings("blocking_findings", result.blocking_findings),
        "should_block": result.should_block,
        "semantic_unit_count": result.semantic_unit_count,
        "compact_unit_count": result.compact_unit_count,
        "rich_unit_count": result.rich_unit_count,
        "kind_counts": _bounded_feedback_value(dict(kind_counts), truncation),
        "category_counts": _bounded_feedback_value(dict(category_counts), truncation),
        # Already bounded to at most eight deterministic entries in the shared
        # leaf; adapters carry it verbatim and never recompute it.
        "category_feedback": [entry.as_dict() for entry in result.category_feedback],
        "category_feedback_omitted": result.category_feedback_omitted,
        **({"not_linked_yet": True} if result.not_linked_yet else {}),
        "relation_disposition": relation_value,
        "actions": items("actions", result.actions),
        "omitted_counts": dict(sorted(omitted.items())),
        "truncation": {
            "byte_budget": _FEEDBACK_BYTE_BUDGET,
            **truncation,
            "budget_items_omitted": 0,
        },
    }
    return _fit_feedback_byte_budget(value)


def _unique_json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    value: dict[str, Any] = {}
    for key, item in pairs:
        if key in value:
            raise ValueError("duplicate JSON key")
        value[key] = item
    return value


@dataclass(slots=True)
class SemanticWriteError(ValueError):
    code: str
    reason: str
    validation_findings: tuple[semantic_contract.ContractFinding, ...] = ()
    details: dict[str, Any] | None = None
    #: The request fields the caller must add, for a refusal that names them.
    missing: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        ValueError.__init__(self, f"{self.code}: {self.reason}")

    def as_semantic_validation_error(self) -> dict[str, Any] | None:
        """Project only canonical semantic-authoring refusals for public facades."""
        if self.code == source_closure.UNRESOLVED_CODE:
            return {
                "code": self.code,
                "message": self.reason,
                "remediation": source_closure.UNRESOLVED_REMEDIATION,
                **dict(self.details or {}),
                "mutated": False,
            }
        if self.code in relation_barrier.REMEDIATIONS:
            return {
                "code": self.code,
                "message": self.reason,
                "remediation": relation_barrier.REMEDIATIONS[self.code],
                **dict(self.details or {}),
                "validation_state": "rejected",
                "mutated": False,
            }
        canonical = semantic_authoring.AUTHORING_CONTRACT.findings
        authored = tuple(
            finding for finding in self.validation_findings if finding.code in canonical
        )
        if not authored:
            return None
        by_code = {finding.code: finding for finding in authored}
        primary = by_code.get("missing_semantic_unit", authored[0])
        definition = canonical[primary.code]
        if primary.code == "missing_semantic_unit":
            compact = definition["compact_remediation"]
            rich = definition["rich_remediation"]
            remediation = f"{compact} {rich}"
        else:
            compact = None
            rich = None
            remediation = definition["remediation"]
        # Every other blocking finding names its own fix too, so that one corrected call can pass.
        others = dict.fromkeys(
            finding.remediation for finding in self.validation_findings
            if finding is not primary and finding.severity == "error" and finding.remediation
            and finding.remediation not in remediation
        )
        if others:
            remediation = " ".join((remediation, "Also:", *others))
        payload: dict[str, Any] = {
            # The finding keys are the authoring contract's lowercase names, which `findings` keeps; the reply's
            # own code takes the upper-case form that every other refusal code has.
            "code": primary.code.upper(),
            "message": primary.detail or definition["when"],
            "remediation": remediation,
            "findings": [finding.as_dict() for finding in self.validation_findings],
            "validation_state": "rejected",
            "mutated": False,
        }
        if compact is not None:
            payload["compact_remediation"] = compact
        if rich is not None:
            payload["rich_remediation"] = rich
        return payload


@dataclass(frozen=True, slots=True)
class PosthocPageEvaluation:
    """One governed Markdown page evaluated against a shared current corpus."""

    path: str
    contract_result: semantic_contract.SemanticContractResult
    grandfathered: bool
    activation: Literal["current", "prospective"]


def _posthoc_finding_sort_key(item: dict[str, Any]) -> tuple[Any, ...]:
    code = str(item.get("code") or "")
    resolved_rule = tuple(str(value) for value in item.get("resolved_rule") or ())
    rule = resolved_rule[2] if len(resolved_rule) >= 3 else ""
    namespace = resolved_rule[0] if resolved_rule else ""
    current = item.get("activation") == "current"
    if (
        current
        and item.get("grandfathered") is not True
        and item.get("severity") == "error"
    ):
        priority = 0
    elif rule == "syntax" or (
        namespace in {"categories", "kinds"} and (rule == "registry" or "REGISTRY" in code.upper())
    ):
        priority = 1
    elif code == "RELATION_DISPOSITION_MISSING":
        priority = 3
    else:
        priority = 2
    identity = json.dumps(
        item.get("governed_element_identity") or (),
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return priority, code, str(item.get("path") or ""), identity


@dataclass(frozen=True, slots=True)
class PosthocBatch:
    """Bounded non-content projection shared by watcher, audit, and reconcile."""

    operation: Literal["watcher", "audit", "reconcile"]
    activation: Literal["current", "prospective"]
    evaluations: tuple[PosthocPageEvaluation, ...]
    corpus: semantic_contract.SemanticCorpusContext | None = None

    def as_dict(self, detail: Literal["actionable", "full"] = "actionable") -> dict[str, Any]:
        if detail not in {"actionable", "full"}:
            raise SemanticWriteError(
                "SEMANTIC_POSTHOC_INVALID_DETAIL",
                "posthoc detail must be actionable or full",
            )
        full = detail == "full"
        audit_projection = self.operation == "audit"
        findings: list[dict[str, Any]] = []
        summary: dict[str, int] = {}
        bounded = {
            "strings_truncated": 0,
            "string_bytes_omitted": 0,
            "nested_items_omitted": 0,
        }
        # Census over EVERY evaluation, not only the ones that produced a finding.
        # Satisfied pages emit no finding, so counting findings alone would report a
        # reviewed-none share of 100% on a healthy vault.
        disposition_census: dict[str, int] = {}
        for evaluation in self.evaluations:
            disposition = evaluation.contract_result.relation_disposition
            disposition_value = (
                {
                    "kind": disposition.kind,
                    "satisfied": disposition.satisfied,
                    "current": disposition.current,
                }
                if disposition is not None
                else None
            )
            if disposition is None:
                census_key = "not_applicable"
            elif disposition.kind == "qualifying_relation":
                signal = getattr(disposition, "qualifying_signal", "typed")
                census_key = f"qualifying_relation_{signal}"
            else:
                census_key = disposition.kind
            disposition_census[census_key] = disposition_census.get(census_key, 0) + 1
            for finding in evaluation.contract_result.findings:
                summary[finding.code] = summary.get(finding.code, 0) + 1
                item = {
                    "path": evaluation.path,
                    "code": finding.code,
                    "severity": finding.severity,
                    "governed_element_identity": list(finding.governed_element_identity),
                    "resolved_rule": list(finding.resolved_rule),
                    "relation_disposition": disposition_value,
                    "actions": list(evaluation.contract_result.actions),
                    "activation": evaluation.activation,
                    "grandfathered": evaluation.grandfathered,
                }
                findings.append(item if full else _bounded_feedback_value(item, bounded))
        total = len(findings)
        ordered_for_bounds = False
        if not full and audit_projection and total > _POSTHOC_FINDING_LIMIT:
            findings.sort(key=_posthoc_finding_sort_key)
            ordered_for_bounds = True
        if not full:
            findings = findings[:_POSTHOC_FINDING_LIMIT]
        omitted = total - len(findings)
        if full:
            evaluated_paths = [item.path for item in self.evaluations]
        else:
            evaluated_paths = [
                _bounded_feedback_text(item.path, bounded)
                for item in self.evaluations[:_POSTHOC_PATH_LIMIT]
            ]
        summary_items = sorted(summary.items())
        retained_summary = dict(
            summary_items if full or audit_projection else summary_items[:_POSTHOC_SUMMARY_LIMIT]
        )
        value: dict[str, Any] = {
            "operation": self.operation,
            "activation": self.activation,
            "evaluated_paths": evaluated_paths,
            "semantic_contract_findings": findings,
            "semantic_contract_summary": retained_summary,
            "relation_disposition_summary": dict(sorted(disposition_census.items())),
            "omitted_counts": {
                "evaluated_paths": len(self.evaluations) - len(evaluated_paths),
                "semantic_contract_findings": omitted,
                "semantic_contract_summary": len(summary_items) - len(retained_summary),
            },
            "truncation": {
                "byte_budget": None if full else _POSTHOC_BYTE_BUDGET,
                "finding_limit": None if full else _POSTHOC_FINDING_LIMIT,
                "path_limit": None if full else _POSTHOC_PATH_LIMIT,
                "summary_limit": (None if full or audit_projection else _POSTHOC_SUMMARY_LIMIT),
                **bounded,
                "budget_items_omitted": 0,
            },
        }
        if audit_projection or full:
            value["truncation"].update(
                {
                    "observation_complete": True,
                    "findings_complete": omitted == 0,
                }
            )
        if full:
            return value
        if (
            audit_projection
            and _feedback_serialized_size(value) >= _POSTHOC_BYTE_BUDGET
            and not ordered_for_bounds
        ):
            findings.sort(key=_posthoc_finding_sort_key)
        variable_collections = [
            ("semantic_contract_findings", findings),
            ("evaluated_paths", evaluated_paths),
        ]
        if not audit_projection:
            variable_collections.append(("semantic_contract_summary", retained_summary))
        while _feedback_serialized_size(value) >= _POSTHOC_BYTE_BUDGET:
            removed_total = 0
            for name, collection in variable_collections:
                if not collection:
                    continue
                keep = len(collection) // 2
                if isinstance(collection, dict):
                    retained_keys = list(collection)[:keep]
                    removed = len(collection) - len(retained_keys)
                    retained_values = {key: collection[key] for key in retained_keys}
                    collection.clear()
                    collection.update(retained_values)
                else:
                    removed = len(collection) - keep
                    del collection[keep:]
                value["omitted_counts"][name] += removed
                removed_total += removed
            value["truncation"]["budget_items_omitted"] += removed_total
            if removed_total == 0:
                break
        if audit_projection:
            value["truncation"]["findings_complete"] = (
                value["omitted_counts"]["semantic_contract_findings"] == 0
            )
        return value


def _posthoc_relative_path(root: Path, path: Path | str) -> str | None:
    candidate = Path(path)
    if candidate.is_absolute():
        try:
            return candidate.resolve().relative_to(root.resolve()).as_posix()
        except (OSError, ValueError):
            return None
    value = str(path).replace("\\", "/").lstrip("/")
    if not value:
        return None
    # Same shape as `semantic_contract._patch_corpus_files_changed_locked`: the
    # absolute branch already lands on real on-disk casing, so a caller-cased
    # relative path must be canonicalized too or the page silently drops out of
    # the batch (it keys a phantom sibling the corpus has never heard of).
    return vault.canonical_vault_rel(root, value)


def build_posthoc_corpus(
    vault_root: Path, *, status_basis: lifecycle_statuses.Basis
) -> tuple[semantic_contract.SemanticCorpusContext, semantic_language_registry.SemanticLanguageRegistry]:
    """The corpus and language registry a posthoc pass reads.

    A caller that needs the corpus before it evaluates builds it here, then passes both back to
    `evaluate_posthoc_batch`, so one pass reads the vault once.
    """
    root = Path(vault_root)
    registry = relation_registry.load_registry(root)
    language = semantic_language_registry.load_registry(root)
    corpus_registry, corpus_language = semantic_contract.corpus_registry_overrides(root, registry, language)
    corpus = semantic_contract.build_corpus_context(
        root, registry=corpus_registry, language_registry=corpus_language, status_basis=status_basis
    )
    return corpus, language


def evaluate_posthoc_batch(
    vault_root: Path,
    *,
    paths: list[Path | str] | tuple[Path | str, ...] | None = None,
    operation: Literal["watcher", "audit", "reconcile"],
    corpus: semantic_contract.SemanticCorpusContext | None = None,
    language_registry: semantic_language_registry.SemanticLanguageRegistry | None = None,
    saved_contracts: tuple[memory_schema.LoadedMemoryContract, ...] | None = None,
    status_basis: lifecycle_statuses.Basis | None = None,
) -> PosthocBatch:
    """Evaluate current governed Markdown once without writing or repairing it."""
    status_basis = status_basis or lifecycle_statuses.Basis(vault_root)
    if operation not in {"watcher", "audit", "reconcile"}:
        raise SemanticWriteError(
            "SEMANTIC_POSTHOC_INVALID_OPERATION",
            "posthoc semantic operation is unsupported",
        )
    root = Path(vault_root)
    if corpus is None:
        corpus, language = build_posthoc_corpus(root, status_basis=status_basis)
        resolved_saved_contracts = memory_schema.load_saved_contracts(root)
    else:
        language = language_registry or semantic_language_registry.load_registry(root)
        resolved_saved_contracts = (
            saved_contracts
            if saved_contracts is not None
            else memory_schema.load_saved_contracts(root)
        )
    manifest = activation_manifest.load_manifest(root)
    activation_status: Literal["current", "prospective"] = (
        "current" if manifest is not None else "prospective"
    )
    if paths is None:
        selected = sorted(corpus.pages)
    else:
        selected = sorted(
            {rel for path in paths if (rel := _posthoc_relative_path(root, path)) is not None}
        )

    contracts_by_scope: dict[
        tuple[tuple[str, ...], str | None], memory_schema.ResolvedMemoryContracts
    ] = {}
    evaluations: list[PosthocPageEvaluation] = []
    for rel_path in selected:
        request_budget.checkpoint()
        state = corpus.pages.get(rel_path)
        # Each selected page is this operation's own; its eligibility needs its class.
        semantic_contract.require_page_status(state)
        if state is None or not state.eligible_governed:
            continue
        # A posthoc pass reads the page; it never refuses for a withheld definition.
        state = semantic_contract.read_side(state)
        scope = (state.projects, state.page_type)
        contracts = contracts_by_scope.get(scope)
        if contracts is None:
            contracts = memory_schema.resolve_contracts(
                resolved_saved_contracts,
                projects=state.projects,
                page_type=state.page_type,
                language_registry=language,
            )
            contracts_by_scope[scope] = contracts
        review = (
            relation_review.load_relation_review(root, state, corpus=corpus)
            if semantic_contract.requires_semantic_unit(state)
            else None
        )
        grandfathered = bool(
            manifest is not None
            and _grandfathered(
                root,
                state,
                text=None,
                manifest=manifest,
                census=corpus.activation_census,
                identity_census=corpus.identity_census,
                status_basis=status_basis,
            )
        )
        result = semantic_contract.evaluate(
            before=None,
            after=state,
            operation=operation,
            mode="posthoc",
            before_contracts=contracts,
            after_contracts=contracts,
            before_corpus=corpus,
            after_corpus=corpus,
            before_review=None,
            after_review=review,
            grandfathered=False,
            include_relation_disposition=semantic_contract.requires_semantic_unit(state),
        )
        evaluations.append(
            PosthocPageEvaluation(
                state.path,
                result,
                grandfathered,
                activation_status,
            )
        )
    return PosthocBatch(operation, activation_status, tuple(evaluations), corpus)


@dataclass(frozen=True, slots=True)
class DraftRegistration:
    key: str
    category: str
    folder: str

    def as_dict(self) -> dict[str, str]:
        return {"key": self.key, "category": self.category, "folder": self.folder}


@dataclass(frozen=True, slots=True)
class DraftToken:
    """A validated destination frozen across the validate->commit gap.

    `render_date` is the authored calendar day; it names the file and must stay
    day-granular. `render_stamp` is the authored knowledge-time instant written
    into `created`/`updated`. Both are frozen at validation rather than read
    again at commit, so committing the same token twice produces identical
    bytes — the property the mutation-receipt replay path depends on.
    """

    writer: str
    operation: str
    destination: str
    render_date: str
    registrations: tuple[DraftRegistration, ...] = ()
    # Declared last so existing positional construction keeps binding
    # `registrations` where callers expect it; always pass this by keyword.
    render_stamp: str = ""
    vocabulary_binding: dict[str, str] | None = None
    version: int = _TOKEN_VERSION

    def stamp(self) -> str:
        """The frozen instant, falling back to the frozen day."""
        return self.render_stamp or self.render_date

    def encode(self) -> str:
        value = {
            "version": self.version,
            "writer": self.writer,
            "operation": self.operation,
            "destination": self.destination,
            "render_date": self.render_date,
            "render_stamp": self.render_stamp or self.render_date,
            "registrations": [item.as_dict() for item in self.registrations],
        }
        if self.version == _TOKEN_VERSION:
            value["vocabulary_binding"] = self.vocabulary_binding
        raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode(
            "utf-8"
        )
        if len(raw) > _MAX_TOKEN_BYTES:
            raise SemanticWriteError("DRAFT_TOKEN_TOO_LARGE", "draft token exceeds its bound")
        encoded = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
        if len(encoded.encode("utf-8")) > relation_review.MAX_DRAFT_TOKEN_ENCODED_BYTES:
            raise SemanticWriteError("DRAFT_TOKEN_TOO_LARGE", "draft token exceeds its bound")
        return encoded

    @classmethod
    def decode(cls, token: object) -> DraftToken:
        if (
            type(token) is not str
            or not token
            or len(token.encode("utf-8")) > relation_review.MAX_DRAFT_TOKEN_ENCODED_BYTES
        ):
            raise SemanticWriteError("INVALID_DRAFT_TOKEN", "draft token is invalid")
        try:
            padded = token + "=" * (-len(token) % 4)
            raw = base64.b64decode(padded, altchars=b"-_", validate=True)
            if len(raw) > _MAX_TOKEN_BYTES:
                raise ValueError
            value = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_json_object)
        except (
            binascii.Error,
            ValueError,
            UnicodeDecodeError,
            json.JSONDecodeError,
        ) as error:
            raise SemanticWriteError("INVALID_DRAFT_TOKEN", "draft token is invalid") from error
        expected = {
            "version", "writer", "operation", "destination", "render_date", "render_stamp", "registrations"
        }
        version = value.get("version") if type(value) is dict else None
        if version == _TOKEN_VERSION:
            expected.add("vocabulary_binding")
        if type(value) is not dict or set(value) != expected:
            raise SemanticWriteError("INVALID_DRAFT_TOKEN", "draft token has invalid fields")
        if version not in {2, _TOKEN_VERSION} or any(
            type(value[key]) is not str
            for key in ("writer", "operation", "destination", "render_date", "render_stamp")
        ):
            raise SemanticWriteError("INVALID_DRAFT_TOKEN", "draft token has invalid fields")
        try:
            render_date = dt.date.fromisoformat(value["render_date"])
        except ValueError as error:
            raise SemanticWriteError(
                "INVALID_DRAFT_TOKEN", "draft token has invalid render date"
            ) from error
        # The frozen stamp must be canonical, or committing the same token
        # twice could still produce different bytes.
        stamp_moment = temporal.parse(value["render_stamp"])
        if (
            stamp_moment is None
            or temporal.stamp(stamp_moment.instant or stamp_moment.day) != value["render_stamp"]
        ):
            raise SemanticWriteError("INVALID_DRAFT_TOKEN", "draft token has invalid render stamp")
        # `render_date` is the author's local day while `render_stamp` folds to
        # UTC (see `temporal`), so on any host with a non-zero offset the two
        # legitimately land on different days -- demanding equality rejected
        # every write made between local midnight and the UTC day boundary.
        # Bound the gap instead: real offsets span -12:00..+14:00, so one
        # calendar day is the ceiling a correctly-minted pair can differ by.
        if abs((stamp_moment.day - render_date).days) > 1:
            raise SemanticWriteError(
                "INVALID_DRAFT_TOKEN", "draft token render stamp disagrees with its render date"
            )
        if (
            render_date.isoformat() != value["render_date"]
            or not re.fullmatch(r"[a-z][a-z0-9_]{0,31}", value["writer"])
            or not re.fullmatch(r"[a-z][a-z0-9_]{0,31}", value["operation"])
            or len(value["destination"]) > 1024
        ):
            raise SemanticWriteError("INVALID_DRAFT_TOKEN", "draft token has invalid fields")
        registrations_raw = value["registrations"]
        if type(registrations_raw) is not list or len(registrations_raw) > 64:
            raise SemanticWriteError("INVALID_DRAFT_TOKEN", "draft token has invalid registrations")
        registrations: list[DraftRegistration] = []
        for item in registrations_raw:
            if (
                type(item) is not dict
                or set(item) != {"key", "category", "folder"}
                or any(type(item[key]) is not str for key in ("key", "category", "folder"))
            ):
                raise SemanticWriteError(
                    "INVALID_DRAFT_TOKEN", "draft token has invalid registrations"
                )
            registrations.append(DraftRegistration(item["key"], item["category"], item["folder"]))
        decoded = cls(
            value["writer"],
            value["operation"],
            value["destination"],
            value["render_date"],
            tuple(registrations),
            render_stamp=value["render_stamp"],
            vocabulary_binding=value.get("vocabulary_binding"),
            version=version,
        )
        if decoded.encode() != token:
            raise SemanticWriteError("INVALID_DRAFT_TOKEN", "draft token is not canonical")
        return decoded


def _new_provenance_time(vault_root: Path) -> str | None:
    from . import vocabulary_gate

    if vocabulary_gate.requires_stable_provenance(vault_root):
        # Approval digests have no durable timestamp preimage; omit optional metrics.
        return None
    return dt.datetime.now(dt.UTC).isoformat().replace("+00:00", "Z")


@dataclass(frozen=True, slots=True)
class CreationPreflight:
    applicability: Literal["full", "structural", "not_semantic"]
    destination: str
    source: str
    draft_id: str | None
    draft_token: str
    mutated: Literal[False]
    contract_result: semantic_contract.SemanticContractResult | None
    creation_validation: relation_review.CreationDraftValidation | None
    semantic_state: semantic_contract.SemanticPageState
    census_token: tuple | None = None
    #: The corpus this preflight already built. Retained, not rebuilt, so advisory
    #: post-write analysis can see what else the vault holds without new I/O. It is
    #: the *before* corpus and so excludes the page being created, which is correct:
    #: a page is never its own destination.
    corpus: semantic_contract.SemanticCorpusContext | None = None
    source_closure_plan: source_closure.SourceClosurePlan | None = None
    vocabulary_binding: Any | None = None
    vocabulary_guards: tuple[vault.PathGuard | vault.DirectoryCensusGuard, ...] = ()
    origin_inputs: origin_bindings.PreparedOriginInputs | None = None
    #: The relation-review verdict this preflight computed, offered to the
    #: commit's own preliminary attempt; see `relation_review.prevalidated_attempt`.
    relation_attempt: relation_review._PrevalidatedAttempt | None = field(
        default=None, compare=False, repr=False
    )
    #: Where the typed writer filed the page and why; absent for writers that do not place pages.
    placement: dict[str, Any] | None = None
    provenance_server_at: str | None = None
    #: The review fields a commit of this draft would find missing or ignored.
    review_fields: relation_review.ReviewFieldCheck = relation_review.ReviewFieldCheck()
    #: Whether the caller named a validated draft. A call that did commits in one
    #: call: the review hash it would copy from the validate result is the server's.
    draft_bound: bool = True

    #: A profile page's creation needs no relation review while it is a draft, so its preview names the
    #: exact source it would write instead of a review draft; see `require_profile_preview`.
    profile_source_hash: str | None = None
    #: Whether the page is a profile, so its preview says when its proof may be used.
    profile: bool = False
    #: `corpus` with `semantic_state` added, as the structural evaluation judged it. Retained so no
    #: later step of the save derives it again.
    after_corpus: semantic_contract.SemanticCorpusContext | None = field(
        default=None, compare=False, repr=False
    )
    #: The weak relations a preview found in the draft (`relation_barrier.WEAK_PREVIEW_NEXT_ACTION`), and
    #: how many it adds.
    weak_relations: tuple[relation_barrier.WeakEdge, ...] = ()
    weak_relation_count: int = 0
    #: The edges a `leave_out_refused` preflight found that the writer must leave out of the draft. A
    #: draft that still holds one never commits (`_refuse_blocked_creation`).
    left_out: tuple[relation_barrier.LeftOutEdge, ...] = ()
    #: What a profile page's preview says about the lines that are already there (`profile_lines`).
    existing_lines: profile_lines.Existing | None = None

    @property
    def draft_hash(self) -> str | None:
        if self.creation_validation is not None:
            return self.creation_validation.draft_hash
        return self.profile_source_hash

    @property
    def relation_candidates(self) -> tuple[relation_review.RelationCandidate, ...]:
        return (
            self.creation_validation.relation_candidates
            if self.creation_validation is not None
            else ()
        )

    def as_dict(self) -> dict[str, Any]:
        value: dict[str, Any] = {
            "applicability": self.applicability,
            "destination": self.destination,
            "draft_id": self.draft_id,
            "draft_hash": self.draft_hash,
            "draft_token": self.draft_token,
            "mutated": self.mutated,
            "contract_result": (
                self.contract_result.as_dict() if self.contract_result is not None else None
            ),
        }
        if self.creation_validation is not None:
            value.update(self.creation_validation.as_dict())
            value["draft_token"] = self.draft_token
            value["applicability"] = self.applicability
        if self.vocabulary_binding is not None:
            value["vocabulary_resolution"] = self.vocabulary_binding.as_dict()
        if self.placement is not None:
            value["placement"] = self.placement
        if fields := self.review_fields.as_dict():
            value["relation_review_fields"] = fields
        if next_action := _review_next_action(self.profile, self.weak_relations):
            value["next_action"] = next_action
            value["review_token"] = creation_review(self.draft_id, self.draft_hash, self.draft_token)
        value.update(_existing_lines_fields(self.existing_lines, value.get("next_action")))
        value.update(_weak_relations_fields(self.weak_relations, self.weak_relation_count))
        return value


@dataclass(frozen=True, slots=True)
class CreationCommit:
    applicability: Literal["full", "structural", "not_semantic"]
    mutated: Literal[True]
    written_paths: tuple[str, ...]
    contract_result: semantic_contract.SemanticContractResult | None
    creation_commit: relation_review.CreationDraftCommit | None
    # Advisory only. Absent unless the written page has an open note-cohesion item;
    # never affects the commit.
    structure_suggestion: dict[str, Any] | None = None
    records_routing: dict[str, Any] | None = None
    # Advisory only, and a DIFFERENT kind of advisory: `structure_suggestion` is
    # a question about the page just written, while this is a bounded count of what
    # the whole vault currently owes. It rides the same post-commit seam because
    # a second one would be a second thing to keep fail-open; it does not share
    # the seam's licence to skip a disclosure decision, and does not get one.
    due_state: dict[str, Any] | None = None
    # Advisory only, and a THIRD kind again: the two above describe the page and
    # the vault, while this one describes the EPISODE this write sits in -- it
    # asks the agent for one bounded pass over the recent exchange after a quiet
    # interval. Same seam, same fail-open guard, its own governance.
    capture_sweep: dict[str, Any] | None = None
    # Advisory only, and a FOURTH kind: this one names an unresolved identity
    # THIS write's own link just brought to the two-page gate
    # (`write-time-identity-candidates`), not a fact about the page's scope, the
    # vault's backlog, or the episode.
    entity_candidate: dict[str, Any] | None = None
    # Advisory only, and a FIFTH kind: names this write's own links newly reach that no
    # page or entity answers to (`undeclared_referents`), the 0 -> 1 step before
    # `entity_candidate`'s 1 -> 2.
    undeclared_referents: dict[str, Any] | None = None
    # Diagnostics only: the owner's saving setting for this page's domains is below the vault-wide one.
    capture_scope: dict[str, Any] | None = None
    # Server-internal point-lookup context. The mutation terminal consumes and
    # strips it; no response detail exposes a local vault path.
    relation_advisory_context: dict[str, Any] | None = None
    vocabulary_resolution: dict[str, str] | None = None
    #: The review fields of a decision that the commit did not record.
    review_fields: relation_review.ReviewFieldCheck = relation_review.ReviewFieldCheck()
    #: The hash of the page as this commit wrote it, as `ExistingCommit.after_hash` is for an edit.
    after_hash: str | None = None
    #: Whether the page this commit wrote is a `SKILL.md` page without the fields that make it a skill.
    not_a_skill: bool = False
    #: Where the request worker puts the advice it computes for this commit (`write_advice`).
    advice_slot: str | None = None

    def receipt_warnings(self) -> list[str]:
        return _receipt_warnings(self)

    def as_dict(self) -> dict[str, Any]:
        value = {
            "applicability": self.applicability,
            "mutated": self.mutated,
            "written_paths": list(self.written_paths),
            "contract_result": (
                self.contract_result.as_dict() if self.contract_result is not None else None
            ),
            "creation": (
                self.creation_commit.as_dict() if self.creation_commit is not None else None
            ),
        }
        if self.structure_suggestion is not None:
            value["structure_suggestion"] = self.structure_suggestion
        if self.records_routing is not None:
            value["records_routing"] = self.records_routing
        if self.due_state is not None:
            value["due_state"] = self.due_state
        if self.capture_sweep is not None:
            value["capture_sweep"] = self.capture_sweep
        if self.entity_candidate is not None:
            value["entity_candidate"] = self.entity_candidate
        if self.undeclared_referents is not None:
            value["undeclared_referents"] = self.undeclared_referents
        if self.capture_scope is not None:
            value["capture_scope"] = self.capture_scope
        if self.relation_advisory_context is not None:
            value["_relation_advisory_context"] = self.relation_advisory_context
        if self.vocabulary_resolution is not None:
            value["vocabulary_resolution"] = self.vocabulary_resolution
        if self.after_hash is not None:
            value["after_hash"] = self.after_hash
        if self.advice_slot is not None:
            value[write_advice.SLOT_KEY] = self.advice_slot
        return value


@dataclass(frozen=True, slots=True)
class ExistingPreflight:
    """Detached before/after semantic decision for one existing Markdown write."""

    applicability: Literal["full", "structural", "not_semantic"]
    operation: Literal["edit", "observe", "tier2_overwrite", "tier2_append"]
    path: str
    # The logical (LF) before image that semantic evaluation reads.
    before_source: str
    # The before image as read. The writer hashes the after image as written, so
    # the token, lifecycle record and history hash this one to keep one basis.
    exact_before_source: str
    after_source: str
    # `before.source_hash` stays logical for grandfathering: `build_census` reads
    # with universal newlines, and the corpus census takes this LF state through
    # the `with_candidate` repair in preflight. Bind transitions to `before_hash`.
    before: semantic_contract.SemanticPageState
    after: semantic_contract.SemanticPageState
    grandfathered: bool
    transition_token: str
    transition_hash: str
    mutated: Literal[False]
    contract_result: semantic_contract.SemanticContractResult
    before_corpus: semantic_contract.SemanticCorpusContext
    after_corpus: semantic_contract.SemanticCorpusContext
    before_contracts: memory_schema.ResolvedMemoryContracts
    after_contracts: memory_schema.ResolvedMemoryContracts
    before_review: semantic_contract.RelationReviewState | None
    after_review: semantic_contract.RelationReviewState | None
    requested_decision: relation_review.LifecycleDecision | None
    activation_census: activation_manifest.ActivationCensus | None
    prospective_manifest: activation_manifest.ActivationManifest
    manifest_install_required: bool
    resolver_freshness: tuple[int, int, str] | None
    primary_guard: vault.PathGuard
    committed_replay: bool
    census_token: tuple | None = None
    source_closure_plan: source_closure.SourceClosurePlan | None = None
    origin_inputs: origin_bindings.PreparedOriginInputs | None = None
    read_dependency_guards: tuple[vault.PathGuard | vault.DirectoryCensusGuard, ...] = ()
    provenance_server_at: str | None = None
    #: The page is a profile, so the preview tells the agent what a commit needs (`PROFILE_PREVIEW_NEXT_ACTION`).
    profile: bool = False
    #: The review fields of a decision that the write does not record.
    review_fields: relation_review.ReviewFieldCheck = relation_review.ReviewFieldCheck()
    relationship_plan: unit_edges.StoredPlan | None = None
    store_expectations: Mapping[str, StoreExpectation] | None = None
    anchor_landings: tuple[AnchorLanding, ...] = ()
    retire_units: tuple[str, ...] = ()
    #: The weak relations a preview found in the write (`relation_barrier.WEAK_PREVIEW_NEXT_ACTION`), and
    #: how many it adds; a commit never carries them, because it refuses or has been reviewed.
    weak_relations: tuple[relation_barrier.WeakEdge, ...] = ()
    weak_relation_count: int = 0
    #: What a profile page's preview says about the lines that are already there (`profile_lines`).
    existing_lines: profile_lines.Existing | None = None

    def primary_write(self, root: Path) -> vault.PlannedWrite:
        return vault.PlannedWrite(root / self.path, self.after_source, guard=self.primary_guard)

    def require_contract(self) -> None:
        if self.contract_result.should_block:
            raise _contract_blocked(self.contract_result)

    @property
    def before_hash(self) -> str:
        return vault.content_hash(self.exact_before_source)

    def as_dict(self, profile_step: str | None = None, commit: tuple[str, str] | None = None) -> dict[str, Any]:
        """The preview fields; `profile_step` replaces the profile step, and `commit` is `(proof, call)` for a
        caller that commits with another argument than `review`."""
        value = {
            "applicability": self.applicability,
            "operation": self.operation,
            "path": self.path,
            "grandfathered": self.grandfathered,
            "transition_token": self.transition_token,
            "transition_hash": self.transition_hash,
            "relation_review_hash": self.transition_hash,
            "before_hash": self.before_hash,
            "after_hash": self.after.source_hash,
            "mutated": self.mutated,
            "contract_result": _bounded_semantic_feedback(self.contract_result),
        }
        if self.operation == "tier2_overwrite":
            value["draft_token"] = self.transition_token
        if fields := self.review_fields.as_dict():
            value["relation_review_fields"] = fields
        if next_action := _review_next_action(
            self.profile, self.weak_relations, profile_step or PROFILE_PREVIEW_NEXT_ACTION, commit,
        ):
            value["next_action"] = next_action
            # An in-place change's proof is its transition token alone, so the token is its `review_token`.
            value["review_token"] = self.transition_token
        value.update(_existing_lines_fields(self.existing_lines, value.get("next_action")))
        value.update(_weak_relations_fields(self.weak_relations, self.weak_relation_count))
        return value


@dataclass(frozen=True, slots=True)
class ExistingCommit:
    applicability: Literal["full", "structural", "not_semantic"]
    operation: Literal["edit", "observe", "tier2_overwrite", "tier2_append"]
    path: str
    mutated: bool
    written_paths: tuple[str, ...]
    contract_result: semantic_contract.SemanticContractResult
    index_report: Any | None
    lifecycle_state: str | None
    transition_token: str
    # Advisory only. Absent unless the written page has an open note-cohesion item;
    # never affects the commit.
    structure_suggestion: dict[str, Any] | None = None
    records_routing: dict[str, Any] | None = None
    # Advisory only, and a DIFFERENT kind of advisory: `structure_suggestion` is
    # a question about the page just written, while this is a bounded count of what
    # the whole vault currently owes. It rides the same post-commit seam because
    # a second one would be a second thing to keep fail-open; it does not share
    # the seam's licence to skip a disclosure decision, and does not get one.
    due_state: dict[str, Any] | None = None
    # Advisory only, and a THIRD kind again: the two above describe the page and
    # the vault, while this one describes the EPISODE this write sits in.
    capture_sweep: dict[str, Any] | None = None
    # Advisory only, and a FOURTH kind: this one names an unresolved identity
    # THIS write's own link just brought to the two-page gate
    # (`write-time-identity-candidates`).
    entity_candidate: dict[str, Any] | None = None
    # A FIFTH kind, as in `CreationResult`: the names this write newly links with no page behind them.
    undeclared_referents: dict[str, Any] | None = None
    capture_scope: dict[str, Any] | None = None
    relation_advisory_context: dict[str, Any] | None = None
    # Exact canonical write bytes, not the normalized semantic source hash.
    # Absent on legacy/replay results without an exact byte proof.
    after_hash: str | None = None
    #: The review fields of a decision that the commit did not record.
    review_fields: relation_review.ReviewFieldCheck = relation_review.ReviewFieldCheck()
    #: Whether the page this commit wrote is a `SKILL.md` page without the fields that make it a skill.
    not_a_skill: bool = False
    #: Where the request worker puts the advice it computes for this commit (`write_advice`).
    advice_slot: str | None = None

    def receipt_warnings(self) -> list[str]:
        return _receipt_warnings(self)

    def as_dict(self) -> dict[str, Any]:
        value = {
            "applicability": self.applicability,
            "operation": self.operation,
            "path": self.path,
            "mutated": self.mutated,
            "written_paths": list(self.written_paths),
            "contract_result": _bounded_semantic_feedback(self.contract_result),
            "lifecycle_state": self.lifecycle_state,
            "transition_token": self.transition_token,
        }
        if self.index_report is not None:
            value["index"] = self.index_report.as_dict()
        if self.structure_suggestion is not None:
            value["structure_suggestion"] = self.structure_suggestion
        if self.records_routing is not None:
            value["records_routing"] = self.records_routing
        if self.due_state is not None:
            value["due_state"] = self.due_state
        if self.capture_sweep is not None:
            value["capture_sweep"] = self.capture_sweep
        if self.entity_candidate is not None:
            value["entity_candidate"] = self.entity_candidate
        if self.undeclared_referents is not None:
            value["undeclared_referents"] = self.undeclared_referents
        if self.capture_scope is not None:
            value["capture_scope"] = self.capture_scope
        if self.relation_advisory_context is not None:
            value["_relation_advisory_context"] = self.relation_advisory_context
        if self.after_hash is not None:
            value["after_hash"] = self.after_hash
        if self.advice_slot is not None:
            value[write_advice.SLOT_KEY] = self.advice_slot
        return value


@dataclass(frozen=True, slots=True)
class MovePageEvaluation:
    """One page evaluated against the shared before/final move corpus."""

    before: semantic_contract.SemanticPageState
    after: semantic_contract.SemanticPageState
    before_contracts: memory_schema.ResolvedMemoryContracts
    after_contracts: memory_schema.ResolvedMemoryContracts
    before_review: semantic_contract.RelationReviewState | None
    after_review: semantic_contract.RelationReviewState | None
    transition_token: str
    contract_result: semantic_contract.SemanticContractResult
    requested_decision: relation_review.LifecycleDecision | None = None
    carried_from: relation_review.LifecycleDecision | None = None


@dataclass(frozen=True, slots=True)
class MovePreflight:
    """Exact, mutation-free semantic preflight for one filesystem move batch."""

    old_path: str
    new_path: str
    source: str
    moved_source: str
    rewrites: tuple[vault.PlannedWrite, ...]
    evaluations: tuple[MovePageEvaluation, ...]
    before_corpus: semantic_contract.SemanticCorpusContext
    after_corpus: semantic_contract.SemanticCorpusContext
    activation_census: activation_manifest.ActivationCensus | None
    prospective_manifest: activation_manifest.ActivationManifest
    manifest_install_required: bool
    source_guard: vault.PathGuard
    destination_guard: vault.PathGuard
    mutated: Literal[False] = False
    #: Pages judged for the closure and publication but not asserted against
    #: this move (see `move_file`: a page withheld from a mover other than the
    #: owner whose bytes the move does not rewrite).
    waived_blockers: frozenset[str] = frozenset()

    @property
    def blocking_evaluations(self) -> tuple[MovePageEvaluation, ...]:
        return tuple(
            item for item in self.evaluations if item.after.path not in self.waived_blockers
        )

    @property
    def should_block(self) -> bool:
        return any(item.contract_result.should_block for item in self.blocking_evaluations)

    def as_dict(self) -> dict[str, Any]:
        return {
            "operation": "move",
            "old_path": self.old_path,
            "new_path": self.new_path,
            "affected_paths": [item.after.path for item in self.evaluations],
            "mutated": self.mutated,
            "contract_results": {
                item.after.identity: _bounded_semantic_feedback(item.contract_result)
                for item in self.evaluations
            },
        }


#: How many pages a relocation's warning names; it gives the number of all of them first.
_DISCONNECTED_NAMED = 3


def disconnected_pages(
    evaluations: Iterable[MovePageEvaluation], visible: Callable[[str], bool] | None
) -> list[str]:
    """The pages whose last connection a relocation takes, over those the caller may see (None: all of them).

    A page is judged by its path before the relocation, where it stands both for a preview and until the commit.
    """
    return [
        item.after.path for item in evaluations
        if item.contract_result.lost_connection and (visible is None or visible(item.before.path))
    ]


def disconnected_warnings(what: str, pages: Sequence[str]) -> list[str]:
    """The warning that `what` leaves `pages` without a connection: none for no page."""
    if not pages:
        return []
    more = len(pages) - _DISCONNECTED_NAMED
    return [
        f"{what} leaves {len(pages)} page(s) without a link that counts as a connection: "
        f"{', '.join(pages[:_DISCONNECTED_NAMED])}{f' and {more} more' if more > 0 else ''}."
    ]


def recovery_warnings(preflight: RecoveryPreflight, visible: Callable[[str], bool] | None) -> list[str]:
    """What a recovery and its preview say of recovered pages without a connection: a lone page gets the sentence
    of any save, and a folder names its pages that the caller may see in the trash."""
    unlinked = [item for item in preflight.evaluations if _unlinked(item.contract_result)]
    if len(preflight.entries) == 1:
        return [semantic_contract.UNLINKED_DETAIL] if unlinked else []
    return disconnected_warnings("This recovery", [
        item.after.path for item in unlinked if visible is None or visible(item.before.path)
    ])


def _unlinked(result: semantic_contract.SemanticContractResult) -> bool:
    return any(finding.resolved_rule == semantic_contract.RELATION_DISPOSITION_RULE for finding in result.findings)


def _receipt_warnings(commit: CreationCommit | ExistingCommit) -> list[str]:
    """What a commit adds to its receipt's warnings: a page that links to nothing, a review it did not record, and a page that is no skill."""
    result = commit.contract_result
    unlinked = result is not None and _unlinked(result)
    return [
        *([semantic_contract.UNLINKED_DETAIL] if unlinked else ()),
        *relation_review.review_field_warnings(commit.review_fields),
        *([vault_skills.NOT_A_SKILL] if commit.not_a_skill else ()),
    ]


def _leaves_no_skill(state: Any) -> bool:
    """Whether the page `state` describes is a `SKILL.md` page without the fields that make it a skill."""
    return vault_skills.is_skill_file(state.path) and vault_skills.recognise(state.path, state.frontmatter) is None


@dataclass(frozen=True, slots=True)
class MoveCommit:
    """Committed move semantics; filesystem/index details stay with the adapter."""

    preflight: MovePreflight
    lifecycle_states: tuple[tuple[str, str], ...]
    mutated: Literal[True] = True

    def as_dict(self) -> dict[str, Any]:
        value = self.preflight.as_dict()
        value["mutated"] = self.mutated
        value["lifecycle_states"] = dict(self.lifecycle_states)
        return value


@dataclass(frozen=True, slots=True)
class RecoveryEntry:
    trash_path: str
    original_path: str
    restore_path: str
    source: str
    source_guard: vault.PathGuard
    destination_guard: vault.PathGuard
    sidecar_guard: vault.PathGuard | None
    sidecar_source: str | None = None


@dataclass(frozen=True, slots=True)
class RecoveryPageEvaluation:
    entry: RecoveryEntry
    before: semantic_contract.SemanticPageState
    after: semantic_contract.SemanticPageState
    before_contracts: memory_schema.ResolvedMemoryContracts
    after_contracts: memory_schema.ResolvedMemoryContracts
    before_review: semantic_contract.RelationReviewState | None
    after_review: semantic_contract.RelationReviewState | None
    grandfathered: bool
    transition_token: str
    contract_result: semantic_contract.SemanticContractResult
    requested_decision: relation_review.LifecycleDecision | None = None


def _recovery_result_reviewable(
    result: semantic_contract.SemanticContractResult,
) -> bool:
    return (
        result.relation_disposition is not None
        and result.relation_disposition.kind == "missing"
        and not result.should_block
    )


@dataclass(frozen=True, slots=True)
class RecoveryPreflight:
    entries: tuple[RecoveryEntry, ...]
    evaluations: tuple[RecoveryPageEvaluation, ...]
    before_corpus: semantic_contract.SemanticCorpusContext
    prior_corpus: semantic_contract.SemanticCorpusContext
    after_corpus: semantic_contract.SemanticCorpusContext
    destination_root_guard: vault.PathGuard
    trash_census_guards: tuple[vault.DirectoryCensusGuard, ...] = ()
    recovery_sidecar_guard: vault.PathGuard | None = None
    catalog_auxiliary_writes: tuple[vault.PlannedWrite, ...] = ()
    catalog_content_paths: tuple[str, ...] = ()
    catalog_publication_now: int | None = None
    mutated: Literal[False] = False

    @property
    def should_block(self) -> bool:
        return any(item.contract_result.should_block for item in self.evaluations)

    def as_dict(self) -> dict[str, Any]:
        return _recovery_feedback(self)


@dataclass(frozen=True, slots=True)
class RecoveryCommit:
    preflight: RecoveryPreflight
    lifecycle_states: tuple[tuple[str, str], ...]
    catalog_published: bool = False
    mutated: Literal[True] = True

    def as_dict(self) -> dict[str, Any]:
        return _recovery_feedback(
            self.preflight,
            mutated=self.mutated,
            lifecycle_states=self.lifecycle_states,
        )


def _recovery_feedback(
    preflight: RecoveryPreflight,
    *,
    mutated: bool = False,
    lifecycle_states: tuple[tuple[str, str], ...] = (),
) -> dict[str, Any]:
    review_requests = [
        {
            "page_identity": item.after.identity,
            "transition_token": item.transition_token,
            "transition_hash": transition_hash(item.transition_token),
        }
        for item in preflight.evaluations
        if item.after.eligible_compiled
        and item.after.identity_kind == "exomem_id"
        and item.after_review is None
        and item.requested_decision is None
        and _recovery_result_reviewable(item.contract_result)
        and preflight.after_corpus.identity_owners(item.after.identity)
        == (item.after.path,)
    ]
    retained_requests = review_requests[:_RECOVERY_REVIEW_LIMIT]
    retained_entries = preflight.entries[:_RECOVERY_FEEDBACK_ENTRY_LIMIT]
    retained_evaluations = preflight.evaluations[:_RECOVERY_FEEDBACK_ENTRY_LIMIT]
    retained_states = lifecycle_states[:_RECOVERY_FEEDBACK_ENTRY_LIMIT]
    omitted = {
        "restored_paths": len(preflight.entries) - len(retained_entries),
        "contract_results": len(preflight.evaluations) - len(retained_evaluations),
        "lifecycle_states": len(lifecycle_states) - len(retained_states),
        "relation_review_requests": len(review_requests) - len(retained_requests),
    }
    value: dict[str, Any] = {
        "operation": "recover",
        "mutated": mutated,
        "restored_paths": [item.restore_path for item in retained_entries],
        "contract_results": {
            item.after.identity: _bounded_semantic_feedback(item.contract_result)
            for item in retained_evaluations
        },
        "relation_review_requests": retained_requests,
        "lifecycle_states": dict(retained_states),
        "omitted_counts": omitted,
        "truncation": {
            "byte_budget": _FEEDBACK_BYTE_BUDGET,
            "budget_items_omitted": 0,
        },
    }
    while _feedback_serialized_size(value) >= _FEEDBACK_BYTE_BUDGET:
        removed = 0
        # A decision is optional, so the requests go last and a long list never refuses the recovery.
        for key in ("contract_results", "lifecycle_states"):
            container = value[key]
            if not container:
                continue
            retained = list(container)[: len(container) // 2]
            removed_now = len(container) - len(retained)
            value[key] = {item: container[item] for item in retained}
            value["omitted_counts"][key] += removed_now
            removed += removed_now
        paths = value["restored_paths"]
        if paths:
            keep = len(paths) // 2
            removed_now = len(paths) - keep
            del paths[keep:]
            value["omitted_counts"]["restored_paths"] += removed_now
            removed += removed_now
        if removed == 0:
            requests = value["relation_review_requests"]
            keep = len(requests) // 2
            removed = len(requests) - keep
            del requests[keep:]
            value["omitted_counts"]["relation_review_requests"] += removed
        value["truncation"]["budget_items_omitted"] += removed
        if removed == 0:
            break
    return value


MoveMutation = Callable[
    [
        tuple[vault.PlannedWrite, ...],
        tuple[vault.PathGuard | vault.DirectoryCensusGuard, ...],
        vault.PathGuard,
    ],
    None,
]

RecoveryMutation = Callable[[], None]


def _existing_transition_token(
    *, operation: str, path: str, before_hash: str, after_hash: str, stamp: str | None = None,
    relationship_digest: str | None = None,
) -> str:
    payload: dict[str, Any] = {
        "version": 1,
        "history_at": dt.datetime.now(dt.UTC).isoformat().replace("+00:00", "Z"),
        "transition_id": str(uuid.uuid4()),
        "operation": operation,
        "path": path,
        "before_hash": before_hash,
        "after_hash": after_hash,
    }
    # The writer stamps `updated:` at second resolution, so the projected page a
    # caller reviews is only reproducible if the commit reuses the reviewed
    # instant. Carrying it here keeps the committed bytes identical to the
    # validated ones instead of drifting whenever the clock ticks between calls.
    if stamp is not None:
        payload["stamp"] = stamp
    if relationship_digest is not None:
        payload["relationship_digest"] = relationship_digest
    # The release that planned the transition rides in the token, so an exact
    # retry after an upgrade re-plans the same history bytes.
    from . import __version__

    payload["exomem_version"] = __version__
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode(
        "utf-8"
    )
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _place_origin_source(path: str, source: str, *, before_source: str | None = None) -> str:
    if source_closure._eligible_path(path):  # noqa: SLF001 -- raw capture stays uninterpreted
        return source
    try:
        return origin_bindings.place_authored_origin(source, before_source=before_source)
    except provenance.OriginError as error:
        raise SemanticWriteError(error.code, error.reason) from error


def _prepare_origin_inputs(
    root: Path, path: str, source: str, *, before_source: str | None = None
) -> origin_bindings.PreparedOriginInputs | None:
    if source_closure._eligible_path(path):  # noqa: SLF001 -- raw capture stays uninterpreted
        return None
    try:
        return origin_bindings.prepare_origin_inputs(root, source, before_source=before_source)
    except provenance.OriginError as error:
        raise SemanticWriteError(error.code, error.reason) from error


def _validate_origin_inputs(root: Path, prepared: origin_bindings.PreparedOriginInputs) -> None:
    try:
        prepared.revalidate(root)
    except provenance.OriginError as error:
        raise SemanticWriteError(error.code, error.reason) from error


def _custody_references(
    closure: source_closure.SourceClosurePlan | None,
    origins: origin_bindings.PreparedOriginInputs | None,
) -> tuple[str, ...]:
    references = source_closure.custody_references(closure) if closure is not None else ()
    return tuple(dict.fromkeys((*references, *origins.source_references))) if origins is not None else references


def _origin_commit_guards(
    root: Path,
    prepared: origin_bindings.PreparedOriginInputs | None,
    writes: tuple[vault.PlannedWrite, ...] | list[vault.PlannedWrite],
) -> tuple[vault.PathGuard, ...]:
    if prepared is None:
        return ()
    try:
        return prepared.required_guards(root, writes)
    except provenance.OriginError as error:
        raise SemanticWriteError(error.code, error.reason) from error


class SharedFileMoved(SemanticWriteError):
    """`STALE_SEMANTIC_WRITE` that proves only a shared file moved: the batch wrote nothing, and the page and its
    Sources held.

    The writer runs such a write again under the same request (`writer_lease._moved_planned_write`).
    """


def _refuse_shared_file_moved(
    root: Path,
    own: tuple[vault.PathGuard | vault.DirectoryCensusGuard, ...],
    shared: tuple[vault.PathGuard | vault.DirectoryCensusGuard, ...],
    error: vault.PathGuardError,
) -> None:
    """Raise `SharedFileMoved` for a refused batch when its `own` page and Sources held and a shared guard moved.

    Both checks need positive evidence: a refusal with no moved guard (a full disk, a read-only
    folder) is no race. A page or a cited Source that changed must keep its refusal, since a re-run
    would apply the caller's change to text the caller never saw.
    """
    if vault.any_guard_changed(root, own) or not vault.any_guard_changed(root, shared):
        return
    raise SharedFileMoved(
        "STALE_SEMANTIC_WRITE",
        "a concurrent write updated a shared auxiliary during commit; retry the operation",
    ) from error


def _recheck_origin_guards(root: Path, guards: tuple[vault.PathGuard, ...]) -> None:
    try:
        vault.recheck_path_guards(root, guards)
    except vault.PathGuardError as error:
        raise SemanticWriteError(
            "ORIGIN_INPUT_STALE", "retained input changed during commit"
        ) from error


def _normalize_origin_source(
    source: str,
    *,
    state: semantic_contract.SemanticPageState,
    corpus: semantic_contract.SemanticCorpusContext,
    before_source: str | None = None,
) -> str:
    if source_closure._eligible_path(state.path):  # noqa: SLF001
        return source
    try:
        if origin_bindings._authored_origin(source, before_source) is None:  # noqa: SLF001
            return source
        corpus = corpus.with_candidate(state)
        fields, _body, _ = vault.parse_frontmatter(source)
        return origin_bindings.normalize_origin_scopes(
            source,
            document=state.document,
            fields=fields,
            owner_ref=_page_reference(state),
            relations=(
                (
                    fact,
                    _page_reference(corpus.pages.get(fact.logical_source_path)),
                    _page_reference(corpus.pages.get(fact.logical_target_path)),
                )
                for fact in corpus.relation_facts
            ),
            before_source=before_source,
        )
    except provenance.OriginError as error:
        raise SemanticWriteError(error.code, error.reason) from error


def _recovery_token_path(trash_path: str, restore_path: str) -> str:
    return json.dumps(
        [trash_path, restore_path],
        ensure_ascii=False,
        separators=(",", ":"),
    )


def _decode_existing_transition_token(token: str) -> dict[str, Any]:
    if (
        type(token) is not str
        or not token
        or len(token.encode("utf-8")) > relation_review.MAX_DRAFT_TOKEN_ENCODED_BYTES
    ):
        raise SemanticWriteError(
            "LIFECYCLE_TRANSITION_INVALID_TOKEN", "transition token is invalid"
        )
    try:
        padded = token + "=" * (-len(token) % 4)
        raw = base64.b64decode(padded, altchars=b"-_", validate=True)
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_json_object)
    except (TypeError, ValueError, UnicodeError, binascii.Error) as error:
        raise SemanticWriteError(
            "LIFECYCLE_TRANSITION_INVALID_TOKEN", "transition token is invalid"
        ) from error
    required = {
        "version",
        "transition_id",
        "operation",
        "path",
        "before_hash",
        "after_hash",
    }
    # `stamp` is optional so a token minted before this field existed still
    # decodes; a token that omits it simply cannot pin the writer's instant.
    optional = {"stamp", "history_at", "exomem_version", "relationship_digest"}
    if type(value) is not dict or not required <= set(value) or set(value) - required - optional:
        raise SemanticWriteError(
            "LIFECYCLE_TRANSITION_INVALID_TOKEN", "transition token is invalid"
        )
    if value["version"] != 1 or any(
        type(value[key]) is not str
        for key in ("transition_id", "operation", "path", "before_hash", "after_hash")
    ):
        raise SemanticWriteError(
            "LIFECYCLE_TRANSITION_INVALID_TOKEN", "transition token is invalid"
        )
    if "exomem_version" in value and (
        type(value["exomem_version"]) is not str or not value["exomem_version"]
    ):
        raise SemanticWriteError(
            "LIFECYCLE_TRANSITION_INVALID_TOKEN", "transition token is invalid"
        )
    if "stamp" in value and (type(value["stamp"]) is not str or not value["stamp"]):
        raise SemanticWriteError(
            "LIFECYCLE_TRANSITION_INVALID_TOKEN", "transition token is invalid"
        )
    if "relationship_digest" in value and (
        type(value["relationship_digest"]) is not str or len(value["relationship_digest"]) != 64
    ):
        raise SemanticWriteError(
            "LIFECYCLE_TRANSITION_INVALID_TOKEN", "transition token is invalid"
        )
    try:
        transition_id = str(uuid.UUID(value["transition_id"]))
    except (AttributeError, TypeError, ValueError) as error:
        raise SemanticWriteError(
            "LIFECYCLE_TRANSITION_INVALID_TOKEN", "transition token is invalid"
        ) from error
    if transition_id != value["transition_id"]:
        raise SemanticWriteError(
            "LIFECYCLE_TRANSITION_INVALID_TOKEN", "transition token is invalid"
        )
    if "history_at" not in value:
        moment = temporal.parse(value.get("stamp"))
        value["history_at"] = (moment.instant if moment is not None and moment.instant is not None
                               else dt.datetime(1970, 1, 1, tzinfo=dt.UTC)).isoformat()
    try:
        dt.datetime.fromisoformat(value["history_at"].replace("Z", "+00:00"))
    except (TypeError, ValueError, AttributeError) as error:
        raise SemanticWriteError("LIFECYCLE_TRANSITION_INVALID_TOKEN", "transition token is invalid") from error
    return value


def transition_hash(token: str) -> str:
    """The hash of a transition token: what a reviewed-none decision binds, as `relation_review_hash`."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def transition_token_stamp(token: str | None) -> str | None:
    """Return the writer instant a transition token pinned, when it carries one.

    Callers project the page before preflight runs, so they need the reviewed
    instant back to rebuild byte-identical content on commit.
    """

    if token is None:
        return None
    try:
        value = _decode_existing_transition_token(token)
    except SemanticWriteError:
        return None
    stamp = value.get("stamp")
    return stamp if type(stamp) is str and stamp else None


def _reviewed_transition_delta(
    transition_token: str | None,
    now: dt.date | dt.datetime,
) -> tuple[str, dt.timedelta] | None:
    """The reviewed stamp a token carries and its age relative to `now`.

    `None` when the token carries no reviewable instant at all (no token,
    a token minted before the `stamp` field existed, or a bare-day stamp
    with no precise instant) — this is shared math for
    `reviewed_transition_stamp` and `reviewed_transition_refusal_reason`;
    neither the age/skew accept-or-refuse decision nor the reason label for
    a refusal lives here.
    """
    stamp = transition_token_stamp(transition_token)
    if stamp is None:
        return None
    moment = temporal.parse(stamp)
    if moment is None or moment.instant is None:
        return None
    if isinstance(now, dt.datetime):
        reference = now if now.tzinfo is not None else now.replace(tzinfo=dt.UTC)
        reference = reference.astimezone(dt.UTC)
    else:
        reference = dt.datetime.combine(now, dt.time.max, tzinfo=dt.UTC)
    return stamp, reference - moment.instant


def reviewed_transition_stamp(
    transition_token: str | None,
    now: dt.date | dt.datetime,
) -> str | None:
    """Reuse the bounded instant already reviewed by an existing transition.

    Existing-page writers render their proposed bytes before semantic preflight,
    so this is the shared seam that keeps every leaf's server-owned `updated:`
    value identical between validation and commit.
    """

    found = _reviewed_transition_delta(transition_token, now)
    if found is None:
        return None
    stamp, delta = found
    if delta > _MAX_REVIEWED_STAMP_AGE or -delta > _MAX_REVIEWED_STAMP_SKEW:
        return None
    return stamp


def reviewed_transition_refusal_reason(
    transition_token: str | None,
    now: dt.date | dt.datetime,
) -> Literal["expired", "skewed"] | None:
    """Why a SUPPLIED token's reviewed stamp was refused, for a distinct error.

    Callers reach for this only once `reviewed_transition_stamp` has already
    returned `None` for a token that was actually supplied — it draws on the
    exact same delta and never loosens or duplicates that accept/reject
    decision, only labels it. Returns `None` when the token carries no
    reviewable instant at all (no token, pre-`stamp`, or bare-day) — that
    refusal is unrelated to age/skew, and callers should keep their
    pre-existing fallback behaviour for it, unchanged.
    """
    found = _reviewed_transition_delta(transition_token, now)
    if found is None:
        return None
    _, delta = found
    if delta > _MAX_REVIEWED_STAMP_AGE:
        return "expired"
    if -delta > _MAX_REVIEWED_STAMP_SKEW:
        return "skewed"
    return None


def _format_hours(value: dt.timedelta) -> str:
    hours = value.total_seconds() / 3600
    return f"{hours:g}h"


def _format_minutes(value: dt.timedelta) -> str:
    minutes = value.total_seconds() / 60
    unit = "minute" if minutes == 1 else "minutes"
    return f"{minutes:g} {unit}"


# Derived from the bound constants (not hard-coded) so retuning either one
# can't leave the refusal message quoting a stale figure.
_REVIEWED_TOKEN_REFUSAL_MESSAGES: dict[Literal["expired", "skewed"], str] = {
    "expired": (
        f"reviewed transition token is more than {_format_hours(_MAX_REVIEWED_STAMP_AGE)} "
        "old — its reviewed state is stale; re-run validate_only to mint a "
        "fresh token before committing"
    ),
    "skewed": (
        "reviewed transition token's reviewed instant is more than "
        f"{_format_minutes(_MAX_REVIEWED_STAMP_SKEW)} in the future (clock "
        "skew); re-run validate_only to mint a fresh token before committing"
    ),
}


def resolve_reviewed_date_iso(
    transition_token: str | None,
    now: dt.date | dt.datetime,
) -> str:
    """The `updated:` stamp to write, honouring a reviewed token when given.

    Shared by every existing-page writer (`edit`, `multi_edit`,
    `set_frontmatter_field`, and `create_file`'s overwrite-by-token path) so
    the accept/refuse/message decision lives in exactly one place.

    - No token supplied: mint a fresh stamp — the legacy path, unchanged,
      correct behaviour, not a fallback.
    - Token supplied and still within the reviewed-stamp window: reuse its
      exact reviewed instant, so committed bytes match what was validated.
    - Token supplied but refused for age (>24h) or clock skew (>5min): raise
      `SemanticWriteError("LIFECYCLE_TRANSITION_TOKEN_EXPIRED", ...)` naming
      the actual cause, instead of silently minting a fresh stamp — which
      changes `after_hash` and fails downstream with the unrelated-looking
      `LIFECYCLE_TRANSITION_MISMATCH`.
    - Token supplied but carries no reviewable instant at all (no `stamp`
      field — pre-dates that field): unrelated to age/skew; keep minting a
      fresh stamp, as before.
    """
    if transition_token is None:
        return temporal.stamp(now)
    reviewed = reviewed_transition_stamp(transition_token, now)
    if reviewed is not None:
        return reviewed
    refusal = reviewed_transition_refusal_reason(transition_token, now)
    if refusal is None:
        return temporal.stamp(now)
    raise SemanticWriteError(
        "LIFECYCLE_TRANSITION_TOKEN_EXPIRED", _REVIEWED_TOKEN_REFUSAL_MESSAGES[refusal]
    )


def _existing_transition_id(token: str) -> str:
    return str(_decode_existing_transition_token(token)["transition_id"])


def _existing_applicability(
    before: semantic_contract.SemanticPageState,
    after: semantic_contract.SemanticPageState,
) -> Literal["full", "structural", "not_semantic"]:
    if semantic_contract.requires_semantic_unit(after):
        return "full"
    # This coordinator is entered only for governed Markdown. Untyped/arbitrary
    # Markdown still receives the structural/safety contract; non-Markdown
    # writers preserve their legacy path and never enter this seam.
    return "structural"


PROFILE_PREVIEW_REQUIRED = "PROFILE_PREVIEW_REQUIRED"
# The proof shows the preview happened, not that the owner agreed, so the preview says when its proof may be used.
def profile_preview_next_action(
    proof: str = "`review` set to this preview's `review_token`", call: str = "the same call", *,
    relocation: bool = False,
) -> str:
    """What a profile preview tells the agent; `call` names the call that commits and `proof` the argument it takes."""
    if relocation:
        # The terminal release check can still reduce the preview after this instruction is built.
        return (
            "This changes a profile page. When `pages_complete` is true, show the owner the resulting lines. "
            "When `pages_complete` is false, say that some changes are missing. "
            f"Send {call} with {proof} only when the owner's latest message explicitly requests this exact change, "
            "or after the owner confirms the resulting lines from a complete preview. "
            "If the owner only states a preference, use it in your answer and offer the line."
        )
    return (
        f"This changes a profile page. Show the owner the resulting lines. Send {call} with {proof} only after the owner "
        "confirms these exact lines, "
        "or when the owner's latest message asked for this profile change. A "
        "preference the owner only states is not that request: use it in your answer and offer the line."
    )


PROFILE_PREVIEW_NEXT_ACTION = profile_preview_next_action()


def creation_review(draft_id: str | None, draft_hash: str | None, draft_token: str) -> str:
    """A creation preview's one proof value: its draft fields as a base64url JSON array.

    A profile preview returns its proof as `review_token`, because the egress scrubber leaves a `_token` field,
    which the caller echoes back, unchanged.
    """
    return base64.urlsafe_b64encode(json.dumps([draft_id, draft_hash, draft_token]).encode()).decode()


def creation_review_fields(review: str) -> tuple[str, str, str] | None:
    """The draft_id, draft_hash and draft_token that `creation_review` packed; None for any other value."""
    try:
        fields = json.loads(base64.urlsafe_b64decode(review.encode("ascii")))
    except ValueError:
        return None
    if not (isinstance(fields, list) and len(fields) == 3 and all(isinstance(f, str) and f for f in fields)):
        return None
    return fields[0], fields[1], fields[2]


def _contract_blocked(
    result: semantic_contract.SemanticContractResult,
    prefix: str = "semantic contract has blocking findings",
) -> SemanticWriteError:
    """The refusal of a write whose contract result blocks, the same for a public preview and its commit."""
    return SemanticWriteError(
        "SEMANTIC_CONTRACT_BLOCKED", _blocking_reason(result, prefix), result.blocking_findings
    )


def _review_next_action(
    profile: bool, weak: Sequence[relation_barrier.WeakEdge], profile_step: str = PROFILE_PREVIEW_NEXT_ACTION,
    commit: tuple[str, str] | None = None,
) -> str | None:
    """What a preview tells the agent to do before a commit: the profile step, the weak-relation step, or both."""
    steps = [profile_step] if profile else []
    if weak:
        steps.append(relation_barrier.weak_preview_next_action(weak, *(commit or ())))
    return " ".join(steps) or None


def _existing_lines_fields(existing: profile_lines.Existing | None, next_action: str | None) -> dict[str, Any]:
    """The preview fields that name the lines a profile already has; what they say leads the `next_action`."""
    if existing is None:
        return {}
    fields: dict[str, Any] = {"next_action": f"{existing.say} {next_action}" if next_action else existing.say}
    if existing.lines:
        fields["existing_lines"] = list(existing.lines)
    return fields


def _weak_relations_fields(weak: Sequence[relation_barrier.WeakEdge], count: int) -> dict[str, Any]:
    """The preview fields that name the weak relations a write adds; none when it adds none."""
    if not weak:
        return {}
    return {"weak_relations": [edge.as_dict() for edge in weak], "weak_relation_count": count}


#: The existing-page operations whose public writers (`edit_note`, `add_observation`) take `review`.
_REVIEWED_OPERATIONS = frozenset({"edit", "observe"})


def _weak_review(reviewable: bool, *, validate_only: bool, reviewed: bool) -> relation_barrier.Weak:
    """How the barrier treats a weak relation: a preview lists it, a reviewed write passes it, any other refuses it.

    A writer that takes no `review` refuses it even in a preview, because no review could follow.
    """
    if not reviewable:
        return "refuse"
    if validate_only:
        return "list"
    return "skip" if reviewed else "refuse"


def _is_profile(vault_root: Path, *page_types: object, basis: note_types.Basis | None = None) -> bool:
    types = (basis or note_types.Basis(vault_root)).reading()
    return any(types.selects(semantic_contract.normalized_compiled_type(value), note_types.profile) for value in page_types)


#: What the caller sends to preview and then commit a profile change, by the step its operation takes. The rule is
#: one; each tool shape spells its own arguments (the public tools preview with `preview=true` and commit with
#: `review`; a grouped command previews with `validate_only` or an observation's `operation="validate"`, and
#: commits with the proof its preview returned, which each operation names its own way).
_PROFILE_PREVIEW_STEPS = {
    ("public", "edit"): (
        "preview this exact change first (preview=true), show the owner the resulting lines, then send the same "
        "call with `review` set to the preview's `review_token`."
    ),
    ("grouped", "edit"): (
        "preview this exact change first (validate_only=true), show the owner the resulting lines, then send the "
        "same call with `transition_token` set to the preview's `transition_token`. To remove a line, preview a "
        "change that deletes it."
    ),
    ("grouped", "observe"): (
        'preview this exact observation first (operation="validate"), show the owner the resulting lines, '
        "then send the same call with `transition_token` set to the preview's `transition_token`."
    ),
    # A supersede, an assess or a remove previews with `validate_only`; `operation="validate"` would preview another change.
    ("grouped", "observe_claim"): (
        "preview this exact observation first (validate_only=true), show the owner the resulting lines, "
        "then send the same call with `transition_token` set to the preview's `transition_token`."
    ),
    ("grouped", "relocate"): (
        "preview this exact call first (validate_only=true). Follow the preview's `next_action` for when to commit."
    ),
    # The read door previews an embed or a move under the same operation name that the write door commits.
    ("public", "relocate"): (
        "preview it first by sending the same operation and arguments to inspect_memory. "
        "Follow the preview's `next_action` for when to commit."
    ),
    # An insert has no preview of its own.
    ("grouped", "observe_other"): (
        "this observation has no preview of its own: preview the same change as an edit_memory change "
        "(validate_only=true), show the owner the resulting lines, then send that edit_memory call with "
        "`transition_token` set to the preview's `transition_token`."
    ),
    ("grouped", "create"): (
        "preview this exact note first (validate_only=true), show the owner the resulting lines, then send the "
        "same call with `draft_id`, `draft_hash` and `draft_token` set to the preview's."
    ),
    ("grouped", "overwrite"): (
        "preview this exact file first (validate_only=true), show the owner the resulting lines, then send the "
        "same call with `draft_token` set to the preview's `draft_token`."
    ),
    ("grouped", "append"): (
        "preview this exact append first (validate_only=true), show the owner the resulting lines, then send the "
        "same call with `semantic_transition_token` set to the preview's `transition_token`."
    ),
}
# A public creation and a public observation preview and commit as a public edit does, so they share its step.
_PUBLIC_STEP = _PROFILE_PREVIEW_STEPS[("public", "edit")]
#: The step of a governed write, by the operation its preflight runs; an observation names its own (`profile_step`).
_PREFLIGHT_STEPS = {"observe": "observe", "tier2_overwrite": "overwrite", "tier2_append": "append"}


def _profile_preview_step(step: str) -> str:
    return _PROFILE_PREVIEW_STEPS.get((capabilities.current_tool_shape(), step), _PUBLIC_STEP)


def require_profile_preview(
    vault_root: Path,
    *page_types: object,
    previewed: bool,
    basis: note_types.Basis | None = None,
    step: str = "edit",
) -> None:
    """Refuse a commit that creates or changes a profile page without the proof of its preview.

    `previewed` is whether the write carries what its own preview returned: the transition token
    for an in-place change (bound to the exact before and after bytes), the draft hash for a
    creation. Every governed write path calls this one check; `step` is the preview step the caller
    takes (a key of `_PROFILE_PREVIEW_STEPS`), so the refusal names the arguments that caller sends.
    """
    # A one-call profile rewrite the owner never saw is what this stops; a wrong firing costs the agent one preview call.
    if not previewed and _is_profile(vault_root, *page_types, basis=basis):
        raise SemanticWriteError(
            PROFILE_PREVIEW_REQUIRED,
            f"a profile page changes only from a reviewed preview: {_profile_preview_step(step)}",
        )


PROFILE_SUPERSESSION_REFUSED = "PROFILE_SUPERSESSION_REFUSED"


def refuse_profile_supersession(vault_root: Path, *page_types: object, basis: note_types.Basis | None = None) -> None:
    """Refuse a page supersession whose predecessor or successor is a profile, at its first call.

    Only the page types matter, so a preview is refused as early as a commit.
    """
    # Stops a successor that loses its domain and becomes the global profile; a wrong firing costs the agent one
    # different call, and the agent pays it.
    if _is_profile(vault_root, *page_types, basis=basis):
        raise SemanticWriteError(
            PROFILE_SUPERSESSION_REFUSED,
            "a profile is not superseded by another page. To change a profile, preview an edit_note change "
            "of it in place (replace_body replaces the whole body). To start a new profile, use create_note.",
        )


# Which attempt an `evermatter_write_*` sample belongs to. A stale validity stamp
# re-runs the WHOLE preflight through the public `preflight_existing` (kept
# public deliberately: tests monkeypatch that name as a race seam), so without
# a discriminator a revalidating write contributes two indistinguishable
# preflight samples and the series reports a doubled cost that no single
# attempt ever paid. `preview` is the validate-only path: real work, but not
# commit-path work, and it must not inflate the write series either.
_WRITE_PHASE: contextvars.ContextVar[str] = contextvars.ContextVar(
    "exomem_write_phase", default="initial"
)


@contextmanager
def _write_phase(name: str | None):
    """Label the `evermatter_write_*` samples inside this block; `None` inherits."""
    if name is None:
        yield
        return
    token = _WRITE_PHASE.set(name)
    try:
        yield
    finally:
        _WRITE_PHASE.reset(token)


def _observe_write_ms(name: str, value_ms: float, labels: dict[str, str]) -> None:
    """Emit one write-path duration sample; never let it mask the real error.

    Both callers emit from a `finally` that may be unwinding a lease, boundary,
    or contract failure. A raise from the instrument there would REPLACE the
    error the caller actually needs to see — an observability defect turning
    itself into a misdiagnosis. Same rule and same shape as
    `mutation_lock._observe_boundary_ms`.
    """
    try:
        metrics.observe_duration_ms(name, value_ms, labels)
    except Exception:  # noqa: BLE001 - observability must never break a mutation
        pass


@contextmanager
def _write_metric(name: str, operation: str):
    """Emit one `evermatter_write_*` duration histogram for the wrapped phase.

    Unconditional by design — the metrics module does its own gating, and a
    phase you can only see when a debug flag was set in advance is exactly the
    instrument that is missing during the incident you needed it for.
    """
    started = time.perf_counter()
    outcome = "ok"
    try:
        yield
    except BaseException:
        outcome = "error"
        raise
    finally:
        _observe_write_ms(
            name,
            (time.perf_counter() - started) * 1000.0,
            {"operation": operation, "outcome": outcome, "phase": _WRITE_PHASE.get()},
        )


@contextmanager
def _timed_acquire(timings: MutationTimings | None, name: str, inner: Any):
    """Enter `inner`, timing only the *acquisition* — not the body.

    A lock's wait and the work done under it are different diagnoses; folding
    them into one number is how a contended boundary looks identical to a slow
    commit. The span closes on the first statement inside `inner`.
    """
    stack = contextlib.ExitStack()
    with stack:
        stack.enter_context(mutation_timing_span(timings, name))
        with inner:
            stack.close()
            yield


@contextmanager
def _timed_boundary(timings: MutationTimings | None, guard: Any, *, operation: str):
    """Enter the vault mutation boundary, timing only the wait to acquire it.

    The wait is recorded on the way out, not on the way in. If `guard` never
    admits us — lease contention or a boundary timeout, the starvation this
    metric exists to explain — an emit placed inside the boundary would never
    run, and the entire wait would resurface as a slow `..._commit_ms` with
    nothing to say it was spent queueing.
    """
    started = time.perf_counter()
    span_stack = contextlib.ExitStack()
    acquired = False

    def _record(outcome: str) -> None:
        # Span close and boundary bookkeeping first: they are the collector's
        # own state and must land even if the emit below is swallowed.
        waited_ms = round((time.perf_counter() - started) * 1000.0, 3)
        span_stack.close()
        if timings is not None:
            timings.boundary["waited_ms"] = waited_ms
        _observe_write_ms(
            "evermatter_write_boundary_acquire_ms",
            waited_ms,
            {"operation": operation, "outcome": outcome, "phase": _WRITE_PHASE.get()},
        )

    try:
        span_stack.enter_context(mutation_timing_span(timings, "commit.boundary_acquire"))
        with guard:
            acquired = True
            _record("ok")
            yield
    finally:
        if not acquired:
            _record("error")


def preflight_existing(
    vault_root: Path,
    *,
    path: str,
    after_source: str,
    operation: Literal["edit", "observe", "tier2_overwrite", "tier2_append"],
    expected_before_hash: str | None = None,
    transition_token: str | None = None,
    relation_disposition: str | None = None,
    relation_review_hash: str | None = None,
    relation_review_reason: str | None = None,
    stamp: str | None = None,
    validate_only: bool = False,
    timings: MutationTimings | None = None,
    status_basis: lifecycle_statuses.Basis | None = None,
    relationship_plan: unit_edges.StoredPlan | None = None,
    retire_units: tuple[str, ...] = (),
    accepted_relation: tuple[str, str] | None = None,
    profile_step: str | None = None,
    profile_pages: tuple[str, ...] = (),
    about_unit: semantic_units.SemanticUnit | None = None,
) -> ExistingPreflight:
    """Evaluate an existing-page transition without mutating any shared state.

    `timings` is a pure instrument: pass a `MutationTimings` to collect
    per-stage spans, or omit it and nothing about the behaviour or the
    returned payload changes. `accepted_relation` is internal: only the relation
    queue's accept step sets it, never a wire parameter. `profile_pages` names the pages of
    `relationship_plan` that gain relocated content, which the profile guard checks as it checks `path`.
    `about_unit` is the unit that the change is about, which a profile's preview does not list beside the new one.
    """
    status_basis = status_basis or lifecycle_statuses.Basis(vault_root)
    if validate_only:
        from .governance import connector_boundary

        connector_boundary.require_preview_keeps_hidden_references(vault_root, path, after_source)
    with (
        _write_phase("preview" if validate_only else None),
        _write_metric("evermatter_write_preflight_ms", str(operation)),
    ):
        preflight = _preflight_existing(
            vault_root,
            path=path,
            after_source=after_source,
            operation=operation,
            expected_before_hash=expected_before_hash,
            transition_token=transition_token,
            relation_disposition=relation_disposition,
            relation_review_hash=relation_review_hash,
            relation_review_reason=relation_review_reason,
            stamp=stamp,
            validate_only=validate_only,
            timings=timings,
            status_basis=status_basis,
            relationship_plan=relationship_plan,
            retire_units=retire_units,
            accepted_relation=accepted_relation,
            profile_step=profile_step,
            profile_pages=profile_pages,
        )
    if validate_only and preflight.contract_result.should_block and semantic_contract.spells_unlinked_reason():
        # A typed tool's preview refuses what its commit refuses, naming the tool's own retry arguments, so it never
        # reads as a success. Leaf validation keeps reporting the findings: curation sets some aside for a later step.
        raise _contract_blocked(preflight.contract_result)
    # A relocation can put a line on a profile too, and its preview shows only the changed lines of every page.
    if validate_only and preflight.profile and profile_step != "relocate":
        from . import profile_lines

        return replace(preflight, existing_lines=profile_lines.beside_change(
            Path(vault_root), preflight.before, preflight.after, about_unit,
        ))
    return preflight


def _check_unit_names(
    after: semantic_units.SemanticUnitDocument, before: semantic_units.SemanticUnitDocument | None = None,
) -> None:
    prior = {} if before is None else before.name_counts()
    for name, owners in sorted(after.name_counts().items()):
        if owners > 1 and owners > prior.get(name, 0):
            raise SemanticWriteError(
                DUPLICATE_SEMANTIC_ANCHOR,
                f"more than one unit uses the name {name!r} on this page",
            )


#: The namespace of the id a governed write gives a skill page that has none. The id is derived from the page's
#: path and exact prior bytes, so a preview and its commit name the same id without a token carrying it.
_SKILL_ID_NAMESPACE = uuid.UUID("6f1f5a2e-6d0c-4c55-9a43-6b8f0c1d2e7a")


def _skill_page_source(
    root: Path, path: str, before_source: str, after_source: str, before_hash: str, status_basis: lifecycle_statuses.Basis,
) -> str:
    """The page a governed write commits to a skill's Markdown: its invocation keys checked, and a stable id added
    when the page has none, so the write and every later one are recorded in its history and can be reverted.

    A skill page written before ids were given to skills, or a reference copied in by hand, gets one on its first
    governed edit. Any other page is returned unchanged.
    """
    after_frontmatter = vault.parse_frontmatter(after_source)[0]
    if vault_skills.is_skill_file(path):
        before_frontmatter = vault.parse_frontmatter(before_source)[0]
        refusal = vault_skills.policy_refusal(after_frontmatter, before_frontmatter)
        if refusal is not None:
            raise SemanticWriteError("INVALID_SKILL_KEYS", refusal)
        refusal = vault_skills.status_refusal(status_basis, path, after_frontmatter, before_frontmatter)
        if refusal is not None:
            raise SemanticWriteError("INVALID_SKILL_STATUS", refusal)
    if not vault_skills.tracked_page(root, path, after_frontmatter):
        return after_source
    from . import memory_refs  # deferred: memory_refs imports the writers

    if memory_refs.read_identity(after_frontmatter).present:
        return after_source
    identity = str(uuid.uuid5(_SKILL_ID_NAMESPACE, f"{path}\0{before_hash}"))
    try:
        return memory_refs.add_id_to_markdown(vault_skills.with_frontmatter(after_source), identity)[0]
    except memory_refs.ReferenceError as error:
        raise SemanticWriteError(error.code, error.reason) from error


def _require_kept_page_id(
    before: semantic_contract.SemanticPageState, after: semantic_contract.SemanticPageState, before_source: str,
) -> None:
    """Refuse an edit that damages the page's own id: every link, decision and receipt names the page by it."""
    if before.identity_kind != "exomem_id" or (after.identity_kind, after.identity) == (before.identity_kind, before.identity):
        return
    key, value = _id_line(before_source)
    whole = capabilities.active_call_text("manage_memory_file", {
        "operation": "create", "path": before.path, "content": "<the whole page>", "overwrite": True,
    })
    raise SemanticWriteError(
        "RELATION_REVIEW_STABLE_ID_REQUIRED",
        "a field in this edit has an old value of several lines, and what is left of it would damage the page's own id, "
        f"so nothing was saved; change that field in the whole page, keep the line `{key}: {value}`, and send it with {whole}",
    )


def _require_id_in_new_note(
    before: semantic_contract.SemanticPageState, after: semantic_contract.SemanticPageState, before_source: str,
) -> None:
    """Refuse a whole new text that makes an untyped page an unlinked note and drops the page's own id.

    `STABLE_ID_BYPASS` guards only a page that was a note before. The refusal for the missing link covered this one.
    """
    if before.identity_kind != "exomem_id" or after.identity_kind == "exomem_id":
        return
    key, value = _id_line(before_source)
    raise SemanticWriteError(
        "RELATION_REVIEW_STABLE_ID_REQUIRED",
        "the new text makes this page a note and leaves out the page's own id, so nothing was saved; "
        f"send the text again with the line `{key}: {value}` in its frontmatter",
    )


def _id_line(source: str) -> tuple[str, str]:
    """The key and the value of the id that a page holds."""
    from . import memory_refs  # deferred: memory_refs imports the writers

    held = vault.parse_frontmatter(source)[0]
    key = next(key for key in memory_refs.IDENTITY_KEYS if held.get(key) is not None)
    return key, str(held[key])


def _preflight_existing(
    vault_root: Path,
    *,
    path: str,
    after_source: str,
    operation: Literal["edit", "observe", "tier2_overwrite", "tier2_append"],
    expected_before_hash: str | None = None,
    transition_token: str | None = None,
    relation_disposition: str | None = None,
    relation_review_hash: str | None = None,
    relation_review_reason: str | None = None,
    stamp: str | None = None,
    validate_only: bool = False,
    timings: MutationTimings | None = None,
    status_basis: lifecycle_statuses.Basis | None = None,
    relationship_plan: unit_edges.StoredPlan | None = None,
    retire_units: tuple[str, ...] = (),
    accepted_relation: tuple[str, str] | None = None,
    profile_step: str | None = None,
    profile_pages: tuple[str, ...] = (),
) -> ExistingPreflight:
    status_basis = status_basis or lifecycle_statuses.Basis(vault_root)
    relation_disposition = relation_review.normalize_relation_disposition(relation_disposition)
    if operation not in _EXISTING_OPERATIONS:
        raise SemanticWriteError(
            "LIFECYCLE_TRANSITION_INVALID_OPERATION",
            "existing semantic write operation is unsupported",
        )
    if (refused := relation_review.disposition_refusal(relation_disposition)) is not None:
        raise SemanticWriteError("INVALID_RELATION_REVIEW", refused)
    root = Path(vault_root)
    # Idempotent backstop, deliberately kept: every caller today already hands
    # over a canonical rel (the Tier 2 writers via `resolve_under_vault`,
    # `observe_memory` via `edit._resolve`), but this is the single choke point
    # every governed edit funnels through, and on a case-insensitive filesystem
    # a differently-cased spelling names the same physical page as the census
    # entry. Re-spelling here means no future caller can key the corpus off a
    # phantom casing. Everything below is built from `root / path`, so a
    # re-spell stays self-consistent, and a canonical input is a no-op.
    path = vault.canonical_vault_rel(root, path)
    from .governance import connector_boundary

    # Under a read view the resulting page must stay in the view's scope (read views design D6).
    connector_boundary.require_in_view(root, path, content=after_source.encode("utf-8"))
    with mutation_timing_span(timings, "preflight.entry_identity"):
        entry_generation = _entry_commit_generation(root)
        entry_identity = semantic_contract.entry_store_identity(root)
    with mutation_timing_span(timings, "preflight.read_guarded"):
        exact_before_source, primary_guard = vault.read_guarded_text(root, root / path)
    raw_before_hash = vault.content_hash(exact_before_source)
    # Evaluate the logical text so CRLF alone never looks like semantic drift.
    # The PathGuard and the transition token bind the exact bytes instead.
    before_source = exact_before_source.replace("\r\n", "\n").replace("\r", "\n")
    try:
        # The identity census reads a managed page whose frontmatter does not parse as holding no identity, so a
        # write must not keep or make one there. A write that repairs it passes.
        if is_in_managed_root(path):
            vault.parse_frontmatter(after_source, strict=True)
    except vault.FrontmatterError as error:
        raise SemanticWriteError(
            error.code,
            f"the frontmatter of {path} does not parse: {error.reason}. "
            "Fix that line in the page's frontmatter, then retry.",
        ) from error
    lineage_change = page_lineage.changed_field(before_source, after_source)
    if lineage_change is not None:
        raise SemanticWriteError(
            page_lineage.PROTECTED_CODE, page_lineage.protected_reason(lineage_change)
        )
    # After the lineage check, which refuses a caller's id change: this id is the server's own, for a page that has none.
    after_source = _skill_page_source(root, path, before_source, after_source, raw_before_hash, status_basis)
    with mutation_timing_span(timings, "preflight.origin_inputs"):
        after_source = _place_origin_source(path, after_source, before_source=before_source)
        origin_inputs = _prepare_origin_inputs(root, path, after_source, before_source=before_source)
    if expected_before_hash is not None and expected_before_hash != raw_before_hash:
        raise SemanticWriteError("STALE_SEMANTIC_WRITE", "page changed before semantic preflight")
    # Tier-2 overwrite is the deliberate break-glass route for repairing a
    # malformed structured item that its typed adapter can no longer load.
    # It still creates an inspectable collection-audit gap; routine generic
    # writers must never create that gap themselves.
    if operation != "tier2_overwrite":
        _reject_generic_structured_item_write(path, before_source)

    # Every refusal above comes from the page and the call alone, so it does not wait for the corpus.
    semantic_contract.require_store_corpus_for_save(root)
    with mutation_timing_span(timings, "preflight.source_closure"):
        closure_required = bool(
            operation == "tier2_overwrite"
            or source_closure.source_claims(before_source, note_types.Basis(root))
            != source_closure.source_claims(after_source, note_types.Basis(root))
        )
        closure_plan = source_closure.prepare_source_closure(
            root,
            after_source,
            destination=path,
            prior_markdown=before_source,
            required=closure_required,
        )
        if closure_required and not closure_plan.inspection.closed:
            raise SemanticWriteError(
                source_closure.UNRESOLVED_CODE,
                source_closure.UNRESOLVED_MESSAGE,
                details=closure_plan.inspection.public_details(),
            )

    # Close the registry snapshot before the freshness checks and commit.
    with read.request_snapshot(root), mutation_timing_span(timings, "preflight.registries"):
        registry = relation_registry.load_registry(root)
        language = semantic_language_registry.load_registry(root)
        loaded_contracts = memory_schema.load_saved_contracts(root)
        corpus_registry, corpus_language = semantic_contract.corpus_registry_overrides(
            root, registry, language
        )
    # A store-mode commit moves the revision, so no pre-commit corpus can prime the resolver after it,
    # and the file registry's triple names no store revision (D3).
    registry_keyed = not find_corpus.store_serves(root)
    with mutation_timing_span(timings, "preflight.resolver_freshness"):
        resolver_freshness_before = freshness.triple(root, "vault") if registry_keyed else None
    with (
        _write_metric("evermatter_write_corpus_context_ms", str(operation)),
        mutation_timing_span(timings, "preflight.corpus_context"),
    ):
        before_corpus, before_corpus_census = semantic_contract.build_corpus_context_with_census(
            root,
            registry=corpus_registry,
            language_registry=corpus_language,
            status_basis=status_basis,
            writer_preflight=True,
        )
    resolver_freshness_after = freshness.triple(root, "vault") if registry_keyed else None
    resolver_freshness = (
        resolver_freshness_before if resolver_freshness_before == resolver_freshness_after else None
    )
    # Keep the before and after page states at one revision for preflight only.
    with read.request_snapshot(root), mutation_timing_span(timings, "preflight.page_states"):
        before = semantic_contract.build_page_state(
            root,
            path,
            exact_before_source,
            relation_registry=registry,
            language_registry=language,
            status_basis=status_basis,
        )
        if before_corpus.pages.get(path) != before:
            # The guarded read can observe a canonical or external replacement
            # in the short window before its freshness event is published.
            # Repair the exact evaluated page from those authoritative bytes so
            # a lagging process cache never turns a valid write into a
            # corpus-state refusal.
            before_corpus = before_corpus.with_candidate(before)
        after = semantic_contract.build_page_state(
            root,
            path,
            after_source,
            relation_registry=registry,
            language_registry=language,
            status_basis=status_basis,
        )
        after_corpus = before_corpus.with_candidate(after)
        normalized_source = _normalize_origin_source(
            after_source, state=after, corpus=after_corpus, before_source=before_source
        )
        if normalized_source != after_source:
            after_source = normalized_source
            after = semantic_contract.build_page_state(
                root,
                path,
                after_source,
                relation_registry=registry,
                language_registry=language,
                status_basis=status_basis,
            )
            after_corpus = before_corpus.with_candidate(after)
            origin_inputs = _prepare_origin_inputs(
                root, path, after_source, before_source=before_source
            )
        planned_types: list[object] = []
        if relationship_plan is not None and relationship_plan.writes:
            pages = {}
            for planned in relationship_plan.writes:
                rel = planned.path.relative_to(root).as_posix()
                assert isinstance(planned.content, str)
                pages[rel] = semantic_contract.build_page_state(
                    root, rel, planned.content, relation_registry=registry,
                    language_registry=language, status_basis=status_basis,
                )
            after_corpus = after_corpus.with_pages(pages, prior_claims=after_corpus.prior_claims)
        with mutation_timing_span(timings, "preflight.unit_facts"):
            before_corpus, after_corpus = unit_edges.with_stored_facts(
                root, path, before_corpus, after_corpus, relationship_plan,
            )
        if operation != "tier2_overwrite":  # a whole new text has a guard of its own (`STABLE_ID_BYPASS`)
            _require_kept_page_id(before, after, before_source)
        _check_unit_names(after.document, before.document)
        unit_names = [(path, before.document, after.document)]
        moved = relationship_plan.moved_unit_refs if relationship_plan is not None else ()
        relocated = relationship_plan.relocated_units if relationship_plan is not None else ()
        if relationship_plan is not None and relationship_plan.writes:
            for rel, proposed in pages.items():
                prior = before_corpus.pages.get(rel)
                if rel in profile_pages:
                    planned_types += (proposed.page_type, prior.page_type if prior is not None else None)
                unit_names.append((rel, prior.document if prior is not None else None, proposed.document))
                if prior is not None:
                    unit_references.require_kept(
                        root, rel, prior.document, proposed.document, kept=moved, relocated_ids=relocated,
                    )
        with mutation_timing_span(timings, "preflight.unit_references"):
            unit_references.require_available_names(root, unit_names)
            unit_references.require_kept(
                root, path, before.document, after.document, kept=(*retire_units, *moved),
                relocated_ids=relocated, after_source=after_source,
            )
    with mutation_timing_span(timings, "preflight.contracts"):
        if not validate_only:
            # The planner names the primary pages that gain relocated content.
            require_profile_preview(
                root, before.page_type, after.page_type, *planned_types, previewed=transition_token is not None,
                step=profile_step or _PREFLIGHT_STEPS.get(operation, "edit"),
            )
        before_contracts = memory_schema.resolve_contracts(
            loaded_contracts,
            projects=before.projects,
            page_type=before.page_type,
            language_registry=language,
        )
        after_contracts = memory_schema.resolve_contracts(
            loaded_contracts,
            projects=after.projects,
            page_type=after.page_type,
            language_registry=language,
        )
    applicability = _existing_applicability(before, after)
    before_review: semantic_contract.RelationReviewState | None = None
    after_review: semantic_contract.RelationReviewState | None = None
    if applicability == "full":
        from . import vocabulary_auxiliaries

        admission = None
        if after.identity_kind == "exomem_id":
            with mutation_timing_span(timings, "preflight.lifecycle_admission"):
                admission = vocabulary_auxiliaries.lifecycle_admission(
                    root,
                    primary_path=path,
                    current_source=before_source,
                    proposed_source=after_source,
                    primary_guard=primary_guard,
                )
        # Close the relation-review snapshot before entering the commit boundary.
        with read.request_snapshot(root), mutation_timing_span(timings, "preflight.relation_review"):
            before_review = relation_review.load_relation_review(
                root, before, corpus=before_corpus, admission=admission,
            )
            after_review = relation_review.load_relation_review(
                root, after, corpus=after_corpus, admission=admission,
            )

    relationship_digest = relationship_plan.digest if relationship_plan is not None else None
    # A supplied empty token must reach the decoder. Minting its replacement would skip preview.
    token = transition_token if transition_token is not None else _existing_transition_token(
        operation=operation,
        path=path,
        before_hash=raw_before_hash,
        after_hash=after.source_hash,
        stamp=stamp,
        relationship_digest=relationship_digest,
    )
    token_value = _decode_existing_transition_token(token)
    committed_replay = bool(
        transition_token is not None
        and relationship_plan is None
        and token_value["operation"] == operation
        and token_value["path"] == path
        and token_value["after_hash"] == raw_before_hash
        and token_value["after_hash"] == after.source_hash
    )
    if (
        token_value["operation"] != operation
        or token_value["path"] != path
        or token_value["after_hash"] != after.source_hash
        or token_value.get("relationship_digest") != relationship_digest
        or (token_value["before_hash"] != raw_before_hash and not committed_replay)
    ):
        raise SemanticWriteError(
            "LIFECYCLE_TRANSITION_MISMATCH",
            "transition token does not match the exact before and after state",
        )
    token_hash = transition_hash(token)
    provenance_server_at = _new_provenance_time(root) if applicability == "full" else None
    replayed_decision_reference: str | None = None
    if transition_token is not None and applicability == "full" and after.identity_kind == "exomem_id":
        with mutation_timing_span(timings, "preflight.lifecycle_prepared"):
            prepared = relation_review.load_lifecycle_prepared(root, after.identity, admission=admission)
        if (
            prepared is not None
            and prepared.transition_id == token_value["transition_id"]
            and prepared.operation == operation
            and prepared.page_identity == after.identity
            and prepared.before_path == path
            and prepared.before_source_hash == token_value["before_hash"]
            and prepared.after_path == path
            and prepared.after_source_hash == after.source_hash
            and prepared.after_fingerprint == after.review_fingerprint
            and prepared.transition_token_hash == token_hash
        ):
            provenance_server_at = prepared.provenance_server_at
            replayed_decision_reference = prepared.decision_reference
    requested_decision: relation_review.LifecycleDecision | None = None
    # A reviewed-none request records a decision only when the page needs one, judged at the
    # contract evaluation below: a page already in force (carried, or reviewed earlier) records
    # none, so repeating the request writes no new file, and asks for no hash.
    review_requested: semantic_contract.RelationReviewState | None = None
    # A decision that the page never takes, or that lacks a field, is dropped and reported, as a creation
    # does: a refusal would only make the caller resend. A call that names no validated transition has no
    # validate result to copy a hash from, so the server's own transition hash stands in for it.
    review_fields = relation_review.check_review_fields(
        {
            "relation_disposition": relation_disposition,
            "relation_review_hash": relation_review_hash,
            "relation_review_reason": relation_review_reason,
        },
        applicability == "full",
    )
    if review_fields.ignored:
        relation_disposition = None
    if review_fields.missing and transition_token is None:
        review_fields = replace(review_fields, missing=tuple(
            name for name in review_fields.missing if name != "relation_review_hash"
        ))
    # A preview records the decision that its commit can record once it has the hash.
    unrecordable = [
        name for name in review_fields.missing if not (validate_only and name == "relation_review_hash")
    ]
    if relation_disposition == "reviewed_none" and not unrecordable and (
        after.identity_kind != "exomem_id"
        or after.review_fingerprint is None
        or not semantic_contract.identity_owners_match(
            after_corpus.identity_owners(after.identity),
            after.path,
            folds=vault.vault_casefolds(root),
        )
    ):
        review_fields = replace(review_fields, missing=(relation_review.PAGE_ID,))
    elif relation_disposition == "reviewed_none" and not unrecordable:
        try:
            requested_decision = relation_review.build_lifecycle_decision(
                page_identity=after.identity,
                after_fingerprint=after.review_fingerprint,
                reason=relation_review_reason or "",
            )
        except relation_review.RelationReviewError as error:
            raise SemanticWriteError(error.code, error.reason) from error
        review_requested = semantic_contract.RelationReviewState(
            "reviewed_none",
            requested_decision.page_identity,
            requested_decision.after_fingerprint,
            reason=requested_decision.reason,
            reference=requested_decision.reference,
        )
    # An edit that carries the transition token of its own preview has been reviewed: the token binds
    # the exact before and after bytes, and the check above refused any other. The preview lists the
    # weak relations instead of refusing them.
    reviewable = operation in _REVIEWED_OPERATIONS
    with mutation_timing_span(timings, "preflight.relation_barrier"):
        verdict = relation_barrier.evaluate(
            after,
            after_corpus,
            prior=before,
            prior_corpus=before_corpus,
            operation=operation,
            weak=_weak_review(reviewable, validate_only=validate_only, reviewed=transition_token is not None),
            reviewable=reviewable,
            accepted=accepted_relation,
        )
    if verdict.refusal is not None:
        raise barrier_error(verdict.refusal)

    with mutation_timing_span(timings, "preflight.activation"):
        manifest = activation_manifest.load_manifest(root)
        boundary = activation_manifest.plan_activation_boundary(
            before_corpus.activation_census, manifest=manifest, vault_root=root
        )
        grandfathered = _grandfathered(
            root,
            before,
            text=before_source,
            manifest=boundary.manifest,
            census=before_corpus.activation_census,
            identity_census=before_corpus.identity_census,
            status_basis=status_basis,
        )
    def evaluate_with(review: semantic_contract.RelationReviewState | None):
        return semantic_contract.evaluate(
            before=before,
            after=after,
            operation=operation,
            mode="precommit",
            before_contracts=before_contracts,
            after_contracts=after_contracts,
            before_corpus=before_corpus,
            after_corpus=after_corpus,
            before_review=before_review,
            after_review=review,
            grandfathered=grandfathered and before.eligible_compiled,
            include_relation_disposition=applicability == "full",
            language_registry=language,
        )

    with mutation_timing_span(timings, "preflight.contract_eval"):
        result = evaluate_with(after_review)
        disposition = result.relation_disposition
        unreviewed = disposition is not None and not disposition.satisfied
        if applicability == "full" and not unreviewed:
            # The page already has a link or a standing decision, so nothing is missing.
            review_fields = relation_review.ReviewFieldCheck()
        elif not validate_only and relation_disposition is not None and relation_review_hash not in (None, token_hash):
            raise SemanticWriteError(
                "LIFECYCLE_TRANSITION_REVIEW_MISMATCH",
                "review hash does not match the validated transition",
            )
        if requested_decision is not None:
            if unreviewed:
                after_review = review_requested
                result = evaluate_with(after_review)
            elif replayed_decision_reference != requested_decision.reference:
                # A retry of a transition whose slot already names this decision (pending after
                # a crash, or committed) keeps it, so the rebuilt slot equals the stored one.
                requested_decision = None
        if operation == "tier2_overwrite" and _unlinked(result):
            _require_id_in_new_note(before, after, before_source)
    with mutation_timing_span(timings, "preflight.validity_token"):
        census_token = _capture_validity_stamp(
            root,
            entry_generation,
            corpus_census=before_corpus_census,
            status_dependencies=after_corpus.status_dependencies,
            definitions=semantic_contract.page_definitions_witnesses(before, after),
            entry_store_identity=entry_identity,
        )
    return ExistingPreflight(
        applicability,
        operation,
        path,
        before_source,
        exact_before_source,
        after_source,
        before,
        after,
        grandfathered,
        token,
        token_hash,
        False,
        result,
        before_corpus,
        after_corpus,
        before_contracts,
        after_contracts,
        before_review,
        after_review,
        requested_decision,
        before_corpus.activation_census,
        boundary.manifest,
        boundary.install_required,
        resolver_freshness,
        primary_guard,
        committed_replay,
        census_token,
        closure_plan,
        origin_inputs,
        provenance_server_at=provenance_server_at,
        profile=_is_profile(root, before.page_type, after.page_type, *planned_types),
        review_fields=review_fields,
        relationship_plan=relationship_plan,
        retire_units=retire_units,
        weak_relations=verdict.weak,
        weak_relation_count=verdict.weak_count,
    )


def _reevaluate_existing(
    preflight: ExistingPreflight,
    *,
    manifest: activation_manifest.ActivationManifest,
    status_basis: lifecycle_statuses.Basis,
) -> tuple[semantic_contract.SemanticContractResult, bool]:
    grandfathered = _grandfathered(
        preflight.before_corpus.vault_root,
        preflight.before,
        text=preflight.before_source,
        manifest=manifest,
        census=preflight.activation_census,
        identity_census=preflight.before_corpus.identity_census,
        status_basis=status_basis,
    )
    result = semantic_contract.evaluate(
        before=preflight.before,
        after=preflight.after,
        operation=preflight.operation,
        mode="precommit",
        before_contracts=preflight.before_contracts,
        after_contracts=preflight.after_contracts,
        before_corpus=preflight.before_corpus,
        after_corpus=preflight.after_corpus,
        before_review=preflight.before_review,
        after_review=preflight.after_review,
        grandfathered=grandfathered and preflight.before.eligible_compiled,
        include_relation_disposition=preflight.applicability == "full",
        language_registry=semantic_language_registry.load_registry(
            preflight.before_corpus.vault_root
        ),
    )
    return result, grandfathered


def _commit_existing_locked(
    root: Path,
    *,
    preflight: ExistingPreflight,
    history_reason: str | None = None,
    auxiliaries: tuple[vault.PlannedWrite, ...],
    derived_auxiliaries: tuple[tuple[str, vault.PlannedWrite], ...],
    result: semantic_contract.SemanticContractResult,
    index_reports: list[Any] | None = None,
    source_guards: tuple[vault.PathGuard, ...] = (),
    closure_plan: source_closure.SourceClosurePlan | None = None,
) -> ExistingCommit:
    """Plan lifecycle state and commit while the semantic namespace is held.

    The batch's index fan-out runs as the namespace is released, so its report
    lands in `index_reports` after this returns; the caller attaches it.
    """
    from . import vocabulary_auxiliaries

    admission = None
    if preflight.applicability == "full" and preflight.after.identity_kind == "exomem_id":
        admission = vocabulary_auxiliaries.lifecycle_admission(
            root, primary_path=preflight.path, current_source=preflight.before_source,
            proposed_source=preflight.after_source, primary_guard=preflight.primary_guard,
        )
    from . import compiled_history

    history_write = compiled_history.plan_entry(
        root, preflight=preflight, token=_decode_existing_transition_token(preflight.transition_token),
        reason=history_reason,
        stored_before=preflight.before_corpus.stored_relation_facts,
        stored_after=preflight.after_corpus.stored_relation_facts,
    )
    if history_write is not None:
        auxiliaries = (*auxiliaries, history_write)
        derived_auxiliaries = (*derived_auxiliaries, ("compiled-history", history_write))

    if preflight.committed_replay:
        if preflight.applicability != "full":
            return ExistingCommit(
                preflight.applicability,
                preflight.operation,
                preflight.path,
                False,
                (),
                result,
                None,
                "committed_replay",
                preflight.transition_token,
            )
        if (
            preflight.after.identity_kind != "exomem_id"
            or preflight.after.review_fingerprint is None
        ):
            raise SemanticWriteError(
                "LIFECYCLE_TRANSITION_MISMATCH",
                "committed replay requires the exact stable resulting identity",
            )
        try:
            prepared = relation_review.load_lifecycle_prepared(
                root, preflight.after.identity, admission=admission,
            )
            if prepared is not None:
                relation_review._load_prepared_decision_guard(root, prepared, admission=admission)
        except relation_review.RelationReviewError as error:
            raise SemanticWriteError(error.code, error.reason) from error
        token_value = _decode_existing_transition_token(preflight.transition_token)
        requested_reference = (
            preflight.requested_decision.reference
            if preflight.requested_decision is not None
            else None
        )
        exact = bool(
            prepared is not None
            and prepared.transition_id == token_value["transition_id"]
            and prepared.operation == preflight.operation
            and prepared.page_identity == preflight.after.identity
            and prepared.before_path == preflight.path
            and prepared.before_source_hash == token_value["before_hash"]
            and prepared.after_path == preflight.path
            and prepared.after_source_hash == preflight.after.source_hash
            and prepared.after_fingerprint == preflight.after.review_fingerprint
            and prepared.decision_reference == requested_reference
            and prepared.transition_token_hash
            == transition_hash(preflight.transition_token)
            and prepared.auxiliary_hash
            == relation_review.lifecycle_auxiliary_hash(auxiliaries, root)
        )
        if not exact:
            raise SemanticWriteError(
                "LIFECYCLE_TRANSITION_MISMATCH",
                "committed replay does not match the prepared transition",
            )
        if admission is not None and not admission(prepared.reference):
            raise target_unavailable()
        return ExistingCommit(
            preflight.applicability,
            preflight.operation,
            preflight.path,
            False,
            (),
            result,
            None,
            "committed_replay",
            preflight.transition_token,
        )

    lifecycle_writes: tuple[vault.PlannedWrite, ...] = ()
    required_guards: tuple[vault.PathGuard | vault.DirectoryCensusGuard, ...] = ()
    lifecycle_state: str | None = None
    # The relationship transaction carries its own history. A primary lifecycle
    # receipt cannot distinguish a before and after with the same page hash.
    relationship_only = (
        preflight.relationship_plan is not None
        and preflight.before_hash == preflight.after.source_hash
        and preflight.requested_decision is None
    )
    stable_active = (
        not relationship_only
        and preflight.applicability == "full"
        and preflight.after.identity_kind == "exomem_id"
        and preflight.after.review_fingerprint is not None
        and preflight.after_corpus.identity_owners(preflight.after.identity)
        == (preflight.path,)
    )
    if stable_active:
        try:
            # An edit that kept a reviewed-none decision in force records which
            # lifecycle decision it was, so the next edit finds it again. A
            # decision that lives in the creation receipt needs no pointer.
            carried_from = _renewed_decision(
                root, preflight.after.identity, result, admission=admission
            )
            prepared = relation_review.build_lifecycle_prepared_transition(
                transition_id=_existing_transition_id(preflight.transition_token),
                operation=preflight.operation,
                page_identity=preflight.after.identity,
                before_path=preflight.before.path,
                before_source_hash=preflight.before_hash,
                after_path=preflight.after.path,
                after_source_hash=preflight.after.source_hash,
                after_fingerprint=preflight.after.review_fingerprint,
                decision=preflight.requested_decision,
                transition_token=preflight.transition_token,
                auxiliary_hash=relation_review.lifecycle_auxiliary_hash(auxiliaries, root),
                carried_from=carried_from,
                provenance_server_at=preflight.provenance_server_at,
            )
            current = relation_review.LifecyclePrimaryBinding(
                preflight.before.path,
                preflight.before_hash,
                preflight.before.review_fingerprint,
            )
            lifecycle = relation_review.plan_lifecycle_transition(
                root,
                decision=preflight.requested_decision,
                prepared=prepared,
                current=current,
                admission=admission,
            )
        except relation_review.RelationReviewError as error:
            raise SemanticWriteError(error.code, error.reason) from error
        lifecycle_state = lifecycle.state
        if lifecycle.state == "committed_replay":
            return ExistingCommit(
                preflight.applicability,
                preflight.operation,
                preflight.path,
                False,
                (),
                result,
                None,
                lifecycle.state,
                preflight.transition_token,
            )
        lifecycle_writes = lifecycle.writes
        required_guards = lifecycle.required_guards

    writes = [*lifecycle_writes, *auxiliaries]
    relationship_plan = preflight.relationship_plan
    relationship_guards = ()
    if relationship_plan is not None:
        visible = vault.writer_link_visibility(root)
        if visible is not None and not all(visible(path) for path in relationship_plan.target_paths):
            raise SemanticWriteError(
                "RELATIONSHIP_END_NOT_FOUND", "the relationship target is unavailable",
            )
        writes.extend(relationship_plan.writes)
        relationship_guards = relationship_plan.guards
    primary_write = preflight.primary_write(root)
    writes.append(primary_write)
    origin_guards = _origin_commit_guards(root, preflight.origin_inputs, writes)
    from .governance import catalog_publication, graph_producer

    planned_writes = tuple(writes)

    def graph_replacement_provider():
        return graph_producer.replacements_for_planned_markdown(
            root,
            before_corpus=preflight.before_corpus,
            writes=planned_writes,
            semantic_states={preflight.path: preflight.after},
        )

    try:
        catalog_target = _prepare_markdown_catalog_publication(
            root,
            planned_writes,
            graph_replacement_provider=graph_replacement_provider,
        )
    except catalog_publication.CatalogPublicationError as error:
        raise SemanticWriteError(
            "GOVERNANCE_CATALOG_PUBLICATION_BLOCKED",
            str(error),
        ) from error
    reports: list[Any] = [] if index_reports is None else index_reports
    manifest = vocabulary_auxiliaries.seal(
        root,
        primary=primary_write,
        derived=(*derived_auxiliaries, *(("lifecycle-review", item) for item in lifecycle_writes)),
    )
    publication_entered = False
    custody_refs = _custody_references(closure_plan, preflight.origin_inputs)

    def validate_bindings() -> None:
        nonlocal publication_entered
        if preflight.origin_inputs is not None:
            _validate_origin_inputs(root, preflight.origin_inputs)
        for reference in custody_refs:
            source_custody.require_publishable(root, reference)
        if admission is not None:
            slot = relation_review.lifecycle_prepared_path(root, preflight.after.identity)
            _recheck_lifecycle_admission(
                root, admission, (slot.relative_to(root).as_posix(),), required_guards,
            )
            if publication_entered and preflight.primary_guard.leaf_policy != "store":
                # Files publish before this call; the store publishes every after-image atomically later.
                source, _ = vault.read_guarded_text(root, root / preflight.path)
                if vault.content_hash(source) != vault.content_hash(preflight.after_source):
                    raise target_unavailable()
        publication_entered = True

    try:
        from . import reserved_paths

        with reserved_paths._subsystem_authority_scope("compiled_history"), source_custody.producing(
            root, custody_refs, owner="semantic_writes", locator=preflight.path,
            version=vault.content_hash(preflight.after_source), primary=primary_write,
        ):
            written = vault.batch_atomic_write(
                writes,
                vault_root=root,
                required_guards=(
                    *required_guards, *origin_guards, *preflight.read_dependency_guards,
                    *source_guards, *relationship_guards,
                ),
                index_reports=reports,
                semantic_states={preflight.path: semantic_index.from_semantic_page_state(preflight.after)},
                _vocabulary_auxiliaries=manifest,
                _validate_prepared_bindings=validate_bindings,
                _relationship_change=relationship_plan.change if relationship_plan else None,
                _store_expectations=preflight.store_expectations,
                _anchor_landings=preflight.anchor_landings,
            )
    except vault.PathGuardError as error:
        _recheck_origin_guards(root, origin_guards)
        if error.code != "PATH_VARIANT_EXISTS":
            own = (preflight.primary_guard, *source_guards)
            shared = (*required_guards, *preflight.read_dependency_guards, *relationship_guards)
            vault.refuse_busy_if_planned_write_moved(
                root,
                (*own, *shared, *origin_guards),
                (write for write in writes if write is not primary_write),
            )
            _refuse_shared_file_moved(root, own, shared, error)
        raise
    try:
        catalog_publication.publish_markdown_batch(catalog_target)
    except catalog_publication.CatalogPublicationError as error:
        raise SemanticWriteError(
            "GOVERNANCE_CATALOG_PUBLICATION_UNCERTAIN",
            str(error),
        ) from error
    report = reports[0] if reports else None
    return ExistingCommit(
        preflight.applicability,
        preflight.operation,
        preflight.path,
        True,
        tuple(path.relative_to(root).as_posix() for path in written),
        result,
        report,
        lifecycle_state,
        preflight.transition_token,
        after_hash=vault.content_hash(preflight.after_source),
    )


def _revalidate_existing_preflight(
    vault_root: Path,
    preflight: ExistingPreflight,
    *,
    status_basis: lifecycle_statuses.Basis | None = None,
    timings: MutationTimings | None = None,
) -> ExistingPreflight:
    """Re-run ``preflight_existing`` warm when a pre-boundary census token has
    gone stale. Surfaces ``STALE_SEMANTIC_WRITE``/``SEMANTIC_CONTRACT_BLOCKED``
    exactly as the existing cross-invocation replay path already does — this
    is the same warm revalidation, just triggered by a census mismatch instead
    of a second caller-supplied invocation.

    Deliberately calls the PUBLIC ``preflight_existing`` — tests monkeypatch
    that name to inject the race this path exists to survive, so routing around
    it would silently disarm them. The nested preflight's own metrics are kept
    apart from the first attempt's by the ``revalidate`` write phase rather
    than by changing the call.
    """
    status_basis = status_basis or lifecycle_statuses.Basis(vault_root)
    relation_disposition: str | None = None
    relation_review_hash: str | None = None
    relation_review_reason: str | None = None
    if preflight.requested_decision is not None:
        relation_disposition = "reviewed_none"
        relation_review_hash = preflight.transition_hash
        relation_review_reason = preflight.requested_decision.reason
    # The nested preflight records into its own collector, folded in below as
    # `revalidate.preflight.*`, so the stages of `commit.revalidate` show.
    nested = MutationTimings() if timings is not None else None
    with _write_phase("revalidate"):
        try:
            refreshed = preflight_existing(
                vault_root,
                path=preflight.path,
                after_source=preflight.after_source,
                operation=preflight.operation,
                expected_before_hash=preflight.before_hash,
                transition_token=preflight.transition_token,
                relation_disposition=relation_disposition,
                relation_review_hash=relation_review_hash,
                relation_review_reason=relation_review_reason,
                status_basis=status_basis,
                timings=nested,
                relationship_plan=preflight.relationship_plan,
                retire_units=preflight.retire_units,
            )
        finally:
            if timings is not None and nested is not None:
                timings.absorb("revalidate", nested)
        return replace(
            refreshed, read_dependency_guards=preflight.read_dependency_guards,
            provenance_server_at=preflight.provenance_server_at,
            review_fields=preflight.review_fields,
            store_expectations=preflight.store_expectations,
            anchor_landings=preflight.anchor_landings,
        )


def _prepare_markdown_catalog_publication(
    vault_root: Path,
    writes: Sequence[vault.PlannedWrite],
    *,
    graph_replacement_provider: Callable[[], tuple[Any, ...]] | None = None,
):  # noqa: ANN202 - private bridge returns the governance publication token
    """Prepare one exact catalog successor for the canonical Markdown subset."""

    from .governance import catalog_publication

    return catalog_publication.prepare_planned_markdown_batch(
        vault_root,
        writes=tuple(writes),
        graph_replacement_provider=graph_replacement_provider,
    )


@call_spans.timed("post_commit.structure_suggestion")
def _structure_suggestion(
    vault_root: Path, state: Any, *, created: bool = False, previous: Any = None
) -> dict[str, Any] | None:
    """The structure question for a committed page, while its item is open. Advisory; never raises.

    Runs only after the guarded write has returned, over the page state the
    preflight already built, and holds no lock. It reads the review-state file to
    learn whether the page's item is already answered. A fault here, including an
    unreadable review state, costs the caller the question, never the write:
    asking on every write when decisions cannot be read would turn it into noise.

    A response carries one suggestion. A rename after the user's own retitle leads: it
    asks nothing, the edit is the approval. The ownership question leads the cohesion question:
    a page's home decides what its size means. `created` and `previous` (the page before
    an edit) tell the ownership review whether this write opens its item.
    """
    from . import name_drift, note_cohesion, ownership_review

    questions: tuple[Callable[[], dict[str, Any] | None], ...] = (
        lambda: name_drift.suggestion_after_write(vault_root, state, previous=previous),
        lambda: ownership_review.suggestion_after_write(
            vault_root, state, created=created, previous=previous
        ),
        lambda: note_cohesion.suggestion_for_state(vault_root, state),
    )
    for ask in questions:
        try:
            suggestion = ask()
        except Exception:  # noqa: BLE001 -- a structural question never breaks a commit
            log.debug("structure question failed (non-fatal)", exc_info=True)
            continue
        if suggestion is not None:
            return suggestion
    return None


def _records_routing_from_terms(
    vault_root: Path,
    terms: Sequence[str],
    facets: Mapping[str, Sequence[str]] | None = None,
    *,
    require_visible_claims: bool = False,
) -> dict[str, Any] | None:
    """Route a page by the visible collections' declarations, naming the winner's capture method.

    Advisory; fail open. `require_visible_claims` raises where a fault would leave the route unknown,
    for a caller that marks it (`_routing_outcome`).
    """
    from . import capture_method, collection_claims, due_state
    from .collection_store import runtime as store_runtime

    try:
        # A save that no request binds to the store, as in a file vault, still routes to the store's
        # collections: the store's own writer decides them, under this caller's release, as a bound save's
        # route does. The route is owed to the save, so it may open an idle store's writer.
        targets = store_runtime.read_served(
            vault_root,
            lambda: due_state.routing_targets(
                vault_root,
                projected=True,
                require_visible_claims=require_visible_claims,
                page_facets=facets or {},
            ),
            queue=True,
        )
        routed = collection_claims.route_page(terms, facets, targets)
    except Exception:  # noqa: BLE001 -- routing advice never breaks a commit
        if require_visible_claims:
            raise
        log.debug("collection claims routing failed (non-fatal)", exc_info=True)
        return None
    if routed is None:
        return None
    try:
        declared = next(
            (target.capture_method for target in targets if target.collection == routed["collection"]), None
        )
        # Naming the method is a courtesy of the route, never a condition of it: a method that does not
        # resolve for this caller leaves the route as it was.
        method = (
            capture_method.resolve(vault_root, declared, readable=due_state.routing_visibility(vault_root))
            if declared
            else None
        )
        if method is None:
            return routed
        return {**routed, "method": {"title": method.title, "read_ref": method.ref}}
    except Exception:  # noqa: BLE001 -- routing advice never breaks a commit
        log.debug("collection capture method unavailable", exc_info=True)
        return routed if require_visible_claims else None


@call_spans.timed("post_commit.records_routing")
def _records_routing(
    vault_root: Path, state: Any, *, require_visible_claims: bool = False
) -> dict[str, Any] | None:
    """Collect only the written compiled page's declared routing vocabulary."""
    return _records_routing_from_terms(
        vault_root, _records_routing_terms(state), _records_routing_facets(state),
        require_visible_claims=require_visible_claims,
    )


def _routing_outcome(route: Callable[[], dict[str, Any] | None]) -> tuple[dict[str, Any] | None, bool]:
    """A save's route and whether a fault or the allowance left it unknown. That costs only the routing advice.

    On the S1 arm the reply marks an unknown route `records_routing_unverified` (`write_advice`).
    """
    try:
        return route(), False
    except write_advice.AdviceSkipped:
        log.info("records routing advice stopped before its last collection: out of time")
        return None, True
    except Exception as error:  # noqa: BLE001 -- a routing fault costs the routing advice, not the page's other blocks
        log.warning("records routing advice failed (%s)", type(error).__name__)
        return None, True


@call_spans.timed("post_commit.records_delivery")
def _records_routing_for_delivery(
    vault_root: Path,
    routing: Mapping[str, Any] | None,
    *,
    state: Any = None,
    created: bool = True,
) -> dict[str, Any] | None:
    """Suppress a routed advisory when its review family is quiet or off.

    Given the written `state`, a route that carries `matched_predicates` also
    carries the prominence-driven `disposition` (see `records_disposition`).
    An edit (`created=False`) carries one only while the page is still unfiled.
    """
    if routing is None:
        return None
    try:
        from . import review_state

        payload = review_state.ReviewStateStore(vault_root).load()
        if (
            review_state.disposition_for(
                "unreflected_observations", payload=payload
            )
            != "normal"
        ):
            return None
    except Exception:  # noqa: BLE001 -- disposition failure costs only advice
        log.debug("collection routing disposition read failed (non-fatal)", exc_info=True)
        return None
    delivered = dict(routing)
    if state is not None:
        try:
            from . import prominence, records_disposition

            extra = records_disposition.disposition(
                vault_root,
                routing,
                state,
                level=prominence.effective_capture_level(),
                created=created,
            )
        except Exception:  # noqa: BLE001 -- a disposition failure costs only the disposition
            log.debug("records routing disposition failed (non-fatal)", exc_info=True)
            extra = None
        if extra:
            delivered.update(extra)
    return delivered


def _frontmatter_strings(frontmatter: Any, *names: str) -> list[str]:
    values: list[str] = []
    if not isinstance(frontmatter, Mapping):
        return values
    for name in names:
        raw = frontmatter.get(name)
        items = [raw] if isinstance(raw, str) else raw if isinstance(raw, (list, tuple)) else ()
        values.extend(str(item) for item in items if type(item) in {str, int, float, bool})
    return [value for value in values if value.strip()]


def _records_routing_facets(state: Any) -> dict[str, list[str]]:
    """The page facets `claims.match` predicates test: type, category, project, tags.

    `category` is the page's own `category` plus the categories of its units.
    `project` reads both `project` and `projects`.
    """
    frontmatter = getattr(state, "frontmatter", None) or {}
    document = getattr(state, "document", None)
    unit_categories = [
        str(category)
        for unit in (getattr(document, "units", None) or ())
        for category in getattr(unit, "resolved_categories", ())
        if category
    ]
    facets = {
        "type": _frontmatter_strings(frontmatter, "type"),
        "category": [*_frontmatter_strings(frontmatter, "category"), *unit_categories],
        "project": sorted(project_membership.all_projects(frontmatter)),
        "tags": _frontmatter_strings(frontmatter, "tags"),
    }
    return {key: list(dict.fromkeys(values)) for key, values in facets.items() if values}


def _records_routing_terms(state: Any) -> list[str]:
    """Authored title, page tags and unit tags.

    Type, category and project are predicates (`_records_routing_facets`), not
    words: counted as coverage terms they let a note about one product reach a
    collection for another through a shared `type`.
    """
    frontmatter = getattr(state, "frontmatter", None) or {}
    page_tags = _frontmatter_strings(frontmatter, "tags")
    document = getattr(state, "document", None)
    unit_tags = [
        str(tag)
        for unit in (getattr(document, "units", None) or ())
        for tag in (getattr(unit, "tags", None) or ())
    ]
    return [str(getattr(state, "title", "") or ""), *page_tags, *unit_tags]


def _observation_delta(
    vault_root: Path,
    state: Any,
    routing: Mapping[str, Any] | None,
) -> None:
    """Maintain claimed-observation state after a compiled write; fail open."""
    try:
        _apply_observation_delta(vault_root, state, routing)
    except Exception:  # noqa: BLE001 -- observation advice never breaks a commit
        log.debug("observation due-state delta failed (non-fatal)", exc_info=True)


def _apply_observation_delta(
    vault_root: Path,
    state: Any,
    routing: Mapping[str, Any] | None,
) -> None:
    with (
        call_spans.meter(*call_spans.PROJECTION_WRITE_FIELDS) as measured,
        call_spans.span("post_commit.observation_delta", measured),
    ):
        if not getattr(state, "eligible_compiled", True):
            return
        from . import due_state, memory_refs

        identity = str(getattr(state, "identity", "") or "")
        due_state.apply_observation_write_delta(
            vault_root,
            path=str(getattr(state, "path", "") or ""),
            observation_ref=memory_refs.memory_ref(identity) if identity else "",
            terms=_records_routing_terms(state),
            routing=routing,
            observation_aliases=(str(getattr(state, "path", "") or ""),),
            facets=_records_routing_facets(state),
        )


def _queue_observation_delta(vault_root: Path, state: Any) -> bool:
    """On the S1 arm, append the observation delta, which the drainer routes as the owner.

    So every stored route is owner-level, as a rebuild stores it (design D8). False where no
    projection queue serves the vault: the caller then applies the delta with its own route. On
    the drainer a failure is not swallowed: it is a lost update, which starts the rebuild.
    """
    from . import due_state_queue

    root = Path(vault_root)
    return due_state_queue.offer(
        root, lambda: _apply_observation_delta(root, state, _records_routing(root, state))
    )


def follow_observations(vault_root: Path, paths: Sequence[str], *, points: Any) -> None:
    """Queue the observation delta of the pages that the save core committed, by their text when the drainer comes to them.

    ``points`` is the pair of the snapshot that named the pages (`due_state_queue.points_at`).
    """
    from . import due_state_queue

    root = Path(vault_root)

    def apply() -> None:
        for path in paths:
            try:
                source, _guard = vault.read_guarded_text(root, root / path)
            except FileNotFoundError:
                continue  # a later save took the page away
            state = semantic_contract.build_page_state(root, path, source)
            if state.eligible_compiled:
                _apply_observation_delta(root, state, _records_routing(root, state))

    due_state_queue.offer(root, apply, points=points)


def _due_state_block(
    vault_root: Path,
    rel_path: str,
    *,
    prior_markdown: str | None = None,
    related_pages: tuple[str, ...] = (),
) -> dict[str, Any] | None:
    """Update the due-state projection for one written page and return its block.

    `prior_markdown` and `related_pages` name what the write changed besides the
    page itself, so the Sources those pages cite are refreshed too.

    Shares `_structure_suggestion`'s placement and its fail-open guard, for the
    same reason: this runs after the guarded write has returned, and a fault here
    must cost the caller an advisory and never the write.

    It does NOT share that function's freedom from I/O. The projection is a
    vault-wide aggregate, so the work here is one page read, four page-local
    predicates and one small JSON replace — bounded, but real. It deliberately
    never recomputes, and the reason is cost rather than locking: a full recompute
    is roughly thirty times the delta and, unlike the delta, scales with the
    corpus, so putting one on the write path would make write latency a function
    of vault size. (Whether this seam is inside the mutation critical section
    depends on the command: `writer_lease._NARROW_BOUNDARY_COMMANDS` release their
    guards before `_commit_existing` returns, so for those it is post-lock. The
    bound has to hold either way, which is why it is argued from cost.) When there
    is no projection to delta against, the write stays silent and the next read
    surface performs the recovery outside any lock.

    Emission is NOT decided here. This function produces; `mutation_terminal`
    delivers, and only the deliverer can know whether the block actually reached
    the caller — a `legacy` detail strips it and terminal validation can drop it.
    Deciding here burnt the session's one emission on responses that carried
    nothing. The vault rides along under a server-internal `_vault` key that the
    terminal reads for the emission key and never puts on the wire.
    """
    with (
        call_spans.meter(*call_spans.PROJECTION_WRITE_FIELDS) as measured,
        call_spans.span("post_commit.due_state", measured),
    ):
        try:
            from . import due_state

            block = due_state.block_for_write(
                vault_root,
                rel_path,
                prior_markdown=prior_markdown,
                related_pages=related_pages,
            )
            if not block:
                return None
            return {**block, "_vault": str(vault_root)}
        except Exception:  # noqa: BLE001 — a due-state count never breaks a commit
            log.debug("due-state projection failed (non-fatal)", exc_info=True)
            return None


@call_spans.timed("post_commit.capture_sweep")
def _capture_sweep_block(
    vault_root: Path,
    state: Any,
    corpus: semantic_contract.SemanticCorpusContext | None,
) -> dict[str, Any] | None:
    """The episode-completeness advisory this write may carry.

    Shares `_structure_suggestion`'s placement and its fail-open guard. Unlike
    `_due_state_block` it costs one digest-cached file read and nothing else: the
    wikilinks come from the page state the preflight already built and their
    resolution runs against the corpus context that same preflight already holds,
    and the one file is the entity-type extension registry the hint's registry
    filter needs. No writer lease is taken and no vault-wide read happens here.

    It also records the write in the carrier's own ledger, which is why it is
    called even when it returns None: the quiet interval is measured from the
    latest WRITE, not from the latest advisory.

    A fault here costs the caller an advisory, never the write.
    """
    try:
        from . import capture_sweep

        return capture_sweep.block(
            vault_root,
            page_state=state,
            corpus=corpus,
            ref=_page_reference(state),
        )
    except Exception:  # noqa: BLE001 — an episode advisory never breaks a commit
        log.debug("capture-sweep advisory failed (non-fatal)", exc_info=True)
        return None


@call_spans.timed("post_commit.capture_scope")
def _capture_scope_block(vault_root: Path, state: Any) -> dict[str, Any] | None:
    """The diagnostics line for a save into a domain the owner lowered, or None. Never changes the save."""
    try:
        from . import capture_scopes

        return capture_scopes.diagnostic(vault_root, getattr(state, "frontmatter", None) or {})
    except Exception:  # noqa: BLE001 - a diagnostics line never breaks a commit
        log.debug("capture-scope diagnostics failed (non-fatal)", exc_info=True)
        return None


@call_spans.timed("post_commit.entity_candidate")
def _entity_candidate_block(
    vault_root: Path,
    state: Any,
    corpus: semantic_contract.SemanticCorpusContext | None,
    *,
    previous_state: Any = None,
) -> dict[str, Any] | None:
    """The write-time `entity_candidate` advisory this write may carry.

    Shares `_capture_sweep_block`'s placement, cost profile and fail-open
    guard: the wikilinks and their resolution come from the page state and
    corpus the preflight already built, and the one extra read this adds is a
    single keyed lookup against the already-maintained graph dependency index
    (`write-time-identity-candidates` design D5), never a vault walk.

    `previous_state` is the page's pre-write `SemanticPageState` for an edit
    (`ExistingPreflight.before`) or `None` for a creation, where every link is
    new by construction. It is what tells a genuinely new link from a no-op
    re-edit of an already-linking page, because the graph's own dependency row
    for this page can already reflect this exact commit by the time this runs.

    A fault here costs the caller a candidate, never the write.
    """
    try:
        from . import capture_sweep

        return capture_sweep.entity_candidate(
            vault_root,
            page_state=state,
            corpus=corpus,
            previous_page_state=previous_state,
        )
    except Exception:  # noqa: BLE001 — a candidate advisory never breaks a commit
        log.debug("entity-candidate advisory failed (non-fatal)", exc_info=True)
        return None


@call_spans.timed("post_commit.undeclared_referents")
def _undeclared_referents_block(
    vault_root: Path,
    state: Any,
    corpus: semantic_contract.SemanticCorpusContext | None,
    *,
    previous_state: Any = None,
    candidate: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """The `undeclared_referents` advisory this write may carry.

    Shares `_entity_candidate_block`'s placement, cost profile and fail-open guard: it reads
    the page state and corpus the preflight built and the review-state file, never the vault.
    `previous_state` is the page's pre-write state (the predecessor's, for a successor page)
    or `None`; `candidate` is the `entity_candidate` block of the same response, whose names
    this block omits.

    A fault here costs the caller a prompt, never the write.
    """
    try:
        from . import capture_sweep

        return capture_sweep.undeclared_referents(
            vault_root,
            page_state=state,
            corpus=corpus,
            previous_page_state=previous_state,
            candidate=candidate,
        )
    except Exception:  # noqa: BLE001 — a referent prompt never breaks a commit
        log.debug("undeclared-referents advisory failed (non-fatal)", exc_info=True)
        return None


def _relation_advisory_context(vault_root: Path, state: Any) -> dict[str, Any]:
    """What the mutation terminal needs to build a write's `relation_advisory`."""
    return {
        "vault": str(Path(vault_root)),
        "registry_hash": state.relation_registry_hash,
    }


def _predecessor_state(corpus: Any, predecessor_path: str | None) -> Any:
    """The predecessor page's state in the preflight corpus, or None when there is no predecessor."""
    pages = getattr(corpus, "pages", None)
    return pages.get(predecessor_path) if predecessor_path and pages else None


def _page_reference(state: Any) -> str | None:
    """The canonical `exomem://memory/<id>` reference for a committed page state.

    None when the page carries no stable identity: the dedupe list is a
    convenience for the agent, and a path is not a reference.
    """
    try:
        if getattr(state, "identity_kind", None) != "exomem_id":
            return None
        from . import memory_refs

        return memory_refs.memory_ref(state.identity)
    except Exception:  # noqa: BLE001
        return None


@dataclass
class _PageAdvice:
    """One committed page's advice, run by the request worker of a store-mode save (`write_advice`).

    The steps of the inline advice in `commit_existing` and `_creation_post_commit`, in the same
    order, split where the served snapshot opens. ``previous`` is the page before an edit;
    ``referent_previous`` is what the referents compare with (the predecessor's state for a
    successor page). Its due-state deltas went to the projection queue at the commit, and no reply
    carries a page's due block, so it owes none.
    """

    vault_root: Path
    state: Any
    corpus: Any
    record: Callable[[], Any] | None
    previous: Any
    referent_previous: Any
    created: bool
    owes_due: bool = False
    _ledger: Any = None

    def before(self) -> None:
        from . import capture_sweep

        try:
            if self.record is not None:
                self.record()
        finally:
            self._ledger = capture_sweep.note_write(self.vault_root, ref=_page_reference(self.state))

    def inside(self) -> dict[str, Any]:
        from . import capture_sweep

        root, state, corpus = self.vault_root, self.state, self.corpus
        blocks: dict[str, Any] = {
            "structure_suggestion": _structure_suggestion(root, state, created=self.created, previous=self.previous)
        }
        routing, unverified = None, True
        try:
            write_advice.stop_at_deadline()
            routing, unverified = _routing_outcome(
                lambda: _records_routing(root, state, require_visible_claims=True)
            )
            write_advice.stop_at_deadline()
            with call_spans.span("post_commit.capture_sweep"):
                blocks["capture_sweep"] = capture_sweep.advisory(
                    root, self._ledger, page_state=state, corpus=corpus
                )
            write_advice.stop_at_deadline()
            candidate = blocks["entity_candidate"] = _entity_candidate_block(
                root, state, corpus, previous_state=self.previous
            )
            write_advice.stop_at_deadline()
            blocks["undeclared_referents"] = _undeclared_referents_block(
                root, state, corpus, previous_state=self.referent_previous, candidate=candidate
            )
            blocks["capture_scope"] = _capture_scope_block(root, state)
        except write_advice.AdviceSkipped:
            blocks[write_advice.SKIPPED_KEY] = True
        if unverified:
            blocks[write_advice.ROUTING_UNVERIFIED_KEY] = True
        # Last, whatever the time: it can record a question as asked, which a fault in a later step would lose.
        blocks["records_routing"] = _records_routing_for_delivery(root, routing, state=state, created=self.created)
        return blocks

    def due(self) -> dict[str, Any]:
        return {}


@dataclass
class TermsRoutingAdvice:
    """The records routing of a write that names its own terms, as Evidence custody does (`write_advice`)."""

    vault_root: Path
    terms: Sequence[str]
    facets: Mapping[str, Sequence[str]]
    owes_due: bool = False

    def before(self) -> None:
        return None

    def inside(self) -> dict[str, Any]:
        # Its one step only reads, so it may be skipped whole.
        write_advice.stop_at_deadline()
        with call_spans.span("post_commit.records_routing"):
            routing, unverified = _routing_outcome(lambda: _records_routing_from_terms(
                self.vault_root, self.terms, self.facets, require_visible_claims=True,
            ))
        return {
            **({write_advice.ROUTING_UNVERIFIED_KEY: True} if unverified else {}),
            "records_routing": _records_routing_for_delivery(self.vault_root, routing),
        }

    def due(self) -> dict[str, Any]:
        return {}


def commit_existing(
    vault_root: Path,
    *,
    preflight: ExistingPreflight,
    history_reason: str | None = None,
    auxiliary_writes: tuple[vault.PlannedWrite, ...] | list[vault.PlannedWrite] = (),
    derived_auxiliary_writes: tuple[tuple[str, vault.PlannedWrite], ...] = (),
    timings: MutationTimings | None = None,
    status_basis: lifecycle_statuses.Basis | None = None,
) -> ExistingCommit:
    """Commit one preflighted existing-page transition, primary Markdown last.

    `timings` is a pure instrument: pass a `MutationTimings` to collect
    per-stage spans, or omit it and nothing about the behaviour or the
    returned payload changes.
    """
    status_basis = status_basis or lifecycle_statuses.Basis(vault_root)
    with _write_metric("evermatter_write_commit_ms", str(preflight.operation)):
        committed = _commit_existing(
            vault_root,
            preflight=preflight,
            auxiliary_writes=auxiliary_writes,
            derived_auxiliary_writes=derived_auxiliary_writes,
            history_reason=history_reason,
            timings=timings,
            status_basis=status_basis,
        )
    record = None if preflight.committed_replay else functools.partial(
        promotions.record_page_write,
        vault_root, preflight.path,
        before_source=preflight.before_source, after_source=preflight.after_source,
        corpus=preflight.after_corpus,
        transition_id=_existing_transition_id(preflight.transition_token),
    )
    queued = _queue_observation_delta(vault_root, preflight.after)
    if queued and (collector := write_advice.current(vault_root)) is not None:
        # On the S1 arm the page delta goes to the projection queue too. No reply carries its block.
        _due_state_block(vault_root, preflight.path, prior_markdown=preflight.before_source)
        advice = _PageAdvice(
            vault_root, preflight.after, preflight.after_corpus, record=record,
            previous=preflight.before, referent_previous=preflight.before, created=False,
        )
        return replace(
            committed,
            review_fields=preflight.review_fields,
            not_a_skill=_leaves_no_skill(preflight.after),
            relation_advisory_context=_relation_advisory_context(vault_root, preflight.after),
            advice_slot=collector.defer(advice),
        )
    if record is not None:
        record()
    suggestion = _structure_suggestion(
        vault_root, preflight.after, previous=preflight.before
    )
    routing = _records_routing(vault_root, preflight.after)
    if not queued:
        _observation_delta(vault_root, preflight.after, routing)
    delivered_routing = _records_routing_for_delivery(
        vault_root, routing, state=preflight.after, created=False
    )
    due = _due_state_block(vault_root, preflight.path, prior_markdown=preflight.before_source)
    from . import capture_sweep

    with capture_sweep.one_registry_index():
        sweep = _capture_sweep_block(vault_root, preflight.after, preflight.after_corpus)
        candidate = _entity_candidate_block(
            vault_root,
            preflight.after,
            preflight.after_corpus,
            previous_state=preflight.before,
        )
        referents = _undeclared_referents_block(
            vault_root,
            preflight.after,
            preflight.after_corpus,
            previous_state=preflight.before,
            candidate=candidate,
        )
    context = _relation_advisory_context(vault_root, preflight.after)
    return replace(
        committed,
        review_fields=preflight.review_fields,
        not_a_skill=_leaves_no_skill(preflight.after),
        structure_suggestion=suggestion,
        records_routing=delivered_routing,
        due_state=due,
        capture_sweep=sweep,
        entity_candidate=candidate,
        undeclared_referents=referents,
        capture_scope=_capture_scope_block(vault_root, preflight.after),
        relation_advisory_context=context,
    )


def _commit_existing(
    vault_root: Path,
    *,
    preflight: ExistingPreflight,
    history_reason: str | None = None,
    auxiliary_writes: tuple[vault.PlannedWrite, ...] | list[vault.PlannedWrite] = (),
    derived_auxiliary_writes: tuple[tuple[str, vault.PlannedWrite], ...] = (),
    timings: MutationTimings | None = None,
    status_basis: lifecycle_statuses.Basis | None = None,
) -> ExistingCommit:
    status_basis = status_basis or lifecycle_statuses.Basis(vault_root)
    root = Path(vault_root)
    preflight.require_contract()

    try:
        closure_plan = preflight.source_closure_plan or source_closure.prepare_source_closure(
            root,
            preflight.after_source,
            destination=preflight.path,
            prior_markdown=preflight.before_source,
            required=bool(
                preflight.operation == "tier2_overwrite"
                or source_closure.source_claims(preflight.before_source, note_types.Basis(root))
                != source_closure.source_claims(preflight.after_source, note_types.Basis(root))
            ),
        )
        auxiliaries = source_closure.merge_backref_writes(
            auxiliary_writes,
            closure_plan.backref_writes,
        )
        _validate_derived_auxiliaries(auxiliary_writes, derived_auxiliary_writes)
        derived_auxiliaries = (
            *derived_auxiliary_writes,
            *(("source-backref", item) for item in closure_plan.backref_writes),
        )
    except source_closure.SourceClosureViolation as error:
        raise SemanticWriteError(
            error.code,
            error.reason,
            details=error.details,
        ) from error
    with mutation_timing_span(timings, "commit.embedding_prewarm"):
        _prewarm_embeddings()
    from .writer_lease import active_manager, active_mutation_request_id, log_active_mutation_phase

    operation_label = str(preflight.operation)
    from .writer_lease import read_commit_generation

    # A stamp that is already stale is revalidated here, with the boundary free: the walk
    # it may cost then blocks no other writer. The in-boundary check below stays as the
    # fallback for a commit that lands after this point.
    census_token = preflight.census_token
    current_generation = read_commit_generation(root)
    # A missing stamp or generation is structural (a restricted principal, an unreadable
    # generation): an early run could not produce a stamp the boundary accepts, so it
    # goes straight to the in-boundary revalidation, as before.
    revalidated_early = (
        census_token is not None
        and current_generation is not None
        and current_generation != census_token[1]
    )
    if revalidated_early:
        log_active_mutation_phase("semantic_revalidate_before_boundary")
        if timings is not None:
            timings.annotate(
                "commit.revalidate",
                before_boundary=True,
                captured_generation=census_token[1],
                current_generation=current_generation,
            )
        with (
            _write_metric("evermatter_write_revalidate_ms", operation_label),
            mutation_timing_span(timings, "commit.revalidate"),
        ):
            preflight = _revalidate_existing_preflight(
                root, preflight, status_basis=status_basis, timings=timings
            )
        preflight.require_contract()
    with _timed_boundary(
        timings,
        active_manager().mutation_guard(
            root,
            request_id=active_mutation_request_id(),
            operation=f"semantic_existing_{preflight.operation}_commit",
            holder_kind="command",
        ),
        operation=operation_label,
    ):
        # A current validity stamp (commit-generation unchanged + sidecar
        # census unchanged — no corpus walk) means no governed writer
        # committed since preflight, so it is still current — commit as
        # today. Otherwise re-run preflight_existing warm, surfacing
        # STALE_SEMANTIC_WRITE/SEMANTIC_CONTRACT_BLOCKED exactly as the
        # existing cross-invocation replay path already does.
        if not preflight.manifest_install_required:
            activation_manifest.ensure_manifest(root, commit_point=False)
        with mutation_timing_span(timings, "commit.stamp_check"):
            stamp_current = semantic_contract.validity_stamp_current(
                root,
                preflight.census_token,
                commit_generation=read_commit_generation(root),
            )
        if not stamp_current:
            log_active_mutation_phase("semantic_revalidate_start")
            if timings is not None:
                timings.annotate(
                    "commit.revalidate",
                    before_boundary=False,
                    captured_generation=(
                        None if preflight.census_token is None else preflight.census_token[1]
                    ),
                    current_generation=read_commit_generation(root),
                )
            with (
                _write_metric("evermatter_write_revalidate_ms", operation_label),
                mutation_timing_span(timings, "commit.revalidate"),
            ):
                preflight = _revalidate_existing_preflight(
                    root, preflight, status_basis=status_basis, timings=timings
                )
            preflight.require_contract()
        elif timings is not None and not revalidated_early:
            timings.skipped("commit.revalidate")

        try:
            source_closure.enforce_source_closure(
                root,
                preflight.after_source,
                destination=preflight.path,
                prior_markdown=preflight.before_source,
                prepared=closure_plan,
            )
        except source_closure.SourceClosureViolation as error:
            raise SemanticWriteError(
                error.code,
                error.reason,
                details=error.details,
            ) from error

        result = preflight.contract_result
        if preflight.manifest_install_required:
            with mutation_timing_span(timings, "commit.manifest"):
                winner = activation_manifest.ensure_manifest(
                    root, census=preflight.activation_census, commit_point=False
                )
                result, _ = _reevaluate_existing(
                    preflight, manifest=winner, status_basis=status_basis
                )
                if result.should_block:
                    raise _contract_blocked(
                        result, "semantic contract blocked against the activation boundary winner"
                    )

        if preflight.resolver_freshness is not None:
            prime = functools.partial(
                find_module.prime_resolver_from_entries,
                root,
                preflight.before_corpus.resolver_entries,
                expected_freshness=preflight.resolver_freshness,
            )
            if (collector := write_advice.current(root)) is not None:
                # A store-mode save warms the cache on its request worker after the commit. The
                # expected freshness keeps the warm from installing entries that the commit moved.
                collector.steps.append(prime)
            else:
                with mutation_timing_span(timings, "commit.resolver_prime"):
                    try:
                        prime()
                    except Exception:  # noqa: BLE001 — rebuildable graph cache never blocks commit
                        pass

        index_reports: list[Any] = []
        try:
            with _timed_acquire(
                timings,
                "commit.creation_lock",
                vault.vault_creation_lock(root, "semantic-creation"),
            ):
                log_active_mutation_phase("semantic_locked_commit_start")
                with mutation_timing_span(timings, "commit.locked_commit"):
                    committed = _commit_existing_locked(
                        root,
                        preflight=preflight,
                        history_reason=history_reason,
                        auxiliaries=auxiliaries,
                        derived_auxiliaries=derived_auxiliaries,
                        result=result,
                        index_reports=index_reports,
                        source_guards=closure_plan.required_guards,
                        closure_plan=closure_plan,
                    )
            # The fan-out ran as the creation lock was released.
            if committed.index_report is None and index_reports:
                committed = replace(committed, index_report=index_reports[0])
            return committed
        except vault.PathGuardError as error:
            if error.code == "PATH_VARIANT_EXISTS":
                raise SemanticWriteError(error.code, error.reason) from error
            # A caller-captured auxiliary guard (log/index) lost a race the
            # wide boundary used to prevent. The batch aborted atomically —
            # nothing was written — so surface the documented retryable
            # staleness instead of a raw internal error.
            raise SemanticWriteError(
                "STALE_SEMANTIC_WRITE",
                "a concurrent write updated a shared auxiliary during commit; retry the operation",
            ) from error
        except vault.VaultLockTimeout as error:
            raise SemanticWriteError(
                "SEMANTIC_CREATION_LOCK_TIMEOUT",
                "timed out acquiring semantic creation lock",
            ) from error
        except vault.VaultLockError as error:
            raise SemanticWriteError(error.code, error.reason) from error


def _move_state_map(
    root: Path,
    *,
    before_corpus: semantic_contract.SemanticCorpusContext,
    old_path: str | None,
    new_path: str | None,
    source: str | None,
    moved_source: str | None,
    rewrites: tuple[vault.PlannedWrite, ...],
    registry: relation_registry.RelationRegistry,
    language: semantic_language_registry.SemanticLanguageRegistry,
    status_basis: lifecycle_statuses.Basis | None = None,
) -> tuple[
    semantic_contract.SemanticCorpusContext,
    dict[str, semantic_contract.SemanticPageState],
]:
    """The corpus after a move and its rewrites, with each page they change.

    Without a moved page (`old_path` None), the rewrites alone: a relocation step that
    rewrites links after its moves committed.
    """
    pages: dict[str, str | None] = {}
    if old_path is not None and new_path is not None and moved_source is not None:
        pages[old_path] = None
        pages[new_path] = moved_source
    for write in rewrites:
        try:
            rel = write.path.relative_to(root).as_posix()
        except ValueError as error:
            raise SemanticWriteError(
                "LIFECYCLE_TRANSITION_MISMATCH",
                "move rewrite is outside the vault",
            ) from error
        pages[rel] = str(write.content)
    return _corpus_with_pages(
        root, before_corpus, pages, registry=registry, language=language, status_basis=status_basis
    )


def _corpus_with_pages(
    root: Path,
    corpus: semantic_contract.SemanticCorpusContext,
    pages: Mapping[str, str | None],
    *,
    registry: relation_registry.RelationRegistry,
    language: semantic_language_registry.SemanticLanguageRegistry,
    status_basis: lifecycle_statuses.Basis | None = None,
) -> tuple[
    semantic_contract.SemanticCorpusContext,
    dict[str, semantic_contract.SemanticPageState],
]:
    """`corpus` once each page in `pages` holds its text, or is gone where it is None, with each
    page that holds text.

    A link that names a path some page left resolves by the lineage these pages hold, before the
    index has refreshed: the claims are the index's with these pages applied.

    `corpus` is patched by these pages, so a move step re-derives only the links they reach, not
    every relation in the vault (`SemanticCorpusContext.with_pages`).
    """
    status_basis = status_basis or lifecycle_statuses.Basis(root)
    delta: dict[str, semantic_contract.SemanticPageState | None] = {}
    changed: dict[str, semantic_contract.SemanticPageState] = {}
    for rel, text in pages.items():
        if text is None:
            delta[rel] = None
            continue
        delta[rel] = changed[rel] = semantic_contract.build_page_state(
            root,
            rel,
            text,
            relation_registry=registry,
            language_registry=language,
            status_basis=status_basis,
        )
    claims = prior_claims.current(root).with_pages(
        {rel: None if text is None else text.encode("utf-8") for rel, text in pages.items()}
    )
    return corpus.with_pages(delta, prior_claims=claims), changed


def _move_dependency_signature(
    corpus: semantic_contract.SemanticCorpusContext,
    path: str,
    *,
    visible: Callable[[str], bool] | None = None,
    view: Mapping[str, Sequence[semantic_contract.RelationFact]] | None = None,
) -> tuple[Any, ...]:
    """What a page's standing in a move depends on.

    For a mover other than the owner (`visible` is its view), the facts it may
    judge (see `writer_view_relations`): a page whose standing changes only
    through a relation a withheld page authors does not enter the move's
    closure, so it is neither judged nor reported for that mover.
    """
    state = corpus.pages[path]
    outbound, inbound, _visible = semantic_contract.writer_view_relations(
        state, corpus, visible=visible, view=view
    )

    def fact_signature(fact: semantic_contract.RelationFact) -> tuple[Any, ...]:
        try:
            qualification = semantic_contract.qualify_relation(
                fact, registry=corpus.registry, corpus=corpus
            )
            outcome: tuple[Any, ...] = (qualification.qualifies, qualification.reasons)
        except lifecycle_statuses.ClassificationUnavailable:
            # Unknown alike before and after; the fact's own fields still show a change.
            outcome = ("status_unavailable",)
        return (
            fact.identity,
            fact.logical_source_path,
            fact.logical_target_path,
            fact.resolved_target_path,
            fact.target_status,
            fact.canonical_relation,
            fact.registry_status,
            fact.target_page_type,
            *outcome,
        )

    return (
        state.identity_kind,
        state.identity,
        state.status,
        state.page_type,
        state.projects,
        tuple(fact_signature(fact) for fact in outbound),
        tuple(fact_signature(fact) for fact in inbound),
    )


def _review_carry_signature(
    corpus: semantic_contract.SemanticCorpusContext,
    path: str,
) -> tuple[Any, ...]:
    state = corpus.pages[path]
    # For a writer other than the owner, the facts it may judge (see
    # `writer_view_relations`): a relation a withheld page authors does not
    # decide whether a review carries.
    outbound, inbound, _visible = semantic_contract.writer_view_relations(state, corpus)

    def target_identity(fact: semantic_contract.RelationFact) -> tuple[str, str] | None:
        resolved = (fact.resolved_target_path or "").split("#", 1)[0]
        target = corpus.pages.get(resolved)
        if target is None:
            return None
        return target.identity_kind, target.identity

    def facts(direction: str) -> tuple[tuple[Any, ...], ...]:
        values = outbound if direction == "outbound" else inbound
        result: list[tuple[Any, ...]] = []
        for fact in values:
            qualification = semantic_contract.qualify_relation(
                fact, registry=corpus.registry, corpus=corpus
            )
            result.append(
                (
                    direction,
                    fact.canonical_relation,
                    fact.family,
                    fact.registry_status,
                    fact.origin,
                    fact.authored_line,
                    fact.authored_anchor,
                    fact.source_kind,
                    fact.target_page_type,
                    fact.target_status,
                    target_identity(fact),
                    qualification.qualifies,
                    qualification.reasons,
                )
            )
        return tuple(sorted(result, key=repr))

    return (
        state.identity_kind,
        state.identity,
        state.page_type,
        state.projects,
        state.status,
        state.title,
        tuple((unit.kind, unit.resolved_categories) for unit in state.document.units),
        facts("outbound"),
        facts("inbound"),
    )


def _move_evaluation_pairs(
    *,
    old_path: str | None,
    new_path: str | None,
    changed: dict[str, semantic_contract.SemanticPageState],
    before_corpus: semantic_contract.SemanticCorpusContext,
    after_corpus: semantic_contract.SemanticCorpusContext,
) -> tuple[tuple[str, str], ...]:
    """Return the pages that a move, or rewrites alone, affect, each with its path before."""
    pairs: dict[str, str] = (
        {new_path: old_path} if new_path is not None and old_path is not None else {}
    )
    for path in changed:
        if path != new_path:
            pairs[path] = path

    # A signature already includes authored resolution, identity/status, inbound/outbound
    # qualifying sets, and registry disposition inputs. It reads the two corpora alone and
    # nothing that this function found, so one pass over the pages finds every dependent.
    # A mover other than the owner is judged over its view, decided and derived once.
    visible = vault.writer_link_visibility(after_corpus.vault_root)
    before_view = semantic_contract.relations_in_view(before_corpus, visible)
    after_view = semantic_contract.relations_in_view(after_corpus, visible)
    candidates = after_corpus.eligible_compiled_paths | after_corpus.status_unavailable_paths
    for path in sorted(candidates):
        if path in pairs or path not in before_corpus.pages:
            continue
        if _move_dependency_signature(
            before_corpus, path, visible=visible, view=before_view
        ) != _move_dependency_signature(
            after_corpus, path, visible=visible, view=after_view
        ):
            # A dependent whose standing changes needs its own class to be judged.
            semantic_contract.require_page_status(after_corpus.pages[path])
            pairs[path] = path
    return tuple((pairs[path], path) for path in sorted(pairs))


def _corpus_before_rename(
    root: Path,
    disk: semantic_contract.SemanticCorpusContext,
    *,
    old_path: str,
    new_path: str,
    source: str,
    registry: relation_registry.RelationRegistry,
    language: semantic_language_registry.SemanticLanguageRegistry,
    status_basis: lifecycle_statuses.Basis,
) -> semantic_contract.SemanticCorpusContext:
    """The corpus as it stood before a rename that already ran: the page back at `old_path`."""
    held = disk.pages.get(new_path)
    if held is None or held.source_hash != vault.content_hash(source):
        raise SemanticWriteError(
            "STALE_SEMANTIC_WRITE", "the renamed page changed before its move was adopted"
        )
    restored = semantic_contract.build_page_state(
        root,
        old_path,
        source,
        relation_registry=registry,
        language_registry=language,
        status_basis=status_basis,
    )
    pages = {path: state for path, state in disk.pages.items() if path != new_path}
    pages[old_path] = restored
    identity_census = semantic_contract.StableIdentityCensus(
        tuple(entry for entry in disk.identity_census.entries if entry.path != new_path),
        disk.identity_census.reference_only_entries,
    ).with_page(restored, casefold_paths=vault.vault_casefolds(root))
    return semantic_contract.SemanticCorpusContext.from_states(
        root,
        pages.values(),
        registry=registry,
        identity_census=identity_census,
        prior_claims=disk.prior_claims,
    )


def _grandfathered(
    root: Path,
    page: semantic_contract.SemanticPageState,
    *,
    text: str | None,
    manifest: activation_manifest.ActivationManifest | None,
    census: activation_manifest.ActivationCensus | None,
    identity_census: semantic_contract.StableIdentityCensus,
    status_basis: lifecycle_statuses.Basis,
) -> bool:
    """Whether `page` belongs to the activation baseline, through the moves its lineage records.

    A page whose id the manifest holds is matched by that id wherever it lives. Any other page,
    including one that the id backfill stamped after activation, is matched by its path and
    bytes, and a governed move changes both: it leaves the path and appends the lineage entry
    that names it. Removing that entry gives back the bytes the move found
    (`page_lineage.remove_latest`), so the page still matches the entry its old path holds.
    `text` is the page's logical text when the caller has it; otherwise it is read only for an
    unmatched page that records a move and has no entry by id.

    The old path's baseline passes only to the page that alone left it. A copy that stands
    beside its original, or one of two copies of a moved page, inherits nothing: no page may
    stand at the old path, and the path's prior claims must name this page only, the rule by
    which a link to that path resolves (`prior_claims`). Every caller judges the vault's
    current state, so the index's current claims are the ones it holds.
    """
    exomem_id = page.identity if page.identity_kind == "exomem_id" else None

    def held(path: str, source_hash: str) -> bool:
        return activation_manifest.is_grandfathered(
            root,
            path,
            source_hash=source_hash,
            exomem_id=exomem_id,
            manifest=manifest,
            census=census,
            identity_census=identity_census,
            eligible_compiled=page.eligible_compiled,
            status_basis=status_basis,
        )

    if held(page.path, page.baseline_hash):
        return True
    # The frozen frontmatter holds tuples, which `page_lineage.entries` refuses, so the
    # entries are parsed from the text below.
    records_lineage = any(page.frontmatter.get(name) for name in page_lineage.FIELDS)
    if (
        manifest is None or not page.eligible_compiled or not records_lineage
        # An entry that holds the page's id matches it wherever it lives, and `held` decided.
        # A page stamped after activation has no such entry, so its path baseline travels
        # through the lineage like an unstamped page's.
        or activation_manifest.stable_entry(manifest, exomem_id) is not None
    ):
        return False
    if text is None:
        try:
            raw, _guard = vault.read_guarded_text(root, root / page.path)
        except (OSError, UnicodeDecodeError, vault.PathGuardError):
            return False
        text = vault.markdown_lf(raw)
    if vault.content_hash(text) != page.source_hash:
        return False
    for entry in reversed(page_lineage.entries(page_lineage.read_front(text)[0])):
        prior = page_lineage.entry_path(entry)
        if prior is None:
            return False
        try:
            text = page_lineage.remove_latest(text, prior)
        except page_lineage.LineageError:
            return False
        if held(prior, activation_manifest.baseline_hash(text)):
            if vault.served_page_bytes(root, prior) is not None:
                return False
            claimants = prior_claims.current(root).claimants(prior.removesuffix(".md"))
            return claimants == (page.path,)
    return False


def _renewed_decision(
    root: Path,
    identity: str,
    result: semantic_contract.SemanticContractResult,
    *,
    admission: Callable[[str], bool] | None = None,
) -> relation_review.LifecycleDecision | None:
    """The lifecycle decision that a write keeps in force on the page it judged, else None.

    A decision that lives in the creation receipt needs no pointer, so it reads as None too.
    """
    disposition = result.relation_disposition
    if disposition is None or not disposition.review_renewed:
        return None
    return relation_review.load_lifecycle_decision_at(
        root, identity, disposition.review_reference, admission=admission
    )


def _evaluate_relocation(
    root: Path,
    *,
    pairs: tuple[tuple[str, str], ...],
    moved_path: str | None,
    pure_path_rewrites: set[str],
    before_corpus: semantic_contract.SemanticCorpusContext,
    after_corpus: semantic_contract.SemanticCorpusContext,
    loaded_contracts: tuple[memory_schema.LoadedMemoryContract, ...],
    language: semantic_language_registry.SemanticLanguageRegistry,
) -> list[MovePageEvaluation]:
    """Judge each page a relocation changes, as `move`: the moved page as the move's own write,
    every other page as a read whose links the relocation rewrites.

    A page that keeps a reviewed-none decision in force records which decision it was
    (`carried_from`), as an edit does, so that the page's next write finds it again: the
    relocation changes the page's bytes, and with them the fingerprint the decision binds.
    """
    evaluations: list[MovePageEvaluation] = []
    for before_path, after_path in pairs:
        before = before_corpus.pages[before_path]
        after = after_corpus.pages[after_path]
        if before_path != moved_path:
            # The move only rewrites links in this page, so it is judged as a read.
            before = semantic_contract.read_side(before)
            after = semantic_contract.read_side(after)
        before_contracts = memory_schema.resolve_contracts(
            loaded_contracts,
            projects=before.projects,
            page_type=before.page_type,
            language_registry=language,
        )
        after_contracts = memory_schema.resolve_contracts(
            loaded_contracts,
            projects=after.projects,
            page_type=after.page_type,
            language_registry=language,
        )
        applicability = _existing_applicability(before, after)
        before_review = None
        after_review = None
        requested_decision: relation_review.LifecycleDecision | None = None
        carried_from: relation_review.LifecycleDecision | None = None
        if applicability == "full":
            try:
                before_review = relation_review.load_relation_review(
                    root, before, corpus=before_corpus
                )
                after_review = relation_review.load_relation_review(
                    root, after, corpus=after_corpus
                )
            except relation_review.RelationReviewError as error:
                raise SemanticWriteError(error.code, error.reason) from error
            can_carry = bool(
                before_path == after_path
                and after_path in pure_path_rewrites
                and before_review is not None
                and before_review.kind == "reviewed_none"
                and before.identity_kind == "exomem_id"
                and before.review_fingerprint is not None
                and after.identity_kind == "exomem_id"
                and after.identity == before.identity
                and after.review_fingerprint is not None
                and _review_carry_signature(before_corpus, before_path)
                == _review_carry_signature(after_corpus, after_path)
            )
            if can_carry and (
                after_review is None
                or not semantic_contract.is_relation_review_current(
                    after_review, after, after_corpus
                )
            ):
                try:
                    carried_from = relation_review.load_lifecycle_decision(
                        root, before.identity, before.review_fingerprint
                    )
                    if carried_from is None or carried_from.reference != before_review.reference:
                        carried_from = None
                    else:
                        requested_decision = relation_review.build_lifecycle_decision(
                            page_identity=after.identity,
                            after_fingerprint=after.review_fingerprint,
                            reason=carried_from.reason,
                        )
                        after_review = semantic_contract.RelationReviewState(
                            "reviewed_none",
                            requested_decision.page_identity,
                            requested_decision.after_fingerprint,
                            reason=requested_decision.reason,
                            reference=requested_decision.reference,
                        )
                except relation_review.RelationReviewError as error:
                    raise SemanticWriteError(error.code, error.reason) from error
        result = semantic_contract.evaluate(
            before=before,
            after=after,
            operation="move",
            mode="precommit",
            before_contracts=before_contracts,
            after_contracts=after_contracts,
            before_corpus=before_corpus,
            after_corpus=after_corpus,
            before_review=before_review,
            after_review=after_review,
            # A relocation changes paths and link spellings, not what a page says: each page,
            # moved or rewritten, grandfathered or not, is refused only for the error keys the
            # relocation adds.
            non_worsening=True,
            include_relation_disposition=applicability == "full",
            language_registry=language,
        )
        if carried_from is None and applicability == "full":
            try:
                carried_from = _renewed_decision(root, after.identity, result)
            except relation_review.RelationReviewError as error:
                raise SemanticWriteError(error.code, error.reason) from error
        token = _existing_transition_token(
            operation="move",
            path=before.path,
            before_hash=before.source_hash,
            after_hash=after.source_hash,
        )
        evaluations.append(
            MovePageEvaluation(
                before,
                after,
                before_contracts,
                after_contracts,
                before_review,
                after_review,
                token,
                result,
                requested_decision,
                carried_from,
            )
        )
    return evaluations


def _bound_rewrite_sources(
    root: Path,
    before_corpus: semantic_contract.SemanticCorpusContext,
    rewrites: tuple[vault.PlannedWrite, ...],
) -> dict[str, str]:
    """Each rewritten page's before source, which must be the bytes its write binds."""
    sources: dict[str, str] = {}
    for write in rewrites:
        rel = write.path.relative_to(root).as_posix()
        before_rewrite = before_corpus.pages.get(rel)
        try:
            # A stored page is read from the store; its file may trail it.
            before_bytes = (
                read.owned_bytes(root, rel) if read.serves(root, rel) else write.path.read_bytes()
            )
            if before_bytes is None:
                raise FileNotFoundError(rel)
            before_source = before_bytes.decode("utf-8")
        except (OSError, UnicodeDecodeError) as error:
            raise SemanticWriteError(
                "STALE_SEMANTIC_WRITE",
                "inbound page changed during semantic move preflight",
            ) from error
        if (
            before_rewrite is None
            or write.guard is None
            or before_rewrite.source_hash != vault.content_hash(before_source)
            or write.guard.expected_content_hash != vault.content_hash(before_source)
        ):
            raise SemanticWriteError(
                "STALE_SEMANTIC_WRITE",
                "inbound page changed during semantic move preflight",
            )
        sources[rel] = before_source
    return sources


def preflight_move(
    vault_root: Path,
    *,
    old_path: str,
    new_path: str,
    source: str,
    moved_source: str,
    source_guard: vault.PathGuard,
    destination_guard: vault.PathGuard,
    rewrites: tuple[vault.PlannedWrite, ...] | list[vault.PlannedWrite] = (),
    content_transform: Callable[[str], str] | None = None,
    status_basis: lifecycle_statuses.Basis | None = None,
    adopt: bool = False,
    spellings: Collection[str] = (),
) -> MovePreflight:
    """Evaluate a move and all exact inbound rewrites against one final corpus.

    `adopt` evaluates a move whose rename already ran (curation adopts an interrupted move):
    `source_guard` binds the new path holding `source` and `destination_guard` the old path's
    absence, so `commit_move` rechecks the rename-after state. The before corpus is the vault
    with the page put back at its old path.

    `content_transform` lets a caller declare a content change the move carries —
    today only source reclassification, which rewrites classification frontmatter.
    The binding stays exact rather than becoming permissive: the moved bytes must
    equal the declared derivation, so an arbitrary edit still cannot ride along,
    and a declared transform cannot be silently skipped either.

    `spellings` are those that the caller's own rewrites took (`rewrite_wikilinks_for_move`).
    """
    status_basis = status_basis or lifecycle_statuses.Basis(vault_root)
    root = Path(vault_root)
    rewrite_tuple = tuple(rewrites)
    held_at, absent_at = (new_path, old_path) if adopt else (old_path, new_path)
    if (
        source_guard.target != held_at
        or not source_guard.binds_bytes
        or source_guard.expected_content_hash != vault.content_hash(source)
        or destination_guard.target != absent_at
        or not destination_guard.expects_absence
    ):
        raise SemanticWriteError(
            "LIFECYCLE_TRANSITION_MISMATCH",
            "move guards do not bind the exact source and destination",
        )
    expected_moved_source, _ = rewrite_wikilinks_for_move(source, old_path, new_path, spellings)
    permitted = {source, expected_moved_source}
    if content_transform is not None:
        permitted = {content_transform(candidate) for candidate in permitted}
    if moved_source not in permitted:
        raise SemanticWriteError(
            "LIFECYCLE_TRANSITION_MISMATCH",
            "moved source is not an exact path-only rewrite"
            if content_transform is None
            else "moved source is not the exact declared derivation of the move",
        )
    for write in rewrite_tuple:
        if not (write.guard is not None and write.guard.binds_bytes):
            raise SemanticWriteError(
                "LIFECYCLE_TRANSITION_MISMATCH",
                "move rewrite is not bound to exact source bytes",
            )

    registry = relation_registry.load_registry(root)
    language = semantic_language_registry.load_registry(root)
    loaded_contracts = memory_schema.load_saved_contracts(root)
    corpus_registry, corpus_language = semantic_contract.corpus_registry_overrides(root, registry, language)
    before_corpus = semantic_contract.build_corpus_context(
        root, registry=corpus_registry, language_registry=corpus_language, status_basis=status_basis
    )
    if adopt:
        before_corpus = _corpus_before_rename(
            root, before_corpus, old_path=old_path, new_path=new_path, source=source,
            registry=registry, language=language, status_basis=status_basis,
        )
    before_moved = before_corpus.pages.get(old_path)
    if before_moved is None or before_moved.source_hash != vault.content_hash(source):
        raise SemanticWriteError(
            "STALE_SEMANTIC_WRITE", "move source changed during semantic preflight"
        )
    pure_path_rewrites: set[str] = set()
    for rel, before_source in _bound_rewrite_sources(root, before_corpus, rewrite_tuple).items():
        write = next(item for item in rewrite_tuple if item.path == root / rel)
        expected_source, changed_count = rewrite_wikilinks_for_move(
            before_source, old_path, new_path, spellings
        )
        if changed_count and expected_source == write.content:
            pure_path_rewrites.add(rel)

    after_corpus, changed = _move_state_map(
        root,
        before_corpus=before_corpus,
        old_path=old_path,
        new_path=new_path,
        source=source,
        moved_source=moved_source,
        rewrites=rewrite_tuple,
        registry=registry,
        language=language,
        status_basis=status_basis,
    )
    manifest = activation_manifest.load_manifest(root)
    boundary = activation_manifest.plan_activation_boundary(
        before_corpus.activation_census, manifest=manifest, vault_root=root
    )
    pairs = _move_evaluation_pairs(
        old_path=old_path,
        new_path=new_path,
        changed=changed,
        before_corpus=before_corpus,
        after_corpus=after_corpus,
    )
    evaluations = _evaluate_relocation(
        root,
        pairs=pairs,
        moved_path=old_path,
        pure_path_rewrites=pure_path_rewrites,
        before_corpus=before_corpus,
        after_corpus=after_corpus,
        loaded_contracts=loaded_contracts,
        language=language,
    )
    return MovePreflight(
        old_path,
        new_path,
        source,
        moved_source,
        rewrite_tuple,
        tuple(evaluations),
        before_corpus,
        after_corpus,
        before_corpus.activation_census,
        boundary.manifest,
        boundary.install_required,
        source_guard,
        destination_guard,
    )


def _plan_move_lifecycle(
    root: Path,
    preflight: MovePreflight,
) -> tuple[
    tuple[vault.PlannedWrite, ...],
    tuple[vault.PathGuard | vault.DirectoryCensusGuard, ...],
    tuple[tuple[str, str], ...],
]:
    auxiliaries = list(preflight.rewrites)
    if preflight.moved_source != preflight.source:
        auxiliaries.append(vault.PlannedWrite(root / preflight.new_path, preflight.moved_source))
    return _plan_relocation_lifecycle(
        root,
        preflight.evaluations,
        preflight.after_corpus,
        relation_review.lifecycle_auxiliary_hash(auxiliaries, root),
    )


def _carry_lifecycle(
    root: Path,
    *,
    operation: str,
    identity: str,
    before: relation_review.LifecyclePrimaryBinding,
    after: relation_review.LifecyclePrimaryBinding,
    token: str,
    decision: relation_review.LifecycleDecision | None,
    carried_from: relation_review.LifecycleDecision | None,
    auxiliary_hash: str,
    admission: Callable[[str], bool] | None = None,
) -> relation_review.LifecycleTransitionPlan:
    """Plan the lifecycle record that binds a page's next bytes, for a write that moves it on.

    A pending record for the page refuses. A stale record on a live page is replaced by this transition.
    """
    try:
        prepared = relation_review.build_lifecycle_prepared_transition(
            transition_id=_existing_transition_id(token),
            operation=operation,
            page_identity=identity,
            before_path=before.path,
            before_source_hash=before.source_hash,
            after_path=after.path,
            after_source_hash=after.source_hash,
            after_fingerprint=after.review_fingerprint,
            decision=decision,
            transition_token=token,
            auxiliary_hash=auxiliary_hash,
            carried_from=carried_from,
        )
        return relation_review.plan_lifecycle_transition(
            root,
            decision=decision,
            prepared=prepared,
            current=before,
            admission=admission,
        )
    except relation_review.RelationReviewError as error:
        raise SemanticWriteError(error.code, error.reason) from error


def _plan_relocation_lifecycle(
    root: Path,
    evaluations: tuple[MovePageEvaluation, ...],
    after_corpus: semantic_contract.SemanticCorpusContext,
    auxiliary_hash: str,
) -> tuple[
    tuple[vault.PlannedWrite, ...],
    tuple[vault.PathGuard | vault.DirectoryCensusGuard, ...],
    tuple[tuple[str, str], ...],
]:
    """Each changed page's next lifecycle record, which the relocation commits with its bytes."""
    writes: list[vault.PlannedWrite] = []
    guards: list[vault.PathGuard | vault.DirectoryCensusGuard] = []
    states: list[tuple[str, str]] = []
    for item in evaluations:
        if (
            item.before.path == item.after.path
            and item.before.source_hash == item.after.source_hash
            and item.before.review_fingerprint == item.after.review_fingerprint
        ):
            continue
        stable_active = bool(
            item.after.eligible_compiled
            and item.after.identity_kind == "exomem_id"
            and item.after.review_fingerprint is not None
            and after_corpus.identity_owners(item.after.identity)
            == (item.after.path,)
        )
        if not stable_active:
            continue
        plan = _carry_lifecycle(
            root,
            operation="move",
            identity=item.after.identity,
            before=relation_review.LifecyclePrimaryBinding(
                item.before.path, item.before.source_hash, item.before.review_fingerprint,
            ),
            after=relation_review.LifecyclePrimaryBinding(
                item.after.path, item.after.source_hash, item.after.review_fingerprint,
            ),
            token=item.transition_token,
            decision=item.requested_decision,
            carried_from=item.carried_from,
            auxiliary_hash=auxiliary_hash,
        )
        writes.extend(plan.writes)
        guards.extend(plan.required_guards)
        states.append((item.after.identity, plan.state))
    return tuple(writes), tuple(guards), tuple(states)


def refuse_blocked_move(preflight: MovePreflight) -> None:
    """Refuse a move whose contract blocks, as its commit does."""
    _refuse_blocked_evaluations(preflight.blocking_evaluations)


def _refuse_blocked_evaluations(evaluations: Sequence[MovePageEvaluation]) -> None:
    if any(item.contract_result.should_block for item in evaluations):
        raise SemanticWriteError(
            "SEMANTIC_CONTRACT_BLOCKED",
            _blocking_reason_for_evaluations(evaluations),
            tuple(
                finding
                for item in evaluations
                for finding in item.contract_result.blocking_findings
            ),
        )


class ProjectedMoves:
    """Judges a plan's inverse moves against the vault as the plan's earlier steps leave it.

    An undo's inverse move runs after its link restore, so a page that linked the moved page
    names its old path again by then; judged against the vault as it is, that link names the
    path the inverse move vacates and seems lost. One instance serves one plan's preparation:
    it reads the corpus, registries, contracts and activation boundary once, and patches its
    projected corpus by the pages that changed since its last judgement, never the whole plan
    again per step.
    """

    def __init__(self, vault_root: Path) -> None:
        root = Path(vault_root)
        self._root = root
        self._status_basis = lifecycle_statuses.Basis(root)
        self._registry = relation_registry.load_registry(root)
        self._language = semantic_language_registry.load_registry(root)
        corpus_registry, corpus_language = semantic_contract.corpus_registry_overrides(
            root, self._registry, self._language
        )
        self._disk = semantic_contract.build_corpus_context(
            root,
            registry=corpus_registry,
            language_registry=corpus_language,
            status_basis=self._status_basis,
        )
        self._disk_claims = prior_claims.current(root)
        self._contracts = memory_schema.load_saved_contracts(root)
        # The corpus last judged, its claims, and the text of each page it holds apart from the
        # vault's.
        self._corpus = self._disk
        self._claims = self._disk_claims
        self._texts: dict[str, str | None] = {}

    def refuse_blocked(
        self,
        *,
        old_path: str,
        new_path: str,
        source: str,
        moved_source: str,
        projection: Mapping[str, str | None],
    ) -> list[MovePageEvaluation]:
        """Judge, and refuse the move of `old_path` at `source` to `new_path` at `moved_source` when its
        contract blocks once the earlier steps have run.

        `projection` maps each page those steps leave to its text, or to None where they
        remove it.
        """
        before_corpus, _held = self._at({**projection, old_path: source})
        after_corpus, held = self._at({**projection, old_path: None, new_path: moved_source})
        evaluations = _evaluate_relocation(
            self._root,
            pairs=_move_evaluation_pairs(
                old_path=old_path,
                new_path=new_path,
                changed={new_path: held[new_path]},
                before_corpus=before_corpus,
                after_corpus=after_corpus,
            ),
            moved_path=old_path,
            pure_path_rewrites=set(),
            before_corpus=before_corpus,
            after_corpus=after_corpus,
            loaded_contracts=self._contracts,
            language=self._language,
        )
        _refuse_blocked_evaluations(evaluations)
        return evaluations

    def _at(
        self, pages: Mapping[str, str | None]
    ) -> tuple[
        semantic_contract.SemanticCorpusContext,
        dict[str, semantic_contract.SemanticPageState],
    ]:
        """The corpus once each page in `pages` holds its text, or is gone where it is None, and
        the state of each page that holds text."""
        if not self._texts.keys() <= pages.keys():
            # A page the plan no longer changes is the vault's again, census entry and all.
            self._corpus, self._claims, self._texts = self._disk, self._disk_claims, {}
        changed: dict[str, semantic_contract.SemanticPageState | None] = {}
        held: dict[str, semantic_contract.SemanticPageState] = {}
        for rel, text in pages.items():
            if rel in self._texts and self._texts[rel] == text:
                if text is not None:
                    held[rel] = self._corpus.pages[rel]
                continue
            current = None if rel in self._texts else self._disk.pages.get(rel)
            if text is None:
                changed[rel] = None
            elif current is not None and current.source_hash == vault.content_hash(text):
                held[rel] = current
                changed[rel] = current
            else:
                held[rel] = changed[rel] = semantic_contract.build_page_state(
                    self._root,
                    rel,
                    text,
                    relation_registry=self._registry,
                    language_registry=self._language,
                    status_basis=self._status_basis,
                )
        self._claims = self._claims.with_pages({
            rel: None if pages[rel] is None else str(pages[rel]).encode("utf-8") for rel in changed
        })
        self._corpus = self._corpus.with_pages(changed, prior_claims=self._claims)
        self._texts = dict(pages)
        return self._corpus, held


def commit_move(
    vault_root: Path,
    *,
    preflight: MovePreflight,
    mutate: MoveMutation,
) -> MoveCommit:
    """Commit a preflighted move while holding the shared semantic namespace."""
    root = Path(vault_root)
    refuse_blocked_move(preflight)
    if not preflight.manifest_install_required:
        activation_manifest.ensure_manifest(root, commit_point=False)
    if preflight.manifest_install_required:
        winner = activation_manifest.ensure_manifest(
            root, census=preflight.activation_census, commit_point=False
        )
        if winner != preflight.prospective_manifest:
            raise SemanticWriteError(
                "SEMANTIC_CONTRACT_BLOCKED",
                "semantic move must be retried against the activation boundary winner",
            )
    try:
        with vault.vault_creation_lock(root, "semantic-creation"):
            preflight.source_guard.recheck(root)
            destination_guard = preflight.destination_guard.prepare_and_bind_parents(root)
            preflight.source_guard.recheck(root)
            lifecycle_writes, required_guards, lifecycle_states = _plan_move_lifecycle(
                root, preflight
            )
            mutate(lifecycle_writes, required_guards, destination_guard)
    except vault.VaultLockTimeout as error:
        raise SemanticWriteError(
            "SEMANTIC_CREATION_LOCK_TIMEOUT",
            "timed out acquiring semantic creation lock",
        ) from error
    except vault.VaultLockError as error:
        raise SemanticWriteError(error.code, error.reason) from error
    return MoveCommit(preflight, lifecycle_states)


@dataclass(frozen=True, slots=True)
class RewritePreflight:
    """The judgement of a relocation's in-place link rewrites, made before any write."""

    rewrites: tuple[vault.PlannedWrite, ...]
    evaluations: tuple[MovePageEvaluation, ...]
    after_corpus: semantic_contract.SemanticCorpusContext


def preflight_rewrites(
    vault_root: Path, rewrites: Sequence[vault.PlannedWrite]
) -> RewritePreflight:
    """Judge the in-place rewrites of a relocation whose moves already committed.

    Each write binds its page's exact before bytes, and its caller vouches that the after bytes
    are the relocation's own derivation of them (repoint-links re-derives each from the bytes it
    sealed). Each page is then judged as a move judges its own path-only rewrites, so a
    reviewed-none decision carries while the page's relations stay the same. Pages whose bytes
    do not change keep their records, so only the rewritten pages are judged.
    """
    root = Path(vault_root)
    rewrite_tuple = tuple(rewrites)
    status_basis = lifecycle_statuses.Basis(root)
    registry = relation_registry.load_registry(root)
    language = semantic_language_registry.load_registry(root)
    corpus_registry, corpus_language = semantic_contract.corpus_registry_overrides(root, registry, language)
    before_corpus = semantic_contract.build_corpus_context(
        root, registry=corpus_registry, language_registry=corpus_language, status_basis=status_basis
    )
    vouched = set(_bound_rewrite_sources(root, before_corpus, rewrite_tuple))
    after_corpus, changed = _move_state_map(
        root,
        before_corpus=before_corpus,
        old_path=None,
        new_path=None,
        source=None,
        moved_source=None,
        rewrites=rewrite_tuple,
        registry=registry,
        language=language,
        status_basis=status_basis,
    )
    evaluations = _evaluate_relocation(
        root,
        pairs=tuple((rel, rel) for rel in sorted(changed)),
        moved_path=None,
        pure_path_rewrites=vouched,
        before_corpus=before_corpus,
        after_corpus=after_corpus,
        loaded_contracts=memory_schema.load_saved_contracts(root),
        language=language,
    )
    return RewritePreflight(rewrite_tuple, tuple(evaluations), after_corpus)


def commit_rewrites(
    vault_root: Path,
    *,
    preflight: RewritePreflight,
    mutate: Callable[
        [
            tuple[vault.PlannedWrite, ...],
            tuple[vault.PathGuard | vault.DirectoryCensusGuard, ...],
        ],
        None,
    ],
) -> None:
    """Commit judged rewrites with each page's next lifecycle record, as `commit_move` does.

    `mutate` receives the lifecycle writes and the guards they need, and commits them in the
    same batch as the rewrites, under the shared semantic namespace lock.
    """
    root = Path(vault_root)
    try:
        with vault.vault_creation_lock(root, "semantic-creation"):
            writes, guards, _states = _plan_relocation_lifecycle(
                root,
                preflight.evaluations,
                preflight.after_corpus,
                relation_review.lifecycle_auxiliary_hash(list(preflight.rewrites), root),
            )
            mutate(writes, guards)
    except vault.VaultLockTimeout as error:
        raise SemanticWriteError(
            "SEMANTIC_CREATION_LOCK_TIMEOUT",
            "timed out acquiring semantic creation lock",
        ) from error
    except vault.VaultLockError as error:
        raise SemanticWriteError(error.code, error.reason) from error


def require_lifecycle_settled(vault_root: Path, pages: Mapping[str, str]) -> None:
    """Refuse a relocation, before it writes, that would start on a page whose record it cannot carry.

    `pages` maps each page the relocation writes to its text now. A relocation carries a
    page's lifecycle record forward, which needs the record to bind the page as it stands. A
    pending record is an interrupted write that its own retry finishes first, and a stale one
    is for reconcile to classify, because reconcile holds the trash proof a recovery needs. A
    relocation decides neither, so it names the page and the step that settles it.
    """
    root = Path(vault_root)
    if not pages:
        return
    registry = relation_registry.load_registry(root)
    language = semantic_language_registry.load_registry(root)
    status_basis = lifecycle_statuses.Basis(root)
    for rel in sorted(pages):
        state = semantic_contract.build_page_state(
            root,
            rel,
            pages[rel],
            relation_registry=registry,
            language_registry=language,
            status_basis=status_basis,
        )
        if (
            not state.eligible_compiled
            or state.identity_kind != "exomem_id"
            or state.review_fingerprint is None
        ):
            continue
        try:
            prepared = relation_review.load_lifecycle_prepared(root, state.identity)
            settled = (
                relation_review.lifecycle_prepared_state(
                    prepared,
                    relation_review.LifecyclePrimaryBinding(
                        rel, state.source_hash, state.review_fingerprint
                    ),
                )
                if prepared is not None
                else "committed"
            )
        except relation_review.RelationReviewError as error:
            raise SemanticWriteError(error.code, f"{rel!r}: {error.reason}") from error
        if settled == "pending":
            raise SemanticWriteError(
                "LIFECYCLE_TRANSITION_PENDING",
                f"{rel!r} has an interrupted write: retry that write, then propose again",
            )
        if settled == "stale":
            raise SemanticWriteError(
                "LIFECYCLE_TRANSITION_STALE",
                f"{rel!r} changed outside a governed write after its last lifecycle record: "
                "run maintenance reconcile, then propose again",
            )


def _recheck_lifecycle_admission(
    root: Path,
    admission: PrimaryAdmission,
    paths: Iterable[str],
    guards: Iterable[vault.PathGuard | vault.DirectoryCensusGuard],
) -> None:
    from . import state_paths
    from .governance import policy

    # A stored census binds the policy's admitted names, even if no stored bytes changed.
    with state_paths.outside_resolution_scope(), policy.outside_request_policy_snapshot():
        check_path = admission.prepare()
        if not all(check_path(path) for path in paths):
            raise target_unavailable()
        for guard in guards:
            relation_review._recheck_stored_lifecycle_census(root, guard, check_path)


def plan_anchor_lifecycle(
    vault_root: Path, rel: str, before_text: str, after_text: str, *, primary_guard: vault.PathGuard,
) -> tuple[
    tuple[vault.PlannedWrite, ...],
    tuple[vault.PathGuard | vault.DirectoryCensusGuard, ...],
    Callable[[], None] | None,
]:
    """The lifecycle record that the anchor writer commits with a page's anchored bytes.

    A block anchor changes the page's bytes, and with them the fingerprint that its lifecycle
    record binds; it changes nothing the page says. The record then carries the page's review
    forward as an edit that keeps it does. The decision can outlive its slot. A pending record
    is an interrupted write that its own retry finishes first, and a stale one is
    for reconcile to settle: both refuse here, and the caller leaves the page unanchored.
    """
    from . import memory_refs, vocabulary_auxiliaries

    root = Path(vault_root)
    # A caller's filtered vocabulary does not decide which exact review records bind the page.
    identity = memory_refs.identity_from_markdown(before_text)
    if identity is None:
        return (), (), None
    if identity != memory_refs.identity_from_markdown(after_text):
        raise SemanticWriteError("LIFECYCLE_TRANSITION_MISMATCH", "anchoring changed the page identity")
    before, after = (
        relation_review.LifecyclePrimaryBinding(rel, vault.content_hash(text),
                                                semantic_contract.review_content_fingerprint(identity, text))
        for text in (before_text, after_text)
    )
    admission = vocabulary_auxiliaries.lifecycle_admission(
        root, primary_path=rel, current_source=before_text, proposed_source=after_text,
        primary_guard=primary_guard,
    )
    slot = relation_review.lifecycle_prepared_path(root, identity).relative_to(root).as_posix()
    checked_paths = {slot}

    def require_bindings() -> None:
        _recheck_lifecycle_admission(root, admission, checked_paths, (identity_guard,))

    try:
        prior, slot_guard = relation_review._load_lifecycle_prepared_bound(root, identity, admission=admission)
        if slot_guard is None and prior is None:
            slot_guard = vault.PathGuard.capture(root, slot, leaf_policy="absent")
        carried_from, review_guards = relation_review.bound_decision_for_carry(
            root, identity, before.review_fingerprint, None if prior is None else prior.carried_from,
            admission=admission,
        )
        checked_paths.update(guard.target for guard in review_guards)
        guards = ((slot_guard,) if slot_guard is not None else ()) + review_guards
        if prior is None and carried_from is None:
            _, _, identity_guard = relation_review._inspect_lifecycle_identity(root, identity, admission=admission)
            return (), (*guards, identity_guard), require_bindings
        if prior is not None and prior.decision_reference is not None:
            checked_paths.add(prior.decision_reference)
    except relation_review.RelationReviewError as error:
        raise SemanticWriteError(error.code, error.reason) from error
    plan = _carry_lifecycle(
        root,
        operation="edit",
        identity=identity,
        before=before,
        after=after,
        token=_existing_transition_token(
            operation="edit", path=rel, before_hash=before.source_hash, after_hash=after.source_hash,
        ),
        decision=None,
        carried_from=carried_from,
        auxiliary_hash=relation_review.lifecycle_auxiliary_hash((), root),
        admission=admission,
    )
    identity_guard = next(guard for guard in plan.required_guards if isinstance(guard, vault.DirectoryCensusGuard))
    return plan.writes, (*guards, *plan.required_guards), require_bindings


def _corpus_with_states(
    base: semantic_contract.SemanticCorpusContext,
    states: list[semantic_contract.SemanticPageState],
    *,
    removed_paths: frozenset[str] = frozenset(),
) -> semantic_contract.SemanticCorpusContext:
    """`base` with these pages added or replaced, and `removed_paths` (a recovery's Trash entries) gone.

    It re-derives only what those pages reach, so the cost follows the change and not the vault.
    """
    return base.with_pages(
        {**dict.fromkeys(removed_paths), **{state.path: state for state in states}},
        prior_claims=base.prior_claims,
    )


def preflight_recovery(
    vault_root: Path,
    *,
    entries: tuple[RecoveryEntry, ...] | list[RecoveryEntry],
    destination_root_guard: vault.PathGuard | None = None,
    trash_census_guards: tuple[vault.DirectoryCensusGuard, ...] = (),
    recovery_sidecar_guard: vault.PathGuard | None = None,
    catalog_auxiliary_writes: tuple[vault.PlannedWrite, ...] = (),
    catalog_content_paths: tuple[str, ...] = (),
    catalog_publication_now: int | None = None,
    relation_reviews: Mapping[str, Mapping[str, str]] | None = None,
    status_basis: lifecycle_statuses.Basis | None = None,
) -> RecoveryPreflight:
    """Evaluate exact trashed Markdown bytes at all final restore paths."""
    status_basis = status_basis or lifecycle_statuses.Basis(vault_root)
    root = Path(vault_root)
    review_mapping = relation_reviews or {}
    if not isinstance(review_mapping, Mapping) or len(review_mapping) > _RECOVERY_REVIEW_LIMIT:
        raise SemanticWriteError(
            "INVALID_RELATION_REVIEW",
            "recovery relation reviews must be a bounded identity mapping",
        )
    consumed_reviews: set[str] = set()
    bound_entries = tuple(entries)
    if not bound_entries:
        raise SemanticWriteError(
            "LIFECYCLE_TRANSITION_MISMATCH",
            "recovery semantic preflight requires at least one Markdown entry",
        )
    if len({item.restore_path for item in bound_entries}) != len(bound_entries):
        raise SemanticWriteError(
            "LIFECYCLE_TRANSITION_MISMATCH",
            "recovery contains duplicate restore paths",
        )
    root_destination = destination_root_guard or bound_entries[0].destination_guard
    if not root_destination.expects_absence:
        raise SemanticWriteError(
            "LIFECYCLE_TRANSITION_MISMATCH",
            "recovery root destination guard must bind absence",
        )
    root_prefix = f"{root_destination.target.rstrip('/')}/"
    for item in bound_entries:
        if (
            item.source_guard.target != item.trash_path
            or not item.source_guard.binds_bytes
            or item.source_guard.expected_content_hash != vault.content_hash(item.source)
            or item.destination_guard.target != item.restore_path
            or not item.destination_guard.expects_absence
            or (item.sidecar_guard is not None and not item.sidecar_guard.binds_bytes)
            or (item.sidecar_guard is None) != (item.sidecar_source is None)
            or (
                item.restore_path != root_destination.target
                and not item.restore_path.startswith(root_prefix)
            )
        ):
            raise SemanticWriteError(
                "LIFECYCLE_TRANSITION_MISMATCH",
                "recovery guards do not bind exact trash and destination state",
            )

    registry = relation_registry.load_registry(root)
    language = semantic_language_registry.load_registry(root)
    loaded_contracts = memory_schema.load_saved_contracts(root)
    corpus_registry, corpus_language = semantic_contract.corpus_registry_overrides(root, registry, language)
    before_corpus = semantic_contract.build_corpus_context(
        root, registry=corpus_registry, language_registry=corpus_language, status_basis=status_basis
    )
    prior_states: list[semantic_contract.SemanticPageState] = []
    after_states: list[semantic_contract.SemanticPageState] = []
    for item in bound_entries:
        prior_states.append(
            semantic_contract.build_page_state(
                root,
                item.original_path,
                item.source,
                relation_registry=registry,
                language_registry=language,
                status_basis=status_basis,
            )
        )
        after_states.append(
            semantic_contract.build_page_state(
                root,
                item.restore_path,
                item.source,
                relation_registry=registry,
                language_registry=language,
                status_basis=status_basis,
            )
        )
    prior_corpus = _corpus_with_states(
        before_corpus,
        prior_states,
        removed_paths=frozenset(item.trash_path for item in bound_entries),
    )
    in_place = all(item.original_path == item.restore_path for item in bound_entries)
    after_corpus = prior_corpus if in_place else _corpus_with_states(
        before_corpus,
        after_states,
        removed_paths=frozenset(item.trash_path for item in bound_entries),
    )
    manifest = activation_manifest.load_manifest(root)
    evaluations: list[RecoveryPageEvaluation] = []
    for entry, before, after in zip(bound_entries, prior_states, after_states, strict=True):
        before_contracts = memory_schema.resolve_contracts(
            loaded_contracts,
            projects=before.projects,
            page_type=before.page_type,
            language_registry=language,
        )
        after_contracts = memory_schema.resolve_contracts(
            loaded_contracts,
            projects=after.projects,
            page_type=after.page_type,
            language_registry=language,
        )
        applicability = _existing_applicability(before, after)
        before_review = None
        after_review = None
        if applicability == "full":
            try:
                before_review = relation_review.load_relation_review(
                    root, before, corpus=prior_corpus
                )
                after_review = relation_review.load_relation_review(
                    root, after, corpus=after_corpus
                )
            except relation_review.RelationReviewError as error:
                raise SemanticWriteError(error.code, error.reason) from error
        requested_decision: relation_review.LifecycleDecision | None = None
        requested_review = review_mapping.get(after.identity)
        supplied_token = (
            requested_review.get("transition_token")
            if isinstance(requested_review, Mapping)
            else None
        )
        token = supplied_token or _existing_transition_token(
            operation="recover",
            path=_recovery_token_path(entry.trash_path, entry.restore_path),
            before_hash=before.source_hash,
            after_hash=after.source_hash,
        )
        grandfathered = bool(
            after.identity_kind == "exomem_id"
            and after.eligible_compiled
            and activation_manifest.is_grandfathered(
                root,
                after.path,
                source_hash=after.baseline_hash,
                exomem_id=after.identity,
                manifest=manifest,
                census=after_corpus.activation_census,
                identity_census=after_corpus.identity_census,
                eligible_compiled=after.eligible_compiled,
                status_basis=status_basis,
            )
        )
        baseline_result = semantic_contract.evaluate(
            before=before,
            after=after,
            operation="recover",
            mode="precommit",
            before_contracts=before_contracts,
            after_contracts=after_contracts,
            before_corpus=prior_corpus,
            after_corpus=after_corpus,
            before_review=before_review,
            after_review=after_review,
            grandfathered=grandfathered,
            include_relation_disposition=applicability == "full",
            language_registry=language,
        )
        if requested_review is not None:
            expected_hash = transition_hash(token)
            token_value = _decode_existing_transition_token(token)
            if (
                applicability != "full"
                or after_review is not None
                or not _recovery_result_reviewable(baseline_result)
                or after.identity_kind != "exomem_id"
                or after.review_fingerprint is None
                or after_corpus.identity_owners(after.identity)
                != (after.path,)
                or not isinstance(requested_review, Mapping)
                or set(requested_review) != {"transition_token", "transition_hash", "reason"}
                or token_value["operation"] != "recover"
                or token_value["path"] != _recovery_token_path(entry.trash_path, entry.restore_path)
                or token_value["before_hash"] != before.source_hash
                or token_value["after_hash"] != after.source_hash
                or requested_review.get("transition_hash") != expected_hash
            ):
                raise SemanticWriteError(
                    "LIFECYCLE_TRANSITION_REVIEW_MISMATCH",
                    "recovery review mapping does not match the validated transition",
                )
            try:
                requested_decision = relation_review.build_lifecycle_decision(
                    page_identity=after.identity,
                    after_fingerprint=after.review_fingerprint,
                    reason=requested_review.get("reason", ""),
                )
            except relation_review.RelationReviewError as error:
                raise SemanticWriteError(error.code, error.reason) from error
            after_review = semantic_contract.RelationReviewState(
                "reviewed_none",
                requested_decision.page_identity,
                requested_decision.after_fingerprint,
                reason=requested_decision.reason,
                reference=requested_decision.reference,
            )
            consumed_reviews.add(after.identity)
        result = baseline_result
        if requested_decision is not None:
            result = semantic_contract.evaluate(
                before=before,
                after=after,
                operation="recover",
                mode="precommit",
                before_contracts=before_contracts,
                after_contracts=after_contracts,
                before_corpus=prior_corpus,
                after_corpus=after_corpus,
                before_review=before_review,
                after_review=after_review,
                grandfathered=grandfathered,
                include_relation_disposition=True,
                language_registry=language,
            )
        evaluations.append(
            RecoveryPageEvaluation(
                entry,
                before,
                after,
                before_contracts,
                after_contracts,
                before_review,
                after_review,
                grandfathered,
                token,
                result,
                requested_decision,
            )
        )
    if consumed_reviews != set(review_mapping):
        raise SemanticWriteError(
            "LIFECYCLE_TRANSITION_REVIEW_MISMATCH",
            "recovery review mapping contains an unvalidated page identity",
        )
    return RecoveryPreflight(
        bound_entries,
        tuple(evaluations),
        before_corpus,
        prior_corpus,
        after_corpus,
        root_destination,
        tuple(trash_census_guards),
        recovery_sidecar_guard,
        tuple(catalog_auxiliary_writes),
        tuple(catalog_content_paths),
        catalog_publication_now,
    )


def _plan_recovery_lifecycle(
    root: Path, preflight: RecoveryPreflight
) -> tuple[
    tuple[vault.PlannedWrite, ...],
    tuple[vault.PathGuard | vault.DirectoryCensusGuard, ...],
    tuple[tuple[str, str], ...],
]:
    writes: list[vault.PlannedWrite] = []
    guards: list[vault.PathGuard | vault.DirectoryCensusGuard] = []
    states: list[tuple[str, str]] = []
    auxiliary_hash = relation_review.lifecycle_auxiliary_hash((), root)
    for item in preflight.evaluations:
        stable_active = bool(
            item.after.eligible_compiled
            and item.after.identity_kind == "exomem_id"
            and item.after.review_fingerprint is not None
            and preflight.after_corpus.identity_owners(item.after.identity)
            == (item.after.path,)
        )
        if not stable_active:
            continue
        try:
            prepared = relation_review.build_lifecycle_prepared_transition(
                transition_id=_existing_transition_id(item.transition_token),
                operation="recover",
                page_identity=item.after.identity,
                before_path=item.entry.trash_path,
                before_source_hash=item.before.source_hash,
                after_path=item.after.path,
                after_source_hash=item.after.source_hash,
                after_fingerprint=item.after.review_fingerprint,
                decision=item.requested_decision,
                transition_token=item.transition_token,
                auxiliary_hash=auxiliary_hash,
            )
            trash_proof = None
            if item.entry.sidecar_guard is not None:
                assert item.entry.sidecar_source is not None
                live_owner_paths = tuple(
                    path
                    for path in preflight.before_corpus.identity_owners(item.after.identity) or ()
                    if not trash_metadata.is_inside_trash(path)
                )
                trash_proof = relation_review.LifecycleTrashProof(
                    page_identity=item.after.identity,
                    original_path=item.entry.original_path,
                    trash_path=item.entry.trash_path,
                    source_hash=item.before.source_hash,
                    review_fingerprint=item.before.review_fingerprint,
                    source_guard=item.entry.source_guard,
                    sidecar_source=item.entry.sidecar_source,
                    sidecar_guard=item.entry.sidecar_guard,
                    live_owner_paths=live_owner_paths,
                )
            plan = relation_review.plan_lifecycle_transition(
                root,
                decision=item.requested_decision,
                prepared=prepared,
                current=relation_review.LifecyclePrimaryBinding(
                    item.entry.trash_path,
                    item.before.source_hash,
                    item.before.review_fingerprint,
                ),
                trashed_committed=trash_proof,
            )
        except relation_review.RelationReviewError as error:
            raise SemanticWriteError(error.code, error.reason) from error
        writes.extend(plan.writes)
        guards.extend(plan.required_guards)
        states.append((item.after.identity, plan.state))
    return tuple(writes), tuple(guards), tuple(states)


def prepare_recovery_catalog(
    vault_root: Path,
    preflight: RecoveryPreflight,
    *,
    lifecycle_writes: tuple[vault.PlannedWrite, ...] = (),
    destination_guards: tuple[vault.PathGuard | None, ...] | None = None,
) -> Any:
    """The catalog publication that a recovery's commit publishes, or None when the vault has none.

    ``commit_recovery`` prepares it after its rechecks, with the review slots it writes and the
    guards that bind each restored page; a validation prepares the same batch without them, so a
    recovery that validates is one whose catalog accepts it. A catalog that cannot take the change
    raises GOVERNANCE_CATALOG_PUBLICATION_BLOCKED.
    """
    from . import extraction_parts
    from .governance import catalog_publication, graph_producer

    root = Path(vault_root)
    guards = destination_guards or (None,) * len(preflight.entries)
    catalog_writes = [*lifecycle_writes, *preflight.catalog_auxiliary_writes]
    catalog_writes.extend(
        vault.PlannedWrite(
            root / item.restore_path,
            item.source,
            create_only=True,
            guard=destination_guard,
        )
        for item, destination_guard in zip(preflight.entries, guards, strict=True)
    )
    semantic_states = {item.after.path: item.after for item in preflight.evaluations}

    def graph_replacement_provider():
        return graph_producer.replacements_for_semantic_transition(
            root,
            before_corpus=preflight.before_corpus,
            after_corpus=preflight.after_corpus,
            writes=tuple(catalog_writes),
            semantic_states=semantic_states,
        )

    try:
        return catalog_publication.prepare_catalog_membership_batch(
            root,
            writes=tuple(catalog_writes),
            content_paths=preflight.catalog_content_paths,
            graph_replacement_provider=graph_replacement_provider,
            now=preflight.catalog_publication_now,
            # A restored page's part pages leave Trash only after the catalog is ready.
            part_folders={
                item.restore_path: extraction_parts.folder_for(Path(item.trash_path)).as_posix()
                for item in preflight.entries
            },
        )
    except catalog_publication.CatalogPublicationError as error:
        raise SemanticWriteError(
            "GOVERNANCE_CATALOG_PUBLICATION_BLOCKED",
            str(error),
        ) from error


def commit_recovery(
    vault_root: Path,
    *,
    preflight: RecoveryPreflight,
    mutate: RecoveryMutation,
    auxiliaries_in_mutate: bool = False,
) -> RecoveryCommit:
    """Prepare lifecycle auxiliaries, then perform one exact restore mutation.

    ``auxiliaries_in_mutate`` says that ``mutate`` commits the catalog's auxiliary writes itself,
    in the restore's own transaction, as a store-mode recovery commits its log entry; they are then
    not written again after it.
    """
    root = Path(vault_root)
    try:
        with vault.vault_creation_lock(root, "semantic-creation"):
            # In store mode each round of rechecks reads one snapshot, not one per guard; a file-mode
            # vault binds nothing here.
            with read.request_snapshot(root):
                for census_guard in preflight.trash_census_guards:
                    census_guard.recheck(root)
                if preflight.recovery_sidecar_guard is not None:
                    preflight.recovery_sidecar_guard.recheck(root)
                for item in preflight.entries:
                    item.source_guard.recheck(root)
                    if item.sidecar_guard is not None:
                        item.sidecar_guard.recheck(root)
                    item.destination_guard.recheck(root)
            lifecycle_writes, required_guards, lifecycle_states = _plan_recovery_lifecycle(
                root, preflight
            )
            if preflight.should_block:
                raise SemanticWriteError(
                    "SEMANTIC_CONTRACT_BLOCKED",
                    _blocking_reason_for_evaluations(preflight.evaluations),
                    tuple(
                        finding
                        for item in preflight.evaluations
                        for finding in item.contract_result.blocking_findings
                    ),
                )
            destination_root_guard = preflight.destination_root_guard.prepare_and_bind_parents(root)
            with read.request_snapshot(root):
                destination_root_guard.recheck(root)
                destination_guards = tuple(
                    # A restore path that the store serves is free when the store holds no page
                    # there.
                    vault.PathGuard.capture_store(root, item.restore_path)
                    if read.serves(root, item.restore_path)
                    else vault.PathGuard.capture(root, item.restore_path, leaf_policy="absent")
                    for item in preflight.entries
                )
                destination_root_guard.recheck(root)
                for item, destination_guard in zip(
                    preflight.entries, destination_guards, strict=True
                ):
                    item.source_guard.recheck(root)
                    destination_guard.recheck(root)
                    if item.sidecar_guard is not None:
                        item.sidecar_guard.recheck(root)
                for census_guard in preflight.trash_census_guards:
                    census_guard.recheck(root)
                if preflight.recovery_sidecar_guard is not None:
                    preflight.recovery_sidecar_guard.recheck(root)
            from .governance import catalog_publication

            # The batch seam wants index states, not contract states, and it is
            # the only place a governed page in this batch can be named for
            # derived custody. Declare them on every batch this function owns.
            batch_semantic_states = {
                item.after.path: semantic_index.from_semantic_page_state(item.after)
                for item in preflight.evaluations
            }
            catalog_target = prepare_recovery_catalog(
                root,
                preflight,
                lifecycle_writes=lifecycle_writes,
                destination_guards=destination_guards,
            )
            if lifecycle_writes:
                vault.batch_atomic_write(
                    lifecycle_writes,
                    vault_root=root,
                    required_guards=(*required_guards, destination_root_guard),
                    semantic_states=batch_semantic_states,
                )
            with read.request_snapshot(root):
                destination_root_guard.recheck(root)
                for destination_guard in destination_guards:
                    destination_guard.recheck(root)
            mutate()
            if catalog_target is not None and not auxiliaries_in_mutate:
                if preflight.catalog_auxiliary_writes:
                    vault.batch_atomic_write(
                        preflight.catalog_auxiliary_writes,
                        vault_root=root,
                        semantic_states=batch_semantic_states,
                    )
            from .writer_lease import mark_active_mutation_committed

            mark_active_mutation_committed()
            if catalog_target is not None:
                try:
                    catalog_publication.publish_markdown_batch(catalog_target)
                except catalog_publication.CatalogPublicationError as error:
                    raise SemanticWriteError(
                        "GOVERNANCE_CATALOG_PUBLICATION_UNCERTAIN",
                        str(error),
                    ) from error
    except vault.VaultLockTimeout as error:
        raise SemanticWriteError(
            "SEMANTIC_CREATION_LOCK_TIMEOUT",
            "timed out acquiring semantic creation lock",
        ) from error
    except vault.VaultLockError as error:
        raise SemanticWriteError(error.code, error.reason) from error
    return RecoveryCommit(
        preflight,
        lifecycle_states,
        catalog_published=catalog_target is not None,
    )


def _structural_result(
    contracts: tuple[memory_schema.LoadedMemoryContract, ...],
    candidate: semantic_contract.SemanticPageState,
    *,
    operation: str,
    before_corpus: semantic_contract.SemanticCorpusContext,
    after_corpus: semantic_contract.SemanticCorpusContext,
) -> semantic_contract.SemanticContractResult:
    """Judge one new page against the corpus that will hold it."""
    language = (candidate.definitions.snapshots["categories"].typed if candidate.definitions is not None
                else semantic_language_registry.core_registry())
    resolved = memory_schema.resolve_contracts(
        contracts,
        projects=candidate.projects,
        page_type=candidate.page_type,
        language_registry=language,
    )
    return semantic_contract.evaluate(
        before=None,
        after=candidate,
        operation=operation,
        mode="precommit",
        before_contracts=resolved,
        after_contracts=resolved,
        before_corpus=before_corpus,
        after_corpus=after_corpus,
        include_relation_disposition=semantic_contract.requires_semantic_unit(candidate),
        language_registry=language,
    )


def _structural_candidate(
    root: Path,
    destination: str,
    source: str,
    *,
    before: semantic_contract.SemanticCorpusContext,
    status_basis: lifecycle_statuses.Basis,
) -> tuple[semantic_contract.SemanticPageState, str]:
    """Build one new page's state from its placed source, with its origin normalized against `before`."""
    candidate = semantic_contract.build_page_state(
        root,
        destination,
        source,
        status_basis=status_basis,
    )
    normalized_source = _normalize_origin_source(
        source, state=candidate, corpus=before
    )
    if normalized_source != source:
        source = normalized_source
        candidate = semantic_contract.build_page_state(
            root,
            destination,
            source,
            status_basis=status_basis,
        )
    return candidate, source


def _evaluate_structural(
    root: Path,
    *,
    destination: str,
    source: str,
    operation: str,
    status_basis: lifecycle_statuses.Basis | None = None,
    writer_preflight: bool = False,
) -> tuple[
    semantic_contract.SemanticContractResult,
    semantic_contract.SemanticPageState,
    tuple | None,
    semantic_contract.SemanticCorpusContext,
    str,
    semantic_contract.SemanticCorpusContext,
]:
    """Returns ``(result, state, corpus_census, before_corpus, normalized_source, after_corpus)``.

    ``corpus_census`` is the exact census that validated the ``before`` corpus
    context this evaluation just built, for a preflight caller to thread
    straight into ``_capture_validity_stamp`` without paying for a second
    walk; see ``semantic_contract.build_corpus_context_with_census``.

    ``before_corpus`` is that same context, returned rather than dropped so a
    caller can retain it for advisory post-write analysis. It is the corpus as
    it stood before this write, which is what a destination lookup wants.
    """
    status_basis = status_basis or lifecycle_statuses.Basis(root)
    source = _place_origin_source(destination, source)
    contracts = memory_schema.load_saved_contracts(root)
    before, before_census = semantic_contract.build_corpus_context_with_census(
        root, status_basis=status_basis, writer_preflight=writer_preflight
    )
    candidate, source = _structural_candidate(
        root, destination, source, before=before, status_basis=status_basis
    )
    after = before.with_candidate(candidate)
    return (
        _structural_result(
            contracts,
            candidate,
            operation=operation,
            before_corpus=before,
            after_corpus=after,
        ),
        candidate,
        before_census,
        before,
        source,
        after,
    )


def _one_call_review_hash(
    *,
    draft_bound: bool,
    disposition: str | None,
    supplied_hash: str | None,
    reason: str | None,
    validation: relation_review.CreationDraftValidation | None,
) -> str | None:
    """The review hash a creation sends, or the server's own when it names no validated draft.

    A call that named no draft has no validate result to copy a hash from, and the draft
    hash binds only what the server just computed. A page that needs no review keeps the
    caller's hash (or none), so the commit still reports the fields as ignored.
    """
    disposition = relation_review.normalize_relation_disposition(disposition)
    if draft_bound or supplied_hash is not None or validation is None or disposition != "reviewed_none":
        return supplied_hash
    review = {
        "relation_disposition": disposition,
        "relation_review_hash": validation.draft_hash,
        "relation_review_reason": reason,
    }
    return validation.draft_hash if relation_review.creation_review_applies(validation, review) else None


def preflight_creation(
    vault_root: Path,
    *,
    path: str,
    source: str,
    operation: str,
    writer: str,
    draft_id: str | None,
    draft_token: str,
    registrations: tuple[DraftRegistration, ...] = (),
    relation_disposition: str | None = None,
    relation_review_hash: str | None = None,
    relation_review_reason: str | None = None,
    predecessor_path: str | None = None,
    predecessor_content_hash: str | None = None,
    vocabulary_binding: Any | None = None,
    status_basis: lifecycle_statuses.Basis | None = None,
    resolver: vault.WikilinkResolver | None = None,
    draft_bound: bool = True,
    validate_only: bool = False,
    reviewed_draft_hash: str | None = None,
    leave_out_refused: bool = False,
) -> CreationPreflight:
    """Judge a creation before it commits.

    `leave_out_refused` is the entity writer's: the relation barrier refuses nothing and lists in
    `left_out` every edge it would refuse, so the writer renders the page again without them.
    """
    # A fixed phase label. Its fields split out the two corpus-sized parts as
    # whole milliseconds: `structural_ms` and `relation_review_ms`.
    with call_spans.span("preflight.creation", {}) as measured:
        preflight = _preflight_creation(
            vault_root,
            measured,
            path=path,
            source=source,
            operation=operation,
            writer=writer,
            draft_id=draft_id,
            draft_token=draft_token,
            registrations=registrations,
            relation_disposition=relation_disposition,
            relation_review_hash=relation_review_hash,
            relation_review_reason=relation_review_reason,
            predecessor_path=predecessor_path,
            predecessor_content_hash=predecessor_content_hash,
            vocabulary_binding=vocabulary_binding,
            status_basis=status_basis,
            resolver=resolver,
            draft_bound=draft_bound,
            validate_only=validate_only,
            reviewed_draft_hash=reviewed_draft_hash,
            leave_out_refused=leave_out_refused,
        )
    if validate_only and preflight.profile:
        from . import profile_lines

        return replace(preflight, existing_lines=profile_lines.of_domain(Path(vault_root), preflight.semantic_state))
    return preflight


def _preflight_creation(
    vault_root: Path,
    measured: dict[str, int],
    *,
    path: str,
    source: str,
    operation: str,
    writer: str,
    draft_id: str | None,
    draft_token: str,
    registrations: tuple[DraftRegistration, ...],
    relation_disposition: str | None,
    relation_review_hash: str | None,
    relation_review_reason: str | None,
    predecessor_path: str | None,
    predecessor_content_hash: str | None,
    vocabulary_binding: Any | None,
    status_basis: lifecycle_statuses.Basis | None,
    resolver: vault.WikilinkResolver | None,
    draft_bound: bool,
    validate_only: bool,
    reviewed_draft_hash: str | None,
    leave_out_refused: bool,
) -> CreationPreflight:
    status_basis = status_basis or lifecycle_statuses.Basis(vault_root)
    root = Path(vault_root)
    with call_spans.span("preflight.origin_inputs"):
        origin_inputs = _prepare_origin_inputs(root, path, source)
    relation_disposition = relation_review.normalize_relation_disposition(relation_disposition)
    if (refused := relation_review.disposition_refusal(relation_disposition)) is not None:
        raise SemanticWriteError("INVALID_RELATION_REVIEW", refused)
    supplied_review_fields = {
        "relation_disposition": relation_disposition,
        "relation_review_hash": relation_review_hash,
        "relation_review_reason": relation_review_reason,
    }
    token = DraftToken.decode(draft_token)
    if (
        token.writer != writer
        or token.operation != operation
        or token.destination != path
        or token.registrations != registrations
    ):
        raise SemanticWriteError("INVALID_DRAFT_TOKEN", "draft token does not match this creation")
    try:
        vault.parse_frontmatter(source, strict=True)
    except vault.FrontmatterError as error:
        raise SemanticWriteError(error.code, "draft frontmatter is invalid") from error
    from .governance import connector_boundary

    # Under a read view the new page must lie in the view's scope (read views design D6).
    connector_boundary.require_in_view(root, path, content=source.encode("utf-8"))
    lineage_change = page_lineage.changed_field(None, source)
    if lineage_change is not None:
        raise SemanticWriteError(
            page_lineage.PROTECTED_CODE, page_lineage.protected_reason(lineage_change)
        )
    with call_spans.span("preflight.source_closure"):
        closure_plan = source_closure.prepare_source_closure(
            root,
            source,
            destination=path,
            resolver=resolver,
        )
        if not closure_plan.inspection.closed:
            raise SemanticWriteError(
                source_closure.UNRESOLVED_CODE,
                source_closure.UNRESOLVED_MESSAGE,
                details=closure_plan.inspection.public_details(),
            )
    entry_generation = _entry_commit_generation(root)
    entry_identity = semantic_contract.entry_store_identity(root)
    started = time.perf_counter()
    try:
        result, state, corpus_census, before_corpus, source, after_corpus = _evaluate_structural(
            root,
            destination=path,
            source=source,
            operation=operation,
            status_basis=status_basis,
            writer_preflight=True,
        )
    finally:
        measured["structural_ms"] = round((time.perf_counter() - started) * 1000.0)
    _check_unit_names(state.document)
    unit_references.require_available_names(root, ((path, None, state.document),))
    origin_inputs = _prepare_origin_inputs(root, path, source)
    if semantic_contract.requires_semantic_unit(state):
        if draft_id is None:
            raise SemanticWriteError("DRAFT_IDENTITY_MISMATCH", "active draft requires identity")
        started = time.perf_counter()
        try:
            attempt = relation_review.revalidate_prepared_creation_attempt(
                root,
                path=path,
                source=source,
                draft_id=draft_id,
                operation=operation,
                draft_token=draft_token,
                requested_disposition=relation_disposition,
                predecessor_path=predecessor_path,
                predecessor_content_hash=predecessor_content_hash,
                structural=(before_corpus, state, after_corpus),
            )
        finally:
            measured["relation_review_ms"] = round((time.perf_counter() - started) * 1000.0)
        validation = attempt.validation
        artifact = attempt.artifact
        verdict = _judge_relations(
            state,
            after_corpus,
            before_corpus,
            operation=operation,
            writer=writer,
            predecessor_path=predecessor_path,
            validate_only=validate_only,
            reviewed=reviewed_draft_hash is not None and reviewed_draft_hash == validation.draft_hash,
            leave_out=leave_out_refused,
        )
        provenance_server_at = _new_provenance_time(root)
        if (
            artifact is not None
            and artifact.schema_version == 2
            and artifact.page_identity == draft_id
            and artifact.page_path_at_review == path
            and artifact.content_fingerprint == validation.content_fingerprint
            and artifact.draft_hash == validation.draft_hash
            and artifact.operation == operation
            and artifact.draft_token_hash == relation_review.draft_token_hash(draft_token)
            and artifact.predecessor_path == predecessor_path
            and artifact.predecessor_content_hash == predecessor_content_hash
        ):
            provenance_server_at = artifact.provenance_server_at
        review_fields = {
            **supplied_review_fields,
            "relation_review_hash": _one_call_review_hash(
                draft_bound=draft_bound,
                disposition=relation_disposition,
                supplied_hash=relation_review_hash,
                reason=relation_review_reason,
                validation=validation,
            )
        }
        # This stamp also guards the relation-review verdict: both evaluations
        # read this page's definitions and the status basis after the entry
        # generation, so a change between or after them leaves it stale.
        census_token = _capture_validity_stamp(
            root,
            entry_generation,
            corpus_census=corpus_census,
            status_dependencies=tuple(
                sorted(set(before_corpus.status_dependencies) | {state.status_dependency})
            ),
            definitions=semantic_contract.page_definitions_witnesses(state),
            entry_store_identity=entry_identity,
        )
        return CreationPreflight(
            "full",
            path,
            source,
            draft_id,
            draft_token,
            False,
            validation.contract_result,
            validation,
            state,
            census_token,
            before_corpus,
            closure_plan,
            vocabulary_binding,
            (
                vocabulary_binding.registry_guard,
                vocabulary_binding.parent_guard,
            ) if vocabulary_binding is not None else (),
            origin_inputs,
            relation_review.prevalidated_attempt(attempt, census_token),
            provenance_server_at=provenance_server_at,
            review_fields=relation_review.check_review_fields(
                review_fields,
                relation_review.creation_review_applies(validation, review_fields),
            ),
            draft_bound=draft_bound,
            profile=_is_profile(root, state.page_type),
            after_corpus=after_corpus,
            weak_relations=verdict.weak,
            weak_relation_count=verdict.weak_count,
            left_out=verdict.left_out,
        )
    applicability: Literal["structural", "not_semantic"] = (
        "structural"
        if state.page_type is not None or semantic_contract.compiled_intent(state)
        else "not_semantic"
    )
    # Without a review draft, the draft hash that a structural preview returns is the hash of its exact source.
    source_hash = vault.content_hash(source)
    verdict = _judge_relations(
        state,
        after_corpus,
        before_corpus,
        operation=operation,
        writer=writer,
        predecessor_path=predecessor_path,
        validate_only=validate_only,
        reviewed=reviewed_draft_hash is not None and reviewed_draft_hash == source_hash,
        leave_out=leave_out_refused,
    )
    census_token = _capture_validity_stamp(
        root,
        entry_generation,
        corpus_census=corpus_census,
        status_dependencies=tuple(
            sorted(set(before_corpus.status_dependencies) | {state.status_dependency})
        ),
        definitions=semantic_contract.page_definitions_witnesses(state),
        entry_store_identity=entry_identity,
    )
    profile = _is_profile(root, state.page_type)
    return CreationPreflight(
        applicability,
        path,
        source,
        draft_id,
        draft_token,
        False,
        result,
        None,
        state,
        census_token,
        before_corpus,
        closure_plan,
        vocabulary_binding,
        (
            vocabulary_binding.registry_guard,
            vocabulary_binding.parent_guard,
        ) if vocabulary_binding is not None else (),
        origin_inputs,
        review_fields=relation_review.check_review_fields(supplied_review_fields, False),
        profile_source_hash=source_hash if profile or verdict.weak else None,
        profile=profile,
        after_corpus=after_corpus,
        weak_relations=verdict.weak,
        weak_relation_count=verdict.weak_count,
        left_out=verdict.left_out,
    )


#: The writers whose public tool takes no `review`: a weak relation is added later, with `edit_note`.
#: `link` is `create_entity`, and `create_file` is `manage_memory` `files.create`; a creation with a
#: predecessor is `supersede_note`.
_UNREVIEWED_WRITERS = frozenset({"link", "create_file"})


def _judge_relations(
    state: semantic_contract.SemanticPageState,
    after_corpus: semantic_contract.SemanticCorpusContext,
    before_corpus: semantic_contract.SemanticCorpusContext,
    *,
    operation: str,
    writer: str,
    predecessor_path: str | None,
    validate_only: bool,
    reviewed: bool,
    leave_out: bool = False,
) -> relation_barrier.Verdict:
    """Refuse a creation that adds an untyped relation or an unreviewed weak one; the verdict lists a preview's weak ones.

    `reviewed` is whether the draft hash the caller sent equals the hash of this draft, which proves
    that the agent previewed this exact write. With `leave_out`, nothing is refused: the verdict
    lists each such edge in `left_out` instead.
    """
    reviewable = writer not in _UNREVIEWED_WRITERS and predecessor_path is None
    verdict = relation_barrier.evaluate(
        state,
        after_corpus,
        prior=before_corpus.pages.get(predecessor_path) if predecessor_path is not None else None,
        prior_corpus=before_corpus,
        operation=operation,
        writer=writer,
        weak=_weak_review(reviewable, validate_only=validate_only, reviewed=reviewed),
        reviewable=reviewable,
        leave_out=leave_out,
    )
    if verdict.refusal is not None:
        raise barrier_error(verdict.refusal)
    return verdict


def barrier_error(refusal: relation_barrier.Refusal | relation_barrier.ReviewRefusal) -> SemanticWriteError:
    """The error a write raises for the relation barrier's refusal; a check at the call raises the same one."""
    return SemanticWriteError(refusal.code, refusal.reason, details=refusal.details())


def _entry_commit_generation(root: Path):  # noqa: ANN201 - int | None
    """Read the boundary commit-generation at preflight ENTRY, before any
    validation work, so a governed commit landing during the preflight moves
    the generation past the captured value and disables reuse."""
    from .writer_lease import read_commit_generation

    return read_commit_generation(root)


def _capture_validity_stamp(
    root: Path,
    entry_generation,  # noqa: ANN001
    *,
    corpus_census: tuple | None = None,
    status_dependencies: tuple[tuple[str, str], ...] | None = None,
    definitions: tuple[Any, ...] = (),
    entry_store_identity: semantic_contract.StoreIdentity | None = None,
) -> tuple | None:
    """Assemble the preflight validity stamp WITHOUT a second corpus walk.

    Pass ``corpus_census`` when the caller's own ``build_corpus_context_with_census``
    call already walked/validated one — this is the direct plumbing from the
    corpus context the preflight just built, and it never depends on the
    global process cache still holding that entry (a cold build that could not
    cache, a candidate build, or a concurrent eviction between the build and
    this capture would otherwise all fall through to a second walk). Omitting
    it falls back to ``cached_corpus_census`` for a caller that has no corpus
    context in hand. Either way, only the cheap review-artifact census is
    computed here. The stamp pairs the result with the entry commit-generation;
    the in-boundary admission check is then
    ``semantic_contract.validity_stamp_current`` — O(sidecars), no walk.
    """
    if entry_generation is None:
        return None
    sc_token = semantic_contract.corpus_validity_token(
        root,
        status_dependencies=status_dependencies,
        definitions=definitions,
        corpus_census=(
            corpus_census
            if corpus_census is not None
            else semantic_contract.cached_corpus_census(root)
        ),
        entry_store_identity=entry_store_identity,
    )
    if sc_token is None:
        return None
    return (sc_token, entry_generation)


def _prewarm_embeddings() -> None:
    """Best-effort embedding-model warm-up before the mutation boundary.

    Removes the chance of a cold model load happening while the boundary is
    held — the root cause of the multi-minute hold observed on 2026-07-25 —
    by attempting the load here instead. Never blocks or fails a commit:
    every failure, including the model being unavailable or still warming
    up, is swallowed.
    """
    if (
        os.environ.get("EVERMATTER_FAST_DURABLE_ACK") == "1"
        or os.environ.get("EVERMATTER_DISABLE_EMBEDDINGS")
    ):
        return
    try:
        from . import readiness

        if readiness.should_defer("embeddings"):
            return
        from . import embeddings

        embeddings.get_model()
    except Exception:  # noqa: BLE001 - a warm-up attempt must never break a commit
        pass


def commit_creation(
    vault_root: Path,
    *,
    preflight: CreationPreflight,
    auxiliary_writes: tuple[vault.PlannedWrite, ...] | list[vault.PlannedWrite] = (),
    derived_auxiliary_writes: tuple[tuple[str, vault.PlannedWrite], ...] = (),
    relation_disposition: str | None = None,
    relation_review_hash: str | None = None,
    relation_review_reason: str | None = None,
    operation: str,
    predecessor_path: str | None = None,
    predecessor_content_hash: str | None = None,
    status_basis: lifecycle_statuses.Basis | None = None,
    promotion_origin: Mapping[str, Any] | None = None,
) -> CreationCommit:
    """Commit a page creation, then attach advisory structural feedback.

    `promotion_origin` names the readable page whose content led to this
    creation; the recent-promotions entry keeps it (see `promotions.py`).
    """
    status_basis = status_basis or lifecycle_statuses.Basis(vault_root)
    committed = _commit_creation(
        vault_root,
        preflight=preflight,
        auxiliary_writes=auxiliary_writes,
        derived_auxiliary_writes=derived_auxiliary_writes,
        relation_disposition=relation_disposition,
        relation_review_hash=relation_review_hash,
        relation_review_reason=relation_review_reason,
        operation=operation,
        predecessor_path=predecessor_path,
        predecessor_content_hash=predecessor_content_hash,
        status_basis=status_basis,
    )
    return _creation_post_commit(
        vault_root,
        preflight,
        committed,
        predecessor_path=predecessor_path,
        promotion_origin=promotion_origin,
    )


def _creation_post_commit(
    vault_root: Path,
    preflight: CreationPreflight,
    committed: CreationCommit,
    *,
    predecessor_path: str | None = None,
    promotion_origin: Mapping[str, Any] | None = None,
) -> CreationCommit:
    """Record one committed creation's promotion and attach its advisory feedback."""
    # A successor page is a new version of an entity, not a new entity.
    record = None if predecessor_path is not None else functools.partial(
        promotions.record_page_write,
        vault_root, preflight.destination, before_source=None, after_source=preflight.source,
        origin=promotion_origin, corpus=preflight.corpus, source_state=preflight.semantic_state,
    )
    queued = _queue_observation_delta(vault_root, preflight.semantic_state)
    if queued and (collector := write_advice.current(vault_root)) is not None:
        # On the S1 arm the page delta goes to the projection queue too. No reply carries its block.
        _due_state_block(
            vault_root,
            preflight.destination,
            related_pages=(predecessor_path,) if predecessor_path else (),
        )
        advice = _PageAdvice(
            vault_root, preflight.semantic_state, preflight.corpus, record=record, previous=None,
            referent_previous=_predecessor_state(preflight.corpus, predecessor_path), created=True,
        )
        return replace(
            committed,
            after_hash=vault.content_hash(preflight.source),
            not_a_skill=_leaves_no_skill(preflight.semantic_state),
            relation_advisory_context=_relation_advisory_context(vault_root, preflight.semantic_state),
            vocabulary_resolution=(
                preflight.vocabulary_binding.as_dict()
                if preflight.vocabulary_binding is not None
                else None
            ),
            advice_slot=collector.defer(advice),
        )
    if record is not None:
        record()
    # A successor asks the ownership question too: a supersede is a write that can carry
    # a wrong project forward.
    suggestion = _structure_suggestion(vault_root, preflight.semantic_state, created=True)
    routing = _records_routing(vault_root, preflight.semantic_state)
    if not queued:
        _observation_delta(vault_root, preflight.semantic_state, routing)
    delivered_routing = _records_routing_for_delivery(
        vault_root, routing, state=preflight.semantic_state
    )
    due = _due_state_block(
        vault_root,
        preflight.destination,
        related_pages=(predecessor_path,) if predecessor_path else (),
    )
    from . import capture_sweep

    with capture_sweep.one_registry_index():
        sweep = _capture_sweep_block(vault_root, preflight.semantic_state, preflight.corpus)
        candidate = _entity_candidate_block(vault_root, preflight.semantic_state, preflight.corpus)
        # A successor page links what its predecessor linked without newly naming it.
        referents = _undeclared_referents_block(
            vault_root,
            preflight.semantic_state,
            preflight.corpus,
            previous_state=_predecessor_state(preflight.corpus, predecessor_path),
            candidate=candidate,
        )
    context = _relation_advisory_context(vault_root, preflight.semantic_state)
    return replace(
        committed,
        after_hash=vault.content_hash(preflight.source),
        not_a_skill=_leaves_no_skill(preflight.semantic_state),
        structure_suggestion=suggestion,
        records_routing=delivered_routing,
        due_state=due,
        capture_sweep=sweep,
        entity_candidate=candidate,
        undeclared_referents=referents,
        capture_scope=_capture_scope_block(vault_root, preflight.semantic_state),
        relation_advisory_context=context,
        vocabulary_resolution=(
            preflight.vocabulary_binding.as_dict()
            if preflight.vocabulary_binding is not None
            else None
        ),
    )


@dataclass(frozen=True, slots=True)
class BatchCreation:
    """One creation of `commit_creations`, with the auxiliaries that only it plans."""

    preflight: CreationPreflight
    auxiliary_writes: tuple[vault.PlannedWrite, ...] = ()


@dataclass(frozen=True, slots=True)
class _PlannedCreation:
    preflight: CreationPreflight
    closure_plan: source_closure.SourceClosurePlan
    auxiliaries: tuple[vault.PlannedWrite, ...]
    derived: tuple[tuple[str, vault.PlannedWrite], ...]


def commit_creations(
    vault_root: Path,
    *,
    creations: Sequence[BatchCreation],
    shared_writes: Sequence[vault.PlannedWrite] = (),
    operation: str,
    status_basis: lifecycle_statuses.Basis | None = None,
) -> tuple[CreationCommit | Exception, ...]:
    """Commit structural creations as one canonical batch, one outcome per creation.

    Each creation keeps its own draft token, source closure, back-references and contract
    verdict. The verdicts are judged against the corpus that holds every creation, so two
    creations that conflict refuse the batch. `shared_writes` are the auxiliaries that all
    creations share, such as the index and the log, planned once for the whole batch.

    Only structural creations commit together. A creation that needs a relation review or
    binds a vocabulary decision or retained origin inputs commits alone, and so does one that
    replaces a predecessor, which this batch takes no input for.

    A raise means that nothing of the batch is on disk: a `SemanticWriteError` refusal, or the
    write's own error after it rolled back. The caller may then commit each creation alone.
    Once the batch is on disk nothing raises, because committing a creation again would find
    its page taken. Each creation then gets its `CreationCommit`, or the exception that a step
    after the write raised for it. A failure that belongs to the whole batch, such as its
    catalog publication, a write that kept workspace state or a write that failed after its
    commit point, is every creation's outcome, as it would be for each creation committed
    alone.
    """
    root = Path(vault_root)
    if not creations:
        raise SemanticWriteError("INVALID_AUXILIARY_WRITE", "a creation batch needs a creation")
    status_basis = status_basis or lifecycle_statuses.Basis(root)
    planned: list[_PlannedCreation] = []
    for creation in creations:
        preflight = creation.preflight
        # The two non-structural shapes need their own review or binding; a retained origin
        # input has a per-creation revalidation that this batch does not combine.
        if (
            preflight.applicability == "full"
            or preflight.vocabulary_binding is not None
            or preflight.origin_inputs is not None
        ):
            raise SemanticWriteError(
                "INVALID_AUXILIARY_WRITE", "this creation cannot commit in a batch"
            )
        _refuse_blocked_creation(preflight)
        planned.append(_plan_creation(root, preflight, creation.auxiliary_writes, ()))
    claimed: set[Path] = set()
    for write in (
        *shared_writes,
        *(write for item in planned for write in item.auxiliaries),
        *(root / item.preflight.destination for item in planned),
    ):
        path = Path(os.path.abspath(getattr(write, "path", write)))
        if path in claimed:
            raise SemanticWriteError(
                "STALE_SEMANTIC_WRITE", "creations of one batch plan the same file"
            )
        claimed.add(path)
    # Judged outside the guard, which then only checks that the preflights' stamps hold.
    judged = (
        _judge_preflights(root, planned, operation=operation)
        if len(planned) > 1 and _stamps_current(root, planned)
        else None
    )
    with call_spans.span("commit.embedding_prewarm"):
        _prewarm_embeddings()
    from .writer_lease import active_manager, active_mutation_request_id

    committed: tuple[CreationCommit, ...] | None = None
    failure: Exception | None = None
    try:
        with active_manager().mutation_guard(
            root,
            request_id=active_mutation_request_id(),
            operation=f"semantic_creation_{operation}_commit",
            holder_kind="command",
        ):
            _enforce_closures(root, planned)
            committed, failure = _commit_structural(
                root,
                planned,
                shared_writes=tuple(shared_writes),
                operation=operation,
                status_basis=status_basis,
                judged=judged,
            )
    except Exception as error:
        if committed is None:
            raise
        failure = error  # the guard failed to close after the batch was written
    if failure is not None:
        return tuple(failure for _ in planned)
    assert committed is not None
    outcomes: list[CreationCommit | Exception] = []
    for item, commit in zip(planned, committed, strict=True):
        try:
            outcomes.append(_creation_post_commit(root, item.preflight, commit))
        except Exception as error:  # noqa: BLE001 - a step after the write fails its own creation only
            outcomes.append(error)
    return tuple(outcomes)


def require_committable(preflight: CreationPreflight) -> None:
    """Raise what the commit of this creation would raise, for a caller that previews with ``validate_only`` and must not approve a refused page."""
    _refuse_blocked_creation(preflight)


def _refuse_blocked_creation(preflight: CreationPreflight) -> None:
    if preflight.left_out:
        # The writer renders the page again without the edges a leave-out judgement found; a draft
        # that still holds one would commit an edge that the barrier refuses.
        edge = preflight.left_out[0]
        raise SemanticWriteError(
            edge.code, f"the draft still holds the edge {edge.relation} [[{edge.target}]] that it leaves out"
        )
    if preflight.contract_result.should_block:
        raise _contract_blocked(preflight.contract_result)


def _plan_creation(
    root: Path,
    preflight: CreationPreflight,
    auxiliary_writes: tuple[vault.PlannedWrite, ...] | list[vault.PlannedWrite],
    derived_auxiliary_writes: tuple[tuple[str, vault.PlannedWrite], ...],
) -> _PlannedCreation:
    """Join one creation's auxiliaries to its cited Sources' back-references."""
    try:
        # Fixed phase labels, timing only, for each step before the guard.
        with call_spans.span("commit.source_closure"):
            closure_plan = (
                preflight.source_closure_plan
                or source_closure.prepare_source_closure(
                    root,
                    preflight.source,
                    destination=preflight.destination,
                )
            )
        auxiliaries = source_closure.merge_backref_writes(
            auxiliary_writes,
            closure_plan.backref_writes,
        )
        _validate_derived_auxiliaries(auxiliary_writes, derived_auxiliary_writes)
        derived = (
            *derived_auxiliary_writes,
            *(("source-backref", write) for write in closure_plan.backref_writes),
        )
    except source_closure.SourceClosureViolation as error:
        raise SemanticWriteError(
            error.code,
            error.reason,
            details=error.details,
        ) from error
    return _PlannedCreation(preflight, closure_plan, auxiliaries, derived)


def _enforce_closures(root: Path, planned: Sequence[_PlannedCreation]) -> None:
    """Re-resolve every creation's cited Sources under the mutation guard."""
    for item in planned:
        try:
            source_closure.enforce_source_closure(
                root,
                item.preflight.source,
                destination=item.preflight.destination,
                prepared=item.closure_plan,
            )
        except source_closure.SourceClosureViolation as error:
            raise SemanticWriteError(
                error.code,
                error.reason,
                details=error.details,
            ) from error


#: Each creation's verdict, the corpus before the batch, and each creation's page state.
_Verdicts = tuple[
    list[semantic_contract.SemanticContractResult],
    semantic_contract.SemanticCorpusContext | None,
    dict[str, semantic_contract.SemanticPageState],
]


def _stamps_current(root: Path, planned: Sequence[_PlannedCreation]) -> bool:
    """Whether every preflight's validity stamp still holds: O(sidecars), no corpus walk."""
    from .writer_lease import read_commit_generation

    generation = read_commit_generation(root)
    return all(
        semantic_contract.validity_stamp_current(
            root, item.preflight.census_token, commit_generation=generation
        )
        for item in planned
    )


def _judge_batch(
    root: Path,
    before: semantic_contract.SemanticCorpusContext,
    states: Mapping[str, semantic_contract.SemanticPageState],
    *,
    operation: str,
) -> list[semantic_contract.SemanticContractResult]:
    """Judge each new page against `before` together with every page of the batch.

    A verdict that blocks refuses the batch, so two creations that conflict commit alone.
    """
    combined = _corpus_with_states(before, list(states.values()))
    contracts = memory_schema.load_saved_contracts(root)
    results = [
        _structural_result(
            contracts, state, operation=operation, before_corpus=before, after_corpus=combined
        )
        for state in states.values()
    ]
    for result in results:
        if result.should_block:
            raise SemanticWriteError(
                "SEMANTIC_CONTRACT_BLOCKED",
                _blocking_reason(result),
                result.blocking_findings,
            )
    return results


def _judge_preflights(
    root: Path, planned: Sequence[_PlannedCreation], *, operation: str
) -> _Verdicts | None:
    """Judge a batch from the corpus and the page states that its preflights read.

    The stamps that the guard checks cover that corpus. `None` when the first preflight
    kept no corpus; the guard then judges the batch against a fresh one.
    """
    before = planned[0].preflight.corpus
    if before is None:
        return None
    states = {item.preflight.destination: item.preflight.semantic_state for item in planned}
    return _judge_batch(root, before, states, operation=operation), before, states


def _structural_verdicts(
    root: Path,
    planned: Sequence[_PlannedCreation],
    *,
    operation: str,
    status_basis: lifecycle_statuses.Basis,
    judged: _Verdicts | None,
) -> _Verdicts:
    """Admit the verdicts judged before the guard, or judge the creations again.

    One creation's judged verdict is its preflight's. A judged verdict is admitted only
    while every validity stamp is current. Otherwise, or for an uncensusable tree, the
    creations are judged again against one fresh corpus, so a concurrently-changed config,
    registry or page cannot admit a stale pre-boundary verdict.
    """
    if judged is None and len(planned) == 1:
        preflight = planned[0].preflight
        judged = (
            [preflight.contract_result],
            preflight.corpus,
            {preflight.destination: preflight.semantic_state},
        )
    if judged is not None and _stamps_current(root, planned):
        for _ in planned:
            relation_review._record_prevalidated_commit_outcome("reused")
        return judged
    for _ in planned:
        relation_review._record_prevalidated_commit_outcome("revalidated")
    if len(planned) == 1:
        preflight = planned[0].preflight
        result, state, _fresh_census, corpus, _source, _after = _evaluate_structural(
            root,
            destination=preflight.destination,
            source=preflight.source,
            operation=operation,
            status_basis=status_basis,
        )
        if result.should_block:
            raise SemanticWriteError(
                "SEMANTIC_CONTRACT_BLOCKED",
                _blocking_reason(result),
                result.blocking_findings,
            )
        return [result], corpus, {preflight.destination: state}
    before, _fresh_census = semantic_contract.build_corpus_context_with_census(
        root, status_basis=status_basis
    )
    states = {
        item.preflight.destination: _structural_candidate(
            root,
            item.preflight.destination,
            _place_origin_source(item.preflight.destination, item.preflight.source),
            before=before,
            status_basis=status_basis,
        )[0]
        for item in planned
    }
    return _judge_batch(root, before, states, operation=operation), before, states


def _holds_planned_bytes(root: Path, write: vault.PlannedWrite) -> bool:
    """Whether `write`'s page holds exactly the text this batch planned for it.

    A store-mode page is the store's, and its file is only a projection that lags the commit. The
    probe runs inside the write's own error handler, so any failure of it reads as "not proven
    written" and the write's own error is raised.
    """
    try:
        return isinstance(write.content, str) and (
            vault.read_bytes_without_pinning(Path(write.path), root)
            == write.content.encode("utf-8")
        )
    except Exception:  # noqa: BLE001 - a failed probe must not replace the error it runs under.
        return False


def _publish_creation_catalog(catalog_target: Any) -> None:
    """Advance the governance catalog after a creation's canonical bytes committed."""
    from .governance import catalog_publication

    try:
        catalog_publication.publish_markdown_batch(catalog_target)
    except catalog_publication.CatalogPublicationError as error:
        raise SemanticWriteError(
            "GOVERNANCE_CATALOG_PUBLICATION_UNCERTAIN",
            str(error),
        ) from error


def _commit_structural(
    root: Path,
    planned: Sequence[_PlannedCreation],
    *,
    shared_writes: tuple[vault.PlannedWrite, ...] = (),
    operation: str,
    status_basis: lifecycle_statuses.Basis,
    vocabulary_guards: tuple[vault.PathGuard | vault.DirectoryCensusGuard, ...] = (),
    judged: _Verdicts | None = None,
) -> tuple[tuple[CreationCommit, ...], Exception | None]:
    """Write structural creations in one canonical batch, under the caller's mutation guard.

    Structural and non-semantic creations honour the validity stamp inside the boundary
    (see `_structural_verdicts`). One creation and many share this implementation.

    Every raise comes before the batch is on disk. A failure after the write is returned
    beside the commits for the caller to report: a write that kept workspace state or that
    failed after its commit point, which leave no commits, or the catalog publication.
    """
    from .governance import catalog_publication

    results, catalog_corpus, catalog_states = _structural_verdicts(
        root, planned, operation=operation, status_basis=status_basis, judged=judged
    )
    writes = [*shared_writes, *(write for item in planned for write in item.auxiliaries)]
    auxiliary_writes = tuple(writes)
    primary_writes = [
        vault.PlannedWrite(
            root / item.preflight.destination,
            item.preflight.source,
            create_only=True,
            guard=vault.PathGuard.capture(
                root,
                item.preflight.destination,
                leaf_policy="absent",
            ),
        )
        for item in planned
    ]
    writes.extend(primary_writes)
    try:
        catalog_target = _prepare_creation_catalog_publication(
            root,
            before_corpus=catalog_corpus,
            semantic_states=catalog_states,
            writes=writes,
        )
    except catalog_publication.CatalogPublicationError as error:
        raise SemanticWriteError(
            "GOVERNANCE_CATALOG_PUBLICATION_BLOCKED",
            str(error),
        ) from error
    origin_guards = tuple(
        guard
        for item in planned
        for guard in _origin_commit_guards(root, item.preflight.origin_inputs, writes)
    )
    bound_origins = [
        item.preflight.origin_inputs for item in planned if item.preflight.origin_inputs is not None
    ]
    custody_refs = tuple(dict.fromkeys(reference for item in planned for reference in _custody_references(item.closure_plan, item.preflight.origin_inputs)))

    def validate_bound_origins() -> None:
        for bound in bound_origins:
            _validate_origin_inputs(root, bound)
        for reference in custody_refs:
            source_custody.require_publishable(root, reference)

    closure_guards = tuple(guard for item in planned for guard in item.closure_plan.required_guards)
    token = semantic_index.set_parent_states(
        {
            destination: semantic_index.from_semantic_page_state(state)
            for destination, state in catalog_states.items()
        }
    )
    try:
        from . import vocabulary_auxiliaries

        manifests = tuple(
            vocabulary_auxiliaries.seal(root, primary=primary, derived=item.derived)
            for item, primary in zip(planned, primary_writes, strict=True)
        )
        with contextlib.ExitStack() as custody:
            for item, primary in zip(planned, primary_writes, strict=True):
                custody.enter_context(source_custody.producing(root, _custody_references(item.closure_plan, item.preflight.origin_inputs),
                                                              owner="semantic_writes", locator=item.preflight.destination,
                                                              version=vault.content_hash(item.preflight.source), primary=primary))
            written = vault.batch_atomic_write(
                writes,
                vault_root=root,
                required_guards=(
                    *vocabulary_guards,
                    *origin_guards,
                    *closure_guards,
                ),
                _vocabulary_auxiliaries=manifests[0] if len(manifests) == 1 else manifests,
                _validate_prepared_bindings=validate_bound_origins if bound_origins or custody_refs else None,
            )
    except vault.PathGuardError as error:
        if error.code == "PATH_VARIANT_EXISTS":
            raise SemanticWriteError(error.code, error.reason) from error
        _recheck_origin_guards(root, origin_guards)
        vault.refuse_busy_if_planned_write_moved(
            root,
            (
                *vocabulary_guards,
                *origin_guards,
                *closure_guards,
                *(write.guard for write in primary_writes if write.guard is not None),
            ),
            auxiliary_writes,
        )
        if vault.any_guard_changed(root, vocabulary_guards):
            raise SemanticWriteError(
                "STALE_VOCABULARY_BINDING",
                "domain vocabulary changed during commit; validate a fresh draft",
            ) from error
        raise SemanticWriteError(
            "STALE_SEMANTIC_WRITE",
            "a concurrent write updated a shared auxiliary during commit; retry the operation",
        ) from error
    except vault.BatchWriteError as error:
        # The write kept workspace state and may have kept pages, so it is no refusal.
        return (), error
    except Exception as error:
        if any(_holds_planned_bytes(root, write) for write in primary_writes):
            # The write failed after its commit point, so the pages are written.
            return (), error
        raise
    finally:
        semantic_index.reset_parent_states(token)
    # A creation reports every written file but the other creations' own: its own files, the
    # batch's shared writes and any file the write adds. One creation reports them all.
    owned = [
        {Path(os.path.abspath(write.path)) for write in (*item.auxiliaries, primary)}
        for item, primary in zip(planned, primary_writes, strict=True)
    ]
    commits = []
    for item, own, result in zip(planned, owned, results, strict=True):
        others = set().union(*owned) - own
        paths = tuple(
            path.relative_to(root).as_posix()
            for path in written
            if Path(os.path.abspath(path)) not in others
        )
        commits.append(CreationCommit(item.preflight.applicability, True, paths, result, None))
    try:
        _publish_creation_catalog(catalog_target)
    except Exception as error:  # noqa: BLE001 - after the write a failure is reported, not refused
        return tuple(commits), error
    return tuple(commits), None


def _prepare_creation_catalog_publication(
    vault_root: Path,
    *,
    before_corpus: semantic_contract.SemanticCorpusContext | None,
    semantic_states: Mapping[str, semantic_contract.SemanticPageState],
    writes: Sequence[vault.PlannedWrite],
):  # noqa: ANN202 - private bridge returns the governance publication token
    """Prepare a creation successor from the retained semantic snapshot."""

    from .governance import graph_producer

    planned_writes = tuple(writes)

    def graph_replacement_provider():
        if before_corpus is None:
            raise graph_producer.GraphProducerError(
                "creation preflight did not retain its semantic corpus"
            )
        return graph_producer.replacements_for_planned_markdown(
            vault_root,
            before_corpus=before_corpus,
            writes=planned_writes,
            semantic_states=semantic_states,
        )

    return _prepare_markdown_catalog_publication(
        vault_root,
        writes=planned_writes,
        graph_replacement_provider=graph_replacement_provider,
    )


def _validate_derived_auxiliaries(
    auxiliaries: tuple[vault.PlannedWrite, ...] | list[vault.PlannedWrite],
    derived: tuple[tuple[str, vault.PlannedWrite], ...],
) -> None:
    """Require every declared derived output to be an exact planned auxiliary."""
    available = {
        (Path(write.path).absolute(), write.content)
        for write in auxiliaries
        if isinstance(write.content, str)
    }
    if any((Path(write.path).absolute(), write.content) not in available for _role, write in derived):
        raise SemanticWriteError("INVALID_AUXILIARY_WRITE", "derived auxiliary is not a planned writer output")


def _commit_creation(
    vault_root: Path,
    *,
    preflight: CreationPreflight,
    auxiliary_writes: tuple[vault.PlannedWrite, ...] | list[vault.PlannedWrite] = (),
    derived_auxiliary_writes: tuple[tuple[str, vault.PlannedWrite], ...] = (),
    relation_disposition: str | None = None,
    relation_review_hash: str | None = None,
    relation_review_reason: str | None = None,
    operation: str,
    predecessor_path: str | None = None,
    predecessor_content_hash: str | None = None,
    status_basis: lifecycle_statuses.Basis | None = None,
) -> CreationCommit:
    status_basis = status_basis or lifecycle_statuses.Basis(vault_root)
    root = Path(vault_root)
    relation_review_hash = _one_call_review_hash(
        draft_bound=preflight.draft_bound,
        disposition=relation_disposition,
        supplied_hash=relation_review_hash,
        reason=relation_review_reason,
        validation=preflight.creation_validation,
    )
    _refuse_blocked_creation(preflight)
    planned = _plan_creation(root, preflight, auxiliary_writes, derived_auxiliary_writes)
    closure_plan = planned.closure_plan
    auxiliaries = planned.auxiliaries
    derived_auxiliaries = planned.derived
    prepared: relation_review._PreparedCreationDraft | None = None
    if preflight.applicability == "full":
        assert preflight.draft_id is not None
        # Pre-boundary: parse/canonicalize + the preliminary structural and
        # relation-review validation. Any failure here raises before the
        # mutation boundary below is ever acquired. The span's one field
        # names whether the preflight's relation review was reused, a count.
        with call_spans.span("commit.relation_review_prepare", {}) as measured:
            prepared = relation_review.prepare_commit_creation_draft(
                root,
                path=preflight.destination,
                source=preflight.source,
                draft_id=preflight.draft_id,
                operation=operation,
                relation_disposition=relation_disposition,
                relation_review_hash=relation_review_hash,
                relation_review_reason=relation_review_reason,
                auxiliary_writes=auxiliaries,
                derived_auxiliary_writes=derived_auxiliaries,
                draft_token=preflight.draft_token,
                predecessor_path=predecessor_path,
                predecessor_content_hash=predecessor_content_hash,
                prevalidated=preflight.relation_attempt,
                provenance_server_at=preflight.provenance_server_at,
            )
            measured[prepared.preliminary_outcome] = 1
    with call_spans.span("commit.embedding_prewarm"):
        _prewarm_embeddings()
    from .writer_lease import active_manager, active_mutation_request_id

    with active_manager().mutation_guard(
        root,
        request_id=active_mutation_request_id(),
        operation=f"semantic_creation_{operation}_commit",
        holder_kind="command",
    ):
        if preflight.vocabulary_binding is not None:
            from . import vocabulary_resolution

            try:
                current_binding = vocabulary_resolution.binding_from_dict(
                    root, preflight.vocabulary_binding.as_dict()
                )
            except vocabulary_resolution.VocabularyResolutionError as error:
                raise SemanticWriteError(error.code, error.reason, details=error.details) from error
            if current_binding.as_dict() != preflight.vocabulary_binding.as_dict():
                raise SemanticWriteError(
                    "STALE_VOCABULARY_BINDING", "domain vocabulary changed; validate a fresh draft"
                )
            vocabulary_guards = (
                current_binding.registry_guard,
                current_binding.parent_guard,
            )
        else:
            vocabulary_guards = ()
        _enforce_closures(root, (planned,))
        if prepared is not None:
            from .governance import catalog_publication

            try:
                catalog_writes = [*prepared.auxiliaries]
                catalog_writes.append(
                    vault.PlannedWrite(
                        root / preflight.destination,
                        preflight.source,
                        create_only=True,
                    )
                )
                with call_spans.span("commit.catalog_prepare"):
                    catalog_target = _prepare_creation_catalog_publication(
                        root,
                        before_corpus=prepared.preliminary.before_corpus,
                        semantic_states={preflight.destination: prepared.preliminary.candidate},
                        writes=catalog_writes,
                    )
            except catalog_publication.CatalogPublicationError as error:
                raise SemanticWriteError(
                    "GOVERNANCE_CATALOG_PUBLICATION_BLOCKED",
                    str(error),
                ) from error
            # Its in-lock revalidation reports its outcome on the nested
            # `commit.relation_review_attempt` span.
            custody_refs = _custody_references(closure_plan, preflight.origin_inputs)
            custody_primary = vault.PlannedWrite(root / preflight.destination, preflight.source, create_only=True)
            def validate_custody_and_origins() -> None:
                if preflight.origin_inputs is not None:
                    _validate_origin_inputs(root, preflight.origin_inputs)
                for reference in custody_refs:
                    source_custody.require_publishable(root, reference)

            with call_spans.span("commit.relation_review"), source_custody.producing(
                root, custody_refs, owner="semantic_writes", locator=preflight.destination,
                version=vault.content_hash(preflight.source), primary=custody_primary,
            ):
                committed = relation_review.commit_prepared_creation_draft(
                    root,
                    prepared,
                    path=preflight.destination,
                    source=preflight.source,
                    operation=operation,
                    relation_disposition=relation_disposition,
                    relation_review_hash=relation_review_hash,
                    predecessor_path=predecessor_path,
                    predecessor_content_hash=predecessor_content_hash,
                    semantic_state=semantic_index.from_semantic_page_state(
                        preflight.semantic_state
                    ),
                    vocabulary_guards=vocabulary_guards,
                    closure_guards=closure_plan.required_guards,
                    origin_required_guards=_origin_commit_guards(
                        root, preflight.origin_inputs, catalog_writes
                    ),
                    _validate_prepared_bindings=validate_custody_and_origins if preflight.origin_inputs is not None or custody_refs else None,
                )
            _publish_creation_catalog(catalog_target)
            return CreationCommit(
                "full",
                True,
                committed.written_paths,
                committed.contract_result,
                committed,
                review_fields=committed.review_fields,
            )
        commits, failure = _commit_structural(
            root,
            (planned,),
            operation=operation,
            status_basis=status_basis,
            vocabulary_guards=vocabulary_guards,
        )
        if failure is not None:
            raise failure
        # A page the review never reaches has no use for review fields: drop them too.
        dropped = relation_review.check_review_fields(
            {
                "relation_disposition": relation_disposition,
                "relation_review_hash": relation_review_hash,
                "relation_review_reason": relation_review_reason,
            },
            False,
        )
        return replace(commits[0], review_fields=dropped)

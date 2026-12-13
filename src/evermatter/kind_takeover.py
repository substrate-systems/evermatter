"""The preview a save returns before a new heading spelling takes over existing headings.

A kind's key, heading alias or language label names a `##` heading; a plain alias names the kind only
where a caller passes a kind. Once saved, every stored heading in such a spelling becomes a unit of the
kind, and under a claim trait a claim. The save therefore returns this preview first, and commits only
when `review` carries its token.
"""

from __future__ import annotations

import hmac
import json
import sqlite3
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import call_spans
from . import semantic_language_registry as language
from .vocabulary.registry import RegistrySpec

if TYPE_CHECKING:
    from .vocabulary.instances import ProspectiveDefinition

#: How many example pages the preview names for each spelling.
EXAMPLE_PATHS = 5

PREVIEW_STATE = "takeover_preview"
_REVIEW_PREFIX = "ht1."


def added_spellings(
    before: language.SemanticLanguageRegistry, after: language.SemanticLanguageRegistry
) -> dict[str, tuple[str, str]]:
    """The spellings that capture more headings or give them new traits, by heading form.

    The heading resolver decides capture. A plain alias, which it never reads, and a reverted kind take
    nothing over; turning an alias into a heading alias, or restoring a reverted kind, does.
    """

    def captured_by(registry: language.SemanticLanguageRegistry, form: str) -> language.KindDefinition | None:
        resolution = registry.resolve_heading(form)
        # A scoped kind can still capture inside its scope when no page is given here.
        if resolution.resolved is not None or resolution.status == "scope_violation":
            if isinstance(resolution.definition, language.KindDefinition):
                return resolution.definition
        return None

    taken = {}
    for form, (_key, spelling) in language.written_headings(after).items():
        candidate = captured_by(after, form)
        if candidate is None:
            continue
        previous = captured_by(before, form)
        if (
            previous is None or previous.key != candidate.key
            or after.traits_of(candidate.key) - before.traits_of(previous.key)
            or (previous.projects and (not candidate.projects or candidate.projects - previous.projects))
            or (previous.page_types and (not candidate.page_types or candidate.page_types - previous.page_types))
        ):
            taken[form] = (candidate.key, spelling)
    return taken


def preview_for_save(
    vault_root: Path,
    *,
    spec: RegistrySpec,
    operation: str,
    change: object,
    before: language.SemanticLanguageRegistry,
    after: language.SemanticLanguageRegistry,
    taken: Mapping[str, tuple[str, str]],
    review: str | None,
) -> dict[str, Any] | None:
    """Return a preview when the caller owes review of the proposed heading changes."""
    from .governance import receipts
    from .vocabulary.registry import RegistryError

    rows, binding = _review_binding(vault_root, spec, operation, change, before, after, taken)
    try:
        token = _REVIEW_PREFIX + receipts.heading_preview_digest(vault_root, binding)
    except (OSError, RuntimeError, sqlite3.Error) as error:
        raise RegistryError(
            "REGISTRY_UNAVAILABLE: the heading preview cannot issue a review token; retry"
        ) from error
    if review is not None and hmac.compare_digest(review.encode("utf-8"), token.encode("ascii")):
        return None
    return {
        "subject": spec.name,
        "valid": True,
        "saved": None,
        "state": PREVIEW_STATE,
        "outcome": _sentence(rows),
        "takeover": rows,
        "review_token": token,
        "next_action": (
            "Nothing is saved yet. Tell the owner which headings these spellings take over. Send the same "
            "call with `review` set to this `review_token` when the owner agrees or has asked for this change."
        ),
    }


def _review_binding(
    vault_root: Path, spec: RegistrySpec, operation: str, change: object,
    before: language.SemanticLanguageRegistry, after: language.SemanticLanguageRegistry,
    taken: Mapping[str, tuple[str, str]],
) -> tuple[list[dict[str, Any]], bytes]:
    from .governance.principal import effective_principal
    from .vocabulary import instances

    configuration = instances.configuration(vault_root) if spec.binding_revision is not None else None
    rows = _takeover_rows(vault_root, before, after, taken, multiple_instances=bool(configuration and configuration["private"]))
    target = (spec.name, spec.instance_id, spec.binding_revision, spec.overlay(vault_root).relative_to(vault_root).as_posix())
    # Bind the impact shown to the owner, including whether the catalogue could count it.
    binding = json.dumps(
        ["heading_takeover_v1", operation, target, effective_principal().audience_id, before.content_hash, change, rows],
        ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str,
    ).encode("utf-8")
    return rows, binding


def heading_registry_for_preparation(arguments: Mapping[str, Any]) -> RegistrySpec | None:
    """The delta or restore door for the shared semantic-language overlay."""
    from .vocabulary import registry_specs

    subject, action = arguments.get("subject"), arguments.get("operation")
    if not isinstance(subject, str) or not isinstance(action, str):
        return None
    why = arguments.get("why")
    # nosemgrep: ep-word-membership -- the registry command's two mutation verbs.
    if action.strip().lower() not in ("save", "restore") or not isinstance(why, str) or not why.strip():
        return None
    spec = registry_specs().get(subject.strip().lower())
    return spec if spec is not None and spec.stem == language.CATEGORY_SPEC.stem else None


@call_spans.timed("preflight.heading_registry")
def prospective_change(
    vault_root: Path, base: RegistrySpec, arguments: Mapping[str, Any],
) -> ProspectiveDefinition | None:
    """Return the admitted registry input, leaving corpus work outside this short read."""
    from .governance import egress, receipts
    from .governance.principal import effective_principal
    from .vocabulary import contract, instances, registry

    who = effective_principal()
    if not egress.unrestricted_content_access(vault_root, who):
        return None
    scope = arguments.get("registry_scope")
    spec = instances.select(vault_root, base, scope, authoring=True)
    if contract.admission_refusal(vault_root, spec) is not None:
        return None
    before = registry.load(spec, vault_root)
    if before.content_hash != arguments.get("expected_hash"):
        return None
    action = arguments["operation"].strip().lower()
    if action == "restore":
        from . import registry_history

        version = arguments.get("version")
        if not isinstance(version, str) or contract.history_refusal(vault_root, spec) is not None:
            return None
        try:
            rendered = registry_history.read_version(vault_root, stem=spec.stem, version=version)
        except ValueError:
            # The guarded restore owns the refusal for an unavailable or pruned history version.
            return None
        candidate = spec.adapter.parse(rendered, registry.content_hash(rendered))
        review_inputs = [version, rendered]
    else:
        document, _touched, candidate, blocking, _removal, _notices = contract._candidate(
            vault_root, spec, before, arguments.get("proposal"),
        )
        if blocking:
            return None
        rendered = spec.adapter.render(document)
        review_inputs = [arguments.get("proposal"), rendered]
    if not language.changed_heading_forms(before.typed, candidate):
        return None
    taken = added_spellings(before.typed, candidate)
    review = arguments.get("review")
    if taken:
        if not isinstance(review, str) or not review.startswith(_REVIEW_PREFIX):
            return None
        _rows, binding = _review_binding(
            vault_root, spec, "restore" if action == "restore" else "delta", review_inputs,
            before.typed, candidate, taken,
        )
        if not receipts.heading_preview_matches(vault_root, binding, review.removeprefix(_REVIEW_PREFIX)):
            return None
    categories = instances.select(vault_root, language.CATEGORY_SPEC, scope, authoring=True)
    after = registry._build(categories, rendered)
    return instances.ProspectiveDefinition(categories, before, after)


def _takeover_rows(
    vault_root: Path,
    before: language.SemanticLanguageRegistry,
    after: language.SemanticLanguageRegistry,
    added: Mapping[str, tuple[str, str]],
    *,
    multiple_instances: bool,
) -> list[dict[str, Any]]:
    """The takeover preview for `added`, with the count and example pages read from the lexical store."""
    from . import memory_schema

    # The catalogue groups spellings before it selects a page's instance or kind scope.
    eligible = set() if multiple_instances else {
        form for form in added
        if before.resolve_heading(form).status != "scope_violation"
        and after.resolve_heading(form).status != "scope_violation"
    }
    counts = memory_schema.stored_heading_counts(vault_root, eligible, example_limit=EXAMPLE_PATHS) if eligible else {}
    rows = []
    for form, (kind, spelling) in sorted(added.items(), key=lambda item: item[1][1]):
        row: dict[str, Any] = {"spelling": spelling, "kind": kind, "traits": sorted(after.traits_of(kind))}
        if form not in eligible or isinstance(counts, str):
            reason = (
                "the catalogue does not separate headings for this vocabulary scope"
                if form not in eligible else counts
            )
            row |= {"headings": "unknown", "pages": "unknown", "example_paths": [], "unknown_because": reason}
        elif (count := counts.get(form)) is not None:
            row |= {"headings": count.headings, "pages": count.pages, "example_paths": list(count.example_paths)}
        else:
            row |= {"headings": 0, "pages": 0, "example_paths": []}
        rows.append(row)
    return rows


def _sentence(rows: list[dict[str, Any]]) -> str:
    """The sentence the agent repeats to the owner; an unknown count is never worded as none."""
    parts = []
    for row in rows:
        name = f"{row['spelling']!r} for {row['kind']}"
        if row["headings"] == "unknown":
            parts.append(f"{name}: how many stored headings it takes over is unknown ({row['unknown_because']})")
        elif row["headings"] == 0:
            parts.append(f"{name}: no stored heading uses this spelling, so nothing changes")
        else:
            parts.append(
                f"{name}: up to {_count(row['headings'], 'stored heading')} on up to {_count(row['pages'], 'page')}"
            )
    if any(row["headings"] not in (0, "unknown") for row in rows):
        return "Not saved yet; this change takes over existing `##` headings. " + "; ".join(parts) + "."
    if any(row["headings"] == "unknown" for row in rows):
        return "Not saved yet; this change may take over existing `##` headings. " + "; ".join(parts) + "."
    return "Not saved yet. " + "; ".join(parts) + "."


def _count(number: int, noun: str) -> str:
    return f"{number} {noun}" if number == 1 else f"{number} {noun}s"

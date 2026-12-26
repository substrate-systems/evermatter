"""The ``state.audit`` part of the read engine's frame: what an audit reads of the worker.

``common`` is what every audit reads: the worker's day, which pages the corpus takes, and how the report presents its
findings. Each group of checks in ``native/read-engine/src/audit/`` has a part and a module of its own here, and a frame
carries the parts of the groups that its call names. Each value comes from the registry, constant or function that
Python's own check uses. An audit also reads ``state.read``. One of contradictions, or of the relations that the pages
write, reads ``state.search`` too.
"""

from __future__ import annotations

import datetime
from collections.abc import Collection
from pathlib import Path
from typing import Any

#: What ``reviewed.rs`` answers: the findings that the review queue has too, the first two of them in one stage.
REVIEWED = frozenset({"unprocessed_source", "custody_source", "stale_review"})


def served_categories() -> frozenset[str]:
    """Every category that the engine answers, as each group's module names its own."""
    from . import read_engine_audit_contradictions_state as contradictions
    from . import read_engine_audit_dates_state as dates
    from . import read_engine_audit_fields_state as fields
    from . import read_engine_audit_indexes_state as indexes
    from . import read_engine_audit_links_state as links
    from . import read_engine_audit_outcomes_state as outcomes
    from . import read_engine_audit_pages_state as pages
    from . import read_engine_audit_recurring_state as recurring

    groups = (contradictions, dates, fields, indexes, links, outcomes, pages, recurring)
    return REVIEWED.union(*(group.CATEGORIES for group in groups))


def searches(categories: Collection[Any] | None, state: dict[str, Any]) -> bool:
    """Whether the engine reads ``state.search`` for these categories, whose ``audit_frame_state`` is ``state``. Without
    any the call asks for all."""
    from . import audit

    # `fields.rs` names the same four.
    named = {  # nosemgrep: ep-word-set -- the audit's own category names
        audit.OWNER_RELATION_MISSING, audit.RELATION_GENERIC_SHARE_CATEGORY, "relation_registry", "relation_debt"}
    return (not categories or "contradictions" in state or "reviewed" in state or bool(state.get("pages", {}).get("names"))
            or not named.isdisjoint(categories))


def granted_files(state: dict[str, Any]) -> list[str]:
    """The files beside the store that this ``audit_frame_state`` names, which a frame grants where they are there. Those
    of ``state.search`` are its own."""
    indexes = state.get("indexes", {})
    census = indexes.get("isolation", {})
    owners = ((state.get(group, {}).get("owner") or {}).get(name) for group, name in (("links", "file"), ("fields", "catalogue")))
    named = (*indexes.get("files", {}).values(), *(census.get(key) for key in ("vectors", "claims", "deferred", "images")), *owners)
    return list(dict.fromkeys(name for name in named if name))


def audit_frame_state(
    vault_root: Path | str, categories: Collection[Any] | None = None, today: datetime.date | None = None,
) -> dict[str, Any]:
    """The frame's ``state.audit`` for the categories of a call, or for every group without them, as an empty list asks.

    A save changes the registries and a switch of the process can change, so a caller builds it for each request.
    ``today`` is the day of a caller that counts by another clock than the worker's.
    """
    from . import read_engine_audit_contradictions_state as contradictions
    from . import read_engine_audit_dates_state as dates
    from . import read_engine_audit_fields_state as fields
    from . import read_engine_audit_indexes_state as indexes
    from . import read_engine_audit_links_state as links
    from . import read_engine_audit_outcomes_state as outcomes
    from . import read_engine_audit_pages_state as pages
    from . import read_engine_audit_recurring_state as recurring

    root = Path(vault_root)
    state = {"common": common_state()}
    if today is not None:
        state["common"]["today"] = today.isoformat()
    # Python takes an empty list for all of them too.
    named = {name for name in categories if isinstance(name, str)} if categories else None
    if named is None or named & dates.CATEGORIES:
        state["dates"] = dates.dates_state(root, dates.CATEGORIES if named is None else named)
    if named is None or named & indexes.CATEGORIES:
        state["indexes"] = indexes.indexes_state(root)
    if named is None or named & contradictions.CATEGORIES:
        day = datetime.date.fromisoformat(state["common"]["today"])
        state["contradictions"] = contradictions.contradictions_state(root, day)
    if named is None or named & links.CATEGORIES:
        state["links"] = links.links_state(root)
    if named is None or named & fields.CATEGORIES:
        state["fields"] = fields.fields_state(root, named)
    if named is None or named & (outcomes.CATEGORIES | recurring.OF_RECORDS):
        # What a collection claims stands with the observations that it takes in.
        observed = named is not None and named & recurring.OF_RECORDS
        state["outcomes"] = outcomes.outcomes_state(root, named | outcomes.CATEGORIES if observed else named)
    if named is None or named & pages.CATEGORIES:
        state["pages"] = pages.pages_state(root, named)
    if named is None or named & recurring.CATEGORIES:
        state["recurring"] = recurring.recurring_state(root, named)
    if named is None or named & REVIEWED:
        state["reviewed"] = _reviewed(root, named or REVIEWED, datetime.date.fromisoformat(state["common"]["today"]))
    return state


def _reviewed(root: Path, named: Collection[str], today: datetime.date) -> dict[str, Any]:
    """The ``reviewed`` part: what the queue sends for the reviews of the same findings."""
    from . import memory_refs, read_engine_queue_state, read_engine_suggest_state

    # The checks of a Source and of an old conclusion each read rules of their own.
    stale = read_engine_queue_state._stale(root, today) if "stale_review" in named else None  # noqa: SLF001
    return {
        "access": read_engine_suggest_state._access(root),  # noqa: SLF001
        "pages": read_engine_queue_state._pages(root),  # noqa: SLF001
        "backlog": read_engine_queue_state._backlog(root) if named & (REVIEWED - {"stale_review"}) else None,  # noqa: SLF001
        # Python's number for a page can be none that JSON has.
        "stale": stale if stale is None or stale["uses"] is not None else None,
        "reference": memory_refs.REF_PREFIX,
    }


def common_state() -> dict[str, Any]:
    """What an audit reads whatever its categories, for the vault that the process is bound to."""
    from . import (
        audit,
        document_containers,
        extraction_parts,
        kbdir,
        read_engine_client,
        request_budget,
        vault,
    )
    from .read_engine_review_state import _walk

    return {
        "today": datetime.date.today().isoformat(),
        "walk": _walk(),
        "corpus": {
            "part_prefix": extraction_parts._PART_PREFIX,  # noqa: SLF001
            # A page that selects a registry of its own has its status judged by that one.
            "withheld": [*read_engine_client.UNPORTED_HEADER_KEYS, "registry_scope"],
            "payload": document_containers._PAYLOAD_FOLDER_SUFFIX,  # noqa: SLF001
            "former": kbdir.bound().former,
            "overlay": vault.SCHEMA_OVERLAY_DIRNAME,
        },
        "every": list(audit.ALL_CATEGORIES),
        "budgeted": request_budget.current() is not None,
        "samples": audit.DEFAULT_LEGACY_SAMPLE_LIMIT,
        "most_samples": audit.MAX_LEGACY_SAMPLE_LIMIT,
        "backlog": audit._LEGACY_BACKLOG_CODE,  # noqa: SLF001
        "most_bytes": read_engine_client.MAX_REPLY_BYTES,
        # `_actionable_finding_sort_key`: the last one stands behind the others.
        "leading": ["semantic_malformed_unit", "semantic_category_governance", "relation_registry"],
    }

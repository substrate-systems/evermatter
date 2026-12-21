"""Stage attribution: how far each page a continuity case planted travelled before the answer.

A continuity case plants pages in one conversation and asks in another, and a miss can happen at any stage between
the write and the reply. For every planted ("gold") page this reader reports each stage it reached, in order:

``captured``    the page (or Records row) exists in the run's vault.
``indexed``     the lexical store holds a row for the page's path (``lexstore.page_content_hashes``). The embedding
                index is not read: a continuity case builds none (the case's ``embeddings`` flag, not set by these
                cases, is what builds one). A Records row has no page row: not applicable.
``eligible``    the context catalogue holds a task entry for the page, the pool recall's task lane draws its leads from.
                Append-only trees (Sources, Evidence) are never entries: a photograph Source stops at ``indexed``.
``surfaced``    a ``recall_context`` of the session served the page: the reply the actor read names it (its ref or
                path, as an exact substring: a lead, a slice entry, a map item), or a block of the served-context
                record does (slice, stance, standing rules, positions or any block a later release adds). The record
                keeps the blocks that carry refs but not the map's items, so either source counts. Deterministic.
``expanded``    the actor read it: a ``read_page`` call named it, or a ``search_memory`` or ``query_records`` result
                carried it.
``integrated``  the judge passed the answer against the key: the field a gold entry names in ``judged_by`` when it
                names one, else the case's whole verdict, which is then the case's stage and not the page's.

``captured`` through ``surfaced`` come from the vault and the product's own stores, so no model decides them. A stage
that cannot be read is ``None`` (unknown), never ``False``: an unread stage is not a miss. ``furthest`` is the last
stage of the unbroken run of reached stages from the start (stages that do not apply to the page are skipped);
``first_missing`` is the stage that broke the run, and None when an unread stage (listed in ``unread``) ended it.

The reader is pure: ``facts`` is what ``continuity_arm.py facts`` read from the product's stores, ``calls`` is the
actor's tool trace. Nothing here opens a store, so the same code reads a free probe and a paid run.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence

STAGES = ("captured", "indexed", "eligible", "surfaced", "expanded", "integrated")
#: The tools whose trace shows the actor opened or listed a page; a name may carry a server prefix.
READ_TOOL = "read_page"
LISTING_TOOLS = ("search_memory", "query_records")


def tool_name(call: Mapping) -> str:
    """The tool's own name, without the client's server prefix (``mcp__exomem__read_page`` is ``read_page``)."""
    return str(call.get("name") or "").rsplit("__", 1)[-1]


def served_ids(calls: Sequence[Mapping]) -> list[str]:
    """The ``served_context_id`` of every ``recall_context`` result in the trace, in call order.

    A result is the tool's JSON text; one that does not parse, or that has no id, serves none.
    """
    found = []
    for call in calls:
        if tool_name(call) != "recall_context" or not isinstance(call.get("result"), str):
            continue
        try:
            body = json.loads(call["result"])
        except ValueError:
            continue
        served = body.get("served_context_id") if isinstance(body, dict) else None
        if isinstance(served, str) and served:
            found.append(served)
    return found


def recall_replies(calls: Sequence[Mapping]) -> list[str]:
    """The result text of every ``recall_context`` call in the trace, in call order: what the actor read of memory's recall."""
    return [
        call["result"]
        for call in calls
        if tool_name(call) == "recall_context" and isinstance(call.get("result"), str)
    ]


def expanded(identifiers: Sequence[str], calls: Sequence[Mapping]) -> bool:
    """Whether the trace shows the actor opening the page, by any identifier the case planted for it.

    An identifier is a ref, a path or a record id, compared as an exact substring of the call's input (a read) or of
    its result (a search or a records query). Nothing here reads a word of the page's meaning.
    """
    for call in calls:
        name = tool_name(call)
        if name == READ_TOOL:
            text = json.dumps(call.get("input"), sort_keys=True, default=str)
        elif name in LISTING_TOOLS:
            text = str(call.get("result") or "")
        else:
            continue
        if any(identifier and identifier in text for identifier in identifiers):
            return True
    return False


def _prefix(
    stages: Mapping[str, bool | None], applicable: Sequence[str]
) -> tuple[str | None, str | None]:
    """``(furthest, first_missing)``: the last reached stage of the unbroken run from the start, and the stage that broke it.

    A stage that was not read (None) ends the run without being a miss: ``first_missing`` is then None, and the report
    lists the stage under ``unread``.
    """
    furthest = None
    for stage in STAGES:
        if stage not in applicable:
            continue
        if stages[stage] is True:
            furthest = stage
            continue
        return furthest, stage if stages[stage] is False else None
    return furthest, None


def attribute(
    gold: Sequence[Mapping],
    facts: Mapping[str, Mapping],
    *,
    calls: Sequence[Mapping] | None,
    served: Sequence[str] | None,
    integrated: bool | None | Mapping[str, bool | None],
    replies: Sequence[str] | None = None,
) -> dict:
    """Each gold page's stages, its furthest stage and the stage it stopped before.

    ``gold`` is the case's planted pages: ``{name, kind, path, ref, record_id?}``. ``facts[name]`` is what the arm
    read: ``captured``, ``indexed`` and ``eligible`` (true, false or None), ``blocks`` (the served-context ids that
    named the page, each with the blocks it sat in) and ``media_job``. ``calls`` is the actor's trace, or None when
    nobody played the case (a free probe), and ``served`` the served-context ids of the session, or None when they
    could not be read. ``replies`` is the text of the session's own recall replies (a free probe has no trace to read
    them from), or None when unread. ``integrated`` is the judge's verdict on the case, or None, or that verdict for
    each gold page by name.
    """
    report = {}
    for page in gold:
        found = facts[page["name"]]
        named = found.get("blocks") or {}
        applicable = [stage for stage in STAGES if found.get(stage, True) != "not_applicable"]
        identifiers = found.get("identifiers") or [
            page.get("ref"),
            page.get("path"),
            page.get("record_id"),
        ]
        # `surfaced` is what the session's own recalls served; a recall made by another session never counts.
        # A record that could not be read (None) says nothing: no unless every record was read and none named the page.
        if served is None:
            by_record = None
        elif any(named.get(served_id) for served_id in served):
            by_record = True
        elif any(served_id in named and named[served_id] is None for served_id in served):
            by_record = None
        else:
            by_record = False
        by_reply = (
            None
            if replies is None
            else any(i and i in reply for reply in replies for i in identifiers)
        )
        # Either source naming the page is a yes; a no needs every source that was read to say no.
        surfaced = (
            True
            if by_record or by_reply
            else (None if by_record is None and by_reply is None else False)
        )
        stages = {
            "captured": found["captured"],
            "indexed": found["indexed"],
            "eligible": found["eligible"],
            "surfaced": surfaced,
            "expanded": None if calls is None else expanded(identifiers, calls),
            "integrated": integrated.get(page["name"])
            if isinstance(integrated, Mapping)
            else integrated,
        }
        reached = [stage for stage in STAGES if stages[stage] is True]
        furthest, first_missing = _prefix(stages, applicable)
        report[page["name"]] = {
            "stages": {stage: stages[stage] for stage in STAGES if stage in applicable},
            "furthest": furthest,
            "first_missing": first_missing,
            "unread": [stage for stage in STAGES if stage in applicable and stages[stage] is None],
            # A stage reached after a missed one (served by name without ever being eligible) is real evidence.
            "out_of_order": [stage for stage in reached if _after(stage, first_missing)],
            # Which recall served it and in which blocks: a running session's later recall can serve what its first did not.
            "surfaced_by_recall": {
                served_id: named[served_id] for served_id in served or () if named.get(served_id)
            },
            "named_in_reply": by_reply,
            "media_job": found.get("media_job"),
            "catalogue_pending": found.get("pending"),
        }
    return report


def _after(stage: str, first_missing: str | None) -> bool:
    return first_missing is not None and STAGES.index(stage) > STAGES.index(first_missing)

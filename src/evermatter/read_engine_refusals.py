"""The refusals that the Rust read engine gives, worded here by the functions that word them for the worker.

The engine proves on its own snapshot that a refusal is due. It holds none of the words, because a refusal names the
tools of the surface that asked and spells its fields as that surface does.

The door shows no refusal of the engine to anybody (``refused`` in `read_door_serve`): the worker reads again. A
refusal names no record that decided it, so a door that showed one would first have to ask for the release of the page
or the collection that it rests on.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from . import agent_refusal, cli_ops, collection_refs, query_data, record_formats, record_governance
from . import structured_collections as collections

#: What stands for the name of the unknown column in its refusal: the engine finds which one it is.
FIELD_MARK = "<field>"
#: What stands there for the list of the columns that the collection has.
FIELDS_MARK = "<fields>"


def _shown(refusal: Exception, args: Mapping[str, Any], command: str = "record_memory") -> dict[str, str] | None:
    """The refusal of a call of ``command`` as MCP shows it; None where it says more than code and message."""
    public = cli_ops.public_refusal(refusal)
    if public is None:
        return None
    shown = agent_refusal.reply(
        public, refusal, command=command, called=args, parameters=(), write=False, full=False, envelope={})
    block = shown.get("error")
    return block if shown.keys() == {"error"} and block.keys() == {"code", "message"} else None


def page_refusals(args: Mapping[str, Any]) -> dict[str, dict[str, str] | None]:
    """The refusals that a read of a page can earn, by what is wrong with it (``Refusals`` in
    ``native/read-engine/src/read.rs``)."""
    from . import commands, context_views

    refusals = {}
    if args.get("more") is not None:
        refusals["continuation"] = _shown(context_views.invalid_continuation(), args, "read_memory")
    options = args.get("options")
    if isinstance(options, Mapping) and (offset := options.get("offset")):
        try:
            commands._refuse_unused_offset({}, offset)  # noqa: SLF001
        except ValueError as error:
            refusals["offset"] = _shown(error, args, "read_memory")
    return refusals


def _worded(
    error: collections.CollectionError | query_data.QueryDataError, args: Mapping[str, Any],
) -> dict[str, str] | None:
    """`_shown` for an error as `record_memory` turns it into its refusal."""
    if isinstance(error, collections.CollectionError):
        remediation = collections.collection_remediation(error)
        return _shown(cli_ops.OpError(error.code, error.reason, remediation, details=dict(error.details)), args)
    return _shown(cli_ops.OpError(error.code, error.reason), args)


def records_refusals(root: Path, args: Mapping[str, Any]) -> dict[str, dict[str, str] | None]:
    """The refusals that a lookup of a title or a query can earn, by what is wrong with it (``Refusals`` in
    ``native/read-engine/src/records.rs``)."""
    refusals = {"collection": _unknown_collection(root, args)}
    if args.get("action") != "query":
        return refusals
    if any(args.get(name) for name in ("filters", "columns", "sort_by", "date_column", "aggregate")):
        undeclared = record_formats.undeclared_field(FIELD_MARK)
        refusals["field"] = _worded(record_governance._listing_columns(undeclared, FIELDS_MARK), args)  # noqa: SLF001
    aggregate = args.get("aggregate")
    if isinstance(aggregate, str) and aggregate.strip() and not record_formats.is_profile_aggregate(aggregate):
        try:
            query_data._aggregate([], aggregate, None)  # noqa: SLF001
        except query_data.QueryDataError as error:
            refusals["aggregate"] = _worded(error, args)
    if isinstance(continuation := args.get("continuation"), str):
        try:
            record_formats.flat_resume(continuation)
        except collections.CollectionError as error:
            refusals["continuation"] = _worded(error, args)
    return refusals


def _unknown_collection(root: Path, args: Mapping[str, Any]) -> dict[str, str] | None:
    """The refusal of a call whose ``collection`` is a title that no collection carries, or None where the title alone
    does not settle it.

    In the root layout a query judges such a title as a path next (`structured_collections.resolve_collection`), and the
    judgement of a path can leave a receipt, so the worker makes it.
    """
    selector = args.get("collection")
    if not collection_refs.names_a_title(selector) or not (raw := selector.strip()):
        return None
    if args.get("action") == "find_title":
        from .collection_store import title_lookup
        from .query_engine import route

        absent = title_lookup.no_collection()
        found = route.details(absent)
        return _shown(cli_ops.OpError(absent.code, absent.message, found["repair"], details=found), args)
    if collections._reference_key(root, raw) is not None:  # noqa: SLF001
        return None
    return _worded(collections._spelling_reference_error(raw), args)  # noqa: SLF001

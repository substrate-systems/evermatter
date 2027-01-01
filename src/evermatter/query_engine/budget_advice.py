"""What a query that ran past its profile's bounds can do next, named only where it works.

A row query runs under the interactive profile alone: analytics serves ``group_by`` and ``aggregates``, and one SQL
``SELECT`` where the SQL mode is on.
"""

from __future__ import annotations

from .errors import QueryError, RecordVisitLimit

_NARROWER = {False: "Narrow where or the local-day window, or lower page.limit.",
             True: "Narrow where or the local-day window, or coarsen the bucket."}


def wider_rows() -> str:
    """How the same rows read past the interactive profile's bounds."""
    from . import governed_sql

    if governed_sql.availability_error() is None:
        return ("A JSON row query runs only under the interactive profile. The same rows read as one SELECT: "
                'query {"version": 1, "sql": "<one SELECT>", "execution_profile": "analytics"}.')
    return ("A JSON row query runs only under the interactive profile; execution_profile analytics serves only "
            "group_by and aggregates.")


def rows_profile() -> QueryError:
    """The refusal of a JSON row query that asks for another profile than interactive."""
    return QueryError("QUERY_UNSUPPORTED", "row pages run under the interactive profile",
                      repair=f"Remove execution_profile, or set it to interactive. {wider_rows()}")


def explain(error: QueryError, raw, limits) -> None:
    """Give ``error`` of the JSON query ``raw`` the bound it passed and a repair that this query accepts.

    Every refusal but the two budget ones, and one that already names its own repair, stays as it is.
    """
    timed_out = error.code == "QUERY_TIMEOUT"
    if (not timed_out and error.code != "QUERY_COST_LIMIT") or error.repair is not None \
            or getattr(error, "finding", None) is not None:
        return
    if timed_out:
        error.message = f"the query passed the {limits.profile} profile's {limits.timeout_ms:,} ms of work, or its wait limit"
    elif isinstance(error, RecordVisitLimit):
        error.message = f"the query needs more than {limits.max_row_visits:,} row visits, the {limits.profile} profile's limit"
    grouped = isinstance(raw, dict) and bool(raw.get("aggregates") or raw.get("group_by"))
    if not grouped:
        wider = wider_rows()
    elif limits.profile == "interactive":
        wider = 'Or send the same query with "execution_profile": "analytics".'
    else:
        wider = ""  # analytics has the widest bounds, so only a narrower query passes
    error.repair = f"{_NARROWER[grouped]} {wider}".strip()

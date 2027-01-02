"""Query refusals, importable without the store libraries the query runtime loads."""

from __future__ import annotations


class QueryError(RuntimeError):
    """A bounded query refusal without physical store diagnostics."""

    def __init__(self, code: str, message: str = "collection query could not complete", *,
                 progress: dict | None = None, repair: str | None = None) -> None:
        self.code = code
        self.message = message
        # A repair that depends on the request, in place of the code's fixed one.
        self.repair = repair
        # A refusal that ends on its own reports how far it has come (QUERY_REBUILDING).
        self.progress = progress
        super().__init__(f"{code}: {message}")


class RowVisitLimit(QueryError):
    """The query needs more row visits than its profile allows."""

    def __init__(self) -> None:
        super().__init__("QUERY_COST_LIMIT")


class RecordVisitLimit(RowVisitLimit):
    """The Records request has insufficient row visits for another scan."""

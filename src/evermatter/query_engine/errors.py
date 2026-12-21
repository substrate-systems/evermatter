"""Query refusals, importable without the store libraries the query runtime loads."""

from __future__ import annotations


class QueryError(RuntimeError):
    """A bounded query refusal without physical store diagnostics."""

    def __init__(self, code: str, message: str = "collection query could not complete", *,
                 progress: dict | None = None, repair: str | None = None, retryable: bool | None = None,
                 diagnostics: dict | None = None) -> None:
        self.code = code
        self.message = message
        # A repair that depends on the request, in place of the code's fixed one.
        self.repair = repair
        # Whether the same request can succeed later, when the request decides it in place of the code.
        self.retryable = retryable
        # Facts for an operator, such as the budget that ran out, kept out of the sentence a caller repeats.
        self.diagnostics = diagnostics
        # A refusal that ends on its own reports how far it has come (QUERY_REBUILDING).
        self.progress = progress
        super().__init__(f"{code}: {message}")


class RecordVisitLimit(QueryError):
    """The Records request has insufficient row visits for another scan."""

    def __init__(self) -> None:
        super().__init__("QUERY_COST_LIMIT")

"""The record queries that the engine never answers (design D10 of ``move-the-evermatter-core-to-rust``).

Their arguments alone say it, so they go to the worker before the read door waits for a save, a place or the engine.
"""

from __future__ import annotations

from typing import Any

COMMAND = "record_memory"
#: The arguments that the engine reads (``Args`` in ``native/read-engine/src/records.rs``), by the action that takes them.
_READ = {  # nosemgrep: ep-word-set -- this command's own argument names
    "query": frozenset({
        "action", "collection", "filters", "columns", "sort_by", "descending", "date_from", "date_to", "date_column", "limit",
        "continuation", "detail", "aggregate"}),
    "find_title": frozenset({"action", "collection", "title", "limit"}),
}


def known_refusal(arguments: dict[str, Any]) -> str | None:
    """Why this call goes back whatever the vault holds, or None. ``native/test_query_records_parity.py`` holds each
    answer against the engine's own. What only the collection shows, such as an unknown column, is not known here."""
    given = {name: value for name, value in arguments.items() if value is not None and value is not False}
    if given == {"action": "inspect"}:
        # The worker counts the notes that wait for a row from what it keeps in memory, and says null when that missed a
        # save. The door sees only the last state on disk, which looks whole.
        return "full_list"
    action = given.get("action")
    if action not in _READ:
        return "args_unported"
    if action == "query" and _runs(given.get("query")):
        return None if len(given) == 2 else "args_unported"  # Python takes a statement alone.
    if beyond := sorted(given.keys() - _READ[action]):
        return f"args_unported_{beyond[0]}" if action == "query" else "args_unported"
    return "args_unported_detail" if given.get("detail", "full") != "full" else None


def copies_stand(writer: Any, reply: dict[str, Any]) -> bool:
    """Whether Python would find the copies that the answer to a statement names as kept. Where it would keep a new one,
    the worker answers, and the next statement over the same columns finds the copy."""
    from .collection_store.connection import CommitMoved
    from .query_engine import governed_sql, runtime

    try:
        return governed_sql.copies_stand(writer, reply["sources"], profile=reply["execution_profile"], production=True)
    except (CommitMoved, runtime.QueryError):
        return False


def _runs(query: Any) -> bool:
    """Whether the engine runs this query: a statement of the caller's, where Python runs one too."""
    from .query_engine import governed_sql, validation

    return (validation.sql_requested(query) and query.get("mode", "execute") == "execute"
            and governed_sql.availability_error() is None)

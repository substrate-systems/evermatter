"""The fields that differ between two correct answers to the same case, and the sinks that no engine writes.

Both lists are closed sets fixed by Evermatter's own reply and storage schema, each entry with the reason
it differs, and `normalise` is the only place a reply is altered before it is compared. A field belongs
here when two Python calls on one untouched vault already differ in it (measured with every public case
run twice). A field that differs because the vault's state moved between two calls does not: that is a
diff or a case ordering to fix, not noise.
"""

from __future__ import annotations

import re
from typing import Any

#: The second in which a rendered collection was written, wherever a reply states it: each process writes its own.
CLOCK = re.compile(r'(generated_at[\\": ]+)[0-9T:.-]+Z')  # nosemgrep: ep-word-regex -- one field's own form

Path = tuple[str, ...]

COLLAPSED = "[]"

# The journals that the door's read paths append to (the query log's own files).
_JOURNALS = ("log:queries.jsonl", "log:reads.jsonl", "log:activations.jsonl")


def _at(*parts: str) -> Path:
    return parts


def _journal_rows(field: str, reason: str) -> dict[Path, str]:
    """One declaration of ``field`` for every journal that carries it."""
    return {_at("intents", sink, COLLAPSED, *field.split(".")): reason for sink in _JOURNALS}


# A reply is compared under "reply", the recorded write intents under "intents".
VOLATILE: dict[Path, str] = {
    _at("reply", "served_context_id"): "minted fresh for every recall turn; the recall receipt stores it",
    _at("reply", "disk_warning"): "states the host's free disk space at the moment of the call",
    _at("reply", "observed_at"): "the moment the map was drawn",
    _at("reply", "generated_at"): "the moment the plan was read",
    _at("reply", "records", "entries", COLLAPSED, "read_at"): "the wall-clock second the collection was read",
    # Served-context rows (recall): one row per served turn, keyed and stamped by the writer.
    _at("intents", "state:.served-context.sqlite", COLLAPSED, "insert", "id"): "the served-context id, minted per turn",
    _at("intents", "state:.served-context.sqlite", COLLAPSED, "insert", "timestamp"): "the write's wall-clock stamp",
    # Working-set heat rows (read): the table allocates the sequence and the writer stamps the clock.
    _at("intents", "state:.working-set-heat.sqlite", COLLAPSED, "insert", "seq"): "allocated by the table at insert",
    _at("intents", "state:.working-set-heat.sqlite", COLLAPSED, "insert", "ts_ns"): "the write's wall-clock stamp",
    _at("intents", "state:.working-set-heat.sqlite", COLLAPSED, "insert", "value"): "the heat generation counter, moved by every insert",
    _at("intents", "state:.working-set-heat.sqlite", COLLAPSED, "delete", "seq"): "allocated by the table at insert",
    _at("intents", "state:.working-set-heat.sqlite", COLLAPSED, "delete", "value"): "the heat generation counter, moved by every insert",
    # Journal rows (queries, reads, activations): every call appends one, minted and stamped by its writer.
    **_journal_rows("request_id", "minted per call"),
    **_journal_rows("ts", "the call's wall-clock stamp"),
    **_journal_rows("ts_utc", "the call's wall-clock stamp"),
    _at("intents", "log:activations.jsonl", COLLAPSED, "duration_ms"): "the call's measured run time",
    _at("intents", "log:activations.jsonl", COLLAPSED, "budget", "remaining_ms"): "the time left of the call's budget when it ended",
    _at("intents", "log:activations.jsonl", COLLAPSED, "task_context_guard", "ms"): "the measured run time of one stage",
    _at("intents", "log:activations.jsonl", COLLAPSED, "spans"): (
        "the per-stage timing trace; which stages appear depends on how warm the process's caches are"
    ),
    # Governance events (one file per instance and month) chain by hash over a minted id and a stamp.
    _at("intents", "governance:events", COLLAPSED, "event_id"): "minted per event",
    _at("intents", "governance:events", COLLAPSED, "timestamp"): "the event's wall-clock stamp",
    _at("intents", "governance:events", COLLAPSED, "hash"): "covers the minted id and the stamp",
    _at("intents", "governance:events", COLLAPSED, "prev"): "the previous event's hash, which covers a minted id and a stamp",
    _at("intents", "state:.governance.sqlite", COLLAPSED, "insert", "observed_hash"): "the hash of the latest event it observed",
    _at("intents", "state:.governance.sqlite", COLLAPSED, "delete", "observed_hash"): "the hash of the latest event it observed",
}

# Sinks that the door writes around every call, whichever side serves it, so an engine's reply never carries them.
DOOR_OWNED_SINKS: dict[str, str] = {
    "ledger:ledger.jsonl": (
        "the door's middleware appends one call-ledger row, with this process's timings, session and hash chain, "
        "to every call whichever side serves it"
    ),
}


def _minute(stamp: str) -> str:
    """The `HH:MM` of an ISO stamp, as a summary sentence writes it."""
    return stamp[11:16]


def _declared(path: Path) -> bool:
    """Whether ``path`` is declared volatile; a sink in a per-instance, per-month directory counts as its kind."""
    if len(path) > 1 and path[0] == "intents":
        path = (path[0], path[1].split("/", 1)[0], *path[2:])
    return path in VOLATILE


def _strip(value: Any, path: Path) -> Any:
    if isinstance(value, dict):
        stripped = {key: _strip(item, (*path, key)) for key, item in value.items() if not _declared((*path, key))}
        read_at, summary = value.get("read_at"), value.get("summary")
        if isinstance(read_at, str) and isinstance(summary, str) and _minute(read_at) in summary:
            # A records entry's summary says "read at HH:MM UTC": the sibling `read_at` names that minute.
            stripped["summary"] = summary.replace(_minute(read_at), "<read minute>")
        if path == ("reply",) and isinstance(rendered := value.get("rendered"), str):
            stripped["rendered"] = CLOCK.sub(r"\1", rendered)
        return stripped
    if isinstance(value, list):
        return [_strip(item, (*path, COLLAPSED)) for item in value]
    return value


def normalise(view: dict[str, Any]) -> dict[str, Any]:
    """A case's comparable view with every declared volatile field and door-owned sink removed."""
    intents = {sink: rows for sink, rows in (view.get("intents") or {}).items() if sink not in DOOR_OWNED_SINKS}
    return _strip({**view, "intents": intents}, ())

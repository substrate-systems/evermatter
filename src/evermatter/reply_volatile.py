"""The fields that differ between two correct answers to the same case, and the sinks that no engine writes.

Both lists are closed sets fixed by Evermatter's own reply and storage schema, each entry with the reason
it differs, and `normalise` is the only place a reply is altered before it is compared. A field belongs
here when two Python calls on one untouched vault already differ in it (measured with every public case
run twice). A field that differs because the vault's state moved between two calls does not: that is a
diff or a case ordering to fix, not noise.
"""

from __future__ import annotations

import datetime as dt
import hmac
import json
import re
from collections.abc import Callable
from typing import Any

Path = tuple[str, ...]
Window = tuple[float, float]  # the start and end of this answer, in Unix seconds
Signed = Callable[[str], str]  # the signature that Python puts over the body of a next-page token

COLLAPSED = "[]"

# The journals that the door's read paths append to (the query log's own files).
_JOURNALS = ("log:queries.jsonl", "log:reads.jsonl", "log:activations.jsonl")


def _at(*parts: str) -> Path:
    return parts


def _journal_rows(field: str, reason: str) -> dict[Path, str]:
    """One declaration of ``field`` for every journal that carries it."""
    return {_at("intents", sink, COLLAPSED, *field.split(".")): reason for sink in _JOURNALS}


# The coverage of a connected collection, whose two clock fields count only while they follow from its `last_success`.
_COVERAGE = _at("reply", "coverage")

# A reply is compared under "reply", the recorded write intents under "intents".
VOLATILE: dict[Path, str] = {
    _at("reply", "served_context_id"): "minted fresh for every recall turn; the recall receipt stores it",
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


def _declared(path: Path) -> bool:
    """Whether ``path`` is declared volatile; a sink in a per-instance, per-month directory counts as its kind."""
    if len(path) > 1 and path[0] == "intents":
        path = (path[0], path[1].split("/", 1)[0], *path[2:])
    return path in VOLATILE


def _instant(stamp: Any) -> dt.datetime | None:
    """Only the fixed-width UTC seconds that the two readers write."""
    if not isinstance(stamp, str) or len(stamp) != 20:
        return None
    try:
        when = dt.datetime.fromisoformat(stamp)
    except ValueError:
        return None
    return when if when.strftime("%Y-%m-%dT%H:%M:%SZ") == stamp else None


def _observed(stamp: Any, window: Window | None) -> bool:
    when = _instant(stamp)
    return window is not None and when is not None and int(window[0]) <= when.timestamp() <= int(window[1])


def _age_follows(coverage: dict[str, Any], window: Window | None) -> bool:
    computed = coverage.get("computed_at")
    if not _observed(computed, window):
        return False
    last, age = coverage.get("last_success"), coverage.get("last_success_age_seconds")
    if last == "unknown":
        return age == "unknown"
    succeeded = _instant(last)
    return succeeded is not None and type(age) is int and age == (_instant(computed) - succeeded).total_seconds()


def _rendered(text: str, window: Window | None) -> str | list[str]:
    """Only the header written by record_formats._render_query. Keep all other bytes, even another stamp."""
    if window is None:
        return text
    if text.startswith("{"):
        try:
            view = json.loads(text)
        except ValueError:
            return text
        if view.get("derived") is not True or not {"collection_id", "snapshot", "query", "source_hashes", "rows"} <= view.keys():
            return text
        # A re-serialisation must lose nothing, including duplicate keys and presentation order.
        if json.dumps(view, ensure_ascii=False, separators=(",", ":")) != text:
            return text
        stamp = view.get("generated_at")
    else:
        lines = text.split("\n", 8)
        markdown = lines[0] == "---"
        header = lines[1:] if markdown else lines
        prefix = "" if markdown else "# "
        if len(header) < 6 or header[5] != prefix + "derived: true" or markdown and header[6:7] != ["---"]:
            return text
        if not all(line.startswith(prefix + key + ": ") for line, key in zip(
                header[:5], ("collection_id", "snapshot", "source_hashes", "query", "generated_at"), strict=True)):
            return text
        stamp = header[4].removeprefix(prefix + "generated_at: ")
    if not isinstance(stamp, str) or not stamp.endswith("Z"):
        return text
    try:
        when = dt.datetime.fromisoformat(stamp)
    except ValueError:
        return text
    if when.isoformat().replace("+00:00", "Z") != stamp or not window[0] <= when.timestamp() <= window[1]:
        return text
    if text.startswith("{"):
        view["generated_at"] = None
        return [json.dumps(view, ensure_ascii=False, separators=(",", ":"))]
    lines[4 + int(markdown)] = prefix + "generated_at: "
    return ["\n".join(lines)]


def align_warnings(left: Any, right: Any, windows: tuple[Window | None, Window | None]) -> None:
    """Align the two readings of disk_report.warning on the comparison copies. Keep every cause and threshold."""
    if not isinstance(left, dict) or not isinstance(right, dict):
        return
    one, two = left.get("disk_warning"), right.get("disk_warning")
    if not isinstance(one, str) or not isinstance(two, str) or one == two:
        return
    free = re.compile(r"^Evermatter's disk has (?:under 0[.]1|[0-9]+(?:[.][0-9])?) GiB free")  # nosemgrep: ep-word-regex -- disk_report format
    if free.match(one) and free.match(two):
        one, two = free.sub("", one), free.sub("", two)
    age = re.compile(r"(?:^| )A queued save has waited ([0-9]+) minutes[.]\Z")  # nosemgrep: ep-word-regex -- disk_report format
    first, second = windows
    if first and second and (a := age.search(one)) and (b := age.search(two)):
        # A whole-minute age implies a range of possible enqueue times. The ranges must overlap.
        delta = (int(b[1]) - int(a[1])) * 60
        if second[0] - first[1] - 60 < delta < second[1] - first[0] + 60:
            one, two = one[:a.start(1)], two[:b.start(1)]
    if one == two:
        right["disk_warning"] = left["disk_warning"]


def align_places(left: Any, right: Any, windows: tuple[Window | None, Window | None], signed: Signed | None) -> None:
    """Align the next-page tokens of two parts of a view on the comparison copies, when they hold one place and only the
    clock moved between them: each was made while its own reply was, and Python's own key made both signatures.

    Two tokens of the same second hold the same bytes, so between those every difference counts."""
    if signed is None or not all(isinstance(view, dict) and "generation" in view for view in (left, right)):
        return
    one, two = (_place(view.get("continuation"), window, signed)
                for view, window in zip((left, right), windows, strict=True))
    if one is not None and two is not None and one[0] != two[0] and one[1] == two[1]:
        right["continuation"] = left["continuation"]


def _place(token: Any, window: Window | None, signed: Signed) -> tuple[int, str] | None:
    """When a token was made (`context_views._mint`), and the place that it holds as text. None for a token of another
    form or with another signature, and for one that was not made in this window."""
    if window is None or not isinstance(token, str):
        return None
    try:
        body, _, mac = token.partition(".")
        place = json.loads(bytes.fromhex(body))
        good = hmac.compare_digest(mac.encode("ascii"), signed(body).encode("ascii"))
    except ValueError:
        return None
    made = place.get("minted") if isinstance(place, dict) else None
    if not good or type(made) is not int or not int(window[0]) <= made <= int(window[1]):
        return None
    return made, json.dumps({**place, "minted": None}, sort_keys=True)


def _strip(value: Any, path: Path, window: Window | None) -> Any:
    if isinstance(value, dict):
        stripped = {key: _strip(item, (*path, key), window) for key, item in value.items()
                    if not _declared((*path, key))}
        # Keep presence. Tag literal values separately so no malformed value can stand for a valid clock.
        if path == _COVERAGE:
            valid = _age_follows(value, window)
            for key in ("computed_at", "last_success_age_seconds"):
                if key in value:
                    stripped[key] = [] if valid else [value[key]]
        if path == ("reply", "records", "entries", COLLAPSED) and "read_at" in value:
            stamp, summary = value["read_at"], value.get("summary")
            valid = _observed(stamp, window)
            stripped["read_at"] = [] if valid else [stamp]
            if "summary" in value and not isinstance(summary, str):
                stripped["summary"] = {"literal": summary}
            if valid and isinstance(summary, str):
                phrase = f", read at {stamp[11:16]} UTC"
                if summary.count(phrase) == 1:
                    stripped["summary"] = summary.split(phrase)
        if path == ("reply",):
            if "rendered" in value:
                text = value["rendered"]
                stripped["rendered"] = _rendered(text, window) if isinstance(text, str) else {"literal": text}
        return stripped
    if isinstance(value, list):
        return [_strip(item, (*path, COLLAPSED), window) for item in value]
    return value


def normalise(view: dict[str, Any], *, observed: Window | None = None) -> dict[str, Any]:
    """Without an observation interval there is no evidence that unequal stamps came from the clock."""
    intents = {sink: rows for sink, rows in (view.get("intents") or {}).items() if sink not in DOOR_OWNED_SINKS}
    return _strip({**view, "intents": intents}, (), observed)

"""One retired collection and its successor, and each way to read them, for every reader that has to know retirement.

``fill`` makes the vault through the public tools alone, by the ``call(tool, arguments)`` that it is given, so the same
collections serve a test in one process and one of the real service. A merge retires ``RETIRED`` and leaves its rows in
place, so a reader that does not know retirement offers its row a second time beside the copy that ``KEPT`` took.

``READS`` names each way to read. ``Read.retired`` says whether a reply treats ``RETIRED`` as retired. It is False for the
same read before the merge and after ``restore``, so no test passes on a reply that never named the collection.
"""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

Call = Callable[[str, dict[str, Any]], dict[str, Any]]

RETIRED, RETIRED_TITLE = "0c0c0c0c-0000-4000-8000-000000000c01", "Quay visits"
KEPT, KEPT_TITLE = "0c0c0c0c-0000-4000-8000-000000000c02", "Harbour visits"
RETIRED_REF, KEPT_REF = f"evermatter://memory/{RETIRED}", f"evermatter://memory/{KEPT}"
#: The row that the merge copies, and one that only the successor holds.
MOVED_ROW, KEPT_ROW = "Survey the fairway buoy", "Paint the harbour crane"
WHY = "Keep one list of visits"


def _path(title: str) -> str:
    return f"Knowledge Base/Records/{title}/_collection.md"


def manifest(collection_id: str, title: str) -> str:
    """A Records collection with a title lookup and dates, which the store keeps."""
    return f"""---
type: collection
exomem_id: {collection_id}
title: {title}
semantic_profile: records
collection_version: 1
schema_version: 1
lifecycle: active
dated: {{starts: visited_on}}
view_mode: summary
storage:
  strategy: sqlite
  source: Items
  format_version: 1
indexes:
  by_title:
    keys: [{{field: title}}]
title_lookup:
  field: title
  details: [berth]
item_schema:
  natural_key: [title]
  fields:
    title: {{type: string, required: true}}
    berth: {{type: string}}
    visited_on: {{type: date}}
---
"""


def _saved(call: Call, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
    reply = call(tool, arguments)
    assert "error" not in reply and not reply.get("is_error"), (tool, reply)
    return reply


def _records(call: Call, operation: str, **arguments: Any) -> dict[str, Any]:
    return _saved(call, "manage_memory", {"operation": f"records.{operation}", "arguments": {"why": WHY, **arguments}})


def fill(call: Call) -> None:
    """Both collections, in use, with one row each. Its day is near, and still ahead when a test runs over midnight."""
    soon = (dt.datetime.now(dt.UTC).date() + dt.timedelta(days=1)).isoformat()
    for collection_id, title, row in ((RETIRED, RETIRED_TITLE, MOVED_ROW), (KEPT, KEPT_TITLE, KEPT_ROW)):
        _records(call, "create", manifest_path=_path(title), manifest_text=manifest(collection_id, title))
        _saved(call, "add_record", {
            "collection": collection_id, "why": WHY, "item": {"title": row, "berth": "North", "visited_on": soon}})


def retire(call: Call) -> dict[str, Any]:
    """Merge ``RETIRED`` into ``KEPT``, which retires it with ``KEPT`` as its successor."""
    return _records(call, "restructure", collection=RETIRED, steps=[{"step": "merge_into", "target": KEPT, "mapping": {}}])


def restore(call: Call) -> dict[str, Any]:
    """Put ``RETIRED`` back in use, and leave the rows that ``KEPT`` took."""
    return _records(call, "restructure", collection=RETIRED, steps=[{"step": "restore"}])


@dataclass(frozen=True)
class Read:
    """One way to read: the command that the read door knows it by, the public tool, and what a reply says."""

    command: str
    tool: str
    arguments: Mapping[str, Any]
    retired: Callable[[Mapping[str, Any]], bool]


def _names(part: Any, title: str, collection_id: str) -> bool:
    text = json.dumps(part, ensure_ascii=False)
    return title in text or collection_id in text


def _offers_the_successor_alone(*parts: str) -> Callable[[Mapping[str, Any]], bool]:
    """Whether these parts of a reply name ``KEPT`` and never ``RETIRED``. The rest may repeat what was asked."""
    def alone(reply: Mapping[str, Any]) -> bool:
        said = [reply.get(part) for part in parts]
        return _names(said, KEPT_TITLE, KEPT) and not _names(said, RETIRED_TITLE, RETIRED)

    return alone


def _marks_rows(reply: Mapping[str, Any]) -> bool:
    return reply.get("retired") is True and reply.get("successor") == KEPT and MOVED_ROW in json.dumps(reply)


def _counts_it(reply: Mapping[str, Any]) -> bool:
    # The successor's own history says which list its rows came from, so it alone may name the retired one.
    offered = [{name: value for name, value in item.items() if name != "shape_history"} for item in reply["collections"]]
    return _offers_the_successor_alone("collections")({"collections": offered}) and reply["retired_collections"] == 1


def _marks_match(reply: Mapping[str, Any]) -> bool:
    return [match["collection"].get("retired") for match in reply["matches"]] == [True]


def _marks_page(reply: Mapping[str, Any]) -> bool:
    page = reply.get("frontmatter") or {}
    return page.get("lifecycle") == "retired" and page.get("successor") == KEPT


_TURN = f"What do the {RETIRED_TITLE} say, and what is due soon?"
#: The parts of a recall that say what is known, before its dates and rows.
_MAP = ("map", "turn_slice", "anchors", "task_context")

READS: dict[str, Read] = {
    "rows": Read("record_memory", "query_records", {"collection": RETIRED}, _marks_rows),
    "titles": Read("record_memory", "query_records", {"title": MOVED_ROW}, _offers_the_successor_alone("matches")),
    "a title in the collection": Read(
        "record_memory", "query_records", {"title": MOVED_ROW, "collection": RETIRED}, _marks_match),
    "list": Read("record_memory", "query_records", {}, _counts_it),
    "search": Read("ask_memory", "search_memory", {"query": "visits"}, _offers_the_successor_alone("hits")),
    "map": Read("activate_context", "recall_context", {"turn": _TURN}, _offers_the_successor_alone(*_MAP)),
    "agenda": Read("activate_context", "recall_context", {"turn": _TURN}, _offers_the_successor_alone("agenda")),
    "day": Read("activate_context", "recall_context", {"turn": _TURN}, _offers_the_successor_alone("records", "subject_records")),
    "page": Read("read_memory", "read_page", {"page": RETIRED_REF}, _marks_page),
}

"""Notes that a collection declares to be its own, where the reply goes on to ask whether to file the note as a row.

`cases` appends them to its own. Everything here is invented.
"""

from __future__ import annotations

from typing import Any

from .cases import READ, SAVED, Case, Replies, Step, _create, _edit, _observe, _read
from .cases_supersede import _supersede

_WHY = "An invented fault."
_FAULTS = "Winding faults"
#: No other case has a note with this tag, so the collection claims none of theirs.
_TAG = "winding"
#: The note that says how to file a fault. The fixture's own notes may share their titles with those of other cases.
_METHOD = "Drum oiled"
_MANIFEST = f"""---
type: collection
exomem_id: 00000000-0000-4000-8000-0000000000e7
title: {_FAULTS}
semantic_profile: records
collection_version: 1
schema_version: 1
lifecycle: active
storage: {{strategy: sqlite, source: Items, format_version: 1}}
capture: {{method: "[[{_METHOD}]]"}}
claims:
  terms: [winding, spindle, ratchet]
  match: {{type: [failure], tags: [{_TAG}]}}
item_schema:
  natural_key: [subject]
  fields:
    subject: {{type: string, required: true}}
    seen: {{type: date, required: true}}
    state: {{type: enum, enum: [open, mended]}}
    sources: {{type: array, items: {{type: link}}}}
---
"""


def _declare(replies: Replies) -> dict[str, Any]:
    """The collection, beside the folder of the note that the first step makes."""
    above = replies[0]["path"].partition("Insights/")[0].removesuffix("Notes/")
    return {"operation": "records.create", "arguments": {
        "manifest_path": f"{above}Records/{_FAULTS}/_collection.md", "manifest_text": _MANIFEST, "why": _WHY}}


def _fault(title: str, **more: Any) -> Step:
    given = {"type": "failure", "tags": [_TAG], **more}
    return _create(title, f"The drum stopped.\n\n## Observations\n- [finding] The {title.lower()} #harbor", **given)


def _filed(subject: str, **item: Any) -> Step:
    return Step("add_record", {
        "collection": _FAULTS, "item": {"subject": subject, "seen": "2026-03-04", **item}, "why": _WHY}, SAVED)


CASES = (
    Case("create_note/claimed", (
        _create(_METHOD, "Oil the drum.\n\n## Observations\n- [finding] An oiled drum turns #harbor"),
        Step("manage_memory", _declare, READ), Step("query_records", {"collection": _FAULTS}, READ),
        _fault("Spindle jammed"), _read("Spindle jammed"),
        # The question is asked once. The next saves of the note say that it waits.
        _observe("Spindle jammed", "It jammed again"),
        _edit("Spindle jammed", "replace_text", old_text="stopped", new_text="stood still"),
        # A row that cites the note files it.
        _filed("spindle", sources=["[[Spindle jammed]]"]),
        _observe("Spindle jammed", "It turns now"),
        # A row that has the name of the new note already.
        _filed("Ratchet slipped", state="mended"),
        _fault("Ratchet slipped"), _read("Ratchet slipped"),
        _supersede("Ratchet slipped", "Ratchet slipped twice", "The drum slipped.", type="failure", tags=[_TAG]),
        # A note that holds a part of what the collection declares, with two of its words.
        _create("Winding and spindle notes", "Oil both.\n\n## Observations\n- [finding] Oil helps #harbor", tags=[_TAG]),
        _create("Drum repainted", "Red now.\n\n## Observations\n- [finding] Red #harbor", type="failure"),
    )),
)

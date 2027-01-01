"""The save sequence of notes in a vault that has categories of its own.

It runs after all other cases, since the vault keeps its categories. Everything here is invented.
"""

from __future__ import annotations

from typing import Any

from .cases import _ROSTER, READ, Case, Step, _create, _edit, _observe, _read, _search

#: Categories that the engine knows as Python does. The last one has a word that also opens a unit as a heading.
KNOWN: dict[str, dict[str, Any]] = {
    "low_water": {"description": "How low the water stood", "attributes": {"traits": ["position"]}},
    "slack_water": {"description": "How long the tide stood still", "attributes": {
        "traits": ["standing"], "teach": "The time in which the tide neither rose nor fell."}},
    "ebb_mark": {"description": "A mark that the ebb left"},
    "proof": {"description": "A print of the chart before it is sold"},
}
#: Categories that Python alone judges: one with a second name, two that hold for some pages only, one that is no longer
#: in use, and one whose units are the claim of their page.
OTHERS: dict[str, dict[str, Any]] = {
    "high_water": {"description": "How high the water stood", "aliases": ["flood"]},
    "quay_mark": {"description": "A mark on the quay", "attributes": {"scope": {"projects": ["harbor"]}}},
    "pier_sign": {"description": "A sign on the pier", "attributes": {"scope": {"page_types": ["insight"]}}},
    "old_mark": {"description": "A mark of the old chart", "status": "deprecated", "replaced_by": "low_water"},
    "tide_claim": {"description": "What the page says of the tide", "attributes": {"traits": ["page_claim"]}},
}


def registered(at: int) -> list[tuple[str, dict[str, Any]]]:
    """The calls that give a vault these categories. The first one is step ``at`` of its case."""
    return [
        ("inspect_memory", {"operation": "schema.inspect", "arguments": {"subject": "categories"}}),
        ("manage_memory", {"operation": "schema.save", "arguments": {
            "subject": "categories", "proposal": {"upsert": {**KNOWN, **OTHERS}}, "why": "Invented words of the tide.",
            "expected_hash": {"$reply": [at, "content_hash"]}}}),
    ]


def _registered() -> list[Step]:
    (look, asked), (save, given) = registered(0)
    values = given["arguments"]
    return [Step(look, asked, READ), Step(save, lambda replies: {
        **given, "arguments": {**values, "expected_hash": replies[0]["content_hash"]}}, READ)]


_GAUGE = "Tide gauge readings"

CASES: tuple[Case, ...] = (
    Case("add_observation/own_category", (
        *_registered(),
        _observe(_ROSTER, "The gauge stood at two feet", category="low_water"),
        _observe(_ROSTER, "Slack for an hour", category=["finding", "Slack Water"], detail="full"),
        _observe(_ROSTER, "The ebb left three marks", category="ebb mark", as_of="2026-02-01"),
        _create(_GAUGE, "Read each day.\n\n## Observations\n- [low_water] Two feet ^gauge\n- [ebb_mark] Three marks #harbor\n"
                "\n## Proof\n\nThe chart is wet.\n", detail="full"),
        _edit(_GAUGE, "replace_text", old_text="Read each day", new_text="Read at noon", detail="full"),
        _edit(_GAUGE, "supersede_observation", span="Two feet", text="Four feet"),
        _read(_ROSTER, "units"), _read(_GAUGE, "units"), _read(_GAUGE), _search("the ebb left marks"),
    )),
)

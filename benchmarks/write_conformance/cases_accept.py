"""The cases of a suggested relation that the person accepts, which writes one line of the page's relation section.

A page that names another one in its text is suggested a relation to it. Each case makes its own pages, reads the list of
suggestions and accepts one of them by its id, as an agent does. Everything here is invented.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from .cases import READ, SAVED, Case, Edit, Replies, Step, _create, _edit, _read

_LINES = "\n\n## Observations\n- [finding] The {} holds ^one\n"


def _page(title: str, text: str, **more: Any) -> Step:
    return _create(title, text + _LINES.format(title.casefold()), **more)


def _listed() -> Step:
    return Step("list_review_items", {"queue": "relation_suggestions", "limit": 200}, READ)


def _accept(
    page: int, to: int, expect: str = SAVED, *, relation: str | None = "supports", at: int = -1, meanwhile: Sequence[Edit] = (),
    **more: Any,
) -> Step:
    """Accept what the list of the step ``at`` suggests from the page that the step ``page`` made to the one of ``to``."""
    def arguments(replies: Replies) -> dict[str, Any]:
        ends = {"from": replies[page]["path"], "to": replies[to]["path"]}
        shown = [item for group in replies[at]["groups"] for item in group["items"]]
        found = [item for item in shown if ends.items() <= item.items()]
        assert len(found) == 1, (ends, replies[at])
        (item,) = found
        return {"review_item": item["id"], "decision": "accept", "why": "The text says so.",
                **({"relation": relation} if relation else {}), **more}

    return Step("decide_review_item", arguments, expect, meanwhile=meanwhile)


CASES: tuple[Case, ...] = (
    Case("connect_memory/accepted", (  # the first line of a section that the page had not, and then a second one
        _page("Oakum store", "Oakum lies dry."),
        _page("Caulking mallet", "The mallet hangs on the wall."),
        _page("Seam plan", "The seams follow [[Oakum store]] and [[Caulking mallet]]."),
        _listed(),
        _accept(2, 0),
        _read("Seam plan"),
        _listed(),
        _accept(2, 1, relation="refines"),
        _read("Seam plan"),
    )),
    Case("connect_memory/accepted_in_a_section", (  # which stands in the middle of the page, with another line in it
        _page("Pitch kettle", "The kettle is iron."),
        _page("Seam iron", "The iron is flat."),
        _page("Hot work", "See [[Seam iron]].\n\n## Relations\n- supports [[Pitch kettle]]\n\n## Later\n\n"
                          "The fire is out.", linked=True),
        _listed(),
        _accept(2, 1, relation="contradicts"),
        _read("Hot work"),
    )),
    Case("connect_memory/accepted_after_another_save", (  # the line comes into the page as the other writer left it
        _page("Tar brush", "The brush is wide."),
        _page("Tar day", "The day follows [[Tar brush]]."),
        _listed(),
        _edit("Tar brush", "set_tags", tags=["tar"]),
        _listed(),
        _accept(1, 0),
        _accept(1, 0, "ITEM_NOT_FOUND", at=4),
        _read("Tar day"),
    )),
    Case("connect_memory/accepted_of_a_page_that_changed", (  # between the plan of the core and its commit
        _page("Keel block", "The block is oak."),
        _page("Keel day", "The day follows [[Keel block]]."),
        _listed(),
        _accept(1, 0, "REVIEW_ITEM_CHANGED", meanwhile=(Edit("Keel day", "The day", "Each day"),)),
        _read("Keel day"),
    )),
    Case("connect_memory/accepted_with_a_relation_that_replaces", (  # Python's: the older page gets a mark too
        _page("Old slip list", "The list is long."),
        _page("New slip list", "It follows [[Old slip list]]."),
        _listed(),
        _accept(1, 0, relation="supersedes"),
        _read("New slip list"),
    )),
)

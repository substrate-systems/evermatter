"""The vaults the public cases run on, built only through public write tools.

Every page, row and policy here is invented and neutral. A fixture is a list of public calls,
`(tool, arguments)`, that `build` sends through the served door in order; there is no second way
into the vault. A case names its fixture, so one vault serves many cases.
"""

from __future__ import annotations

import asyncio
import sys
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, replace
from typing import Any, NamedTuple

from .cases import Case

# A step's arguments may be a function of the earlier replies: a commit names the proposal that it commits.
Step = tuple[str, dict[str, Any] | Callable[[list[Any]], dict[str, Any]]]
Call = Callable[[str, dict[str, Any]], Awaitable[Any]]

_STANDALONE = "Invented standalone page for the conformance fixtures."

# A fixture vault is built in one of two modes. Store mode keeps pages and rows in the collection store the
# engine reads. File mode keeps them as files and is the vault the engine must never serve (the plan's D3):
# it has no store, so the engine is not asked and the case shows the refusal as `uncompared:engine_no_store`.
STORE = "store"
FILE = "file"
# A vault keeps its pages at its root, as a new one does, or in a folder inside a larger vault.
ROOT = "root"
NESTED = "nested"
LAYOUTS = (ROOT, NESTED)


class Folders(NamedTuple):
    """Where a layout keeps the pages that a step has to name by their folder."""

    insights: str
    patterns: str
    records: str


FOLDERS = {
    ROOT: Folders("Insights", "Patterns", "Records"),
    NESTED: Folders("Knowledge Base/Notes/Insights", "Knowledge Base/Notes/Patterns", "Knowledge Base/Records"),
}


def _note(title: str, body: str, *, type: str = "insight", links: bool = False, **extra: Any) -> Step:
    arguments: dict[str, Any] = {"title": title, "type": type, "content": body, **extra}
    if not links:
        arguments["unlinked_reason"] = _STANDALONE
    return "create_note", arguments


def _delivery(item: str, date: str, quantity: int) -> Step:
    return "add_record", {
        "collection": "Harbor deliveries", "item": {"item": item, "date": date, "quantity": quantity},
        "why": "Invented delivery for the conformance fixtures.",
    }


def _served(collection: str) -> Step:
    """`build` goes on once this read of a new collection is answered: until then a save by its title is refused."""
    return "query_records", {"collection": collection}


# A body long enough that a read pages it, built from invented sentences.
_FOG_WATCH = "\n\n".join(
    f"Watch {number}: the keeper noted fog drifting over the invented breakwater and logged the bell count."
    for number in range(1, 401)
)

OPEN_PAGES: Sequence[Step] = (
    _note(
        "Harbor tide log",
        "Tides were logged at the invented harbor.\n\n## Observations\n- [finding] Tide rose at noon #harbor",
        project="harbor", tags=["harbor", "tides"],
    ),
    _note(
        "Pottery kiln checklist",
        "Stoneware " + "check the clay. " * 5 + "Check [[Harbor tide log|the ledger]] before firing."
        "\n\n## Observations\n- [finding] The kiln cools overnight #pottery",
        links=True,
    ),
    _note(
        "Lighthouse keeper roster",
        "The roster follows [[Harbor tide log]].\n\n## Observations\n- [finding] The keeper rota was set for spring #harbor",
        links=True, project="harbor",
    ),
    ("manage_memory", {"operation": "connections.create_entity", "arguments": {
        "entity_type": "organization", "name": "Marlowe Tide Cooperative",
        "summary": "An invented cooperative that fishes the harbor.", "aliases": ["Marlowe Co-op"],
    }}),
    _note(
        "Naïve café — 港口 notes",
        "Unicode title and body: café, naïve, 港口, Ünïcödé.\n\n## Observations\n- [finding] The café opens at dawn #harbor",
    ),
    _note("Long fog watch journal", f"{_FOG_WATCH}\n\n## Observations\n- [finding] Fog came in at dusk #harbor"),
    _note(
        "Dockside mooring checklist",
        "Check each mooring line before the tide turns.\n\n## Observations\n- [finding] Lines fray in winter #harbor",
        type="pattern",
    ),
)

RECORDS: Sequence[Step] = (
    ("add_record", {
        "collection": "Harbor deliveries", "new_collection": {"natural_key": ["item", "date"]},
        "item": {"item": "rope", "date": "2026-01-02", "quantity": 4},
        "why": "Invented delivery for the conformance fixtures.",
    }),
    _served("Harbor deliveries"),
    _delivery("lantern", "2026-01-09", 2),
    _delivery("rope", "2026-02-03", 6),
    ("add_record", {
        "collection": "Mooring inspections", "new_collection": {"natural_key": ["mooring", "date"]},
        "item": {"mooring": "pier three", "date": "2026-03-01", "result": "sound"},
        "why": "Invented inspection for the conformance fixtures.",
    }),
)

# A collection whose rows are found by their title. Two rows share one title, and the collections above have no title
# to look in, so a lookup has namesakes to tell apart and collections that it must say it did not search.
_CHARTS_MANIFEST = """---
type: collection
evermatter_id: 00000000-0000-4000-8000-0000000000c1
title: Harbor charts
semantic_profile: records
collection_version: 1
schema_version: 1
lifecycle: active
storage:
  strategy: sqlite
  source: Items
  format_version: 1
indexes:
  by_name:
    keys: [{field: name}]
title_lookup:
  field: name
  details: [edition, checked, depth]
item_schema:
  natural_key: [edition]
  fields:
    edition: {type: string, required: true}
    name: {type: string, required: true}
    checked: {type: date}
    depth: {type: number}
---
"""


def _chart(edition: str, name: str, **fields: Any) -> Step:
    return "add_record", {
        "collection": "Harbor charts", "item": {"edition": edition, "name": name, **fields},
        "why": "Invented chart for the conformance fixtures.",
    }


def _charts(at: Folders) -> Sequence[Step]:
    return (
        ("manage_memory", {"operation": "records.create", "arguments": {
            "manifest_path": f"{at.records}/Harbor charts/_collection.md", "manifest_text": _CHARTS_MANIFEST,
            "why": "Invented charts for the conformance fixtures.",
        }}),
        _served("Harbor charts"),
        _chart("first", "Breakwater chart", checked="2026-01-04", depth=0.1),
        _chart("second", "Breakwater chart", depth=0.2),
        _chart("third", "Inner basin chart", checked="2026-02-11", depth=0.3),
        _chart("fourth", "Outer shoal chart"),
        _chart("fifth", "\u13a0"),
    )


# An original that a read shows as it was captured, with the version by which a note cites it.
LETTER: Step = ("save_source", {
    "title": "Keeper's letter", "source_kind": "letter",
    "content": "Dear harbor,\n\nthe lamp is lit, as [[Harbor tide log]] says — 港口.\n",
})

# A collection whose rows cite a page: a read of that page says which rows do.
_SIGHTINGS_MANIFEST = """---
type: collection
evermatter_id: 00000000-0000-4000-8000-0000000000c2
title: Quay sightings
semantic_profile: records
collection_version: 1
schema_version: 1
lifecycle: active
storage:
  strategy: sqlite
  source: Items
  format_version: 1
item_schema:
  natural_key: [bird]
  fields:
    bird: {type: string, required: true}
    journal: {type: link, relation: cites}
---
"""


def _cited(at: Folders, title: str) -> Sequence[Step]:
    """A row that cites the page ``title``, in a new collection."""
    return (
        ("manage_memory", {"operation": "records.create", "arguments": {
            "manifest_path": f"{at.records}/Quay sightings/_collection.md", "manifest_text": _SIGHTINGS_MANIFEST,
            "why": "Invented sightings for the conformance fixtures.",
        }}),
        _served("Quay sightings"),
        ("read_page", {"page": title}),
        ("add_record", lambda replies: {
            "collection": "Quay sightings", "item": {"bird": "tern", "journal": replies[-1]["ref"]},
            "why": "Invented sighting for the conformance fixtures.",
        }),
    )


def _trashed(at: Folders) -> Sequence[Step]:
    """A page moved to the trash through the public delete: a read of its trash path finds a tombstone."""
    return (
        _note("Old tide chart", "A chart that the invented harbor no longer uses.\n\n## Observations\n- [finding] Retired #harbor"),
        ("manage_memory", {"operation": "files.delete", "arguments": {"path": f"{at.insights}/Old tide chart.md", "confirm": True}}),
    )


# Pattern pages become confidential for the external audience. The owner still reads them, and a
# governed vault makes every read write its receipt, which is what the scoreboard compares.
def _rules(at: Folders) -> Sequence[Step]:
    return (
        ("manage_memory", {"operation": "governance.propose", "arguments": {
            "intent": "Treat pattern pages as confidential for the external audience",
            "documents": {
                "scopes/confidential-patterns.yaml": (
                    "governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FAV\nname: Confidential patterns\n"
                    f'paths: ["{at.patterns}/**"]\n'
                ),
                "rules/confidential-patterns.yaml": (
                    "governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FB0\n"
                    'scope_ids: ["01ARZ3NDEKTSV4RRFFQ69G5FAV"]\naudience: external\nceiling: 1\n'
                ),
            },
            "selector_paths": [f"{at.patterns}/**"], "target_ceiling": 1, "duration": "standing",
        }}),
        ("manage_memory", lambda replies: {"operation": "governance.commit", "arguments": {
            "proposal_id": replies[-1]["diagnostics"]["proposal_id"],
        }}),
    )


# The last write before the cases run: the page a read-after-write case asks for.
JUST_SAVED: Sequence[Step] = (
    _note("Dockside memo", "Saved a moment before the cases ran.\n\n## Observations\n- [finding] Memo is fresh #harbor"),
)


# A second category, tied to the first as a kind of it, for a widened search and its tiers. A tie is saved proposed and
# then accepted, as an owner saves one, each save against the overlay's hash that the inspect before it read.
_TIES = "category-ties"


def _inspected_ties() -> Step:
    return "inspect_memory", {"operation": "schema.inspect", "arguments": {"subject": _TIES}}


def _saved_ties(entries: dict[str, dict[str, Any]], why: str) -> Step:
    return "manage_memory", lambda replies: {"operation": "schema.save", "arguments": {
        "subject": _TIES, "expected_hash": replies[-1]["content_hash"], "proposal": {"upsert": entries}, "why": why,
    }}


TIED: Sequence[Step] = (
    _note(
        "Quay sighting notes",
        "Birds were counted on the invented quay.\n\n## Observations\n- [sighting] Two terns on the quay #harbor",
        project="quay",
    ),
    _inspected_ties(),
    _saved_ties({"sighting-finding": {"attributes": {
        "tie_kind": "kind_of", "from": "sighting", "to": "finding", "review": "proposed"}}},
        "Invented tie for the conformance fixtures."),
    _inspected_ties(),
    _saved_ties({"sighting-finding": {"attributes": {"review": "accepted"}}},
                "Invented acceptance for the conformance fixtures."),
)

# Pages asked before the last save: a case continues one after that save, so the list or the ranking changed under
# it. A case names it as `"more": {"built": true}` with the same arguments, and continues the last page that search
# returned. The list of four reaches its end on page two.
EARLIER_LIST: Step = ("search_memory", {"options": {"categories": ["finding"]}, "limit": 2})


@dataclass(frozen=True)
class Continues:
    """The next page of the search that the previous step asked: its `arguments` with the continuation that step returned."""

    arguments: dict[str, Any]

    def __call__(self, replies: Sequence[Any]) -> dict[str, Any]:
        return {**self.arguments, "more": replies[-1]["continuation"]}


# A ranking says it changed only from its third page: page two records the ranking that page three compares.
_EARLIER_RANKED = {"query": "harbor", "limit": 2}
EARLIER_SEARCHES: Sequence[Step] = (
    EARLIER_LIST,
    ("search_memory", {"options": {"categories": ["finding"]}, "limit": 4}),
    ("search_memory", _EARLIER_RANKED),
    ("search_memory", Continues(_EARLIER_RANKED)),
)
# One page of more statements than a ranked search can page through, so a case reaches the end of its pool.
CROWDED: Step = _note(
    "Breakwater gull tally",
    "Gulls were counted on the invented breakwater.\n\n## Observations\n"
    + "\n".join(f"- [tally] Gull {number} rested on the breakwater" for number in range(1, 121))
    # More categories in use than a list's first line names.
    + "\n- [wind] A west wind at dawn\n- [swell] A low swell\n- [cloud] High cloud by noon\n- [visitor] One walker",
)


# More categories than one search covers: each of these is in use once and tied to `finding` as a kind of it, so a widened
# search of `finding` leaves some ties out and a list of the categories in use leaves the least used uncounted. A note
# embeds a picture kept as evidence, so a cut page of a search shows the picture, and a scope serves the owner's read view.
_MANY = tuple(f"k{number:03d}" for number in range(65))
MANY_CATEGORIES: Sequence[Step] = (
    _note(
        "Rock pool survey",
        "Rock pools were surveyed on the invented shore.\n\n## Observations\n- [finding] The pools were full at low tide\n"
        + "\n".join(f"- [{key}] Pool {key} held one crab" for key in _MANY),
    ),
    _inspected_ties(),
    _saved_ties({f"{key}-finding": {"attributes": {"tie_kind": "kind_of", "from": key, "to": "finding", "review": "proposed"}}
                 for key in _MANY}, "Invented ties for the conformance fixtures."),
    _inspected_ties(),
    _saved_ties({f"{key}-finding": {"attributes": {"review": "accepted"}} for key in _MANY},
                "Invented acceptances for the conformance fixtures."),
    ("save_evidence", {"scope": "quay", "category": "photos", "name": "gull-on-the-quay.jpg",
                       "text": "Invented placeholder for a gull photo.", "description": "A gull on the invented quay."}),
    _note("Gull watch", "Gull watch notes.\n\n![[Evidence/quay/photos/gull-on-the-quay.jpg]]\n\n## Observations\n"
          "- [finding] A gull sat on the quay", links=True),
    # One scope that serves the owner's read view, so a case can select that view.
    ("manage_memory", {"operation": "governance.propose", "arguments": {
        "intent": "Serve the owner's read view from the insight pages",
        "documents": {"scopes/owner-view.yaml": (
            'governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FC1\nname: Owner view\npaths: ["Insights/**"]\n'
            "serves_view: owner_memory\n"
        )},
        "selector_paths": ["Insights/**"], "duration": "standing",
    }}),
    ("manage_memory", lambda replies: {"operation": "governance.commit", "arguments": {
        "proposal_id": replies[-1]["diagnostics"]["proposal_id"],
    }}),
)


@dataclass(frozen=True)
class Fixture:
    """``layout`` is the vault's own; a run that serves one fixture in both says which to `build`."""

    steps: Callable[[Folders], Sequence[Step]]
    mode: str
    layout: str = ROOT


FIXTURES: dict[str, Fixture] = {
    "open": Fixture(lambda at: (*OPEN_PAGES, *RECORDS, *_charts(at), *_trashed(at), *JUST_SAVED), STORE),
    "governed": Fixture(
        lambda at: (*OPEN_PAGES, *RECORDS, *_charts(at), *_trashed(at), *_rules(at), *JUST_SAVED), STORE),
    "nested": Fixture(
        lambda at: (*OPEN_PAGES, LETTER, *RECORDS, *_charts(at), *_cited(at, "Long fog watch journal"), *_trashed(at),
                    *JUST_SAVED), STORE, NESTED),
    "file": Fixture(lambda at: (*OPEN_PAGES, *RECORDS), FILE),
    # The pages of `open` without its records, a tie between two categories, and a list asked before the last save.
    "signals": Fixture(lambda at: (*OPEN_PAGES, *TIED, CROWDED, *EARLIER_SEARCHES, *JUST_SAVED), STORE),
    # One page whose categories and ties are more than a search covers, a note with a picture, and a read view.
    "many-categories": Fixture(lambda at: MANY_CATEGORIES, STORE),
}


# A vault in the nested layout that holds all that the root vault holds: each case of the one is asked of the other too.
NESTED_TWIN = {"open": "nested"}


def _moved(value: Any) -> Any:
    """A case's arguments, with each path that starts in a folder of the root layout in that folder's nested place."""
    if isinstance(value, dict):
        return {name: _moved(item) for name, item in value.items()}
    if isinstance(value, list):
        return [_moved(item) for item in value]
    if isinstance(value, str):
        for root, nested in zip(FOLDERS[ROOT], FOLDERS[NESTED], strict=True):
            if value.startswith(f"{root}/"):
                return f"{nested}{value[len(root):]}"
    return value


def in_each_layout(cases: Sequence[Case]) -> list[Case]:
    """The cases, and after them the same ones for the nested twin of their vault, as ``<id>@nested``."""
    twins = [replace(case, id=f"{case.id}@{NESTED}", fixture=NESTED_TWIN[case.fixture], args=_moved(case.args))
             for case in cases if case.fixture in NESTED_TWIN]
    return [*cases, *twins]


def steps(name: str, layout: str | None = None) -> Sequence[Step]:
    """The calls that build the fixture, with the folders of ``layout``, or of the fixture's own."""
    return FIXTURES[name].steps(FOLDERS[layout or FIXTURES[name].layout])


# A cold store warms its recall corpus on a background thread, and refuses a save that needs it before then. A store that
# still takes in a new collection refuses the save of another one. Both refusals say that nothing was written and when to
# resend, and no other refusal of a save is retried. A step that only reads is retried after any refusal: it can write
# nothing twice, and it stands where the next save needs what the save before it made. The store takes a new collection in
# after it has answered, and until then a save that names the collection is refused as if there were none.
# Never add `MUTATION_ACKNOWLEDGEMENT_PENDING`: that write may have landed, and a resend would save it twice.
_NOT_YET = ("MUTATION_WARMING", "COLLECTION_STORE_BUSY")
_READ = "query_records"
# A proposal of rules records the files that the rules would cover, and its commit is refused when these have changed since.
# The store writes a saved page's file after it has answered, so the file of a page that an earlier step saved can come in
# between. The refusal says that nothing was saved, and the person then reviews a new proposal, as the build does.
_REVIEW_AGAIN = "STALE_GOVERNANCE_POLICY"
_WAIT_SECONDS = 120


async def build(call: Call, name: str, layout: str | None = None) -> list[dict[str, Any]]:
    """Send a fixture's steps through the served door. Returns each step's reply, in order.

    A step the door refuses stops the build: a case would otherwise run against a vault the
    fixture did not describe. A save that the store could not take yet, and a refused read, are resent after the wait that
    the refusal names, within a bound, and a commit whose review is out of date is sent again with a new proposal.
    """
    planned = steps(name, layout)
    replies: list[Any] = []
    waited = [0] * len(planned)
    while (number := len(replies)) < len(planned):
        tool, arguments = planned[number]
        resolved = arguments(replies) if callable(arguments) else arguments
        outcome = await call(tool, resolved)
        refusal = outcome.reply.get("error") if isinstance(outcome.reply, dict) else None
        if not outcome.error and refusal is None:
            replies.append(outcome.reply)
            continue
        refusal = refusal if isinstance(refusal, dict) else {}
        code, wait = refusal.get("code"), (refusal.get("retry") or {}).get("after_s") or 1
        is_outdated = code == _REVIEW_AGAIN and resolved.get("operation") == "governance.commit"
        if not (code in _NOT_YET or is_outdated or tool == _READ) or waited[number] + wait > _WAIT_SECONDS:
            raise RuntimeError(f"fixture {name}: step {number + 1}, {tool}, was refused after {waited[number]}s of retries: "
                               f"{outcome.reply!r:.900}")
        print(f"fixture {name}: {tool} was refused with {code}, resending in {wait}s: {refusal.get('diagnostics')}",
              file=sys.stderr, flush=True)
        await asyncio.sleep(wait)
        waited[number] += wait
        if is_outdated:
            replies.pop()  # the proposal, which is the step before its commit
    return replies

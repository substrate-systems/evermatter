"""The vaults the public cases run on, built only through public write tools.

Every page, row and policy here is invented and neutral. A fixture is a list of public calls,
`(tool, arguments)`, that `build` sends through the served door in order; there is no second way
into the vault. A case names its fixture, so one vault serves many cases.
"""

from __future__ import annotations

import asyncio
import sys
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any

# A step's arguments may be a function of the earlier replies: a commit names the proposal that it commits.
Step = tuple[str, dict[str, Any] | Callable[[list[Any]], dict[str, Any]]]
Call = Callable[[str, dict[str, Any]], Awaitable[Any]]

_STANDALONE = "Invented standalone page for the conformance fixtures."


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
    _delivery("lantern", "2026-01-09", 2),
    _delivery("rope", "2026-02-03", 6),
    ("add_record", {
        "collection": "Mooring inspections", "new_collection": {"natural_key": ["mooring", "date"]},
        "item": {"mooring": "pier three", "date": "2026-03-01", "result": "sound"},
        "why": "Invented inspection for the conformance fixtures.",
    }),
)

# A page moved to the trash through the public delete: a read of its trash path finds a tombstone.
TRASHED: Sequence[Step] = (
    _note("Old tide chart", "A chart that the invented harbor no longer uses.\n\n## Observations\n- [finding] Retired #harbor"),
    ("manage_memory", {"operation": "files.delete", "arguments": {"path": "Insights/Old tide chart.md", "confirm": True}}),
)

# Pattern pages become confidential for the external audience. The owner still reads them, and a
# governed vault makes every read write its receipt, which is what the scoreboard compares.
GOVERNED: Sequence[Step] = (
    ("manage_memory", {"operation": "governance.propose", "arguments": {
        "intent": "Treat pattern pages as confidential for the external audience",
        "documents": {
            "scopes/confidential-patterns.yaml": (
                "governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FAV\nname: Confidential patterns\n"
                'paths: ["Patterns/**"]\n'
            ),
            "rules/confidential-patterns.yaml": (
                "governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FB0\n"
                'scope_ids: ["01ARZ3NDEKTSV4RRFFQ69G5FAV"]\naudience: external\nceiling: 1\n'
            ),
        },
        "selector_paths": ["Patterns/**"], "target_ceiling": 1, "duration": "standing",
    }}),
    ("manage_memory", lambda replies: {"operation": "governance.commit", "arguments": {
        "proposal_id": replies[-1]["diagnostics"]["proposal_id"],
    }}),
)

# The last write before the cases run: the page a read-after-write case asks for.
JUST_SAVED: Sequence[Step] = (
    _note("Dockside memo", "Saved a moment before the cases ran.\n\n## Observations\n- [finding] Memo is fresh #harbor"),
)

# A fixture vault is built in one of two modes. Store mode keeps pages and rows in the collection store the
# engine reads. File mode keeps them as files and is the vault the engine must never serve (the plan's D3):
# it has no store, so the engine is not asked and the case shows the refusal as `uncompared:engine_no_store`.
STORE = "store"
FILE = "file"


@dataclass(frozen=True)
class Fixture:
    steps: Sequence[Step]
    mode: str


FIXTURES: dict[str, Fixture] = {
    "open": Fixture((*OPEN_PAGES, *RECORDS, *TRASHED, *JUST_SAVED), STORE),
    "governed": Fixture((*OPEN_PAGES, *RECORDS, *TRASHED, *GOVERNED, *JUST_SAVED), STORE),
    "file": Fixture((*OPEN_PAGES, *RECORDS), FILE),
}


# A cold store warms its recall corpus on a background thread, and a save that needs it before then is refused
# with `MUTATION_WARMING`: nothing was written and the refusal says when to resend. That code alone is retried.
# Never add `MUTATION_ACKNOWLEDGEMENT_PENDING`: that write may have landed, and a resend would save it twice.
_WARMING = "MUTATION_WARMING"
_WARMING_WAIT_SECONDS = 30


async def build(call: Call, name: str) -> list[dict[str, Any]]:
    """Send a fixture's steps through the served door. Returns each step's reply, in order.

    A step the door refuses stops the build: a case would otherwise run against a vault the
    fixture did not describe. A warming refusal is resent after the wait it names, within a bound.
    """
    replies: list[Any] = []
    for tool, arguments in FIXTURES[name].steps:
        resolved = arguments(replies) if callable(arguments) else arguments
        waited = 0
        while True:
            outcome = await call(tool, resolved)
            refusal = outcome.reply.get("error") if isinstance(outcome.reply, dict) else None
            if not outcome.error and refusal is None:
                break
            refusal = refusal if isinstance(refusal, dict) else {}
            wait = (refusal.get("retry") or {}).get("after_s") or 1
            if refusal.get("code") != _WARMING or waited + wait > _WARMING_WAIT_SECONDS:
                raise RuntimeError(f"fixture {name}: {tool} was refused after {waited}s of retries: {outcome.reply!r:.900}")
            print(f"fixture {name}: {tool} was warming, resending in {wait}s: {refusal.get('diagnostics')}",
                  file=sys.stderr, flush=True)
            await asyncio.sleep(wait)
            waited += wait
        replies.append(outcome.reply)
    return replies

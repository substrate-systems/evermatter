"""Record what Python plans and answers for each call of one tool, or of several, in the write oracle's cases.

It serves the cases as the oracle's child does. Before each call it copies the store and states the rules, and at
`write.commit` it takes Python's change in the form of a core's plan. The engine's test binary then plans the same
calls from the copies (`src/note/proof.rs`), and `test_note_plans.py` compares the two.
"""

from __future__ import annotations

import base64
import copy
import datetime as dt
import json
import os
import re
import sqlite3
import sys
import time
from collections import Counter
from contextlib import closing
from itertools import takewhile
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "benchmarks"))

from write_conformance import candidate, child, planned  # noqa: E402

TOOLS = os.environ.get("NOTE_CAPTURED_TOOL", "add_observation").split(",")
#: Ids that Python draws for the call and for its advice, and not for the save itself.
OUTSIDE = ("command_surface.", "write_advice.")
#: Ids for a call that Python refuses, so that a core which plans it anyway is seen.
SPARE = [f"{number:032x}" for number in range(1, 9)]
#: The reference of a unit without a name.
BOUND = re.compile("#unit-[0-9a-f]{64}$")


def _plan(vault: Path, writer: Any, change: Any) -> dict[str, Any]:
    """``change`` as a plan, in which a cited source that gains its back reference is a page that gains text.

    `planned.plan` has that form for a page that gains an anchor, so each source passes as one, with its text here. An
    index page and the log stand with their new text too, and not with the lines that a plan names for them.
    """
    stored = {put.rel: held for put in change.puts if (held := writer.connection.execute(
        "SELECT CAST(body AS TEXT) FROM store_pages WHERE path = ?", (put.rel,)).fetchone())}
    kept = {json.loads(put.body)["path"] for put in change.puts if put.rel.startswith(f"{_history()}/")}
    cited = [put for put in change.puts if put.rel in stored and put.rel.endswith(".md")
             and put.rel.rsplit("/", 1)[-1] not in ("log.md", "index.md") and put.rel not in kept]
    mark = [SimpleNamespace(previous=None, old_ref=None, legacy_ref=None,
                            identity=SimpleNamespace(id="", locator=(), parent_path=put.rel)) for put in cited]
    marked = copy.copy(change)  # not `replace`, which would check the marks as landings
    object.__setattr__(marked, "anchor_landings", (*change.anchor_landings, *mark))
    with mock.patch.multiple(planned, _index=lambda _old, new: [new], _log=lambda _old, new: new):
        made = planned.plan(vault, writer.connection, marked)
    del made["landings"][len(change.anchor_landings):], made["inputs"]  # the call's own state holds the inputs
    if made["relations"]:
        # The engine also holds each unit that the store knew before a new relation led to it: another save may relate to
        # it in the meantime. The older claim of a supersession is one of them.
        related = change.relationship_change
        new = {None, *(unit.id for unit in related.identities)}
        made["relations"]["seen"] += sorted({edge.target_unit_id for edge in related.added} - new)
    texts = {put.rel: put.body.decode() for put in cited}
    for write in made["writes"]:
        if write["kind"] == "anchors":
            del write["gains"]
            write["text"] = texts[write["page"]]
        elif write["kind"] == "shared":
            [write["text"]] = write.pop("edits")
    return made


def _history() -> str:
    from evermatter import compiled_history

    return compiled_history.history_root()


class Recorder:
    """Stands in the child where `--planned` puts the core's transaction, and lets Python commit."""

    def __init__(self) -> None:
        self.made: Counter[str] = Counter()
        self.out = Path(os.environ["NOTE_CAPTURES"])
        self.sources: Any = None
        self.vault = Path()
        self.held: dict[str, Any] | None = None

    def install(self, vault: Path) -> None:
        from evermatter import (
            due_state,
            save_state_notes,
            semantic_writes,
            write_advice,
            writer_lease,
        )
        from evermatter.vault_store import write

        self.vault = vault
        commit, terminal, merged = write.commit, writer_lease.committed_terminal, write_advice.Run.merged
        declare, count = writer_lease.declare_write_advisory, due_state.apply_write_deltas

        def committing(writer: Any, change: Any, **options: Any) -> Any:
            if self.held is not None and change.origin is write.Origin.GOVERNED:
                assert not {"plan", "unplanned"} & self.held.keys(), "the call commits twice"
                try:
                    self.held["plan"] = _plan(self.vault, writer, change)
                except planned.Unplanned as reason:
                    self.held["unplanned"] = str(reason)
                # `committed` only tells the caller that the change stands, so a plan need not carry it.
                self.held["options"] = sorted(options.keys() - {"committed"})
                # Only inside the call is the surface bound whose words the state repeats.
                self.held["state"]["note"].update(save_state_notes.missing())
            return commit(writer, change, **options)

        def declaring(inputs: Any) -> Any:
            if self.held is not None and inputs is not None:
                self.held["compared"] = inputs.route
            return declare(inputs)

        def counting(vault: Any, writes: Any, **options: Any) -> Any:
            writes = list(writes)
            if self.held is not None:
                self.held["governed"] += [str(write.path) for write in writes]
            return count(vault, writes, **options)

        def answering(*args: Any, **named: Any) -> Any:
            made = terminal(*args, **named)
            if self.held is not None:
                self.held["terminal"] = json.loads(json.dumps(made))
            return made

        def advising(run: Any, **options: Any) -> Any:
            made = merged(run, **options)
            if self.held is not None:
                blocks = {name: block for told in run.inside_blocks.values() for name, block in told.items() if block}
                question = blocks.pop("structure_suggestion", None)
                # The leaf result holds the blocks, and `_vocabulary_vault` never leaves the server.
                held = {"leaf_result", "_vocabulary_vault"}
                fields = {name for name, value in made.items() if name not in held and value != run.canonical.get(name)}
                # The door puts whether to file the page after what the engine says of the route.
                route = (blocks.pop("records_routing", None) or {}).items()
                self.held["route"] = json.loads(json.dumps(
                    dict(takewhile(lambda field: field[0] != "disposition", route)) or None))
                self.held["advice"] = sorted({*blocks, *fields, *([question["kind"]] if question else [])})
                previous = [advice.previous for advice in run.collector.entries.values()
                            if isinstance(advice, semantic_writes._PageAdvice) and advice.previous is not None]
                self.held["named_before"] = [name for page in previous for name, _line in page.body_wikilinks]
            return made

        write.commit, writer_lease.committed_terminal = committing, answering
        write_advice.Run.merged = advising
        writer_lease.declare_write_advisory = declaring
        due_state.apply_write_deltas = counting

    def begin(self, at: candidate.At, store: Path, tool: str, arguments: Any, *, external: bool) -> None:
        from evermatter import due_state, find, save_state_notes, save_state_rows

        # A server has the titles at hand when a call comes. Without them Python names a new page by its folder alone.
        find.await_query_resolver_build(self.vault, 60.0)
        held = due_state.load(self.vault)
        if held is None or not all(row.get("complete") for row in (held.get("claims") or {}).values()):
            # Without it Python answers a strong route as if a row cited the page, and compares no words of the rows of
            # a new collection. A server builds it at its start.
            due_state.reconcile(self.vault)
        name = f"{len(list(self.out.glob('*.json'))):02}"
        with closing(sqlite3.connect(f"{store.as_uri()}?mode=ro", uri=True)) as conn:
            with closing(sqlite3.connect(self.out / f"{name}.sqlite")) as copy:
                conn.backup(copy)
            state = {
                "inputs": save_state_rows.state(self.vault, conn),
                "note": save_state_notes.state(self.vault, conn),
            }
        self.held = {"name": name, "at": list(at), "tool": tool, "args": arguments, "external": external, "compared": None,
                     "governed": []}
        self.held["state"] = state
        self.held["given"] = {"at_ns": time.time_ns(), "day": dt.date.today().isoformat()}

    def end(self, outcome: Any) -> None:
        from evermatter import __version__

        held, self.held = self.held, None
        assert held is not None
        stored = json.dumps([held.get("plan"), held.get("terminal")])
        mints = [(mint.site, mint.value.hex()) for mint in self.sources.minted()]
        dashed = lambda value: "-".join((value[:8], value[8:12], value[12:16], value[16:20], value[20:]))  # noqa: E731
        kept = [mint for mint in mints if len(mint[1]) == 32 and (mint[1] in stored or dashed(mint[1]) in stored)]
        history = next((w for w in held.get("plan", {}).get("writes", ()) if w["kind"] == "history"), {})
        held["given"] |= {
            "release": __version__, "audience": history.get("audience", "owner"), "surface": history.get("surface", "mcp"),
            "request_id": held.get("terminal", {}).get("request_id", dashed(SPARE[0])),
            "receipt_id": held.get("terminal", {}).get("receipt_id"),
            "idempotency_key": None,
            "ids": [value for site, value in kept if not site.startswith(OUTSIDE)] or SPARE[1:],
        }
        # A page that keeps its text gets no history entry, so only the token in the answer names its transition. Python
        # draws that id last.
        token = ((held.get("terminal", {}).get("leaf_result") or {}).get("semantic") or {}).get("transition_token")
        if token:
            said = json.loads(base64.urlsafe_b64decode(token + "=" * (-len(token) % 4)))
            drawn = said["transition_id"].replace("-", "")
            if said.get("before_hash", "") == said.get("after_hash") and drawn not in held["given"]["ids"]:
                held["given"]["ids"].append(drawn)
        held["reply"], held["error"] = json.loads(json.dumps(outcome.reply, default=repr)), outcome.error
        (self.out / f"{held['name']}.json").write_text(json.dumps(held, ensure_ascii=False), encoding="utf-8")
        self.made["captures"] += 1

    def unprepared(self, at: Any, says: str) -> None:
        """A step that only prepares the vault failed: the calls after it are recorded, and a test names it."""
        (self.out / f"{len(list(self.out.iterdir()))}.unprepared").write_text(json.dumps([*at, says]), encoding="utf-8")


def main() -> int:
    recorder = Recorder()

    class Kept(child.Sources):
        def __enter__(self) -> Any:
            recorder.sources = self
            return super().__enter__()

    served = candidate.Python.call

    async def call(self: Any, at: candidate.At, step: Any, arguments: Any) -> Any:
        if step.tool not in TOOLS:
            outcome = await served(self, at, step, arguments)
            says = child.answered(step, outcome.error, outcome.reply)
            if "--saves" in sys.argv and says not in {child.SAVED, child.READ}:
                recorder.unprepared(at, f"{step.tool}: {says}: {outcome.error}")
            if isinstance(outcome.reply, dict):
                # What a reader calls a unit without a name holds the version of its page.
                units = outcome.reply.get("units", ())
                unnamed = [unit for unit in units if BOUND.search(unit["unit_ref"])][:1]
                named = [unit for unit in units if not BOUND.search(unit["unit_ref"])]
                for key in ("id", "unit_ref"):
                    outcome.reply.update({f"unnamed_{key}": unit[key] for unit in unnamed})
                    outcome.reply.update({f"named_{key}_{at}": unit[key] for at, unit in enumerate(named)})
            return outcome
        recorder.begin(at, self.store, step.tool, arguments, external=step.external)
        outcome = await served(self, at, step, arguments)
        recorder.end(outcome)
        semantic = outcome.reply.get("semantic") if isinstance(outcome.reply, dict) else None
        if isinstance(semantic, dict) and "review_token" in semantic:
            # A later step names a field at the top of a reply.
            outcome.reply["review_token"] = semantic["review_token"]
        return outcome

    asked = child._asked

    def named(at: candidate.At, step: Any, replies: list[Any]) -> Any:
        try:
            return asked(at, step, replies)
        except LookupError as absent:
            recorder.unprepared(at, str(absent))  # the case ends here, and no later call of it is recorded
            raise

    child._asked = named
    child.Sources, candidate.Python.call, planned.Transaction = Kept, call, lambda: recorder
    return child.main([*sys.argv[1:], "--planned"])


if __name__ == "__main__":
    raise SystemExit(main())

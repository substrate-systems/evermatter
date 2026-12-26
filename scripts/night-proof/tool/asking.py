"""Send reads over the manager's ordinary interfaces and follow each copy by its exact id."""

from __future__ import annotations

import contextlib
import json
import sqlite3
import time
from dataclasses import dataclass
from itertools import zip_longest
from uuid import uuid4

import httpx

from diagnostics import say
from evidence import COMMANDS, HEADER, PRIMARY, RECALL, REST, append, digest, entries, full, label, read, row_for, selected, totals, unjudged
from read_door_service import HEADERS, REST_KEY, result_of

TOOL_NAMES = {"read_page": PRIMARY[0], "query_records": PRIMARY[1], "search_memory": COMMANDS[2], "recall_context": RECALL}


@dataclass
class Request:
    tool: str
    arguments: dict
    command: str
    key: str


def requests(path: Path):
    """Deduplicate identical arguments first and interleave drawn and recorded requests."""
    kinds, seen = {}, set()
    for line in path.read_text().splitlines():
        row = json.loads(line)
        tool, arguments = row["tool"], row["arguments"]
        command = REST if row.get("rest") else TOOL_NAMES.get(tool)
        if command is None:
            continue
        key = digest([command, arguments])
        if key in seen:
            continue
        seen.add(key)
        kinds.setdefault((command, row["kind"] == "drawn"), []).append(Request(tool, arguments, command, key))
    for command in COMMANDS:
        recorded = kinds.get((command, False), [])
        drawn = kinds.get((command, True), [])
        yield command, [item for pair in zip_longest(recorded, drawn) for item in pair if item is not None]


def schedule(requests, history):
    """Give each distinct request a turn before repeating the comparable ones."""
    prior = {(row["request"], row["repeat"]): row for row in selected(history)}
    for request in requests:
        if (request.key, 0) not in prior:
            yield request, 0
    # A cancelled or failed attempt gets one more chance before deliberately repeated reads.
    tries = {}
    for row in history:
        slot = row["request"], row["repeat"]
        tries[slot] = tries.get(slot, 0) + 1
    for request in requests:
        old = prior.get((request.key, 0), {})
        if old and not full(old) and tries[request.key, 0] < 2:
            yield request, 0
    compared = {row["request"] for row in history if full(row)}
    comparable = [request for request in requests if request.key in compared]
    for repeat in range(1, 21):
        for request in comparable:
            if not full(prior.get((request.key, repeat), {})):
                yield request, repeat


class Caller:
    def __init__(self, service, work, shadow, path, key, version, stop, seconds):
        self.service, self.work, self.shadow, self.path = service, work, shadow, path
        self.key, self.version, self.stop, self.seconds = key, version, stop, seconds
        self.token, self.taken = service.token(), time.monotonic()

    def send(self, request, attempt, seconds):
        tagged = {HEADER.decode(): attempt}
        if request.command == REST:
            return self.service.ask(
                "POST", f"http://127.0.0.1:{self.service.port}{self.path}", seconds, json=request.arguments,
                headers={"authorization": f"Bearer {REST_KEY}", "x-evermatter-hook-session": "1",
                         "x-evermatter-hook-fetch": f"start.{attempt[:16]}", **tagged},
            )
        if time.monotonic() - self.taken > 1200:
            self.token, self.taken = self.service.token(), time.monotonic()
        return self.service.ask(
            "POST", f"http://127.0.0.1:{self.service.local_port}/mcp", seconds,
            headers={**HEADERS, "authorization": f"Bearer {self.token}", **tagged},
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                  "params": {"name": request.tool, "arguments": request.arguments}},
        )

    def ask(self, request, repeat, rows):
        attempt, began = uuid4().hex, time.monotonic()
        one = dict(key=self.key, command=request.command, request=request.key, repeat=repeat, attempt=attempt)
        append(self.work, one)
        code = None
        try:
            response = self.send(request, attempt, min(90, max(1, self.seconds())))
            if response.status_code != 200:
                code = f"HTTP_{response.status_code}"
            elif request.command != REST:
                reply = result_of(response)
                payload = reply.get("structuredContent") or {}
                error = payload.get("error") if isinstance(payload, dict) else None
                if isinstance(error, dict):
                    code = label(error.get("code")) or "WorkerError"
                elif reply.get("isError"):
                    code = "WorkerError"
        except (httpx.HTTPError, OSError, ValueError, LookupError, StopIteration, TypeError):
            code = "WorkerReplyUnavailable"
        link_file = self.work / "links" / f"{attempt}.json"
        # Judge 2 keeps the original row and may update it after a second read. The ingress completion
        # marker follows both reads. On a stop, recovery can still collect a committed first row.
        from evermatter import read_door

        end = time.monotonic() + 2 * read_door.SETTLE_SECONDS + 95
        found, now = None, time.monotonic()
        while not self.stop() and time.monotonic() < end and self.service.process.poll() is None:
            link = read(link_file, {})
            if link.get("done"):
                found = row_for(rows, link.get("copy"), self.version, request.command)
                code = (label(link.get("reason")) or code) if found is None else code
                break
            if not link and time.monotonic() > min(now + 4, began + 95):
                code = code or "NoCopy"
                break
            time.sleep(0.08)
        if found is None:
            link = read(link_file, {})
            ended = link.get("done") or not link
            return {**one, "finished": bool(ended), "reason": code or "ComparisonPending"}
        return {**one, **found, "finished": True, "seconds": round(time.monotonic() - began, 3)}


def lane(caller, command, pool, target, distinct):
    history = [entry for entry in entries(caller.work, caller.key).values() if entry["command"] == command]
    total, different = totals(selected(history), command)
    say(f"{command} lane ready, {total} full, {different} distinct, {len(pool)} inputs")
    ordered = list(pool)
    if not ordered:
        return
    with contextlib.closing(sqlite3.connect(f"{caller.shadow.as_uri()}?mode=ro", uri=True, timeout=4)) as rows:
        # Refresh the history for deliberate repeats so early successes in this very piece also qualify.
        for pass_number in (0, 1):
            for request, repeat in schedule(ordered, history):
                if caller.stop() or total >= target and different >= distinct:
                    return
                if repeat and not pass_number:
                    break
                found = caller.ask(request, repeat, rows)
                for _ in range(3):
                    if not unjudged(found) or caller.stop():
                        break
                    # A real difference would hide behind this reason. Ask at once again, on a store that is still.
                    append(caller.work, found)
                    history.append(found)
                    say(f"{command} differed while the store changed, asked again")
                    time.sleep(3)
                    found = caller.ask(request, repeat, rows)
                append(caller.work, found)
                # Recompute after a failed retry or a correction of the same repeat slot.
                history.append(found)
                if full(found):
                    total, different = totals(selected(history), command)
                    if total == 1 or total % 50 == 0:
                        say(f"{command} {total} full, {different} distinct")
                elif len(history) <= 5 or len(history) % 25 == 0:
                    say(f"{command} incomplete {found.get('reason') or found.get('verdict') or 'Unknown'}")
    say(f"{command} lane exhausted, {total} full, {different} distinct")

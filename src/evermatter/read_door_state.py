"""What a recall reads of the worker's memory, held in the read door before a recall asks for it (design D10, "Recall
state").

The worker owns all of it. ``Feed`` sends it over the control link's ``state`` connection: everything at the start, then
what changed, each time under the next number. A lease answer names the number that the door has to hold. The door
keeps it in ``COPY``. A recall reads it there (``fact``, ``due``) or in the module that holds it in the worker
too (what a caller was told), and never asks the worker.

The due list is the large part, and most recalls need a few of its pages, so the door keeps it as the text that
arrived.
"""

from __future__ import annotations

import json
import logging
import socket
import threading
import time
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import ExitStack
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

#: How often the worker looks for what changed. A recall in the door reads state that is at most this old, or passes.
PASS_SECONDS = 1.0
#: How long the worker waits before it asks again for a corpus that nothing published. A build reads the whole vault.
CORPUS_SECONDS = 30.0
#: The most entries' text that the worker makes before it sends it, so that a large list does not hold its interpreter.
_PIECE_BYTES = 1 << 18
#: The due list's families, each a table of its own, beside the tables of its other members.
_CATEGORY = "due.categories."
#: The due list's member that a recall reads whole.
_WHOLE = ("due.claims", f"{_CATEGORY}recurring_outcomes")


def _text(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=list).encode("utf-8", "surrogatepass")


# -- facts: what a frame reads of the worker's process ----------------------------------------------------------------


def _dreamer(_root: Path) -> dict[str, Any]:
    from . import dreamer

    return {"delivering": dreamer.delivering(), "failure": dreamer.failure()}


def _corpus(root: Path) -> bool:
    from . import record_governance

    return record_governance._LinkProjector.create(root, None, cold_index="never").index_available()  # noqa: SLF001


def _used(_root: Path) -> list[str]:
    """The pages that the vault's use raises (``working_set._used_paths``)."""
    from . import ranking_config, usage

    config = ranking_config.DEFAULT_RANKING
    activations = usage.activation_map(config)
    return sorted(path for path, value in activations.items() if usage.usage_multiplier(value, config) > 1.0)


#: How the worker finds each fact.
_FACTS: dict[str, Callable[[Path], Any]] = {
    "corpus": _corpus,
    "dreamer": _dreamer,
    "used": _used,
}


def fact(name: str, root: Path) -> Any:
    """One fact of the worker's process: in the door what the worker sent, else what this process finds."""
    return _FACTS[name](root) if COPY is None else COPY.facts[name]


# -- what a caller was told: kept in the same modules in both processes -----------------------------------------------

#: Held while a report is counted and while the feed reads, so that ``held`` names exactly the reports in what it sends.
_REPORTS_LOCK = threading.Lock()
#: The newest report of a door that this worker counted.
_held = 0.0


def _tables() -> dict[str, tuple[Any, dict[tuple[str, ...], Any]]]:
    """The lock and the dict of each table."""
    from . import episode_nudge, upkeep

    return {
        "episodes": (episode_nudge._LOCK, episode_nudge._STATE),  # noqa: SLF001
        "sittings": (upkeep._DELIVERY_LOCK, upkeep._LAST_SEEN),  # noqa: SLF001
        "days": (upkeep._DELIVERY_LOCK, upkeep._KEY_DAY),  # noqa: SLF001
    }


def _told() -> dict[str, dict[str, Any]]:
    from . import upkeep

    told: dict[str, dict[str, Any]] = {}
    for name, (lock, table) in _tables().items():
        with lock:
            told[name] = {json.dumps(key): value.seen if name == "sittings" else list(value)
                          for key, value in table.items()}
    with upkeep._DELIVERY_LOCK:  # noqa: SLF001
        told["vaults"] = dict(upkeep._VAULT_LAST)  # noqa: SLF001
    return told


def _tell(name: str, key: str, value: Any) -> None:
    """Take one entry of these tables over from the worker. None takes it out."""
    from . import upkeep

    if name == "vaults":
        lock, table, at = upkeep._DELIVERY_LOCK, upkeep._VAULT_LAST, key  # noqa: SLF001
    else:
        (lock, table), at = _tables()[name], tuple(json.loads(key))
        if value is not None:
            value = (upkeep._SessionActivity(value, None) if name == "sittings"  # noqa: SLF001
                     else tuple(value) if name == "days" else value)
    with lock:
        if value is None:
            table.pop(at, None)
        else:
            table[at] = value


def _count(report: Mapping[str, Any]) -> None:
    """Count a recall that the door answered, as the worker counts its own."""
    from . import episode_nudge, upkeep

    if report["episode"] is not None:
        episode_nudge.count(tuple(report["episode"]))
    if report["sitting"] is not None:
        upkeep.saw(tuple(report["sitting"]), report["at"])


def recalled(report: Mapping[str, Any]) -> None:
    """Count in the worker what a door reported (``Copy.recalled``)."""
    global _held
    with _REPORTS_LOCK:
        _count(report)
        _held = max(_held, report["at"])


# -- the worker's side ------------------------------------------------------------------------------------------------


class Feed:
    """What one door holds, and what it lacks."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.number = 0
        self._sent: dict[str, Mapping[str, Any]] = {}
        self._points: Any = None
        #: When the last whole pass began.
        self._looked = float("-inf")
        #: When this feed last asked for the corpus.
        self._asked = float("-inf")

    def newest(self) -> int | None:
        """The number that the door has to hold now. None when the last look was too long ago to say."""
        return self.number if self.number and time.monotonic() - self._looked < 2 * PASS_SECONDS else None

    def _state(self) -> tuple[dict[str, Mapping[str, Any]], Any, float]:
        from . import due_state_queue
        from .collection_store import runtime

        with _REPORTS_LOCK:
            tables: dict[str, Mapping[str, Any]] = dict(_told())
            held = _held
        tables["facts"] = facts = {name: find(self.root) for name, find in _FACTS.items()}
        if not facts["corpus"] and time.monotonic() - self._asked > CORPUS_SECONDS:
            # A recall only borrows the corpus. After a change of the access rules no save may come that publishes one.
            self._asked = time.monotonic()
            runtime.request_corpus_warm(self.root)
        found = due_state_queue.published(self.root)
        if found is None:
            # The list may miss a commit. The door keeps what it has, and serves nothing from it.
            return {**{name: table for name, table in self._sent.items() if name.startswith("due")}, **tables}, None, held
        payload, points = found
        rest = {}
        for member, value in payload.items():
            if member == "categories":
                tables.update({f"{_CATEGORY}{name}": pages for name, pages in value.items()})
            elif member == "claims" and isinstance(value, Mapping):
                tables["due.claims"] = value
            else:
                rest[member] = value
        tables["due"] = rest
        return tables, points, held

    def look(self) -> Iterator[bytes]:
        """One pass: the message that brings the door up to now, in pieces. Nothing when the door holds everything."""
        began = time.monotonic()
        tables, points, held = self._state()
        changed: list[tuple[str, str, Any]] = []
        for name in {**self._sent, **tables}:
            now, before = tables.get(name, {}), self._sent.get(name, {})
            if now is before:
                continue
            changed.extend((name, key, value) for key, value in now.items()
                           if key not in before or not (value is before[key] or value == before[key]))
            changed.extend((name, key, _GONE) for key in before if key not in now)
        if changed or points != self._points or not self.number:
            covers = None if points is None else {"store": points.store, "audit": points.audit, "txn": points.txn}
            yield _text({"number": self.number + 1, "held": held, "covers": covers, "entries": len(changed)}) + b"\n"
            yield from _pieces(changed)
            self.number += 1
            self._points = points
        self._sent = tables
        self._looked = began


_GONE = object()


def _pieces(changed: Iterable[tuple[str, str, Any]]) -> Iterator[bytes]:
    """Two lines for each entry: where it belongs, and its text. An empty text takes the entry out."""
    piece: list[bytes] = []
    size = 0
    for name, key, value in changed:
        entry = _text([name, key]) + b"\n" + (b"" if value is _GONE else _text(value)) + b"\n"
        piece.append(entry)
        size += len(entry)
        if size >= _PIECE_BYTES:
            yield b"".join(piece)
            piece, size = [], 0
    yield b"".join(piece)


#: The feed of the door that this worker serves now.
_feed: Feed | None = None


def newest() -> int | None:
    """What a lease answer says of the state: the number that the door has to hold, or None when it cannot serve one."""
    feed = _feed
    return None if feed is None else feed.newest()


def serve(sock: socket.socket, root: Path) -> None:
    """Keep the door at the other end of this connection up to date, until it ends."""
    global _feed
    from .foreground_activity import background_scope
    from .governance.principal import library_scope

    feed = _feed = Feed(root)
    try:
        with background_scope(root), library_scope():
            while True:
                begun = False
                try:
                    for piece in feed.look():
                        begun = True
                        sock.settimeout(None)
                        sock.sendall(piece)
                except OSError:
                    raise
                except Exception:  # noqa: BLE001 - the door passes recalls until a pass succeeds
                    log.warning("the read door's recall state could not be read", exc_info=True)
                    if begun:
                        # The door cannot tell where another message begins. It gets none, and passes every recall.
                        sock.settimeout(None)
                        sock.recv(1)
                        return
                sock.settimeout(PASS_SECONDS)
                try:
                    if not sock.recv(1):
                        return
                except TimeoutError:
                    pass
    finally:
        if _feed is feed:
            _feed = None


# -- the door's side --------------------------------------------------------------------------------------------------


class Copy:
    """What the worker sent, and the recalls that this door counted and the worker may not have."""

    def __init__(self) -> None:
        self.number = 0
        self.facts: dict[str, Any] = {}
        self._due: dict[str, dict[str, bytes]] = {}
        self._decoded: dict[str, dict[str, Any]] = {}
        self._covers: dict[str, Any] | None = None
        self._lock = threading.Lock()
        self._reports: list[dict[str, Any]] = []
        self._at = 0.0

    def take(self, lines: Any) -> bool:
        """Read one message and take it over whole. False when the worker is gone."""
        line = lines.readline()
        if not line:
            return False
        head = json.loads(line)
        entries = []
        for _ in range(head["entries"]):
            where, value = lines.readline(), lines.readline()
            if not value.endswith(b"\n"):
                return False
            entries.append((*json.loads(where), value[:-1]))
        with self._lock:
            told = set()
            for name, key, value in entries:
                if name.startswith("due"):
                    self._take_due(name, key, value)
                elif name == "facts":
                    self.facts[key] = json.loads(value)
                else:
                    _tell(name, key, json.loads(value) if value else None)
                    told.add((name, key))
            self._covers = head["covers"]
            # The worker's count of these callers replaced this door's, which holds later recalls too.
            self._reports = [report for report in self._reports if report["at"] > head["held"]]
            for report in self._reports:
                _count({"at": report["at"], **{
                    member: report[member] if (name, json.dumps(report[member])) in told else None
                    for member, name in (("episode", "episodes"), ("sitting", "sittings"))}})
            self.number = head["number"]
        return True

    def _take_due(self, name: str, key: str, value: bytes) -> None:
        whole = name in _WHOLE or not name.startswith(_CATEGORY)
        table: dict[str, Any] = (self._decoded if whole else self._due).setdefault(name, {})
        if value:
            table[key] = json.loads(value) if whole else value
        else:
            table.pop(key, None)

    def recalled(self, root: Path, turn: str, session: Any) -> dict[str, Any]:
        """Count a recall that this door answered, and return what the worker has to count too."""
        from . import episode_nudge, upkeep

        episode = episode_nudge.caller_key(root)
        # An empty turn is a hook's fetch, which opens no session (``commands.op_activate_context``).
        sitting = upkeep.delivery_key(root, session) if turn.strip() and self.facts["dreamer"]["delivering"] else None
        with self._lock:
            # A number of its own that grows, across doors too: the clock is the machine's.
            self._at = max(time.monotonic(), self._at + 1e-6)
            report = {"kind": "recalled", "at": self._at, "episode": episode and list(episode),
                      "sitting": sitting and list(sitting)}
            _count(report)
            self._reports.append(report)
        return dict(report)

    def due(self, paths: Iterable[str] | None) -> tuple[dict[str, Any], dict[str, Any] | None]:
        """The due list of these pages, or of the families that a recall reads whole, and the commit it covers."""
        with self._lock:
            picked = {} if paths is None else {
                name.removeprefix(_CATEGORY): {path: table[path] for path in paths if path in table}
                for name, table in self._due.items()}
            payload = {**self._decoded.get("due", {}), "claims": dict(self._decoded.get("due.claims", {}))}
            whole = {name.removeprefix(_CATEGORY): dict(self._decoded.get(name, {}))
                     for name in _WHOLE if name.startswith(_CATEGORY)}
            covers = self._covers
        read = {name: {path: json.loads(text) for path, text in table.items()} for name, table in picked.items()}
        return {**payload, "categories": {**read, **whole}}, covers


#: The door's copy. None in the worker, and in a door before its control link stands.
COPY: Copy | None = None


def due(root: Path, paths: Iterable[str] | None = None) -> tuple[dict[str, Any], dict[str, Any] | None] | None:
    """The due list for these pages and the commit that it covers. None when nothing here holds it."""
    from . import due_state_queue

    if COPY is not None:
        return COPY.due(paths)
    held = due_state_queue.published(root)
    if held is None:
        return None
    payload, points = held
    return payload, {"store": points.store, "audit": points.audit, "txn": points.txn}


def recurring() -> dict[str, Any] | None:
    """The due list's recurring outcomes, in the door. None in the worker, which holds the list itself."""
    return None if COPY is None else COPY.due(None)[0]


def current(link: Any) -> bool:
    """Whether this door holds everything that the worker's last lease answer named."""
    named = None if link is None else link.state  # read once: it can expire between two looks
    return COPY is not None and named is not None and COPY.number >= named


def follow(sock: socket.socket) -> None:
    """Take over what the worker sends until it ends. Runs in a thread of the door."""
    global COPY
    copy = COPY = Copy()
    with ExitStack() as held:
        lines = held.enter_context(sock.makefile("rb"))
        while copy.take(lines):
            pass

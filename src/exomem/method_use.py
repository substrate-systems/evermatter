"""Whether a method that activation served was then used, joined at owner readout from records the service keeps.

The served-context rows name each method a response served. The local read and write logs name what was read and
written afterwards. A later read of the method page, or of a file in its folder, is `opened`; a later successful write
to a page the method links to, or into a collection it links to, is `followed`. Activation does no work for this: the
join runs only when the owner asks. The logs belong to one host and service and carry no conversation identity, so
concurrent work by the same principal can produce the evidence, and the report says so.

The skills catalogue is reported apart, as offers: a skill the catalogue listed or named is offered, never selected, and a
later read of it is `opened`. Each read counts once however many offers precede it. For a skill read, `linked_opened`
says whether a read of a skill that it links followed.
"""

from __future__ import annotations

import bisect
import json
import logging
import sqlite3
import time
from collections.abc import Callable, Iterable, Sequence
from contextlib import closing
from datetime import datetime
from pathlib import Path
from typing import Any

from . import query_log, usage, vault, vault_skills

log = logging.getLogger(__name__)

#: How long after a serving a read or a write still counts as use of it (method-use-evidence contract).
METHOD_USE_WINDOW_MINUTES = 120
#: At most this many retained rows are joined, newest first, so a readout stays bounded as rows grow.
MAX_JOINED_ROWS = 2000
_WINDOW_SECONDS = METHOD_USE_WINDOW_MINUTES * 60
OBSERVED, NOT_OBSERVED, UNKNOWN = "observed", "not_observed", "unknown"
MEANING = (
    "Use evidence from this host's read and write logs within "
    f"{METHOD_USE_WINDOW_MINUTES} minutes of each serving. The logs carry no conversation identity, so other work "
    "by the same principal in that window can produce it; not observed means the logs hold no matching event in a "
    "closed window, and unknown covers an open window, a rotated or disabled log and a method with no destination. "
    "A link to another skill is no destination: a write to a skill page edits that skill and never counts as followed. "
    "Records import jobs commit outside the logged call, so their batches never count as followed. "
    "linked_opened counts the reads of the method, each in the window after a serving, that a read of a skill it links "
    "followed within the window; links are read from the skill as it is now, not as it was served."
)
CATALOGUE_MEANING = (
    "Skills that the catalogue offered, apart from the methods that a response served. An offer means the skill was "
    "listed or named among others; it is never selected or relevant, and an offer asks for no write, so this section "
    "reports no followed. Offered counts responses, not conversations. Opened counts the reads of the skill page, or of "
    f"a file in its folder, within {METHOD_USE_WINDOW_MINUTES} minutes after an offer, each read once however many "
    "offers precede it. Those reads come from any work on this host, since the read log carries no conversation identity. "
    "Opened is not observed only when an offer's window has closed inside the read log and no read followed it, and "
    "unknown when every offer is open or uncovered. offers_open counts offers whose window has not closed, "
    "offers_uncovered those that began before the read log or while logging was off, and offers_unrecorded the "
    "responses whose catalogue offers were not recorded. linked_opened counts the reads that a read of a skill that "
    "the skill links followed within the window, with links read from the skill as it is now. A skill can also appear "
    "under methods, and each section counts it. Catalogue collections are not counted here: their evidence stays with "
    "methods. A skill that the catalogue names without a line keeps, within one catalogue generation, the reference it "
    "first had. A skill delivered as a method contract carries its body and is never read, so linked_opened misses links "
    "read after it. Responses recorded before the release that records catalogues count nothing."
)
EXTENSION_MEANING = (
    "Reads of a skill's SKILL.md through the MCP skills extension: one row per read, so a client that holds a skill and "
    "uses it again reads it once more and counts again. A read delivers the whole body, so opened is not evaluated for "
    "it. The count is a read, not a use: it is shown as extension_reads until a check on the installed service has "
    "shown that reads track uses, and it is not claimed as invoked before then. The service cannot see a skill that "
    "the client loads from its own skill folder, or a client's cached copy of an extension skill, and no key reaches "
    "both a recall and a read, so no read is claimed to belong to the conversation that a serving reached. Rows are "
    f"kept as long as the served-context rows, and at most {MAX_JOINED_ROWS} of the newest are counted."
)


class _Events:
    """Successful events of one log by path, each path's times sorted, so a serving costs a lookup, not a scan."""

    def __init__(self, path: Path, field: str) -> None:
        times: dict[str, list[float]] = {}
        for row in usage.read_jsonl(path):
            if row.get("outcome", "success") != "success" or not row.get(field) or not row.get("ts_utc"):
                continue
            try:
                times.setdefault(str(row[field]), []).append(datetime.fromisoformat(str(row["ts_utc"])).timestamp())
            except ValueError:
                continue
        self.by_path = {key: sorted(value) for key, value in times.items()}
        self.earliest = min((value[0] for value in self.by_path.values()), default=None)
        self._paths = sorted(self.by_path)
        self._folders: dict[str, list[float]] = {}

    def times(self, target: str) -> list[float]:
        """The sorted times of events at `target`: one path, or every path under a folder target ending in `/`."""
        if not target.endswith("/"):
            return self.by_path.get(target, [])
        if target not in self._folders:
            # The paths under a folder are the sorted run from the folder to the first string past `folder/`
            # (`0` follows `/`), found by bisection and merged once per folder per readout.
            first = bisect.bisect_left(self._paths, target)
            past = bisect.bisect_left(self._paths, target[:-1] + "0")
            self._folders[target] = sorted(when for path in self._paths[first:past] for when in self.by_path[path])
        return self._folders[target]

    def any_between(self, targets: Iterable[str], start: float, end: float) -> bool:
        for target in targets:
            times = self.times(target)
            position = bisect.bisect_left(times, start)
            if position < len(times) and times[position] <= end:
                return True
        return False

    def covers(self, start: float) -> bool:
        """Whether the log holds events from `start` on: an earlier first event means no rotation hid one after it."""
        return self.earliest is not None and self.earliest <= start

    def first_covered(self, starts: Sequence[float]) -> int:
        """The index of the first of the sorted `starts` that `covers` accepts; the others began before the log."""
        return len(starts) if self.earliest is None else bisect.bisect_left(starts, self.earliest)


def _is_skill_page(path: str) -> bool:
    return path.rpartition("/")[2] == vault_skills.SKILL_FILE


def _read_target(path: str) -> str:
    """What a read of the page at `path` touches: a skill's whole folder, which holds its page, else the page itself."""
    folder = path.rpartition("/")[0]
    return folder + "/" if folder and _is_skill_page(path) else path


def _destinations(root: Path, method_path: str, resolver_for: Callable[[], Any]) -> tuple[str, ...]:
    """The pages the method page links to; a link to a collection manifest stands for the collection's folder.

    A method that is itself a collection manifest is followed by writes into its own collection too. A linked skill page
    is no destination: a write to it edits that skill.
    """
    from . import capture_method, structured_collections

    try:
        text = (root / method_path).read_text(encoding="utf-8")
    except OSError:
        return ()
    found: list[str] = []
    if method_path.rpartition("/")[2] == structured_collections.MANIFEST_FILENAME:
        found.extend((method_path, method_path.rpartition("/")[0] + "/"))
    _basename, rows = vault.inbound_rows(method_path, text)
    for _line, _context, target, _bucket in rows:
        path = capture_method.locate(root, target, resolver_for=resolver_for)
        if not path or path == method_path or _is_skill_page(path):
            continue
        if path.rpartition("/")[2] == structured_collections.MANIFEST_FILENAME:
            path = path.rpartition("/")[0] + "/"
        if path not in found:
            found.append(path)
    return tuple(found)


def _catalogue_rows(connection: sqlite3.Connection) -> tuple[list[tuple[float, str | None, str]], dict[str, list[str]]]:
    """The newest rows that recorded a catalogue, and the offered references of the generations they name.

    A sidecar from before the release has neither the columns nor the table: it records no catalogue.
    """
    columns = {row[1] for row in connection.execute("PRAGMA table_info(served_context)")}
    tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    if not {"skills_generation", "skills_turn_refs"} <= columns or "catalogue_offers" not in tables:
        return [], {}
    rows = connection.execute(
        "SELECT timestamp, skills_generation, skills_turn_refs FROM served_context "
        "WHERE skills_generation IS NOT NULL OR json_array_length(skills_turn_refs) > 0 ORDER BY timestamp DESC LIMIT ?",
        (MAX_JOINED_ROWS,),
    ).fetchall()
    generations = sorted({generation for _at, generation, _turn in rows if generation})
    offers: dict[str, list[str]] = {}
    for start in range(0, len(generations), 500):
        chunk = generations[start : start + 500]
        for generation, refs in connection.execute(
            f"SELECT generation, refs FROM catalogue_offers WHERE generation IN ({','.join('?' for _ in chunk)})",  # noqa: S608 - placeholders only
            chunk,
        ):
            offers[generation] = json.loads(refs)
    return rows, offers


def _extension_reads(connection: sqlite3.Connection) -> list[tuple[float, str]]:
    """The newest recorded reads of a skill through the extension; a sidecar from before the release has none."""
    tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    if "skill_invocations" not in tables:
        return []
    return connection.execute(
        "SELECT timestamp, ref FROM skill_invocations ORDER BY timestamp DESC LIMIT ?", (MAX_JOINED_ROWS,)
    ).fetchall()


def _state(events: _Events, start: float, targets: Sequence[str], now: float, *, logging_off: bool) -> str:
    if logging_off or not targets:
        return UNKNOWN
    end = start + _WINDOW_SECONDS
    if events.any_between(targets, start, end):
        return OBSERVED
    # A log that begins after the serving may have rotated the matching event away, and an open window may still
    # see it: neither is evidence that the method went unused.
    if not events.covers(start) or now < end:
        return UNKNOWN
    return NOT_OBSERVED


def _resolve_paths(root: Path, references: Iterable[str]) -> dict[str, str | None]:
    """The current page path of each reference, resolved together; None for one that names no page now.

    The memory refs among them share one identity census (`memory_refs.identifier_resolver_read_only`), where the
    lookup once ran per reference. A census that fails, as on a store backlog refusal, leaves every reference it held
    unresolved, and the evidence for those pages `unknown`.
    """
    from . import memory_refs

    wanted = {reference: reference.split("#", 1)[0] for reference in dict.fromkeys(references) if reference}
    try:
        resolve = memory_refs.identifier_resolver_read_only(root, wanted.values())
    except Exception:  # noqa: BLE001 - the evidence is advisory: an unavailable census leaves these references unresolved
        log.warning("method use references unresolved", exc_info=True)
        return dict.fromkeys(wanted)
    paths: dict[str, str | None] = {}
    for reference, spelled in wanted.items():
        try:
            path = resolve(spelled)
        except (OSError, ValueError, memory_refs.ReferenceError):
            path = None
        paths[reference] = path if path and (root / path).is_file() else None
    return paths


def _linked_skill_paths(root: Path, paths: Iterable[str], caller: Any) -> dict[str, list[str]]:
    """The page paths of the live skills that each skill page of `paths` links, as the `skill` block resolves them now.

    The links of every page resolve in one `skill_block.linked_batch`, so the catalogue is read once however many
    skills were read. A page that cannot be read, or links that cannot be resolved, leave `linked_opened` unknown.
    """
    from . import skill_block

    bodies: dict[str, str] = {}
    for path in paths:
        try:
            _frontmatter, bodies[path], _text = vault.parse_frontmatter((root / path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            log.warning("method use links unreadable: %s", path, exc_info=True)
    try:
        batch = skill_block.linked_batch(root, bodies, caller=caller)
    except Exception:  # noqa: BLE001 - the evidence is advisory: links that cannot be resolved leave linked_opened unknown
        log.warning("method use links unresolved", exc_info=True)
        return {}
    return {path: [linked_path for linked_path, _item in pairs] for path, pairs in batch.items()}


def _counted_reads(
    events: _Events, path: str | None, starts: Sequence[float], *, logging_off: bool,
) -> list[float] | None:
    """The times of reads of the page at `path` within the window after at least one of `starts` (sorted).

    Each read counts once, however many starts precede it: the logs carry no conversation identity, so one read cannot
    be split among the offers that it follows. None when the reads cannot be seen: logging is off or the page is gone.
    """
    if logging_off or path is None:
        return None
    times = events.times(_read_target(path))
    counted = []
    for position in range(bisect.bisect_left(times, starts[0]), bisect.bisect_right(times, starts[-1] + _WINDOW_SECONDS)):
        latest = bisect.bisect_right(starts, times[position]) - 1
        if latest >= 0 and times[position] - starts[latest] <= _WINDOW_SECONDS:
            counted.append(times[position])
    return counted


def _linked_opened(
    events: _Events, counted: Sequence[float] | None, linked_paths: Sequence[str], now: float,
) -> dict[str, Any]:
    """How many of the `counted` reads a read of a linked skill followed within the window, with the state of that count.

    It is not observed only when a counted read's window has closed inside the log and none followed it; a skill that
    links no other skill, or that was never read, is unknown, and an unknown state has no count.
    """
    if counted is None:
        return {"state": UNKNOWN, "count": None}
    targets = [_read_target(path) for path in linked_paths]
    followed = sum(events.any_between(targets, read, read + _WINDOW_SECONDS) for read in counted)
    closed = any(events.covers(read) and now >= read + _WINDOW_SECONDS for read in counted)
    state = OBSERVED if followed else NOT_OBSERVED if targets and closed else UNKNOWN
    return {"state": state, "count": None if state == UNKNOWN else followed}


def _offered_skills(
    rows: Sequence[tuple[float, str | None, str]], offers: dict[str, list[str]], paths: dict[str, str | None],
) -> tuple[dict[str, dict[str, Any]], int]:
    """Each offered skill by page with the sorted times of the responses that offered it, and the responses with no recorded offers.

    One page is one skill however its reference was spelled, and a response offers it once. Rows run newest first, so
    the reference kept for a page is the newest. Rows share generations, so each generation's references resolve to
    pages once, and a page's times merge the rows of the generations that offered it, once per distinct set of them.
    """
    pages: dict[str, dict[str, str]] = {}  # generation -> page -> the reference the generation lists it by
    carried: dict[str, list[float]] = {}  # generation -> the times of the rows that carried it
    generations: dict[str, list[str]] = {}  # page -> the generations that offered it
    turns: dict[str, list[float]] = {}  # page -> the times of the rows that chose it for their turn and offered it no other way
    references: dict[str, str] = {}  # page -> its newest reference
    unrecorded = 0
    for at, generation, turn_json in rows:
        listed: dict[str, str] = {}
        if generation in offers:
            if generation not in pages:
                pages[generation] = {}
                for reference in offers[generation]:
                    pages[generation].setdefault(paths.get(reference) or reference, reference)
                for page, reference in pages[generation].items():
                    references.setdefault(page, reference)
                    generations.setdefault(page, []).append(generation)
            carried.setdefault(generation, []).append(float(at))
            listed = pages[generation]
        elif generation:
            unrecorded += 1
        chosen = set()
        for reference in json.loads(turn_json):
            page = paths.get(reference) or reference
            references.setdefault(page, reference)
            if page not in listed and page not in chosen:
                chosen.add(page)
                turns.setdefault(page, []).append(float(at))
    merged: dict[tuple[str, ...], list[float]] = {}
    offered: dict[str, dict[str, Any]] = {}
    for page, reference in references.items():
        offering = tuple(generations.get(page, ()))
        if offering not in merged:
            merged[offering] = sorted(time for generation in offering for time in carried[generation])
        starts = sorted([*merged[offering], *turns[page]]) if page in turns else merged[offering]
        offered[page] = {"ref": reference, "starts": starts}
    return offered, unrecorded


def _offer_windows(events: _Events, starts: Sequence[float], now: float, *, logging_off: bool) -> tuple[int, int, int]:
    """How many of the sorted `starts` are open, uncovered and closed: each offer is in one, the uncovered first."""
    if logging_off:
        return 0, len(starts), 0
    uncovered = events.first_covered(starts)
    open_ = len(starts) - max(uncovered, bisect.bisect_right(starts, now - _WINDOW_SECONDS))
    return open_, uncovered, len(starts) - open_ - uncovered


def report(
    root: Path, sidecar: Path, *, resolver_for: Callable[[], Any], disabled: bool | None = None, now: float | None = None,
) -> dict[str, Any]:
    """Per served method and per offered catalogue skill: servings or offers, and the reads and writes that followed."""
    from . import context_views

    logging_off = query_log._disabled() if disabled is None else disabled  # noqa: SLF001 - the logs' own switch
    log_dir = query_log.current_log_dir()
    reads = _Events(log_dir / "reads.jsonl", "read_path")
    writes = _Events(log_dir / "writes.jsonl", "written_path")
    now = time.time() if now is None else now
    with closing(sqlite3.connect(sidecar.as_uri() + "?mode=ro", uri=True, timeout=1.0)) as connection:
        rows = connection.execute(
            "SELECT timestamp, task_context FROM served_context "
            "WHERE json_array_length(task_context, '$.methods.items') > 0 ORDER BY timestamp DESC LIMIT ?",
            (MAX_JOINED_ROWS,),
        ).fetchall()
        catalogue_rows, offers = _catalogue_rows(connection)
        extension_rows = _extension_reads(connection)
    servings = [
        (float(served_at), str(item.get("read_ref") or item.get("source_ref") or ""))
        for served_at, task_json in rows
        for item in (json.loads(task_json).get("methods") or {}).get("items", ())
    ]
    # Every reference of both sections resolves in one batch.
    references = {reference for _at, reference in servings if reference}
    references.update(reference for refs in offers.values() for reference in refs)
    references.update(reference for _at, _generation, turn in catalogue_rows for reference in json.loads(turn))
    references.update(reference for _at, reference in extension_rows)
    paths = _resolve_paths(root, references)

    methods: dict[str, dict[str, Any]] = {}
    served_at: dict[str, list[float]] = {}
    places: dict[str, tuple[str | None, tuple[str, ...]]] = {}
    for served, reference in servings:
        if not reference:
            continue
        if reference not in places:
            path = paths.get(reference)
            places[reference] = (path, _destinations(root, path, resolver_for) if path else ())
        path, destinations = places[reference]
        entry = methods.setdefault(reference, {
            "ref": reference, "path": path, "destinations": list(destinations), "served": 0,
            "opened": {OBSERVED: 0, NOT_OBSERVED: 0, UNKNOWN: 0},
            "followed": {OBSERVED: 0, NOT_OBSERVED: 0, UNKNOWN: 0},
        })
        entry["served"] += 1
        served_at.setdefault(reference, []).append(served)
        opened_targets = (_read_target(path),) if path else ()
        entry["opened"][_state(reads, served, opened_targets, now, logging_off=logging_off)] += 1
        entry["followed"][_state(writes, served, destinations, now, logging_off=logging_off)] += 1

    offered, unrecorded = _offered_skills(catalogue_rows, offers, paths)
    counted_methods = {
        reference: _counted_reads(reads, entry["path"], sorted(served_at[reference]), logging_off=logging_off)
        for reference, entry in methods.items()
    }
    counted_offers = {
        key: _counted_reads(reads, paths.get(entry["ref"]), entry["starts"], logging_off=logging_off)
        for key, entry in offered.items()
    }
    # A skill's links matter only to a skill that was read, and every read skill's links resolve together.
    counted_pages = [
        *((methods[reference]["path"], times) for reference, times in counted_methods.items()),
        *((paths.get(offered[key]["ref"]), times) for key, times in counted_offers.items()),
    ]
    read_skills = sorted({path for path, times in counted_pages if times and path and _is_skill_page(path)})
    caller = context_views.CallerView.current(root) if read_skills else None
    linked_paths = _linked_skill_paths(root, read_skills, caller) if read_skills else {}

    def linked(path: str | None) -> list[str]:
        return linked_paths.get(path or "", [])

    for reference, entry in methods.items():
        entry["linked_opened"] = _linked_opened(reads, counted_methods[reference], linked(entry["path"]), now)
    skills = []
    for key, entry in offered.items():
        path = paths.get(entry["ref"])
        open_, uncovered, closed = _offer_windows(reads, entry["starts"], now, logging_off=logging_off)
        counted = counted_offers[key]
        skills.append({
            "ref": entry["ref"], "path": path, "offered": len(entry["starts"]),
            "opened": {
                "state": OBSERVED if counted else NOT_OBSERVED if closed and counted is not None else UNKNOWN,
                "count": None if counted is None else len(counted),
            },
            "offers_open": open_, "offers_uncovered": uncovered,
            "linked_opened": _linked_opened(reads, counted, linked(path), now),
        })
    # One page is one skill however its reference was spelled; rows run newest first, so the newest spelling is kept.
    read_counts: dict[str, dict[str, Any]] = {}
    for _at, reference in extension_rows:
        page = paths.get(reference) or reference
        read_counts.setdefault(page, {"ref": reference, "path": paths.get(reference), "extension_reads": 0})["extension_reads"] += 1
    return {
        "state": "ready", "window_minutes": METHOD_USE_WINDOW_MINUTES, "rows_joined": len(rows),
        "rows_capped": len(rows) == MAX_JOINED_ROWS, "logging": "off" if logging_off else "on",
        "methods": sorted(methods.values(), key=lambda entry: (-entry["served"], entry["ref"])),
        "meaning": MEANING,
        "catalogue": {
            "rows_joined": len(catalogue_rows), "rows_capped": len(catalogue_rows) == MAX_JOINED_ROWS,
            "offers_unrecorded": unrecorded,
            "skills": sorted(skills, key=lambda entry: (-entry["offered"], entry["ref"])), "meaning": CATALOGUE_MEANING,
        },
        "extension_reads": {
            "rows_joined": len(extension_rows), "rows_capped": len(extension_rows) == MAX_JOINED_ROWS,
            "skills": sorted(read_counts.values(), key=lambda entry: (-entry["extension_reads"], entry["ref"])),
            "meaning": EXTENSION_MEANING,
        },
    }

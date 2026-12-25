"""Recall's cited recording: a recording's passage, served on the compiled page that cites it.

The context catalogue keeps recordings out of the leads, so a moment that only a recording's transcript holds would
never reach recall's reply. Discovery (`working_set.task_candidates`) runs `choose` after its fusion. A recording
qualifies when a compiled lead lists it in a source field and its best row beats chance for the rows of that lead's
own recordings; that lead then carries its passage. Otherwise a recording qualifies when its best row clears the dense
reading's own threshold and ranks within the lead limit, and a compiled page that lists it carries its passage, joining
the leads when it is not one. Compilation
(`context_task.compile_context`) projects the recording, cuts the passage (`Passage.of`) and seats it in the
reply's room.
"""

from __future__ import annotations

import bisect
import json
import logging
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

#: The request-budget stage of the step. It is a discovery stage, so a stop in it reads as a deadline.
STAGE = "working_set.task_context_cited_recording"
#: The recording's front-matter fields that say how its transcript was made, served unchanged with the passage.
# nosemgrep: ep-word-set -- field names that the media sidecar writer fixes (`preserve`, `extract`), not words
TRANSCRIPT_FIELDS = ("extracted_by", "speaker_verification", "asr_language")
#: The passage says where its lines come from, because the compact reply drops a lead's own `reason`. The allowance
#: charges this sentence with every passage, so it stays short.
PASSAGE_REASON = "These lines come from the machine transcript of a recording that this page cites."


@dataclass(frozen=True)
class Reading:
    """What one dense reading kept for the step.

    `threshold` is the level its chance band applied, or None when too few admitted rows calibrate one. `ranked`
    holds the best score of each allowed page that cleared it. `outside` holds each page outside the allowed set
    whose best fresh row cleared it, best first, as `(path, score, chunk)` with that row's `ChunkRef`. `best_of`
    reads the best score of the given pages from the same scores.
    """

    origin: str
    threshold: float | None
    ranked: Mapping[str, float]
    outside: Sequence[tuple[str, float, Any]]
    best_of: Callable[[Collection[str]], dict[str, float]]
    #: Each given page's best fresh row: `(score, ChunkRef, rows)`, `rows` counting the page's scored rows.
    best_rows: Callable[[Collection[str]], dict[str, tuple[float, Any, int]]]
    #: The level that the best of that many rows beats only by chance, calibrated on every row the reading scored;
    #: None when they are too few to calibrate (`chance_band.chance_floor`).
    floor: Callable[[int], float | None]


@dataclass
class Choice:
    """The step's outcome and the recording it chose: discovery fills it, and compilation finishes it."""

    outcome: str | None = None
    recording: str | None = None
    #: The `embedding_index.ChunkRef` of the recording's best row.
    chunk: Any = None
    #: The path of the page that carries the passage.
    carrier: str | None = None
    #: The ref of the lead that the brought-in page displaced.
    displaced: str | None = None
    #: The refs of the leads that the room did not hold while the passage was seated.
    evicted: list[str] = field(default_factory=list)

    def report(self) -> dict[str, Any]:
        """The block's `cited_recording` field."""
        report: dict[str, Any] = {"outcome": self.outcome}
        if self.displaced:
            report["displaced"] = self.displaced
        if self.evicted:
            report["evicted"] = list(self.evicted)
        return report


def choose(
    vault_root: Path, choice: Choice, *, reading: Reading | None, leads: list[dict[str, Any]],
    entries: Mapping[str, Any], covered: Collection[str], admitted: Callable[[Sequence[str]], set[str]],
    limit: int, depth: int, fresh: Any, checkpoint: Any,
) -> tuple[list[dict[str, Any]], list[str]]:
    """`leads` with the page that carries a cited recording's passage, and the step's missing reasons.

    `entries` are the catalogue entries the caller may be offered, by path. `covered` holds the refs that the turn
    slice serves, so a page it serves carries no passage. `admitted` gives the pages among its argument that pass a
    lead's admission legs, except catalogue eligibility. Fills `choice`; compilation may still turn `attached` or
    `brought_in` into `left_out`.
    """
    from . import context_task, lexstore, request_budget, working_set

    # The leads already found must still be projected, so the step may spend only what that leaves.
    with request_budget.leaving(request_budget.task_projection_reserve(len(leads))), lexstore.stopping_at_budget():
        if request_budget.skipped_at_deadline(STAGE):
            # This also covers a deadline that stopped the dense reading itself, which is no missing reading.
            choice.outcome = "skipped_deadline"
            return leads, ["budget"]
        if reading is None:
            choice.outcome = "dense_unavailable"
            return leads, []
        try:
            if _from_leads(vault_root, choice, reading=reading, leads=leads, entries=entries, covered=covered,
                           admitted=admitted, fresh=fresh, checkpoint=checkpoint):
                return leads, []
            if reading.threshold is None:
                # Too few admitted rows to calibrate a threshold: the reading cannot judge a recording.
                choice.outcome = "dense_unavailable"
                return leads, []
            if not reading.outside:
                choice.outcome = "none_qualified"
                return leads, []
            return _choose(
                vault_root, choice, reading=reading, leads=leads, entries=entries, covered=covered,
                admitted=admitted, limit=limit, depth=depth, fresh=fresh, checkpoint=checkpoint,
            )
        except (_Stopped, working_set.BudgetExhausted, context_task.TaskDeadline):
            working_set.note_stopped(STAGE)
            choice.outcome = "skipped_deadline"
            return leads, ["budget"]
        except _Unread:
            choice.outcome = "read_failed"
            return leads, ["lane_failed"]
        except Exception:  # noqa: BLE001 - the step is optional: a failed read keeps the leads and says so
            log.warning("cited recording step unavailable", exc_info=True)
            choice.outcome = "read_failed"
            return leads, ["lane_failed"]


class _Stopped(Exception):
    """The request deadline stopped one of the step's reads."""


class _Unread(Exception):
    """A store that the step reads cannot answer yet, such as a graph or a catalogue that is still catching up."""


def _from_leads(
    vault_root: Path, choice: Choice, *, reading: Reading, leads: list[dict[str, Any]], entries: Mapping[str, Any],
    covered: Collection[str], admitted: Callable[[Sequence[str]], set[str]], fresh: Any, checkpoint: Any,
) -> bool:
    """Attach to a compiled lead the best line of a recording that it lists, when that line beats chance.

    The lead vouches for the pages that its source fields list, so their rows are scored whatever their rank in the
    reading: a transcript in another language than the turn ranks below the pages written in it. The floor is the
    chance level for the rows of that lead's own audio and video pages (`Reading.floor`). True when a lead carries
    the passage.
    """
    from . import (
        chance_band,
        epistemic_graph,
        find_corpus,
        media_engines,
        note_types,
        transcript_passages,
    )

    type_basis = note_types.Basis(vault_root)
    notes: list[tuple[str, set[str]]] = []
    # Every lead, best first: the passage rides its lead in place, so a lower lead moves nothing above it. The lead
    # limit bounds the reads.
    for lead in leads:
        path = lead["source_ref"]
        if _served_by_slice(path, entries, covered):
            # The turn slice is another block with its own guard, so none of its items can carry the passage.
            continue
        # The page cache that discovery's other readers use; the leads are projected next, so this read is shared.
        page = find_corpus.CACHE.get(vault_root / path, vault_root)
        if page is None or not type_basis.selects(page.page_type, note_types.ranks_as_compiled):
            continue
        listed = epistemic_graph.source_link_paths(vault_root, page.frontmatter)
        notes.append((path, transcript_passages.cited_paths(listed)))
    wanted = set().union(*(paths for _note, paths in notes)) if notes else set()
    allowed = admitted(sorted(wanted)) if wanted else set()
    kinds = _ordering_rows(vault_root, allowed, fresh, checkpoint) if allowed else {}
    recordings = {
        path for path in allowed
        if (ranking := getattr(kinds.get(path), "ranking", None)) is not None
        and ranking.media_type in media_engines.SPEECH_KINDS
    }
    scored = reading.best_rows(recordings) if recordings else {}
    for note, paths in notes:
        rows = {path: scored[path] for path in paths & scored.keys()}
        # Each lead is tested on its own recordings' rows: the fewer rows a best line is picked from, the lower the
        # level that chance reaches (design D2).
        qualifying = chance_band.best_above_chance(rows, reading.floor)
        if qualifying:
            recording = qualifying[0]
            choice.recording, choice.chunk, choice.carrier = recording, rows[recording][1], note
            choice.outcome = "attached"
            return True
    return False


def _choose(
    vault_root: Path, choice: Choice, *, reading: Reading, leads: list[dict[str, Any]], entries: Mapping[str, Any],
    covered: Collection[str], admitted: Callable[[Sequence[str]], set[str]], limit: int, depth: int, fresh: Any,
    checkpoint: Any,
) -> tuple[list[dict[str, Any]], list[str]]:
    from . import epistemic_graph, media_engines, note_types

    ahead = sorted(-score for score in reading.ranked.values())

    def catalogue_ahead(score: float) -> int:
        """How many cleared catalogue pages score higher than `score`."""
        return bisect.bisect_left(ahead, -score)

    within = [row for row in reading.outside if catalogue_ahead(row[1]) < limit]
    # The admission legs come before the depth cut, so a page the caller may not read takes no place.
    allowed = admitted([path for path, _score, _chunk in within]) if within else set()
    candidates = [row for row in within if row[0] in allowed][:depth]
    if not candidates:
        choice.outcome = "none_qualified"
        return leads, []
    rows = _ordering_rows(vault_root, {path for path, _score, _chunk in candidates}, fresh, checkpoint)
    recordings = [
        row for row in candidates
        if (ranking := getattr(rows.get(row[0]), "ranking", None)) is not None
        and ranking.media_type in media_engines.SPEECH_KINDS
    ]
    # Recordings come best first, so `place` counts the admitted recordings that score at least as high.
    qualified = [row for place, row in enumerate(recordings) if catalogue_ahead(row[1]) + place < limit]
    if not qualified:
        choice.outcome = "none_qualified"
        return leads, []
    citing = epistemic_graph.naming_in_fields(
        vault_root, epistemic_graph.source_fields(), [path for path, _score, _chunk in qualified]
    )
    if citing is None:
        raise _Unread("the graph cannot say which pages cite a recording")
    listed = {page for pages in citing.values() for page in pages if page in entries}
    types = _ordering_rows(vault_root, listed, fresh, checkpoint) if listed else {}
    type_basis = note_types.Basis(vault_root)
    compiled = {
        page for page in listed
        if (ranking := getattr(types.get(page), "ranking", None)) is not None
        and type_basis.selects(ranking.page_type, note_types.ranks_as_compiled)
    }

    sliced = False
    lead_paths = [lead["source_ref"] for lead in leads]
    for recording, _score, chunk in qualified:
        pages = [page for page in citing.get(recording, ()) if page in compiled]
        servable = [page for page in pages if not _served_by_slice(page, entries, covered)]
        if pages and not servable:
            # The turn slice is another block with its own guard, so none of its items can carry the passage.
            sliced = True
            continue
        if not servable:
            continue
        choice.recording, choice.chunk = recording, chunk
        carrier = next((path for path in lead_paths if path in servable), None)
        if carrier is not None:
            choice.carrier, choice.outcome = carrier, "attached"
            return leads, []
        scores = reading.best_of(servable)
        carrier = min(servable, key=lambda page: (-scores.get(page, float("-inf")), page))
        entry = entries[carrier]
        lead = {"ref": entry.ref or carrier, "source_ref": carrier, "origins": [reading.origin]}
        choice.carrier, choice.outcome = carrier, "brought_in"
        if len(leads) < limit:
            return [*leads, lead], []
        choice.displaced = leads[limit - 1]["ref"]
        return [*leads[: limit - 1], lead], ["lane_truncated"]
    choice.outcome = "left_out" if sliced else "not_cited"
    return leads, []


def _served_by_slice(page: str, entries: Mapping[str, Any], covered: Collection[str]) -> bool:
    """Whether the turn slice serves `page`, by its path or its ref."""
    entry = entries.get(page)
    return page in covered or (entry is not None and (entry.ref or page) in covered)


def _ordering_rows(vault_root: Path, paths: set[str], fresh: Any, checkpoint: Any) -> Mapping[str, Any]:
    """The stored ranking rows of `paths`, which name each page's type and media type without reading it."""
    from . import lexstore

    # A file-mode vault answers `ordering_only` as `include_ranking` does, so both are asked for, as search asks.
    result = lexstore.eligibility_metadata_result(
        vault_root, paths, scope="kb", freshness=fresh, include_ranking=True, ordering_only=True,
        recall_checkpoint=checkpoint,
    )
    if result.readiness.status == lexstore.DEADLINE_STATUS:
        raise _Stopped
    if not result.readiness.complete:
        raise _Unread("the lexical catalogue cannot serve ranking rows")
    return result.value or {}


@dataclass
class Passage:
    """A recording's whole timed lines from its matched line on, served on the item that carries them.

    `fields` are what the wire carries besides the text. `ends` are the stored end offsets of the whole lines from
    the matched line on, so the passage grows by one line at a time.
    """

    fields: dict[str, Any]
    text: str
    start: int
    ends: list[int]
    withheld: list[tuple[int, int]]

    @classmethod
    def of(cls, recording: str, source: Any, chunk_text: str, turn: str) -> Passage | None:
        """The passage of the projected `recording` around its matched row; None when no timed line holds the match.

        The window is the one search shows for that row (`find_parts.passage_in` with whole lines), cut once from
        the projected body, without withheld spans. Offsets count the recording's stored text, so `read_memory`
        at `offset` opens the matched line.
        """
        from . import find_parts, preserve, provenance, semantic_segments, transcript_passages

        public = source.public
        frontmatter = public.get("frontmatter") or {}
        text = preserve.extracted_text(str(public.get("body") or ""))
        title = frontmatter.get("title")
        withheld = provenance.withheld_spans(text, owner_path=recording)
        # The window search shows never reaches past its passage bound around the chunk, so a long transcript is
        # cut to that reach first: locating the chunk over the whole body costs time that grows with the recording.
        lo, hi = _reach(text, chunk_text, find_parts.MAX_PASSAGE_CHARS)
        window = find_parts.passage_in(
            text[lo:hi], number=1, base=lo, chunk=chunk_text, title=title if isinstance(title, str) else None,
            query_norm=turn.lower().strip(),
            withheld=[(max(a, lo) - lo, min(b, hi) - lo) for a, b in withheld if a < hi and b > lo],
            whole_lines=True,
        )
        if window is None or "transcript_ts" not in window:
            return None
        start = int(window["passage"]["offset"])
        end = start + int(window["passage"]["length"])
        at = window["transcript_ts"]
        # The window opens on an earlier timed line when the segment did; recall serves from the matched line on.
        matched = next(
            (start + line for line, _end, ts in transcript_passages.timed_lines(text[start:end]) if ts == at), None,
        )
        if matched is None:
            return None
        ends, cursor = [], matched
        while cursor < end:
            stop = text.find("\n", cursor, end)
            stop = end if stop < 0 else stop
            ends.append(stop)
            cursor = stop + 1
        fields: dict[str, Any] = {
            "ref": source.ref or recording, "read_ref": recording, "source_ref": recording,
            "source_version": source.version, "title": source.title or recording,
            "at": semantic_segments.format_ts(at),
        }
        fields.update({
            name: frontmatter[name] for name in TRANSCRIPT_FIELDS
            if isinstance(frontmatter.get(name), str | int | float | bool)
        })
        fields["reason"] = PASSAGE_REASON
        return cls(fields, text, matched, ends, withheld)

    def served(self, lines: int, *, cap: int | None = None) -> dict[str, Any]:
        """The wire passage holding the first `lines` whole lines, its first line cut to `cap` characters if longer."""
        from . import context_task, extraction_parts, find_parts

        end = self.ends[lines - 1]
        shown = extraction_parts.without_spans(self.text, self.start, end, self.withheld)
        complete = lines == len(self.ends)
        if cap is not None and len(shown) > cap:
            shown = context_task._cut_lines(shown, cap)  # noqa: SLF001 - the block's one line cutter
            complete = False
            removed = [(max(s, self.start) - self.start, min(e, end) - self.start)
                       for s, e in self.withheld if s < end and e > self.start]
            end = self.start + (find_parts._stored_position(len(shown) - 1, removed) + 1 if shown else 0)  # noqa: SLF001
        return {**self.fields, "text": shown, "offset": self.start, "length": end - self.start, "complete": complete}


def _reach(text: str, chunk_text: str, bound: int) -> tuple[int, int]:
    """Whole lines of `text` within `bound` characters of the segment's first timed line; all of it when not found."""
    from . import transcript_passages

    lines = transcript_passages.timed_lines(chunk_text)
    first = chunk_text[lines[0][0] : lines[0][1]] if lines else ""
    at = text.find(first) if first else -1
    if at < 0:
        return 0, len(text)
    lo = text.rfind("\n", 0, max(0, at - bound)) + 1
    hi = text.find("\n", min(len(text), at + len(chunk_text) + bound))
    return lo, len(text) if hi < 0 else hi


def line(passage: Mapping[str, Any]) -> str:
    """The passage as the allowance charges it: its prose, as a lead's line charges the lead."""
    made = ", ".join(str(passage[name]) for name in TRANSCRIPT_FIELDS if name in passage)
    title = json.dumps(str(passage.get("title", "")), ensure_ascii=False)
    text = json.dumps(str(passage.get("text", "")), ensure_ascii=False)
    return f"Recording {title} at {passage.get('at', '')}{f' ({made})' if made else ''}: {passage.get('reason', '')} {text}"


def prepare(
    root: Path, caller: Any, choice: Choice, *, carriers: Collection[str], sources: dict[str, Any], query: str,
    affordable: Callable[[str], bool],
) -> tuple[Passage | None, list[str]]:
    """The chosen recording's passage once the leads are projected, and the block's missing reasons.

    `carriers` are the projected leads' paths. The recording gets a light projection, which applies the admission
    legs again and records the version that the final guard rechecks. The best row's segment comes from the vector
    store under the reading's chunk proof, as search reads a selected chunk. None, and `choice` says why, when no
    passage can be served.
    """
    from . import context_task, working_set

    if choice.outcome not in ("attached", "brought_in"):
        return None, []
    if choice.carrier not in carriers:
        # The carrier's own projection failed or ran out of time, and the lead loop already said so.
        choice.outcome = "left_out"
        return None, []
    if not affordable(choice.recording):
        working_set.note_stopped(context_task.PROJECTION_STAGE)
        choice.outcome = "left_out"
        return None, ["budget"]
    try:
        source = context_task.project_source(root, choice.recording, caller, cache=sources, light=True)
    except context_task.TaskDeadline:
        choice.outcome = "left_out"
        return None, ["budget"]
    if source is None:
        choice.outcome = "read_failed"
        return None, ["lane_failed"]
    chunk = choice.chunk
    try:
        segment = chunk.proof.index._texts_for([(chunk.path, chunk.chunk)], proof=chunk.proof)  # noqa: SLF001
    except Exception:  # noqa: BLE001 - a segment that cannot be read serves no passage, and the block says so
        log.debug("cited recording segment unavailable", exc_info=True)
        segment = {}
    if (chunk.path, chunk.chunk) not in segment:
        # The row changed since the reading, or the store cannot answer.
        choice.outcome = "read_failed"
        return None, ["lane_failed"]
    passage = Passage.of(choice.recording, source, segment[(chunk.path, chunk.chunk)], query)
    if passage is None:
        choice.outcome = "left_out"
    return passage, []


def seat(
    block: dict[str, Any], choice: Choice, passage: Passage | None, allowance: int, *,
    candidates: Sequence[dict[str, Any]], selected_paths: Collection[str],
) -> tuple[dict[str, Any] | None, list[str]]:
    """Seat the passage's carrier with the matched line, and return the carrier and the block's missing reasons.

    The carrier is the lead that `choice` names, or the served method item that the method-fit judgment selected
    in its place. The matched line is cut to the size of its carrier's own line when longer, so it can take about
    one lead's room. None, and `choice` says why, when no served item can carry it.
    """
    from . import context_task

    if passage is None:
        return None, []
    if choice.carrier in selected_paths:
        method = True
        carrier = next(
            (item for item in block["methods"]["items"] if item["source_ref"] == choice.carrier), None,
        )
        bare = None if carrier is None else {key: value for key, value in carrier.items() if key not in ("contract", "skill")}
    else:
        method = False
        carrier = next((item for item in candidates if item["source_ref"] == choice.carrier), None)
        bare = carrier
    if carrier is None:
        # The interpretation dropped the lead, or the room did not hold the selected method.
        choice.outcome = "left_out"
        return None, []
    cap = len(context_task.item_line(bare, method=method))
    served = passage.served(1, cap=cap)
    if not served["text"]:
        choice.outcome = "left_out"
        return None, ["budget"]
    carrier["recording_passage"] = served
    if not method:
        block["candidates"].append(carrier)
    if context_task.packet_chars(block) <= allowance:
        return carrier, []
    carrier.pop("recording_passage")
    if not method:
        block["candidates"].pop()
    choice.outcome = "left_out"
    return None, ["budget"]


def evicts(block: Mapping[str, Any], carrier: dict[str, Any], allowance: int) -> bool:
    """Whether the block, now over `allowance`, would fit without the passage on `carrier`."""
    from . import context_task

    passage = carrier.pop("recording_passage")
    try:
        return context_task.packet_chars(block) <= allowance
    finally:
        carrier["recording_passage"] = passage


def grow(block: Mapping[str, Any], carrier: dict[str, Any], passage: Passage, allowance: int) -> None:
    """Grow the seated passage by whole lines while the block fits `allowance`."""
    from . import context_task

    for lines in range(1, len(passage.ends) + 1):
        kept = carrier["recording_passage"]
        carrier["recording_passage"] = passage.served(lines)
        if context_task.packet_chars(block) > allowance:
            carrier["recording_passage"] = kept
            return


"""The link between a recording and a transcript that arrived as its own file.

`transcript_match` says whether one transcript's wording fits a recording's speech. This module
finds the transcripts to compare, checks that a link discloses nothing, and says what a link
writes on the recording's page. The page holds every link in `transcripts`, which projects the
`transcript_of` relation from the transcript (`relations.yaml`); the transcript's page never
changes. A comparison names the links it added in `transcripts_matched` and the time in
`transcripts_matched_at`, and `text_from` names the transcript whose text the recording holds.
The `page-fields` registry declares the three link fields as pointers that carry page links, so a
person's agent edits them on a Source page and disclosure removes a link to a page its reader may
not see. A comparison adds nothing to a page that has `transcripts`, so a link a person removed
does not return.
"""

from __future__ import annotations

import datetime as dt
import logging
import sqlite3
import time
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any, NamedTuple

from . import media_engines, media_types, transcript_match
from .vault import PathGuardError, content_hash, kb_root, parse_frontmatter, read_guarded_text

log = logging.getLogger(__name__)

TRANSCRIPTS = "transcripts"
MATCHED = "transcripts_matched"
MATCHED_AT = "transcripts_matched_at"
TEXT_FROM = "text_from"

#: Pages that one search returns, and so the most that one comparison reads and scores (D2).
CANDIDATE_LIMIT = 8

#: Seconds. A recording shorter than this is not compared before it is transcribed, because the two
#: samples would cost a large share of its transcription (D3). It is still linked after.
SHORTEST_BEFORE_TRANSCRIPTION = 4 * 60.0

#: Seconds for one comparison, its two samples included. A comparison before transcription that runs past it
#: ends, and the recording is transcribed as if no transcript existed; one after publication adds the links it
#: has found (D7).
COMPARISON_SECONDS = 10 * 60.0

#: Characters of one page's text that a comparison reads. More than a day of speech in timed lines fits in it,
#: so a longer page is not one recording's transcript, and it is not compared (D7).
READ_CHARACTERS = 4 * 1024 * 1024

#: Words of a transcript that stand for one sample when its text, not a recording, starts the search:
#: about thirty seconds of connected speech. The search only proposes recordings; each is then scored
#: on samples of its own text.
QUERY_WORDS = 75

#: A page or an original that moved or cannot be read (D7).
UNREADABLE: tuple[type[Exception], ...] = (OSError, UnicodeError, PathGuardError)

#: The page fields that a comparison writes on a recording, in the order a page shows them.
_WRITTEN = (TRANSCRIPTS, MATCHED, MATCHED_AT, TEXT_FROM)


def expected_failure(error: BaseException) -> bool:
    """Whether a failure that ended a comparison is one that it expects (D7): a page or an original that moved or
    cannot be read, or an index that cannot answer. The worker logs it as a warning; any other failure is a defect,
    which the worker logs as an error. An original that cannot be decoded and an engine that fails on a sample end
    `transcript_match.sample_recording` with a warning of their own.
    """
    from . import lexstore

    if isinstance(error, UNREADABLE):
        return True
    return isinstance(error, sqlite3.Error) and not lexstore.query_defect(error)


def log_failure(logger: logging.Logger, error: BaseException, message: str, *args: object) -> None:
    """Log a failure that ended a comparison or its recheck (D7): an expected one as a warning, a defect as an error."""
    logger.log(logging.WARNING if expected_failure(error) else logging.ERROR, message, *args, exc_info=error)


class Supplied(NamedTuple):
    """A transcript whose text a recording takes instead of being transcribed (D5).

    `transcripts` is every transcript that matched, as vault-relative page paths; `text_from` is the one
    whose text and engine name the recording takes, and `transcript_hash` the hash of its page when compared.
    """

    text: str
    engine: str
    transcripts: tuple[str, ...]
    text_from: str
    transcript_hash: str

    def payload(self) -> dict[str, Any]:
        """What a media result records beside the text and the engine."""
        return {"transcripts": list(self.transcripts), "text_from": self.text_from, "transcript_hash": self.transcript_hash}


def supplied_payload(value: object) -> dict[str, Any] | None:
    """`value` as a result's record of a supplied transcript, or None when it is not one."""
    if not isinstance(value, Mapping) or set(value) != {"transcripts", "text_from", "transcript_hash"}:
        return None
    transcripts, text_from, digest = value["transcripts"], value["text_from"], value["transcript_hash"]
    if (
        not isinstance(transcripts, list)
        or not 0 < len(transcripts) <= CANDIDATE_LIMIT
        or not all(_is_page_path(item) for item in transcripts)
        or text_from not in transcripts
        or not isinstance(digest, str)
        or len(digest) > 256
    ):
        return None
    return {"transcripts": list(transcripts), "text_from": text_from, "transcript_hash": digest}


def links_payload(value: object) -> dict[str, Any] | None:
    """`value` as the record of the links a comparison after publication adds, or None when it is not one.

    Each entry names a recording's page and the transcript pages it links to (`compare_published`).
    """
    entries = value.get("links") if isinstance(value, Mapping) and set(value) == {"links"} else None
    if not isinstance(entries, list) or not 0 < len(entries) <= CANDIDATE_LIMIT:
        return None
    checked = []
    for entry in entries:
        if not isinstance(entry, Mapping) or set(entry) != {"recording", "transcripts"}:
            return None
        transcripts = entry["transcripts"]
        if (
            not _is_page_path(entry["recording"])
            or not isinstance(transcripts, list)
            or not 0 < len(transcripts) <= CANDIDATE_LIMIT
            or not all(_is_page_path(item) for item in transcripts)
        ):
            return None
        checked.append({"recording": entry["recording"], "transcripts": list(transcripts)})
    return {"links": checked}


def _is_page_path(value: object) -> bool:
    return isinstance(value, str) and 0 < len(value) <= 1024 and value.endswith(".md") and "\n" not in value


#: Characters that end or split the target inside link brackets, or start a block reference there. The one set
#: for every writer that puts a page's path or a file's name into a link.
WIKILINK_DELIMITERS = frozenset("#|[]^")


# --- Links ---------------------------------------------------------------------------


def link_to(rel_path: str) -> str:
    """The link a comparison writes: the page's vault path, so it names one page and disclosure can withhold it."""
    return f"[[{rel_path.removesuffix('.md')}]]"


def reads_back(rel_path: str) -> bool:
    """Whether `link_to(rel_path)`, written in a frontmatter list, reads back as a link to that same path.

    The page writer quotes a list item and the link scan reads the written line, so a path with a quote or a
    blank at its end comes back as another target. Both sides are the real ones: `yaml_flow_list` and `inbound_rows`.
    """
    from .vault import inbound_rows, split_wikilink_target, wikilink_page_key, yaml_flow_list

    if WIKILINK_DELIMITERS.intersection(rel_path):
        return False
    rows = inbound_rows(rel_path, "links: " + yaml_flow_list([link_to(rel_path)]))[1]
    return [wikilink_page_key(split_wikilink_target(row[2])[0]) for row in rows] == [rel_path.removesuffix(".md")]


def links_in(value: object) -> list[str]:
    """The links a link field holds: its list, or its one value."""
    if isinstance(value, str):
        return [value] if value.strip() else []
    if isinstance(value, list):
        return [item for item in value if isinstance(item, str) and item.strip()]
    return []


def link_key(vault_root: Path, link: str) -> str:
    """What two links compare by: the page they name by path, or the link as written.

    A link by the full vault path and one by the path inside the knowledge base name the same page, and
    so do links with and without the `.md` suffix, an alias or a heading. A bare name compares as written.
    """
    target = link.strip()
    if target.startswith("[[") and target.endswith("]]"):
        target = target[2:-2]
    target = target.split("|", 1)[0].split("#", 1)[0].strip().removesuffix(".md")
    prefix = kb_root(vault_root).relative_to(vault_root).as_posix() + "/"
    return target.removeprefix(prefix) if prefix != "./" else target


def same_link(vault_root: Path, first: str, second: str) -> bool:
    return link_key(vault_root, first) == link_key(vault_root, second)


def matched_fields(vault_root: Path, transcripts: Iterable[str], *, text_from: str | None) -> dict[str, Any]:
    """The fields that one comparison writes on a recording that links to `transcripts` (page paths)."""
    links = [link_to(rel) for rel in transcripts]
    fields: dict[str, Any] = {
        TRANSCRIPTS: links,
        MATCHED: list(links),
        MATCHED_AT: dt.datetime.now(dt.UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
    }
    if text_from is not None:
        fields[TEXT_FROM] = link_to(text_from)
    return fields


def with_fields(content: str, fields: Mapping[str, Any]) -> str:
    """`content` with the comparison's fields set and every other byte kept."""
    from .record_formats import splice_markdown_frontmatter

    return splice_markdown_frontmatter(content, {name: fields[name] for name in _WRITTEN if name in fields})


def with_kept_links(rendered: str, original: str) -> str:
    """`rendered`, a page drawn again from its facts, with the links that `original` held.

    The links are no extraction fact: a person's choice stands through a repair, so a link that a person
    removed does not return. `text_from` goes, because the page drawn again holds no published text.
    """
    from .record_formats import splice_markdown_frontmatter

    held = parse_frontmatter(original)[0]
    kept = {name: held[name] for name in (TRANSCRIPTS, MATCHED, MATCHED_AT, "belongs_to") if name in held}
    return splice_markdown_frontmatter(rendered, kept) if kept else rendered


def without_text_from(content: str) -> str:
    """`content` without `text_from`: a publication of any other text clears it (D4)."""
    if TEXT_FROM not in parse_frontmatter(content)[0]:
        return content
    from .record_formats import splice_markdown_frontmatter

    return splice_markdown_frontmatter(content, {}, delete_fields=(TEXT_FROM,))


def unmatched(vault_root: Path, frontmatter: Mapping[str, Any], kept: list[str]) -> list[str]:
    """`transcripts_matched` without the links that `kept`, the new `transcripts`, no longer holds.

    A link that a person removes leaves both fields, so it no longer counts as a link to the transcript.
    """
    keys = {link_key(vault_root, link) for link in kept}
    return [link for link in links_in(frontmatter.get(MATCHED)) if link_key(vault_root, link) in keys]


def undo_due(vault_root: Path, frontmatter: Mapping[str, Any]) -> bool:
    """Whether a person removed the link to the transcript whose text the recording holds (D4)."""
    source = links_in(frontmatter.get(TEXT_FROM))
    if not source:
        return False
    return not any(same_link(vault_root, source[0], link) for link in links_in(frontmatter.get(TRANSCRIPTS)))


def link_writes(vault_root: Path, links: Iterable[tuple[str, Iterable[str]]]) -> list[Any]:
    """The page writes that add `links` (recording page, transcript pages), with the commit's checks (D4, D6).

    A recording that has `transcripts` by now gains nothing, and a transcript whose readers are no longer
    exactly the recording's is left out. Each write expects the page as it was read.
    """
    from .vault import PlannedWrite

    writes = []
    for recording, transcripts in links:
        try:
            content, guard = read_guarded_text(vault_root, vault_root / recording)
        except UNREADABLE as error:
            log.warning("transcript link: %s cannot be read, so it gains no link (%s)", recording, error)
            continue
        if TRANSCRIPTS in parse_frontmatter(content)[0]:
            continue
        try:
            own = disclosure_of(vault_root, recording)
            kept = [rel for rel in transcripts if own is not None and page_digest(vault_root, rel) is not None
                    and disclosure_of(vault_root, rel) == own]
        except Exception as error:  # noqa: BLE001 - a recheck that fails adds no link, as one that refuses (D7)
            log_failure(log, error, "transcript link: the recheck of %s failed", recording)
            continue
        if kept:
            writes.append(PlannedWrite(
                vault_root / recording,
                with_fields(content, matched_fields(vault_root, kept, text_from=None)),
                expected_hash=content_hash(content),
                guard=guard,
            ))
    return writes


def recording_original(vault_root: Path, sidecar_rel: str, frontmatter: Mapping[str, Any]) -> Path | None:
    """The original that the recording's page at `sidecar_rel` describes, or None when the page names none."""
    from . import originals

    evidence = frontmatter.get("evidence_file")
    if frontmatter.get("media_type") not in media_engines.SPEECH_KINDS or not isinstance(evidence, str) or not evidence:
        return None
    original = vault_root / evidence
    return original if originals.sidecar_path(original) == vault_root / sidecar_rel else None


def undo_ready(
    vault_root: Path, sidecar_rel: str, frontmatter: Mapping[str, Any], *, store: Any = None
) -> Path | None:
    """The recording's original when removing the supplying link can queue its own transcription now (D4).

    The link is gone, the page names its original, speech is enabled, the media runtime can run, and the
    recording has no extraction job in any state. A tool edit and the media sweep both ask this, so a sweep
    stops returning to a page whose undo cannot queue, and the two routes agree on which jobs hold it back.
    """
    from . import media_jobs, media_processing

    if not undo_due(vault_root, frontmatter):
        return None
    original = recording_original(vault_root, sidecar_rel, frontmatter)
    media_type = frontmatter.get("media_type")
    if original is None or not isinstance(media_type, str) or not media_engines.stage_enabled(media_type):
        return None
    if media_processing._runtime_unavailable(vault_root) is not None:  # noqa: SLF001 - the queue's own refusal
        return None
    held = (store or media_jobs.MediaJobStore(vault_root)).get_by_binary(original)
    return None if held is not None and held.do_ocr else original


def queue_undo(vault_root: Path, sidecar_rel: str, content: str) -> bool:
    """Queue the transcription that a person asked for by removing the link that supplied the text (D4).

    It queues the existing job that transcribes a recording again, which keeps the old text until the new
    text is published. Nothing is queued while the recording has an extraction job in any state, so a
    recording that fails is tried once.
    """
    from . import media_processing

    frontmatter = parse_frontmatter(content)[0]
    original = undo_ready(vault_root, sidecar_rel, frontmatter)
    if original is None:
        return False
    try:
        media_processing.reprocess_media(vault_root, original)
    except media_processing.MediaProcessingError as error:
        log.info("transcript link: %s keeps its text for now (%s)", sidecar_rel, error.code)
        return False
    return True


# --- Disclosure ----------------------------------------------------------------------


def disclosure_of(
    vault_root: Path, rel_path: str
) -> tuple[frozenset[str], str, bool, tuple[str, str] | None] | None:
    """The page's governance scopes, access tier, raw-protection mark and the container that holds it, or None
    when they cannot be read (D6).

    Two pages that agree on all four are read by the same readers. Equality is exact because the policy's
    selectors and exclusions cannot say that every reader of one may read the other. A container's own rules
    also decide who reads a page inside it, through the dependency that egress checks first
    (`document_containers.parent_for_path`), so a page inside a container never matches a page outside it.
    """
    from . import access, document_containers, reserved_paths
    from .governance import egress, raw_protection
    from .governance import policy as policy_module
    from .governance.membership import MembershipUnresolved

    try:
        scopes = egress.file_scopes(vault_root, rel_path, policy_module.load(vault_root))[0]
        tier = access.access_tier(vault_root, rel_path)
        try:
            container = document_containers.parent_for_path(vault_root, rel_path)
        except ValueError as error:
            # A container whose binding no longer holds is refused by egress too: its readers cannot be named.
            log.warning("transcript comparison: the container of %s cannot be read, so it is not used (%s)", rel_path, error)
            return None
    except (*UNREADABLE, MembershipUnresolved, reserved_paths.ReservedPathLeafError) as error:
        # A store that cannot answer for a container is no answer, as egress treats it.
        log.warning("transcript comparison: the readers of %s cannot be named, so it is not used (%s)", rel_path, error)
        return None
    return frozenset(scopes), tier, raw_protection.marked(rel_path), container


def same_disclosure(vault_root: Path, first: str, second: str) -> bool:
    mine = disclosure_of(vault_root, first)
    return mine is not None and mine == disclosure_of(vault_root, second)


# --- Pages ---------------------------------------------------------------------------


class _Page(NamedTuple):
    rel: str
    frontmatter: dict[str, Any]
    text: str
    digest: str


def _read(vault_root: Path, rel: str) -> _Page | None:
    """The page at `rel` with its whole text: an extraction with all its parts, or a page's body.

    None when it cannot be read, or when its text is longer than `READ_CHARACTERS`, which is read no further.
    """
    from . import extraction_parts

    path = vault_root / rel
    try:
        # No size check on the disk copy: in store mode the guarded read serves the stored page, and the
        # disk copy can be absent. The guarded read bounds the page; the parts are capped as they are read.
        content, _guard = read_guarded_text(vault_root, path)
        frontmatter, body, _block = parse_frontmatter(content)
        text = body
        if frontmatter.get("media_type"):
            text = ""
            for piece in extraction_parts.iter_texts(vault_root, path, content):
                text += piece
                if len(text) > READ_CHARACTERS:
                    return _too_long(rel)
    except UNREADABLE as error:
        log.warning("transcript comparison: %s cannot be read whole, so it is not compared (%s)", rel, error)
        return None
    if len(text) > READ_CHARACTERS:
        return _too_long(rel)
    return _Page(rel, frontmatter, text, content_hash(content))


def _too_long(rel: str) -> None:
    log.warning("transcript comparison: %s is longer than one recording's transcript, so it is not compared", rel)


def page_digest(vault_root: Path, rel: str) -> str | None:
    try:
        content, _guard = read_guarded_text(vault_root, vault_root / rel)
    except UNREADABLE as error:
        log.warning("transcript comparison: %s cannot be read, so it has no digest to agree with (%s)", rel, error)
        return None
    return content_hash(content)


def free_transcripts(vault_root: Path) -> set[str] | None:
    """The subtitles pages that no recording links to, which alone can supply text (D2); None when unknown.

    A link counts only in a recording's `transcripts`, read through the edges that field projects, so a
    transcript whose link a person removed is free again whatever else still names it.
    """
    from . import epistemic_graph, lexstore

    subtitles: list[str] = []
    after = ""
    while True:
        page = lexstore.pages_of_types(vault_root, {media_types.SUBTITLES}, after=after, limit=500)
        if page is None:
            return None
        subtitles += page
        if len(page) < 500:
            break
        after = page[-1]
    if not subtitles:
        return set()
    linked = epistemic_graph.named_in_field(vault_root, TRANSCRIPTS, subtitles)
    return None if linked is None else set(subtitles) - linked


def _phrases(sample: transcript_match.Sample) -> list[tuple[str, ...]]:
    words = sample.words
    return [tuple(words[at : at + transcript_match.TRIPLE_WORDS]) for at in range(len(words) - transcript_match.TRIPLE_WORDS + 1)]


def search(
    vault_root: Path,
    samples: Iterable[transcript_match.Sample],
    **filters: Any,
) -> list[str] | None:
    """At most `CANDIDATE_LIMIT` pages for the samples, one bounded search each (D2): pages both searches found first."""
    from . import lexstore

    found: list[list[str]] = []
    for sample in samples:
        phrases = _phrases(sample)
        if not phrases:
            return []
        hits = lexstore.phrase_candidates(vault_root, phrases, limit=CANDIDATE_LIMIT, **filters)
        if hits is None:
            return None
        found.append(hits)
    both = [rel for rel in found[0] if all(rel in other for other in found[1:])]
    rest = [rel for hits in found for rel in hits if rel not in both]
    return list(dict.fromkeys(both + rest))[:CANDIDATE_LIMIT]


# --- Comparison before transcription (D3 step 1) ---------------------------------------


def compare_before_transcription(
    vault_root: Path,
    recording_rel: str,
    original: Path,
    *,
    transcriber: Any = None,
) -> Supplied | None:
    """A transcript whose text the recording takes instead of being transcribed, or None to transcribe it.

    Only a subtitles page that no recording links to can supply text. A vault without one takes no sample.
    A match that cannot supply text adds nothing here: the comparison after publication links it.
    Busy-engine and memory signals propagate, as they do while transcribing (D7).
    """
    from . import lexstore

    if not lexstore.phrase_search_enabled():
        return None  # no search can find a transcript, so a sample would only delay the transcription
    started = time.monotonic()
    free = free_transcripts(vault_root)
    if not free:
        return None
    own = disclosure_of(vault_root, recording_rel)
    if own is None:
        return None
    samples = transcript_match.sample_recording(
        original, transcriber=transcriber, shortest=SHORTEST_BEFORE_TRANSCRIPTION
    )
    if samples is None or time.monotonic() - started > COMPARISON_SECONDS:
        return None
    candidates = search(vault_root, (samples.first, samples.second), file_types={media_types.SUBTITLES}, among=free)
    matches: list[tuple[_Page, transcript_match.Match]] = []
    for rel in candidates or ():
        if time.monotonic() - started > COMPARISON_SECONDS:
            return None
        page = _read(vault_root, rel)
        if page is None or disclosure_of(vault_root, rel) != own:
            continue
        verdict = transcript_match.match_transcript(samples.first, samples.second, page.text, samples.duration)
        if verdict.matches:
            matches.append((page, verdict))
    suppliers = [page for page, verdict in matches if verdict.supplies]
    if not suppliers:
        return None
    # Two versions of one set of subtitles both match; the one with more cue text gives the text.
    best = max(suppliers, key=lambda page: len(page.text))
    return Supplied(
        text=best.text,
        engine=str(best.frontmatter.get("extracted_by") or media_types.SUBTITLES),
        transcripts=tuple(page.rel for page, _verdict in matches),
        text_from=best.rel,
        transcript_hash=best.digest,
    )


def supply_holds(vault_root: Path, recording_rel: str, recording: Mapping[str, Any], supplied: Mapping[str, Any]) -> bool:
    """Whether a supplied transcript may still be published: the commit's recheck (D4, D6).

    The recording's page has no `transcripts` yet, the supplying page is unchanged, and every linked
    transcript is still read by exactly the recording's readers.
    """
    if TRANSCRIPTS in recording:
        return False
    try:
        if page_digest(vault_root, supplied["text_from"]) != supplied["transcript_hash"]:
            return False
        own = disclosure_of(vault_root, recording_rel)
        return own is not None and all(disclosure_of(vault_root, rel) == own for rel in supplied["transcripts"])
    except Exception as error:  # noqa: BLE001 - a recheck that fails refuses the supply, as one that refuses (D7)
        log_failure(log, error, "transcript comparison: the recheck of %s failed", recording_rel)
        return False


# --- Comparison after publication (D3 step 2) ----------------------------------------


def queue_comparison(vault_root: Path, binary: Path, sidecar: Path, media_type: str, text: str) -> None:
    """Queue the comparison of text that a publisher outside the media ledger's result transaction put on a page.

    Attached speech and a kept transcript from adoption call it after their page commit, so a crash between
    the two loses only this comparison (D3 step 2).
    """
    from . import media_jobs

    if worth_comparing(vault_root, media_type, text):
        media_jobs.MediaJobStore(vault_root).enqueue(
            media_jobs.MediaJob(binary, sidecar, media_type, do_ocr=False, do_match=True)
        )


def worth_comparing(vault_root: Path, media_type: str, text: str) -> bool:
    """Whether published text gets the comparison after publication (D3 step 2).

    The text must hold two samples. Text that is not a recording's is compared with recordings only, so a vault
    without a recording page compares nothing: one lookup per speech type decides. A recording filed later compares its
    own text with this one. A catalogue that cannot say leaves the comparison queued.
    """
    from . import lexstore

    if len(text) > READ_CHARACTERS or not lexstore.phrase_search_enabled() or not can_hold_samples(text):
        # Text over the cap is never read for a comparison (`_read`), so it is not queued for one.
        return False
    return media_type in media_engines.SPEECH_KINDS or lexstore.pages_of_types(
        vault_root, media_engines.SPEECH_KINDS, limit=1
    ) != []


def can_hold_samples(text: str) -> bool:
    """Whether published text is long enough for a comparison: two samples of at least the word minimum."""
    # Two samples need only their words, so a long text is counted from its start first.
    head = text[:_COUNT_PREFIX]
    if _holds_samples(_words(head)):
        return True
    return len(head) < len(text) and _holds_samples(_words(text))


_COUNT_PREFIX = 64 * 1024


def _holds_samples(words: list[str]) -> bool:
    return len(words) >= 2 * transcript_match.MIN_WORDS


def _words(text: str) -> list[str]:
    """A transcript's words as the search reads them: the tokenizer's, from its timed lines when it has them.

    A script written without spaces has many words in one run, so spaces cannot count them.
    """
    from . import bm25, semantic_segments

    cues = semantic_segments.parse_timed_lines(text)
    return [word for cue in cues for word in bm25.tokenize(cue.text, query=True)] if cues else bm25.tokenize(text, query=True)


def compare_published(vault_root: Path, rel: str) -> list[tuple[str, tuple[str, ...]]] | None:
    """The links that the text just published on the page at `rel` adds: (recording page, transcript pages).

    For a recording's text the candidates are other Sources with text; for any other Source's text they are
    recordings with text (D2). Each recording that has `transcripts` already, or that another policy covers,
    gains nothing. A comparison that runs past `COMPARISON_SECONDS` adds the links it has found. None when the
    index could not answer, so the stage is retried (D7).
    """
    from . import lexstore

    if not lexstore.phrase_search_enabled():
        return []  # a search that is switched off or missing from this build never answers, so nothing waits on it
    started = time.monotonic()
    page = _read(vault_root, rel)
    if page is None:
        return []
    if page.frontmatter.get("media_type") in media_engines.SPEECH_KINDS:
        if TRANSCRIPTS in page.frontmatter:
            return []
        samples = transcript_match.samples_of_text(page.text, _duration(page))
        if samples is None:
            return []
        candidates = search(
            vault_root, (samples.first, samples.second),
            other_than=media_engines.SPEECH_KINDS, sources_only=True, excluded_status=_prior_status(),
        )
        if candidates is None:
            return None
        own = disclosure_of(vault_root, rel)
        if own is None:
            return []
        found = []
        for candidate in candidates:
            if time.monotonic() - started > COMPARISON_SECONDS:
                break
            if candidate == rel or disclosure_of(vault_root, candidate) != own:
                continue
            other = _read(vault_root, candidate)
            if other is not None and transcript_match.match_transcript(
                samples.first, samples.second, other.text, samples.duration
            ).matches:
                found.append(candidate)
        return [(rel, tuple(found))] if found else []
    queries = _query_samples(page.text)
    if queries is None:
        return []
    candidates = search(vault_root, queries, file_types=media_engines.SPEECH_KINDS)
    if candidates is None:
        return None
    own = disclosure_of(vault_root, rel)
    if own is None:
        return []
    links = []
    for candidate in candidates:
        if time.monotonic() - started > COMPARISON_SECONDS:
            break
        recording = _read(vault_root, candidate)
        if recording is None or TRANSCRIPTS in recording.frontmatter or disclosure_of(vault_root, candidate) != own:
            continue
        samples = transcript_match.samples_of_text(recording.text, _duration(recording))
        if samples is not None and transcript_match.match_transcript(
            samples.first, samples.second, page.text, samples.duration
        ).matches:
            links.append((candidate, (rel,)))
    return links


def _duration(page: _Page) -> float | None:
    asr = page.frontmatter.get("asr")
    seconds = asr.get("duration_seconds") if isinstance(asr, Mapping) else None
    return float(seconds) if isinstance(seconds, (int, float)) and not isinstance(seconds, bool) and seconds > 0 else None


def _query_samples(text: str) -> tuple[transcript_match.Sample, transcript_match.Sample] | None:
    """Two stretches of a transcript's words at the sample positions, to search for the recordings it may belong to."""
    words = _words(text)
    if not _holds_samples(words):
        return None
    stretches = []
    for position in transcript_match.SAMPLE_POSITIONS:
        start = int(len(words) * position)
        stretch = tuple(words[start : start + QUERY_WORDS])
        stretches.append(transcript_match.Sample(stretch, tuple(0.0 for _ in stretch)))
    return stretches[0], stretches[1]


def _prior_status() -> str:
    """The status that a prior extraction's page carries, so a recording's older text never links to it."""
    from . import lifecycle_statuses

    return lifecycle_statuses.pack_status_for_class("superseded")

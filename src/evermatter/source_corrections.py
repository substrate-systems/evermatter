"""Immutable Source corrections, owned receipts, and admitted current-page reads."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import sqlite3
import time
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from functools import lru_cache
from pathlib import Path, PurePosixPath
from typing import Annotated, Any, TypeVar

from pydantic import ConfigDict, Field, TypeAdapter, ValidationError
from typing_extensions import TypedDict

from . import (
    access,
    capabilities,
    cli_ops,
    memory_refs,
    note_types,
    reserved_paths,
    source_capture,
    vault,
)

RECEIPT_MAX_BYTES = 16 * 1024
MAX_HOPS = 32


class SourceCorrection(TypedDict):
    __pydantic_config__ = ConfigDict(extra="forbid")

    supersedes: Annotated[str, Field(strict=True, min_length=1, max_length=4096)]
    expected_hash: Annotated[str, Field(strict=True, min_length=64, max_length=64)]
    reason: Annotated[str, Field(strict=True, min_length=1, max_length=2048)]


_CORRECTION = TypeAdapter(SourceCorrection)

T = TypeVar("T")


class SourceCorrectionUnavailable(ValueError):
    def __init__(self, message: str = "SOURCE_UNAVAILABLE: source is unavailable") -> None:
        super().__init__(message)


class SourceIdentityShared(SourceCorrectionUnavailable):
    """Another page that the caller may read holds the Source's id, so the two cannot be told apart."""


# The same words whether the page is missing, withheld or no Source, so the refusal reveals none of them.
_NAMES_NO_SOURCE = (
    "SOURCE_UNAVAILABLE: supersedes names no Source this connection can correct; "
    "pass the ref, path or id that read_page gives for it"
)


def validate_correction(value: object) -> SourceCorrection:
    try:
        correction = _CORRECTION.validate_python(value)
        source_capture.validate_sha256(correction["expected_hash"])
        if not correction["reason"].strip():
            raise ValueError
    except (ValidationError, ValueError):
        raise ValueError(
            "INVALID_SOURCE_CORRECTION: supply supersedes, expected_hash (the Source page's content_hash from "
            "read_page, not the file's SHA-256) and a nonempty reason"
        ) from None
    return correction


class SourceCorrectionUnchecked(SourceCorrectionUnavailable):
    """The search for the page that answers did not end at one page, so none is known and none is ruled out."""


def receipt_root(root: Path) -> Path:
    return vault.kb_root(root) / "_Sources" / "corrections"


_NOT_PERMITTED = (
    "SOURCE_CORRECTION_NOT_PERMITTED: this connection cannot record a Source correction; "
    "tell the person which value is wrong, and the vault owner can correct it"
)


def can_record(root: Path, reference: str) -> bool:
    """Whether this caller may write the correction receipt of `reference`, checked as the commit checks it.

    A restricted writer's grant does not reach the receipt root, so its commit would be refused after
    the work; asking first lets the capture offer a correction only to a caller who can make one.
    """
    from .governance import connector_boundary, membership

    try:
        path = _receipt_path(root, reference).relative_to(root).as_posix()
        connector_boundary.require_write(root, path, content=None)
    except (SourceCorrectionUnavailable, ValueError, OSError, connector_boundary.BoundaryUnavailable,
            membership.MembershipUnresolved):
        return False
    return True


def _receipt_path(root: Path, reference: str) -> Path:
    identity = memory_refs.canonical_id(reference)
    if identity is None:
        raise SourceCorrectionUnavailable
    return receipt_root(root) / f"{identity}.json"


def _captured_source(root: Path, rel_path: str) -> tuple[str, dict[str, Any]] | None:
    """Text and fields of the captured Source at `rel_path`; None for any other page and for one this caller may not read."""
    try:
        if not _authorizer(root)(rel_path):
            return None
        text, _guard = vault.read_guarded_text(root, root / rel_path)
        metadata, _body, _marker = vault.parse_frontmatter(text)
        if not note_types.Basis(root).selects(metadata.get("type"), note_types.captured_source):
            return None
    except (OSError, UnicodeError, ValueError):
        return None
    return text, metadata


def leave_out_route(root: Path, rel_path: str) -> str | None:
    """The sentence a refused delete adds for a captured Source: how to take a part of it out of later replies.

    A person who wants something forgotten is served by a replacement without it: a replaced Source speaks in no
    reply. The words stay stored, and the sentence has the assistant say so. None for any other page, for one this
    caller may not read or correct, and for one whose words stand in a kept file, which a new text cannot change.
    """
    # A delete can name a recording of any size; only a page is read here.
    if not rel_path.endswith(".md") or (captured := _captured_source(root, rel_path)) is None:
        return None
    text, metadata = captured
    try:
        replaced = has_correction(root, metadata)
    except SourceCorrectionUnavailable:
        return None
    if replaced:
        return (
            "A later text has replaced it, and recall and search give that one. If the later text still holds the "
            "part, correct that one: read_page on this page opens it. This text stays stored: tell the person that."
        )
    reference = memory_refs.ref_from_markdown(text)
    if (
        reference is None or metadata.get("evidence_file")
        or access.writable_reason(root, rel_path) is not None or not can_record(root, reference)
    ):
        return None
    from . import add

    # The same reading that the correction itself makes, so a field that it learns to keep is named here too.
    names = {"source_type": "source_kind", "why_captured": "why"}
    kept = [names.get(name, name) for name, value in add.correction_carry(text).items() if value is not True]
    fields = (
        f"The new text keeps these fields of this page unless you pass them: {', '.join(kept)}. Pass each one that "
        'holds the part, without it: "" or [] clears a field, but source_kind and domain need another value. '
        if kept else ""
    )
    return (
        "To take a part of it out of what later chats are given, call save_source with no files, a title and the "
        "whole text as content without that part, and "
        f'options.correction = {{"supersedes": "{reference}", "expected_hash": "<its content_hash from read_page>", '
        '"reason": "<why, without naming the part>"}. '
        f"{fields}The earlier text then leaves recall and search but stays stored: tell the person that."
    )


def correction_route(root: Path, rel_path: str) -> str | None:
    """The sentence an in-place edit's refusal adds for the captured Source at `rel_path`, or None for any other page.

    Sources are append-only, so an edit of one is refused; this names the governed correction, or says that this
    connection cannot record one, as the capture reply does (`can_record`). A recording with a transcript is sent to
    media reprocessing first, because re-saving it would duplicate the recording as a text-only Source. A page the
    caller may not read gets None, so the refusal never names its ref.
    """
    if (captured := _captured_source(root, rel_path)) is None:
        return None
    text, metadata = captured
    reference = memory_refs.ref_from_markdown(text)
    if reference is not None and not can_record(root, reference):
        sentence = _NOT_PERMITTED.split(": ", 1)[1]
        return sentence[0].upper() + sentence[1:] + "."
    correction = (
        f'options.correction = {{"supersedes": "{reference or "<the Source ref from read_page>"}", '
        '"expected_hash": "<its content_hash from read_page>", "reason": "<what was wrong>"}. '
        'A correction keeps every field it leaves out (url "" removes the url) and keeps the stored original.'
    )
    from . import media_engines, media_processing

    media_type = metadata.get("media_type")
    recording = metadata.get("evidence_file")
    speech = (
        isinstance(media_type, str) and isinstance(recording, str) and recording
        and media_engines.engine_for(media_type) == media_engines.SPEECH
        and media_processing.has_completed_transcript(text, media_type=media_type)
    )
    if speech and not capabilities.has_doors():
        again = capabilities.active_call_text(
            "process_media", {"operation": "reprocess", "path": recording, "languages": ["<code>"]})
        return (
            f"To fix this recording's transcript, call {again} with the code of each language that is spoken in it. That "
            "replaces the transcript and keeps the old one on a linked prior page. "
            "To correct its title, kind or url instead, call save_source with no files, the corrected title, kind and "
            f"url, and {correction}"
        )
    if speech:
        return (
            "To fix this recording's transcript, call manage_memory(operation=\"media.reprocess\", "
            f'arguments={{"path": "{recording}", "language": "<the code of the language it is spoken in>"}}); '
            'for a recording in several named languages pass "languages": ["<code>", "<code>"] instead of language, '
            'for languages you cannot name pass "multilingual": true, and for separate microphones pass "tracks". Reprocess replaces the transcript and keeps the old one on a linked prior page. '
            "To correct its title, kind or url instead, call save_source with no files, the corrected title, kind and "
            f"url, and {correction}"
        )
    return (
        "To correct this Source, call save_source with no files (a text Source passes its text as content again), "
        f"the corrected title, kind and url, and {correction}"
    )


def _named_path(root: Path, value: str) -> str:
    """The page `supersedes` names, by any name read_page takes: a ref, a path, a short id or a title.

    `expected_hash` binds the correction to that page's exact content, so a title cannot land it on another page.
    """
    from . import page_names

    try:
        # A Source often shares its title with the note compiled from it; the Source is the one a correction means.
        named = page_names.resolve_page(
            root, value, prefer=page_names.prefer_source, field="supersedes",
        )
    except ValueError:
        # A name that matches several pages raises `AmbiguousTitle`, an OpError, and keeps its candidate list.
        raise SourceCorrectionUnavailable from None
    return _path(root, named)


def _path(root: Path, value: str) -> str:
    resolved = memory_refs.resolve_identifier(root, value)
    if not resolved.endswith(".md"):
        resolved += ".md"
    return reserved_paths.resolve_physical_relative(root, resolved)


def _authorizer(root: Path) -> Callable[[str], bool]:
    from . import record_governance

    return record_governance.full_release_filter(root)


def _read_page(root: Path, path: str, authorize: Callable[[str], bool]):
    if not authorize(path):
        raise SourceCorrectionUnavailable
    text, guard = vault.read_guarded_text(root, root / path)
    metadata, _, marker = vault.parse_frontmatter(text, strict=True)
    return text, guard, metadata, marker


class SourceCardRefusal(ValueError):
    """A page the caller may read cannot be corrected for a reason that the caller can act on."""


#: Not finding out is never a finding: another try can answer.
_LOOKUP_INCOMPLETE = (
    "SOURCE_LOOKUP_INCOMPLETE: nothing was saved, because Evermatter could not finish checking this Source just now; "
    "send the same correction again in a moment"
)


def card_outdated(
    card: str, recorded: str | None, place: str | None = None, *, belongs: str | None = None
) -> SourceCardRefusal:
    """The refusal for a card that does not match its original. `recorded` is the path that the card gives, if any.

    The caller may read `card`. `place` is where the original was found, beside its card with the bytes that the
    card records, for a caller who may read it. Without it no new path is proved, so the text advises none: the
    path in the card can be the only right one left. `belongs` is the name that the card must have when the
    original is intact at the recorded path and only the card's own name or folder is wrong.
    """
    if recorded is None:
        problem = "cannot be read as a card"
        remedy = "repairs the fields at the top of that card, or puts the page itself there if it is a link"
    elif belongs is not None:
        problem = f"is not at the name where the card of its original {recorded!r} belongs"
        # A copy of the card is told the name of the real one, which a replace by hand would lose.
        remedy = f"moves that card to {belongs!r} if no other file has that name, or else removes this copy"
    elif place is None:
        problem = f"does not describe its original {recorded!r} as it is now"
        remedy = "puts the original back as it was, or repairs the fields at the top of that card"
    elif place == recorded:
        problem = f"has the bytes of its original {recorded!r} right, but its governance_companion is not valid"
        remedy = "repairs governance_companion in that card"
    else:
        problem = "does not name the place where its original is now"
        remedy = f"sets evidence_file and governance_companion.artifact_path in that card, where present, to {place!r}"
    return SourceCardRefusal(
        f"SOURCE_CARD_OUTDATED: nothing was saved, because the card {card!r} {problem}; "
        f"the vault owner {remedy}, then send the correction again"
    )


def may_read(root: Path, path: str, authorize: Callable[[str], bool] | None = None) -> bool:
    """Whether the caller may hear about `path`, which a page's own fields or its name give.

    The release rules place only a page that is there: for a missing one a scope can neither tell that it applies
    nor that it does not. So an unrestricted caller hears of every name, stored or not, and a restricted one only
    of a name where something is stored and released; for them a missing and a withheld page read alike.
    """
    from . import originals
    from .governance import egress

    try:
        path = PurePosixPath(path).as_posix()
        if access.refuse_if_excluded(root, path):
            return False
        if not egress.caller_restricted(root):
            return True
        # Both are always asked, so the work does not tell a missing page from a withheld one either.
        released = (authorize or _authorizer(root))(path)
        return originals.original_state(root, path).present and released
    except (OSError, ValueError, reserved_paths.ReservedPathLeafError):
        return False


def _raw_page(root: Path, path: str) -> source_capture.RawPageStanding | None:
    """The page's standing, None for a page outside the raw lanes or one that is gone."""
    return source_capture.raw_page_standing(root, path) if vault.in_append_only_tree(path) is not None else None


def _refuse_unsettled(root: Path, standing: source_capture.RawPageStanding) -> None:
    """Refuse a page whose own card does not match its original, with words that tell of no withheld page."""
    if not standing.unsettled:
        return
    card = standing.unsettled[0]
    item = standing.inputs[card]
    authorize = _authorizer(root)
    if not may_read(root, card, authorize):
        raise SourceCorrectionUnavailable
    if item.invalid:
        raise card_outdated(card, None)
    # A path that misses its place explains more than a changed original does.
    recorded, digest, size, _valid = min(item.bindings, key=lambda binding: binding[3])
    # Asked before anything says whether the original is there, so a missing and a withheld one read alike.
    if not may_read(root, recorded, authorize):
        raise SourceCorrectionUnavailable

    def intact(place: str) -> bool:
        found = standing.inputs.get(place)
        if found is None:
            there = _raw_page(root, place)
            found = None if there is None else there.page
        return found is not None and (found.sha256, found.size) == (digest, size)

    names = source_capture.binding_card_names(recorded)
    for place in (
        *(page for page in standing.inputs if card in source_capture.card_names(page)),
        PurePosixPath(card).with_name(PurePosixPath(recorded).name).as_posix(),
    ):
        if card not in source_capture.card_names(place) or not may_read(root, place, authorize):
            continue
        if (place != recorded or card in names) and intact(place):
            raise card_outdated(card, recorded, place)
    if card not in names and intact(recorded):
        same = PurePosixPath(recorded).with_name(PurePosixPath(card).name).as_posix()
        raise card_outdated(card, recorded, belongs=same if same in names else names[0])
    raise card_outdated(card, recorded)


def _require_canonical_page(root: Path, path: str, source: str) -> None:
    """Refuse a page that a card binds as its original, reading only the cards that can."""
    if any(source_capture.entry_at(root / card) is not None for card in source_capture.card_names(path)):
        _canonical_standing(root, path, source)


def _canonical_standing(root: Path, path: str, source: str) -> source_capture.RawPageStanding:
    standing = _raw_page(root, path)
    if standing is None or standing.page.sha256 != hashlib.sha256(source.encode("utf-8")).hexdigest():
        raise SourceCorrectionUnavailable
    _refuse_unsettled(root, standing)
    if not standing.canonical:
        raise SourceCorrectionUnavailable
    return standing


def _identity_owners(root: Path, identity: str, *, besides: str | None = None) -> list[str]:
    """The canonical raw pages that hold `identity` now, from the index of identities and each page it names.

    The index has no row for a page in a folder that the scan rule excludes, such as `_archive`, where a person may
    have moved a Source. An unrestricted caller looks through those folders only when the index names no owner.
    A restricted one who asks for a successor always does, and the find is dropped when the index named an owner:
    otherwise the work would tell whether a page that they may not read is in the index. With `besides`, the caller
    reads the page that holds the identity, so there is nothing to hide.
    """
    from .collection_store import connection
    from .governance import egress

    try:
        named = memory_refs.paths_for_ids_read_only(root, [identity]).get(identity, ())
    except (sqlite3.Error, connection.CollectionStoreError) as error:
        raise source_capture.SourceCaptureError(source_capture.LOOKUP_INCOMPLETE) from error
    # Before any page is judged, so that no answer about one can end the call without the look.
    looked = (source_capture.excluded_raw_pages_holding(root, {identity})
              if besides is None and egress.caller_restricted(root) else None)
    owners = [path for path in named if path != besides and _owns(root, path, identity)]
    if owners or besides in named:
        return owners
    if looked is None:
        looked = source_capture.excluded_raw_pages_holding(root, {identity})
    return [path for path in looked.get(identity, ()) if path != besides and _owns(root, path, identity)]


def _owns(root: Path, path: str, identity: str) -> bool:
    """Whether the raw page at `path` is a canonical page that holds `identity`.

    A page that a card records as its original is bytes, not an owner, also while the card names the place
    where that original was before a move: the bytes that the card records prove which file it describes.
    """
    try:
        standing = _raw_page(root, path)
    except source_capture.SourceCaptureError:
        if not may_read(root, path):
            raise SourceCorrectionUnavailable from None
        raise
    return (standing is not None and memory_refs.read_identity(standing.page.fields).id == identity
            and standing.canonical and not standing.recorded_by_card)


def _canonical_reference_path(root: Path, reference: str) -> str:
    identity = memory_refs.parse_memory_ref(reference)
    try:
        paths = [] if identity is None else _identity_owners(root, identity)
    except cli_ops.OpError:
        raise SourceCorrectionUnchecked from None  # The index cannot name the page now, so no page is shown.
    if len(paths) > 1:
        raise SourceCorrectionUnchecked
    if not paths:
        raise SourceCorrectionUnavailable
    return paths[0]


def _receipt(root: Path, reference: str) -> tuple[dict | None, vault.PathGuard]:
    target = _receipt_path(root, reference).relative_to(root).as_posix()
    with reserved_paths._subsystem_authority_scope("source_corrections"):
        try:
            (root / target).lstat()
        except FileNotFoundError:
            return None, vault.PathGuard.capture(root, target, leaf_policy="absent")
        raw, guard = vault.read_bounded_guarded_bytes(root, target, limit=RECEIPT_MAX_BYTES)
    entry = json.loads(raw)
    # These keys and the version are the fixed correction receipt schema.
    if (not isinstance(entry, dict) or set(entry) != {
        "version", "old_ref", "new_ref", "new_path", "expected_hash", "reason", "timestamp"
    } or type(entry["version"]) is not int or entry["version"] != 1
        or memory_refs.canonical_id(entry["old_ref"]) != memory_refs.parse_memory_ref(reference)
        or not isinstance(entry["new_path"], str)
        or memory_refs.canonical_id(entry["new_ref"]) is None):
        raise SourceCorrectionUnavailable
    validate_correction({
        "supersedes": entry["old_ref"], "expected_hash": entry["expected_hash"], "reason": entry["reason"]
    })
    if not isinstance(entry["timestamp"], str):
        raise SourceCorrectionUnavailable
    dt.datetime.fromisoformat(entry["timestamp"].replace("Z", "+00:00"))
    return entry, guard


def has_correction(root: Path, metadata: dict) -> bool:
    """Inspect only an already-admitted page's deterministic correction slot."""
    identity = memory_refs.read_identity(metadata).id
    if identity is None:
        return False
    try:
        entry, _guard = _receipt(root, memory_refs.memory_ref(identity))
        return entry is not None
    except (OSError, ValueError, TypeError, KeyError):
        raise SourceCorrectionUnavailable from None


# --- Which page still speaks ------------------------------------------------------------------
#
# A Source with a receipt is answered from by no reply; its successor is, on its own words. This is
# a second question beside "who may read" (`find.caller_admission`, a `keep` filter), and the two
# never share a value: code reads any admission check as "a restricted caller", and the owner of a
# vault with one receipt is still the owner.


@dataclass(frozen=True, slots=True)
class Silence:
    """The pages of one vault that no reply may name or quote, for the owner too: the replaced Sources, and the
    pages in a folder that the access policy closed. False, and covering nothing, while there is neither.

    A stored row, a sidecar and a cache keep a page that left; each reader of one leaves out what this covers. So a
    folder is closed at once, and not after the pass that takes its rows away.
    """

    #: The memory ids that the receipts' file names state.
    identities: frozenset[str] = frozenset()
    #: Where the pages that hold those ids are.
    pages: frozenset[str] = frozenset()
    #: The folders beside those pages that hold the further parts and frames of the same original.
    folders: frozenset[str] = frozenset()
    #: The ids whose page no index could name just now. "Could not look" is never "nothing replaced":
    #: `covers` then reads the id of each page that it is asked about.
    unplaced: frozenset[str] = frozenset()
    root: Path | None = None
    #: The read of the access policy that `opened` judges by; empty while no folder is closed.
    policy: str = ""
    opened: Callable[[str], bool] | None = field(default=None, compare=False)

    def __bool__(self) -> bool:
        return bool(self.identities) or self.opened is not None

    def covers(self, path: str) -> bool:
        """Whether no reply may name the page at `path`."""
        return self.opened is not None and not self.opened(path) or self.replaces(path)

    def names(self, value: str) -> bool:
        """Whether a string in a stored finding is the path of such a page or of a file in a closed folder."""
        return (value.endswith(".md") or "/" in value) and self.covers(value)

    def replaces(self, path: str) -> bool:
        """Whether the page at `path` is a replaced Source, or a part or frame of one."""
        return path in self.pages or path.rpartition("/")[0] in self.folders or (
            self.root is not None and bool(self.unplaced)
            and any(_identity_seen(self.root, page) in self.unplaced for page in _page_and_owner(path))
        )

    def covers_page(self, page: Any) -> bool:
        """`covers` for a page already in hand: its own id also decides, wherever the page is by now."""
        return bool(self) and (
            self.covers(page.rel_path) or memory_refs.read_identity(page.frontmatter).id in self.identities
        )

    def without(self, paths: Iterable[str]) -> frozenset[str]:
        """`paths` less every covered one."""
        if not self:
            return frozenset(paths)
        return frozenset(path for path in paths if not self.covers(path))

    def refill(
        self, ranked: Callable[[int | None], list[T]], size: int | None, paths_of: Callable[[T], tuple[str, ...]],
    ) -> list[T]:
        """The first `size` rows of a ranking without the covered ones, or all of them for no `size`.

        `ranked` gives the ranking's first rows to a depth. It is read once, and deeper only when a covered row
        took a place in it, so a receipt costs nothing on a question that its Source does not match.
        """
        rows = ranked(size)
        if not self:
            return rows
        depth, wanted = size, max(size or 0, len(rows))
        while True:
            kept = [row for row in rows if not any(map(self.covers, paths_of(row)))]
            if depth is None or len(kept) == len(rows) or len(kept) >= wanted or len(rows) < depth:
                return kept[:wanted]
            depth = max(1, depth) * 2
            rows = ranked(depth)


NOTHING_REPLACED = Silence()
#: What a reader passes that must read these pages too, because it writes, indexes or moves every stored
#: page. The call says why. Every other reader asks `silence`.
READS_REPLACED_PAGES = NOTHING_REPLACED

#: A folder changed this short a time ago can change again without a new time stamp: list it again.
_SETTLED_AFTER_NS = 2_000_000_000
_REPLACED: dict[Path, tuple[tuple[int, int, int], frozenset[str]]] = {}
_SILENCE: dict[Path, Silence] = {}
#: The last answer that covers closed folders as well.
_CLOSED: dict[Path, Silence] = {}
#: The id that a file held when `_identity_at` last read it, with the file's signature then.
_HELD_IDS: dict[Path, tuple[tuple[int, int, int], str | None]] = {}


@dataclass(slots=True)
class _Request:
    """What one reply already asked."""

    silences: dict[Path, Silence] = field(default_factory=dict)
    #: The id at each page that `Silence.covers` had to look at: a graph query asks about one page for many rows.
    identities: dict[tuple[Path, str], str | None] = field(default_factory=dict)


_REQUEST: ContextVar[_Request | None] = ContextVar("evermatter_replaced_sources", default=None)


@contextmanager
def one_request() -> Iterator[None]:
    """Answer `silence` once for every consumer of one reply, so they agree and it costs one `stat`."""
    if _REQUEST.get() is not None:
        yield
        return
    token = _REQUEST.set(_Request())
    try:
        yield
    finally:
        _REQUEST.reset(token)


def replaced_identities(root: Path) -> frozenset[str]:
    """The ids of the Sources that have a receipt, read from the receipts' file names alone.

    A receipt that cannot be read still names its Source, so it still silences it. A vault without a
    receipt costs one `stat`, and so does one whose receipts did not change.
    """
    folder = receipt_root(Path(root))
    try:
        now = folder.stat()
    except (FileNotFoundError, NotADirectoryError):
        return frozenset()
    key = now.st_ino, now.st_mtime_ns, now.st_ctime_ns
    known = _REPLACED.get(folder)
    if known is not None and known[0] == key:
        return known[1]
    with os.scandir(folder) as entries:
        names = [entry.name for entry in entries]
    replaced = frozenset(
        identity for name in names
        if name.endswith(".json") and (identity := memory_refs.normalize_id(name.removesuffix(".json"))) is not None
    )
    if time.time_ns() - max(now.st_mtime_ns, now.st_ctime_ns) > _SETTLED_AFTER_NS:
        _REPLACED[folder] = key, replaced
    return replaced


def receipts_stamp(root: Path) -> tuple[tuple[int, ...] | None, frozenset[str]]:
    """What tells a reader that a Source was replaced since it looked: the folder of the receipts, and the ids that they
    name. Only the ids tell of a receipt that landed within one tick of the file system's clock."""
    try:
        now = receipt_root(Path(root)).stat()
    except (FileNotFoundError, NotADirectoryError):
        return None, frozenset()
    return (now.st_dev, now.st_ino, now.st_mtime_ns, now.st_ctime_ns), replaced_identities(root)


def silence(root: Path, *, with_closed_pages: bool = False) -> Silence:
    """The pages of this vault that no reply may name or quote: a successor replaced them, or their folder is closed.

    The work follows the number of receipts, never the size of the vault. An equal answer is the same
    object, so a consumer can keep what it derived from it. `with_closed_pages` leaves the closed folders to the
    caller, which says why; it covers the replaced Sources alone.
    """
    root = Path(root)
    if not with_closed_pages:
        return _with_closed_folders(root, silence(root, with_closed_pages=True))
    request = _REQUEST.get()
    if request is not None and (held := request.silences.get(root)) is not None:
        return held
    identities = replaced_identities(root)
    if not identities:
        answer = NOTHING_REPLACED
    else:
        owners, unplaced = _owners(root, identities)
        pages = frozenset(path for paths in owners.values() for path in paths)
        answer = _SILENCE.get(root, NOTHING_REPLACED)
        if (answer.identities, answer.pages, answer.unplaced) != (identities, pages, unplaced):
            answer = _SILENCE[root] = Silence(identities, pages, _folders_of(pages), unplaced, root)
    if request is not None:
        request.silences[root] = answer
    return answer


def _with_closed_folders(root: Path, replaced: Silence) -> Silence:
    policy, opened = access.request_indexable_filter(root)
    if opened is None:
        return replaced
    answer = _CLOSED.get(root, NOTHING_REPLACED)
    if answer.opened is None or (answer.identities, answer.pages, answer.unplaced, answer.policy) != (
        replaced.identities, replaced.pages, replaced.unplaced, policy
    ):
        answer = _CLOSED[root] = replace(replaced, policy=policy, opened=lru_cache(maxsize=1 << 16)(opened))
    return answer


def speaking_path(root: Path, path: str) -> str:
    """`path`, or for a replaced Source the page that speaks for it now, as a page read follows it.

    Raises `SourceCorrectionUnavailable` when that page cannot be served to this caller.
    """
    return resolve_current(root, path).selected_path if silence(root).replaces(path) else path


def _owners(root: Path, identities: frozenset[str]) -> tuple[dict[str, tuple[str, ...]], frozenset[str]]:
    """The pages that hold each replaced id, and the ids whose page nothing could name.

    The published owners answer. While they are behind, the pages that the reference sidecar and the last
    answer name do, each checked against its own id. Only an offline reader then looks for the rest in every
    page, as its own search walks them all; a served one leaves them to the check of a page's own id
    (`Silence.covers`), so its work follows the pages of the reply.
    """
    owners = memory_refs.owners_by_id_without_walk(root, identities)
    if owners is not None:
        return owners, frozenset()
    from . import readiness

    last = _SILENCE.get(root, NOTHING_REPLACED).pages
    placed: dict[str, tuple[str, ...]] = {}
    for path in {*last, *memory_refs.recorded_owner_paths(root, identities)}:
        if (identity := _identity_at(root, path)) in identities and identity is not None:
            placed[identity] = *placed.get(identity, ()), path
    unplaced = identities.difference(placed)
    if unplaced and not readiness.runtime_managed():
        placed.update(memory_refs.paths_for_ids_read_only(root, unplaced, serve_stale=True))
        unplaced = frozenset()
    return placed, unplaced


def _identity_at(root: Path, path: str) -> str | None:
    """The id of the page at `path`. A file that did not change since the last call is not read again."""
    from . import find_corpus, freshness
    from .vault_store import mode

    target, signature = root / path, None
    if not mode.store_mode_for_reads(root):
        try:
            signature = freshness.stat_signature(target)
        except OSError:
            return None
        held = _HELD_IDS.get(target)
        if held is not None and held[0] == signature:
            return held[1]
    page = find_corpus.CACHE.get(target, root)
    identity = memory_refs.read_identity(page.frontmatter).id if page is not None else None
    if signature is not None:
        _HELD_IDS[target] = signature, identity
    return identity


def _identity_seen(root: Path, path: str) -> str | None:
    """`_identity_at`, looked up once for each page of one request."""
    request = _REQUEST.get()
    if request is None:
        return _identity_at(root, path)
    key = root, path
    if key not in request.identities:
        request.identities[key] = _identity_at(root, path)
    return request.identities[key]


def _page_and_owner(path: str) -> tuple[str, ...]:
    """`path` where it is a page, and the page that owns it where its folder says that it is a part or frame of one."""
    from . import extraction_parts, scene_frames

    page = PurePosixPath(path)
    folder = page.parent
    if (owner := extraction_parts.source_page_for(Path(path))) is not None:
        return path, owner.as_posix()
    if folder.name.endswith(scene_frames.FRAMES_DIR_SUFFIX):
        return path, folder.with_name(folder.name.removesuffix(scene_frames.FRAMES_DIR_SUFFIX) + ".md").as_posix()
    return (path,) if page.suffix == ".md" else ()


def unanswered_receipts(root: Path) -> list[tuple[str, str, bool]]:
    """Each receipt that leads from a kept Source to no page: its path, the Source's ref and whether it can be read.

    The receipt still silences its Source, so without this list nobody would learn that the Source leads nowhere.
    A receipt whose Source is gone too is left out, for nothing is missing then. So is a page that no index can
    place just now: that is no proof that it is gone. The index has no row for an archived successor, so one look
    through the archives answers for all receipts.
    """
    root = Path(root)
    found: list[tuple[str, str, str | None]] = []
    for identity in sorted(replaced_identities(root)):
        reference = memory_refs.memory_ref(identity)
        try:
            entry, _guard = _receipt(root, reference)
        except (OSError, ValueError, TypeError, KeyError):
            found.append((identity, reference, None))
            continue
        successor = memory_refs.canonical_id(entry["new_ref"]) if entry is not None else None
        if entry is not None and successor and _identity_at(root, entry["new_path"]) != successor:
            found.append((identity, reference, successor))
    owners, unplaced = _owners(root, frozenset(page for row in found for page in (row[0], row[2]) if page))

    def gone(identity: str) -> bool:
        return not owners.get(identity) and identity not in unplaced

    missing = [row for row in found if not gone(row[0]) and (row[2] is None or gone(row[2]))]
    if lost := {successor for _identity, _reference, successor in missing if successor}:
        try:
            archived = source_capture.excluded_raw_pages_holding(root, lost)
            missing = [
                row for row in missing
                if row[2] is None or not any(_owns(root, page, row[2]) for page in archived.get(row[2], ()))
            ]
        except (source_capture.SourceCaptureError, SourceCorrectionUnavailable):
            missing = [row for row in missing if row[2] is None]  # A look that did not finish proves nothing gone.
    return sorted(
        (_receipt_path(root, reference).relative_to(root).as_posix(), reference, successor is not None)
        for _identity, reference, successor in missing
    )


def _folders_of(pages: Iterable[str]) -> frozenset[str]:
    """The part and frame folders of the replaced pages, named from their paths alone."""
    from . import extraction_parts, scene_frames

    return frozenset(
        folder.as_posix()
        for page in map(PurePosixPath, pages)
        for folder in (extraction_parts.folder_for(page), scene_frames.frames_dir_for(page.with_suffix("")))
    )


@dataclass(frozen=True, slots=True)
class CurrentSourceResolution:
    requested_path: str
    requested_ref: str | None
    selected_path: str
    selected_ref: str | None
    source: str
    guard: vault.PathGuard
    guards: tuple[vault.PathGuard, ...]

    def as_dict(self) -> dict:
        return {
            "requested_path": self.requested_path,
            "requested_ref": self.requested_ref,
            "selected_path": self.selected_path,
            "selected_ref": self.selected_ref,
            "corrected": self.requested_path != self.selected_path,
        }


def resolve_current(
    root: Path, path: str, *, authorize_path: Callable[[str], bool] | None = None
) -> CurrentSourceResolution:
    """Authorize each page before inspecting its one deterministic receipt."""
    root = Path(root)
    authorize = authorize_path or _authorizer(root)
    try:
        selected = requested = _path(root, path)
        requested_ref = None
        expected_ref = None
        predecessor_ref = None
        # Whether `selected` came from its id. That answer is asked for once in a hop: a second lookup only after
        # a page was found would tell a caller who may not read it that it exists.
        by_id = False
        seen: set[str] = set()
        guards: list[vault.PathGuard] = []
        basis = note_types.Basis(root)
        for hop in range(MAX_HOPS + 1):
            try:
                text, guard, metadata, marker = _read_page(root, selected, authorize)
            except (OSError, ValueError):
                if expected_ref is None or by_id:
                    raise
                selected, by_id = _canonical_reference_path(root, expected_ref), True
                text, guard, metadata, marker = _read_page(root, selected, authorize)
            # Stored refs are compared by id: the two schemes spell one page two ways.
            reference = memory_refs.ref_from_markdown(text)
            expected_id = memory_refs.parse_memory_ref(expected_ref)
            if expected_ref is not None and memory_refs.parse_memory_ref(reference) != expected_id:
                if by_id:
                    raise SourceCorrectionUnavailable
                selected = _canonical_reference_path(root, expected_ref)
                text, guard, metadata, marker = _read_page(root, selected, authorize)
                reference = memory_refs.ref_from_markdown(text)
                if memory_refs.parse_memory_ref(reference) != expected_id:
                    raise SourceCorrectionUnavailable
            if (predecessor_ref is not None and memory_refs.canonical_id(metadata.get("supersedes"))
                    != memory_refs.parse_memory_ref(predecessor_ref)):
                raise SourceCorrectionUnavailable
            if hop == 0:
                requested_ref = reference
            guards.append(guard)
            is_source = marker is not None and basis.selects(metadata.get("type"), note_types.captured_source)
            if not is_source or reference is None:
                if hop:
                    raise SourceCorrectionUnavailable
                return CurrentSourceResolution(requested, requested_ref, selected, reference, text, guard, tuple(guards))
            _require_canonical_page(root, selected, text)
            if reference in seen:
                raise SourceCorrectionUnavailable
            seen.add(reference)
            entry, receipt_guard = _receipt(root, reference)
            guards.append(receipt_guard)
            if entry is None:
                for retained in guards:
                    retained.recheck(root)
                return CurrentSourceResolution(requested, requested_ref, selected, reference, text, guard, tuple(guards))
            if hop == MAX_HOPS:
                raise SourceCorrectionUnavailable
            # The historical hash guards capture, while supported extraction/back-reference metadata can advance later.
            predecessor_ref = reference
            expected_ref = entry["new_ref"]
            # The guarded hint keeps ordinary hops to point reads; stable refs still survive a rename.
            try:
                selected, by_id = _path(root, entry["new_path"]), False
            except reserved_paths.ReservedPathLeafError:
                selected, by_id = _canonical_reference_path(root, expected_ref), True
        raise SourceCorrectionUnavailable
    except (source_capture.SourceCaptureError, SourceCardRefusal, SourceCorrectionUnchecked):
        raise SourceCorrectionUnchecked from None
    except (OSError, ValueError, TypeError, KeyError, memory_refs.ReferenceError, reserved_paths.ReservedPathLeafError):
        raise SourceCorrectionUnavailable from None


@dataclass(frozen=True, slots=True)
class CorrectionPlan:
    correction: SourceCorrection
    old_path: str
    old_ref: str
    old_source: str
    guards: tuple[vault.PathGuard, ...]

    def require_authority(self, root: Path) -> None:
        from .governance import connector_boundary, egress

        # A withheld write target answers as if absent, as every write door does.
        if not _authorizer(root)(self.old_path) or egress.write_target_withheld(root, self.old_path):
            raise SourceCorrectionUnavailable
        # The caller has read this Source, so saying it cannot be corrected from here reveals nothing new.
        if access.writable_reason(root, self.old_path) is not None:
            raise ValueError(_NOT_PERMITTED)
        connector_boundary.require_write(root, self.old_path, content=self.old_source.encode("utf-8"))
        if not can_record(root, self.old_ref):
            raise ValueError(_NOT_PERMITTED)

    def receipt(self, root: Path, *, new_ref: str, new_path: str, timestamp: str) -> vault.PlannedWrite:
        entry = {
            "version": 1, "old_ref": self.old_ref, "new_ref": new_ref, "new_path": new_path,
            "expected_hash": self.correction["expected_hash"], "reason": self.correction["reason"],
            "timestamp": timestamp,
        }
        text = json.dumps(entry, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
        if len(text.encode("utf-8")) > RECEIPT_MAX_BYTES:
            raise ValueError("INVALID_SOURCE_CORRECTION: correction receipt exceeds its byte limit")
        return vault.PlannedWrite(
            _receipt_path(root, self.old_ref), text, create_only=True,
            guard=self.guards[-1], expected_hash=vault.MISSING_CONTENT_HASH,
        )


def names_kept_secret(root: Path, value: object) -> bool:
    """Whether the page that a correction names keeps its text on request. It raises where the caller cannot read it."""
    from .governance import kept_secrets

    path = _named_path(root, validate_correction(value)["supersedes"])
    text, *_ = _read_page(root, path, _authorizer(root))
    return kept_secrets.marked_text(path, text)


def prepare_correction(root: Path, value: SourceCorrection) -> CorrectionPlan:
    correction = validate_correction(value)
    try:
        path = _named_path(root, correction["supersedes"])
        text, guard, metadata, marker = _read_page(root, path, _authorizer(root))
        if marker is None or not note_types.Basis(root).selects(metadata.get("type"), note_types.captured_source):
            raise SourceCorrectionUnavailable
        _canonical_standing(root, path, text)
        identity = memory_refs.read_identity(metadata).id
        others = [] if identity is None else _identity_owners(root, identity, besides=path)
        if others:
            authorize = _authorizer(root)
            readable = next(filter(authorize, others), None)
            if readable is None:
                raise SourceCorrectionUnavailable
            raise SourceIdentityShared(
                f"SOURCE_ID_SHARED: nothing was saved, because {readable!r} holds the same id as this Source; "
                "the vault owner removes one of the two or gives it an id of its own, then send the correction again"
            )
        reference = memory_refs.ref_from_markdown(text)
        if reference is None or identity != memory_refs.parse_memory_ref(reference):
            preview, apply = cli_ops.backfill_ids_route()
            raise ValueError(f"SOURCE_CORRECTION_ID_REQUIRED: preview {preview}, start it with {apply}, dry_run=false, the preview's plan_id and a why (the local CLI needs no plan_id), then read the Source again and retry")
        if vault.content_hash(text) != correction["expected_hash"]:
            raise ValueError(
                "SOURCE_CORRECTION_STALE: expected_hash is not the Source page's current content_hash; "
                "read_page it again and pass that content_hash, not the file's SHA-256"
            )
        entry, receipt_guard = _receipt(root, reference)
        if entry is not None:
            raise ValueError("SOURCE_ALREADY_CORRECTED: correct the current Source instead")
        plan = CorrectionPlan(correction, path, reference, text, (guard, receipt_guard))
        plan.require_authority(root)
        return plan
    except SourceIdentityShared:
        raise
    except source_capture.SourceCaptureError:
        # Reached only for a page that the caller may read (`_read_page`), so this says nothing of a withheld one.
        raise SourceCardRefusal(_LOOKUP_INCOMPLETE) from None
    except (SourceCorrectionUnavailable, OSError, memory_refs.ReferenceError, vault.PathGuardError,
            reserved_paths.ReservedPathLeafError):
        raise SourceCorrectionUnavailable(_NAMES_NO_SOURCE) from None

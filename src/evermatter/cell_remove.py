"""The plan of one removal from a cell: what goes, what the owner still has to answer, and what stops it.

OpenSpec remove-item-from-cloud-cell, "Request and plan". An operator's Job runs it on an account at rest and changes
nothing. It gives two texts. The owner's part says everything and is encrypted to the owner inside the Job. The
operator's part holds ids, kinds, counts, codes, sizes and dates, and no word of the account. `approved` is the same
plan once more, for the run that carries it out: it refuses unless the account holder approved exactly this.
"""

from __future__ import annotations

import argparse
import json
import secrets
import shutil
import sqlite3
import subprocess
import time
from collections import Counter
from collections.abc import Collection, Iterable, Mapping
from contextlib import closing, suppress
from dataclasses import asdict, dataclass
from enum import StrEnum
from pathlib import Path, PurePosixPath
from types import MappingProxyType
from typing import Any

from . import (
    cell_remove_carry,
    cell_store,
    machine_paths,
    state_families,
    state_paths,
    vault,
)
from .cell_remove_carry import CarryRefused, Code, Folders, Place
from .cell_remove_goes import Settled, settle
from .cell_remove_places import SHORT_ID, Findings, LineIds, PlaceKind, find_in
from .cell_remove_request import (
    CODE_BYTES,
    OWN_KEY,
    Answer,
    Request,
    RequestNote,
    Stop,
    Stopped,
    binding_of,
    read_note,
    read_request,
)
from .cell_remove_set import Index, PlanRefused, opened
from .state_families import Fate, Tree
from .vault_store import readonly

#: The form of the plan's digest. A later release that counts something else gets another number.
_VERSION = 1
#: How often a database that the service opens or writes during its copy is copied again.
_LIVE_COPY_TRIES = 10
#: How long a cell may be away.
AWAY_SECONDS = 90 * 60
REQUEST_DIR = Path("/run/evermatter/cell-remove")
TERMINATION_LOG = Path("/dev/termination-log")
DATA, NEW_DATA, SCRATCH, OUT = Path("/data"), Path("/new"), Path("/removal"), Path("/out")
#: The operator puts this file beside the parts once both are fetched. Without it the pod ends after this time.
FETCHED, FETCH_SECONDS = "fetched", 900
#: The two files of a plan.
OWNERS_FILE, OPERATORS_FILE = "owner.age", "operator.json"


class Block(StrEnum):
    """Why this plan cannot be carried out, besides an answer that is still open."""

    CITED = "CITED"
    QUOTE_KEPT = "QUOTE_KEPT"
    GROUP_CANNOT_GO = "GROUP_CANNOT_GO"
    PLACE_CANNOT_GO = "PLACE_CANNOT_GO"
    COLLECTION_HOLDS_ITEM = "COLLECTION_HOLDS_ITEM"
    KEY_NOT_OWN = "KEY_NOT_OWN"
    LOCAL_STORAGE = "LOCAL_STORAGE"
    RETAINED_VOLUME = "RETAINED_VOLUME"
    NODE_SWAP = "NODE_SWAP"
    NODE_CORE_DUMPS = "NODE_CORE_DUMPS"
    NO_ROOM = "NO_ROOM"
    TOO_LONG = "TOO_LONG"


#: What ends each block. Both parts say it, so it names nothing of the account.
BLOCK_REMEDY: Mapping[Block, str] = MappingProxyType({
    Block.CITED: "The owner edits each page that cites the item. The owner's part names the page and the place in it.",
    Block.QUOTE_KEPT: "The owner keeps a quote from the item, so the item stays. Another answer for that line ends this.",
    Block.GROUP_CANNOT_GO: "A group never goes as one. The owner answers each place of it with its own id.",
    Block.PLACE_CANNOT_GO: "This place cannot go. The owner edits the words out, or answers that it may stay. Nothing "
                           "ends this yet for a version of a record and for other state that nobody can edit.",
    Block.COLLECTION_HOLDS_ITEM: "The rows of a collection hold the item. The owner answers that it goes, and the "
                                 "collection becomes empty, or the item stays.",
    Block.KEY_NOT_OWN: "The operator moves the cell to a volume with its own key first "
                       "(docs/runbooks/cloud-dedicated-host.md).",
    Block.LOCAL_STORAGE: "No item can be removed from a cell on local storage yet, because a deleted volume leaves its "
                         "blocks on the disk. This waits for a key for each volume.",
    Block.RETAINED_VOLUME: "The operator retires each other volume of this cell first.",
    Block.NODE_SWAP: "The node has swap or does not say. The operator turns swap off.",
    Block.NODE_CORE_DUMPS: "The node writes core dumps or does not say. The operator turns them off.",
    Block.NO_ROOM: "The node has no room for the new volume and the scratch volume. The operator makes room.",
    Block.TOO_LONG: "The cell would be away for too long. This waits for a faster step.",
})


@dataclass(frozen=True, slots=True)
class Asked:
    """One thing that the owner answers, with the answer that counts for it."""

    id: str
    answer: Answer | None
    #: The ids of the single places that this answer covers.
    covers: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Plan:
    """One plan, as the run read the account and the request note."""

    request: Request
    note: RequestNote
    code: bytes
    findings: Findings
    settled: Settled
    mode: str
    pages: int
    bytes: int
    #: Every line, collection and voice profile, in the order of the findings.
    asked: tuple[Asked, ...]
    #: The answer that counts for each single place, collection and voice profile.
    answers: Mapping[str, Answer]
    blocks: Mapping[Block, tuple[Place, ...]]
    #: The lists that an old answer for all remaining lines named are gone, so it covers nothing.
    rest_is_old: bool
    #: The vault paths that the account's access file closes.
    closed: frozenset[str]
    digest: str

    @property
    def open(self) -> tuple[Asked, ...]:
        return tuple(each for each in self.asked if each.answer is None)

    @property
    def unmatched(self) -> tuple[str, ...]:
        """The short ids with an answer that no line of this plan has."""
        known = {name[:SHORT_ID] for line in self.findings.lines for name in (line.id, *(each.id for each in line.members))}
        known |= {each.id[:SHORT_ID] for each in self.asked}
        return tuple(sorted(self.note.answers.keys() - known))

    @property
    def new(self) -> frozenset[str]:
        """What goes now and was not on the list that the running wait began with."""
        before = self.request.approved_goes
        return frozenset() if before is None else frozenset(each.id for each in self.settled.goes) - before

    @property
    def offered(self) -> bool:
        """Whether the owner can approve this plan. A digest counts only when the code stood in the request note, because
        the run that carries the plan out reads it there."""
        return self.note.code is not None and not (self.open or self.blocks or self.settled.blockers)

    @property
    def listing(self) -> str:
        return LineIds(self.code, self.findings.item.digest).listing(each.id for each in self.asked)

    @property
    def away_seconds(self) -> int:
        return away_seconds(self.request, self.pages, self.bytes)


class NotApproved(RuntimeError):
    """The plan that the account holder approved is not the plan of today. `lines` need a new plan."""

    def __init__(self, codes: Iterable[str], lines: Iterable[str] = ()) -> None:
        self.codes, self.lines = tuple(codes), tuple(sorted(lines))
        super().__init__(f"{', '.join(self.codes)}: make a new plan and ask the account holder again")


def plan(folders: Folders, request: Request) -> Plan:
    """The plan for this request. It writes nothing. Raises `Stopped` before it looks for the item, and `PlanRefused`
    when the item has no plan."""
    with opened(folders) as index:
        note = _note(index, request)
        if request.binding is not None and request.binding != binding_of(note.item, request.note, note.recipients):
            raise Stopped(Stop.NEW_CASE)
        try:
            return _plan(index, request, note, note.code or secrets.token_bytes(CODE_BYTES))
        except PlanRefused as refused:
            refused.recipients = note.recipients
            raise


def _plan(index: Index, request: Request, note: RequestNote, code: bytes) -> Plan:
    folders = index.cell.folders
    findings = find_in(index, note.item, code=code, note=request.note)
    asked, blocks, rest_is_old = _answers(findings, note, request, code)
    goes = _goes(asked, findings)
    # An original that only such a copy shares with the item goes with both, so the set is looked at once more.
    given_up = frozenset(
        place.path for each in findings.occurrences() if each.id in goes and each.kind is PlaceKind.TRASH_COPY
        for place in each.goes if place.tree is Tree.VAULT)
    if given_up:
        findings = find_in(index, note.item, code=code, note=request.note, given_up=given_up)
        asked, blocks, rest_is_old = _answers(findings, note, request, code)
        goes = _goes(asked, findings)
    settled = settle(folders, findings, code, goes)
    pages = sum(1 for page in index.pages.values() if not page.trashed)
    size = _size(folders)
    blocks |= _guards(request, pages, size)
    if findings.citations:
        blocks[Block.CITED] = tuple(Place(Tree.VAULT, page) for page in dict.fromkeys(
            each.page for each in findings.citations))
    answers = {name: each.answer for each in asked if each.answer is not None for name in each.covers}
    return Plan(
        request=request, note=note, code=code, findings=findings, settled=settled,
        mode="store" if index.cell.paged else "file", pages=pages, bytes=size, asked=asked,
        answers=MappingProxyType(answers), blocks=MappingProxyType(blocks), rest_is_old=rest_is_old,
        closed=_closed(folders, findings, settled),
        digest=_digest(request, note, code, findings, settled, answers, blocks, index.cell.paged),
    )


def approved(folders: Folders, request: Request) -> Plan:
    """The plan that the account holder approved, made again from the cell. Raises `NotApproved` for any other one."""
    made = plan(folders, request)
    codes = [block.value for block in made.blocks] + [code.value for code in made.settled.blockers]
    if made.open:
        codes.append("OPEN_LINES")
    if any(not each.serving for each in request.volumes):
        codes.append("OTHER_VOLUME")
    if made.note.code is None:
        codes.append("NO_CASE_CODE")
    if made.request.approved_goes is None or made.new:
        codes.append("WAIT_AGAIN")
    if request.approved is None or not secrets.compare_digest(made.digest, request.approved):
        codes.append("PLAN_DIFFERS")
    if codes:
        lines = {each.id for each in made.asked} | {each.id for each in made.settled.goes}
        raise NotApproved(codes, lines - request.earlier_lines - (request.approved_goes or frozenset()))
    return made


def _note(index: Index, request: Request) -> RequestNote:
    from . import memory_refs

    identity = memory_refs.parse_memory_ref(request.note)
    pages = [path for path in index.by_id.get(identity or "", ()) if not index.pages[path].trashed]
    if len(pages) != 1:
        raise Stopped(Stop.NOTE_NOT_FOUND)
    return read_note(vault.parse_frontmatter(index.cell.body(pages[0]).decode("utf-8", "replace"))[1],
                     request.operator_recipients)


# ------------------------------------------------------------------------------------------------------------- answers


def _answers(
    findings: Findings, note: RequestNote, request: Request, code: bytes,
) -> tuple[tuple[Asked, ...], dict[Block, tuple[Place, ...]], bool]:
    """Which answer counts where. The answer for a place counts before the one for its group, and both before the one
    for all remaining lines, which covers only lines that stood on the list that it names."""
    listing = LineIds(code, findings.item.digest).listing(request.earlier_lines)
    rest_counts = note.rest is not None and listing[:SHORT_ID] == note.rest
    earlier = request.earlier_lines if rest_counts else frozenset()
    blocks: dict[Block, list[Place]] = {}
    asked: list[Asked] = []

    def said(name: str) -> Answer | None:
        return note.answers.get(name[:SHORT_ID])

    for line in findings.lines:
        whole = said(line.id) if len(line.members) > 1 else None
        rest = Answer.STAYS if line.id in earlier else None
        if whole is Answer.GOES:
            blocks.setdefault(Block.GROUP_CANNOT_GO, []).extend(each.places[0] for each in line.members)
            whole = None
        single = {each.id: answer for each in line.members if (answer := said(each.id)) is not None}
        for each in line.members:
            answer = single.get(each.id, whole)
            if answer is Answer.GOES and not each.can_go:
                blocks.setdefault(Block.PLACE_CANNOT_GO, []).append(each.places[0])
            elif answer is Answer.KEEP:
                blocks.setdefault(Block.QUOTE_KEPT, []).append(each.places[0])
        left = tuple(each.id for each in line.members if each.id not in single)
        asked += [Asked(name, answer, (name,)) for name, answer in single.items() if len(line.members) > 1]
        if len(line.members) == 1:
            asked.append(Asked(line.id, single.get(line.id, rest), (line.id,)))
        elif left:
            asked.append(Asked(line.id, whole or rest, left))
    for collection in findings.collections:
        answer = said(collection.id)
        page = Place(Tree.VAULT, collection.page)
        if answer is Answer.KEEP:
            blocks.setdefault(Block.QUOTE_KEPT, []).append(page)
        elif answer is Answer.GOES and not collection.can_empty:
            blocks.setdefault(Block.PLACE_CANNOT_GO, []).append(page)
        elif answer is Answer.STAYS and collection.can_empty:
            blocks.setdefault(Block.COLLECTION_HOLDS_ITEM, []).append(page)
        asked.append(Asked(collection.id, answer, (collection.id,)))
    for voice in findings.voices:
        asked.append(Asked(voice.id, said(voice.id) or (Answer.STAYS if voice.id in earlier else None), (voice.id,)))
    return tuple(asked), {block: tuple(places) for block, places in blocks.items()}, note.rest is not None and not rest_counts


def _goes(asked: Iterable[Asked], findings: Findings) -> frozenset[str]:
    """The single things that the owner lets go. One that cannot go is a block, and nothing takes it."""
    can = {each.id for each in findings.occurrences() if each.can_go}
    can |= {each.id for each in findings.collections if each.can_empty} | {each.id for each in findings.voices}
    return frozenset(name for each in asked if each.answer is Answer.GOES for name in each.covers) & can


def _digest(
    request: Request, note: RequestNote, code: bytes, findings: Findings, settled: Settled,
    answers: Mapping[str, Answer], blocks: Mapping[Block, tuple[Place, ...]], paged: bool,
) -> str:
    """The digest of everything that an approval covers, each part in a fixed order."""

    def at(place: Place) -> list[str]:
        return [place.tree, place.path, place.table, place.row]

    item = findings.item
    return LineIds(code, item.digest).plan({
        "version": _VERSION, "account": request.account, "cell": request.cell, "repository": request.repository,
        "mode": "store" if paged else "file", "item": item.reference, "note": request.note,
        "recipients": list(note.recipients), "expires_by": request.expires_by, "window": request.window,
        "set": [[*at(each.place), each.kind, each.sha256] for each in item.members],
        "shared": {path: list(pages) for path, pages in item.shared.items()}, "offloaded": list(item.offloaded),
        "lines": sorted([line.id, line.kind] for line in findings.lines),
        "answers": dict(sorted(answers.items())),
        "goes": [[each.id, each.kind] for each in settled.goes],
        # A serving cell adds rows about the item to its own state, so the table counts and not the row. The saved replies
        # and the item's entries in other state go without an id, and the owner's part says so in words.
        "named": sorted({(*at(each.place)[:3], *each.names) for each in findings.mentions}),
        "also_named": sorted({tuple(at(place)[:3]) for place in settled.also_named}),
        "citations": sorted([each.page, each.form, each.where] for each in findings.citations),
        "replaced": sorted([each.reference, *each.pages, *each.cited_by] for each in findings.replaced),
        "blocks": sorted([*blocks, *settled.blockers]),
        # Each other volume is deleted between the approval and the run, so it is no part of the approval.
        "volume": next([each.name, each.key, each.local] for each in request.volumes if each.serving),
    })


# -------------------------------------------------------------------------------------------------- the cell and its disk


def away_seconds(request: Request, pages: int, size: int) -> int:
    """How long the cell will be away, from the measured time of each step."""
    speeds = request.speeds
    return speeds.fixed_seconds + -(-size * speeds.seconds_per_gib // 1024**3) + -(
        -pages * speeds.seconds_per_thousand_pages // 1000)


def _guards(request: Request, pages: int, size: int) -> dict[Block, tuple[Place, ...]]:
    serving = next(each for each in request.volumes if each.serving)
    found = {
        Block.KEY_NOT_OWN: serving.key != OWN_KEY,
        Block.LOCAL_STORAGE: serving.local,
        Block.RETAINED_VOLUME: any(not each.serving and not each.can_be_destroyed for each in request.volumes),
        Block.NODE_SWAP: request.swap is not False,
        Block.NODE_CORE_DUMPS: request.core_dumps is not False,
        Block.NO_ROOM: request.free_bytes < 2 * serving.bytes,
        Block.TOO_LONG: away_seconds(request, pages, size) > AWAY_SECONDS,
    }
    return {block: () for block, stands in found.items() if stands}


def _size(folders: Folders) -> int:
    inside = folders.state.resolve() if folders.host is not None and folders.state.is_relative_to(folders.host) else None
    return sum(
        entry.stat(follow_symlinks=False).st_size for tree, root in folders.trees()
        for _name, entry in cell_remove_carry.walk(root, inside if tree is Tree.HOST else None)
        if entry.is_file(follow_symlinks=False))


def _closed(folders: Folders, findings: Findings, settled: Settled) -> frozenset[str]:
    """The listed paths in folders that the account's access file closes. A removal reads them, and no reply does."""
    from . import access

    visible = access.indexable_filter(folders.vault)[1]
    if visible is None:
        return frozenset()
    places = {place for each in settled.goes for place in each.places}
    places |= {place for each in findings.occurrences() for place in each.places}
    places |= {each.place for each in findings.mentions}
    return frozenset(place.path for place in places if place.tree is Tree.VAULT and not visible(place.path))


def _copy_live(source: Path, copy: Path) -> None:
    """One whole copy, at rest, of a database that the service may write, from a volume that this reader cannot write.

    With a log beside it, somebody has the database open, and a plain reader shares the lock file that is there. Without
    a log everything is in the one file, and SQLite would have to make the lock file, which a read-only volume refuses.
    So the file is read as it is, and again when the service opened or wrote it meanwhile.
    """
    log = source.with_name(f"{source.name}-wal")
    for left in reversed(range(_LIVE_COPY_TRIES)):
        alone, before = not log.exists(), source.stat()
        address = cell_remove_carry.at_rest(source) if alone else f"{source.as_uri()}?mode=ro"
        try:
            with closing(sqlite3.connect(address, uri=True)) as live, closing(sqlite3.connect(copy)) as resting:
                live.backup(resting)
                resting.execute("PRAGMA journal_mode = DELETE")
        except sqlite3.Error:
            if not left:
                raise
        else:
            after = source.stat()
            if not alone or (not log.exists() and (before.st_mtime_ns, before.st_size) == (after.st_mtime_ns, after.st_size)):
                return
        copy.unlink(missing_ok=True)
        time.sleep(0.2)
    raise sqlite3.OperationalError("the service kept writing this database")


def resting_copy(folders: Folders, scratch: Path, *, whole: bool = False) -> Folders:
    """The state of a cell that still serves, copied to `scratch` so that each database is whole and at rest.

    The vault is read where it is. What changes in it meanwhile is no harm, because the run that carries the plan out
    makes it again on the stopped cell. Only state that a carry would take is copied, and with `whole` also every
    index that the cell built. `scratch` must be a volume that the run destroys.
    """
    new = Folders(
        vault=folders.vault, state=scratch / "state", host=scratch / "host" if folders.host is not None else None,
        init=folders.init)
    state = folders.state.resolve()
    for tree, source in folders.trees():
        if tree not in (Tree.STATE, Tree.HOST):
            continue
        target = new.state if tree is Tree.STATE else scratch / "host"
        target.mkdir(parents=True)
        for name, entry in cell_remove_carry.walk(source, state if tree is Tree.HOST else None):
            copy = target / name
            fate = state_families.fate(tree, name)
            if entry.is_dir(follow_symlinks=False):
                copy.mkdir()
            elif entry.is_symlink():
                copy.symlink_to(Path(entry.path).readlink())
            elif (fate is Fate.LEFT and not whole) or not entry.is_file(follow_symlinks=False):
                # An index is built again, and a running service can have a socket. The run looks at the stopped cell.
                continue
            elif (owner := state_families.database_name(name)) != name and state_families.is_database(tree, owner):
                continue  # The log of a database is inside the copy of the database.
            elif state_families.is_database(tree, name) and cell_remove_carry.is_database(Path(entry.path)):
                _copy_live(Path(entry.path), copy)
            else:
                with suppress(FileNotFoundError):  # the service put it in place or took it away meanwhile
                    shutil.copyfile(entry.path, copy)
    return new


# ------------------------------------------------------------------------------------------------- what the operator gets


def operators_part(made: Plan) -> dict[str, Any]:
    """Everything that the operator needs, and no title, path or word of the account."""
    findings, request = made.findings, made.request
    kinds = {line.id: line.kind for line in findings.lines}
    kinds |= {each.id: each.kind for each in findings.occurrences()}
    kinds |= {each.id: "collection" for each in findings.collections} | {each.id: "voice-profile" for each in findings.voices}
    return {
        "version": _VERSION, "case": request.case, "account": request.account, "cell": request.cell, "mode": made.mode,
        "item": findings.item.reference, "note": request.note,
        "binding": binding_of(made.note.item, request.note, made.note.recipients),
        "digest": made.digest if made.offered else None,
        "case_code_in_note": made.note.code is not None,
        "lines": [{"id": each.id, "kind": kinds[each.id], "places": len(each.covers), "answered": each.answer is not None,
                   "covers": list(each.covers)} for each in made.asked],
        "open": len(made.open), "answers_without_a_line": len(made.unmatched), "answer_for_the_rest_is_old": made.rest_is_old,
        "goes": [{"id": each.id, "kind": each.kind, "new": each.id in made.new} for each in made.settled.goes],
        "wait_again": bool(made.new),
        "blocks": {block.value: {"places": len(places), "remedy": BLOCK_REMEDY[block]}
                   for block, places in made.blocks.items()} | {
            code.value: {"places": len(places), "remedy": cell_remove_carry.REMEDY[code], "state": _state(code, places)}
            for code, places in made.settled.blockers.items()},
        "counts": {
            "item": dict(Counter(each.kind for each in findings.item.members)),
            "places_by_kind": dict(Counter(each.kind for each in findings.occurrences())),
            "places_that_keep_a_name": len(findings.mentions) + len(made.settled.also_named),
            "places_that_nobody_can_read": len(findings.unread), "texts_too_short_to_search": len(findings.unsearched),
            "in_closed_folders": len(made.closed), "originals_in_the_file_store": len(findings.item.offloaded),
            "voice_profiles": len(findings.voices), "earlier_restores": len(findings.earlier_restores),
        },
        "pages": made.pages, "bytes": made.bytes, "away_seconds": made.away_seconds,
        "volumes": [{"name": each.name, "serving": each.serving, "can_be_destroyed": each.can_be_destroyed}
                    for each in request.volumes],
        "retired_before": [{"kind": kind, "day": day} for kind, day in request.retired],
        "expires_by": request.expires_by, "window": request.window,
    }


def refused_part(request: Request, refused: PlanRefused | Stopped) -> dict[str, Any]:
    """What the operator gets when there is no plan."""
    from .cell_remove_request import STOP_REMEDY
    from .cell_remove_set import REMEDY

    codes = {refused.code.value: {"lines_of_the_note": list(refused.lines), "remedy": STOP_REMEDY[refused.code]}} if (
        isinstance(refused, Stopped)) else {
        code.value: {"places": len(places), "remedy": REMEDY[code]} for code, places in refused.refusals.items()}
    return {"version": _VERSION, "case": request.case, "account": request.account, "cell": request.cell,
            "note": request.note, "digest": None, "blocks": codes}


def _state(code: Code, places: Iterable[Place]) -> list[str]:
    """Which state a code is about, for the operator. A program chose the name of a table, of a database and of a folder
    in the state. A file's own name can come from a person, so only its folder is told."""
    if code not in (Code.UNKNOWN_FILE, Code.UNKNOWN_TABLE, Code.OLDER_STORE, Code.LOG_WAITS, Code.WORK_WAITS):
        return []
    found = set()
    for place in places:
        if place.tree is Tree.VAULT:
            continue
        parts = PurePosixPath(place.path).parts
        named = place.table or state_families.fate(place.tree, place.path) is not None
        found.add(f"{place.tree}: {f'{place.path} {place.table}'.strip() if named else '/'.join(parts[:-1]) or 'top folder'}")
    return sorted(found)


# ---------------------------------------------------------------------------------------------------------- encryption


def encrypted(text: str, recipients: Collection[str]) -> bytes:
    """`text` for the owner alone. It reaches the program through a pipe, so no file and no argument holds it."""
    command = ["age", "--encrypt", *(part for each in recipients for part in ("--recipient", each))]
    try:
        done = subprocess.run(command, input=text.encode("utf-8"), capture_output=True, check=False, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise RuntimeError("the age program did not run") from error
    if done.returncode:
        # Its message can repeat a recipient and nothing else, and the code already says what to do.
        raise Stopped(Stop.RECIPIENT_INVALID)
    return done.stdout


def run_plan(folders: Folders, request: Request, scratch: Path, out: Path) -> dict[str, Any]:
    """Make the plan of a serving cell and write its parts into `out`. Gives the operator's part."""
    from . import cell_remove_report

    try:
        made = plan(resting_copy(folders, scratch), request)
    except PlanRefused as refused:
        operators = refused_part(request, refused)
        owners, recipients = cell_remove_report.refusal(request, refused), refused.recipients
    except Stopped as stopped:
        operators, owners, recipients = refused_part(request, stopped), "", ()
    else:
        operators, owners, recipients = operators_part(made), cell_remove_report.owners_part(made), made.note.recipients
    if recipients:
        (out / OWNERS_FILE).write_bytes(encrypted(owners, recipients))
    (out / OPERATORS_FILE).write_text(json.dumps(operators, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return operators


def cell_folders(data: Path) -> Folders:
    """Where a cell's volume, mounted at `data`, holds the state. The key of the state folder comes from the path that the
    cell itself uses, so it is the same under another mount."""
    host = data / "host"
    base = host / ".local/state"
    state = base / machine_paths.name_for(base, host) / "state" / state_paths.vault_state_key(DATA / "vault")
    init = data / cell_store.RECORD_DIRECTORY
    return Folders(data / "vault", state, host, init if init.is_dir() else None)


def _new_folders(old: Folders, data: Path, new: Path) -> Folders:
    """The same folders on the empty volume at `new`."""
    def there(path: Path | None) -> Path | None:
        return None if path is None else new / path.relative_to(data)

    return Folders(new / old.vault.relative_to(data), new / old.state.relative_to(data), there(old.host), there(old.init))


def _run(args: argparse.Namespace) -> dict[str, Any]:
    from . import cell_remove_local

    folders = cell_folders(args.data)
    if args.phase == "verify":
        return asdict(cell_remove_local.verify(folders, args.scratch))
    if args.phase == "restored":
        return asdict(cell_remove_local.restored(folders, args.scratch))
    request = read_request(args.request_dir)
    if args.phase == "apply":
        target = _new_folders(folders, args.data, args.new_data)
        return asdict(cell_remove_local.apply(folders, target, args.scratch, request))
    made = run_plan(folders, request, args.scratch, args.out)
    return {"digest": made["digest"], "blocks": sorted(made["blocks"]), "open": made.get("open", 0)}


def main(argv: list[str]) -> int:
    from . import cell_remove_backup, cell_remove_local

    parser = argparse.ArgumentParser(prog="evermatter cell-remove", allow_abbrev=False)
    parser.add_argument("phase", choices=("plan", "apply", "verify", "restored", *cell_remove_backup.PHASES), help=(
        "plan: list what goes. apply: write the clean copy of a stopped cell and prove it. verify: prove what the cell "
        "built on that copy. restored: compare a restore of the clean backup with the copy. older: list the other points "
        "of the repository. prune: remove them"))
    # The Job mounts everything at these places, so that its command never changes.
    parser.add_argument("--request-dir", type=Path, default=REQUEST_DIR)
    parser.add_argument("--data", type=Path, default=DATA, help="the cell's volume")
    parser.add_argument("--new-data", type=Path, default=NEW_DATA, help="apply: the empty volume")
    parser.add_argument("--scratch", type=Path, default=SCRATCH, help="an empty volume that the run destroys")
    parser.add_argument("--out", type=Path, default=OUT, help="plan: an empty folder in memory")
    parser.add_argument("--wait-seconds", type=int, default=FETCH_SECONDS, help="plan: how long the parts can be fetched")
    args = parser.parse_args(argv)
    try:
        if args.phase in cell_remove_backup.PHASES:
            return say(cell_remove_backup.run(args.phase, args.request_dir), 0)
        # The volume is mounted read-only, where an ordinary open of the store fails.
        with readonly.clone_reads():
            status = say(_run(args), 0)
    except Stopped as stopped:
        return say({"code": stopped.code.value}, 1)
    except cell_remove_backup.BackupStopped as stopped:
        return say({"code": stopped.code.value}, 1)
    except NotApproved as changed:
        return say({"code": "NOT_APPROVED", "blocks": sorted(set(changed.codes))}, 1)
    except CarryRefused as refused:
        return say({"code": "STATE_REFUSED", "blocks": sorted(refused.blockers)}, 1)
    except cell_remove_local.NotProven as fault:
        return say({"code": "NOT_PROVEN", "blocks": cell_remove_local.places_of(fault.faults)}, 1)
    except Exception as error:  # noqa: BLE001 -- every reader can see a pod log, and a message could hold a path or a word
        return say({"code": "FAILED", "kind": type(error).__name__}, 1)
    if args.phase == "plan":
        _wait_for_the_fetch(args.out, args.wait_seconds)
    return status


def _wait_for_the_fetch(out: Path, seconds: int) -> None:
    """Keep the pod, whose memory holds both parts, until the operator has fetched them and says so with a file."""
    end = time.monotonic() + seconds
    while time.monotonic() < end and not (out / FETCHED).exists():
        time.sleep(1)


def say(line: Mapping[str, Any], status: int) -> int:
    """The one line of this command. It holds codes and counts alone."""
    text = json.dumps(line, sort_keys=True)
    with suppress(OSError):
        TERMINATION_LOG.write_text(text, encoding="ascii")
    print(text, flush=True)
    return status

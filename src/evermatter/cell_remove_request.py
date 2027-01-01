"""The two things that one removal from a cell is asked with (OpenSpec remove-item-from-cloud-cell, "Request and plan").

The operator's request comes as a mounted Secret. It holds no word of the account. The owner's request note lies in the
account. It names the item, the keys that the owner's part of the plan is encrypted to, the case code and the answers.
The note is an ordinary page that every app can write, so a line that nobody can read for sure stops the plan.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from types import MappingProxyType
from typing import Any

from . import memory_refs
from .cell_remove_places import SHORT_ID

#: The one key of the Secret, which is also the file name under its mount.
REQUEST_FILE = "request.json"
#: How cellctl reports a volume that only its own key opens (`cellctl.manifests`).
OWN_KEY = "per-cell-key"
CODE_BYTES = 16

_RECIPIENT = re.compile(r"age1[02-9ac-hj-np-z]{58}")
_FIELD = re.compile(r"^[\s>*+-]*(?:\d+[.)]\s+)?(?P<name>[^:=]+?)\s*[:=]\s*(?P<value>.+?)\s*$")
_SHORT = re.compile(rf"[0-9a-f]{{{SHORT_ID}}}")
_REST = re.compile(rf"remaining (?P<list>[0-9a-f]{{{SHORT_ID}}})")
_CODE = re.compile(rf"[0-9a-f]{{{2 * CODE_BYTES}}}")
_WHOLE_ID = re.compile(r"[0-9a-f]{64}")
_MARKS = "*_`\"'<>[]() "


class Stop(StrEnum):
    """Why the run stops before it looks for the item."""

    INVALID_REQUEST = "INVALID_REQUEST"
    NO_OPERATOR_KEYS = "NO_OPERATOR_KEYS"
    NOTE_NOT_FOUND = "NOTE_NOT_FOUND"
    NOTE_UNCLEAR = "NOTE_UNCLEAR"
    NO_ITEM = "NO_ITEM"
    NO_RECIPIENT = "NO_RECIPIENT"
    RECIPIENT_INVALID = "RECIPIENT_INVALID"
    RECIPIENT_OF_OPERATOR = "RECIPIENT_OF_OPERATOR"
    NEW_CASE = "NEW_CASE"


#: What ends each stop. The operator sends the sentence on, so it names nothing of the account.
STOP_REMEDY: Mapping[Stop, str] = MappingProxyType({
    Stop.INVALID_REQUEST: "Write the request again with the operator script.",
    Stop.NO_OPERATOR_KEYS: "Put the operator's public keys into the request. Without them nobody can tell whether the "
                           "owner's part is for the owner alone.",
    Stop.NOTE_NOT_FOUND: "The account holder writes the request note and sends its reference.",
    Stop.NOTE_UNCLEAR: "The account holder writes each line of the request note once, in the form that the plan shows.",
    Stop.NO_ITEM: "The account holder writes one line `Item: <reference>` into the request note.",
    Stop.NO_RECIPIENT: "The account holder writes a line `Recipient: <public age key>` into the request note.",
    Stop.RECIPIENT_INVALID: "The account holder writes the public key that `age-keygen` shows. It begins with age1 and "
                            "has 62 characters.",
    Stop.RECIPIENT_OF_OPERATOR: "The account holder uses a key of their own. The operator must not be able to read the "
                                "plan.",
    Stop.NEW_CASE: "The item, the keys or the note differ from the first approval. Start a new case with its own wait.",
})


class Stopped(RuntimeError):
    """The run stops here. `lines` are the line numbers of the note that nobody can read for sure."""

    def __init__(self, code: Stop, lines: Iterable[int] = ()) -> None:
        self.code, self.lines = code, tuple(lines)
        super().__init__(f"{code.value}: {STOP_REMEDY[code]}")


class Answer(StrEnum):
    """What the owner can write behind the id of a line."""

    GOES = "it goes"
    STAYS = "it may stay"
    KEEP = "keep the quote"


@dataclass(frozen=True, slots=True)
class Volume:
    """One disk that belongs to the cell or belonged to it, as the operator script lists it."""

    name: str
    serving: bool
    #: How `cellctl` reports its key, and whether its storage class lies on a node's own disk.
    key: str
    local: bool
    bytes: int

    @property
    def can_be_destroyed(self) -> bool:
        return self.key == OWN_KEY and not self.local


@dataclass(frozen=True, slots=True)
class Speeds:
    """What a run takes, as measured on disposable cells."""

    fixed_seconds: int
    seconds_per_gib: int
    seconds_per_thousand_pages: int


@dataclass(frozen=True, slots=True)
class Request:
    """What the operator asks with."""

    case: str
    account: str
    cell: str
    repository: str
    #: The reference of the request note.
    note: str
    operator_recipients: tuple[str, ...]
    volumes: tuple[Volume, ...]
    #: Whether the node has swap, and whether it writes core dumps. None is a node that does not say.
    swap: bool | None
    core_dumps: bool | None
    free_bytes: int
    speeds: Speeds
    #: The last day on which a managed copy can still exist, and the time in which the run may start (UTC).
    expires_by: str
    window: str
    #: Volumes that were deleted before this run and that could not be destroyed for sure: the kind and the day.
    retired: tuple[tuple[str, str], ...] = ()
    #: The whole line ids of the plan before.
    earlier_lines: frozenset[str] = frozenset()
    #: The single places that those lines covered, so that the plan can mark a new one. None for the first plan.
    earlier_places: frozenset[str] | None = None
    #: The list of what goes in the plan before, None for the first plan.
    earlier_goes: frozenset[str] | None = None
    #: The list of what goes that the running wait began with.
    approved_goes: frozenset[str] | None = None
    #: `binding_of` at the first approval.
    binding: str | None = None
    #: The digest that the account holder approved.
    approved: str | None = None


def read_request(folder: Path) -> Request:
    """The request from its mounted Secret. Anything that it does not say, or says in another form, stops the run."""
    try:
        raw = json.loads((folder / REQUEST_FILE).read_text(encoding="utf-8"))
        return _request(raw)
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise Stopped(Stop.INVALID_REQUEST) from error


def _request(raw: Mapping[str, Any]) -> Request:
    unknown = raw.keys() - set(Request.__dataclass_fields__)
    if unknown:
        raise ValueError("the request has a field that this release does not know")
    values: dict[str, Any] = {name: _text(raw[name]) for name in (
        "case", "account", "cell", "repository", "note", "expires_by", "window")}
    values["operator_recipients"] = tuple(map(_text, _list(raw["operator_recipients"])))
    values["volumes"] = tuple(Volume(
        name=_text(each["name"]), serving=_flag(each["serving"]), key=_text(each["key"]), local=_flag(each["local"]),
        bytes=_whole(each["bytes"])) for each in _list(raw["volumes"]))
    for name in ("swap", "core_dumps"):
        values[name] = None if raw[name] is None else _flag(raw[name])
    values["free_bytes"] = _whole(raw["free_bytes"])
    values["speeds"] = Speeds(**{name: _whole(raw["speeds"][name]) for name in Speeds.__dataclass_fields__})
    values["retired"] = tuple((_text(kind), _text(day)) for kind, day in _list(raw.get("retired", [])))
    values["earlier_lines"] = _ids(raw.get("earlier_lines", []))
    for name in ("earlier_places", "earlier_goes", "approved_goes"):
        ids = raw.get(name)
        values[name] = None if ids is None else _ids(ids)
    for name in ("binding", "approved"):
        value = raw.get(name)
        values[name] = None if value is None else next(iter(_ids([value])))
    if sum(volume.serving for volume in values["volumes"]) != 1:
        raise ValueError("exactly one volume serves the cell")
    return Request(**values)


def _text(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("a text is missing")
    return value


def _flag(value: object) -> bool:
    if not isinstance(value, bool):
        raise ValueError("yes or no is missing")
    return value


def _whole(value: object) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ValueError("a number is missing")
    return value


def _list(value: object) -> list[Any]:
    if not isinstance(value, list):
        raise ValueError("a list is missing")
    return value


def _ids(value: object) -> frozenset[str]:
    found = _list(value)
    if not all(isinstance(each, str) and _WHOLE_ID.fullmatch(each) for each in found):
        raise ValueError("a whole id is missing")
    return frozenset(found)


@dataclass(frozen=True, slots=True)
class RequestNote:
    """What the owner asks with, as the run read it."""

    #: The memory reference of the item.
    item: str
    recipients: tuple[str, ...]
    #: The case code, None before the owner has written it there.
    code: bytes | None
    #: The answer behind each short id.
    answers: Mapping[str, Answer]
    #: The short code of the plan whose remaining lines may all stay.
    rest: str | None


def read_note(text: str, operator_recipients: Iterable[str]) -> RequestNote:
    """The request in the body of a note. A line that looks like an answer and is none stops the run, as do two lines
    that say different things, because an answer can make something go for good."""
    operator = {each.strip().casefold() for each in operator_recipients}
    if not operator:
        raise Stopped(Stop.NO_OPERATOR_KEYS)
    items: dict[str, int] = {}
    codes: dict[str, int] = {}
    rests: dict[str, int] = {}
    recipients: dict[str, int] = {}
    answers: dict[str, Answer] = {}
    unclear: list[int] = []
    for number, line in enumerate(text.splitlines(), 1):
        field = _FIELD.match(line)
        if field is None:
            continue
        name, value = (" ".join(field[part].strip(_MARKS).split()) for part in ("name", "value"))
        name = name.casefold()
        if name == "item":
            reference = memory_refs.parse_memory_ref(value)
            if reference is None:
                unclear.append(number)
            else:
                items[memory_refs.memory_ref(reference)] = number
        elif name == "recipient":
            recipients[value.casefold()] = number
        elif name == "case code":
            if _CODE.fullmatch(value.casefold()):
                codes[value.casefold()] = number
            else:
                unclear.append(number)
        elif _SHORT.fullmatch(name) or _REST.fullmatch(name):
            answer = _answer(value)
            rest = _REST.fullmatch(name)
            if answer is None or rest and answer is not Answer.STAYS or answers.get(name, answer) is not answer:
                unclear.append(number)
            elif rest:
                rests[rest["list"]] = number
            else:
                answers[name] = answer
        elif _answer(value) is not None:
            # An answer behind something that is no id would be lost without a word.
            unclear.append(number)
    for found in (items, codes, rests):
        if len(found) > 1:
            unclear.extend(found.values())
    if unclear:
        raise Stopped(Stop.NOTE_UNCLEAR, sorted(unclear))
    if not recipients:
        raise Stopped(Stop.NO_RECIPIENT)
    if operator & recipients.keys():
        raise Stopped(Stop.RECIPIENT_OF_OPERATOR, [recipients[each] for each in operator & recipients.keys()])
    if wrong := [line for each, line in recipients.items() if not _RECIPIENT.fullmatch(each)]:
        raise Stopped(Stop.RECIPIENT_INVALID, wrong)
    if not items:
        raise Stopped(Stop.NO_ITEM)
    return RequestNote(
        item=next(iter(items)), recipients=tuple(sorted(recipients)),
        code=bytes.fromhex(next(iter(codes))) if codes else None,
        answers=MappingProxyType(answers), rest=next(iter(rests), None),
    )


def _answer(value: str) -> Answer | None:
    said = value.casefold().rstrip(".")
    return next((answer for answer in Answer if answer.value == said), None)


def binding_of(item: str, note: str, recipients: Iterable[str]) -> str:
    """What one wait is bound to. It holds references and public keys alone, so the operator may keep it."""
    message = json.dumps([memory_refs.parse_memory_ref(item), memory_refs.parse_memory_ref(note), sorted(recipients)])
    return hashlib.sha256(message.encode()).hexdigest()

"""Whether a page has the classes of sensitivity that a save was asked to give it, and is otherwise as it was (design D12).

The classes of a page decide who may read it. The save changes that one field of the header, and a record beside the store keeps
what the field had and why it changed. Only this record can take the change back, because no history has a captured page. Python's
own functions make the page and its record again, from the text that the journal kept.

The rows that hold the classes are judged with those of every page that a save wrote (`save_audit_child.Again`).
"""

from __future__ import annotations

import datetime as dt
import hashlib
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from typing import Any

from . import page_fields, page_ids, pointer_write, record_formats, sensitivity_classes, vault
from .save_audit_moves import NO_WITNESS, Moves, asked
from .save_audit_names import OTHER_VERSION, SETTINGS_CHANGED, with_reasons
from .save_audit_pages import FRESH_SECONDS, PYTHON_REFUSES, Unsettled
from .save_audit_saves import Save
from .vocabulary import registry

#: The caller only asked what the save would do, or for the classes that the page had. Python then saves nothing.
NO_SAVE = "request:no_save"
#: The page has other classes than its caller named.
OTHER_CLASSES = "classes:not_as_asked"
#: Another byte of the page changed, or the page did not get back the text that it had.
OTHER_TEXT = "classified:text"
#: Nothing can take the change back, or what is there says something else of it than the page does.
RECORD_MISSING, RECORD = "record:missing", "record:value"
#: The reply names other classes than the page had and has, or another way back.
SAID = "reply.classes:value"
#: Why a save cannot be judged: the record that its caller wanted to take back is gone, or no registry has its class any more.
RECORD_GONE, CLASS_UNKNOWN = "record_unread", "class_unregistered"

_FIELD = sensitivity_classes.FIELD


class Classes:
    """Judges the saves that change the classes of a page."""

    def __init__(
        self, root: Path | None, records: Path | None, moves: Moves, left: Callable[..., str | None],
        committed: Callable[[str | None, int | None], float | None],
    ) -> None:
        """``records``: the folder of the records of pointer writes, which stands beside the audited store."""
        self._root, self._records, self._moves, self._left, self._committed = root, records, moves, left, committed

    def classify(
        self, save: Save, args: Mapping[str, Any], left: list[str], earlier: Mapping[str, str], revision: int | None,
    ) -> Iterator[str]:
        if (path := save.path) not in earlier or revision is None:
            raise Unsettled("earlier_text_unknown")
        before = earlier[path]
        if not self._moves.proves(before, path, save.replaced[path][0]):
            left.append(NO_WITNESS)  # a store that took over a vault of files; the journal has the text
        yield from with_reasons([self._moves.target(asked(args, "path"), path, before, revision)], left)
        if (expected := args.get("expected_hash")) and not page_ids.guard_matches(expected, _sha256(before)):
            yield OTHER_VERSION
        if args.get("validate_only"):
            yield NO_SAVE
        if (now := self._left(path, revision, before)) is None:
            raise Unsettled("changed_since")
        why = " ".join(asked(args, "reason").split())
        wanted, taken_back = args.get("sensitivity"), args.get("revert_record")
        if (wanted is None) == (taken_back is None):
            raise Unsettled("request_form")
        if _FIELD not in page_fields.pointer_fields(self._root):
            raise Unsettled(SETTINGS_CHANGED)  # Python would refuse this change now
        if taken_back is None:
            write, found = self._set(path, before, now, why, [registry.token(each) for each in wanted], left)
        else:
            write, found = self._reverted(path, before, now, taken_back, left)
        yield from found
        yield from self._record(save, write, revision, left)
        if not _says(save, _named(before), [str(each) for each in _listed(now)]):
            yield SAID

    def _set(
        self, path: str, before: str, now: str, why: str, wanted: list[str], left: list[str],
    ) -> tuple[pointer_write.PointerWrite | None, list[str]]:
        """The write that gives the page the ``wanted`` classes, and what sets ``now`` apart from the page that it makes. No write
        where more changed than a record can hold."""
        had, has, wanted_once = _named(before), _listed(now), [*dict.fromkeys(wanted)]
        found = [NO_SAVE] if wanted_once == had else []
        if has != wanted_once:
            found.append(OTHER_CLASSES)
        elif {*has} - {*had, *sensitivity_classes.held_keys(self._root)}:
            left.append(CLASS_UNKNOWN)
        try:
            made = record_formats.splice_markdown_frontmatter(before, {_FIELD: has})
        except record_formats.FrontmatterSpliceError:
            return None, [*found, PYTHON_REFUSES]
        return self._proven(path, before, now, why), found if made == now else [*found, OTHER_TEXT]

    def _reverted(
        self, path: str, before: str, now: str, record_id: str, left: list[str],
    ) -> tuple[pointer_write.PointerWrite | None, list[str]]:
        """The same for the write that takes back the one of ``record_id``: the page gets each byte that it had before that one."""
        if (record := self._read(record_id)) is None:
            left.append(RECORD_GONE)
            write = self._proven(path, before, now, f"revert of pointer write {record_id}")
            return write, [OTHER_TEXT] if write is None else []
        try:
            is_own = record["page"] == path and all(span["key"] == _FIELD for span in record["spans"])
            write = pointer_write.revert_write(record, record_id, before, path=path)
        except (pointer_write.PointerWriteError, KeyError, TypeError):
            return self._proven(path, before, now, f"revert of pointer write {record_id}"), [PYTHON_REFUSES]
        found = [] if is_own else [PYTHON_REFUSES]
        return (write, found) if write.after == now else (None, [*found, OTHER_TEXT])

    def _proven(self, path: str, before: str, now: str, why: str) -> pointer_write.PointerWrite | None:
        """The write from ``before`` to ``now``, or None where anything but the classes changed, a link too."""
        try:
            return pointer_write.plan(
                self._root, path, before, now, pointer_write.Declared(fields=frozenset({_FIELD})), reason=why,
                same_page=lambda _old, _new: False)
        except pointer_write.PointerWriteError:
            return None

    def _record(
        self, save: Save, write: pointer_write.PointerWrite | None, revision: int, left: list[str],
    ) -> Iterator[str]:
        """What is wrong with the record that takes the change back."""
        own = save.leaf.get("pointer_write")
        if (stored := self._read(own)) is None:
            yield RECORD_MISSING
            return
        if write is None:
            return  # no record can hold what the save did
        made, at = pointer_write.record_document(write, own), self._committed(save.path, revision)
        try:
            age = 0.0 if at is None else at - dt.datetime.fromisoformat(stored["at"]).timestamp()
        except (KeyError, TypeError, ValueError):
            yield RECORD
            return
        if at is None:
            left.append("moment")
        if {**stored, "at": None} != {**made, "at": None} or abs(age) > FRESH_SECONDS + 1:
            yield RECORD

    def _read(self, record_id: object) -> dict[str, Any] | None:
        """The record ``record_id``. A stop between a commit and the last step of its record leaves the pending one, which Python
        takes for the record."""
        if self._records is None or not pointer_write._is_id(record_id):  # noqa: SLF001
            return None
        stands = (pointer_write._read_record(self._records / f"{record_id}{end}.json")  # noqa: SLF001
                  for end in ("", pointer_write._PENDING))  # noqa: SLF001
        return next((record for record in stands if record is not None), None)


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _listed(text: str) -> list[Any]:
    """What the header of a page has in the list of its classes."""
    value = vault.parse_frontmatter(text)[0].get(_FIELD)
    return value if isinstance(value, list) else []


def _named(text: str) -> list[str]:
    """The classes among it, by which Python tells whether a request changes the page."""
    return [each for each in _listed(text) if isinstance(each, str)]


def _says(save: Save, had: list[str], has: list[str]) -> bool:
    """Whether the reply names the classes before and after the save, and how to take the change back."""
    said, back = save.leaf.get("sensitivity"), save.leaf.get("revert_with")
    return (isinstance(said, dict) and isinstance(back, dict) and save.leaf.get("previous_classes") == had
            and [str(each) for each in said.get("classes") or ()] == has
            and (back.get("path"), back.get("revert_record")) == (save.path, save.leaf.get("pointer_write")))

"""Whether a save of the save core did what its request asked (OpenSpec change `move-the-evermatter-core-to-rust`, D12).

The other checks of the audit ask whether the store follows from the bytes that a save committed. This one asks whether
those bytes, or the values of the row, follow from the request. It has a rule only where the request alone settles the
answer, and each rule holds for every right save, whichever program made it:

- An observation: the lines of the earlier body all stand in the new one, in their order, and what is new holds the text.
- An edit that replaces text: the earlier body with the old words replaced is the new body.
- A new note, a note that replaces another, a first recap: each line of the request stands in the body, in its order. The
  body of a replaced note stays as it was.
- A row and a plan item: each value of the request is the stored one, and a field that an edit does not name keeps its value.

A rule reads the body of a page and not its header, which each save renews. What a rule cannot settle is counted by reason:
an unknown thing is never called a difference, because the owner would then switch a sound command off. A text with a link
is such a thing, because the store keeps the path of the page that the link named at that moment.

The request and the earlier text come from the save's journal. The text that the save left stands in the store, in the
journal of the core's next save of the page, or in the entry that the next change of the page left in its history. The hash
in the trail of the store proves each of them.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping
from typing import Any

from . import compiled_history, context_refs, memory_refs, vault
from .collection_store import typed_storage
from .save_audit import NO_JOURNAL, Order
from .save_audit_saves import Save, request_of

#: What a save did other than it was asked.
EARLIER_TEXT, ASKED_TEXT, REPLACED_TEXT, REPLACED_NOTE = (
    "body.earlier:changed", "body.asked:missing", "body:not_as_asked", "replaced_note.body:changed")
VALUE_LOST, VALUE_CHANGED, OTHER_VALUE, ROW_BODY = (
    "row.value:missing", "row.value:changed", "row.other_value:changed", "row.body:changed")

_ANY_LINK = re.compile(r"\[\[[^\]]*\]\]")
#: The lists of a recap, in the order in which its body shows them.
_RECAP_LISTS = ("worked_on", "decided", "open", "said")


class Unsettled(Exception):
    """No rule can settle this save, for the reason that it states."""


class Asked:
    """Judges the saves of one audit by what each was asked for."""

    def __init__(
        self, conn: sqlite3.Connection, order: Order, saves: Iterable[Save], manifest: Callable[[str, str], Any],
    ) -> None:
        self._conn, self._order, self._manifest = conn, order, manifest
        #: The save of the core that replaced a page, by the page and the revision that it replaced.
        self._next = {(path, revision): save.token for save in saves for path, (revision, _sha256) in save.replaced.items()}
        self._rules: dict[str, Callable[..., Iterator[str]]] = {  # nosemgrep: ep-word-dict -- the commands that have a rule
            "add_observation": self._observation,
            "edit_note": self._edit,
            "create_note": self._note,
            "supersede_note": self._note,
            "save_episode": self._recap,
            "add_record": self._row,
            "edit_record": self._row,
            "add_plan_item": self._row,
            "edit_plan_item": self._row,
        }

    def save(self, save: Save, revision: int | None) -> dict[str, Any]:
        """The classes of ``save``, committed at ``revision``, and what of it no rule settles; or why it was not judged."""
        if save.command == NO_JOURNAL:
            return {"unchecked": "no_request"}
        rule = self._rules.get(save.command)
        if rule is None:
            return {"unchecked": "no_rule"}
        request, earlier = request_of(self._order, save.token)
        left: list[str] = []
        try:
            classes = list(rule(save, request, left, earlier, revision))
        except Unsettled as why:
            return {"unchecked": str(why)}
        return {"classes": classes, "unjudged": sorted(set(left))}

    # --- the text of a page -------------------------------------------------------------------

    def _observation(
        self, save: Save, args: Mapping[str, Any], left: list[str], earlier: Mapping[str, str], revision: int | None,
    ) -> Iterator[str]:
        text = _text(args, "text").strip()
        before, after = self._sides(save, earlier, revision)
        if (added := _added(before, after)) is None:
            yield EARLIER_TEXT
            return
        if "[[" in text:
            left.append("linked_text")
            return
        rest = iter(added)
        if not all(any(line.strip() in more for more in rest) for line in _filled(text)):
            yield ASKED_TEXT

    def _edit(
        self, save: Save, args: Mapping[str, Any], left: list[str], earlier: Mapping[str, str], revision: int | None,
    ) -> Iterator[str]:
        if (action := _text(args, "action")) != "replace_text":
            raise Unsettled(f"no_rule_for_{action}")
        before, after = self._sides(save, earlier, revision)
        for edit in args.get("edits") or [args]:
            before = _replaced(before, _text(edit, "old_text"), _text(edit, "new_text"), is_all=bool(edit.get("replace_all")))
        if before.strip("\n") != after.strip("\n"):
            yield REPLACED_TEXT

    def _note(
        self, save: Save, args: Mapping[str, Any], left: list[str], earlier: Mapping[str, str], revision: int | None,
    ) -> Iterator[str]:
        asked = _text(args, "content").strip().split("\n")
        if asked[0].startswith("# "):  # the heading with the note's title stands in its place
            del asked[0]
        yield from self._stands(save, asked, left, revision)
        if save.command == "supersede_note":
            older = save.leaf.get("old_path")
            if older not in earlier:
                left.append("replaced_note_unknown")
            elif (now := self._left(older, revision, earlier[older])) is None:
                left.append("replaced_note_changed_since")
            elif _body(earlier[older]) != _body(now):
                yield REPLACED_NOTE

    def _recap(
        self, save: Save, args: Mapping[str, Any], left: list[str], earlier: Mapping[str, str], revision: int | None,
    ) -> Iterator[str]:
        if save.path in earlier:  # the lines that go stand in no request
            raise Unsettled("revised_recap")
        yield from self._stands(
            save, [f"- {' '.join(item.split())}" for name in _RECAP_LISTS for item in args.get(name) or ()], left, revision)

    def _stands(self, save: Save, asked: Iterable[str], left: list[str], revision: int | None) -> Iterator[str]:
        """Whether each line of a new page's request stands in its body, in the order of the request."""
        if (page := self._left(save.path, revision)) is None:
            raise Unsettled("changed_since")
        lines = [line for line in asked if line.strip()]
        plain = [line for line in lines if "[[" not in line and "]]" not in line]
        if len(plain) < len(lines):
            left.append("linked_text")
        rest = iter(_body(page).split("\n"))
        if not all(line in rest for line in plain):
            yield ASKED_TEXT

    def _sides(self, save: Save, earlier: Mapping[str, str], revision: int | None) -> tuple[str, str]:
        """The body of the page that ``save`` changed, before and after it."""
        if save.path not in earlier:
            raise Unsettled("earlier_text_unknown")
        before = earlier[save.path]
        if not self._proves(before, save.path, save.replaced[save.path][0]):
            raise Unsettled("earlier_text_unproved")
        if (after := self._left(save.path, revision, before)) is None:
            raise Unsettled("changed_since")
        return _body(before), _body(after)

    def _left(self, path: str | None, revision: int | None, earlier: str | None = None) -> str | None:
        """The text that the commit of ``revision`` left at ``path``, from wherever it still stands."""
        if path is None or revision is None:
            return None
        return next((text for text in self._kept(path, revision, earlier) if self._proves(text, path, revision)), None)

    def _proves(self, text: str, path: str, revision: int) -> bool:
        """Whether the trail of the store has the hash of ``text`` for the page at ``revision``."""
        sha256 = hashlib.sha256(text.encode()).hexdigest()
        return self._conn.execute(
            "SELECT 1 FROM store_audit WHERE path = ? AND revision = ? AND sha256 = ?", (path, revision, sha256)).fetchone() is not None

    def _kept(self, path: str, revision: int, earlier: str | None) -> Iterator[str]:
        """The texts of the page that may be the one that the commit of ``revision`` left."""
        now = self._conn.execute("SELECT revision, body FROM store_pages WHERE path = ?", (path,)).fetchone()
        if now is not None and now[0] == revision:
            yield now[1].decode("utf-8")
            return
        if (token := self._next.get((path, revision))) is not None:
            yield request_of(self._order, token)[1][path]
            return
        # The history of a page stands under its identity, which no save changes.
        known = earlier if earlier is not None else now and now[1].decode("utf-8")
        if known and (identity := memory_refs.ref_from_markdown(known)):
            folder = compiled_history.history_dir(identity)
            for (entry,) in self._conn.execute(
                "SELECT body FROM store_pages WHERE path > ? AND path < ? AND revision > ? ORDER BY revision",
                (f"{folder}/", f"{folder}0", revision),
            ):
                source = (json.loads(entry.decode("utf-8")).get("prior") or {}).get("source")
                if isinstance(source, str):
                    yield source

    # --- the values of a row ------------------------------------------------------------------

    def _row(
        self, save: Save, args: Mapping[str, Any], left: list[str], _earlier: Mapping[str, str], _revision: int | None,
    ) -> Iterator[str]:
        (values, body), (before, body_before), manifest = self._sides_of_row(save)
        is_new = save.command in ("add_record", "add_plan_item")
        named = dict(args.get("item" if is_new else "changes") or {})
        if save.command == "edit_plan_item" and args.get("status") is not None:  # it may stand beside other changes
            named["status"] = args["status"]
        # A value of the past goes to the row's history, and the row keeps the one that it has.
        is_dated = not is_new and bool(args.get("effective_at") or (args.get("options") or {}).get("corrects"))
        for name, value in named.items():
            if _same(values.get(name), value):
                continue
            if is_dated and _same(values.get(name), before.get(name)):
                left.append("value_of_the_past")
            elif values.get(name) is None:
                yield VALUE_LOST
            elif name in manifest.schema.fields and _is_link(manifest.schema.fields[name]):
                left.append("linked_value")
            else:
                yield VALUE_CHANGED
        if args.get("held"):
            left.append("values_of_the_refused_row")  # what the call leaves out comes from a page that is gone
            return
        if not is_new and not all(_same(values.get(name), before.get(name)) for name in {*before, *values} - named.keys()):
            yield OTHER_VALUE
        if body != (args.get("body") or ("" if is_new else body_before)):
            yield ROW_BODY

    def _sides_of_row(self, save: Save) -> tuple[tuple[dict[str, Any], str], tuple[dict[str, Any], str], Any]:
        """The values and the text of the row that ``save`` left, those that it found, and the manifest of its collection."""
        stored = self._conn.execute(
            "SELECT e.row_id, e.version_before, e.version_after, c.manifest_path, m.manifest_text FROM txns AS t "
            "JOIN audit_effects AS e USING (txn_id) JOIN collections AS c ON c.collection_id = t.collection_id "
            "JOIN collection_manifests AS m ON m.collection_id = c.collection_id AND m.manifest_version = c.manifest_version "
            "WHERE t.transition_id = ? AND e.version_after IS NOT NULL", (save.leaf.get("audit_correlation"),)).fetchall()
        if len(stored) != 1:
            raise Unsettled("row_unknown")
        row, earlier, version, *manifest = stored[0]
        return (typed_storage.version_values(self._conn, row, version),
                ({}, "") if earlier is None else typed_storage.version_values(self._conn, row, earlier), self._manifest(*manifest))


def _text(args: Mapping[str, Any], name: str) -> str:
    if not isinstance(args, Mapping) or not isinstance(text := args.get(name), str):
        raise Unsettled("request_form")
    return text


def _body(text: str) -> str:
    _fields, body, header = vault.parse_frontmatter(text)
    if header is None and text.startswith("---"):
        raise Unsettled("header_form")
    return body


def _filled(text: str) -> list[str]:
    return [line for line in text.split("\n") if line.strip()]


def _added(before: str, after: str) -> list[str] | None:
    """The lines with text that ``after`` has beside those of ``before``, or None when it lacks one, or has it elsewhere."""
    earlier, now = _filled(before), _filled(after)
    rest = iter(now)
    if not all(line in rest for line in earlier):
        return None
    known, added = Counter(earlier), []
    for line in now:
        if known[line]:
            known[line] -= 1
        else:
            added.append(line)
    return added


def _replaced(body: str, old: str, new: str, *, is_all: bool) -> str:
    """``body`` with ``new`` for ``old``, where the caller and the store cannot have read the body otherwise."""
    links = [match.span() for match in vault.iter_wikilinks(_ANY_LINK, body)]
    if "[[" in old + new or (is_all and links):
        raise Unsettled("linked_text")
    count = body.count(old) if old else 0
    at = body.find(old)
    # A caller reads a link by the title of its page, so old words that touch one may have stood elsewhere for it.
    if count == 0 or (count > 1 and not is_all) or any(start < at + len(old) and at < end for start, end in links):
        raise Unsettled("matched_by_title")
    return body.replace(old, new)


def _is_link(spec: Any) -> bool:
    return spec.type == "link" or spec.items is not None and _is_link(spec.items)


def _same(one: Any, other: Any) -> bool:
    """Whether two values are one, with a reference to a page in either of its spellings."""
    return typed_storage.canonical_json({"": context_refs.stored_values(one)}) == typed_storage.canonical_json(
        {"": context_refs.stored_values(other)})

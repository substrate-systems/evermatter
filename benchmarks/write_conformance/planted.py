"""Faults planted in the saves that the save core just made, to show that the audit's rules on the request see them.

A rule that calls every right save right (`save_audit_asked`) proves nothing until it finds a wrong one. So each save that a
rule judged is judged again with one fault in what the save left: a line that is gone, that stands there twice, that changed
places with the next or has another letter in it, a line that nobody asked for, a blank line or a tag that is gone, and a row
with a value or its text gone or changed. Nothing is written: a fault stands only in what the rule reads.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

from evermatter import save_audit_asked as asked
from evermatter import save_audit_child, save_audit_saves
from evermatter.collection_store import connection
from evermatter.save_audit import Order

#: The most lines of one text that get a fault, those of the request first.
_LINES = 40
#: A tag at the end of a word, and a line that nobody asked for.
_TAG, _UNASKED = re.compile(r"\s#[^\s#]+"), "An invented line that nobody asked for."
#: The lines of a new unit in which another word stays unjudged while the reason stands among those of the save.
_UNREAD = {  # nosemgrep: ep-word-dict -- the reasons that the rules give for a line of a unit
    "linked_text": re.compile(r"^- id: "), "unit_name": re.compile(r"^- id: "), "unit_kind": re.compile(r"^(?:#{2,3} |- id: )")}


class _Doctored(asked.Asked):
    """The audit's rules, which read ``texts`` and ``row`` in place of what the save left."""

    def __init__(self, *arguments: Any) -> None:
        super().__init__(*arguments)
        self.texts: dict[str, str] = {}
        self.row: tuple[dict[str, Any], str] | None = None

    def _left(self, path: str | None, revision: int | None, earlier: str | None = None) -> str | None:
        return self.texts.get(path) or super()._left(path, revision, earlier)

    def _sides_of_row(self, save: save_audit_saves.Save) -> Any:
        left, *rest = super()._sides_of_row(save)
        return (self.row or left, *rest)


def planted(vault: Path, order: Order) -> dict[str, dict[str, Any]]:
    """By command and fault: how often it was planted and found, and the first saves in which no rule saw it."""
    found: dict[str, dict[str, Any]] = {}
    with connection.staging_store(Path(order.store)) as conn:
        window = save_audit_saves.read(conn, order).window
        rules = _Doctored(conn, order, window, save_audit_child.Rows(conn, vault).manifest)
        for save in window:
            revision = save_audit_child._revision(conn, save)
            right = rules.save(save, revision)
            if right.get("classes") != []:
                continue
            for fault, texts, row in _faults(
                    rules, save, revision, *save_audit_saves.request_of(order, save.token), right["unjudged"]):
                rules.texts, rules.row = texts, row
                seen = bool(rules.save(save, revision).get("classes"))
                rules.texts, rules.row = {}, None
                count = found.setdefault(save.command, {}).setdefault(fault, {"planted": 0, "found": 0, "missed": []})
                count["planted"] += 1
                count["found"] += seen
                if not seen and len(count["missed"]) < 5:
                    count["missed"].append([save.token, save.path])
    return found


def _faults(
    rules: _Doctored, save: save_audit_saves.Save, revision: int | None, args: Mapping[str, Any], earlier: Mapping[str, str],
    unread: list[str],
) -> Iterator[tuple[str, dict[str, str], tuple[dict[str, Any], str] | None]]:
    if save.is_row:
        for fault, row in _of_a_row(rules._sides_of_row(save), args):
            yield fault, {}, row
        return
    before = earlier.get(save.path)
    if (text := rules._left(save.path, revision, before)) is not None:
        for fault, wrong in _of_a_text(text, before, unread):
            yield fault, {save.path: wrong}, None
    older = save.leaf.get("old_path")
    if older in earlier and (now := rules._left(older, revision, earlier[older])) is not None:
        for fault, wrong in _of_a_text(now, now, []):
            yield f"replaced note: {fault}", {older: wrong}, None


def _of_a_text(text: str, before: str | None, unread: list[str]) -> Iterator[tuple[str, str]]:
    """``text`` with one fault in its body, for the lines that ``before`` does not have first and then for those near them."""
    body = asked._body(text)
    head, lines = text[:len(text) - len(body)], body.split("\n")
    kept = set(asked._body(before).split("\n")) if before is not None else set()
    filled = [number for number, line in enumerate(lines) if line.strip()]
    new = [number for number in filled if lines[number] not in kept]

    def but(number: int, *instead: str) -> str:
        return head + "\n".join([*lines[:number], *instead, *lines[number + 1:]])

    for number in sorted(filled, key=lambda at: min((abs(at - each) for each in new), default=0))[:_LINES]:
        line = lines[number]
        yield "line lost", but(number)
        yield "line twice", but(number, line, line)
        yield "line added", but(number, line, _UNASKED)
        hidden = [match.span() for match in asked._ANY_LINK.finditer(line)]  # the target of a link is not judged
        if (at := _letter(line, hidden)) is not None and not (number in new and _is_unread(line, unread)):
            yield "word changed", but(number, f"{line[:at]}{'x' if line[at] != 'x' else 'y'}{line[at + 1:]}")
        tags = [match.span() for match in _TAG.finditer(line) if not any(a < match.end() and match.start() < b for a, b in hidden)]
        if tags:
            yield "tag lost", but(number, line[:tags[-1][0]] + line[tags[-1][1]:])
        elif line.startswith("- tags: "):
            yield "tag lost", but(number, *filter(None, [line.rpartition(", ")[0]]))
        following = next((each for each in filled if each > number), None)
        if following is None:
            continue
        if following > number + 1:
            yield "blank line lost", but(number + 1)
        if asked._without_targets(line) != asked._without_targets(lines[following]):
            moved = list(lines)
            moved[number], moved[following] = moved[following], moved[number]
            yield "line moved", head + "\n".join(moved)


def _letter(line: str, hidden: list[tuple[int, int]]) -> int | None:
    """The place of a letter in the middle of ``line``, outside its links and the name of its unit."""
    end = named.start() if (named := re.search(r"\s\^[0-9A-Za-z-]+$", line)) else len(line)
    letters = [at for at in range(end) if line[at].isalnum() and not any(start <= at < stop for start, stop in hidden)]
    return letters[len(letters) // 2] if letters else None


def _is_unread(line: str, unread: list[str]) -> bool:
    """Whether the rules leave another word in this line of a new unit unjudged, as they say themselves."""
    return line.startswith("- verdict: ") or any(_UNREAD[reason].match(line) for reason in unread if reason in _UNREAD)


def _of_a_row(sides: Any, args: Mapping[str, Any]) -> Iterator[tuple[str, tuple[dict[str, Any], str]]]:
    (values, body), (before, _body), _manifest = sides
    named = {*(args.get("item") or args.get("changes") or ()), *(["status"] if args.get("status") else [])}
    for name, value in values.items():
        if value is None or (args.get("held") and name not in named) or (before and name not in named and before.get(name) is None):
            continue
        if not before and name not in named:
            continue  # a value that the collection gives a new row, which no request names
        kind = "value" if name in named else "other value"
        yield f"{kind} lost", ({**values, name: None}, body)
        if isinstance(value, str) and "[[" not in value and "://" not in value:
            yield f"{kind} changed", ({**values, name: f"{value}x"}, body)
    if not args.get("held"):
        yield "text changed", (values, f"{body}x")

"""Faults planted in the saves that the save core just made, to show that the audit's rules on the request see them.

A rule that calls every right save right (`save_audit_asked`) proves nothing until it finds a wrong one. So each save that a
rule judged is judged again with one fault in what the save left: a line of the request or of the earlier text that is gone,
one that changed places with the next, one with another letter in it, and a row with a value or its text gone or changed.
Nothing is written: a fault stands only in what the rule reads.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

from evermatter import save_audit_asked as asked
from evermatter import save_audit_child, save_audit_saves
from evermatter.collection_store import connection
from evermatter.save_audit import Order

#: The arguments of a request that hold text for the page.
_TEXTS = ("content", "text", "new_text", *asked._RECAP_LISTS)
#: The most lines of one text that get a fault.
_LINES = 40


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
            if rules.save(save, revision).get("classes") != []:
                continue
            for fault, texts, row in _faults(rules, save, revision, *save_audit_saves.request_of(order, save.token)):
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
) -> Iterator[tuple[str, dict[str, str], tuple[dict[str, Any], str] | None]]:
    if save.is_row:
        for fault, row in _of_a_row(rules._sides_of_row(save), args):
            yield fault, {}, row
        return
    said = [line.strip() for line in _said(args) if line.strip() and "[[" not in line]
    is_part = save.command == "add_observation"  # its text is a part of a line that the save makes
    before = earlier.get(save.path)
    if (text := rules._left(save.path, revision, before)) is not None:
        kept = set(asked._body(before).split("\n")) if before is not None else set()
        for fault, wrong in _of_a_text(text, said, kept, is_part=is_part, is_whole=save.command == "edit_note"):
            yield fault, {save.path: wrong}, None
    older = save.leaf.get("old_path")
    if older in earlier and (now := rules._left(older, revision, earlier[older])) is not None:
        for fault, wrong in _of_a_text(now, [], set(), is_part=False, is_whole=True):
            yield f"replaced note: {fault}", {older: wrong}, None


def _said(args: Mapping[str, Any]) -> Iterator[str]:
    for part in (args, *(args.get("edits") or ())):
        for name in _TEXTS:
            value = part.get(name)
            for text in value if isinstance(value, list) else [value or ""]:
                yield from [f"- {' '.join(text.split())}"] if name in asked._RECAP_LISTS else text.split("\n")


def _of_a_text(text: str, said: list[str], kept: set[str], *, is_part: bool, is_whole: bool) -> Iterator[tuple[str, str]]:
    """``text`` with one fault in a line that the request or the earlier text has, and no other line is equal to."""
    body = asked._body(text)
    head, lines = text[:len(text) - len(body)], body.split("\n")
    times = Counter(lines)

    def where(line: str) -> int | None:
        """The place in ``line`` of a letter that a rule reads."""
        part = line if is_whole or line in kept else next(
            (each for each in said if (each in line if is_part else each == line.strip() and not line.startswith("# "))), None)
        if part is None or not line.strip() or times[line] > 1:
            return None
        letters = [at for at, letter in enumerate(part) if letter.isalnum()]
        return line.index(part) + letters[len(letters) // 2] if letters else None

    places = {number: at for number, line in enumerate(lines) if (at := where(line)) is not None}
    for number, following in zip(list(places)[:_LINES], [*list(places)[1:], None], strict=False):
        line, at = lines[number], places[number]
        yield "line lost", head + "\n".join([*lines[:number], *lines[number + 1:]])
        yield "word changed", head + "\n".join(
            [*lines[:number], f"{line[:at]}{'x' if line[at] != 'x' else 'y'}{line[at + 1:]}", *lines[number + 1:]])
        if following is not None:
            moved = list(lines)
            moved[number], moved[following] = moved[following], moved[number]
            yield "line moved", head + "\n".join(moved)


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

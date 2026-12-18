"""The JSON data blocks of a saved HTML page, read as one document that `dataset.query` queries like a JSON file.

A page often carries its figures as JSON in a `script` element that a visitor's browser fills in, so the page's
text can read "0" where the data holds the number. The HTML parser of the standard library finds the elements
(no pattern reads markup here), and the HTML Standard says a `script` whose type is not JavaScript is a data
block whose text the page leaves alone. Nothing here runs a script or fetches an address.

The document is one object with a member for each data block, in page order: `block1`, `block2` and so on. A
block that cannot be read keeps its number and is named with its reason. A string that holds a JSON object is
read as that object, at most `MAX_STRING_LEVELS` levels deep: pages ship state as a string inside a string.
Every value passes the removal of card numbers and credentials that the page's own text passes, together with
its path, because a credential is often recognised only by the name beside it.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Any

from . import source_inspection
from .governance import capture_redaction

#: What stands for a name or a value that held a credential.
NOTICE = capture_redaction.CREDENTIAL_NOTICE
#: Levels of strings that hold a JSON object, each read as that object; deeper strings stay strings.
MAX_STRING_LEVELS = 3
#: Tables that the look lists for one block, the largest first.
MAX_TABLES = 10


def block_name(number: int) -> str:
    return f"block{number}"


@dataclass(frozen=True)
class Block:
    name: str
    #: The block's MIME type without parameters, in lower case: what `type` says, such as `application/ld+json`.
    kind: str
    #: Bytes of the block's text in the page.
    size: int
    #: Why the block cannot be read, or None when it can.
    problem: str | None = None


@dataclass(frozen=True)
class PageData:
    blocks: tuple[Block, ...]
    #: The readable blocks by name, with strings that hold a JSON object read as objects and every value cleaned.
    document: dict[str, Any]


def mime_essence(value: str | None) -> str:
    """A script's `type` without its parameters, in lower case."""
    return (value or "").split(";", 1)[0].strip().lower()


def is_json_type(essence: str) -> bool:
    """Whether a MIME essence is a JSON MIME type, as the WHATWG MIME Sniffing Standard defines it.

    The standard fixes this test: a subtype that ends in `+json`, or the essence `application/json` or `text/json`.
    """
    kind, _, subtype = essence.partition("/")
    return bool(kind and subtype) and (
        essence == "application/json" or essence == "text/json" or subtype.endswith("+json")
    )


class _Scripts(HTMLParser):
    """The type and text of each `script` element whose type is a JSON MIME type, in page order."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.scripts: list[tuple[str, str]] = []
        self._kind = ""
        self._open: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        kind = mime_essence(next((value for name, value in attrs if name == "type"), None))
        if tag == "script" and is_json_type(kind):
            self._kind, self._open = kind, []

    def handle_data(self, data: str) -> None:
        if self._open is not None:
            self._open.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "script" and self._open is not None:
            self.scripts.append((self._kind, "".join(self._open)))
            self._open = None

    def close(self) -> None:
        super().close()
        if self._open is not None:  # a script that the page never closes runs to the end of the page
            self.scripts.append((self._kind, "".join(self._open)))
            self._open = None


def read(html: bytes) -> PageData:
    """The data blocks of a page's HTML, each parsed within the depth limit of a JSON file."""
    scripts = _Scripts()
    scripts.feed(html.decode("utf-8", errors="replace"))
    scripts.close()
    blocks: list[Block] = []
    document: dict[str, Any] = {}
    for number, (kind, text) in enumerate(scripts.scripts, 1):
        name = block_name(number)
        encoded = text.encode()
        problem = None
        if not text.strip():
            problem = "the block is empty"
        elif source_inspection.json_too_deep(encoded):
            problem = f"the block is nested deeper than {source_inspection.MAX_JSON_DEPTH} levels"
        else:
            try:
                document[name] = _clean(json.loads(text), name, 0)
            except (ValueError, RecursionError):  # JSONDecodeError is a ValueError
                problem = "the block is not valid JSON"
        blocks.append(Block(name, kind, len(encoded), problem))
    return PageData(tuple(blocks), document)


def _clean(value: Any, path: str, levels: int) -> Any:
    """`value` with its strings that hold a JSON object read as that object, and each scalar cleaned with its path."""
    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for key, member in value.items():
            name = _member_name(key, cleaned)
            cleaned[name] = _clean(member, f"{path}.{name}", levels)
        return cleaned
    if isinstance(value, list):
        for place, member in enumerate(value):
            value[place] = _clean(member, f"{path}.{place}", levels)
        return value
    if isinstance(value, str) and levels < MAX_STRING_LEVELS:
        inner = _object_in(value)
        if inner is not None:
            return _clean(inner, path, levels + 1)
    return clean_value(path, value)


def _member_name(key: str, taken: dict[str, Any]) -> str:
    """A member name as the page's data keeps it. One that holds a credential or card number becomes the notice, numbered."""
    if not holds_secret(key):
        return key
    name, number = NOTICE, 1
    while name in taken:
        number += 1
        name = f"{NOTICE} {number}"
    return name


def _object_in(text: str) -> dict | None:
    """The object that `text` holds, or None. A string that holds an array stays a string."""
    # The first character only decides whether a parse is worth trying, so that no ordinary string is parsed.
    if not text.lstrip().startswith("{") or source_inspection.json_too_deep(text.encode()):
        return None
    try:
        found = json.loads(text)
    except (ValueError, RecursionError):
        return None
    return found if isinstance(found, dict) else None


def clean_value(path: str, value: Any) -> Any:
    """`value` with a card number or credential removed, found as the page's text finds one: with its path beside it.

    A credential value alone is not recognised, and `path: value` in one text is. When the label is consumed with
    the credential, the whole value is replaced by the notice that the page's text carries.
    """
    if value is None or isinstance(value, bool) or not isinstance(value, str | int | float):
        return value
    prefix = f"{path}: "
    redaction = capture_redaction.redact(prefix + str(value))
    if not redaction.removed:
        return value
    return redaction.text.removeprefix(prefix) if redaction.text.startswith(prefix) else NOTICE


def holds_secret(text: str) -> bool:
    """Whether `text` carries a card number or credential, which a page's data never returns."""
    return bool(capture_redaction.redact(text).removed)


def look(page: PageData, budget: int) -> tuple[list[dict[str, Any]], int]:
    """One row for each block: its size, tables and member names. Returns the rows and the number of names left out.

    Names are short and repeat, so the list stays small where the data is large. Where it would pass `budget`
    bytes, each block keeps the names that fit its share: a block that needs less leaves its room to the others.
    """
    rows: list[dict[str, Any]] = []
    listed: list[list[str]] = []
    for block in page.blocks:
        row: dict[str, Any] = {"block": block.name, "type": block.kind, "bytes": block.size}
        names: list[str] = []
        if block.problem is not None:
            row["not_readable"] = block.problem
        else:
            found, numeric, members = _shape(page.document[block.name])
            names = found
            tables = source_inspection.json_tables(page.document[block.name])
            row.update(
                members=members,
                tables=[_table(block.name, table) for table in tables[:MAX_TABLES]],
                more_tables=max(0, len(tables) - MAX_TABLES),
                numeric_names=numeric,
                names=[],
                names_left_out=len(names),
            )
        rows.append(row)
        listed.append(names)
    sizes = [[len(json.dumps(name, ensure_ascii=False)) + 2 for name in names] for names in listed]
    remaining = budget - len(json.dumps(rows, ensure_ascii=False))
    for turn, index in enumerate(sorted(range(len(rows)), key=lambda i: sum(sizes[i]))):
        share, used, kept = remaining // (len(rows) - turn), 0, 0
        for size in sizes[index]:
            if used + size > share:
                break
            used, kept = used + size, kept + 1
        remaining -= used
        if listed[index]:
            rows[index]["names"] = listed[index][:kept]
            rows[index]["names_left_out"] = len(listed[index]) - kept
    return rows, sum(row.get("names_left_out", 0) for row in rows)


def _table(block: str, table: source_inspection.Table) -> dict[str, Any]:
    """A table with the path that reads it, when one list holds it: a list inside a list has several lists to read."""
    base = (table.rows_path or "").removesuffix("[]")
    return {
        "record_path": None if "[" in base else (f"{block}.{base}" if base else block),
        "rows_path": f"{block}.{table.rows_path}" if base else f"{block}[]",
        "rows": table.rows,
    }


def _shape(block: Any) -> tuple[list[str], int, int]:
    """A block's distinct member names in order of first appearance, its distinct numeric names, and its members.

    A numeric name is an id, so it is counted and not listed. A member is a scalar or an empty list or object.
    """
    listed: dict[str, None] = {}
    numeric: set[str] = set()
    members = 0

    def walk(value: Any) -> None:
        nonlocal members
        if isinstance(value, dict) and value:
            for key, member in value.items():
                if key.isdecimal():
                    numeric.add(key)
                else:
                    listed.setdefault(key, None)
                walk(member)
        elif isinstance(value, list) and value:
            for member in value:
                walk(member)
        else:
            members += 1

    walk(block)
    return list(listed), len(numeric), members

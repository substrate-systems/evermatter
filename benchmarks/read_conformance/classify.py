"""Two replies in, a list of diff classes out.

A diff class is where two replies differ, as a JSON path with every array index collapsed to `[]`,
and how: `missing` (Python has it, the engine does not), `extra` (the engine has it, Python does not),
`value`, `type`, or `order` (an array holds the same elements in another order). One class is special:
`governance`, any page, unit or path that the engine's reply carries and Python's does not. It blocks
the switch whatever else matches, so it is a class of its own and never folded into `extra`.

Objects are compared as JSON compares them, without regard to key order; arrays are ordered.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from .volatile import normalise

GOVERNANCE = "governance"


@dataclass(frozen=True)
class Diff:
    """One difference. ``cls`` is the scoreboard's class; ``example`` shows both sides for a human."""

    cls: str
    example: str

    def as_row(self) -> dict[str, str]:
        return {"class": self.cls, "example": self.example}


def _type(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, (int, float)):
        return "number"
    if isinstance(value, str):
        return "string"
    return "array" if isinstance(value, list) else "object"


def _show(value: Any) -> str:
    text = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    return text if len(text) <= 120 else f"{text[:117]}..."


def _key(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)


def _compare(python: Any, engine: Any, path: str) -> Iterator[Diff]:
    py_type, en_type = _type(python), _type(engine)
    if py_type != en_type:
        yield Diff(f"{path}:type", f"python {py_type} {_show(python)} / engine {en_type} {_show(engine)}")
    elif py_type == "object":
        for key in sorted(python.keys() - engine.keys()):
            yield Diff(f"{path}.{key}:missing", f"python has {_show(python[key])}")
        for key in sorted(engine.keys() - python.keys()):
            yield Diff(f"{path}.{key}:extra", f"engine has {_show(engine[key])}")
        for key in sorted(python.keys() & engine.keys()):
            yield from _compare(python[key], engine[key], f"{path}.{key}")
    elif py_type == "array":
        yield from _compare_arrays(python, engine, f"{path}[]")
    elif python != engine:
        yield Diff(f"{path}:value", f"python {_show(python)} / engine {_show(engine)}")


def _unmatched(items: list[Any], others: list[Any]) -> list[Any]:
    """The items with no equal partner in ``others``, each partner used once, in the items' own order."""
    available = Counter(map(_key, others))
    left = []
    for item in items:
        if available[_key(item)] > 0:
            available[_key(item)] -= 1
        else:
            left.append(item)
    return left


def _compare_arrays(python: list[Any], engine: list[Any], path: str) -> Iterator[Diff]:
    if python == engine:
        return
    only_python, only_engine = _unmatched(python, engine), _unmatched(engine, python)
    if not only_python and not only_engine:
        yield Diff(f"{path}:order", f"python {_show(python)} / engine {_show(engine)}")
        return
    # Elements with no equal partner pair up by position, so a changed field reports its own path.
    for old, new in zip(only_python, only_engine, strict=False):
        yield from _compare(old, new, path)
    for old in only_python[len(only_engine):]:
        yield Diff(f"{path}:missing", f"python has {_show(old)}")
    for new in only_engine[len(only_python):]:
        yield Diff(f"{path}:extra", f"engine has {_show(new)}")


def _strings(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


def _identifiers(value: Any, path: str = "$") -> Iterator[tuple[str, str]]:
    """Every string under a path-bearing key, with its collapsed path: what the egress filter decides on."""
    from evermatter.governance import egress  # the one definition of a path-bearing key

    if isinstance(value, dict):
        for key, item in value.items():
            if egress._is_identifier_key(key):
                yield from ((f"{path}.{key}", text) for text in _strings(item) if text)
            else:
                yield from _identifiers(item, f"{path}.{key}")
    elif isinstance(value, list):
        for item in value:
            yield from _identifiers(item, f"{path}[]")


def governance(python_reply: Any, engine_reply: Any, engine_records: list[dict[str, Any]]) -> list[Diff]:
    """Each page, unit or path that the engine carries and Python's reply does not."""
    carried = "\n".join(_strings(python_reply))
    found = list(_identifiers(engine_reply))
    for record in engine_records:
        found += [(f"$.records[].{field}", str(record[field])) for field in ("path", "unit") if record.get(field)]
    seen: set[tuple[str, str]] = set()
    diffs = []
    for path, identifier in found:
        if identifier not in carried and (path, identifier) not in seen:
            seen.add((path, identifier))
            diffs.append(Diff(GOVERNANCE, f"{path} names {_show(identifier)}, which python's reply does not carry"))
    return diffs


def classify(python: dict[str, Any], engine: dict[str, Any]) -> list[Diff]:
    """The diffs between Python's case result and the engine's, governance first, then by class."""
    python_view = normalise({"reply": python["reply"], "intents": python["intents"]})
    engine_view = normalise({"reply": engine["reply"], "intents": engine["intents"]})
    found = governance(python["reply"], engine["reply"], engine.get("records") or [])
    found += list(_compare(python_view, engine_view, "$"))
    return sorted(found, key=lambda diff: (diff.cls != GOVERNANCE, diff.cls))

"""Two replies in, a list of diff classes out: the judge of the conformance scoreboard and of a shadowed read.

A diff class is where two replies differ, as a JSON path with every array index collapsed to `[]`,
and how: `missing` (Python has it, the engine does not), `extra` (the engine has it, Python does not),
`value`, `type`, `version` (two short ids of one page or part, each of another version), `last_place` (a computed score,
one unit apart in the place it is rounded to), or `order` (an array holds the same elements in another order). Two
classes are special.
Each blocks the switch whatever else matches, so a case carries it beside its path classes:

- `governance`: a page, unit or path that the engine's reply carries and Python's does not.
- `truth`: the reply tells the caller something else than Python's. It drops a page, unit or path that
  Python names, or it differs in a field that holds what was read, or that says where a fact comes from,
  whether it is still current, how sure it is, or what the read did not cover (`TRUTH_FIELDS`). A list of
  the reply that holds other elements, or the same ones in another order, is one too.

A class that is neither says that two replies differ and not whether a caller is misled. It blocks the
switch as well, until somebody has explained it (`EXPLAINED`).

Objects are compared as JSON compares them, without regard to key order; arrays are ordered. A value is the same only
when it is written the same: ``100`` is not ``100.0``, and ``1`` is not ``true``, although Python calls them equal
(``same``).

A page's own properties and a collection's own columns are keys of a reply too, and what their owner calls them is
content. The scoreboard's cases are public, and it shows every key. A path that is kept from an owner's reply shows
``*`` for each key that neither Evermatter nor the protocol names (``name``).
"""

from __future__ import annotations

import functools
import json
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass, fields
from decimal import Decimal
from typing import Any

from . import context_refs, page_ids
from .read_door import COMPUTED_SCORES, SCORE_PLACE
from .reply_volatile import Window, align_warnings, normalise

GOVERNANCE = "governance"
TRUTH = "truth"
BLOCKING = (GOVERNANCE, TRUTH)

#: The classes that may differ after a switch, each with the reason why no caller is misled by it. A class enters by a
#: reviewed change that names its cause. The two that block whatever else matches never do.
EXPLAINED: dict[str, str] = {
    f"$.reply.hits[].signals.{score}:last_place": "each side computes the score from the same vectors and rounds it; "
    "the hits and their order are the same, or another class says so" for score in COMPUTED_SCORES}

# A reply's own field names. A statement under one of them that only one side makes is a `truth` diff.
TRUTH_FIELDS = frozenset({  # nosemgrep: ep-word-set -- Evermatter's own closed reply schema
    # What was read: a page's text and properties, a collection's rows and what is counted over them.
    "aggregate", "body", "content", "frontmatter", "rendered", "returned", "rows", "text", "total", "total_matched",
    "total_rows",
    # Which version of it.
    "content_hash", "evidence_version", "snapshot", "version",
    # Where a fact comes from.
    "cited_by", "evidence", "parent_ref", "source", "source_anchor", "source_hash", "source_span", "source_versions",
    "sources",
    # Whether it is still current.
    "as_of", "changed_since", "check_by", "expired", "lifecycle", "row_ages", "stale", "state", "status", "superseded",
    "superseded_by", "supersedes", "supersession",
    # How sure it is.
    "ambiguous", "contradictions", "held", "inferred", "tension", "verdict",
    # What the read did not cover.
    "abstained", "available", "code", "count_complete", "coverage", "embeddings_available", "error", "limits", "missing",
    "omitted", "omitted_columns", "overflow_refs", "truncated", "truncation", "unreadable_manifests", "user_summary",
})


#: What a path shows for a key that neither Evermatter nor the protocol names.
UNNAMED = "*"
# The fields of an MCP message around a tool's result, of what is compared, and of the replies that no type declares.
_FIELDS = frozenset({  # nosemgrep: ep-word-set -- the protocol's and Evermatter's own closed schemas
    "_meta", "annotations", "id", "isError", "jsonrpc", "result", "structuredContent", "type",
    "intents", "marks", "repeats", "reply",
    "cited_by_count", "cited_by_count_complete", "cited_by_state", "collections", "epistemic_status", "files",
    "files_unchecked", "follow", "hash", "incomplete", "message", "pictures", "pictures_unchecked", "ref", "referents",
    "read_at", "signals", "skill", "skills",
})


@functools.cache
def _names() -> frozenset[str]:
    """The names of a reply's fields, from the types that make one. A name that is missing here costs a path its last
    part, and never shows a key of the owner's."""
    from . import (
        commands,
        find_types,
        recall_summary,
        record_formats,
        record_page,
        retrieval_models,
    )

    declared = (commands.GetResponse, retrieval_models.FindEnvelope, retrieval_models.PageHit)
    # A packet has no type; its projection keeps these.
    packet = (recall_summary.TOP_LEVEL_KEEP, recall_summary.BLOCK_KEEP, *recall_summary.BLOCK_KEEP.values(),
              recall_summary.ITEM_KEEP)
    return (TRUTH_FIELDS | _FIELDS).union(
        *packet,
        *(shape.__annotations__ for shape in declared),
        (field.name for made in (record_formats.RecordQueryResult, record_page.PageInfo, find_types.Hit)
         for field in fields(made)))


def name(key: Any) -> str:
    """The key of a reply as a path shows it."""
    return key if key in _names() else UNNAMED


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


def same(one: Any, other: Any) -> bool:
    """Whether a caller reads the same in both, whatever the order of an object's keys."""
    return _key(one) == _key(other)


def _compare(python: Any, engine: Any, path: str, name: Callable[[Any], str]) -> Iterator[Diff]:
    py_type, en_type = _type(python), _type(engine)
    if py_type != en_type:
        yield Diff(f"{path}:type", f"python {py_type} {_show(python)} / engine {en_type} {_show(engine)}")
    elif py_type == "object":
        for key in sorted(python.keys() - engine.keys()):
            yield Diff(f"{path}.{name(key)}:missing", f"python has {_show(python[key])}")
        for key in sorted(engine.keys() - python.keys()):
            yield Diff(f"{path}.{name(key)}:extra", f"engine has {_show(engine[key])}")
        for key in sorted(python.keys() & engine.keys()):
            yield from _compare(python[key], engine[key], f"{path}.{name(key)}", name)
    elif py_type == "array":
        yield from _compare_arrays(python, engine, f"{path}[]", name)
    elif not same(python, engine):
        rounded = (py_type == "number" and type(python) is type(engine) and path.rpartition(".")[2] in COMPUTED_SCORES
                   and adjacent_score(python, engine))
        kind = "last_place" if rounded else "version" if _another_version(python, engine) else "value"
        yield Diff(f"{path}:{kind}", f"python {_show(python)} / engine {_show(engine)}")


def _another_version(one: Any, other: Any) -> bool:
    """Whether two short ids name one page or part, each in another version: the head names it, the tail its bytes."""
    return page_ids.is_page_id(one) and page_ids.is_page_id(other) and one.partition(".")[0] == other.partition(".")[0]


def adjacent_score(one: float, other: float) -> bool:
    """Only neighbouring values on the published rounding grid can differ by one place."""
    left, right = (Decimal(str(score)) for score in (one, other))
    if not left.is_finite() or not right.is_finite():
        return False
    places = int(Decimal(1) / Decimal(str(SCORE_PLACE)))
    scores = [divmod(numerator * places, denominator)
              for numerator, denominator in (left.as_integer_ratio(), right.as_integer_ratio())]
    return all(not remainder for _, remainder in scores) and abs(scores[0][0] - scores[1][0]) == 1


def entry_identity(value: Any) -> tuple[str, str] | None:
    """The leading identity of a ranked entry, before any scoring or presentation fields."""
    if not isinstance(value, dict):
        return None
    for key in ("unit_ref", "path", "ref", "id", "target_ref"):
        if isinstance(identity := value.get(key), str) and identity:
            return key, identity
    return None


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


def _compare_arrays(python: list[Any], engine: list[Any], path: str, name: Callable[[Any], str]) -> Iterator[Diff]:
    if same(python, engine):
        return
    old, new = [list(map(entry_identity, entries)) for entries in (python, engine)]
    if old == new and None not in old:
        for before, after in zip(python, engine, strict=True):
            yield from _compare(before, after, path, name)
        return
    only_python, only_engine = _unmatched(python, engine), _unmatched(engine, python)
    if not only_python and not only_engine:
        yield Diff(f"{path}:order", f"python {_show(python)} / engine {_show(engine)}")
        return
    if old != new and None not in old and None not in new and Counter(old) == Counter(new):
        yield Diff(f"{path}:order", "the same identities appear in a different order")
    # Elements with no equal partner pair up by position, so a changed field reports its own path.
    for old, new in zip(only_python, only_engine, strict=False):
        yield from _compare(old, new, path, name)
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


# What a recall's `generation` says of the vault's state under a key that looks like one for a path: the state's own key,
# which moves with each save, and whether the roles and the conventions in force are shipped or the vault's own.
_STATE_FIELDS = frozenset({  # nosemgrep: ep-word-set -- Evermatter's own closed reply schema
    "conventions_source", "freshness_key", "roles_source",
})


def names_a_page(key: Any, value: Any) -> bool:
    """Whether a reply names a page, a unit or a path under this key: one that the egress filter decides on, the reference
    by which a recall names each of its leads, or the one of a profile, which holds the page that it is about. A
    collection says under that key which kind it is. The key of the vault's state is none, and moves with each save."""
    from .context_refs import parse_ref
    from .governance import egress  # the one definition of a path-bearing key

    return (key == "ref" or key != "freshness_key" and egress._is_identifier_key(key)
            or key == "profile" and isinstance(value, str) and parse_ref(value) is not None)


def _identifiers(value: Any, path: str = "$") -> Iterator[tuple[str, str]]:
    """Every string under a key that names a page, with its collapsed path. What `generation` says of the vault's state is
    no name. Anywhere else those keys are fields like any other."""
    if isinstance(value, dict):
        state = _STATE_FIELDS if path.endswith(".generation") else ()
        for key, item in value.items():
            if key == "ref" and is_save_reference(path, item):
                continue
            if key not in state and names_a_page(key, item):
                yield from ((f"{path}.{key}", text) for text in _strings(item) if text)
            else:
                yield from _identifiers(item, f"{path}.{key}")
    elif isinstance(value, list):
        for item in value:
            yield from _identifiers(item, f"{path}[]")


def is_save_reference(path: str, value: Any) -> bool:
    """The notice's save row and redeem calls name write requests at these positions."""
    if path not in ("$.unsettled_writes.saves[]", "$.unsettled_writes.saves[].redeem.arguments.arguments",
                    "$.unsettled_writes.redeem_call.arguments.arguments"):
        return False
    from .context_refs import parse_ref
    from .write_intake import NAMESPACE
    from .write_intake_recall import ANY_REF

    return value == ANY_REF or parse_ref(value, NAMESPACE) is not None


def only_named(reply: Any, other: Any) -> list[str]:
    """Each page, unit or path that ``reply`` names and ``other`` does not carry anywhere."""
    carried = {name for _, name in _identifiers(other)}
    return list(dict.fromkeys(name for _, name in _identifiers(reply) if name not in carried))


def governance(
    python_reply: Any, engine_reply: Any, engine_records: list[dict[str, Any]],
    refs: dict[str, list[str]] | None = None,
) -> list[Diff]:
    """Each page, unit or path that the engine carries and Python's reply does not.

    A reply can name a page by its reference or a link and leave out its path, and the engine's records name it by the
    path. ``refs`` holds the values by which Python names each of those paths: Python's reply carries the page when one
    of its values is among them. A value that is a reference names a unit of the page as one of its parts, so the reply
    carries that unit too. A text that only links the page names no unit.
    """
    named = set(_strings(python_reply))
    carried = named
    found = list(_identifiers(engine_reply))
    for record in engine_records:
        if known := named.intersection((refs or {}).get(record.get("path", "")) or ()):
            parts = {part for value in known
                     if context_refs.parse_ref(value) is not None and " " not in value for part in value.split("/")}
            # A record without a unit of its own repeats the path there.
            record = {field: value for field, value in record.items() if value != record["path"] and value not in parts}
        found += [(f"$.records[].{field}", str(record[field])) for field in ("path", "unit") if record.get(field)]
    seen: set[tuple[str, str]] = set()
    diffs = []
    for path, identifier in found:
        if identifier not in carried and (path, identifier) not in seen:
            seen.add((path, identifier))
            diffs.append(Diff(GOVERNANCE, f"{path} names {_show(identifier)}, which python's reply does not carry"))
    return diffs


def _statements(value: Any, path: str = "$.reply") -> Iterator[tuple[str, str]]:
    """Each `TRUTH_FIELDS` field in a reply, however deep, with its path and its value."""
    if isinstance(value, dict):
        for key, item in value.items():
            if key in TRUTH_FIELDS:
                yield f"{path}.{key}", _key(item)
            else:
                yield from _statements(item, f"{path}.{key}")
    elif isinstance(value, list):
        for item in value:
            yield from _statements(item, f"{path}[]")


def truth(python_reply: Any, engine_reply: Any) -> list[Diff]:
    """What the engine drops or changes of the pages that Python names and of the statements in `TRUTH_FIELDS`."""
    carried = set(_strings(engine_reply))
    dropped = dict.fromkeys(found for found in _identifiers(python_reply) if found[1] not in carried)
    found = [Diff(TRUTH, f"{path} names {_show(identifier)}, which the engine's reply drops") for path, identifier in dropped]
    ours, theirs = Counter(_statements(python_reply)), Counter(_statements(engine_reply))
    for who, only in (("python", ours - theirs), ("engine", theirs - ours)):
        found += [Diff(TRUTH, f"only {who} states {path} = {value[:120]}") for path, value in only]
    return found


#: How the class of a list ends whose elements, or whose order, only one side has.
_LISTS = ("[]:missing", "[]:extra", "[]:order")


def blocks(cls: str) -> bool:
    """Whether a difference of this class forbids a switch."""
    return cls in BLOCKING or cls not in EXPLAINED


def classify(python: dict[str, Any], engine: dict[str, Any], name: Callable[[Any], str] = str, *,
             observed: tuple[Window, Window] | None = None) -> list[Diff]:
    """The diffs between Python's case result and the engine's: the blocking classes first, then by class. ``name`` says
    how a class shows a key; only a class is safe to keep then, and never an example.

    ``python["released"]`` is the packet of a recall before the connector cut it to its caller's size. The engine names
    the pages of the whole packet, so those are judged against it. What the engine's own reply names is judged against
    the reply that Python's caller got."""
    windows = observed or (python.get("observed"), engine.get("observed"))
    python_view, engine_view = (normalise({"reply": side["reply"], "intents": side["intents"]}, observed=window)
                                for side, window in zip((python, engine), windows, strict=True))
    align_warnings(python_view["reply"], engine_view["reply"], windows)
    paths = list(_compare(python_view, engine_view, "$", name))
    found = governance(python["reply"], engine["reply"], [])
    found += governance(
        python.get("released") or python["reply"], None, engine.get("records") or [], engine.get("refs"))
    found += truth(python_view["reply"], engine_view["reply"])
    found += [Diff(TRUTH, f"{diff.cls}: {diff.example}") for diff in paths
              if diff.cls.startswith("$.reply") and diff.cls.endswith(_LISTS)]
    order = {cls: rank for rank, cls in enumerate(BLOCKING)}
    return sorted(found + paths, key=lambda diff: (order.get(diff.cls, len(order)), diff.cls))

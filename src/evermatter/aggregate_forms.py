"""Reading an `aggregate` that an agent sends as an object.

The query tools take one string: `count`, `group:<column>` or `<func>:<column>`. An object that can mean only one
of these is read as that string, before any route sees the call, so every store and every engine answers it alike.
Any other object is refused with the value to send. A refusal reads the request alone, never the collection, so it
says the same of a withheld column as of one that does not exist.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Any

from .public_tools import Refusal
from .query_data import AGGREGATE_FUNCTIONS
from .query_engine.validation import AGGREGATE_OPS, LIMITS

FORMS = f"Send count, group:<column>, or <func>:<column> with func one of {', '.join(AGGREGATE_FUNCTIONS)}"
#: The two spellings of each part, and the parts that hold several functions.
_FUNCTION, _COLUMN, _SEVERAL = ("op", "function"), ("column", "field"), ("metrics", "measures")
#: The functions that one typed query gives for each group. Its `latest` needs a time bucket, which no object names.
_PER_GROUP = tuple(op for op in AGGREGATE_OPS if op == "count" or op in AGGREGATE_FUNCTIONS and op != "latest")

Metric = tuple[str, str | None]


def read(value: Mapping[str, Any], call: Mapping[str, Any]) -> str:
    """The string that the object `value` of `call` means; raises the refusal that gives the value to send.

    `call` holds the grouped fields of the same request.
    """
    groups, metrics = _parts(value)
    for function, column in metrics:
        if column is None and function != "count":
            raise _refused(f'{function} needs a column. Send "{function}:<column>".')
        if column is not None and function == "count":
            raise _refused("a count takes no column, because it counts rows. Send "
                           f'"{f"group:{groups[0]}" if groups else "count"}"'
                           + ("." if groups else f' for all rows, or "group:{column}" for the rows per value.'))
    if not metrics:
        if groups:
            raise _refused(f'it names no function. Send "group:{groups[0]}" for the rows per value, or '
                           f'"distinct:{groups[0]}" for the values.')
        raise _refused(f"it names no function. {FORMS}.")
    if not groups and len(metrics) == 1:
        return _text(metrics[0])
    if len(groups) == 1 and metrics == [("count", None)]:
        return f"group:{groups[0]}"
    raise _refused(_query_to_send(groups, metrics, call))


def _refused(message: str) -> Refusal:
    return Refusal("BAD_AGGREGATE", f"`aggregate` was not read: {message}")


def _text(metric: Metric) -> str:
    return metric[0] if metric[1] is None else f"{metric[0]}:{metric[1]}"


def _parts(value: Mapping[str, Any]) -> tuple[list[str], list[Metric]]:
    """The group columns and the functions of the object, each once and in order."""
    _only(value, {"group_by", "count", *_FUNCTION, *_COLUMN, *_SEVERAL}, "")
    named = value.get("group_by")
    groups = [named] if isinstance(named, str) else [] if named is None else named
    if not isinstance(groups, list) or not all(isinstance(name, str) and name.strip() for name in groups):
        raise _refused("group_by takes column names, such as [\"status\"].")
    metrics: list[Metric] = []
    if value.get("count") is not None:
        if value["count"] is not True:
            raise _refused("count takes only true. Leave it out for no count.")
        metrics.append(("count", None))
    metrics += _metric(value, "")
    for part in _SEVERAL:
        entries = value.get(part)
        if entries is None:
            continue
        if not isinstance(entries, list) or not all(isinstance(entry, Mapping) for entry in entries):
            raise _refused(f'{part} takes a list such as [{{"op": "count"}}].')
        for entry in entries:
            _only(entry, {*_FUNCTION, *_COLUMN}, f"{part}: ")
            if not (metric := _metric(entry, f"{part}: ")):
                raise _refused(f"{part}: an entry names no function. {FORMS}.")
            metrics += metric
    return list(dict.fromkeys(name.strip() for name in groups)), list(dict.fromkeys(metrics))


def _only(given: Mapping[str, Any], known: set[str], where: str) -> None:
    unknown = [str(name) for name in given if name not in known]
    if unknown:
        raise _refused(f"{where}it has no part {', '.join(unknown[:3])}. Its parts are group_by, op, column and "
                       f"metrics. {FORMS}.")


def _metric(given: Mapping[str, Any], where: str) -> list[Metric]:
    """The one function that a flat object names, with its column; none when it names neither."""
    function, column = _one(given, _FUNCTION, where), _one(given, _COLUMN, where)
    if function is None and column is None:
        return []
    if function is None and given.get("count") is True:
        function = "count"
    name = (function or "").strip().lower()
    if name != "count" and name not in AGGREGATE_FUNCTIONS:
        raise _refused(f"{where}{f'{function} is no function' if name else 'it names no function'}. {FORMS}.")
    return [(name, None if column is None else column.strip())]


def _one(given: Mapping[str, Any], spellings: tuple[str, str], where: str) -> str | None:
    """The one text under either spelling of a part."""
    values = [given[name] for name in spellings if given.get(name) is not None]
    if not values:
        return None
    if not all(isinstance(each, str) and each.strip() for each in values) or len(set(values)) > 1:
        raise _refused(f"{where}{spellings[0]} takes one name.")
    return values[0]


# --- What answers the rest ------------------------------------------------------------------


def _query_to_send(groups: list[str], metrics: list[Metric], call: Mapping[str, Any]) -> str:
    """How to get what no single string gives: the typed query when it can, and the strings that work everywhere."""
    if call.get("query") is not None:
        return "the call also holds `query`, which does its own totals. Leave `aggregate` out."
    what = "several functions" if not groups else "several group columns" if len(groups) > 1 else "a function per group"
    lacking = [_text(metric) for metric in metrics if metric[0] not in _PER_GROUP]
    steps = _steps(groups, metrics)
    if lacking:
        return f"no query gives {', '.join(lacking)} together with the rest. {steps}"
    if len(groups) > LIMITS["group_by"] or len(metrics) > LIMITS["aggregates"]:
        return (f"a query takes at most {LIMITS['group_by']} group columns and {LIMITS['aggregates']} functions. "
                "Ask for fewer at a time.")
    query: dict[str, Any] = {"version": 1}
    if conditions := _conditions(call):
        query["where"] = conditions[0] if len(conditions) == 1 else {"all": conditions}
    if groups:
        query["group_by"] = [{"field": name} for name in groups]
    query["aggregates"] = _aliases(groups, metrics)
    send = json.dumps({"collection": call.get("collection"), "options": {"query": query}}, ensure_ascii=False)
    # A view holds conditions that only the collection knows, and a typed query takes no other argument.
    view = f" It leaves out the view {call['view']}: add that view's conditions to `where`." if call.get("view") else ""
    return (f"one string holds no {what}. Call query_records with {send}.{view} "
            f"A collection that is kept in files refuses that query; there, {steps[0].lower()}{steps[1:]}")


def _steps(groups: list[str], metrics: list[Metric]) -> str:
    """The same answer from the strings, one call at a time."""
    texts = ", ".join(f'"{_text(metric)}"' for metric in metrics)
    if not groups:
        return f"Send one aggregate per call: {texts}."
    if metrics == [("count", None)]:
        *outer, last = groups
        asked = f'"group:{last}"'
    else:
        outer, asked = groups, texts
    values = ", ".join(f'"group:{name}"' for name in outer)
    return (f"Send {values} for the values, then filter on {' and '.join(outer)} and send {asked}, "
            "one call for each value.")


def _aliases(groups: list[str], metrics: list[Metric]) -> dict[str, dict[str, str]]:
    """The typed query's functions by answer name. A name is an identifier and repeats no group column."""
    named: dict[str, dict[str, str]] = {}
    for function, column in metrics:
        name = re.sub(r"\W", "_", function if column is None else f"{function}_{column}", flags=re.ASCII)[:60]
        while name in named or name in groups:
            name += "_"
        named[name] = {"op": function, **({} if column is None else {"field": column})}
    return named


def _conditions(call: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The call's filters, dates and plan lifecycle as conditions of a typed query."""
    asked = [condition for each in call.get("filters") or [] if (condition := _condition(each))]
    dated = call.get("date_column") or "date"
    asked += [{"field": dated, "op": op, "value": call[name]}
              for name, op in (("date_from", "gte"), ("date_to", "lte")) if call.get(name)]
    return asked


def _condition(asked: Mapping[str, Any]) -> dict[str, Any]:
    """One filter as a typed condition. A filter for no value becomes a condition on presence.

    `ne` and `nin` keep a row that has no value, and a typed query's do not, so that row is named beside them.
    """
    column, op, value = asked["column"], asked.get("op") or "eq", asked.get("value")
    if op in ("eq", "ne") and value in (None, ""):
        op = "missing" if op == "eq" else "exists"
    if op in ("exists", "missing"):
        return {"field": column, "op": op}
    if op in ("in", "nin") and not isinstance(value, list):
        value = [value]
    condition = {"field": column, "op": op, "value": value}
    return {"any": [condition, {"field": column, "op": "missing"}]} if op in ("ne", "nin") else condition

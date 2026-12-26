"""The arguments that a refusal was about, recorded with the kept row of the refused call.

A later save closes the row when it sets every argument that the refused call set to the same value, and only an
argument that the refusal was about may hold another value (`write_intake_carried`). So each refusal says here what it
was about. Nothing is read from its message: an error names its arguments itself, or its code does where the code is
raised for one argument alone. A refusal that names nothing leaves nothing free to differ.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from typing import TYPE_CHECKING, Any

from . import cli_ops, observe_memory, relation_barrier, sensitivity_classes, source_closure
from .collection_store import timeline
from .write_intake_carried import TEXTS

if TYPE_CHECKING:
    from .public_tools import WireTool

#: A refusal passes through few wrappers; the bound only ends a damaged chain.
_CHAIN = 12


def arguments(error: BaseException, tool: str | None = None) -> frozenset[str]:
    """The arguments and row fields that `error` was about, under the names of the grouped command.

    `tool` is the typed tool that received the call: its own validation names the fields as the tool spells them.
    """
    from .public_tools import TOOLS

    names: set[str] = set()
    for each in _chain(error):
        names.update(_texts(getattr(each, "missing", None)))
        details = getattr(each, "details", None)
        if isinstance(details, Mapping):
            issues = details.get("issues")
            for part in (details, *(issues if isinstance(issues, (list, tuple)) else ())):
                if isinstance(part, Mapping):
                    names.update(_texts([part.get("field")]))
        if findings := getattr(each, "validation_findings", None):
            # The semantic contract judges the page as it would stand, so its findings are about the text, and one that
            # a rule for relations made is about a relation in it.
            names |= TEXTS
            names.update(finding.resolved_rule[0] for finding in findings if finding.resolved_rule[:1] == ("relations",))
        # Some writers raise a plain error whose text begins with its code, and the reply reads the code there too.
        names |= of_code(getattr(each, "code", None) or cli_ops.leaf_contract_code(each))
        spelled = _texts(getattr(each, "refused_fields", None))
        names |= {*spelled, *_leaf_names(TOOLS.get(tool or ""), spelled)}
    return frozenset(names)


def missing(error: BaseException) -> frozenset[str]:
    """The fields that the typed tool of the refused call needs and did not get, as the tool spells them."""
    return frozenset(name for each in _chain(error) for name in _texts(getattr(each, "missing_fields", None)))


def of_code(code: object) -> frozenset[str]:
    """What a refusal with `code` was about, where the code alone says it."""
    if not isinstance(code, str):
        return frozenset()
    if code == source_closure.UNRESOLVED_CODE:
        return frozenset({source_closure.FIELD})
    if code == sensitivity_classes.UNKNOWN_CODE:
        return frozenset({sensitivity_classes.FIELD})
    if code in timeline.REFUSED_ARGUMENT:
        return frozenset({timeline.REFUSED_ARGUMENT[code]})
    if code in relation_barrier.REMEDIATIONS:
        return TEXTS | {"relations"}
    return observe_memory.refused_arguments(code)


def _leaf_names(tool: WireTool | None, spelled: list[str]) -> set[str]:
    return {leaf for route in (tool.routes if tool is not None else ())
            for leaf, wire in (*route.inverse.items(), *route.spelled.items()) if wire in spelled}


def _chain(error: BaseException) -> Iterator[BaseException]:
    current: BaseException | None = error
    for _step in range(_CHAIN):
        if current is None:
            return
        yield current
        current = current.__cause__


def _texts(values: Any) -> list[str]:
    return [value for value in values if isinstance(value, str)] if isinstance(values, (list, tuple, set, frozenset)) else []

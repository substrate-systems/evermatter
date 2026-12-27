"""The one door to a YAML loader: it refuses a text that is nested too deeply, before a loader reads it.

One limit on the text gives every reader the same answer. `tests/test_bounded_yaml.py` keeps each load and compose in the
package behind this module. `yaml.parse` and `yaml.scan` build no nested value, so callers may use them directly.
"""

from __future__ import annotations

import re
from typing import Any

import yaml

# The most collections that lie inside each other. The read engine's port has the same limit (`MAX_DEPTH`, yaml.rs).
MAX_NESTING = 64

_EVENT_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
# A block collection starts at a column that only indentation and other block indicators precede on its line, and one
# column holds at most two open ones: a mapping, and a sequence at the mapping's own column.
_BLOCK_COLUMNS = 12
_DEEP_COLUMN = re.compile(rf"[-?: \t\ufeff]{{{_BLOCK_COLUMNS}}}")
# A bracket opens a sequence or a mapping, and one entry of a flow sequence can be a mapping without a bracket.
_FLOW_BRACKETS = (MAX_NESTING - 2 * _BLOCK_COLUMNS) // 2


class YamlWorkLimit(yaml.YAMLError):
    """The YAML text exceeds a limit on the work required to read it."""


def load(text: str | bytes, Loader: type) -> Any:
    """`yaml.load`, after `require_shallow`."""
    require_shallow(text, Loader)
    return yaml.load(text, Loader)  # noqa: S506 - the caller names a safe loader


def safe_load(text: str | bytes) -> Any:
    """`yaml.safe_load`, after `require_shallow`."""
    return load(text, yaml.SafeLoader)


def compose(text: str | bytes, Loader: type = yaml.SafeLoader) -> yaml.Node | None:
    """`yaml.compose`, after `require_shallow`."""
    require_shallow(text, Loader)
    return yaml.compose(text, Loader)


def require_shallow(text: str | bytes, Loader: type = yaml.SafeLoader) -> None:
    """Raise `YamlWorkLimit` for a text whose collections nest deeper than `MAX_NESTING`, an alias counted as what it names."""
    if len(text) <= MAX_NESTING or _surely_shallow(text):
        return
    # The two parsers accept slightly different texts, so what the fast one cannot read is asked of the caller's own.
    for parser in (_EVENT_LOADER, Loader):
        try:
            deeper = _nests_deeper(text, parser)
        except (yaml.YAMLError, ValueError):
            continue  # The load itself says what is wrong, and it reads no further than this parser did.
        if deeper:
            raise YamlWorkLimit(f"YAML is nested deeper than {MAX_NESTING} levels")
        return


def _surely_shallow(text: str | bytes) -> bool:
    """Whether counts alone prove the text shallow. They can be higher than the depth, never lower."""
    if isinstance(text, bytes):
        try:
            text = text.decode("utf-8")
        except UnicodeDecodeError:
            return False
    brackets = text.count("[") + text.count("{")
    # Each collection has an indicator of its own, so this also bounds a path that goes through aliases.
    if brackets + text.count("-") + text.count("?") + text.count(":") <= MAX_NESTING:
        return True
    if "*" in text and "&" in text:
        return False
    # A bracket straight after a quote is text inside that quote, or an error that ends the parse, as in `"[[Page]]"`.
    brackets -= 2 * (text.count('"[[') + text.count("'[["))
    return brackets <= _FLOW_BRACKETS and _DEEP_COLUMN.search(text) is None


def _nests_deeper(text: str | bytes, parser: type) -> bool:
    """Whether the parser's events, which come one by one, go past the limit."""
    heights: dict[str, int] = {}
    within: list[int] = []  # for each open collection, the height of the highest one closed inside it
    anchors: list[str | None] = []
    for event in yaml.parse(text, Loader=parser):
        if isinstance(event, yaml.CollectionStartEvent):
            within.append(0)
            anchors.append(event.anchor)
            height = 0
        elif isinstance(event, yaml.CollectionEndEvent):
            height = within.pop() + 1
            anchor = anchors.pop()
            if anchor is not None:
                heights[anchor] = height
        elif isinstance(event, yaml.AliasEvent):
            height = heights.get(event.anchor, 0)
        else:
            continue
        if len(within) + height > MAX_NESTING:
            return True
        if within and height > within[-1]:
            within[-1] = height
    return False

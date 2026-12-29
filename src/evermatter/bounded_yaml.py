"""The one door to a YAML loader: it refuses a text that is nested too deeply or that repeats or holds too much.

One set of limits on the text gives every reader the same answer. `tests/test_yaml_through_one_door.py` keeps each load
and compose in the package behind this module. `yaml.parse` and `yaml.scan` build no value, so callers may use them
directly.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

import yaml

# The most collections that lie inside each other. The read engine's port has the same limit (`MAX_DEPTH`, yaml.rs).
MAX_NESTING = 64
# The most that aliases may add to the text: each value counts as its characters and `_VALUE` more.
MAX_REPEATED = 256 * 1024
_VALUE = 8
# The longest number. A hash or an identifier that happens to look like a number is much shorter.
MAX_NUMBER = 1024

# A block collection starts at a column that only indentation and other block indicators precede on its line, and one
# column holds at most two open ones: a mapping, and a sequence at the mapping's own column.
_BLOCK_COLUMNS = 12
_DEEP_COLUMN = re.compile(rf"[-?: \t\ufeff]{{{_BLOCK_COLUMNS}}}")
# A bracket opens a sequence or a mapping, and one entry of a flow sequence can be a mapping without a bracket.
_FLOW_BRACKETS = (MAX_NESTING - 2 * _BLOCK_COLUMNS) // 2
# A number longer than the limit fills at least one of the blocks that start at a multiple of this length.
_NUMBER_BLOCK = MAX_NUMBER // 2
_NUMBER_PART = re.compile(rf"[0-9A-Fa-fxo_:.+-]{{{_NUMBER_BLOCK}}}")
_NUMBER_TAGS = ("tag:yaml.org,2002:int", "tag:yaml.org,2002:float")
_RESOLVER = yaml.resolver.Resolver()


class YamlWorkLimit(yaml.YAMLError):
    """The YAML text exceeds a limit on the work required to read it."""

    def __init__(self, cause: str, fix: str | None = None) -> None:
        super().__init__(cause if fix is None else f"{cause}; {fix}")
        self.cause = cause
        self.fix = fix or "simplify its aliases and merged values"


class YamlValueError(yaml.YAMLError, ValueError):
    """A value that its YAML type cannot hold. PyYAML itself raises various errors for one, and they quote the value."""


def load(text: str | bytes, Loader: type) -> Any:
    """`yaml.load`, after `require_bounded`. A text that it cannot read is always a `yaml.YAMLError`."""
    require_bounded(text, Loader)
    return load_own(text, Loader)


def load_own(text: str | bytes, Loader: type) -> Any:
    """`load` for text that Evermatter wrote itself from a value that `load` read. That text can be longer: a
    hexadecimal number is written in decimals, and an empty value as `null`."""
    return _built(yaml.load, text, Loader)  # noqa: S506 - the caller names a safe loader


def _built(build: Callable[[str | bytes, type], Any], text: str | bytes, Loader: type) -> Any:
    try:
        return build(text, Loader)
    except (yaml.YAMLError, RecursionError):
        raise
    except (ValueError, TypeError, AttributeError, LookupError, ArithmeticError):
        pass
    # Outside the handler, so that no traceback prints the refused value, which can be a credential.
    raise YamlValueError("a value does not fit its YAML type, such as an impossible date")


def safe_load(text: str | bytes) -> Any:
    """`yaml.safe_load`, after `require_bounded`."""
    return load(text, yaml.SafeLoader)


def fault(error: Exception) -> str:
    """What to correct in a text that did not load. PyYAML's own message quotes the text, and this one does not."""
    if isinstance(error, (YamlWorkLimit, YamlValueError)):
        return str(error)
    mark = getattr(error, "problem_mark", None)
    return "it is not valid YAML" + (f" (line {mark.line + 1})" if mark is not None else "")


def compose(text: str | bytes, Loader: type = yaml.SafeLoader) -> yaml.Node | None:
    """`yaml.compose`, after `require_bounded`."""
    require_bounded(text, Loader)
    return _built(yaml.compose, text, Loader)


def require_bounded(text: str | bytes, Loader: type = yaml.SafeLoader) -> None:
    """Raise `YamlWorkLimit` for a text past a limit: its nesting, with an alias as deep as what it names, the size
    that its aliases add, or the length of a number."""
    if len(text) <= MAX_NESTING or _surely_bounded(text):
        return
    try:
        # The parsers accept slightly different texts, so the caller's own one answers.
        refusal = _refusal(text, Loader)
    except (yaml.YAMLError, ValueError, OverflowError):
        return  # The load itself says what is wrong, and it reads no further than the parser did.
    if refusal is not None:
        raise refusal


def reads_as_number(value: str) -> bool:
    """Whether YAML reads this plain text as a number."""
    return _RESOLVER.resolve(yaml.ScalarNode, value, (True, False)) in _NUMBER_TAGS


def _surely_bounded(text: str | bytes) -> bool:
    """Whether counts alone prove the text within the limits. They can be higher than the real ones, never lower."""
    if isinstance(text, bytes):
        try:
            text = text.decode("utf-8")
        except UnicodeDecodeError:
            return False
    if "*" in text and "&" in text:
        return False
    # A tag can make a number of a text that is written in parts.
    if len(text) > MAX_NUMBER and ("!" in text or any(
            _NUMBER_PART.match(text, start) for start in range(0, len(text), _NUMBER_BLOCK))):
        return False
    brackets = text.count("[") + text.count("{")
    # Each collection has an indicator of its own.
    if brackets + text.count("-") + text.count("?") + text.count(":") <= MAX_NESTING:
        return True
    # A bracket straight after a quote is text inside that quote, or an error that ends the parse, as in `"[[Page]]"`.
    brackets -= 2 * (text.count('"[[') + text.count("'[["))
    return brackets <= _FLOW_BRACKETS and _DEEP_COLUMN.search(text) is None


def _refusal(text: str | bytes, parser: type) -> YamlWorkLimit | None:
    """The limit that the parser's events, which come one by one, go past."""
    named: dict[str, tuple[int, int]] = {}  # the height and the size of what each anchor names
    # For each open collection its anchor, the height of the highest one closed inside it, and its size so far.
    anchors: list[str | None] = []
    heights: list[int] = []
    sizes: list[int] = []
    repeated = 0
    for event in yaml.parse(text, Loader=parser):
        height = 0
        if isinstance(event, yaml.ScalarEvent):
            size = _VALUE + len(event.value)
            # A plain text reads as a number, and so does a quoted one with the tag `!`: `implicit` covers both.
            if len(event.value) > MAX_NUMBER and (
                event.tag in _NUMBER_TAGS or (event.implicit[0] and reads_as_number(event.value))
            ):
                return YamlWorkLimit(f"YAML holds a number longer than {MAX_NUMBER} characters", "put it in quotes")
            if event.anchor is not None:
                named[event.anchor] = height, size
        elif isinstance(event, yaml.CollectionStartEvent):
            anchors.append(event.anchor)
            heights.append(0)
            sizes.append(_VALUE)
            if len(heights) > MAX_NESTING:
                return _too_deep()
            if event.tag in _NUMBER_TAGS:
                # PyYAML reads the entry `=` of such a mapping as the number, whatever its length.
                return YamlWorkLimit("YAML gives a list or a mapping the type of a number", "write the number itself")
            continue
        elif isinstance(event, yaml.CollectionEndEvent):
            height, size = heights.pop() + 1, sizes.pop()
            anchor = anchors.pop()
            if anchor is not None:
                named[anchor] = height, size
        elif isinstance(event, yaml.AliasEvent):
            if event.anchor in anchors:  # It has no size yet, and each merge of it would double what it holds.
                return YamlWorkLimit("YAML puts a list or a mapping inside itself", "write out the values that are needed")
            height, size = named.get(event.anchor, (0, 0))
            repeated += size
            if repeated > MAX_REPEATED:
                return YamlWorkLimit("YAML aliases repeat too much text", "write out the few values that are needed")
            if len(heights) + height > MAX_NESTING:
                return _too_deep()
        else:
            continue
        if heights:
            sizes[-1] += size
            if height > heights[-1]:
                heights[-1] = height
    return None


def _too_deep() -> YamlWorkLimit:
    return YamlWorkLimit(f"YAML is nested deeper than {MAX_NESTING} levels", "flatten its lists and mappings")

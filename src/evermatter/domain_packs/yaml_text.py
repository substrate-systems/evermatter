"""YAML text of a pack: read it through the loader the vault uses, refuse a value that is shared, and write none.

A YAML anchor and alias make one container appear in many places. A reader that walks or writes the loaded value then expands it
without bound, so the check reads the loaded value, not the text: it holds for any loader and any spelling of the alias.
"""

from __future__ import annotations

import datetime
import math
import re
import unicodedata
from collections.abc import Mapping
from typing import Any

import yaml

from .. import vault
from .errors import PackError

# What a YAML core document holds; a set, a binary value or any other constructed type is not pack text.
_PLAIN_VALUES = (str, int, float, bool, type(None), datetime.date, datetime.datetime)


def expands(text: str, loader: type = yaml.SafeLoader) -> bool:
    """Whether YAML ``text`` uses an anchor, an alias, a merge key or an explicit tag, read from ``loader``'s parser events.

    Each of these makes a loader build more than the text holds, and the merge key does it inside the loader, before any check of
    the loaded value could run. A text that this parser cannot read raises ``yaml.YAMLError``: the caller decides what that means.
    """
    for event in yaml.parse(text, Loader=loader):
        if isinstance(event, yaml.AliasEvent) or getattr(event, "anchor", None) is not None or getattr(event, "tag", None) is not None:
            return True
        # The merge key is the plain scalar `<<`; a quoted one is an ordinary string.
        if isinstance(event, yaml.ScalarEvent) and event.value == "<<" and event.style is None:
            return True
    return False


def refuse_expansion(text: str, *, where: str, code: str, **detail: Any) -> None:
    """Refuse pack YAML that expands, or that either parser cannot read, before any loader builds it.

    Two parsers read pack text: the pure one gates it here and the vault's libyaml loader builds it. They differ on a few inputs,
    so the text must be clean to both. Neither is trusted with what the other refuses.
    """
    require_shallow(text, where=where, code=code, **detail)
    try:
        refused = any(expands(text, loader) for loader in (yaml.SafeLoader, vault.scalar_loader("")))
    except yaml.YAMLError as error:
        raise PackError(code, f"{where} is not YAML that a pack may use ({type(error).__name__}).",
                        f"Write {where} with spaces and plain YAML.", **detail) from error
    if refused:
        raise PackError(code, f"{where} uses a YAML anchor, alias, merge key or tag, which a pack does not allow.",
                        f"Write each value out in {where} instead of reusing it.", **detail)


def refuse_expanding_strings(value: object, *, where: str, code: str, **detail: Any) -> None:
    """Refuse a string value that the page writer would re-parse into something that expands.

    The page writer reads each string value as YAML to choose its quoting, so a quoted string can carry the same bomb. The check
    reads each string with the parser that the writer reads it with.
    """
    stack = [value]
    while stack:
        node = stack.pop()
        if isinstance(node, str):
            require_shallow(node, where=where, code=code, **detail)
            try:
                refused = expands(node, vault.scalar_loader(node))
            except yaml.YAMLError:
                continue  # The writer's own parser fails before it builds anything, and then writes the string quoted.
            if refused:
                raise PackError(code, f"{where} holds a text that uses a YAML anchor, alias, merge key or tag.",
                                f"Write each value out in {where} instead of reusing it.", **detail)
        elif isinstance(node, dict):
            stack.extend(node.values())
        elif isinstance(node, (list, tuple)):
            stack.extend(node)


# Text that no reader of a pack sees: the byte-order mark (one YAML parser skips it at a line start and the other does not) and the
# characters that hide text from a reader or reorder it: Unicode tag characters and bidirectional controls.
_HIDDEN = re.compile("[\ufeff\U000e0000-\U000e007f\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]")
# The readers of pack text cost more than its length on a few shapes: the wiki link scan reads to the end of a line from each `[[`, the
# code-span mask backtracks over a run of backticks, and both YAML parsers recurse once per level of nesting. Each is bounded by shape.
MAX_LINK_OPENINGS_PER_LINE = 10
MAX_BACKTICK_RUN = 32
MAX_FLOW_DEPTH = 32
MAX_BLOCK_INDENT = 64
_BACKTICKS = re.compile(f"`{{{MAX_BACKTICK_RUN + 1},}}")


def require_plain_text(text: str, *, where: str, code: str, **detail: Any) -> None:
    """Refuse pack text that holds hidden characters or a shape that makes a reader cost more than the text's length."""
    hidden = _HIDDEN.search(text)
    if hidden is not None:
        raise PackError(code, f"{where} holds the invisible character U+{ord(hidden.group()):04X}, which the owner cannot see in the preview.",
                        f"Remove it from {where}.", **detail)
    # Lines are cut at "\n" only, because the link scanner's pattern stops at nothing else.
    if "[[" in text and any(line.count("[[") > MAX_LINK_OPENINGS_PER_LINE for line in text.split("\n")):
        raise PackError(code, f"{where} has a line with more than {MAX_LINK_OPENINGS_PER_LINE} link openings.",
                        f"Put the links of {where} on separate lines.", **detail)
    if "`" * (MAX_BACKTICK_RUN + 1) in text and _BACKTICKS.search(text):
        raise PackError(code, f"{where} has a run of more than {MAX_BACKTICK_RUN} backticks.", f"Shorten the run in {where}.", **detail)


def require_shallow(text: str, *, where: str, code: str, **detail: Any) -> None:
    """Refuse YAML text that nests deeper than any real pack does, before a parser recurses over it.

    The count over-reads brackets inside quotes; that costs a rewording, and the bound is linear where the parsers are not.
    """
    depth = deepest = 0
    for character in text:
        if character in "[{":
            depth += 1
            deepest = max(deepest, depth)
        elif character in "]}":
            depth = max(depth - 1, 0)
    indent = max((len(line) - len(line.lstrip(" \t")) for line in text.split("\n") if line.strip()), default=0)
    if deepest > MAX_FLOW_DEPTH or indent > MAX_BLOCK_INDENT:
        raise PackError(code, f"{where} nests deeper than a pack may ({MAX_FLOW_DEPTH} brackets or {MAX_BLOCK_INDENT} spaces of indent).",
                        f"Flatten {where}.", **detail)


def require_tree(value: object, *, where: str, code: str = "PACK_PART_INVALID", **detail: Any) -> None:
    """Refuse a loaded value in which one list or mapping is reached twice, or that holds a type YAML text does not.

    This is the read of the vault's own pages, which the vault wrote and the strict gate is not meant for.
    """
    seen: set[int] = set()
    stack = [value]
    while stack:
        node = stack.pop()
        if isinstance(node, (dict, list)):
            if id(node) in seen:
                raise PackError(code, f"{where} uses a YAML anchor or alias, which a pack does not allow.",
                                f"Write each value out in {where} instead of reusing it.", **detail)
            seen.add(id(node))
            stack.extend(node.values() if isinstance(node, dict) else node)
        elif isinstance(node, float) and not math.isfinite(node):
            raise PackError(code, f"{where} holds a value that is not a finite number ({node}).", f"Write {where} with a finite number.", **detail)
        elif not isinstance(node, _PLAIN_VALUES):
            raise PackError(code, f"{where} holds a {type(node).__name__} value, which YAML text does not hold.",
                            f"Write {where} as plain text, lists and mappings.", **detail)


# A frontmatter key as the page writer writes it, unquoted. The writer emits a top-level key as written, so a key that holds a colon, a
# line break or a space can carry YAML of its own. The shape is a format rule, like a slug; it decides nothing about meaning.
_FIELD_KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_.\-]{0,63}")


def require_writable(value: object, *, where: str, code: str, top_level_keys: bool = False, **detail: Any) -> None:
    """Refuse what the page and manifest writers could not write back as the text that was read.

    Every mapping key is text; a top-level frontmatter key has the writer's field shape; no string holds an invisible format or
    control character, such as a byte-order mark, that one YAML reader skips and another does not.
    """
    stack: list[object] = [value]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            for key, child in node.items():
                if not isinstance(key, str):
                    raise PackError(code, f"{where} has a key that is not text ({key!r}).", f"Write every key in {where} as text.", **detail)
                stack.extend((key, child))
        elif isinstance(node, (list, tuple)):
            stack.extend(node)
        elif isinstance(node, str) and any(
                unicodedata.category(character) == "Cf" or (unicodedata.category(character) == "Cc" and not character.isspace())
                for character in node):
            raise PackError(code, f"{where} holds an invisible control or format character.", f"Remove it from {where}.", **detail)
    if top_level_keys and isinstance(value, dict):
        for key in value:
            # The writer emits the key unquoted, so it must read back as the same text: `123`, `true`, `on` and a date do not.
            if not _FIELD_KEY.fullmatch(key) or list(vault.yaml_safe_load(f"{key}: 1")) != [key]:
                raise PackError(code, f"{where} has the key {key!r}, which is not a field name.",
                                "Use a name that starts with a letter, and letters, digits, underscores, dots and hyphens, at most 64 characters.", **detail)


def load(text: str, *, where: str, code: str, **detail: Any) -> Any:
    """Load pack YAML: gate its events, load it with the vault's loader, and check what came out."""
    refuse_expansion(text, where=where, code=code, **detail)
    loaded = vault.yaml_safe_load(text)
    require_tree(loaded, where=where, code=code, **detail)
    require_writable(loaded, where=where, code=code, **detail)
    refuse_expanding_strings(loaded, where=where, code=code, **detail)
    return loaded


def frontmatter(text: str, *, strict: bool = False, where: str = "a page", pack: bool = False,
                **detail: Any) -> tuple[dict[str, Any], str, str | None]:
    """``vault.parse_frontmatter`` with the checks. ``pack`` text is gated by its events first; a vault page is checked as loaded."""
    if pack:
        fenced = vault._FM_PATTERN.match(text)  # noqa: SLF001 - the one frontmatter fence, so the gate and the loader read the same block
        if fenced is not None:
            refuse_expansion(fenced.group(1), where=where, code="PACK_PART_INVALID", **detail)
    front, body, block = vault.parse_frontmatter(text, strict=strict)
    require_tree(front, where=where, **detail)
    if pack:
        require_writable(front, where=where, code="PACK_PART_INVALID", top_level_keys=True, **detail)
        refuse_expanding_strings(front, where=where, code="PACK_PART_INVALID", **detail)
    return front, body, block


class _PlainDumper(yaml.SafeDumper):
    """Writes a value that appears twice as two copies; the default writes an anchor that a pack refuses to read back."""

    def ignore_aliases(self, data: object) -> bool:
        return True


def dump(value: Mapping[str, Any]) -> str:
    return yaml.dump(dict(value), Dumper=_PlainDumper, sort_keys=False, allow_unicode=True, default_flow_style=False)

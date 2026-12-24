"""Cut marked stretches out of one Markdown text and leave every other byte as it was."""

from __future__ import annotations

import re
from collections.abc import Sequence

from .. import memory_refs, vault
from .marks import Cut, RemovalRefused, spans
from .wordings import REMOVED, Wordings

#: A list item, quote or heading of which only its marker is left.
_BARE_MARKER = re.compile(r"[ \t]*(?:>[ \t]*)*(?:(?:[-*+]|\d+[.)])(?:[ \t]+\[[ xX]\])?|#{1,6})?[ \t]*(?:\^[\w-]+)?[ \t]*")
_HEADING = re.compile(r"^(#[ \t]+)(.+?)([ \t]*)$", re.MULTILINE)


def cut(text: str, marks: Sequence[Cut]) -> str:
    """``text`` without the marked stretches, and without a list item or heading that they emptied."""
    result = text
    for start, end in reversed(spans(text, marks)):
        result = without(result, start, end)
    require_same_page(text, result)
    return result


def without(text: str, start: int, end: int) -> str:
    """``text`` without one stretch, the space that only it needed, and a list item or heading that it emptied."""
    line_start = text.rfind("\n", 0, start) + 1
    line_end = text.find("\n", end)
    line_end = len(text) if line_end < 0 else line_end
    head, tail = text[line_start:start], text[end:line_end]
    if _BARE_MARKER.fullmatch((head + tail).rstrip("\r")):
        # The lines are empty now. An indented child would hang on nothing, so its parent's marker stays.
        after = min(line_end + 1, len(text))
        if not _has_children(text, line_start, after):
            return _join(text, line_start, after)
    if (not head or head[-1].isspace()) and tail[:1] in (" ", "\t"):
        # The space that parted the sentence from the next one goes with it; an indent stays.
        end += 1
    elif not tail.rstrip("\r") and head.strip() and head[-1:] in (" ", "\t"):
        start = line_start + len(head.rstrip(" \t"))
    return text[:start] + text[end:]


def _has_children(text: str, start: int, after: int) -> bool:
    line = text[start:after]
    indent = len(line) - len(line.lstrip(" \t"))
    following = text[after:].split("\n", 1)[0]
    if not following.strip() or not line.strip():
        return False
    return len(following) - len(following.lstrip(" \t")) > indent


def _join(text: str, start: int, after: int) -> str:
    """Close the gap of a removed line: of the blank lines around it, one side stays."""
    head, tail = text[:start], text[after:]
    if head.endswith(("\n\n", "\r\n\r\n")) and tail.startswith(("\n", "\r\n")):
        tail = tail[1:] if tail.startswith("\n") else tail[2:]
    return head + tail


def require_same_page(before: str, after: str) -> None:
    """A cut may empty a page, but it may not break its front matter or change which page it is."""
    try:
        was = vault.parse_frontmatter(before, strict=True)[0]
    except ValueError:
        return  # A text whose front matter did not parse before is cut as plain text.
    try:
        now = vault.parse_frontmatter(after, strict=True)[0]
    except ValueError:
        now = None
    if (
        now is None or bool(was) != bool(now)
        or memory_refs.identity_from_markdown(before) != memory_refs.identity_from_markdown(after)
    ):
        raise RemovalRefused(
            "REMOVAL_FRONTMATTER", "a mark would break the front matter of its page",
            "Mark only the value that holds the words, or mark the page to go whole.",
        )


def retitle(text: str, wordings: Wordings) -> str:
    """``text`` with the words out of its title and its first heading; every other byte stays."""
    fields, _body, _raw = _fields(text)
    title = fields.get("title")
    if isinstance(title, str) and wordings.stand_in(title):
        from ..record_formats import splice_markdown_frontmatter

        text = splice_markdown_frontmatter(text, {"title": name_without(title, wordings)})
    body_at = _body_start(text)
    heading = _HEADING.search(text, body_at)
    if heading is not None and wordings.stand_in(heading.group(2)):
        text = text[: heading.start(2)] + name_without(heading.group(2), wordings) + text[heading.end(2) :]
    return text


def name_without(name: str, wordings: Wordings, *, inside: bool = False) -> str:
    """A title or file stem without the words, and the fixed words where no letter is left."""
    left = wordings.without(name, inside=inside)
    if any(char.isalpha() for char in left):
        return left
    fixed = REMOVED if " " in name or "-" not in name else REMOVED.replace(" ", "-")
    if not left:
        return fixed
    return f"{left}{'-' if '-' in left or '-' in fixed else ' '}{fixed}"


def _fields(text: str) -> tuple[dict, str, str]:
    try:
        return vault.parse_frontmatter(text, strict=True)
    except ValueError:
        return {}, text, ""


def _body_start(text: str) -> int:
    matched = vault._FM_PATTERN.match(text)  # noqa: SLF001 - the vault's one front matter grammar
    return matched.start(2) if matched else 0

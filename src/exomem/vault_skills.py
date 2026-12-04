"""What an Agent Skill is in the vault, in one place.

The context catalogue, task-method projection, page reads and the session block
(`skills_context`) all recognise a skill here, by the published Agent Skills format alone.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping, Sequence
from typing import Any, NamedTuple

from . import vault

# The skill page's file name and frontmatter keys are fixed by the published Agent Skills format.
SKILL_FILE = "SKILL.md"

# The two kinds of item the catalogue lists and of method the task context projects: a skill page, and a Records
# collection's manifest. The spec fixes this closed pair; an item names the one it is.
KIND_SKILL = "skill"
KIND_COLLECTION = "collection"

# The published Agent Skills format limits a description to 1,024 characters; the catalogue keeps that much of it,
# and a skill's catalogue summary is that whole description.
DESCRIPTION_MAX_CHARS = 1024
# A client lists tens of native skills; these bounds keep a hostile or broken request cheap.
NATIVE_SKILLS_MAX = 200
NATIVE_SKILL_NAME_MAX_CHARS = 128

# A sentence ends at terminal punctuation before whitespace: a format rule, not a reading of the words.
_SENTENCE_END = re.compile(r"(?<=[.!?])\s")


class Skill(NamedTuple):
    name: str
    description: str


def enabled() -> bool:
    return os.environ.get("EXOMEM_ACTIVATION_SKILLS", "on").strip().casefold() != "off"


#: What a write's receipt says when it leaves a `SKILL.md` page without the fields that make it a skill, whether the
#: write edits a skill or creates a page that never was one.
NOT_A_SKILL = (
    "This page is not a skill: a skill needs a name and a description in its frontmatter, both text, "
    "so no turn offers it."
)


def is_skill_file(rel_path: str) -> bool:
    """Whether a page could be a skill: named `SKILL.md`, anywhere in managed knowledge except Sources and Evidence.

    Captured text in Sources and Evidence is not an instruction, so a `SKILL.md` there is no skill page at all.
    """
    return rel_path.rpartition("/")[2] == SKILL_FILE and vault.in_append_only_tree(rel_path) is None


def recognise(rel_path: str, frontmatter: Mapping[str, Any] | None) -> Skill | None:
    """The skill a page is, or None.

    A skill is a skill file (`is_skill_file`) whose frontmatter has a non-empty string `name` and `description`.
    """
    if not is_skill_file(rel_path):
        return None
    if not isinstance(frontmatter, Mapping):
        return None
    name, description = frontmatter.get("name"), frontmatter.get("description")
    if not isinstance(name, str) or not isinstance(description, str):
        return None
    from .governance import egress  # deferred: the guard's package loads the context catalogue

    # A name is served as one line without wikilinks, so whether a linked page exists changes no byte of it.
    name, description = " ".join(egress.without_wikilinks(name).split()), description.strip()
    return Skill(name, description) if name and description else None


#: The published Agent Skills limit on a skill's name, which a client that lists skills over MCP enforces.
NAME_MAX_CHARS = 64


def name_fits_format(name: str) -> bool:
    """Whether `name` meets the Agent Skills name format a client enforces when it lists a skill.

    The format is 1 to 64 characters of lowercase ASCII letters and digits, in parts that single hyphens join: no
    leading, trailing or doubled hyphen. It is a published format, so this checks shape and never meaning. A name
    outside it is still a skill for the catalogue and `read_page`; only a client that lists skills refuses it.
    """
    if not 0 < len(name) <= NAME_MAX_CHARS:
        return False
    return all(part and part.isascii() and part.isalnum() and part == part.lower() for part in name.split("-"))


def names_skill_file(target: str) -> bool:
    """Whether a path or link target ends in the Agent Skills file name, with or without `.md`.

    `SKILL` is the file name that the Agent Skills format fixes, so this tests a format token, not meaning.
    """
    return target.rpartition("/")[2].removesuffix(".md") == SKILL_FILE.removesuffix(".md")


def linked_pages(body: str) -> list[str]:
    """The distinct pages a skill's body links by wiki link, in order, without anchors or aliases."""
    pages: dict[str, None] = {}
    for match in vault.find_body_wikilinks(body):
        page, _anchor = vault.split_wikilink_target(match.group(1))
        if page:
            pages.setdefault(page)
    return list(pages)


def switched_off(lifecycle_class: str | None) -> bool:
    """Whether a skill's status class switches it off: a class the status registry declares, other than `live`.

    A skill with no status, or whose class cannot be read (None), stays live. This branches on the class the
    registry declares and never on a status key, so a vault's own statuses switch a skill off by their class.
    """
    return lifecycle_class is not None and lifecycle_class != "live"


def summary(description: str, limit: int) -> str:
    """The description's first sentence, cut at a whole word to `limit` characters and marked when cut."""
    text = _SENTENCE_END.split(" ".join(description.split()), maxsplit=1)[0]
    if len(text) <= limit:
        return text
    room = limit - 1  # the cut marker takes one character
    cut = text.rfind(" ", 0, room + 1)
    return text[: cut if cut > 0 else room].rstrip() + "…"


def bounded_native_names(names: object) -> frozenset[str]:
    """The skill names a caller says it loads natively: strings only, within the request bounds, the rest ignored."""
    if not isinstance(names, (list, tuple)):
        return frozenset()
    kept = (name.strip() for name in names[:NATIVE_SKILLS_MAX] if isinstance(name, str))
    return frozenset(name for name in kept if name and len(name) <= NATIVE_SKILL_NAME_MAX_CHARS)


def task_lead_label(item: Mapping[str, Any]) -> str:
    """Label a task lead for packet budgeting and the standalone hook.

    A skill lead names the skill and, when the lead carries it, the description that says when it fits.
    """
    if item.get("kind") == KIND_SKILL:
        # Quote the authored name and description so neither can introduce a new instruction line.
        name = json.dumps(str(item.get("name", "")), ensure_ascii=False)
        description = " ".join(str(item.get("description") or "").split())
        if description:
            return f"{KIND_SKILL} {name} (described as {json.dumps(description, ensure_ascii=False)})"
        return f"{KIND_SKILL} {name}"
    return item.get("title", "")


def item_line(item: Mapping[str, Any]) -> str:
    """One catalogue item as the start-of-turn hook writes it, which is also how the block's bound counts it.

    The kind leads the line, so a reader tells a skill from a collection; an item with no kind is a skill.
    """
    kind = KIND_COLLECTION if item.get("kind") == KIND_COLLECTION else KIND_SKILL
    text = f"- {kind} {item['name']}: {item['summary']}" if item.get("summary") else f"- {kind} {item['name']}"
    return f"{text} [{item['ref']}]"


#: How the names line labels each kind, once per group; a closed pair matching KIND_SKILL and KIND_COLLECTION.
NAMES_GROUPS = ((KIND_SKILL, "skills"), (KIND_COLLECTION, "collections"))


def names_text(names: Mapping[str, Sequence[str]]) -> str:
    """The named items as the start-of-turn hook writes them, which is also how `skills_names_max_chars` counts them.

    `names` maps a kind to its names, as the block carries them. Each kind is written once before its names
    (`skills: a; b. collections: X; Y.`), so a long catalogue does not pay for the kind on every name. A
    standalone hook cannot import this, so a parity test keeps the two in step.
    """
    groups = []
    for kind, label in NAMES_GROUPS:
        members = [" ".join(str(name).split()) for name in names.get(kind) or () if str(name).strip()]
        if members:
            groups.append(f"{label}: " + "; ".join(members) + ".")
    return " ".join(groups)


def chars(block: Mapping[str, Any]) -> int:
    lines = [item_line(item) for item in block.get("items", ())]
    return len("\n".join(lines)) + (1 if lines else 0)

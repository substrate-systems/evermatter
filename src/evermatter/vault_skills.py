"""What an Agent Skill is in the vault, in one place.

The context catalogue, task-method projection, page reads and the session block
(`skills_context`) all recognise a skill here, by the published Agent Skills format alone.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, NamedTuple

from . import lifecycle_statuses, vault

# The skill page's file name and frontmatter keys are fixed by the published Agent Skills format.
SKILL_FILE = "SKILL.md"

# The two kinds of item the catalogue lists and of method the task context projects: a skill page, and a Records
# collection's manifest. The spec fixes this closed pair; an item names the one it is.
KIND_SKILL = "skill"
KIND_COLLECTION = "collection"

# The published Agent Skills format limits a description to 1,024 characters; the catalogue keeps that much of it,
# so the vault's summary bound (`budgets.skill_summary_max_chars`, at most 1,000) never meets the stored text first.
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
    return os.environ.get("EVERMATTER_ACTIVATION_SKILLS", "on").strip().casefold() != "off"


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


def implied_type(rel_path: str | None, frontmatter: Mapping[str, Any] | None) -> str | None:
    """The note type a skill page that declares no `type` counts as when a type filter reads it; None otherwise.

    A skill follows the Agent Skills format, whose frontmatter has no `type`, so without this a search for the
    skill note type would miss every skill saved as a `SKILL.md` page. The key comes from the note-type registry
    (`note_types.agent_skill`); a page that declares a type keeps it.
    """
    if rel_path is None or not isinstance(frontmatter, Mapping) or frontmatter.get(vault.TYPE_FIELD):
        return None
    if recognise(rel_path, frontmatter) is None:
        return None
    from . import note_types

    skill_type = next(iter(note_types.shipped(note_types.agent_skill)), None)
    return skill_type.key if skill_type is not None else None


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


# How a skill may be invoked, read from the keys Claude Code's skills use, so one page behaves alike in every client.
# The key names are fixed by that published format, not a vocabulary of this vault.
DISABLE_MODEL_INVOCATION = "disable-model-invocation"
USER_INVOCABLE = "user-invocable"
WHEN_TO_USE = "when_to_use"

#: The closed set of invocation modes. `default` is offered everywhere; `explicit-only` only when the person names it;
#: `agent-only` to the model and not in a client's command list; `disabled` nowhere until the person switches it on.
MODE_DEFAULT = "default"
MODE_EXPLICIT_ONLY = "explicit-only"
MODE_AGENT_ONLY = "agent-only"
MODE_DISABLED = "disabled"
MODES = (MODE_DEFAULT, MODE_EXPLICIT_ONLY, MODE_AGENT_ONLY, MODE_DISABLED)


def keys_mode(frontmatter: Mapping[str, Any] | None) -> str:
    """The mode a skill page's invocation keys set, before its status: only a real boolean counts.

    A value of another type is refused on every governed write (`policy_refusal`), so a page reaches here with one
    only by an edit outside Evermatter; it then reads as the default, as a client reads a key it cannot parse.
    """
    if not isinstance(frontmatter, Mapping):
        return MODE_DEFAULT
    model_off = frontmatter.get(DISABLE_MODEL_INVOCATION) is True
    user_off = frontmatter.get(USER_INVOCABLE) is False
    if model_off and user_off:
        return MODE_DISABLED
    return MODE_EXPLICIT_ONLY if model_off else MODE_AGENT_ONLY if user_off else MODE_DEFAULT


def mode(stored_keys_mode: str | None, lifecycle_class: str | None) -> str:
    """A skill's invocation mode: disabled when its status class switches it off, else what its keys set."""
    if switched_off(lifecycle_class):
        return MODE_DISABLED
    return stored_keys_mode if stored_keys_mode in MODES else MODE_DEFAULT


def offered_to_model(skill_mode: str) -> bool:
    """Whether Evermatter offers the skill on its own: the recall listing, method selection and the hook."""
    return skill_mode in (MODE_DEFAULT, MODE_AGENT_ONLY)


def served_to_client(skill_mode: str) -> bool:
    """Whether the MCP skills extension lists the skill, so a client with native skills enforces its keys itself."""
    return skill_mode != MODE_DISABLED


def when_to_use(frontmatter: Mapping[str, Any] | None) -> str:
    """The skill's `when_to_use` text on one line, or empty when it has none or it is not text."""
    value = frontmatter.get(WHEN_TO_USE) if isinstance(frontmatter, Mapping) else None
    if not isinstance(value, str):
        return ""
    from .governance import egress  # deferred: the guard's package loads the context catalogue

    # Served as one line without wikilinks, as a name is, so a linked page changes no byte of it.
    return " ".join(egress.without_wikilinks(value).split())


#: Each invocation key's type, as the published format declares it, and the value that fixes a wrong one.
_POLICY_TYPES: tuple[tuple[str, type, str], ...] = (
    (DISABLE_MODEL_INVOCATION, bool, f"`{DISABLE_MODEL_INVOCATION}: true` keeps the skill out of every automatic offer"),
    (USER_INVOCABLE, bool, f"`{USER_INVOCABLE}: false` hides it from the person's command list"),
    (WHEN_TO_USE, str, f"`{WHEN_TO_USE}` is one line of text that says when the skill applies"),
)


def policy_refusal(after: Mapping[str, Any] | None, before: Mapping[str, Any] | None = None) -> str | None:
    """Why a write to a skill page is refused for an invocation key of the wrong type, naming the fix; None when fine.

    Only a key whose value the write sets or changes is checked, so a page that already holds a wrong value elsewhere
    can still be edited.
    """
    if not isinstance(after, Mapping):
        return None
    before = before if isinstance(before, Mapping) else {}
    problems = []
    for key, kind, fix in _POLICY_TYPES:
        if key not in after or (key in before and before[key] == after[key]):
            continue
        value = after[key]
        if isinstance(value, kind) and not (kind is str and not value.strip()):
            continue
        given = "nothing" if value is None else f"{type(value).__name__} {json.dumps(value, default=str)}"
        expected = "true or false" if kind is bool else "non-empty text"
        problems.append(f"`{key}` must be {expected}, not {given}: {fix}")
    if not problems:
        return None
    return "This skill's invocation keys are not valid. " + "; ".join(problems) + ". Fix the value and write again."


def in_skill_folder(root: Path, rel_path: str) -> bool:
    """Whether a Markdown file other than a skill page sits in a skill's folder: some folder above it holds `SKILL.md`.

    A skill's folder holds its references at any depth (`skill_files`), so every ancestor is checked, up to the
    vault root. Sources and Evidence hold captured text, never a skill's file.
    """
    if not rel_path.endswith(".md") or names_skill_file(rel_path) or vault.in_append_only_tree(rel_path) is not None:
        return False
    parts = rel_path.split("/")[:-1]
    return any((root.joinpath(*parts[:depth]) / SKILL_FILE).is_file() for depth in range(len(parts), 0, -1))


def tracked_page(root: Path, rel_path: str, frontmatter: Mapping[str, Any] | None) -> bool:
    """Whether a page is a skill's own Markdown, which carries a stable id so its history and revert work."""
    return recognise(rel_path, frontmatter) is not None or in_skill_folder(root, rel_path)


def with_frontmatter(markdown: str) -> str:
    """The Markdown with an empty frontmatter block when it has none, so a skill's reference can carry its id.

    A reference file is often plain Markdown; the id needs a block to live in, and an empty one adds nothing else.
    """
    if vault.parse_frontmatter(markdown)[2] is not None:
        return markdown
    return "---\n---\n" + markdown


#: The Agent Skills format's two required keys. A refused write that carries both is a skill attempt.
FORMAT_KEYS = frozenset({"name", "description"})


def skill_attempt(fields: Sequence[str], note_type: str | None = None) -> bool:
    """Whether a refused write looks like an attempt to save a skill: it sends both of the format's own keys as fields,
    or one of them under a note type that saves skills.

    The keys are a structured fact of the call, never a reading of its text. One key alone is not enough:
    `description` is a common slip for a note's summary, and the skill route would steer that note into a skill
    that agents follow on their own.
    """
    from . import note_types

    declared = any(spec.key == note_type for spec in note_types.shipped(note_types.agent_skill))
    return FORMAT_KEYS.issubset(fields) or (declared and not FORMAT_KEYS.isdisjoint(fields))


def create_route(tool_shape: str | None = None) -> str:
    """The sentence a refusal of a skill attempt carries: the calls that save a skill, spelled for the serving surface.

    A refusal raised before a surface is bound (the public tools' own argument check) names its `tool_shape`. The note type that saves skills, and its folder, come from the note-type registry (`note_types.agent_skill`);
    with no such type there is no route to name.
    """
    from . import capabilities, note_types, operation_entries
    from .kbdir import managed_join

    def spelled(command: str, arguments: dict) -> str:
        if tool_shape is None:
            return capabilities.active_call_text(command, arguments)
        return operation_entries.format_call(*operation_entries.spell_call(command, arguments, tool_shape))

    skill_type = next(iter(note_types.shipped(note_types.agent_skill)), None)
    if skill_type is None:
        return ""
    typed = spelled("remember", {
        "note_type": skill_type.key, "title": "<name>", "content": "<the steps to follow>",
        "summary": "<what it does and when to use it>",
    })
    page = spelled("manage_memory_file", {
        "operation": "create",
        "path": managed_join(f"{skill_type.skill_folder}/<name>/SKILL.md"),
        "frontmatter": {"name": "<name>", "description": "<what it does and when to use it>"},
        "content": "<the steps to follow>",
    })
    return f"To save a skill, call {typed}, or write its SKILL.md page: {page}."


def switched_off(lifecycle_class: str | None) -> bool:
    """Whether a skill's status class switches it off: a class the status registry declares, other than `live`.

    A skill with no status, or whose class cannot be read (None), stays live. This branches on the class the
    registry declares and never on a status key, so a vault's own statuses switch a skill off by their class.
    """
    return lifecycle_class is not None and lifecycle_class != "live"


#: The status a skill page's frontmatter carries; the page lifecycle protocol fixes the field name.
STATUS = "status"


def status_labels() -> tuple[str, str]:
    """The registered status labels that switch a skill on and off: the shipped labels of the `live` and `retired` classes.

    The shipped statuses cannot be changed or removed by a vault, so both labels are registered in every vault.
    """
    return lifecycle_statuses.pack_status_for_class("live"), lifecycle_statuses.pack_status_for_class("retired")


def status_refusal(
    basis: lifecycle_statuses.Basis, path: str, after: Mapping[str, Any] | None, before: Mapping[str, Any] | None = None,
) -> str | None:
    """Why a write that sets a skill page's `status` to a label the status registry does not know is refused; None when fine.

    This prevents a silent no-op switch-off: an unknown label classifies as live, so a skill set to it stays offered
    while the agent reports it disabled. The cost when it fires wrongly: an owner who uses a status label of their own
    must register it before writing it on a skill. Only a status the write sets or changes is checked, and a label the
    caller cannot classify (an overlay it may not read, an unavailable registry) is left to the readers' own rule.
    """
    if not isinstance(after, Mapping) or recognise(path, after) is None:
        return None
    value = after.get(STATUS)
    before = before if isinstance(before, Mapping) else {}
    if STATUS not in after or (STATUS in before and before[STATUS] == value):
        return None
    # A list, number or boolean is no status label: readers classify it live, so it would switch nothing off.
    # A null status clears the field and leaves the skill on, as the person sees.
    label = value is None or isinstance(value, str)
    if label and not basis.classify(value, path=path, frontmatter=after).unregistered:
        return None
    on, off = status_labels()
    return (
        f"`{STATUS}: {json.dumps(value, default=str)}` is not a registered status, so it would leave this skill switched on. "
        f"Set `{STATUS}: {off}` to switch the skill off, or `{STATUS}: {on}` to switch it on; "
        "to use a label of your own, register it as a status first."
    )


def summary(description: str, limit: int) -> str:
    """The description's first sentence, cut at a whole word to `limit` characters and marked when cut."""
    return clip(_SENTENCE_END.split(" ".join(description.split()), maxsplit=1)[0], limit)


def clip(text: str, limit: int) -> str:
    """`text` cut at a whole word to `limit` characters and marked when cut."""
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


def task_lead_label(item: Mapping[str, Any], *, title: str | None = None) -> str:
    """Label a task lead for packet budgeting and the standalone hook."""
    if title is None and item.get("kind") == KIND_SKILL:
        # Quote the authored name so it cannot introduce a new instruction line.
        name = json.dumps(str(item.get("name", "")), ensure_ascii=False)
        title = f"{KIND_SKILL} {name}"
    if title is None:
        title = item.get("title", "")
    if item.get("history") is not True:
        return title
    status = item.get("status") or "history"
    successor = item.get("successor")
    if isinstance(successor, dict) and successor.get("title") and successor.get("ref"):
        name = json.dumps(str(successor["title"]), ensure_ascii=False)
        handle = " ".join(str(successor["ref"]).split())
        return f"{title} ({status}; successor {name} [{handle}])"
    return f"{title} ({status})"


def item_line(item: Mapping[str, Any]) -> str:
    """One catalogue item as the start-of-turn hook writes it, which is also how the block's bound counts it.

    The kind leads the line, so a reader tells a skill from a collection; an item with no kind is a skill. A skill's
    `when` (its `when_to_use`) follows the summary, so the listing's bound counts it.
    """
    kind = KIND_COLLECTION if item.get("kind") == KIND_COLLECTION else KIND_SKILL
    text = f"- {kind} {item['name']}: {item['summary']}" if item.get("summary") else f"- {kind} {item['name']}"
    if item.get("when"):
        text = f"{text} (when: {item['when']})"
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

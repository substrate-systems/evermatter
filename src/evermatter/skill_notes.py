"""The typed writer's path for a note type that saves skills (`note_types.agent_skill`).

Such a page is an Agent Skills page, `<skill_folder>/<name>/SKILL.md`, and never a compiled note: its body is the
steps as written, and its frontmatter holds the format's `name` and `description`. It is written through the same
file writer as a `files.create` call, so it gets the id, the invocation-key check and the review that call gets.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from . import capabilities, create_file, note_types, vault, vault_skills
from .kbdir import managed_join

#: The leaf operation the write terminal reads to state this reply's own sentence.
OPERATION = "create_skill"

#: The `op_note` arguments a skill takes. The rest shape a compiled note (projects, sources, a type's own fields), so
#: a skill refuses them instead of dropping them unseen, but for the labels of `_LEFT_OUT`.
_TAKEN = frozenset({  # nosemgrep: ep-word-set -- op_note's own parameter names that this writer implements.
    "note_type", "title", "content", "slug", "summary", "validate_only", "draft_id", "draft_hash", "draft_token",
    "relation_disposition", "relation_review_hash", "relation_review_reason",
})

#: Labels that callers put on every note. The skill format has no place for them and the skill loses nothing without
#: them, so the save goes through and its reply says that they were not kept.
_LEFT_OUT = ("tags", "topics")  # nosemgrep: ep-word-set -- op_note's own parameter names that this writer leaves out.


def refusal(arguments: Mapping[str, Any]) -> create_file.CreateFileError | None:
    """The refusal this writer gives `op_note`'s arguments before it writes, or None.

    The busy check before a save is queued calls this too, so a skill the commit would refuse is refused at once.
    """
    needs_summary = not " ".join(str(arguments.get("summary") or "").split())
    stray = sorted(name for name in arguments if name not in _TAKEN and name not in _LEFT_OUT and _sent(arguments, name))
    # Both faults in one refusal: a caller that fixes one must not meet the other on its next try.
    told = []
    if needs_summary:
        told.append(
            "A skill needs its description, and none was sent: put what it does and when to use it, in one or two "
            "sentences, in `summary` (on create_note, `fields.summary`).")
    if stray:
        told.append(
            f"A skill takes a title, content and a summary (its description), so remove what does not apply to it: "
            f"{', '.join(stray)}.")
    if told:
        return create_file.CreateFileError(
            "INVALID_NOTE", " ".join([*told, "Then save again."]), ["summary"] if needs_summary else [])
    name = _name(arguments)
    if not vault_skills.name_fits_format(name):
        return create_file.CreateFileError(
            "INVALID_NOTE",
            f"The skill name {name!r} is not lowercase letters and digits joined by single hyphens, "
            f"at most {vault_skills.NAME_MAX_CHARS} characters. Give a title in that form.",
            ["title"],
        )
    return None


def _sent(arguments: Mapping[str, Any], name: str) -> bool:
    """Whether the caller sent a value: an empty list or text is the wire's way of sending nothing."""
    value = arguments.get(name)
    return value is not None and value is not False and value not in ([], "")


def _left_out_warnings(arguments: Mapping[str, Any]) -> list[str]:
    """The one warning a saved skill's reply carries for the labels it has no place for."""
    sent = [name for name in _LEFT_OUT if _sent(arguments, name)]
    return [f"A skill has no {' or '.join(sent)}, so these were not kept; its description says when to use it."] if sent else []


def _name(arguments: Mapping[str, Any]) -> str:
    return arguments.get("slug") or vault.slugify_title(str(arguments.get("title") or ""))


def create(vault_root: Path, definition: note_types.NoteType, arguments: Mapping[str, Any]) -> dict[str, Any]:
    """Save one skill from `op_note`'s arguments; a preview returns the file writer's creation draft.

    Raises `create_file.CreateFileError` with the fix for a call this writer cannot save.
    """
    if (refused := refusal(arguments)) is not None:
        raise refused
    description = " ".join(str(arguments.get("summary") or "").split())
    name = _name(arguments)
    folder = managed_join(f"{definition.skill_folder}/{name}")
    result = create_file.create_file(
        vault_root,
        path=f"{folder}/{vault_skills.SKILL_FILE}",
        content=str(arguments.get("content") or ""),
        frontmatter={"name": name, "description": description},
        validate_only=bool(arguments.get("validate_only")),
        **{key: arguments.get(key) for key in (
            "draft_id", "draft_hash", "draft_token", "relation_disposition", "relation_review_hash",
            "relation_review_reason",
        )},
    )
    if not isinstance(result, create_file.CreateFileResult):
        return result.as_dict()
    result.warnings.extend(_left_out_warnings(arguments))
    reference = capabilities.active_call_text("manage_memory_file", {
        "operation": "create", "path": f"{folder}/references/<file>.md", "content": "<the reference text>",
    })
    return {
        **result.as_dict(),
        "operation": OPERATION,
        "outcome": (
            # No page path here: the public surface renders a path as the page's title, and every skill's is SKILL.
            f"Created the skill {name}; assistants connected to this memory are offered it "
            f"when a task fits its description. To add a reference file to it, call {reference}"
        ),
    }

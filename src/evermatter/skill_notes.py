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
#: a skill refuses them instead of dropping them unseen.
_TAKEN = frozenset({  # nosemgrep: ep-word-set -- op_note's own parameter names that this writer implements.
    "note_type", "title", "content", "slug", "summary", "validate_only", "draft_id", "draft_hash", "draft_token",
    "relation_disposition", "relation_review_hash", "relation_review_reason",
})


def refusal(arguments: Mapping[str, Any]) -> create_file.CreateFileError | None:
    """The refusal this writer gives `op_note`'s arguments before it writes, or None.

    The busy check before a save is queued calls this too, so a skill the commit would refuse is refused at once.
    """
    if not " ".join(str(arguments.get("summary") or "").split()):
        return create_file.CreateFileError(
            "INVALID_NOTE",
            "A skill needs its description, and none was sent: put what it does and when to use it, in one or two "
            "sentences, in `summary` (on create_note, `fields.summary`) and save again.",
            ["summary"],
        )
    # An empty list or text is the wire's way of sending nothing (an honest empty `sources`), so only a value counts.
    stray = sorted(
        name for name, value in arguments.items()
        if name not in _TAKEN and value is not None and value is not False and value not in ([], "")
    )
    if stray:
        return create_file.CreateFileError(
            "INVALID_NOTE",
            f"A skill takes a title, content and a summary (its description); {', '.join(stray)} "
            "does not apply to it. Remove them and save again.",
            stray,
        )
    name = _name(arguments)
    if not vault_skills.name_fits_format(name):
        return create_file.CreateFileError(
            "INVALID_NOTE",
            f"The skill name {name!r} is not lowercase letters and digits joined by single hyphens, "
            f"at most {vault_skills.NAME_MAX_CHARS} characters. Give a title in that form.",
            ["title"],
        )
    return None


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

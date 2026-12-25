"""State the values that a new note of each type takes in its header, as `src/note/typed.rs` reads them.

Each field's kind and spelling is what Python's own line for it shows, so no list of the fields stands here.
"""

from __future__ import annotations

import contextlib
import inspect
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import (
    commands,
    note,
    note_types,
    semantic_labels,
    semantic_language_registry,
    vault,
    vocabulary_resolution,
)
from .vocabulary import registry


def topics(vault_root: Path) -> list[str]:
    """The keys that a note may name as a topic without a change of a registry or a word to the caller."""
    try:
        taxonomy, _guard, _snapshot = vocabulary_resolution._strict_taxonomy(vault_root)
    except (vocabulary_resolution.VocabularyResolutionError, registry.RegistryError):
        return []  # Python words that refusal
    return sorted(key for key in taxonomy.domains
                  if vocabulary_resolution.resolve_topics(taxonomy, [key]).resolved == (key,))


def domains(vault_root: Path) -> dict[str, Any] | None:
    """The folder of each domain that a call names by its key, and what the registry held then.

    None where Python words why it files no page by a domain. A folder that is there decides the spelling. A domain that
    two folders would do for is left out: Python chooses by what they hold (`vocabulary_resolution.resolve_notes_domain`),
    and the marks of this state only know their names (`save_state._new`).
    """
    try:
        taxonomy, _guard, snapshot = vocabulary_resolution._strict_taxonomy(vault_root)
        parent = vocabulary_resolution._experiments_parent(vault_root)
        below = parent.relative_to(vault_root).as_posix()
        vault.DirectoryCensusGuard.capture(vault_root, below, max_entries=vocabulary_resolution.MAX_PARENT_ENTRIES)
    except (vocabulary_resolution.VocabularyResolutionError, registry.RegistryError, vault.PathGuardError):
        return None
    there = {*vocabulary_resolution._stored_folders(vault_root, below, list), *vocabulary_resolution._disk_folders(parent)}
    places = {}
    for key, known in taxonomy.domains.items():
        if sum(vocabulary_resolution._names_domain(name, key, known.path_label, known.aliases) for name in there) < 2:
            with contextlib.suppress(vocabulary_resolution.VocabularyResolutionError):
                places[key] = vocabulary_resolution._projection_folder(vault_root, taxonomy, key, parent)
    return {"snapshot": snapshot, "places": places}


def _spelling(line: Callable[[Any], str | None], name: str) -> str:
    """How the line of a field holds its value: as it stands, in quotes without an escape, or as YAML wants it."""
    if line("a") == f'{name}: "a"':
        return "quoted"
    return "yaml" if line("a: b") == f'{name}: "a: b"' else "bare"


def _is_told(name: str, line: Callable[..., str]) -> bool:
    """Whether a line that Python writes of a new note elsewhere names the value too."""
    return name in inspect.signature(line).parameters


def _field(name: str, made: note_types.NoteType, verdicts: tuple[str, ...]) -> dict[str, Any]:
    line = note._FIELD_LINES[name]
    values, spelling = made.values_of(name), _spelling(line, name)
    is_number = inspect.signature(commands.op_remember).parameters[name].annotation in ("int | None", int | None)
    # `vault.governed_frontmatter_reason` governs this one field, and stores its key.
    is_key = vault.governed_frontmatter_reason(name, "", None) is not None
    return {
        "name": name,
        # A bare text without a list of its values is a date, which is all that stands bare in a header as itself.
        "kind": "number" if is_number else "key" if is_key else "text" if values or spelling != "bare" else "day",
        "spelling": spelling,
        "values": sorted(verdicts) if is_key else None if values is None else sorted(values),
        "is_lead": note_types.WRITER_FIELDS[name] == "lead",
        "is_required": name in made.required_fields,
        # Whether the file name starts with the month of this value.
        "opens_name": made.stem == name,
        "absent": None if name in made.required_fields else line(None),
        "is_listed": _is_told(name, note._activity_summary),
        "is_logged": _is_told(name, note._log_entry_body),
    }


def verdicts(vault_root: Path) -> tuple[str, ...]:
    return semantic_language_registry.load_registry(vault_root).label_keys(semantic_labels.VERDICTS)


def typed(made: note_types.NoteType, known: list[str], outcomes: tuple[str, ...]) -> dict[str, Any]:
    """What a new note of the type ``made`` takes, its fields in the order of their lines."""
    return {
        "fields": [_field(name, made, outcomes) for name in made.fields],
        "topics": known,
        # The value in `fields` that files the page and that its header names after its projects.
        "filed_by": made.partition if made.partition in {"domain", "medium"} else None,
    }

"""The refusal of a search whose `scope` names a folder or a sort of content.

`scope` says how far a search reaches and takes three values. An agent that sends a folder or a sort of content
wants a field that the search has under another name. The refusal gives that field and its value, read from the
vocabulary that Evermatter ships, and runs no other search in its place.
"""

from __future__ import annotations

import json
from difflib import get_close_matches
from typing import Any

from . import entity_types, note_types, semantic_language_registry
from .public_tools import Refusal

#: The values of `scope`, which `find` fixes.
VALUES = ("kb", "vault", "kb-only")  # nosemgrep: ep-word-set -- the values that `find` implements.


def refusal(scope: str) -> Refusal:
    """The refusal of `scope`, with the fields to send in its place when the shipped vocabulary names them."""
    fields, left = _fields(scope)
    way = ("No field takes a folder; narrow with types, projects, tags or filters." if fields is None else
           f"Leave scope out and send {json.dumps(fields, ensure_ascii=False)[1:-1]}.")
    if fields is not None and left:
        way += (f" That searches more than you named: no field takes the folder "
                f"{json.dumps(left[:80], ensure_ascii=False)} inside it.")
    return Refusal(
        "INVALID_SCOPE",
        f"options.scope is kb, vault or kb-only. It says how far to search, and takes no folder and no sort of "
        f"content, such as {json.dumps(scope[:80], ensure_ascii=False)}. {way}", VALUES)


def _fields(scope: str) -> tuple[dict[str, Any] | None, str]:
    """The search fields that select what `scope` names, and the part of a folder below it that they do not select.

    What it names is a type's folder or key, a category or a unit kind.
    """
    written = [part.strip() for part in scope.replace("\\", "/").split("/") if part.strip()]
    parts = [part.casefold() for part in written]
    filed = [kind for kind in note_types.shipped() if kind.folder]
    named = {**{kind.key: kind for kind in filed},
             **{note_types.folder_below_notes(kind.folder)[-1].casefold(): kind for kind in filed}}
    for place in reversed(range(len(parts))):
        kind = named.get(parts[place])
        if kind is None:
            continue
        below = parts[place + 1:place + 2]
        entity = entity_types.core_registry().resolve(below[0]) if below and note_types.entity(kind) else None
        return ({"types": [kind.key],
                 **({"filters": {"page.frontmatter:/entity_type": {"$eq": entity.id}}} if entity is not None else {})},
                "/".join(written[place + 1 + (entity is not None):]))
    if len(parts) != 1:
        return None, ""
    registry = semantic_language_registry.core_registry()
    for option, keys in (("categories", registry.core_categories), ("kinds", registry.core_kinds)):
        # A plural is a close spelling of its key. Nothing runs on the guess: the agent sends the value or not.
        if close := get_close_matches(parts[0], list(keys), n=1, cutoff=0.9):
            return {"options": {option: close}}, ""
    return None, ""

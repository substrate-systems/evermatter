"""Write a collection's manifest from typed changes, for a tool that takes no manifest text.

The operations that make and revise a collection take a whole manifest. A tool whose caller names only the change
(`openai_added_tools`) gets that manifest here, from the one that the memory holds. The operation then judges it as it
judges a text that a caller wrote: nothing here validates a change, and nothing here writes one.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import yaml

from . import automatic_collection, bounded_yaml, collection_refs, plan_memory, record_memory, vault
from .cli_ops import OpError
from .collection_profiles import PROFILES
from .structured_collections import CollectionError

#: One heading, or one run of lines without a blank line between them. The Markdown grammar fixes both.
_BLOCK = re.compile(r"(?P<heading>#{1,6}[ \t][^\r\n]*)|\S[^\n]*(?:\n[ \t]*[^\s][^\n]*)*")
#: The opening of a block that is no sentence about the collection: a list, a table, a quote, a comment or a fence.
_NOT_PROSE = re.compile(r"[-*+] |\d+[.)] |\||>|<|```|~~~")


def first_plan(vault_root: Path, title: str, purpose: str | None) -> dict[str, Any]:
    """The manifest of a new plan: the example that `records.describe` gives for this memory, with the person's title."""
    example = record_memory.record_memory(vault_root, "describe")["examples"]["planning_work"]["manifest_text"]
    text = _with_value(example, "title", title)
    return {"manifest_text": _with_purpose(text, purpose) if purpose else text}


def revision(vault_root: Path, command: str, collection: str, changes: Mapping[str, Any]) -> dict[str, Any]:
    """The manifest of `collection` with `changes`, and the guards of the one that it replaces.

    `changes` holds any of `title`, `purpose`, `add_columns`, `retire_columns`, `allowed_values` and `overview`.
    """
    from .collection_store import runtime

    # A title is resolved over the store's collections and the files, as for any call that names one.
    collection = runtime.titled_arguments(
        command, vault_root, {"action": "validate", "collection": collection})["collection"]
    # Read and check in one visit to the store that serves the collection; a collection kept as files runs as it is.
    return runtime.read_served(vault_root, lambda: _revision(vault_root, command, collection, changes), queue=True)


def _revision(vault_root: Path, command: str, collection: str, changes: Mapping[str, Any]) -> dict[str, Any]:
    module: Any = plan_memory if command == "plan_memory" else record_memory
    # A memory that keeps its collections as files resolves a title here, as the facade of each profile does.
    profile = next(each.name for each in PROFILES.values() if each.tool == command)
    collection = collection_refs.resolve_collection(vault_root, collection, profile=profile) or collection
    try:
        text = module._current_manifest(vault_root, collection, "revise")[1]  # noqa: SLF001 - the reader that each profile's own writes use
        if changes.get("title"):
            text = _with_value(text, "title", changes["title"])
        if changes.get("purpose"):
            text = _with_purpose(text, changes["purpose"])
        text = _with_columns(text, changes)
        if overview := changes.get("overview"):
            text = _with_view(text, overview["name"], overview["query"])
    except CollectionError as error:
        raise OpError(error.code, error.reason, details=dict(error.details or {})) from error
    checked = getattr(module, command)(vault_root, "validate", collection=collection, manifest_text=text)
    return {"manifest_text": text, **checked["lifecycle_guards"]}


def _with_columns(text: str, changes: Mapping[str, Any]) -> str:
    declared = _fields(text)
    added = {column["name"]: _declaration(column) for column in changes.get("add_columns") or ()}
    retired = list(changes.get("retire_columns") or ())
    allowed = {entry["column"]: entry["values"] for entry in changes.get("allowed_values") or ()}
    if known := sorted(set(added) & set(declared)):
        raise OpError("INVALID_ARGUMENT", f"The collection already has {', '.join(known)}. For its allowed values use allowed_values.")
    if unknown := sorted((set(retired) | set(allowed)) - set(declared)):
        raise OpError("INVALID_ARGUMENT", f"The collection has no {', '.join(unknown)}. Its columns are {', '.join(declared)}.",
                      details={"candidates": list(declared)})
    for name, values in allowed.items():
        kept = {key: value for key, value in declared[name].items() if key not in ("type", "enum")}
        text = _with_field(text, name, {"type": "enum", **kept, "enum": list(values)})
    for name in retired:
        text = _with_field(text, name, None)
    return automatic_collection.with_added_fields(text, added) if added else text


def _declaration(column: Mapping[str, Any]) -> dict[str, Any]:
    values = column.get("allowed")
    return {"type": "enum" if values else column.get("type") or "string",
            **({"required": True} if column.get("required") else {}), **({"enum": list(values)} if values else {})}


def _front(text: str) -> tuple[dict[str, Any], str, str]:
    front, body, front_text = vault.parse_frontmatter(text, strict=True)
    return front, body, front_text or ""


def _fields(text: str) -> dict[str, Any]:
    schema = _front(text)[0].get("item_schema")
    fields = schema.get("fields") if isinstance(schema, dict) else None
    return dict(fields) if isinstance(fields, dict) else {}


def _entry(node: Any, name: str) -> tuple[int, Any, Any] | None:
    """The place, key and value of `name` in a YAML mapping node."""
    pairs = node.value if isinstance(node, yaml.MappingNode) else ()
    return next(((at, key, value) for at, (key, value) in enumerate(pairs) if getattr(key, "value", None) == name), None)


def _checked(text: str, front_text: str, revised: str, expected: Mapping[str, Any], what: str) -> str:
    """`text` with `revised` as its frontmatter, when that reads as `expected`: an edit that moved anything else is refused."""
    try:
        intact = bounded_yaml.safe_load(revised) == expected
    except yaml.YAMLError:
        intact = False
    if not intact:
        raise OpError("INVALID_OPERATION", f"The setup of this collection is written in a way that {what} cannot be changed in place.")
    return text.replace(front_text, revised, 1)


def _with_value(text: str, key: str, value: str) -> str:
    """`text` with one top-level value of its frontmatter replaced, every other byte kept."""
    front, _body, front_text = _front(text)
    found = _entry(bounded_yaml.compose(front_text), key)
    if found is None:
        raise OpError("INVALID_OPERATION", f"The setup of this collection holds no {key}.")
    start, end = found[2].start_mark.index, found[2].end_mark.index
    revised = front_text[:start] + json.dumps(value, ensure_ascii=False) + front_text[end:]
    return _checked(text, front_text, revised, {**front, key: value}, f"the {key}")


def _with_field(text: str, name: str, spec: Mapping[str, Any] | None) -> str:
    """`text` with the declaration of one column replaced, or taken out for None, every other byte kept."""
    front, _body, front_text = _front(text)
    schema = _entry(bounded_yaml.compose(front_text), "item_schema")
    fields = _entry(schema[2], "fields") if schema else None
    found = _entry(fields[2], name) if fields else None
    if fields is None or found is None or fields[2].flow_style:
        raise OpError("INVALID_OPERATION", "The columns of this collection are not written one per line, so none can be changed in place.")
    at, key, _value = found
    start, end = _lines_of(fields[2], at, front_text)
    newline = "\r\n" if "\r\n" in front_text else "\n"
    lines = "" if spec is None else yaml.safe_dump({name: dict(spec)}, sort_keys=False, allow_unicode=True)
    indented = "".join(" " * key.start_mark.column + line + newline for line in lines.splitlines())
    revised = front_text[:start] + indented + front_text[end:]
    declared = {column: (dict(spec) if column == name else declaration)
                for column, declaration in _fields(text).items() if spec is not None or column != name}
    expected = {**front, "item_schema": {**front["item_schema"], "fields": declared}}
    return _checked(text, front_text, revised, expected, f"the column {name}")


def _lines_of(mapping: Any, at: int, front_text: str) -> tuple[int, int]:
    """Where the lines of one entry of a YAML block mapping start and end."""
    start = mapping.value[at][0].start_mark
    following = mapping.value[at + 1][0].start_mark if at + 1 < len(mapping.value) else mapping.end_mark
    # The last entry ends where the next token starts, which can stand at the end of the text without a line of its own.
    end = len(front_text) if following.index >= len(front_text) else following.index - following.column
    return start.index - start.column, end


def _with_view(text: str, name: str, query: Mapping[str, Any]) -> str:
    """`text` with one saved view added or replaced. The other views keep their meaning, and all else its bytes."""
    front, _body, front_text = _front(text)
    views = {**(front.get("views") or {}), name: {"query": dict(query)}}
    newline = "\r\n" if "\r\n" in front_text else "\n"
    lines = newline.join(yaml.safe_dump({"views": views}, sort_keys=False, allow_unicode=True).splitlines()) + newline
    root = bounded_yaml.compose(front_text)
    found = _entry(root, "views")
    if found is None:
        kept = front_text.rstrip()
        revised = f"{kept}{newline}{lines.rstrip()}{front_text[len(kept):]}"
    else:
        start, end = _lines_of(root, found[0], front_text)
        # Keep the end of the text as it was: the closing fence of the page stands right after it.
        revised = front_text[:start] + (lines if end < len(front_text) else lines.rstrip()) + front_text[end:]
    return _checked(text, front_text, revised, {**front, "views": views}, "the saved overviews")


def _with_purpose(text: str, purpose: str) -> str:
    """`text` with `purpose` as the first paragraph of its page. The headings before it and the text after it stay."""
    body = _front(text)[1]
    head = text[:len(text) - len(body)]
    newline = "\r\n" if "\r\n" in text else "\n"
    first = next((block for block in _BLOCK.finditer(body) if block["heading"] is None), None)
    if first is None:
        return f"{text.rstrip()}{newline * 2}{purpose.strip()}{newline}"
    # A list or a table that opens the page is the person's own text, so the purpose goes before it.
    rest = body[first.start():] if _NOT_PROSE.match(first[0]) else body[first.end():].lstrip()
    return f"{head}{body[:first.start()]}{purpose.strip()}{newline * 2 + rest if rest else newline}"

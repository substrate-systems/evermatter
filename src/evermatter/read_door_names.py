"""Which files the reply to a lookup names (design D10 of ``move-the-evermatter-core-to-rust``).

The engine sends a record for each file that its reply came from, and the door decides on each whether it may leave now. So
a file that the reply names without a record would leave undecided. ``FORMS`` says of each field of a reply what its text
names. A text in a field that no form has could name a file too. So the reply goes to the worker until the field is added here.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from functools import cache
from typing import Any


@dataclass(frozen=True)
class _Names:
    """What the text in a field of a reply names, and the folder that it leaves out (``under``)."""

    what: str
    under: str = ""


#: A file by its path, and a page as a link spells it.
_FILE, _LINKED = _Names("file"), _Names("link")
#: A file by its place below the folder of an overview.
BELOW = _Names("below")
#: The page that the caller asked for, by the caller's own word or by its path.
_ASKED = _Names("asked")
#: No file: the field holds texts and numbers. They are a folder, a word of Evermatter's own or of the caller's, or words of
#: the page that is named beside it, which leave with that page.
_PLAIN = _Names("none")
#: The same for a part whose fields are the owner's own, or that the worker itself sent with the request.
_WHOLE = _Names("whole")


def _plain(fields: str) -> dict[str, Any]:
    return dict.fromkeys(fields.split(), _PLAIN)


def _entry(entry: Any) -> dict[str, Any]:
    """An entry of a listing. A folder has no record, and its entry says that it is one."""
    folder = isinstance(entry, Mapping) and entry.get("type") == "directory"
    return {**_plain("name type size_bytes updated frontmatter_type"), "path": _PLAIN if folder else _FILE}


def _folder(entry: Any) -> dict[str, Any]:
    """A folder of an overview, whose samples are named without it."""
    path = entry.get("path") if isinstance(entry, Mapping) else None
    return {**_plain("path depth files_direct files_recursive markdown binary frontmatter_pct wikilinks md_links"
                     " name_patterns children_omitted"), "sample_names": [_Names(BELOW.what, f"{path}/" if path else "")]}


#: How to read Sources whole and how to go on (``source_coverage.compilation_guidance``).
_GUIDANCE = {
    **_plain("state truncated"),
    "full_source_reads": [{"tool": _PLAIN, "args": {"path": _FILE, "include_raw": _PLAIN}}],
    "preparation_route": {"tool": _PLAIN, "args": {"sources": [_FILE]}},
}
#: How much of a long list is shown.
_EXTENT = _plain("total returned omitted truncated continuation")
#: The fields of each reply, by its command and for ``connect_memory`` by its operation, with what each can name. A field in
#: brackets holds a list of such. A field that is missing here passes only without a text (``named``), so a new field of the
#: engine's goes to the worker until it is added.
FORMS: dict[str, Any] = {  # nosemgrep: ep-word-set, ep-word-dict -- the replies' own closed field names
    "browse_memory": {
        # The cursor repeats the last entry, encoded.
        **_plain("outcome path truncated next_cursor"),
        "entries": [_entry],
        # Names that Evermatter opens no file by.
        "diagnostics": {"skipped_entries": [_plain("name path code")]},
        # An overview. What it skipped are folders.
        **_plain("scope_note root totals warnings"),
        "kb": _plain("present path files"),
        "skipped": _plain("dirs oversized_files"),
        "tree": [_folder],
        "junk": {"zero_byte": [BELOW], "sync_conflicts": [BELOW], "counts": _PLAIN},
        "largest": [{"path": BELOW, "bytes": _PLAIN}],
        "oldest_unmodified": [{"path": BELOW, "modified": _PLAIN}],
    },
    "query_dataset": {
        # Every row leaves with the one file.
        "path": _FILE,
        **_plain("format total_rows total_matched returned columns truncated warnings dataset_card"),
        "rows": _WHOLE,
        "aggregate": _WHOLE,
        "provenance": _plain("sha256 size record_kind record_path row_indices"),
        "profile": {"path": _FILE, "columns": _WHOLE, **_plain("format total_rows")},
    },
    "inbound-links": {
        "target": _ASKED,
        "inbound": [{"path": _FILE, **_plain("line_number context raw_target origin")}],
        "count": _PLAIN,
        "derived_mentions": {
            "mentions": [{"path": _FILE, **_plain("body_line origin")}],
            "continuation": _FILE,
            **_plain("status outcome"),
        },
    },
    "resolve-entity": {
        "candidates": [{"path": _FILE, **_plain("title entity_type entity_family matched_by ref")}],
        **_plain("status omitted_candidate_count scope"),
    },
    "resolve-relation": {
        # The registry of relations, as the worker sent it.
        **dict.fromkeys(("core_vocabulary", "exact_matches", "candidates", "registry", "honest_outcomes"), _WHOLE),
        **_plain("selected_relation proposed_relation recurrence_available"),
        "extensions": _EXTENT,
        "observations": _EXTENT,
        "unregistered_pressure": [{
            **_plain("raw_relation registry_status count"), "examples": [{"path": _FILE, "anchor": _PLAIN}]}],
        "context": {"path": _ASKED, "target": _ASKED},
    },
    "suggest-links": [{"path": _FILE, **_plain("title type why excerpt")}],
    "inspect_source_url": {
        **_plain("user_summary state url count max_upload_bytes"),
        "discussion": _WHOLE,
        "sources": [{"path": _FILE, **_plain("ref title captured raw_protected keeps_original holds_content")}],
        "same_bytes": {"path": _FILE, **_plain("state ref")},
    },
    "review_memory": {
        # The tags of pages.
        "summary": _WHOLE,
        "findings": [{"path": _FILE, "tags": _WHOLE, **_plain("line_number row_text")}],
        # A history.
        "target_path": _FILE,
        "timelines": [{
            "chain_id": _FILE, "topic_anchor": _FILE, "span": _plain("from to n_versions"),
            "versions": [{
                "path": _FILE, **_plain("title status date"), "claims": _plain("title type lede sections outline"),
                "transition": _plain("reason date")}]}],
        # A cut of a timeline names it by its ``chain_id``.
        **_plain("query truncation"),
    },
    "compile_source": {
        **_plain("suggested_note_type suggested_title outline_scope candidate_status outline_markdown warnings"),
        "suggested_sources": [_LINKED],
        "suggested_connections": [_FILE],
        "semantic_compilation": _GUIDANCE,
        "source_excerpts": [{
            "path": _LINKED, "semantic_compilation": _GUIDANCE,
            **_plain("title excerpt excerpt_scope import_collection collection_folder source_kind domain")}],
    },
}


def unrecorded(command: str, arguments: Mapping[str, Any], reply: Any, records: list[dict[str, Any]]) -> bool:
    """Whether this reply names a file without a record, or holds a text that no form knows. A reply without a form holds
    nothing else."""
    form = FORMS.get(arguments.get("operation", "suggest-links") if command == "connect_memory" else command)
    held = {record["path"] for record in records}
    linked = set(map(_linked, held))
    # A page that is not there is named by the caller's word alone.
    said = {value for value in arguments.values() if isinstance(value, str)}
    # The fragment of an overview's record says where the file lies below the folder.
    below = cache(lambda: {json.loads(record["fragment"]) for record in records})
    decided: dict[str, Callable[[str], bool]] = {
        _FILE.what: lambda name: name in held,
        _LINKED.what: lambda name: _linked(name) in linked,
        BELOW.what: lambda name: name in below(),
        _ASKED.what: lambda name: name in said or _linked(name) in linked,
    }
    return not all(names is not None and decided[names.what](names.under + text) for names, text in named(reply, form))


def named(part: Any, form: Any) -> Iterator[tuple[_Names | None, str]]:
    """Each file that this ``part`` of a reply names, and how. None stands for a text where ``form`` has no such field, or
    where it has a list or an entry: nobody knows what that text names."""
    if callable(form):
        form = form(part)
    if form == _WHOLE or part is None or isinstance(part, (bool, int, float)):
        return
    if isinstance(part, Mapping):
        fields = form if isinstance(form, Mapping) else {}
        for field, value in part.items():
            yield from named(value, fields.get(field))
    elif isinstance(part, list):
        for value in part:
            yield from named(value, form[0] if isinstance(form, list) else form if form == _PLAIN else None)
    elif form != _PLAIN and part:
        yield form if isinstance(form, _Names) else None, part


def _linked(path: str) -> str:
    """The path as a link spells it."""
    return path.removesuffix(".md")

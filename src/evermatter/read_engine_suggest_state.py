"""What the read engine needs beside a search's state to suggest links and to prepare a note.

``suggest_frame_state`` builds the frame's ``state.suggest``. Each value comes from the function or the constant
that the worker itself uses, so the two cannot drift apart; ``native/read-engine/src/suggest`` names what it does
with each. The request also carries the ``state.search`` of a search, because both operations rank by one.
"""

from __future__ import annotations

import functools
import inspect
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

#: Stand for the titles in a text of the scaffold, which is then cut where they stand.
_FIRST, _SECOND = "\x00", "\x01"


def _defaults(function: Callable[..., Any]) -> dict[str, Any]:
    """The public arguments of a function that have a default, with that default."""
    return {
        name: parameter.default
        for name, parameter in inspect.signature(function).parameters.items()
        if parameter.default is not inspect.Parameter.empty and not name.startswith("_")
    }


@functools.cache
def _related() -> dict[str, Any]:
    from . import corpus_aware, find, kbdir

    # `suggest_related` names these itself. The engine refuses when any other default is one that it does not port.
    given = {"limit", "mode", "graph", "scope", "prefer_compiled"}
    return {
        "hub_weight": corpus_aware.HUB_WEIGHT,
        "overfetch": corpus_aware.RELATED_OVERFETCH,
        "lead_words": corpus_aware._QUERY_LEAD_WORDS,  # noqa: SLF001
        "defaults": {name: value for name, value in _defaults(find.find).items() if name not in given},
        "outside": [kbdir.IMPORT_STAGE_DIRNAME],
    }


def _links() -> dict[str, Any]:
    from . import commands

    defaults = _defaults(commands.op_suggest_links)
    return {
        "operation": commands._CONNECT_MEMORY_DEFAULT_OPERATION,  # noqa: SLF001
        "limit": defaults["limit"],
        "scope": defaults["scope"],
    }


@functools.cache
def _titles() -> dict[str, Any]:
    from . import compile_proposal

    suggest = compile_proposal._suggest_title  # noqa: SLF001
    pair = suggest([_FIRST, _SECOND])
    before, rest = pair.split(_FIRST)
    return {
        "untitled": suggest([]),
        "pair": [before, *rest.split(_SECOND)],
        "more": suggest([_FIRST, _SECOND, _FIRST]).removeprefix(pair),
    }


def _note_types(root: Path) -> dict[str, Any]:
    """The type that a scaffold suggests, the kinds of Source that lean to another one, and the scaffold of each."""
    from . import compile_proposal, source_taxonomy

    suggest = compile_proposal._suggest_note_type  # noqa: SLF001
    usual = suggest([])
    leaning = {kind: suggest([kind]) for kind in source_taxonomy.builtin_kinds() if suggest([kind]) != usual}
    outlines = {
        key: compile_proposal._render_outline(root, key, _FIRST).split(_FIRST)  # noqa: SLF001
        for key in (usual, *leaning.values())
    }
    return {"note_type": usual, "leaning": leaning, "outlines": outlines}


@functools.cache
def _bounds() -> dict[str, Any]:
    from . import memory_refs, preserve, source_corrections, source_coverage
    from .governance import raw_protection

    return {
        "excerpt_chars": source_coverage.EXCERPT_CHARS,
        "scaffold_chars": source_coverage.SCAFFOLD_EXCERPT_CHARS,
        "least_chars": source_coverage.MIN_EXCERPT_CHARS,
        "ref_prefixes": list(memory_refs.REF_PREFIXES),
        "receipt_bytes": source_corrections.RECEIPT_MAX_BYTES,
        "hops": source_corrections.MAX_HOPS,
        "protected": raw_protection.PREFIX,
        "notes_suffix": preserve.MARKDOWN_NOTES_SUFFIX,
    }


@functools.cache
def _coverage() -> dict[str, Any]:
    from . import source_coverage

    return {
        "title_chars": source_coverage.TITLE_CHARS,
        "field_chars": source_coverage.FIELD_CHARS,
        "scan_chars": source_coverage._SCAN_CHARS,  # noqa: SLF001
        "capture": source_coverage.CAPTURE_HEADING,
        "sources_listed": source_coverage.COMPILATION_SOURCES_LISTED,
        "path_chars": source_coverage.COMPILATION_PATH_CHARS,
    }


def _access(root: Path) -> dict[str, Any]:
    """The access file as a page read gets it, and as one that may bar a page when it makes any page read-only: a
    suggestion leaves out what the caller cannot write. The stamp comes first, so a later change no longer matches it."""
    from . import access, read_engine_client

    frame = read_engine_client._access_frame(root)  # noqa: SLF001
    _fingerprint, tiers, _closed = access.unbounded_policy_state(root)
    return {**frame, "harmless": None} if tiers["readonly"] else frame


def suggest_frame_state(vault_root: str | os.PathLike[str]) -> dict[str, Any]:
    """The frame's ``state.suggest``."""
    root = Path(vault_root)
    return {
        "related": _related(),
        "links": _links(),
        "compilation": {**_note_types(root), **_titles(), **_bounds()},
        "coverage": _coverage(),
        "access": _access(root),
    }

"""Merge one page into another, and take the merge back.

A merge keeps one page and moves the other to the `_archive` folder beside it, and both changes are one
commit (`move_file`). This module plans that commit: what each page's text becomes, what the kept page's
`merged_from` entry records, and which requests are refused before anything is written. It plans the reverse
from that entry alone, so an undo needs nothing that the pages do not hold.

A merge changes these fields and no other byte of either page:

- the merged page gets the archived status, a `superseded_by` that names the kept page, and a notice as its
  first line. The entry's `prior` holds the two fields as they were;
- the kept page gets the merged page's title and aliases as aliases, listed in the entry's `added`, and the entry;
- both pages get a missing memory id and the sensitivity classes of both. An undo leaves these two in place.

`merge_texts` proves each merge against `split_texts` before it is written, so a page whose fields cannot be put
back byte for byte is refused rather than changed.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path, PurePosixPath
from typing import Any

from . import (
    lifecycle_statuses,
    memory_refs,
    page_lineage,
    record_formats,
    semantic_units,
    sensitivity_classes,
    vault,
)
from .entity_candidates import _aliases as alias_values
from .entity_candidates import identity_key

#: The folder beside a page that a merge moves the merged page to (`vault.in_excluded_scan_dir`).
ARCHIVE_FOLDER = "_archive"
#: The entry's `by` of a merge that `files.move` made. A merge by `curation.merge` has its own undo.
BY_MOVE = "files.move"
ALIASES_FIELD = "aliases"
STATUS_FIELD = "status"
SUPERSEDED_FIELD = "superseded_by"
#: The merged page's fields that a merge changes, and its undo puts back.
PRIOR_FIELDS = (STATUS_FIELD, SUPERSEDED_FIELD)
#: The key inside `prior` and `added` that holds a field's first bytes, when its value alone does not give them back.
SOURCE_KEY = "source"

_NOTICE = "> This page is now part of [[{target}|{title}]]. Nothing here was deleted."
_NOTICE_LINE = re.compile(
    "^" + re.escape(_NOTICE).replace(r"\{target\}", r"[^\]|\r\n]*").replace(r"\{title\}", r"[^\]\r\n]*") + r"(?=\r?$)",
    re.MULTILINE,
)


class PageMergeError(ValueError):
    """A merge or an undo that was refused before anything was written."""

    def __init__(self, code: str, reason: str) -> None:
        super().__init__(f"{code}: {reason}")
        self.code = code
        self.reason = reason


def _spliced(change: Callable[[], str | None]) -> str | None:
    try:
        return change()
    except record_formats.FrontmatterSpliceError as error:
        raise PageMergeError(error.code, f"{error.reason}; correct the page's frontmatter first") from error


def _set(text: str, changes: Mapping[str, Any], drop: Iterable[str] = ()) -> str:
    return _spliced(lambda: record_formats.splice_markdown_frontmatter(text, changes, delete_fields=tuple(drop))) or text


def _append(text: str, front: Mapping[str, Any], key: str, items: Sequence[Any]) -> str:
    """`text` with `items` appended to the list at `key`; the bytes of the items before them stay where they can."""
    held = front.get(key)
    values = list(held) if isinstance(held, (list, tuple)) else [] if held is None else [held]
    for item in items:
        values.append(item)
        appended = _spliced(lambda text=text, item=item: record_formats.append_markdown_sequence_item(text, key, item))
        text = appended if appended is not None else _set(text, {key: values})
    return text


def _drop_last(text: str, front: Mapping[str, Any], key: str, count: int) -> str:
    """The reverse of `_append`: `text` without the last `count` items of the list at `key`."""
    values = list(front.get(key) or ())
    for _ in range(count):
        values.pop()
        if not values:
            return _set(text, {}, (key,))
        shorter = _spliced(lambda text=text: record_formats.remove_last_markdown_sequence_item(text, key))
        text = shorter if shorter is not None else _set(text, {key: values})
    return text


def _front(text: str) -> dict[str, Any]:
    front, has_block = page_lineage.read_front(text)
    if not has_block:
        raise PageMergeError("INVALID_FRONTMATTER", "the page has no frontmatter block")
    return front


def display_title(text: str, rel: str) -> str:
    """The title that a link names the page by."""
    return vault.display_title_from_bytes(text.encode("utf-8"), rel) or PurePosixPath(rel).stem


def link_target(rel: str) -> str:
    return rel.removesuffix(".md")


# ------------------------------------------------------------------------------------------------- the notice


def _with_notice(text: str, rel: str, title: str) -> str:
    match = vault._FM_PATTERN.match(text)
    assert match is not None  # noqa: S101 - `_front` read the block
    start, newline = match.start(2), vault.document_newline(text)
    # A bracket or a bar inside the shown title would end the link early.
    line = _NOTICE.format(target=link_target(rel), title=" ".join(re.sub(r"[\[\]|]", " ", title).split()))
    before = text[:start]
    return before + (line + newline * 2 if before.endswith("\n") else newline + line) + text[start:]


def _without_notice(text: str) -> str:
    match = vault._FM_PATTERN.match(text)
    line = _NOTICE_LINE.search(text, match.start(2)) if match is not None else None
    if line is None:
        return text
    before, after = text[: line.start()], text[line.end() :]
    if not after:
        return before.removesuffix("\n").removesuffix("\r")
    for _ in range(2):  # the line's own end, and the blank line that the merge put below it
        after = after.removeprefix("\r\n") if after.startswith("\r\n") else after.removeprefix("\n")
    return before + after


# ------------------------------------------------------------------------------------------------ the classes


def own_classes(vault_root: Path, front: Mapping[str, Any]) -> tuple[str, ...]:
    """The classes that the page's own field names; `UNKNOWN` among them when the field cannot be read."""
    from .vault_store import sensitivity_lineage

    return sensitivity_lineage.own_classes(front, frozenset(sensitivity_classes.held_keys(vault_root)))


def _with_classes(text: str, classes: Iterable[str]) -> str:
    front = _front(text)
    from .vocabulary import registry

    held = {registry.token(key) for key in sensitivity_classes.classes_of(front)}
    return _append(text, front, sensitivity_classes.FIELD, [key for key in classes if key not in held])


# --------------------------------------------------------------------------------------------------- the facts


def _names(unit: semantic_units.SemanticUnit) -> tuple[str, ...]:
    return tuple(dict.fromkeys(name for name in (unit.anchor, *unit.block_names) if name))


def fact_map(
    merged: Sequence[semantic_units.SemanticUnit], kept: Sequence[semantic_units.SemanticUnit],
) -> dict[str, str | None]:
    """Each reference to a fact of the merged page that differs on the kept page: the name or derived reference
    after `#`, mapped to the kept page's own, or to None when the kept page does not hold the fact.

    Two facts are one when the author wrote the same (`semantic_units.same_fact_key`), whatever their names. A
    fact without a name that the kept page does not hold needs no row: its reference names its own text, which no
    other fact can answer.
    """
    held: dict[str, list[semantic_units.SemanticUnit]] = {}
    for unit in kept:
        held.setdefault(semantic_units.same_fact_key(unit), []).append(unit)
    found: dict[str, str | None] = {}
    for unit in merged:
        names, same = _names(unit), held.get(semantic_units.same_fact_key(unit), [])
        if not same:
            found.update(dict.fromkeys(names))
            continue
        # Of equal facts, the one that keeps the name; else as many-th on both pages.
        home = next((item for item in same if set(names) & set(_names(item))), None)
        home = home or next((item for item in same if item.occurrence == unit.occurrence), same[0])
        new_names, fingerprint = _names(home), f"unit-{home.fingerprint}"
        new = new_names[0] if new_names else fingerprint
        own = names or tuple(dict.fromkeys(
            ((unit.unit_ref or "").rpartition("#")[2] or f"unit-{unit.fingerprint}", f"unit-{unit.fingerprint}")
        ))
        found.update({name: new for name in own if name not in new_names and name != new})
    return found


def _through(entry: page_lineage.MergedPage, facts: Mapping[str, str | None]) -> page_lineage.MergedPage:
    """A merged page's own `merged_from` entry, brought up to date for the page that takes it over."""
    anchors = {old: facts.get(new, new) if new is not None else None for old, new in entry.anchors.items()}
    return replace(entry, anchors={**facts, **anchors})


# --------------------------------------------------------------------------------------------- the two texts


@dataclass(frozen=True, slots=True)
class Page:
    """One of the two pages of a merge or its undo, as it is read before the write."""

    rel: str
    text: str
    front: Mapping[str, Any] = field(init=False)
    id: str | None = field(init=False)
    title: str = field(init=False)

    def __post_init__(self) -> None:
        front = _front(self.text)
        object.__setattr__(self, "front", front)
        object.__setattr__(self, "id", memory_refs.read_identity(front).id)
        object.__setattr__(self, "title", display_title(self.text, self.rel))


@dataclass(frozen=True, slots=True)
class Texts:
    """What the two pages become."""

    kept: str
    merged: str
    entry: page_lineage.MergedPage


def entry_key(entry: page_lineage.MergedPage) -> tuple[str, str | None]:
    return entry.id, entry.operation


def _prepared(page: Page, identity: str, classes: Iterable[str]) -> str:
    """The page's text with what a merge adds and its undo leaves: a memory id and the classes."""
    return _with_classes(memory_refs.add_id_to_markdown(page.text, identity)[0], classes)


def merge_texts(
    kept: Page, merged: Page, *, archived: str, classes: Sequence[str], entry: page_lineage.MergedPage,
    kept_id: str,
) -> Texts:
    """The texts of both pages after the merge of `merged` into `kept`.

    `entry` names the merged page: its id, title, paths, archive path, call and time, and its anchors. This fills
    in the fields that depend on the texts, `prior`, `added` and `hash`, and keeps what `entry` has there already.
    """
    kept_base = _prepared(kept, kept_id, classes)
    merged_base = _prepared(merged, entry.id, classes)

    held = {identity_key(name) for name in (kept.title, *_aliases(kept.front))}
    aliases = [
        name for key, name in {identity_key(name): name for name in reversed((merged.title, *_aliases(merged.front)))}.items()
        if key and key not in held
    ][::-1]
    prior = {**entry.prior, **{key: merged.front[key] for key in PRIOR_FIELDS if key in merged.front}}
    added = {**entry.added, **({ALIASES_FIELD: aliases} if aliases else {})}
    archive_text = _with_notice(_set(merged_base, {
        STATUS_FIELD: lifecycle_statuses.pack_status_for_class("retired"),
        SUPERSEDED_FIELD: [f"[[{link_target(kept.rel)}]]"],
    }), kept.rel, kept.title)
    named_text = _append(kept_base, kept.front, ALIASES_FIELD, aliases)
    taken = [_through(item, entry.anchors) for item in page_lineage.merged_pages(merged.front)]

    def written(prior: Mapping[str, Any], added: Mapping[str, Any]) -> Texts:
        full = replace(entry, archived=archived, hash=vault.content_hash(archive_text), prior=prior, added=added)
        text = _append(
            named_text, kept.front, page_lineage.MERGED_FIELD, [item.as_entry() for item in (*taken, full)]
        )
        return Texts(text, archive_text, full)

    result = written(prior, added)
    if not _exact(result, kept_base, merged_base):
        # A value alone does not give a field back that was quoted or empty, so the entry holds its bytes as well.
        sources = {
            key: source for key in PRIOR_FIELDS
            if key in prior and (source := record_formats.markdown_field_source(merged_base, key)) is not None
        }
        listed = record_formats.markdown_field_source(kept_base, ALIASES_FIELD)
        result = written(
            {**prior, **({SOURCE_KEY: sources} if sources else {})},
            {**added, **({SOURCE_KEY: listed} if aliases and listed is not None else {})},
        )
        if not _exact(result, kept_base, merged_base):
            raise PageMergeError(
                "INVALID_FRONTMATTER",
                f"the fields `{STATUS_FIELD}`, `{SUPERSEDED_FIELD}` or `{ALIASES_FIELD}` of the two pages are written "
                "in a form that an undo could not put back; write each as one plain value or list, then try again",
            )
    return result


def _exact(result: Texts, kept_base: str, merged_base: str) -> bool:
    texts = split_texts(result.kept, result.merged, result.entry, ())
    return (texts.kept, texts.merged) == (kept_base, merged_base)


def split_texts(
    kept: str, merged: str, entry: page_lineage.MergedPage, classes: Iterable[str],
) -> Texts:
    """The texts of both pages after the merge that `entry` records is taken back.

    Each page keeps its later text and gets `classes`. `entry` is the last one of the kept page's list
    (`page_merge_plan` sees to that); the entries that it took over with the merged page go with it.
    """
    classes = tuple(classes)
    merged_front, kept_front = _front(merged), _front(kept)
    prior = {key: entry.prior[key] for key in PRIOR_FIELDS if key in entry.prior}
    merged = _set(
        _without_notice(merged), prior, [key for key in PRIOR_FIELDS if key not in prior and key in merged_front]
    )
    for key, source in _texts(entry.prior.get(SOURCE_KEY)).items():
        if key in prior:
            merged = _with_source(merged, key, source)

    taken = {entry_key(item) for item in page_lineage.merged_pages(merged_front)} | {entry_key(entry)}
    count = 0
    for item in reversed(page_lineage.merged_pages(kept_front)):
        if entry_key(item) not in taken:
            break
        count += 1
    kept = _drop_last(kept, kept_front, page_lineage.MERGED_FIELD, count)
    kept = _without_aliases(kept, entry.added)
    return Texts(_with_classes(kept, classes), _with_classes(merged, classes), entry)


def _texts(value: object) -> dict[str, str]:
    return {key: item for key, item in value.items() if isinstance(item, str)} if isinstance(value, Mapping) else {}


def _with_source(text: str, key: str, source: str) -> str:
    return _spliced(lambda: record_formats.set_markdown_field_source(text, key, source)) or text


def _aliases(front: Mapping[str, Any]) -> tuple[str, ...]:
    return alias_values(front.get(ALIASES_FIELD))


def _without_aliases(text: str, added: Mapping[str, Any]) -> str:
    """The kept page without the aliases that the merge gave it; one that was changed since stays."""
    front, given = _front(text), added.get(ALIASES_FIELD)
    held = list(_aliases(front))
    drop = [name for name in given if name in held] if isinstance(given, (list, tuple)) else []
    if not drop:
        return text
    rest = [name for name in held if name not in drop]
    if held[len(rest) :] == drop:
        text = _drop_last(text, front, ALIASES_FIELD, len(drop)) if rest else text
    elif rest:
        text = _set(text, {ALIASES_FIELD: rest})
    source = added.get(SOURCE_KEY)
    if isinstance(source, str):
        first = page_lineage.read_front(f"---\n{source}\n---\n")[0].get(ALIASES_FIELD)
        if list(_aliases({ALIASES_FIELD: first})) == rest:
            return _with_source(text, ALIASES_FIELD, source)
    return text if rest else _set(text, {}, (ALIASES_FIELD,))

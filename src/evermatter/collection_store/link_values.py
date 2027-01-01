"""Canonicalise the link values of a write: a title the writer may read becomes the page's stable ref.

A ``link`` field holds a page by title, path or ref, and only the ref survives a rename. A write stores
the page's memory ref when the value names exactly one page the writer may read and that page has an
identity, and the reply reports each such value as supplied and as stored. Every ref, resolved or supplied,
is stored in the stored scheme (`context_refs.stored`), so a link that an earlier release stored and the same
link written now compare equal; a read emits it in the current scheme. A value that names no such
page, or several, or a heading or a block of a page, is stored as written and the write warns, so a write
never fails on a link. A page the writer may not read answers exactly as a missing one.

The writer resolves through the projector that reads use, with the writer's own visibility, so a stored
ref and a later read cannot disagree. A path names its page by itself and needs no index. A bare title
resolves over the published corpus generation, which the projector borrows and never builds; with none to
borrow, by a walk of the vault within the projector's bounds. A title that no index could check completely
is stored as written with a warning that says so, never that it names no page.
"""

from __future__ import annotations

from collections.abc import Mapping
from itertools import islice
from typing import Any

from .. import context_refs, memory_refs, vault
from .. import structured_collections as collections
from ..record_governance import _LinkProjector
from .types import reference_fields

#: The warning codes: a value that names no readable page with a stable ref, one that names several, and one
#: that names a heading or a block of a page.
UNRESOLVED = "LINK_UNRESOLVED"
AMBIGUOUS = "LINK_AMBIGUOUS"
ANCHORED = "LINK_ANCHORED"
#: Why a value stored as written under `UNRESOLVED` did not resolve, when not because no page bears it: no index
#: could check it completely, it names a page without a stable id, or another page holds that page's id.
_NOT_CHECKED = "not checked"
_NO_IDENTITY = "no identity"
_DUPLICATE_IDENTITY = "duplicate identity"
#: Visible candidate pages one ambiguity warning names.
_CANDIDATES = 3
#: Warnings one request carries; a bulk request with many unresolved values reports the first ones and a total.
_WARNED = 20


class LinkValues:
    """One write request's link canonicaliser, shared by every row of a bulk request."""

    def __init__(self, writer, manifest, fields: tuple[str, ...], spelled: tuple[str, ...] = ()):
        self._root = writer.root
        self._manifest = manifest
        self._operation = writer._operation
        self._fields = fields
        # The natural key's link fields and the reference fields: their refs take the stored spelling only.
        self._spelled = spelled
        self._projector: _LinkProjector | None = None
        # value -> (what is stored, the warning's code or None, the candidate pages a warning names, why it is unresolved)
        self._memo: dict[str, tuple[str, str | None, tuple[str, ...], str | None]] = {}
        self._warned: dict[tuple[str, str], str] = {}
        # The field of each value that names no page, in the order met
        self._unresolved: list[str] = []
        # (field, supplied value) -> the stable ref stored in its place
        self._changed: dict[tuple[str, str], str] = {}

    def apply(self, values: Mapping[str, Any], *, written=None) -> dict[str, Any]:
        """``values`` with each link value of the ``written`` fields (every field when None) made canonical."""
        stored = dict(values)
        for name in self._fields:
            if name in stored and (written is None or name in written):
                stored[name] = self._convert(name, stored[name])
        for name in self._spelled:
            if name in stored and (written is None or name in written):
                stored[name] = context_refs.stored_values(stored[name])
        return stored

    def warnings(self) -> list[str]:
        """The warnings of the values that did not resolve, in the order met, bounded."""
        found = list(self._warned.values())
        if len(found) > _WARNED:
            found[_WARNED:] = [f"{UNRESOLVED}: {len(found) - _WARNED} more link values were stored as written"]
        return found

    def notes(self) -> dict[str, Any]:
        """What the write reply adds: ``warnings`` for values stored as written, ``links_without_page`` for the field of
        each value that names no page, and ``canonical_links`` for values stored as refs."""
        notes: dict[str, Any] = {}
        if self._warned:
            notes["warnings"] = self.warnings()
        if self._unresolved:
            # Such a value is stored as text and links once a page with that name exists; a reply's lead says so.
            notes["links_without_page"] = self._unresolved[:_WARNED]
        if self._changed:
            shown = [{"field": field, "supplied": supplied, "stored": context_refs.emitted(stored)}
                     for (field, supplied), stored in islice(self._changed.items(), _WARNED)]
            notes["canonical_links"] = {"count": len(self._changed), "items": shown}
        return notes

    def _convert(self, name: str, value: Any) -> Any:
        if isinstance(value, list | tuple):
            return [self._convert(name, item) for item in value]
        if type(value) is not str:
            return value
        if value not in self._memo:
            self._memo[value] = self._resolve(value)
        resolved, problem, candidates, why = self._memo[value]
        # A ref is kept in its stored spelling, whichever scheme the caller or the resolution spelled it in.
        stored = context_refs.stored(resolved)
        if problem is not None and (name, value) not in self._warned:
            self._warned[(name, value)] = _warning(name, value, problem, candidates, why)
            # Only a value that names no page is listed: the reply's lead says it names none, and a value nothing
            # could check, or one naming a page without a usable id, is not known to.
            if problem == UNRESOLVED and why is None:
                self._unresolved.append(name)
        # A ref the caller supplied in either scheme is no canonicalisation to report, only its stored spelling.
        if stored != context_refs.stored(value):
            self._changed.setdefault((name, value), stored)
        return stored

    def _resolve(self, value: str) -> tuple[str, str | None, tuple[str, ...], str | None]:
        raw = value.strip()
        # A canonical ref names its row or page already; the writer keeps it, as a read does for a ref it can follow.
        if not raw or memory_refs.parse_memory_ref(raw) is not None or collections.parse_row_ref(raw) is not None:
            return value, None, (), None
        if self._projector is None:
            self._projector = _LinkProjector.create(
                self._root, self._manifest, policy=self._operation.policy,
                authorize_path=self._operation.allows_file)
        projector = self._projector
        found = projector.resolve(raw)
        probe = raw
        # A read takes a bare value as a wikilink only when it holds no wikilink or path syntax. A write also tries
        # one with an alias or a backslash, so `Alpha|x` stores Alpha's ref and drops the alias.
        if found.kind == "none" and "/" not in raw and "[[" not in raw:
            probe = f"[[{raw}]]"
            found = projector.resolve(probe)
        if found.kind == "ambiguous":
            return value, AMBIGUOUS, found.candidates[:_CANDIDATES], None
        if found.kind == "page":
            # A page ref names the whole page, and no ref names a heading or a unit that a read or the index can
            # follow yet, so a link to one stays as written rather than lose its anchor.
            if vault.split_wikilink_target(raw)[1]:
                return value, ANCHORED, (), None
            if not found.path.lower().endswith(".md"):
                # A file such as a PDF never holds an identity, so its path is its stable name.
                return value, None, (), None
            identity = memory_refs.read_reference_owner(self._root, self._root / found.path)
            # A stored path would not survive a rename, and the reference index holds canonical refs only.
            if identity is None:
                return value, UNRESOLVED, (), _NO_IDENTITY
            # The identity must read back as this page for this writer: a duplicate identity names no page.
            if projector.holds_identity(identity, found.path):
                return memory_refs.memory_ref(identity), None, (), None
            return value, UNRESOLVED, (), _DUPLICATE_IDENTITY
        elif projector.withheld_unchecked(probe):
            return value, UNRESOLVED, (), _NOT_CHECKED
        return value, UNRESOLVED, (), None


def for_write(writer, manifest) -> LinkValues | None:
    """The canonicaliser for a write into ``manifest``, or None when it has no link field to canonicalise.

    A link field of the natural key resolves no title, because the key derives the row's identity from it; a ref in
    it takes only the stored spelling, which the key hashes whichever scheme the caller wrote. So does a field that
    holds a reference to another item (`types.reference_fields`), such as a Planning item's parent, whose value
    is a ref and never a title.
    """
    declared = tuple(declaration.path[0] for declaration in collections.declared_links(manifest.schema))
    fields = tuple(name for name in declared if name not in manifest.schema.natural_key)
    spelled = (*(name for name in declared if name in manifest.schema.natural_key),
               *sorted(reference_fields(manifest) - set(declared)))
    return LinkValues(writer, manifest, fields, spelled) if (fields or spelled) and not manifest.derived else None


def with_notes(result: dict[str, Any], *requests: Mapping[str, Any]) -> dict[str, Any]:
    """``result`` with each note set of a request added; the warnings join the reply's own, never replace them."""
    if not any(requests):
        return result
    merged = dict(result)
    for notes in requests:
        merged.update({key: value for key, value in notes.items() if key != "warnings"})
        if notes.get("warnings"):
            merged["warnings"] = [*merged.get("warnings", ()), *notes["warnings"]]
    return merged


def _warning(name: str, value: str, code: str, candidates: tuple[str, ...], why: str | None = None) -> str:
    if code == AMBIGUOUS:
        return (f"{AMBIGUOUS}: field {name!r} value {value!r} names several pages you can read "
                f"({', '.join(candidates)}); it was stored as written. Use a page ref or a path.")
    if code == ANCHORED:
        return (f"{ANCHORED}: field {name!r} value {value!r} names a heading or a block of a page; it was stored as "
                "written, as a page ref would drop the anchor. Write the page alone to store its ref.")
    if why == _NOT_CHECKED:
        return (f"{UNRESOLVED}: field {name!r} value {value!r} could not be checked now: the page index is not ready; "
                "it was stored as written. Write the page's path to store its stable ref now.")
    if why == _NO_IDENTITY:
        return (f"{UNRESOLVED}: field {name!r} value {value!r} names a page that has no stable id yet; "
                "it was stored as written.")
    return (f"{UNRESOLVED}: field {name!r} value {value!r} names no page you can read that has a stable ref; "
            "it was stored as written.")

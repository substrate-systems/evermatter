"""What one Source is: the pages and originals that its removal takes (OpenSpec remove-saved-source, D2).

``read`` is the one reading of the set. The plan shows it, the confirmation page shows it again, and the store commit
reads it once more in its own transaction, so it takes a connection and asks no derived index. It looks at every page
of the store once. The page-fields registry says what each pointer does (``page_fields.ERASED_POINTERS``), and the code
here branches on those values and never on a field's name.
"""

from __future__ import annotations

import json
import posixpath
from bisect import bisect_left
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from sqlite3 import Connection
from typing import Any

from .. import (
    compiled_history,
    held_fs,
    memory_refs,
    note_types,
    originals,
    page_fields,
    page_lineage,
    trash_metadata,
)
from ..cli_ops import OpError, backfill_ids_route
from ..governance import trusted_views
from ..kbdir import managed_relative
from ..vault import parse_frontmatter
from . import projector
from .removal import Confirmed
from .write import Expect, PagePut

#: The two ends of a correction: the new page names the old one by reference, and a replaced extraction names its
#: successor by link. The write protocol fixes both keys.
SUPERSEDES, SUPERSEDED_BY = "supersedes", "superseded_by"
#: A page whose frontmatter holds one of these keys is parsed. Any other page is known by its path and its ids.
_NEEDLES = tuple(f'"{key}"' for key in (
    *(pointer.field for pointer in page_fields.ERASED_POINTERS), SUPERSEDES, SUPERSEDED_BY, *page_lineage.FIELDS,
    *originals.SCALAR_POINTERS, originals.GOVERNANCE_COMPANION,
))
#: What a page says in place of text that it copied: its own text is still to be made.
_TEXT_PENDING = ("extracted_by: pending", "processing_state: pending")


class NotASource(OpError):
    """The named page is not a Source that can be removed."""

    def __init__(self, reason: str, hint: str) -> None:
        super().__init__("NOT_A_SAVED_SOURCE", reason, hint)


@dataclass(frozen=True, slots=True)
class SourceSet:
    """Everything that the removal of one Source changes, as the store holds it now."""

    confirmed: Confirmed
    #: The page that stands for the Source, and its title.
    page: str
    title: str
    #: Each original whose bytes another Source also files, with a page of that Source.
    shared: dict[str, str]
    #: The memory ids of the pages that go. More than one when a correction or a comments page goes too.
    identities: frozenset[str]


@dataclass(slots=True)
class _Page:
    path: str
    sha256: str
    identity: str | None
    kind: str | None
    #: The parsed frontmatter, or None for a page that no rule looks into.
    fields: dict[str, Any] | None

    @property
    def trashed(self) -> bool:
        return trash_metadata.is_inside_trash(self.path)


class _Names:
    """Pages by a path that a link can give them, and by its file name alone, which a short link writes."""

    def __init__(self) -> None:
        self.full: dict[str, list[str]] = {}
        self.short: dict[str, list[str]] = {}

    def add(self, name: str, page: str) -> None:
        key = _key(name)
        self.full.setdefault(key, []).append(page)
        self.short.setdefault(key.rpartition("/")[2], []).append(page)

    def find(self, key: str) -> list[str]:
        return self.full.get(key) or ([] if "/" in key else self.short.get(key, []))


class _Vault:
    """One look at every page of the store, and what the pages say about each other."""

    def __init__(self, root: Path, conn: Connection) -> None:
        self.root, self.conn = root, conn
        self.source = trusted_views.source(conn, "store_pages")
        self.pages: dict[str, _Page] = {}
        self.by_id: dict[str, list[str]] = {}
        #: The pages by the path of the original that they file.
        self.filed: dict[str, list[str]] = {}
        self._now, self._before = _Names(), _Names()
        self._deleted: _Names | None = None
        self._census = trash_metadata.PlacementCensus(root)
        basis = note_types.Basis(root)
        kinds: dict[str | None, bool] = {}
        ids = ", ".join(f"frontmatter_json->>'$.{key}'" for key in memory_refs.IDENTITY_KEYS)
        wanted = " OR ".join("instr(frontmatter_json, ?)" for _ in _NEEDLES)
        for path, sha256, kind, fields, *values in conn.execute(
            "SELECT path, sha256, frontmatter_json->>'$.type', "  # noqa: S608 - fixed key names
            f"CASE WHEN {wanted} THEN frontmatter_json END, {ids} FROM {self.source} ORDER BY path", _NEEDLES,
        ):
            if kind not in kinds:
                kinds[kind] = basis.selects(str(kind or "").casefold(), note_types.raw)
            identity = memory_refs.read_identity(dict(zip(memory_refs.IDENTITY_KEYS, values, strict=True))).id
            self._add(_Page(path, sha256, identity, kind, json.loads(fields) if fields else None))
        self.ordered = list(self.pages)
        self.raw = {path for path, page in self.pages.items() if kinds[page.kind]}
        #: The neighbours of a page in its correction chain, both ways.
        self.chain: dict[str, set[str]] = {}
        #: For each `erase` value, the pages that point to a page, and the pages that a page points to.
        self.pointing: dict[str, dict[str, set[str]]] = {value: {} for value in page_fields.ERASES}
        self.pointed: dict[str, dict[str, set[str]]] = {value: {} for value in page_fields.ERASES}
        for page in self.pages.values():
            if page.fields is not None:
                self._link(page, page.fields)

    def _add(self, page: _Page) -> None:
        self.pages[page.path] = page
        self._now.add(page.path, page.path)
        if page.identity is not None:
            self.by_id.setdefault(page.identity, []).append(page.path)
        if page.fields is None:
            return
        for entry in page_lineage.entries(page.fields):
            earlier = entry.get(page_lineage.PATH_KEY) if isinstance(entry, dict) else entry
            if isinstance(earlier, str):
                self._before.add(earlier, page.path)
        if (original := originals.note_original(page.fields)) is not None:
            self.filed.setdefault(original, []).append(page.path)

    def _link(self, page: _Page, fields: dict[str, Any]) -> None:
        if page.path in self.raw:
            old = memory_refs.parse_memory_ref(fields.get(SUPERSEDES))
            near = list(self.by_id.get(old, ())) if old is not None else []
            for link in page_fields.carried_keys(fields.get(SUPERSEDED_BY)):
                near += self.named_by(page, link)[0]
            for other in near:
                if other in self.raw:
                    self.chain.setdefault(page.path, set()).add(other)
                    self.chain.setdefault(other, set()).add(page.path)
        for pointer in page_fields.ERASED_POINTERS:
            value = fields.get(pointer.field)
            if pointer.link_key is not None:
                value = value.get(pointer.link_key) if isinstance(value, dict) else None
            for link in page_fields.carried_keys(value):
                found, sure = self.named_by(page, link)
                for other in found:
                    self.pointing[pointer.erase].setdefault(other, set()).add(page.path)
                    if sure:
                        self.pointed[pointer.erase].setdefault(page.path, set()).add(other)

    def named_by(self, page: _Page, link: str) -> tuple[list[str], bool]:
        """The pages that ``link`` on ``page`` names, and whether it names them for certain.

        A page of the same deleted folder comes first, then a page that is there now, then one that moved away, then
        one in the Trash. An original's path stands for the pages that file it. A short link that several pages answer
        to is not certain.
        """
        target = link.strip()
        if target.startswith("[[") and target.endswith("]]"):
            target = target[2:-2].split("|", 1)[0].split("#", 1)[0]
        elif target.startswith("../"):
            target = posixpath.normpath(posixpath.join(posixpath.dirname(page.path), target))
        key = _key(target)
        here = self.filed.get(target) or self._now.find(key)
        found = [path for path in here if not self.pages[path].trashed]
        if page.trashed:
            item = _item(page.path)
            found = [path for path in (*here, *self._in_trash(key)) if _item(path) == item] or found
        found = found or self._before.find(key) or here or self._in_trash(key)
        return found, "/" in key or len(found) == 1

    def _in_trash(self, key: str) -> list[str]:
        """The deleted pages that had this name. Their own frontmatter, and any page's, still gives the old path."""
        if self._deleted is None:
            self._deleted = _Names()
            for path, page in self.pages.items():
                if page.trashed and (origin := self._census.origin(path)) is not None:
                    self._deleted.add(origin, path)
        return self._deleted.find(key)

    def below(self, folder: str) -> Iterator[str]:
        """The pages inside ``folder``."""
        prefix = f"{folder}/"
        for at in range(bisect_left(self.ordered, prefix), len(self.ordered)):
            if not self.ordered[at].startswith(prefix):
                return
            yield self.ordered[at]

    def all_fields(self, path: str) -> dict[str, Any]:
        (text,) = self.conn.execute(
            f"SELECT frontmatter_json FROM {self.source} WHERE path = ?", (path,)).fetchone()  # noqa: S608
        return json.loads(text) if text else {}


def _key(path: str) -> str:
    """What a link and a path compare by: inside the managed folder, without the page extension."""
    return managed_relative(path.replace("\\", "/").strip().lstrip("/")).removesuffix(".md")


def _item(path: str) -> tuple[str, ...]:
    """What one deletion put in the Trash: the day's folder and the entry in it."""
    return PurePosixPath(managed_relative(path)).parts[:3]


def read(
    root: Path, conn: Connection, named: str, *, opened: Callable[[str], bool] | None = None
) -> SourceSet:
    """The set of the Source that ``named`` names: a memory reference or id, or the path of one of its pages.

    Raises ``NotASource`` for a page that is none, and ``KeyError`` when the store holds no such page. ``opened`` tells
    which pages can be named: a page in an ``excluded`` folder cannot. It never makes the set smaller, because a removal
    that left such a copy would not be one.
    """
    vault = _Vault(Path(root), conn)
    target = _target(vault, named, opened)
    unit = _unit(vault, target.path)
    members = _closure(vault, unit)
    addresses = [url for path in sorted(unit) if isinstance(url := vault.all_fields(path).get("url"), str)]
    if _belongs(vault, unit):
        # The Source that a kept page belongs to stays, so its address can be saved and fetched as before.
        addresses = []
    for page in _filed_comments(vault, addresses):
        if page not in members and all(
            owner in members for owner in vault.pointing[page_fields.ERASE_WITH_LAST_OWNER].get(page, ())
        ):
            members |= _closure(vault, _unit(vault, page))
    copies = {path for member in members for path in vault.pointing[page_fields.ERASE_COPIED_TEXT].get(member, ())
              if member in vault.pointed[page_fields.ERASE_COPIED_TEXT].get(path, ())} - members
    files, shared = _originals(vault, members)
    # The further parts of a recording's text are copied too.
    parts = _loose_parts(vault, (*members, *copies))
    rewrites = []
    for path in sorted(copies):
        members.update(vault.below(_parts(path)))
        (body,) = conn.execute(f"SELECT body FROM {vault.source} WHERE path = ?", (path,)).fetchone()  # noqa: S608
        rewrites.append(PagePut(path, _without_copied_text(bytes(body))))
    assert target.identity is not None
    return SourceSet(
        Confirmed(
            reference=memory_refs.memory_ref(target.identity),
            pages={path: vault.pages[path].sha256 for path in sorted(members)},
            originals=files,
            addresses=tuple(dict.fromkeys(addresses)),
            rewrites=tuple(rewrites),
            expect={path: Expect(sha256=vault.pages[path].sha256) for path in copies},
            parts=parts,
        ),
        page=target.path,
        title=str(vault.all_fields(target.path).get("title") or PurePosixPath(target.path).stem),
        shared=shared,
        identities=frozenset(identity for path in members if (identity := vault.pages[path].identity) is not None),
    )


# The import of `extraction_parts` loads the media code, which the service must not load at its start. So each function
# that needs it imports it.


def _target(vault: _Vault, named: str, opened: Callable[[str], bool] | None) -> _Page:
    from .. import extraction_parts

    identity = memory_refs.parse_memory_ref(named) or memory_refs.normalize_id(named)
    paths = [named] if identity is None else vault.by_id.get(identity, [])
    paths = [path for path in paths if path in vault.pages and (opened is None or opened(path))]
    if not paths:
        raise KeyError(named)
    # A copy in the Trash carries the same id. The page that is in use stands for the Source.
    page = min((vault.pages[path] for path in paths), key=lambda page: (page.trashed, page.path))
    if (owner := extraction_parts.source_page_for(Path(page.path))) is not None:
        where = f": {owner.as_posix()}" if opened is None or opened(owner.as_posix()) else "."
        raise NotASource("this page is one part of a longer Source", f"Name the Source itself{where}")
    if page.path not in vault.raw:
        raise NotASource("this page is not a saved Source", "Delete any other page in the ordinary way.")
    if page.identity is None:
        # A page that an import filed has none, and nothing gives it one by itself.
        preview, apply = backfill_ids_route()
        raise NotASource(
            "this page has no memory reference yet",
            f"Preview {preview}, start it with {apply}, dry_run=false, the preview's plan_id and a why, then ask again.")
    return page


def _unit(vault: _Vault, path: str) -> set[str]:
    """A page with its whole correction chain and every copy of those pages, also in the Trash."""
    unit: set[str] = set()
    waiting = [path]
    while waiting:
        path = waiting.pop()
        if path not in unit:
            unit.add(path)
            identity = vault.pages[path].identity
            waiting += vault.chain.get(path, ())
            waiting += vault.by_id.get(identity, ()) if identity is not None else ()
    return unit


def _closure(vault: _Vault, unit: set[str]) -> set[str]:
    """Every page that goes with ``unit``: its parts, its retained texts, and what the registry's pointers add."""
    owners = vault.pointing[page_fields.ERASE_WITH_LAST_OWNER]
    members: set[str] = set()
    waiting = list(unit)
    while waiting:
        while waiting:
            path = waiting.pop()
            if path in members:
                continue
            members.add(path)
            waiting += vault.below(_parts(path))
            if (identity := vault.pages[path].identity) is not None:
                waiting += vault.below(compiled_history.history_dir(memory_refs.memory_ref(identity)))
            for child in vault.pointing[page_fields.ERASE_WITH_PARENT].get(path, ()):
                if path in vault.pointed[page_fields.ERASE_WITH_PARENT].get(child, ()):
                    waiting += _unit(vault, child)
        for named in {named for path in members
                      for named in vault.pointed[page_fields.ERASE_WITH_LAST_OWNER].get(path, ())} - members:
            kept = _unit(vault, named)
            if all(owner in members for page in kept for owner in owners.get(page, ())):
                waiting += kept
    return members


def _filed_comments(vault: _Vault, addresses: Iterable[str]) -> Iterator[str]:
    """The comments page of each address that its job filed and has not linked: only the job's record names it (D2)."""
    from .. import duplicates, link_acquisition, link_comments, state_paths

    if not (state_paths.vault_state_dir(vault.root) / link_acquisition.RECORDS).is_dir():
        return
    for canonical in {duplicates.canonical_url(address) for address in addresses} - {None}:
        record = link_acquisition.read_record(vault.root, link_comments.record_id(canonical))
        for page in link_comments.filed_pages(vault.root, record) if record is not None else ():
            if page in vault.pages and (
                record.get("page") or vault.all_fields(page).get("binary_sha256") == record["sha256"]
            ):
                yield page


def _belongs(vault: _Vault, unit: set[str]) -> bool:
    """Whether another Source, which stays, has these pages as its own."""
    parents = vault.pointed[page_fields.ERASE_WITH_PARENT]
    owners = vault.pointing[page_fields.ERASE_WITH_LAST_OWNER]
    return any({*parents.get(path, ()), *owners.get(path, ())} - unit for path in unit)


def _parts(path: str) -> str:
    from .. import extraction_parts

    return extraction_parts.folder_for(Path(path)).as_posix()


def _loose_parts(vault: _Vault, pages: Iterable[str]) -> dict[str, tuple[str, str | None]]:
    """The further parts of the pages' text that lie in a dot folder, where only the disk holds them."""
    from .. import extraction_parts

    parts: dict[str, tuple[str, str | None]] = {}
    with held_fs.acquire(projector.anchor(vault.root)).require() as filesystem:
        for page in pages:
            folder = vault.root / _parts(page)
            for entry in sorted(folder.iterdir()) if folder.is_dir() else ():
                rel = f"{_parts(page)}/{entry.name}"
                if rel in vault.pages or extraction_parts.part_number(entry) is None:
                    continue
                if (disk := projector.observe(filesystem, rel, keep_body=True)) is not None:
                    fields = parse_frontmatter((disk.body or b"").decode("utf-8", "replace"))[0]
                    parts[rel] = disk.sha256, memory_refs.read_identity(fields).id
    return dict(sorted(parts.items()))


def _without_copied_text(body: bytes) -> bytes:
    """A page that took its text from a removed Source, without that text. An original has its own text made again."""
    from .. import preserve, prior_extraction, transcript_links

    before = body.decode("utf-8")
    has_original = originals.note_original(parse_frontmatter(before)[0]) is not None
    return transcript_links.without_text_from(preserve.render_kept_extraction(
        before, field_lines=_TEXT_PENDING if has_original else (), text="", parts=None,
        prior_extractions=prior_extraction.links_of(before),
    )).encode("utf-8")


# ------------------------------------------------------------------------------------------------------------ originals


def _originals(vault: _Vault, members: set[str]) -> tuple[dict[str, str], dict[str, str]]:
    """The originals of ``members`` with their digests, and those whose bytes another Source files too.

    An original that another page files at the same path stays. The Trash's own record of a deleted item goes with it,
    because it holds a copy of the page's fields. ``members`` gains the pages that only describe a deleted original.
    """
    digests: dict[str, set[str]] = {}
    bindings: dict[str, originals.BinaryBinding] = {}
    for path, page in vault.pages.items():
        if page.fields is not None and (binding := originals.binary_binding(page.fields)) is not None:
            bindings[path] = binding
            digests.setdefault(binding.sha256, set()).add(path)
    bound: dict[str, str] = {}
    # A page that is in use comes last, so that it speaks for a path that its copy in the Trash also names.
    for path in sorted(members, key=lambda path: (not vault.pages[path].trashed, path)):
        if (fields := vault.pages[path].fields) is not None and (original := originals.note_original(fields)):
            bound[trash_metadata.retired_payload(fields) or original] = path
    rows = _rows(vault.conn, paths=bound, digests={
        bindings[path].sha256 for path in members if path in bindings})
    files: dict[str, str] = {}
    for original, path in bound.items():
        binding = bindings.get(path)
        in_trash = trash_metadata.is_inside_trash(original)
        # A page in the Trash still names its old path, so it keeps no file that is there now.
        if any(other not in members and (in_trash or not vault.pages[other].trashed)
               for other in vault.filed.get(original, ())):
            continue
        if original in rows:
            if not vault.pages[path].trashed or (binding is not None and binding.sha256 == rows[original]):
                files[original] = rows[original]
        elif binding is not None and (in_trash or not vault.pages[path].trashed):
            if (vault.root / original).is_file():
                raise OpError("REMOVAL_NOT_READY", "the store has not recorded one of its files yet",
                              "Nothing was removed. Ask again in a minute.")
            files[original] = binding.sha256
    wanted = {bindings[path].sha256 for path in members if path in bindings}
    claimed = {payload for path, page in vault.pages.items() if path not in members and page.fields is not None
               and (payload := trash_metadata.retired_payload(page.fields)) is not None}
    # An original that was deleted alone lies in the Trash under its digest, with a page that has no id of its own.
    alone = {bindings[path].path: path for digest in wanted for path in digests[digest]
             if path not in members and vault.pages[path].trashed and vault.pages[path].identity is None}
    for original in (*rows, *alone):
        if original in files or original in claimed or not trash_metadata.is_inside_trash(original):
            continue
        sha256 = rows.get(original) or bindings[alone[original]].sha256
        beside = [path for path in originals.companion_paths(original) if path in vault.pages]
        if not beside:
            # A deleted page that does not lie beside its original can still be the one that files it.
            beside = [path for path in digests[sha256] if vault.pages[path].trashed]
        if all(path in members or vault.pages[path].identity is None for path in beside):
            files[original] = sha256
            members.update(beside)
    for path in (*members, *files):
        if trash_metadata.is_inside_trash(path):
            files.update(_records(vault, path, members, files))
    shared = {}
    others = _rows(vault.conn, paths=(), digests=set(files.values()))
    for original, digest in files.items():
        also = sorted(digests.get(digest, set()) - members) or sorted(
            path for path, sha256 in others.items() if sha256 == digest and path not in files)
        if also:
            shared[original] = also[0]
    return dict(sorted(files.items())), shared


def _rows(conn: Connection, *, paths: Iterable[str], digests: set[str]) -> dict[str, str]:
    """The store's records of originals at these paths or with these bytes."""
    return dict(conn.execute(
        "SELECT path, sha256 FROM store_binaries WHERE path IN (SELECT value FROM json_each(?)) "
        "UNION SELECT path, sha256 FROM store_binaries WHERE sha256 IN (SELECT value FROM json_each(?))",
        (json.dumps(list(paths)), json.dumps(sorted(digests))),
    ))


def _records(vault: _Vault, path: str, members: set[str], files: dict[str, str]) -> dict[str, str]:
    """The record that the Trash keeps of this deleted item alone. A deleted folder's record stays with the folder."""
    item = path
    if path.endswith(".md"):
        # A page that moved with its original has the record under the original's name.
        original = path.removesuffix(".md")
        if original in files or (PurePosixPath(original).suffix and originals.sidecar_key(original) == path):
            item = original
    names = [item + trash_metadata.METADATA_SUFFIX, path + trash_metadata.METADATA_SUFFIX]
    return _rows(vault.conn, paths=names, digests=set())

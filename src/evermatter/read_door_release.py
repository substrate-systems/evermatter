"""Check the evidence for the pages in a search or recall before the reply can leave."""

from __future__ import annotations

import json
import posixpath
from collections import defaultdict
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from . import (
    context_refs,
    context_views,
    kbdir,
    memory_refs,
    page_ids,
    page_names,
    reply_judge,
    semantic_units,
    structured_collections,
)
from .governance import egress
from .governance.bridges import _MARKDOWN_LINK_RE
from .vault import VaultPathError, iter_markdown_links, resolve_under_vault, wikilink_lookup_stages

# A link that names more pages than this gets no decision, so that one common file name costs no thousand lookups.
_NAMESAKES = 32


class _Told(str):
    """A name in ordinary text or in a row. It shows no page, so the release step decides on each page that it can mean."""


class _Link(_Told):
    """The target of a Markdown link or a path in a row: from the vault's root, or from the folder of the page that holds
    it."""


def _names(value: Any, at: tuple[str, ...] = (), *, literal: bool = False) -> Iterator[tuple[str, str]]:
    """Page names at the place they appear. One that the reply does not show as a page, but only tells of, is ``_Told``."""
    if isinstance(value, dict):
        for key, child in value.items():
            field = tuple(part for part in at if part != "[]")
            row_values = (key == "values" and field in (("records", "entries", "rows"), ("subject_records", "entries", "newest"))
                          or key in ("units", "unresolved_units") and field in (
                              ("records", "entries"), ("subject_records", "entries")))
            if field == ("generation",) and key in reply_judge._STATE_FIELDS:  # noqa: SLF001 - recall schema
                continue
            if isinstance(child, str) and egress._matches_project_anchor_shape(child) and (  # noqa: SLF001
                    field in (("map", "items"), ("turn_slice", "items")) and key == "ref"
                    and value.get("kind") == context_views.KIND_ANCHOR and not value.get("path")
                    or (*field, key) == ("relevant_due_refs", "anchor")
                    or (*field, key) == ("relevant_due_more", "items", "anchor")):
                continue  # a project, which has no page of its own
            if key == "ref" and reply_judge.is_save_reference(
                "$" + "".join(part if part == "[]" else f".{part}" for part in at), child,
            ):
                continue
            yield from _names(child, (*at, key), literal=literal or row_values)
    elif isinstance(value, list):
        for child in value:
            yield from _names(child, (*at, "[]"), literal=literal)
    elif isinstance(value, str) and value:
        key = next((part for part in reversed(at) if part != "[]"), "")
        place = "$.reply" + "".join(part if part == "[]" else f".{reply_judge.name(part)}" for part in at)
        reference = bool(context_refs.ARTIFACT_REFERENCE_TOKEN.fullmatch(value) and context_refs.parse_ref(value))
        typed = not literal and (reply_judge.names_a_page(key, value) or key in egress._WORKING_SET_STRICT_PATH_FIELDS  # noqa: SLF001
                                 or key in egress._WORKING_SET_PATH_LIST_FIELDS or key == "seed")  # noqa: SLF001
        # nosemgrep: ep-word-membership -- the reply's own fields that hold a page name, fixed by its schema.
        if typed and (reference or page_ids.is_page_id(value) or key in ("anchor", "path", "ref", "seed")
                      or egress._is_page_shaped(value)):  # noqa: SLF001
            yield place, value
        else:
            if literal and (egress._is_markdown_path(value)  # noqa: SLF001
                            or kbdir.managed_split(value, layout=kbdir.Layout.NESTED) is not None):
                yield place, _Told(value) if "://" in value else _Link(value)
            for token in context_refs.ARTIFACT_REFERENCE_TOKEN.findall(value):
                if not token.startswith("[["):
                    token = token.rstrip(".,:;!?")  # the punctuation of the sentence around a reference
                    if _key(token) == _key(context_views.TOPIC_REF_PREFIX):
                        continue  # the map says how such a reference is written, and names no domain in it
                yield place, _Told(token)
            for link in iter_markdown_links(_MARKDOWN_LINK_RE, value):
                target = link[1].strip().removeprefix("<").removesuffix(">")
                if "://" not in target and egress._is_markdown_path(target.partition("#")[0]):  # noqa: SLF001
                    yield place, _Link(target)


def _key(value: str) -> str:
    return context_refs.stored(value.strip())


def _meant(reference: str) -> tuple[str | None, str | None]:
    """The id or the path of the page or the collection that a reference leads to. A view of many pages has neither."""
    view = context_views.parse_view_ref(reference)
    if view is not None:
        return _meant(_key(view.key)) if view.kind == context_views.PROFILE_ANCHOR else (None, None)
    base = reference.removeprefix("plan:").partition("#")[0]
    row = structured_collections.parse_row_ref(base)
    identity = row[1] if row is not None else memory_refs.parse_memory_ref(base)
    return identity, None if identity else egress._strip_identifier_prefix(base)  # noqa: SLF001


def _answering(connection: Any, source: str, test: str, keys: Iterable[str]) -> dict[str, list[str]]:
    """The pages that answer to each key, and of no key more than one page above the limit of namesakes. ``w.value`` is
    the key in the ``test``. One statement asks for all of them, so a page with many links costs no more of them."""
    return {key: json.loads(paths) for key, paths in connection.execute(
        f"SELECT w.value, (SELECT json_group_array(path) FROM (SELECT path FROM {source} WHERE {test}"  # noqa: S608
        f" LIMIT {_NAMESAKES + 1})) FROM json_each(?) w", (json.dumps(list(keys)),))}


def _named_ids(value: Any) -> Iterator[tuple[str, str]]:
    if isinstance(value, dict):
        if isinstance(reference := value.get("ref"), str) and page_ids.is_page_id(short := value.get("id")):
            yield _key(reference), short
        for key, item in value.items():
            if key != "values":
                yield from _named_ids(item)
    elif isinstance(value, list):
        for item in value:
            yield from _named_ids(item)


class Records:
    """The paths and versions the engine recorded, checked with the door's own store view."""

    def __init__(self) -> None:
        self.paths: set[str] = set()
        # The pages that the reply only tells of, or that a link in it can name too. The door decides on each.
        self.beside: set[str] = set()
        # Whether the store took a commit between the request and this check, which can explain a fault.
        self.moved = False
        self.by_name: dict[str, set[str]] = defaultdict(set)
        self.collections: dict[str, str] = {}
        self.whole: set[str] = set()
        self.files: set[str] = set()
        self.datasets: dict[str, str] = {}
        self.item_ids: dict[str, str] = {}
        self.row_paths: dict[str, str] = {}
        self.faults: list[str] = []

    def resolve(self, value: str, prose: dict[str, tuple[str, ...]]) -> set[str]:
        view = context_views.parse_view_ref(value)
        if view is not None:
            return self.resolve(_key(view.key), prose) if view.kind == context_views.PROFILE_ANCHOR else set()
        if value in self.paths:
            return {value}
        if value in self.row_paths:
            return {self.row_paths[value]}
        if egress._matches_plan_anchor_shape(value):  # noqa: SLF001 - the compiler's plan reference spelling
            return self.resolve(value.removeprefix("plan:").partition("#")[0], prose)
        if value in self.by_name:
            return self.by_name[value]
        if value.startswith("[[") and value.endswith("]]"):
            target, _ = egress._unwrap_reference(value)  # noqa: SLF001 - the release filter's link spelling
            # The writer's own words name the place in the page, and Python decides on the page alone.
            return set(prose.get(target, ())) or {path for path in page_names.path_spellings(target) if path in self.paths}
        base, sep, fragment = value.partition("#")
        if sep:
            if semantic_units.is_unit_anchor_shaped(fragment):
                return set()
            return self.resolve(base, prose)
        target, _ = egress._unwrap_reference(egress._strip_identifier_prefix(value))  # noqa: SLF001
        if not memory_refs.has_ref_prefix(value) and not page_ids.is_page_id(value):
            return {path for path in page_names.path_spellings(target) if path in self.paths}
        return set()

    def _linked(self, root: Path, names: set[str]) -> tuple[dict[str, tuple[str, ...]], set[str]]:
        """The recorded pages that each link names, or the one page without a record that it names. And the links without
        a decision: the names of a saved page are still to come, or too many pages share the name.

        The store that the engine read decides. A link that several pages answer to, or none, shows no page."""
        stages = {name: wikilink_lookup_stages(name) for name in names}
        asked: dict[str, set[str]] = defaultdict(set)
        for axis, key in (stage for steps in stages.values() for stage in steps):
            asked[axis].add(key)
        from .governance import trusted_views
        from .vault_store import read as store_read

        named: dict[str, tuple[str, ...]] = {}
        undecided: set[str] = set()
        if not names:
            return named, undecided
        with store_read.snapshot(root) as view:
            behind = _behind(view.connection)
            keys, former = (trusted_views.source(view.connection, table) for table in ("wikilink_keys", "prior_paths"))
            pages = {axis: _answering(view.connection, keys, f"{axis}_key = w.value", wanted) for axis, wanted in asked.items()}
            # A page that was moved keeps its former path and file name, and claims them before any other page.
            moved = _answering(
                view.connection, former, "prior_stem = w.value OR prior_path IN (w.value, w.value || '.md')", asked["path"])
            for name, stages_of_one in stages.items():
                spelled = [key for axis, key in stages_of_one if axis == "path"]
                steps = [[path for key in spelled for path in moved[key]], *(pages[axis][key] for axis, key in stages_of_one)]
                if not any(steps):  # a file that the store holds no page of
                    steps.append([path for key in spelled for path in (key, f"{key}.md")
                                  if egress._is_safe_relative_path(path) and (root / path).is_file()])  # noqa: SLF001
                every = {path for step in steps for path in step}
                first = set(next(filter(None, steps), ()))
                if any(len(step) > _NAMESAKES for step in steps) or behind and not every & self.paths:
                    undecided.add(name)
                else:
                    named[name] = tuple(every & self.paths or (first if len(first) == 1 else ()))
                    self.beside |= every - self.paths
        return named, undecided

    def _tell(self, root: Path, names: set[str]) -> set[str]:
        """Keep each page or file that these paths and references can mean, for the door to decide on: the text does not
        say which page holds a link. The answer is the references without a decision, because a page is still to come."""
        from .governance import trusted_views
        from .vault_store import read as store_read

        if not names:
            return set()
        paths: set[str] = set()
        ids: dict[str, set[str]] = defaultdict(set)
        for name in names:
            if isinstance(name, _Link):
                targets = {posixpath.normpath(text.lstrip("/")) for text in (name, unquote(name.partition("#")[0]))}
                paths.update(posixpath.normpath(posixpath.join(posixpath.dirname(path), target))
                             for path in self.paths for target in targets)
            else:
                identity, path = _meant(_key(name))
                if identity is not None:
                    ids[identity].add(name)
                targets = {path} if path else set()
            paths.update(spelling for target in targets for spelling in page_names.path_spellings(target))
        every = [path for path in paths if egress._is_safe_relative_path(path)]  # noqa: SLF001
        if not every and not ids:
            return set()  # Views of many pages, such as the map: no single page to look up.
        with store_read.snapshot(root) as view:
            connection = view.connection
            keys, owners = (trusted_views.source(connection, table) for table in ("wikilink_keys", "identities"))
            there = {path for path, in connection.execute(
                f"SELECT path FROM {keys} WHERE path IN (SELECT value FROM json_each(?))", (json.dumps(every),))}  # noqa: S608
            owned = _answering(connection, owners, "exomem_id = w.value", ids)
            if ids and _has_collections(connection):
                for identity, path in connection.execute(
                        "SELECT collection_id, manifest_path FROM collections"
                        " WHERE collection_id IN (SELECT value FROM json_each(?))", (json.dumps(list(ids)),)):
                    owned[identity].append(path)
            behind = _behind(connection)
        there.update(path for path in every if path not in there and (root / path).is_file())
        self.beside |= there.union(*owned.values()) - self.paths
        return {name for identity, of_one in ids.items() for name in of_one
                if len(owned[identity]) > _NAMESAKES or behind and not owned[identity]}

    def check(self, root: Path, reply: dict[str, Any], logged: list[str] | None = None, *,
              search: bool = False) -> tuple[str, ...]:
        """Every displayed identity needs evidence. For a search, each hit must name the page its row logs."""
        from .read_door_serve import Pass

        named = list(_names(reply))
        prose, told = set(), set()
        for _, name in named:
            if name.startswith("[[") and name.endswith("]]"):
                target, _ = egress._unwrap_reference(name)  # noqa: SLF001
                if isinstance(name, _Told) and context_refs.parse_ref(target) is not None:
                    told.add(target)
                elif target and not any(path in self.paths for path in page_names.path_spellings(target)):
                    prose.add(target)
            elif isinstance(name, _Told):
                told.add(name)
        # Match rendered titles against the names in the store, never against a title the engine put in the reply.
        resolved, unresolved = self._linked(root, prose)
        unresolved |= self._tell(root, {name for name in told if not self.resolve(_key(name), {})})
        faults = list(self.faults)
        if search and logged is None:
            faults.append("$.intents.query_log.hits:unrecorded")
        for place, name in named:
            if isinstance(name, _Told):
                continue  # The door decides on the pages that it can mean, and what means none shows none.
            target = context_views.parse_view_ref(name)
            if target is not None and (target.kind != context_views.PROFILE_ANCHOR
                                       or egress._matches_project_anchor_shape(target.key)):  # noqa: SLF001
                continue
            paths = self.resolve(_key(name), resolved)
            if not paths or not paths <= self.paths:
                # A link that no single page answers to shows none.
                if (name.startswith("[[") and not paths and egress._unwrap_reference(name)[0] in prose  # noqa: SLF001
                        and not context_refs.parse_ref(name[2:-2])):
                    continue
                faults.append(f"{place}:unrecorded")
        for reference, short in _named_ids(reply):
            if self.item_ids.get(reference, short) != short or self.resolve(reference, resolved) != self.resolve(short, resolved):
                faults.append("$.reply:identity")
        if logged is not None:
            hits = reply.get("hits", [])
            if not isinstance(hits, list) or len(logged) != len(hits):
                faults.append("$.reply.hits:unrecorded")
            else:
                for hit, path in zip(hits, logged, strict=True):
                    # A unit bears its own reference, which its record holds, and the path of its page.
                    keys = (("unit_ref",) if isinstance(hit, dict) and hit.get("result_type") == "semantic_unit"
                            else ("path", "ref", "id"))
                    names = [hit[key] for key in keys if hit.get(key)] if isinstance(hit, dict) else []
                    if not names or any(not isinstance(name, str) or self.resolve(_key(name), resolved) != {path}
                                        for name in names):
                        faults.append("$.reply.hits[]:unrecorded")
                    if path in self.files and path not in self.whole:
                        faults.append("$.reply.hits[]:release_level")
                    if path in self.datasets and self.datasets[path] not in self.paths:
                        faults.append("$.reply.hits[]:unrecorded")
        if faults and self.moved:
            # A commit during the request may be why a record is missing, or not. So the counts name it by itself.
            raise Pass("unrecorded_moved")
        if not faults and unresolved:
            # An unknown bare link cannot explain a definite missing record elsewhere.
            raise egress.WorkingSetResolutionUnavailable("the store has no decision on a link yet")
        return tuple(dict.fromkeys(faults))


def _short_ids(value: Any) -> Iterator[str]:
    """The short page ids of the hits of a search."""
    hits = value.get("hits") if isinstance(value, dict) else None
    for hit in hits if isinstance(hits, list) else ():
        if isinstance(hit, dict) and page_ids.is_page_id(hit.get("id")):
            yield hit["id"]


def _part_of(root: Path, path: str) -> str | None:
    """The page whose text goes on in the file at ``path``, or None. The store owns no such file, only its page."""
    from . import extraction_parts

    if (page := extraction_parts.source_page_for(Path(path))) is None or extraction_parts.part_number(Path(path)) is None:
        return None
    try:
        file, _ = resolve_under_vault(root, path)
        return page.as_posix() if file.is_file() else None
    except (VaultPathError, ValueError, OSError):
        return None


def _behind(connection: Any) -> bool:
    """Whether the names of a saved page are still to come."""
    return connection.execute("SELECT 1 FROM store_derivation_queue WHERE operation = 'derive' LIMIT 1").fetchone() is not None


def _has_collections(connection: Any) -> bool:
    return connection.execute(
        "SELECT 1 FROM sqlite_schema WHERE name = 'collections' AND type = 'table'").fetchone() is not None


def _rows(connection: Any, wanted: Iterable[tuple[str, str]]) -> dict[tuple[str, str], tuple[int, str]]:
    """The version and the payload hash of each row that is there, by its collection and key."""
    return {(collection, key): (version, payload_hash) for collection, key, version, payload_hash in connection.execute(
        "SELECT i.collection_id, i.item_key, i.row_version, i.payload_hash FROM json_each(?) w"
        " JOIN items i ON i.collection_id = json_extract(w.value, '$[0]')"
        " AND i.item_key = json_extract(w.value, '$[1]')", (json.dumps(list(wanted)),))}


def read(root: Path, answer: Any, *, before: tuple[int, int] | None = None,
         due_rows: Iterable[dict[str, Any]] = ()) -> Records:
    """Check record revisions in one current snapshot. ``before`` are the store's commits before the engine was asked
    (``read_door_search.commits``). The engine tells the second of the two, the commit of a collection."""
    from . import read_door_search
    from .collection_store import tokens
    from .vault_store import read as store_read

    found = Records()
    by_path: dict[str, list[Any]] = defaultdict(list)
    reviewed = {_key(row["ref"]): row for row in due_rows}
    for record in answer.records:
        path = record.get("path") if isinstance(record, dict) else None
        if not isinstance(path, str) or not egress._is_safe_relative_path(path):  # noqa: SLF001
            found.faults.append("$.records[].path:unrecorded")
        else:
            by_path[path].append(record)
    if type(answer.revision) is not int:
        found.faults.append("$.records:revision")
        return found
    if not by_path:
        if before is not None and answer.revision < before[1]:
            found.faults.append("$.records:revision")
        return found
    with store_read.snapshot(root) as view:
        connection = view.connection
        now = read_door_search.commits_in(view)
        found.moved = before is not None and before != now
        if not (before[1] if found.moved else now[1]) <= answer.revision <= now[1]:
            found.moved = False  # no commit of this request explains such an answer
            found.faults.append("$.records:revision")
        wanted = json.dumps(list(by_path))
        page_rows = connection.execute(
            "SELECT p.path, p.revision, i.exomem_id, m.sha256"
            " FROM json_each(?) w JOIN store_pages p ON p.path = w.value"
            " LEFT JOIN identities i ON i.path = p.path AND i.status = 'valid'"
            " AND NOT EXISTS (SELECT 1 FROM identities twin WHERE twin.exomem_id = i.exomem_id"
            " AND twin.status = 'valid' AND twin.path != i.path)"
            " LEFT JOIN store_manifest m ON m.path = p.path", (wanted,))
        pages = {path: (revision, identity, digest) for path, revision, identity, digest in page_rows}
        collections = {path: (identity, generation) for path, identity, generation in connection.execute(
            "SELECT c.manifest_path, c.collection_id, c.generation"
            " FROM json_each(?) w JOIN collections c ON c.manifest_path = w.value", (wanted,))} if _has_collections(connection) else {}
        # A row that cites a page bears its key and its own version, beside the record of its collection.
        citing = _rows(connection, {
            (collection[0], unit) for path, collection in collections.items() for record in by_path[path]
            if isinstance(unit := record.get("unit"), str)}) if collections else {}
        for path, records in by_path.items():
            collection = collections.get(path)
            page = pages.get(path)
            card = view.page_meta(f"{path}.md") if page is None and not egress._is_markdown_path(path) else None  # noqa: SLF001
            if collection is not None:
                identity, revision = collection
                found.collections[identity] = path
                digest = None
            elif page is not None:
                revision, identity, digest = page
            elif card is not None or kbdir.managed_split(path) is None:
                # Search records a dataset by its original and the revision of its companion page.
                # The record of a note outside the managed folder bears the store commit that the engine read.
                revision, identity, digest = (card.revision if card else answer.revision), None, None
                if card is not None:
                    found.datasets[path] = f"{path}.md"
                if card or not egress._is_markdown_path(path):  # noqa: SLF001
                    found.files.add(path)
                try:
                    file, _ = resolve_under_vault(root, path)
                    if card is None and not file.is_file():
                        revision = None
                except (VaultPathError, ValueError, OSError):
                    revision = None
            elif _part_of(root, path) in by_path:
                # A further part of a long extraction has no commit of its own. It can leave only beside its page.
                revision, identity, digest = 0, None, None
            else:
                revision, identity, digest = None, None, None
            if revision is None:
                found.faults.append("$.records[].path:unrecorded")
                continue
            of_rows = [(identity, str(record.get("unit"))) in citing for record in records]
            rows, records = ([record for record, is_row in zip(records, of_rows, strict=True) if is_row is wanted_row]
                             for wanted_row in (True, False))
            if any(type(record.get("revision")) is not int or record["revision"] != revision for record in records) or any(
                    record.get("revision") != citing[identity, record["unit"]][0] for record in rows):
                found.faults.append("$.records[].revision:value")
                continue
            if not records:
                found.faults.append("$.records[].path:unrecorded")
                continue
            found.paths.add(path)
            for record in rows:  # a row can stand in the reply with its short id alone
                key = record["unit"]
                found.by_name[page_ids.part_id(key, tokens.item_version(identity, key, *citing[identity, key]))].add(path)
            if any(record.get("whole") is True for record in records):
                found.whole.add(path)
            if identity and memory_refs.normalize_id(identity):
                found.by_name[_key(memory_refs.memory_ref(identity))].add(path)
            if digest:
                found.by_name[page_ids.page_id(identity, path, digest)].add(path)
            for record in records:
                unit = record.get("unit")
                if not isinstance(unit, str):
                    found.faults.append("$.records[].unit:unrecorded")
                    continue
                parent, sep, _ = unit.partition("#")
                same_page = (parent == path or egress._strip_identifier_prefix(parent) == path  # noqa: SLF001
                             or identity is not None and memory_refs.parse_memory_ref(parent) == identity)
                if (due := reviewed.get(_key(unit))) is not None and due["path"] == path:
                    found.by_name[_key(unit)].add(path)
                    if due["id"] is not None:
                        found.by_name[due["id"]].add(path)
                        found.item_ids[_key(unit)] = due["id"]
                elif sep and same_page:
                    found.by_name[_key(unit)].add(path)
                elif not same_page and unit != identity:
                    found.faults.append("$.records[].unit:unrecorded")
        wanted_rows = {
            (row[1], row[2]): _key(reference)
            for _, reference in _names(answer.reply)
            if (row := structured_collections.parse_row_ref(reference)) is not None and row[1] in found.collections
        }
        if wanted_rows:
            for (collection, key), (revision, payload_hash) in _rows(connection, wanted_rows).items():
                reference, path = wanted_rows[collection, key], found.collections[collection]
                short = page_ids.part_id(key, tokens.item_version(collection, key, revision, payload_hash))
                found.row_paths[reference] = path
                found.by_name[short].add(path)
                found.item_ids[reference] = short
    if any(short not in found.by_name for short in _short_ids(answer.reply)):
        # A search names a hit by its file, which waits for the last save or was edited since. The door reads it too.
        for path in found.paths - set(found.collections.values()):
            if (held := page_names.read_identity(root, path)) is not None:
                found.by_name[held.id].add(path)
    return found

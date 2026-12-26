"""Check the evidence for the pages in a search or recall before the reply can leave."""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from . import (
    context_refs, context_views, kbdir, memory_refs, page_ids, page_names, reply_judge, semantic_units,
    structured_collections,
)
from .governance import egress
from .governance.bridges import _MARKDOWN_LINK_RE
from .vault import iter_markdown_links, split_wikilink_target


def _names(value: Any, at: tuple[str, ...] = (), *, literal: bool = False) -> Iterator[tuple[str, str]]:
    """Page names at the place they appear, including typed links and links in prose."""
    if isinstance(value, dict):
        for key, child in value.items():
            field = tuple(part for part in at if part != "[]")
            row_values = (key == "values" and field in (("records", "entries", "rows"), ("subject_records", "entries", "newest"))
                          or key in ("units", "unresolved_units") and field in (
                              ("records", "entries"), ("subject_records", "entries")))
            if field == ("generation",) and key in reply_judge._STATE_FIELDS:  # noqa: SLF001 - recall schema
                continue
            if (field in (("map", "items"), ("turn_slice", "items")) and key == "ref"
                    and value.get("kind") == context_views.KIND_ANCHOR and not value.get("path")
                    and isinstance(child, str) and egress._matches_project_anchor_shape(child)):  # noqa: SLF001
                continue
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
        if reference or page_ids.is_page_id(value) and typed or (typed and (
            key in ("anchor", "path", "ref", "seed") or egress._is_page_shaped(value)  # noqa: SLF001
        )) or literal and (egress._is_markdown_path(value)  # noqa: SLF001
                           or kbdir.managed_split(value, layout=kbdir.Layout.NESTED) is not None):
            yield place, value
        else:
            for token in context_refs.ARTIFACT_REFERENCE_TOKEN.findall(value):
                yield place, token
            for link in iter_markdown_links(_MARKDOWN_LINK_RE, value):
                target = link[1].strip().removeprefix("<").removesuffix(">")
                if "://" not in target and egress._is_markdown_path(target.partition("#")[0]):  # noqa: SLF001
                    yield place, target


def _key(value: str) -> str:
    return context_refs.stored(value.strip())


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
            paths = set(prose.get(target, ())) or {path for path in page_names.path_spellings(target) if path in self.paths}
            fragment = unquote(split_wikilink_target(value)[1].removeprefix("#"))
            if semantic_units.is_unit_anchor_shaped(fragment):
                units = {path for ref, recorded in self.by_name.items() if unquote(ref.partition("#")[2]) == fragment
                         for path in recorded}
                return paths if paths <= units else set()
            return paths
        base, sep, fragment = value.partition("#")
        if sep:
            if semantic_units.is_unit_anchor_shaped(fragment):
                return set()
            return self.resolve(base, prose)
        target, _ = egress._unwrap_reference(egress._strip_identifier_prefix(value))  # noqa: SLF001
        if not memory_refs.has_ref_prefix(value) and not page_ids.is_page_id(value):
            return {path for path in page_names.path_spellings(target) if path in self.paths}
        return set()

    def check(self, root: Path, reply: dict[str, Any], logged: list[str] | None = None, *,
              search: bool = False) -> tuple[str, ...]:
        """Every displayed identity needs evidence. For a search, each hit must name the page its row logs."""
        from . import find, vault

        named = list(_names(reply))
        prose = set()
        for _, name in named:
            if name.startswith("[[") and name.endswith("]]"):
                target, _ = egress._unwrap_reference(name)  # noqa: SLF001
                if target and not any(path in self.paths for path in page_names.path_spellings(target)):
                    prose.add(target)
        # Match rendered titles against the name resolver, never against a title the engine put in the reply.
        try:
            resolved = egress._resolved_prose_names(root, prose)  # noqa: SLF001
        except egress.WorkingSetResolutionUnavailable:
            resolved = {}
        unresolved = prose - resolved.keys()
        if unresolved:
            resolver = find.borrow_query_resolver(root, schedule_rebuild=False)
            if resolver is not None:
                for name in unresolved:
                    resolved[name] = tuple(vault.wikilink_candidate_paths(name, root, resolver))
                unresolved = set()
        faults = list(self.faults)
        if search and logged is None:
            faults.append("$.intents.query_log.hits:unrecorded")
        for place, name in named:
            target = context_views.parse_view_ref(name)
            if target is not None and (target.kind != context_views.PROFILE_ANCHOR
                                       or egress._matches_project_anchor_shape(target.key)):  # noqa: SLF001
                continue
            paths = self.resolve(_key(name), resolved)
            if not paths or not paths <= self.paths:
                # A bare authored wikilink to nowhere shows no page. A file-shaped link needs a decision.
                if (name.startswith("[[") and not paths and not egress._is_page_shaped(name[2:-2])  # noqa: SLF001
                        and not semantic_units.is_unit_anchor_shaped(split_wikilink_target(name)[1].removeprefix("#"))
                        and not context_refs.parse_ref(name[2:-2])):
                    continue
                faults.append(f"{place}:unrecorded")
        for reference, short in _named_ids(reply):
            if self.item_ids.get(reference, short) != short or self.resolve(reference, resolved) != self.resolve(short, resolved):
                faults.append("$.reply:identity")
        if logged is not None:
            hits = reply.get("hits")
            if not isinstance(hits, list) or len(logged) != len(hits):
                faults.append("$.reply.hits:unrecorded")
            else:
                for hit, path in zip(hits, logged, strict=True):
                    names = [hit[key] for key in ("path", "ref", "id") if hit.get(key)] if isinstance(hit, dict) else []
                    if not names or any(not isinstance(name, str) or self.resolve(_key(name), resolved) != {path}
                                        for name in names):
                        faults.append("$.reply.hits[]:unrecorded")
                    if path in self.files and path not in self.whole:
                        faults.append("$.reply.hits[]:release_level")
                    if path in self.datasets and self.datasets[path] not in self.paths:
                        faults.append("$.reply.hits[]:unrecorded")
        if not faults and unresolved:
            # An unknown bare link cannot explain a definite missing record elsewhere.
            raise egress.WorkingSetResolutionUnavailable("a link has no decision from the full vault resolver")
        return tuple(dict.fromkeys(faults))


def read(root: Path, answer: Any, *, before: int | None = None, due_rows: Iterable[dict[str, Any]] = ()) -> Records:
    """Check record revisions in one current snapshot. A concurrent commit needs a new attempt."""
    from .read_door_serve import Pass
    from .collection_store import tokens
    from .vault import VaultPathError, resolve_under_vault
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
        if before is not None and answer.revision < before:
            found.faults.append("$.records:revision")
        return found
    with store_read.snapshot(root) as view:
        if view.revision != answer.revision:
            if before is not None and before <= answer.revision < view.revision:
                raise Pass("store_moved")
            found.faults.append("$.records:revision")
            return found
        connection = view.connection
        wanted = json.dumps(list(by_path))
        page_rows = connection.execute(
            "SELECT p.path, p.revision, i.exomem_id, m.sha256"
            " FROM json_each(?) w JOIN store_pages p ON p.path = w.value"
            " LEFT JOIN identities i ON i.path = p.path AND i.status = 'valid'"
            " AND NOT EXISTS (SELECT 1 FROM identities twin WHERE twin.exomem_id = i.exomem_id"
            " AND twin.status = 'valid' AND twin.path != i.path)"
            " LEFT JOIN store_manifest m ON m.path = p.path", (wanted,))
        pages = {path: (revision, identity, digest) for path, revision, identity, digest in page_rows}
        has_collections = connection.execute(
            "SELECT 1 FROM sqlite_schema WHERE name = 'collections' AND type = 'table'").fetchone()
        collections = {path: (identity, generation) for path, identity, generation in connection.execute(
            "SELECT c.manifest_path, c.collection_id, c.generation"
            " FROM json_each(?) w JOIN collections c ON c.manifest_path = w.value", (wanted,))} if has_collections else {}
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
                revision, identity, digest = (card.revision if card else view.revision), None, None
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
            else:
                revision, identity, digest = None, None, None
            if revision is None:
                found.faults.append("$.records[].path:unrecorded")
                continue
            if any(type(record.get("revision")) is not int or record["revision"] != revision for record in records):
                found.faults.append("$.records[].revision:value")
                continue
            found.paths.add(path)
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
            for collection, key, revision, payload_hash in connection.execute(
                "SELECT i.collection_id, i.item_key, i.row_version, i.payload_hash FROM json_each(?) w"
                " JOIN items i ON i.collection_id = json_extract(w.value, '$[0]')"
                " AND i.item_key = json_extract(w.value, '$[1]')", (json.dumps(list(wanted_rows)),)):
                reference, path = wanted_rows[collection, key], found.collections[collection]
                short = page_ids.part_id(key, tokens.item_version(collection, key, revision, payload_hash))
                found.row_paths[reference] = path
                found.by_name[short].add(path)
                found.item_ids[reference] = short
    return found

"""Canonical S1 field admission, independent of row policy and RAW releases."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from types import MappingProxyType

from .. import item_keys, record_formats
from ..governance import policy, raw_protection
from .connection import CollectionStoreError
from .import_modes import HEADER_FORMATS

# S1 fixes location and unresolved coverage as protection states, not a field-name vocabulary.
UNRESOLVED = "unresolved"
# Scalar admission never authorizes a container; only an owner or explicit subtree release does.
WHOLE_SUBTREE = object()


def whole_value(selection):
    """Whether every value of the declared shape is admitted, including scalar-array members."""
    return selection is True or selection is WHOLE_SUBTREE or (
        isinstance(selection, tuple) and whole_value(selection[0]))


def admits_member(fields, names):
    """Whether `fields` admits every value at a declared path, an array being walked through member by member."""
    chosen = fields
    for name in names:
        # An array's selection wraps its members', so a whole array is a tuple around WHOLE_SUBTREE.
        while isinstance(chosen, tuple):
            chosen = chosen[0]
        if chosen is WHOLE_SUBTREE:
            return True
        chosen = chosen.get(name) if isinstance(chosen, Mapping) else None
        if chosen is None:
            return False
    return whole_value(chosen)


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _spec(spec):
    result = {"type": spec.type, "classification": spec.classification, "depends_on": list(spec.depends_on),
              "offset": spec.offset,
              "properties": {name: _spec(child) for name, child in spec.properties.items()},
              "items": None if spec.items is None else _spec(spec.items)}
    if spec.references is not None:
        # A declaration change must stale every cursor that could resolve through it.
        result["references"] = spec.references.collection
        if spec.references.key:
            # Only a declared mapping adds an entry, so the digest of every collection without one is unchanged.
            result["reference_key"] = [list(part) for part in spec.references.key]
    return result


def _nested_classifications(spec):
    return [spec.classification, *(value for sub in spec.properties.values() for value in _nested_classifications(sub)),
            *(_nested_classifications(spec.items) if spec.items is not None else [])]


def _dependencies(manifest, mapped, inferred, spec, seen=()):
    return [_dependency(manifest, mapped, inferred, name, seen, True)
            for name in (*spec.depends_on, *((spec.offset,) if spec.offset else ()))]


def _dependency(manifest, mapped, inferred, name, seen=(), derived=False):
    if name in seen or name not in manifest.schema.fields:
        return UNRESOLVED
    spec = manifest.schema.fields[name]
    own = "location" if spec.classification == "location" else mapped.get((name,))
    if own == "location":
        return own
    children = _dependencies(manifest, mapped, inferred, spec, (*seen, name))
    # Inference is a dependency, never an explicit classification that can erase a cycle or unknown authority.
    children.extend(inferred.get((name,), ()))
    if derived:
        # An open object can carry undeclared descendants; its alias stays private until the parent is classified.
        if spec.type in {"object", "array"}:
            children.append(UNRESOLVED)
        children.extend(_nested_classifications(spec))
        children.extend(value for path, value in mapped.items() if len(path) > 1 and path[0] == name)
        children.extend(value for path, values in inferred.items() if len(path) > 1 and path[0] == name for value in values)
    if own == UNRESOLVED or UNRESOLVED in children:
        return UNRESOLVED
    return "location" if "location" in children else None


@dataclass
class _MappingSources:
    coverage: dict
    fields: list
    time_sources: tuple
    time_targets: tuple
    links: list
    protected: set
    inferred: dict = field(default_factory=dict)

    def declared(self):
        def classify(path):
            if any(path[:len(parent)] == parent for parent in self.protected):
                return "location"
            return self.coverage[path]["classification"] if path in self.coverage else UNRESOLVED

        result = {target: classify(source) for target, source, _ in self.fields}
        classes = [classify(source) for source in self.time_sources]
        if classes:
            classification = ("location" if "location" in classes else UNRESOLVED if UNRESOLVED in classes else None)
            result.update({target: classification for target in self.time_targets})
        return result

    def restrictions(self):
        result = {}
        for target, source, _ in self.links:
            values = {value for parent, facts in self.inferred.items() if source[:len(parent)] == parent for value in facts}
            if values:
                result.setdefault(target, set()).update(values)
        return result


def _mapping_sources(mapping, manifest, fmt):
    def source_path(raw):
        return (raw,) if fmt in HEADER_FORMATS else tuple(raw.split("."))

    coverage = {source_path(path): declaration for path, declaration in mapping.get("coverage", {}).items()}
    fields = []

    def descendants(target, source, spec):
        fields.append((target, source, spec))
        if spec is not None:
            for name, child in spec.properties.items():
                descendants((*target, name), (*source, name), child)
            if spec.items is not None:
                descendants(target, source, spec.items)

    from .import_time import TIME_TARGETS, basis_paths

    for target, source in mapping.get("fields", {}).items():
        if isinstance(source, dict) and "const" in source:
            continue  # a literal the mapping declares reads no source path
        descendants((target,), source_path(source.get("from") if isinstance(source, dict) else source),
                    manifest.schema.fields.get(target))
    time_mapping = mapping.get("time") or {}
    # All time outputs share the declared source dependencies, an interval read from the source included.
    time_sources = tuple(source_path(path) for basis in time_mapping.get("from", []) for path in basis_paths(basis))
    time_targets = tuple((time_mapping[key],) for key in TIME_TARGETS if time_mapping.get(key))
    links = fields + [(target, source, manifest.schema.fields.get(target[0]))
                      for target in time_targets for source in time_sources]
    protected = {path for path, declaration in coverage.items() if declaration["classification"] == "location"}
    protected.update(source for _, source, spec in links if spec is not None and spec.classification == "location")
    return _MappingSources(coverage, fields, time_sources, time_targets, links, protected)


def _mapping_authority(mappings, manifest):
    # Source names belong to each import declaration; only canonical target paths join across jobs.
    jobs = [_mapping_sources(mapping, manifest, fmt) for mapping, fmt in mappings]
    while True:
        mapped = {}
        location_paths = set()
        for job in jobs:
            for path, classification in job.declared().items():
                if classification == "location":
                    location_paths.add(path)
                before = mapped.get(path)
                mapped[path] = (UNRESOLVED if UNRESOLVED in (before, classification)
                                else "location" if "location" in (before, classification) else None)
        changed = False
        for job in jobs:
            for path, source, _ in job.links:
                if mapped.get(path) == "location" and source not in job.protected:
                    job.protected.add(source)
                    changed = True
        if not changed:
            break
    # Conflicting coverage keeps unknown authority, but cannot erase another import's location restriction from aliases.
    for job in jobs:
        for path, source, _ in job.links:
            if path in location_paths and mapped.get(path) == UNRESOLVED:
                job.inferred.setdefault(source, set()).add("location")
    # Freeze explicit authority before inference. Each pass only adds a finite source-path/protection fact.
    while True:
        inferred = {}
        for job in jobs:
            for path, facts in job.restrictions().items():
                inferred.setdefault(path, set()).update(facts)
        changed = False
        for job in jobs:
            for path, source, spec in job.links:
                if spec is None or spec.classification == "location" or mapped.get(path) == "location":
                    continue
                facts = set(inferred.get(path, ()))
                facts.update(value for value in _dependencies(manifest, mapped, inferred, spec, (path[0],)) if value is not None)
                if facts - job.inferred.get(source, set()):
                    job.inferred.setdefault(source, set()).update(facts)
                    changed = True
        if not changed:
            return mapped, inferred


def mapping_classes(mapping, manifest, fmt):
    """The importer uses the same dependency closure as canonical field admission."""
    mapped, inferred = _mapping_authority(((mapping, fmt),), manifest)
    return {path: ("location" if value == "location" else UNRESOLVED if UNRESOLVED in inferred.get(path, ())
                   else "location" if "location" in inferred.get(path, ()) else value)
            for path, value in mapped.items()}


def _bound_mappings(conn, manifest):
    """The ``(declared mapping, format)`` of every import job the collection has bound."""
    return [_import_mapping(encoded) for (encoded,) in conn.execute(
        "SELECT binding_json FROM import_jobs WHERE collection_id=?", (manifest.collection_id,))]


def _import_mapping(encoded):
    mapping = json.loads(encoded)["mapping"]
    return mapping["declared"], mapping["format"]


def catalogue_mappings(conn, collection_ids, *, max_rows, max_bytes, check):
    """Bound the import catalogue before loading the mappings of the selected collections."""
    from ..query_engine.errors import QueryError

    if not collection_ids:
        return {}
    # Older stores index jobs by status and identity. Read at most one bounded batch and take
    # bindings only for the requested collections, so this work never grows without limit.
    rows = conn.execute(
        "SELECT collection_id,CASE WHEN collection_id IN (SELECT value FROM json_each(?)) "
        "THEN binding_json END FROM import_jobs LIMIT ?",
        (_json(collection_ids), max_rows + 1),
    )
    found, size = {}, 0
    for ordinal, (cid, encoded) in enumerate(rows, start=1):
        check()
        if ordinal > max_rows:
            raise QueryError("QUERY_COST_LIMIT")
        if encoded is not None:
            size += len(encoded.encode())
            if size > max_bytes:
                raise QueryError("QUERY_COST_LIMIT")
            found.setdefault(cid, []).append(_import_mapping(encoded))
    return found


def location_key_fields(conn, manifest, pending=()):
    """The natural-key fields that the manifest, or any one import of the collection or in ``pending``, classifies as location.

    Each declaration counts alone, because another import's missing coverage resolves a field to unresolved
    and would hide a location that this one declares. Missing coverage on its own is not a location.
    """
    declarations = [*_bound_mappings(conn, manifest), *pending]
    found = set()
    for authority in (_mapping_authority([], manifest), *(_mapping_authority([each], manifest) for each in declarations)):
        found.update(name for name in manifest.schema.natural_key if _dependency(manifest, *authority, name) == "location")
    return [name for name in manifest.schema.natural_key if name in found]


def canonical_basis(conn, manifest):
    jobs = _bound_mappings(conn, manifest)
    store_id = conn.execute("SELECT value FROM store_meta WHERE key='store_id'").fetchone()[0]
    return _canonical_basis(manifest, jobs, store_id)


def _canonical_basis(manifest, jobs, store_id):
    declarations = {_json([fmt, declared]) for declared, fmt in jobs}
    mappings, inferred = _mapping_authority(jobs, manifest)
    declaration = {name: _spec(spec) for name, spec in manifest.schema.fields.items()}
    # Keeps its bytes: stored or signed data derives from it, so the rename never changes it.
    digest = hashlib.sha256(b"exomem.collection-fields.v1\0" + _json([store_id, manifest.collection_id,
                                                                  declaration, sorted(mappings.items()), sorted(declarations),
                                                                  sorted((path, sorted(facts)) for path, facts in inferred.items())]).encode()).hexdigest()
    return {"version": 1, "store_id": store_id, "collection_id": manifest.collection_id,
            "classification_basis": digest}, mappings, inferred


@dataclass(frozen=True)
class FieldPlan:
    fields: object
    manifest: object
    owner: bool
    grants: tuple
    # An ordered-v1 item key spells the natural key, so it is withheld with any natural-key field the plan withholds.
    item_key_withheld: bool = False
    # Whether the plan withholds any natural-key field, whatever the key scheme: a key that is partly
    # hidden cannot be matched, because each match would confirm a hidden value.
    natural_key_withheld: bool = False

    @property
    def whole_fields(self):
        return frozenset(name for name, selection in self.fields.items() if whole_value(selection))

    def holds_every_field(self, manifest):
        """Whether the caller reads every field of `manifest`, the full stored manifest, whole."""
        return self.owner or self.whole_fields == set(manifest.schema.fields)

    def admits_path(self, path):
        chosen = self.fields
        for name in path.split("."):
            if chosen is WHOLE_SUBTREE:
                return True
            if chosen is True:
                return False
            if isinstance(chosen, tuple):
                if not name.isdecimal():
                    return False
                chosen = chosen[0]
            else:
                chosen = chosen.get(name) if chosen is not None else None
            if chosen is None:
                return False
        return True

    def admits_member_path(self, names):
        return admits_member(self.fields, names)

    def admits_reference(self, declaration):
        """Whether the caller reads every field of a row that this reference depends on.

        A composite reference resolves through each mapped field, so a withheld one would show its value
        through the target row it picks; one field that the caller cannot read refuses the reference.
        """
        # The declaring field is the declaration's own path, which may name a member of an object or array.
        return self.admits_member_path(declaration.path) and all(
            self.admits_member_path((part.source,)) for part in declaration.key)

    def binding(self, paths):
        requested = [(path,) if path in self.fields else tuple(path.split(".")) for path in paths]
        relevant = [grant for grant in self.grants if any(
            path[:len(entry)] == entry or entry[:len(path)] == path
            for path in requested for entry in (tuple(item["path"].split(".")) for item in grant.field_release["paths"]))]
        return [(grant.id, grant.content_hash, grant.field_release) for grant in relevant]


@dataclass(frozen=True, slots=True)
class CatalogueFields:
    store_id: str
    key_scheme: str
    mappings: object


def resolve(operation, manifest, *, catalogue: CatalogueFields | None = None):
    who = operation.who
    if raw_protection.has_unrestricted_access(operation.root, who):
        # An owner reads the whole schema. Import mappings govern field grants for other readers.
        fields = {name: WHOLE_SUBTREE for name in manifest.schema.fields}
        grammar = record_formats.log_grammar_tokens(manifest)
        if grammar is not None and grammar.note_field is not None:
            fields[grammar.note_field] = WHOLE_SUBTREE
        return FieldPlan(MappingProxyType(fields), manifest, True, ())
    basis, mapped, inferred = (canonical_basis(operation.conn, manifest) if catalogue is None else
                              _canonical_basis(manifest, catalogue.mappings, catalogue.store_id))
    valid, purpose = raw_protection._authority(operation.root, who)
    grants = tuple(grant for grant in operation.policy.release_grants if valid and grant.field_release is not None
                   and grant.to_audience == who.audience_id
                   and all(grant.field_release[key] == basis[key] for key in basis)
                   and grant.field_release["surface"] == who.surface
                   and grant.field_release["issuer_family"] == who.issuer_family
                   and grant.field_release["purpose"] == purpose)

    def released(path, subtree=False):
        # Segment identity keeps a literal dotted property distinct from the public nested-path grammar.
        return any((target == path and (not subtree or entry["subtree"])) or (
                    entry["subtree"] and path[:len(target)] == target)
                   for grant in grants for entry in grant.field_release["paths"]
                   for target in (tuple(entry["path"].split(".")),))

    def select(spec, path, inherited=None):
        dependencies = _dependencies(manifest, mapped, inferred, spec) + list(inferred.get(path, ()))
        classification = ("location" if "location" in (inherited, spec.classification, mapped.get(path))
                          else mapped.get(path) or inherited)
        if classification != "location":
            if UNRESOLVED in dependencies:
                return None
            if "location" in dependencies:
                classification = "location"
        if classification == "location" and released(path, subtree=spec.type in {"object", "array"}):
            return WHOLE_SUBTREE if spec.type in {"object", "array"} else True
        if spec.type == "object":
            chosen = {name: value for name, child in spec.properties.items()
                      if (value := select(child, (*path, name),
                                          "location" if classification == "location" else None)) is not None}
            return MappingProxyType(chosen) if chosen else None
        if spec.type == "array":
            child = select(spec.items, path, classification)
            return (child,) if child is not None else None
        return None if classification in (UNRESOLVED, "location") else True

    selected = {name: value for name, spec in manifest.schema.fields.items()
                if (value := select(spec, (name,), _dependency(manifest, mapped, inferred, name))) is not None}
    # A child table is named by its field, so a withheld field takes its table with it,
    # and a column is a member path of that field, so a withheld member leaves the table's columns.
    tables = tuple(replace(table, columns=tuple(column for column in table.columns
                                                if admits_member(selected, (table.field, column.field))))
                   for table in manifest.child_tables if table.field in selected)
    lookup = manifest.title_lookup
    if lookup is not None:
        lookup = (replace(lookup, details=tuple(name for name in lookup.details if whole_value(selected.get(name))))
                  if whole_value(selected.get(lookup.field)) else None)
    visible = replace(manifest, schema=replace(manifest.schema,
                      fields=MappingProxyType({name: spec for name, spec in manifest.schema.fields.items() if name in selected}),
                      natural_key=tuple(name for name in manifest.schema.natural_key if name in selected)),
                      child_tables=tables, title_lookup=lookup)
    # A false refusal hides the unresolved field from recipients; accepting could disclose a private subtree.
    # The store records the scheme; a manifest parsed from its text carries the default.
    if catalogue is None:
        scheme = operation.conn.execute("SELECT item_key_scheme FROM collections WHERE collection_id=?",
                                        (manifest.collection_id,)).fetchone()
        key_scheme = scheme[0] if scheme is not None else None
    else:
        key_scheme = catalogue.key_scheme
    key_withheld = len(visible.schema.natural_key) < len(manifest.schema.natural_key)
    # A link names its page by a bare word too, which nothing in the key's text shows to be a link.
    spelled = key_scheme == item_keys.ORDERED_V1 and (
        key_withheld or any(manifest.schema.fields[name].type == "link" for name in manifest.schema.natural_key
                            if name in manifest.schema.fields))
    return FieldPlan(MappingProxyType(selected), visible, False, grants, item_key_withheld=spelled,
                     natural_key_withheld=key_withheld)


def public_basis(operation, manifest):
    if not raw_protection.has_unrestricted_access(operation.root, operation.who):
        return None
    basis, _mapped, _inferred = canonical_basis(operation.conn, manifest)
    return {**basis, "path": manifest.path, "ref": manifest.path, "fields": list(manifest.schema.fields),
            "release": {"tool": "govern_memory", "operations": ["propose", "commit"],
                        "kind": "collection-fields", "governance_version": policy.GOVERNANCE_VERSION,
                        "revoke": {"operation": "revoke", "scope": "standing", "grant_id": "the committed grant id"}}}


def _validate_release_paths(manifest, release):
    for entry in release.field_release["paths"]:
        names = entry["path"].split(".")
        spec = manifest.schema.fields.get(names[0])
        for name in names[1:]:
            while spec is not None and spec.type == "array":
                spec = spec.items
            spec = spec.properties.get(name) if spec is not None else None
        if spec is None or (spec.type in {"object", "array"} and not entry["subtree"]):
            raise CollectionStoreError("INVALID_FIELD_RELEASE", "release needs declared paths and explicit subtree coverage")


def resolve_release_basis(root, release, *, validate_paths=True):
    """Read the owner-bound canonical subject even while its policy transition is prepared."""
    from .preview import bound_writer

    def read(operation):
        if not (raw_protection.is_owner(operation.who) and raw_protection.has_unrestricted_access(root, operation.who)):
            raise CollectionStoreError("COLLECTION_STORE_OWNER_REQUIRED", "field release is owner-only")
        # A prepared governance transition temporarily blocks ordinary row admission; its owner must still verify its basis.
        manifest = operation.field_manifest(release.field_release["collection_id"])
        if validate_paths:
            _validate_release_paths(manifest, release)
        if manifest.path != release.path or release.ref != manifest.path:
            raise CollectionStoreError("COLLECTION_STORE_MARKER_CONFLICT", "field release collection differs")
        return canonical_basis(operation.conn, manifest)[0]

    writer = bound_writer(root)
    if writer is not None:
        with writer.read_snapshot():
            return read(writer._operation)
    from ..query_engine.runtime import read_session
    from .connection import store_path

    with read_session(root, store_path(root)) as session:
        return read(session._authorization)

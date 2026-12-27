"""Prove a relation-only save harmless before the writer starts its transaction."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path

from .. import epistemic_graph, relation_registry, semantic_contract, semantic_units, vault
from ..collection_store.views import store_identity
from ..vocabulary import instances, registry, registry_specs
from . import ownership, read, sensitivity_lineage

# The graph omits some targets and the lexical catalogue excludes some pages. Only a
# small gap in the resident parser coverage is worth filling on the saving thread.
_MAX_PAGES = 64
_MAX_BYTES = 512 * 1024
_MAX_SPELLINGS = 64
_MAX_RELATIONSHIPS = 1024
_MAX_MANIFESTS = 128


def _version(conn: sqlite3.Connection) -> tuple[int, int]:
    # data_version covers other connections, total_changes covers this writer.
    return conn.execute("PRAGMA data_version").fetchone()[0], conn.total_changes


@dataclass(frozen=True, slots=True)
class Proof:
    path: str
    put: bytes
    version: tuple[int, int]
    before: str
    after: str

    def apply(self, tx: sqlite3.Connection, put: bytes | None) -> bool:
        """Carry the existing claim proof across this exact snapshot, without marking any debt ready."""
        if self.put != put or self.version != _version(tx):
            return False
        return tx.execute(
            "UPDATE store_meta SET value = ? WHERE key = ? AND value = ?",
            (self.after, sensitivity_lineage.DIGEST, self.before),
        ).rowcount == 1


def _added(old: relation_registry.RelationRegistry, new: relation_registry.RelationRegistry) -> set[str]:
    """Compare saved definitions, including grandfathered aliases that could mask a core spelling."""
    if old.findings or new.findings or not old.keys < new.keys:
        return set()
    if old.frontmatter_fields() != new.frontmatter_fields():
        # Only the pack binds fields. A new binding would need a frontmatter census too.
        return set()
    for key in old.keys:
        if (old.definition(key) != new.definition(key) or old.behaviours_of(key) != new.behaviours_of(key)
                or old.predecessors(key) != new.predecessors(key)
                or old.terminal_replacement(key) != new.terminal_replacement(key)):
            return set()
    if any(new.aliases.get(alias) != key for alias, key in old.aliases.items()):
        return set()
    names = (new.keys - old.keys) | (new.aliases.keys() - old.aliases.keys())
    if not names.isdisjoint(old.frontmatter_fields()):
        return set()
    if any(old.resolve(name).canonical is not None for name in names):
        return set()
    return set(names)


def _unused_in_pages(conn: sqlite3.Connection, root: Path, names: set[str]) -> bool:
    uses = semantic_contract.resident_relation_uses(root)
    if uses is None:
        # Use the path index to bound a cold check before reading any Markdown.
        paths = [path for path, in conn.execute(
            "SELECT path FROM store_pages ORDER BY path LIMIT ?", (_MAX_PAGES + 1,),
        )]
        if len(paths) > _MAX_PAGES:
            return False
        pending = {path for path in paths if ownership.is_markdown(path)}
    else:
        identity = store_identity(conn)
        if (uses.store != (identity["store_id"], identity["instance_id"])
                or uses.point != read.audit_point(conn) or not names.isdisjoint(uses.names)
                or len(uses.unchecked) > _MAX_PAGES):
            return False
        pending = set(uses.unchecked)
    # A graphless file may be outside the store. Its text alone states its relations.
    for path, in conn.execute(
        "SELECT i.key FROM sensitivity_claims c INDEXED BY sensitivity_claims_key "
        "CROSS JOIN sensitivity_items i ON i.item_id = c.stater "
        "WHERE c.lookup_key = ? LIMIT ?", (sensitivity_lineage.TEXT_KEY, _MAX_PAGES + 1),
    ):
        pending.add(path)
    if len(pending) > _MAX_PAGES:
        return False
    remaining = _MAX_BYTES
    for path in pending:
        row = conn.execute(
            "SELECT body FROM store_pages WHERE path = ? AND length(body) <= ?", (path, remaining),
        ).fetchone()
        if row is None:
            return False
        remaining -= len(row[0])
        _, body, _ = vault.parse_frontmatter(vault.markdown_lf(row[0].decode("utf-8")))
        body, _ = semantic_contract.authored_body(body, path)
        candidates = semantic_units.scan_semantic_units(body, path=path)
        if not names.isdisjoint(semantic_units.relation_spellings(candidates)):
            return False
    return True


def _unused_in_rows(conn: sqlite3.Connection, names: set[str]) -> bool:
    # Both probes have a leading index key. Candidate edges include the raw spelling.
    for name in names:
        if conn.execute(
            "SELECT 1 FROM graph_edges INDEXED BY idx_graph_edges_relation_type WHERE relation_type = ? UNION ALL "
            "SELECT 1 FROM graph_edges INDEXED BY idx_graph_edges_unregistered "
            "WHERE registry_status = ? AND raw_relation = ? LIMIT 1",
            (name, epistemic_graph.CANDIDATE_STATUS, name),
        ).fetchone():
            return False
    # Unit relationships are indexed by source first. A manifest can declare a link
    # before any row uses it, and an older edition still binds its historical rows.
    remaining = _MAX_BYTES
    for number, (label,) in enumerate(conn.execute(
        "SELECT CASE WHEN length(CAST(relation_type AS BLOB)) <= ? THEN relation_type END "
        "FROM store_relationships LIMIT ?", (_MAX_BYTES, _MAX_RELATIONSHIPS + 1),
    )):
        if label is None or number == _MAX_RELATIONSHIPS:
            return False
        remaining -= len(label.encode())
        if remaining < 0 or relation_registry.normalize_relation(label) in names:
            return False
    for number, (text, schema) in enumerate(conn.execute(
        "SELECT CASE WHEN length(CAST(manifest_text AS BLOB)) <= ? THEN manifest_text END, "
        "CASE WHEN length(CAST(schema_json AS BLOB)) <= ? THEN schema_json END "
        "FROM collection_manifests LIMIT ?", (remaining, remaining, _MAX_MANIFESTS + 1),
    )):
        if text is None or schema is None or number == _MAX_MANIFESTS:
            return False
        remaining -= len(text.encode()) + len(schema.encode())
        if remaining < 0:
            return False
        links = sensitivity_lineage.manifest_links(text, schema)
        if links is None:
            return False
        for link in links:
            if link.relation and relation_registry.normalize_relation(link.relation) in names:
                return False
    return True


def prepare(conn: sqlite3.Connection, root: Path, rel: str, put: bytes) -> Proof | None:
    """A missing or stale proof always leaves the existing overlay pass in charge."""
    from . import rederive

    spec = relation_registry.SPEC
    try:
        if rel != spec.overlay(root).relative_to(root).as_posix() or len(put) > registry.MAX_OVERLAY_BYTES:
            return None
        version = _version(conn)
        if (conn.in_transaction or instances.configuration(root) is not None
                or any(other.name != spec.name and other.overlay(root) == spec.overlay(root)
                       for other in registry_specs().values())):
            return None
        state = rederive.read(conn, include_link_proof=True)
        if state.state != rederive.CURRENT or state.owner_schema_version != rederive.OWNER_SCHEMA_VERSION:
            return None
        if conn.execute("SELECT 1 FROM store_derivation_queue LIMIT 1").fetchone():
            return None
        row = conn.execute(
            "SELECT CASE WHEN length(body) <= ? THEN body END FROM store_pages WHERE path = ?",
            (registry.MAX_OVERLAY_BYTES, rel),
        ).fetchone()
        if row and row[0] is None:
            return None
        before = None if row is None else row[0].decode("utf-8")
        after = put.decode("utf-8")
        old = spec.adapter.parse(before, registry.NO_OVERLAY_HASH if before is None else registry.content_hash(before))
        new = spec.adapter.parse(after, registry.content_hash(after))
        names = _added(old, new)
        if not names or len(names) > _MAX_SPELLINGS:
            return None
        if not _unused_in_rows(conn, names) or not _unused_in_pages(conn, root, names):
            return None
        digest = sensitivity_lineage.ClaimRules(old).digest()
        if sensitivity_lineage.unsettled(conn, digest) is not None:
            return None
        return Proof(rel, put, version, digest, sensitivity_lineage.ClaimRules(new).digest())
    except Exception:  # noqa: BLE001 - any incomplete comparison requires the ordinary pass
        return None

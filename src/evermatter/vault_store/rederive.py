"""The registry and access-policy state of a store-mode vault, settled in the background.

OpenSpec make-vault-store-canonical D2 and task 2.4. The owners' builders read the registries
(traversal profiles, the note-type basis, project keys, the activation manifest) and the access
policy from the schema overlay: ``_Schema/**`` pages and ``_access.yaml``. A commit that changes
any of them derives its own pages with the previous overlay, so the rows of every page that the
overlay touches may be behind. That commit records its revision in ``store_meta`` and returns at
once. This job then derives each stored page again, one bounded transaction at a time, and records
the revision that the derived rows now reflect. Status reads both revisions: the gap between them
is the ``rebuilding`` state. A save of the semantic-language registry that changes only kind or label
heading data records nothing and starts no pass: the rows derive with the shipped language registry,
and reads apply the vault's kinds and labels (``changes_rows``).

The revisions and the pass cursor are ``store_meta`` keys, so no collection-store schema carries
them. A batch and its cursor commit together: a kill leaves the rows behind the store and never
ahead of it, and the next start resumes at the cursor. The store thread's scheduler runs one batch
per tick (``StoreServer._registry_tick``).
"""

from __future__ import annotations

import functools
import json
import logging
import sqlite3
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from sqlite3 import Connection
from typing import TYPE_CHECKING

from .. import (
    access,
    epistemic_graph,
    lexstore,
    registry_history,
    semantic_index,
    semantic_units,
    vault,
)
from ..governance import kept_secrets, page_admission, policy, scope_sets
from ..kbdir import managed_join
from . import (
    block_names,
    derive,
    mode,
    name_mention_pass,
    referrer_review,
    resident_catalogue,
    sensitivity_lineage,
)
from .read import file_source, lexical_revision, vault_triple

if TYPE_CHECKING:
    from .relation_additions import Proof

_log = logging.getLogger(__name__)

#: The ``store_meta`` keys: the revision of the last commit that changed an overlay source, the
#: overlay revision that the derived rows reflect, and the running pass (its target revision and
#: the last path it derived).
OVERLAY_REVISION = "vault_store_overlay_revision"
REGISTRY_REVISION = "vault_store_registry_revision"
PASS = "vault_store_registry_pass"
#: The last batch can move lineage debt without moving the classes that readers have proved.
BATCH_REVISION = "vault_store_registry_batch_revision"
#: The scope-set pass's own cursor (``scope_pass``): its epoch, phase and watermark. Rollback clears it with the rest.
SCOPE_PASS = "vault_store_scope_pass"
#: How many batches the scope-set pass has run. A batch writes scope-set rows and moves no revision, so a memo of what
#: the page views read keys on this count beside the revision (``governed_views.page_cut``).
SCOPE_ROWS = "vault_store_scope_rows"
#: The version of the owners' objects (tables and indexes outside the collection schema) whose rows
#: the store holds, and this build's version. A store that an older build set up lacks an object
#: that this build derives; its pass creates the objects and derives every page, and only then
#: records this version. Version 1 adds inbound links; version 2 adds page admission;
#: version 3 adds payload hashes for legacy Evidence pages; version 4 adds lineage prior paths;
#: version 5 adds authored unit row keys and title contact, version 6 adds unit links,
#: version 7 adds deferred unit anchors and aliases, version 8 indexes block names,
#: version 9 retains referrers that lose a binding or use a moved unit alias, version 10 keeps block-name
#: conflicts, version 11 adds the stored scope sets of page visibility, version 12 adds the durable
#: name-mention walks, version 13 adds canonicity rows, version 14 adds sensitivity lineage, version 15 adds
#: the extra-category rows of the lexical catalogue and the graph, and version 16 ends each frontmatter link's
#: edge at the page that the link names.
OWNER_SCHEMA = "vault_store_owner_schema"
# These generations are the closed introduction versions of the owners' derived projections.
INBOUND_LINKS_OWNER_VERSION = 1
# Duplicate lookup needs only the payload hashes, which version 3 completed.
PAYLOAD_HASHES_OWNER_VERSION = 3
# Version 4 derives the prior-path rows of every page's lineage. Version 5 introduces the unit-row keys and
# the title-contact projections, so a store at 4 lacks them and needs another pass. A lexical schema bump
# needs no number here: it leaves the store's lexical catalogue behind this build's, and ``read`` and
# ``owner_schema_behind`` count that as behind too.
UNIT_ROW_KEYS_OWNER_VERSION = 5
TITLE_CONTACT_OWNER_VERSION = UNIT_ROW_KEYS_OWNER_VERSION
UNIT_LINKS_OWNER_VERSION = 6
UNIT_ANCHORS_OWNER_VERSION = 7
BLOCK_NAMES_OWNER_VERSION = 8
REFERRER_REVIEW_OWNER_VERSION = 9
BLOCK_CONFLICTS_OWNER_VERSION = 10
SCOPE_SETS_OWNER_VERSION = 11
NAME_MENTIONS_OWNER_VERSION = 12
CANONICITY_OWNER_VERSION = 13
SENSITIVITY_LINEAGE_OWNER_VERSION = 14
UNIT_CATEGORIES_OWNER_VERSION = 15
FRONTMATTER_LINKS_OWNER_VERSION = 16
OWNER_SCHEMA_VERSION = FRONTMATTER_LINKS_OWNER_VERSION
#: The oldest owner schema that answers may read while a pass builds the newer owner objects. Each newer object's
#: readers must withhold what its unfilled rows cannot prove: sensitivity lineage answers None for an unproven
#: item, and a filtering read refuses until the lineage settles. Raise it to the new version when an owner bump's
#: readers would answer wrongly from objects that the pass has not filled yet.
SERVING_OWNER_FLOOR = CANONICITY_OWNER_VERSION
#: The newest owner version whose readers were checked for the floor's rule. A build past it refuses during its pass
#: until someone checks the new objects' readers and moves this, so a forgotten floor fails closed, never open.
# Checked at 15: category filters, question and position reads and usage counts read `unit_categories` and
# `graph_unit_categories`. Each reader treats an absent table as "no unit holds a second category". The parser bump
# re-derives every parent too, and until its pass reaches a parent that parent's rows are unproven, so the
# parser-pass rules withhold that parent rather than serve its unfilled rows as "no extra category".
# Checked at 16: it adds no object. A page that the pass has not reached keeps the edge that ends at the path its
# frontmatter link writes, and no dependency row names that link, so a reader gets the answer of the version before.
SERVING_CHECKED_THROUGH = FRONTMATTER_LINKS_OWNER_VERSION
# A parser input change needs new rows, but no owner DDL or collection-schema barrier.
PARSER_VERSION = "vault_store_parser_version"
# An admission change can require new facts without changing parser inputs.
ADMISSION_VERSION = "vault_store_admission_version"
#: The category limit (``semantic_units.MAX_CATEGORIES``) that the store's rows were derived under, and the
#: last path that the limit batches have scanned. The limit enters no generation, so a raised one derives
#: only the pages whose text holds a longer list (``_settle_category_limit``); a store without the key was
#: derived under ``semantic_units.EARLIER_MAX_CATEGORIES``.
CATEGORY_LIMIT = "vault_store_category_limit"
CATEGORY_LIMIT_PASS = "vault_store_category_limit_pass"
KEYS = (
    OVERLAY_REVISION, REGISTRY_REVISION, PASS, BATCH_REVISION, SCOPE_PASS, SCOPE_ROWS, OWNER_SCHEMA, PARSER_VERSION,
    ADMISSION_VERSION, CATEGORY_LIMIT, CATEGORY_LIMIT_PASS, name_mention_pass.ENTITY_NAMES,
)

#: The states that status reports: the closed set of this module's own states. ``unknown`` is
#: ``mode.UNKNOWN``.
CURRENT = "current"
REBUILDING = "rebuilding"

#: What ``pending`` and one ``settle`` call report. A batch is bounded so that a request waits for
#: at most one, and the store thread's batch also by time (``settle``'s ``deadline``). ``READY`` is
#: only ``pending``'s answer: a batch can run.
IDLE = "idle"
WAITING = "waiting"
READY = "ready"
ADVANCED = "advanced"
DONE = "done"
BATCH_PAGES = 32
#: The most pages that a piece of a batch takes although they do not fit in the time left (``_least_pages``).
PIECE_PAGES = 4


@dataclass(frozen=True, slots=True)
class Registry:
    """The overlay state of the derived rows: ``current``, ``rebuilding`` or ``unknown``.

    ``revision`` is the overlay revision that the rows reflect, and None when no record says.
    ``target`` is the revision of the last commit that changed the overlay (the head, when nothing
    records the rows at all).
    """

    state: str
    revision: int | None
    target: int | None
    #: Whether the store's owner objects are older than this build's (``OWNER_SCHEMA``): the state
    #: is then ``unknown`` until a pass creates and fills them.
    owner_schema_behind: bool = False
    parser_version: int | None = None
    parser_behind: bool = False
    owner_schema_version: int | None = None
    #: Whether answers may read the owner objects while they are behind: the store records an owner schema at
    #: or past ``SERVING_OWNER_FLOOR`` and its lexical catalogue is this build's.
    owners_answerable: bool = False
    #: The admission generation the store's pages were last refreshed under (``page_admission.FACTS_VERSION``),
    #: and whether it differs from this build's. The generation moves when the project membership rule or
    #: another admission rule changes, which a parser change alone does not do.
    admission_version: int | None = None
    admission_behind: bool = False
    #: The category limit the rows were derived under, and whether it differs from this build's. It leaves
    #: ``state`` alone: until its limit batch reaches it, a page answers as it did under the old limit.
    category_limit: int | None = None
    category_limit_behind: bool = False

    @property
    def serving_upgrade(self) -> bool:
        """Only a known earlier parser on owner objects that answers can read qualifies for partial answers."""
        return (
            (not self.owner_schema_behind or self.owners_answerable) and self.parser_version is not None
            and 0 < self.parser_version < semantic_index.PARSER_VERSION
        )


def is_overlay_source(
    root: Path, rel: str, *, overlays: Callable[[], frozenset[str] | None] | None = None
) -> bool:
    """Whether the path holds an input of the registries or of the access policy.

    The schema overlay is the one folder that ownership gives to the store as pages, and the access
    policy is one file beside it; both come from the loaders' own paths, so a new registry file
    needs no entry here. Three kinds of overlay file are not inputs. A registry may declare that
    no page's rows read it (`RegistrySpec.page_input`), as the domain ties do. The loaders read the
    live overlay files, and only the registry tools read a kept version under the history folder, at request
    time. A door's record of its own work (a relation review; `policy.is_workflow_state_path`) is
    compiled by no loader, and every create and edit writes one; a registry overlay that a binding
    places in such a folder is still an input. ``overlays`` gives the bound overlay paths
    (`configured_overlays`), so a caller that asks about many paths reads the bindings once.
    """
    from ..governance import policy as governance_policy

    schema_folder = managed_join(f"{vault.SCHEMA_OVERLAY_DIRNAME}/")
    history = f"{registry_history.history_dir(root, '').relative_to(root).as_posix()}/"
    access_policy = access.access_config_path(root).relative_to(root).as_posix()
    if rel == access_policy:
        return True
    if not rel.startswith(schema_folder) or rel.startswith(history):
        return False
    if _feeds_no_page(root, rel):
        return False
    if not governance_policy.is_workflow_state_path(rel):
        return True
    bound = configured_overlays(root) if overlays is None else overlays()
    return bound is None or rel in bound


def _feeds_no_page(root: Path, rel: str) -> bool:
    """A domain tie ranks its entry at request time and derives no page again."""
    from ..vocabulary import registry_specs

    overlays = configured_overlays(root, (spec for spec in registry_specs().values() if not spec.page_input))
    return overlays is not None and rel in overlays


def configured_overlays(root: Path, specs: Iterable[object] | None = None) -> frozenset[str] | None:
    """The overlay file of every registry (or of each of ``specs``) in every instance binding, as
    `instances.match_overlay` selects them, or None when the bindings cannot be read."""
    from ..governance import connector_boundary
    from ..vocabulary import instances, registry_specs

    specs = tuple(registry_specs().values() if specs is None else specs)
    try:
        document = instances.configuration(root)
    except instances.AssignmentRequired:
        document = None
    except connector_boundary.BoundaryUnavailable:
        # Unreadable bindings may name any file as an overlay, so the pass runs, as it did before.
        return None
    if document is None:
        return frozenset(spec.overlay(root).relative_to(root).as_posix() for spec in specs)
    bindings = (document["public"], *document["private"].values())
    return frozenset(instances.storage(spec, binding)[0] for spec in specs for binding in bindings)


def changes_overlay(root: Path, paths: Iterable[str]) -> bool:
    """Whether a change of ``paths`` changes an overlay source (`is_overlay_source`)."""
    overlays = functools.cache(lambda: configured_overlays(root))
    return any(is_overlay_source(root, rel, overlays=overlays) for rel in paths)


def changes_rows(
    tx: Connection, root: Path, paths: Iterable[str], puts: Mapping[str, bytes], *, proof: Proof | None = None,
) -> bool:
    """Whether the overlay sources among ``paths`` can change a derived row, so that the pass must run.

    The store derives every row with the shipped semantic-language registry; reads apply the vault's
    kinds and labels when they interpret the stored headings (`semantic_index.current_parent_index_state`,
    `semantic_contract.enrich_page_state`). So a put of a semantic-language overlay that changes only
    kind or label heading data (`semantic_language_registry.overlay_heading_change`) leaves every row
    as a full pass would derive it. A put that only registers new keys of label registries
    (`_registers_labels_only`) changes none either. For unused relations, carry the claim digest
    forward only if the pre-commit proof still holds. Any other overlay source, a delete or move of an
    overlay, unreadable bindings, and a language change beside the headings keep the pass. Call it inside
    the commit's transaction before the puts land: it reads each overlay's stored bytes as the old version.
    """
    from .. import semantic_language_registry

    overlays = functools.cache(lambda: configured_overlays(root))
    sources = [rel for rel in dict.fromkeys(paths) if is_overlay_source(root, rel, overlays=overlays)]
    if not sources:
        return False
    if proof is not None and sources == [proof.path]:
        try:
            return not proof.apply(tx, puts.get(proof.path))
        except sqlite3.Error:
            if not tx.in_transaction:
                raise  # SQLite ended the commit's transaction with this error, so no later statement belongs to it
            return True
    languages = configured_overlays(root, (semantic_language_registry.CATEGORY_SPEC,))
    if languages is None:
        return True
    for rel in sources:
        if rel not in puts:
            return True
        if rel not in languages:
            if not _registers_labels_only(tx, root, rel, puts[rel]):
                return True
            continue
        row = tx.execute("SELECT body FROM store_pages WHERE path = ?", (rel,)).fetchone()
        try:
            before = None if row is None else bytes(row[0]).decode("utf-8")
            after = puts[rel].decode("utf-8")
        except UnicodeDecodeError:
            return True
        if semantic_language_registry.overlay_heading_change(before, after) is None:
            return True
    return False


def _registers_labels_only(tx: Connection, root: Path, rel: str, put: bytes) -> bool:
    """Whether the put of the overlay at ``rel`` only adds keys to registries that hold labels.

    A registry that promotes with ``auto-register`` holds labels, which no derived row reads by key,
    so a key that no entry held before can change none. Every registry that stores its entries in
    ``rel`` must be of that kind, and each must keep every entry it had exactly as it was: a rename,
    a removal, an edit of an attribute or an alias, or a text that no registry can read keeps the
    pass. The decision reads the registries' own entries, so no key or name is listed here.
    """
    from ..vocabulary import instances, registry, registry_specs

    try:
        specs = [
            matched for spec in registry_specs().values()
            if (matched := instances.match_overlay(root, spec, rel)) is not None
        ]
        if not specs or any(spec.promotion != "auto-register" for spec in specs):
            return False
        row = tx.execute("SELECT body FROM store_pages WHERE path = ?", (rel,)).fetchone()
        before = None if row is None else bytes(row[0]).decode("utf-8")
        after = put.decode("utf-8")
        added = False
        for spec in specs:
            old, new = registry.effective_entries(spec, before), registry.effective_entries(spec, after)
            if any(new.get(key) != entry for key, entry in old.items()):
                return False
            added = added or len(new) > len(old)
        return added
    except Exception:  # noqa: BLE001 - an overlay that cannot be compared keeps the pass: it costs time, never correctness
        if not tx.in_transaction:
            raise  # SQLite ended the commit's transaction with this error, so no later statement belongs to it
        return False


def record_overlay_change(tx: Connection, revision: int) -> None:
    """Record, inside the commit's transaction, that this revision changed an overlay source.

    The overlay holds the Entity types, so the Entity names may change with it.
    """
    _set(tx, OVERLAY_REVISION, str(revision))
    name_mention_pass.bump_entity_generation(tx)


def record_derived_from_files(tx: Connection, revision: int) -> None:
    """Migration's rows equal a cold derivation from the files, so they reflect ``revision``, and its
    owners' objects are this build's."""
    _set(tx, OVERLAY_REVISION, str(revision))
    _set(tx, REGISTRY_REVISION, str(revision))
    _set(tx, OWNER_SCHEMA, str(OWNER_SCHEMA_VERSION))
    _set(tx, PARSER_VERSION, str(semantic_index.PARSER_VERSION))
    _set(tx, ADMISSION_VERSION, str(page_admission.FACTS_VERSION))
    _record_category_limit(tx)
    epistemic_graph.stamp_unit_links_generation(tx)
    name_mention_pass.bump_entity_generation(tx)
    tx.execute("DELETE FROM store_meta WHERE key = ?", (PASS,))


def clear(tx: Connection) -> None:
    """Rollback returns the vault to files, which the owners derive again: none of this stays."""
    tx.executemany("DELETE FROM store_meta WHERE key = ?", [(key,) for key in KEYS])


def read(conn: Connection, *, include_link_proof: bool = False) -> Registry:
    """The registry state that the store's own records show.

    ``unknown`` is a store that records no reflected revision, and one whose record of the last
    overlay change is not a number: neither says which overlay the rows reflect, and a guess of
    ``current`` would serve the rows of an overlay that may have changed. A store whose owner
    objects, parser inputs or admission rules differ from this build's is ``unknown`` too.
    """
    meta = dict(
        conn.execute(
            "SELECT key, value FROM store_meta WHERE key IN (?, ?, ?, ?, ?, ?)",
            (OVERLAY_REVISION, REGISTRY_REVISION, OWNER_SCHEMA, PARSER_VERSION, ADMISSION_VERSION, CATEGORY_LIMIT),
        )
    )
    reflected = _revision(meta.get(REGISTRY_REVISION))
    # No overlay change on record is a revision of 0: every reflected revision is at or past it.
    changed = 0 if OVERLAY_REVISION not in meta else _revision(meta[OVERLAY_REVISION])
    owner = _revision(meta.get(OWNER_SCHEMA))
    lexical_current = lexstore.catalogue_schema_current(conn)
    behind = _owners_behind(meta.get(OWNER_SCHEMA)) or not lexical_current
    # Only the rebuild worker and the claim-link reader need the graph proof. Ordinary search
    # can use its cached result without consulting the graph, even while link rows rebuild.
    if include_link_proof and not behind:
        behind = not epistemic_graph.unit_links_generation_current(conn)
    parser = _revision(meta.get(PARSER_VERSION))
    parser_behind = parser != semantic_index.PARSER_VERSION
    admission = _revision(meta.get(ADMISSION_VERSION))
    admission_behind = admission != page_admission.FACTS_VERSION
    if reflected is None or changed is None or behind or parser_behind or admission_behind:
        # One pass over every page to the head settles it, and until then it is unknown.
        head = conn.execute("SELECT revision FROM store_mode WHERE id = 1").fetchone()
        state, target = mode.UNKNOWN, None if head is None else head[0]
    else:
        state, target = (CURRENT if reflected >= changed else REBUILDING), changed
    # Answers never read the link proof, so whether they may read behind owners rests on the version and lexical schema.
    answerable = (
        lexical_current and owner is not None and owner >= SERVING_OWNER_FLOOR
        and OWNER_SCHEMA_VERSION <= SERVING_CHECKED_THROUGH
    )
    category_limit = _category_limit(meta.get(CATEGORY_LIMIT))
    return Registry(
        state, reflected, target, behind, parser, parser_behind, owner, answerable, admission, admission_behind,
        category_limit, category_limit != semantic_units.MAX_CATEGORIES,
    )


def recorded_revisions(conn: Connection) -> dict[str, str | None]:
    """The two revisions as ``store_meta`` records them, by key, with None for a key it lacks: the
    last overlay change, which its commit records, and the overlay that the derived rows reflect,
    which a finished pass records. A reader that caches what the overlay shapes compares them."""
    meta = dict(
        conn.execute(
            "SELECT key, value FROM store_meta WHERE key IN (?, ?)",
            (OVERLAY_REVISION, REGISTRY_REVISION),
        )
    )
    return {key: meta.get(key) for key in (OVERLAY_REVISION, REGISTRY_REVISION)}


def owner_schema_behind(conn: Connection, *, required_version: int | None = None) -> bool:
    """Whether the store's owner objects are older than this build's, so some of the rows that this
    build reads may not exist yet. The pass creates the objects in its first batch and fills them
    batch by batch, so only the version that its last batch records says the rows are whole.

    A store whose lexical catalogue is not this build's is behind too, whatever version it records: the
    stamp and the page shape must both be current (``lexstore.catalogue_schema_current``, the readers'
    own test), or the lexical readers answer nothing. A caller that names ``required_version`` asks about the
    rows of that version only, which a lexical schema does not change.
    """
    row = conn.execute("SELECT value FROM store_meta WHERE key = ?", (OWNER_SCHEMA,)).fetchone()
    if _owners_behind(None if row is None else row[0], required_version=required_version):
        return True
    if required_version is not None and required_version >= UNIT_LINKS_OWNER_VERSION:
        if not epistemic_graph.unit_links_generation_current(conn):
            return True
    return required_version is None and not lexstore.catalogue_schema_current(conn)


def _owners_behind(value: str | None, *, required_version: int | None = None) -> bool:
    owners = _revision(value)
    required = OWNER_SCHEMA_VERSION if required_version is None else required_version
    return owners is None or owners < required


def pending(conn: Connection, root: Path) -> str:
    """Whether a batch is owed: ``idle``, ``waiting`` for the projector, or ``ready`` to run.

    It reads only, so the store thread asks it on a plain read and opens its writer for a batch
    that can run, never for a tick with nothing to do. No batch takes the vault's mutation boundary.
    """
    return _due(conn, root)[0]


def waiting_on(conn: Connection, root: Path) -> int:
    """How many overlay paths still wait to reach the disk, queued or held: the job waits for each.

    A held path waits for a person, so it can hold the job back for as long as the hold lasts. The
    count names no path and no content: status shows it, and the held list names the paths.

    The registry loaders read the disk until the readers move to the store (tasks 3.1 and 3.2); the
    access policy file stays a disk read, because the store holds no bytes for a binary. So a pass
    that began while a path waited would derive rows from the old registry and record them as
    current. The wait costs the seconds that the projector takes, and it lapses once the loaders
    read the store.
    """
    queued = conn.execute("SELECT path, from_path FROM store_projection_queue").fetchall()
    held = conn.execute("SELECT path FROM store_held").fetchall()
    named = {rel for row in (*queued, *held) for rel in row if rel is not None}
    overlays = functools.cache(lambda: configured_overlays(root))
    return sum(is_overlay_source(root, rel, overlays=overlays) for rel in named)


def settle(
    root: Path, writer, *, deadline: float | None = None, stop: Callable[[], bool] | None = None,
    pages: int | None = None,
) -> str:
    """Derive one batch of pages again toward the overlay revision, or say why none can run.

    A page's rows are derived from the disk's registries, so the batch waits until the projector has
    put every overlay file on disk. Each batch derives the stored pages after the cursor in path
    order, so a kill-free run and a resumed run write the same rows. The last batch records the
    revision that the rows now reflect.

    With a ``deadline``, as the store thread runs it, the batch derives its pages in pieces sized to
    the time left (``_derive_pieces``) and ends at the first piece boundary where the deadline has
    passed or ``stop`` is true, such as when a request waits. It commits the pages derived so far and
    saves the cursor at the last of them, so the next batch starts at the page after it. ``pages`` is
    the most pages that the batch takes, ``BATCH_PAGES`` when it is None.
    """
    limit = pages or BATCH_PAGES
    conn = writer.connection
    due, registry = _due(conn, root)
    target = registry.target
    if due != READY or target is None:
        return due
    if registry.state == CURRENT:
        # ``_due`` owes a batch on a current store only for a category limit that moved.
        return _settle_category_limit(root, writer, registry, deadline=deadline, stop=stop)
    # Class scopes read the lineage that this batch can change.
    current = policy.load(root)
    with writer.handle.transaction(collection_free=not current.class_scope_ids and not current.blocked) as tx:
        if registry.owner_schema_behind:
            _create_owner_objects(tx, root)
        cursor = _resumed(tx, registry)
        target, found = (cursor["target"], cursor["after"]) if cursor else (target, "")
        first = _kept_pages_of_an_older_parser(tx, limit) if cursor is None and registry.parser_behind else []
        paths = first or [
            row[0]
            for row in tx.execute(
                f"{page_domain(tx, 'WHERE path > ?1')} ORDER BY path LIMIT ?2", (found, limit)
            )
        ]
        revision = tx.execute("SELECT revision FROM store_mode WHERE id = 1").fetchone()[0]
        done, total = _counts(cursor, revision, lexical_revision(tx)) if registry.parser_behind else (None, None)
        # The batch starts from the catalogue resolver that the last batch or commit left (one per pass,
        # not one per batch) while the store still stands at that triple, and builds one when it does not.
        before = resident_catalogue.batch_start(root, tx, revision)
        derived, delta = _derive_pieces(tx, root, writer, paths, before, deadline=deadline, stop=stop)
        # A batch changes derived rows, and the last one the registry state, with no page commit.
        # Moving the store revision makes every cache keyed on it see that change (task 3.3).
        tx.execute("UPDATE store_mode SET revision = ? WHERE id = 1", (revision + 1,))
        _set(tx, BATCH_REVISION, str(revision + 1))
        # Only a batch that found fewer pages than its ceiling and derived them all reached the end.
        if first:
            outcome = ADVANCED  # The walk in path order has not begun, so there is no cursor to save.
        elif derived == len(paths) < limit:
            _set(tx, REGISTRY_REVISION, str(target))
            overlay = tx.execute(
                "SELECT value FROM store_meta WHERE key = ?", (OVERLAY_REVISION,)
            ).fetchone()
            if overlay is not None and _revision(overlay[0]) is None:
                # Every page reflects the overlay at ``target``, so it replaces the damaged record.
                _set(tx, OVERLAY_REVISION, str(target))
                overlay = (str(target),)
            caught_up = overlay is None or (_revision(overlay[0]) or 0) <= target
            if registry.owner_schema_behind:
                # The pass has derived every page under this generation, so the lexical stamp may say so.
                lexstore.stamp_catalogue_schema(tx)
                _set(tx, OWNER_SCHEMA, str(OWNER_SCHEMA_VERSION))
                epistemic_graph.stamp_unit_links_generation(tx)
            _set(tx, PARSER_VERSION, str(semantic_index.PARSER_VERSION))
            _set(tx, ADMISSION_VERSION, str(page_admission.FACTS_VERSION))
            # The pass derived every page under the limit it carries: this build's, unless it resumed an
            # older build's cursor, whose pages before it a limit batch still has to scan.
            _record_category_limit(tx, _pass_category_limit(cursor))
            if caught_up:
                # Every page derived its lineage under today's registry, so lineage is settled for its claim rules.
                # A change that arrived during the pass leaves early pages on older rules, and the next pass settles it.
                sensitivity_lineage.mark_ready(tx, sensitivity_lineage.claim_rules(root).digest())
            tx.execute("DELETE FROM store_meta WHERE key = ?", (PASS,))
            outcome = DONE
        else:
            # A batch that stopped early resumes after the last page it derived and counts only those.
            last = paths[derived - 1]
            following = {
                "target": target, "after": last, **_generation(), "category_limit": _pass_category_limit(cursor),
            }
            if registry.parser_behind:
                if cursor is None:
                    # Measure once. A concurrent write can invalidate the figures but must not force another scan.
                    done, total = tx.execute(
                        f"SELECT SUM(path <= ?), COUNT(*) FROM ({page_domain(tx)})",
                        (last,),
                    ).fetchone()
                elif done is not None:
                    # A batch can drop its own unowned files. Check its bounded set after derivation.
                    remaining = tx.execute(
                        f"SELECT COUNT(*) FROM ({page_domain(tx, 'WHERE path IN (SELECT value FROM json_each(?1))')})",
                        (json.dumps(paths[:derived]),),
                    ).fetchone()[0]
                    done = done + remaining if remaining == derived else None
                if done is not None:
                    following.update(revision=revision + 1, lexical_revision=lexical_revision(tx),
                                     pages_done=done, pages_total=total)
            _set(tx, PASS, json.dumps(following))
            outcome = ADVANCED
        # The resolver has one entry for every in-vault page. Counting that index per batch
        # would still make a pass quadratic even when every name stayed the same.
        indexed = before[0]
        if delta is not None:
            indexed = len(delta.catalogue[0]) if delta.catalogue is not None else None
        after = vault_triple(tx, revision + 1, indexed_pages=indexed)
    # After the commit, as a drain does: a rolled-back batch leaves the catalogue where it stood. A batch
    # with no page writes no catalogue row, so its resolver only moves to the new triple.
    if delta is None:
        resident_catalogue.advance(root, before, after)
    else:
        resident_catalogue.remember(root, after, delta.catalogue)
    return outcome


def _kept_pages_of_an_older_parser(tx: Connection, limit: int) -> list[str]:
    """Pages that keep their text on request and whose rows an older parser made, so that a pass derives them first.

    An older release knows no mark, so its rows hold the text, and a read through the pass would answer from them until
    the walk reached the page. A page that is derived carries this parser's stamp, or none where it has no summary, and is
    not found again: otherwise the walk would never begin.
    """
    return [row[0] for row in tx.execute(
        f"SELECT stored.path FROM store_pages AS stored JOIN {lexstore.lexical_source(tx, 'pages')} AS pages "
        "ON pages.path = stored.path "
        "WHERE instr(stored.frontmatter_json, ?) > 0 "
        "AND json_extract(pages.structure_json, '$.parser_version') <> ? ORDER BY stored.path LIMIT ?",
        (kept_secrets.FIELD, semantic_index.PARSER_VERSION, limit),
    )]


def _resumed(conn: Connection, registry: Registry) -> dict | None:
    """The cursor that the next batch goes on from, or None when the pass starts at the first page.

    An overlay pass restarts when its target moves. An upgrade pins its initial target: otherwise each page commit
    would restart the walk before it could finish.
    """
    cursor = _cursor(conn)
    if cursor and (registry.state == mode.UNKNOWN or cursor["target"] == registry.target):
        return cursor
    return None


def next_page(conn: Connection, root: Path) -> str | None:
    """The page that the next batch starts with: after a batch of one page failed, the page that does not derive."""
    cursor = _resumed(conn, _due(conn, root)[1])
    row = conn.execute(
        f"{page_domain(conn, 'WHERE path > ?1')} ORDER BY path LIMIT 1", (cursor["after"] if cursor else "",)
    ).fetchone()
    return row[0] if row else None


def page_domain(conn: Connection, where: str = "") -> str:
    """The pages a pass derives, as one statement over ``path`` for the walk and its count.

    Published unowned rows need the same generation, and the importer still discovers unseen files. A file of a
    collection's folder has an identity row alone. Lineage derives these pages too (``sensitivity_lineage.rebuild``).
    ``where`` filters each source, so a batch reads only the paths after its cursor.
    """
    sources = ("store_pages", lexstore.lexical_source(conn, "pages"), "identities")
    return " UNION ".join(f"SELECT path FROM {source} {where}".rstrip() for source in sources)


def _counts(cursor: dict | None, revision: int, stamp: str | None) -> tuple[int | None, int | None]:
    """Progress describes only the store revision and lexical generation that recorded it."""
    if cursor and stamp is not None and cursor.get("revision") == revision and cursor.get("lexical_revision") == stamp:
        done, total = cursor.get("pages_done"), cursor.get("pages_total")
        if type(done) is int and type(total) is int and 0 <= done <= total:
            return done, total
    return None, None


def progress(conn: Connection, revision: int) -> tuple[int | None, int | None]:
    """Read the last committed batch's figures, unknown once the page domain may have changed."""
    return _counts(_cursor(conn), revision, lexical_revision(conn))


def _derive_pieces(
    tx: Connection, root: Path, writer, paths: list[str], before: tuple, *,
    deadline: float | None, stop: Callable[[], bool] | None,
) -> tuple[int, derive.ResolverDelta | None]:
    """Derive the first pages of ``paths`` in path order from the catalogue at ``before``.

    Return how many it derived and the last derivation's delta, whose catalogue covers every page
    derived, or None when there was no page. Without a deadline it derives them all in one derivation.
    With one, each piece takes the pages that fit in the time left at the pace of the last piece on this
    writer, and the pieces stop once the fewest pages of a piece (``_least_pages``) do not fit or ``stop``
    is true.

    The first piece takes its fewest pages even when they do not fit. Every piece first repeats work that no
    page adds to, such as loading the registries, and that work costs as much as several pages. A piece of
    one page would spend nearly all its time there, and beside other work in the process the pass would go on
    one page per batch. So a piece has up to ``PIECE_PAGES``, which share that cost. Where the pages themselves
    are slow or not yet measured, it has fewer, because a waiting request waits for the whole piece.
    """
    if not paths:
        return 0, None
    if deadline is None:
        return len(paths), derive.rederive_pages(tx, root, paths, before=before)
    derived, delta = 0, None
    while derived < len(paths):
        fit, least = _pages_that_fit(writer, deadline - time.monotonic()), _least_pages(writer)
        if derived and (fit < least or (stop is not None and stop())):
            break
        # One derivation per piece, not per page: each derivation loads again the registries and claim
        # rules that it derives under, so pieces of one page would repeat that work for every page.
        piece = paths[derived:derived + max(fit, least)]
        began = time.monotonic()
        # The resident catalogue stands at ``before`` until the batch commits, so a later piece starts
        # from the catalogue that the piece before it left, never from the resident one.
        delta = derive.rederive_pages(
            tx, root, piece, before=before, catalogue=None if delta is None else delta.catalogue,
        )
        fixed = delta.fixed_seconds
        writer.handle.registry_pace = fixed, (time.monotonic() - began - fixed) / len(piece)
        derived += len(piece)
    return derived, delta


def _pages_that_fit(writer, seconds: float) -> int:
    """How many pages of one piece fit in ``seconds`` at the pace measured on this writer, 0 while it has none."""
    pace = writer.handle.registry_pace
    if pace is None or seconds <= pace[0]:
        return 0
    fixed, page = pace
    return min(BATCH_PAGES, int((seconds - fixed) / page)) if page > 0 else BATCH_PAGES


def _least_pages(writer) -> int:
    """The fewest pages of a piece: as many as cost no more than the work that no page adds to, 1 to ``PIECE_PAGES``.

    So a piece that does not fit takes at most about twice the time that its first page needs. It has one page while
    the writer has no pace: on an overloaded machine four could hold a request for many seconds.
    """
    pace = writer.handle.registry_pace
    if pace is None:
        return 1
    fixed, page = pace
    return min(PIECE_PAGES, max(1, int(fixed / page))) if page > 0 else PIECE_PAGES


def _create_owner_objects(tx: Connection, root: Path) -> None:
    """Create, in the batch's transaction, each owner object that this build has and the store lacks,
    and record it, so that a rollback drops it with the objects that migration created.

    The owners' DDL creates only what is missing, so every batch of the pass may run it. The pass
    derives the stored pages; the files that the store does not own get their link rows here, once,
    from the disk that holds them, as migration derives them.
    """
    from . import canonicity
    from .migrate import create_owner_schema

    created = dict(item for group in create_owner_schema(tx) for item in group.items())
    if canonicity.TABLE in created or canonicity.fill_pending(tx):
        canonicity.converge(tx, origin="unknown")
    _record_objects(tx, created)
    # These are schema tables an earlier pass may not have created.
    if created.keys() & {
        "page_admission", "prior_paths", "graph_unit_links", "unit_categories", "graph_unit_categories",
        canonicity.TABLE,
        block_names.TABLE, block_names.CONFLICTS, referrer_review.TABLE, *scope_sets.TABLES,
        *sensitivity_lineage.TABLES,
    }:
        # Earlier batches wrote no rows for a new table, so the cursor cannot skip those pages.
        tx.execute("DELETE FROM store_meta WHERE key = ?", (PASS,))
    if "sensitivity_items" in created:
        # The page pass derives page lineage. The following store-thread ticks derive binaries and Records rows.
        sensitivity_lineage.owe_every_binary(tx)
        sensitivity_lineage.owe_every_row(tx)
        sensitivity_lineage.prove_name_rule(tx)
    if "inbound_links" in created:
        held = frozenset(row[0] for row in tx.execute("SELECT path FROM store_pages"))
        vault.derive_inbound_rows(root, tx, include=lambda rel: rel not in held)


def _record_objects(tx: Connection, objects: dict[str, str]) -> None:
    """Record store objects (name -> type) with the ones that migration created, so a rollback drops them too."""
    tx.executemany("INSERT OR IGNORE INTO store_mode_objects(name, type) VALUES (?, ?)", list(objects.items()))


def adopt_change_journal(tx: Connection) -> None:
    """Give a store that was migrated before the lexical change journal existed its journal, in ``tx``.

    An empty journal is correct the moment it exists, because a reader patches only from a position that
    the journal holds. So no page is derived again and no owner pass runs. Every journal object is recorded,
    including any that a partial journal already had, so a rollback drops them all. Each derivation calls it,
    and the first one after an upgrade creates the journal; until then every recall after a write reads every
    row. A failure leaves the store as it was and lets the derivation go on, because a missing journal only
    makes those reads slower, while a failed derivation would leave every later write underived.
    """
    if lexstore.change_journal_complete(tx):
        return
    from .migrate import schema_objects

    tx.execute("SAVEPOINT adopt_change_journal")
    try:
        lexstore.create_change_journal(tx)
        required, _held = lexstore.change_journal_objects(tx)
        kinds = schema_objects(tx)
        _record_objects(tx, {name: kinds[name] for name in sorted(required) if name in kinds})
    except sqlite3.Error as error:
        tx.execute("ROLLBACK TO adopt_change_journal")
        _log.warning("store change journal not adopted (%s); recall reads every row after a write", error)
    tx.execute("RELEASE adopt_change_journal")


def _due(conn: Connection, root: Path) -> tuple[str, Registry]:
    registry = read(conn, include_link_proof=True)
    # No mode row means not a store-mode vault: there is nothing to derive. A current store owes a limit
    # batch while its category limit differs from this build's; any other state owes the full pass first.
    if registry.target is None or (registry.state == CURRENT and not registry.category_limit_behind):
        return IDLE, registry
    return (WAITING if waiting_on(conn, root) else READY), registry


def _cursor(tx: Connection) -> dict | None:
    """Only a cursor from this derivation generation can attest the pages before it."""
    row = tx.execute("SELECT value FROM store_meta WHERE key = ?", (PASS,)).fetchone()
    if row is not None:
        try:
            recorded = json.loads(row[0])
            if (isinstance(recorded, dict) and isinstance(recorded.get("after"), str)
                    and all(recorded.get(key) == value for key, value in _generation().items())):
                recorded["target"] = int(recorded["target"])
                return recorded
        except (ValueError, KeyError, TypeError):
            pass  # An unreadable cursor starts the pass over.
    return None


def _generation() -> dict[str, int]:
    """The versions that can attest to the rows before a saved cursor."""
    return {
        "owner_schema": OWNER_SCHEMA_VERSION,
        "lexical_schema": lexstore.SCHEMA_VERSION,
        "parser_version": semantic_index.PARSER_VERSION,
        "admission_version": page_admission.FACTS_VERSION,
    }


def _settle_category_limit(
    root: Path, writer, registry: Registry, *, deadline: float | None, stop: Callable[[], bool] | None,
) -> str:
    """Scan one batch of pages after the limit cursor and derive those whose text holds a longer list.

    A store derived under a lower category limit read a longer list as plain Markdown, and the limit enters
    no generation, so only those pages change. The batch walks the full pass's page domain (``page_domain``:
    stored pages and the files the store does not own), reads up to ``BATCH_PAGES`` of them in path order from
    their stored bodies or from disk, keeps each that
    ``semantic_units.holds_longer_category_list`` finds, derives them in the batch's transaction and saves
    the cursor with them. It moves the store revision only when it derived a page. The batch that reaches
    the end records this build's limit and drops the cursor.
    """
    recorded = semantic_units.EARLIER_MAX_CATEGORIES if registry.category_limit is None else registry.category_limit
    # A lowered limit changes the pages over the new one, and a raised one those over the old one.
    floor = min(recorded, semantic_units.MAX_CATEGORIES)
    # Class scopes read the lineage that this batch can change, as in the full pass.
    current = policy.load(root)
    with writer.handle.transaction(collection_free=not current.class_scope_ids and not current.blocked) as tx:
        row = tx.execute("SELECT value FROM store_meta WHERE key = ?", (CATEGORY_LIMIT_PASS,)).fetchone()
        found = "" if row is None else str(row[0])
        bodies = tx.execute(
            f"WITH batch AS ({page_domain(tx, 'WHERE path > ?1')} ORDER BY path LIMIT ?2) "
            "SELECT batch.path, store_pages.body FROM batch LEFT JOIN store_pages ON store_pages.path = batch.path "
            "ORDER BY batch.path",
            (found, BATCH_PAGES),
        ).fetchall()
        scanned = [path for path, _body in bodies]
        kept = []
        for path, body in bodies:
            if body is None:
                try:
                    source = file_source(root, path)
                except OSError:
                    continue
                if source is None:
                    continue
                body = source[0]
            if _holds_longer_list(body, floor):
                kept.append(path)
        revision = tx.execute("SELECT revision FROM store_mode WHERE id = 1").fetchone()[0]
        before = resident_catalogue.batch_start(root, tx, revision) if kept else None
        derived, delta = _derive_pieces(tx, root, writer, kept, before, deadline=deadline, stop=stop)
        if derived:
            # Derived rows changed with no page commit: moving the revision makes every cache keyed on it see that.
            tx.execute("UPDATE store_mode SET revision = ? WHERE id = 1", (revision + 1,))
            _set(tx, BATCH_REVISION, str(revision + 1))
            # The bytes did not change, so their vector stamps still prove rows without the new units.
            _owe_vectors(root, kept[:derived])
        if derived < len(kept):
            # A batch that stopped early resumes after the last page it derived.
            _set(tx, CATEGORY_LIMIT_PASS, kept[derived - 1])
            outcome = ADVANCED
        elif len(scanned) < BATCH_PAGES:
            _record_category_limit(tx)
            outcome = DONE
        else:
            _set(tx, CATEGORY_LIMIT_PASS, scanned[-1])
            outcome = ADVANCED
        if delta is not None:
            indexed = len(delta.catalogue[0]) if delta.catalogue is not None else None
            after = vault_triple(tx, revision + 1, indexed_pages=indexed)
    if delta is not None:
        # After the commit, as the full pass does: a rolled-back batch leaves the catalogue where it stood.
        resident_catalogue.remember(root, after, delta.catalogue)
    return outcome


def _owe_vectors(root: Path, paths: list[str]) -> None:
    """Owe vectors for the derived pages; a failure is logged and leaves the batch to commit.

    Rolling the batch back would fail again on every tick. Without the debt the derived units only wait
    for the page's next vector change, as any unit does whose vectors the drain has not caught up with.
    """
    from . import vectors

    try:
        vectors.owe(root, paths)
    except (OSError, sqlite3.Error) as error:
        _log.warning("vectors not owed for %d page(s) after a category limit batch (%s)", len(paths), error)


def _holds_longer_list(body: bytes, limit: int) -> bool:
    try:
        text = bytes(body).decode("utf-8")
    except UnicodeDecodeError:
        return False  # The parser reads no unit from bytes that are not text.
    return semantic_units.holds_longer_category_list(text, limit)


def _record_category_limit(tx: Connection, limit: int | None = None) -> None:
    """Record the category limit that every page's rows now reflect, by default this build's, and drop
    the limit cursor, so a lower record than this build's limit scans every page again."""
    _set(tx, CATEGORY_LIMIT, str(semantic_units.MAX_CATEGORIES if limit is None else limit))
    tx.execute("DELETE FROM store_meta WHERE key = ?", (CATEGORY_LIMIT_PASS,))


def _pass_category_limit(cursor: dict | None) -> int:
    """The lowest category limit a full pass derived its pages under.

    The limit enters no generation (``_generation``), so an older build's cursor stays valid in this build.
    A pass that starts here derives under this build's limit; a resumed one keeps its cursor's limit, and a
    cursor that records none comes from a build before the limit rose.
    """
    if cursor is None:
        return semantic_units.MAX_CATEGORIES
    recorded = cursor.get("category_limit")
    if type(recorded) is not int:
        return semantic_units.EARLIER_MAX_CATEGORIES
    return min(recorded, semantic_units.MAX_CATEGORIES)


def _category_limit(value: str | None) -> int | None:
    """The recorded limit; a store that records none was derived under the earlier limit."""
    return semantic_units.EARLIER_MAX_CATEGORIES if value is None else _revision(value)


def _revision(value: str | None) -> int | None:
    try:
        return None if value is None else int(value)
    except ValueError:
        return None


def _set(tx: Connection, key: str, value: str) -> None:
    tx.execute(
        "INSERT INTO store_meta(key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )


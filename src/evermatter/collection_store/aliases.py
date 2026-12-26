"""Retired item paths of converted collections (design §17, OpenSpec C2.4).

Converting a collection to summary mode removes its item files and keeps each row's former view
path in ``items.view_path`` as that row's retired alias (``CollectionWriter.convert_to_summary``).
A read of a retired path answers the stored row as the collection's governed query releases it,
with its body for a reader of the whole row, read-only and labelled as a store row. Nothing writes
the file back. A wikilink that names a retired path resolves through ``link_target`` to the same row,
and the links of one query resolve through one ``LinkTargets``, which reads each collection once.
"""

from __future__ import annotations

import json
from contextvars import ContextVar

from .. import collection_profiles
from .. import structured_collections as collections
from .connection import CollectionStoreError
from .preview import bound_writer, canonical_read
from .summary import SUMMARY

#: Set while a link check reads rows. A query that runs inside that read leaves its own links to
#: retired paths unresolved: the check answers only whether a row is released, so this bounds the
#: nesting at one row, even where rows link to each other.
_CHECKING_LINK = ContextVar("exomem_retired_link_check", default=False)
#: The row of a summary collection that keeps ``path`` as its retired alias.
_SUMMARY_ITEMS = "FROM items i JOIN collections c ON c.collection_id=i.collection_id WHERE c.view_mode=?"


def retired(conn, path):
    """``(collection_id, item_key)`` of the row whose retired alias is ``path``, or None."""
    return conn.execute(
        f"SELECT i.collection_id,i.item_key {_SUMMARY_ITEMS} AND i.view_path=?", (SUMMARY, path),
    ).fetchone()


@canonical_read(projection=True)
def read(vault_root, path):
    """The stored row behind the retired item path ``path``, or None.

    None also when the caller may not read that row, so a withheld row reads as a missing file.
    """
    from .. import record_governance

    writer = bound_writer(vault_root)
    found = None if writer is None else retired(writer.connection, path)
    if found is None:
        return None
    cid, key = found
    try:
        with writer.read_collection(cid) as manifest:
            profile = collection_profiles.profile_for(manifest.semantic_profile)
            result = record_governance.query_collection(
                vault_root, manifest, semantic_profile=manifest.semantic_profile,
                filters=[{"column": profile.item_id_property, "op": "eq", "value": key}], limit=1)
            body = writer.row_body(cid, key) if result.rows else {}
    except collections.CollectionError as error:
        if error.code == "COLLECTION_NOT_FOUND":
            return None
        raise
    if not result.rows:
        return None
    return {
        "outcome": (f"This item file was retired when its collection moved to the collection store. "
                    f"This is its stored row, read-only; change it with {profile.tool}."),
        "path": path,
        "store_row": result.rows[0],
        # A link field the query could not check is named, so a link left out never reads as absent.
        **({"unresolved_links": list(result.unresolved_links)} if result.unresolved_links else {}),
        **({"links_without_page": record_governance.links_without_page(result.links_without_page)}
           if result.links_without_page else {}),
        **body,
        "collection": manifest.path,
        "collection_id": cid,
        "source": "collection store",
        "read_only": True,
    }


def read_named(vault_root, path):
    """``read`` for every spelling of ``path`` that a direct page read accepts, or None.

    Those spellings drop the managed root prefix, the ``.md`` suffix or both, as a wikilink does.
    """
    from .. import get_page

    for spelling in get_page.spellings(path):
        if (row := read(vault_root, spelling)) is not None:
            return row
    return None


def link_target(vault_root, target):
    """The retired item path that the wikilink page key ``target`` names, or None.

    None also when the caller may not read the row, so a withheld row reads as a missing page. A
    caller that resolves many links resolves them through one ``LinkTargets`` instead.
    """
    return LinkTargets(vault_root)(target)


def retired_spellings(target):
    """The Markdown paths of a cleaned wikilink key that a collection could own."""
    from .. import get_page
    from . import ownership

    # The link parser removed one Markdown suffix. Restore it even when the name contains a dot.
    return tuple(path for path in get_page.spellings(target + ".md") if ownership.relevant(path))


@canonical_read
def stored_link_targets(vault_root, targets, *, reader=None):
    """Map each requested name reserved by a readable row to its retired item path.

    The rows are decided for the caller of the request. A `reader`, its principal and purpose, that is not that caller,
    such as the provider of a model, gets no name.
    """
    from . import ownership, runtime

    if _CHECKING_LINK.get():
        return {}
    spellings = {target: retired_spellings(target) for target in targets}
    paths = {path for forms in spellings.values() for path in forms}
    if not paths:
        return {}
    if bound_writer(vault_root) is None:
        proof = ownership.current(vault_root)
        paths = {path for path in paths if proof.owner(vault_root, path) is not None}
        if not paths:
            return {}
    # A named, owned path needs a decision even if the serving store has released its idle writer.
    return runtime.read_served(vault_root, lambda: _stored_link_targets(vault_root, spellings, paths, reader), queue=True)


def _stored_link_targets(vault_root, spellings, paths, reader):
    from .. import request_budget
    from ..query_engine import reference_resolution, runtime
    writer = bound_writer(vault_root)
    if writer is None:
        raise collections.CollectionError(
            collections.STORE_UNAVAILABLE, "The collection store could not check the retired link paths.",
        )
    checking = _CHECKING_LINK.set(True)
    try:
        rows = writer.connection.execute(
            f"SELECT i.view_path,i.collection_id,i.row_id {_SUMMARY_ITEMS} "
            "AND i.view_path IN (SELECT value FROM json_each(?)) ORDER BY i.collection_id",
            (SUMMARY, json.dumps(sorted(paths))),
        ).fetchall()
        groups = {}
        for path, cid, row_id in rows:
            groups.setdefault(cid, {})[row_id] = path
        admitted = set()
        for cid, by_id in groups.items():
            request_budget.checkpoint()
            try:
                with writer.read_collection(cid):
                    if reader is not None and reader != (writer._operation.who, writer._operation.purpose):
                        continue
                    runtime.charge_queued_record_visits(len(by_id))
                    released = reference_resolution.decide_release(
                        writer._operation, writer.connection, cid, list(by_id), check=request_budget.checkpoint,
                    )
            except collections.CollectionError as error:
                # Withheld collections reserve no name for this caller. A budget refusal proves nothing.
                if error.code == "COLLECTION_NOT_FOUND":
                    continue
                raise
            admitted.update(by_id[row_id] for row_id in released)
        return {
            target: path
            for target, forms in spellings.items()
            if (path := next((form for form in forms if form in admitted), None)) is not None
        }
    finally:
        _CHECKING_LINK.reset(checking)


def batch_link_targets(vault_root, raw_targets):
    """Make one retired-path lookup for the links in a resolution pass, only when needed."""
    from .. import vault

    proved = None

    def lookup(target):
        nonlocal proved
        if not retired_spellings(target):
            return None
        if proved is None:
            proved = stored_link_targets(
                vault_root,
                {vault.wikilink_page_key(vault.split_wikilink_target(raw)[0]) for raw in raw_targets()},
            )
        return proved.get(target)

    return lookup


class LinkTargets:
    """``link_target`` for the links of one query: each linked collection's rows are read once.

    The keys that it keeps hold for one caller and one read snapshot, so a caller makes one for a
    query and drops it with that query.
    """

    def __init__(self, vault_root, *, report_refusals=False):
        self.root = vault_root
        self.report_refusals = report_refusals
        #: For each collection read, the keys of the rows that the caller may read.
        self.released = {}

    def __call__(self, target):
        """The retired item path that the wikilink path ``target`` names, or None.

        None also when the caller may not read the row, so a withheld row reads as a missing page.
        """
        from ..cli_ops import OpError

        if _CHECKING_LINK.get():
            return None
        checking = _CHECKING_LINK.set(True)
        try:
            return _link_target(self.root, target, self.released, report_refusals=self.report_refusals)
        except (OpError, CollectionStoreError, collections.CollectionError):
            if self.report_refusals:
                raise
            # A store or row this process cannot read leaves the link a forward reference, as before conversion.
            return None
        finally:
            _CHECKING_LINK.reset(checking)


@canonical_read
def _link_target(vault_root, target, released, *, report_refusals=False):
    """``LinkTargets`` under one read snapshot, keeping each collection's released keys in ``released``."""
    writer = bound_writer(vault_root)
    if writer is None:
        for spelling in retired_spellings(target):
            if (row := read(vault_root, spelling)) is not None:
                return row["path"]
        return None
    for spelling in retired_spellings(target):
        found = retired(writer.connection, spelling)
        if found is None:
            continue
        cid, key = found
        if cid not in released:
            released[cid] = _released_keys(writer, cid, report_refusals=report_refusals)
        if key in released[cid]:
            return spelling
    return None


def _released_keys(writer, cid, *, report_refusals=False):
    """The keys of the rows of collection ``cid`` that the caller may read, or none if it cannot read them.

    One read of the collection's governed rows: the row release that its query and ``read`` apply,
    without the query's shaping or the rows' own link checks.
    """
    from ..cli_ops import OpError

    try:
        with writer.read_collection(cid):
            rows = writer._operation.authorized_rows(cid)[0]
    except (OpError, CollectionStoreError, collections.CollectionError) as error:
        if report_refusals and error.code != "COLLECTION_NOT_FOUND":
            raise
        # Each link into a collection this process cannot read stays a forward reference.
        return frozenset()
    return frozenset(row["item_key"] for row in rows)

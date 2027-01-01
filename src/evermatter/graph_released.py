"""A restricted store caller's graph reads, cut to the rows that caller is released.

OpenSpec join-page-visibility-in-the-store, task 4.1 (D9, D10). A graph reader that counts rows for a
caller, whether in a LIMIT, a cap or a "does it fit" test, must count only the rows that caller is
released. The governed views decide that for the pages the store owns, so a withheld page's rows
never spend a bound. A path that no store page holds keeps the release check its reader already
makes in Python, so such a row passes the cut here.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable, Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class Released:
    """The SQL that cuts a graph statement to the rows its caller is released, for one governed connection.

    Each predicate names the column that it tests, so a reader appends it to the WHERE of a statement
    before the statement's LIMIT. `edges`, `nodes` and `links` are the connection's trusted sources: they
    read the stored rows whole, and the predicates cut them, so a column that no governed view exposes (an
    edge's relation, a node's `text`) is still served. A statement that needs more columns than
    `nodes` holds reads the trusted `graph_node_rows` source and appends `node`, which keys the row to the released
    set.
    """

    edges: str
    nodes: str
    pages: str
    links: str

    @classmethod
    def of(cls, conn: sqlite3.Connection) -> Released:
        """The cut for `conn`, which must carry the caller's bound view: an unbound connection raises."""
        from .governance import trusted_views
        from .vault_store import governed_views

        ready = governed_views.ready(conn)
        return cls(
            edges=trusted_views.source(ready, "graph_edges"),
            nodes=trusted_views.source(ready, "graph_nodes"),
            pages=trusted_views.source(ready, "store_pages_meta"),
            links=trusted_views.source(ready, "graph_dependencies"),
        )

    def node(self, key: str) -> str:
        """SQL: the node that `key` names is released, or is no store page's (a placeholder, or a path outside the store)."""
        return (
            f"(EXISTS (SELECT 1 FROM released_nodes AS rn WHERE rn.node_key = {key}) OR NOT EXISTS ("
            f"SELECT 1 FROM {self.nodes} AS kn JOIN {self.pages} AS sp ON sp.path = kn.path "
            f"WHERE kn.node_key = {key}))"
        )

    def author(self, alias: str) -> str:
        """SQL: the row `alias` (an edge or a link) is authored by a released page, or by none that the store owns.

        It leaves the row's ends alone, for a reader that counts an edge to a withheld page as an unresolved
        target, the same as an edge to a page that does not exist.
        """
        return self.node(f"'file:' || {alias}.source_path")

    def page(self, path: str) -> str:
        """SQL: the page at `path` is released, or is no store page's (a path outside the store, or a placeholder)."""
        return (
            f"(EXISTS (SELECT 1 FROM released_pages AS rp WHERE rp.path = {path}) "
            f"OR NOT EXISTS (SELECT 1 FROM {self.pages} AS sp WHERE sp.path = {path}))"
        )

    def edge(self, alias: str) -> str:
        """SQL: the row `alias` of the edges is released: its author and both ends are, or are no store page's.

        `released_edges` decides a row whose three members the store holds. A row that reaches a path
        outside the store is decided by each member the store holds, so a withheld author or end cuts
        it before it counts, whatever its other members are.
        """
        return (
            f"(EXISTS (SELECT 1 FROM released_edges AS re WHERE re.edge_key = {alias}.edge_key) "
            f"OR ({self.page(f'{alias}.source_path')} "
            f"AND {self.node(f'{alias}.src_key')} AND {self.node(f'{alias}.dst_key')}))"
        )

    def edges_by_page(
        self, conn: sqlite3.Connection, alias: str, src: str, dst: str,
    ) -> EdgesByPage | None:
        """The rule of `edge` for a statement that reads every edge of a hub, or None if the request has no page cut.

        `edge` probes the governed views for each member of each row, and each probe decides that page's
        level again. A statement that joins the nodes `src` and `dst` of the edge `alias` reads instead how
        the store holds each member, and the rule is applied with the released pages that the request has
        read once.
        """
        from .vault_store import governed_views

        cut = governed_views.page_cut(conn, "released_pages")
        if cut is None:
            return None

        def node_state(node: str, page: str) -> str:
            # `released_nodes` holds a node only while its page's bytes are the ones it was read from.
            return (
                f"CASE WHEN {page}.path IS NULL THEN {_UNSTORED} WHEN {page}.sha256 = {node}.source_hash "
                f"AND NOT EXISTS (SELECT 1 FROM store_derivation_queue AS dq WHERE dq.path = {node}.path "
                f"AND dq.failed_code IS NULL) THEN {_STORED} ELSE {_BEHIND} END"
            )

        return EdgesByPage(
            cut.paths,
            f"LEFT JOIN {self.pages} AS cut_src ON cut_src.path = {src}.path "
            f"LEFT JOIN {self.pages} AS cut_dst ON cut_dst.path = {dst}.path "
            f"LEFT JOIN {self.pages} AS cut_author ON cut_author.path = {alias}.source_path ",
            f"{src}.path, {node_state(src, 'cut_src')}, {dst}.path, {node_state(dst, 'cut_dst')}, "
            f"{alias}.source_path, CASE WHEN cut_author.path IS NULL THEN {_UNSTORED} ELSE {_STORED} END",
        )


#: How the store holds the page of an edge's member: not at all, at other bytes than the member was read from (or
#: awaiting its derivation), or as the member was read.
_UNSTORED, _BEHIND, _STORED = 0, 1, 2


@dataclass(frozen=True, slots=True)
class EdgesByPage:
    """`Released.edge` applied to rows that were read: the released pages, and the SQL that a statement adds for it.

    A statement appends `joins` to its FROM and `columns` to the end of its SELECT, and passes its rows to `released`.
    """

    paths: frozenset[str]
    joins: str
    columns: str

    def released(self, rows: Iterable[tuple]) -> list[tuple]:
        """The rows that `Released.edge` keeps, in their order and without the columns that the cut added."""
        paths = self.paths

        def keeps(path: str | None, state: int) -> bool:
            return state == _UNSTORED or (state == _STORED and path in paths)

        return [
            row[:-6] for row in rows
            if keeps(row[-6], row[-5]) and keeps(row[-4], row[-3]) and keeps(row[-2], row[-1])
        ]


@contextmanager
def governed_reads(vault_root: Path, *, purpose: str | None = None) -> Iterator[bool]:
    """Bind the caller's governed store views for a graph read, and yield whether the read is governed.

    A read is governed when the vault is in store mode, the caller is restricted and no writer is bound: its graph reads
    then cut each statement with `Released`, and the owner's read and a file-mode vault's are left as
    they were. The binding is the one that `commands.op_graph_context` made for a unit reference, now
    made once for every graph reader that serves a restricted store caller.
    """
    from .collection_store.preview import bound_writer
    from .governance import egress
    from .governance.principal import effective_principal
    from .vault_store import governed_views
    from .vault_store import read as store_read
    from .vault_store.mode import store_mode_for_reads

    root = Path(vault_root)
    # A bound writer decides each page through its own operation. The admitted view withholds every page from a
    # caller whose operation it cannot name (`egress.release_basis`), so such a read keeps the route it always had.
    governed = (store_mode_for_reads(root) and egress.caller_restricted(root, purpose=purpose)
                and bound_writer(root) is None)
    with ExitStack() as scope:
        if governed:
            scope.enter_context(store_read.request_snapshot(root))
            snapshot = scope.enter_context(store_read.snapshot(root))
            # Binding builds the admitted view, which reads the admission rows, so their state is checked first.
            governed = not governed_views.admission_rows_behind(snapshot.connection)
            if governed:
                conn = scope.enter_context(snapshot.governed(principal=effective_principal(), purpose=purpose))
                governed = governed_views.decides_by_page(conn)
        yield governed

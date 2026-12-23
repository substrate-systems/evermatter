"""`OperationAuthorization.allows_files`: a restricted reader's page answers, decided together in store mode.

Each answer must be the one a new operation's `allows_file` gives for that path alone, for every reader and
every kind of page. The pages that stored facts prove are decided together; every other kind takes the
scalar chain. A restricted Records timeline decides the pages its link values name this way, and the next
read after a policy edit, a retag or a move answers from the new state.

The lamps, manuals and dates are invented.
"""

from __future__ import annotations

import functools
import math
import sqlite3
import sys
from contextlib import closing, contextmanager

import pytest
from test_collection_field_admission import GUEST
from test_connector_boundary import PRIVATE, PUBLIC, configured_boundary  # noqa: F401
from test_governance_egress import SCOPE_ID, _external, _gov_dir, write_rule
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_record_timeline_query import LAMPS_PATH, OWNER, build, from_index, manifest, query
from test_record_timeline_schema import LAMPS
from test_vault_store_admission_batches import apply_case, exception_corpus
from test_vault_store_kept_admission import bound
from test_vault_store_migration import build_indexes, migrate_apply, vault  # noqa: F401
from test_vault_store_read_write import put
from test_vault_store_readers import EXTERNAL

from evermatter import state_paths
from evermatter import structured_collections as collections
from evermatter.cli_ops import OpError
from evermatter.collection_store import connection
from evermatter.collection_store import governance as store_governance
from evermatter.collection_store.writer import CollectionWriter
from evermatter.governance import lifecycle, policy, trusted_views
from evermatter.governance.principal import RequestPrincipal, library_scope, request_scope
from evermatter.query_engine import runtime as query_runtime
from evermatter.vault_store import read, write

OPEN = "Knowledge Base/Notes/Open.md"
HIDDEN = "Knowledge Base/Notes/Hidden.md"
PURPOSE = "Knowledge Base/Notes/Purpose.md"
GONE = "Knowledge Base/Notes/Gone.md"
EXCLUDED = "Knowledge Base/Private/Ledger.md"
STALE_FACTS = "Knowledge Base/Notes/Stale-facts.md"
AUDIT = RequestPrincipal(audience_id=EXTERNAL.audience_id, surface="mcp", purpose="audit")


@contextmanager
def store_request(root, who):
    """One store-mode read request for `who`, with the store thread's writer bound."""
    with bound(root) as held, request_scope(who), policy.request_policy_snapshot(), \
            state_paths.resolution_scope(), read.request_snapshot(root):
        yield held


def new_operation(root, held):
    return closing(store_governance.OperationAuthorization(root, held.connection, mutation=False,
                                                           cache=held.handle.release_cache))


def batch_answers(root, who, paths):
    with store_request(root, who) as held, new_operation(root, held) as operation:
        return operation.allows_files(paths)


def scalar_answers(root, who, paths):
    """Each path's answer from a new operation that decides that path alone."""
    answers = {}
    with store_request(root, who) as held:
        for path in paths:
            with new_operation(root, held) as operation:
                answers[path] = operation.allows_file(path)
    return answers


def scalar_calls(monkeypatch):
    """The paths that `allows_file` decided, in call order."""
    calls = []
    scalar = store_governance.OperationAuthorization.allows_file

    def recording(self, path, **arguments):
        calls.append(path)
        return scalar(self, path, **arguments)

    monkeypatch.setattr(store_governance.OperationAuthorization, "allows_file", recording)
    return calls


@pytest.fixture
def corpus(vault, monkeypatch):  # noqa: F811
    """Every exception kind a release decision has, plus a tombstoned page, a page that `_access.yaml` excludes
    and a page whose stored facts an older release wrote, in a store-mode vault."""
    pages = exception_corpus(vault)
    for rel in (GONE, EXCLUDED, STALE_FACTS):
        (vault / rel).parent.mkdir(parents=True, exist_ok=True)
        (vault / rel).write_text("---\ntitle: Beacon\ntype: note\n---\n\nA beacon links to [[Beacon]].\n")
    (vault / "Knowledge Base/_access.yaml").write_text("excluded:\n  - Private\n")
    real_tombstones = lifecycle.tombstoned_paths
    monkeypatch.setattr(lifecycle, "tombstoned_paths", lambda root: real_tombstones(root) | {GONE})
    build_indexes(vault)
    assert migrate_apply(vault) == 0
    with closing(sqlite3.connect(connection.store_path(vault))) as store, store:
        assert store.execute("UPDATE page_admission SET facts_version = facts_version - 1 WHERE path = ?",
                             (STALE_FACTS,)).rowcount == 1
    pages.paths = [path for path in [*pages.paths, GONE, EXCLUDED, STALE_FACTS] if ".." not in path]
    return pages


@pytest.mark.timeout(300)
def test_each_batched_answer_is_the_scalar_answer(vault, corpus, monkeypatch):  # noqa: F811
    """Defect: deciding pages together skips a floor or a scope that the scalar chain applies, so a reader
    sees a page that `allows_file` withholds, or loses one it releases."""
    calls = scalar_calls(monkeypatch)
    readers = (
        # (reader, whether the audit grant is active, the ordinary page that a scope withholds from it)
        (GUEST, False, None),
        (EXTERNAL, False, HIDDEN),
        (AUDIT, False, PURPOSE),
        (AUDIT, True, PURPOSE),
    )
    for selector in ('tags: [secret]\nexclude:\n  tags: [public]', 'paths: ["Notes/Hidden.md"]'):
        for who, granted, withheld in readers:
            case = (selector, who.audience_id, who.purpose, granted)
            apply_case(corpus, selector, granted)
            calls.clear()
            batch = batch_answers(vault, who, corpus.paths)
            decided_together = set(corpus.paths) - set(calls)
            assert batch == scalar_answers(vault, who, corpus.paths), case
            # Ordinary pages, a tombstoned one and an excluded one are decided together; the rest take the
            # scalar chain.
            assert {OPEN, HIDDEN, PURPOSE, GONE, EXCLUDED} <= decided_together, case
            assert STALE_FACTS not in decided_together, case
            assert batch[OPEN] is True and batch[GONE] is batch[EXCLUDED] is False, case
            if withheld is not None:
                assert batch[withheld] is False, case


@pytest.mark.timeout(300)
def test_a_connector_limited_owner_gets_the_scalar_answers(vault, configured_boundary, monkeypatch):  # noqa: F811
    """Defect: the batch reads the host ceiling wrongly or not at all, so a client that the host denies a scope
    reads that scope's pages."""
    _config, authenticate = configured_boundary
    build_indexes(vault)
    assert migrate_apply(vault) == 0
    calls = scalar_calls(monkeypatch)
    for client, expected in (("limited", {PUBLIC: True, PRIVATE: False}), ("full", {PUBLIC: True, PRIVATE: True})):
        who = authenticate(client)
        calls.clear()
        assert batch_answers(vault, who, [PUBLIC, PRIVATE]) == expected, client
        assert calls == [], client
        assert scalar_answers(vault, who, [PUBLIC, PRIVATE]) == expected, client


# --- a restricted Records timeline over linked pages ----------------------------------------------------------

GUIDES = 11
KEPT = "Knowledge Base/Manuals/Withheld/Kept.md"
GUIDE_TEXT = "---\ntitle: Lamp guide\ntype: note\n---\n\nHow to service a lamp.\n"


def guide(n):
    return f"Knowledge Base/Manuals/Open/Guide-{n}.md"


def link(path):
    """The link value that names `path`: its path under Knowledge Base, without `.md`."""
    return path.removeprefix("Knowledge Base/").removesuffix(".md")


def withhold(root, *paths):
    """Withhold from external readers the Withheld folder, each page tagged `withheld`, and `paths`."""
    selected = ", ".join(f'"{link(path)}.md"' for path in paths)
    target = _gov_dir(root) / "scopes" / "patterns.yaml"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(f'governance_version: 1\nid: {SCOPE_ID}\nname: Withheld\n'
                      f'paths: ["Manuals/Withheld/**"{", " + selected if selected else ""}]\ntags: [withheld]\n')


@pytest.fixture
def linked_lamps(vault, tmp_path):  # noqa: F811
    """A store-mode vault whose lamps each link one manual page: GUIDES open guides, then the withheld one."""
    pages = [guide(n) for n in range(GUIDES)] + [KEPT]
    for rel in pages:
        (vault / rel).parent.mkdir(parents=True, exist_ok=True)
        (vault / rel).write_text(GUIDE_TEXT)
    withhold(vault)
    write_rule(vault, ceiling=0)
    build_indexes(vault)
    assert migrate_apply(vault) == 0
    text = manifest("typed").replace("    status: {type: string}\n", "    status: {type: string}\n"
                                     "    manual: {type: link}\n")
    with connection.open_writer(connection.store_path(vault), lease_check=lambda: True) as handle, \
            library_scope():
        writer = CollectionWriter(vault, handle)
        writer.create_collection(LAMPS_PATH, text, why="declare", scaffold=False)
        for n, path in enumerate(pages):
            writer.append_record(LAMPS, item={"asset_tag": f"L-{n}", "manual": link(path)}, why="stock",
                                 effective_at="2026-03-01")
        yield writer


def build_index(writer, monkeypatch):
    """Request the `manual` span index, as a first read does, and build it."""
    warming = pytest.raises(OpError, from_index, monkeypatch, writer, timeline={"field": "manual"}).value
    assert warming.code == "TIMELINE_WARMING"
    build(writer)


def manuals(reply):
    """The link values that the reply's spans show; a link the caller may not follow shows none."""
    return sorted((span.get("value") or "") for span in reply["spans"])


def page_admission_reads(monkeypatch):
    """The SQL of each store read statement that reads the stored page facts, bare or through the connection's
    trusted view, whose name differs on each connection."""
    statements = []
    reader = connection.store_reader

    @contextmanager
    def traced(*args, **kwargs):
        with reader(*args, **kwargs) as conn:

            def record(sql):
                try:
                    facts = trusted_views.source(conn, "page_admission")
                except trusted_views.TrustedViewMissing:
                    facts = "page_admission"
                if f"FROM {facts} " in f"{sql} " or "FROM page_admission " in f"{sql} ":
                    statements.append(sql)

            conn.set_trace_callback(record)
            try:
                yield conn
            finally:
                conn.set_trace_callback(None)

    monkeypatch.setattr(connection, "store_reader", traced)
    return statements


@pytest.mark.timeout(300)
def test_a_restricted_timeline_decides_its_linked_pages_together(linked_lamps, monkeypatch):
    """Defect: a restricted timeline decides each linked page alone, one release chain and one facts read per
    page, so a field that links thousands of pages runs past the read's budget."""
    writer = linked_lamps
    open_values = [link(guide(n)) for n in range(GUIDES)]
    build_index(writer, monkeypatch)
    monkeypatch.setattr(read, "KEYS_PER_QUERY", 4)
    calls = scalar_calls(monkeypatch)
    statements = page_admission_reads(monkeypatch)
    for route, timeline_read in (("versions", query), ("index", functools.partial(from_index, monkeypatch))):
        calls.clear()
        statements.clear()
        reply = timeline_read(writer, who=_external(), timeline={"field": "manual"})
        # The caller's view finds the pages that no scope set decides with one statement, however many pages are linked.
        views = [sql for sql in statements if "failed_code IS NOT NULL" in sql]
        assert len(views) <= 1, (route, views)
        facts = [sql for sql in statements if sql not in views]

        assert manuals(reply) == sorted(["", *open_values]), route
        assert calls == [], route
        # Each linked page once, in batches of KEYS_PER_QUERY: the open guides and the withheld manual.
        assert len(facts) == math.ceil((GUIDES + 1) / 4), (route, facts)


@pytest.mark.timeout(300)
def test_the_next_restricted_read_hides_a_link_after_a_policy_edit_a_retag_or_a_move(linked_lamps):
    """Defect: a decision kept from an earlier read, or facts that describe a page's old bytes or path, keep
    showing a link that the caller may no longer follow."""
    writer = linked_lamps
    retagged, moved = guide(2), guide(3)

    def shown():
        return manuals(query(writer, who=_external(), timeline={"field": "manual"}))

    assert link(guide(1)) in shown()
    withhold(writer.root, guide(1))
    assert link(guide(1)) not in shown()

    assert link(retagged) in shown()
    write.commit(writer, put(retagged, GUIDE_TEXT.replace("type: note", "type: note\ntags: [withheld]").encode()))
    assert link(retagged) not in shown()

    assert link(moved) in shown()
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "test", moves=(
        write.PageMove(moved, "Knowledge Base/Manuals/Withheld/Guide-3.md"),)))
    after_move = shown()
    assert link(moved) not in after_move
    # Only the three changed links went; the owner still follows the moved one.
    assert len([value for value in after_move if value]) == GUIDES - 3
    assert link(moved) in manuals(query(writer, timeline={"field": "manual"}))


@pytest.mark.timeout(300)
@pytest.mark.parametrize("site", ["_prime_links", "_allows_simple_pages"])
def test_a_restricted_link_timeline_in_store_mode_stops_at_the_records_budget(linked_lamps, monkeypatch, site):
    """Defect: deciding the linked pages together runs outside the read's budget, so a restricted timeline
    runs on instead of refusing with the remediation that narrows it. The budget runs out only inside `site`,
    so an older check of the read cannot refuse first."""
    writer = linked_lamps
    build_index(writer, monkeypatch)
    expired_at = []
    real_expired = query_runtime.Deadline.expired

    def expired(self):
        frame = sys._getframe(1)
        name = frame.f_back.f_code.co_name if frame.f_code.co_name == "_within" else frame.f_code.co_name
        if name == site:
            expired_at.append(site)
            return query_runtime.QueryError("QUERY_TIMEOUT", "the read used its budget")
        return real_expired(self)

    monkeypatch.setattr(query_runtime.Deadline, "expired", expired)
    found = [pytest.raises(OpError, timeline_read, writer, who=_external(),
                           timeline={"field": "manual", "from": "2026-03-01"}).value
             for timeline_read in (query, functools.partial(from_index, monkeypatch))]

    assert expired_at
    assert [refused.code for refused in found] == ["QUERY_TIMEOUT"] * 2
    assert all("narrow from and to" in refused.details["remediation"] for refused in found)


@pytest.mark.timeout(300)
def test_pages_decided_one_by_one_spend_the_records_budget(vault, monkeypatch):  # noqa: F811
    """Defect: a batch holding pages that stored facts do not prove decides each alone outside the read's
    budget, so a read over many such pages runs on past it. The budget runs out only in that loop."""
    build_indexes(vault)
    assert migrate_apply(vault) == 0
    real_expired = query_runtime.Deadline.expired
    monkeypatch.setattr(
        query_runtime.Deadline, "expired",
        lambda self: (query_runtime.QueryError("QUERY_TIMEOUT", "the read used its budget")
                      if sys._getframe(1).f_code.co_name == "allows_files" else real_expired(self)))
    absent = [f"Knowledge Base/Notes/Absent-{n}.md" for n in range(3)]
    with store_request(vault, EXTERNAL) as held, new_operation(vault, held) as operation, \
            query_runtime.deadline_scope(query_runtime.Deadline(60_000)):
        refused = pytest.raises(collections.CollectionError, operation.allows_files, absent).value

    assert refused.code == "QUERY_TIMEOUT"


@pytest.mark.timeout(300)
def test_a_budget_refusal_from_a_page_decision_names_what_to_change(linked_lamps, monkeypatch):
    """Defect: the budget runs out inside a batch of page decisions, and the refusal leaves the read without the
    remediation that every other timeline refusal names, so the agent cannot tell the user what to change."""
    writer = linked_lamps

    def spent(self, paths):
        raise query_runtime.records_refusal(query_runtime.QueryError("QUERY_TIMEOUT", "budget spent"),
                                            query_runtime.Deadline(1))

    monkeypatch.setattr(store_governance.OperationAuthorization, "allows_files", spent)
    for arguments in ({}, {"filters": [{"column": "manual", "op": "contains", "value": "Guide"}]}):
        refused = pytest.raises(OpError, query, writer, who=_external(), timeline={"field": "manual"},
                                **arguments).value
        assert refused.code == "QUERY_TIMEOUT", arguments
        assert refused.details["remediation"], arguments


PLAIN = "Knowledge Base/Notes/Plain.md"
PUBLIC_NOTE = "Knowledge Base/Notes/Public.md"
NAMED = "Knowledge Base/Elsewhere/Named.md"
NAMED_ID = "00000000-0000-4000-8000-0000000000a1"
CLAIMED = "Knowledge Base/Elsewhere/Claimed.md"


@pytest.mark.timeout(300)
def test_a_scope_that_a_path_alone_cannot_decide_gets_the_same_answer_both_ways(vault):  # noqa: F811
    """Defect: a single-page decision places a Markdown page by its path alone, so a path scope's tag exclusion
    or a scope that names a page by memory ref is skipped, and the batch and the single page disagree: one of
    them shows a link that a page read withholds, or hides one it releases. A page that claims a container it
    does not sit in stays withheld, as a page read withholds it."""
    pages = {
        PLAIN: "---\ntitle: Plain\ntype: note\n---\n\nA plain note.\n",
        PUBLIC_NOTE: "---\ntitle: Public\ntype: note\ntags: [public]\n---\n\nA public note.\n",
        NAMED: f"---\ntitle: Named\ntype: note\nexomem_id: {NAMED_ID}\n---\n\nA named note.\n",
        CLAIMED: "---\ntitle: Claimed\ncontainer_member: null\n---\n\nA claimed note.\n",
    }
    for rel, text in pages.items():
        (vault / rel).parent.mkdir(parents=True, exist_ok=True)
        (vault / rel).write_text(text)
    write_rule(vault, ceiling=0)
    build_indexes(vault)
    assert migrate_apply(vault) == 0
    target = _gov_dir(vault) / "scopes" / "patterns.yaml"
    target.parent.mkdir(parents=True, exist_ok=True)
    cases = (
        # (the only scope, which the external reader may not see; each page's expected answer)
        ('paths: ["Notes/**"]\nexclude:\n  tags: [public]', {PLAIN: False, PUBLIC_NOTE: True, NAMED: True, CLAIMED: False}),
        (f'refs: ["exomem://memory/{NAMED_ID}"]', {PLAIN: True, PUBLIC_NOTE: True, NAMED: False, CLAIMED: False}),
    )
    for selector, expected in cases:
        target.write_text(f"governance_version: 1\nid: {SCOPE_ID}\nname: Withheld\n{selector}\n")
        assert batch_answers(vault, EXTERNAL, list(pages)) == expected, selector
        assert scalar_answers(vault, EXTERNAL, list(pages)) == expected, selector


@pytest.mark.timeout(300)
def test_a_deleted_pages_history_keeps_its_path_placement(vault):  # noqa: F811
    """Defect: a page with no bytes left is placed by bytes it does not have, so its history is withheld from
    every reader, the owner included, where its path alone placed it before."""
    build_indexes(vault)
    assert migrate_apply(vault) == 0
    write_rule(vault, ceiling=0)
    target = _gov_dir(vault) / "scopes" / "patterns.yaml"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(f'governance_version: 1\nid: {SCOPE_ID}\nname: Withheld\npaths: ["Notes/**"]\n')
    gone_inside, gone_outside = "Knowledge Base/Notes/Gone-inside.md", "Knowledge Base/Elsewhere/Gone-outside.md"

    def history(who, path):
        with store_request(vault, who) as held, new_operation(vault, held) as operation:
            return operation.allows_history_path(path)

    assert [history(OWNER, gone_inside), history(OWNER, gone_outside)] == [True, True]
    assert [history(EXTERNAL, gone_inside), history(EXTERNAL, gone_outside)] == [False, True]

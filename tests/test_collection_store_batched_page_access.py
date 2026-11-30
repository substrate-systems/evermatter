"""`OperationAuthorization.allows_files`: a restricted reader's page answers, decided together in store mode.

Each answer must be the one a new operation's `allows_file` gives for that path alone, for every reader and
every kind of page. The pages that stored facts prove are decided together; every other kind takes the
scalar chain.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing, contextmanager

import pytest
from test_collection_field_admission import GUEST
from test_connector_boundary import PRIVATE, PUBLIC, configured_boundary  # noqa: F401
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_admission_batches import apply_case, exception_corpus
from test_vault_store_kept_admission import bound
from test_vault_store_migration import build_indexes, migrate_apply, vault  # noqa: F401
from test_vault_store_readers import EXTERNAL

from exomem import state_paths
from exomem.collection_store import connection
from exomem.collection_store import governance as store_governance
from exomem.governance import lifecycle, policy
from exomem.governance.principal import RequestPrincipal, request_scope
from exomem.vault_store import read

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

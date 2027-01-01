"""The scope-set pass and the epoch it runs under: what moves the epoch, what the pass retries, and what it leaves alone.

OpenSpec join-page-visibility-in-the-store, batch 1 (tasks 1.3 to 1.5). Nothing reads a stored set yet, so each
test reads the tables the way a later reader's view will, through `scope_sets.current_rows`.
"""

from __future__ import annotations

import json
import logging
import shutil
import sqlite3
from contextlib import closing, contextmanager
from types import SimpleNamespace

from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_read_write import stored, writer  # noqa: F401
from test_vault_store_readers import EXTERNAL, restrict_external
from test_vault_store_rederive import served_store, settle_to_the_end  # noqa: F401
from test_vault_store_scope_sets import (
    FRAME,
    OPEN,
    SECRET,
    VIDEO,
    commit,
    kernel_set,
    page,
    stored_rows,
)

import evermatter
from evermatter import access, foreground_priority, runtime_resources, state_paths, warmup, writer_lease
from evermatter.collection_store import connection, preview, runtime
from evermatter.governance import (
    authorization_session_authority,
    connector_boundary,
    lifecycle,
    membership,
    policy,
    scope_sets,
)
from evermatter.governance.principal import RequestPrincipal, request_scope
from evermatter.vault_store import projector, read, rederive, scope_pass, verify, write

RAW = "Knowledge Base/Notes/__exomem_raw_v1__original.md"
FRAME_BODY = page("title: Frame\ntype: source\nparent_media: Knowledge Base/Evidence/Video/clip.mp4\n")
VIDEO_BODY = page("title: Video\ntype: source\ntags: [secret]\n")


def epoch(root):
    return scope_sets.current_basis(root).epoch


def run_pass(root, bound, retry, *, now=0.0, batch=scope_pass.BATCH_ROWS, limit=60):
    """Settle batch after batch, as the tick does, until a batch says there is nothing more to do now."""
    outcomes = []
    for _ in range(limit):
        outcomes.append(scope_pass.settle(root, bound, retry, now=now, batch=batch))
        if outcomes[-1] != rederive.ADVANCED:
            return outcomes
    raise AssertionError(f"the pass did not finish in {limit} batches: {outcomes}")


def answering(root, bound, paths):
    return scope_sets.current_rows(bound.connection, epoch(root), paths)


def governance(root):
    return root / "Knowledge Base" / "_Governance"


def test_the_epoch_moves_with_each_input_of_a_stored_set_and_with_no_per_request_input(stored, monkeypatch):  # noqa: F811
    """Defect: an input that changes a stored set and leaves the epoch alone, or an input that re-derives every page for nothing."""
    restrict_external(stored, 'tags: ["secret"]')
    seen = [epoch(stored)]

    def moves(label, change):
        change()
        current = epoch(stored)
        assert current not in seen, f"{label} left the epoch where it was"
        seen.append(current)

    scope_document = (governance(stored) / "scopes" / "secret.yaml")
    rule_document = (governance(stored) / "rules" / "secret-external.yaml")
    moves("a scope edit", lambda: scope_document.write_text(scope_document.read_text().replace('["secret"]', '["secret", "private"]')))
    moves("a rule edit", lambda: rule_document.write_text(rule_document.read_text().replace("ceiling: 0", "ceiling: 1")))
    (governance(stored) / "grants").mkdir()
    moves("a standing grant", lambda: (governance(stored) / "grants" / "standing.yaml").write_text(
        "governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FB9\nkind: standing\n"
        'scope_ids: ["01ARZ3NDEKTSV4RRFFQ69G5FAV"]\naudience: external\nceiling: 3\n'
    ))
    moves("an organisation cap", lambda: (governance(stored) / "rules" / "cap.yaml").write_text(
        "governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FBA\nkind: org_cap\n"
        'scope_ids: ["01ARZ3NDEKTSV4RRFFQ69G5FAV"]\naudience: external\nceiling: 2\n'
    ))
    moves("a release upgrade", lambda: monkeypatch.setattr(evermatter, "__version__", "9999.0.0"))

    healthy = epoch(stored)

    # A session grant, a caller's purpose and audience and a tombstone are applied for each request: reading one fails here.
    def never(*args, **kwargs):
        raise AssertionError("the epoch read a per-request input")

    monkeypatch.setattr(lifecycle, "tombstoned_paths", never)
    monkeypatch.setattr(authorization_session_authority, "active_session_grants", never)
    with request_scope(RequestPrincipal(audience_id=EXTERNAL.audience_id, surface="mcp", purpose="audit")):
        assert epoch(stored) == healthy


def test_the_pass_derives_every_page_for_a_new_epoch_and_visits_a_page_without_a_row_once(stored, writer, monkeypatch):  # noqa: F811
    """Defect: rows that keep the epoch they were derived under, or a pass that revisits by-design exceptions forever."""
    member = "Knowledge Base/Notes/Claim.md"
    commit(writer, {SECRET: page("title: Secret\ntags: [secret]\n"), OPEN: page("title: Open\ntype: note\n"),
                    member: page("title: Claim\ncontainer_member: null\n")})
    restrict_external(stored, 'tags: ["secret"]')
    retry = scope_pass.Retry()
    # The rows that the commit wrote belong to the epoch before the policy existed.
    assert answering(stored, writer, [SECRET, OPEN]) == {}

    derived = []
    real = scope_sets.refresh_row
    monkeypatch.setattr(scope_sets, "refresh_row", lambda conn, root, path, *rest: (derived.append(path), real(conn, root, path, *rest))[1])
    assert run_pass(stored, writer, retry)[-1] == rederive.DONE

    found = answering(stored, writer, [SECRET, OPEN, member])
    assert set(found) == {SECRET, OPEN}
    assert found[SECRET].scope_set_id != found[OPEN].scope_set_id
    assert member not in stored_rows(writer.connection)
    assert member in derived, "the pass visits a page that gets no row"

    derived.clear()
    assert scope_pass.pending(writer.connection, stored, retry) == rederive.IDLE
    assert run_pass(stored, writer, retry) == [rederive.IDLE]
    assert derived == []
    # An epoch move starts a pass again, and it visits the page once more.
    monkeypatch.setattr(evermatter, "__version__", "9999.0.0")
    assert run_pass(stored, writer, retry)[-1] == rederive.DONE
    assert derived.count(member) == 1


def test_a_child_derived_before_its_parent_waits_in_the_queue_and_the_pass_drains_the_queue_first(stored, writer):  # noqa: F811
    """Defect: a child that answers with a set derived against a parent that has since changed, or a queue that grows the derivation backlog."""
    restrict_external(stored, 'tags: ["secret"]')
    conn = writer.connection
    commit(writer, {FRAME: FRAME_BODY})
    assert stored_rows(conn)[FRAME][0] == scope_sets.UNRESOLVED
    backlog = conn.execute("SELECT COUNT(*) FROM store_derivation_queue").fetchone()[0]

    commit(writer, {VIDEO: VIDEO_BODY})
    assert {path for (path,) in conn.execute("SELECT path FROM scope_set_queue")} == {FRAME}
    assert conn.execute("SELECT COUNT(*) FROM store_derivation_queue").fetchone()[0] == backlog
    # Until the pass drains the queue the child is absent, though its parent's row answers.
    assert set(answering(stored, writer, [VIDEO, FRAME])) == {VIDEO}

    retry = scope_pass.Retry()
    # Plain rows of the old epoch wait too; with one row to a batch, the queue still goes first.
    assert scope_pass.settle(stored, writer, retry, batch=1) == rederive.ADVANCED
    assert not conn.execute("SELECT 1 FROM scope_set_queue").fetchone()
    assert set(answering(stored, writer, [VIDEO, FRAME])) == {VIDEO, FRAME}
    assert stored_rows(conn)[FRAME][1] == kernel_set(stored, FRAME, FRAME_BODY)

    # A parent whose bytes change takes its child out of the answers again, until the pass derives it.
    run_pass(stored, writer, retry)
    commit(writer, {VIDEO: page("title: Video\ntype: source\n")})
    assert set(answering(stored, writer, [VIDEO, FRAME])) == {VIDEO}
    run_pass(stored, writer, retry)
    assert set(answering(stored, writer, [VIDEO, FRAME])) == {VIDEO, FRAME}
    assert stored_rows(conn)[FRAME][1] == kernel_set(stored, FRAME, FRAME_BODY) == frozenset()


def test_a_page_committed_under_a_blocked_policy_gets_its_row_when_the_policy_recovers(stored, writer, monkeypatch):  # noqa: F811
    """Defect: a page that stays absent after the policy that blocked it recovers, until someone edits it."""
    (governance(stored) / "scopes").mkdir(parents=True)
    (governance(stored) / "scopes" / "bad.yaml").write_text("governance_version: 1\nid: not-an-id\n")
    commit(writer, {SECRET: page("title: Secret\ntags: [secret]\n")})
    retry = scope_pass.Retry()
    # A blocked policy writes nothing, so the pass has nothing it could write either.
    assert scope_pass.pending(writer.connection, stored, retry) == rederive.IDLE
    assert SECRET not in stored_rows(writer.connection)

    shutil.rmtree(governance(stored))
    restrict_external(stored, 'tags: ["secret"]')
    assert scope_pass.pending(writer.connection, stored, retry) == rederive.READY
    assert run_pass(stored, writer, retry)[-1] == rederive.DONE
    assert stored_rows(writer.connection)[SECRET][1] == kernel_set(stored, SECRET, page("title: Secret\ntags: [secret]\n"))
    assert stored_rows(writer.connection)[SECRET][1]


def test_a_policy_that_recovers_to_what_it_was_before_the_block_still_gets_the_rows_committed_under_the_block(stored, writer, monkeypatch):  # noqa: F811
    """Defect: a page that stays rowless after a broken policy file is put back, because the epoch it returns to is one the pass finished."""
    restrict_external(stored, 'tags: ["secret"]')
    commit(writer, {OPEN: page("title: Open\ntype: note\n")})
    retry = scope_pass.Retry()
    run_pass(stored, writer, retry)
    healthy = epoch(stored)

    broken = governance(stored) / "scopes" / "bad.yaml"
    broken.write_text("governance_version: 1\nid: not-an-id\n")
    # A restart reads the broken file with no earlier compile to serve instead, which blocks the policy.
    monkeypatch.setattr(policy, "_CACHE", {})
    monkeypatch.setattr(policy, "_LAST_GOOD", {})
    assert policy.load(stored).blocked
    assert epoch(stored) != healthy
    new_page = "Knowledge Base/Notes/Weather.md"
    commit(writer, {new_page: page("title: Weather\ntype: note\n")})
    assert new_page not in stored_rows(writer.connection)
    assert scope_pass.pending(writer.connection, stored, retry) == rederive.IDLE

    broken.unlink()
    assert epoch(stored) == healthy
    assert scope_pass.pending(writer.connection, stored, retry) == rederive.READY
    with request_scope(EXTERNAL), read.request_snapshot(stored), read.snapshot(stored) as snapshot:
        paths = {path for (path,) in snapshot.governed().execute("SELECT path FROM released_pages")}
        assert OPEN in paths and new_page not in paths

    run_pass(stored, writer, retry)
    with request_scope(EXTERNAL), read.request_snapshot(stored), read.snapshot(stored) as snapshot:
        paths = {path for (path,) in snapshot.governed().execute("SELECT path FROM released_pages")}
        assert {OPEN, new_page} <= paths


def test_a_raw_marked_page_gets_no_row_at_commit_or_in_the_pass_and_the_pass_visits_it_once_for_each_epoch(stored, writer, monkeypatch):  # noqa: F811
    """Defect: a stored set for a page that RAW protection withholds by its path, or a pass that revisits such a page without end."""
    commit(writer, {RAW: page("title: RAW\n"), OPEN: page("title: Open\ntype: note\n")})
    assert RAW not in stored_rows(writer.connection)

    visits = []
    for name in ("refresh_row", "refresh_from_facts"):
        real = getattr(scope_sets, name)
        monkeypatch.setattr(
            scope_sets, name, lambda conn, root, path, *rest, real=real: (visits.append(path), real(conn, root, path, *rest))[1]
        )
    restrict_external(stored, 'tags: ["secret"]')
    retry = scope_pass.Retry()
    assert run_pass(stored, writer, retry)[-1] == rederive.DONE
    assert RAW not in stored_rows(writer.connection) and OPEN in stored_rows(writer.connection)
    assert visits.count(RAW) == 1

    assert run_pass(stored, writer, retry) == [rederive.IDLE]
    assert visits.count(RAW) == 1
    monkeypatch.setattr(evermatter, "__version__", "9999.0.0")
    assert run_pass(stored, writer, retry)[-1] == rederive.DONE
    assert RAW not in stored_rows(writer.connection) and OPEN in stored_rows(writer.connection)
    assert visits.count(RAW) == 2


def test_the_pass_deletes_the_sets_that_no_row_names_when_it_finishes_an_epoch(stored, writer, monkeypatch):  # noqa: F811
    """Defect: a set table that keeps every set it ever stored and grows with each policy edit."""
    restrict_external(stored, 'tags: ["secret"]')
    commit(writer, {SECRET: page("title: Secret\ntags: [secret]\n"), OPEN: page("title: Open\ntype: note\n")})
    retry = scope_pass.Retry()
    run_pass(stored, writer, retry)

    def stored_sets():
        return {set_id for (set_id,) in writer.connection.execute("SELECT scope_set_id FROM scope_set")}

    named = {set_id for (set_id,) in writer.connection.execute("SELECT scope_set_id FROM page_scope_set")}
    assert len(named) == 2 and stored_sets() == named
    with writer.handle.transaction() as tx:
        tx.execute("INSERT INTO scope_set(scope_set_id, scope_ids) VALUES ('orphan', '[\"nobody\"]')")
    monkeypatch.setattr(evermatter, "__version__", "9999.0.0")
    assert run_pass(stored, writer, retry)[-1] == rederive.DONE
    assert stored_sets() == named


def drain(root, bound, retry, now):
    """Run every batch that is due at `now`, as the ticks would, until the pass has nothing due."""
    for _ in range(60):
        if scope_pass.pending(bound.connection, root, retry, now=now) != rederive.READY:
            return
        scope_pass.settle(root, bound, retry, now=now)
    raise AssertionError("the pass still had a batch due after 60 batches")


def test_an_unresolved_row_is_retried_on_a_doubling_delay_that_a_queue_entry_or_an_epoch_move_resets(stored, writer, monkeypatch):  # noqa: F811
    """Defect: a transient failure that hides a page until an edit, or a retry that hammers a page that stays unresolved."""
    restrict_external(stored, 'tags: ["secret"]')
    failing = {"on": True}
    real = membership.evaluate_subject

    def flaky(root, subject, compiled):
        if failing["on"] and subject.path == SECRET:
            raise membership.MembershipUnresolved(subject.path)
        return real(root, subject, compiled)

    monkeypatch.setattr(membership, "evaluate_subject", flaky)
    commit(writer, {SECRET: page("title: Secret\ntags: [secret]\n")})
    assert stored_rows(writer.connection)[SECRET][0] == scope_sets.UNRESOLVED
    retry = scope_pass.Retry()
    now = 1000.0
    # The pass for the epoch, then the first sweep over the unresolved row, which still fails.
    drain(stored, writer, retry, now)

    waits = []
    for _ in range(12):
        waits.append(retry.wait(now))
        assert scope_pass.pending(writer.connection, stored, retry, now=now) == rederive.IDLE
        now = retry.due
        assert scope_pass.pending(writer.connection, stored, retry, now=now) == rederive.READY
        drain(stored, writer, retry, now)
    assert waits == [2.0, 4.0, 8.0, 16.0, 32.0, 64.0, 128.0, 256.0, 512.0, 600.0, 600.0, 600.0]
    assert scope_pass.RETRY_CAP_SECONDS == 600.0

    # A queue entry for any page starts the delay over.
    writer.connection.execute("INSERT INTO scope_set_queue(path) VALUES (?)", (SECRET,))
    assert scope_pass.pending(writer.connection, stored, retry, now=now) == rederive.READY
    assert retry.delay == scope_pass.RETRY_FIRST_SECONDS and retry.wait(now) == 0.0
    drain(stored, writer, retry, now)
    assert retry.wait(now) == scope_pass.RETRY_FIRST_SECONDS
    # So does an epoch move.
    monkeypatch.setattr(evermatter, "__version__", "9999.0.0")
    assert scope_pass.pending(writer.connection, stored, retry, now=now) == rederive.READY
    assert retry.wait(now) == 0.0 and retry.delay == scope_pass.RETRY_FIRST_SECONDS

    # Once the kernel answers, a sweep resolves the row and nothing is owed any more.
    failing["on"] = False
    drain(stored, writer, retry, now)
    assert stored_rows(writer.connection)[SECRET][0] == scope_sets.RESOLVED
    assert scope_pass.pending(writer.connection, stored, retry, now=now + 3600) == rederive.IDLE


def test_a_registry_pass_leaves_the_epoch_alone_and_every_child_answering(stored, writer):  # noqa: F811
    """Defect: an epoch that moves with the registry pass, which would make every overlay edit re-derive the vault twice,
    or a registry pass that takes every frame out of the answers because it derived their parents again."""
    restrict_external(stored, 'tags: ["secret"]')
    commit(writer, {SECRET: page("title: Secret\ntags: [secret]\n"), VIDEO: VIDEO_BODY})
    commit(writer, {FRAME: FRAME_BODY})
    before = epoch(stored)
    retry = scope_pass.Retry()
    run_pass(stored, writer, retry)
    assert set(answering(stored, writer, [SECRET, VIDEO, FRAME])) == {SECRET, VIDEO, FRAME}

    with writer.handle.transaction() as tx:
        rederive._set(tx, rederive.OVERLAY_REVISION, str(read.current_revision(stored)))
    settle_to_the_end(stored, writer)

    assert epoch(stored) == before
    # The registry pass derived the parent again from the bytes its child was derived against: the child still answers.
    assert set(answering(stored, writer, [SECRET, VIDEO, FRAME])) == {SECRET, VIDEO, FRAME}
    assert scope_pass.pending(writer.connection, stored, retry) == rederive.IDLE


MEMBER_VIDEO_BODY = page("title: Video\ntype: source\ntags: [secret]\ncontainer_member: null\n")


def test_a_frame_without_a_row_is_derived_again_when_its_parent_becomes_plain_or_is_removed(stored, writer):  # noqa: F811
    """Defect: a frame that got no row while its parent was no plain page, which nothing derives once the parent
    is plain or gone: no row names it as that parent's child, and the pass has visited it for this epoch."""
    restrict_external(stored, 'tags: ["secret"]')
    conn = writer.connection
    retry = scope_pass.Retry()
    commit(writer, {VIDEO: MEMBER_VIDEO_BODY})
    commit(writer, {FRAME: FRAME_BODY})
    assert run_pass(stored, writer, retry)[-1] == rederive.DONE
    assert FRAME not in stored_rows(conn)

    commit(writer, {VIDEO: VIDEO_BODY})
    assert {path for (path,) in conn.execute("SELECT path FROM scope_set_queue")} == {FRAME}
    run_pass(stored, writer, retry)

    assert set(answering(stored, writer, [VIDEO, FRAME])) == {VIDEO, FRAME}
    assert stored_rows(conn)[FRAME][1] == kernel_set(stored, FRAME, FRAME_BODY) != frozenset()

    # A parent that is removed while its frame holds no row leaves the frame the row of a child without its parent.
    commit(writer, {VIDEO: MEMBER_VIDEO_BODY})
    run_pass(stored, writer, retry)
    assert FRAME not in stored_rows(conn)
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "retire", deletes=(write.PageDelete(VIDEO),)))
    run_pass(stored, writer, retry)
    assert stored_rows(conn)[FRAME] == (scope_sets.UNRESOLVED, None, VIDEO)


def test_a_frame_committed_with_its_parent_is_not_derived_against_the_facts_of_the_bytes_the_commit_replaced(stored, writer):  # noqa: F811
    """Defect: a frame derived before its parent in one commit, which reads from the old facts that the parent is
    plain and keeps that row: the row already names the parent's new hash, so the parent's derivation does not queue it.
    The store derives the pages of one commit in path order, so the frame comes first."""
    restrict_external(stored, 'tags: ["secret"]')
    conn = writer.connection
    retry = scope_pass.Retry()
    commit(writer, {VIDEO: VIDEO_BODY})
    commit(writer, {FRAME: FRAME_BODY})
    run_pass(stored, writer, retry)
    assert set(answering(stored, writer, [VIDEO, FRAME])) == {VIDEO, FRAME}

    # A part claim without its edge makes the parent no plain page, and the kernel still reads it as one.
    claiming = page("title: Video\ntype: source\ntags: [secret]\npart_of: elsewhere\n")
    commit(writer, {VIDEO: claiming, FRAME: FRAME_BODY + b"A second line.\n"})
    assert answering(stored, writer, [FRAME]) == {}
    run_pass(stored, writer, retry)

    # The parent is no plain page now, so its frame is a named exception and holds no row.
    assert FRAME not in stored_rows(conn)
    assert not conn.execute("SELECT 1 FROM scope_set_queue").fetchone()


def test_the_stored_rows_equal_one_derivation_from_the_files_after_migration_a_pass_and_an_owner_pass(stored, writer, tmp_path):  # noqa: F811
    """Defect: rows that migration, the pass or the owner pass leave different from what the files give, which
    verification must name."""
    expected = tmp_path / "expected.sqlite"

    def scope_differences():
        # The store writes its pages to files in the background; verification compares against those files.
        assert projector.Projector(stored, run=lambda work: work(writer)).run_pass().held == 0
        expected.unlink(missing_ok=True)
        verify.derive_expected(stored, expected)
        comparison = verify.compare_tables(writer.connection, expected)
        assert set(scope_sets.TABLES) <= set(comparison.tables)
        return [difference.table for difference in comparison.differences if difference.table in scope_sets.TABLES]

    # The vault that the fixture migrated: its rows came from the migration's staged copy.
    assert writer.connection.execute("SELECT COUNT(*) FROM page_scope_set").fetchone()[0] > 0
    assert scope_differences() == []

    restrict_external(stored, 'tags: ["secret"]')
    commit(writer, {
        SECRET: page("title: Secret\ntags: [secret]\n"), VIDEO: VIDEO_BODY, OPEN: page("title: Open\ntype: note\n"),
        RAW: page("title: RAW\n"),
    })
    commit(writer, {FRAME: FRAME_BODY})
    run_pass(stored, writer, scope_pass.Retry())
    assert scope_differences() == []

    with writer.handle.transaction() as tx:
        tx.execute(
            "UPDATE page_scope_set SET scope_set_id = (SELECT scope_set_id FROM scope_set WHERE scope_set_id != "
            "(SELECT scope_set_id FROM page_scope_set WHERE path = ?1) LIMIT 1) WHERE path = ?1",
            (SECRET,),
        )
    assert scope_differences() == ["page_scope_set"]

    # A store that an older build set up lacks the tables; its owner pass creates and fills them.
    with writer.handle.transaction() as tx:
        for table in scope_sets.TABLES:
            tx.execute(f"DROP TABLE {table}")
        tx.execute("DELETE FROM store_meta WHERE key = ?", (rederive.OWNER_SCHEMA,))
        rederive._set(tx, rederive.PASS, json.dumps({"target": read.current_revision(stored), "after": "zzzz"}))
    settle_to_the_end(stored, writer)
    run_pass(stored, writer, scope_pass.Retry())
    assert scope_differences() == []
    assert stored_rows(writer.connection)[SECRET][1]


def test_a_build_without_scope_sets_treats_the_newer_owner_version_as_current_and_keeps_the_facts(stored, writer, monkeypatch):  # noqa: F811
    """Defect: a git revert that sends the store back through an owner pass, or that loses the admission facts the older build serves."""
    commit(writer, {SECRET: page("title: Secret\ntags: [secret]\n")})
    monkeypatch.setattr(rederive, "OWNER_SCHEMA_VERSION", rederive.SCOPE_SETS_OWNER_VERSION - 1)
    assert rederive.read(writer.connection).state == rederive.CURRENT
    assert not rederive.owner_schema_behind(writer.connection)
    assert writer.connection.execute("SELECT simple FROM page_admission WHERE path = ?", (SECRET,)).fetchone() == (1,)
    # The ignored table still holds its rows and nothing reads them.
    assert writer.connection.execute("SELECT COUNT(*) FROM page_scope_set").fetchone()[0] > 0


def test_a_failure_to_derive_a_scope_set_never_fails_the_commit_of_its_page(stored, writer, monkeypatch):  # noqa: F811
    """Defect: a kernel error in a dark table that fails every write to the vault."""
    def broken(*args, **kwargs):
        raise RuntimeError("kernel failure")

    monkeypatch.setattr(membership, "evaluate_subject", broken)
    commit(writer, {SECRET: page("title: Secret\ntags: [secret]\n")})
    assert writer.connection.execute("SELECT 1 FROM store_pages WHERE path = ?", (SECRET,)).fetchone()
    assert stored_rows(writer.connection)[SECRET][0] == scope_sets.UNRESOLVED


def kernel_that_fails_for(monkeypatch, failing_path):
    real = membership.evaluate_subject

    def broken(root, subject, compiled):
        if subject.path == failing_path:
            raise RuntimeError("kernel failure")
        return real(root, subject, compiled)

    monkeypatch.setattr(membership, "evaluate_subject", broken)


def test_a_kernel_error_for_one_page_in_the_pass_leaves_its_row_unresolved_and_derives_the_rest(stored, writer, monkeypatch, caplog):  # noqa: F811
    """Defect: one page whose kernel evaluation raises in the pass, which rolls back its batch at every tick, so that
    no other page of the batch gets its row and the pass never finishes the epoch."""
    commit(writer, {SECRET: page("title: Secret\ntags: [secret]\n"), OPEN: page("title: Open\ntype: note\n")})
    # A policy moves the epoch, so the pass owes both pages a row.
    restrict_external(stored, 'tags: ["secret"]')
    kernel_that_fails_for(monkeypatch, SECRET)
    retry = scope_pass.Retry()
    now = 1000.0

    def logged():
        return [record for record in caplog.records if SECRET in record.getMessage()]

    with caplog.at_level(logging.WARNING, logger=scope_sets.__name__):
        drain(stored, writer, retry, now)
        assert stored_rows(writer.connection)[SECRET][0] == scope_sets.UNRESOLVED
        assert set(answering(stored, writer, [SECRET, OPEN])) == {OPEN}
        attempts = len(logged())
        assert attempts > 0, "the failure names its page in the log"

        # The next sweep tries the page again and logs that attempt once.
        now = retry.due
        assert scope_pass.pending(writer.connection, stored, retry, now=now) == rederive.READY
        drain(stored, writer, retry, now)
        assert len(logged()) == attempts + 1
    assert stored_rows(writer.connection)[SECRET][0] == scope_sets.UNRESOLVED


def test_a_kernel_error_for_one_page_does_not_fail_the_derivation_from_the_files(stored, writer, monkeypatch, tmp_path):  # noqa: F811
    """Defect: one page whose kernel evaluation raises, which fails the migration or the verification of the whole vault."""
    restrict_external(stored, 'tags: ["secret"]')
    commit(writer, {SECRET: page("title: Secret\ntags: [secret]\n"), OPEN: page("title: Open\ntype: note\n")})
    assert projector.Projector(stored, run=lambda work: work(writer)).run_pass().held == 0
    kernel_that_fails_for(monkeypatch, SECRET)

    expected = tmp_path / "expected.sqlite"
    verify.derive_expected(stored, expected)

    with closing(sqlite3.connect(expected)) as derived:
        rows = stored_rows(derived)
    assert rows[SECRET][0] == scope_sets.UNRESOLVED
    assert rows[OPEN][0] == scope_sets.RESOLVED


def test_a_fail_closed_access_file_moves_no_epoch_and_changes_no_row(stored, writer, monkeypatch):  # noqa: F811
    """Defect: a derivation or an epoch that reads the access file, so that one unreadable read of it empties the
    stored sets or re-derives every page, and its recovery does so again."""
    restrict_external(stored, 'tags: ["secret"]')
    commit(writer, {SECRET: page("title: Secret\ntags: [secret]\n")})
    retry = scope_pass.Retry()
    run_pass(stored, writer, retry)
    before = epoch(stored)
    healthy = stored_rows(writer.connection)

    config = access.access_config_path(stored)
    config.write_text("excluded:\n  - Private\n")
    access._CACHE.pop(str(config), None)
    real = type(config).read_bytes
    unreadable = {"on": True}

    def read_bytes(path):
        if unreadable["on"] and path == config:
            raise PermissionError(13, "sharing violation")
        return real(path)

    monkeypatch.setattr(type(config), "read_bytes", read_bytes)
    assert access.access_tier(stored, OPEN) == access.TIER_EXCLUDED, "the access file is not fail-closed"

    # A page derived while the file is fail-closed gets the row it gets otherwise.
    commit(writer, {OPEN: page("title: Open\ntype: note\n")})
    assert epoch(stored) == before
    assert stored_rows(writer.connection)[OPEN] == (scope_sets.RESOLVED, kernel_set(stored, OPEN, page("title: Open\ntype: note\n")), None)
    assert set(answering(stored, writer, [SECRET, OPEN])) == {SECRET, OPEN}

    unreadable["on"] = False
    assert access.access_tier(stored, OPEN) != access.TIER_EXCLUDED
    assert epoch(stored) == before
    assert scope_pass.pending(writer.connection, stored, retry) == rederive.IDLE
    assert stored_rows(writer.connection) == {**healthy, OPEN: stored_rows(writer.connection)[OPEN]}


def test_idle_scope_ticks_leave_the_commit_generation_and_the_idle_clock_alone(served_store):  # noqa: F811
    """Defect: a tick with nothing to derive that takes the vault's boundary on every poll, which advances the
    commit generation and keeps the writer lease from ever idle-releasing."""
    served_store._scope_retry = None
    manager = served_store.runtime.manager
    # The first ticks run the pass over the epoch the store has not covered yet, one bounded batch each.
    covering = []
    while len(covering) < 12 and (wait := runtime.StoreServer._scopes_tick(served_store)) != runtime.SCOPES_IDLE_SECONDS:
        covering.append(wait)
    assert covering and covering == [0.0] * len(covering), "each batch asks for the next tick at once"
    with connection.store_reader(served_store.runtime.path, served_store.runtime.reader_pool()) as reader:
        assert scope_pass._load(reader).phase == scope_pass.DONE

    manager._last_activity_monotonic -= 10
    clock = manager._last_activity_monotonic
    generation = writer_lease.read_commit_generation(served_store.root)

    waits = [runtime.StoreServer._scopes_tick(served_store) for _ in range(3)]

    assert waits == [runtime.SCOPES_IDLE_SECONDS] * 3
    assert writer_lease.read_commit_generation(served_store.root) == generation
    assert manager._last_activity_monotonic == clock


def test_a_scope_batch_reads_the_host_configuration_live_and_once_for_all_its_pages(stored, writer, monkeypatch):  # noqa: F811
    """Defect: a batch that reads and checks the connector requirement again for each page and each registry, so the
    store thread serves nobody for as long as that takes; or a batch that takes the reading of an earlier one."""
    restrict_external(stored, 'tags: ["secret"]')

    @contextmanager
    def checkout(*_arguments):
        yield writer

    monkeypatch.setattr(preview, "preview_store", checkout)
    thread = SimpleNamespace(
        root=stored, _idle_released=lambda: False, _scope_retry=scope_pass.Retry(),
        runtime=SimpleNamespace(path=connection.store_path(stored), reader_pool=lambda: writer.handle.readers),
    )
    reads, batches = [], []
    read_requirement, settle = connector_boundary._read_requirement, scope_pass.settle

    def counted(*args, **kwargs):
        before = len(reads)
        outcome = settle(*args, **kwargs)
        batches.append(len(reads) - before)
        return outcome

    monkeypatch.setattr(connector_boundary, "_read_requirement", lambda root: (reads.append(root), read_requirement(root))[1])
    monkeypatch.setattr(scope_pass, "settle", counted)

    def drain():
        batches.clear()
        # The thread may run a tick inside a request's scope, whose reading is no reading of the batch.
        with state_paths.resolution_scope():
            connector_boundary.read_requirement(stored)
            for _ in range(60):
                if runtime.StoreServer._scopes_tick(thread) != 0.0:
                    return list(batches)
        raise AssertionError("the pass did not finish in 60 ticks")

    drain()
    notes = {f"Knowledge Base/Notes/Batch/{index}.md": page(f"title: Note {index}\ntags: [{'secret' if index % 2 else 'open'}]\n")
             for index in range(40)}
    commit(writer, notes)
    writer.connection.execute("DELETE FROM page_scope_set WHERE path LIKE '%/Batch/%'")
    writer.connection.executemany("INSERT OR IGNORE INTO scope_set_queue(path) VALUES (?)", [(path,) for path in notes])

    counts = drain()

    assert counts and set(counts) == {1}, "every batch reads it, and reads it once"
    rows = stored_rows(writer.connection)
    assert {path: rows[path][1] for path in notes} == {path: kernel_set(stored, path, raw) for path, raw in notes.items()}


def test_the_warm_up_finishes_while_the_pass_still_owes_the_vault_its_rows(stored, writer, monkeypatch):  # noqa: F811
    """Defect: a service whose warm-up waits on the scope-set pass, so readiness waits on a pass over the vault."""
    restrict_external(stored, 'tags: ["secret"]')
    commit(writer, {SECRET: page("title: Secret\ntags: [secret]\n")})
    assert scope_pass.pending(writer.connection, stored, scope_pass.Retry()) == rederive.READY
    ran = []
    monkeypatch.setattr(scope_pass, "settle", lambda *args, **kwargs: ran.append(args) or rederive.DONE)

    with foreground_priority.cancellable(None), runtime_resources.model_work("bulk", cancel_event=None):
        steps = warmup.warm_all(stored)

    assert "store_reads" in steps
    assert ran == []
    assert scope_pass.pending(writer.connection, stored, scope_pass.Retry()) == rederive.READY

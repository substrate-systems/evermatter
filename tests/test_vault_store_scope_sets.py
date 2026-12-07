"""Stored scope sets: the rows a commit writes, and the proof that decides when a row answers.

OpenSpec join-page-visibility-in-the-store, batch 1. Nothing reads a row yet, so these tests read the
tables the way a later reader's view will: through `scope_sets.current_rows`.
"""

from __future__ import annotations

import hashlib
import json
import shutil
from contextlib import closing

from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import rollback_apply, vault  # noqa: F401
from test_vault_store_read_write import put, stored, writer  # noqa: F401
from test_vault_store_readers import restrict_external

from evermatter import find_corpus
from evermatter.collection_store import connection
from evermatter.governance import membership, policy, scope_sets
from evermatter.vault_store import write

VIDEO = "Knowledge Base/Evidence/Video/clip.mp4.md"
FRAME = "Knowledge Base/Evidence/Video/clip.mp4.frames/scene-001.jpg.md"
SECRET = "Knowledge Base/Notes/Secret.md"
OPEN = "Knowledge Base/Notes/Open.md"


def page(frontmatter: str) -> bytes:
    return f"---\n{frontmatter}---\n\nA beacon links to [[Beacon]].\n".encode()


def commit(bound, pages: dict[str, bytes]):
    """One commit that puts every page, keyed by path."""
    puts = tuple(write.PagePut(rel, body) for rel, body in pages.items())
    write.commit(bound, write.StoreChange(write.Origin.GOVERNED, "scope sets", puts=puts))


def stored_rows(connection_):
    """Each page's row as `(state, scope ids, inherited parent)`, with the ids as the set they name."""
    return {
        path: (state, None if scopes is None else frozenset(json.loads(scopes)), parent)
        for path, state, scopes, parent in connection_.execute(
            "SELECT p.path, p.state, s.scope_ids, p.inherit_path FROM page_scope_set p "
            "LEFT JOIN scope_set s USING(scope_set_id)"
        )
    }


def kernel_set(root, rel, raw):
    """The scopes the unchanged kernel gives the page: one subject for a plain page, a snapshot for a part or frame."""
    compiled = policy.load(root)
    parsed = find_corpus.parse_page(root / rel, 0, root, content=raw, resolved_relative=rel)
    if rel == FRAME:
        return membership.evaluate_snapshot(parsed, compiled, content_hash=hashlib.sha256(raw).hexdigest())
    return membership.evaluate_subject(root, membership.markdown_subject(parsed), compiled)


def test_a_commit_stores_the_set_the_kernel_gives_a_plain_page_and_a_frame(stored, writer):  # noqa: F811
    """Defect: a stored set that differs from the kernel's, so a later reader releases or withholds a page wrongly."""
    restrict_external(stored, 'tags: ["secret"]')
    bodies = {
        SECRET: page("title: Secret\ntags: [secret]\n"),
        OPEN: page("title: Open\ntype: note\n"),
        VIDEO: page("title: Video\ntype: source\ntags: [secret]\n"),
    }
    commit(writer, bodies)
    # A child commits after its parent, so the parent's hash is the one stored when it derives.
    children = {FRAME: page("title: Frame\ntype: source\nparent_media: Knowledge Base/Evidence/Video/clip.mp4\n")}
    commit(writer, children)

    found = stored_rows(writer.connection)
    for rel, raw in {**bodies, **children}.items():
        assert found[rel][0] == scope_sets.RESOLVED, rel
        assert found[rel][1] == kernel_set(stored, rel, raw), rel
    # The comparison above is vacuous unless the policy reached the rows.
    assert found[SECRET][1] and not found[OPEN][1]
    assert found[FRAME][1] == found[VIDEO][1] and found[FRAME][2] == VIDEO
    parent_hash = writer.connection.execute("SELECT sha256 FROM store_pages WHERE path = ?", (VIDEO,)).fetchone()[0]
    assert writer.connection.execute(
        "SELECT inherit_sha256 FROM page_scope_set WHERE path = ?", (FRAME,)
    ).fetchone()[0] == parent_hash


def test_a_page_outside_the_plain_shapes_gets_no_row_and_a_child_without_its_parent_is_unresolved(stored, writer):  # noqa: F811
    """Defect: a row for a page whose scopes the kernel reads from more than its own bytes."""
    restrict_external(stored, 'tags: ["secret"]')
    member = "Knowledge Base/Notes/Claim.md"
    chain = "Knowledge Base/Evidence/Video/chain.mp4.frames/scene-001.jpg.md"
    commit(writer, {
        member: page("title: Claim\ncontainer_member: null\n"),
        "Knowledge Base/Evidence/Video/chain.mp4.md": page("title: Chain\ncontainer_member: null\n"),
    })
    # A frame under a parent that is no plain page reads a chain that this batch does not store.
    commit(writer, {
        chain: page("title: Frame\ntype: source\nparent_media: Knowledge Base/Evidence/Video/chain.mp4\n"),
        FRAME: page("title: Frame\ntype: source\nparent_media: Knowledge Base/Evidence/Video/clip.mp4\n"),
    })

    found = stored_rows(writer.connection)
    assert member not in found
    assert chain not in found
    # The parent has no facts yet, so the frame cannot be derived; it stays unresolved for the pass.
    assert found[FRAME] == (scope_sets.UNRESOLVED, None, VIDEO)


def test_a_blocked_policy_writes_no_row_and_a_conflicted_one_writes_the_last_good_set(stored, writer):  # noqa: F811
    """Defect: a set stored under the fail-closed floor, which holds no scopes and so means nothing."""
    governance = stored / "Knowledge Base" / "_Governance"
    (governance / "scopes").mkdir(parents=True)
    (governance / "scopes" / "bad.yaml").write_text("governance_version: 1\nid: not-an-id\n")
    assert policy.load(stored).blocked
    commit(writer, {SECRET: page("title: Secret\ntags: [secret]\n")})
    assert SECRET not in stored_rows(writer.connection)

    shutil.rmtree(governance)
    restrict_external(stored, 'tags: ["secret"]')
    assert not policy.load(stored).blocked
    (governance / "scopes" / "secret (conflicted copy).yaml").write_text("governance_version: 1\n")
    assert policy.load(stored).conflicted and not policy.load(stored).blocked
    commit(writer, {OPEN: page("title: Open\ntags: [secret]\n")})
    assert stored_rows(writer.connection)[OPEN][1]


def test_a_removed_page_leaves_neither_a_row_nor_a_queue_entry_and_its_children_queue(stored, writer):  # noqa: F811
    """Defect: a row that outlives its page, or a child that keeps a set derived under a parent that has gone."""
    restrict_external(stored, 'tags: ["secret"]')
    commit(writer, {VIDEO: page("title: Video\ntype: source\ntags: [secret]\n")})
    commit(writer, {FRAME: page("title: Frame\ntype: source\nparent_media: Knowledge Base/Evidence/Video/clip.mp4\n")})
    assert stored_rows(writer.connection)[FRAME][0] == scope_sets.RESOLVED

    commit(writer, {VIDEO: page("title: Video\ntype: source\n")})
    queued = {path for (path,) in writer.connection.execute("SELECT path FROM scope_set_queue")}
    assert queued == {FRAME}

    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "retire", deletes=(write.PageDelete(FRAME),)))
    assert FRAME not in stored_rows(writer.connection)
    assert not writer.connection.execute("SELECT 1 FROM scope_set_queue").fetchone()


def test_the_proof_answers_only_while_all_its_checks_hold(stored, writer):  # noqa: F811
    """Defect: a stored set that answers after its page, its parent, its epoch or its queue entry changed."""
    restrict_external(stored, 'tags: ["secret"]')
    commit(writer, {VIDEO: page("title: Video\ntype: source\ntags: [secret]\n")})
    commit(writer, {FRAME: page("title: Frame\ntype: source\nparent_media: Knowledge Base/Evidence/Video/clip.mp4\n")})
    conn = writer.connection
    epoch = scope_sets.current_basis(stored).epoch
    paths = [VIDEO, FRAME]

    assert set(scope_sets.current_rows(conn, epoch, paths)) == {VIDEO, FRAME}
    # Check 2: a row of another epoch does not answer.
    assert scope_sets.current_rows(conn, "another", paths) == {}
    # Check 5: a queued page does not answer.
    conn.execute("INSERT INTO scope_set_queue(path) VALUES (?)", (FRAME,))
    assert set(scope_sets.current_rows(conn, epoch, paths)) == {VIDEO}
    conn.execute("DELETE FROM scope_set_queue")
    # Check 3: the parent holds other bytes than the frame was derived against.
    conn.execute("UPDATE page_scope_set SET inherit_sha256 = 'earlier' WHERE path = ?", (FRAME,))
    assert set(scope_sets.current_rows(conn, epoch, paths)) == {VIDEO}
    conn.execute(
        "UPDATE page_scope_set SET inherit_sha256 = (SELECT sha256 FROM store_pages WHERE path = ?) WHERE path = ?",
        (VIDEO, FRAME),
    )
    # Check 1: the row was derived from other bytes than the store holds.
    conn.execute("UPDATE page_scope_set SET sha256 = 'stale' WHERE path = ?", (VIDEO,))
    assert set(scope_sets.current_rows(conn, epoch, paths)) == {FRAME}
    conn.execute("UPDATE page_scope_set SET sha256 = (SELECT sha256 FROM store_pages WHERE path = ?) WHERE path = ?", (VIDEO, VIDEO))
    # Check 4: under a sensitivity selector, only a row of the page's published generation answers.
    conn.execute("UPDATE page_scope_set SET sensitivity_generation = 3 WHERE path = ?", (VIDEO,))
    assert set(scope_sets.current_rows(conn, epoch, paths, published_generation={VIDEO: 3, FRAME: 3})) == {VIDEO}
    assert scope_sets.current_rows(conn, epoch, paths, published_generation={VIDEO: 4}) == {}
    # An unresolved row never answers.
    conn.execute("UPDATE page_scope_set SET state = 'unresolved', scope_set_id = NULL WHERE path = ?", (VIDEO,))
    assert VIDEO not in scope_sets.current_rows(conn, epoch, paths)


def test_a_rollback_drops_the_scope_set_tables_with_the_store(stored, writer, tmp_path):  # noqa: F811
    """Defect: a rolled-back vault that keeps tables only the store's code reads."""
    restrict_external(stored, 'tags: ["secret"]')
    commit(writer, {SECRET: page("title: Secret\ntags: [secret]\n")})
    assert stored_rows(writer.connection)
    writer.handle.close()
    assert rollback_apply(stored, tmp_path / "export") == 0
    with closing(connection.open_reader(connection.store_path(stored))) as reader:
        names = {name for (name,) in reader.execute("SELECT name FROM sqlite_master")}
    assert not names & set(scope_sets.TABLES)


def test_the_census_counts_the_distinct_sets_and_names_each_exception_kind(stored, writer):  # noqa: F811
    """Defect: a measurement that counts pages for sets, or hides the kind of each exception in one blanket count."""
    restrict_external(stored, 'tags: ["secret"]')
    member = "Knowledge Base/Notes/Claim.md"
    chain = "Knowledge Base/Evidence/Video/chain.mp4.frames/scene-001.jpg.md"
    commit(writer, {
        SECRET: page("title: Secret\ntags: [secret]\n"),
        VIDEO: page("title: Video\ntype: source\ntags: [secret]\n"),
        OPEN: page("title: Open\ntype: note\n"),
        "Knowledge Base/Notes/Other.md": page("title: Other\ntype: note\n"),
        member: page("title: Claim\ncontainer_member: null\n"),
        "Knowledge Base/Evidence/Video/chain.mp4.md": page("title: Chain\ncontainer_member: null\n"),
    })
    commit(writer, {
        FRAME: page("title: Frame\ntype: source\nparent_media: Knowledge Base/Evidence/Video/clip.mp4\n"),
        chain: page("title: Frame\ntype: source\nparent_media: Knowledge Base/Evidence/Video/chain.mp4\n"),
    })

    counts = scope_sets.census(writer.connection, stored, scope_sets.current_basis(stored).epoch)

    # Two sets cover five pages: the one that names the secret scope and the empty one.
    assert counts["distinct_scope_sets"] == 2
    assert counts["rows"] == {"resolved": 5, "unresolved": 0}
    kinds = counts["named_exceptions"]["by_kind"]
    assert (kinds["container_child"], kinds["parent_not_simple"]) == (2, 1)
    # Every page of this vault commits with its row, so none waits for the pass; the other pages are not Markdown.
    assert "awaiting_derivation" not in kinds
    assert counts["pages"] == sum(counts["rows"].values()) + counts["other_epoch_rows"] + counts["named_exceptions"]["total"]
    assert counts["named_exceptions"]["total"] == sum(kinds.values())


def test_another_spelling_of_the_vault_root_keeps_the_epoch(stored, tmp_path):  # noqa: F811
    """An epoch that digests the root as spelled: a vault opened through a symlink would see
    every stored row at an old epoch and leave each page absent for a filtering caller until a
    full pass re-derives it, though the store's state key resolves both spellings to one vault."""
    link = tmp_path / "vault-link"
    link.symlink_to(stored, target_is_directory=True)
    assert scope_sets.current_basis(link).epoch == scope_sets.current_basis(stored).epoch

"""The admitted view and the governed page views: what a request may read of a store's pages through SQL.

OpenSpec join-page-visibility-in-the-store, batch 2, tasks 2.1 to 2.3. No reader reads these views yet, so
each test reads them the way a later reader will: a statement over a governed view on the request's
snapshot connection, as a filtering caller and as an unfiltered one.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from contextvars import copy_context
from dataclasses import replace
from types import SimpleNamespace

import pytest
from test_collection_store_migration import stop_writer
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import ALPHA, build_indexes, migrate_apply, vault  # noqa: F401
from test_vault_store_read_write import stored, writer  # noqa: F401
from test_vault_store_readers import EXTERNAL, restrict_external
from test_vault_store_scope_pass import FRAME_BODY, VIDEO_BODY, run_pass
from test_vault_store_scope_sets import OPEN, SECRET, commit, page, stored_rows
from test_vault_store_write_path import planned, revision, served  # noqa: F401

import evermatter
from evermatter import access, commands, layout, state_paths
from evermatter import vault as vault_paths
from evermatter.collection_store import connection
from evermatter.collection_store import preview as store_preview
from evermatter.governance import (
    authorization_session_authority,
    authorization_session_lifecycle,
    connector_boundary,
    egress,
    lifecycle,
    membership,
    page_admission,
    policy,
    raw_protection,
    scope_sets,
)
from evermatter.governance.admitted_view import (
    AdmittedView,
    AdmittedViewCallerChanged,
    AdmittedViewUnbuilt,
)
from evermatter.governance.principal import (
    MOST_RESTRICTIVE_AUDIENCE,
    RequestPrincipal,
    owner_principal,
    request_scope,
)
from evermatter.query_engine import runtime as query_runtime
from evermatter.vault_store import governed_views, read, rederive, relationships, scope_pass, write
from evermatter.vault_store import mode as vault_store_mode
from evermatter.vocabulary import instances, registry_specs
from evermatter.writer_lease import invoke_command

VIDEO = "Knowledge Base/Evidence/Video/clip.mp4.md"
FRAME = "Knowledge Base/Evidence/Video/clip.mp4.frames/scene-001.jpg.md"
OTHER_SECRET = "Knowledge Base/Notes/Other Secret.md"
ABSTRACT = "Knowledge Base/Notes/Abstract.md"
EXCERPT = "Knowledge Base/Notes/Excerpt.md"
OWNER = owner_principal()


def settle(root, bound):
    """Bring every stored row to the current policy, as the background pass does."""
    run_pass(root, bound, scope_pass.Retry())


def named(snapshot):
    """What the request sees of the stored pages by name: path to level."""
    return dict(snapshot.governed().execute("SELECT path, level FROM named_pages"))


def released(snapshot):
    return {path for (path,) in snapshot.governed().execute("SELECT path FROM released_pages")}


def read_as(root, principal, read_view):
    """One request as `principal`: what `read_view` answers on the snapshot that the request holds."""
    with request_scope(principal), read.request_snapshot(root), read.snapshot(root) as snapshot:
        return read_view(snapshot)


def oracle_levels(root, paths):
    """The per-path chain's level for each path, checked first against the release filter that readers call today:
    the levels reuse the views' basis, so a wrong input of that basis would otherwise pass in both."""
    levels = egress.path_levels(root, egress.release_basis(root), paths)
    keep = egress.restricted_release_filter(root)
    if keep is not None:
        assert {path for path, level in levels.items() if level >= egress.RELEASE_FLOOR} == set(filter(keep, paths))
    return levels


def all_paths(snapshot):
    return {path for (path,) in snapshot.connection.execute("SELECT path FROM store_pages")}


def test_a_filtering_request_decides_once_for_each_scope_set_and_none_for_each_page(stored, writer, monkeypatch):  # noqa: F811
    """Defect: a level decided for each page, which costs one policy walk for every row of a large vault."""
    restrict_external(stored, 'tags: ["secret"]')
    secret = [SECRET, OTHER_SECRET, "Knowledge Base/Notes/Third Secret.md"]
    commit(writer, {OPEN: page("title: Open\ntype: note\n"), **{path: page("title: Secret\ntags: [secret]\n") for path in secret}})
    settle(stored, writer)

    decided = []
    decide = egress.scope_set_level
    monkeypatch.setattr(egress, "scope_set_level", lambda basis, scopes: (decided.append(scopes), decide(basis, scopes))[1])
    with request_scope(EXTERNAL), read.request_snapshot(stored), read.snapshot(stored) as snapshot:
        seen = named(snapshot)
        pages = all_paths(snapshot)

    assert len(pages) > 10, "the vault must hold many more pages than sets for the count to mean anything"
    assert set(secret).isdisjoint(seen) and seen[OPEN] == egress.LEVEL_FULL
    assert len(decided) == len(set(decided)) == 2  # the empty set, and the set that holds the secret scope


@pytest.mark.parametrize("name", [
    "_Adoption/2026-01-02-adoption-run-a1.md", "_adoption/2026-01-02-adoption-run-a1.md", "_Packs/installed/kept.md",
    "_Packs/sources/kept.md", "_packs/exports/kept.md",
])
def test_a_page_that_its_name_keeps_for_the_owner_is_in_no_view_and_no_reference_of_another_caller(stored, writer, name):  # noqa: F811
    """The view, the filter of one walk, one page's decision and the references of a reply agree, whatever the letter case."""
    restrict_external(stored, 'tags: ["secret"]')
    kept, identity = f"Knowledge Base/{name}", "6f1f3a52-3c55-4d0b-9a53-000000000001"
    text = page(f"title: A page\ntype: note\nexomem_id: {identity}\n")
    commit(writer, {OPEN: text, kept: text})
    settle(stored, writer)
    for who, shown in ((EXTERNAL, {OPEN}), (OWNER, {OPEN, kept})):
        assert read_as(stored, who, released) & {OPEN, kept} == shown
        with request_scope(who), read.request_snapshot(stored):
            assert {path for path in (OPEN, kept) if egress.content_permits(stored, path, who)} == shown
            assert set(filter(egress.content_permits_filter(stored, who), (OPEN, kept))) == shown
            reference = egress.reply_reference_index(stored).ref_for_path(OPEN)
        assert who is OWNER or reference is not None  # the ID has one page for this caller, who sees no other page with it


def test_the_owners_view_shows_the_owners_page_that_no_rule_can_place(stored, writer, monkeypatch):  # noqa: F811
    """A bound writer filters the owner too. A page in the folder that the vault moved out of is still the owner's alone."""
    late = "Knowledge Base/Notes/Harbour/Late.md"
    monkeypatch.setattr(layout, "at_former_place", lambda rel: rel.startswith("Knowledge Base/Notes/Harbour/"))
    restrict_external(stored, 'tags: ["secret"]')
    commit(writer, {OPEN: page("title: Open\ntype: note\n"), late: page("title: Late\ntype: note\n")})
    settle(stored, writer)
    with (
        request_scope(OWNER), store_preview.offline_owner(stored, writer, production=False),
        writer._authorization(mutation=False),
    ):
        assert egress.release_basis(stored).filtering
        with read.request_snapshot(stored), read.snapshot(stored) as snapshot:
            assert released(snapshot) & {OPEN, late} == {OPEN, late}
    assert read_as(stored, EXTERNAL, released) & {OPEN, late} == {OPEN}


@pytest.mark.parametrize("withheld", ["blocked_policy", "unresolved_principal", "unresolved_boundary"])
def test_a_caller_that_cannot_be_decided_gets_no_row(stored, writer, monkeypatch, withheld):  # noqa: F811
    """Defect: a page released to a caller whose standing the policy, the principal or the connector boundary leaves open."""
    caller = EXTERNAL
    if withheld == "blocked_policy":
        # A policy that compiled once keeps its last good compile, so this one is blocked from its first load.
        (stored / "Knowledge Base" / "_Governance" / "scopes").mkdir(parents=True)
        (stored / "Knowledge Base" / "_Governance" / "scopes" / "bad.yaml").write_text("governance_version: 1\nid: not-an-id\n")
        assert policy.load(stored).blocked
    else:
        restrict_external(stored, 'tags: ["secret"]')
    commit(writer, {SECRET: page("title: Secret\ntags: [secret]\n"), OPEN: page("title: Open\ntype: note\n")})
    settle(stored, writer)
    if withheld != "blocked_policy":
        assert OPEN in read_as(stored, caller, named)  # the same caller reads rows until the input breaks
    if withheld == "unresolved_principal":
        caller = RequestPrincipal(audience_id=MOST_RESTRICTIVE_AUDIENCE, surface="mcp", resolved=False)
    elif withheld == "unresolved_boundary":
        def unreadable(*_args, **_kwargs):
            raise connector_boundary.BoundaryUnavailable()

        monkeypatch.setattr(connector_boundary, "admission_identity", unreadable)

    assert read_as(stored, caller, named) == {}
    assert read_as(stored, caller, released) == set()
    if withheld != "unresolved_boundary":
        # The owner is no filtering caller, and the store still holds the pages the caller was refused.
        assert OPEN in read_as(stored, OWNER, named)


def test_a_conflicted_policy_with_a_last_good_compile_still_serves_rows(stored, writer):  # noqa: F811
    """Defect: a request that fails closed on a conflicted policy, which the kernel still compiles from its last good copy."""
    restrict_external(stored, 'tags: ["secret"]')
    assert not policy.load(stored).blocked  # the last good compile
    (stored / "Knowledge Base" / "_Governance" / "scopes" / "secret (conflicted copy).yaml").write_text("governance_version: 1\n")
    assert policy.load(stored).conflicted and not policy.load(stored).blocked
    commit(writer, {SECRET: page("title: Secret\ntags: [secret]\n"), OPEN: page("title: Open\ntype: note\n")})
    settle(stored, writer)

    seen = read_as(stored, EXTERNAL, named)

    assert seen.get(OPEN) == egress.LEVEL_FULL
    assert SECRET not in seen


def test_a_fail_closed_access_file_excludes_every_path_from_recall_and_changes_no_row_of_the_owner(
    stored, writer, monkeypatch,  # noqa: F811
):
    """Defect: a recall exclusion read from a half-loaded access file, which would publish a tree.
    A restricted caller gets no row of a page that the file excludes; the owner's rows stay."""
    commit(writer, {OPEN: page("title: Open\ntype: note\n")})
    access_file = stored / "Knowledge Base" / "_access.yaml"
    everything = read_as(stored, EXTERNAL, released)
    access_file.write_text("excluded:\n  - Notes/Open.md\n", encoding="utf-8")

    def excluded(snapshot):
        rows = snapshot.governed().execute("SELECT path, exomem_recall_excluded(path) FROM released_pages")
        return {path: bool(flag) for path, flag in rows}

    access._CACHE.clear()
    healthy = read_as(stored, OWNER, excluded)
    assert healthy[OPEN] and not all(healthy.values())  # only the file's tree is excluded while the file reads
    assert read_as(stored, EXTERNAL, released) == everything - {OPEN}

    # The file stats but never reads: the loader has no good load to fall back on, so it excludes everything.
    access._CACHE.clear()
    (state_paths.vault_state_dir(stored) / access.KEPT_RULES_FILENAME).unlink()
    real_read = type(access_file).read_bytes
    monkeypatch.setattr(
        type(access_file), "read_bytes",
        lambda self: (_ for _ in ()).throw(PermissionError(13, "sharing violation")) if self == access_file else real_read(self),
    )
    failed = read_as(stored, OWNER, excluded)

    assert failed.keys() == healthy.keys()  # no row changed
    assert all(failed.values())
    assert read_as(stored, EXTERNAL, released) == set()


def test_no_field_of_the_view_outlives_its_request_and_the_next_request_decides_again(stored, writer):  # noqa: F811
    """Defect: a verdict kept on a pooled connection or a view, which serves the next caller what the last one was allowed."""
    restrict_external(stored, 'tags: ["secret"]')
    commit(writer, {SECRET: page("title: Secret\ntags: [secret]\n"), OPEN: page("title: Open\ntype: note\n")})
    settle(stored, writer)

    with request_scope(EXTERNAL), read.request_snapshot(stored), read.snapshot(stored) as snapshot:
        view = read._REQUEST.get().admitted
        pooled = snapshot.connection
        assert SECRET not in named(snapshot)
    with pytest.raises(AdmittedViewUnbuilt):
        view.epoch()
    with pytest.raises(AdmittedViewUnbuilt):
        view.stale_level(OPEN, "{}", None)
    with pytest.raises(AdmittedViewUnbuilt):
        view.overrides()
    with pytest.raises(AdmittedViewUnbuilt):
        view.recall_excluded(OPEN)
    with pytest.raises(governed_views.GovernedViewUnbound):
        governed_views.ready(pooled)

    assert SECRET in read_as(stored, OWNER, named)


def test_a_worker_thread_of_the_request_reads_the_callers_rows(stored, writer):  # noqa: F811
    """Defect: a worker that reads on an unbound connection, or as the owner, so a filtered caller sees withheld pages."""
    restrict_external(stored, 'tags: ["secret"]')
    commit(writer, {SECRET: page("title: Secret\ntags: [secret]\n"), OPEN: page("title: Open\ntype: note\n")})
    settle(stored, writer)

    def in_worker():
        with read.snapshot(stored) as snapshot:
            return named(snapshot), threading.get_ident()

    with request_scope(EXTERNAL), read.request_snapshot(stored), read.snapshot(stored) as snapshot:
        own = named(snapshot)
        with ThreadPoolExecutor(max_workers=1) as pool:
            worker, thread = pool.submit(copy_context().run, in_worker).result()

    assert thread != threading.get_ident()
    assert worker == own and OPEN in worker and SECRET not in worker


def test_a_governed_view_on_a_connection_with_no_binding_raises_and_never_answers_empty(stored, writer):  # noqa: F811
    """Defect: an unbound connection that reads an empty view, which a reader mistakes for a vault with no pages."""
    commit(writer, {OPEN: page("title: Open\ntype: note\n")})
    path = connection.store_path(stored)

    def unbound_worker():
        with closing(connection.open_reader(path)) as reader:
            with pytest.raises(sqlite3.OperationalError):
                reader.execute("SELECT path FROM released_pages").fetchall()
            with pytest.raises(governed_views.GovernedViewUnbound):
                governed_views.ready(reader)

    with request_scope(EXTERNAL), read.request_snapshot(stored), ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(unbound_worker).result()
    # A snapshot that no request bound says so too, and the same connection reads once a request binds it.
    with read.snapshot(stored) as snapshot:
        with pytest.raises(governed_views.GovernedViewUnbound):
            snapshot.governed()
        with pytest.raises(governed_views.GovernedViewUnbound), snapshot.governed(principal=OWNER):
            pass
    assert OPEN in read_as(stored, OWNER, released)


def test_governed_reads_keep_their_own_caller_and_purpose(stored, writer):  # noqa: F811
    """Defect: one request reuses the owner's release levels or the levels of another declared purpose."""
    restrict_external(stored, 'tags: ["secret"]')
    rule = stored / "Knowledge Base/_Governance/rules/secret-external.yaml"
    rule.write_text(rule.read_text() + "purpose: audit\npurpose_condition: matches\n")
    commit(writer, {OPEN: page("title: Open\ntype: note\n"), SECRET: page("title: Secret\ntags: [secret]\n")})

    with request_scope(OWNER), read.request_snapshot(stored), read.snapshot(stored) as snapshot:
        with request_scope(EXTERNAL), pytest.raises(AdmittedViewCallerChanged):
            named(snapshot)
        assert SECRET in named(snapshot)
        with request_scope(EXTERNAL), pytest.raises(sqlite3.OperationalError):
            named(snapshot)
        with snapshot.governed(principal=EXTERNAL, purpose="audit"):
            assert OPEN in named(snapshot) and SECRET not in named(snapshot)
            with snapshot.governed(principal=EXTERNAL, purpose="support"):
                assert SECRET in named(snapshot)
            assert SECRET not in named(snapshot)
        assert SECRET in named(snapshot)


def test_a_detached_records_command_reads_pages_and_links_through_the_governed_views(stored, writer):  # noqa: F811
    """Defect: a detached Records read whose snapshot is bound to no caller, so its page and link reads see every page."""
    restrict_external(stored, 'tags: ["secret"]')
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "Link two observations",
        puts=(
            write.PagePut(SECRET, page("title: Secret\ntags: [secret]\n") + b"\n- [rule] Count ships. ^ships\n"),
            write.PagePut(OPEN, page("title: Open\ntype: note\n") + b"\n- [rule] Check the tide. ^tide\n"),
        ),
        relationship_change=relationships.Change(
            actor="owner",
            identities=(relationships.UnitIdentity("ships-id", SECRET, "ships"),
                        relationships.UnitIdentity("tide-id", OPEN, "tide")),
            added=(relationships.Relationship("ships-edge", "ships-id", "supports", "tide-id"),
                   relationships.Relationship("tide-edge", "tide-id", "supports", "ships-id")),
            reason="Link the observations.",
        ),
    ))
    settle(stored, writer)
    path = connection.store_path(stored)
    links = (
        "SELECT DISTINCT u.parent_path FROM store_relationships AS r "
        "JOIN store_unit_ids AS u ON u.id = r.source_unit_id "
        "JOIN released_pages AS p ON p.path = u.parent_path"
    )

    limits = query_runtime.QueryLimits(profile="records")
    with request_scope(EXTERNAL), query_runtime.query_snapshot(path, limits=limits) as records:
        with read.page_snapshot_at_pin(stored, records.target, records.connection), read.snapshot(stored) as snapshot:
            assert snapshot.connection is records.connection
            seen = released(snapshot)
            linked = {row[0] for row in snapshot.governed().execute(links)}
    assert OPEN in seen and SECRET not in seen
    assert linked == {OPEN}


def test_a_page_that_a_session_grant_names_is_decided_by_the_per_path_chain(stored, writer, monkeypatch):  # noqa: F811
    """Defect: a stored scope set that ignores a grant, so a caller never sees the page that its session was granted."""
    restrict_external(stored, 'tags: ["secret"]')
    commit(writer, {SECRET: page("title: Secret\ntags: [secret]\n"), OPEN: page("title: Open\ntype: note\n")})
    settle(stored, writer)
    context = authorization_session_lifecycle.AuthorizationSessionContext(
        session_id="authorization-session:0123456789abcdef0123456789abcdef", principal_id=EXTERNAL.audience_id,
        issuer_family="mcp-oauth", cell_id="cell-7", logical_vault_id="logical-vault-7", keyring_id="keyring-7",
        credential_generation=1, expires_at=1_900_000_000,
    )
    session = RequestPrincipal(
        audience_id=EXTERNAL.audience_id, surface="mcp", purpose="support", issuer_family="mcp-oauth",
        verified_authorization_session=context,
    )
    granted = {"paths": {SECRET}, "readable": True}
    monkeypatch.setattr(egress.store, "open_authorization_session_read_connection", lambda root: SimpleNamespace(close=lambda: None))

    def resolver(connection, *, resolve, **_kwargs):
        if not granted["readable"]:
            raise authorization_session_lifecycle.AuthorizationSessionUnavailable
        for path in sorted(granted["paths"]):
            resolve(path)
        return ()

    def grants(**kwargs):
        path, digest = kwargs["path"], kwargs["fingerprint"]
        if path not in granted["paths"] or not kwargs["scope_ids"]:
            return (), "without-grant"
        grant = authorization_session_authority.SessionGrant(
            grant_id="8" * 64, authorization_session_id=context.session_id, principal_id=EXTERNAL.audience_id,
            issuer_family=context.issuer_family, audience=EXTERNAL.audience_id, purpose="support", ceiling=6,
            paths=(path,), fingerprints=(digest,), scope_ids=tuple(kwargs["scope_ids"]),
            membership=(authorization_session_authority.SessionMembership(path, digest, tuple(kwargs["scope_ids"])),),
            policy_fingerprint=kwargs["policy_fingerprint"], token_jti="grant", created_at=1_800_000_000,
            expires_at=1_900_000_000,
        )
        return (grant,), "with-grant"

    monkeypatch.setattr(authorization_session_authority, "active_session_grants_for_projection_resolver", resolver)
    monkeypatch.setattr(authorization_session_authority, "active_session_grants", grants)
    decided = []
    path_levels = egress.path_levels
    monkeypatch.setattr(egress, "path_levels", lambda root, basis, paths: (decided.append(set(paths)), path_levels(root, basis, paths))[1])

    assert read_as(stored, session, named)[SECRET] == egress.LEVEL_FULL
    assert SECRET in decided[-1]
    assert OPEN not in decided[-1]  # only the page that a grant names leaves the class route
    # Without the grant the same caller gets the stored scope set's level for the page.
    granted["paths"] = set()
    assert SECRET not in read_as(stored, session, named)
    assert SECRET not in decided[-1]
    # Grants that cannot be read count as none, as the per-path chain counts an unavailable grant store: no page
    # leaves the class route and none is released extra.
    granted["readable"] = False
    unreadable = read_as(stored, session, named)
    assert SECRET not in unreadable and unreadable[OPEN] == egress.LEVEL_FULL
    assert SECRET not in decided[-1] and OPEN not in decided[-1]


def _levelled_policy(root):
    """Three scopes for the external audience: hidden (0), abstract (3) and excerpt (5)."""
    governance = root / "Knowledge Base" / "_Governance"
    (governance / "scopes").mkdir(parents=True)
    (governance / "rules").mkdir()
    for name, scope, rule, tag, ceiling in (
        ("hidden", "01ARZ3NDEKTSV4RRFFQ69G5FC1", "01ARZ3NDEKTSV4RRFFQ69G5FD1", "secret", 0),
        ("abstract", "01ARZ3NDEKTSV4RRFFQ69G5FC2", "01ARZ3NDEKTSV4RRFFQ69G5FD2", "abstract", 3),
        ("excerpt", "01ARZ3NDEKTSV4RRFFQ69G5FC3", "01ARZ3NDEKTSV4RRFFQ69G5FD3", "excerpt", 5),
    ):
        (governance / "scopes" / f"{name}.yaml").write_text(
            f'governance_version: 1\nid: {scope}\nname: {name}\ntags: ["{tag}"]\n'
        )
        (governance / "rules" / f"{name}-external.yaml").write_text(
            f'governance_version: 1\nid: {rule}\nscope_ids: ["{scope}"]\naudience: external\nceiling: {ceiling}\n'
        )


def test_each_governed_view_answers_its_projection_to_a_filtering_and_an_unfiltered_caller(stored, writer):  # noqa: F811
    """Defect: a view that releases a page above its level, or exposes more than its columns for the level."""
    _levelled_policy(stored)
    commit(writer, {
        SECRET: page("title: Secret\ntags: [secret]\n"),
        ABSTRACT: page("title: Abstract\ntags: [abstract]\n"),
        EXCERPT: page("title: Excerpt\ntags: [excerpt]\n"),
        OPEN: page("title: Open\ntype: note\n"),
    })
    settle(stored, writer)

    def views(snapshot):
        conn = snapshot.governed()
        chain = oracle_levels(stored, all_paths(snapshot))
        columns = {
            name: [column[0] for column in conn.execute(f"SELECT * FROM {name} LIMIT 0").description]
            for name in ("named_pages", "released_pages", "full_pages", "notice_pages")
        }
        return {
            "named": dict(conn.execute("SELECT path, level FROM named_pages")),
            "released": {path for (path,) in conn.execute("SELECT path FROM released_pages")},
            "full": {path for (path,) in conn.execute("SELECT path FROM full_pages")},
            "notice": dict(conn.execute("SELECT path, level FROM notice_pages")),
            "columns": columns,
            "stored": {row[0]: row for row in conn.execute(
                f"SELECT {governed_views.META_COLUMNS} FROM store_pages")},
            "released_rows": {row[0]: row for row in conn.execute(
                f"SELECT {governed_views.META_COLUMNS} FROM released_pages")},
            "everything": all_paths(snapshot),
            "chain": {path: level for path, level in chain.items() if level >= 1},
        }

    external = read_as(stored, EXTERNAL, views)
    owner = read_as(stored, OWNER, views)

    # The pages of this test decide as the policy says, and every other page as the per-path chain decides it.
    assert (external["named"][ABSTRACT], external["named"][EXCERPT], external["named"][OPEN]) == (3, 5, egress.LEVEL_FULL)
    assert SECRET not in external["named"]
    assert external["named"] == external["chain"]
    assert external["released"] == {path for path, level in external["chain"].items() if level >= egress.RELEASE_FLOOR}
    assert external["full"] == {path for path, level in external["chain"].items() if level == egress.LEVEL_FULL}
    assert external["notice"] == {path: level for path, level in external["chain"].items() if level < egress.RELEASE_FLOOR}
    assert ABSTRACT in external["notice"] and EXCERPT in external["released"] - external["full"]
    assert owner["named"] == {path: egress.LEVEL_FULL for path in owner["everything"]}
    assert owner["released"] == owner["full"] == owner["everything"]
    assert owner["notice"] == {}
    for seen in (external, owner):
        assert seen["columns"]["named_pages"] == seen["columns"]["notice_pages"] == ["path", "level"]
        assert seen["columns"]["released_pages"] == seen["columns"]["full_pages"] == [
            name.strip() for name in governed_views.META_COLUMNS.split(",")
        ]
        assert "body" not in seen["columns"]["released_pages"]
        # A released page carries the identity and metadata that the store holds for it.
        assert all(seen["stored"][path] == row for path, row in seen["released_rows"].items())


def test_query_only_refuses_ddl_after_the_views_exist_and_each_predicate_runs_once_for_each_statement(stored, writer, monkeypatch):  # noqa: F811
    """Defect: views created after `query_only`, or predicates that run for each row, which a full-vault listing pays in full."""
    commit(writer, {OPEN: page("title: Open\ntype: note\n")})
    path = connection.store_path(stored)

    with closing(connection.open_reader(path)) as reader:
        # The views came from the connection's open, before `query_only` refused DDL.
        assert {"named_pages", "released_pages", "full_pages", "notice_pages"} <= {
            name for (name,) in reader.execute("SELECT name FROM sqlite_temp_master WHERE type = 'view'")
        }
        for statement in ("CREATE TEMP VIEW late AS SELECT 1", "DROP VIEW temp.released_pages", "CREATE TABLE late(x)"):
            # The reader's authorizer refuses DDL first (`DatabaseError`), and `query_only` refuses it behind that.
            with pytest.raises(sqlite3.DatabaseError):
                reader.execute(statement)

    calls = dict.fromkeys(("epoch", "fill", "set_levels", "overrides", "stale_level"), 0)
    for name in calls:
        original = getattr(AdmittedView, name)
        monkeypatch.setattr(
            AdmittedView, name,
            lambda self, *a, _name=name, _original=original: (calls.__setitem__(_name, calls[_name] + 1), _original(self, *a))[1],
        )
    with request_scope(EXTERNAL), read.request_snapshot(stored), read.snapshot(stored) as snapshot:
        pages = len(all_paths(snapshot))
        assert pages > 10
        snapshot.governed()  # builds the view; the statements below are the ones counted
        for name in calls:
            calls[name] = 0
        released(snapshot)
        # One statement over every page asks each predicate once, however many pages it reads, and a page
        # whose row answers asks Python for nothing.
        assert calls == {"epoch": 1, "fill": 1, "set_levels": 1, "overrides": 1, "stale_level": 0}
        snapshot.governed().execute("SELECT COUNT(*) FROM named_pages").fetchall()
        snapshot.governed().execute("SELECT path FROM full_pages").fetchall()
        assert calls == {"epoch": 3, "fill": 3, "set_levels": 3, "overrides": 3, "stale_level": 0}


def chain(root, snapshot):
    """What the per-path chain releases of every stored page for the bound caller: path to level, above none."""
    levels = oracle_levels(root, all_paths(snapshot))
    return {path: level for path, level in levels.items() if level >= 1}


def rewrite_scope(root, name, old, tags):
    """Name other tags in a scope of `_levelled_policy`, which moves the epoch and the membership of the pages."""
    path = root / "Knowledge Base" / "_Governance" / "scopes" / f"{name}.yaml"
    text = path.read_text()
    assert f'tags: ["{old}"]' in text
    path.write_text(text.replace(f'tags: ["{old}"]', "tags: [" + ", ".join(f'"{tag}"' for tag in tags) + "]"))


@pytest.fixture
def stale(stored, writer):  # noqa: F811
    """A settled vault whose policy then changed, so every stored row is of an earlier epoch and no pass has run.

    The edit lifts SECRET (its scope names no page now), lowers ABSTRACT (it joins the hidden scope) and gives
    EXCERPT a membership that no stored scope set holds.
    """
    _levelled_policy(stored)
    commit(writer, {
        SECRET: page("title: Secret\ntags: [secret]\n"),
        ABSTRACT: page("title: Abstract\ntags: [abstract]\n"),
        EXCERPT: page("title: Excerpt\ntags: [excerpt]\n"),
        OPEN: page("title: Open\ntype: note\n"),
        VIDEO: page("title: Video\ntype: source\ntags: [excerpt]\n"),
    })
    commit(writer, {FRAME: page("title: Frame\ntype: source\nparent_media: Knowledge Base/Evidence/Video/clip.mp4\n")})
    settle(stored, writer)
    rewrite_scope(stored, "hidden", "secret", ["abstract"])
    rewrite_scope(stored, "abstract", "abstract", ["abstract", "excerpt"])
    epochs = {epoch for (epoch,) in writer.connection.execute("SELECT DISTINCT epoch FROM page_scope_set")}
    assert scope_sets.current_basis(stored).epoch not in epochs
    return stored


def test_a_simple_page_of_an_earlier_epoch_answers_as_the_per_path_chain_does_and_a_child_waits_for_the_pass(stale, writer):  # noqa: F811
    """Defect: a stale stored set that answers, or a page that vanishes until the pass, after a policy edit."""
    # A queued page answers from no row, so the stale route must not answer for it either (check 5).
    writer.connection.execute("INSERT INTO scope_set_queue(path) VALUES (?)", (OPEN,))
    writer.connection.commit()

    def seen(snapshot):
        sets = {text for (text,) in snapshot.connection.execute("SELECT scope_ids FROM scope_set")}
        return named(snapshot), chain(stale, snapshot), sets

    answered, per_path, stored_sets = read_as(stale, EXTERNAL, seen)

    # A simple page answers as the chain does, where the edit lifts it and where it lowers it.
    assert per_path[SECRET] == egress.LEVEL_FULL and ABSTRACT not in per_path
    assert answered[SECRET] == egress.LEVEL_FULL and ABSTRACT not in answered
    assert answered[VIDEO] == per_path[VIDEO]
    # EXCERPT's membership has no stored set: the request decides that set's level.
    new_membership = frozenset({"01ARZ3NDEKTSV4RRFFQ69G5FC2", "01ARZ3NDEKTSV4RRFFQ69G5FC3"})  # abstract and excerpt
    assert new_membership not in {frozenset(json.loads(text)) for text in stored_sets}
    assert 0 < answered[EXCERPT] < egress.LEVEL_FULL and answered[EXCERPT] == per_path[EXCERPT]
    # A frame has a row of the earlier epoch and no simple facts: it waits for the pass, though the chain releases it.
    assert per_path[FRAME] >= 1 and FRAME not in answered
    assert per_path[OPEN] >= 1 and OPEN not in answered

    settle(stale, writer)
    after, per_path = read_as(stale, EXTERNAL, lambda snapshot: (named(snapshot), chain(stale, snapshot)))
    assert after == per_path and FRAME in after and OPEN in after


def test_a_request_judges_a_stale_page_once_and_the_next_request_judges_it_again(stale, writer, monkeypatch):  # noqa: F811
    """Defect: each statement of a request judges every stale page again, or a judgement outlives its request."""
    judged = []
    judge = AdmittedView._judge_stale
    monkeypatch.setattr(AdmittedView, "_judge_stale", lambda self, path, *facts: (
        judged.append(path), judge(self, path, *facts))[1])

    first, again, per_path = read_as(
        stale, EXTERNAL, lambda snapshot: (named(snapshot), named(snapshot), chain(stale, snapshot)))

    assert first == again == {path: level for path, level in per_path.items() if path != FRAME}
    assert SECRET in judged and len(judged) == len(set(judged))
    assert first[SECRET] == egress.LEVEL_FULL
    rewrite_scope(stale, "hidden", "abstract", ["secret"])
    judged.clear()
    after, per_path = read_as(stale, EXTERNAL, lambda snapshot: (named(snapshot), chain(stale, snapshot)))
    assert SECRET in judged and SECRET not in after and SECRET not in per_path


def test_a_closed_view_that_a_worker_builds_again_judges_a_stale_page_by_the_current_policy(stale, writer):  # noqa: F811
    """Defect: a judgement that outlives `close` answers a view that was built again under a later policy."""
    with request_scope(EXTERNAL), read.request_snapshot(stale), read.snapshot(stale) as snapshot:
        view = read._REQUEST.get().admitted
        assert named(snapshot)[SECRET] == egress.LEVEL_FULL
        assert view._judged  # SECRET's level is kept while the view stands
    rewrite_scope(stale, "hidden", "abstract", ["secret"])
    with request_scope(EXTERNAL), read.request_snapshot(stale), read.snapshot(stale) as snapshot:
        [subject] = snapshot.connection.execute("SELECT subject FROM page_admission WHERE path = ?", (SECRET,)).fetchone()
        view.ensure_built(snapshot.connection)
        try:
            assert view.stale_level(SECRET, subject, None) == 0
        finally:
            view.close()


def test_a_worker_thread_takes_the_stale_route_without_the_requests_memo(stale, writer):  # noqa: F811
    """Defect: a stale route that reads the request's memo, which a worker thread of the request does not hold."""
    page_admission._SCOPE_MEMOS.clear()  # the worker evaluates the subjects itself; no other read left them

    def in_worker():
        assert read.request_memo(stale) is None
        with read.snapshot(stale) as snapshot:
            return named(snapshot)

    with request_scope(EXTERNAL), read.request_snapshot(stale), read.snapshot(stale) as snapshot:
        with ThreadPoolExecutor(max_workers=1) as pool:
            worker = pool.submit(copy_context().run, in_worker).result()
        assert read.request_memo(stale) is not None  # the request's own thread holds the memo the worker lacks
        per_path = chain(stale, snapshot)

    assert worker[SECRET] == egress.LEVEL_FULL
    assert worker == {path: level for path, level in per_path.items() if path not in {FRAME}}


def test_a_worker_thread_reads_the_registry_storage_once_for_its_request_and_not_for_each_stale_page(stored, writer, monkeypatch):  # noqa: F811
    """Defect: a stale route that asks the disk about the registry for every page, in a thread that holds no memo."""
    _levelled_policy(stored)
    (stored / "Knowledge Base" / "_Governance" / "scopes" / "rest.yaml").write_text(
        "governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FC4\nresidual: true\n"
    )
    pages = [f"Knowledge Base/Notes/Plain {n}.md" for n in range(8)]
    commit(writer, {path: page("title: Plain\ntype: note\n") for path in pages})
    settle(stored, writer)
    rewrite_scope(stored, "hidden", "secret", ["other"])  # the epoch moves and no pass runs

    # A version-1 armed vault assigns no instance, so the residual completion asks the disk about the registry.
    def unassigned(_root):
        raise instances.AssignmentRequired("assign namespaces and pages through stopped connector-boundary arming")

    monkeypatch.setattr(instances, "configuration", unassigned)
    asked = {"requirement": 0, "disk": 0}
    for owner, name, label in (
        (connector_boundary, "_read_requirement", "requirement"), (instances, "_legacy_storage_on_disk", "disk"),
    ):
        real = getattr(owner, name)
        monkeypatch.setattr(owner, name, lambda *args, _real=real, _label=label: (
            asked.__setitem__(_label, asked[_label] + 1), _real(*args))[1])
    route = {"pages": 0, "requirement": 0, "disk": 0}
    stale_level = AdmittedView.stale_level

    def counted(self, *route_args):
        before = dict(asked)
        try:
            return stale_level(self, *route_args)
        finally:
            route["pages"] += 1
            route["requirement"] += asked["requirement"] - before["requirement"]
            route["disk"] += asked["disk"] - before["disk"]

    monkeypatch.setattr(AdmittedView, "stale_level", counted)

    def in_worker():
        assert read.request_memo(stored) is None
        with read.snapshot(stored) as snapshot:
            return named(snapshot)

    with request_scope(EXTERNAL), read.request_snapshot(stored):
        with ThreadPoolExecutor(max_workers=1) as pool:
            seen = pool.submit(copy_context().run, in_worker).result()

    assert set(pages) <= set(seen)
    assert route["pages"] >= len(pages)
    assert route["requirement"] <= 1  # the host's arming record, read for the first stale page and kept
    assert route["disk"] <= len(registry_specs())  # each storage lookup, for the first stale page and kept


def test_a_tombstone_withholds_its_page_from_every_caller_by_the_chains_path_normalization(stored, writer, monkeypatch):  # noqa: F811
    """Defect: a tombstone that a stored path escapes through its spelling, which the per-path chain still withholds."""
    restrict_external(stored, 'tags: ["secret"]')
    plain = "Knowledge Base/Notes/Plain Name.md"
    escaped = "Knowledge Base/Notes/Plain%20Name.md"
    commit(writer, {OPEN: page("title: Open\ntype: note\n"), plain: page("title: Plain\n"), escaped: page("title: Escaped\n")})
    settle(stored, writer)
    tombstones = frozenset({plain})
    monkeypatch.setattr(lifecycle, "tombstoned_paths", lambda root: tombstones)

    for caller in (EXTERNAL, OWNER):  # a tombstone binds the unfiltered owner as well
        seen = read_as(stored, caller, named)
        assert OPEN in seen, caller
        assert plain not in seen and escaped not in seen, caller
        assert {path for path in read_as(stored, caller, all_paths) if lifecycle.is_tombstoned_in(tombstones, path)} == {plain, escaped}

    monkeypatch.setattr(lifecycle, "tombstoned_paths", lambda root: frozenset({lifecycle.FAIL_CLOSED_TOMBSTONE}))
    for caller in (EXTERNAL, OWNER):  # a tombstone state that cannot be read withholds every page
        assert read_as(stored, caller, named) == {}


def test_a_release_upgrade_and_a_parent_edit_withhold_a_frame_until_its_row_is_current(stored, writer, monkeypatch):  # noqa: F811
    """An epoch change or a parent edit must retire the frame's previous release."""
    restrict_external(stored, 'tags: ["secret"]')
    next_frame = FRAME.replace("scene-001", "scene-002")
    commit(writer, {VIDEO: page("title: Video\ntype: source\n"), OPEN: page("title: Open\ntype: note\n")})
    commit(writer, {FRAME: FRAME_BODY, next_frame: FRAME_BODY})
    settle(stored, writer)
    frames = {FRAME, next_frame}
    assert {OPEN, VIDEO} | frames <= read_as(stored, EXTERNAL, released)

    monkeypatch.setattr(evermatter, "__version__", "9999.0.0")
    retry = scope_pass.Retry()
    assert scope_pass.pending(writer.connection, stored, retry) == rederive.READY
    during_upgrade = read_as(stored, EXTERNAL, released)
    assert {OPEN, VIDEO} <= during_upgrade
    assert frames.isdisjoint(during_upgrade)
    assert scope_pass.settle(stored, writer, retry, batch=1) == rederive.ADVANCED
    assert len(frames & read_as(stored, EXTERNAL, released)) == 1
    run_pass(stored, writer, retry)
    assert {OPEN, VIDEO} | frames <= read_as(stored, EXTERNAL, released)

    commit(writer, {VIDEO: VIDEO_BODY})
    assert frames <= stored_rows(writer.connection).keys()
    assert scope_pass.pending(writer.connection, stored, retry) == rederive.READY
    during_parent_change = read_as(stored, EXTERNAL, released)
    assert OPEN in during_parent_change and ({VIDEO} | frames).isdisjoint(during_parent_change)
    run_pass(stored, writer, retry)
    assert read_as(stored, EXTERNAL, released) == during_parent_change


def test_a_filtering_writer_refuses_a_case_variant_of_a_withheld_stored_page(served, writer):  # noqa: F811
    """The writer must see the occupied name even when the caller's read view withholds it, and must not tell it."""
    restrict_external(served, 'tags: ["secret"]')
    held = page("title: Secret\ntags: [secret]\n")
    commit(writer, {SECRET: held})
    start = revision(served)
    assert not (served / SECRET).exists()
    assert SECRET not in read_as(served, EXTERNAL, named)

    variant = SECRET.replace("Secret.md", "secret.md")
    with request_scope(EXTERNAL):
        destination = vault_paths.respell_new_path(served, variant)
        assert destination == variant  # The hidden page does not decide the spelling.
        with pytest.raises(ValueError) as refused:
            vault_paths.batch_atomic_write(
                [planned(served, destination, "# Duplicate\n", create_only=True)],
                vault_root=served,
                post_commit_fanout=False,
            )
        assert str(refused.value) == "WRITE_REFUSED: target is unavailable"

    assert revision(served) == start
    with read.snapshot(served) as snapshot:
        assert snapshot.page(SECRET).body == held
        assert snapshot.page(variant) is None


def test_a_raw_page_has_no_scope_row_and_needs_a_release_grant_to_appear(vault):  # noqa: F811
    """A filter that omits rowless RAW pages forever, or admits them without a grant."""
    restrict_external(vault, 'tags: ["secret"]')
    recipient = RequestPrincipal(EXTERNAL.audience_id, surface="mcp", issuer_family="test-issuer")
    govern = next(command for command in commands.PRODUCT_COMMANDS if command.name == "govern_memory")
    with request_scope(owner_principal(surface="library")):
        saved = commands.op_preserve_evidence(
            vault, scope="Archive", category="Raw", filename="readings.csv", content="type,count\nbeacon,1\n",
            raw_protection=True,
        )
        grant = invoke_command(
            govern, vault, operation="grant", scope="standing", grant_id="01ARZ3NDEKTSV4RRFFQ69G5FB1",
            path=saved["path"], audience=recipient.audience_id,
            raw_release={"version": 1, "surface": recipient.surface, "issuer_family": recipient.issuer_family,
                         "purpose": None, "includes_location": True},
        )
    assert grant["diagnostics"]["operational"]["ok"], grant
    binding = raw_protection.binding(vault, saved["path"])
    assert binding is not None
    _, companion, _ = binding
    stop_writer()  # The grant command took the writer lease that offline migration needs.
    build_indexes(vault)
    assert migrate_apply(vault) == 0
    assert companion in read_as(vault, OWNER, released)
    assert companion in read_as(vault, recipient, released)
    without_grant = read_as(vault, replace(recipient, issuer_family="other-issuer"), released)
    assert ALPHA in without_grant and companion not in without_grant
    with read.snapshot(vault) as snapshot:
        assert companion not in stored_rows(snapshot.connection)


def test_a_committed_page_with_unresolved_membership_never_reuses_its_old_release(stored, writer, monkeypatch):  # noqa: F811
    """A new page version with unknown membership must stay absent until its own scope set answers."""
    restrict_external(stored, 'tags: ["secret"]')
    commit(writer, {OPEN: page("title: Open\ntype: note\n")})
    settle(stored, writer)
    assert {OPEN, ALPHA} <= read_as(stored, EXTERNAL, named).keys()

    evaluate = membership.evaluate_subject

    def unresolved(root, subject, compiled):
        if subject.path == OPEN:
            raise membership.MembershipUnresolved(subject.path)
        return evaluate(root, subject, compiled)

    with monkeypatch.context() as patch:
        patch.setattr(membership, "evaluate_subject", unresolved)
        commit(writer, {OPEN: page("title: Revised beacon\ntype: note\n")})
        assert stored_rows(writer.connection)[OPEN][0] == scope_sets.UNRESOLVED
        seen = read_as(stored, EXTERNAL, named)
        assert ALPHA in seen and OPEN not in seen

    settle(stored, writer)
    assert {OPEN, ALPHA} <= read_as(stored, EXTERNAL, named).keys()


def test_a_file_mode_request_binds_no_admitted_view(vault):  # noqa: F811
    """Defect: a file-mode request that allocates a view and a binding for a store that holds none of its pages."""
    assert not vault_store_mode.store_mode_for_reads(vault)
    with request_scope(EXTERNAL), read.request_snapshot(vault):
        assert read._REQUEST.get() is None


def cut_as(root, principal, purpose=None):
    """One request's named-pages cut as `principal`, as a restricted find takes it."""
    with request_scope(principal), read.request_snapshot(root):
        return read.page_cut(root, "named_pages", purpose=purpose)


def test_a_kept_cut_gives_way_to_a_commit_that_withholds_a_page(stored, writer):  # noqa: F811
    """Defect: a page cut kept across requests that still admits a page that a later commit withholds."""
    restrict_external(stored, 'tags: ["secret"]')
    commit(writer, {OPEN: page("title: Open\ntype: note\n"), SECRET: page("title: Secret\ntags: [secret]\n")})
    settle(stored, writer)
    kept = cut_as(stored, EXTERNAL)
    assert OPEN in kept.paths and cut_as(stored, EXTERNAL) is kept  # nothing changed: the next request reuses it

    commit(writer, {OPEN: page("title: Open\ntags: [secret]\n")})

    assert OPEN not in cut_as(stored, EXTERNAL).paths


def test_a_kept_cut_gives_way_to_a_scope_pass_batch_that_moves_no_revision(stored, writer, monkeypatch):  # noqa: F811
    """Defect: a cut keyed on the store revision alone. The pass resolves a page's row with no revision of its own,
    so the page stayed out of every later request's cut."""
    restrict_external(stored, 'tags: ["secret"]')
    commit(writer, {SECRET: page("title: Secret\ntags: [secret]\n")})
    settle(stored, writer)
    evaluate = membership.evaluate_subject

    def unresolved(root, subject, compiled):
        if subject.path == OPEN:
            raise membership.MembershipUnresolved(subject.path)
        return evaluate(root, subject, compiled)

    with monkeypatch.context() as patch:
        patch.setattr(membership, "evaluate_subject", unresolved)
        commit(writer, {OPEN: page("title: Open\ntype: note\n")})
    waiting = cut_as(stored, EXTERNAL)
    assert OPEN not in waiting.paths and cut_as(stored, EXTERNAL) is waiting
    revision = read.current_revision(stored)

    settle(stored, writer)

    assert read.current_revision(stored) == revision
    assert OPEN in cut_as(stored, EXTERNAL).paths


def test_a_kept_cut_gives_way_to_a_policy_edit(stored, writer):  # noqa: F811
    """Defect: a cut kept across a policy edit. The edit lifts the secret page, whose stored scope set keeps its level
    until the pass, so only the policy's epoch tells the two cuts apart."""
    restrict_external(stored, 'tags: ["secret"]')
    commit(writer, {OPEN: page("title: Open\ntype: note\n"), SECRET: page("title: Secret\ntags: [secret]\n")})
    settle(stored, writer)
    kept = cut_as(stored, EXTERNAL)
    assert SECRET not in kept.paths and cut_as(stored, EXTERNAL) is kept

    scope = stored / "Knowledge Base/_Governance/scopes/secret.yaml"
    scope.write_text(scope.read_text().replace('tags: ["secret"]', 'tags: ["retired"]'))

    assert SECRET in cut_as(stored, EXTERNAL).paths


def test_a_kept_cut_never_answers_for_a_caller_or_purpose_with_other_levels(stored, writer):  # noqa: F811
    """Defect: a cut kept for one caller that answers for another caller, or for the same caller under another
    declared purpose, whose levels differ."""
    restrict_external(stored, 'tags: ["secret"]')
    governance = stored / "Knowledge Base" / "_Governance"
    rule = governance / "rules" / "secret-external.yaml"
    rule.write_text(rule.read_text() + "purpose: audit\npurpose_condition: matches\n")
    (governance / "scopes" / "ledger.yaml").write_text(
        "governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FAW\nname: Ledger\ntags: [ledger]\n"
    )
    (governance / "rules" / "ledger-partner.yaml").write_text(
        'governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FB1\nscope_ids: ["01ARZ3NDEKTSV4RRFFQ69G5FAW"]\n'
        "audience: partner\nceiling: 0\n"
    )
    ledger = "Knowledge Base/Notes/Ledger.md"
    commit(writer, {
        OPEN: page("title: Open\ntype: note\n"), SECRET: page("title: Secret\ntags: [secret]\n"),
        ledger: page("title: Ledger\ntags: [ledger]\n"),
    })
    settle(stored, writer)
    audit = cut_as(stored, EXTERNAL, purpose="audit")
    assert SECRET not in audit.paths and cut_as(stored, EXTERNAL, purpose="audit") is audit

    assert SECRET in cut_as(stored, EXTERNAL, purpose="support").paths
    partner = cut_as(stored, replace(EXTERNAL, audience_id="partner"), purpose="audit")
    assert ledger in audit.paths and ledger not in partner.paths


def test_a_kept_cut_gives_way_to_a_tombstone_that_no_commit_wrote(stored, writer, monkeypatch):  # noqa: F811
    """Defect: a cut keyed on the store alone. A tombstone lives outside the store and moves no revision."""
    restrict_external(stored, 'tags: ["secret"]')
    commit(writer, {OPEN: page("title: Open\ntype: note\n"), SECRET: page("title: Secret\ntags: [secret]\n")})
    settle(stored, writer)
    kept = cut_as(stored, EXTERNAL)
    assert OPEN in kept.paths and cut_as(stored, EXTERNAL) is kept

    monkeypatch.setattr(lifecycle, "tombstoned_paths", lambda root: frozenset({OPEN}))

    assert OPEN not in cut_as(stored, EXTERNAL).paths


def test_a_cut_read_through_the_stale_route_never_answers_for_another_caller(stored, writer):  # noqa: F811
    """Defect: after a policy edit and before the pass, two callers whose stored scope sets decide alike share one key,
    though a new scope withholds a page from one of them alone. A kept cut showed that page to both."""
    restrict_external(stored, 'tags: ["secret"]')
    governance = stored / "Knowledge Base" / "_Governance"
    (governance / "rules" / "secret-partner.yaml").write_text(
        'governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FB1\nscope_ids: ["01ARZ3NDEKTSV4RRFFQ69G5FAV"]\n'
        "audience: partner\nceiling: 0\n"
    )
    cargo = "Knowledge Base/Notes/Cargo.md"
    commit(writer, {
        OPEN: page("title: Open\ntype: note\n"), SECRET: page("title: Secret\ntags: [secret]\n"),
        cargo: page("title: Cargo\ntags: [cargo]\n"),
    })
    settle(stored, writer)
    # The new scope is in no stored scope set until the pass: the stale route decides the cargo page.
    (governance / "scopes" / "cargo.yaml").write_text(
        "governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FAW\nname: Cargo\ntags: [cargo]\n"
    )
    (governance / "rules" / "cargo-partner.yaml").write_text(
        'governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FB2\nscope_ids: ["01ARZ3NDEKTSV4RRFFQ69G5FAW"]\n'
        "audience: partner\nceiling: 0\n"
    )

    external = cut_as(stored, EXTERNAL)
    assert cargo in external.paths and cut_as(stored, EXTERNAL) is external  # the stale route's cut is kept too
    assert cargo not in cut_as(stored, replace(EXTERNAL, audience_id="partner")).paths

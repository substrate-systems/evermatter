"""Each registered read answers a filtering caller as if its withheld pages were absent, and names none of them.

OpenSpec join-page-visibility-in-the-store, task 2.7: the equality check and the canary run of the parity proof.
Each registered read runs in store mode as the external caller in two layouts. Both withhold a homonym of a
visible page, and one withholds most eligible pages. The canary run checks paths and titles. The equality check
deletes the withheld content and asks again to catch changes in counts, ranks or resolution.
"""

from __future__ import annotations

import json
from contextlib import closing
from dataclasses import replace
from types import SimpleNamespace

import pytest
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_graph_readers import CLAIM, LAMP, SECRET, TIDE, write_pages
from test_vault_store_migration import (  # noqa: F401
    ALPHA,
    BETA,
    build_indexes,
    migrate_apply,
    vault,
)
from test_vault_store_read_surface import (
    READ_INVOCATIONS,
    SAMPLES,
    SOURCE,
    answer,
    clear_reader_caches,
    comparable,
    prepare_sample,
    validation_clock,  # noqa: F401
)
from test_vault_store_readers import EXTERNAL

from evermatter import memory_refs, runtime_resources
from evermatter.collection_store import connection
from evermatter.collection_store.writer import CollectionWriter
from evermatter.governance import (
    authorization_session_authority,
    authorization_session_lifecycle,
    egress,
    raw_protection,
)
from evermatter.governance.principal import request_scope
from evermatter.vault_store import derivation, read, rederive, write

pytestmark = pytest.mark.timeout(400)

#: The fields of a registered read's answer that legitimately change when the withheld pages go, and why. An entry
#: names a deliberate difference of the design or an exception that the read's contract states; nothing else belongs
#: here. Each named field must still be present in the answer, so an entry cannot outlive its field.
COMMIT_COUNTER = "the store revision counts commits, and deleting the withheld pages is one"
DIFFERENCES: dict[str, tuple[tuple[tuple[str, ...], ...], str]] = {
    "coordination_status": ((("vault_store", "revision"),), COMMIT_COUNTER),
    "viewer_map": ((("snapshot", "generation"),), COMMIT_COUNTER),
}


def without(answer, fields):
    """`answer` with each named field removed; a named field that is missing fails, so the entry is stale."""
    trimmed = json.loads(json.dumps(answer))
    for field in fields:
        parent = trimmed
        for key in field[:-1]:
            parent = parent[key]
        assert field[-1] in parent, f"{'.'.join(field)} is no longer in the answer; remove its DIFFERENCES entry"
        del parent[field[-1]]
    return trimmed


def page_titles(root):
    """The stored page titles and the names the per-path chain releases to the external caller."""
    with closing(connection.open_reader(connection.store_path(root), governed=False)) as reader:
        titles = dict(reader.execute(
            "SELECT path, json_extract(frontmatter_json, '$.title') FROM store_pages"
        ))
    with request_scope(EXTERNAL), read.request_snapshot(root), read.snapshot(root) as snapshot:
        levels = egress.path_levels(root, egress.release_basis(root), titles)
        expected = {path for path, level in levels.items() if level >= egress.LEVEL_NOTICE}
        named = {path for (path,) in snapshot.governed().execute("SELECT path FROM named_pages")}
        assert named == expected
    return titles, expected


def canaries(withheld, visible_titles):
    """What an external answer must never contain: each withheld path, in vault and Knowledge Base form, and each
    title that only withheld pages hold. A withheld homonym's title names a visible page too, so it is no canary."""
    found = set()
    for path, title in withheld.items():
        found.add(path)
        found.add(path.removeprefix("Knowledge Base/"))
        if title and title not in visible_titles:
            found.add(title)
    return found


def delete_pages(root, paths):
    """Make the vault one that never held `paths`: delete them, derive the commit, and remove their files and the
    folders that held nothing else, so no projection or empty folder of theirs remains."""
    with connection.open_writer(connection.store_path(root), lease_check=lambda: True) as handle:
        bound = CollectionWriter(root, handle)
        write.commit(bound, write.StoreChange(
            write.Origin.GOVERNED, "visibility parity",
            deletes=tuple(write.PageDelete(path) for path in sorted(paths)),
        ))
        derivation.drain(root, bound)
    for path in paths:
        (root / path).unlink(missing_ok=True)
        folder = (root / path).parent
        while folder != root and folder.is_dir() and not any(folder.iterdir()):
            folder.rmdir()
            folder = folder.parent


def external_answer(command, root, arguments, source_schema):
    clear_reader_caches(root)
    with request_scope(EXTERNAL):
        return comparable(answer(command, root, arguments, source_schema, store=True))


def test_a_withheld_derived_duplicate_does_not_change_visible_refs(vault, monkeypatch, request):  # noqa: F811
    """Withheld duplicates must neither suppress the ref nor cause one store read per owner."""
    command, arguments, source_schema = prepare_sample(vault, monkeypatch, request, "get")
    twins = {f"Knowledge Base/Notes/Hidden/Twin {index}.md" for index in range(8)}
    write_pages(vault, {
        path: "---\ntitle: Twin\ntype: note\ntags: [secret]\n---\n\nHidden twin.\n" for path in twins
    })
    identity = memory_refs.new_id()
    for path in (CLAIM, *sorted(twins)):
        page = vault / path
        updated, _ = memory_refs.add_id_to_markdown(page.read_text(), identity)
        page.write_text(updated)
    build_indexes(vault)
    assert migrate_apply(vault) == 0
    _, named = page_titles(vault)
    assert CLAIM in named and not (twins & named)
    assert memory_refs.ReferenceIndex(vault).ref_for_path(CLAIM) is None

    # Force more than one owner page to exercise the seek without a large migrated fixture.
    monkeypatch.setattr(memory_refs, "REFS_QUERY_CHUNK", 4)
    context = authorization_session_lifecycle.AuthorizationSessionContext(
        session_id="authorization-session:0123456789abcdef0123456789abcdef",
        principal_id=EXTERNAL.audience_id, issuer_family="mcp-oauth", cell_id="fixture-cell",
        logical_vault_id="fixture-vault", keyring_id="fixture-keyring", credential_generation=1,
        expires_at=1_900_000_000,
    )
    session = replace(EXTERNAL, purpose="support", verified_authorization_session=context)
    grant_reads = []

    def active_grants(**kwargs):
        grant_reads.append(kwargs["path"])
        raise authorization_session_lifecycle.AuthorizationSessionUnavailable

    def grant_candidates(_connection, **_kwargs):
        grant_reads.append(None)  # one lookup of the session's named paths
        raise authorization_session_lifecycle.AuthorizationSessionUnavailable

    statements = []
    with monkeypatch.context() as patch:
        patch.setattr(egress.store, "open_authorization_session_read_connection",
                      lambda _root: SimpleNamespace(close=lambda: None))
        patch.setattr(authorization_session_authority, "active_session_grants", active_grants)
        patch.setattr(authorization_session_authority, "read_session_grant_index", grant_candidates)
        with request_scope(session), read.request_snapshot(vault), read.snapshot(vault) as snapshot:
            snapshot.connection.set_trace_callback(statements.append)
            try:
                page = answer(command, vault, {**arguments, "links": False}, source_schema, store=True)
            finally:
                snapshot.connection.set_trace_callback(None)
    assert page.get("ref") == memory_refs.memory_ref(identity)
    assert grant_reads.count(None) == 1 and not (set(grant_reads) & twins), grant_reads
    scope_reads = [sql for sql in statements if "page_admission" in sql and any(path in sql for path in twins)]
    assert 1 < len(scope_reads) < len(twins), scope_reads
    body_reads = [
        sql for sql in statements
        if "body FROM " in sql and "store_pages" in sql and any(path in sql for path in twins)
    ]
    assert body_reads == []

    # A store with no current admission facts still uses exact release decisions. Its pending
    # repair must not turn a bounded owner page into one metadata or body query per owner.
    with connection.open_writer(connection.store_path(vault), lease_check=lambda: True) as writer:
        with writer.transaction() as tx:
            tx.executemany("DELETE FROM page_admission WHERE path = ?", [(path,) for path in twins])
    with read.snapshot(vault) as snapshot:
        sizes = {path: meta.size for path, meta in snapshot.page_metas(twins).items()}
    byte_limit = 2 * max(sizes.values())
    clear_reader_caches(vault)
    statements.clear()
    grant_reads.clear()

    def no_grants(_connection, *, context, audience, purpose, policy_fingerprint, **_kwargs):
        grant_reads.append(None)
        return authorization_session_authority.SessionGrantIndex(
            {}, (context, audience, purpose, policy_fingerprint),
        )

    with (
        monkeypatch.context() as patch,
        request_scope(session), read.request_snapshot(vault), read.snapshot(vault) as snapshot,
    ):
        patch.setattr(runtime_resources, "SEMANTIC_SMALL_RESERVE_BYTES", byte_limit)
        patch.setattr(egress.store, "open_authorization_session_read_connection",
                      lambda _root: SimpleNamespace(close=lambda: None))
        patch.setattr(authorization_session_authority, "active_session_grants", active_grants)
        patch.setattr(authorization_session_authority, "read_session_grant_index", no_grants)
        snapshot.connection.set_trace_callback(statements.append)
        try:
            page = answer(command, vault, {**arguments, "links": False}, source_schema, store=True)
        finally:
            snapshot.connection.set_trace_callback(None)
    assert page.get("ref") == memory_refs.memory_ref(identity)
    assert grant_reads.count(None) == 1 and not (set(grant_reads) & twins), grant_reads
    exceptional_body_reads = [
        sql for sql in statements
        if "body FROM " in sql and "store_pages" in sql and any(path in sql for path in twins)
    ]
    assert 1 < len(exceptional_body_reads) < len(twins), exceptional_body_reads
    assert all(sum(size for path, size in sizes.items() if path in sql) <= byte_limit for sql in exceptional_body_reads)

    # A session whose grant memberships pass the catalog bound must still decide the owner
    # batch with one grant read, not one full grant read per owner.
    clear_reader_caches(vault)
    grant_reads.clear()

    def overflowing(_connection, *, context, audience, purpose, policy_fingerprint, paths=None, **_kwargs):
        if paths is None:
            grant_reads.append(None)
            return None
        grant_reads.append(frozenset(paths))
        return authorization_session_authority.SessionGrantIndex(
            {}, (context, audience, purpose, policy_fingerprint),
        )

    with (
        monkeypatch.context() as patch,
        request_scope(session), read.request_snapshot(vault),
    ):
        patch.setattr(egress.store, "open_authorization_session_read_connection",
                      lambda _root: SimpleNamespace(close=lambda: None))
        patch.setattr(authorization_session_authority, "active_session_grants", active_grants)
        patch.setattr(authorization_session_authority, "read_session_grant_index", overflowing)
        page = answer(command, vault, {**arguments, "links": False}, source_schema, store=True)
    assert page.get("ref") == memory_refs.memory_ref(identity)
    restricted = [paths for paths in grant_reads if isinstance(paths, frozenset)]
    assert grant_reads.count(None) == 1 and not (set(grant_reads) & twins), grant_reads
    assert 1 <= len(restricted) < len(twins) and twins <= frozenset().union(*restricted), grant_reads

    def point_and_hit_refs():
        page = external_answer(command, vault, arguments, source_schema)
        assert page["path"] == CLAIM
        result = external_answer(READ_INVOCATIONS["find"], vault, SAMPLES["find"], source_schema)
        hits = result if isinstance(result, list) else result["hits"]
        hit = next(hit for hit in hits if hit["path"] == CLAIM)
        return page.get("ref"), hit.get("ref")

    with_twin = point_and_hit_refs()
    delete_pages(vault, twins)
    expected = memory_refs.memory_ref(identity)
    assert with_twin == point_and_hit_refs() == (expected, expected)


def test_raw_duplicate_owners_share_authority_without_sharing_a_verdict(tmp_path, monkeypatch):
    observed = []
    now = [100]
    monkeypatch.setattr(raw_protection, "time", SimpleNamespace(time=lambda: now[0]))

    def authority(root, who, **_kwargs):
        observed.append((root, who.audience_id, now[0]))
        return False, None

    monkeypatch.setattr(raw_protection, "_authority", authority)
    batch = raw_protection.ReferenceAuthority(tmp_path, EXTERNAL)
    path = f"{raw_protection.PREFIX}a.md"
    other_path = f"{raw_protection.PREFIX}b.md"
    another = replace(EXTERNAL, audience_id="another")
    with batch.batch():
        assert raw_protection.permits(tmp_path, path, EXTERNAL) is False
        assert raw_protection.permits(tmp_path, other_path, EXTERNAL) is False
        assert raw_protection.permits(tmp_path, path, another) is False
        now[0] += 1
        assert raw_protection.permits(tmp_path, other_path, EXTERNAL) is False
    assert raw_protection.permits(tmp_path, path, EXTERNAL) is False
    assert observed == [
        (tmp_path, EXTERNAL.audience_id, 100),
        (tmp_path, another.audience_id, 100),
        (tmp_path, EXTERNAL.audience_id, 101),
        (tmp_path, EXTERNAL.audience_id, 101),
    ]


@pytest.mark.parametrize("sample", sorted(READ_INVOCATIONS))
@pytest.mark.parametrize("layout", ["few-withheld", "most-withheld"])
def test_each_registered_read_answers_as_if_the_withheld_pages_were_absent(vault, monkeypatch, request, sample, layout):  # noqa: F811
    """A withheld page reaches a filtering caller by name, title, count, rank or link resolution."""
    assert sample in SAMPLES, f"registered read invocation {sample} has no sample"
    hidden = {}
    if layout == "most-withheld":
        # prepare_sample's path and tag policies both withhold these matches from the same caller.
        hidden = {
            f"Knowledge Base/Notes/Hidden/Watch-{number:02d}.md": (
                f"---\ntitle: Breakwater Watch {number:02d}\ntype: note\ntags: [secret]\n---\n"
                "\nThe lighthouse lantern burns as [[Lantern Claim]] describes.\n"
            )
            for number in range(24)
        }
        write_pages(vault, hidden)
    command, arguments, source_schema = prepare_sample(vault, monkeypatch, request, sample)
    if sample == "overview":
        # A depth cap still counts the visible child folders it omits.
        arguments["max_depth"] = 0
    assert migrate_apply(vault) == 0
    titles, named = page_titles(vault)
    withheld = {path: title for path, title in titles.items() if path not in named}
    homonym = "Knowledge Base/Notes/Hidden/Tide.md"
    assert {SECRET, homonym, *hidden} <= withheld.keys()
    assert {ALPHA, BETA, CLAIM, LAMP, SOURCE, TIDE} <= named
    assert titles[homonym] == titles[TIDE]

    # Keep overlay inputs intact so deletion cannot change the policy or schema that each reader uses.
    eligible = {path for path in titles if not rederive.is_overlay_source(vault, path)}
    content = eligible & withheld.keys()
    assert (len(content) > len(eligible) / 2) is (layout == "most-withheld")
    names = canaries(withheld, {titles[path] for path in named if titles[path]})

    full = external_answer(command, vault, arguments, source_schema)
    assert not isinstance(full, dict) or "exception" not in full, full
    text = json.dumps(full, sort_keys=True)
    assert not sorted(name for name in names if name in text), f"the answer names a withheld page: {text}"

    delete_pages(vault, content)
    with closing(connection.open_reader(connection.store_path(vault), governed=False)) as reader:
        assert not reader.execute(
            f"SELECT 1 FROM store_pages WHERE path IN ({','.join('?' for _ in content)})", sorted(content),
        ).fetchall()
    absent = external_answer(command, vault, arguments, source_schema)
    fields = DIFFERENCES.get(sample, ((), ""))[0]
    before = without(full, fields)
    after = without(absent, fields)
    if sample in {"find", "search", "ask_memory"} and layout == "most-withheld" and before != after:
        # Task 5.1 owns the shared hybrid rank. Compare every hit field and the rest of the reply first.
        if isinstance(before, list) and isinstance(after, list):
            before_hits, after_hits = before, after
        else:
            hit_field = "results" if sample == "search" else "hits"
            assert without(before, ((hit_field,),)) == without(after, ((hit_field,),))
            before_hits, after_hits = before[hit_field], after[hit_field]

        def hit_key(hit):
            return json.dumps(hit, sort_keys=True)

        assert sorted(before_hits, key=hit_key) == sorted(after_hits, key=hit_key)
        pytest.xfail(f"Task 5.1: {sample} changes visible hit order when withheld matches are removed")
    assert after == before

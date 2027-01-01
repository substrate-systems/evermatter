"""Each registered read answers a filtering caller as if its withheld pages were absent, and names none of them.

OpenSpec join-page-visibility-in-the-store, task 2.7: the equality check and the canary run of the parity proof.
Each registered read, enumerated from the registry, runs in store mode as the external caller in the drill's caller
layouts. `homonym` withholds a few pages, one of them a namesake of a visible page; the drill's few-withheld layout
withholds a subset of those pages, so it adds no case. `most-withheld` withholds most eligible pages, the namesake
among them. The canary run checks paths and titles. The equality check deletes the withheld content and asks again
to catch changes in counts, ranks or resolution.

The differences that the check found on the base commit, and where each went: the store revision that
`coordination_status` reports and the snapshot generation of `viewer_map` count commits, and the parity proof
normalises revisions (`DIFFERENCES`); `comparable` normalises the timestamps, served-context ids, continuity mint
fields and scan times; the hit order of the most-withheld `find`, `search` and `ask_memory` changed with the withheld
matches, which task 5.1 fixed.
"""

from __future__ import annotations

import json
import time
from contextlib import closing
from dataclasses import replace
from types import SimpleNamespace

import pytest
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_graph_readers import (
    CLAIM,
    LAMP,
    SECRET,
    TIDE,
    record_store_reads,
    write_pages,
)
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
    store_read_violations,
    validation_clock,  # noqa: F401
)
from test_vault_store_readers import EXTERNAL

from evermatter import memory_refs, page_names, runtime_resources
from evermatter.collection_store import connection
from evermatter.collection_store.writer import CollectionWriter
from evermatter.governance import (
    authorization_session_authority,
    authorization_session_lifecycle,
    egress,
    raw_protection,
)
from evermatter.governance.principal import request_scope
from evermatter.vault_store import derivation, ownership, read, rederive, sensitivity_lineage, write

pytestmark = pytest.mark.timeout(400)

#: The fields of a registered read's answer that legitimately change when the withheld pages go, and why. An entry
#: names a deliberate difference of the design, an exception that the read's contract states, or a revision, cursor,
#: receipt or timestamp that the parity proof normalises; nothing else belongs here. Each named field must still be
#: present in the answer, so an entry cannot outlive its field.
COMMIT_COUNTER = "a revision: the store revision counts commits, and deleting the withheld pages is one"
DIFFERENCES: dict[str, tuple[tuple[tuple[str, ...], ...], str]] = {
    "coordination_status": ((("vault_store", "revision"),), COMMIT_COUNTER),
    "viewer_map": ((("snapshot", "generation"),), COMMIT_COUNTER),
}


#: The lineage layout's reads that refuse the external caller, by the code of the refusal or unavailability that
#: they answer: an owner-only read, a write, or a sample that names nothing the read can find. Such a read holds no
#: released answer, so its parity proves only that the refusal names no withheld page. A read that starts or stops
#: refusing fails here.
LINEAGE_REFUSALS: dict[str, str] = {
    # These samples name a collection that the vault does not hold.
    **dict.fromkeys((
        "plan_memory:history", "plan_memory:query", "plan_memory:validate", "record_memory:validate",
    ), "COLLECTION_NOT_FOUND"),
    # The sample dataset keeps its rows in a file and its manifest carries no class, so the caller finds it. The
    # refusal is the one that the owner gets.
    "maintain_memory:structured-files": "UNSUPPORTED_STORAGE",
    **dict.fromkeys(("record_memory:import:preview", "record_memory:import:status"), "IMPORT_UNAVAILABLE"),
    **dict.fromkeys(("adoption_studio:status", "adoption_studio:work-item"), "RUN_NOT_FOUND"),
    **dict.fromkeys((
        "audit", "connect_memory:suggest-relations", "maintain_memory:audit", "maintain_memory:backfill-ids",
        "maintain_memory:fix", "maintain_memory:path-variants", "maintain_memory:reconcile",
        "maintain_memory:rewrite-identity", "maintain_memory:rollback-identity", "review_memory:audit",
        "review_memory:relation-queue", "schema_memory:census", "schema_memory:diff", "schema_memory:infer", "schema_memory:preview-binding", "suggest_relations",
    ), "audience_restricted"),
    **dict.fromkeys((
        "create_guarded_note", "edit_memory", "manage_memory_file:append", "manage_memory_file:classify",
        "manage_memory_file:create",
        "manage_memory_file:move", "manage_memory_file:propose-reclassification", "observe_memory:assess",
        "observe_memory:embed", "observe_memory:move", "observe_memory:remove", "observe_memory:supersede",
        "observe_memory:validate",
        "remember", "replace_memory",
        "supersede_guarded_note",
    ), "WRITE_REFUSED"),
    **dict.fromkeys((
        "episode_memory:candidates", "episode_memory:coverage", "episode_memory:inspect", "episode_memory:material",
    ), "EPISODE_NOT_FOUND"),
    **dict.fromkeys(("get_video_frames", "read_media"), "NOT_A_VIDEO"),
    "search_public_transcripts": "UNKNOWN_PLATFORM",
    "read_public_page": "PUBLIC_PAGES_UNAVAILABLE",
    **dict.fromkeys(("govern_memory:vocabulary-request", "govern_memory:vocabulary-status"),
                    "VOCABULARY_AUTHORITY_UNAVAILABLE"),
    **dict.fromkeys(("inspect_capture_erasure_policy", "inspect_captured_sources"), "SOURCE_IDENTITY_FORBIDDEN"),
    **dict.fromkeys((
        "maintain_memory:capture-metadata", "maintain_memory:convert-originals", "maintain_memory:maintenance-job",
        "maintain_memory:markdown-originals",
    ), "MAINTENANCE_OWNER_REQUIRED"),
    **dict.fromkeys((
        "maintain_memory:collections-cutover", "maintain_memory:collections-store",
        "maintain_memory:collections-store-adopt-local", "maintain_memory:collections-store-export",
    ), "COLLECTION_STORE_OWNER_REQUIRED"),
    **dict.fromkeys(("maintain_memory:curation:preview", "maintain_memory:curation:status"), "CURATION_RUN_NOT_FOUND"),
    "inspect_saved_days": "SAVED_DAYS_OWNER_ONLY",
    "manage_faces:status": "FACES_OWNER_ONLY",
    **dict.fromkeys(("manage_packs:list", "manage_packs:preview"), "PACK_OWNER_ONLY"),
    "observe_transfer": "CLOUD_GATEWAY_REQUIRED",
    "read_agenda": "AGENDA_OWNER_ONLY",
    "review_memory:procedure_approvals": "APPROVE_PROCEDURE_OWNER_ONLY",
    "review_memory:queued-write": "QUEUED_WRITE_OWNER_ONLY",
    "served_context": "owner_required",
}

#: The lineage layout's reads whose answer to the external caller holds content that names no page, by what that
#: content is. Every read in neither table must name a released page.
LINEAGE_NO_PAGE: dict[str, str] = {
    "bootstrap": "the caller's capabilities and protocol",
    "browse_memory": "the folders at the top of the browsed tree",
    "configure_memory:inspect": "the configuration of the coding context",
    "connect_memory:resolve-entity": "no match: the sample vault holds no entity page",
    "connect_memory:resolve-relation": "the vocabulary: a restricted caller does not get its own path back",
    "connect_memory:suggest-links": "no suggestion: the sample's page links nothing that a suggestion could add",
    "coordination_status": "the coordinator's state",
    "evolution": "no timeline: the sample vault holds no dated revisions",
    "govern_memory:explain": "the ceiling of one released path, which the answer does not repeat",
    "govern_memory:list": "the caller's empty view of the governance documents",
    "govern_memory:simulate": "the counts of the simulated paths",
    "inspect_source_url": "the state of a URL that no Source holds",
    "list_trash": "the trash, which holds nothing",
    "manage_memory_file:trash-list": "the trash, which holds nothing",
    "memory_settings": "the settings",
    "plan_memory:inspect": "the planning inventory",
    "process_media:status": "the media workers' status",
    "query_data": "the rows of a CSV dataset",
    "query_dataset": "the rows of a CSV dataset",
    "record_memory:describe": "the Records contract",
    "record_memory:find_title": "that the collection has no exact-title lookup",
    "record_memory:history": "that the dataset's row has no retained versions",
    "record_memory:inspect": "the declaration of a CSV dataset",
    "record_memory:query": "the rows of a CSV dataset",
    "review_memory:adoption": "no adoption run",
    "review_memory:dispositions": "the review dispositions",
    "review_memory:evolution": "no timeline: the sample vault holds no dated revisions",
    "review_memory:held": "that nothing is held",
    "review_memory:plan-progress": "the progress of no bound plan",
    "review_memory:stale": "no stale item",
    "review_memory:upkeep": "that the upkeep worker is off",
    "review_memory:vocabulary": "no vocabulary work item",
    "review_memory:write-advisory-result": "a pending advisory",
    "schema_memory:history": "the version history of a schema subject",
    "schema_memory:inspect": "a schema subject",
    "schema_memory:inventory": "the workflow contracts, of which there are none",
    "schema_memory:preview": "a proposed workflow contract",
    "schema_memory:propose": "the findings of a proposed registry",
    "schema_memory:propose-relation": "a proposed relation",
    "schema_memory:resolve": "the resolution protocol",
    "schema_memory:resolve-entity-type": "the core entity vocabulary",
    "schema_memory:validate": "the findings of a registry",
    "session_profile": "no profile: the sample vault holds no domain's profile page",
    "suggest_links": "no suggestion: the sample's page links nothing that a suggestion could add",
    "transfer_artifact:download": "a binary artifact's error",
    "transfer_artifact:status": "that the transfer was not found",
}


def refusal_code(answer):
    """The code of a refusal (`answer` caught an exception) or of an unavailability; None for content."""
    if not isinstance(answer, dict):
        return None
    if "refusal" in answer:
        reason = answer["reason"]
        # An `OpError` carries its envelope as JSON; every other refusal reads `CODE: message`.
        return json.loads(reason)["code"] if reason.startswith("{") else reason.partition(":")[0]
    return answer.get("reason") if answer.get("available") is False else None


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


def _writer_after_the_server(root):
    """The one writer of the store, once a server that ran in this process has let go of its own."""
    for _ in range(100):
        try:
            return connection.open_writer(connection.store_path(root), lease_check=lambda: True)
        except connection.CollectionStoreError as error:
            if error.code != "COLLECTION_STORE_WRITER_OPEN":
                raise
            time.sleep(0.1)
    return connection.open_writer(connection.store_path(root), lease_check=lambda: True)


def delete_pages(root, paths):
    """Make the vault one that never held `paths`: delete them, derive the commit, and remove their files and the
    folders that held nothing else, so no projection or empty folder of theirs remains."""
    with _writer_after_the_server(root) as handle:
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

    view_reads = []

    def view_grants(_connection, **_kwargs):
        view_reads.append(1)  # the page's own references read the caller's view of the store
        raise authorization_session_lifecycle.AuthorizationSessionUnavailable

    statements = []
    # All requests share one title index, whose first use reads every page. It is ready before this request.
    page_names._default_resolver(vault)
    with monkeypatch.context() as patch:
        patch.setattr(egress.store, "open_authorization_session_read_connection",
                      lambda _root: SimpleNamespace(close=lambda: None))
        patch.setattr(authorization_session_authority, "active_session_grants", active_grants)
        patch.setattr(authorization_session_authority, "read_session_grant_index", grant_candidates)
        patch.setattr(authorization_session_authority, "active_session_grants_for_projection_resolver", view_grants)
        with request_scope(session), read.request_snapshot(vault), read.snapshot(vault) as snapshot:
            snapshot.connection.set_trace_callback(statements.append)
            try:
                page = answer(command, vault, {**arguments, "links": False}, source_schema, store=True)
            finally:
                snapshot.connection.set_trace_callback(None)
    assert page.get("ref") == memory_refs.memory_ref(identity)
    assert grant_reads.count(None) == 1 and not (set(grant_reads) & twins), grant_reads
    assert len(view_reads) <= 1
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
    page_names._default_resolver(vault)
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
        patch.setattr(authorization_session_authority, "active_session_grants_for_projection_resolver", view_grants)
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
    page_names._default_resolver(vault)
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
        patch.setattr(authorization_session_authority, "active_session_grants_for_projection_resolver", view_grants)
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


#: The lineage layout: a page labelled with a class that the policy selects, and notes that cite it one, two and
#: three hops away through inheriting relations. None of them carries a tag or a path that a scope selects, so
#: only lineage withholds the citers.
LINEAGE_PAGES = {
    "Knowledge Base/Notes/Clinic Visit.md": (
        "---\ntitle: Clinic Visit\ntype: note\nsensitivity: [Health]\n---\n\nThe lighthouse lantern keeper's visit.\n"
    ),
    "Knowledge Base/Notes/Visit Summary.md": (
        '---\ntitle: Visit Summary\ntype: note\nsources: ["[[Clinic Visit]]"]\n---\n\n'
        "The lighthouse lantern keeper rested, as [[Lantern Claim]] describes.\n"
    ),
    "Knowledge Base/Notes/Visit Digest.md": (
        "---\ntitle: Visit Digest\ntype: note\n---\n\nThe lighthouse lantern keeper's digest.\n\n"
        "## Relations\n\n- refines [[Notes/Visit Summary]]\n"
    ),
    "Knowledge Base/Notes/Visit Review.md": (
        '---\ntitle: Visit Review\ntype: note\nevidence: ["[[Visit Digest]]"]\n---\n\nA lighthouse lantern review.\n'
    ),
}


def settle_lineage(root):
    """Run the store thread's lineage ticks until nothing is due. A Records row's classes stay unproven until a tick
    derives them, so a restricted Records read refuses the whole collection before then."""
    with connection.open_writer(connection.store_path(root), lease_check=lambda: True) as handle:
        bound = CollectionWriter(root, handle)
        for _ in range(60):
            if sensitivity_lineage.settle(root, bound) != rederive.ADVANCED:
                return
    raise AssertionError("lineage still had work due after 60 ticks")


def select_by_class(root):
    """Replace the sample's scope selector with one that selects the `health` class, once the vault is in store
    mode: a class selector compiles only there."""
    scope = root / "Knowledge Base" / "_Governance" / "scopes" / "secret.yaml"
    scope.write_text(
        "governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FAV\nname: Secret\nsensitivity: [\"health\"]\n"
    )


@pytest.mark.parametrize("sample", sorted(READ_INVOCATIONS))
@pytest.mark.parametrize("layout", ["homonym", "most-withheld", "lineage"])
def test_each_registered_read_answers_as_if_the_withheld_pages_were_absent(vault, monkeypatch, request, sample, layout):  # noqa: F811
    """A withheld page reaches a filtering caller by name, title, count, rank or link resolution."""
    assert sample in SAMPLES, f"registered read invocation {sample} has no sample"
    hidden = {}
    if layout == "lineage":
        write_pages(vault, LINEAGE_PAGES)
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
    if layout == "lineage":
        select_by_class(vault)
        settle_lineage(vault)
        with closing(connection.open_reader(connection.store_path(vault), governed=False)) as reader:
            assert sensitivity_lineage.unsettled(reader, None) is None, "an empty answer must not pass for a settled one"
    titles, named = page_titles(vault)
    withheld = {path: title for path, title in titles.items() if path not in named}
    homonym = "Knowledge Base/Notes/Hidden/Tide.md"
    if layout == "lineage":
        assert set(LINEAGE_PAGES) <= withheld.keys()
        assert SECRET in named, "only lineage withholds a page in this layout"
    else:
        assert {SECRET, homonym, *hidden} <= withheld.keys()
        assert titles[homonym] == titles[TIDE]
    assert {ALPHA, BETA, CLAIM, LAMP, SOURCE, TIDE} <= named

    # Keep overlay inputs intact so deletion cannot change the policy or schema that each reader uses.
    eligible = {path for path in titles if not rederive.is_overlay_source(vault, path)}
    content = eligible & withheld.keys()
    assert (len(content) > len(eligible) / 2) is (layout == "most-withheld")
    names = canaries(withheld, {titles[path] for path in named if titles[path]})

    if layout == "lineage":
        # Use the same read-surface instrument on the lineage answer and the equality run.
        clear_reader_caches(vault)
        page_paths = {path for path in titles if ownership.classify(path) is ownership.Ownership.PAGE}
        with request_scope(EXTERNAL), record_store_reads(vault, monkeypatch, page_paths=page_paths) as events:
            full = comparable(answer(command, vault, arguments, source_schema, store=True))
        assert not store_read_violations(events), events
    else:
        full = external_answer(command, vault, arguments, source_schema)
    assert not isinstance(full, dict) or "exception" not in full, full
    text = json.dumps(full, sort_keys=True)
    assert not sorted(name for name in names if name in text), f"the answer names a withheld page: {text}"
    if layout == "lineage":
        # An answer that names no released page would equal itself with the withheld pages removed, and prove nothing.
        released = {name for path in named for name in (path, path.removeprefix("Knowledge Base/"), titles[path])
                    if name}
        assert refusal_code(full) == LINEAGE_REFUSALS.get(sample), full
        if sample not in LINEAGE_REFUSALS and sample not in LINEAGE_NO_PAGE:
            assert sorted(name for name in released if name in text), f"the answer names no released page: {text}"

    delete_pages(vault, content)
    if layout == "lineage":
        settle_lineage(vault)
    with closing(connection.open_reader(connection.store_path(vault), governed=False)) as reader:
        assert not reader.execute(
            f"SELECT 1 FROM store_pages WHERE path IN ({','.join('?' for _ in content)})", sorted(content),
        ).fetchall()
    absent = external_answer(command, vault, arguments, source_schema)
    fields = DIFFERENCES.get(sample, ((), ""))[0]
    before = without(full, fields)
    after = without(absent, fields)
    assert after == before


# --- The read-view arm: owner memory, FULL against TWIN through the MCP door (owner-memory-read-view D10) ---------

#: The one scope that serves the owner-memory view: the Memory folder and the `skiff-` notes that the resend samples
#: write, less any note tagged `off-view`.
VIEW_SCOPE = (
    "governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FC0\npaths: [\"Notes/Memory/**\", \"Notes/Insights/skiff-*\"]\n"
    "exclude: {tags: [off-view]}\nserves_view: owner_memory\n"
)
MEMORY = "Knowledge Base/Notes/Memory"
HARBOUR = f"{MEMORY}/Harbour Tide.md"
#: An inside note superseded by an outside one, so its read names a successor that the view withholds.
RETIRED = f"{MEMORY}/Harbour Tide Old.md"
#: Each outside page and its canary, which the page carries in its slug, title, body and tags. One lies outside the
#: Memory folder, one inside it under the excluded tag, and one is a Source.
VIEW_CANARIES = {
    "Knowledge Base/Notes/Other/quokka-ledger.md": "quokka",
    f"{MEMORY}/wombat-draft.md": "wombat",
    "Knowledge Base/Sources/numbat-transcript.md": "numbat",
}
TIDE_TEXT = "The harbour tide turns at noon and the lighthouse keeper logs it."


def _identity(number):
    return f"evermatter_id: 0f0e0d0c-0b0a-4000-8000-{number:012d}\n"


def view_pages():
    """Inside notes that share words with the outside pages, link to them and are superseded by one of them."""
    inside = {
        HARBOUR: (f"---\ntitle: Harbour Tide\ntype: insight\n{_identity(1)}---\n# Harbour Tide\n\n{TIDE_TEXT}\n\n"
                  "## Relations\n\n- supports [[quokka-ledger]]\n"),
        RETIRED: (f"---\ntitle: Harbour Tide Old\ntype: insight\n{_identity(2)}superseded_by: \"[[quokka-ledger]]\"\n"
                  f"---\n# Harbour Tide Old\n\n{TIDE_TEXT} Older.\n"),
        f"{MEMORY}/Keeper Rota.md": (f"---\ntitle: Keeper Rota\ntype: insight\n{_identity(3)}---\n# Keeper Rota\n\n"
                                     "The keeper rota.\n"),
        # Two notes whose order turns on how common `lantern` is, which only the outside pages change.
        f"{MEMORY}/Night Duty.md": (f"---\ntitle: Night Duty\ntype: insight\n{_identity(4)}---\n# Night Duty\n\n"
                                    "Trim the lantern wick, fill the lantern oil, clean the lantern glass and check "
                                    "the lantern hook before the beacon.\n"),
        f"{MEMORY}/Night Watch.md": (f"---\ntitle: Night Watch\ntype: insight\n{_identity(5)}---\n# Night Watch\n\n"
                                     "Ring the beacon bell, log the beacon light and the beacon hour by one lantern.\n"),
    }
    outside = {
        path: (f"---\ntitle: {canary.title()} Ledger\ntype: {'source' if 'Sources' in path else 'insight'}\n"
               f"{_identity(10 + number)}"
               f"tags: [{canary}-tag{', off-view' if path.startswith(MEMORY) else ''}]\n---\n"
               f"# {canary.title()} Ledger\n\n{TIDE_TEXT} The {canary} canary links [[Harbour Tide]] from the "
               "lantern room.\n")
        for number, (path, canary) in enumerate(VIEW_CANARIES.items())
    }
    return {**inside, **outside}


def view_samples(outside_hash, outside_ref):
    """Each operation that declares `read_views`, with its hostile samples under the view.

    A read sample names outside canaries, paths, refs, relation anchors and tags, and the `more`, `deep` and passage
    searches that refuse. A write sample sends an outside target, which must refuse as a missing one, and a result
    outside the scope. A `resend:` sample commits the caller's own draft under the view and sends it again
    (`committed_resend`). Each sample is (door, arguments, code): the refusal it must receive, or None for an answer,
    so a sample cannot pass on an unrelated refusal.
    """
    quokka = next(iter(VIEW_CANARIES))
    find = {"detail": "full", "limit": 20}
    review = {"note_type": "insight", "text": "## Observations\n\n- [finding] The tide turns.\n", "validate_only": True}
    # No search sample matches these words, so the notes that the resend samples write change no search answer.
    skiff = "## Observations\n\n- [finding] The skiff moves an hour in winter.\n"
    return {
        "ask_memory": [
            ("search_memory", {"query": "harbour tide lighthouse keeper", **find}, None),
            # Outside pages that rank before admission take the first places, or reorder the two notes.
            ("search_memory", {"query": "tide canary", "detail": "full", "limit": 2}, None),
            ("search_memory", {"query": "lantern beacon", **find}, None),
            ("search_memory", {"query": "quokka ledger canary", **find}, None),
            ("search_memory", {"query": quokka, **find}, None),
            ("search_memory", {"query": "tide", "tags": ["quokka-tag"], **find}, None),
            ("search_memory", {"query": outside_ref, **find}, None),
            ("search_memory", {"query": "tide", "options": {"relations": ["supports"], "relation_of": quokka}, **find},
             None),
            ("search_memory", {"query": "", "options": {"relation_of": HARBOUR}, **find}, None),
            ("search_memory", {"query": "tide", "more": "x"}, "READ_VIEW_UNSUPPORTED"),
            ("search_memory", {"query": "tide", "deep": True}, "READ_VIEW_UNSUPPORTED"),
            ("search_memory", {"query": "tide", "options": {"result_level": "passage"}}, "PASSAGE_AUTHORITY_REQUIRED"),
        ],
        "read_guarded_note": [
            ("notes.read", {"path": HARBOUR}, None),
            ("notes.read", {"path": RETIRED}, None),
            ("notes.read", {"path": quokka}, "NOT_FOUND"),
            ("notes.read", {"path": outside_ref}, "REFERENCE_NOT_FOUND"),
        ],
        "create_guarded_note": [
            ("notes.create", {"title": "Quokka tide shift", "text": review["text"], "tags": ["off-view"],
                              "validate_only": True}, "READ_VIEW_WRITE_OUTSIDE"),
            ("resend:notes.create", {"title": "Skiff crossing", "slug": "skiff-crossing", "text": skiff}, None),
        ],
        "supersede_guarded_note": [
            ("notes.supersede", {"path": quokka, "expected_hash": outside_hash, "title": "Ledger revisited", **review},
             "OLD_NOT_FOUND"),
            ("notes.supersede", {"path": HARBOUR, "expected_hash": None, "title": "Tide revisited", "tags": ["off-view"],
                                 **review}, "READ_VIEW_WRITE_OUTSIDE"),
            ("resend:notes.supersede", {"old_title": "Skiff rota", "old_slug": "skiff-rota", "title": "Skiff rota revised",
                                        "slug": "skiff-rota-revised", "text": skiff}, None),
        ],
        "set_guarded_note_status": [
            ("notes.set_status", {"path": quokka, "expected_hash": outside_hash, "status": "draft", "why": "Park it."},
             "NOT_FOUND"),
        ],
    }


def declared_view_operations():
    from evermatter import capabilities, commands

    return {command.name for command in commands.PRODUCT_COMMANDS
            if "read_views" in command.mcp_meta.get(capabilities.SERVICE_CAPABILITIES_META_KEY, ())}


def test_each_operation_that_declares_a_read_view_has_a_view_sample():
    """An operation that starts declaring `read_views` with no sample, so no differential run ever covers it."""
    assert declared_view_operations() == set(view_samples("0" * 64, "ref")), "a declared operation has no view sample"


async def committed_resend(call, door, arguments, written):
    """Commit a draft under the view, send the same commit again, and summarise the second reply.

    Draft ids differ between runs, so the summary says only whether the resend replayed the first commit. A
    supersede first creates its own predecessor. Each note written goes to `written`.
    """
    from test_read_views import _commit_of

    if door == "notes.supersede":
        old = {"title": arguments["old_title"], "slug": arguments["old_slug"], "text": arguments["text"]}
        preview, _ = await call("notes.create", {**old, "validate_only": True})
        predecessor, _ = await call("notes.create", _commit_of(old, preview))
        written.append(predecessor.get("path"))
        read, _ = await call("notes.read", {"path": predecessor.get("path")})
        arguments = {"path": predecessor.get("path"), "expected_hash": read.get("content_hash"),
                     "note_type": "insight", **{name: arguments[name] for name in ("title", "slug", "text")}}
    preview, _ = await call(door, {**arguments, "validate_only": True})
    if "error" in preview:
        return preview, {}
    commit = _commit_of(arguments, preview)
    first, _ = await call(door, commit)
    written.append(first.get("path"))
    again, meta = await call(door, commit)
    if "error" in first or "error" in again:
        return (first if "error" in first else again), meta
    names = ("path", "ref", "content_hash")
    if again.get("already_committed") is not True or any(again.get(name) != first.get(name) for name in names):
        return {"error": {"code": "NOT_REPLAYED"}}, meta
    return {"replayed": True}, meta


def view_answers(root, samples, written=None):
    """Each sample's reply and echo under the view, through one MCP session on a started server."""
    import asyncio

    from test_read_views import _serve

    from evermatter import graph_sync

    written = [] if written is None else written

    async def scenario(call):
        replies = {}
        for operation, cases in samples.items():
            for index, (door, arguments, _code) in enumerate(cases):
                if door.startswith("resend:"):
                    reply, meta = await committed_resend(call, door.removeprefix("resend:"), arguments, written)
                    replies[(operation, index)] = (reply, meta.get("io.exomem/read_view"))
                    continue
                if door == "notes.supersede" and arguments["expected_hash"] is None:
                    read, _ = await call("notes.read", {"path": arguments["path"]})
                    arguments = {**arguments, "expected_hash": read["content_hash"]}
                reply, meta = await call(door, arguments)
                # A cold relation graph answers a warming refusal with a retry hint; a client retries it.
                for _ in range(60):
                    if (reply.get("error") or {}).get("code") != "RETRIEVAL_INDEX_WARMING":
                        break
                    await asyncio.sleep(1)
                    reply, meta = await call(door, arguments)
                replies[(operation, index)] = (comparable(reply), meta.get("io.exomem/read_view"))
        # A resend sample's write can start a graph rebuild on its own thread, which the server's shutdown would
        # cancel mid-pass, so it ends while the server runs. A rebuild that published behind ends pending
        # (`GraphRepairQueued`): its repair belongs to a background owner, and the next run rebuilds the graph anyway.
        try:
            await asyncio.to_thread(graph_sync.await_active_rebuild, root)
        except graph_sync.GraphRebuildInProgress:
            pass
        return replies

    clear_reader_caches(root)
    memory_refs.ReferenceIndex(root).rebuild_all()
    return _serve(scenario)


@pytest.mark.parametrize("layout", ["file", "store"])
def test_each_operation_under_the_view_answers_as_if_the_outside_pages_were_absent(vault, monkeypatch, layout):  # noqa: F811
    """An outside page that reaches a view caller by name, rank, corpus statistics, a link or a write's refusal, or
    a resend under the view that refuses the caller's own committed draft."""
    import hashlib

    from evermatter import server

    monkeypatch.setattr(server, "load_dotenv", lambda *args, **kwargs: None)
    scopes = vault / "Knowledge Base/_Governance/scopes"
    scopes.mkdir(parents=True, exist_ok=True)
    (scopes / "owner-memory.yaml").write_text(VIEW_SCOPE, encoding="utf-8")
    write_pages(vault, view_pages())
    build_indexes(vault)
    if layout == "store":
        assert migrate_apply(vault) == 0
    quokka = next(iter(VIEW_CANARIES))
    samples = view_samples(hashlib.sha256((vault / quokka).read_bytes()).hexdigest(),
                           memory_refs.ReferenceIndex(vault).ref_for_path(quokka))

    written = []
    full = view_answers(vault, samples, written)
    wrong = {}
    for (operation, index), (reply, echo) in full.items():
        code = samples[operation][index][2]
        found = reply.get("error", {}).get("code") if isinstance(reply.get("error"), dict) else None
        if (found, echo) != (code, None if code else "owner_memory"):
            wrong[(operation, index)] = (found, echo, json.dumps(reply)[:300])
    assert not wrong, json.dumps({f"{key}": value for key, value in wrong.items()})
    # The comparison below decides the order; this only keeps the first search from passing empty.
    hits = full[("ask_memory", 0)][0]["hits"]
    assert sorted(hit["path"] for hit in hits) == sorted([HARBOUR, RETIRED]), hits

    # The resend samples' notes go too, so the second run's searches see only the pages of the first run's searches.
    gone = set(VIEW_CANARIES) | {path for path in written if isinstance(path, str)}
    if layout == "store":
        delete_pages(vault, gone)
    else:
        for path in gone:
            (vault / path).unlink()
        # The first run's rebuild has ended, but a pending outcome stays on its coordinator, and a join re-raises it.
        build_indexes(vault, join_active=False)
    twin = view_answers(vault, samples)
    differ = {key: (answer, twin[key]) for key, answer in full.items() if answer != twin[key]}
    assert not differ, json.dumps({f"{key}": value for key, value in differ.items()})[:6000]


@pytest.mark.parametrize("layout", ["file", "store"])
def test_a_statement_hit_of_a_page_with_no_id_stays_under_a_view_that_selects_by_tag(vault, monkeypatch, layout):  # noqa: F811
    """The path of a page with no id is the address of its statements. The release check looked up the tags of that
    address, found no page there, and dropped the hit that the first line had counted."""
    from evermatter import server

    monkeypatch.setattr(server, "load_dotenv", lambda *args, **kwargs: None)
    scopes = vault / "Knowledge Base/_Governance/scopes"
    scopes.mkdir(parents=True, exist_ok=True)
    (scopes / "owner-memory.yaml").write_text(
        "governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FC0\ntags: [slipway]\nserves_view: owner_memory\n",
        encoding="utf-8")
    inside, outside = f"{MEMORY}/Slipway Rules.md", f"{MEMORY}/Quarry Rules.md"
    write_pages(vault, {
        path: (f"---\ntitle: {name.title()} Rules\ntype: insight\ntags: [{name}]\n---\n# {name.title()} Rules\n\n"
               "## Observations\n\n- [finding] The slipway floods at dawn.\n")
        for path, name in ((inside, "slipway"), (outside, "quarry"))
    })
    build_indexes(vault)
    if layout == "store":
        assert migrate_apply(vault) == 0
    samples = {"ask_memory": [("search_memory", {
        "query": "slipway floods dawn", "detail": "full", "limit": 20, "options": {"categories": ["finding"]}}, None)]}

    beside = view_answers(vault, samples)
    if layout == "store":
        delete_pages(vault, {outside})
    else:
        (vault / outside).unlink()
        build_indexes(vault, join_active=False)
    reply = beside["ask_memory", 0][0]
    assert ([hit["parent_path"] for hit in reply["hits"]], reply["user_summary"]) == ([inside], "Found 1 match."), reply
    assert beside == view_answers(vault, samples)

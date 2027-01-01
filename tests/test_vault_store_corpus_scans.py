"""Whole-corpus readers retain stored pages without a query per page."""

from __future__ import annotations

import json
import os

import pytest
from test_artifact_role_projection import write as write_role
from test_artifact_role_review import method
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_graph_readers import record_store_reads, write_pages
from test_vault_store_migration import (  # noqa: F401
    build_indexes,
    migrate_apply,
    rollback_apply,
    vault,
)

from evermatter import audit, commands, due_state, find_corpus, get_page, lexstore
from evermatter.vault import kb_root
from evermatter.vault_store import directory, mode, ownership, read

pytestmark = pytest.mark.timeout(180)


def test_audit_reads_stored_corpus_in_one_query(vault, monkeypatch):  # noqa: F811
    """A deleted projection must keep its findings without N keyed body or metadata reads."""
    generated = {
        f"Knowledge Base/Notes/Signal-{number}.md": (
            f"---\ntitle: Signal {number}\ntype: note\n---\n# Signal {number}\n\n"
            f"The lantern records signal {number}.\n"
        )
        for number in range(24)
    }
    write_pages(vault, generated)
    build_indexes(vault)
    expected = {
        page.rel_path: (page.body, page.mtime)
        for page in audit._parse_all(kb_root(vault), vault, keep=None)
    }
    owned = {
        item.rel for item in ownership.iter_owned(vault)
        if item.ownership is ownership.Ownership.PAGE
    }
    assert migrate_apply(vault) == 0
    for rel in owned:
        (vault / rel).unlink()
    statements = []
    with record_store_reads(vault, monkeypatch, page_paths=owned) as events:
        with read.request_snapshot(vault), read.snapshot(vault) as view:
            view.connection.set_trace_callback(statements.append)
            try:
                actual = {
                    page.rel_path: (page.body, page.mtime)
                    for page in audit._parse_all(kb_root(vault), vault, keep=None)
                }
                # Audit composes several corpus consumers inside the same request.
                repeated = {
                    page.rel_path: (page.body, page.mtime)
                    for page in audit._parse_all(kb_root(vault), vault, keep=None)
                }
            finally:
                view.connection.set_trace_callback(None)
    assert actual == expected
    assert repeated == actual
    selects = [sql for sql in statements if sql.startswith("SELECT") and "store_pages" in sql]
    assert len(selects) == 1, selects
    assert not events["page_io"]
    assert len(events["snapshots"]) == 1
    assert not events["sidecars"]
    assert not events["machinery"]


def test_audit_uses_current_unowned_link_targets(vault):  # noqa: F811
    """A changed unowned title must change the audit's link findings beside damaged projections."""
    external = vault / "Reference" / "Signal.md"
    external.parent.mkdir()
    external.write_text("---\ntitle: Earlier Reference\n---\n# Reference signal\n", encoding="utf-8")
    alpha = "Knowledge Base/Notes/Alpha.md"
    with (vault / alpha).open("a", encoding="utf-8") as page:
        page.write("\n[[Earlier Reference]] and [[Current Reference]].\n")
    build_indexes(vault)
    lexstore.search_bm25(vault, "signal", 3, scope="vault", repair=True)
    before = commands.op_audit(vault, categories=["forward_reference"], detail="full")
    findings = [row for row in before["findings"] if row["path"] == alpha]
    assert len(findings) == 1
    assert "Current Reference" in findings[0]["detail"]
    assert migrate_apply(vault) == 0
    external.write_text("---\ntitle: Current Reference\n---\n# Reference signal\n", encoding="utf-8")
    for item in ownership.iter_owned(vault):
        if item.ownership is ownership.Ownership.PAGE:
            (vault / item.rel).write_text("Damaged projection", encoding="utf-8")
    with read.request_snapshot(vault):
        after = commands.op_audit(vault, categories=["forward_reference"], detail="full")
    findings = [row for row in after["findings"] if row["path"] == alpha]
    assert len(findings) == 1
    assert "Earlier Reference" in findings[0]["detail"]


def test_log_reads_keep_unprojected_history(vault):  # noqa: F811
    """Review and census history must include a rotated log after its projection disappears."""
    from evermatter import vault as vault_module

    archive = vault / "Knowledge Base/_archive/logs/log-2025-01.md"
    archive.parent.mkdir(parents=True, exist_ok=True)
    archive.write_text("## [2025-01-02] edit | Notes/Alpha\n\nClarified the signal.\n", encoding="utf-8")
    live = vault / "Knowledge Base/log.md"
    live.write_bytes(
        b"## [2025-01-03] edit | Notes/Alpha\r\n\r\nUpdated the signal.\r\nSecond line.\r"
    )
    build_indexes(vault)
    expected_census = vault_module.read_operation_log(vault)
    expected_history = vault_module.read_log_entries(vault, "Knowledge Base/Notes/Alpha.md")
    assert expected_census["files_read"] == 2
    assert migrate_apply(vault) == 0
    archive.unlink()
    live.unlink()
    with read.request_snapshot(vault):
        assert vault_module.read_operation_log(vault) == expected_census
        assert vault_module.read_log_entries(vault, "Knowledge Base/Notes/Alpha.md") == expected_history


def test_the_last_write_of_a_page_comes_from_the_newest_stored_archive(vault):  # noqa: F811
    """Catches an older write that is taken for the last one. A stored archive has no file to ask for its time, and its
    name is a hash, so the store's own time has to say which archive is newer."""
    from evermatter import vault as vault_module

    page, archives = "Knowledge Base/Notes/Alpha.md", vault / "Knowledge Base/_archive/logs"
    archives.mkdir(parents=True, exist_ok=True)
    for token, day in (("0", "02"), ("f", "03"), ("7", "01")):
        date = f"2025-01-{day}"
        archive = archives / f"log-{token * 20}.md"
        archive.write_text(vault_module.prepend_log_entry(
            "# Log\n\n---\n", date_iso=date, op="edit", rel_path_no_ext=page.removesuffix(".md"), body="A write.",
            provenance={"version": 1, "path": page, "operation_id": day, "server_at": f"{date}T00:00:00+00:00"},
        ), encoding="utf-8")
        rotated = 1_735_689_600 + int(day)
        os.utime(archive, (rotated, rotated))
    build_indexes(vault)
    assert vault_module.latest_operation_id(vault, page) == "03"
    assert migrate_apply(vault) == 0
    for archive in archives.glob("log-*.md"):
        archive.unlink()
    with read.request_snapshot(vault):
        assert vault_module.latest_operation_id(vault, page) == "03"


def test_stored_page_keeps_the_file_timestamp(vault):  # noqa: F811
    """A direct page read must retain the exact advisory timestamp after migration."""
    rel = "Knowledge Base/Notes/Alpha.md"
    path = vault / rel
    # This timestamp exposes the rounding difference between a float division and a file stat.
    timestamp_ns = 1_794_532_852_076_726_900
    os.utime(path, ns=(timestamp_ns, timestamp_ns))
    build_indexes(vault)
    expected = get_page.get_page(vault, path=rel).as_dict()
    assert migrate_apply(vault) == 0
    path.unlink()
    with read.request_snapshot(vault):
        assert get_page.get_page(vault, path=rel).as_dict() == expected


def test_mode_changes_keep_existing_role_advice(vault, monkeypatch, tmp_path):  # noqa: F811
    """Migration and rollback must preserve review obligations when their fingerprint owner changes."""
    write_role(vault, method())
    build_indexes(vault)
    due_state.reconcile(vault)
    before = commands.op_bootstrap(vault, profile="full")
    assert before["due_state"]["categories"]["artifact_role_promotion"] == 1
    assert migrate_apply(vault) == 0
    owned = {
        item.rel: (vault / item.rel).read_bytes() for item in ownership.iter_owned(vault)
        if item.ownership is ownership.Ownership.PAGE
    }
    for rel in owned:
        (vault / rel).unlink()
    with record_store_reads(vault, monkeypatch, page_paths=owned) as events:
        with read.request_snapshot(vault):
            after = commands.op_bootstrap(vault, profile="full")
    assert after["due_state"]["categories"]["artifact_role_promotion"] == 1
    assert not events["page_io"]
    assert len(events["snapshots"]) == 1
    assert not events["sidecars"]
    assert not events["machinery"]
    for rel, body in owned.items():
        (vault / rel).write_bytes(body)
    assert rollback_apply(vault, tmp_path / "export") == 0
    restored = commands.op_bootstrap(vault, profile="full")
    assert restored["due_state"]["categories"]["artifact_role_promotion"] == 1


def test_review_refresh_failure_preserves_committed_migration(vault, monkeypatch, capsys):  # noqa: F811
    """An advisory-cache error must not claim that the canonical cutover rolled back."""
    due_state.reconcile(vault)

    def unavailable(_root):
        raise OSError("review state unavailable")

    monkeypatch.setattr(due_state, "reconcile", unavailable)
    assert migrate_apply(vault) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "migrated"
    assert mode.store_mode_for_reads(vault)
    assert result["review_advice"]["state"] == "refresh_failed"
    assert result["warnings"]
    assert result["diagnostics"]["review_advice"]["error"] == "OSError"


def test_preparation_keeps_stat_precision(vault):  # noqa: F811
    """Prepared graph inputs must retain stat precision in either canonical backend."""
    from evermatter import runtime_resources

    rel = "Knowledge Base/Notes/Alpha.md"
    path = vault / rel
    stamp = 1_794_532_852_076_726_900
    os.utime(path, ns=(stamp, stamp))
    expected = path.stat().st_mtime
    assert stamp / 1e9 != expected
    with runtime_resources.semantic_preparation(vault, path) as prepared:
        assert prepared.mtime == expected
    build_indexes(vault)
    assert migrate_apply(vault) == 0
    path.unlink()
    with read.request_snapshot(vault):
        with runtime_resources.semantic_preparation(vault, path) as prepared:
            assert prepared.mtime == expected


def test_missing_parent_keeps_the_file_read_refusal(vault, monkeypatch):  # noqa: F811
    """A stale derived row whose parent disappears must report missing_parent in either backend."""
    from evermatter import semantic_index
    from evermatter import vault as vault_module

    missing = "Knowledge Base/Notes/Absent.md"
    path = vault / missing
    path.write_text("# A parent that will disappear\n", encoding="utf-8")
    arguments = dict(parent_path=missing, parent_generation_value="old",
                     parent_source_hash="old", parser_version=semantic_index.PARSER_VERSION)
    guarded_read = vault_module.read_guarded_text

    def disappeared(root, target, **kwargs):
        if target == path:
            path.unlink()
        return guarded_read(root, target, **kwargs)

    with monkeypatch.context() as race:
        race.setattr(vault_module, "read_guarded_text", disappeared)
        expected = semantic_index.validate_parent_record(vault, **arguments).code
    assert expected == "missing_parent"
    build_indexes(vault)
    assert migrate_apply(vault) == 0
    with read.request_snapshot(vault):
        assert semantic_index.validate_parent_record(vault, **arguments).code == expected


def test_overview_batches_only_kept_directory_bodies(vault, monkeypatch):  # noqa: F811
    """Structure reports must not retain every body or fetch bodies from pruned subtrees."""
    generated = {
        f"Knowledge Base/Notes/{folder}/Page-{number}.md":
            f"---\ntitle: Signal {number}\n---\n# Signal\nA lantern observation.\n"
        for folder in ("Kept", "Later", "_trash", ".hidden") for number in range(40)
    }
    write_pages(vault, generated)
    build_indexes(vault)
    expected = commands.op_overview(vault, path="Knowledge Base/Notes")
    assert migrate_apply(vault) == 0
    for rel in generated:
        (vault / rel).unlink()
    prefetch = read.StoreSnapshot.prefetch_pages
    batches = []
    peak_bodies = []

    def observed(view, paths):
        paths = tuple(paths)
        batches.append(paths)
        result = prefetch(view, paths)
        peak_bodies.append(sum(page.meta.size for page in view.memo.get("pages", {}).values()
                               if page is not None))
        return result

    monkeypatch.setattr(read.StoreSnapshot, "prefetch_pages", observed)
    with read.request_snapshot(vault):
        assert commands.op_overview(vault, path="Knowledge Base/Notes") == expected
    fetched = {path for batch in batches for path in batch}
    assert {path for path in generated if "/Kept/" in path or "/Later/" in path} <= fetched
    assert not {path for path in generated if "/_trash/" in path or "/.hidden/" in path} & fetched
    assert max(map(len, batches)) <= 32
    assert max(peak_bodies) <= 32 * 512 * 1024


@pytest.mark.parametrize("corpus_first", [False, True])
def test_directory_scans_preserve_metadata_held_by_the_corpus(vault, corpus_first):  # noqa: F811
    """A later directory scan must not make an already loaded corpus page disappear."""
    assert migrate_apply(vault) == 0
    rel = "Knowledge Base/Notes/Alpha.md"
    (vault / rel).unlink()
    with read.request_snapshot(vault), read.snapshot(vault) as view:
        reader = directory.Reader(vault)
        if corpus_first:
            list(view.page_sources())
        reader.entries(vault / "Knowledge Base/Notes")
        list(view.page_sources())
        expected = read.owned_meta(vault, rel)
        assert expected is not None
        reader.entries(vault / "Knowledge Base")
        assert read.owned_meta(vault, rel) == expected


def test_file_page_identity_refuses_paths_outside_the_vault(vault, tmp_path):  # noqa: F811
    """An escaped file identity must never enter a parser or a release decision as an absolute path."""
    outside = tmp_path / "outside.md"
    outside.write_text("# Outside\n", encoding="utf-8")
    with pytest.raises(ValueError, match="outside the vault"):
        find_corpus.page_relative_path(outside, vault)
    linked = vault / "Knowledge Base/Notes/Linked.md"
    linked.symlink_to(outside)
    with pytest.raises(ValueError, match="outside the vault"):
        find_corpus.page_relative_path(linked, vault)
    assert find_corpus.page_relative_path(vault / "Knowledge Base/Notes/Alpha.md", vault) == (
        "Knowledge Base/Notes/Alpha.md"
    )


def test_the_listing_of_repeated_names_decides_its_stored_pages_in_one_read(vault, monkeypatch):  # noqa: F811
    """Fails when the listing asks for a release decision for each page, so that a large vault runs out of time."""
    from test_vault_store_readers import EXTERNAL, restrict_external

    from evermatter import entity_evidence
    from evermatter.governance import egress
    from evermatter.governance.principal import request_scope
    from evermatter.writer_lease import invoke_command

    bodies = ("{} is an organization.", "organization: {}.", "Membership: {}.")
    generated = {
        f"Knowledge Base/Notes/{slug}-{number}.md": (
            f"---\ntype: insight\ntitle: {slug} {number}\nstatus: active\ntags: [{tag}]\n"
            f"sources:\n  - Report {slug} {number}\n---\n# {slug} {number}\n\n{body.format(name)}\n"
        )
        for slug, name, tag in (("cobalt", "Cobalt Works", "open"), ("violet", "Violet Circle", "secret"))
        for number, body in enumerate(bodies)
    }
    restrict_external(vault, 'tags: ["secret"]')
    write_pages(vault, generated)
    build_indexes(vault)
    command = next(item for item in commands.PRODUCT_COMMANDS if item.name == "review_memory")

    def listed(principal=None):
        def ask():
            return invoke_command(command, vault, mode="attention", categories=["entity_recurrence"], limit=20)

        if principal is None:
            answer = ask()
        else:
            with request_scope(principal):
                answer = ask()
        return json.dumps(answer["items"], sort_keys=True, default=str).casefold()

    expected = {"owner": listed(), "external": listed(EXTERNAL)}
    assert "cobalt works" in expected["owner"] and "violet circle" in expected["owner"]
    assert "cobalt works" in expected["external"] and "violet circle" not in expected["external"]
    assert migrate_apply(vault) == 0

    walking, decided = [], []
    walk = entity_evidence._walk

    def watched_walk(*args):
        walking.append(True)
        try:
            return walk(*args)
        finally:
            walking.clear()

    def watched(name):
        decide = getattr(egress, name)

        def ask(root, path, *args, **kwargs):
            if walking and path in generated:
                decided.append((name, path))
            return decide(root, path, *args, **kwargs)

        monkeypatch.setattr(egress, name, ask)

    monkeypatch.setattr(entity_evidence, "_walk", watched_walk)
    watched("_decide_path")
    watched("_container_parents_permit")
    actual = {"owner": listed(), "external": listed(EXTERNAL)}
    assert "cobalt works" in actual["external"] and "violet circle" not in actual["external"]
    assert actual == expected
    assert decided == []


def test_the_listing_of_repeated_names_withholds_a_member_whose_container_changed(vault):  # noqa: F811
    """Fails when the owner's list reads a stored page that its container's changed original withholds from everyone."""
    from test_document_containers import _capture, container_bytes

    from evermatter import document_containers, entity_evidence, find, state_paths
    from evermatter.governance import egress
    from evermatter.governance.principal import effective_principal

    source = _capture(vault, container_bytes([("one.pdf", b"neutral document")]))
    member = source.document_container["payloads"][0] + ".md"
    (vault / member).write_text((vault / member).read_text() + "\nCobalt Works is an organization.\n")
    claim = "Knowledge Base/Notes/claim.md"
    head = "---\ntype: insight\ntitle: {0}\nstatus: active\nsources:\n  - Report {0}\n{1}---\n# {0}\n\n{2}\n"
    write_pages(vault, {
        **{f"Knowledge Base/Notes/cobalt-{number}.md": head.format(f"Cobalt {number}", "", body)
           for number, body in enumerate(
               ("Cobalt Works is an organization.", "organization: Cobalt Works.", "Membership: Cobalt Works."))},
        claim: head.format("Claim", "container_member: {version: 2}\n", "Cobalt Works is an organization."),
        "Knowledge Base/Notes/names-it.md": head.format("Names it", "topic: container_member\n", "Plain text."),
    })
    build_indexes(vault)
    assert migrate_apply(vault) == 0

    def released():
        """The pages the list may read, the pages the content floors permit, and the pages decided by one read."""
        with state_paths.resolution_scope(), read.request_snapshot(vault), read.snapshot(vault) as view:
            assert read.caller_unfiltered(vault)
            admits, who = entity_evidence._release(vault), effective_principal()
            held = view.page_paths()
            return (
                {rel for rel in held if admits(rel)},
                {rel for rel in held if egress.content_permits(vault, rel, who)},
                document_containers.stored_unclaimed_pages(vault),
            )

    def findings():
        find.clear_cache()
        kb = kb_root(vault)
        with read.request_snapshot(vault):
            swept = audit._check_entity_recurrence_from_store(vault, kb)
            whole = audit._entity_recurrence_findings(vault, audit._parse_all(kb, vault))
        assert swept == whole
        return json.dumps([vars(item) for item in swept], default=str)

    listed, permitted, unclaimed = released()
    assert listed == permitted and member in listed and claim not in listed
    assert "Knowledge Base/Notes/cobalt-0.md" in unclaimed and not {member, claim} & unclaimed
    findings()

    (vault / source.path).write_bytes(b"different original")

    listed, permitted, _ = released()
    assert listed == permitted and member not in listed
    after = findings()
    assert "Cobalt Works" in after and member not in after


def test_tag_preview_batches_canonical_metadata_and_bodies(vault, record_property):  # noqa: F811
    """Tag maintenance must not issue one metadata or body query per candidate page."""
    from test_vault_store_readers import EXTERNAL, restrict_external

    from evermatter.governance.principal import request_scope
    from evermatter.writer_lease import invoke_command

    generated = {
        f"Knowledge Base/Notes/Batch Tag-{number}.md":
            f"---\ntitle: Batch Tag {number}\ntags: [{tag}]\n---\n# Tag evidence\n"
        for number, tag in enumerate(["harbors"] * 40 + ["harbor"] * 80)
    }
    generated["Knowledge Base/Notes/Batch Tag-secret.md"] = (
        "---\ntitle: Hidden tag evidence\ntags: [harbors, secret]\n---\n# Private tag evidence\n"
    )
    restrict_external(vault, 'tags: ["secret"]')
    write_pages(vault, generated)
    build_indexes(vault)
    command = next(item for item in commands.PRODUCT_COMMANDS if item.name == "maintain_memory")
    with request_scope(EXTERNAL):
        expected = invoke_command(command, vault, mode="tag-variants")
    assert migrate_apply(vault) == 0
    statements = []
    with request_scope(EXTERNAL), read.request_snapshot(vault), read.snapshot(vault) as view:
        view.connection.set_trace_callback(statements.append)
        try:
            actual = invoke_command(command, vault, mode="tag-variants")
        finally:
            view.connection.set_trace_callback(None)
    assert actual == expected
    page_queries = [
        sql for sql in statements
        if sql.lstrip().upper().startswith("SELECT")
        and "store_pages" in sql.lower() and "batch tag-" in sql.lower()
    ]
    record_property("generated_tagged_pages", len(generated))
    record_property("tag_page_queries", len(page_queries))
    assert len(page_queries) <= 8, page_queries

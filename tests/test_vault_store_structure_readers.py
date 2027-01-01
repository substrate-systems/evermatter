"""Structure scans retain their content and work bounds when projections vanish."""

from __future__ import annotations

import hashlib
import json
import re
import shutil

import pytest
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_root_store import stored_root  # noqa: F401
from test_vault_store_admitted_view import settle
from test_vault_store_graph_readers import record_store_reads
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_read_write import put, stored, writer  # noqa: F401
from test_vault_store_readers import EXTERNAL, restrict_external

from evermatter import access, commands, context_refs, find, overview, semantic_census
from evermatter.collection_store import preview
from evermatter.file_watcher import FileWatcher
from evermatter.governance import artifact_census, egress, trusted_views
from evermatter.governance.principal import library_scope, request_scope
from evermatter.vault_store import derivation, projector, read, write
from evermatter.writer_lease import invoke_command

pytestmark = pytest.mark.timeout(900)


def test_structure_reads_unprojected_subtrees_without_opening_oversized_pages(
    stored, writer, monkeypatch,  # noqa: F811
):
    """An unprojected folder disappears, or overview loads a page above its content cap."""
    folder = "Knowledge Base/Notes/Unprojected"
    small = b"---\ntype: insight\n---\n- [finding] A stored observation.\n"
    large = b"x" * (overview.CONTENT_READ_CAP + 1)
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "test",
        puts=(write.PagePut(f"{folder}/small.md", small), write.PagePut(f"{folder}/large.md", large)),
    ))
    shutil.rmtree(stored / folder, ignore_errors=True)
    statements = []
    with record_store_reads(stored, monkeypatch) as events, read.request_snapshot(stored):
        with read.snapshot(stored) as snapshot:
            snapshot.connection.set_trace_callback(statements.append)
            try:
                report = overview.overview(stored, path=folder)
            finally:
                snapshot.connection.set_trace_callback(None)
    assert report["totals"]["files"] == 2
    assert report["totals"]["bytes"] == len(small) + len(large)
    assert report["skipped"]["oversized_files"] == 1
    body_reads = [sql for sql in statements if "body FROM " in sql and "store_pages" in sql]
    assert body_reads
    assert all(f"{folder}/large.md" not in sql for sql in body_reads)
    assert all(f"{folder}/small.md" in sql or "_Schema/" in sql for sql in body_reads)
    assert events["page_io"] == []
    assert len(events["snapshots"]) == 1


def test_capped_overview_keeps_empty_folders_in_the_owner_count(stored):  # noqa: F811
    """The owner still counts an empty folder in the children below the depth cap."""
    command = next(command for command in commands.COMMANDS if command.name == "overview")
    before = invoke_command(command, stored, max_depth=0)["tree"][0]["children_omitted"]
    (stored / "Empty folder").mkdir()
    after = invoke_command(command, stored, max_depth=0)["tree"][0]["children_omitted"]
    assert after == before + 1


def test_withheld_file_does_not_change_overview_conflicts_or_leaf_refusal(stored, writer):  # noqa: F811
    folder = "Knowledge Base/Notes/Inventory"
    original = f"{folder}/Registry.md"
    copy = f"{folder}/Registry 2.md"
    restrict_external(stored, 'tags: ["secret"]')
    write.commit(writer, put(copy, b"# Registry copy\n"))
    settle(stored, writer)
    command = next(command for command in commands.COMMANDS if command.name == "overview")

    def report():
        return invoke_command(command, stored, path=folder)

    def refusal(path):
        with pytest.raises(ValueError) as error:
            invoke_command(command, stored, path=path)
        return str(error.value)

    with request_scope(EXTERNAL):
        before = report()
        missing = refusal(original)
    write.commit(writer, put(original, b"---\ntags: [secret]\n---\n# Registry\n"))
    settle(stored, writer)

    with request_scope(EXTERNAL):
        assert report() == before
        assert refusal(original) == missing
        assert refusal(copy).startswith("NOT_A_DIR:")
    assert report()["junk"]["sync_conflicts"] == ["Registry 2.md"]
    assert refusal(original).startswith("NOT_A_DIR:")


def test_overview_alias_to_a_withheld_loose_file_reads_as_missing(stored):  # noqa: F811
    folder = stored / "Loose"
    folder.mkdir()
    target = folder / "Private.txt"
    alias = folder / "Shortcut.txt"
    restrict_external(stored, 'paths: ["Loose/Private.txt"]')
    (folder / "Shortcut 2.txt").write_text("A visible file", encoding="utf-8")
    try:
        alias.symlink_to(target.name)
    except OSError:
        pytest.skip("symlinks unavailable")
    command = next(command for command in commands.COMMANDS if command.name == "overview")

    def refusal():
        with pytest.raises(ValueError) as error:
            invoke_command(command, stored, path="Loose/Shortcut.txt")
        return str(error.value)

    with request_scope(EXTERNAL):
        missing = refusal()
        target.write_text("A withheld file", encoding="utf-8")
        assert refusal() == missing
        assert invoke_command(command, stored, path="Loose")["junk"]["sync_conflicts"] == []


def test_withheld_content_does_not_change_skipped_folder_diagnostics(stored, writer):  # noqa: F811
    folder = "Knowledge Base/Notes/Inventory"
    restrict_external(stored, 'tags: ["secret"]')
    write.commit(writer, put(f"{folder}/Open.md", b"# Open\n"))
    settle(stored, writer)
    (stored / folder / "Empty").mkdir(parents=True)
    command = next(command for command in commands.COMMANDS if command.name == "overview")

    def report(include_hidden=False):
        return invoke_command(command, stored, path=folder, include_hidden=include_hidden)

    with request_scope(EXTERNAL):
        before = report()
        included_before = report(include_hidden=True)
    hidden = f"{folder}/Storage/_attachments"
    write.commit(writer, put(f"{hidden}/Withheld.md", b"---\ntags: [secret]\n---\n# Withheld\n"))
    write.commit(writer, put(f"{folder}/Empty/Withheld.md", b"---\ntags: [secret]\n---\n# Withheld\n"))
    settle(stored, writer)
    shutil.rmtree(stored / hidden, ignore_errors=True)

    with request_scope(EXTERNAL):
        assert report() == before
        assert report(include_hidden=True) == included_before
    assert "_attachments" in report()["skipped"]["dirs"]


def test_restricted_overview_reports_managed_root_from_admitted_pages(stored, writer):  # noqa: F811
    restrict_external(stored, 'paths: ["**"]')
    settle(stored, writer)
    command = next(command for command in commands.COMMANDS if command.name == "overview")

    with request_scope(EXTERNAL):
        report = invoke_command(command, stored)
        assert report["totals"]["files"] == 0
        assert report["kb"] == {"present": False}
    assert invoke_command(command, stored)["kb"]["present"] is True

    managed = stored / "Knowledge Base"
    (managed / "_Governance/rules/secret-external.yaml").unlink()
    loose = stored / "Loose"
    loose.mkdir()
    (loose / "Visible.txt").write_text("A visible file", encoding="utf-8")
    with read.snapshot(stored) as snapshot:
        sections = {
            path.removeprefix("Knowledge Base/").split("/", 1)[0]
            for path in snapshot.page_paths() if path.startswith("Knowledge Base/")
        }
    config = access.access_config_path(stored)
    sections.update(entry.name for entry in managed.iterdir())
    sections.add(config.name)
    config.write_text(json.dumps({"excluded": sorted(sections)}), encoding="utf-8")
    settle(stored, writer)

    with request_scope(EXTERNAL):
        assert invoke_command(command, stored)["kb"] == {"present": False}
        assert invoke_command(command, stored, path="Loose")["kb"] == {"present": False}

    extras = managed / "Extras"
    extras.mkdir()
    (extras / "Admitted.txt").write_text("An admitted managed file", encoding="utf-8")
    with request_scope(EXTERNAL):
        assert invoke_command(command, stored)["kb"] == {"present": True, "path": "Knowledge Base", "files": 1}
        assert invoke_command(command, stored, path="Loose")["kb"] == {"present": True, "path": "Knowledge Base"}


def test_scoped_overview_marker_reads_a_withheld_managed_tree_without_a_query_per_folder(stored, writer):  # noqa: F811
    """A small scoped overview must not pay one store read for each folder of a withheld managed tree."""
    folders = [f"Knowledge Base/Withheld/Folder {index}" for index in range(12)]
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "test",
        puts=tuple(write.PagePut(f"{folder}/Page.md", b"# Withheld\n") for folder in folders),
    ))
    restrict_external(stored, 'paths: ["Knowledge Base/**"]')
    settle(stored, writer)
    loose = stored / "Loose"
    loose.mkdir()
    (loose / "Visible.txt").write_text("A visible file", encoding="utf-8")

    statements = []
    with request_scope(EXTERNAL), read.request_snapshot(stored), read.snapshot(stored) as snapshot:
        snapshot.connection.set_trace_callback(statements.append)
        try:
            report = overview.overview(stored, path="Loose")
        finally:
            snapshot.connection.set_trace_callback(None)

    assert report["totals"]["files"] == 1
    assert report["kb"] == {"present": False}
    # Batched reads may name every folder at once; a read for each folder would name them one by one.
    folder_reads = [sql for sql in statements if any(folder in sql for folder in folders)]
    assert len(folder_reads) < len(folders), folder_reads


@pytest.mark.parametrize(
    "folder",
    ["Knowledge Base/Extras", "Knowledge Base/Notes", "Knowledge Base/Notes/Extras"],
    ids=["disk-only", "beside-a-withheld-page", "below-a-withheld-page"],
)
def test_scoped_overview_marker_stops_at_the_first_admitted_loose_file(stored, writer, monkeypatch, folder):  # noqa: F811
    """Loose files are decided one at a time, so the marker must not decide every one of them.

    A loose file beside or below a withheld page counts as one in a disk-only folder does, as the whole-vault walk
    counts it: otherwise the marker would answer differently for a withheld page and a missing one.
    """
    from evermatter import published_admission
    from evermatter.governance import egress

    write.commit(writer, put("Knowledge Base/Notes/Withheld.md", b"# Withheld\n"))
    restrict_external(stored, 'paths: ["Knowledge Base/**"]')
    settle(stored, writer)
    (stored / folder).mkdir(parents=True, exist_ok=True)
    loose = [f"{folder}/File {index:02d}.txt" for index in range(20)]
    for path in loose:
        (stored / path).write_text("A loose file", encoding="utf-8")
    (stored / "Loose").mkdir()
    (stored / "Loose" / "Visible.txt").write_text("A visible file", encoding="utf-8")
    decided = []
    original = egress.release_walk_filter

    def loose_extras_admitted(*arguments, **keywords):
        keep = original(*arguments, **keywords)

        def decide(path, _publish):
            if path in loose:
                decided.append(path)
                return True, False
            return keep is None or keep(path), False

        # A real filter offers a set decision too; deciding a set decides every path in it.
        return published_admission.AdmittedPredicate(published_admission.Admission(
            lambda: None, decide, lambda paths, publish: {path: decide(path, publish) for path in paths},
        ))

    monkeypatch.setattr(egress, "release_walk_filter", loose_extras_admitted)
    with request_scope(EXTERNAL):
        report = overview.overview(stored, path="Loose")

    assert report["kb"] == {"present": True, "path": "Knowledge Base"}
    assert len(decided) == 1, decided


def test_restricted_listings_decide_stored_pages_from_the_released_view(stored, writer, monkeypatch):  # noqa: F811
    """Overview and the directory listing serve a restricted caller page names and counts. Filtered page by page,
    each withheld stored page costs a release decision; read from the caller's released pages, none does. The
    answer, a folder of withheld pages that reads as missing included, stays the per-path filter's."""
    from evermatter import published_admission
    from evermatter.governance import egress

    seen = "Knowledge Base/Notes/Seen.md"
    hidden = tuple(f"Knowledge Base/Notes/Hidden {number}.md" for number in range(3))
    sealed = "Knowledge Base/Sealed/Hidden.md"
    secret = b"---\ntags: [secret]\n---\n# Hidden\n"
    restrict_external(stored, 'tags: ["secret"]')
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "test",
        puts=(write.PagePut(seen, b"# Seen\n"), *(write.PagePut(path, secret) for path in (*hidden, sealed))),
    ))
    settle(stored, writer)
    decided: list[str] = []
    release_filter = egress.release_walk_filter

    def recording(*arguments, **keywords):
        keep = release_filter(*arguments, **keywords)
        if not isinstance(keep, egress.CallerRelease):
            return keep
        inner = keep.admission

        def decide(path, publish):
            decided.append(path)
            return inner.decide(path, publish)

        admission = published_admission.Admission(
            inner.identity, decide, lambda paths, publish: {path: decide(path, publish) for path in paths},
        )
        return egress.CallerRelease(admission, keep.principal, keep.purpose)

    monkeypatch.setattr(egress, "release_walk_filter", recording)
    commands_by_name = {command.name: command for command in commands.COMMANDS}

    def answers():
        def refusal(name, path):
            with pytest.raises(ValueError) as error:
                invoke_command(commands_by_name[name], stored, path=path)
            return str(error.value)

        with request_scope(EXTERNAL):
            return (
                invoke_command(commands_by_name["overview"], stored, path="Knowledge Base"),
                invoke_command(commands_by_name["list_directory"], stored, path="Knowledge Base/Notes"),
                invoke_command(commands_by_name["list_directory"], stored, path="Knowledge Base"),
                refusal("overview", "Knowledge Base/Sealed"),
                refusal("list_directory", "Knowledge Base/Sealed"),
            )

    released = answers()
    listed = {entry["path"] for entry in released[1]["entries"]}
    assert seen in listed and not set(hidden) & listed
    assert released[3].startswith("NOT_FOUND:") and released[4].startswith("NOT_FOUND:")
    assert not {*hidden, sealed} & set(decided)
    monkeypatch.setattr(egress, "request_caller_cut", lambda *_arguments: None)
    assert answers() == released


def test_restricted_overview_respects_a_skipped_managed_root(stored, writer, monkeypatch):  # noqa: F811
    monkeypatch.setenv("EVERMATTER_KB_DIRNAME", "_attachments")
    write.commit(writer, put("_attachments/Notes/Visible.md", b"# Visible\n"))
    settle(stored, writer)
    command = next(command for command in commands.COMMANDS if command.name == "overview")

    with request_scope(EXTERNAL):
        assert invoke_command(command, stored)["kb"] == {"present": False}
        # A scope inside the skipped root answers as the whole-vault walk does.
        assert invoke_command(command, stored, path="_attachments/Notes")["kb"] == {"present": False}
        assert invoke_command(command, stored, include_hidden=True)["kb"] == {
            "present": True, "path": "_attachments", "files": 1,
        }


def test_overview_marker_includes_a_visible_page_waiting_for_derivation(stored, writer, monkeypatch):  # noqa: F811
    monkeypatch.setenv("EVERMATTER_KB_DIRNAME", "Library")
    path = "Library/Notes/Visible.md"
    loose = stored / "Loose"
    loose.mkdir()
    (loose / "Visible.txt").write_text("A visible file", encoding="utf-8")
    with monkeypatch.context() as patch:
        patch.setattr(derivation, "drain", lambda *_arguments, **_keywords: None)
        write.commit(writer, put(path, b"# Visible\n"))
    command = next(command for command in commands.COMMANDS if command.name == "overview")

    with request_scope(EXTERNAL), read.request_snapshot(stored), read.snapshot(stored) as snapshot:
        assert snapshot.connection.execute(
            "SELECT 1 FROM store_derivation_queue WHERE path = ?", (path,),
        ).fetchone() is not None
        root = invoke_command(command, stored)
        scoped = invoke_command(command, stored, path="Loose")

    assert root["kb"] == {"present": True, "path": "Library", "files": 1}
    assert scoped["kb"] == {"present": True, "path": "Library"}


def test_semantic_census_batches_pages_and_keeps_file_and_byte_limits(
    stored, writer, monkeypatch, record_property,  # noqa: F811
):
    """A bounded census reads the whole corpus, issues one query per page, or ignores its byte cap."""
    folder = "Knowledge Base/Notes/Census"
    body = b"- [finding] The lantern burns oil.\n"
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "test",
        puts=tuple(write.PagePut(f"{folder}/{index:03}.md", body) for index in range(40)),
    ))
    shutil.rmtree(stored / folder, ignore_errors=True)
    statements = []
    with record_store_reads(stored, monkeypatch) as events, read.request_snapshot(stored):
        with read.snapshot(stored) as snapshot:
            page_sources = tuple(
                trusted_views.source(snapshot.connection, name) for name in ("store_pages", "store_pages_meta")
            )
            snapshot.connection.set_trace_callback(statements.append)
            try:
                report = semantic_census.scan(stored, path=folder, max_files=16, max_bytes=len(body) * 16)
            finally:
                snapshot.connection.set_trace_callback(None)
    assert report["coverage"]["markdown_files_scanned"] == 16
    assert report["coverage"]["bytes_scanned"] == len(body) * 16
    assert report["coverage"]["truncated"] is True
    page_reads = [sql for sql in statements if any(source in sql for source in page_sources)]
    record_property("page_reads", len(page_reads))
    assert 0 < len(page_reads) <= 12, page_reads
    assert events["page_io"] == []
    assert len(events["snapshots"]) == 1
    with read.request_snapshot(stored):
        too_small = semantic_census.scan(stored, path=folder, max_files=16, max_bytes=len(body) - 1)
    assert too_small["coverage"]["markdown_files_scanned"] == 0
    assert too_small["coverage"]["bytes_scanned"] == 0
    with read.request_snapshot(stored):
        entry_limited = semantic_census.scan(stored, path=folder, max_files=1)
    assert entry_limited["coverage"]["directory_entry_budget_exhausted"] is True
    assert entry_limited["coverage"]["directory_entries_enumerated"] <= entry_limited["limits"]["max_directory_entries"]


def test_virtual_directory_does_not_follow_a_projection_symlink(stored, writer, tmp_path):  # noqa: F811
    """A damaged directory projection imports unrelated files from a symlink's target."""
    folder = "Knowledge Base/Notes/Virtual"
    body = b"- [finding] A canonical observation.\n"
    write.commit(writer, put(f"{folder}/page.md", body))
    shutil.rmtree(stored / folder, ignore_errors=True)
    outside = tmp_path / "unrelated"
    outside.mkdir()
    (outside / "unrelated.bin").write_bytes(b"unrelated content")
    (stored / folder).symlink_to(outside, target_is_directory=True)
    with read.request_snapshot(stored):
        report = overview.overview(stored, path=folder)
    assert report["totals"]["files"] == 1
    assert report["totals"]["bytes"] == len(body)
    shutil.rmtree(stored / "Knowledge Base")
    with read.request_snapshot(stored):
        assert overview.overview(stored, path=folder)["kb"]["present"] is True
        assert semantic_census.scan(stored, path=folder)["governance"]["kb_present"] is True


def test_bounded_viewer_keeps_stored_edges_and_reports_oversized_sources(
    stored, writer, monkeypatch,  # noqa: F811
):
    """Missing projection signatures erase every edge, or stored sizes bypass the source cap."""
    folder = "Knowledge Base/Notes/Viewer"
    source, target, large = (f"{folder}/{name}.md" for name in ("source", "target", "large"))
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "test",
        puts=(
            write.PagePut(source, f"---\ntype: insight\n---\n## Relations\n\n- supports [[{target[:-3]}]]\n".encode()),
            write.PagePut(target, b"---\ntype: insight\n---\nA target.\n"),
            write.PagePut(large, b"x" * (65 * 1024)),
        ),
    ))
    shutil.rmtree(stored / folder, ignore_errors=True)
    with read.request_snapshot(stored):
        find.recall_resolver_snapshot(stored)
    command = next(command for command in commands.COMMANDS if command.name == "viewer_map")
    with record_store_reads(stored, monkeypatch) as events:
        result = invoke_command(command, stored)
    assert any(edge["src_key"] == f"file:{source}" and edge["dst_key"] == f"file:{target}"
               for edge in result["edges"]), result
    assert any(item["reason"] == "source_work_limit" for item in result["truncation"])
    assert all(item["reason"] != "live_signature_unavailable" for item in result["truncation"])
    with read.snapshot(stored) as snapshot:
        assert result["snapshot"]["generation"] == str(snapshot.revision)
    assert events["page_io"] == []
    assert events["sidecars"] == []
    assert events["machinery"] == []
    assert len(events["snapshots"]) == 1


def test_undecodable_census_pages_do_not_trigger_a_query_per_later_page(
    stored, writer, record_property,  # noqa: F811
):
    """Invalid UTF-8 consumes no file slot, leaving later pages outside the first bounded batch."""
    folder = "Knowledge Base/Notes/Unreadable"
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "test",
        puts=tuple(write.PagePut(f"{folder}/{index:03}.md", b"\xff") for index in range(16)) + (
            write.PagePut(f"{folder}/valid.md", b"- [finding] A readable observation.\n"),
        ),
    ))
    statements = []
    with read.request_snapshot(stored), read.snapshot(stored) as snapshot:
        pages = trusted_views.source(snapshot.connection, "store_pages")
        snapshot.connection.set_trace_callback(statements.append)
        try:
            report = semantic_census.scan(stored, path=folder, max_files=1)
        finally:
            snapshot.connection.set_trace_callback(None)
    assert report["coverage"]["unreadable_files"] == 16
    assert report["coverage"]["markdown_files_scanned"] == 1
    page_reads = [sql for sql in statements if "body FROM " in sql and pages in sql]
    record_property("body_reads", len(page_reads))
    assert 0 < len(page_reads) <= 10, page_reads


def test_restricted_reader_reads_the_generated_listings_without_withheld_pages(stored, writer):  # noqa: F811
    """`log.md`, the top index and the Sources index name every page and count every folder. A restricted reader who
    may read them reads each without the entries that name a withheld page and with counts of its released pages
    only, under a hash of that text, so it cannot write the owner's text back over the stored listing."""
    import hashlib

    kb = "Knowledge Base"
    secret = b"---\ntags: [secret]\n---\n# Withheld\n"
    restrict_external(stored, 'tags: ["secret"]')
    listings = {
        f"{kb}/index.md": (
            "# Index\n\n## Counts\n\n- Sources: 3 (papers: 2, sealed: 1)\n\n## Recent activity\n\n"
            # The format that `add` writes: the page's path as inline code and its title in quotes.
            '- 2026-01-02 — `Sources/Papers/Withheld study` (source, papers, mobile capture via exomem) — "Withheld study"\n'
            '- 2026-01-01 — `Sources/Papers/Open study` (source, papers, mobile capture via exomem) — "Open study"\n'
        ),
        f"{kb}/Sources/index.md": (
            "# Sources\n\n## By type\n\n"
            "- Papers — academic papers (2)\n"
            "- Sealed — captured material (1)\n\n"
            "## Recent captures\n\n"
            f"- 2026-01-03 — [[{kb}/Sources/Sealed/Only study]]\n"
            f"- 2026-01-02 — [[{kb}/Sources/Papers/Withheld study]]\n"
            f"- 2026-01-01 — [[{kb}/Sources/Papers/Open study]]\n"
        ),
        f"{kb}/log.md": (
            "# Log\n\n---\n\n"
            "## [2026-01-03] edit | Notes/Reading list\n\n> Linked `Sources/Papers/Withheld study`.\n\n"
            "## [2026-01-02] add | Sources/Papers/Withheld study\n\n> Captured a study.\n\n"
            f"## [2026-01-01] add | ./{kb}/Sources/Papers/Open study\n\n> Linked `Sources/Papers/Open study`.\n"
        ),
    }
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "test",
        puts=(
            write.PagePut(f"{kb}/Sources/Papers/Open study.md", b"# Open study\n"),
            write.PagePut(f"{kb}/Sources/Papers/Withheld study.md", secret),
            write.PagePut(f"{kb}/Sources/Sealed/Only study.md", secret),
            write.PagePut(f"{kb}/Notes/Reading list.md", b"# Reading list\n"),
            *(write.PagePut(path, text.encode()) for path, text in listings.items()),
        ),
    ))
    settle(stored, writer)
    read_memory = next(command for command in commands.product_commands_for("mcp") if command.name == "read_memory")

    def read_as(path):
        return invoke_command(read_memory, stored, path=path, include_raw=True)

    owner = {path: read_as(path) for path in listings}
    with request_scope(EXTERNAL):
        external = {path: read_as(path) for path in listings}

    for path in listings:
        assert "Withheld study" in owner[path]["content"]
        released = external[path]
        assert released["content_hash"] == hashlib.sha256(released["content"].encode()).hexdigest()
        assert released["content_hash"] != owner[path]["content_hash"]
        for name in ("Withheld study", "Sealed", "Only study"):
            assert name not in released["content"]
        assert "Open study" in released["content"]
    assert "- Sources: 1 (papers: 1)" in external[f"{kb}/index.md"]["content"]
    assert "- Papers — academic papers (1)" in external[f"{kb}/Sources/index.md"]["content"]
    assert "Reading list" not in external[f"{kb}/log.md"]["content"]

    # A restricted writer's audit entry, such as a confined Records writer's, goes onto the stored log, not the
    # text that writer reads.
    from evermatter import vault as vault_module

    with request_scope(EXTERNAL):
        plan = vault_module.plan_log_writes(
            stored, date_iso="2026-01-04", op="record_memory", rel_path_no_ext="Records/Reading",
            body="Recorded a reading.", operation_token="records:reading:one", machine_generated=True, required=True,
        )
    (planned,) = (write for write in plan.writes if write.path == stored / kb / "log.md")
    assert "Recorded a reading." in planned.content
    assert owner[f"{kb}/log.md"]["content"].split("---\n", 1)[1] in planned.content


def test_a_restricted_reader_reads_the_entities_listing_without_a_withheld_entity(stored, writer):  # noqa: F811
    """The Entities index lists entity pages, which often name people: a restricted reader reads it without the entry
    of an entity it may not read, and its type row counts the entities it may read only."""
    kb = "Knowledge Base"
    restrict_external(stored, 'tags: ["secret"]')
    person = "---\ntype: entity\nentity_type: person\nstatus: active\n{extra}---\n# {name}\n"
    listing = (
        "# Entities\n\n"
        f"- [[{kb}/Entities/People/|People]] (2)\n\n"
        "## Recent\n\n"
        f"- [[{kb}/Entities/People/Hidden Person]]\n"
        f"- [[{kb}/Entities/People/Open Person]]\n"
    )
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "test",
        puts=(
            write.PagePut(f"{kb}/Entities/People/Open Person.md", person.format(extra="", name="Open Person").encode()),
            write.PagePut(f"{kb}/Entities/People/Hidden Person.md",
                          person.format(extra="tags: [secret]\n", name="Hidden Person").encode()),
            write.PagePut(f"{kb}/Entities/index.md", listing.encode()),
        ),
    ))
    settle(stored, writer)
    read_memory = next(command for command in commands.product_commands_for("mcp") if command.name == "read_memory")

    owner = invoke_command(read_memory, stored, path=f"{kb}/Entities/index.md", include_raw=True)
    with request_scope(EXTERNAL):
        external = invoke_command(read_memory, stored, path=f"{kb}/Entities/index.md", include_raw=True)

    assert "Hidden Person" in owner["content"]
    assert "Hidden Person" not in external["content"]
    assert "Open Person" in external["content"]
    assert "- People (1)\n" in external["content"]


def test_a_restricted_listing_shows_no_count_or_old_name_of_a_withheld_page(stored, writer):  # noqa: F811
    """A type whose pages are all withheld has no released count, so the count rewriters left the owner's count in
    its row. A page that moved keeps its old name in the listings, and with no page under that name the gate had
    nothing to withhold."""
    kb = "Knowledge Base"
    secret = b"---\ntags: [secret]\n---\n# Withheld\n"
    restrict_external(stored, 'tags: ["secret"]')
    listings = {
        f"{kb}/index.md": (
            "# Index\n\n## Counts\n\n- Notes (research): 2\n- Notes: 2\n\n## Recent activity\n\n"
            # The format that `note` writes, for a page that has since moved away.
            '- 2026-01-02 — `Notes/Research/Old plan` (research, mobile via exomem) — "Old plan"\n'
            f"- 2026-01-01 — Added [[{kb}/Sources/Papers/Open study]]\n"
        ),
        f"{kb}/Notes/index.md": (
            "# Notes\n\n## By type\n\n### Research — project-scoped synthesis (2)\n\n"
            "### Retired folder — no longer registered (3)\n"
        ),
        f"{kb}/log.md": (
            "# Log\n\n---\n\n"
            "## [2026-01-02] add | Notes/Research/Old plan\n\n> Captured a plan.\n\n"
            "## [2026-01-01] add | Sources/Papers/Open study\n\n> Captured a study.\n"
        ),
    }
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "test",
        puts=(
            write.PagePut(f"{kb}/Sources/Papers/Open study.md", b"# Open study\n"),
            write.PagePut(f"{kb}/Notes/Research/Plan.md", secret),
            write.PagePut(f"{kb}/Notes/Research/Review.md", secret),
            *(write.PagePut(path, text.encode()) for path, text in listings.items()),
        ),
    ))
    settle(stored, writer)
    read_memory = next(command for command in commands.product_commands_for("mcp") if command.name == "read_memory")
    with request_scope(EXTERNAL):
        external = {path: invoke_command(read_memory, stored, path=path)["body"] for path in listings}
    owner = invoke_command(read_memory, stored, path=f"{kb}/Notes/index.md")

    # The restricted index is built from the scaffold and the released counts, so the owner's per-type row and the
    # heading of an unregistered folder are not in it, and the registered type's heading counts released pages only.
    assert "- Notes (research)" not in external[f"{kb}/index.md"]
    assert "- Notes: 0" in external[f"{kb}/index.md"]
    # The owner withholds nothing, so the owner reads the stored listing, its stored counts included.
    assert "### Retired folder — no longer registered (3)" in owner["body"]
    assert re.search(r"^### Research\b[^\n]* \(0\)$", external[f"{kb}/Notes/index.md"], re.MULTILINE)
    assert "Retired folder" not in external[f"{kb}/Notes/index.md"]
    for body in external.values():
        assert "Old plan" not in body
    assert "Open study" in external[f"{kb}/index.md"] and "Open study" in external[f"{kb}/log.md"]


def test_a_restricted_listing_names_no_imported_folder_that_holds_only_withheld_pages(stored, writer):  # noqa: F811
    """`adopt` wrote an imported folder into Recent activity as plain text, which named nothing the filter decided,
    so a restricted caller read the name of a folder that overview hides, with a count of its withheld pages."""
    kb = "Knowledge Base"
    secret = b"---\ntags: [secret]\n---\n# Withheld\n"
    restrict_external(stored, 'tags: ["secret"]')
    index = (
        "# Index\n\n## Recent activity\n\n"
        # The format that `adopt` writes now, for a folder of withheld pages and for one of released pages.
        "- 2026-01-03 — `Sources/Sealed/` (imported sources) - copied 2 selected file(s) with original path/hash provenance\n"
        "- 2026-01-02 — `Sources/Papers/` (imported sources) - copied 1 selected file(s) with original path/hash provenance\n"
        # The format that `adopt` wrote before, which names no folder that the filter can decide.
        "- 2026-01-01 — Sources/Archive/ (imported sources) - copied 4 selected file(s)\n"
    )
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "test",
        puts=(
            write.PagePut(f"{kb}/Sources/Papers/Open study.md", b"# Open study\n"),
            write.PagePut(f"{kb}/Sources/Sealed/First.md", secret),
            write.PagePut(f"{kb}/Sources/Sealed/Second.md", secret),
            write.PagePut(f"{kb}/Sources/Archive/Third.md", secret),
            write.PagePut(f"{kb}/index.md", index.encode()),
        ),
    ))
    settle(stored, writer)
    read_memory = next(command for command in commands.product_commands_for("mcp") if command.name == "read_memory")
    with request_scope(EXTERNAL):
        external = invoke_command(read_memory, stored, path=f"{kb}/index.md")["body"]
    owner = invoke_command(read_memory, stored, path=f"{kb}/index.md")["body"]

    assert "Sealed" not in external and "Archive" not in external
    # An entry that names a folder carries the owner's count of its copied files, withheld ones included.
    assert "copied" not in external
    assert "Sources/Sealed/" in owner and "Sources/Archive/" in owner


def test_a_restricted_listing_omits_a_plain_notes_row_of_a_folder_that_holds_only_withheld_pages(stored, writer):  # noqa: F811
    """The refresh writes a Notes folder row as plain text, which links no folder for the page filter to decide, so a
    restricted caller read the name and description of a folder whose pages are all withheld."""
    kb = "Knowledge Base"
    secret = b"---\ntags: [secret]\n---\n# Withheld\n"
    restrict_external(stored, 'tags: ["secret"]')
    index = (
        "# Notes\n\n## By type\n\n### Research (2)\n\n"
        "- Acme Merger (1) — merger planning\n"
        "- Open Project (1) — public work\n"
    )
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "test",
        puts=(
            write.PagePut(f"{kb}/Notes/Research/Acme Merger/Plan.md", secret),
            write.PagePut(f"{kb}/Notes/Research/Open Project/Plan.md", b"# Open plan\n"),
            write.PagePut(f"{kb}/Notes/index.md", index.encode()),
        ),
    ))
    settle(stored, writer)
    read_memory = next(command for command in commands.product_commands_for("mcp") if command.name == "read_memory")
    owner = invoke_command(read_memory, stored, path=f"{kb}/Notes/index.md")["body"]
    with request_scope(EXTERNAL):
        external = invoke_command(read_memory, stored, path=f"{kb}/Notes/index.md")["body"]

    assert "- Acme Merger (1) — merger planning" in owner
    assert "Acme Merger" not in external and "merger planning" not in external
    assert "- Open Project (1)" in external


def test_a_restricted_listing_omits_a_plain_notes_row_that_no_released_page_backs(stored, writer):  # noqa: F811
    """A row of a renamed folder, a row typed in another case and a row under a heading that names no home match no
    counted folder, so the count rewriters left them with the stored name and description."""
    kb = "Knowledge Base"
    secret = b"---\ntags: [secret]\n---\n# Withheld\n"
    restrict_external(stored, 'tags: ["secret"]')
    index = (
        "# Notes\n\n## By type\n\n### Research (3)\n\n"
        "- Old Name (1) — former merger planning\n"
        "- acme merger (1) — typed by hand\n"
        "- Spaced Folder (1)  — two spaces before the description\n"
        "* Star Folder (1) — star bullet\n"
        # A bullet whose content CommonMark reads as code is still a list item.
        "-\t\tTab Tab Folder (1) — double tab\n"
        "*     Star Five Folder (1) — five spaces\n"
        "-\t[[Knowledge Base/Notes/Research/Acme Merger/|Acme Merger]] (1) — tab linked\n"
        # Obsidian nests a list item under its parent with a tab, which a parser reading one line takes for code.
        "\t- [[Knowledge Base/Notes/Research/Acme Merger/|Acme Merger]] TABNESTED\n"
        "    - `Notes/Research/Acme Merger/Plan` FOURSPACENESTED\n"
        "- Open Project (1) — public work\n\n"
        "### Unlisted (1)\n\n"
        "- Loose Folder (1) — outside any home\n"
    )
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "test",
        puts=(
            write.PagePut(f"{kb}/Notes/Research/Acme Merger/Plan.md", secret),
            write.PagePut(f"{kb}/Notes/Research/Project Falcon/Plan.md", secret),
            write.PagePut(f"{kb}/Notes/Research/Open Project/Plan.md", b"# Open plan\n"),
            write.PagePut(f"{kb}/Notes/index.md", index.encode()),
        ),
    ))
    settle(stored, writer)
    read_memory = next(command for command in commands.product_commands_for("mcp") if command.name == "read_memory")
    owner = invoke_command(read_memory, stored, path=f"{kb}/Notes/index.md")["body"]
    with request_scope(EXTERNAL):
        external = invoke_command(read_memory, stored, path=f"{kb}/Notes/index.md")["body"]

    assert "former merger planning" in owner and "outside any home" in owner
    for withheld in (
        "Old Name", "former merger planning", "acme merger", "typed by hand", "Loose Folder", "Spaced Folder",
        "Star Folder", "tab linked", "TABNESTED", "FOURSPACENESTED", "Tab Tab Folder", "Star Five Folder",
    ):
        assert withheld not in external
    assert "- Open Project (1)" in external


def test_a_restricted_listing_omits_a_plain_entity_type_row_whose_entities_are_all_withheld(stored, writer):  # noqa: F811
    """A plain type row links no folder for the page filter to decide, so a restricted caller read the row of a type
    whose entities it may not read, with a count of 0."""
    kb = "Knowledge Base"
    restrict_external(stored, 'tags: ["secret"]')
    entity = "---\ntype: entity\nentity_type: {kind}\nstatus: active\n{extra}---\n# {name}\n"
    # `Clients` names no active type (the registry dropped it) and sits outside `By type`.
    index = (
        "# Entities\n\n- Clients (4) — key accounts\n\n## By type\n\n- People (1)\n- Organizations (1)\n\n"
        "## Recent\n\n\t- [[Knowledge Base/Entities/People/Hidden Person|Hidden Person]] TABENTITY\n"
    )
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "test",
        puts=(
            write.PagePut(f"{kb}/Entities/People/Hidden Person.md",
                          entity.format(kind="person", extra="tags: [secret]\n", name="Hidden Person").encode()),
            write.PagePut(f"{kb}/Entities/Organizations/Open Org.md",
                          entity.format(kind="organization", extra="", name="Open Org").encode()),
            write.PagePut(f"{kb}/Entities/index.md", index.encode()),
        ),
    ))
    settle(stored, writer)
    read_memory = next(command for command in commands.product_commands_for("mcp") if command.name == "read_memory")
    owner = invoke_command(read_memory, stored, path=f"{kb}/Entities/index.md")["body"]
    with request_scope(EXTERNAL):
        external = invoke_command(read_memory, stored, path=f"{kb}/Entities/index.md")["body"]

    assert "- People (1)" in owner and "- Clients (4)" in owner
    assert "People" not in external and "Clients" not in external and "TABENTITY" not in external
    assert "- Organizations (1)" in external


def test_a_restricted_listing_carries_no_hand_written_text_of_the_stored_page(stored, writer):  # noqa: F811
    """Each Markdown construct that a line filter misread let owner text through: prose that looks like a row, a fence,
    a comment, a blockquote, a continuation line, a deep heading, an unregistered heading, a row whose name holds a
    count, a lower-case `By type`, a home-key count row, and text beside a released name in a recent item (an alias,
    a Markdown link, HTML, a trailing note), in log.md and in frontmatter. A restricted reader's listing is built from
    the scaffold, the released counts and the released names, so none of them reaches it; the released names do."""
    kb = "Knowledge Base"
    secret = b"---\ntags: [secret]\n---\n# Withheld\n"
    restrict_external(stored, 'tags: ["secret"]')
    hostile = (
        "LEAKPROSE intro about the withheld merger\n\n"
        "```\n- People (7) — LEAKFENCE\n```\n\n"
        "<!--\n- People (7) — LEAKCOMMENT\n-->\n\n"
        "> - People (7) — LEAKQUOTE\n\n"
        "#### LEAKDEEP (4)\n\n"
        "### LEAKHEADING — unregistered (2)\n\n"
        "- LEAKNAME (3) — tricky (5) — row\n"
        f"- [[{kb}/Sources/Papers/Open study]] opens an item\n  LEAKCONTINUATION carried on\n\n"
    )
    listings = {
        f"{kb}/index.md": (
            "---\nsummary: LEAKFM about Withheld study\n---\n"
            f"# Index\n\n{hostile}## Counts\n\n- Notes (home:LEAKHOME): 3\n- Notes: 3\n\n## Recent activity\n\n"
            '- 2026-01-01 — `Sources/Papers/Open study` (source, papers) — "Open study" LEAKTRAIL Withheld study\n'
            f"- [[{kb}/Sources/Papers/Open study|LEAKALIAS Withheld study]]\n"
            f"- [[{kb}/Sources/Papers/Open study]] [LEAKMD](Sources/Papers/Withheld%20study.md)\n"
            f"- [[{kb}/Sources/Papers/Open study]] <span>LEAKHTML</span>\n"
            # Resolution reads a name only up to `#`, so the text after it decides nothing.
            "- 2026-01-02 — `Sources/Papers/Open study#LEAKHASH see Withheld study`\n"
        ),
        f"{kb}/log.md": (
            "# Log LEAKLOGHEAD\n\nLEAKLOGPRE the merger plan\n\n---\n\nLEAKLOGBEFORE\n\n"
            "## Notes about the merger LEAKLOGSECTION\n\nmore\n\n"
            "## [2026-01-02] leakop | Sources/Papers/Open study#LEAKLOGHASH Withheld study\n\n"
            "## [2026-01-01] add | Sources/Papers/Open study\n\n> LEAKLOGBODY see Withheld study\n"
        ),
        f"{kb}/Sources/index.md": (
            f"# Sources\n\n## by type\n\n- Papers — LEAKCASE (2)\n\n{hostile}## Recent captures\n\n"
            f"- 2026-01-01 — [[{kb}/Sources/Papers/Open study]]\n"
        ),
        f"{kb}/Entities/index.md": f"# Entities\n\n{hostile}## By type\n\n- People (7) — LEAKROW\n",
        f"{kb}/Notes/index.md": f"# Notes\n\n## By type\n\n{hostile}### Research (1)\n\n- Open Project (1) — LEAKDESC\n",
    }
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "test",
        puts=(
            write.PagePut(f"{kb}/Sources/Papers/Open study.md", b"# Open study\n"),
            write.PagePut(f"{kb}/Sources/Papers/Withheld study.md", secret),
            write.PagePut(f"{kb}/Notes/Research/Open Project/Plan.md", b"# Open plan\n"),
            *(write.PagePut(path, text.encode()) for path, text in listings.items()),
        ),
    ))
    settle(stored, writer)
    read_memory = next(command for command in commands.product_commands_for("mcp") if command.name == "read_memory")
    owner = {path: invoke_command(read_memory, stored, path=path)["body"] for path in listings}
    with request_scope(EXTERNAL):
        external = {path: invoke_command(read_memory, stored, path=path)["body"] for path in listings}

    with request_scope(EXTERNAL):
        raw = invoke_command(read_memory, stored, path=f"{kb}/index.md", include_raw=True)
    for path, body in external.items():
        assert "LEAK" in owner[path]
        assert "LEAK" not in body, (path, body)
    assert "LEAK" not in raw["content"] and "LEAK" not in str(raw.get("frontmatter")), raw
    assert "Open study" in external[f"{kb}/index.md"] and "Open study" in external[f"{kb}/Sources/index.md"]
    assert "## [2026-01-01] Sources/Papers/Open study\n" in external[f"{kb}/log.md"]
    assert "leakop" not in external[f"{kb}/log.md"]
    assert "- Papers — academic papers (1)" in external[f"{kb}/Sources/index.md"]
    assert "- Open Project (1)" in external[f"{kb}/Notes/index.md"]


def test_a_restricted_caller_reads_a_root_vault_listings_without_withheld_pages(stored_root):  # noqa: F811
    """A root vault keeps its generated listings at the vault root. The filter named them under the wrapper folder of a
    nested vault, matched none of them and served each whole, withheld page names included."""
    secret = b"---\ntags: [secret]\n---\n# Withheld\n"
    restrict_external(stored_root, 'tags: ["secret"]')
    listings = {
        "index.md": (
            "# Index\n\nOWNERPROSE kept for the owner\n\n## Recent activity\n\n"
            '- 2026-01-02 — `Sources/Sealed/Withheld study` (article) — "Withheld study"\n'
            '- 2026-01-01 — `Sources/Papers/Open study` (article) — "Open study"\n'
        ),
        "log.md": (
            "# Log\n\n---\n\n"
            "## [2026-01-02] add | Sources/Sealed/Withheld study\n\n> Captured a study.\n\n"
            "## [2026-01-01] add | Sources/Papers/Open study\n\n> Captured a study.\n"
        ),
    }
    # `init` creates every area folder, so a real vault holds empty counted folders until a page lands in each.
    (stored_root / "Sources" / "Empty").mkdir(parents=True)
    bound = preview._BOUND.get()[1]
    write.commit(bound, write.StoreChange(
        write.Origin.GOVERNED, "test",
        puts=(
            write.PagePut("Sources/Papers/Open study.md", b"# Open study\n"),
            write.PagePut("Sources/Sealed/Withheld study.md", secret),
            *(write.PagePut(path, text.encode()) for path, text in listings.items()),
        ),
    ))
    settle(stored_root, bound)
    read_memory = next(command for command in commands.product_commands_for("mcp") if command.name == "read_memory")
    with request_scope(EXTERNAL):
        external = {path: invoke_command(read_memory, stored_root, path=path)["body"] for path in listings}
    with library_scope():
        owner = {path: invoke_command(read_memory, stored_root, path=path)["body"] for path in listings}

    for path in listings:
        assert "Withheld study" not in external[path], path
        assert "Open study" in external[path], path
        assert "Withheld study" in owner[path], path
    # The writer is bound here as the service binds it, which gives the owner a release filter too. The owner's cut
    # withholds nothing, so the owner reads the stored text, prose included, and not the restricted build.
    assert "OWNERPROSE" in owner["index.md"] and "OWNERPROSE" not in external["index.md"]
    assert "Captured a study." in owner["log.md"] and "Captured a study." not in external["log.md"]


def test_a_restricted_root_vault_listing_does_not_shorten_a_link_around_a_withheld_namesake(stored_root):  # noqa: F811
    """A root vault writes a link as the shortest text that no other file shares. A restricted listing that shortened
    its links counted withheld files too, so `[[Papers/Open study]]` in place of `[[Open study]]` told the reader that
    a withheld page has the same name."""
    secret = b"---\ntags: [secret]\n---\n# Withheld\n"
    restrict_external(stored_root, 'tags: ["secret"]')
    index = "# Index\n\n## Recent activity\n\n- 2026-01-01 — [[Sources/Papers/Open study]]\n"
    bound = preview._BOUND.get()[1]
    write.commit(bound, write.StoreChange(
        write.Origin.GOVERNED, "test",
        puts=(
            write.PagePut("Sources/Papers/Open study.md", b"# Open study\n"),
            write.PagePut("Sources/Sealed/Open study.md", secret),
            write.PagePut("index.md", index.encode()),
        ),
    ))
    settle(stored_root, bound)
    read_memory = next(command for command in commands.product_commands_for("mcp") if command.name == "read_memory")
    with request_scope(EXTERNAL):
        external = invoke_command(read_memory, stored_root, path="index.md")["body"]

    assert "- 2026-01-01 — [[Sources/Papers/Open study]]\n" in external
    assert "sealed" not in external.casefold()


def test_a_restricted_listing_keeps_a_released_item_linked_by_a_partial_path(stored_root, monkeypatch):  # noqa: F811
    """The listing looked an item's name up by full path or bare name only, so it dropped an item that a `root`
    vault's writer had linked by the end of its path, although the reader may read the page."""
    restrict_external(stored_root, 'tags: ["secret"]')
    pdf = stored_root / "Sources/Papers/Brief.pdf"
    pdf.parent.mkdir(parents=True, exist_ok=True)
    binary = b"Another artifact with the same stem."
    pdf.write_bytes(binary)
    index = (
        "# Index\n\n## Recent activity\n\n"
        "- 2026-01-01 — [[Papers/Open study]]\n"
        "- [[Papers/Release 1.2]]\n"
        "- [[Release 1.2]]\n"
        "- [[Papers/Stop!]]\n"
        "- [[Papers/Release%20Notes]]\n"
        "- 2026-01-03 — [[Release%20Notes]]\n"
        "- [[Papers/Guide.md.md]]\n"
        "- 2026-01-04 — [[Sources/Papers/Guide.md]]\n"
        "- 2026-01-05 — [[Brief]]\n"
        "- 2026-01-06 — [[Sources/Papers/Brief]]\n"
        "- [[Papers/Brief.pdf.md]]\n"
        "- [[Papers/Summary]]\n"
        "- [[Papers/Bracketed]]\n"
        "- 2026-01-07 — [[Papers/Tick one]] [[Briefs/Tick two]]\n"
        "- 2026-01-08 — [[Papers/Break]]\n"
        "- [[Papers/Rate^Guide]]\n"
        "- [[Papers/Shared notes]]\n"
        "- [[Shared 1.2]]\n"
        "- 2026-01-02 — `Sources/Papers/Guide.md`\n"
    )
    bound = preview._BOUND.get()[1]
    write.commit(bound, write.StoreChange(
        write.Origin.GOVERNED, "test",
        puts=(
            write.PagePut("Sources/Papers/Open study.md", b"# Open study\n"),
            write.PagePut("Sources/Books/Open study.md", b"# Open study\n"),
            write.PagePut("Sources/Papers/Release 1.2.md", b"# Release 1.2\n"),
            write.PagePut("Sources/Archive/Release 1.md", b"# Release 1\n"),
            write.PagePut("Sources/Papers/Stop!.md", b"# Stop!\n"),
            write.PagePut("Sources/Papers/Stop.md", b"---\ntags: [secret]\n---\n# Stop\n"),
            write.PagePut("Sources/Papers/Release%20Notes.md", b"# Encoded name\n"),
            write.PagePut("Sources/Papers/Release Notes.md", b"# Spaced name\n"),
            write.PagePut("Sources/Papers/Guide.md", b"# Guide original\n"),
            write.PagePut("Sources/Papers/Guide.md.md", b"# Guide companion\n"),
            write.PagePut("Sources/Papers/Brief.md", b"# Brief\n"),
            write.PagePut("Sources/Papers/Brief.pdf.md", b"# Brief attachment notes\n"),
            write.PagePut("Sources/Archive#2026/Papers/Summary.md", b"# Summary\n"),
            write.PagePut("Sources/Boxes[[2026/Papers/Bracketed.md", b"# Bracketed\n"),
            write.PagePut("Sources/Archive`2026/Papers/Tick one.md", b"# Tick one\n"),
            write.PagePut("Sources/Archive`2026/Briefs/Tick two.md", b"# Tick two\n"),
            write.PagePut("Sources/Archive\r2026/Papers/Break.md", b"# Break\n"),
            write.PagePut("Sources/Papers/Rate^Guide.md", b"# Rate guide\n"),
            write.PagePut("Sources/First/Papers/Shared notes.md", b"# Shared notes\n"),
            write.PagePut("Sources/Second/Papers/Shared notes.md", b"# Shared notes\n"),
            write.PagePut("Sources/First/Shared 1.2.md", b"# Shared 1.2\n"),
            write.PagePut("Sources/Second/Shared 1.2.md", b"# Shared 1.2\n"),
            write.PagePut("Insights/Withheld.md", b"---\ntags: [secret]\n---\n# Withheld\n"),
            write.PagePut("index.md", index.encode()),
        ),
        binaries=(write.BinaryRecord("Sources/Papers/Brief.pdf", hashlib.sha256(binary).hexdigest(), len(binary)),),
    ))
    settle(stored_root, bound)
    checked = set()
    permits = egress._ArtifactReferenceGate._permits

    def record_check(gate, path):
        checked.add(path)
        return permits(gate, path)

    monkeypatch.setattr(egress._ArtifactReferenceGate, "_permits", record_check)
    read_pages = egress._ArtifactReferenceGate.read_pages

    def read_whole(gate, paths):
        # The terminal gate decides every link of the stored text. This test is about the links that the listing decides.
        listed = set(checked)
        read_pages(gate, paths)
        checked.intersection_update(listed)

    monkeypatch.setattr(egress._ArtifactReferenceGate, "read_pages", read_whole)
    read_memory = next(command for command in commands.product_commands_for("mcp") if command.name == "read_memory")
    with request_scope(EXTERNAL):
        external = invoke_command(read_memory, stored_root, path="index.md")["body"]

    assert {"Sources/First/Papers/Shared notes.md", "Sources/Second/Papers/Shared notes.md"}.isdisjoint(checked)
    assert "- 2026-01-01 — [[Sources/Papers/Open study]]\n" in external
    assert "- [[Sources/Papers/Release 1.2.md]]\n" in external
    assert "[[Sources/Archive/Release 1]]" not in external
    assert "- [[Sources/Papers/Stop!]]\n" in external
    assert "[[Sources/Papers/Stop]]" not in external
    assert "- [[Sources/Papers/Release%20Notes]]\n" in external
    assert "- 2026-01-03 — [[Sources/Papers/Release%20Notes]]\n" in external
    assert "[[Sources/Papers/Release Notes]]" not in external
    assert "- [[Sources/Papers/Guide.md.md]]\n" in external
    assert "- 2026-01-04 — [[Sources/Papers/Guide]]\n" in external
    assert "- 2026-01-05 — [[Sources/Papers/Brief]]\n" in external
    assert "- 2026-01-06 — [[Sources/Papers/Brief]]\n" in external
    assert "- [[Sources/Papers/Brief.pdf.md]]\n" in external
    assert "[[Sources/Papers/Brief.pdf]]" not in external
    assert "- `Sources/Archive#2026/Papers/Summary.md`\n" in external
    assert "[[Sources/Archive#2026/Papers/Summary]]" not in external
    assert "- `Sources/Boxes[[2026/Papers/Bracketed.md`\n" in external
    assert "- 2026-01-07" not in external
    assert "- 2026-01-08" not in external
    assert "- `Sources/Papers/Rate^Guide.md`\n" in external
    assert "Shared notes" not in external
    assert "Shared 1.2" not in external
    assert "- 2026-01-02 — `Sources/Papers/Guide`\n" in external


def test_a_restricted_listing_names_the_page_a_managed_relative_item_names_exactly(stored, writer):  # noqa: F811
    """`add` writes a recent item as a path below the managed root. A deeper page whose path ends with the same text
    must not take its place: the item names its page exactly, and Obsidian's trailing-path rule applies only when no
    page has the path in full."""
    kb = "Knowledge Base"
    restrict_external(stored, 'tags: ["secret"]')
    (stored / kb / ".obsidian").mkdir(exist_ok=True)
    outside = stored / "Sources/Papers/Open study.md"
    outside.parent.mkdir(parents=True, exist_ok=True)
    outside.write_bytes(b"# Outside the editor's vault\n")
    index = (
        "# Index\n\n## Recent activity\n\n"
        '- 2026-01-01 — `Sources/Papers/Open study` (source, papers) — "Open study"\n'
        f"- 2026-01-02 — [[{kb}/Sources/Papers/Open study]]\n"
        "- 2026-01-03 — [[Sources/Papers/Open study]]\n"
    )
    log = "# Log\n\n---\n\n## [2026-01-01] add | Sources/Papers/Open study\n\n> Captured a study.\n"
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "test",
        puts=(
            write.PagePut(f"{kb}/Sources/Papers/Open study.md", b"# Open study\n"),
            write.PagePut(f"{kb}/Notes/Imported/Sources/Papers/Open study.md", b"---\ntags: [secret]\n---\n# Deeper\n"),
            write.PagePut(f"{kb}/index.md", index.encode()),
            write.PagePut(f"{kb}/log.md", log.encode()),
        ),
    ))
    settle(stored, writer)
    read_memory = next(command for command in commands.product_commands_for("mcp") if command.name == "read_memory")
    with request_scope(EXTERNAL):
        external = invoke_command(read_memory, stored, path=f"{kb}/index.md")["body"]
        external_log = invoke_command(read_memory, stored, path=f"{kb}/log.md")["body"]

    assert "- 2026-01-01 — `Sources/Papers/Open study`\n" in external
    assert "- 2026-01-02 — [[Sources/Papers/Open study]]\n" in external
    assert "- 2026-01-03 — [[Sources/Papers/Open study]]\n" in external
    assert "## [2026-01-01] Sources/Papers/Open study\n" in external_log
    assert "Imported" not in external + external_log


def test_a_restricted_listing_checks_case_only_renames_in_one_store_batch(stored_root):  # noqa: F811
    restrict_external(stored_root, 'tags: ["secret"]')
    bound = preview._BOUND.get()[1]
    renamed = {f"Insights/Brief {n}.md": f"Insights/BRIEF {n}.md" for n in range(4)}
    names = [path.removesuffix(".md") for path in renamed.values()]
    entries = [f"- 2026-01-01 — [[{name}]]\n" for name in names]
    authored = (names[0], context_refs.vault_ref(names[1]), context_refs.source_ref(names[2]), names[3])
    index = ("# Index\n\n## Recent activity\n\n" + "".join(f"- 2026-01-01 — [[{name}]]\n" for name in authored)).encode()
    write.commit(bound, write.StoreChange(
        write.Origin.GOVERNED, "test", puts=(
            *(write.PagePut(new, b"# Brief\n") for new in renamed.values()), write.PagePut("index.md", index),
        ),
    ))
    assert not projector.drain(stored_root, bound)
    settle(stored_root, bound)
    temporary = stored_root / "Insights/temporary-name.md"
    for old, new in renamed.items():
        (stored_root / new).rename(temporary).rename(stored_root / old)
    artifact_census.withdraw(stored_root)
    artifact_census.request_census(stored_root)
    watcher = FileWatcher(stored_root)
    watcher.arm_optional_recovery()
    watcher._publish_census_if_needed()
    published = artifact_census.published_view(stored_root)
    assert published is not None
    for old, new in renamed.items():
        assert published.paths(new.casefold()) == (old,)
        (stored_root / old).rename(temporary).rename(stored_root / new)

    read_memory = next(command for command in commands.product_commands_for("mcp") if command.name == "read_memory")
    statements = []
    with request_scope(EXTERNAL), read.request_snapshot(stored_root), read.snapshot(stored_root) as snapshot:
        snapshot.connection.set_trace_callback(statements.append)
        try:
            result = invoke_command(read_memory, stored_root, path="index.md")["body"]
        finally:
            snapshot.connection.set_trace_callback(None)
    assert all(entry in result for entry in entries)
    ownership_reads = [query for query in statements if query.lstrip().upper().startswith(("SELECT", "WITH"))
                       and any(f"'{old}'" in query for old in renamed)]
    assert len(ownership_reads) == 2
    assert all(all(f"'{old}'" in query for old in renamed) for query in ownership_reads)


def test_attachment_suffix_resolution_batches_its_stored_companions(stored_root):  # noqa: F811
    restrict_external(stored_root, 'tags: ["secret"]')
    bound = preview._BOUND.get()[1]
    paths = [f"Insights/Site {number}/Brief.pdf" for number in range(8)]
    companions = tuple(
        write.PagePut(f"{path}.md", f"---\nevidence_file: {path}\n---\n# Brief\n".encode())
        for path in paths
    )
    write.commit(bound, write.StoreChange(write.Origin.GOVERNED, "test", puts=companions))
    assert not projector.drain(stored_root, bound)
    settle(stored_root, bound)
    artifact_census.withdraw(stored_root)
    assert all(not (stored_root / path).exists() for path in paths)

    statements = []
    with request_scope(EXTERNAL), read.request_snapshot(stored_root), read.snapshot(stored_root) as snapshot:
        snapshot.connection.set_trace_callback(statements.append)
        try:
            gate = egress._ArtifactReferenceGate(stored_root, principal=None, purpose=None)
            assert gate.resolve("[[Brief.pdf]]") == tuple(f"{path}.md" for path in paths)
        finally:
            snapshot.connection.set_trace_callback(None)
    body_reads = [query for query in statements if "body FROM" in query
                  and any(f"'{path}.md'" in query for path in paths)]
    assert len(body_reads) == 1
    assert all(f"'{path}.md'" in body_reads[0] for path in paths)


def test_listing_prefetches_companions_across_distinct_attachment_links(stored_root):  # noqa: F811
    restrict_external(stored_root, 'tags: ["secret"]')
    bound = preview._BOUND.get()[1]
    tails = [f"Reports/Brief {number}.pdf" for number in range(8)]
    paths = [f"Insights/{tail}" for tail in tails]
    write.commit(bound, write.StoreChange(
        write.Origin.GOVERNED, "test", puts=tuple(
            write.PagePut(f"{path}.md", f"---\nevidence_file: {path}\n---\n# Brief\n".encode())
            for path in paths
        ),
    ))
    assert not projector.drain(stored_root, bound)
    settle(stored_root, bound)
    artifact_census.withdraw(stored_root)
    authored = [f"[[{tail}]]" for tail in tails]

    statements = []
    with request_scope(EXTERNAL), read.request_snapshot(stored_root), read.snapshot(stored_root) as snapshot:
        snapshot.connection.set_trace_callback(statements.append)
        try:
            gate = egress._ArtifactReferenceGate(stored_root, principal=None, purpose=None)
            gate.prepare_text((" ".join(authored),))
            assert [gate.resolve(link) for link in authored] == [(f"{path}.md",) for path in paths]
        finally:
            snapshot.connection.set_trace_callback(None)
    body_reads = [query for query in statements if "body FROM" in query
                  and any(f"'{path}.md'" in query for path in paths)]
    assert len(body_reads) == 1
    assert all(f"'{path}.md'" in body_reads[0] for path in paths)


def test_redaction_keeps_a_withheld_overlay_page_before_it_projects(stored_root):  # noqa: F811
    restrict_external(stored_root, 'tags: ["secret"]')
    bound = preview._BOUND.get()[1]
    folder = stored_root / "Insights"
    write.commit(bound, put("Insights/Brief.md", b"# Brief\n"))
    assert not projector.drain(stored_root, bound)
    settle(stored_root, bound)
    artifact_census.withdraw(stored_root)
    artifact_census.request_census(stored_root)
    watcher = FileWatcher(stored_root)
    watcher.arm_optional_recovery()
    watcher._publish_census_if_needed()
    assert artifact_census.published_view(stored_root) is not None
    reference = "[[Insights/Brief.md]]"

    with request_scope(EXTERNAL), read.request_snapshot(stored_root):
        assert egress.redact_withheld_references(stored_root, reference) == reference

    pending = "Insights/BRIEF.md"
    # Store migration can import case variants. The second page has committed ahead of its projection.
    write.commit(bound, write.StoreChange(
        write.Origin.MIGRATION, "test", puts=(write.PagePut(pending, b"---\ntags: [secret]\n---\n# Pending\n"),),
    ))
    artifact_census.note_created(stored_root, (pending,))
    assert "BRIEF.md" not in {file.name for file in folder.iterdir()}

    with request_scope(EXTERNAL), read.request_snapshot(stored_root):
        assert egress.redact_withheld_references(stored_root, reference) == egress.UNAVAILABLE_REFERENCE

"""The CLI commands that serve a store-mode vault run on one that `store-mode migrate` moved.

Each case starts from the migration suite's vault, which the real migration route put in store mode, and
runs the command through the CLI dispatcher. A command that serves the store changes no Markdown or schema
file itself: the store holds those pages and its projector writes their files.
"""

from __future__ import annotations

import json
import shutil
import zipfile
from contextlib import closing

import pytest
import test_vault_store_migration as migration_suite
import test_vault_store_read_write as read_write
from test_cell_backup import CAPTURED, job  # noqa: F401
from test_collection_store_cutover import (
    LEDGER_COLLECTION_PATH,
    WORK,
    contents,
    item_files,
    settled,
)
from test_collection_store_migration import LEDGER_ID, X3, start_service
from test_collection_store_s1_gate import _until
from test_collection_store_writer import CID, OTHER, manifest_path, manifest_text
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_availability import _entry_arguments
from test_vault_store_marker import as_root, refused, service_migrated_and_other_root_released
from test_vault_store_migration import OPERATOR, OPERATOR_SECRET, migrate_apply, vault  # noqa: F401
from test_vault_store_write_path import store_rows, tree

from evermatter import __main__ as cli
from evermatter import init as init_module
from evermatter import record_formats
from evermatter import structured_collections as collections
from evermatter.collection_store import capability, connection
from evermatter.collection_store.writer import CollectionWriter
from evermatter.vault_store import cli_fence, ownership, write

# The migration suite's store-mode vault, re-exported by assignment: a test that takes it is then no redefinition.
stored = read_write.stored

PROJECT_KEYS = "Knowledge Base/_Schema/project-keys.yaml"
KEYS_BODY = b"projects:\n  only-in-the-store:\n    path: Projects/Only\n"


def run(capsys, *argv):
    capsys.readouterr()  # the fixture's migration prints its report; this call hears only its own command
    status = cli._dispatch_main(list(argv))
    heard = capsys.readouterr()
    return status, heard.out, heard.err


def commit_pages(root, pages):
    """Commit pages to the store alone, as a served write does before its projector writes the files."""
    change = write.StoreChange(
        write.Origin.GOVERNED, "test", puts=tuple(write.PagePut(rel, body) for rel, body in pages.items())
    )
    with connection.open_writer(connection.store_path(root), lease_check=lambda: True) as handle:
        write.commit(CollectionWriter(root, handle), change)


def stored_pages(root):
    return store_rows(root, "SELECT path, body FROM store_pages ORDER BY path")


def changed_files(before, root):
    after = tree(root)
    return {path.relative_to(root).as_posix() for path in after if before.get(path) != after[path]} | {
        path.relative_to(root).as_posix() for path in before if path not in after
    }


def test_reclaim_schema_removes_the_stored_legacy_copy_and_leaves_the_files_to_the_projector(
    stored, monkeypatch, capsys
):
    """Defect: the fence keeps the owner of a store-mode vault from reclaiming the superseded schema copy,
    or the command unlinks a file that the store still holds."""
    source = next(iter(init_module.shipped_schema_sources()))
    relative = source.relative_to(init_module._SCAFFOLD).as_posix().split("/", 1)[1]
    legacy = f"Knowledge Base/_Schema/{relative}"
    deployed = init_module.shipped_schema_target(stored) / relative
    deployed.parent.mkdir(parents=True, exist_ok=True)
    deployed.write_bytes(source.read_bytes())
    (stored / legacy).parent.mkdir(parents=True, exist_ok=True)
    (stored / legacy).write_bytes(source.read_bytes())
    commit_pages(stored, {legacy: source.read_bytes()})
    before = tree(stored)
    monkeypatch.setenv(OPERATOR, OPERATOR_SECRET)

    status, out, err = run(capsys, "reclaim-schema", "--vault", str(stored), "--apply")

    assert status == 0, err
    assert relative in out
    assert "stored cop" in out and "file(s)" not in out, "it removed the store's copies, and the projector removes the files"
    assert store_rows(stored, "SELECT 1 FROM store_pages WHERE path = ?", legacy) == []
    assert tree(stored) == before


def test_import_stages_outside_the_folder_that_the_store_owns(stored, tmp_path, capsys):
    """Defect: an import into a store-mode vault writes a file where the store holds the pages, or the fence
    refuses the staging that touches no page."""
    folder = tmp_path / "folder"
    folder.mkdir()
    (folder / "a.txt").write_text("hello\n")
    before = tree(stored)
    pages = stored_pages(stored)

    status, out, err = run(capsys, "import", str(folder), "--vault", str(stored))

    assert status == 0, err
    assert json.loads(out)["staged"] == {"files": 1, "bytes": 6}
    changed = changed_files(before, stored)
    assert len(changed) == 1
    assert all(ownership.classify(rel) is ownership.Ownership.NONE for rel in changed)
    assert stored_pages(stored) == pages


def test_personalize_writes_only_the_access_file_that_the_vault_keeps_on_disk(stored, capsys):
    """Defect: personalize rewrites a page that the store owns, or cannot scan the sibling folders of a
    store-mode vault."""
    sibling = stored / "Reference"
    sibling.mkdir()
    (sibling / "handbook.md").write_text("# Handbook\n")
    before = tree(stored)
    pages = stored_pages(stored)

    status, out, err = run(capsys, "personalize", "--vault", str(stored), "--yes")

    assert status == 0, err
    assert "wrote 1 readonly" in out
    access = "Knowledge Base/_access.yaml"
    assert changed_files(before, stored) == {access}
    assert ownership.classify(access) is ownership.Ownership.BINARY
    assert "Reference" in (stored / access).read_text()
    assert stored_pages(stored) == pages


def test_package_skills_reads_the_project_keys_from_the_store_and_writes_outside_its_pages(
    stored, capsys
):
    """Defect: a personalized archive carries the registry that the file holds, behind the store's page that
    the service serves."""
    commit_pages(stored, {PROJECT_KEYS: KEYS_BODY})
    assert (stored / PROJECT_KEYS).read_bytes() != KEYS_BODY, "the file is behind the store's page"
    out_dir = stored / "skills-out"

    status, out, err = run(capsys, "package-skills", "--vault", str(stored), "--out", str(out_dir))

    assert status == 0, err
    with zipfile.ZipFile(out_dir / "evermatter.zip") as archive:
        assert archive.read("project-keys.yaml") == KEYS_BODY


def test_package_skills_refuses_the_default_folder_when_the_store_owns_it_and_names_the_flag(stored, capsys):
    """Defect: an archive lands as a file in the store's page namespace, which the importer then takes for
    an outside edit of a page."""
    before = tree(stored)

    status, out, err = run(capsys, "package-skills", "--vault", str(stored))

    assert status == 1
    assert "--out" in err
    assert "Traceback" not in err
    assert tree(stored) == before


def test_relations_census_counts_the_pages_that_only_the_store_holds(stored, capsys):
    """Defect: the census answers from a file-mode sidecar that store mode does not maintain, so a page
    committed to the store never shows in its counts."""
    def census():
        status, out, err = run(capsys, "relations", "census", "--vault", str(stored), "--json")
        assert status == 0, err
        report = json.loads(out)
        assert report["available"] is True, report
        assert report["served_by"] == "local-snapshot"
        return report["cohort"]

    first = census()
    commit_pages(
        stored,
        {
            "Knowledge Base/Notes/Gamma.md": (
                b"---\ntitle: Gamma\ntype: insight\nstatus: active\n---\n# Gamma\n\nOnly the store holds this page.\n"
            )
        },
    )
    assert not (stored / "Knowledge Base/Notes/Gamma.md").exists()

    second = census()

    assert second["eligible_pages"] == first["eligible_pages"] + 1


def test_a_store_command_refuses_a_root_whose_store_claim_was_displaced_in_one_line(
    vault, tmp_path, monkeypatch, capsys  # noqa: F811
):
    """Defect: a root that another root displaced from the store answers a store command from the store that
    it no longer holds, or crashes on it, because only a file-mode vault passed the store claim check."""
    service_migrated_and_other_root_released(vault, tmp_path, monkeypatch, capsys)
    as_root(monkeypatch, tmp_path, "service", state="state")
    assert refused(vault).code == "VAULT_STORE_CLAIM_DISPLACED"
    before = tree(vault)
    served = [name for name, declared in cli_fence.ACCESS.items() if declared.access is cli_fence.VaultAccess.STORE]
    assert served
    monkeypatch.setenv("EVERMATTER_CLOUD_CELL_ID", "cell-check")  # a cell job's pod always sets it

    for name in served:
        scratch = tmp_path / name.replace(" ", "-")
        scratch.mkdir()
        status, out, err = run(capsys, *_entry_arguments(name, vault, scratch))
        # cell-init reports its one code-only line on stdout and the other cell jobs in their termination log;
        # the media manifest's stdout is its document, which reads unknown.
        heard = err + (out if name == "cell-init" else "") + "".join(
            path.read_text() for path in scratch.glob("*.log"))

        assert status == 1, name
        assert "VAULT_STORE_CLAIM_DISPLACED" in heard, (name, heard)
        assert len(heard.strip().splitlines()) == 1, (name, heard)
    assert tree(vault) == before


def test_a_command_that_reads_collection_ownership_names_the_lease_environment_that_a_terminal_lacks(
    stored, tmp_path, monkeypatch, capsys
):
    """Defect: personalize, relations or a cutover on a store-mode vault, run from a shell without the service's
    lease environment, crash with an unavailable error that tells the owner to retry, while import still runs."""
    for name in ("EVERMATTER_WRITER_LEASE_URL", "EVERMATTER_WRITER_LEASE_TOPOLOGY"):
        monkeypatch.delenv(name, raising=False)

    for argv in (
        ["personalize", "--vault", str(stored), "--dry-run"],
        ["relations", "census", "--vault", str(stored)],
        ["collections", "cutover", "--dry-run", "--vault", str(stored)],
    ):
        status, out, err = run(capsys, *argv)

        assert status == 1, argv
        assert "EVERMATTER_WRITER_LEASE_URL" in err, (argv, err)
        assert len(err.strip().splitlines()) == 1, (argv, err)
    (tmp_path / "folder").mkdir()
    (tmp_path / "folder" / "a.txt").write_text("hello\n")
    assert run(capsys, "import", str(tmp_path / "folder"), "--vault", str(stored))[0] == 0


def test_collections_rollback_refuses_a_store_mode_vault_before_it_turns_its_summary_collections_off(
    stored, capsys
):
    """Defect: `collections rollback` reaches the live store of a migrated vault and turns its summary collections off
    for good. The store lies outside the vault, so a check of the vault's files alone misses that change. The refusal
    must also give its own reason: no service tool does this job, so "the service does its job there" would send the
    owner looking for a tool that does not exist."""
    before = tree(stored)
    meta = store_rows(stored, "SELECT key, value FROM store_meta ORDER BY key")

    status, _, err = run(capsys, "collections", "rollback", "--vault", str(stored))

    assert status != 0
    assert cli_fence.REFUSED in err
    assert f"because {cli_fence.ACCESS['collections rollback'].reason}." in err
    assert "the service does its job there" not in err
    assert "evermatter store-mode rollback" in err
    assert store_rows(stored, "SELECT key, value FROM store_meta ORDER BY key") == meta
    assert tree(stored) == before


def change_legacy_vault(monkeypatch, change):
    """Make the migration suite's ``vault`` fixture apply ``change`` to its legacy vault before it migrates and indexes it."""
    build = migration_suite.legacy_vault

    def changed(root, **keywords):
        built = build(root, **keywords)
        change(built)
        return built

    monkeypatch.setattr(migration_suite, "legacy_vault", changed)


@pytest.fixture
def vault_without_log(monkeypatch):
    """The vault without its markdown-log collection, which a cutover cannot convert. Request it before ``vault``."""
    change_legacy_vault(monkeypatch, lambda built: shutil.rmtree((built / X3).parent))


@pytest.fixture
def convertible(vault_without_log, vault, monkeypatch):  # noqa: F811, ARG001
    """The vault after `store-mode migrate`, under a release that serves summary collections."""
    assert migrate_apply(vault) == 0
    released = {capability.RECORDS_SUMMARY_V1, capability.COLLECTION_VIEWS_V1}
    monkeypatch.setattr(capability, "RELEASED", capability.RELEASED | released)
    return vault


def test_a_cutover_that_only_converts_runs_on_a_store_mode_vault_and_leaves_every_stored_page_alone(
    convertible, monkeypatch, capsys, tmp_path
):
    """Defect: the fence keeps the owner of a store-mode vault from converting its collections, or the
    conversion changes a page that the store owns, or a converted collection stops answering."""
    root = convertible
    collections_converted = (WORK, LEDGER_COLLECTION_PATH)
    # The service publishes each collection's views, which a conversion needs settled; the cutover runs with it stopped.
    service = start_service(root)
    try:
        _until(lambda: all(settled(root, cid) for cid in (CID, OTHER, LEDGER_ID)), 30)
        answers = {path: contents(root, path) for path in collections_converted}
    finally:
        service.stop()
    assert all(item_files(root, path) for path in collections_converted)
    before = tree(root)
    pages = stored_pages(root)

    status, out, err = run(capsys, "collections", "cutover", "--dry-run", "--vault", str(root))
    assert status == 0, err
    plan = json.loads(out)
    assert plan["blockers"] == []
    steps = {row["path"]: row["steps"] for row in plan["collections"]}
    assert all(steps[path] == ["convert"] for path in collections_converted)
    monkeypatch.setenv(OPERATOR, OPERATOR_SECRET)
    status, out, err = run(
        capsys, "collections", "cutover", "--plan-id", plan["plan_id"], "--why", "drill",
        "--backup-to", str(tmp_path / "before-cutover.sqlite"), "--vault", str(root),
    )

    assert status == 0, err
    receipt = json.loads(out)
    assert receipt["phase"] == "complete"
    assert {row["path"] for row in receipt["collections"] if row["parity"]["status"] == "held"} >= set(
        collections_converted
    )
    assert all(item_files(root, path) == {} for path in collections_converted)
    changed = changed_files(before, root)
    assert changed and all(ownership.classify(rel) is not ownership.Ownership.PAGE for rel in changed)
    assert stored_pages(root) == pages
    monkeypatch.delenv(OPERATOR)
    service = start_service(root)
    try:
        assert {path: contents(root, path) for path in collections_converted} == answers
    finally:
        service.stop()


def test_a_cutover_plan_that_needs_the_migration_step_refuses_a_store_mode_vault_before_it_changes_anything(
    convertible, monkeypatch, capsys, tmp_path
):
    """Defect: the plan names a file collection convertible, and its apply takes the backup and records a run
    before the migration step refuses on the store that holds the pages."""
    root = convertible
    kept_id = "4e4e4e4e-4e4e-4e4e-8e4e-4e4e4e4e4e4e"
    kept_path = manifest_path().replace("Work", "Kept")
    kept = root / kept_path
    kept.parent.mkdir(parents=True)
    kept.write_text(manifest_text().replace(CID, kept_id).replace("title: Work", "title: Kept"))
    (kept.parent / "Items").mkdir()
    (kept.parent / "Items/One.md").write_text(
        record_formats.render_markdown_item(
            collections.load_manifest(root, kept), {"title": "Left in files", "count": 1}, kept_id, "Body\n"
        )
    )
    before = tree(root)

    status, out, err = run(capsys, "collections", "cutover", "--dry-run", "--vault", str(root))
    assert status == 1, err
    plan = json.loads(out)
    [blocker] = [found for found in plan["blockers"] if found["path"] == kept_path]
    assert blocker["code"] == "COLLECTIONS_CUTOVER_STORE_MODE_MIGRATE"
    monkeypatch.setenv(OPERATOR, OPERATOR_SECRET)
    backup = tmp_path / "before-cutover.sqlite"
    status, out, err = run(
        capsys, "collections", "cutover", "--plan-id", plan["plan_id"], "--why", "drill",
        "--backup-to", str(backup), "--vault", str(root),
    )

    assert status == 1
    assert len(err.strip().splitlines()) == 1
    assert kept_path in err
    assert "`inspect_memory` operation `maintenance.collections`" in err
    assert not backup.exists()
    assert tree(root) == before



# -- the backup Job's read-only clone: the read-only opener behind cell-media-manifest -------------------------

COMPANION = "Knowledge Base/Media/clip.mp4.md"
OBJECT, CIPHERTEXT = "a" * 64, "b" * 64


def companion_body(version):
    reference = {"schema": 1, "store": "media", "key_version": "k1", "object": OBJECT, "version": version,
                 "ciphertext_size": 10, "ciphertext_sha256": CIPHERTEXT}
    return f"---\ntitle: clip\nstored_object: {json.dumps(reference)}\n---\nA clip.\n".encode()


def read_only_clone(stored, tmp_path, monkeypatch, store_files):
    """The state directory as the backup Job mounts it: a copy under another state root, read-only.

    ``store_files`` writes the store's files into the copy's state directory, as the clone holds them.
    """
    from evermatter import media_jobs, state_paths

    media_jobs.MediaJobStore(stored)  # the ledger that every manifest reads beside the companions
    live = state_paths.vault_state_dir(stored)
    root = tmp_path / "clone-state"
    monkeypatch.setenv("EVERMATTER_STATE_ROOT", str(root))
    clone = state_paths.vault_state_dir(stored)
    shutil.copytree(live, clone, ignore=shutil.ignore_patterns(f"{connection.STORE_FILENAME}*"))
    store_files(live / connection.STORE_FILENAME, clone / connection.STORE_FILENAME)
    for path in [clone, *clone.rglob("*")]:
        path.chmod(0o555 if path.is_dir() else 0o444)
    return clone


def manifest_of(capsys, stored):
    from evermatter import media_manifest

    capsys.readouterr()
    status = cli._dispatch_main(["cell-media-manifest", "--vault", str(stored)])
    heard = capsys.readouterr()
    return status, media_manifest.parse(heard.out.encode()), heard.err


def backup_copy(source, target):
    """A consistent copy of the store with no WAL beside it, as a stopped cell leaves it."""
    import sqlite3

    with closing(sqlite3.connect(source)) as live, closing(sqlite3.connect(target)) as copy:
        live.backup(copy)


def wal_only(page_body, *, keep_shm):
    """A copy whose last commit sits only in its WAL, as a hot clone takes it while the cell writes."""
    import sqlite3

    def store_files(source, target):
        staging = target.parent.parent / "wal-staging"
        staging.mkdir()
        backup_copy(source, staging / target.name)
        writer = sqlite3.connect(staging / target.name, isolation_level=None)
        try:
            writer.execute("PRAGMA journal_mode=WAL")
            writer.execute("PRAGMA wal_autocheckpoint=0")
            writer.execute("UPDATE store_pages SET body = ? WHERE path = ?", (page_body, COMPANION))
            suffixes = ("", "-wal", "-shm") if keep_shm else ("", "-wal")
            for suffix in suffixes:
                shutil.copyfile(staging / (target.name + suffix), target.with_name(target.name + suffix))
        finally:
            writer.close()
    return store_files


@pytest.fixture
def companion(stored):
    commit_pages(stored, {COMPANION: companion_body("v1")})
    return stored


def test_the_manifest_reads_a_stopped_clones_companions_exactly(companion, tmp_path, monkeypatch, capsys):
    """Defect: the backup Job's manifest cannot open a store-mode clone that a read-only volume holds, or it
    reads the projected files instead of the store's companions."""
    read_only_clone(companion, tmp_path, monkeypatch, backup_copy)
    status, manifest, err = manifest_of(capsys, companion)
    assert status == 0 and manifest is not None, err
    assert (OBJECT, "v1") in manifest.references


def test_a_companion_only_in_the_wal_is_listed_or_the_manifest_is_unknown(
    companion, tmp_path, monkeypatch, capsys
):
    """Defect: a read-only open skips the WAL, so the manifest misses a reference that the snapshot needs."""
    read_only_clone(companion, tmp_path, monkeypatch, wal_only(companion_body("v2"), keep_shm=True))
    status, manifest, _ = manifest_of(capsys, companion)
    if manifest is not None:
        assert (OBJECT, "v2") in manifest.references
    else:
        assert status == 1


def test_a_wal_without_its_shm_is_unknown(companion, tmp_path, monkeypatch, capsys):
    """Defect: a clone whose WAL has no -shm reads as file mode or as a manifest without the WAL's commits."""
    read_only_clone(companion, tmp_path, monkeypatch, wal_only(companion_body("v2"), keep_shm=False))
    status, manifest, err = manifest_of(capsys, companion)
    assert (status, manifest) == (1, None)
    assert "unknown" in err
    from evermatter.vault_store import readonly

    # The Job runs the fence inside clone_reads, where an unreadable store's mode is unknown.
    with readonly.clone_reads(), pytest.raises(cli_fence.StoreFenceRefusal) as refused:
        cli_fence.require("cell-media-manifest", companion)
    assert refused.value.code == readonly.UNKNOWN


def test_the_backup_job_takes_a_store_mode_clone_whose_sentinel_only_its_store_holds(
    stored, job, tmp_path, monkeypatch  # noqa: F811
):
    """Defect: the backup Job's vault check opened a read-only clone's store with the live reader. The open
    raised, and the Job failed with BACKUP_VAULT_CHECK_FAILED when no sentinel file was on disk."""
    from evermatter import cell_backup
    from evermatter import vault as vault_module

    # An older vault's sentinel, which store mode keeps as a page; neither sentinel file is on disk.
    legacy_sentinel = "Knowledge Base/_Schema/SKILL.md"
    commit_pages(stored, {legacy_sentinel: b"---\nname: exomem\n---\nThe vault's skill.\n"})
    for sentinel in (vault_module.shipped_schema_target(stored) / "SKILL.md", stored / legacy_sentinel):
        sentinel.unlink(missing_ok=True)
    read_only_clone(stored, tmp_path, monkeypatch, backup_copy)
    monkeypatch.setattr(cell_backup, "DATA", stored.parent)

    status = cli.main(["cell-backup", "--retention", "none", "--captured-at", CAPTURED])

    report = (job / "report").read_text()
    assert status == 0, report
    assert report.startswith("a" * 64)

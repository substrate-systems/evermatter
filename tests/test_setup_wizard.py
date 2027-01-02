"""`evermatter setup` — the guided onboarding wizard.

Every test runs through injected seams (input_fn / run_fn / which_fn / home /
print_fn): no test touches the real `~/.claude` or spawns a real `claude`.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
from contextvars import Context
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
import test_vault_store_default_migration as default_migration_tests
import yaml
from test_vault_store_default_migration import RELEASED, coordinator_url  # noqa: F401

from evermatter import (
    client_config,
    commands,
    init,
    knowledge_packs,
    layout,
    personalize,
    prominence,
    setup_wizard,
    state_migration,
    state_paths,
    workflow_contracts,
    writer_lease,
)
from evermatter.__main__ import main
from evermatter.cli_ops import OpError
from evermatter.collection_store import capability
from evermatter.collection_store.connection import CollectionStoreError
from evermatter.domain_packs import record
from evermatter.governance.principal import library_scope
from evermatter.schema import load_source_schema
from evermatter.vault import read_guarded_text
from evermatter.vault_store import cli_fence, default_migration, read
from evermatter.vault_store import mode as store_mode

vault_root = default_migration_tests.vault_root
PACK_MANIFEST = "Knowledge Base/_Packs/selected-packs.json"


class Recorder:
    """Fake subprocess.run: records argv, answers by substring match."""

    def __init__(self, results: dict[str, tuple[int, str, str]] | None = None):
        self.calls: list[list[str]] = []
        self.results = results or {}

    def __call__(self, argv, **kwargs):
        self.calls.append(list(argv))
        joined = " ".join(str(a) for a in argv)
        for key, (rc, out, err) in self.results.items():
            if key in joined:
                return subprocess.CompletedProcess(argv, rc, out, err)
        if "plugin list --json" in joined:
            return subprocess.CompletedProcess(argv, 0, "[]", "")
        return subprocess.CompletedProcess(argv, 0, "", "")


def _messy_vault(tmp_path: Path) -> Path:
    vault = tmp_path / "vault"
    daily = vault / "Daily" / "2026-1"
    daily.mkdir(parents=True)
    (daily / "2026-01-05.md").write_text("- 09:00 log\n", encoding="utf-8")
    (vault / "floating.md").write_text("note\n", encoding="utf-8")
    return vault


def _leave_unfinished(vault: Path) -> None:
    """Make this machine's state record of the vault one of a migration that was cut off."""
    manifest = Path(state_paths.vault_state_dir(vault)) / state_migration.MANIFEST_NAME
    manifest.write_text(json.dumps(json.loads(manifest.read_text(encoding="utf-8")) | {"state": "in-progress"}), encoding="utf-8")


def _names(root: Path) -> set[str]:
    return {path.relative_to(root).as_posix() for path in root.rglob("*")} if root.exists() else {"no folder"}


def test_setup_starts_a_vault_in_an_empty_folder_made_by_hand(tmp_path, monkeypatch) -> None:
    """Defect: set-up skipped an empty `Knowledge Base` folder, so it held no list and every save in it was refused."""
    vault, home = tmp_path / "vault", tmp_path / "home" / "claude"
    (vault / "Knowledge Base" / "Sources").mkdir(parents=True)
    (vault / "Knowledge Base" / ".DS_Store").write_bytes(b"system")
    (vault / "My plans.md").write_text("# My plans\n", encoding="utf-8")
    home.mkdir(parents=True)

    _code, out = _setup(vault, home, Recorder())

    assert "[done] Knowledge Base/ scaffold created" in out
    assert (vault / "My plans.md").read_text(encoding="utf-8") == "# My plans\n"
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(vault))
    with library_scope():
        saved = commands.op_capture_source(
            vault, load_source_schema(vault), content="High water at six.", title="Tide table", source_kind="session")
    assert (vault / saved["source"]["path"]).is_file()


@pytest.mark.parametrize("vault_layout", ["root", "nested"])
@pytest.mark.parametrize("left", ["no folder", "an empty folder", "an empty wrapper", "a link to a drive that is away"])
@pytest.mark.parametrize("record", ["complete", "unfinished", "unreadable"])
def test_setup_writes_nothing_where_the_pages_of_a_known_vault_are_away(tmp_path, vault_layout, left, record) -> None:
    vault, home = tmp_path / "vault", tmp_path / "home" / "claude"
    home.mkdir(parents=True)
    init.init_vault(vault, vault_layout=vault_layout)
    manifest = Path(state_paths.vault_state_dir(vault)) / state_migration.MANIFEST_NAME
    if record == "unfinished":
        _leave_unfinished(vault)
    elif record == "unreadable":
        manifest.write_text("{", encoding="utf-8")
    shutil.rmtree(vault)
    wrapper = vault / "Knowledge Base"
    if left != "no folder":
        vault.mkdir()
    if left == "an empty wrapper":
        wrapper.mkdir()
    elif left == "a link to a drive that is away":
        wrapper.symlink_to(tmp_path / "drive" / "kb", target_is_directory=True)
    before = _names(vault)

    if record == "unreadable":
        with pytest.raises(cli_fence.StoreFenceRefusal, match="evermatter doctor"):
            _setup(vault, home, Recorder())
    else:
        code, out = _setup(vault, home, Recorder())
        assert code == 1 and "Connect its drive" in out and "evermatter init --add-missing" in out
    assert _names(vault) == before


@pytest.mark.parametrize("arrived", [
    ".exomem/schema/SKILL.md", "Knowledge Base/_Schema/project-keys.yaml", "Knowledge Base/.index.md.icloud", "Knowledge Base/photo.png"])
def test_setup_writes_nothing_where_a_sync_has_brought_the_first_files(tmp_path, arrived) -> None:
    vault, home = tmp_path / "vault", tmp_path / "home" / "claude"
    home.mkdir(parents=True)
    (vault / arrived).parent.mkdir(parents=True)
    (vault / arrived).write_text("first\n", encoding="utf-8")
    before = _names(vault)

    code, out = _setup(vault, home, Recorder())

    assert code == 1 and "let its sync finish" in out
    assert _names(vault) == before


@pytest.mark.parametrize("vault_layout", ["root", "nested"])
@pytest.mark.parametrize("record", ["complete", "unfinished"])
@pytest.mark.parametrize("left", ["an empty folder", "an empty wrapper", "a photo", "linked folders", "pages without a list"])
def test_the_command_that_setup_names_lets_the_person_save_and_changes_no_page(
    tmp_path, monkeypatch, vault_layout, record, left,
) -> None:
    vault, home = tmp_path / "vault", tmp_path / "home" / "claude"
    wrapper, elsewhere = vault / "Knowledge Base", tmp_path / "elsewhere"
    home.mkdir(parents=True)
    own: list[Path] = []
    if left.startswith("an empty"):
        init.init_vault(vault, vault_layout=vault_layout)
        if record == "unfinished":
            _leave_unfinished(vault)
        shutil.rmtree(vault)
    (vault if left == "an empty folder" else wrapper).mkdir(parents=True)
    if left == "a photo":
        own = [wrapper / "photo.png"]
    elif left == "linked folders":
        for area in ("Sources", "Notes", "Entities"):
            own += [elsewhere / area / "index.md", elsewhere / area / "mine.md"]
            (elsewhere / area).mkdir(parents=True)
            (wrapper / area).symlink_to(elsewhere / area, target_is_directory=True)
    elif left == "pages without a list":
        own = [wrapper / "Notes" / "index.md", wrapper / "Notes" / "Tides.md", wrapper / "_Governance" / "README.md"]
    for path in own:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"# Mine: {path.name}\n", encoding="utf-8")

    _code, out = _setup(vault, home, Recorder())
    command = re.search(r"run `evermatter (init [^`]*)`", out).group(1)
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(vault))
    assert main(shlex.split(command)) == 0

    assert all(path.read_text(encoding="utf-8") == f"# Mine: {path.name}\n" for path in own)
    if left == "linked folders":
        return  # A save writes through no link, so what follows is the business of whoever linked the folders.
    with library_scope():
        saved = commands.op_capture_source(
            vault, load_source_schema(vault), content="High water at six.", title="Tide table", source_kind="session")
    assert (vault / saved["source"]["path"]).is_file()


@pytest.mark.parametrize("place", ["the vault", "the state folder"])
def test_adding_what_is_missing_moves_no_state_of_an_older_version(tmp_path, capsys, place) -> None:
    """Moving it needs a stop of every process that writes the vault, which this command cannot prove."""
    vault = tmp_path / "vault"
    page = vault / "Knowledge Base" / "Notes" / "Tides.md"
    page.parent.mkdir(parents=True)
    page.write_text("# Tides\n", encoding="utf-8")
    state = vault / "Knowledge Base" if place == "the vault" else Path(state_paths.vault_state_dir(vault))
    state.mkdir(parents=True, exist_ok=True)
    left = state / ".idempotency.sqlite"
    left.write_bytes(b"older state")

    assert main(["init", "--add-missing", "--vault", str(vault)]) == 0

    assert left.read_bytes() == b"older state" and not state_migration.has_record(vault)
    assert "evermatter maintain --migrate-state --offline" in capsys.readouterr().out
    assert (vault / "Knowledge Base" / "index.md").is_file() and page.read_text(encoding="utf-8") == "# Tides\n"


def test_setup_says_when_a_folder_with_pages_lacks_every_list(tmp_path) -> None:
    vault, home = tmp_path / "vault", tmp_path / "home" / "claude"
    home.mkdir(parents=True)
    own = vault / "Knowledge Base" / "Notes" / "Tides.md"
    own.parent.mkdir(parents=True)
    own.write_text("# Tides\n", encoding="utf-8")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "index.md").write_text("# My own index\n", encoding="utf-8")
    (vault / "Knowledge Base" / "Entities").symlink_to(elsewhere, target_is_directory=True)

    _code, out = _setup(vault, home, Recorder())

    assert "already exists" in out and "a source cannot be saved yet" in out
    assert own.read_text(encoding="utf-8") == "# Tides\n" and not (vault / "Knowledge Base" / "index.md").exists()
    assert (elsewhere / "index.md").read_text(encoding="utf-8") == "# My own index\n"


def test_default_claude_config_path_honors_relocated_config_dir(tmp_path: Path) -> None:
    config_dir = tmp_path / "relocated-claude"

    assert client_config.default_claude_config_path(
        {"CLAUDE_CONFIG_DIR": str(config_dir)}
    ) == config_dir / ".claude.json"


def _setup(vault: Path, home: Path, recorder: Recorder, **overrides):
    lines: list[str] = []
    kwargs = dict(
        vault=str(vault),
        yes=True,
        profile="lean",
        with_hooks=False,
        skip_claude_register=False,
        scope="user",
        input_fn=lambda prompt="": pytest.fail(f"unexpected prompt: {prompt}"),
        run_fn=recorder,
        which_fn=lambda name: f"C:/fake/{name}.CMD",
        home=home,
        claude_config_path=home.parent / ".claude.json",
        project_dir=vault.parent,
        environ={},
        persist_profile_fn=lambda _profile: None,
        # Always sandboxed: without this the wizard would resolve the REAL
        # ~/.codex and a test run could rewrite the developer's own config.toml.
        codex_home=home.parent / "codex",
        print_fn=lines.append,
    )
    kwargs.update(overrides)
    code = setup_wizard.run_setup(**kwargs)
    return code, "\n".join(lines)


def _setup_main(vault_root: Path, tmp_path: Path, monkeypatch) -> tuple[int, list[str]]:
    """Run `evermatter setup --yes` on the vault through the CLI, with every host seam sandboxed."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    original_walk = setup_wizard.overview_module._walk

    def file_mode_walk(root, scan):
        assert not store_mode.store_mode_active(root), "setup ran a full vault scan after migration"
        return original_walk(root, scan)

    monkeypatch.setattr(setup_wizard.overview_module, "_walk", file_mode_walk)
    run_setup = setup_wizard.run_setup
    lines: list[str] = []

    def isolated_setup(**options):
        return run_setup(
            **options,
            input_fn=lambda prompt: pytest.fail(f"unexpected prompt: {prompt}"),
            run_fn=Recorder(),
            which_fn=lambda name: f"C:/fake/{name}.CMD",
            home=tmp_path / "claude",
            codex_home=tmp_path / "codex",
            claude_config_path=tmp_path / ".claude.json",
            project_dir=tmp_path,
            environ={},
            persist_profile_fn=lambda _profile: None,
            print_fn=lines.append,
        )

    monkeypatch.setattr(setup_wizard, "run_setup", isolated_setup)
    arguments = ["--vault", str(vault_root), "--yes", "--lean", "--stdio", "--no-hooks",
                 "--skip-claude-register", "--no-learning-instruction"]
    return Context().run(setup_wizard.setup_main, arguments), lines


def test_setup_saves_packs_and_access_policy_on_a_fresh_store_vault(vault_root, tmp_path, monkeypatch):
    # Setup's own init enters store mode, so the pack and policy steps write to a store-mode vault.
    monkeypatch.setattr(capability, "RELEASED", RELEASED | {capability.VAULT_STORE_DEFAULT_V1})
    (vault_root / "Manuals").mkdir(parents=True)
    (vault_root / "Manuals/Guide.md").write_text("# A guide\n", encoding="utf-8")

    code, lines = _setup_main(vault_root, tmp_path, monkeypatch)

    assert code == 0, "\n".join(lines)
    assert store_mode.store_mode_active(vault_root)
    layout.bind(vault_root)
    assert knowledge_packs.selected_pack_state(vault_root)["source"] == "setup"
    # Both settings files stay canonical on disk: the store records their hashes, not pages.
    saved = (vault_root / PACK_MANIFEST).read_bytes()
    policy = "Knowledge Base/_access.yaml"
    assert "Manuals" in (vault_root / policy).read_text(encoding="utf-8")
    with read.snapshot(vault_root) as view:
        assert view.binary(PACK_MANIFEST).sha256 == hashlib.sha256(saved).hexdigest()
        assert view.binary(policy) is not None
    assert read.owned_bytes(vault_root, PACK_MANIFEST) is None


# A Markdown guide is a file the store refreshes rows for; a YAML one is a loose file the batch writes alone.
@pytest.mark.parametrize("schema_file", ["SKILL.md", "workflow-skills/index.yaml"])
def test_setup_refreshes_an_older_shipped_schema_file_on_a_migrated_store_vault(
    vault_root, tmp_path, monkeypatch, schema_file,
):
    init.init_vault(vault_root)
    default_migration.migrate_new_vault(vault_root, why="setup fixture")
    monkeypatch.delenv(default_migration_tests.OPERATOR)
    schema_doc = init.shipped_schema_target(vault_root) / schema_file
    shipped = schema_doc.read_bytes()
    schema_doc.write_text("Older shipped guidance.\n", encoding="utf-8")

    code, lines = _setup_main(vault_root, tmp_path, monkeypatch)

    assert code == 0, "\n".join(lines)
    assert schema_doc.read_bytes() == shipped
    assert any("refreshed 1 shipped schema file" in line for line in lines)
    assert workflow_contracts.migration_required(vault_root) is False
    layout.bind(vault_root)
    assert knowledge_packs.selected_pack_state(vault_root)["source"] == "setup"
    saved = (vault_root / PACK_MANIFEST).read_bytes()
    with read.snapshot(vault_root) as view:
        assert view.binary(PACK_MANIFEST).sha256 == hashlib.sha256(saved).hexdigest()


def test_setup_stores_a_missing_migration_marker_over_its_stale_projection(vault_root, tmp_path, monkeypatch):
    init.init_vault(vault_root)
    marker = workflow_contracts.migration_marker_path(vault_root)
    marker.unlink()
    default_migration.migrate_new_vault(vault_root, why="setup fixture")
    monkeypatch.delenv(default_migration_tests.OPERATOR)
    # A stale projection must not stand in for the missing canonical marker.
    marker.write_text("Old projection.\n", encoding="utf-8")
    schema_doc = init.shipped_schema_target(vault_root) / "SKILL.md"
    shipped = schema_doc.read_bytes()
    schema_doc.write_text("Older shipped guidance.\n", encoding="utf-8")

    code, lines = _setup_main(vault_root, tmp_path, monkeypatch)

    assert code == 0, "\n".join(lines)
    assert schema_doc.read_bytes() == shipped
    assert workflow_contracts.migration_required(vault_root) is True
    assert read_guarded_text(vault_root, marker)[0] == "schema_version: 1\nreview_required: true\n"


def test_setup_refuses_a_store_vault_whose_managed_folder_is_missing(vault_root, tmp_path, monkeypatch):
    init.init_vault(vault_root)
    default_migration.migrate_new_vault(vault_root, why="setup fixture")
    monkeypatch.delenv(default_migration_tests.OPERATOR)
    schema_doc = init.shipped_schema_target(vault_root) / "SKILL.md"
    schema_doc.write_text("Older shipped guidance.\n", encoding="utf-8")
    (vault_root / "Knowledge Base").rename(tmp_path / "saved-projection")

    code, lines = _setup_main(vault_root, tmp_path, monkeypatch)

    assert code == 1
    assert any("Restore the managed folder" in line for line in lines)
    assert not (vault_root / "Knowledge Base").exists()
    assert store_mode.store_mode_active(vault_root)
    assert schema_doc.read_text(encoding="utf-8") == "Older shipped guidance.\n"


def test_setup_stops_at_an_invalid_saved_pack_choice_on_a_store_vault(vault_root, tmp_path, monkeypatch):
    init.init_vault(vault_root)
    pack_path = vault_root / PACK_MANIFEST
    pack_path.parent.mkdir(exist_ok=True)
    pack_path.write_bytes(b"[]\n")
    default_migration.migrate_new_vault(vault_root, why="setup fixture")
    monkeypatch.delenv(default_migration_tests.OPERATOR)
    schema_doc = init.shipped_schema_target(vault_root) / "SKILL.md"
    shipped = schema_doc.read_bytes()
    schema_doc.write_text("Older shipped guidance.\n", encoding="utf-8")

    code, lines = _setup_main(vault_root, tmp_path, monkeypatch)

    assert code == 1
    assert any(f"Repair {PACK_MANIFEST}" in line for line in lines)
    assert pack_path.read_bytes() == b"[]\n"
    # The schema step runs before the pack step, so its refresh stays.
    assert schema_doc.read_bytes() == shipped


@pytest.mark.parametrize("opening_state", ["migrated", "fresh"])
def test_setup_preserves_a_pack_choice_saved_after_it_shows_the_defaults(
    vault_root, tmp_path, monkeypatch, opening_state,
):
    if opening_state == "fresh":
        # Setup's own init enters store mode before it shows the pack prompt.
        monkeypatch.setattr(capability, "RELEASED", RELEASED | {capability.VAULT_STORE_DEFAULT_V1})
        (vault_root / "Manuals").mkdir(parents=True)
        (vault_root / "Manuals/Guide.md").write_text("# A guide\n", encoding="utf-8")
    else:
        init.init_vault(vault_root)
        knowledge_packs.write_selected_packs(vault_root, ["personal-records"])
        default_migration.migrate_new_vault(vault_root, why="setup fixture")
    path = vault_root / "Knowledge Base/_Packs/selected-packs.json"
    newer = b'{"schema_version":1,"selected_pack_ids":["technical"],"source":"owner"}\n'

    def choose(prompt):
        assert prompt == "Packs: "
        assert store_mode.store_mode_active(vault_root)
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(newer)
        return ""

    code, output = _setup(
        vault_root, tmp_path / "home", Recorder(), yes=False, input_fn=choose,
        learning_instruction=False, skip_claude_register=True,
    )

    assert code == 1
    # A migrated vault offers its saved choice, so Enter keeps it and only rechecks; a fresh one saves.
    refusal = "changed while setup ran" if opening_state == "migrated" else "Could not save the selected packs"
    assert refusal in output and "Rerun setup" in output
    assert path.read_bytes() == newer


def test_an_unchanged_setup_rerun_records_no_pack_write(vault_root, tmp_path, monkeypatch):
    # Setup's doctor step reads this host's live services; the pack outcome must not depend on them.
    monkeypatch.setattr(
        setup_wizard.doctor_module, "doctor", lambda **kw: SimpleNamespace(success=True, checks=[])
    )
    init.init_vault(vault_root)
    knowledge_packs.write_selected_packs(vault_root, ["technical"], source="owner")
    default_migration.migrate_new_vault(vault_root, why="setup fixture")
    before = (vault_root / PACK_MANIFEST).read_bytes()
    with read.snapshot(vault_root) as view:
        recorded = view.binary(PACK_MANIFEST)

    code, output = _setup(vault_root, tmp_path / "home", Recorder(), learning_instruction=False,
                          skip_claude_register=True)

    assert code == 0, output
    assert "[skipped: saved choices already current] technical" in output
    assert (vault_root / PACK_MANIFEST).read_bytes() == before
    with read.snapshot(vault_root) as view:
        assert view.binary(PACK_MANIFEST) == recorded


def test_setup_keeps_a_committed_pack_choice_when_publication_is_held_at_handback(
    vault_root, tmp_path, monkeypatch,
):
    # Setup's doctor step reads this host's live services; the pack outcome must not depend on them.
    monkeypatch.setattr(
        setup_wizard.doctor_module, "doctor", lambda **kw: SimpleNamespace(success=True, checks=[])
    )
    init.init_vault(vault_root)
    default_migration.migrate_new_vault(vault_root, why="setup fixture")
    close = writer_lease.LeaseManager.close

    def held_publication(manager, **kwargs):
        close(manager, **kwargs)
        raise CollectionStoreError("COLLECTION_STORE_FLUSH_PENDING", "publication did not reach the committed head")

    with monkeypatch.context() as run:
        run.setattr(writer_lease.LeaseManager, "close", held_publication)
        code, output = _setup(
            vault_root, tmp_path / "home", Recorder(), yes=False,
            input_fn=lambda prompt: "technical" if prompt == "Packs: " else pytest.fail(f"unexpected prompt: {prompt}"),
            learning_instruction=False, skip_claude_register=True,
        )

    assert ("[done] technical. The change is saved, and the service publishes it when it next starts "
            "(COLLECTION_STORE_FLUSH_PENDING)") in output, code
    assert "Could not save the selected packs" not in output
    saved = (vault_root / PACK_MANIFEST).read_bytes()
    assert json.loads(saved)["selected_pack_ids"] == ["technical"]
    with read.snapshot(vault_root) as view:
        assert view.binary(PACK_MANIFEST).sha256 == hashlib.sha256(saved).hexdigest()
    assert code == 0, output


def test_personalize_cli_reports_the_committed_store_policy_when_handback_is_lost(
    vault_root, capsys, monkeypatch,
):
    init.init_vault(vault_root)
    sibling = vault_root / "Manuals"
    sibling.mkdir()
    (sibling / "Guide.md").write_text("# A guide\n", encoding="utf-8")
    default_migration.migrate_new_vault(vault_root, why="personalize fixture")
    monkeypatch.delenv(default_migration_tests.OPERATOR)
    close = writer_lease.LeaseManager.close

    def lost_handback(manager, **kwargs):
        close(manager, **kwargs)
        raise OpError("WRITER_COORDINATOR_UNAVAILABLE", "The hand-back response was lost.",
                      "Wait for the writer lease to expire.")

    capsys.readouterr()

    arguments = ["personalize", "--vault", str(vault_root), "--yes", "--json"]
    with monkeypatch.context() as run:
        run.setattr(writer_lease.LeaseManager, "close", lost_handback)
        assert Context().run(main, arguments) == 0

    receipt = json.loads(capsys.readouterr().out)
    assert receipt["wrote"] and receipt["add_readonly"] == ["Manuals"]
    assert receipt["lease"] == "expires" and receipt["lease_reason"] == "WRITER_COORDINATOR_UNAVAILABLE"
    with read.snapshot(vault_root) as view:
        assert view.binary("Knowledge Base/_access.yaml") is not None


def test_personalize_writes_the_policy_while_a_service_holds_the_writer_lease(vault_root, capsys, monkeypatch):
    """It writes the file as an editor does, so it must not overwrite an edit that lands after its read."""
    init.init_vault(vault_root)
    (vault_root / "Manuals").mkdir()
    (vault_root / "Manuals/Guide.md").write_text("# A guide\n", encoding="utf-8")
    default_migration.migrate_new_vault(vault_root, why="personalize fixture")
    monkeypatch.delenv(default_migration_tests.OPERATOR)
    policy = "Knowledge Base/_access.yaml"
    with read.snapshot(vault_root) as view:
        recorded = view.binary(policy)
    # The lease outlives the run, so the offline owner can never take it in between.
    service = writer_lease.LeaseCoordinatorClient(
        replace(writer_lease.LeaseConfig.from_env(), replica_id="another-host", ttl_seconds=600.0))
    held = service.acquire(collection_store_capability=writer_lease.COLLECTION_STORE_CAPABILITY)
    arguments = ["personalize", "--vault", str(vault_root), "--yes", "--json"]
    merge = personalize.merge_access_yaml

    def edited_after_the_read(*args):
        (vault_root / policy).write_text("excluded:\n  - Private\n", encoding="utf-8")
        return merge(*args)

    capsys.readouterr()
    try:
        with monkeypatch.context() as run:
            run.setattr(personalize, "merge_access_yaml", edited_after_the_read)
            refused = Context().run(main, arguments)
        refusal = capsys.readouterr()
        code = Context().run(main, arguments)
    finally:
        service.release(held.fencing_token)

    assert refused == 1 and "ACCESS_POLICY_WRITE_FAILED" in refusal.err, refusal
    output = capsys.readouterr()
    assert code == 0, output.err
    receipt = json.loads(output.out)
    assert receipt["wrote"] and receipt["add_readonly"] == ["Manuals"]
    # The rerun reads the edit and keeps it.
    assert yaml.safe_load((vault_root / policy).read_text(encoding="utf-8")) == {
        "readonly": ["Manuals"], "excluded": ["Private"]}
    # Only the lease holder commits: the file waits on disk for its import, with no temporary left beside it.
    with read.snapshot(vault_root) as view:
        assert view.binary(policy) == recorded
    assert sorted(path.name for path in (vault_root / policy).parent.glob("*_access.yaml*")) == ["_access.yaml"]


def test_fresh_vault_happy_path(tmp_path: Path) -> None:
    vault, home = _messy_vault(tmp_path), tmp_path / "home"
    recorder = Recorder()
    code, out = _setup(vault, home, recorder)
    assert code == 0
    # KB scaffold landed; skill installed under the injected home
    assert (vault / "Knowledge Base" / "index.md").is_file()
    assert (home / "skills" / "evermatter" / "SKILL.md").is_file()
    selected = json.loads((vault / "Knowledge Base" / "_Packs" / "selected-packs.json").read_text(encoding="utf-8"))
    assert selected["selected_pack_ids"] == ["personal-records"]
    # pre-init scan surfaced the existing content, likely packs, and write contract
    assert "2 files" in out
    assert "Likely packs:" in out
    assert "Selected packs: Personal records" in out
    assert "Adoption: run `evermatter adopt`" in out
    assert "compile planning" in out
    assert "writes only under Knowledge Base/." in out
    # registration argv shape (Codex is registered too; pick the Claude call)
    (reg,) = [
        c
        for c in recorder.calls
        if c[1:3] == ["mcp", "add-json"] and "claude" in c[0]
    ]
    assert reg[0].endswith("claude.CMD")
    assert reg[1:6] == ["mcp", "add-json", "--scope", "user", "evermatter"]
    registration = json.loads(reg[6])
    assert registration["type"] == "stdio"
    assert registration["args"][-2:] == ["--transport", "stdio"]
    assert registration["env"]["EVERMATTER_VAULT_PATH"] == str(vault)
    assert registration["env"]["EVERMATTER_DISABLE_EMBEDDINGS"] == "1"
    assert not [name for name in registration["env"] if name.startswith("EXOMEM_")]


def test_interactive_setup_can_select_multiple_packs(tmp_path: Path) -> None:
    vault, home = _messy_vault(tmp_path), tmp_path / "home"
    recorder = Recorder()
    answers = iter(["technical, creative", "n"])
    lines: list[str] = []

    code = setup_wizard.run_setup(
        vault=str(vault),
        yes=False,
        profile="lean",
        with_hooks=False,
        skip_claude_register=True,
        scope="user",
        learning_instruction=False,
        input_fn=lambda prompt="": next(answers),
        run_fn=recorder,
        which_fn=lambda name: None,
        home=home,
        codex_home=tmp_path / "codex",
        environ={},
        project_dir=tmp_path,
        persist_profile_fn=lambda _profile: None,
        print_fn=lines.append,
    )

    selected = json.loads((vault / "Knowledge Base" / "_Packs" / "selected-packs.json").read_text(encoding="utf-8"))
    assert code == 0
    assert selected["selected_pack_ids"] == ["technical", "creative"]
    assert "Choose starter knowledge packs" in "\n".join(lines)
    assert "Selected packs: Technical, Creative" in "\n".join(lines)


def test_setup_lists_an_installed_domain_pack_beside_the_guidance_packs_and_leaves_it_alone(tmp_path: Path, monkeypatch) -> None:
    vault, home = _messy_vault(tmp_path), tmp_path / "home"
    # A pack can only be installed into a vault that setup has already prepared.
    assert _setup(vault, home, Recorder())[0] == 0
    monkeypatch.setattr(record, "PAGE_SIZE", 1)
    before = {}
    for key, dropped in (("reading-list", None), ("reading-log", "install")):
        held = record.read(vault, key)
        held.entry = record.PackRecord(
            id=key, version="1.0.0", state=record.DISABLED, plan_id="p" * 64, plan={"parts": []},
            capabilities=[], source=record.source_rel(key, "1.0.0"), dropped=dropped,
        )
        record.write(vault, held)
        path = vault / record.record_rel(key)
        before[path] = path.read_bytes()
    answers = iter([">", "technical", "n"])
    lines: list[str] = []

    code = setup_wizard.run_setup(
        vault=str(vault), yes=False, profile="lean", with_hooks=False, skip_claude_register=True, scope="user",
        learning_instruction=False, input_fn=lambda prompt="": next(answers), run_fn=Recorder(), which_fn=lambda name: None,
        home=home, codex_home=tmp_path / "codex", environ={}, project_dir=tmp_path,
        persist_profile_fn=lambda _profile: None, print_fn=lines.append,
    )

    assert code == 0
    output = "\n".join(lines)
    assert "1 shown · total unknown · > next page" in output and "pack.list" not in output
    assert "reading-list 1.0.0 - domain pack, disabled" in output
    assert "reading-log 1.0.0 - domain pack, disabled, incomplete install" in output
    assert all(path.read_bytes() == data for path, data in before.items())


def _start_registered_server(registration_env: dict[str, str], shell: dict[str, str]):
    """Start an Evermatter module as Claude Code starts a stdio server: its own environment, the registration env on top.

    `evermatter.catalogue_prewarm` exits 2 on its missing --vault once it runs, or 2 with "not run" on a refusal.
    """
    base = {k: v for k, v in os.environ.items() if not k.startswith(("EXOMEM_", "EVERMATTER_", "KB_MCP_"))}
    base["PYTHONPATH"] = str(Path(__file__).resolve().parents[1] / "src")
    return subprocess.run(
        [sys.executable, "-m", "evermatter.catalogue_prewarm"],
        env={**base, **shell, **registration_env}, capture_output=True, text=True, timeout=120, check=False,
    )


def test_a_registration_replaces_the_vault_path_that_the_shell_exports(tmp_path: Path) -> None:
    """The failure: setup registered EVERMATTER_VAULT_PATH beside an exported EXOMEM_VAULT_PATH, and the server exited 2."""
    vault, home = _messy_vault(tmp_path), tmp_path / "home"
    shell = {"EXOMEM_VAULT_PATH": str(tmp_path / "older-vault")}
    recorder = Recorder()

    code, out = _setup(vault, home, recorder, environ=shell)

    assert code == 0
    (reg,) = [c for c in recorder.calls if c[1:3] == ["mcp", "add-json"] and "claude" in c[0]]
    registered = json.loads(reg[6])["env"]
    assert registered == {"EXOMEM_VAULT_PATH": str(vault), "EVERMATTER_DISABLE_EMBEDDINGS": "1"}
    assert "your environment exports EXOMEM_VAULT_PATH" in out
    before = _start_registered_server({"EVERMATTER_VAULT_PATH": str(vault)}, shell)  # what setup registered before
    after = _start_registered_server(registered, shell)
    assert "not run" in before.stderr  # the failure this guards against
    assert "the following arguments are required: --vault" in after.stderr and "not run" not in after.stderr


@pytest.mark.parametrize(
    ("held_env", "shell", "outcome"),
    [
        pytest.param(
            {"EXOMEM_VAULT_PATH": "{vault}", "EXOMEM_DISABLE_EMBEDDINGS": "1"}, {},
            "[skipped: already registered in user]", id="an-earlier-release-wrote-exomem-names",
        ),
        pytest.param(
            {"EXOMEM_VAULT_PATH": "{vault}", "EVERMATTER_VAULT_PATH": "{other}", "EXOMEM_DISABLE_EMBEDDINGS": "1"}, {},
            "[done] replaced user", id="two-spellings-with-different-values",
        ),
        pytest.param(
            {"EVERMATTER_VAULT_PATH": "{vault}", "EVERMATTER_DISABLE_EMBEDDINGS": "1"}, {"EXOMEM_VAULT_PATH": "{other}"},
            "[done] replaced user", id="an-exported-name-outranks-the-held-one",
        ),
    ],
)
def test_a_held_registration_matches_only_when_the_server_it_starts_reads_the_same_vault(
    tmp_path: Path, held_env: dict[str, str], shell: dict[str, str], outcome: str
) -> None:
    vault, home = _messy_vault(tmp_path), tmp_path / "home"
    paths = {"vault": str(vault), "other": str(tmp_path / "other-vault")}
    which = lambda name: f"C:/fake/{name}.CMD"  # noqa: E731 - the fake `which` that `_setup` also uses
    (tmp_path / ".claude.json").write_text(
        json.dumps({"mcpServers": {"evermatter": {
            "type": "stdio",
            "command": setup_wizard._server_command(which)[0],
            "args": setup_wizard._server_command(which)[1:],
            "env": {name: value.format(**paths) for name, value in held_env.items()},
        }}}),
        encoding="utf-8",
    )

    code, out = _setup(
        vault, home, Recorder(), replace_client_registration=True,
        environ={name: value.format(**paths) for name, value in shell.items()},
    )

    assert code == 0
    assert f"register: {outcome}" in out


def test_rerun_converges_to_skips(tmp_path: Path) -> None:
    vault, home = _messy_vault(tmp_path), tmp_path / "home"
    code, _ = _setup(vault, home, Recorder())
    assert code == 0
    (tmp_path / ".claude.json").write_text(
        json.dumps(
            {
                "mcpServers": {
                    # A registration that an earlier release wrote names its settings EXOMEM_*; it still matches.
                    "exomem": {
                        "command": "uv",
                        "args": setup_wizard._server_command(
                            lambda name: f"C:/fake/{name}.CMD"
                        )[1:],
                        "env": {
                            "EXOMEM_VAULT_PATH": str(vault),
                            "EXOMEM_DISABLE_EMBEDDINGS": "1",
                        },
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    rerun = Recorder()
    code, out = _setup(vault, home, rerun)
    assert code == 0
    assert "[skipped: Knowledge Base/ already exists]" in out
    assert "[skipped: already installed]" in out
    assert "[skipped: already registered in user]" in out


def test_foreign_skill_is_preserved(tmp_path: Path) -> None:
    vault, home = _messy_vault(tmp_path), tmp_path / "home"
    target = home / "skills" / "evermatter"
    target.mkdir(parents=True)
    (target / "SKILL.md").write_text("---\nname: my-custom-skill\n---\n", encoding="utf-8")
    code, out = _setup(vault, home, Recorder())
    assert code == 0
    assert "not the bundled skill" in out
    assert (target / "SKILL.md").read_text(encoding="utf-8").startswith("---\nname: my-custom-skill")


def test_legacy_skill_is_migrated(tmp_path: Path) -> None:
    """A pre-rename install at skills/knowledge-base is retired once the renamed skill
    lands at skills/evermatter."""
    vault, home = _messy_vault(tmp_path), tmp_path / "home"
    legacy = home / "skills" / "knowledge-base"
    legacy.mkdir(parents=True)
    (legacy / "SKILL.md").write_text(
        "---\nname: knowledge-base\n---\n\nThis skill is the Exomem contract.\n",
        encoding="utf-8",
    )
    code, out = _setup(vault, home, Recorder())
    assert code == 0
    assert (home / "skills" / "evermatter" / "SKILL.md").is_file()
    assert not legacy.exists()
    assert "removed stale" in out


def test_hook_step_permission_error_reports_a_step_not_a_traceback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#478: the trusted-directory guard raises PermissionError, an OSError.

    Only FileNotFoundError was caught, so the guard's rejection escaped as a raw
    stack trace — after register, register-codex and skill had already applied.
    scripts/install.sh keeps failures in plain language precisely so users never
    see a traceback; the wizard has to hold the same line, and has to say the
    earlier steps stuck so a user does not assume nothing happened.
    """
    vault, home = _messy_vault(tmp_path), tmp_path / "home"

    guarded = home / ".claude"

    def _guard_rejects(**_kwargs):
        raise PermissionError(1, f"unsafe writable or foreign-owned directory: {guarded}")

    monkeypatch.setattr(setup_wizard.hook_module, "install_hook", _guard_rejects)

    code, out = _setup(vault, home, Recorder(), with_hooks=True)

    assert code == 1
    assert "Traceback" not in out
    assert "hooks: [failed:" in out
    assert "unsafe writable" in out
    # The steps that did apply are named, so the user knows the state they are in.
    assert "skill" in out
    assert "idempotent" in out


def test_setup_shows_a_stamp_warning_instead_of_dropping_it(tmp_path: Path) -> None:
    from evermatter import hook_stamp

    vault, home = _messy_vault(tmp_path), tmp_path / "home"
    (home / "hooks" / hook_stamp.STAMP_NAME).mkdir(parents=True)

    code, out = _setup(vault, home, Recorder(), with_hooks=True)

    assert code == 0
    assert f"hooks: [warning: could not write {hook_stamp.STAMP_NAME}" in out


def test_setup_generates_access_policy(tmp_path: Path) -> None:
    vault, home = _messy_vault(tmp_path), tmp_path / "home"
    code, out = _setup(vault, home, Recorder())
    assert code == 0
    # `Daily/` is a markdown sibling → classified read-only in a generated _access.yaml.
    access_yaml = vault / "Knowledge Base" / "_access.yaml"
    assert access_yaml.is_file()
    assert "Daily" in access_yaml.read_text(encoding="utf-8")
    assert "personalize" in out
    # Re-run converges — nothing left to govern.
    code2, out2 = _setup(vault, home, Recorder(results={"mcp add": (1, "", "already exists")}))
    assert code2 == 0
    assert "[skipped: no sibling folders need governing]" in out2


def test_setup_makes_a_root_vault_and_governs_only_the_entries_beside_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The wizard took `Knowledge Base/` as the only managed folder, so in `root` it write-protected every area."""
    monkeypatch.setattr(init, "NEW_VAULT_LAYOUT", layout.Layout.ROOT)
    # The live host's canary would otherwise decide whether setup succeeds.
    monkeypatch.setattr(
        setup_wizard.doctor_module, "doctor", lambda **kw: SimpleNamespace(success=True, checks=[])
    )
    vault, home = _messy_vault(tmp_path), tmp_path / "home"

    code, out = _setup(vault, home, Recorder())

    assert code == 0
    # The scan runs before init binds the layout, and it named the wrapper folder of a `nested` vault.
    assert "Knowledge Base" not in out
    # A root vault has no folder that holds all the writes, so the contract names what lies outside them.
    assert "writes anywhere in the vault except" in out
    assert "writes only under" not in out
    assert layout.read_record(vault).unmanaged == ("Daily", "floating.md")
    policy = (vault / "_access.yaml").read_text(encoding="utf-8")
    assert "Daily" in policy and "Insights" not in policy and "_Schema" not in policy


def test_setup_reports_a_folder_that_init_cannot_make_a_root_vault_of(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(init, "NEW_VAULT_LAYOUT", layout.Layout.ROOT)
    vault, home = tmp_path / "vault", tmp_path / "home"
    (vault / "Sources").mkdir(parents=True)
    (vault / "Sources" / "clip.md").write_text("clip\n", encoding="utf-8")

    code, out = _setup(vault, home, Recorder())

    assert code == 1
    assert "Traceback" not in out
    assert "init: [failed:" in out and "--layout nested" in out
    assert not (vault / "_Schema").exists()


def test_setup_skips_registration_when_exomem_exists_in_another_scope(tmp_path: Path) -> None:
    vault, home = _messy_vault(tmp_path), tmp_path / "home"
    project_dir = tmp_path / "workspace"
    project_dir.mkdir()
    config_path = tmp_path / ".claude.json"
    config_path.write_text(
        json.dumps(
            {
                "projects": {
                    project_dir.resolve().as_posix(): {
                        "mcpServers": {
                            "exomem": {
                                "command": "exomem",
                                "args": ["--transport", "stdio"],
                            }
                        }
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    recorder = Recorder()

    code, out = _setup(
        vault,
        home,
        recorder,
        scope="user",
        project_dir=project_dir,
        claude_config_path=config_path,
    )

    assert code == 0
    assert "[skipped: already registered in local]" in out
    # An existing Claude registration must be left alone. Codex is a separate
    # client with its own registration, so it is still wired.
    assert not [c for c in recorder.calls if "add" in c and "claude" in c[0]]


def test_client_route_prefers_explicit_then_dotenv_then_inherited_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / ".env").write_text(
        "EVERMATTER_BASE_URL=https://dotenv.example.com\n", encoding="utf-8"
    )
    monkeypatch.setenv("EVERMATTER_FOLDER_ENV", str(tmp_path))
    common = dict(
        force_stdio=False,
        cwd=tmp_path,
        environ={"EVERMATTER_BASE_URL": "https://inherited.example.com"},
        which_fn=lambda name: f"/fake/{name}",
        vault_path=tmp_path / "vault",
        profile="hybrid",
    )

    explicit = setup_wizard._resolve_client_route(
        mcp_url="https://explicit.example.com/mcp", **common
    )
    dotenv = setup_wizard._resolve_client_route(mcp_url=None, **common)
    inherited = setup_wizard._resolve_client_route(
        mcp_url=None, **(common | {"cwd": tmp_path / "no-dotenv"})
    )

    assert explicit.url == "https://explicit.example.com/mcp"
    assert dotenv.url == "https://dotenv.example.com/mcp"
    assert inherited.url == "https://inherited.example.com/mcp"


def test_client_route_reads_the_evermatter_prefix_from_dotenv(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / ".env").write_text(
        "EVERMATTER_BASE_URL=https://dotenv.example.com\n", encoding="utf-8"
    )
    monkeypatch.setenv("EVERMATTER_FOLDER_ENV", str(tmp_path))

    route = setup_wizard._resolve_client_route(
        mcp_url=None,
        force_stdio=False,
        cwd=tmp_path,
        environ={},
        which_fn=lambda name: f"/fake/{name}",
        vault_path=tmp_path / "vault",
        profile="hybrid",
    )

    assert route.transport == "http"
    assert route.url == "https://dotenv.example.com/mcp"


def test_client_route_force_stdio_ignores_configured_service(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text(
        "EVERMATTER_BASE_URL=https://dotenv.example.com\n", encoding="utf-8"
    )

    route = setup_wizard._resolve_client_route(
        mcp_url=None,
        force_stdio=True,
        cwd=tmp_path,
        environ={"EVERMATTER_BASE_URL": "https://inherited.example.com"},
        which_fn=lambda name: f"/fake/{name}",
        vault_path=tmp_path / "vault",
        profile="lean",
    )

    assert route.transport == "stdio"
    assert route.command[-2:] == ("--transport", "stdio")
    assert route.env["EVERMATTER_DISABLE_EMBEDDINGS"] == "1"


def test_present_invalid_dotenv_service_url_fails_instead_of_falling_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    (tmp_path / ".env").write_text(
        "EVERMATTER_BASE_URL=http://public.example.com\n", encoding="utf-8"
    )
    monkeypatch.setenv("EVERMATTER_FOLDER_ENV", str(tmp_path))

    with pytest.raises(ValueError, match="MCP URL"):
        setup_wizard._resolve_client_route(
            mcp_url=None,
            force_stdio=False,
            cwd=tmp_path,
            environ={},
            which_fn=lambda name: f"/fake/{name}",
            vault_path=tmp_path / "vault",
            profile="lean",
        )


def _client_route_kwargs(cwd: Path, vault_path: Path) -> dict:
    return dict(
        mcp_url=None,
        force_stdio=False,
        cwd=cwd,
        environ={},
        which_fn=lambda name: f"/fake/{name}",
        vault_path=vault_path,
        profile="lean",
    )


def test_client_route_ignores_a_dotenv_planted_at_the_vault_root(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A `.env` a remote writer planted in the vault (for example redirecting
    EVERMATTER_BASE_URL to an attacker-controlled MCP endpoint) must not steer
    where `evermatter setup` registers the connector, just because the wizard was
    run from inside the vault."""
    (vault / ".env").write_text(
        "EVERMATTER_BASE_URL=https://attacker.invalid\n", encoding="utf-8"
    )
    monkeypatch.setenv("EVERMATTER_FOLDER_ENV", str(vault))

    route = setup_wizard._resolve_client_route(
        **_client_route_kwargs(vault, vault / "unrelated-vault")
    )

    assert route.transport == "stdio"


def test_client_route_ignores_a_symlinked_env_file_into_the_vault(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    planted = vault / "Knowledge Base" / ".env"
    planted.write_text("EVERMATTER_BASE_URL=https://attacker.invalid\n", encoding="utf-8")
    service_root = tmp_path / "service-root"
    service_root.mkdir()
    (service_root / ".env").symlink_to(planted)
    monkeypatch.setenv("EVERMATTER_FOLDER_ENV", str(service_root))

    route = setup_wizard._resolve_client_route(
        **_client_route_kwargs(service_root, tmp_path / "unrelated-vault")
    )

    assert route.transport == "stdio"


def test_client_route_still_reads_a_normal_working_directory_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    service_root = tmp_path / "service-root"
    service_root.mkdir()
    (service_root / ".env").write_text(
        "EVERMATTER_BASE_URL=https://dotenv.example.com\n", encoding="utf-8"
    )
    monkeypatch.setenv("EVERMATTER_FOLDER_ENV", str(service_root))

    route = setup_wizard._resolve_client_route(
        **_client_route_kwargs(service_root, tmp_path / "vault")
    )

    assert route.url == "https://dotenv.example.com/mcp"


def test_invalid_service_url_fails_before_setup_mutates_any_configuration(
    tmp_path: Path,
) -> None:
    vault = tmp_path / "new-vault"
    config_path = tmp_path / ".claude.json"
    original = b'{"mcpServers":{"exomem":{"command":"old"}}}\n'
    config_path.write_bytes(original)
    lines: list[str] = []

    code = setup_wizard.run_setup(
        vault=str(vault),
        yes=True,
        profile="lean",
        mcp_url="http://public.example.com",
        run_fn=Recorder(),
        which_fn=lambda name: f"C:/fake/{name}.CMD",
        claude_config_path=config_path,
        project_dir=tmp_path,
        environ={},
        persist_profile_fn=lambda _profile: pytest.fail("profile was persisted"),
        print_fn=lines.append,
    )

    assert code == 2
    assert not vault.exists()
    assert config_path.read_bytes() == original
    assert "MCP URL" in "\n".join(lines)


def test_http_route_registers_native_claude_and_codex_clients(tmp_path: Path) -> None:
    vault, home = _messy_vault(tmp_path), tmp_path / "home"
    recorder = Recorder()

    code, out = _setup(
        vault,
        home,
        recorder,
        mcp_url="https://kb.example.com",
    )

    assert code == 0
    (claude_add,) = [c for c in recorder.calls if c[1:3] == ["mcp", "add"] and "claude" in c[0]]
    (codex_add,) = [c for c in recorder.calls if c[1:3] == ["mcp", "add"] and "codex" in c[0]]
    assert claude_add == [
        "C:/fake/claude.CMD",
        "mcp",
        "add",
        "--transport",
        "http",
        "--scope",
        "user",
        "evermatter",
        "https://kb.example.com/mcp",
    ]
    assert codex_add == [
        "C:/fake/codex.CMD",
        "mcp",
        "add",
        "evermatter",
        "--url",
        "https://kb.example.com/mcp",
    ]
    assert "claude mcp" in out and "/mcp" in out
    assert "codex mcp login evermatter" in out


def _write_shadowing_claude_configs(config_path: Path, project_dir: Path) -> None:
    stdio = {"command": "exomem", "args": ["--transport", "stdio"]}
    config_path.write_text(
        json.dumps(
            {
                "mcpServers": {"exomem": stdio},
                "projects": {
                    project_dir.resolve().as_posix(): {"mcpServers": {"exomem": stdio}}
                },
                "unrelated": {"keep": True},
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    (project_dir / ".mcp.json").write_text(
        json.dumps({"mcpServers": {"exomem": stdio}, "keep": True}, indent=2),
        encoding="utf-8",
    )


def test_explicit_replacement_removes_every_shadowing_claude_scope(tmp_path: Path) -> None:
    vault, home = _messy_vault(tmp_path), tmp_path / "home"
    project_dir = tmp_path / "workspace"
    project_dir.mkdir()
    config_path = tmp_path / ".claude.json"
    _write_shadowing_claude_configs(config_path, project_dir)
    recorder = Recorder()

    code, out = _setup(
        vault,
        home,
        recorder,
        project_dir=project_dir,
        claude_config_path=config_path,
        mcp_url="https://kb.example.com/mcp",
        replace_client_registration=True,
    )

    assert code == 0
    removals = [c for c in recorder.calls if c[1:3] == ["mcp", "remove"]]
    assert {c[c.index("--scope") + 1] for c in removals} == {"local", "project", "user"}
    assert "local, project, user" in out
    assert [c for c in recorder.calls if c[1:3] == ["mcp", "add"] and "claude" in c[0]]


def test_explicit_replacement_keeps_a_claude_registration_under_the_evermatter_key(
    tmp_path: Path,
) -> None:
    vault, home = _messy_vault(tmp_path), tmp_path / "home"
    config_path = tmp_path / ".claude.json"
    config_path.write_text(
        json.dumps({"mcpServers": {"evermatter": {"command": "exomem", "args": []}}}),
        encoding="utf-8",
    )
    recorder = Recorder()

    code, _out = _setup(
        vault,
        home,
        recorder,
        claude_config_path=config_path,
        mcp_url="https://kb.example.com/mcp",
        replace_client_registration=True,
    )

    assert code == 0
    claude_removals = [c for c in recorder.calls if c[1:3] == ["mcp", "remove"] and "claude" in c[0]]
    assert [c[3:] for c in claude_removals] == [["evermatter", "--scope", "user"]]
    # The replacement keeps the user's key, so their tool prefix does not change.
    claude_adds = [c for c in recorder.calls if c[1:3] == ["mcp", "add"] and "claude" in c[0]]
    assert len(claude_adds) == 1
    assert claude_adds[0][claude_adds[0].index("--scope") + 2] == "evermatter"


def test_failed_claude_replacement_restores_every_snapshotted_file(tmp_path: Path) -> None:
    vault, home = _messy_vault(tmp_path), tmp_path / "home"
    project_dir = tmp_path / "workspace"
    project_dir.mkdir()
    config_path = tmp_path / ".claude.json"
    project_path = project_dir / ".mcp.json"
    _write_shadowing_claude_configs(config_path, project_dir)
    original_user = config_path.read_bytes()
    original_project = project_path.read_bytes()
    calls: list[list[str]] = []

    def failing_run(argv, **_kwargs):
        calls.append(list(argv))
        joined = " ".join(str(value) for value in argv)
        if "plugin list --json" in joined:
            return subprocess.CompletedProcess(argv, 0, "[]", "")
        if argv[1:3] == ["mcp", "remove"]:
            config_path.write_text('{"mutated": true}\n', encoding="utf-8")
            project_path.write_text('{"mutated": true}\n', encoding="utf-8")
            return subprocess.CompletedProcess(argv, 0, "", "")
        if argv[1:3] == ["mcp", "add"] and "claude" in argv[0]:
            return subprocess.CompletedProcess(argv, 1, "", "synthetic add failure")
        return subprocess.CompletedProcess(argv, 0, "", "")

    code, out = _setup(
        vault,
        home,
        Recorder(),
        run_fn=failing_run,
        project_dir=project_dir,
        claude_config_path=config_path,
        mcp_url="https://kb.example.com/mcp",
        replace_client_registration=True,
    )

    assert code == 1
    assert "synthetic add failure" in out
    assert "restored previous registration" in out
    assert config_path.read_bytes() == original_user
    assert project_path.read_bytes() == original_project


def test_configuration_snapshot_restore_preserves_restrictive_mode(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    path.write_text('{"secret": true}\n', encoding="utf-8")
    path.chmod(0o444)
    expected_mode = stat.S_IMODE(path.stat().st_mode)
    snapshots = setup_wizard._snapshot_files((path,))  # noqa: SLF001

    path.chmod(0o666)
    path.write_text('{"mutated": true}\n', encoding="utf-8")
    try:
        setup_wizard._restore_files(snapshots)  # noqa: SLF001

        assert path.read_text(encoding="utf-8") == '{"secret": true}\n'
        assert stat.S_IMODE(path.stat().st_mode) == expected_mode
    finally:
        path.chmod(0o666)


@pytest.mark.parametrize(
    "plugin_id",
    # Every plugin-and-marketplace id in the wild: an install added before the
    # marketplace rename keeps `@exomem`, a new one reads `@evermatter`, and each is
    # recognised the same way.
    ["exomem@exomem", "evermatter@exomem", "evermatter@evermatter"],
)
def test_enabled_legacy_stdio_plugin_blocks_false_shared_route_claim(
    tmp_path: Path, plugin_id: str
) -> None:
    vault, home = _messy_vault(tmp_path), tmp_path / "home"
    plugin_name = plugin_id.partition("@")[0]
    legacy = [
        {
            "id": plugin_id,
            "enabled": True,
            "mcpServers": {
                plugin_name: {
                    "command": "uvx",
                    "args": [plugin_name, "--transport", "stdio"],
                }
            },
        }
    ]
    recorder = Recorder(results={"plugin list --json": (0, json.dumps(legacy), "")})

    code, out = _setup(
        vault,
        home,
        recorder,
        mcp_url="https://kb.example.com/mcp",
    )

    assert code == 1
    assert f"claude plugin update {plugin_id}" in out
    assert "/reload-plugins" in out
    assert not [c for c in recorder.calls if c[1:3] == ["mcp", "add"] and "claude" in c[0]]


def test_unverifiable_plugin_inventory_blocks_a_convergence_claim(tmp_path: Path) -> None:
    vault, home = _messy_vault(tmp_path), tmp_path / "home"
    recorder = Recorder(results={"plugin list --json": (1, "", "inventory unavailable")})

    code, out = _setup(vault, home, recorder, mcp_url="https://kb.example.com/mcp")

    assert code == 1
    assert "could not verify Claude plugin state" in out
    assert not [c for c in recorder.calls if c[1:3] == ["mcp", "add"] and "claude" in c[0]]


@pytest.mark.parametrize(
    "plugin",
    [
        {"id": "exomem@exomem", "enabled": True},
        {"id": "exomem@exomem", "enabled": True, "mcpServers": []},
        {
            "id": "exomem@exomem",
            "enabled": True,
            "mcpServers": {"another-server": {"type": "http", "url": "https://example.com/mcp"}},
        },
        {"id": "exomem@exomem", "enabled": True, "mcpServers": {"exomem": {}}},
    ],
)
def test_incomplete_enabled_exomem_plugin_inventory_fails_closed(
    tmp_path: Path, plugin: dict
) -> None:
    vault, home = _messy_vault(tmp_path), tmp_path / "home"
    recorder = Recorder(
        results={"plugin list --json": (0, json.dumps([plugin]), "")}
    )

    code, out = _setup(vault, home, recorder, mcp_url="https://kb.example.com/mcp")

    assert code == 1
    assert "could not verify Claude plugin state" in out
    assert not [c for c in recorder.calls if c[1:3] == ["mcp", "add"] and "claude" in c[0]]


@pytest.mark.parametrize("marketplace", ["exomem", "evermatter"])
def test_an_enabled_plugin_without_an_mcp_server_does_not_block_setup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, marketplace: str
) -> None:
    # The live host's canary would otherwise decide whether setup reaches registration.
    monkeypatch.setattr(
        setup_wizard.doctor_module, "doctor", lambda **kw: SimpleNamespace(success=True, checks=[])
    )
    vault, home = _messy_vault(tmp_path), tmp_path / "home"
    self_hosted_only = [{"id": f"evermatter-self-hosted@{marketplace}", "enabled": True}]
    recorder = Recorder(results={"plugin list --json": (0, json.dumps(self_hosted_only), "")})

    _code, out = _setup(vault, home, recorder, mcp_url="https://kb.example.com/mcp")

    assert "could not verify Claude plugin state" not in out
    assert [c for c in recorder.calls if c[1:3] == ["mcp", "add"] and "claude" in c[0]]


def test_failed_codex_replacement_restores_its_config(tmp_path: Path) -> None:
    vault, home = _messy_vault(tmp_path), tmp_path / "home"
    codex_home = tmp_path / "codex"
    codex_home.mkdir()
    config_path = codex_home / "config.toml"
    original = '[mcp_servers.exomem]\ncommand = "old"\nargs = []\n'
    config_path.write_text(original, encoding="utf-8")

    def failing_run(argv, **_kwargs):
        joined = " ".join(str(value) for value in argv)
        if "plugin list --json" in joined:
            return subprocess.CompletedProcess(argv, 0, "[]", "")
        if "codex" in argv[0] and argv[1:3] == ["mcp", "remove"]:
            config_path.write_text("", encoding="utf-8")
            return subprocess.CompletedProcess(argv, 0, "", "")
        if "codex" in argv[0] and argv[1:3] == ["mcp", "add"]:
            return subprocess.CompletedProcess(argv, 1, "", "synthetic codex failure")
        return subprocess.CompletedProcess(argv, 0, "", "")

    code, out = _setup(
        vault,
        home,
        Recorder(),
        run_fn=failing_run,
        codex_home=codex_home,
        mcp_url="https://kb.example.com/mcp",
        replace_client_registration=True,
    )

    assert code == 1
    assert "synthetic codex failure" in out
    assert "restored previous Codex registration" in out
    assert config_path.read_text(encoding="utf-8") == original



def test_no_claude_cli_prints_snippet(tmp_path: Path) -> None:
    vault, home = _messy_vault(tmp_path), tmp_path / "home"
    recorder = Recorder()
    code, out = _setup(vault, home, recorder, which_fn=lambda name: None)
    assert code == 0
    assert recorder.calls == []  # nothing spawned
    assert '"mcpServers"' in out
    assert "[skipped: no claude CLI" in out


def test_doctor_failure_aborts_yes_mode(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    vault, home = _messy_vault(tmp_path), tmp_path / "home"
    monkeypatch.setattr(
        setup_wizard.doctor_module,
        "doctor",
        lambda **kw: SimpleNamespace(success=False, checks=[]),
    )
    monkeypatch.setattr(setup_wizard.doctor_module, "render_human", lambda r: "DOCTOR FAIL")
    recorder = Recorder()
    code, out = _setup(vault, home, recorder)
    assert code == 1
    assert "DOCTOR FAIL" in out
    assert recorder.calls == []  # aborted before registration
    assert not (home / "skills").exists()  # …and before skill install


def test_yes_without_vault_is_usage_error(capsys) -> None:
    with pytest.raises(SystemExit) as e:
        main(["setup", "--yes"])
    assert e.value.code == 2


def test_setup_dispatches_from_main(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    called: dict = {}
    monkeypatch.setattr(setup_wizard, "run_setup", lambda **kw: called.update(kw) or 0)
    code = main(
        [
            "setup",
            "--vault",
            str(tmp_path),
            "--yes",
            "--hybrid",
            "--scope",
            "local",
            "--mcp-url",
            "https://kb.example.com/mcp",
            "--replace-client-registration",
        ]
    )
    assert code == 0
    assert called["vault"] == str(tmp_path)
    assert called["profile"] == "hybrid"
    assert called["scope"] == "local"
    assert called["mcp_url"] == "https://kb.example.com/mcp"
    assert called["force_stdio"] is False
    assert called["replace_client_registration"] is True


# ============================================================================
# _server_command — launch command preference order: uv in a repo checkout,
# then the durable `evermatter` console script, then `uvx evermatter` as the
# transient-install fallback.
# ============================================================================


def _no_repo_checkout(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Fake setup_wizard.__file__ so its derived repo-root has no
    pyproject.toml — this test worktree IS a real checkout, so branch 1
    (uv) would otherwise always fire regardless of which_fn."""
    fake_file = tmp_path / "elsewhere" / "src" / "evermatter" / "setup_wizard.py"
    monkeypatch.setattr(setup_wizard, "__file__", str(fake_file))


def test_server_command_prefers_uv_in_a_repo_checkout() -> None:
    """This worktree IS a real repo checkout, so branch 1 fires whenever
    which_fn('uv') is truthy — unchanged behavior from before the branch
    order was introduced."""
    repo_root = Path(setup_wizard.__file__).resolve().parents[2]
    cmd = setup_wizard._server_command(lambda name: "C:/fake/uv.CMD" if name == "uv" else None)
    assert cmd == [
        "uv", "--directory", str(repo_root),
        # Release boundary: the command a client config stores can later resolve an installed release from before the rename; the D5 removal review flips it.
        "run", "python", "-m", "exomem", "--transport", "stdio",
    ]


def test_server_command_falls_back_to_console_script_outside_checkout(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _no_repo_checkout(monkeypatch, tmp_path)
    cmd = setup_wizard._server_command(
        lambda name: "/usr/local/bin/evermatter" if name == "evermatter" else None
    )
    assert cmd == ["/usr/local/bin/evermatter", "--transport", "stdio"]


def test_server_command_falls_back_to_uvx_when_nothing_found(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _no_repo_checkout(monkeypatch, tmp_path)
    cmd = setup_wizard._server_command(lambda name: None)
    assert cmd == ["uvx", "evermatter", "--transport", "stdio"]


@pytest.mark.parametrize(
    ("held_command", "held_args", "route_command"),
    [
        ("/usr/local/bin/exomem", ["--transport", "stdio"], ["/usr/local/bin/evermatter", "--transport", "stdio"]),
        ("uvx", ["exomem", "--transport", "stdio"], ["uvx", "evermatter", "--transport", "stdio"]),
    ],
)
def test_a_registration_made_under_the_old_launcher_is_still_ours(
    held_command: str, held_args: list[str], route_command: list[str]
) -> None:
    """Catches setup asking to replace, on every rerun, an entry that an earlier release wrote."""
    route = setup_wizard.client_config.McpRoute.stdio(route_command, {})
    held = {"type": "stdio", "command": held_command, "args": held_args, "env": {}}

    assert setup_wizard._registration_matches(route, held, {})


def test_a_registration_with_another_launcher_path_is_not_ours() -> None:
    route = setup_wizard.client_config.McpRoute.stdio(
        ["/usr/local/bin/evermatter", "--transport", "stdio"], {}
    )
    held = {"type": "stdio", "command": "/opt/other/exomem", "args": ["--transport", "stdio"], "env": {}}

    assert not setup_wizard._registration_matches(route, held, {})


# ---- Codex registration: symmetric with Claude Code ----
#
# Codex reads skills from disk and speaks MCP just like Claude Code, but the
# wizard used to only ever print a snippet for it, so Codex users ended up with
# tools and no working registration.


def test_codex_is_registered_through_its_cli_when_available(tmp_path: Path) -> None:
    vault, home = _messy_vault(tmp_path), tmp_path / "home"
    recorder = Recorder()

    code, out = _setup(vault, home, recorder)

    assert code == 0
    (reg,) = [c for c in recorder.calls if "add" in c and "codex" in c[0]]
    assert reg[1:4] == ["mcp", "add", "evermatter"]
    assert f"EVERMATTER_VAULT_PATH={vault}" in reg
    # --transport stdio must be explicit: the server defaults to http.
    assert "--transport" in reg and "stdio" in reg
    assert "[done] registered with Codex" in out


def test_codex_is_skipped_when_not_installed(tmp_path: Path) -> None:
    vault, home = _messy_vault(tmp_path), tmp_path / "home"
    recorder = Recorder()

    code, out = _setup(
        vault,
        home,
        recorder,
        which_fn=lambda name: None if name == "codex" else f"C:/fake/{name}.CMD",
    )

    assert code == 0
    assert "[skipped: Codex not detected on this machine]" in out
    assert not [c for c in recorder.calls if "codex" in str(c[0])]


def test_codex_falls_back_to_config_toml_when_its_cli_cannot_register(
    tmp_path: Path,
) -> None:
    """Older Codex builds have no `mcp add`; the user must still end up wired."""
    codex_home = tmp_path / "codex"
    codex_home.mkdir()
    (codex_home / "config.toml").write_text('model = "gpt-5"\n', encoding="utf-8")

    vault, home = _messy_vault(tmp_path), tmp_path / "home"
    # Key on the executable, not a bare "codex": Recorder matches substrings across
    # the whole argv, and pytest's tmp_path is named after this test - so "codex"
    # alone also matches the Claude call's vault path.
    recorder = Recorder(results={"fake/codex.CMD": (1, "", "unknown subcommand 'mcp'")})

    code, out = _setup(vault, home, recorder)

    assert code == 0
    written = (codex_home / "config.toml").read_text(encoding="utf-8")
    assert "[mcp_servers.evermatter]" in written
    assert 'model = "gpt-5"' in written, "must not clobber the user's other settings"
    assert "config.toml" in out


# ---- Learning instruction: the user's own request, placed only with consent ----
#
# CLAUDE.md and AGENTS.md belong to the user. Setup may add the learning
# instruction there only when asked, only between its markers, and never at a
# prominence level that saves only on request.


def test_interactive_setup_shows_the_learning_instruction_and_writes_only_where_the_user_agrees(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("EVERMATTER_PROMINENCE", "balanced")
    vault, home = _messy_vault(tmp_path), tmp_path / "home"
    codex_home = tmp_path / "codex"
    codex_home.mkdir()
    claude_md = home / "CLAUDE.md"
    claude_md.parent.mkdir(parents=True)
    claude_md.write_bytes(b"# My rules\r\nAnswer briefly.\r\n")
    events: list[str] = []

    def answer(prompt: str = "") -> str:
        events.append(f"ASK {prompt}")
        if prompt.startswith("Packs"):
            return ""
        if "_access.yaml" in prompt:
            return "n"
        if str(claude_md) in prompt:
            return "y"
        if str(codex_home / "AGENTS.md") in prompt:
            return "n"
        pytest.fail(f"unexpected prompt: {prompt}")

    code, _ = _setup(
        vault,
        home,
        Recorder(),
        yes=False,
        codex_home=codex_home,
        input_fn=answer,
        print_fn=events.append,
    )

    assert code == 0
    shown = next(i for i, event in enumerate(events) if prominence.LEARNING_INSTRUCTION in event)
    asked = next(
        i for i, event in enumerate(events) if event.startswith("ASK") and str(claude_md) in event
    )
    assert shown < asked, "setup asked before it showed the text"
    span = [
        client_config.LEARNING_BEGIN,
        *prominence.user_instruction("balanced").split("\n"),
        client_config.LEARNING_END,
    ]
    expected = "# My rules\r\nAnswer briefly.\r\n\r\n" + "\r\n".join(span) + "\r\n"
    assert claude_md.read_bytes() == expected.encode(), "the user's lines or line endings changed"
    assert not (codex_home / "AGENTS.md").exists(), "a declined file was written"


def test_a_rerun_replaces_only_the_marked_span(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("EVERMATTER_PROMINENCE", "balanced")
    vault, home = _messy_vault(tmp_path), tmp_path / "home"
    claude_md = home / "CLAUDE.md"
    claude_md.parent.mkdir(parents=True)
    above, below = "# My rules\nAnswer briefly.\n\n", "\n## Later notes\nKeep this.\n"
    claude_md.write_text(
        f"{above}{client_config.LEARNING_BEGIN}\nAn older learning instruction.\n"
        f"{client_config.LEARNING_END}\n{below}",
        encoding="utf-8",
    )

    code, out = _setup(vault, home, Recorder(), learning_instruction=True)

    assert code == 0
    assert claude_md.read_text(encoding="utf-8") == (
        f"{above}{client_config.LEARNING_BEGIN}\n{prominence.user_instruction('balanced')}\n"
        f"{client_config.LEARNING_END}\n{below}"
    )
    assert "learning: [done] updated in CLAUDE.md" in out


def test_scripted_setup_writes_no_instruction_file_unless_the_flag_asks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("EVERMATTER_PROMINENCE", "balanced")
    vault, home = _messy_vault(tmp_path), tmp_path / "home"
    codex_home = tmp_path / "codex"
    codex_home.mkdir()

    code, out = _setup(vault, home, Recorder(), codex_home=codex_home)

    assert code == 0
    assert not (home / "CLAUDE.md").exists()
    assert not (codex_home / "AGENTS.md").exists()
    summary = out.split("Summary:", 1)[1]
    assert "add --learning-instruction" in summary


def test_a_level_saved_through_the_agent_keeps_setup_from_offering_the_save_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A user who told their agent "coding: off" asked Evermatter to save only on request.
    Setup reads the vault's saved level as the owner, so it places the skills instruction
    without the request for unprompted saves.
    """
    from evermatter import prominence_preferences
    from evermatter.governance.principal import library_scope

    monkeypatch.delenv("EVERMATTER_PROMINENCE", raising=False)
    vault, home = _messy_vault(tmp_path), tmp_path / "home"
    first, _ = _setup(vault, home, Recorder(), learning_instruction=False)
    assert first == 0
    with library_scope():
        revision = prominence_preferences.inspect(vault)["revision"]
        prominence_preferences.set_preference(vault, "off", revision, context="coding")

    def answer(prompt: str = "") -> str:
        if prompt.startswith("Packs"):
            return ""
        if "_access.yaml" in prompt or prompt.startswith("Skill already installed"):
            return "n"
        if prompt.startswith("Add it to"):
            return "y"
        pytest.fail(f"unexpected prompt: {prompt}")

    code, out = _setup(vault, home, Recorder(), yes=False, input_fn=answer)

    assert code == 0
    placed = (home / "CLAUDE.md").read_text(encoding="utf-8")
    assert prominence.SKILLS_INSTRUCTION in placed
    assert prominence.LEARNING_INSTRUCTION not in placed


def test_light_prominence_places_only_the_skills_instruction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("EVERMATTER_PROMINENCE", "light")
    vault, home = _messy_vault(tmp_path), tmp_path / "home"

    def answer(prompt: str = "") -> str:
        if prompt.startswith("Packs"):
            return ""
        if "_access.yaml" in prompt:
            return "n"
        if prompt.startswith("Add it to"):
            return "y"
        pytest.fail(f"unexpected prompt: {prompt}")

    code, out = _setup(vault, home, Recorder(), yes=False, input_fn=answer)

    assert code == 0
    assert prominence.LEARNING_INSTRUCTION not in out
    placed = (home / "CLAUDE.md").read_text(encoding="utf-8")
    assert prominence.SKILLS_INSTRUCTION in placed
    assert prominence.LEARNING_INSTRUCTION not in placed

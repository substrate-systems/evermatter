"""`evermatter init` creates a `root` vault, with a layout record and the registry's areas at the vault root.

The CLI runs in a subprocess for the product default, because the suite pins fixture vaults to
`nested`; the rest call `init_vault` with the layout they test.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from evermatter import cell_init, commands, init, layout, note_types
from evermatter.__main__ import _COMMANDS, _init_main
from evermatter.governance.principal import library_scope
from evermatter.layout import Layout, LayoutError
from evermatter.vault import WikilinkResolver

KB = "Knowledge Base"
UNIT = "## Observations\n\n- [finding] The runbook lists the restart order.\n"


def _record(vault: Path) -> dict:
    return yaml.safe_load((vault / "_Schema" / "vault-layout.yaml").read_text(encoding="utf-8"))


def _exomem(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "evermatter", *args],
        capture_output=True,
        text=True,
        timeout=150,
        env={**os.environ, "EVERMATTER_DISABLE_EMBEDDINGS": "1"},
        check=False,
    )


def test_the_cli_gives_a_root_vault_by_default_and_its_notes_share_one_namespace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A new vault has no wrapper folder, status reports `root`, and titles that differ only in case number across areas."""
    vault = tmp_path / "fresh"

    made = _exomem("init", "--vault", str(vault))
    assert made.returncode == 0, made.stderr
    assert _record(vault) == {"layout": "root", "unmanaged": []}
    assert not (vault / KB).exists()
    assert (vault / "Insights").is_dir() and (vault / "Entities" / "Concepts").is_dir()
    status = _exomem("status", "--json", "--vault", str(vault))
    assert status.returncode == 0, status.stderr
    assert json.loads(status.stdout)["layout"]["layout"] == "root"

    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(vault))
    pages = []
    for title, kind in (("Churn cause", "procedure"), ("churn cause", "insight"), ("Churn cause", "insight")):
        saved = _exomem("create-note", "--json", "--content", UNIT, "--title", title, "--response-detail", "full",
                        "--field", f"note_type={kind}", "--field", "status=draft")
        assert saved.returncode == 0, saved.stdout + saved.stderr
        pages.append(json.loads(saved.stdout)["data"]["path"])
    layout.bind(vault)
    assert pages == ["Procedures/Churn cause.md", "Insights/churn cause (2).md", "Insights/Churn cause (3).md"]
    resolver = WikilinkResolver(vault)
    for page in pages:
        found = resolver.obsidian_match(Path(page).stem)
        assert found is not None and found.path == page
    assert not (vault / KB).exists()


def test_layout_nested_keeps_the_wrapper_shape(tmp_path: Path) -> None:
    vault = tmp_path / "wrapped"

    assert _init_main(["--vault", str(vault), "--layout", "nested"]) == 0

    assert (vault / KB / "index.md").is_file() and (vault / KB / "Notes" / "Insights").is_dir()
    assert not (vault / "_Schema").exists()
    assert layout.of(vault) is Layout.NESTED


def test_the_folders_init_creates_are_the_registrys_areas(tmp_path: Path) -> None:
    """`init` kept its own list once, and the area added to the pack after it was never created."""
    vault = tmp_path / "areas"

    init.init_vault(vault, initialize_state=False, vault_layout="root")

    top = {path.name for path in vault.iterdir() if path.is_dir() and not path.name.startswith(".")}
    compiled = layout.load_registry(vault).areas
    held_apart = {
        note_types.folder_below_notes(note_type.folder)[0]
        for note_type in note_types.shipped()
        if note_type.folder is not None and not note_types.compiled(note_type)
    }
    shipped_folders = {path.name for path in init._SCAFFOLD.iterdir() if path.is_dir()} - {note_types.NOTES_FOLDER}
    assert top == compiled | held_apart | shipped_folders


def test_entries_the_folder_already_holds_are_listed_as_unmanaged(tmp_path: Path) -> None:
    vault = tmp_path / "obsidian"
    for name in ("Daily", ".obsidian", "_Imports"):
        (vault / name).mkdir(parents=True)
    (vault / "todo.txt").write_text("buy milk\n", encoding="utf-8")

    init.init_vault(vault, initialize_state=False, vault_layout="root")

    assert _record(vault) == {"layout": "root", "unmanaged": ["Daily", "todo.txt"]}


def test_an_entry_that_carries_a_name_init_creates_is_refused_before_anything_is_written(tmp_path: Path) -> None:
    """A folder `insights` would be hidden as unmanaged or overwritten by the scaffold; both lose the user's files."""
    vault = tmp_path / "clash"
    (vault / "insights").mkdir(parents=True)
    (vault / "index.md").write_text("my index\n", encoding="utf-8")

    with pytest.raises(LayoutError) as refused:
        init.init_vault(vault, initialize_state=False, vault_layout="root")

    assert refused.value.code == "INIT_NAME_TAKEN"
    assert "insights" in refused.value.message and "index.md" in refused.value.message
    assert sorted(path.name for path in vault.iterdir()) == ["index.md", "insights"]


@pytest.mark.parametrize(
    ("name", "is_folder"),
    [
        ("_trash", True),  # machinery folder: `op_delete` would write into it and `recover_from_trash` would refuse
        ("Records", True),  # collection layer: a `record_memory` create would refuse as outside the governed vault
        ("_compiled", True),  # a vault-canonical family of the reserved-path registry
        ("_access.yaml", False),  # the access file would be read as the vault's policy
    ],
)
def test_an_entry_that_carries_a_name_the_product_owns_is_refused_not_listed(
    tmp_path: Path, name: str, is_folder: bool
) -> None:
    """Listed as unmanaged, such a name stays outside the managed root and the product then writes into it or refuses its own feature."""
    vault = tmp_path / "owned"
    vault.mkdir()
    if is_folder:
        (vault / name).mkdir()
    else:
        (vault / name).write_text("readonly: []\n", encoding="utf-8")

    with pytest.raises(LayoutError) as refused:
        init.init_vault(vault, initialize_state=False, vault_layout="root")

    assert refused.value.code == "INIT_NAME_TAKEN"
    assert name in refused.value.message
    assert "--layout nested" in refused.value.remediation
    assert [path.name for path in vault.iterdir()] == [name]


def test_init_never_converts_a_vault(tmp_path: Path) -> None:
    for existing, other in (("nested", "root"), ("root", "nested")):
        vault = tmp_path / existing
        init.init_vault(vault, initialize_state=False, vault_layout=existing)

        with pytest.raises(LayoutError) as conflict:
            init.init_vault(vault, initialize_state=False, vault_layout=other)
        with pytest.raises(FileExistsError):
            init.init_vault(vault, initialize_state=False)

        assert conflict.value.code == "LAYOUT_CONFLICT"
        assert layout.of(vault).value == existing
        assert (vault / KB).exists() is (existing == "nested")


def test_each_command_that_an_init_refusal_names_is_one_the_cli_parses(tmp_path: Path) -> None:
    """A remedy that names a command which does not exist sends the person to a usage error."""
    clash = tmp_path / "clash"
    (clash / "insights").mkdir(parents=True)
    wrapped = tmp_path / "wrapped"
    init.init_vault(wrapped, initialize_state=False, vault_layout="nested")
    with pytest.raises(LayoutError) as taken:
        init.init_vault(clash, initialize_state=False, vault_layout="root")
    with pytest.raises(LayoutError) as conflict:
        init.init_vault(wrapped, initialize_state=False, vault_layout="root")

    for remedy in (taken.value.remediation, conflict.value.remediation):
        named = re.search(r"`evermatter ([^`]+)`", remedy)
        assert named is not None, remedy
        command, *arguments = named.group(1).split()
        with pytest.raises(SystemExit) as parsed:
            _COMMANDS[command]([*arguments, "--help"])
        assert parsed.value.code == 0, named.group(0)


def test_a_schema_folder_at_the_root_without_a_record_is_a_vault_whose_layout_init_cannot_read(tmp_path: Path) -> None:
    vault = tmp_path / "unrecorded"
    (vault / "_Schema").mkdir(parents=True)

    with pytest.raises(LayoutError) as refused:
        init.init_vault(vault, initialize_state=False)

    assert refused.value.code == "LAYOUT_RECORD_MISSING"
    assert not (vault / "_Schema" / "vault-layout.yaml").exists()


def test_a_write_into_an_entry_init_found_is_refused_in_words_and_a_later_folder_is_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The refusal called an unmanaged entry "outside the vault root", which a person cannot act on."""
    vault = tmp_path / "existing"
    (vault / "Daily").mkdir(parents=True)
    init.init_vault(vault, vault_layout="root")
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(vault))
    layout.bind(vault)

    with library_scope(), pytest.raises(ValueError) as refused:
        commands.op_create_file(vault, path="Daily/new.md", content="x\n")
    with library_scope():
        commands.op_create_file(vault, path="Journal/today.md", content="x\n")

    assert "does not manage" in str(refused.value) and "unmanaged" in str(refused.value)
    assert not (vault / "Daily" / "new.md").exists()
    assert (vault / "Journal" / "today.md").is_file()


def test_a_forced_overlay_of_a_root_vault_keeps_root_and_creates_a_vault_defined_area(tmp_path: Path) -> None:
    """The areas of an overlay type are folders at the vault root after an overlay, not only the shipped ones."""
    vault = tmp_path / "overlay"
    init.init_vault(vault, vault_layout="root")
    with library_scope():
        inspected = commands.op_schema_memory(vault, subject="note-types", operation="inspect")
        row = {"label": "Playbook", "description": "A playbook.", "attributes": {"role": "compiled", "folder": "Playbooks"}}
        commands.op_schema_memory(
            vault,
            subject="note-types",
            operation="save",
            proposal={"upsert": {"playbook": row}},
            expected_hash=inspected["content_hash"],
            why="the owner keeps these notes in their own area",
        )

    report = init.init_vault(vault, force=True, vault_layout="root")

    assert report["layout"] == "root" and (vault / "Playbooks").is_dir()
    assert not (vault / KB).exists()


def test_a_forced_overlay_of_a_root_vault_with_a_linked_registry_names_the_file_to_fix(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The registry read refuses a linked file, and `init --force` ended in a traceback that named no file."""
    vault = tmp_path / "linked"
    init.init_vault(vault, initialize_state=False, vault_layout="root")
    elsewhere = tmp_path / "homes-elsewhere.yaml"
    elsewhere.write_text("schema_version: 1\nentries: {}\n", encoding="utf-8")
    (vault / "_Schema" / "homes.yaml").unlink(missing_ok=True)
    (vault / "_Schema" / "homes.yaml").symlink_to(elsewhere)

    assert _init_main(["--vault", str(vault), "--force"]) == 1

    refusal = capsys.readouterr().err
    assert "`_Schema/homes.yaml`" in refusal and "note-types" not in refusal


def test_a_new_cell_starts_nested_until_cloud_adopts_root_and_a_root_vault_is_recognised(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A new Cloud cell keeps the wrapper (task 6.1 of this change moves it), and a cell already in `root` is not built again.

    The cell builds its vault in a sibling folder and renames it, so the second run must find the first run's vault.
    The suite starts new vaults nested; this test sets the shipped default, which is `root`.
    """
    monkeypatch.setattr(init, "NEW_VAULT_LAYOUT", Layout.ROOT)
    fresh = tmp_path / "volume" / "vault"
    first = cell_init.run_cell_init(fresh)
    second = cell_init.run_cell_init(fresh)

    assert (first.vault_created, second.vault_created) == (True, False)
    assert (fresh / KB).is_dir() and not (fresh / "_Schema" / "vault-layout.yaml").exists()

    flat = tmp_path / "volume" / "flat-vault"
    init.init_vault(flat, initialize_state=False, vault_layout="root")
    assert cell_init.run_cell_init(flat).vault_created is False
    assert _record(flat) == {"layout": "root", "unmanaged": []}
    assert not (flat / KB).exists()


def test_a_new_vaults_top_index_links_only_the_hub_that_its_layout_has(tmp_path: Path) -> None:
    """The scaffold index linked `Notes/index` in every vault, so a root vault opened on a link to a file it never has."""
    root, nested = tmp_path / "flat", tmp_path / "wrapped"

    init.init_vault(root, initialize_state=False, vault_layout="root")
    init.init_vault(nested, initialize_state=False, vault_layout="nested")

    root_index = (root / "index.md").read_text(encoding="utf-8")
    assert "[[Notes/" not in root_index and "Notes — compiled material" in root_index
    nested_index = (nested / KB / "index.md").read_text(encoding="utf-8")
    assert f"[[{KB}/Notes/index|Notes]]" in nested_index and (nested / KB / "Notes" / "index.md").is_file()

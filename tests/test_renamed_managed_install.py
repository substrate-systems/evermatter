"""The Windows managed install record is found under either product name (design D8, release one).

A later release writes the record in the folder that the state-home decision names. This release finds it
there and still writes the old folder when no record exists.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from evermatter import install_info, machine_paths

ROOT = Path(__file__).resolve().parents[1]
PWSH = shutil.which("pwsh")
RECORD = "managed-install.json"
RECORDS = [
    pytest.param((), "Exomem", id="none"),
    pytest.param(("Exomem",), "Exomem", id="old"),
    pytest.param(("evermatter",), "evermatter", id="new"),
    pytest.param(("Exomem", "evermatter"), "Exomem", id="both"),
]


def _write(base: Path, folders: tuple[str, ...]) -> None:
    for folder in folders:
        (base / folder).mkdir(parents=True)
        (base / folder / RECORD).write_text(
            json.dumps({"schema_version": 1, "cli_profile": "lean", "kept": folder}), encoding="utf-8")


@pytest.fixture
def local(tmp_path, monkeypatch) -> Path:
    """A Windows layout on any host: the record's folders sit under LOCALAPPDATA."""
    base = tmp_path / "Local"
    base.mkdir()
    monkeypatch.setattr(install_info.sys, "platform", "win32")
    monkeypatch.setattr(machine_paths, "system", lambda: "windows")
    monkeypatch.setenv("LOCALAPPDATA", str(base))
    monkeypatch.delenv("EVERMATTER_MANAGED_INSTALL_MANIFEST", raising=False)
    return base


@pytest.mark.parametrize("folders,expected", RECORDS)
def test_the_package_finds_the_record_under_either_name(local, folders, expected):
    _write(local, folders)

    assert install_info.managed_manifest_path() == local / expected / RECORD
    assert install_info.configured_local_profile() == ("lean" if folders else None)


def test_a_profile_change_updates_the_record_that_was_found(local):
    """Defect this prevents: a second record under the old name, which then hides the real one."""
    _write(local, ("evermatter",))

    assert install_info.persist_local_profile("media") == local / "evermatter" / RECORD

    record = json.loads((local / "evermatter" / RECORD).read_text(encoding="utf-8"))
    assert (record["cli_profile"], record["kept"]) == ("media", "evermatter")
    assert not (local / "Exomem").exists()


@pytest.mark.skipif(PWSH is None or os.name == "nt", reason="needs pwsh and a case-sensitive file system")
def test_the_windows_scripts_find_the_same_record(tmp_path):
    bases = []
    for index, case in enumerate(RECORDS):
        folders, expected = case.values
        base = tmp_path / str(index)
        base.mkdir()
        _write(base, folders)
        bases.append((base, str(base / expected / RECORD)))
    script = (
        f". '{ROOT / 'scripts' / '_service-common.ps1'}'\n"
        "$env:EVERMATTER_MANAGED_INSTALL_MANIFEST = $null\n"
        "foreach ($local in @(" + ", ".join(f"'{base}'" for base, _ in bases) + ")) {\n"
        "    $env:LOCALAPPDATA = $local\n"
        "    Get-EvermatterManagedManifestPath\n"
        "}\n"
    )

    found = subprocess.run(
        [PWSH, "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", script],
        capture_output=True, text=True, timeout=300, check=True,
    ).stdout.splitlines()

    assert found == [expected for _, expected in bases]

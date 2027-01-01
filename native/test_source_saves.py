"""The engine keeps a pasted text as Python does, seen from the service's own door.

`write_conformance --candidate served` compares each row, file, log line and reply of the two, for the cases of
`cases_sources` and every other one that saves a source.

Run it with ``PYTHONPATH=src:tests:benchmarks pytest -p conftest native/test_source_saves.py`` and the engine that
``EVERMATTER_READ_ENGINE_BINARY`` names.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from test_collection_store_s1_gate import _until
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_save_state import Door, door  # noqa: F401
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_served import stored  # noqa: F401
from write_conformance import between, cli, served

from evermatter import document_forms, source_taxonomy
from evermatter.vault import kb_root
from evermatter.vault_store import write
from evermatter.vault_store.write import Origin, PagePut, StoreChange
from evermatter.vocabulary import instances

pytestmark = pytest.mark.timeout(1500)


@pytest.mark.parametrize("spec", [source_taxonomy.KIND_SPEC, document_forms.SPEC])
def test_the_state_follows_the_file_of_a_registry(door: Door, spec: object) -> None:  # noqa: F811
    """An answer names the registry of the domains by a hash of its file, so a line that says nothing new counts too."""
    # A part that is read again for no change would be read again at every save.
    _until(lambda: door.now("source")["originals"] is door.now("source")["originals"], seconds=30)
    before = door.now("source")["originals"]
    path = instances.select(door.root, spec).overlay(door.root)
    text = path.read_text(encoding="utf-8") if path.exists() else "schema_version: 1\nentries: {}\n"
    change = StoreChange(Origin.GOVERNED, "an invented remark", puts=(
        PagePut(path.relative_to(door.root).as_posix(), f"{text}# an invented remark\n".encode()),))
    between.with_writer(door.root, lambda writer: write.commit(writer, change))
    assert door.now("source")["originals"] is not before
    if spec is source_taxonomy.KIND_SPEC:
        assert door.now("source")["originals"]["snapshot"] != before["snapshot"]


def test_the_state_follows_the_folders_of_the_domains(door: Door) -> None:  # noqa: F811
    """A page of a domain goes into the folder that is there. Between two of them Python chooses, and not the engine."""
    kinds = lambda: door.now("source")["originals"]["kinds"]  # noqa: E731
    name, kind = next(iter(kinds().items()))
    domain, label = next(iter(door.now("source")["originals"]["domains"].items()))
    folder = kb_root(door.root) / "Sources" / kind["folder"]
    assert kind["domain_folders"] == {}
    (folder / label.upper()).mkdir(parents=True)
    assert kinds()[name]["domain_folders"] == {domain: label.upper()}
    (folder / label.lower()).mkdir()
    assert kinds()[name]["domain_folders"] == {domain: None}


def _steps(case: str, *numbers: int) -> set[str]:
    return {f"save_source/{case}#{number}" for number in numbers}


#: Every step that Python keeps, by the engine's reason. Each other save of a case is the engine's.
PYTHON_KEEPS = {
    # A remark below one line of the newest sources parts their list, and Python writes that list together again.
    "edge_check": _steps("hand_written_rows", 1),
    "args_unported": _steps("original", 0) | _steps("names", 2) | _steps("other_names", 38) | _steps("new_words", 0, *range(2, 6), 7) | _steps("refused", 0, 1)
    | _steps("unchosen_kind", 0, 1) | _steps("same_text", 1) | _steps("same_address", 1) | _steps("other_answers", *range(5), 6, 7, 8),
    "governance": _steps("governed", 0),
    "not_owner": _steps("governed", 2),
    "registry_skew": _steps("meanwhile_index_pages", 0) | _steps("spelled_folder", 0),
}


@pytest.mark.skipif(served.BINARY not in os.environ, reason=f"{served.BINARY} names no engine")
@pytest.mark.parametrize("layout", ["root", "nested"])
def test_a_text_that_the_engine_keeps_is_the_one_that_python_keeps(
    layout: str, tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    arguments = ["--candidate", "served", "--command", "save_source", "--layout", layout, "--out", str(tmp_path / "out")]
    assert cli.main(arguments) == 0, "\n".join(capsys.readouterr())
    board = json.loads((tmp_path / "out" / "conformance.json").read_text(encoding="utf-8"))
    assert (board["different"], board["broken"]) == (0, [])
    assert board["layouts"][layout]["commits"]["core"] > 0
    kept = {reason.removeprefix("save_source: "): {name.split()[0] for name in names}
            for reason, names in board["uncompared_reasons"].items()}
    assert kept.pop("no save that it is asked for")
    assert kept == PYTHON_KEEPS

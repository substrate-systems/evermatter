"""What a save of a pasted text is planned from is stated again once the vault changed it.

Run it with ``PYTHONPATH=src:tests:benchmarks pytest -p conftest native/test_source_saves.py``.
"""

from __future__ import annotations

import pytest
from test_collection_store_s1_gate import _until
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_save_state import Door, door  # noqa: F401
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_served import stored  # noqa: F401
from write_conformance import between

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
    """A page of a domain goes into the folder that is there, and Python refuses to choose between two of them."""
    kinds = lambda: door.now("source")["originals"]["kinds"]  # noqa: E731
    name, kind = next(iter(kinds().items()))
    domain, label = next(iter(door.now("source")["originals"]["domains"].items()))
    folder = kb_root(door.root) / "Sources" / kind["folder"]
    assert kind["domain_folders"] == {}
    (folder / label.upper()).mkdir(parents=True)
    assert kinds()[name]["domain_folders"] == {domain: label.upper()}
    (folder / label.lower()).mkdir()
    assert kinds()[name]["domain_folders"] == {domain: None}

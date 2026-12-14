"""Real junctions and a folder renamed by letter case on NTFS (OpenSpec drop-store-mode-tree-walks, tasks 1.2, 1.7
and 2.2).

Linux cannot make a junction, so `test_corpus_walks` simulates one. This module makes real ones with `mklink /J` in
the `windows-held-filesystem` CI job. That job runs Python 3.13 only, so each junction case also runs as Python 3.11
sees a junction: with no `os.path.isjunction`, only the reparse tag of an `lstat` says what the folder is.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import corpus_walk_fixture as fixture
import pytest
from corpus_walk_fixture import KB, NESTED
from test_corpus_walks import (  # noqa: F401
    expected,
    expected_kb_order,
    expected_page_census,
    parity_vault,
)
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_importer import StoreThread
from test_vault_store_migration import build_indexes, migrate_apply, vault  # noqa: F401

from evermatter import find_corpus
from evermatter.kbdir import managed_root
from evermatter.relayout import inventory
from evermatter.vault_store import importer, ownership, read

pytestmark = [
    pytest.mark.skipif(sys.platform != "win32", reason="junctions and a folder that folds case need NTFS"),
    pytest.mark.timeout(900),
]

#: The Python versions that see a junction differently: 3.12 and later have `os.path.isjunction`, 3.11 has not.
PYTHONS = ("3.13", "3.11")


def junction(link: Path, target: Path) -> None:
    """A folder junction at `link` that leads to `target`; making one needs no privilege."""
    subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True)


def see_as(python: str, monkeypatch: pytest.MonkeyPatch) -> None:
    if python == "3.11":
        monkeypatch.delattr(os.path, "isjunction", raising=False)


@pytest.mark.parametrize("python", PYTHONS)
@pytest.mark.parametrize("where", ["vault root", "managed root", "owned folder", "deep folder"])
def test_no_walk_follows_a_junction(parity_vault, monkeypatch, where, python):  # noqa: F811
    """A junction can lead outside the vault or list a page twice. No corpus walk follows one, and the census walks
    refuse a managed root that holds one."""
    layout, root = parity_vault
    folder = {
        "vault root": root,
        "managed root": managed_root(root),
        "owned folder": managed_root(root) / "Notes",
        "deep folder": managed_root(root) / "Notes" / "Deep" / "Deeper",
    }[where]
    outside = root.parent / "elsewhere"
    fixture.write(outside / "Followed.md", "---\ntitle: Followed\n---\n")
    junction(folder / "Junction", outside)
    see_as(python, monkeypatch)
    assert fixture.walk_md(root) == expected(layout, "m")
    assert fixture.walk_vault_md(root) == expected(layout, "v")
    assert fixture.walk_kb(root) == expected_kb_order(layout)
    if where == "vault root" and layout == NESTED:
        assert fixture.page_census(root, monkeypatch) == expected_page_census(layout)
        assert fixture.identity_census(root, monkeypatch) == expected(layout, "i")
    else:
        assert fixture.page_census(root, monkeypatch) is None
        assert fixture.identity_census(root, monkeypatch) == "IDENTITY_CENSUS_UNSAFE_ENTRY"


def test_a_folder_renamed_by_letter_case_is_listed_once_under_the_disks_spelling(parity_vault, monkeypatch):  # noqa: F811
    layout, root = parity_vault
    deep = managed_root(root) / "Notes" / "Deep"
    deep.rename(deep.with_name("DEEP"))
    renamed = fixture.managed_rel(layout, "Notes/DEEP/Deeper/Gamma.md")

    def respelled(paths):
        return {path.replace("/Deep/", "/DEEP/") for path in paths}

    walked = [path.relative_to(root).as_posix() for path in find_corpus.walk_md(managed_root(root))]
    assert walked.count(renamed) == 1
    assert set(walked) == respelled(expected(layout, "m"))
    assert fixture.walk_vault_md(root) == respelled(expected(layout, "v"))
    assert fixture.walk_kb(root) == [path.replace("/Deep/", "/DEEP/") for path in expected_kb_order(layout)]
    assert fixture.page_census(root, monkeypatch) == respelled(expected_page_census(layout))
    assert fixture.identity_census(root, monkeypatch) == respelled(expected(layout, "i"))


def test_the_owned_walk_and_the_relayout_inventory_skip_a_junction_and_a_sweep_keeps_its_pages(
    vault, monkeypatch  # noqa: F811
):
    """A walk that entered a junction read pages from another folder; a sweep that took its pages as gone
    would hold their deletes. One migration serves both Python versions' views, to keep the job's time."""
    behind = f"{KB}/Notes/Junction/Behind.md"
    fixture.write(vault / behind, "---\ntitle: Behind\ntype: note\n---\n# Behind\n\nThe lantern keeper's log.\n")
    build_indexes(vault)
    assert migrate_apply(vault) == 0
    target = vault.parent / "elsewhere"
    fixture.move_tree(vault / KB / "Notes" / "Junction", target)
    junction(vault / KB / "Notes" / "Junction", target)

    for python in PYTHONS:
        with monkeypatch.context() as patch:
            see_as(python, patch)
            skipped = []
            owned = {item.rel for item in ownership.iter_owned(vault, on_skip=skipped.append)}
            assert behind not in owned, python
            skips = {(item.rel, item.reason) for item in skipped}
            assert (f"{KB}/Notes/Junction", ownership.SkipReason.JUNCTION) in skips, python
            with inventory.open_inventory(vault) as listed:
                assert listed.skipped["managed:junction"] == 1, python
            thread = StoreThread(vault)
            try:
                report = importer.Importer(vault, run=thread.run).sweep()
            finally:
                thread.close()
            assert behind not in report.held, python
            with read.snapshot(vault) as view:
                assert behind in {meta.path for meta in view.pages()}, python

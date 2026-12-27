"""One vault with every case that the corpus walks must answer alike (OpenSpec drop-store-mode-tree-walks,
design D7 "Parity"), in either managed-root layout, and the five walks run over it.

`build` writes the vault. Its cases are spelled below the managed root, so one list serves the `nested`
layout, where the managed root is the wrapper folder, and the `root` layout, where it is the vault root.
Each walk helper below answers with vault-relative paths, so a test compares the walks' answers as data.
The junction and case-variant cases need NTFS and live in `test_corpus_walk_junctions`.
"""

from __future__ import annotations

import contextlib
import os
import shutil
from collections.abc import Callable, Iterable
from pathlib import Path

import pytest
from conftest import bind_root_vault

from evermatter import activation_manifest, find_corpus, semantic_contract, working_set_index
from evermatter import vault as vault_module
from evermatter.kbdir import managed_root
from evermatter.vault_store import ownership
from evermatter.vault_store import read as store_read

NESTED, ROOT = "nested", "root"
LAYOUTS = (NESTED, ROOT)
KB = "Knowledge Base"
RAW = "__exomem_raw_v1__"
CONFLICT = "Alpha.sync-conflict-20260101-120000-ABCDEFG.md"
PROBE = ".exomem-held-probe-0123456789abcdef0123456789abcdef-directory"

#: The cases below the managed root, by their path below it. Each walk's answer is pinned in the test
#: module, not here, so that a reader sees what each walk makes of a case beside the walk.
MANAGED_FILES = (
    "Notes/Alpha.md",
    "Notes/Deep/Deeper/Gamma.md",
    "Notes/readme.txt",
    "Notes/diagram.png",
    # Dot-named files and folders, in the managed root and in an owned folder.
    ".loose.md",
    ".drafts/Draft.md",
    "Notes/.hidden.md",
    "Notes/.scratch/Idea.md",
    # Collection layers.
    "Records/Item.md",
    "Planning/Plan.md",
    # A folder with a Markdown name at an owned path.
    "Notes/Folder.md/Inner.md",
    # A Source with a surplus part, an orphan part folder and a raw-marked Source with its parts.
    "Sources/Report.md",
    "Sources/.Report.parts/part-02.md",
    "Sources/.Report.parts/part-03.md",
    "Sources/.Gone.parts/part-02.md",
    f"Sources/{RAW}Scan.md",
    f"Sources/{RAW}Scan.parts/part-02.md",
    # `projector._move_parts`: the folder renamed with its page, left at the old path, and kept
    # because the new name was taken.
    "Sources/Moved.md",
    "Sources/.Moved.parts/part-02.md",
    "Sources/Left.md",
    "Sources/.Left Before.parts/part-02.md",
    "Sources/Taken.md",
    "Sources/.Taken.parts/part-02.md",
    "Sources/.Taken Before.parts/part-02.md",
    # A conflict copy.
    f"Notes/{CONFLICT}",
    # Excluded and reserved names.
    "_trash/Old.md",
    "_attachments/Attached.md",
    ".exomem-batch-1/Batch.md",
    "_Governance/Rules.md",
    f"Notes/{PROBE}/new.md",
    "Templates/Template.md",
)
#: Two names of one file, in two owned folders.
HARD_LINK = ("Notes/Linked.md", "Sources/Linked Copy.md")
#: Entries of the vault root outside the managed root, by vault-relative path, per layout.
OUTSIDE_FILES = {
    NESTED: ("Reference/Outside.md", ".obsidian/workspace.md", "Loose.md"),
    ROOT: (".obsidian/workspace.md", "Scratch/Unmanaged.md",
           "_Imports/5f0c2a1e-8b3d-4c7a-9e21-6a4d0b9c1f33/Staged.md"),
}


def managed_rel(layout: str, below: str) -> str:
    """The vault-relative path of a path below the managed root."""
    return f"{KB}/{below}" if layout == NESTED else below


def write(path: Path, text: str) -> None:
    """Write a file, with its folders."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _page(title: str) -> str:
    return f"---\ntitle: {title}\ntype: note\n---\n# {title}\n\nThe lantern keeper's {title.lower()}.\n"


def build(vault_root: Path, layout: str, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Write the parity vault at `vault_root` in `layout`, bind it, and return its root."""
    vault_root.mkdir(parents=True)
    if layout == ROOT:
        bind_root_vault(vault_root, monkeypatch)
        write(vault_root / "_Schema" / "vault-layout.yaml", "layout: root\nunmanaged: [Scratch]\n")
    else:
        write(vault_root / KB / "_Schema" / "SKILL.md", "---\nname: exomem\n---\n")
        monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(vault_root))
    vault_module.resolve_vault()
    for below in MANAGED_FILES:
        rel = managed_rel(layout, below)
        write(vault_root / rel, _page(Path(below).stem))
    if layout == NESTED:
        (vault_root / KB / "Sources" / "Report.md").write_text(
            "---\ntitle: Report\ntype: source\nextraction_parts: 2\nnext_part: .Report.parts/part-02.md\n---\n"
            "# Report\n\nThe first part.\n", encoding="utf-8")
    for rel in OUTSIDE_FILES[layout]:
        write(vault_root / rel, _page(Path(rel).stem))
    first, second = (vault_root / managed_rel(layout, below) for below in HARD_LINK)
    write(first, _page("Linked"))
    second.parent.mkdir(parents=True, exist_ok=True)
    os.link(first, second)
    return vault_root


def kb_skip(vault_root: Path) -> Callable[[str], bool]:
    """The store's test of a page path, as `corpus_paths` and `corpus_sources` hand it to a walk."""
    return lambda path: find_corpus._store_owned_path(path, vault_root)  # noqa: SLF001 - the corpus read's own skip test


def _rels(vault_root: Path, paths: Iterable[Path]) -> list[str]:
    return [Path(path).relative_to(vault_root).as_posix() for path in paths]


def walk_md(vault_root: Path, *, store: bool = False) -> set[str]:
    skip = kb_skip(vault_root) if store else None
    return set(_rels(vault_root, find_corpus.walk_md(managed_root(vault_root), skip=skip)))


def walk_vault_md(vault_root: Path, *, store: bool = False) -> set[str]:
    skip = kb_skip(vault_root) if store else None
    return set(_rels(vault_root, vault_module.walk_vault_md(vault_root, skip=skip)))


def walk_kb(vault_root: Path, *, store: bool = False) -> list[str]:
    """`_walk_kb`'s answer in its walk order, which the activation index's link cap reads."""
    skip = kb_skip(vault_root) if store else None
    return _rels(vault_root, working_set_index._walk_kb(vault_root, skip=skip))  # noqa: SLF001 - the KB walk under test


class _NoStoredPages:
    """A store snapshot that holds no page and no `store_meta` row, so that a store-mode read lists only its walk
    of the disk and a listing cache guard finds no mismatch record."""

    revision = 0

    @property
    def connection(self):
        return self

    def execute(self, *_arguments):
        return self

    def fetchone(self):
        return None

    def pages(self, _prefix=""):
        return ()

    def page_sources(self):
        return ()

    def bodies(self, _paths):
        return {}


def _store_census(patch: pytest.MonkeyPatch, store: bool) -> None:
    """Give the census walks the store's page test, as a store-mode vault does, and no stored page."""
    patch.setattr(
        semantic_contract, "_store_census_owns",
        lambda _root: ownership.page_classifier() if store else None,
    )
    patch.setattr(store_read, "snapshot", lambda _root: contextlib.nullcontext(_NoStoredPages()))


def corpus_reads(vault_root: Path, monkeypatch: pytest.MonkeyPatch, *, store: bool = False) -> tuple[set[str], set[str]]:
    """The paths that `corpus_paths` and `corpus_sources` list for the "kb" scope over `walk_md`.

    In store mode the reads take the store's page test with no stored page, so each lists its walk's part.
    """
    def disk_walk(**walk):
        return find_corpus.walk_md(managed_root(vault_root), **walk)

    with monkeypatch.context() as patch:
        if store:
            patch.setattr(find_corpus, "store_serves", lambda _root: True)
            patch.setattr(store_read, "snapshot", lambda _root: contextlib.nullcontext(_NoStoredPages()))
        paths = set(_rels(vault_root, find_corpus.corpus_paths(vault_root, "kb", disk_walk)))
        sources = set(_rels(vault_root, (source.path for source in find_corpus.corpus_sources(vault_root, "kb", disk_walk))))
    return paths, sources


def page_census(vault_root: Path, monkeypatch: pytest.MonkeyPatch, *, store: bool = False) -> set[str] | None:
    """The paths that `_disk_page_census` holds, or None when it refuses the tree."""
    with monkeypatch.context() as patch:
        _store_census(patch, store)
        census = semantic_contract._disk_page_census(vault_root)  # noqa: SLF001 - the census walk under test
    return None if census is None else {entry[0] for entry in census}


def identity_census(vault_root: Path, monkeypatch: pytest.MonkeyPatch, *, store: bool = False) -> set[str] | str:
    """The paths that `_build_identity_census` reads from the disk, or the code that refused it.

    In store mode the census also lists the stored pages from the store; this reads only its walk.
    """
    read: list[str] = []
    with monkeypatch.context() as patch:
        _store_census(patch, store)
        try:
            semantic_contract._build_identity_census(  # noqa: SLF001 - the census walk under test
                vault_root, consume=lambda rel, _source, _header: read.append(rel),
            )
        except activation_manifest.ActivationManifestError as error:
            return error.code
    return set(read)


def link_folder(link: Path, target: Path) -> None:
    """A symlinked folder; a test that cannot make one skips."""
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError as error:
        pytest.skip(f"symlinks unavailable: {error}")


def link_file(link: Path, target: Path) -> None:
    try:
        link.symlink_to(target)
    except OSError as error:
        pytest.skip(f"symlinks unavailable: {error}")


def move_tree(source: Path, destination: Path) -> None:
    shutil.move(source, destination)

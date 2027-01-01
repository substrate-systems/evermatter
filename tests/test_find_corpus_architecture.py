"""Architecture checks for the find corpus-access split."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from evermatter import find, find_corpus


def test_find_reexports_corpus_cache_and_helpers() -> None:
    assert find.FrontmatterCache is find_corpus.FrontmatterCache
    assert find._CACHE is find_corpus.CACHE
    assert find._walk_md is find_corpus.walk_md
    assert find._parse_page is find_corpus.parse_page
    assert find._passes_filters is find_corpus.passes_filters


def test_walk_md_skips_private_batch_workspaces(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    visible = tmp_path / "visible.md"
    visible.write_text("visible", encoding="utf-8")
    workspace = tmp_path / f".exomem-batch-{'a' * 32}"
    workspace.mkdir()

    real_scandir = os.scandir

    def guarded_scandir(path):
        if Path(path) == workspace:
            raise PermissionError("private service workspace")
        return real_scandir(path)

    monkeypatch.setattr(os, "scandir", guarded_scandir)

    assert list(find_corpus.walk_md(tmp_path)) == [visible]


def test_the_short_path_to_a_vault_relative_name_answers_as_the_full_comparison() -> None:
    def compared(path: Path, root: Path) -> str | None:
        try:
            return path.absolute().relative_to(root.absolute()).as_posix()
        except ValueError:
            return None

    roots = ("/v", "/v w/x", "/", "v", ".")
    paths = ("/v/a/b.md", "/v", "/vv/a.md", "/v w/x/K B/n.md", "v/a.md", "a.md", "/v/../v/a.md", "/v//a/./b.md", "/")
    for root in map(Path, roots):
        for path in map(Path, paths):
            assert find_corpus._vault_relative(path, root) == compared(path, root), (path, root)

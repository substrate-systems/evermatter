"""A linked write in file mode builds no index over the vault's pages: the resolver keeps its link index in step.

Obsidian's rule, a writer's short link and a root vault's name check each read the resolver's basename index.
It used to be rebuilt from every page's path after each patch, so a write that links cost a pass over the
vault for each patch it made. The count here is the path lists that `obsidian_links.build_index` reads.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from evermatter import commands, obsidian_links
from evermatter.governance.principal import library_scope
from tests.conftest import FIXTURE_VAULT, bind_root_vault, initialize_vault_state_offline

KB = "Knowledge Base"
UNIT = "## Observations\n\n- [finding] The runbook lists the restart order.\n"


@pytest.fixture
def root_vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    dest = tmp_path / "rootvault"
    shutil.copytree(FIXTURE_VAULT / KB, dest, ignore=shutil.ignore_patterns("Notes"))
    shutil.move(dest / "_Schema", dest / ".exomem" / "schema")
    bind_root_vault(dest, monkeypatch)
    initialize_vault_state_offline(dest, source="link index fixture")
    return dest


@pytest.fixture
def index_builds(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """The size of each path list that `build_index` reads, an entry for each call."""
    sizes: list[int] = []
    real = obsidian_links.build_index

    def spy(paths):
        listed = list(paths)
        sizes.append(len(listed))
        return real(listed)

    monkeypatch.setattr(obsidian_links, "build_index", spy)
    return sizes


def _remember(vault_root: Path, title: str, content: str = UNIT) -> str:
    with library_scope():
        return commands.op_remember(
            vault_root, content=content, status="draft", title=title, note_type="insight"
        )["path"]


@pytest.mark.parametrize("which", ["vault", "root_vault"])
def test_linked_writes_build_no_index_over_the_vault_s_pages(
    which: str, request: pytest.FixtureRequest, index_builds: list[int]
) -> None:
    """Each write links a page by a spelling that only Obsidian's rule resolves, and a `root` vault also shortens it."""
    vault_root: Path = request.getfixturevalue(which)
    first = _remember(vault_root, "Alpha seal check")
    folder = Path(first).parent.name
    second = _remember(vault_root, "Beta valve log", f"{UNIT}\nSee [[{folder}/alpha seal check]].\n")
    third = _remember(
        vault_root,
        "Gamma pump plan",
        f"{UNIT}\nSee [[{folder}/alpha seal check]] and [[{folder}/beta valve log]].\n",
    )

    # The machinery folders' files have an index of their own, and this fixture holds none: an empty read is that index.
    assert max(index_builds, default=0) == 0
    # Both links reach the page that holds the name, so the rule saw the pages that the earlier writes added.
    written = (vault_root / third).read_text(encoding="utf-8")
    assert Path(first).stem in written and Path(second).stem in written

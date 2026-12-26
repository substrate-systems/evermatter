"""The corpus walks answer as they did before they shared one walker (OpenSpec drop-store-mode-tree-walks,
tasks 1.1, 1.2, 1.3, 1.6, 1.7 and 1.8, and group 2).

The vault of `corpus_walk_fixture` holds every case of design D7 that Linux can make. `YIELDS` records what
the five walks yielded over it before the shared walker; each test compares a walk, in file mode or with the
store's page test, with that record. A junction is simulated here as a Windows `lstat` reports one, which is
also all that Python 3.11 sees of it; `test_corpus_walk_junctions` makes real ones on NTFS.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path

import corpus_walk_fixture as fixture
import pytest
from corpus_walk_fixture import CONFLICT, KB, NESTED, PROBE, RAW, ROOT
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_graph_readers import record_store_reads
from test_vault_store_importer import StoreThread
from test_vault_store_migration import (  # noqa: F401
    ALPHA,
    BETA,
    build_indexes,
    migrate_apply,
    vault,
)

from evermatter import commands, epistemic_graph, find_corpus, listing_cache, working_set_index
from evermatter import vault as vault_module
from evermatter.kbdir import managed_root
from evermatter.relayout import inventory
from evermatter.vault_store import importer, ownership, read

pytestmark = pytest.mark.timeout(300)

#: What each walk yielded over the fixture before the shared walker, by path below the managed root:
#: m `walk_md`, v `walk_vault_md`, k `_walk_kb`, s and l the strict (managed root) and loose (whole vault)
#: walks of `_disk_page_census`, i `_build_identity_census`. A walk whose letter is missing leaves the path
#: out. `_walk_kb` also yielded the paths of `KB_BEFORE_THE_SHARED_RULE`, and yields in `KB_ORDER`. The other
#: walks also yielded the pages of a hidden folder, which no walk enters now; a part folder is none.
YIELDS = {
    "Notes/Alpha.md": "mvksli",
    "Notes/Deep/Deeper/Gamma.md": "mvksli",
    "Notes/readme.txt": "",
    "Notes/diagram.png": "",
    ".loose.md": "mvsli",
    ".drafts/Draft.md": "",
    "Notes/.hidden.md": "mvsli",
    "Notes/.scratch/Idea.md": "",
    "Records/Item.md": "mvksli",
    "Planning/Plan.md": "mvksli",
    "Notes/Folder.md/Inner.md": "mvksli",
    "Sources/Report.md": "mvksli",
    "Sources/.Report.parts/part-02.md": "mvsli",
    "Sources/.Report.parts/part-03.md": "mvsli",
    "Sources/.Gone.parts/part-02.md": "mvsli",
    f"Sources/{RAW}Scan.md": "mvksli",
    f"Sources/{RAW}Scan.parts/part-02.md": "mvksli",
    "Sources/Moved.md": "mvksli",
    "Sources/.Moved.parts/part-02.md": "mvsli",
    "Sources/Left.md": "mvksli",
    "Sources/.Left Before.parts/part-02.md": "mvsli",
    "Sources/Taken.md": "mvksli",
    "Sources/.Taken.parts/part-02.md": "mvsli",
    "Sources/.Taken Before.parts/part-02.md": "mvsli",
    f"Notes/{CONFLICT}": "si",
    "_trash/Old.md": "",
    "_attachments/Attached.md": "si",
    ".exomem-batch-1/Batch.md": "",
    "_Governance/Rules.md": "si",
    f"Notes/{PROBE}/new.md": "",
    "Templates/Template.md": "mvsli",
    "Notes/Linked.md": "sli",
    "Sources/Linked Copy.md": "sli",
}
#: In a `nested` vault the shipped schema's sentinel lies below the managed root.
NESTED_ONLY = {"_Schema/SKILL.md": "ksi"}
#: In a `root` vault the managed root's own dot-named entries lie outside it: only the whole-vault walks list them.
ROOT_TOP_DOTS = {".loose.md": "vl", ".drafts/Draft.md": ""}
#: The vault's files outside the managed root, by vault-relative path.
OUTSIDE = {
    NESTED: {"Reference/Outside.md": "vl", "Loose.md": "vl", ".obsidian/workspace.md": ""},
    ROOT: {
        "Scratch/Unmanaged.md": "vl",
        ".obsidian/workspace.md": "",
        "_Imports/5f0c2a1e-8b3d-4c7a-9e21-6a4d0b9c1f33/Staged.md": "",
    },
}
#: `_walk_kb`'s order: it takes each folder's entries by name and walks from a stack, so it yields a folder's
#: files by name, then walks its subfolders in reverse order of name. Before it took the shared kind, reserved
#: and conflict-copy tests it also yielded both hard links, the conflict copy and `_Governance/Rules.md`.
KB_ORDER = (
    "_Schema/SKILL.md",
    "Sources/Left.md", "Sources/Moved.md", "Sources/Report.md", "Sources/Taken.md", f"Sources/{RAW}Scan.md",
    f"Sources/{RAW}Scan.parts/part-02.md",
    "Records/Item.md",
    "Planning/Plan.md",
    "Notes/Alpha.md",
    "Notes/Folder.md/Inner.md",
    "Notes/Deep/Deeper/Gamma.md",
)
#: Find leaves out the collection layers and the raw-marked Source and its parts, and in the `nested` fixture
#: the Source page with extraction parts, whose parts it lists.
FIND_LEAVES_OUT = {
    NESTED: ("Records/Item.md", "Planning/Plan.md", f"Sources/{RAW}Scan.md", f"Sources/{RAW}Scan.parts/part-02.md",
             "Sources/Report.md"),
    ROOT: ("Records/Item.md", "Planning/Plan.md", f"Sources/{RAW}Scan.md", f"Sources/{RAW}Scan.parts/part-02.md"),
}


def expected(layout: str, letter: str, *, store: bool = False) -> set[str]:
    """The vault-relative paths that the walk named by `letter` yields: in file mode, or with the store's page
    test, which leaves out each path that the store owns as a page."""
    below = {**YIELDS, **(NESTED_ONLY if layout == NESTED else ROOT_TOP_DOTS)}
    paths = {fixture.managed_rel(layout, rel) for rel, walks in below.items() if letter in walks}
    paths |= {rel for rel, walks in OUTSIDE[layout].items() if letter in walks}
    return _unowned(paths) if store else paths


def _unowned(paths):
    return {rel for rel in paths if ownership.classify(rel) is not ownership.Ownership.PAGE}


def expected_page_census(layout: str, *, store: bool = False) -> set[str]:
    """`_disk_page_census`'s paths: its strict walk of the managed root and its loose walk of the vault root
    both name a page by its vault-relative path."""
    below = {**YIELDS, **(NESTED_ONLY if layout == NESTED else {})}
    strict = {
        fixture.managed_rel(layout, rel)
        for rel, walks in below.items()
        if "s" in walks and not (layout == ROOT and rel in ROOT_TOP_DOTS)
    }
    return (_unowned(strict) if store else strict) | expected(layout, "l", store=store)


def expected_kb_order(layout: str, *, store: bool = False) -> list[str]:
    order = [fixture.managed_rel(layout, rel) for rel in KB_ORDER if layout == NESTED or rel not in NESTED_ONLY]
    return [rel for rel in order if rel in _unowned(order)] if store else order


@pytest.fixture(params=fixture.LAYOUTS)
def parity_vault(request, tmp_path, monkeypatch):
    return request.param, fixture.build(tmp_path / "vault", request.param, monkeypatch)


# --------------------------------------------------------------------------- 1.1 the recorder


def test_the_recorder_reads_one_listing_for_each_folder_that_a_walk_enters(tmp_path, monkeypatch):
    """A count test whose recorder saw no listing would pass whatever a walk lists."""
    root = tmp_path / "vault"
    for rel in (f"{KB}/_Schema/SKILL.md", f"{KB}/Notes/a.md", f"{KB}/Notes/Sub/b.md", f"{KB}/_trash/c.md",
                "Reference/d.md"):
        fixture.write(root / rel, "---\ntitle: x\n---\n")
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(root))
    vault_module.resolve_vault()
    with record_store_reads(root, monkeypatch, page_paths=set()) as events:
        list(vault_module.walk_vault_md(root))
    assert sorted(events["listings"]) == sorted([
        (".", 2), (KB, 3), (f"{KB}/Notes", 2), (f"{KB}/Notes/Sub", 1), ("Reference", 1),
    ])
    assert len(events["entries"]) == 9
    assert ("lstat", f"{KB}/Notes/a.md") in events["stats"]


# --------------------------------------------------------------------------- 1.2 and 1.3 parity


@pytest.mark.parametrize("store", [False, True], ids=["file mode", "store mode"])
def test_each_walk_yields_what_it_yielded_before_the_shared_walker(parity_vault, monkeypatch, store):
    """A shared walker that applied one walk's rule to another, or dropped a case, changes what a read lists."""
    layout, root = parity_vault
    assert fixture.walk_md(root, store=store) == expected(layout, "m", store=store)
    assert fixture.walk_vault_md(root, store=store) == expected(layout, "v", store=store)
    assert fixture.page_census(root, monkeypatch, store=store) == expected_page_census(layout, store=store)
    assert fixture.identity_census(root, monkeypatch, store=store) == expected(layout, "i", store=store)
    paths, sources = fixture.corpus_reads(root, monkeypatch, store=store)
    assert paths == sources == expected(layout, "m", store=store)


@pytest.mark.parametrize("store", [False, True], ids=["file mode", "store mode"])
def test_the_working_set_walk_keeps_its_order_and_takes_the_shared_entry_rule(parity_vault, store):
    """The activation index keeps an anchor's first links in walk order, so the order is part of the answer; and
    the walk no longer lists a hard link, a conflict copy or a reserved file, which find never listed."""
    layout, root = parity_vault
    assert fixture.walk_kb(root, store=store) == expected_kb_order(layout, store=store)


def test_the_working_set_member_test_leaves_out_a_conflict_copy_and_a_reserved_page(parity_vault):
    """A stored page is listed as its file would be, so the path test refuses what the walk refuses."""
    layout, _root = parity_vault
    member = working_set_index._kb_walk_member(working_set_index._SKIP_DIR_NAMES)  # noqa: SLF001 - the KB walk's rule
    assert member(fixture.managed_rel(layout, "Notes/Alpha.md"))
    assert not member(fixture.managed_rel(layout, f"Notes/{CONFLICT}"))
    assert not member(fixture.managed_rel(layout, "_Governance/Rules.md"))


@pytest.mark.parametrize("where", ["vault root", "managed root", "owned folder", "deep folder"])
def test_a_symlinked_folder_or_file_is_never_followed(parity_vault, monkeypatch, where):
    """A link can lead outside the vault or list a page twice. No corpus walk follows one, and the census walks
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
    fixture.link_folder(folder / "Symlinked Folder", outside)
    fixture.link_file(folder / "Symlinked Page.md", outside / "Followed.md")
    assert fixture.walk_md(root) == expected(layout, "m")
    assert fixture.walk_vault_md(root) == expected(layout, "v")
    assert fixture.walk_kb(root) == expected_kb_order(layout)
    if where == "vault root" and layout == NESTED:
        assert fixture.page_census(root, monkeypatch) == expected_page_census(layout)
        assert fixture.identity_census(root, monkeypatch) == expected(layout, "i")
    else:
        assert fixture.page_census(root, monkeypatch) is None
        assert fixture.identity_census(root, monkeypatch) == "IDENTITY_CENSUS_UNSAFE_ENTRY"


def test_a_symlinked_managed_root_is_walked_from_its_anchor_and_refused_from_the_vault_root(
    tmp_path, monkeypatch
):
    """A walk takes its anchor as given, as before; the whole-vault walk refuses the link as one of its entries."""
    root = fixture.build(tmp_path / "vault", NESTED, monkeypatch)
    fixture.move_tree(root / KB, tmp_path / "elsewhere")
    fixture.link_folder(root / KB, tmp_path / "elsewhere")
    assert fixture.walk_md(root) == expected(NESTED, "m")
    assert fixture.walk_kb(root) == expected_kb_order(NESTED)
    assert fixture.walk_vault_md(root) == {"Loose.md", "Reference/Outside.md"}
    assert fixture.page_census(root, monkeypatch) is None
    assert fixture.identity_census(root, monkeypatch) == "IDENTITY_CENSUS_UNSAFE_ROOT"


# --------------------------------------------------------------------------- 2.1 the name rule before the stat


def test_a_walk_stats_no_plain_file_that_its_name_rule_refuses(parity_vault, monkeypatch):
    """Each refused attachment cost a stat on every walk, and an unreadable one reached `on_error`."""
    layout, root = parity_vault
    refused = {fixture.managed_rel(layout, rel) for rel in ("Notes/readme.txt", "Notes/diagram.png")}
    for walk in (fixture.walk_md, fixture.walk_vault_md, fixture.walk_kb):
        with record_store_reads(root, monkeypatch, page_paths=set()) as events:
            walk(root)
        assert refused.isdisjoint(rel for _call, rel in events["stats"]), walk.__name__


# --------------------------------------------------------------------------- 2.2 and 1.7 junctions


class _Junction:
    """What a Windows `lstat` reports of a junction: a folder with the mount point reparse tag."""

    st_mode = stat.S_IFDIR | 0o755
    st_reparse_tag = 0xA0000003  # IO_REPARSE_TAG_MOUNT_POINT, which `stat` defines only on Windows
    st_file_attributes = 0x10 | 0x400  # FILE_ATTRIBUTE_DIRECTORY | FILE_ATTRIBUTE_REPARSE_POINT
    st_nlink = 1


def simulate_junction(monkeypatch, name: str) -> None:
    """Make each folder named `name` a junction as Python 3.11 on Windows sees one: only its `lstat` says so."""
    monkeypatch.delattr(os.path, "isjunction", raising=False)
    real_lstat = os.lstat

    def lstat(path, *arguments, **keywords):
        if os.path.basename(os.fsdecode(path)) == name:
            return _Junction()
        return real_lstat(path, *arguments, **keywords)

    monkeypatch.setattr(os, "lstat", lstat)


def test_entry_kind_reads_a_junction_from_the_reparse_tag_of_its_lstat(monkeypatch):
    monkeypatch.delattr(os.path, "isjunction", raising=False)
    assert find_corpus.entry_kind(_Junction()) is find_corpus.EntryKind.JUNCTION


@pytest.mark.parametrize("where", ["managed root", "owned folder", "deep folder"])
def test_the_walks_refuse_a_junction_that_only_its_lstat_reports(parity_vault, monkeypatch, where):
    """On Python 3.11 `entry_kind` saw no junction, so `walk_md` entered one and `_walk_kb` followed it."""
    layout, root = parity_vault
    folder = {
        "managed root": managed_root(root),
        "owned folder": managed_root(root) / "Notes",
        "deep folder": managed_root(root) / "Notes" / "Deep",
    }[where]
    fixture.write(folder / "Junction" / "Behind.md", "---\ntitle: Behind\n---\n")
    simulate_junction(monkeypatch, "Junction")
    assert fixture.walk_md(root) == expected(layout, "m")
    assert fixture.walk_vault_md(root) == expected(layout, "v")
    assert fixture.walk_kb(root) == expected_kb_order(layout)


@pytest.mark.timeout(900)
def test_the_owned_walk_and_the_relayout_inventory_skip_a_junction_and_a_sweep_keeps_its_pages(
    vault, monkeypatch  # noqa: F811
):
    """A walk that entered a junction read pages from another folder; a sweep that took its pages as gone
    would hold their deletes."""
    behind = f"{KB}/Notes/Junction/Behind.md"
    fixture.write(vault / behind, "---\ntitle: Behind\ntype: note\n---\n# Behind\n\nThe lantern keeper's log.\n")
    build_indexes(vault)
    assert migrate_apply(vault) == 0
    simulate_junction(monkeypatch, "Junction")

    skipped = []
    owned = {item.rel for item in ownership.iter_owned(vault, on_skip=skipped.append)}
    assert behind not in owned
    assert (f"{KB}/Notes/Junction", ownership.SkipReason.JUNCTION) in {(item.rel, item.reason) for item in skipped}
    with inventory.open_inventory(vault) as listed:
        assert listed.skipped["managed:junction"] == 1
    thread = StoreThread(vault)
    try:
        report = importer.Importer(vault, run=thread.run).sweep()
    finally:
        thread.close()
    assert behind not in report.held
    with read.snapshot(vault) as view:
        assert behind in {meta.path for meta in view.pages()}


# --------------------------------------------------------------------------- 1.6 and 1.8


@pytest.mark.timeout(900)
def test_a_direct_vault_walk_still_yields_the_page_files_after_a_sweep_filled_the_cache(vault):  # noqa: F811
    """A direct caller passes no cache, so a store sweep that filled one must not hide the page files from it."""
    assert migrate_apply(vault) == 0
    listing_cache.serve(vault)  # as the service's activation does, so the sweep fills the cache
    assert listing_cache.settle()
    thread = StoreThread(vault)
    try:
        comparison = listing_cache.sweep_comparison(vault)
        importer.Importer(vault, run=thread.run).sweep(on_listing=comparison.compare)
        comparison.finish()
        assert listing_cache.settle()
    finally:
        thread.close()
    assert listing_cache.status(vault, None)["folders_held"] > 0
    listed = {Path(path).relative_to(vault).as_posix() for path in epistemic_graph._disk_vault_entries(vault)}  # noqa: SLF001
    assert {ALPHA, BETA} <= listed


def test_file_mode_find_audit_and_activation_walk_as_before(parity_vault):
    """File mode keeps its walks: each operation answers from the pages that it answered from before the shared
    walker. The test does not pin which folders a request lists: the egress census lists the vault too, and what
    it lists depends on what ran before in the process."""
    layout, root = parity_vault
    operations = {
        "cold find": lambda: commands.op_find(root, query="lantern keeper", mode="keyword", graph=False, limit=100),
        "warm find": lambda: commands.op_find(root, query="lantern keeper", mode="keyword", graph=False, limit=100),
        "audit": lambda: commands.op_audit(root, detail="full"),
        "activation": lambda: commands.op_activate_context(root, turn="What does the lantern keeper know?"),
    }
    answers = {name: operation() for name, operation in operations.items()}
    pages = expected(layout, "m")
    raw = {fixture.managed_rel(layout, rel) for rel in (f"Sources/{RAW}Scan.md", f"Sources/{RAW}Scan.parts/part-02.md")}
    left_out = {fixture.managed_rel(layout, rel) for rel in FIND_LEAVES_OUT[layout]}
    assert {hit["path"] for hit in answers["cold find"]} == pages - left_out
    assert {hit["path"] for hit in answers["warm find"]} == pages - left_out
    checked = {
        finding["path"] for finding in answers["audit"]["findings"]
        if finding["category"] == "frontmatter_compliance"
    }
    assert checked == pages - raw
    assert answers["activation"]["abstained"] is False

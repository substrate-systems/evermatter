"""A held skill verdict is reused only for a page that a live decision would still find readable and current.

The skills listing keeps each kept verdict across requests (`egress.HeldVerdicts`) and, before it reuses one, proves
the page readable (`egress._readable_pages`, once per listing, the batched form of `_page_local_path(withheld=True)`).
A page that this proof wrongly accepts would be served from a verdict that outlives the refusal a live decision
reaches, so each case here runs the same vault with the holder warm and with it cold and requires the same block.
Every case runs on a file-mode vault, where an unreadable page is a file that does not open, and on a store-mode
vault, where the store's row answers for the page.
"""

from __future__ import annotations

import os
from contextlib import nullcontext
from pathlib import Path

import pytest
from test_context_catalogue import _seed
from test_governance_egress import _reset_caches, write_rule
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_skills_context import (  # noqa: F401
    ALPHA,
    KB,
    MID,
    OTHER,
    ZETA,
    _listing,
    _names,
    _refresh,
    _skill,
    governed_skills_vault,
    skills_vault,
)
from test_vault_store_migration import build_indexes, migrate_apply, vault  # noqa: F401
from test_working_set_withheld_twins import _withhold

from evermatter import find_corpus, skills_context
from evermatter.collection_store import connection, ownership
from evermatter.collection_store.writer import CollectionWriter
from evermatter.governance import egress, lifecycle
from evermatter.governance.principal import OWNER_AUDIENCE
from evermatter.vault_store import read, write

MID_TEXT = "---\nname: mid\ndescription: Use when planning a long passage.\n---\n\n# mid\n\nOther steps, a different size.\n"


def build_store_skills_vault(vault, monkeypatch, before_migration=lambda: None):  # noqa: F811
    """The skills fixture's vault, governed as `governed_skills_vault` is, and moved into store mode."""
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    _seed(vault)
    _skill(vault, ZETA, "zeta", "Use when tuning the zeta engine. Never otherwise.", "Steps for the zeta engine tuning.\n")
    _skill(vault, ALPHA, "alpha", "Use when [[mooring-lines]] are rated. Ask first.")
    _skill(vault, MID, "mid", "Use when planning a passage.")
    _withhold(vault, OTHER, MID, ceiling=0)
    before_migration()
    build_indexes(vault)
    assert migrate_apply(vault) == 0
    _refresh(vault)
    _reset_caches()
    skills_context._HELD.clear()
    return vault


@pytest.fixture
def store_skills_vault(vault, monkeypatch):  # noqa: F811
    return build_store_skills_vault(vault, monkeypatch)


@pytest.fixture(params=["file", "store"])
def governed(request) -> tuple[str, Path]:
    """The mode and the root of a governed vault whose three skills the owner's listing keeps verdicts for."""
    name = "governed_skills_vault" if request.param == "file" else "store_skills_vault"
    return request.param, request.getfixturevalue(name)


def _commit(root: Path, **change) -> None:
    """A governed commit on the store, as the store thread makes one."""
    with connection.open_writer(connection.store_path(root), lease_check=lambda: True) as handle:
        write.commit(CollectionWriter(root, handle), write.StoreChange(write.Origin.GOVERNED, "test", **change))


def _warm(root: Path) -> None:
    first, units = _listing(root)
    again, again_units = _listing(root)
    # The store-mode fixture's own Records collection joins the listing; it is decided live on every request.
    assert _skills(first) == _skills(again) == ["alpha", "mid", "zeta"]
    assert units["held"] == 0 and again_units["held"] == 3


def _skills(block: dict) -> list[str]:
    return [name for name in _names(block) if name in {"alpha", "mid", "zeta"}]


def _cold(root: Path) -> tuple[dict, dict[str, int]]:
    """The same listing decided with no kept verdict at all."""
    skills_context._HELD.clear()
    return _listing(root)


def _identity(block: dict) -> tuple:
    return block["state"], _names(block), block["generation"], block["omitted"]


def _unreadable(mode: str, root: Path):
    """Make the middle skill's page unreadable and say how to undo it."""
    if mode == "store":
        _commit(root, deletes=(write.PageDelete(MID),))
        return lambda: None
    (root / MID).chmod(0)
    return lambda: (root / MID).chmod(0o644)


def _tombstoned(mode: str, root: Path):
    lifecycle.begin_deletion(root, source_rel=MID, trash_rel=f"{KB}/_trash/mid.md")
    return lambda: None


def _edited(mode: str, root: Path):
    if mode == "store":
        _commit(root, puts=(write.PagePut(MID, MID_TEXT.encode()),))
    else:
        (root / MID).write_text(MID_TEXT, encoding="utf-8")
    return lambda: None


def _withheld(mode: str, root: Path):
    """The policy now withholds the middle skill's page from the owner, who is the caller whose verdicts are held."""
    write_rule(root, ceiling=0, audience=OWNER_AUDIENCE)
    _reset_caches()
    return lambda: None


#: Each change, with the skills that both listings then serve and the units of them that the holder still serves: a
#: changed tombstone set or policy is an input of every held verdict, and a changed or unreadable page is the input of its own.
CHANGES = {
    "unreadable": (_unreadable, ["alpha", "zeta"], 2),
    "tombstoned": (_tombstoned, ["alpha", "zeta"], 0),
    "edited": (_edited, ["alpha", "mid", "zeta"], 2),
    "withheld by policy": (_withheld, ["alpha", "zeta"], 0),
}


@pytest.mark.parametrize("change", CHANGES)
def test_a_warm_listing_is_the_cold_listing_after_a_page_changes(governed, change):
    """What the holder serves after the change is what a listing with no holder serves."""
    mode, root = governed
    apply, served, still_held = CHANGES[change]
    _warm(root)

    undo = apply(mode, root)
    try:
        warm, warm_units = _listing(root)
        cold, cold_units = _cold(root)
    finally:
        undo()

    assert _identity(warm) == _identity(cold)
    assert _skills(warm) == _skills(cold) == served
    assert cold_units["held"] == 0
    # The holder still serves what the change left alone, so this case compares a warm listing and not two cold ones.
    assert warm_units["held"] == still_held


def test_a_page_that_the_request_marked_unavailable_is_decided_live_though_its_verdict_is_held(store_skills_vault):
    """A pinned promotion read marks a page that it could not read just now; the unbatched proof refused it for the request."""
    root = store_skills_vault
    _warm(root)

    with read.request_snapshot(root):
        read.request_memo(root).setdefault(egress._PROMOTION_UNAVAILABLE_PATHS, set()).add(MID)
        marked, marked_units = _listing(root)
    unmarked, unmarked_units = _listing(root)

    assert marked_units["held"] == 2 and unmarked_units["held"] == 3
    assert _identity(marked) == _identity(unmarked)


@pytest.mark.parametrize("pinned", [False, True], ids=["unpinned", "pinned request"])
def test_the_batched_proof_accepts_exactly_the_pages_that_the_unbatched_proof_accepts(governed, pinned):
    """Page by page, `_readable_pages` and `_page_local_path(withheld=True)` give one answer, whichever way the page is held."""
    mode, root = governed
    outside, locked, missing = "Outside/readable.md", "Outside/locked.md", f"{KB}/Notes/Missing/gone.md"
    for rel in (outside, locked):
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text("# page\n", encoding="utf-8")
    (root / locked).chmod(0)
    undo = _unreadable(mode, root)
    try:
        paths = [ALPHA, MID, ZETA, outside, locked, missing]
        # A page outside the store has only its file to prove it readable, so the file branch is exercised in both modes.
        assert read.serves_many(root, [ALPHA, outside]) == {ALPHA: mode == "store", outside: False}
        expected = {ALPHA, ZETA, outside}
        with read.request_snapshot(root) if pinned else nullcontext():
            if pinned and mode == "store":
                read.request_memo(root).setdefault(egress._PROMOTION_UNAVAILABLE_PATHS, set()).add(ZETA)
                expected.discard(ZETA)
            unbatched = {path for path in paths if egress._page_local_path(root, path, withheld=True)}
            batched = egress._readable_pages(root, [*paths, ALPHA])
            nothing = egress._readable_pages(root, [])
    finally:
        undo()
        (root / locked).chmod(0o644)

    assert batched == unbatched == expected
    assert nothing == set()


@pytest.mark.parametrize("pinned", [False, True], ids=["unpinned", "pinned request"])
def test_the_batched_stat_gives_each_page_the_stat_that_it_gives_alone(governed, pinned, tmp_path_factory):
    """`page_stats` and `page_stat` agree page by page: a held verdict is keyed on the stat, so a stat that differs would reuse a stale one."""
    mode, root = governed
    outside, missing = "Outside/readable.md", f"{KB}/Notes/Missing/gone.md"
    (root / outside).parent.mkdir(parents=True, exist_ok=True)
    (root / outside).write_text("# page\n", encoding="utf-8")
    elsewhere = tmp_path_factory.mktemp("elsewhere") / "page.md"
    elsewhere.write_text("# page\n", encoding="utf-8")
    # A stored page's file may lag its commit, so the store's row answers and the file's own stat must not.
    os.utime(root / ALPHA, ns=(10**9, 10**9))
    undo = _unreadable(mode, root)
    try:
        paths = [root / rel for rel in (ALPHA, MID, ZETA, outside, missing)] + [elsewhere]
        with read.request_snapshot(root) if pinned else nullcontext():
            alone = {}
            for path in paths:
                try:
                    alone[path] = find_corpus.page_stat(path, root)
                except OSError:
                    pass
            batched = find_corpus.page_stats([*paths, paths[0]], root)
            nothing = find_corpus.page_stats([], root)
    finally:
        undo()

    assert batched == alone and nothing == {}
    # A file that is only unreadable still has its stat, and a stored page whose row is gone has none: it is never answered from its file.
    assert (root / MID in batched) == (mode == "file")
    assert root / missing not in batched and {root / ALPHA, root / outside, elsewhere} <= batched.keys()
    assert (batched[root / ALPHA].st_mtime_ns == (root / ALPHA).stat().st_mtime_ns) == (mode == "file")


def test_a_page_in_a_collection_layer_is_never_held_so_a_held_verdict_never_skips_a_store_decision(tmp_path):
    """The collection store decides the pages that its placement layers hold (`projection_route`), and a held verdict
    is reused only for a page that `_page_local_path` accepts. Both test the placement alone, so no page is both."""
    # The batched readability proof reads no store decision for a held page because of this; if it fails, that proof is unsound.
    for folder in ownership.layer_folders():
        for name in ("SKILL.md", "_collection.md"):
            path = f"{folder}/Example/{name}"
            assert ownership.relevant(path)
            assert not egress._page_local_path(tmp_path, path, withheld=False)

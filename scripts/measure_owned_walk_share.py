"""Measure what a listing cache of the store's folders would remove from a request's corpus walks, and what it keeps.

OpenSpec change `drop-store-mode-tree-walks`, tasks 1.1a and 1.1b. Both gate the listing cache (group 3):

  1.1a  The owned folders' share of the walks: their listings and listed entries against all of them.
        Go when the owned folders hold at least half of the listed entries.
  1.1b  The per-request stat floor that the cache keeps: one stat per owned folder per corpus walk, for the
        corpus walk of a find (`find_corpus.walk_md`) and both census walks (`semantic_contract`). Go when the
        floor's time is below the time of the owned-folder listings that the cache removes.

The script writes the synthetic vault of `scripts/synth_vault.py` into a temporary folder, runs each walk once
under the test recorder (`record_store_reads` in `tests/test_vault_store_graph_readers.py`), and judges each
listed folder by `vault_store.ownership.owns_folder`. It then times, over the owned folders that the walks
listed, one `lstat` of each against one listing of each, as the median of `--repeats` rounds.

It prints one JSON object. Its numbers are evidence for the change's gates: keep them out of the repository.

Usage (each run takes a few minutes at the default size, most of it the recorder's import):
    uv run --frozen python scripts/measure_owned_walk_share.py
    uv run --frozen python scripts/measure_owned_walk_share.py --notes 20000 --repeats 9
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import statistics
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# The recorder lives in a test module, whose imports reach other test modules by both spellings.
for folder in (ROOT, ROOT / "scripts", ROOT / "tests"):
    sys.path.insert(0, str(folder))

import pytest  # noqa: E402
import synth_vault  # noqa: E402
from test_vault_store_graph_readers import record_store_reads  # noqa: E402

from evermatter import find_corpus, semantic_contract  # noqa: E402
from evermatter.kbdir import managed_root  # noqa: E402
from evermatter.vault_store import ownership  # noqa: E402


def walks(vault_root: Path) -> dict[str, Callable[[], object]]:
    """The corpus walk of a find and the two census walks; the page census holds two walks, strict and loose."""
    return {
        "corpus walk": lambda: list(find_corpus.walk_md(managed_root(vault_root))),
        "page census": lambda: semantic_contract._disk_page_census(vault_root),  # noqa: SLF001 - the walk measured
        "identity census": lambda: semantic_contract._build_identity_census(vault_root),  # noqa: SLF001
    }


def recorded(vault_root: Path, walk: Callable[[], object]) -> dict[str, list]:
    monkeypatch = pytest.MonkeyPatch()
    try:
        # No page is stored: the walks list what they list in store mode, where a stored page's file is skipped
        # unstatted but its folder is still listed.
        with record_store_reads(vault_root, monkeypatch, page_paths=set()) as events:
            walk()
        return events
    finally:
        monkeypatch.undo()


def median_seconds(repeats: int, run: Callable[[], None]) -> float:
    times = []
    for _ in range(repeats):
        start = time.perf_counter()
        run()
        times.append(time.perf_counter() - start)
    return statistics.median(times)


def measure(vault_root: Path, repeats: int) -> dict[str, object]:
    report: dict[str, object] = {"walks": {}}
    owned_paths: list[Path] = []
    totals = {"listings": 0, "owned listings": 0, "entries": 0, "owned entries": 0}
    for name, walk in walks(vault_root).items():
        events = recorded(vault_root, walk)
        listings = events["listings"]
        owned = [(folder, count) for folder, count in listings if ownership.owns_folder(folder)]
        owned_folders = {folder for folder, _count in owned}
        report["walks"][name] = {
            "listings": len(listings),
            "owned listings": len(owned),
            "entries": sum(count for _folder, count in listings),
            "owned entries": sum(count for _folder, count in owned),
            # The stats that the walk makes today of the owned folders it lists, and the floor that it keeps
            # under the cache: one stat per owned folder that it lists.
            "owned folder stats today": sum(1 for _call, rel in events["stats"] if rel in owned_folders),
            "stat floor": len(owned),
        }
        for key in totals:
            totals[key] += report["walks"][name][key]
        owned_paths += [vault_root / folder for folder, _count in owned]
    report["totals"] = totals
    report["1.1a owned share of entries"] = totals["owned entries"] / max(totals["entries"], 1)
    report["1.1a owned share of listings"] = totals["owned listings"] / max(totals["listings"], 1)

    def stat_each() -> None:
        for path in owned_paths:
            os.lstat(path)

    def list_each() -> None:
        for path in owned_paths:
            with os.scandir(path) as listing:
                list(listing)

    stat_each(), list_each()  # One round each first, so both rounds read a warm cache.
    floor, listings = median_seconds(repeats, stat_each), median_seconds(repeats, list_each)
    report["1.1b stat floor"] = {
        "stats": len(owned_paths),
        "median seconds": floor,
        "owned listings median seconds": listings,
        "floor below listings": floor < listings,
    }
    report["go"] = {
        "1.1a": report["1.1a owned share of entries"] >= 0.5,
        "1.1b": floor < listings,
    }
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--notes", type=int, default=2000, help="pages of the synthetic vault (default 2000)")
    parser.add_argument("--sources", type=int, default=20, help="Source pages of the synthetic vault (default 20)")
    parser.add_argument("--repeats", type=int, default=5, help="timed rounds of each side of 1.1b (default 5)")
    arguments = parser.parse_args(argv)
    with tempfile.TemporaryDirectory(prefix="owned-walk-share-") as scratch:
        vault_root = Path(scratch) / "vault"
        synth_vault.gen_dense_vault(vault_root, arguments.notes, sources=arguments.sources, ids=True)
        report = measure(vault_root, arguments.repeats)
    report["run"] = {
        "notes": arguments.notes,
        "sources": arguments.sources,
        "folders": len(synth_vault.FOLDERS),
        "repeats": arguments.repeats,
        "platform": platform.platform(),
        "python": platform.python_version(),
    }
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Builds one vault to count on: generated pages in the store, then one of the scoreboard's fixtures.

The pages give the vault its size and the fixture gives the cases what they ask for. Everything follows from
this file and a fixed seed, so two builds hold the same pages.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import random
import sys
from collections.abc import Sequence
from contextlib import AsyncExitStack
from pathlib import Path
from typing import Any

from read_conformance import coordinator, environment, fixtures, serve

SAVE_SECONDS = 600.0
NESTED_ROOT = "Knowledge Base/Notes"  # where a nested vault keeps the folders below
PAGE_FOLDERS = ("Insights/", "Patterns/")  # those of the fixtures' pages
_WORDS = ("harbor tide rope lantern keeper fog bell breakwater mooring pier dock boat sail net crew log chart anchor buoy "
          "winter spring noon dusk dawn north south east west wind rain swell calm ledger roster watch light tower gull cargo "
          "crate").split()


def write_pages(vault: Path, pages: int) -> None:
    """Write linked, tagged pages of one shape: four paragraphs, one observation and six links each."""
    draw = random.Random(7)
    names = [f"Filler page {number:05d}" for number in range(pages)]
    folder = vault / "Insights"
    folder.mkdir(parents=True, exist_ok=True)

    def words(count: int) -> str:
        return " ".join(draw.choice(_WORDS) for _ in range(count))

    for number, name in enumerate(names):
        body = "\n\n".join(f"{words(40)}." for _ in range(4))
        links = "\n".join(f"- see [[{draw.choice(names)}]]" for _ in range(6))
        (folder / f"{name}.md").write_text(
            f"---\ntype: insight\ntitle: {name}\ntags: [filler, t{number % 17}]\nupdated: 2026-02-{number % 28 + 1:02d}\n---\n\n"
            f"# {name}\n\n{body}\n\n## Observations\n- [finding] {words(9)} #filler\n\n## Links\n{links}\n", encoding="utf-8")


def nested(value: Any) -> Any:
    """The arguments of a step or a case for a nested vault. The scoreboard names a page by its path in a flat one."""
    if isinstance(value, dict):
        return {key: nested(item) for key, item in value.items()}
    return f"{NESTED_ROOT}/{value}" if isinstance(value, str) and value.startswith(PAGE_FOLDERS) and value.endswith(".md") else value


async def build(work: Path, pages: int, fixture: str, layout: str) -> None:
    environment.isolate(work)
    from evermatter import init, request_budget, writer_lease
    from evermatter.governance import principal
    from evermatter.vault_store import default_migration

    vault = work / "vault"
    # No client waits for these saves. A busy runner needs more than the usual minute to govern 2,000 pages.
    os.environ[request_budget.BUDGET_ENV_VAR] = str(SAVE_SECONDS)
    writer_lease._MUTATION_REQUEST_BUDGET_SECONDS = SAVE_SECONDS
    async with AsyncExitStack() as stack:
        with principal.library_scope():
            init.init_vault(vault, vault_layout=layout)
        write_pages(vault / NESTED_ROOT if layout == "nested" else vault, pages)
        # The pages go in as files, before the store exists: a save for each page would take minutes.
        stack.enter_context(coordinator.store_mode(work))
        os.environ["EVERMATTER_WRITER_LEASE_TTL"] = "3600"  # a busy machine must not lose the lease within a step
        with principal.library_scope():
            default_migration.migrate_new_vault(vault, why="a vault to count core work on")
        door = await stack.enter_async_context(serve.Door(vault, initialise=False))

        async def call(tool: str, arguments: dict[str, Any]) -> Any:
            return await door.call(tool, nested(arguments) if layout == "nested" else arguments)

        # The first passes over the new pages end before a fixture saves. A save that meets them can be refused.
        for step in ("pages", "fixture"):
            if step == "fixture":
                await fixtures.build(call, fixture)
            warm = await door.warm()
            if not all(warm.values()):
                raise RuntimeError(f"the {pages}-page {fixture} vault did not finish the warm-up of its {step}: {warm}")


def main(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(prog="core_work.vaults")
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--pages", type=int, required=True)
    parser.add_argument("--fixture", choices=sorted(fixtures.FIXTURES), required=True)
    parser.add_argument("--layout", choices=("root", "nested"), default="root")
    arguments = parser.parse_args(argv)
    asyncio.run(build(arguments.work.resolve(), arguments.pages, arguments.fixture, arguments.layout))
    return 0


if __name__ == "__main__":
    code = main(sys.argv[1:])
    sys.stdout.flush()
    os._exit(code)  # the product's service threads do not end with the door

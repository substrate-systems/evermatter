"""Build a nested vault of generated pages, the only layout that the engine serves. argv: work pages"""

import asyncio
import os
import sys
from pathlib import Path

from core_work import vaults
from read_conformance import coordinator, engine, environment, fixtures, serve

work, pages = Path(sys.argv[1]).resolve(), int(sys.argv[2])
environment.isolate(work)
from evermatter import init, state_paths  # noqa: E402
from evermatter.governance import principal  # noqa: E402
from evermatter.vault_store import default_migration  # noqa: E402

vault = work / "vault"
store = state_paths.vault_state_dir(vault) / "collections.sqlite"


async def derive():
    async with serve.Door(vault, initialise=False) as door:
        await door.warm()
        for tool, arguments in fixtures.JUST_SAVED:  # the engine waits for the index that a first save makes
            print("saved:", str((await door.call(tool, arguments)).envelope())[:200], flush=True)
        for _ in range(900):
            if not engine.derivation_pending(store):
                break
            await asyncio.sleep(0.2)
        print("derivation pending:", engine.derivation_pending(store), flush=True)
        os._exit(0)


if vault.exists():  # a second run on the same vault only saves and derives
    with coordinator.store_mode(work):
        asyncio.run(derive())
with principal.library_scope():
    init.init_vault(vault, vault_layout="nested")
vaults.write_pages(vault / "Knowledge Base", pages)
with coordinator.store_mode(work):
    with principal.library_scope():
        default_migration.migrate_new_vault(vault, why="a vault to count the engine on")
    asyncio.run(derive())

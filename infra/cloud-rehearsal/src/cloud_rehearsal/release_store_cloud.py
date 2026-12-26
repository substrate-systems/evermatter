"""Image-side script for the store modes: release `vault-store-cloud-v1` in a derived image, or withhold it.

The batch under test ships its Cloud store capability dark: cell-init refuses a migration key with
`CELL_STORE_NOT_RELEASED` until a release adds the capability to `RELEASED`. The measurement needs the
release that will enable it, so `build.release_store_cloud` copies this file into a derived-image build and
runs it as root. It appends one rebinding of `RELEASED` to the installed `collection_store/capability.py`,
which every gate reads at call time, after checking with `ast` that the module defines both names at module
level. Only the standard library is used, because it runs under the cell image's interpreter.

With the argument `withhold` it takes the capability out instead: the store-move mode needs a cell image that
answers as a release from before the capability did.
"""

from __future__ import annotations

import ast
import importlib.util
import pathlib
import sys

REQUIRED = ("RELEASED", "VAULT_STORE_CLOUD_V1")
LINES = {
    "release": "\nRELEASED = RELEASED | frozenset({VAULT_STORE_CLOUD_V1})  # rehearsal image only\n",
    "withhold": "\nRELEASED = RELEASED - frozenset({VAULT_STORE_CLOUD_V1})  # rehearsal image only\n",
}


def main(action: str = "release") -> None:
    for name in ("evermatter", "exomem"):  # an image from before the rename holds `exomem`
        spec = importlib.util.find_spec(name)
        if spec is not None and spec.submodule_search_locations:
            break
    else:
        raise SystemExit("the evermatter package is not installed")
    target = pathlib.Path(next(iter(spec.submodule_search_locations))) / "collection_store" / "capability.py"
    source = target.read_text(encoding="utf-8")
    defined = {node.targets[0].id for node in ast.parse(source).body
               if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name)}
    defined |= {node.target.id for node in ast.parse(source).body
                if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name)}
    missing = [name for name in REQUIRED if name not in defined]
    if missing:
        raise SystemExit(f"capability.py defines no module-level {', '.join(missing)}")
    target.write_text(source + LINES[action], encoding="utf-8")
    # Bytecode records the source's mtime and size, so a stale file is ignored; removing it keeps the layer clean.
    for stale in target.parent.glob("__pycache__/capability.*.pyc"):
        stale.unlink()


if __name__ == "__main__":
    main(*sys.argv[1:])

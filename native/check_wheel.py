# /// script
# requires-python = ">=3.11"
# dependencies = ["lief==1.0.0"]
# ///
"""Check a crate's companion wheel before it can enter an install: native code, notices and SQLite linkage.

Python's built-in SQLite owns the store's POSIX locks, and a second SQLite copy in the same process can lose
them. So a crate that builds a Python extension links no SQLite. A crate that builds its own executable runs in
its own process, and it may compile SQLite in when its manifest names the Cargo ``links`` key:

    [package.metadata.evermatter]
    allowed-linkage = ["sqlite3"]

A dynamic SQLite library is refused in every case: the wheel cannot carry its version.

Usage: uv run --no-project --script native/check_wheel.py native/<crate> <wheel> [--target <triple>]
"""

from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path, PurePosixPath
from zipfile import ZipFile

import lief

#: The Cargo ``links`` key and symbol prefix of SQLite, which libsqlite3-sys declares.
SQLITE = "sqlite3"


def check_wheel(crate: Path, wheel: Path, target: str | None) -> None:
    manifest = (crate / "Cargo.toml").resolve()
    # A bundled library can lose its symbols when stripped. Cargo still records its native linkage.
    command = ["cargo", "metadata", "--locked", "--format-version", "1", "--manifest-path", str(manifest)]
    if target:
        command.extend(["--filter-platform", target])
    metadata = json.loads(subprocess.check_output(command))
    [root] = [package for package in metadata["packages"] if Path(package["manifest_path"]) == manifest]
    allowed = frozenset(((root.get("metadata") or {}).get("evermatter") or {}).get("allowed-linkage", ()))
    for package in metadata["packages"]:
        links = package["links"] or ""
        if links and links not in allowed:
            check_library(links, package["name"])

    with ZipFile(wheel) as archive:
        names = archive.namelist()
        extensions = [name for name in names if name.endswith((".so", ".pyd"))]
        native = extensions + [name for name in names if _is_script(name)]
        if not native:
            raise SystemExit(f"No native extension or executable in {wheel}")
        if extensions and allowed:
            # The allowance is for a separate process; an extension module shares Python's.
            raise SystemExit(f"{wheel} holds an extension module, so its crate may not allow {sorted(allowed)}")
        if not any(name.endswith("/licenses/THIRD-PARTY.txt") and archive.getinfo(name).file_size for name in names):
            raise SystemExit(f"No dependency notices in {wheel}")
        for name in native:
            binary = lief.parse(archive.read(name))
            if binary is None:
                raise SystemExit(f"Cannot read the native dependencies of {name}")
            for library in binary.abstract.libraries:
                check_library(library, name)
            if SQLITE in allowed:
                continue
            for symbol in binary.symbols:
                if str(symbol.name).lstrip("_").startswith(f"{SQLITE}_"):
                    raise SystemExit(f"{name} links SQLite through {symbol.name}")


def _is_script(name: str) -> bool:
    """A file that the installer puts in the environment's scripts directory, beside its interpreter."""
    parts = PurePosixPath(name).parts
    return len(parts) == 3 and parts[0].endswith(".data") and parts[1] == "scripts"


def check_library(library: str | bytes, source: str) -> None:
    if isinstance(library, bytes):
        library = library.decode("utf-8", "surrogateescape")
    if "sqlite" in library.casefold() or "sqlcipher" in library.casefold():
        raise SystemExit(f"{source} links SQLite through {library}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("crate", type=Path, help="The crate directory, such as native/read-engine")
    parser.add_argument("wheel", type=Path)
    parser.add_argument("--target")
    args = parser.parse_args()
    check_wheel(args.crate, args.wheel, args.target)

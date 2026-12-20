# /// script
# requires-python = ">=3.11"
# dependencies = ["lief==1.0.0"]
# ///
"""Reject a second SQLite implementation before the native wheel can enter an install."""

from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path
from zipfile import ZipFile

import lief


def check_wheel(wheel: Path, manifest: Path, target: str | None) -> None:
    # A bundled library can lose its symbols when stripped. Cargo still records its native linkage.
    command = ["cargo", "metadata", "--locked", "--format-version", "1", "--manifest-path", str(manifest)]
    if target:
        command.extend(["--filter-platform", target])
    metadata = json.loads(subprocess.check_output(command))
    for package in metadata["packages"]:
        check_library(package["links"] or "", package["name"])

    with ZipFile(wheel) as archive:
        extensions = [name for name in archive.namelist() if name.endswith((".so", ".pyd"))]
        if not extensions:
            raise SystemExit(f"No native extension in {wheel}")
        if not any(path.endswith("/licenses/THIRD-PARTY.txt") and archive.getinfo(path).file_size
                   for path in archive.namelist()):
            raise SystemExit(f"No dependency notices in {wheel}")
        for name in extensions:
            binary = lief.parse(archive.read(name))
            if binary is None:
                raise SystemExit(f"Cannot read the native dependencies of {name}")
            for library in binary.abstract.libraries:
                check_library(library, name)
            for symbol in binary.symbols:
                if str(symbol.name).lstrip("_").startswith("sqlite3_"):
                    raise SystemExit(f"{name} links SQLite through {symbol.name}")


def check_library(library: str | bytes, source: str) -> None:
    if isinstance(library, bytes):
        library = library.decode("utf-8", "surrogateescape")
    if "sqlite" in library.casefold() or "sqlcipher" in library.casefold():
        raise SystemExit(f"{source} links SQLite through {library}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("wheel", type=Path)
    parser.add_argument("--manifest", type=Path, default=Path(__file__).parent / "catalogue-read-model/Cargo.toml")
    parser.add_argument("--target")
    args = parser.parse_args()
    check_wheel(args.wheel, args.manifest, args.target)

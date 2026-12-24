"""One scanner for the removal suites: every file under the given folders that still holds some words.

The words are looked for in file names, in the raw bytes of every file, and in every stored value of every SQLite
table, because a long value spreads over several pages of its file. Each text is read plain, as a file name, with one
and two layers of JSON escapes and with base64 runs decoded. Letters are compared without case, as removal does.
"""

from __future__ import annotations

import base64
import binascii
import json
import re
import sqlite3
import subprocess
import sys
import tempfile
from collections.abc import Iterable, Iterator
from pathlib import Path

from evermatter.statement_removal.report import Outcome
from evermatter.vault import slugify_title

_BASE64_RUN = re.compile(rb"[A-Za-z0-9+/_-]{8,}")


def _forms(needle: str) -> list[bytes]:
    folded = needle.casefold()
    once = json.dumps(folded)[1:-1]
    written = {folded, once.lower(), json.dumps(once)[1:-1].lower(), slugify_title(needle)}
    return [form.encode("utf-8") for form in written - {""}]


def _decoded(data: bytes) -> Iterator[bytes]:
    for run in _BASE64_RUN.findall(data):
        run = run.translate(bytes.maketrans(b"-_", b"+/"))
        # A byte in front of a stored value can look like base64 too, so each of the four alignments is read.
        for start in range(4):
            part = run[start:]
            try:
                yield base64.b64decode(part[: len(part) // 4 * 4] or b"")
                yield base64.b64decode(part + b"=" * (-len(part) % 4))
            except binascii.Error:
                continue


def _folded(data: bytes) -> bytes:
    return data.decode("utf-8", errors="surrogateescape").casefold().encode("utf-8", errors="surrogateescape")


def holds(data: bytes, needles: Iterable[str]) -> bool:
    forms = [form for needle in needles for form in _forms(needle)]
    if any(form in _folded(data) for form in forms):
        return True
    return any(form in _folded(piece) for piece in _decoded(data) for form in forms)


def _table_places(file: Path, needles: list[str]) -> Iterator[str]:
    conn = sqlite3.connect(file, timeout=5)
    try:
        for (table,) in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND sql NOT LIKE 'CREATE VIRTUAL TABLE%'"
        ).fetchall():
            for row in conn.execute(f'SELECT * FROM "{table}"'):
                values = [value.encode("utf-8") if isinstance(value, str) else value for value in row]
                if any(isinstance(value, bytes) and holds(value, needles) for value in values):
                    yield f":{table}"
                    break
    finally:
        conn.close()


#: Another process copies the files. A process that opens and closes a database file by itself drops the locks that its
#: own SQLite connections hold on it, and the memory under test runs in this process.
_COPY = """
import os, shutil, sys
source, target = sys.argv[1:]
for folder, _folders, names in os.walk(source):
    into = os.path.join(target, os.path.relpath(folder, source))
    os.makedirs(into, exist_ok=True)
    for name in names:
        try:
            shutil.copyfile(os.path.join(folder, name), os.path.join(into, name))
        except (FileNotFoundError, shutil.SpecialFileError):
            pass  # A journal that its last connection removed meanwhile holds nothing.
"""


def places(roots: Iterable[Path], needles: Iterable[str]) -> list[str]:
    """Every file, and table inside it, whose name or content holds one of the needles."""
    wanted, found = list(needles), set()
    for root in roots:
        with tempfile.TemporaryDirectory() as copied:
            subprocess.run([sys.executable, "-I", "-c", _COPY, str(root), copied], check=True)
            contents = {file: file.read_bytes() for file in Path(copied).rglob("*") if file.is_file()}
            # Every file is read before a database is opened: opening one folds its journal in and removes it.
            for file, data in contents.items():
                name = file.relative_to(copied).as_posix()
                if holds(name.encode("utf-8"), wanted):
                    found.add(f"{name} (name)")
                if holds(data, wanted):
                    found.add(name)
                if data.startswith(b"SQLite format 3\x00"):
                    found |= {name + place for place in _table_places(file, wanted)}
    return sorted(found)


def is_done(outcomes: Iterable[Outcome]) -> bool:
    """Whether nothing waits and nothing stays."""
    return all(outcome.state == "done" for outcome in outcomes)

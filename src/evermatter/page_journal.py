"""The append-only record of the pages that a maintenance job wrote, in the vault's state folder.

A job that must tell later what it wrote keeps one such file. A line is one JSON object with a
string `path`. The record holds no page text, because it lies outside the erasure of a captured
Source. `append` reaches the disk before it returns, so a line exists before the page it describes
changes. A crash can cut the last line short: `lines` skips it, and the next `append` starts on a
new line instead of joining it. The job that owns a file decides what its lines mean.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from . import state_paths


class PageJournal:
    """One job's record file in a vault's state folder."""

    def __init__(self, root: Path, filename: str) -> None:
        self.root = root
        self.path = state_paths.vault_state_dir(root) / filename

    def lines(self) -> Iterator[dict[str, Any]]:
        """Each readable line in the order written; a cut-short or foreign line is no line."""
        try:
            texts = self.path.read_text(encoding="utf-8").splitlines()
        except FileNotFoundError:
            return
        for text in texts:
            try:
                line = json.loads(text)
            except ValueError:
                continue  # a line that a crash cut short
            if isinstance(line, dict) and isinstance(line.get("path"), str):
                yield line

    def append(self, lines: list[dict[str, Any]]) -> None:
        """Append the lines and reach the disk before returning."""
        state_paths.ensure_vault_state_dir(self.root)
        payload = "".join(
            json.dumps(line, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
            for line in lines
        )
        descriptor = os.open(self.path, os.O_RDWR | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            if os.fstat(descriptor).st_size:
                os.lseek(descriptor, -1, os.SEEK_END)
                if os.read(descriptor, 1) != b"\n":
                    # A line that a crash cut short must not swallow the first new one.
                    payload = "\n" + payload
            os.write(descriptor, payload.encode("utf-8"))
            os.fsync(descriptor)
        finally:
            os.close(descriptor)

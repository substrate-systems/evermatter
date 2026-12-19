"""Replace a small state file so a power cut leaves the old file or the new one, whole.

A cloud cell's hourly backup copies a block snapshot of its volume, which is the
state a power cut would leave (move-cloud-cells-to-local-storage D9). A file
written to a temporary name and renamed over the old one without a sync can
come back empty after that, and a truncated config silently resets a tenant's
settings. Syncing the new content before the rename makes the guarantee
independent of the filesystem's mount options.
"""

from __future__ import annotations

import contextlib
import os
import uuid
from collections.abc import Callable
from pathlib import Path


def temporary_name(target: str) -> str:
    """The sibling name `replace_text` writes before its rename; a crash can leave one behind."""
    return f".{target}.{uuid.uuid4().hex}.tmp"


def is_temporary_name(name: str, target: str) -> bool:
    """Whether `name` is a leftover `replace_text` temporary for the file named `target`."""
    head, tail = f".{target}.", ".tmp"
    middle = name[len(head) : -len(tail)] if name.startswith(head) and name.endswith(tail) else ""
    return len(middle) == 32 and all(char in "0123456789abcdef" for char in middle)


def replace_text(
    path: Path,
    text: str,
    *,
    encoding: str = "utf-8",
    newline: str | None = None,
    sync: bool = True,
    recheck: Callable[[], None] = lambda: None,
) -> None:
    """Write `text` to a sibling temporary file, sync it, then rename it over `path`.

    The rename is durable only once the directory is synced too; a caller
    that needs that (governance `durable_json`) syncs it after this returns.
    `sync=False` skips the file sync for a value that never outlives its process.
    After a power loss, `path` can then be empty or hold an older value.
    On Windows a reader holding `path` open refuses the rename for as long as
    it holds it, so the rename waits that out as every vault write does.
    `recheck` re-proves the caller's precondition, such as a path guard, before the
    rename and after each refused attempt; when it raises, `path` stays as it was.
    """

    # Imported here: vault imports modules that write through this one.
    from .vault import replace_tolerating_transient_sharing

    temporary = path.with_name(temporary_name(path.name))
    try:
        with open(temporary, "w", encoding=encoding, newline=newline) as handle:
            handle.write(text)
            handle.flush()
            if sync:
                os.fsync(handle.fileno())
        recheck()
        replace_tolerating_transient_sharing(lambda: os.replace(temporary, path), recheck=recheck)
    except BaseException:
        with contextlib.suppress(OSError):
            temporary.unlink(missing_ok=True)
        raise

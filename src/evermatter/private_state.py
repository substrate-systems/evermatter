"""Owner-only stores under a vault's state directory.

Held uploads, upload sessions and the archive-expansion locks each keep one
directory here. A store is private (0700) whoever created it, and each record
lands whole through a rename, so a reader never sees half of one.
"""

from __future__ import annotations

import json
import os
import stat
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path


def store(vault_root: Path, dirname: str) -> Path:
    """The directory `dirname` under the vault's state directory, created and kept owner-only."""
    from .state_paths import ensure_vault_state_dir

    path = ensure_vault_state_dir(vault_root) / dirname
    path.mkdir(mode=0o700, exist_ok=True)
    # `mkdir` leaves an existing directory as it was; a store is private whoever created it.
    info = os.lstat(path)
    if not stat.S_ISDIR(info.st_mode):
        raise OSError(f"{dirname} store is not a directory: {path}")
    if os.name == "posix":
        if info.st_uid != os.geteuid():
            raise OSError(f"{dirname} store is owned by another user: {path}")
        if stat.S_IMODE(info.st_mode) != 0o700:
            os.chmod(path, 0o700)
    return path


def remove(*paths: Path) -> None:
    """Unlink each path; one that is gone or cannot be removed is left to its store's sweep."""
    for path in paths:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass


def trim(store: Path, *, seconds: float, most_bytes: int, spare: int = 0) -> None:
    """Drop the files of a disposable store that are past their age, then the oldest above the size bound.

    The size never costs the `spare` newest files.
    """
    files = []
    for path in store.iterdir():
        try:
            info = path.lstat()
        except OSError:
            continue
        if stat.S_ISDIR(info.st_mode):
            continue
        if time.time() - info.st_mtime >= seconds:
            remove(path)
        else:
            files.append((info.st_mtime, info.st_size, path))
    total = sum(size for _, size, _ in files)
    for _, size, path in sorted(files)[: max(len(files) - spare, 0)]:
        if total <= most_bytes:
            break
        remove(path)
        total -= size


@contextmanager
def stage_record(
    store: Path, stem: str, record: dict, *, temp_suffix: str, durable: bool = False,
) -> Iterator[Path]:
    """Keep a whole record under a temporary name until the caller publishes it."""
    descriptor, raw = tempfile.mkstemp(prefix=f"{stem}.", suffix=temp_suffix, dir=store)
    temporary = Path(raw)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as sink:
            json.dump(record, sink)
            if durable:
                sink.flush()
                os.fsync(sink.fileno())
        yield temporary
    finally:
        remove(temporary)


def write_record(
    store: Path, stem: str, record: dict, *, temp_suffix: str, durable: bool = False,
    create_only: bool = False,
) -> None:
    """Write `<stem>.json` whole through a temp named `<stem>.*<temp_suffix>`, which the store's sweep owns.

    A `durable` record reaches the disk before the rename that publishes it. The store's folder entry is
    the caller's to flush, once for a batch of records, with `sync_directory`. A `create_only` record is
    published by a hard link, so it never replaces one already there (`FileExistsError`).
    """
    with stage_record(store, stem, record, temp_suffix=temp_suffix, durable=durable) as temporary:
        path = store / f"{stem}.json"
        if create_only:
            os.link(temporary, path)
        else:
            os.replace(temporary, path)


def sync_directory(store: Path) -> None:
    """Flush the store's folder entries, so records renamed into it survive a crash."""
    from .governance.transaction import fsync_directory

    fsync_directory(store)

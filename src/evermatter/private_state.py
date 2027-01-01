"""Owner-only stores under a vault's state directory.

Held uploads, upload sessions and the archive-expansion locks each keep one
directory here. A store is private (0700) whoever created it, and each record
lands whole through a rename, so a reader never sees half of one.

`require_owner_only` is the check for one private file that is already open: nobody
but the account that runs the service may be able to use it.
"""

from __future__ import annotations

import errno
import json
import os
import shlex
import stat
import tempfile
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

if os.name == "nt":  # pragma: no cover - exercised on Windows deployments
    import msvcrt
else:
    import fcntl


class NotOwnerOnly(OSError):
    """The owner or the rights of a private file admit another account. `repair` is the command, run beside the file."""

    def __init__(self, repair: str) -> None:
        super().__init__("the owner or the rights of this private file admit another account")
        self.repair = repair


def require_owner_only(path: Path, descriptor: int) -> None:
    """Raise `NotOwnerOnly` unless the owner and rights of the open file `descriptor` at `path` admit this account alone.

    A group that holds nobody else is no other account: Kubernetes gives a restored volume's files
    group access through `fsGroup`, and a user-private group is the Linux default. On Windows the
    file may admit the account, SYSTEM and Administrators, as the state directory itself does.
    """
    if os.name == "nt":
        _require_owner_only_on_windows(path, descriptor)
        return
    info = os.fstat(descriptor)
    mode = stat.S_IMODE(info.st_mode)
    steps = []
    if info.st_uid != os.geteuid():
        steps.append(f"chown -h {os.geteuid()} {shlex.quote(path.name)}")
    if mode & 0o007 or (mode & 0o070 and not _group_is_this_account(info, descriptor)):
        steps.append(f"chmod 600 {shlex.quote(path.name)}")
    if steps:
        raise NotOwnerOnly(" && ".join(steps))


def _group_is_this_account(info: os.stat_result, descriptor: int) -> bool:
    from ._hooks.evermatter_continuation_checkpoint import _private_group_for_user

    if not hasattr(os, "listxattr") or not _private_group_for_user(os.geteuid(), info.st_gid):
        return False
    # The mode shows only the mask of an access list, which can name more accounts than the group.
    try:
        attributes = os.listxattr(descriptor)
    except OSError as error:
        return error.errno in {errno.ENOTSUP, errno.EOPNOTSUPP}
    return not {"system.posix_acl_access", "system.nfs4_acl", "system.cifs_acl"}.intersection(attributes)


def _require_owner_only_on_windows(path: Path, descriptor: int) -> None:
    import msvcrt

    from . import mutation_lock as windows

    # A handle that was opened to read the bytes may not read the access list, so a second one does.
    handle = windows._windows_open_path(path, directory=False)
    try:
        if windows._windows_handle_identity(handle) != windows._windows_handle_identity(
            msvcrt.get_osfhandle(descriptor)
        ):
            raise OSError("private file changed while its access was read")
        sddl = windows._windows_dacl_sddl_for_handle(handle)
    finally:
        windows._windows_close_handle(handle)
    sid = windows._windows_current_user_sid()
    repair = _windows_repair(path.name, sddl, sid)
    if repair is not None:
        raise NotOwnerOnly(repair)


def _windows_repair(name: str, sddl: str, sid: str) -> str | None:
    """The command that leaves the file to the account, SYSTEM and Administrators; None when it is so already."""
    from . import mutation_lock as windows

    owner = windows._windows_sddl_owner(sddl)
    trusted_owner = owner is not None and (
        windows._windows_owner_admits_current_user(owner, sid)
        or owner.casefold() in windows._WINDOWS_ADMINISTRATORS_SPELLINGS | {"sy", "s-1-5-18"}
    )
    if trusted_owner and windows._windows_private_dacl_is_valid(sddl, sid, directory=False):
        return None
    rights = windows._windows_private_dacl_repair_command(Path(name), sid, directory=False)
    if trusted_owner:
        return rights
    quoted = "'" + name.replace("'", "''") + "'"
    return f"icacls.exe {quoted} /setowner '*{sid}'; if ($LASTEXITCODE -eq 0) {{ {rights} }}"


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


@contextmanager
def mutex(path: Path, *, seconds: float | None = None) -> Iterator[None]:
    """Hold the lock file `path` against every other process and thread; the OS releases a dead holder. With ``seconds`` a holder that
    lives and never ends costs no longer than that, and the caller gets `TimeoutError`."""
    until = None if seconds is None else time.monotonic() + seconds
    with path.open("a+b") as handle:
        if os.name == "nt":  # pragma: no cover - exercised on Windows deployments
            handle.seek(0)
            if not handle.read(1):
                handle.write(b"\0")
                handle.flush()
            handle.seek(0)
            _locked(lambda: msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK if until is None else msvcrt.LK_NBLCK, 1), until)
        else:
            _locked(lambda: fcntl.flock(handle.fileno(), fcntl.LOCK_EX | (0 if until is None else fcntl.LOCK_NB)), until)
        try:
            yield
        finally:
            if os.name == "nt":  # pragma: no cover - exercised on Windows deployments
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _locked(take: Callable[[], None], until: float | None) -> None:
    while True:
        try:
            return take()
        except OSError as error:
            if until is None or error.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                raise
            if time.monotonic() >= until:
                raise TimeoutError("another process holds this") from error
        time.sleep(0.02)


def sync_directory(store: Path) -> None:
    """Flush the store's folder entries, so records renamed into it survive a crash."""
    from .governance.transaction import fsync_directory

    fsync_directory(store)

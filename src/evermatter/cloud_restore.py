"""Stage the signed restore source on the exact authorised destination."""

from __future__ import annotations

import asyncio
import os
import stat
import subprocess
import sys
import tempfile
import time
from contextlib import ExitStack
from pathlib import Path

from . import cell_backup_store, cloud_cell, cloud_grant
from .cell_backup import discard_read_comparison_state
from .cloud_mount import open_mount_root, sync_mount
from .cloud_restore_permission import CloneSource, ResticSource, request_permission


def _remaining(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("the restore permission expired")
    return remaining


def _restic_repository(source: ResticSource, cell_id: str) -> str:
    endpoint = os.environ.get(cloud_grant.BACKUP_ENDPOINT_ENV, "")
    bucket = os.environ.get(cloud_grant.BACKUP_BUCKET_ENV, "")
    destination = cloud_grant.Destination.parse(endpoint, bucket)
    if destination is None or destination.scheme != "https":
        raise ValueError("the restore Job lacks its pinned backup repository")
    path = f"cells/{cell_id}"
    if source.repository_generation is not None:
        path += f"/repo-{source.repository_generation}"
    repository = f"s3:{endpoint.rstrip('/')}/{bucket}/{path}"
    if repository != source.repository:
        raise ValueError("the restore permission names another backup repository")
    return repository


def _stage_command(
    source: CloneSource | ResticSource, *, repository: str | None, clone_fd: int | None,
    attempt_fd: int, data: Path, roots: tuple[str, ...], deadline: float,
) -> None:
    incoming = f"/proc/self/fd/{attempt_fd}/incoming"
    if isinstance(source, ResticSource):
        includes = [part for root in roots for part in ("--include", f"/{root}")]
        with tempfile.TemporaryDirectory(prefix="cell-restore-") as scratch:
            subprocess.run(
                ["restic", "--no-lock", "--repo", repository, "--cache-dir", scratch, "restore",
                 f"{source.snapshot_id}:{data}", "--target", incoming, *includes],
                env={**os.environ, "TMPDIR": scratch}, pass_fds=(attempt_fd,),
                check=True, timeout=_remaining(deadline),
            )
    else:
        subprocess.run(
            ["cp", "-a", "--", *(f"/proc/self/fd/{clone_fd}/{root}" for root in roots), incoming],
            pass_fds=(attempt_fd, clone_fd), check=True, timeout=_remaining(deadline),
        )


def _validate_roots(roots: tuple[str, ...], descriptor: int, *, missing_allowed: bool = False) -> list[str]:
    present = []
    for root in roots:
        try:
            entry = os.stat(root, dir_fd=descriptor, follow_symlinks=False)
        except FileNotFoundError:
            if not missing_allowed:
                raise
        else:
            if not stat.S_ISDIR(entry.st_mode):
                raise ValueError("the restore root is not a directory")
            present.append(root)
    return present


def run_protected_restore(
    *, operation_id: str, snapshot_id: str | None, data: Path, clone: Path, roots: tuple[str, ...],
) -> None:
    """Retain the prior data and leave a failed or partial attempt for the executor."""
    if sys.platform != "linux":
        raise OSError("the protected restore worker requires Linux")
    cell_id = cloud_cell.configured_cell_id()
    permission = asyncio.run(request_permission(cell_id, operation_id))
    deadline = time.monotonic() + (permission.exp - time.time())
    source = permission.source
    repository = None
    if isinstance(source, ResticSource):
        if source.snapshot_id != snapshot_id:
            raise ValueError("the Job and its permission name different snapshots")
        repository = _restic_repository(source, cell_id)
    elif snapshot_id is not None or source.mount.physical_device_id == permission.destination.physical_device_id:
        raise ValueError("the restore permission does not name a separate clone")

    with ExitStack() as opened:
        data_fd = opened.enter_context(open_mount_root(data, read_only=False))
        clone_fd = None
        if isinstance(source, CloneSource):
            clone_fd = opened.enter_context(open_mount_root(clone, read_only=True))
            if os.fstat(clone_fd).st_dev == os.fstat(data_fd).st_dev:
                raise OSError("the clone is mounted from the destination's own filesystem")
            _validate_roots(roots, clone_fd)
        prior = _validate_roots(roots, data_fd, missing_allowed=True)
        _remaining(deadline)

        # A previous process may have partially published these roots. Only separate recovery can continue it.
        attempt = f".restore-{operation_id}"
        os.mkdir(attempt, mode=0o700, dir_fd=data_fd)
        directory_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        attempt_fd = os.open(attempt, directory_flags, dir_fd=data_fd)
        opened.callback(os.close, attempt_fd)
        os.mkdir("incoming", mode=0o700, dir_fd=attempt_fd)
        os.mkdir("prior", mode=0o700, dir_fd=attempt_fd)
        incoming_fd = os.open("incoming", directory_flags, dir_fd=attempt_fd)
        opened.callback(os.close, incoming_fd)
        prior_fd = os.open("prior", directory_flags, dir_fd=attempt_fd)
        opened.callback(os.close, prior_fd)

        _stage_command(source, repository=repository, clone_fd=clone_fd, attempt_fd=attempt_fd,
                       data=data, roots=roots, deadline=deadline)
        _validate_roots(roots, incoming_fd)
        discard_read_comparison_state(incoming_fd)
        cell_backup_store.check_restore(Path(f"/proc/self/fd/{incoming_fd}"), data / "vault")
        sync_mount(data_fd)
        for root in prior:
            _remaining(deadline)
            os.rename(root, root, src_dir_fd=data_fd, dst_dir_fd=prior_fd)
        os.fsync(prior_fd)
        os.fsync(data_fd)
        for root in roots:
            _remaining(deadline)
            os.rename(root, root, src_dir_fd=incoming_fd, dst_dir_fd=data_fd)
        os.fsync(incoming_fd)
        os.fsync(data_fd)

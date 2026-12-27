"""Cloud backup and restore Jobs. The cell owns the paths and retention policy."""

from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import tempfile
import time
from contextlib import ExitStack
from datetime import datetime
from pathlib import Path
from uuid import uuid4

import httpx

from . import cell_backup_store, cloud_cell, cloud_grant, durable_write, machine_paths
from .media_edge_store import URL_ENV as MEDIA_EDGE_URL_ENV
from .originals import is_sha256
from .reserved_paths import (
    CATALOGUE_BACKUP_EXCLUDE_NAMES,
    FACE_INDEX_NAMES,
    ORIGINAL_KEPT_COPY_NAMES,
)

DATA = Path("/data")
CLONE = Path("/snapshot")
TERMINATION_LOG = Path("/dev/termination-log")
MEDIA_MANIFEST = Path("/tmp/media-manifest.json")
# nosemgrep: ep-word-set -- The backup/restore contract fixes these volume roots.
BACKUP_ROOTS = ("vault", "host")
_COMPARISON_STATE = cloud_cell.READ_COMPARISON_STATE_NAME
STATE_EXCLUDES = (
    *CATALOGUE_BACKUP_EXCLUDE_NAMES, *FACE_INDEX_NAMES, *ORIGINAL_KEPT_COPY_NAMES,
    _COMPARISON_STATE, f".{_COMPARISON_STATE}.*.tmp",
)
# The closed retention names and restic flags in the Job contract.
DAILY_RETENTION = ("--keep-daily", "7", "--keep-weekly", "4")
# "restore-point" tags its snapshot for a store migration and does not prune, as "none" does not.
RETENTION = {  # nosemgrep: ep-word-set -- the backup Job's fixed retention protocol.
    "daily": DAILY_RETENTION, "hourly": ("--keep-hourly", "24", *DAILY_RETENTION), "none": (), "restore-point": (),
}
RESTORE_POINT_TAG = "store-migration-restore-point"
# Part of the hosted-tenant-cell retention protocol: changing it is a contract change that ships in a release.
RESTORE_POINT_SECONDS = 14 * 86400
CENSUS_SECONDS = STORAGE_SECONDS = 10
MANIFEST_SECONDS = 180
COLLECT_BY_SECONDS = 720
# The command starts after the Job's deadline begins. Keep a separate cutoff and a bounded TERM wait.
PRUNE_BY_SECONDS = 840
PRUNE_TERM_GRACE_SECONDS = 15
PRUNE_POLL_SECONDS = 0.1


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        # argparse's diagnostic can echo an unrecognized argument or a grant.
        raise ValueError from None


def _fail(code: str) -> int:
    try:
        TERMINATION_LOG.write_text(code, encoding="ascii")
    except OSError:
        pass
    return 1


def _run(argv: list[str], *, stdout=None) -> subprocess.CompletedProcess[bytes]:
    try:
        return subprocess.run(argv, stdout=stdout, check=False)
    except OSError:
        return subprocess.CompletedProcess(argv, 127)


def _expired_restore_points(listing: bytes, now: float) -> list[str]:
    """Return the ids of restore points older than the window. Raises ValueError on a listing it cannot read."""
    expired = []
    for snapshot in json.loads(listing):
        taken = datetime.fromisoformat(snapshot["time"])
        if taken.tzinfo is None or not is_sha256(snapshot["id"]):
            raise ValueError
        if now - taken.timestamp() > RESTORE_POINT_SECONDS:
            expired.append(snapshot["id"])
    return expired


def _pruned(flags: tuple[str, ...], tag: str, started: float) -> bool:
    deadline = started + PRUNE_BY_SECONDS
    stopping = False

    def stop(_signum, _frame):
        nonlocal stopping
        stopping = True

    def finished(argv: list[str], stdout=None) -> bool:
        if stopping or time.monotonic() >= deadline:
            return False
        process = subprocess.Popen(argv, stdout=stdout)
        while not stopping:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                status = process.wait(timeout=min(remaining, PRUNE_POLL_SECONDS))
            except subprocess.TimeoutExpired:
                continue
            return status == 0 and not stopping
        # Give restic a chance to release its repository lock before the Job stops.
        process.terminate()
        process.wait(timeout=PRUNE_TERM_GRACE_SECONDS)
        return False

    # The CLI can be PID 1. Keep the handler lightweight and forward TERM from the wait loop.
    previous = signal.signal(signal.SIGTERM, stop)
    try:
        with tempfile.TemporaryFile() as listing:
            if not finished(["restic", "snapshots", "--json", "--tag", RESTORE_POINT_TAG], stdout=listing):
                return False
            listing.seek(0)
            # A listing this Job cannot read fails the prune: a guessed expiry would drop or keep the wrong point.
            expired = _expired_restore_points(listing.read(), time.time())
        # restic tag with no snapshot id rewrites every snapshot, so an empty list must skip the call.
        if expired and not finished(["restic", "tag", "--remove", RESTORE_POINT_TAG, *expired]):
            return False
        return finished(["restic", "forget", "--group-by", "", *flags, "--keep-tag", tag,
                         "--keep-tag", RESTORE_POINT_TAG, "--prune"])
    except (OSError, ValueError, TypeError, KeyError, RecursionError, subprocess.TimeoutExpired):
        return False
    finally:
        signal.signal(signal.SIGTERM, previous)


def _append_report(value: bytes) -> None:
    try:
        with TERMINATION_LOG.open("ab") as report:
            report.write(value)
    except OSError:
        pass


def _backup_report(snapshot: str, captured_at: str, *, collect: bool, started: float) -> int:
    try:
        TERMINATION_LOG.write_text(snapshot, encoding="ascii")
    except OSError:
        return 1
    try:
        stats = os.statvfs(DATA)
        used = (stats.f_blocks - stats.f_bfree) * stats.f_frsize
        total = stats.f_blocks * stats.f_frsize
        _append_report(f" {used} {total}".encode("ascii"))
    except OSError:
        pass
    vault = str(DATA / "vault")
    census = _run(["timeout", str(CENSUS_SECONDS), "evermatter", "cell-media-census", "--vault", vault],
                  stdout=subprocess.PIPE)
    _append_report(b"\n" + (census.stdout.rstrip(b"\n") if not census.returncode
                            else f"unknown unknown {captured_at}".encode("ascii")))
    storage = _run(["timeout", str(STORAGE_SECONDS), "evermatter", "cell-media-storage", "--vault", vault],
                   stdout=subprocess.PIPE)
    unknown_storage = json.dumps({
        "captured_at": captured_at, "vault_bytes": None, "media_used_bytes": None, "media_observed_at": None,
    }, separators=(",", ":"))
    _append_report(b"\n" + (storage.stdout.rstrip(b"\n") if not storage.returncode else unknown_storage.encode("ascii")))
    if collect:
        remaining = COLLECT_BY_SECONDS - (time.monotonic() - started)
        line = b""
        if remaining > 0:
            result = _run(["timeout", str(remaining), "evermatter", "cell-media-collect", "--snapshot", snapshot,
                           "--manifest-path", str(MEDIA_MANIFEST)], stdout=subprocess.PIPE)
            # The collector reports its progress even if it exits nonzero or stops on SIGTERM.
            line = (result.stdout or b"").rstrip(b"\n")
        _append_report(b"\n" + (line or b"stopped no-result ? ? ?"))
    return 0


def _take_snapshot(cell_id: str, *, collects: bool, tag: str | None) -> str | None:
    paths = [str(DATA / name) for name in BACKUP_ROOTS]
    if collects:
        paths.append(str(MEDIA_MANIFEST))
    # A cell keeps its state under either name until its state moves, so exclude both.
    state_roots = [DATA / "host/.local/state" / name / "state/*" for name in (machine_paths.NAME, machine_paths.LEGACY_NAME)]
    excludes = [arg for root in state_roots for name in STATE_EXCLUDES for arg in ("--exclude", str(root / name))]
    command = ["restic", "backup", "--json", "--host", cell_id]
    if tag is not None:
        command.extend(["--tag", tag])
    snapshot = None
    # Restic can emit many status lines. Keep them out of memory and the pod log.
    with tempfile.TemporaryFile() as output:
        _run([*command, *excludes, *paths], stdout=output).check_returncode()
        output.seek(0)
        for line in output:
            try:
                record = json.loads(line)
            except (ValueError, RecursionError):
                continue
            if isinstance(record, dict) and record.get("message_type") == "summary":
                snapshot = record.get("snapshot_id")
    return snapshot if is_sha256(snapshot) else None


def _verify_store(snapshot: str, required: dict[str, int]) -> bool:
    """Whether the snapshot holds each file of the volume's store. Raises when restic cannot list the snapshot."""
    if not required:
        return True
    directory = Path(next(iter(required))).parent
    with tempfile.TemporaryFile() as output:
        _run(["restic", "ls", "--json", snapshot, str(directory)], stdout=output).check_returncode()
        output.seek(0)
        for line in output:
            node = json.loads(line)
            path = node.get("path")
            if path in required and node.get("type") == "file" and node.get("size") == required[path]:
                del required[path]
    return not required


def _forgotten(snapshot: str) -> int:
    # This snapshot alone: left in place, it would hold a retention slot and look like a restore point.
    _run(["restic", "forget", snapshot])
    return _fail("BACKUP_STORE_INCOMPLETE")


def backup_main(argv: list[str]) -> int:
    started = time.monotonic()
    parser = _Parser(prog="evermatter cell-backup", allow_abbrev=False)
    parser.add_argument("--retention", choices=RETENTION, required=True)
    parser.add_argument("--captured-at", required=True)
    try:
        args = parser.parse_args(argv)
        if (not args.captured_at.isascii() or not args.captured_at.isprintable()
                or any(char.isspace() for char in args.captured_at)
                or datetime.fromisoformat(args.captured_at).tzinfo is None):
            raise ValueError
    except ValueError:
        return _fail("CELL_BACKUP_INVALID_ARGUMENT")

    cell_id = os.environ.get("EVERMATTER_CLOUD_CELL_ID", "")
    cloud_grant.check_repository(operation="backup", cell_id=cell_id)
    try:
        from .vault import _is_vault
        from .vault_store import readonly

        # The Job mounts the stopped cell's volume, or the hold's clone, read-only, and nothing writes it. The live
        # store reader cannot open a store there, so a vault whose sentinel only its store holds failed the check.
        with readonly.clone_reads():
            is_vault = _is_vault(DATA / "vault")
    except Exception:  # noqa: BLE001 -- a check that cannot run says nothing about the volume.
        return _fail("BACKUP_VAULT_CHECK_FAILED")
    if not is_vault:
        return _fail("BACKUP_SOURCE_NOT_A_VAULT")
    collects = bool(os.environ.get(MEDIA_EDGE_URL_ENV))
    if collects:
        try:
            with MEDIA_MANIFEST.open("wb") as manifest:
                _run(["timeout", str(MANIFEST_SECONDS), "evermatter", "cell-media-manifest", "--vault", str(DATA / "vault")],
                     stdout=manifest)
        except OSError:
            # A missing manifest also fails the subsequent restic backup if it cannot read the path.
            pass
    if _run(["restic", "snapshots"]).returncode and _run(["restic", "init"]).returncode:
        return _fail("BACKUP_REPOSITORY_FAILED")
    flags = RETENTION[args.retention]
    # The current prune must keep its own snapshot even if the clock put it between older points.
    tag = RESTORE_POINT_TAG if args.retention == "restore-point" else uuid4().hex if flags else None
    try:
        snapshot = _take_snapshot(cell_id, collects=collects, tag=tag)
    except (OSError, subprocess.CalledProcessError):
        return _fail("BACKUP_FAILED")
    if snapshot is None:
        return _fail("BACKUP_SNAPSHOT_ID_FAILED")
    try:
        required = cell_backup_store.members(DATA, DATA / "vault")
        damaged = cell_backup_store.damaged(required)
    except cell_backup_store.IncompleteStore:
        return _forgotten(snapshot)
    except Exception:  # noqa: BLE001 - a broken page can stop the reading itself, and only a named absence is one
        damaged = True
    if damaged:
        # A restore from the repository refuses a damaged store, so an attempt that would need one has to stop here,
        # while its claim is untouched.
        # Prune nothing: an older snapshot can be the last good copy. This one holds the newest saves, so it stays.
        return _fail("BACKUP_STORE_DAMAGED")
    try:
        complete = _verify_store(snapshot, required)
    except Exception:  # noqa: BLE001 - a failed listing says nothing against the snapshot, so it stays
        return _fail("BACKUP_FAILED")
    if not complete:
        return _forgotten(snapshot)
    if flags:
        # Keep the new restore point visible if the Job ends before the prune or its report can finish.
        try:
            TERMINATION_LOG.write_text(f"BACKUP_PRUNE_FAILED {snapshot}", encoding="ascii")
        except OSError:
            return 1
        if not _pruned(flags, tag, started):
            return 1
    return _backup_report(snapshot, args.captured_at, collect=collects and bool(flags), started=started)


def discard_read_comparison_state(root_fd: int) -> None:
    """Drop eligibility from the restored state before it can serve reads."""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    for name in (machine_paths.NAME, machine_paths.LEGACY_NAME):
        with ExitStack() as opened:
            directory = root_fd
            try:
                for part in ("host", ".local", "state", name, "state"):
                    directory = os.open(part, flags, dir_fd=directory)
                    opened.callback(os.close, directory)
            except FileNotFoundError:
                continue
            with os.scandir(directory) as entries:
                for entry in entries:
                    if not entry.is_dir(follow_symlinks=False):
                        continue
                    vault = os.open(entry.name, flags, dir_fd=directory)
                    try:
                        for file in os.listdir(vault):
                            if file == _COMPARISON_STATE or durable_write.is_temporary_name(file, _COMPARISON_STATE):
                                os.unlink(file, dir_fd=vault)
                        os.fsync(vault)
                    finally:
                        os.close(vault)


def _discard_restored_comparison() -> None:
    root = os.open(DATA, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        discard_read_comparison_state(root)
    finally:
        os.close(root)


def _restore_clone() -> int:
    # Validate both sources before emptying either destination, then keep the destination roots and their permissions.
    if not all((CLONE / name).is_dir() for name in BACKUP_ROOTS):
        return _fail("RESTORE_CLONE_COPY_FAILED")
    for name in BACKUP_ROOTS:
        if _run(["find", str(DATA / name), "-mindepth", "1", "-delete"]).returncode:
            return _fail("RESTORE_CLONE_COPY_FAILED")
    for name in BACKUP_ROOTS:
        if _run(["cp", "-a", f"{CLONE / name}/.", f"{DATA / name}/"]).returncode:
            return _fail("RESTORE_CLONE_COPY_FAILED")
    try:
        _discard_restored_comparison()
    except OSError:
        return _fail("RESTORE_CLONE_COPY_FAILED")
    print("cell-restore: clone restore complete")
    return 0


def restore_main(argv: list[str]) -> int:
    parser = _Parser(prog="evermatter cell-restore", allow_abbrev=False)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--snapshot")
    source.add_argument("--from-clone", action="store_true")
    parser.add_argument("--grant")
    parser.add_argument("--operation-id")
    parser.add_argument("--protected", action="store_true")
    try:
        args = parser.parse_args(argv)
        if (not args.from_clone and not is_sha256(args.snapshot)
                or args.operation_id is not None and not cloud_cell.canonical_app_id(args.operation_id)
                or args.grant is not None and not cloud_grant.valid_token_shape(args.grant)
                or args.protected and (args.grant is not None or args.operation_id is None)):
            raise ValueError
    except ValueError:
        return _fail("CELL_BACKUP_INVALID_ARGUMENT")
    try:
        return _restore(args)
    except cell_backup_store.IncompleteStore:
        return _fail("RESTORE_STORE_INCOMPLETE")


def _restore(args: argparse.Namespace) -> int:
    if args.protected:
        from .cloud_restore import run_protected_restore

        try:
            run_protected_restore(operation_id=args.operation_id, snapshot_id=args.snapshot,
                                  data=DATA, clone=CLONE, roots=BACKUP_ROOTS)
        except cell_backup_store.IncompleteStore:
            raise
        except (OSError, ValueError, RecursionError, httpx.HTTPError, httpx.InvalidURL, subprocess.SubprocessError,
                cloud_cell.CloudConfigError):
            return _fail("RESTORE_PROTECTED_NOT_COMPLETE")
        return 0
    if args.from_clone:
        cell_backup_store.check_restore(CLONE, DATA / "vault", own_clone=True)
        return _restore_clone()

    cloud_grant.check_repository(operation="restore", operation_id=args.operation_id,
                                 cell_id=os.environ.get("EVERMATTER_CLOUD_CELL_ID", ""))
    # --delete is scoped to the backup roots. In particular it cannot reach /data/lost+found.
    includes = [arg for name in BACKUP_ROOTS for arg in ("--include", str(DATA / name))]
    if _run(["restic", "restore", args.snapshot, "--target", "/", "--delete", *includes]).returncode:
        return _fail("RESTORE_FAILED")
    try:
        _discard_restored_comparison()
    except OSError:
        return _fail("RESTORE_FAILED")
    cell_backup_store.check_restore(DATA, DATA / "vault")
    return 0

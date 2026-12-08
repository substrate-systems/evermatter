"""Cloud backup and restore Jobs. The cell owns the paths and retention policy."""

from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import tempfile
import time
from datetime import datetime
from pathlib import Path
from uuid import uuid4

import httpx

from . import cloud_cell, cloud_grant, machine_paths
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
STATE_EXCLUDES = (*CATALOGUE_BACKUP_EXCLUDE_NAMES, *FACE_INDEX_NAMES, *ORIGINAL_KEPT_COPY_NAMES)
# The closed retention names and restic flags in the Job contract.
DAILY_RETENTION = ("--keep-daily", "7", "--keep-weekly", "4")
RETENTION = {  # nosemgrep: ep-word-set -- the backup Job's fixed retention protocol.
    "daily": DAILY_RETENTION, "hourly": ("--keep-hourly", "24", *DAILY_RETENTION), "none": (),
}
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


def _pruned(flags: tuple[str, ...], tag: str, started: float) -> bool:
    deadline = started + PRUNE_BY_SECONDS
    stopping = False

    def stop(_signum, _frame):
        nonlocal stopping
        stopping = True

    # The CLI can be PID 1. Keep the handler lightweight and forward TERM from the wait loop.
    previous = signal.signal(signal.SIGTERM, stop)
    try:
        if stopping or time.monotonic() >= deadline:
            return False
        process = subprocess.Popen(["restic", "forget", "--group-by", "", *flags, "--keep-tag", tag, "--prune"])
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
    except (OSError, subprocess.TimeoutExpired):
        pass
    finally:
        signal.signal(signal.SIGTERM, previous)
    return False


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
    census = _run(["timeout", str(CENSUS_SECONDS), "exomem", "cell-media-census", "--vault", vault],
                  stdout=subprocess.PIPE)
    _append_report(b"\n" + (census.stdout.rstrip(b"\n") if not census.returncode
                            else f"unknown unknown {captured_at}".encode("ascii")))
    storage = _run(["timeout", str(STORAGE_SECONDS), "exomem", "cell-media-storage", "--vault", vault],
                   stdout=subprocess.PIPE)
    unknown_storage = json.dumps({
        "captured_at": captured_at, "vault_bytes": None, "media_used_bytes": None, "media_observed_at": None,
    }, separators=(",", ":"))
    _append_report(b"\n" + (storage.stdout.rstrip(b"\n") if not storage.returncode else unknown_storage.encode("ascii")))
    if collect:
        remaining = COLLECT_BY_SECONDS - (time.monotonic() - started)
        line = b""
        if remaining > 0:
            result = _run(["timeout", str(remaining), "exomem", "cell-media-collect", "--snapshot", snapshot,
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

        is_vault = _is_vault(DATA / "vault")
    except Exception:  # noqa: BLE001 -- a check that cannot run says nothing about the volume.
        return _fail("BACKUP_VAULT_CHECK_FAILED")
    if not is_vault:
        return _fail("BACKUP_SOURCE_NOT_A_VAULT")
    collects = bool(os.environ.get(MEDIA_EDGE_URL_ENV))
    if collects:
        try:
            with MEDIA_MANIFEST.open("wb") as manifest:
                _run(["timeout", str(MANIFEST_SECONDS), "exomem", "cell-media-manifest", "--vault", str(DATA / "vault")],
                     stdout=manifest)
        except OSError:
            # A missing manifest also fails the subsequent restic backup if it cannot read the path.
            pass
    if _run(["restic", "snapshots"]).returncode and _run(["restic", "init"]).returncode:
        return _fail("BACKUP_REPOSITORY_FAILED")
    flags = RETENTION[args.retention]
    # The current prune must keep its own snapshot even if the clock put it between older points.
    tag = uuid4().hex if flags else None
    try:
        snapshot = _take_snapshot(cell_id, collects=collects, tag=tag)
    except (OSError, subprocess.CalledProcessError):
        return _fail("BACKUP_FAILED")
    if snapshot is None:
        return _fail("BACKUP_SNAPSHOT_ID_FAILED")
    if tag is not None:
        # Keep the new restore point visible if the Job ends before the prune or its report can finish.
        try:
            TERMINATION_LOG.write_text(f"BACKUP_PRUNE_FAILED {snapshot}", encoding="ascii")
        except OSError:
            return 1
        if not _pruned(flags, tag, started):
            return 1
    return _backup_report(snapshot, args.captured_at, collect=collects and bool(flags), started=started)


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
    if args.protected:
        from .cloud_restore import run_protected_restore

        try:
            run_protected_restore(operation_id=args.operation_id, snapshot_id=args.snapshot,
                                  data=DATA, clone=CLONE, roots=BACKUP_ROOTS)
        except (OSError, ValueError, RecursionError, httpx.HTTPError, httpx.InvalidURL, subprocess.SubprocessError,
                cloud_cell.CloudConfigError):
            return _fail("RESTORE_PROTECTED_NOT_COMPLETE")
        return 0
    if args.from_clone:
        return _restore_clone()

    cloud_grant.check_repository(operation="restore", operation_id=args.operation_id,
                                 cell_id=os.environ.get("EVERMATTER_CLOUD_CELL_ID", ""))
    # --delete is scoped to the backup roots. In particular it cannot reach /data/lost+found.
    includes = [arg for name in BACKUP_ROOTS for arg in ("--include", str(DATA / name))]
    if _run(["restic", "restore", args.snapshot, "--target", "/", "--delete", *includes]).returncode:
        return _fail("RESTORE_FAILED")
    return 0

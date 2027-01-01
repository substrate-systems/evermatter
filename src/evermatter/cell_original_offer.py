"""`evermatter cell-original-offer`: offer one original from a backup snapshot to a serving cell's fixity.

The operator's offer Job runs this beside the serving pod. It mounts only the volume's host root, never the vault, so
the volume itself keeps this command from writing the vault. It reads its request (snapshot, vault-relative path,
kind and expected SHA-256) from a mounted Secret, so the path reaches no Job spec, argument or log. It dumps the
snapshot's pool object for the digest, then the file at the path, and keeps the first candidate whose bytes hash to
the expected SHA-256 as fixity's kept copy for that digest. The serving fixity pass restores the original from it.

Nothing it prints names the path, a credential or a repository: only the outcome line and a closed refusal code.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
import posixpath
import re
import secrets
import subprocess
import sys
import threading
import time
import zlib
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import BinaryIO

from . import cloud_grant, kbdir, original_fixity, original_pool, private_state
from .originals import is_sha256

REQUEST_DIR = Path("/run/exomem/original-offer")
# The Secret's keys, which are also the file names under REQUEST_DIR. The Job renderer in cellctl holds the same names.
# nosemgrep: ep-word-set -- These are the Job protocol's closed field names; a test pins them equal to cellctl's.
REQUEST_FIELDS = ("snapshot", "path", "kind", "sha256", "not_before")
VAULT = Path("/data/vault")
TERMINATION_LOG = Path("/dev/termination-log")
READY_LINE = "offer ready"
# The offer reads a restic repository over the network, and the Job's own deadline sits above this one.
SNAPSHOT_CHECK_SECONDS = 120
OFFER_SECONDS = 3300
CHUNK_BYTES = 1024 * 1024
# The serving cell shares this volume. A candidate that does not match is never allowed to fill it.
SPACE_MARGIN_BYTES = 256 * 1024**2
PART_SUFFIX = ".part"  # fixity's `clear_staging` removes these at the server's next start

# The closed refusal codes of this command's one outcome line.
INVALID_REQUEST = "invalid_request"
UNSUPPORTED_KIND = "unsupported_kind"
SNAPSHOT_UNREADABLE = "snapshot_unreadable"
OLDER_THAN_REMOVAL = "older_than_removal"  # the account removed an item for good after this snapshot
STATE_UNAVAILABLE = "state_unavailable"
NO_MATCH = "no_matching_copy"
NOT_ENOUGH_SPACE = "not_enough_space"
STAGE_FAILED = "stage_failed"
INTERRUPTED = "interrupted"  # the server's start removed the `.part` file before it was put in place: run the Job again
# The kinds whose bytes a kept copy can hold: a text original is a Source page, which an operator cannot restore.
OFFERED_KINDS = (original_fixity.FILE, original_fixity.BLOB)


class _Refused(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _fail(code: str) -> int:
    try:
        TERMINATION_LOG.write_text(code, encoding="ascii")
    except OSError:
        pass
    print(f"offer refused: {code}", flush=True)
    return 1


def _read_request(request_dir: Path) -> dict[str, str]:
    try:
        request = {name: (request_dir / name).read_text(encoding="utf-8") for name in REQUEST_FIELDS}
    except (OSError, UnicodeError) as error:
        raise _Refused(INVALID_REQUEST) from error
    if not is_sha256(request["sha256"]) or not is_sha256(request["snapshot"]):
        raise _Refused(INVALID_REQUEST)
    _moment(request["not_before"], INVALID_REQUEST)
    if request["kind"] not in OFFERED_KINDS:
        raise _Refused(UNSUPPORTED_KIND)
    return request


def _in_snapshot(vault: Path, relative: str) -> str:
    """The snapshot path of a vault-relative path. Normalisation leaves only a clean descent from the vault."""
    root = vault.as_posix()
    location = posixpath.join(root, relative)
    if posixpath.normpath(location) != location or not location.startswith(root + "/"):
        raise _Refused(INVALID_REQUEST)
    return location


def _moment(text: str, code: str) -> datetime:
    """A time with its zone. restic writes nanoseconds, which Python does not read."""
    try:
        moment = datetime.fromisoformat(re.sub(r"(\.\d{6})\d+", r"\1", text))
    except ValueError as error:
        raise _Refused(code) from error
    if moment.tzinfo is None:
        raise _Refused(code)
    return moment


def _taken_at(snapshot: str) -> datetime:
    """The time that the snapshot itself records."""
    try:
        read = subprocess.run(["restic", "cat", "snapshot", snapshot], stdin=subprocess.DEVNULL, capture_output=True,
                              text=True, timeout=SNAPSHOT_CHECK_SECONDS, check=True)
        recorded = json.loads(read.stdout)["time"]
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        raise _Refused(SNAPSHOT_UNREADABLE) from error
    return _moment(recorded, SNAPSHOT_UNREADABLE)


@contextmanager
def _dumped(snapshot: str, location: str, *, seconds: float, gunzip: bool) -> Iterator[Iterator[bytes]]:
    """The payload of one snapshot file as chunks. restic's own messages are dropped: they name the path."""
    process = subprocess.Popen(["restic", "dump", snapshot, location], stdin=subprocess.DEVNULL,
                               stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    timer = threading.Timer(max(seconds, 0.0), process.kill)
    timer.start()
    stream: BinaryIO = process.stdout  # type: ignore[assignment] -- stdout=PIPE always opens it
    reader: BinaryIO = gzip.GzipFile(fileobj=stream, mode="rb") if gunzip else stream  # type: ignore[assignment]
    try:
        yield iter(lambda: reader.read(CHUNK_BYTES), b"")
    finally:
        timer.cancel()
        process.kill()
        process.wait()
        stream.close()


def _stage(folder: Path, snapshot: str, location: str, *, expected: str, seconds: float, gunzip: bool,
           room: int) -> Path | None:
    """Write the candidate's bytes to a `.part` file when they hash to `expected`; else write nothing."""
    part = folder / f"{secrets.token_hex(16)}{PART_SUFFIX}"
    descriptor = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    digest, size, matched = hashlib.sha256(), 0, False
    try:
        with os.fdopen(descriptor, "wb") as sink, _dumped(snapshot, location, seconds=seconds, gunzip=gunzip) as chunks:
            for chunk in chunks:
                size += len(chunk)
                if size > room:
                    raise _Refused(NOT_ENOUGH_SPACE)
                digest.update(chunk)
                sink.write(chunk)
            sink.flush()
            os.fsync(sink.fileno())
        matched = digest.hexdigest() == expected
    except (OSError, ValueError, EOFError, zlib.error):
        # A missing path, a damaged stream, a path restic cannot take or a stopped restic ends this candidate.
        matched = False
    finally:
        if not matched:
            part.unlink(missing_ok=True)
    return part if matched else None


def offer(request: dict[str, str], vault: Path, *, seconds: float = OFFER_SECONDS) -> None:
    """Keep the first snapshot copy that hashes to the request's SHA-256, as that digest's kept copy."""
    snapshot, expected = request["snapshot"], request["sha256"]
    # A pool object holds the payload itself, so only the file at the path of a `blob` row is gzip.
    # The Job has no vault mount and a snapshot can predate a relayout. The digest verifies either pool path.
    candidates = (
        *((original_pool.object_path(vault, expected, layout=selected).as_posix(), False) for selected in kbdir.Layout),
        (_in_snapshot(vault, request["path"]), request["kind"] == original_fixity.BLOB),
    )
    if _taken_at(snapshot) < _moment(request["not_before"], INVALID_REQUEST):
        raise _Refused(OLDER_THAN_REMOVAL)
    try:
        kept = original_fixity.kept_path(vault, expected)
        usage = os.statvfs(kept.parent)
    except (OSError, ValueError) as error:
        raise _Refused(STATE_UNAVAILABLE) from error
    room = usage.f_bavail * usage.f_frsize - SPACE_MARGIN_BYTES
    deadline = time.monotonic() + seconds
    for location, gunzip in candidates:
        try:
            staged = _stage(kept.parent, snapshot, location, expected=expected, seconds=deadline - time.monotonic(),
                            gunzip=gunzip, room=room)
        except OSError as error:
            raise _Refused(STAGE_FAILED) from error
        if staged is not None:
            try:
                os.replace(staged, kept)
            except FileNotFoundError as error:
                raise _Refused(INTERRUPTED) from error
            except OSError as error:
                staged.unlink(missing_ok=True)
                raise _Refused(STAGE_FAILED) from error
            try:
                private_state.sync_directory(kept.parent)
            except FileNotFoundError as error:
                raise _Refused(INTERRUPTED) from error  # the folder went, and the copy with it
            except OSError:
                # The copy is in place and the server reads it, so the offer is ready. Only its survival of a node
                # crash is unsure, and the runbook's next reading would show the row still missing.
                print("the copy is in place, but its folder could not be synced to disk", file=sys.stderr, flush=True)
            return
    raise _Refused(NO_MATCH)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="evermatter cell-original-offer", allow_abbrev=False)
    parser.add_argument("--request-dir", type=Path, default=REQUEST_DIR)
    parser.add_argument("--vault", type=Path, default=VAULT)
    args = parser.parse_args(argv)
    cloud_grant.check_repository(operation="restore", cell_id=os.environ.get("EVERMATTER_CLOUD_CELL_ID", ""))
    try:
        offer(_read_request(args.request_dir), args.vault)
    except _Refused as refused:
        return _fail(refused.code)
    print(READY_LINE, flush=True)
    return 0

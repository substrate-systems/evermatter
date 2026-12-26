"""Stage a managed service release and request its private worker handoff."""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import math
import os
import re
import shutil
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import time
import uuid
import zipfile
from collections.abc import Callable
from email.parser import BytesParser
from pathlib import Path
from typing import Any
from urllib.parse import unquote_to_bytes

from . import logging_config, managed_runtime, managed_stop, service_python
from .governance.scrubber import NOTICE, scrub_text
from .install_info import DISTRIBUTION_NAMES, distribution_probe

MAX_CONTROL_BYTES = 64 * 1024
#: Bound on the uv stderr tail surfaced in a staging failure: at most this
#: many trailing lines, further clipped to at most this many trailing bytes.
_UV_STDERR_TAIL_MAX_LINES = 20
_UV_STDERR_TAIL_MAX_BYTES = 4 * 1024
#: How much trailing stderr is scrubbed before the tail is clipped. Scrubbing
#: runs on whole lines inside this window, never on a clipped fragment.
_UV_STDERR_READ_WINDOW_BYTES = 64 * 1024
#: The value of a labelled secret assignment such as `UV_INDEX_PASSWORD=...`,
#: whose value may be too low-entropy for the shared scrubber to recognize.
_LABELLED_SECRET_RE = re.compile(
    r"(?i)(password|passwd|token|secret|api[_-]?key)(\s*[=:]\s*)\S+"
)
_BASIC_AUTH_RE = re.compile(r"(?i)(authorization\s*:\s*basic\s+)\S+")
#: The `uuid4().hex` name `stage()` gives each release directory. A format
#: check: only an entry this module could have created is ever removed.
_RELEASE_NAME_RE = re.compile(r"[0-9a-f]{32}")
#: `link` is the yt-dlp extra that the `media-text` route runs in its child process (`link_resolver_child`).
PROFILES = {
    "lean": "",
    "onnx": "embeddings-onnx",
    "hybrid": "embeddings",
    "standard": "embeddings,media,link",
    "media": "embeddings,media,vision,diarization,ocr-second-reader,link",
}


def lifecycle_state_compatibility_ids() -> tuple[str, ...]:
    """Formats whose upgrade preparation this operator implements."""
    from .artifact_lifecycle import LIFECYCLE_IDS

    return LIFECYCLE_IDS


def _require_lifecycle_support(status: dict[str, Any]) -> None:
    required = set(status.get("required_lifecycle_state_compatibility", ()))
    if required - set(lifecycle_state_compatibility_ids()):
        raise RuntimeError("use a compatible managed upgrade operator for the active artifact formats")


def _require_stop_reservation_support(status: dict[str, Any]) -> None:
    if status.get("stop_reservation_protocol") == managed_stop.PROTOCOL:
        return
    serving = (status.get("active") or {}).get("python")
    if not isinstance(serving, str) or not Path(serving).is_absolute():
        raise RuntimeError("could not verify the serving interpreter's stop reservation support")
    try:
        probe = subprocess.run(
            [serving, "-I", managed_stop.__file__, "capability"],
            capture_output=True, timeout=5, check=False,
        )
    except subprocess.SubprocessError as error:
        raise RuntimeError("could not verify the serving interpreter's stop reservation support") from error
    if probe.returncode:
        raise RuntimeError("could not verify the serving interpreter's stop reservation support")
    if probe.stdout.strip() != b"legacy":
        raise RuntimeError("refresh the launcher before upgrading a worker with stop reservation")


def _releases_directory(runtime_dir: Path) -> Path:
    return runtime_dir.parent / "releases"


def _check_runtime_dir(runtime_dir: Path) -> None:
    if not runtime_dir.is_absolute():
        raise RuntimeError("managed runtime directory must be absolute")
    directory = runtime_dir.lstat()
    if not stat.S_ISDIR(directory.st_mode) or directory.st_uid != os.getuid() or directory.st_mode & 0o077:
        raise RuntimeError("managed runtime directory is not owner-only")


def control(runtime_dir: Path, command: dict[str, Any]) -> dict[str, Any]:
    _check_runtime_dir(runtime_dir)
    socket_path = runtime_dir / "control.sock"
    if len(os.fsencode(socket_path)) >= 108:
        raise RuntimeError("managed control socket path is too long")
    with socket.socket(socket.AF_UNIX) as client:
        # Every command is answered promptly now: a transition is acknowledged
        # and polled through `status`, never awaited on this connection.
        client.settimeout(15 if command["command"] in {"upgrade", "resume"} else 5)
        client.connect(str(socket_path))
        _, peer_uid, _ = struct.unpack("3i", client.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
        if peer_uid != os.getuid():
            raise RuntimeError("managed control peer is not the service owner")
        client.sendall((json.dumps(command, separators=(",", ":")) + "\n").encode())
        with client.makefile("rb") as stream:
            line = stream.readline(MAX_CONTROL_BYTES + 1)
    if not line or len(line) > MAX_CONTROL_BYTES or not line.endswith(b"\n"):
        raise RuntimeError("invalid managed control response")
    response = json.loads(line)
    if not isinstance(response, dict) or not isinstance(response.get("ok"), bool):
        raise RuntimeError("invalid managed control response")
    if not response["ok"]:
        raise RuntimeError(str(response.get("error", "managed service rejected command")))
    return response


# A target that predates the state-migration declaration has no
# `declared_descriptor_ids`. Staging it must still work -- that is the rollback
# path -- so the probe degrades to an empty set exactly as `WorkerRuntime.inspect`
# does, and an empty declaration makes the supervisor run the migrator.
# `offline_migrations` are the extra steps the target's own migrator runs at a
# handoff (collections-migrate-v1); a target that predates them declares none,
# and the supervisor then never asks its migrator for one. A declaration that
# raised is None, which the supervisor records apart from declaring none.
# Release boundary: the probe runs under the staged target's interpreter, which can be an earlier release; the D5 removal review flips it.
_STATE_DECLARATIONS_PROBE = (
    "try:\n"
    "    from exomem.state_migration import declared_descriptor_ids\n"
    "    descriptors = list(declared_descriptor_ids())\n"
    "except Exception:\n"
    "    descriptors = []\n"
    "try:\n"
    "    from exomem.state_migration import supported_state_compatibility_ids\n"
    "except ImportError:\n"
    "    compatibility = []\n"
    "else:\n"
    "    compatibility = list(supported_state_compatibility_ids())\n"
    "try:\n"
    "    from exomem.collection_store.capability import offline_migrations\n"
    "except ImportError:\n"
    "    migrations = []\n"
    "else:\n"
    "    try:\n"
    "        migrations = list(offline_migrations())\n"
    "    except Exception:\n"
    "        migrations = None\n"
)

_TARGET_PROBE = (
    "import json\n"
    + _STATE_DECLARATIONS_PROBE
    + distribution_probe("_installed_version")
    + 'print(json.dumps({"version": _installed_version, "state_descriptors": descriptors, '
    '"supported_state_compatibility": compatibility}))'
)

_WHEEL_TARGET_PROBE = (
    "import base64; import csv; import hashlib; import json\n"
    + _STATE_DECLARATIONS_PROBE
    + distribution_probe("_installed_version")
    + distribution_probe("distribution", "distribution")
    + "try:\n"
    '    name = distribution.metadata["Name"]\n'
    '    raw_direct_url = distribution.read_text("direct_url.json")\n'
    "    direct_url = json.loads(raw_direct_url) if raw_direct_url else None\n"
    "    record_hashes = {}\n"
    '    for row in csv.reader((distribution.read_text("RECORD") or "").splitlines()):\n'
    "        algorithm, separator, encoded = row[1].partition(\"=\") if len(row) == 3 else (\"\", \"\", \"\")\n"
    '        if algorithm in hashlib.algorithms_guaranteed and separator == "=" and encoded:\n'
    "            content = hashlib.new(algorithm)\n"
    "            if content.digest_size < hashlib.sha256().digest_size:\n"
    "                continue\n"
    '            with distribution.locate_file(row[0]).open("rb") as installed:\n'
    "                while chunk := installed.read(1024 * 1024):\n"
    "                    content.update(chunk)\n"
    "            record_hashes[row[0]] = algorithm + \"=\" + base64.urlsafe_b64encode(content.digest()).decode().rstrip(\"=\")\n"
    "except Exception:\n"
    "    name = None\n"
    "    direct_url = None\n"
    "    record_hashes = None\n"
    'print(json.dumps({"version": _installed_version, "name": name, '
    '"direct_url": direct_url, "record_hashes": record_hashes, "state_descriptors": descriptors, '
    '"supported_state_compatibility": compatibility}))'
)


def _staged_identity(python: Path, *, wheel: bool = False) -> dict[str, object]:
    """Read the staged release's version and the state descriptors it requires.

    The descriptor set is the target's migration declaration: the supervisor
    compares it with the vault's state manifest at cutover and runs the offline
    migrator only when they differ (`seamless-managed-worker-handoff` D8).
    """
    from .service_manager import COLD_RELEASE_PROBE_SECONDS, TargetProbeTimeout

    try:
        result = subprocess.run(
            [str(python), "-I", "-c", _WHEEL_TARGET_PROBE if wheel else _TARGET_PROBE],
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="strict",
            timeout=COLD_RELEASE_PROBE_SECONDS,
        )
    except subprocess.TimeoutExpired as error:
        raise TargetProbeTimeout(COLD_RELEASE_PROBE_SECONDS) from error
    identity = json.loads(result.stdout)
    if not isinstance(identity, dict) or not isinstance(identity.get("version"), str):
        raise RuntimeError("staged release did not report a usable identity")
    descriptors = identity.get("state_descriptors")
    if not isinstance(descriptors, list) or not all(
        isinstance(entry, str) and entry for entry in descriptors
    ):
        raise RuntimeError("staged release did not declare its state descriptors")
    compatibility = identity.get("supported_state_compatibility", [])
    if not isinstance(compatibility, list) or not all(
        isinstance(entry, str) and entry for entry in compatibility
    ):
        raise RuntimeError("staged release did not declare its state compatibility")
    # An empty list is a legitimate declaration from a release that predates the
    # descriptor probe; the supervisor treats it as "declares nothing" and runs
    # the offline migrator.
    return {
        "version": identity["version"].strip(),
        "name": identity.get("name"),
        "direct_url": identity.get("direct_url"),
        "record_hashes": identity.get("record_hashes"),
        "state_descriptors": descriptors,
        "supported_state_compatibility": compatibility,
    }


def resolve_uv() -> str:
    """The pinned uv of this package's own source checkout, else the uv on PATH."""
    checkout = Path(__file__).resolve().parents[2]
    local = checkout / ".uvbin" / "uv"
    own = logging_config._is_source_checkout(checkout) and local.is_file()
    executable = os.environ.get("EVERMATTER_UV") or (str(local) if own else shutil.which("uv"))
    if not executable:
        raise RuntimeError("uv is required to stage a managed release")
    return executable


def _regular_file(path: Path) -> tuple[int, int, int, int]:
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise RuntimeError("candidate wheel must be a regular file")
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def _sha256_file(path: Path) -> str:
    before = _regular_file(path)
    digest = hashlib.sha256()
    with path.open("rb") as source:
        opened = os.fstat(source.fileno())
        if (opened.st_dev, opened.st_ino) != before[:2]:
            raise RuntimeError("candidate wheel changed while staging")
        while chunk := source.read(1024 * 1024):
            digest.update(chunk)
    if _regular_file(path) != before:
        raise RuntimeError("candidate wheel changed while staging")
    return digest.hexdigest()


_NOT_THIS_PACKAGE = f"candidate artifact is not an {' or '.join(DISTRIBUTION_NAMES)} wheel"
#: A PyPI release installs under the former name, which carries every release,
#: including the pre-rename ones a rollback stages (openspec rename-to-evermatter D3).
PYPI_DISTRIBUTION = DISTRIBUTION_NAMES[-1]


def _canonical_distribution(name: str) -> str:
    """The PEP 503 normalized form of a distribution name."""
    return re.sub(r"[-_.]+", "-", name).lower()


def _wheel_metadata(wheel: Path) -> tuple[str, str]:
    """The wheel's normalized distribution name and version; refuse a wheel of another package."""
    if wheel.suffix != ".whl":
        raise RuntimeError("candidate artifact must be a wheel")
    _regular_file(wheel)
    try:
        with zipfile.ZipFile(wheel) as archive:
            metadata_names = [name for name in archive.namelist() if name.endswith(".dist-info/METADATA")]
            members = set(archive.namelist())
            # A wheel from before the rename holds `exomem/`; the D5 removal review drops it.
            if len(metadata_names) != 1 or not members & {"evermatter/__init__.py", "exomem/__init__.py"}:
                raise RuntimeError(_NOT_THIS_PACKAGE)
            metadata = BytesParser().parsebytes(archive.read(metadata_names[0]))
    except (OSError, zipfile.BadZipFile) as exc:
        raise RuntimeError("candidate artifact is not a readable wheel") from exc
    name = _canonical_distribution(metadata.get("Name", "").strip())
    version = metadata.get("Version", "").strip()
    if name not in DISTRIBUTION_NAMES or not version:
        raise RuntimeError(_NOT_THIS_PACKAGE)
    if not wheel.name.startswith(f"{name}-{version}-"):
        raise RuntimeError("candidate wheel filename does not match its package metadata")
    return name, version


def _secure_record_algorithm(algorithm: str) -> bool:
    if algorithm not in hashlib.algorithms_guaranteed:
        return False
    return hashlib.new(algorithm).digest_size >= hashlib.sha256().digest_size


def _wheel_record_hashes(wheel: Path) -> dict[str, str]:
    try:
        with zipfile.ZipFile(wheel) as archive:
            record_names = [name for name in archive.namelist() if name.endswith(".dist-info/RECORD")]
            if len(record_names) != 1:
                raise RuntimeError("candidate wheel does not have a complete install record")
            expected: dict[str, str] = {}
            for row in csv.reader(io.TextIOWrapper(archive.open(record_names[0]), encoding="utf-8")):
                if len(row) != 3 or row[0] == record_names[0]:
                    continue
                algorithm, separator, encoded = row[1].partition("=")
                if separator != "=" or not _secure_record_algorithm(algorithm) or not encoded:
                    continue
                expected[row[0]] = row[1]
            record_directory = record_names[0].removesuffix("RECORD")
            excluded = {record_names[0], f"{record_directory}RECORD.jws", f"{record_directory}RECORD.p7s"}
            names = {name for name in archive.namelist() if not name.endswith("/")} - excluded
    except (OSError, zipfile.BadZipFile) as exc:
        raise RuntimeError("candidate artifact is not a readable wheel") from exc
    if set(expected) != names:
        raise RuntimeError("candidate wheel does not have a complete install record")
    return expected


def _snapshot_wheel(wheel: Path, target_dir: Path) -> tuple[Path, str, str]:
    source_identity = _regular_file(wheel)
    name, version = _wheel_metadata(wheel)
    if _regular_file(wheel) != source_identity:
        raise RuntimeError("candidate wheel changed while staging")
    digest = _sha256_file(wheel)
    if _regular_file(wheel) != source_identity:
        raise RuntimeError("candidate wheel changed while staging")
    snapshot = target_dir / wheel.name
    temporary = target_dir / f".{uuid.uuid4().hex}.wheel"
    try:
        with wheel.open("rb") as source, os.fdopen(
            os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb"
        ) as destination:
            while chunk := source.read(1024 * 1024):
                destination.write(chunk)
        os.replace(temporary, snapshot)
    except OSError as exc:
        raise RuntimeError("candidate wheel could not be snapshotted") from exc
    if _regular_file(wheel) != source_identity or _sha256_file(wheel) != digest or _sha256_file(snapshot) != digest:
        raise RuntimeError("candidate wheel changed while staging")
    _wheel_metadata(snapshot)
    return snapshot, name, version


def _verify_wheel_install(identity: dict[str, object], snapshot: Path, digest: str, version: str) -> None:
    name = identity.get("name")
    direct_url = identity.get("direct_url")
    wheel_name, _ = _wheel_metadata(snapshot)
    if _canonical_distribution(str(name)) != wheel_name or identity["version"] != version:
        raise RuntimeError("staged candidate package identity does not match its wheel")
    if not isinstance(direct_url, dict):
        raise RuntimeError("staged candidate did not record wheel provenance")
    archive_info = direct_url.get("archive_info")
    recorded_url = direct_url.get("url")
    if not isinstance(archive_info, dict) or not isinstance(recorded_url, str):
        raise RuntimeError("staged candidate did not record its wheel source")
    source_url, _, fragment = recorded_url.partition("#")
    # uv records a local version's '+' raw where as_uri() writes %2B; compare the decoded bytes.
    if unquote_to_bytes(source_url) != unquote_to_bytes(snapshot.as_uri()):
        raise RuntimeError("staged candidate did not record its wheel source")
    recorded_digests: list[str] = []
    deprecated_hash = archive_info.get("hash")
    if deprecated_hash is not None:
        if not isinstance(deprecated_hash, str):
            raise RuntimeError("staged candidate wheel digest does not match its installed provenance")
        recorded_digests.append(deprecated_hash)
    hashes = archive_info.get("hashes")
    if hashes is not None:
        if not isinstance(hashes, dict):
            raise RuntimeError("staged candidate wheel digest does not match its installed provenance")
        sha256 = hashes.get("sha256")
        if sha256 is not None:
            if not isinstance(sha256, str):
                raise RuntimeError("staged candidate wheel digest does not match its installed provenance")
            recorded_digests.append(f"sha256={sha256}")
    if fragment:
        recorded_digests.append(fragment)
    if not recorded_digests or any(recorded != f"sha256={digest}" for recorded in recorded_digests):
        raise RuntimeError("staged candidate wheel digest does not match its installed provenance")
    record_hashes = identity.get("record_hashes")
    expected_hashes = _wheel_record_hashes(snapshot)
    if not isinstance(record_hashes, dict) or any(
        record_hashes.get(path) != digest for path, digest in expected_hashes.items()
    ):
        raise RuntimeError("staged candidate files do not match its wheel")


def _without_login(word: re.Match[str]) -> str:
    """One word without the userinfo segment of its URL (`user:pass` or a bare token before `@`).

    The shared egress scrubber does not recognize that shape on its own, but it is exactly what a
    leaked package-index or git-source URL carries. It reaches to the last `@` of the word, because
    a login can hold an unescaped `/` or `@`. So the host is lost too where a path holds an `@`, as
    in a git revision. One look at each word keeps the time in proportion to the text.
    """
    head, _, rest = word.group().partition("://")
    login, _, host = rest.rpartition("@")
    return f"{head}://{NOTICE}@{host}" if login else word.group()


def _uv_stderr_tail(data: bytes) -> str:
    """Bounded, credential-scrubbed tail of a failed uv command's stderr.

    Scrubbing runs before any clipping: a clip that lands inside a URL would
    drop the `://` the userinfo rule anchors on, and a replacement notice is
    longer than what it replaces, so clipping first neither hides credentials
    nor bounds the result.
    """
    if len(data) > _UV_STDERR_READ_WINDOW_BYTES:
        data = data[-_UV_STDERR_READ_WINDOW_BYTES:]
        # The first line in the window started before it, so it may be the
        # remainder of a credential whose prefix was cut. Never emit it.
        data = data.partition(b"\n")[2]
    text = re.sub(r"\S+", _without_login, data.decode("utf-8", errors="replace"))
    text = _LABELLED_SECRET_RE.sub(lambda match: match.group(1) + match.group(2) + NOTICE, text)
    text = _BASIC_AUTH_RE.sub(lambda match: match.group(1) + NOTICE, text)
    text, _ = scrub_text(text)
    tail = "\n".join(text.splitlines()[-_UV_STDERR_TAIL_MAX_LINES:]).strip()
    tail_bytes = tail.encode("utf-8")
    if len(tail_bytes) > _UV_STDERR_TAIL_MAX_BYTES:
        # Already scrubbed as whole lines, so a clipped fragment of it
        # carries nothing the whole line would not.
        tail = tail_bytes[-_UV_STDERR_TAIL_MAX_BYTES:].decode("utf-8", errors="ignore")
    return tail


def _write_provenance(path: Path, provenance: dict[str, str]) -> None:
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
        json.dump(provenance, stream, sort_keys=True)
        stream.write("\n")


def stage(
    runtime_dir: Path,
    launcher_python: str,
    profile: str,
    package_version: str,
    wheel: Path | None = None,
    source_revision: str = "",
) -> dict[str, Any]:
    launcher = Path(launcher_python)
    if not launcher.is_absolute() or not launcher.is_file() or not os.access(launcher, os.X_OK):
        raise RuntimeError("manager reported an invalid launcher interpreter")
    releases = _releases_directory(runtime_dir)
    if releases.is_symlink():
        raise RuntimeError("managed releases directory must not be a symlink")
    releases.mkdir(mode=0o700, exist_ok=True)
    if releases.stat().st_uid != os.getuid() or releases.stat().st_mode & 0o077:
        raise RuntimeError("managed releases directory is not owner-only")
    target_dir = releases / uuid.uuid4().hex  # the format _RELEASE_NAME_RE checks
    target_dir.mkdir(mode=0o700)
    try:
        return _stage_into(target_dir, launcher, profile, package_version, wheel, source_revision)
    except BaseException as error:
        # A failed or interrupted staging leaves nothing for anyone to serve.
        try:
            shutil.rmtree(target_dir)
        except OSError as cleanup:
            if isinstance(error, RuntimeError):
                raise RuntimeError(
                    f"{error}; release directory {target_dir.name} was not removed: {cleanup.strerror}"
                ) from error
        raise


#: How long one run of uv may take.
_UV_SECONDS = 900
#: More than the engine step's own limits add up to, for an index that sends its answer drop by drop.
READ_ENGINE_SECONDS = 240


def _run_uv(command: list[str], env: dict[str, str] | None = None) -> None:
    # stderr goes to a file, not a pipe, so a long run is never held in
    # memory; only the bounded window the tail needs is read back. One
    # byte past the window tells the tail that its first line was cut.
    with tempfile.TemporaryFile() as stderr:
        try:
            result = subprocess.run(command, stdout=subprocess.DEVNULL, stderr=stderr, timeout=_UV_SECONDS, env=env)
        except subprocess.TimeoutExpired as error:
            raise RuntimeError(f"release staging failed (uv took more than {_UV_SECONDS} seconds)") from error
        if result.returncode:
            stderr.seek(max(0, stderr.seek(0, os.SEEK_END) - _UV_STDERR_READ_WINDOW_BYTES - 1))
            tail = _uv_stderr_tail(stderr.read())
            detail = f"; uv stderr: {tail}" if tail else ""
            raise RuntimeError(f"release staging failed (uv exit {result.returncode}){detail}")


def _add_read_engine(python: Path) -> None:
    """Let a staged release fetch its read engine. Python answers every read without one, so no failure ends the upgrade."""
    try:
        # The supervisor compares what this process prints, so the step's own output goes to stderr.
        subprocess.run(
            [str(python), "-I", "-m", "evermatter.read_engine_install"],
            stdin=subprocess.DEVNULL, stdout=2, timeout=READ_ENGINE_SECONDS, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        print(f"managed upgrade goes on without the read engine: {error}", file=sys.stderr)


def _create_environment(uv: str, launcher: Path, environment: Path, service_root: Path) -> None:
    """Build a release's environment on the launcher's Python, or on the service's own when its SQLite is too old."""
    loaded = service_python.sqlite_of(launcher)
    if loaded is not None and not service_python.wal_reset_fixed(loaded):
        try:
            _run_uv(
                [uv, "venv", "--python", service_python.REQUEST, str(environment), "--managed-python"],
                # In uv's shared directory, the download would move a link that other programs start through.
                {**os.environ, "UV_PYTHON_INSTALL_DIR": str(service_root / ".venv-python")},
            )
            return
        except RuntimeError as error:
            # The release runs on the launcher's Python too, so an old uv or a refused download stops no upgrade.
            print(f"managed upgrade keeps the launcher's Python: {error}", file=sys.stderr)
            # A uv that was stopped half-way left a directory that the next one refuses.
            shutil.rmtree(environment, ignore_errors=True)
            environment.mkdir(mode=0o700, exist_ok=True)
    _run_uv([uv, "venv", "--python", str(launcher), str(environment)])


def _release_lock(python: Path, profile: str, uv: str) -> Path | None:
    # The probe may resolve every pin of the hashed export through a mirror, so it gets an install's time.
    result = subprocess.run(
        [str(python), "-I", str(Path(__file__).with_name("install_info.py")), profile, uv],
        check=False, capture_output=True, text=True, encoding="utf-8", errors="strict", timeout=600,
    )
    if result.returncode != 0:
        # The probe's last line names what to change; keep it for the operator.
        lines = result.stderr.strip().splitlines()
        raise RuntimeError(f"could not read the release's dependency lock: {lines[-1] if lines else 'no detail'}")
    if result.stderr:
        sys.stderr.write(result.stderr)  # the probe's notice of which lock it chose and why
    path = result.stdout.rstrip("\n")
    return Path(path) if path else None


def _stage_into(
    target_dir: Path,
    launcher: Path,
    profile: str,
    package_version: str,
    wheel: Path | None,
    source_revision: str,
) -> dict[str, Any]:
    if target_dir.stat().st_uid != os.getuid() or target_dir.stat().st_mode & 0o077:
        raise RuntimeError("managed release directory is not owner-only")
    snapshot: Path | None = None
    distribution = PYPI_DISTRIBUTION
    wheel_name = ""
    wheel_version = ""
    digest = ""
    if wheel is not None:
        if not re.fullmatch(r"[0-9a-fA-F]{40}", source_revision):
            raise RuntimeError("candidate wheel requires a full hexadecimal source revision")
        wheel_path = wheel.expanduser()
        _regular_file(wheel_path)
        snapshot, distribution, wheel_version = _snapshot_wheel(wheel_path.resolve(), target_dir)
        wheel_name = wheel_path.name
        digest = _sha256_file(snapshot)
    environment = target_dir / "venv" if snapshot else target_dir
    target_python = environment / "bin" / "python"
    requirement = f"{distribution}[{PROFILES[profile]}]" if PROFILES[profile] else distribution
    if snapshot:
        requirement = f"{requirement} @ {snapshot.as_uri()}#sha256={digest}"
    elif package_version:
        requirement += f"=={package_version}"
    uv = resolve_uv()
    python = ["--python", str(target_python)]
    _create_environment(uv, launcher, environment, target_dir.parent.parent)
    # The release alone first: its lock file for this profile then pins every dependency to the
    # set CI tested. Resolving the extras here instead would take whatever the index serves today.
    _run_uv([uv, "pip", "install", "--refresh-package", distribution, *python, "--no-deps", requirement,
             "--compile-bytecode"])
    lock = _release_lock(target_python, profile, uv)
    if lock is not None:
        hashes = ["--require-hashes"] if lock.suffix == ".txt" else []
        _run_uv([uv, "pip", "install", *python, *hashes, "--requirements", str(lock), "--compile-bytecode"])
    else:
        # A release built before it carried lock files (a rollback target) resolves as it always did.
        _run_uv([uv, "pip", "install", *python, requirement, "--compile-bytecode"])
    dependencies = {
        "profile": profile,
        "source": "release lock" if lock is not None else "resolved at staging",
        "lock_sha256": _sha256_file(lock) if lock is not None else "",
    }
    _write_provenance(target_dir / "dependencies.json", dependencies)
    # The supervisor compares the target verbatim, so keep diagnostics out of its protocol.
    print(f"managed upgrade dependencies: {json.dumps(dependencies, sort_keys=True)}", file=sys.stderr)
    identity = _staged_identity(target_python, wheel=snapshot is not None)
    version = identity["version"]
    if not version or (package_version and version != package_version):
        raise RuntimeError("staged release version does not match requested version")
    if snapshot:
        _verify_wheel_install(identity, snapshot, digest, wheel_version)
        if _sha256_file(snapshot) != digest:
            raise RuntimeError("candidate wheel snapshot changed while staging")
        _write_provenance(
            target_dir / "provenance.json",
            {
                "artifact_sha256": digest,
                "source_revision": source_revision,
                "original_artifact_name": wheel_name,
                "installed_name": str(identity["name"]),
                "installed_version": version,
                "installed_python": str(target_python),
            },
        )
    _add_read_engine(target_python)
    return {
        "python": str(target_python),
        "version": version,
        "state_descriptors": identity["state_descriptors"],
    }


def _transition_budget(status: dict[str, Any] | None = None) -> float:
    """How long an accepted transition may take: warm, drain retries, cutover, stop, migrator, cold start.

    The supervisor warms the candidate beside the serving worker before it
    pauses anything, retries a held drain within a patience window equal to
    the warm budget, waits for background work to end its running units, runs
    the cutover up to the stop's first signal, gives the stop a grace and a
    proof window, gives the held-upload cleanup and the migrator their own
    budgets, and once the old worker has stopped it waits out the cold-start
    window for the replacement to report ready. Reporting failure while the
    supervisor is still legitimately waiting is what sends an operator to
    `--resume` in the middle of a handoff that was going to succeed, so this
    covers every one of those budgets, with room for a busy host.

    The budgets come from the supervisor's `status`, so the unit's settings
    reach this client. A status from an older supervisor lacks them, and this
    client then computes each missing one itself.
    """
    from . import service_manager
    from .managed_stop import STOP_DRAIN_SECONDS

    reported = status.get("budgets") if isinstance(status, dict) else None
    reported = reported if isinstance(reported, dict) else {}

    def budget(name: str, own: Callable[[], float]) -> float:
        value = reported.get(name)
        # A bool is an int in Python; neither it nor a non-positive value is a budget.
        if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value > 0:
            return float(value)
        return own()

    warm = budget("standby_warm_seconds", service_manager.standby_warm_budget)
    cutover = budget("cutover_seconds", lambda: service_manager.CUTOVER_SECONDS)
    # The grace is the cutover's remainder, floored, so the cutover and the grace
    # together end at most one floor after the cutover would have.
    grace_floor = budget("stop_grace_floor_seconds", service_manager.upgrade_stop_grace_floor)
    proof = budget("stop_proof_seconds", service_manager.upgrade_stop_proof_window)
    migration = budget("migration_seconds", lambda: service_manager.MIGRATION_SECONDS)
    cold_start = budget("cold_start_seconds", service_manager.cold_start_window)
    # The held-upload cleanup and the migrator each get the migration budget.
    return warm + warm + STOP_DRAIN_SECONDS + cutover + grace_floor + proof + 2 * migration + cold_start + 120.0


def _serves_target(status: dict[str, Any], target: dict[str, Any]) -> bool:
    """Match the staged fields in the supervisor's enriched active record."""
    active = status.get("active")
    return (
        status.get("phase") == "ready"
        and isinstance(active, dict)
        and all(key in active and active[key] == value for key, value in target.items())
    )


def _store_migration_pending(result: dict[str, Any]) -> dict[str, Any] | None:
    """The store migration figures of a pending transition in that step, when recorded."""
    pending = result.get("pending")
    if not isinstance(pending, dict) or pending.get("phase") != "migrating":
        return None
    migration = pending.get("store_migration")
    return migration if isinstance(migration, dict) else None


#: How long a busy service may take to show that it took the upgrade command after its answer was late.
LATE_ACCEPTANCE_SECONDS = 120.0


#: How long `--status` asks a busy service again before it reports that no answer came.
STATUS_SECONDS = 30.0


def _status_within(runtime_dir: Path, deadline: float, interval: float = 1.0) -> dict[str, Any]:
    """The service's status. A busy service answers late, so a read that times out is asked again until `deadline`."""
    while True:
        try:
            return control(runtime_dir, {"command": "status"})
        except TimeoutError:
            if time.monotonic() >= deadline:
                raise RuntimeError("the managed service did not answer in time; run --status again") from None
        time.sleep(interval)


def _request_transition(
    runtime_dir: Path, command: dict[str, Any], *, previous: Any, interval: float = 1.0,
) -> dict[str, Any]:
    """Send `command`; when its answer is late, find out from `status` whether the service took it.

    A busy service can run the transition although this client stopped reading, so a late answer is no failure.
    The operator lock admits one client at a time: a transition other than `previous` is this command's.
    """
    try:
        return control(runtime_dir, command)
    except TimeoutError:
        deadline = time.monotonic() + LATE_ACCEPTANCE_SECONDS
        while True:
            status = _status_within(runtime_dir, deadline, interval)
            transition = status.get("transition")
            if transition and transition != previous:
                return {"ok": True, "accepted": True, "transition": transition, "phase": status.get("phase")}
            if time.monotonic() >= deadline:
                raise RuntimeError(
                    "the managed service did not confirm that it accepted the request; inspect --status"
                ) from None
            time.sleep(interval)


def _wait_for_target(
    runtime_dir: Path,
    target: dict[str, Any],
    initial: dict[str, Any],
    *,
    budget: float | None = None,
    interval: float = 1.0,
    progress_interval: float = 30.0,
) -> dict[str, Any]:
    """Poll an accepted transition to its outcome.

    The supervisor acknowledges `upgrade` immediately and runs the transition in
    the background, so this is where the operator waits. It ends on the recorded
    outcome for this transition, on a ready supervisor serving the staged
    target, or on the budget.
    """
    transition = initial.get("transition") if initial.get("accepted") else None
    result = initial if not transition else _status_within(
        runtime_dir, time.monotonic() + LATE_ACCEPTANCE_SECONDS, interval)
    deadline = time.monotonic() + (_transition_budget(result) if budget is None else budget)
    migration_seen = False
    migration_deadlines: dict[tuple[float, float], float] = {}
    next_progress = time.monotonic()
    while time.monotonic() < deadline:
        migration = _store_migration_pending(result)
        if migration is not None:
            migration_seen = True
            from .service_manager import cold_start_window

            started_at = float(migration.get("started_at") or time.time())
            bound = float(migration.get("bound_seconds") or 0.0)
            remaining = started_at + bound - time.time()
            key = (started_at, bound)
            if key not in migration_deadlines:
                migration_deadlines[key] = time.monotonic() + max(0.0, remaining) + cold_start_window() + 120.0
            deadline = max(deadline, migration_deadlines[key])
            if time.monotonic() >= next_progress:
                elapsed = max(0.0, time.time() - started_at)
                expected = float(migration.get("expected_seconds") or 0.0)
                print(
                    "managed upgrade: migrating the vault to store mode, "
                    f"{elapsed:.0f} s elapsed of an estimated {expected:g} s of downtime "
                    f"(an estimate, not a measurement; upper bound {bound:g} s)",
                    file=sys.stderr,
                )
                next_progress = time.monotonic() + progress_interval
        recorded = result.get("last_transition")
        if isinstance(recorded, dict) and (
            transition is None or recorded.get("transition") == transition
        ):
            if not recorded.get("ok"):
                raise RuntimeError(
                    str(recorded.get("error", "managed upgrade failed; inspect --status"))
                )
            if _serves_target(result, target):
                return result
        elif result.get("phase") not in {"upgrading", "unavailable"} and not transition:
            break
        time.sleep(interval)
        result = _status_within(runtime_dir, deadline, interval)
    if not _serves_target(result, target):
        if migration_seen:
            raise RuntimeError(
                "managed upgrade did not reach the staged release; the store migration may still be running. "
                "Inspect --status, and run --resume once it reports no transition in progress."
            )
        raise RuntimeError("managed upgrade did not reach the staged release; inspect --status")
    return result


def _refresh_hooks_after_promotion(target: dict[str, Any]) -> dict[str, Any]:
    """Refresh already-wired Claude Code hook profiles with the promoted release.

    Runs once the staged target is confirmed active, using its own
    `install-hook` so local profiles track the release that just went live
    instead of going stale until an operator remembers to re-run it by hand.
    Never allowed to fail or roll back an upgrade that already succeeded: any
    problem here is reported alongside the upgrade result (and in `doctor`),
    not raised.
    """
    from . import install_hook

    try:
        return install_hook.refresh_wired_profiles(str(target["python"]))
    except Exception as error:  # noqa: BLE001 - must never fail a completed upgrade
        report = {
            "skipped": False,
            "reason": None,
            "profiles": [],
            "success": False,
            "error": _uv_stderr_tail(str(error).encode("utf-8", errors="replace")),
        }
        try:
            install_hook._write_upgrade_refresh_report(Path.home(), report)
        except Exception:  # noqa: BLE001 - even report failure cannot undo promotion
            pass
        return report


def _python_of(record: Any, *, nested: bool = False) -> str | None:
    """The interpreter a manager record names; `nested` reads a transition's target."""
    if record is None:
        return None
    if nested:
        record = record.get("target") if isinstance(record, dict) else None
    python = record.get("python") if isinstance(record, dict) else None
    if not isinstance(python, str) or not os.path.isabs(python):
        raise ValueError("a manager record names no absolute interpreter")
    return python


def _pythons_in_use(
    runtime_dir: Path, before: dict[str, Any], after: dict[str, Any], target: dict[str, Any]
) -> list[str]:
    """Every interpreter the service may still run: serving, rollback, recorded.

    The manager keeps no record of the release it replaced, so the rollback is
    the release the status read before staging reported active. An unreadable
    or malformed record raises: a reference nobody can read proves nothing.
    """
    from .service_manager import ReleaseRecords

    rollback = _python_of(before.get("active"))
    if rollback is None:
        raise ValueError("the replaced release is unknown")
    records = ReleaseRecords(runtime_dir)
    pythons = [
        str(target["python"]),
        rollback,
        _python_of(after.get("active")),
        _python_of(after.get("pending"), nested=True),
        _python_of(records.active()),
        _python_of(records.pending(), nested=True),
    ]
    pythons += [
        str(status["launcher_python"])
        for status in (before, after)
        if isinstance(status.get("launcher_python"), str)
    ]
    return [python for python in pythons if python]


def _directory_identities(paths: list[str]) -> set[tuple[int, int]]:
    """The device and inode of every directory on the way to each path.

    Read by identity, never by normalized spelling: the kernel resolves each
    ancestor, symlinks and `..` included. A missing ancestor is no reference;
    any other error leaves the reference unresolved and stops retention.
    """
    identities: set[tuple[int, int]] = set()
    for path in paths:
        for ancestor in Path(path).parents:
            try:
                info = ancestor.stat()
            except (FileNotFoundError, NotADirectoryError):
                continue
            identities.add((info.st_dev, info.st_ino))
    return identities


def _bytes_freed_by_removing(directory: Path) -> int:
    """Allocated bytes that removing `directory` releases.

    A file hard-linked from outside the tree (uv links from its cache) frees
    nothing, so it counts only when every link to it lies inside the tree. A
    reflinked copy shares extents without a link, so it is overcounted.
    """
    total = 0
    links: dict[tuple[int, int], tuple[int, int, int]] = {}
    for root, directories, files in os.walk(directory, followlinks=False):
        total += os.lstat(root).st_blocks * 512
        for name in directories + files:
            info = os.lstat(os.path.join(root, name))
            if stat.S_ISDIR(info.st_mode):
                continue
            seen = links.get((info.st_dev, info.st_ino), (0, info.st_nlink, info.st_blocks * 512))
            links[(info.st_dev, info.st_ino)] = (seen[0] + 1, seen[1], seen[2])
    return total + sum(size for seen, nlink, size in links.values() if seen >= nlink)


def _retain_releases(
    runtime_dir: Path, before: dict[str, Any], after: dict[str, Any], target: dict[str, Any]
) -> dict[str, Any]:
    """Remove the release directories a verified promotion left unused.

    Runs once the staged target is confirmed active. Keeps the serving release,
    the one it replaced and any release the manager still records, and keeps
    every entry it cannot prove is an unused release this module created. The
    launcher and the unit's initial worker live outside `releases/`. A failed
    or interrupted removal frees bytes it cannot count, so `bytes_freed` is then
    a lower bound. An interrupt stops removal and still returns the report, so
    the caller can print the upgrade result. Like the hook refresh, it never
    fails an upgrade that already succeeded: a problem is reported, not raised.
    """
    report: dict[str, Any] = {
        "removed": [],
        "bytes_freed": 0,
        "bytes_freed_is_lower_bound": False,
        "kept": {},
        "failures": [],
        "skipped": None,
    }
    releases = _releases_directory(runtime_dir)
    try:
        info = releases.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("managed releases directory is not owner-only")
        in_use = _directory_identities(_pythons_in_use(runtime_dir, before, after, target))
        entries = sorted(os.scandir(releases), key=lambda entry: entry.name)
    except Exception as error:  # noqa: BLE001 - must never fail a completed upgrade
        report["skipped"] = (
            _uv_stderr_tail(str(error).encode("utf-8", errors="replace")) or type(error).__name__
        )
        return report
    unused: list[os.DirEntry[str]] = []
    for entry in entries:
        try:
            entry_info = entry.stat(follow_symlinks=False)
        except OSError as error:
            report["failures"].append({"release": entry.name, "error": error.strerror or type(error).__name__})
            continue
        if not _RELEASE_NAME_RE.fullmatch(entry.name) or not stat.S_ISDIR(entry_info.st_mode):
            report["kept"][entry.name] = "not a release directory"
        elif entry_info.st_uid != os.getuid():
            report["kept"][entry.name] = "foreign owner"
        elif (entry_info.st_dev, entry_info.st_ino) in in_use:
            report["kept"][entry.name] = "in use"
        else:
            unused.append(entry)
    if unused:
        print(f"managed upgrade: removing {len(unused)} unused release directories", file=sys.stderr)
    try:
        for entry in unused:
            try:
                freed = _bytes_freed_by_removing(Path(entry.path))
                shutil.rmtree(entry.path)
            except Exception as error:  # noqa: BLE001 - must never fail a completed upgrade
                reason = getattr(error, "strerror", None) or type(error).__name__
                report["failures"].append({"release": entry.name, "error": reason})
                report["bytes_freed_is_lower_bound"] = True
                continue
            report["removed"].append(entry.name)
            report["bytes_freed"] += freed
    except KeyboardInterrupt:
        # The upgrade already succeeded; the caller must still print its result.
        report["skipped"] = "interrupted"
        report["bytes_freed_is_lower_bound"] = True
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime-dir", type=Path, required=True)
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--status", action="store_true", help="show the managed service state")
    action.add_argument("--resume", action="store_true", help="roll forward a recorded failed transition")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--package-version", default="", help="pin the staged PyPI release")
    source.add_argument("--wheel", type=Path, help="stage an immutable local Evermatter wheel")
    parser.add_argument("--source-revision", default="", help="full source revision for a local wheel")
    parser.add_argument("--profile", choices=PROFILES, default="standard")
    parser.add_argument(
        "--decline-store-migration",
        action="store_true",
        help="keep a file-mode vault in file mode during this managed upgrade",
    )
    args = parser.parse_args(argv)
    try:
        if sys.platform != "linux":
            raise RuntimeError("managed service upgrades are available only on Linux/WSL")
        if args.status:
            result = _status_within(args.runtime_dir, time.monotonic() + STATUS_SECONDS)
        else:
            if args.wheel is not None and not re.fullmatch(r"[0-9a-fA-F]{40}", args.source_revision):
                parser.error("--wheel requires a full hexadecimal source revision")
            if args.source_revision and args.wheel is None:
                parser.error("--source-revision requires --wheel")
            import fcntl

            _check_runtime_dir(args.runtime_dir)
            lock_path = args.runtime_dir / "operator.lock"
            descriptor = os.open(lock_path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
            with os.fdopen(descriptor, "r+b") as lock:
                info = os.fstat(lock.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                    raise RuntimeError("managed operator lock is not owner-only")
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                if managed_runtime.launcher_recovery_required(args.runtime_dir):
                    raise RuntimeError("finish the launcher refresh with scripts/upgrade.sh --refresh-launcher --resume-stopped-transition")
                if args.resume:
                    before = _status_within(args.runtime_dir, time.monotonic() + STATUS_SECONDS)
                    result = _request_transition(args.runtime_dir, {
                        "command": "resume",
                        "lifecycle_state_compatibility": list(lifecycle_state_compatibility_ids()),
                    }, previous=before.get("transition"))
                else:
                    current = control(args.runtime_dir, {"command": "status"})
                    if current.get("phase") != "ready":
                        raise RuntimeError("managed service is not ready; inspect --status or use --resume")
                    # A supervisor older than this field reports none, and its upgrade refuses after staging instead.
                    if current.get("upgrade_blocker"):
                        raise RuntimeError(str(current["upgrade_blocker"]))
                    _require_lifecycle_support(current)
                    _require_stop_reservation_support(current)
                    target = stage(
                        args.runtime_dir,
                        str(current.get("launcher_python", "")),
                        args.profile,
                        args.package_version,
                        args.wheel,
                        args.source_revision,
                    )
                    result = _request_transition(args.runtime_dir, {
                        "command": "upgrade", "target": target,
                        "lifecycle_state_compatibility": list(lifecycle_state_compatibility_ids()),
                        "decline_store_migration": args.decline_store_migration,
                    }, previous=current.get("transition"))
                    result = _wait_for_target(args.runtime_dir, target, result)
                    result = {
                        **result,
                        "hook_refresh": _refresh_hooks_after_promotion(target),
                        "release_retention": _retain_releases(args.runtime_dir, current, result, target),
                    }
        print(json.dumps(result, sort_keys=True))
        return 0
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"managed upgrade: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

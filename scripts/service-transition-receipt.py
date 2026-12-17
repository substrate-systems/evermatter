#!/usr/bin/env python3
"""Create and validate the durable authority for one desktop stop transition."""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import re
import runpy
import secrets
import stat
import sys
import uuid
from collections.abc import Collection
from pathlib import Path
from typing import Any

_SCHEMA_VERSION = 1
_SERVICE_ID = re.compile(r"^[A-Za-z0-9_.@-]+$")
_PHASES = {
    "captured",
    "stopped",
    "bound",
    "installed",
    "migrated",
    "doctor-passed",
    "starting",
    "started",
    "accepted",
    "failed",
    "superseded",
}
_LAUNCHER_INSTALL_PHASES = {"installed", "starting", "started", "accepted", "failed"}
# The phases of an unattended launcher refresh after its stop was proved.
_POST_STOP_PHASES = _LAUNCHER_INSTALL_PHASES | {"stopped"}
# A proved stop with no recorded install can also be cleaned up: a reboot can start a launcher that resume restores.
_CLEANUP_STOP_PHASES = (_LAUNCHER_INSTALL_PHASES - {"installed"}) | {"superseded", "stopped"}


class ReceiptError(RuntimeError):
    """A receipt is absent, invalid, or bound to another transition."""


def _resolved(raw: str, field: str) -> Path:
    path = Path(raw).expanduser()
    if not path.is_absolute():
        raise ReceiptError(f"{field} must be an absolute path")
    return path.resolve(strict=False)


def _contains(parent: Path, child: Path) -> bool:
    parent_text = os.path.normcase(os.fspath(parent))
    child_text = os.path.normcase(os.fspath(child))
    try:
        return os.path.commonpath((parent_text, child_text)) == parent_text
    except ValueError:
        return False


def _identity(args: argparse.Namespace) -> dict[str, Any]:
    if not _SERVICE_ID.fullmatch(args.service_id):
        raise ReceiptError("service identity is invalid")
    receipt_path = _resolved(args.path, "receipt path")
    binding_path = _resolved(args.binding_path, "binding path")
    state_root = _resolved(args.state_root, "state root")
    vault_root = _resolved(args.vault, "vault root")
    if _contains(vault_root, receipt_path):
        raise ReceiptError("transition receipt must resolve outside the vault")
    if _contains(vault_root, state_root):
        raise ReceiptError("state root must resolve outside the vault")
    if args.target_port < 1 or args.target_port > 65535:
        raise ReceiptError("target port is invalid")
    return {
        "path": receipt_path,
        "service_id": args.service_id,
        "binding_path": os.fspath(binding_path),
        "state_root": os.fspath(state_root),
        "vault_root": os.fspath(vault_root),
        "target_port": args.target_port,
    }


def _validate_pid(value: int, field: str) -> int:
    if value < 1:
        raise ReceiptError(f"{field} must be a running process id")
    return value


def _flush_directory(path: Path) -> None:
    if os.name != "nt":
        flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
        descriptor = os.open(path, flags)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        return

    # Python cannot open a Windows directory for fsync. Retain it explicitly
    # and fence metadata through FlushFileBuffers instead.
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    create_file = kernel32.CreateFileW
    create_file.argtypes = (
        ctypes.c_wchar_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_void_p,
    )
    create_file.restype = ctypes.c_void_p
    flush_file_buffers = kernel32.FlushFileBuffers
    flush_file_buffers.argtypes = (ctypes.c_void_p,)
    flush_file_buffers.restype = ctypes.c_int
    close_handle = kernel32.CloseHandle
    close_handle.argtypes = (ctypes.c_void_p,)
    close_handle.restype = ctypes.c_int
    handle = create_file(
        os.fspath(path),
        0x40000000,  # GENERIC_WRITE
        0x00000001 | 0x00000002 | 0x00000004,
        None,
        3,  # OPEN_EXISTING
        0x02000000,  # FILE_FLAG_BACKUP_SEMANTICS
        None,
    )
    invalid = ctypes.c_void_p(-1).value
    if handle == invalid:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        if not flush_file_buffers(handle):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        close_handle(handle)


def _encode(payload: dict[str, Any]) -> bytes:
    return (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8")


def _write_temporary(path: Path, payload: dict[str, Any]) -> Path:
    temporary = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(8)}.tmp")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(_encode(payload))
            stream.flush()
            os.fsync(stream.fileno())
        if os.name != "nt":
            os.chmod(temporary, 0o600)
    except BaseException:
        try:
            temporary.unlink()
        except OSError:
            pass
        raise
    return temporary


def _create(path: Path, payload: dict[str, Any]) -> None:
    if os.name == "nt":
        path.parent.mkdir(parents=True, exist_ok=True)
    else:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(path.parent, 0o700)
    temporary = _write_temporary(path, payload)
    try:
        # A hard-link publish preserves O_EXCL semantics without exposing a
        # partially written authority file. An existing receipt is authority
        # for another/resumed run and must never be overwritten.
        os.link(temporary, path)
        _flush_directory(path.parent)
    except FileExistsError as error:
        raise ReceiptError("transition receipt already exists; resume it exactly") from error
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass
    _flush_directory(path.parent)
    if os.name == "nt":
        # Apply the platform's private-mode request only after publication: a
        # restricted test token can lose traversal immediately, while the
        # normal service operator retains it.
        os.chmod(path, 0o600)
        os.chmod(path.parent, 0o700)


def _replace(path: Path, payload: dict[str, Any]) -> None:
    temporary = _write_temporary(path, payload)
    try:
        os.replace(temporary, path)
        _flush_directory(path.parent)
        if os.name == "nt":
            os.chmod(path, 0o600)
    except BaseException:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass
        raise


def _read(expected: dict[str, Any]) -> dict[str, Any]:
    path: Path = expected["path"]
    try:
        raw = path.read_bytes()
    except FileNotFoundError as error:
        raise ReceiptError("transition receipt is missing; bare resume is refused") from error
    try:
        payload = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ReceiptError("transition receipt is invalid JSON") from error
    if not isinstance(payload, dict):
        raise ReceiptError("transition receipt is invalid")
    required = {
        "schema_version",
        "service_id",
        "binding_path",
        "state_root",
        "vault_root",
        "port",
        "target_port",
        "phase",
        "worker_pid",
        "listener_pids",
        "captured_pids",
        "observed_pids",
    }
    # Existing receipts may have no install proof. A phase alone cannot supply its artifact identity.
    optional = {
        "stop_attempt", "captured_boot", "observed_processes", "forward_install", "rollback_install", "stopped_control_group",
        "adopted_from", "cleanup_stop", "copy_retired",
    }
    if set(payload) - optional != required or payload.get("schema_version") != _SCHEMA_VERSION:
        raise ReceiptError("transition receipt schema is invalid")
    if "stop_attempt" in payload:
        _stop_attempt(payload["stop_attempt"])
    if "captured_boot" in payload:
        if "stop_attempt" not in payload:
            raise ReceiptError("transition receipt boot requires a protected stop")
        _boot_id(payload["captured_boot"])
    for field in ("service_id", "binding_path", "state_root", "vault_root", "target_port"):
        if payload.get(field) != expected[field]:
            raise ReceiptError(f"transition receipt {field} does not match this transition")
    if payload.get("phase") not in _PHASES:
        raise ReceiptError("transition receipt phase is invalid")
    _validate_launcher_install(payload)
    if "stopped_control_group" in payload:
        _validate_stopped_control_group(payload["stopped_control_group"])
    if "cleanup_stop" in payload:
        _validate_cleanup_stop(payload["cleanup_stop"], payload["phase"])
    if payload.get("copy_retired", True) is not True:
        raise ReceiptError("transition receipt copy retirement is invalid")
    if "adopted_from" in payload:
        source = payload["adopted_from"]
        if not isinstance(source, str) or not Path(source).is_absolute() or "\0" in source:
            raise ReceiptError("transition receipt legacy source is invalid")
    if not isinstance(payload.get("port"), int) or not 1 <= payload["port"] <= 65535:
        raise ReceiptError("transition receipt original port is invalid")
    worker_pid = payload.get("worker_pid")
    if not isinstance(worker_pid, int) or worker_pid < 1:
        raise ReceiptError("transition receipt worker pid is invalid")
    for field in ("listener_pids", "captured_pids", "observed_pids"):
        values = payload.get(field)
        if (
            not isinstance(values, list)
            or any(not isinstance(value, int) or value < 1 for value in values)
            or values != sorted(set(values))
        ):
            raise ReceiptError(f"transition receipt {field} is invalid")
    if "observed_processes" in payload:
        observations = payload["observed_processes"]
        observed = {str(pid) for pid in payload["observed_pids"] if type(pid) is int}
        if "stop_attempt" not in payload or not isinstance(observations, dict) or observations.keys() - observed:
            raise ReceiptError("transition receipt observed processes are invalid")
        for identity in observations.values():
            if not isinstance(identity, dict) or identity.keys() != {"boot", "started"}:
                raise ReceiptError("transition receipt observed process identity is invalid")
            _boot_id(identity["boot"])
            started = identity["started"]
            if started is not None and (type(started) is not int or started < 0):
                raise ReceiptError("transition receipt observed process start time is invalid")
    captured = sorted({worker_pid, *payload["listener_pids"]})
    if payload["captured_pids"] != captured:
        raise ReceiptError("transition receipt captured pid proof is invalid")
    # Re-resolve stored paths too; lexical aliases are not alternate authority.
    for field in ("binding_path", "state_root", "vault_root"):
        if os.fspath(_resolved(payload[field], field)) != payload[field]:
            raise ReceiptError(f"transition receipt {field} is not resolved")
    receipt_resolved = path.resolve(strict=False)
    vault_resolved = Path(payload["vault_root"])
    if _contains(vault_resolved, receipt_resolved) or _contains(
        vault_resolved, Path(payload["state_root"])
    ):
        raise ReceiptError("transition receipt placement is not outside the vault")
    return payload


def _current_boot() -> str | None:
    if sys.platform == "linux":
        try:
            return _boot_id(Path("/proc/sys/kernel/random/boot_id").read_text(encoding="ascii").strip())
        except (OSError, ValueError, ReceiptError):
            pass
    return None


def _process_starts(pids: Collection[int]) -> dict[int, int]:
    if not pids:
        return {}
    # Read the checkout's parser even if the installed launcher predates it.
    helper = Path(__file__).resolve().parents[1] / "src" / "evermatter" / "managed_stop.py"
    try:
        process_start = runpy.run_path(str(helper))["process_start"]
    except (OSError, ImportError):
        return {}
    starts = {}
    for pid in pids:
        try:
            starts[pid] = process_start(pid)
        except (OSError, ValueError):
            pass
    return starts


def _proof_pids(payload: dict[str, Any]) -> list[int]:
    captured = payload["captured_pids"]
    observed = set(payload["observed_pids"])
    observed_processes = payload.get("observed_processes", {})
    boot = _current_boot() if payload.get("captured_boot") or observed_processes else None
    if boot is not None:
        if payload.get("captured_boot") and payload["captured_boot"] != boot and payload["phase"] != "captured":
            captured = []
        same_boot_starts = {}
        for key, identity in observed_processes.items():
            pid = int(key)
            if identity["boot"] != boot:
                observed.discard(pid)
            elif identity["started"] is not None:
                same_boot_starts[pid] = identity["started"]
        for pid, started in _process_starts(same_boot_starts).items():
            if started != same_boot_starts[pid]:
                observed.discard(pid)
    return sorted({*captured, *observed})


def _stop_attempt(value: Any) -> str:
    # The identifier is a lowercase UUID in its 32-digit hexadecimal wire form.
    if not isinstance(value, str) or len(value) != 32 or any(char not in "0123456789abcdef" for char in value):
        raise ReceiptError("transition receipt stop attempt is invalid")
    return value


def _boot_id(value: Any) -> str:
    try:
        if isinstance(value, str) and str(uuid.UUID(value)) == value:
            return value
    except ValueError:
        pass
    raise ReceiptError("transition receipt boot identity is invalid")


def _validate_launcher_install(payload: dict[str, Any]) -> None:
    if "forward_install" in payload and "rollback_install" in payload:
        raise ReceiptError("a transition receipt cannot have both launcher install proofs")
    rollback = "rollback_install" in payload
    name = "rollback_install" if rollback else "forward_install"
    if name not in payload:
        return
    value = payload[name]
    fields = {"python", "active_python", "version", "digest"}
    if rollback:
        fields.add("active_version")
    # A forward install records its package set's digest. Receipts written before that field have none.
    optional = set() if rollback else {"packages"}
    if (
        payload["phase"] not in _LAUNCHER_INSTALL_PHASES
        or not isinstance(value, dict)
        or set(value) - optional != fields
        or any(not isinstance(item, str) or not item or "\0" in item for item in value.values())
        or not Path(value["python"]).is_absolute()
        or not Path(value["active_python"]).is_absolute()
        or not all(_is_sha256(value[key]) for key in {"digest"} | (optional & set(value)))
    ):
        raise ReceiptError("transition receipt launcher install proof is invalid")


def _is_sha256(value: str) -> bool:
    return len(value) == 64 and all(char in "0123456789abcdef" for char in value)


def _validate_stopped_control_group(value: Any) -> None:
    if not isinstance(value, str) or not value.startswith("/") or "\0" in value:
        raise ReceiptError("transition receipt control group is invalid")


def _validate_cleanup_stop(value: Any, phase: str) -> None:
    if phase not in _CLEANUP_STOP_PHASES or not isinstance(value, dict) or set(value) != {"attempt", "boot"}:
        raise ReceiptError("transition receipt cleanup stop is invalid")
    _stop_attempt(value["attempt"])
    _boot_id(value["boot"])


def _read_private(path: Path, expected: dict[str, Any]) -> dict[str, Any]:
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ReceiptError("launcher recovery requires an owner-only regular receipt")
    return _read({**expected, "path": path})


def _adopt_legacy(args: argparse.Namespace, expected: dict[str, Any]) -> None:
    path: Path = expected["path"]
    if os.path.lexists(args.path):
        canonical = _read_private(Path(args.path), expected)
        source = canonical.get("adopted_from")
        if source is None or not os.path.lexists(source):
            return
        legacy = Path(source)
        if legacy.resolve() == path or _contains(Path(expected["vault_root"]), legacy.resolve()):
            raise ReceiptError("the recorded legacy source has moved")
        original = _read_private(legacy, expected)
        if original != {key: value for key, value in canonical.items() if key != "adopted_from"}:
            raise ReceiptError("the legacy and runtime launcher receipts conflict")
    else:
        if not args.legacy_path or not os.path.lexists(args.legacy_path):
            return
        source_path = Path(args.legacy_path)
        legacy = _resolved(args.legacy_path, "legacy receipt path")
        if legacy == path or _contains(Path(expected["vault_root"]), legacy):
            raise ReceiptError("the legacy receipt must be separate and outside the vault")
        original = _read_private(source_path, expected)
        if "adopted_from" in original:
            raise ReceiptError("a runtime launcher receipt cannot be adopted as a legacy receipt")
        _create(path, {**original, "adopted_from": os.fspath(legacy)})
    legacy.unlink()
    _flush_directory(legacy.parent)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="action", required=True)
    launcher_path = subparsers.add_parser("launcher-path")
    launcher_path.add_argument("--runtime", required=True)
    subparsers.add_parser("post-stop-phase").add_argument("phase")
    for action in ("create", "verify", "phase", "clear", "adopt-legacy"):
        command = subparsers.add_parser(action)
        command.add_argument("--path", required=True)
        command.add_argument("--service-id", required=True)
        command.add_argument("--binding-path", required=True)
        command.add_argument("--state-root", required=True)
        command.add_argument("--vault", required=True)
        command.add_argument("--target-port", type=int, required=True)
        if action == "create":
            command.add_argument("--port", type=int, required=True)
            command.add_argument("--worker-pid", type=int, required=True)
            command.add_argument("--listener-pid", type=int, action="append", default=[])
            command.add_argument("--stop-attempt")
            command.add_argument("--captured-boot")
        elif action == "verify":
            command.add_argument("--json", action="store_true")
            command.add_argument(
                "--field",
                choices=(
                    "phase",
                    "port",
                    "target_port",
                    "worker_pid",
                    "proof_pids",
                    "state_root",
                    "stop_attempt",
                    "captured_boot",
                    "copy_retired",
                ),
            )
        elif action == "phase":
            command.add_argument("--phase", choices=sorted(_PHASES), required=True)
            command.add_argument("--observed-pid", type=int, action="append", default=[])
            command.add_argument("--stopped-control-group")
            command.add_argument("--cleanup-stop", nargs=2, metavar=("ATTEMPT", "BOOT"))
            command.add_argument("--clear-cleanup-stop", action="store_true")
            command.add_argument("--copy-retired", action="store_true")
            command.add_argument("--packages", metavar="SHA256")
            install = command.add_mutually_exclusive_group()
            install.add_argument(
                "--forward-install", nargs=4, metavar=("PYTHON", "ACTIVE_PYTHON", "VERSION", "DIGEST"),
            )
            install.add_argument(
                "--rollback-install", nargs=5, metavar=("PYTHON", "ACTIVE_PYTHON", "VERSION", "DIGEST", "ACTIVE_VERSION"),
            )
        elif action == "adopt-legacy":
            command.add_argument("--legacy-path")
    return parser


def _run(args: argparse.Namespace) -> None:
    if args.action == "post-stop-phase":
        raise SystemExit(0 if args.phase in _POST_STOP_PHASES else 1)
    if args.action == "launcher-path":
        module = Path(__file__).resolve().parents[1] / "src" / "evermatter" / "managed_runtime.py"
        print(_resolved(args.runtime, "managed runtime") / runpy.run_path(str(module))["LAUNCHER_REFRESH_RECEIPT"])
        return
    expected = _identity(args)
    path: Path = expected["path"]
    if args.action == "adopt-legacy":
        _adopt_legacy(args, expected)
        return
    if args.action == "create":
        worker_pid = _validate_pid(args.worker_pid, "worker pid")
        listener_pids = sorted(
            {_validate_pid(value, "listener pid") for value in args.listener_pid}
        )
        payload = {
            "schema_version": _SCHEMA_VERSION,
            "service_id": expected["service_id"],
            "binding_path": expected["binding_path"],
            "state_root": expected["state_root"],
            "vault_root": expected["vault_root"],
            "port": args.port,
            "target_port": expected["target_port"],
            "phase": "captured",
            "worker_pid": worker_pid,
            "listener_pids": listener_pids,
            "captured_pids": sorted({worker_pid, *listener_pids}),
            "observed_pids": [],
        }
        if not 1 <= payload["port"] <= 65535:
            raise ReceiptError("original port is invalid")
        if args.stop_attempt is not None:
            payload["stop_attempt"] = _stop_attempt(args.stop_attempt)
        if args.captured_boot is not None:
            if args.stop_attempt is None:
                raise ReceiptError("transition receipt boot requires a protected stop")
            payload["captured_boot"] = _boot_id(args.captured_boot)
        _create(path, payload)
        return

    payload = _read(expected)
    if args.action == "verify":
        if args.field == "proof_pids" or args.json:
            payload["proof_pids"] = _proof_pids(payload)
        if args.field:
            value = payload.get(args.field, "")
            if isinstance(value, list):
                for item in value:
                    print(item)
            else:
                print(value)
        elif args.json:
            print(json.dumps(payload, sort_keys=True))
        return
    if args.action == "phase":
        observed = {
            _validate_pid(value, "observed pid") for value in args.observed_pid
        }
        payload["phase"] = args.phase
        if args.stopped_control_group is not None:
            if args.phase != "stopped":
                raise ReceiptError("the control group can only be recorded with the proved stop")
            _validate_stopped_control_group(args.stopped_control_group)
            payload["stopped_control_group"] = args.stopped_control_group
        if args.clear_cleanup_stop:
            payload.pop("cleanup_stop", None)
        if args.cleanup_stop is not None:
            attempt, boot = args.cleanup_stop
            payload["cleanup_stop"] = {"attempt": attempt, "boot": boot}
        if "cleanup_stop" in payload:
            _validate_cleanup_stop(payload["cleanup_stop"], args.phase)
        if args.forward_install is not None or args.rollback_install is not None:
            if args.phase != "installed" or "forward_install" in payload or "rollback_install" in payload:
                raise ReceiptError("launcher install proof can only be recorded once, at install")
            rollback = args.rollback_install is not None
            name = "rollback_install" if rollback else "forward_install"
            python, active_python, version, digest, *active_version = args.rollback_install if rollback else args.forward_install
            payload[name] = {
                "python": python, "active_python": active_python, "version": version, "digest": digest,
            }
            if rollback:
                payload[name]["active_version"] = active_version[0]
            elif args.packages is not None:
                payload[name]["packages"] = args.packages
        if args.packages is not None and args.forward_install is None:
            raise ReceiptError("the package digest is recorded only with a forward install")
        if args.copy_retired:
            payload["copy_retired"] = True
        _validate_launcher_install(payload)
        payload["observed_pids"] = sorted({*payload["observed_pids"], *observed})
        if observed and "stop_attempt" in payload:
            boot = _current_boot()
            identities = payload.get("observed_processes", {})
            if boot is None:
                # An unverified new observation cannot inherit an old identity.
                for pid in observed:
                    identities.pop(str(pid), None)
            else:
                starts = _process_starts(observed)
                for pid in observed:
                    identities[str(pid)] = {"boot": boot, "started": starts.get(pid)}
            if identities:
                payload["observed_processes"] = identities
            else:
                payload.pop("observed_processes", None)
        _replace(path, payload)
        return
    source = payload.get("adopted_from")
    if source and os.path.lexists(source):
        raise ReceiptError("finish adopting the legacy launcher receipt before clearing recovery")
    path.unlink()
    _flush_directory(path.parent)


def main() -> int:
    try:
        _run(_parser().parse_args())
    except (OSError, ReceiptError, ValueError) as error:
        print(f"transition receipt error: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""The managed runtime directory's per-vault files, shared by the worker, the read door and the read engine.

The service manager owns one private runtime directory (``service_manager.private_directory``). Each vault the
service serves gets one folder in it, and every file that two processes of one service must agree on lives there:
the session-emission ledger, the foreground flock, the read gate and the owed saves. A worker without a read door
beside it has no such directory (``worker_directory``), and the modules that use these files keep their in-process
state instead. Only the gate is also there for a worker with an engine and no door (``gate_directory``).

This module is the one place that names the folder and its files.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import threading
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

#: The session-emission ledger and the custody mark (``due_state``, ``pending_recall``): one SQLite file.
EMISSION_FILE = "session-emission.sqlite"
#: The door holds a shared flock on it for each request's flight (``foreground_signal``).
FOREGROUND_FILE = "foreground.lock"
#: The worker's gate: epoch, store identity and fencing token (``read_gate``).
GATE_FILE = "read-gate.json"
#: The gate's lock. A door and an engine hold it shared for a window (``read_gate``).
GATE_LOCK_FILE = "read-gate.lock"
#: The client saves that the worker's store thread owes (``client_saves``).
SAVES_FILE = "client-saves.json"

_FOLDER_PREFIX = "vault-"
_FOLDER_DIGEST_CHARS = 16


def canonical_vault(vault_root: os.PathLike[str] | str) -> Path | None:
    """The vault's resolved path, which every process of one service names it by; None for a bad path."""
    try:
        return Path(vault_root).resolve(strict=False)
    except (OSError, RuntimeError, TypeError, ValueError):
        return None


#: The directory this process uses beside the worker that owns it (``join``).
_joined: Path | None = None


def join(runtime_dir: Path) -> None:
    """Use a managed service's runtime directory without being its worker. Only the read door calls it."""
    global _joined
    _joined = Path(runtime_dir)


def worker_directory() -> Path | None:
    """The runtime directory whose files this process shares with a read door, or None.

    None in a worker that no service manager supervises, and in one whose manager runs no door: with the door's
    switches off no other process reads these files, so the worker writes none and keeps its state in process.
    Always None on Windows, which has neither a door nor the ``flock`` that the gate and the foreground signal take.
    """
    if os.name == "nt":
        return None
    if _joined is not None:
        return _joined
    from . import managed_stop, read_door

    return managed_stop.worker_directory() if os.environ.get(read_door.CONTROL_ENV) else None


def gate_directory() -> Path | None:
    """The runtime directory that holds the read gate, or None where no other process reads one.

    A door and an engine both check the gate, and the engine does so for each save that it makes. So a worker whose
    manager runs an engine keeps a gate with or without a door.
    """
    if (shared := worker_directory()) is not None or os.name == "nt":
        return shared
    from . import managed_stop, read_engine_client

    return managed_stop.worker_directory() if os.environ.get(read_engine_client.SOCKET_ENV) else None


def vault_folder(runtime_dir: os.PathLike[str] | str, vault_root: os.PathLike[str] | str) -> Path | None:
    """The folder of one vault's shared files. Nothing is created."""
    canonical = canonical_vault(vault_root)
    if canonical is None:
        return None
    digest = hashlib.sha256(os.fsencode(canonical)).hexdigest()[:_FOLDER_DIGEST_CHARS]
    return Path(runtime_dir) / f"{_FOLDER_PREFIX}{digest}"


def vault_file(
    name: str, vault_root: os.PathLike[str] | str, runtime_dir: os.PathLike[str] | str | None = None,
    *, create: bool = False,
) -> Path | None:
    """One shared file of the vault, or None when there is no runtime directory.

    ``runtime_dir`` is the caller's own directory (the door names it); the worker's is the default. With ``create``
    the vault's folder is made owner-only; a folder that already exists is used as it is.
    """
    base = worker_directory() if runtime_dir is None else Path(runtime_dir)
    if base is None:
        return None
    folder = vault_folder(base, vault_root)
    if folder is None:
        return None
    if create:
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    return folder / name


def replace(target: Path, content: Any) -> None:
    """Replace one small JSON file whole, so that no reader sees half of it. A content that cannot be written removes
    the file: a reader takes an absent file as unknown, and would take the old one as true."""
    temporary = target.with_name(f"{target.name}.{os.getpid()}-{threading.get_ident()}.tmp")
    try:
        with open(temporary, "w", encoding="utf-8", opener=lambda name, flags: os.open(name, flags, 0o600)) as out:
            json.dump(content, out)
        os.replace(temporary, target)
    except OSError:
        logger.warning("%s could not be written; it is removed", target.name, exc_info=True)
        with contextlib.suppress(OSError):
            target.unlink()


def clear_emission(runtime_dir: os.PathLike[str] | str) -> None:
    """Forget every vault's session-emission ledger. The service manager calls it once, when the service starts.

    A restart of the worker, or an upgrade to a new one, keeps the ledger: only a new service forgets what its
    conversations were told. The ledger is derived presentation state, so a file that will not go is left in
    place and the service starts anyway.
    """
    for folder in Path(runtime_dir).glob(f"{_FOLDER_PREFIX}*"):
        for suffix in ("", "-wal", "-shm", "-journal"):
            with contextlib.suppress(OSError):
                (folder / f"{EMISSION_FILE}{suffix}").unlink(missing_ok=True)

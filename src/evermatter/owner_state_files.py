"""Small files kept per verified identity in the vault state directory, such as a preference or the time zone.

One file per identity, named by the hash of its audience id, in a directory of its own that may not be a
symlink, and written by an atomic replace under the lock of that directory, which the Rust core takes too. Each caller
keeps its own record shape and its own refusal text.
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
import tempfile
from pathlib import Path

from filelock import FileLock

from . import save_settings, state_paths
from .cli_ops import OpError
from .governance import principal as principal_module

_LOCK_SECONDS = 5


def identity() -> str:
    """The verified caller's audience id, or the refusal that a verified principal is required."""
    current = principal_module.effective_principal()
    audience = str(current.audience_id or "").strip()
    if not current.resolved or not audience or audience.startswith("\x00"):
        raise OpError("PREFERENCE_IDENTITY_REQUIRED", "a verified principal is required")
    return audience


def path(vault_root: Path, directory_name: str, audience: str, *, unavailable: str, create: bool = False) -> Path:
    """The identity's file under ``directory_name``; ``create`` makes the private directory first.

    A directory that is a symlink or not a directory refuses with PREFERENCE_STATE_UNAVAILABLE and ``unavailable``
    as its reason, so a planted link cannot move the owner's state elsewhere.
    """
    state_root = state_paths.ensure_vault_state_dir(vault_root) if create else state_paths.vault_state_dir(vault_root)
    directory = state_root / directory_name
    if os.path.lexists(directory) and (directory.is_symlink() or not directory.is_dir()):
        raise OpError("PREFERENCE_STATE_UNAVAILABLE", unavailable)
    if create:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(directory, stat.S_IRWXU)
    return directory / f"{hashlib.sha256(audience.encode('utf-8')).hexdigest()}.json"


def write(target: Path, payload: str) -> None:
    """Replace ``target`` with ``payload`` atomically, so a reader sees the old record or the new one whole."""
    fd, temporary = tempfile.mkstemp(prefix=f".{target.name}.", dir=target.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, target)
    except Exception:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
        raise


def put(target: Path, text: str | None) -> None:
    """Have ``target`` hold ``text``, or be gone for None. The caller holds the lock of the directory."""
    if text is None:
        target.unlink(missing_ok=True)
    else:
        write(target, text)


def keep_value(target: Path, name: str, value: str | None, *, is_compact: bool) -> None:
    """Keep ``value`` alone in ``target``, as the setting ``name``, or take the file away for None.

    A lock that stays taken raises `filelock.Timeout`, which is an ``OSError``.
    """
    if value is None:
        try:
            target.lstat()
        except FileNotFoundError:
            return
    text = None if value is None else json.dumps({"schema": 1, name: value}, separators=(",", ":") if is_compact else None)
    lock = target.parent / ".lock"
    change = {"kind": "single", "place": save_settings.place(target, lock), "name": name, "value": value,
              "is_compact": is_compact}
    if save_settings.made(change, text, lambda: put(target, text)):
        return
    with FileLock(lock, timeout=_LOCK_SECONDS):
        put(target, text)

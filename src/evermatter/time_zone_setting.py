"""The owner's time zone, kept in its own small owner-scoped file in the vault state directory.

The agenda reads "today" in this zone. It is a place on the clock and not a prominence level, so it does not
ride `prominence_preferences`: one more key there would change that file's pinned shape for every reader.
The file is scoped to the caller's verified identity, as that preference is, so every client of the owner
shares one value. A reader that finds no usable value falls back to the UTC date and says so.
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
import tempfile
from pathlib import Path
from typing import NamedTuple

from . import state_paths
from .cli_ops import OpError
from .collection_store import import_time
from .governance import principal as principal_module

_DIRECTORY = "time-zone"
_MAX_BYTES = 1024
SETTING = "time_zone"


class Zone(NamedTuple):
    """The zone to read days in: ``name`` is None when the UTC date stands in, and ``why`` then says why."""

    name: str | None
    why: str | None


def validate(value: object) -> str:
    """The zone name as given, or the refusal that names what to change."""
    if import_time.zone(value) is None:
        raise OpError(
            "INVALID_SETTINGS_ARGUMENTS",
            "time_zone is a zone name from the IANA time zone database, such as Europe/Tallinn.",
        )
    return str(value)


def _path(vault_root: Path, *, create: bool = False) -> Path:
    current = principal_module.effective_principal()
    audience = str(current.audience_id or "").strip()
    if not current.resolved or not audience or audience.startswith("\x00"):
        raise OpError("PREFERENCE_IDENTITY_REQUIRED", "a verified principal is required")
    root = state_paths.ensure_vault_state_dir(vault_root) if create else state_paths.vault_state_dir(vault_root)
    directory = root / _DIRECTORY
    if os.path.lexists(directory) and (directory.is_symlink() or not directory.is_dir()):
        raise OpError("PREFERENCE_STATE_UNAVAILABLE", "time zone state is unavailable")
    if create:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(directory, stat.S_IRWXU)
    return directory / f"{hashlib.sha256(audience.encode('utf-8')).hexdigest()}.json"


def current(vault_root: Path) -> Zone:
    """The owner's zone, or the UTC fallback with its reason; never raises."""
    try:
        path = _path(Path(vault_root))
        if not os.path.lexists(path):
            return Zone(None, "no time zone is set")
        if path.is_symlink() or not path.is_file():
            return Zone(None, "the time zone setting could not be read")
        raw = path.read_bytes()[: _MAX_BYTES + 1]
        record = json.loads(raw) if len(raw) <= _MAX_BYTES else None
        name = record.get(SETTING) if isinstance(record, dict) and set(record) == {"schema", SETTING} else None
        if name is not None and import_time.zone(name) is not None:
            return Zone(name, None)
    except (OSError, ValueError, OpError):
        pass
    return Zone(None, "the time zone setting could not be read")


def set_zone(vault_root: Path, value: object) -> str:
    """Save the zone for the caller's identity, after checking it; returns the saved name."""
    name = validate(value)
    path = _path(Path(vault_root), create=True)
    payload = json.dumps({"schema": 1, SETTING: name}, separators=(",", ":"))
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    except Exception:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
        raise
    return name


def reset(vault_root: Path) -> None:
    """Remove the caller's saved zone, so readers use the UTC date again."""
    try:
        _path(Path(vault_root)).unlink(missing_ok=True)
    except OSError as error:
        raise OpError("PREFERENCE_STATE_UNAVAILABLE", "time zone state is unavailable") from error

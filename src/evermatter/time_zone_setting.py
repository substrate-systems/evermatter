"""The owner's time zone, kept in its own small owner-scoped file in the vault state directory.

The agenda reads "today" in this zone. It is a place on the clock and not a prominence level, so it does not
ride `prominence_preferences`: one more key there would change that file's pinned shape for every reader.
The file is scoped to the caller's verified identity, as that preference is, so every client of the owner
shares one value. A reader that finds no usable value falls back to the UTC date and says so.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import NamedTuple

from . import owner_state_files
from .cli_ops import OpError
from .collection_store import import_time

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
            "time_zone is a zone name from the IANA time zone database, such as Europe/Athens.",
        )
    return str(value)


def _path(vault_root: Path, *, create: bool = False) -> Path:
    return owner_state_files.path(
        vault_root, _DIRECTORY, owner_state_files.identity(), unavailable="time zone state is unavailable",
        create=create,
    )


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
    _keep(_path(Path(vault_root), create=True), name)
    return name


def reset(vault_root: Path) -> None:
    """Remove the caller's saved zone, so readers use the UTC date again."""
    _keep(_path(Path(vault_root)), None)


def _keep(path: Path, name: str | None) -> None:
    try:
        owner_state_files.keep_value(path, SETTING, name, is_compact=True)
    except OSError as error:
        raise OpError("PREFERENCE_STATE_UNAVAILABLE", "time zone state is unavailable") from error

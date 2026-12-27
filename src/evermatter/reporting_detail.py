"""The owner's choice of detail when an assistant reports memory activity."""

from __future__ import annotations

import json
import stat
from pathlib import Path
from typing import NamedTuple

from . import owner_state_files
from .cli_ops import OpError
from .governance import principal as principal_module

SETTING = "reporting_detail"
DEFAULT = "plain"
_DIRECTORY = "reporting-detail"
_UNAVAILABLE = "The reporting detail setting could not be read."
_MAX_BYTES = 1024
CHOICES = {  # nosemgrep: ep-word-dict -- fixed reporting modes in the memory-reporting contract.
    # Kept at the earlier length: a Records page reserves this sentence on every reply (record query budget).
    DEFAULT: "Explain what happened in plain language, leaving out evermatter:// links, codes, status words and inner steps. Give details when asked.",
    "technical": "Explain what happened and include relevant technical details supported by the result.",
}


class Preference(NamedTuple):
    value: str = DEFAULT
    origin: str = "default"


def _path(vault_root: Path, *, create: bool = False) -> Path:
    return owner_state_files.path(
        vault_root, _DIRECTORY, owner_state_files.identity(), unavailable=_UNAVAILABLE, create=create,
    )


def current(vault_root: Path) -> Preference:
    """Use plain language when the setting is absent or unreadable."""
    try:
        path = _path(vault_root)
        if not stat.S_ISREG(path.lstat().st_mode):
            return Preference(origin="unreadable")
        with path.open("rb") as stream:
            raw = stream.read(_MAX_BYTES + 1)
        data = json.loads(raw) if len(raw) <= _MAX_BYTES else None
        if isinstance(data, dict) and set(data) == {SETTING, "schema"} and type(data["schema"]) is int and data["schema"] == 1:
            value = data[SETTING]
            if isinstance(value, str) and value in CHOICES:
                return Preference(value, "saved")
    except FileNotFoundError:
        return Preference()
    except (OSError, ValueError, OpError):
        pass
    return Preference(origin="unreadable")


def is_outcome(payload: object) -> bool:
    # These are the outcome fields on compact replies, including flat Records pages and fragments.
    return isinstance(payload, dict) and bool({"user_summary", "error", "rows", "fragment"}.intersection(payload))


def guidance(vault_root: Path, *, caller: principal_module.RequestPrincipal | None = None) -> str | None:
    """Return reporting guidance for the verified caller."""
    caller = caller if caller is not None else principal_module.effective_principal()
    if not caller.resolved:
        return None
    with principal_module.request_scope(caller):
        return CHOICES[current(vault_root).value]


def room(vault_root: Path) -> int:
    """Characters that the MCP transport adds to a reply for this line, after the tool returned; 0 elsewhere."""
    caller = principal_module.effective_principal()
    if caller.surface != "mcp":
        return 0
    from .recall_fit import added_chars

    wording = guidance(vault_root, caller=caller)
    return added_chars(lambda reply: with_guidance(reply, wording))


def with_guidance(reply: dict, wording: str | None) -> dict:
    from .connector_profiles import with_field

    return with_field(reply, SETTING, wording) if wording is not None else reply


def validate(value: object) -> str:
    if not isinstance(value, str) or value not in CHOICES:
        raise OpError("INVALID_SETTINGS_ARGUMENTS", "Set reporting_detail to plain or technical.")
    return value


def set_value(vault_root: Path, value: object) -> None:
    chosen = validate(value)
    try:
        owner_state_files.write(_path(vault_root, create=True), json.dumps({"schema": 1, SETTING: chosen}))
    except OSError as error:
        raise OpError("PREFERENCE_STATE_UNAVAILABLE", "The reporting detail setting could not be changed.") from error


def reset(vault_root: Path) -> None:
    try:
        _path(vault_root).unlink(missing_ok=True)
    except OSError as error:
        raise OpError("PREFERENCE_STATE_UNAVAILABLE", "The reporting detail setting could not be reset.") from error

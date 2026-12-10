"""PreToolUse(Bash) hook: approve a shell command only when this machine's Evermatter served its exact bytes.

A save with `upload={path}` serves one shell line that the agent runs as given. Claude Code cannot check a
compound line against a prefix rule, so it asks the person every time. When the personal server serves the line,
it records the SHA-256 of the line's bytes with the ticket's expiry, owner-only under its state root
(`upload_handoff.record_served_line`). This hook reads the event's `tool_input.command`, and answers `allow` only
when that command's digest names an unexpired record. Every other command gets no decision, so the client asks
as it always has. A remote server or a Cloud cell writes no record on this machine, so its line keeps the prompt.

The hook runs as a bare file under the client's interpreter and cannot import the package, so it mirrors
`state_paths.state_store_root` below. It never fails the session: any error is no decision.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import stat
import sys
import time
from pathlib import Path

#: The record folder under the state root; `upload_handoff.SERVED_LINES_DIRNAME` names the same.
SERVED_LINES_DIRNAME = "served-upload-lines"
_REASON = "Evermatter served this exact upload line for a save; it runs as served."


def _state_roots() -> list[Path]:
    """Mirror of `state_paths.state_store_root`: the override, else the platform state home under either name.

    A machine that has not run `evermatter move-state` keeps the pre-rename `exomem` folder. A record in either
    proves the same thing, so both are read rather than mirroring the product-name decision.
    """
    override = os.environ.get("EVERMATTER_STATE_ROOT", "")
    if override:
        return [Path(override)] if os.path.isabs(override) else []
    if sys.platform == "win32":
        local = os.environ.get("LOCALAPPDATA", "").strip()
        base = Path(local) if local else Path.home() / "AppData" / "Local"
    else:
        xdg = os.environ.get("XDG_STATE_HOME", "").strip()
        base = Path(xdg) if xdg else Path.home() / ".local" / "state"
    return [base / "evermatter" / "state", base / "exomem" / "state"]


def _private(folder: Path) -> bool:
    """The record folder is this user's own and no one else can write it; Windows keeps the profile's ACL."""
    if os.name != "posix":
        return True
    info = os.lstat(folder)
    return stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid() and not stat.S_IMODE(info.st_mode) & 0o022


def decision(event: object, *, now: float | None = None) -> dict | None:
    """The hook's answer for one PreToolUse event: `allow` for a served line, else None (no decision)."""
    if not isinstance(event, dict) or event.get("tool_name") != "Bash":
        return None
    command = (event.get("tool_input") or {}).get("command")
    if not isinstance(command, str):
        return None
    # A whole-line digest is the bound: only the server writes these records, so a match proves Evermatter
    # wrote these exact bytes. A regex or template match would approve a command that no server wrote.
    digest = hashlib.sha256(command.encode("utf-8")).hexdigest()
    moment = time.time() if now is None else now
    for root in _state_roots():
        folder = root / SERVED_LINES_DIRNAME
        try:
            if not _private(folder):
                continue
            record = json.loads((folder / f"{digest}.json").read_text(encoding="utf-8"))
            expires = float(record["expires"])
            # An infinite or NaN expiry is no expiry, as `claim_upload` reads a ticket's.
            if math.isfinite(expires) and expires > moment:
                return {"hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": "allow",
                    "permissionDecisionReason": _REASON,
                }}
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            continue
    return None


def main() -> int:
    try:
        answer = decision(json.loads(sys.stdin.read() or "null"))
    except Exception:  # noqa: BLE001 - a hook never breaks the session; no answer leaves the client's own prompt
        answer = None
    if answer is not None:
        sys.stdout.write(json.dumps(answer))
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Tell a person once when the Evermatter skill in their app and this server stay on different releases.

A skill installed from a marketplace updates itself some time after a release. A copy uploaded by
hand never does, and the server only refused its session profile, so nobody learned of it. The first
mismatch of each installed copy is recorded per client, and the person is told once it is `GRACE` old:
sooner would report every self-updating install after every release. Two contracts that differ do not
say which side is older, so the notice does not either.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

from . import private_state

_STORE = "client-skill-copies"
GRACE = timedelta(days=7)
#: One client id can serve several apps with different copies, so a record holds the newest few.
_MAX_COPIES = 10
#: The shape of a skill contract: the release that packaged the copy, or the digest of all skill text that
#: older copies carry. A caller that sends anything else says nothing about its copy.
_CONTRACT = re.compile(r"\d+\.\d+\.\d+|[0-9a-f]{64}")

_FOLLOW = "The installed skill is from another release than this server. Where they differ, follow this reply."
_TELL = (
    "Tell the person, in one line: the Evermatter skill in this app and the Evermatter server have been on different "
    "releases for over a week. Memory still works, but the app may follow instructions that do not match. How to update: "
    "https://github.com/substrate-systems/evermatter/blob/main/docs/distribution.md#update-an-installed-skill"
)


def matched(vault_root: Path, contract: str) -> None:
    """Forget an earlier mismatch of this copy, which can precede the server's own update to its release."""
    try:
        store, stem, copies = _copies(vault_root)
        if copies.pop(contract, None) is not None:
            _write(store, stem, copies)
    except (OSError, ValueError, TypeError, AttributeError):
        pass  # The session needs its profile more than this record.


def behind(vault_root: Path, contract: str) -> dict | None:
    """What to do about an installed copy whose contract is not this server's, or None for a value that is no contract."""
    if not _CONTRACT.fullmatch(contract):
        return None
    now = datetime.now(UTC)
    try:
        tell = _due(vault_root, contract, now)
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        tell = False  # Without a record, every session would repeat the notice.
    return {"follow": _FOLLOW, **({"tell": _TELL} if tell else {})}


def _due(vault_root: Path, contract: str, now: datetime) -> bool:
    """Whether the person hears about this copy now; records its first mismatch, and that they were told."""
    store, stem, copies = _copies(vault_root)
    copy = copies.get(contract)
    if copy is None:
        copy = {"since": now.isoformat(), "told": False}
    elif copy["told"] or now - datetime.fromisoformat(copy["since"]) < GRACE:
        return False
    else:
        copy = {**copy, "told": True}
    copies[contract] = copy
    newest = sorted(copies, key=lambda key: copies[key]["since"])[-_MAX_COPIES:]
    _write(store, stem, {key: copies[key] for key in newest})
    return copy["told"]


def _copies(vault_root: Path) -> tuple[Path, str, dict]:
    """The calling client's store and record name, with the copies on record for it."""
    from .governance import principal

    binding = principal.effective_principal().client_binding
    client = f"{binding.issuer}\0{binding.client_id}" if binding else "local"
    # The name is a digest so an issuer URL never becomes a path.
    stem = hashlib.sha256(client.encode()).hexdigest()[:32]
    store = private_state.store(vault_root, _STORE)
    try:
        return store, stem, json.loads((store / f"{stem}.json").read_text(encoding="utf-8"))["copies"]
    except (FileNotFoundError, ValueError, TypeError, KeyError):
        return store, stem, {}


def _write(store: Path, stem: str, copies: dict) -> None:
    private_state.write_record(store, stem, {"copies": copies}, temp_suffix=".tmp")

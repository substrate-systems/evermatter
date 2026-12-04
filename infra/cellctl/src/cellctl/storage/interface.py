"""The volume provider's record of one volume (D7).

The object-store Protocols live in `keycustodian.storage.interface`: the key custodian package
defines them, and cellctl imports them. The real volume listing lives in hetzner.py and its test
fake in fake_hetzner.py.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class VolumeInfo:
    volume_id: str
    server_id: str
    labels: dict[str, str]

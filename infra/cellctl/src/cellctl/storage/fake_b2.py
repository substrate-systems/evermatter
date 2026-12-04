"""An in-memory fake of B2 object-version bookkeeping for tests.

It holds object versions only. Application keys belong to the key
custodian's fake (`keycustodian.storage.fake_b2_keys`); cellctl never creates one.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import datetime

from keycustodian.storage.interface import ObjectVersion


class FakeB2:
    def __init__(self) -> None:
        # object key -> [(version_id, size, action, uploaded_at), ...]
        self._objects: dict[str, list[tuple[str, int | None, str | None, datetime | None]]] = {}
        self.listed: list[str] = []
        # A listing that fails as the real client does on a bad or missing later page: it raises after
        # the versions that the earlier pages held.
        self.fail_listing_with: Exception | None = None

    # -- test setup helper, not part of the real ObjectStorage surface --

    def seed_object(
        self, key: str, *, version_id: str | None = None, size: int | None = None, action: str | None = None,
        uploaded_at: datetime | None = None,
    ) -> str:
        version_id = version_id or uuid.uuid4().hex
        self._objects.setdefault(key, []).append((version_id, size, action, uploaded_at))
        return version_id

    # -- ObjectStorage --

    def list_object_versions(self, prefix: str) -> list[ObjectVersion]:
        return list(self.iter_object_versions(prefix))

    def iter_object_versions(self, prefix: str) -> Iterator[ObjectVersion]:
        self.listed.append(prefix)
        for object_key, versions in list(self._objects.items()):
            if object_key.startswith(prefix):
                for version_id, size, action, uploaded_at in versions:
                    yield ObjectVersion(key=object_key, version_id=version_id, size=size, action=action,
                                        uploaded_at=uploaded_at)
        if self.fail_listing_with is not None:
            raise self.fail_listing_with

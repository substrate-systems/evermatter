"""The names that the key custodian and cellctl must agree on: a cell's ID, its namespace and the
Secret that holds its object-store key.

They are defined here once, and cellctl imports them. The chart's admission policies pin the same
strings (`exomem.cellNamespacePattern`, `exomem-key-custodian-scope`), and the chart tests keep the
two in step. This module imports only the standard library, so a tool that reads cellctl's manifests
from a checkout needs no installed dependency for it.
"""

from __future__ import annotations

import re

# D4: the shape of a cell ID, checked before one can reach a name, a URL, an
# object-storage prefix or a shell string. Migration 0056 also enforces this
# with a CHECK; cellctl does not rely on it (SR-M3). Always used with
# fullmatch: `$` also matches just before a trailing newline.
CELL_ID_RE = re.compile(r"[a-z2-7]{16}")

# rename-stored-identifiers-to-evermatter D7: the closed pair of cell namespace
# names. Both prefixes are nine characters, so the chart's substring(9) reads
# the cell id from either one.
LEGACY_NAMESPACE_PREFIX = "exo-cell-"
NEW_NAMESPACE_PREFIX = "evm-cell-"
# The one pattern of a cell namespace: either prefix and a base32 cell id. The key custodian and
# the cellctl admission policy read the same shape.
CELL_NAMESPACE_RE = re.compile(
    rf"(?:{re.escape(LEGACY_NAMESPACE_PREFIX)}|{re.escape(NEW_NAMESPACE_PREFIX)}){CELL_ID_RE.pattern}"
)
# contain-cloud-controller-compromise D9: the key custodian writes this Secret in a new
# cell's namespace, and the backup and restore Jobs read it. cellctl never writes it.
OBJECT_STORE_KEY_SECRET = "cell-object-store-key"
OBJECT_STORE_KEY_ID_FIELD = "keyId"
OBJECT_STORE_KEY_SECRET_FIELD = "applicationKey"


def namespace_name(cell_id: str, *, new: bool = False) -> str:
    return f"{NEW_NAMESPACE_PREFIX if new else LEGACY_NAMESPACE_PREFIX}{cell_id}"


def namespace_names(cell_id: str) -> tuple[str, str]:
    """The cell's legacy and new namespace names, in that order."""

    return (namespace_name(cell_id), namespace_name(cell_id, new=True))


def cell_id_from_namespace(namespace: str | None) -> str | None:
    """The cell id of a cell namespace of either name, or None for any other namespace."""
    if namespace and CELL_NAMESPACE_RE.fullmatch(namespace):
        return namespace[len(LEGACY_NAMESPACE_PREFIX):]
    return None

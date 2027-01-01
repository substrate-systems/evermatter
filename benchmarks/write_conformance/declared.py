"""Everything that the comparison does not hold equal, each with its reason. The values of the store itself are listed
in `evermatter.stored_rows`, which the audit of the core's real saves reads too; no other list exists.

Three entries exist: a file that is not read at all, a file whose content is compared in place of its bytes, and a field
that is read, compared and, when it differs, counted under its entry instead of being reported. The report names the
entries that no difference needed, so the list can only shrink. Nothing that a save means belongs here: a field qualifies when the product draws it from a source that
`sources` cannot hold still, or when a process other than the save writes it.
"""

from __future__ import annotations

from collections.abc import Mapping
from fnmatch import fnmatchcase

from evermatter.reply_volatile import DOOR_OWNED_SINKS
from evermatter.stored_rows import DECLARED, Declared, Field

# Files that are not a save's product. A pattern is matched against `<place>:<path>`.
NOT_READ: dict[str, str] = {
    **DOOR_OWNED_SINKS,
    "lease:coordinator.sqlite": "this harness's own lease coordinator, which a renewal timer writes",
    "*.lock": "a lock file: its bytes name the process that holds it",
    "lease:reserved-identity-generations/*.changes": (
        "a hint that the next inventory walk trims when it ends; a lost record costs that walk time and nothing else"
    ),
    "lease:mutation-locks/*.holder.json": "names the process that holds the lock at this moment, for a waiting one to read",
    "lease:mutation-locks/.*.holder.json.*.tmp": "the same file, in the moment before it gets its name",
    "lease:metrics-snapshot.json": "the process's own counters, which a timer writes",
    "lease:writer-grant-*": "the lease's own proof of custody, renewed by a timer",
    "vault:*_Collections/collections.sqlite": "the published copy of the store, which its own timer writes after the save",
    "vault:*_Collections/mode.json": "describes that published copy",
    "state:save-audit/release.json": (
        "the audit's own note of the moment since which this release makes saves; the core's first save writes it once"
    ),
}

# Files whose bytes may differ while all that they hold is equal, so that what they hold is compared (`image.packed`).
OPENED: dict[str, str] = {
    "vault:*_Packs/exports/*.zip": (
        "Python compresses the files of an exported pack with zlib and the save core with miniz_oxide, whose streams differ. "
        "The names, their order, the dates, the flags and the bytes of each file in the zip are held equal. Nothing binds the "
        "bytes of the zip: a preview and an install read the files alone (`native/test_pack_export.py`)"),
}

# Values that differ between two correct saves of the same request: the store's own, and those in the files beside it.
ROLE_PAGES = ("state:.artifact-role-state.sqlite", "rows", "pages|*")
NORMALISED: dict[Field, Declared] = {
    **DECLARED,
    Field(*ROLE_PAGES, "payload.generation.1"): Declared("the filesystem assigns each copy its own inode", True),
    Field(*ROLE_PAGES, "payload.generation.4"): Declared("the kernel stamps the change time of each copy", True),
    Field("state:.context-catalogue.sqlite", "catalogue_meta", "freshness_key", "value"): Declared(
        "contains store_meta.revision_token", True),
    Field("state:.working-set.sqlite", "index_meta", "freshness_key", "value"): Declared(
        "contains store_meta.revision_token", True),
    Field("state:.context-catalogue.sqlite", "entries", "*/_collection.md", "source_signature.mtime_ns"): Declared(
        "the kernel stamps the page of a collection when the view writer makes it; the hash of the manifest and the size of "
        "the page beside it are held equal", True),
    Field("state:.context-catalogue.sqlite", "entries", "*/_collection.md", "entry_digest"): Declared(
        "a hash of the entry with that time in it; every other field of the entry is held equal", True),
    Field("state:.deferred-index.sqlite", "vocabulary_review_meta", "*", "source_ino"): Declared(
        "the file's inode number, which a file that was replaced twice can have again", False),
    Field("state:.deferred-index.sqlite", "vocabulary_review_meta", "*", "source_ctime_ns"): Declared(
        "the kernel stamps a file's change time; source_mtime_ns beside it is held equal", True),
    Field("state:.working-set-heat.sqlite", "attributed", "*", "ctime_ns"): Declared(
        "the kernel stamps a file's change time; mtime_ns beside it is held equal", True),
    Field("log:*.jsonl", "line", "*", "*ms"): Declared("elapsed time", True),
    Field("lease", "file", "commit-generations/*", "bytes"): Declared(
        "counts the turns at the vault's boundary, and the projector takes a turn again after it found the boundary busy; "
        "a reader asks only whether it moved", True),
    Field("lease", "file", "reserved-identity-generations/*", "bytes"): Declared(
        "a random token that each turn at the names of the vault's private files draws anew. How many turns the view writer "
        "takes for a save depends on time, also between two twins of Python, and a save of the core leaves a held page to "
        "that writer; a reader asks only whether the token moved, and the file is named by the vault", True),
}

_OUTCOME = ("lease:idempotency-*.sqlite", "mutations", "*")
_RECEIPT = ("state", "file", ".graph-commit-receipts/*")

# What the save core does otherwise by design, in a save that it answers itself. No other candidate may use these.
SERVED: dict[Field, Declared] = {
    Field(*_OUTCOME, "result.derived_sync*"): Declared(
        "the core's commit holds the page's derived rows, which Python's recap still owes when it answers", False),
    Field(*_OUTCOME, "result._derived_diagnostics.*"): Declared("the same report, component by component", False),
    Field("state:.working-set.sqlite", "meta", "semantic_language_*", "value"): Declared(
        "the version of the registry that the index has read. Python looks for related pages in a save of a row, and so opens "
        "the index, which reads a changed registry. A save of the core leaves that look out, and the next call that opens "
        "the index reads the registry", False),
    Field("state", "file", ".due-state.json", "bytes.emission.writes"): Declared(
        "the list's copy of the count of saves, from when the list was last written. A save of the core asks whose page it is "
        "while the store thread offers the page, so the list can be written before the count goes up. The count itself is in "
        "a file of its own, which is compared", False),
    Field("state", "file", ".due-state-covered.json", "bytes.audit"): Declared(
        "the last audit row whose pages the due list has read. After a commit of another process the list reads every page of "
        "it, and so states its last row. Python offers no page to the list in a save that cannot bring anything due, and "
        "states these rows with its next page. The list itself is compared", False, ahead=True),
    Field(*_RECEIPT, "bytes.terminal_projection_sha256"): Declared("a hash of the stored outcome, which is compared by field", True),
    Field(*_RECEIPT, "bytes.terminal_projection.result_sha256"): Declared("the same", True),
    Field(*_RECEIPT, "bytes.receipt_hmac_sha256"): Declared("signs those hashes", True),
}
# What the core leaves in a step that Python made: of its earlier commits, and of the save that it handed back.
BESIDE_THE_CORE: dict[Field, Declared] = {
    Field("store", "projection_state", "*", "install_json.token"): Declared(
        "a random id of the view writer's turn; two passes of the store thread can be the one that writes a view, in "
        "Python as after a save of the core, and `sources` derives an id from the functions that ask for it", True),
    Field(*_OUTCOME, "core_token"): Declared(
        "names the core's commit in the save's claim, or the commit that Python makes for a save that the core handed "
        "back; a save that the core was never asked for has none", False),
    Field(*_OUTCOME, "core_parts*"): Declared("names the core's commit of each file of a call of several, as `core_token`", False),
    Field("log:activations.jsonl", "line", "*", "*.views_*"): Declared(
        "how many release decisions the call found in this process's cache, which a commit of another process empties", False),
}


def entries(candidate: str, *, python_made: bool = False) -> Mapping[Field, Declared]:
    """What the comparison with ``candidate`` holds for declared. A save that the core handed back is held to more: Python
    makes it in both twins, so only `BESIDE_THE_CORE` may show in it."""
    if candidate != "served":
        return NORMALISED
    return {**NORMALISED, **BESIDE_THE_CORE, **({} if python_made else SERVED)}


def is_opened(name: str) -> bool:
    """Whether the comparison takes what the file ``name`` holds in place of its bytes."""
    return any(fnmatchcase(name, pattern) for pattern in OPENED)


def not_read(name: str) -> str | None:
    """The reason that the file ``name`` is not read, or None when it is."""
    return next((reason for pattern, reason in NOT_READ.items() if fnmatchcase(name, pattern)), None)

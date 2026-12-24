"""Which stores keep a person's own words, as the module that owns each store says it.

The search for a statement compares every file, but shows text only from a store declared here. A
new store that nobody declared is thus named without its text, so a key or a sign-in in it stays
unseen. The owner also names the fields beside the words that are no words: tokens and keys.
"""

from __future__ import annotations

import importlib
from collections.abc import Callable
from dataclasses import dataclass
from fnmatch import fnmatchcase
from functools import lru_cache
from pathlib import Path


@dataclass(frozen=True, slots=True)
class StoredWords:
    #: The store's id in the reserved-path registry, for a store that has one.
    family: str = ""
    #: Else the role of its folder, one of the roles below, and its files there.
    folder: str = ""
    files: tuple[str, ...] = ()
    #: What a person is told the store is; empty keeps the name that its folder or family gives.
    kind: str = ""
    #: Columns and fields that hold a key or a token. In a table of names and values, such a name hides its row.
    secrets: tuple[str, ...] = ()
    #: The field that names the page whose text an entry holds. The text of a page in a closed folder stays closed.
    page: str = ""
    #: The field that names the memory an entry belongs to, and whether such a value means the memory at a path.
    memory: str = ""
    is_memory: Callable[[str, Path], bool] | None = None


#: The folders that are not one memory's own.
SHARED, LEASES, LOGS, HELPERS, JOURNALS = "shared", "leases", "logs", "helpers", "journals"

_OWNERS = (
    "compiled_history", "source_corrections", "source_imports", "generated_fragment_store", "write_intake",
    "media_jobs", "review_state", "writer_lease", "logging_config", "install_hook", "collection_store.schema",
    "collection_store.conversion", "collection_store.replica", "vault_store.relationships",
)


@lru_cache(maxsize=1)
def _declared() -> tuple[StoredWords, ...]:
    return tuple(importlib.import_module(f".{owner}", __package__).STORED_WORDS for owner in _OWNERS)


def declaration(family: str | None, folder: str, rel: str) -> StoredWords | None:
    """What the owner says of the file `rel` of a searched folder, or None when nobody vouches for its text."""
    for words in _declared():
        if words.family == family if words.family else words.folder == folder and any(
            fnmatchcase(rel, pattern) for pattern in words.files
        ):
            return words
    return None

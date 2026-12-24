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
class Home:
    """How an entry of a store leads to the page or collection that its text belongs to.

    Each way gives memory references, which are followed to where that page stands now, or paths. A store
    without any says that nothing leads to a page: its text is not shown while a folder is closed.
    """

    #: Fields of a document or columns of a row, with a dot before a field inside another one.
    fields: tuple[str, ...] = ()
    #: Columns whose value the database itself turns into references or paths, each with the query that does it.
    lookups: tuple[tuple[str, str], ...] = ()
    #: What the path of the file says.
    named: Callable[[str], tuple[str, ...]] | None = None
    #: Also every value that is as a whole a reference or a path, for a document that can be put together from many pages.
    every: bool = False


@dataclass(frozen=True, slots=True, kw_only=True)
class StoredWords:
    #: Every owner has to say it, so that no new store shows the text of a closed folder.
    home: Home
    #: The store's id in the reserved-path registry, for a store that has one.
    family: str = ""
    #: Else the role of its folder, one of the roles below, and its files there.
    folder: str = ""
    files: tuple[str, ...] = ()
    #: What a person is told the store is; empty keeps the name that its folder or family gives.
    kind: str = ""
    #: Columns and fields that hold a key or a token, in this store and wherever else a copy of it lies. In a table of
    #: names and values, such a name hides its row.
    secrets: tuple[str, ...] = ()
    #: A database whose rows the record store's own modules decode.
    records: bool = False
    #: The field that names the memory an entry belongs to, and whether such a value means the memory at a path.
    memory: str = ""
    is_memory: Callable[[str, Path], bool] | None = None


#: The folder of a memory, then those that are not one memory's own.
MEMORY, SHARED, LEASES, LOGS, HELPERS, JOURNALS = "memory", "shared", "leases", "logs", "helpers", "journals"

_OWNERS = (
    "compiled_history", "source_corrections", "source_imports", "generated_fragment_store", "write_intake",
    "media_jobs", "review_state", "writer_lease", "logging_config", "install_hook", "collection_store.schema",
    "collection_store.conversion", "collection_store.replica", "vault_store.relationships", "relation_review",
)


@lru_cache(maxsize=1)
def _declared() -> tuple[StoredWords, ...]:
    return tuple(importlib.import_module(f".{owner}", __package__).STORED_WORDS for owner in _OWNERS)


@lru_cache(maxsize=1)
def secret_names() -> frozenset[str]:
    """The fields that any owner declares as secret. A copy or an export of a store keeps their names."""
    return frozenset(name for words in _declared() for name in words.secrets)


def declaration(family: str | None, folder: str, rel: str) -> StoredWords | None:
    """What the owner says of the file `rel` of a searched folder, or None when nobody vouches for its text."""
    for words in _declared():
        if words.family == family if words.family else words.folder == folder and any(
            fnmatchcase(rel, pattern) for pattern in words.files
        ):
            return words
    return None

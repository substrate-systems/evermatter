"""Which collections still keep their rows as files. A removal leaves those, and what the log says about them."""

from __future__ import annotations

from pathlib import Path
from typing import NamedTuple

from .. import structured_collections
from ..collection_store import ownership
from ..collection_store.preview import bound_writer, production_bound


class Collections(NamedTuple):
    as_files: list[structured_collections.CollectionManifest]
    #: The path of each description that cannot be read, so that nobody knows how its rows are kept.
    unreadable: list[str]
    #: The descriptions of all collections, those in the record store included.
    everything: tuple[structured_collections.CollectionManifest, ...]


def find(root: Path) -> Collections:
    writer = bound_writer(root)
    proof = ownership.current(root, conn=None if writer is None else writer.connection,
                              private=writer is not None and not production_bound(root))
    unreadable: list[structured_collections.UnreadableManifest] = []
    as_files = structured_collections.discover_file_manifests(root, proof, lambda _path: True, unreadable)
    everything, others = structured_collections.discover_collections_with_errors(root, reject_duplicates=False)
    return Collections(as_files, sorted({manifest.path for manifest in (*unreadable, *others)}), everything)

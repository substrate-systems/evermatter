"""Draw proposals to file a captured page of a store under another kind."""

from __future__ import annotations

import random
import string
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from typing import Any

from evermatter import source_taxonomy
from evermatter.find_corpus import NAVIGATION_BASENAMES
from evermatter.stored_rows import reader

_UNKNOWN_LETTERS = 16


def _captured(store: Path) -> list[tuple[str, str]]:
    """Each page below a folder of captured pages, with the kind that it records, or the one that Python takes for a page without any."""
    with closing(reader(store)) as conn:
        rows = conn.execute(
            "SELECT path, CASE WHEN json_valid(frontmatter_json) THEN json_extract(frontmatter_json, '$.source_type') END "
            "FROM store_pages WHERE '/' || path LIKE ? ORDER BY path", (f"%/{source_taxonomy.SOURCES_ROOT}/%",)).fetchall()
    return [
        (path, kind if isinstance(kind, str) and kind else source_taxonomy.UNCLASSIFIED_KIND) for path, kind in rows
        if path.endswith(".md") and path.rpartition("/")[2] not in NAVIGATION_BASENAMES
    ]


def _unknown(chance: random.Random, taxonomy: source_taxonomy.SourceTaxonomy) -> str:
    """A kind that the registry does not know, and that is not nearly one that it knows."""
    while True:
        kind = "".join(chance.choices(string.ascii_lowercase, k=_UNKNOWN_LETTERS))
        try:
            if taxonomy.resolve_kind(kind).definition is None:
                return kind
        except source_taxonomy.TaxonomyError:
            continue


def _kinds(chance: random.Random, taxonomy: source_taxonomy.SourceTaxonomy, own: str) -> list[str]:
    """Every kind of the registry, the page's `own` in the page's spelling, and one that does not exist."""
    kinds = {key: key for key in sorted(taxonomy.kinds)}
    try:
        kinds[taxonomy.resolve_kind(own).key] = own
    except source_taxonomy.TaxonomyError:
        kinds[own] = own
    return [*kinds.values(), _unknown(chance, taxonomy)]


def draw(chance: random.Random, vault: Path, store: Path) -> Iterator[dict[str, Any]]:
    """Proposals in rounds: each round names each page once, and no page meets a kind twice."""
    taxonomy = source_taxonomy.load_taxonomy(vault)
    left = []
    for path, own in _captured(store):
        kinds = _kinds(chance, taxonomy, own)
        chance.shuffle(kinds)
        left.append((path, kinds))
    while left:
        chance.shuffle(left)
        for path, kinds in left:
            yield {"path": path, "source_kind": kinds.pop()}
        left = [entry for entry in left if entry[1]]

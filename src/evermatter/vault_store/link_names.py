"""The pages that a few links can name, read by key from the store's own rows.

A resolver over every page keeps the vault's path, title and stem maps in memory, and each commit makes
it build again. A reader that resolves the links of a few pages needs only the pages that share a name
with one of those links. This module reads those pages and gives them to the one resolver
(`vault.WikilinkResolver`), so the links resolve by the same rule, and to the same pages, as over the
maps of the whole vault.
"""

from __future__ import annotations

import functools
import json
import os
from collections.abc import Callable, Iterable
from pathlib import Path

from .. import (
    find_corpus,
    held_fs,
    lexstore,
    obsidian_links,
    prior_claims,
    recall_policy,
    request_budget,
    vault,
)
from ..governance import trusted_views
from ..kbdir import managed_join
from . import derivation, ownership, read, rederive


def resolver_for(
    vault_root: Path, targets: Iterable[str], expired: Callable[[], bool] = lambda: False,
) -> vault.WikilinkResolver | None:
    """A resolver that answers for the link texts in ``targets`` as one over every page does.

    It holds each page that a step of the resolution could match for one of them: by path, file name,
    title, a path that the page left, or Obsidian's rule. A page whose rows trail its stored bytes
    counts with the title that those bytes give. It says nothing about any other link.

    Its pages are the vault's, not a reader's: each lookup in it takes the reader's view.

    A title follows the catalogue. So a folder that is opened again answers by title once its rows exist, a file
    that is no UTF-8 text counts for nothing, and a file that waits to become the store's page counts by its title.

    `expired` is asked between the steps and at each file that the store does not own. Once it is true the answer
    is None, because a resolver without some of the pages could name a wrong one.

    Raises ``VAULT_STORE_DERIVED_BEHIND`` while an older build's rows are not all derived, or while more
    pages wait for their rows than one check reads.
    """
    root = Path(vault_root)
    with read.snapshot(root) as view:
        conn = view.connection
        if (
            rederive.owner_schema_behind(conn, required_version=rederive.TITLE_CONTACT_OWNER_VERSION)
            or not lexstore.catalogue_schema_current(conn)
        ):
            raise read.derived_behind()
        names, titles, claimants = _wanted(root, targets)
        listed = find_corpus.stored_page_lister("vault")
        paths = {path for name in names for path in read.page_name_paths(root, view, name)}
        found: dict[str, str | None] = dict.fromkeys(
            path for path in paths | view.held_pages(claimants) if listed(path)
        )
        found.update(_catalogued(conn, "path", found))
        found.update(_catalogued(conn, "title_key", titles))
        files = _files(conn, root, names, titles, claimants, expired)
        if files is None:
            return None
        found.update(files)
        # The rows of a waiting page describe older bytes, so its stored bytes decide its title.
        waiting = derivation.underived_parsed(
            conn, None, "link_title", lambda rel, raw: (vault.display_title_from_bytes(raw, rel),),
        )
        for path, given in waiting.items():
            found.pop(path, None)
            if given is not None and listed(path) and (
                obsidian_links.basename_key(path) in names or path in claimants
                or vault.wikilink_keys(path, given[0])[2] in titles
            ):
                found[path] = given[0]
    if expired():
        return None
    return vault.WikilinkResolver.from_entries(root, found.items())


def _wanted(root: Path, targets: Iterable[str]) -> tuple[set[str], set[str], set[str]]:
    """The file name keys and the title keys that ``targets`` can match, and the pages that left a path they name."""
    names: set[str] = set()
    titles: set[str] = set()
    claimants: set[str] = set()
    claims = prior_claims.current(root)
    for page in {vault.wikilink_page_key(vault.split_wikilink_target(target)[0]) for target in targets}:
        if not page:
            continue
        leaf = page.rsplit("/", 1)[-1]
        # Obsidian's rule drops one more `.md` than a path or a stem does, and the blanks that a slash left.
        names.update((held_fs.vault_name_key(leaf), obsidian_links.basename_key(page.strip())))
        titles.add(vault.title_key(page))
        for key in (page, managed_join(page)):
            claimants.update(claims.claimants(key))
        if "/" not in page:
            claimants.update(claims.stem_claimants(page))
    return names, titles, claimants


def _catalogued(conn, key: str, values: Iterable[str]) -> list[tuple[str, str | None]]:
    """The path and title of each catalogued vault page whose name row holds one of ``values`` in ``key``."""
    rows = lexstore.lexical_source(conn, "wikilink_keys")
    pages = lexstore.lexical_source(conn, "pages")
    return conn.execute(
        f"SELECT p.path, p.title FROM json_each(?) AS v CROSS JOIN {rows} AS k ON k.{key} = v.value "  # noqa: S608
        f"CROSS JOIN {pages} AS p ON p.path = k.path WHERE p.in_vault = 1",
        (json.dumps(sorted(values)),),
    ).fetchall()


def _files(
    conn, root: Path, names: set[str], titles: set[str], claimants: set[str], expired: Callable[[], bool],
) -> dict[str, str | None] | None:
    """The wanted pages among the files that the store does not own, with their titles; None once `expired`.

    Their names have no folded key, so one statement passes over them, and only the wanted ones stay in
    memory. A raw item of a structured layer has no catalogue row: its title comes from its file, which is read
    again only after it changed. An item whose file is gone names nothing, although its row waits for the importer.
    """
    sources = trusted_views.source(conn, "inbound_sources")
    stored = trusted_views.source(conn, "store_pages_meta")
    pages = lexstore.lexical_source(conn, "pages")
    found: dict[str, str | None] = {}
    for path, catalogued, title in conn.execute(
        f"SELECT s.path, p.path IS NOT NULL, p.title FROM {sources} AS s LEFT JOIN {pages} AS p ON p.path = s.path "  # noqa: S608
        f"WHERE NOT EXISTS (SELECT 1 FROM {stored} AS o WHERE o.path = s.path)"
    ):
        request_budget.checkpoint()
        if expired():
            return None
        if ownership.classify(path) is ownership.Ownership.PAGE or not read.walk_member(path):
            continue
        if not catalogued and recall_policy.is_structured_only_path(root, path):
            try:
                title = _file_title(root / path)
            except OSError:
                continue
        if (
            obsidian_links.basename_key(path) in names or path in claimants
            or vault.wikilink_keys(path, title)[2] in titles
        ):
            found[path] = title
    return found


def _file_title(path: Path) -> str | None:
    info = os.stat(path)
    return _title_at(str(path), info.st_mtime_ns, info.st_size)


#: Each pass asks for every raw item in turn, so a memo with fewer places than items would keep none of them.
@functools.lru_cache(maxsize=ownership._OWNERSHIP_MEMO_MAX)
def _title_at(path: str, _mtime_ns: int, _size: int) -> str | None:
    """The title of a file as it stands, kept until the file changes."""
    return vault.WikilinkResolver.read_title(Path(path))

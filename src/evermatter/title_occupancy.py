"""Whether a new page's name is taken, answered with no extra vault scan.

A stem match beats a title match when a bare wikilink resolves, so a page named by another page's
title would take over every bare link to it. `unique_path` numbers such a name when it is given
`TitleCheck.held`. In a `root` vault a derived name is also unique across the vault, so
`TitleCheck.unique_page_path` asks `name_held` for the file names of every owned page. The safe name that a
rename gives an existing page is unique across the vault in any vault, over every page a bare link reaches.
"""

from __future__ import annotations

import functools
from collections.abc import Callable, Collection, Mapping
from pathlib import Path
from typing import Protocol

from . import access, find, kbdir, layout, obsidian_links, prior_claims, readiness
from .held_fs import vault_name_key
from .vault import (
    WikilinkResolver,
    derives_title_name,
    fit_filename,
    in_excluded_scan_dir,
    merged_name_candidates,
    prior_stem_pages,
    title_filename,
    title_key,
    unique_path,
    unique_vault_path,
    wikilink_candidates,
    writer_link_visibility,
)
from .vault_store.mode import store_mode_for_reads
from .vault_store.read import page_name_paths, page_names, snapshot

#: The warning a write carries when no title index could answer. Same shape as
#: `duplicates.unavailable_warning`: a code, then what could not run and what the write did instead.
UNAVAILABLE_WARNING = (
    "title_check_unavailable: the title index could not answer, so this file name came from its "
    "folder alone; if another page has this title, a bare link to it now reaches this page"
)


def owned_pages(vault_root: Path) -> Callable[[str], bool]:
    """Whether a vault path is an owned page of the vault at `vault_root`: under its managed root and outside the machinery folders.

    A name or a title that a page outside the managed root holds never makes a new page's name unique. That page is
    a folder that the layout record lists as unmanaged, a dot folder or the import staging folder, and it is read-only
    input. A page in an `excluded` folder of `_access.yaml` holds no name either: a number would tell that it is there.
    Both records are read when the predicate first answers, so a write that asks nothing never reads them.
    """
    managed: kbdir.Managed | None = None
    indexable: Callable[[str], bool] | None = None

    def owned(path: str) -> bool:
        nonlocal managed, indexable
        if managed is None:
            managed = layout.managed_of(vault_root)
            indexable = access.outside_excluded(vault_root, None)
        # The name key makes the unmanaged entries compare as the rest of the vault's names do.
        inside = kbdir.managed_split(
            path, key=vault_name_key, layout=managed.layout, unmanaged=managed.unmanaged
        )
        return inside is not None and not in_excluded_scan_dir(path) and (indexable is None or indexable(path))

    return owned


def _merged_into(vault_root: Path, file_name: str) -> frozenset[str]:
    """The pages into which a page was merged that had `file_name`, under Obsidian's file-name key."""
    held = prior_claims.current(vault_root).merged_in_group(obsidian_links.basename_key(file_name))
    return frozenset(page for pages in held.values() for page in pages)


class NameHolder(Protocol):
    def __call__(self, file_name: str, *, excluding: str | None = None) -> bool: ...


#: Distinct names one holder looks up one at a time before it reads the whole name index once instead.
_LOOKUPS_BEFORE_ONE_READ = 16


def name_holder(
    vault_root: Path, resolver: Callable[[], WikilinkResolver | None]
) -> NameHolder:
    """For one write, the question whether an owned page anywhere in the vault has a file name, under `vault_name_key`.

    A file-mode vault answers from the link index that the resolver which `resolver` returns keeps in step
    with its pages (`WikilinkResolver.link_index`), so a write builds none. A store-mode
    vault answers from the store's name index (`read.page_name_paths`). Neither reads the vault's folders.
    Both count the same pages: the ones under the managed root. A page in an unmanaged folder or a folder that no tool reads
    never takes a name. Every owned page counts, whatever the writer may see: a name that a withheld page
    holds would make a bare link ambiguous for its owner, and the number tells the writer only that the
    name is taken. `excluding` names the vault path of a page being renamed: its own file name is free
    for it.
    """
    owned = owned_pages(vault_root)
    asked: dict[str, Collection[str]] = {}
    every: list[Mapping[str, Collection[str]]] = []

    def stored(key: str) -> Collection[str]:
        # One write asks about one name or a few; a relocation or a drift scan asks about one per page. After
        # `_LOOKUPS_BEFORE_ONE_READ` distinct names, one read of the whole name index replaces a snapshot per name.
        if every:
            return every[0].get(key, ())
        if key not in asked:
            with snapshot(vault_root) as view:
                if len(asked) < _LOOKUPS_BEFORE_ONE_READ:
                    asked[key] = page_name_paths(vault_root, view, key)
                else:
                    every.append(page_names(vault_root, view))
                    return every[0].get(key, ())
        return asked[key]

    def held(file_name: str, *, excluding: str | None = None) -> bool:
        key = obsidian_links.basename_key(file_name)
        # A merged page's file name still leads links to the page it was merged into, so it stays taken.
        if any(owned(path) and path != excluding for path in _merged_into(vault_root, file_name)):
            return True
        if store_mode_for_reads(vault_root):
            return any(owned(path) and path != excluding for path in stored(key))
        answerer = resolver()
        return answerer is not None and any(
            owned(path) and path != excluding for path in answerer.link_index.get(key, ())
        )

    return held


def page_index_source(vault_root: Path) -> Callable[[], WikilinkResolver] | None:
    """The page index that a file-mode `root` vault checks names against, built once per source, else None.

    A store-mode vault answers a name from the store, and a `nested` vault checks no name across folders.
    A file-mode `root` vault has no stored name index, so it reads the writer snapshot: the same snapshot that a
    link-bearing write takes, forked from the resident index when it is current and built from disk when
    it is not.
    """
    root = Path(vault_root)
    if layout.of(root) is not layout.Layout.ROOT or store_mode_for_reads(root):
        return None
    return functools.cache(lambda: find.writer_resolver_snapshot(root))


def restricted_name_suffix(vault_root: Path, identity: str) -> str:
    """The name suffix a restricted caller's page takes, from the page's own identity.

    A restricted caller cannot see every page, so a ` (2)` it was given would say that a withheld page
    holds the name. Its page takes a suffix that no other page decides instead; anyone else takes none.
    """
    from .governance import egress

    return _identity_suffix(identity) if egress.caller_restricted(Path(vault_root)) else ""


def _identity_suffix(identity: str) -> str:
    return f" ({identity.replace('-', '')[-16:]})"


class TitleCheck:
    """The title lookup for one write, and whether it could be answered.

    `held(stem)` says whether the stem is a live page's title. It is False, and asks nothing, when no
    title-derived name is being chosen: an explicit `slug`, a slug-style vault, or a `frozen` name (a
    draft token or an import plan fixed its target, so no live title may move it). `rename` says that
    the name is the title-shaped safe name that `move_file` gives an existing page, which links already
    reach: titles count whatever the vault's style, and the name is unique across the vault in every
    layout, over every page that a bare link resolves over, owned or not (`name_held`), so that no bare
    link that reaches another page reaches this one or becomes ambiguous. `planned` says that an import
    plan freezes the name with the page's identity: a restricted caller's name then takes its suffix in every
    layout and style, so the plan shows no number that a withheld file of the folder decides. A plan records the
    identity only for such a name, so the leaf that applies it (`planned` and `frozen`) derives the name with the
    suffix, whoever applies it.

    The answer comes from the first source that has one, and never from a new vault scan:
    1. `resolver`, a callable for the writer snapshot that this write builds anyway for its own links.
       It is called on the first question only, so a refusal that comes first never pays for it.
    2. The title index the running process keeps resident, borrowed and never built. A managed
       service that finds none schedules the one background rebuild, so the next write is checked; a
       one-shot command never does, because its process ends before the build would.

    A write that neither source could answer names the page from its folder alone, and `warning` says so.

    A title counts only when its page is visible to the writer, by the filter that the writer's own
    links resolve over (`writer_link_visibility`), so a restricted writer names its page as if the
    withheld pages were absent. A title anywhere in the vault is a wider answer than a same-folder
    file name, and a numbered name must not tell a restricted writer that a withheld title exists. In a `root`
    vault a new name's title also counts only when its page is owned (`owned_pages`), as a file name does.
    """

    def __init__(
        self,
        vault_root: Path,
        slug: str | None,
        *,
        frozen: bool = False,
        resolver: Callable[[], WikilinkResolver] | None = None,
        dated: bool = False,
        title: str | None = None,
        rename: bool = False,
        identity: str | None = None,
        planned: bool = False,
    ) -> None:
        self._root = Path(vault_root)
        # A name derived under `title` style. `title` says whether it gave a file name: a title with none
        # takes a slug name. A `frozen` target skips the title rule but still needs a unique name.
        derived = rename or derives_title_name(slug, vault_root, dated=dated)
        self._rename = rename
        self._applies = not frozen and derived
        self._derived = derived and (title is None or title_filename(title) is not None)
        self._planned = planned
        # Kept when frozen: an import plan fixed this page's identity beside its name, so the leaf that applies the plan
        # derives the same suffix from it. A leaf that dropped it would land off the planned name.
        self._recorded = planned and frozen
        self._identity = identity
        self._source = resolver or (page_index_source(self._root) if self.vault_wide else None)
        self._asked = False
        self._answerer: WikilinkResolver | None = None
        self._visible: Callable[[str], bool] | None = None
        self._name_holder: NameHolder | None = None
        self._owned: Callable[[str], bool] | None = None

    def _resolver(self) -> WikilinkResolver | None:
        if not self._asked:
            self._asked = True
            self._visible = writer_link_visibility(self._root)
            if self._source is not None:
                self._answerer = self._source()
            else:
                # Given the writer's view, a resident index that lags only by withheld pages still answers,
                # so a withheld write never decides whether this write carries the warning.
                self._answerer = find.borrow_query_resolver(
                    self._root, self._visible, schedule_rebuild=readiness.runtime_managed()
                )
        return self._answerer

    def held(self, stem: str, *, excluding: str | None = None) -> bool:
        """Whether a live page's title is `stem`. `excluding` names a page being renamed, whose
        own title its bare links already reach."""
        if not self._applies:
            return False
        resolver = self._resolver()
        if resolver is None:
            return False
        key = title_key(stem)
        return any(
            candidate.path != excluding
            for candidate in (
                *wikilink_candidates(
                    resolver.candidates_by_key, resolver.titles.get(key, ()), title_key=key, visible=self._counted()
                ),
                # A title that a merged page had still leads links to the page it was merged into.
                *merged_name_candidates(resolver, self._root, "title", key, visible=self._counted()),
            )
        )

    def _counted(self) -> Callable[[str], bool] | None:
        """The filter for the pages whose titles count: the writer's view, and for a new name in a `root` vault the
        owned pages too.

        A `nested` vault and a rename keep counting a title that any page of the resolver holds, as a bare link
        resolves over every one of them.
        """
        if self._rename or layout.of(self._root) is not layout.Layout.ROOT:
            return self._visible
        if self._owned is None:
            self._owned = owned_pages(self._root)
        owned, visible = self._owned, self._visible
        return owned if visible is None else (lambda path: owned(path) and visible(path))

    @property
    def vault_wide(self) -> bool:
        """Whether this page's derived name is unique across the vault: a title-derived name in a `root` vault,
        and a rename's safe name in any vault."""
        return self._derived and (self._rename or layout.of(self._root) is layout.Layout.ROOT)

    def name_held(self, file_name: str, *, excluding: str | None = None) -> bool:
        """Whether a page anywhere in the vault has this file name.

        A new name asks about the owned pages (`name_holder`). A rename's safe name asks about every page that a
        bare link to its stem resolves over: each page the resolver indexes, inside the managed root or not, by
        the exact stem or by Obsidian's file-name key, and each live page whose lineage holds that stem. The
        writer's view filters none of them, as `name_holder` explains, but a page in an `excluded` folder of
        `_access.yaml` holds no name for any writer. `excluding` names the page being renamed.
        """
        if self._rename:
            resolver = self._resolver()
            if resolver is None:
                return False
            stem = file_name.removesuffix(".md")
            pages = {f"{path}.md" for path in resolver.stems.get(stem, ())}
            pages.update(resolver.link_index.get(vault_name_key(stem), ()))
            pages.update(_merged_into(self._root, stem))
            pages.discard(excluding)
            shown = access.outside_excluded(self._root, None)
            # A prior stem answers a bare link only when no live stem or title does, so it is asked last.
            return any(shown is None or shown(page) for page in pages) or any(
                page != excluding for page in prior_stem_pages(self._root, stem, resolver, visible=shown)
            )
        if self._name_holder is None:
            self._name_holder = name_holder(self._root, self._resolver)
        return self._name_holder(file_name, excluding=excluding)

    @functools.cached_property
    def restricted_name_suffix(self) -> str:
        """Use the new identity so a withheld page cannot choose the writer's suffix."""
        if self._identity is None or not (self.vault_wide or self._planned):
            return ""
        return _identity_suffix(self._identity) if self._recorded else restricted_name_suffix(self._root, self._identity)

    def unique_page_path(
        self,
        directory: Path,
        stem: str,
        suffix: str = ".md",
        *,
        date_prefix: str = "",
        excluding: str | None = None,
    ) -> Path:
        """The path for a new page's name: `unique_path`'s, or the vault-wide rule's (`vault_wide`).

        `date_prefix` is the part of `stem` that comes before the name, which the byte cap counts.
        `excluding` names the vault path of a page being renamed: its own title and its own name in
        `directory` do not count as taken.
        """
        title_held = self.held if excluding is None else functools.partial(self.held, excluding=excluding)
        if self.vault_wide:
            # `unique_vault_path` checks the folder without `excluding`: only a rename passes it, and the renamed
            # page's kept name folds under NFKC, the folder check's key, to a name the path rules refuse, which no
            # safe name equals.
            return unique_vault_path(
                directory,
                stem,
                self.restricted_name_suffix + suffix,
                vault_root=self._root,
                date_prefix=date_prefix,
                name_held=functools.partial(self.name_held, excluding=excluding),
                title_held=title_held,
            )
        if tail := self.restricted_name_suffix:
            fitted = fit_filename(stem, extension=tail + suffix)
            stem = f"{fitted[0] if fitted else stem}{tail}"
        return unique_path(
            directory, stem, suffix, vault_root=self._root, title_held=title_held, excluding=excluding
        )

    @property
    def warning(self) -> str | None:
        """`UNAVAILABLE_WARNING` when a title name was chosen and no source answered, else None."""
        return UNAVAILABLE_WARNING if self._applies and self._asked and self._answerer is None else None

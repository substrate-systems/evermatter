"""Where a store-mode writer looks for its page, and what it refuses (store task 2.2).

A page that a commit stored has no file until the projector writes it, so a writer that asks the
disk whether its source exists, or whether its destination is free, answers for the projection and
not for the vault. These helpers answer from the store for the paths that the store owns, and from
the disk for the rest. A writer whose store form does not exist yet refuses through the same place.
"""

from __future__ import annotations

import os
import time
from collections.abc import Callable, Collection, Iterable, Mapping
from contextlib import ExitStack
from pathlib import Path
from typing import NamedTuple

from .. import vault
from ..governance import kept_secrets
from . import availability, mode, ownership, read


def stored(vault_root: Path, rel: str) -> bool:
    """Whether the store holds a page, or a binary record, at ``rel``: its rows answer, not the disk."""
    kind = ownership.classify(rel)
    if kind is ownership.Ownership.NONE:
        return False
    with read.snapshot(vault_root) as view:
        if kind is ownership.Ownership.PAGE:
            return view.page_meta(rel) is not None
        return view.binary(rel) is not None


def _on_disk(vault_root: Path, rel: str) -> bool:
    """Whether the disk has a file at ``rel``, for a path whose bytes the disk can hold: a binary
    that the importer has not recorded yet, or a path that the store does not own. A page's file
    is never the page: the projection trails the store."""
    if ownership.classify(rel) is ownership.Ownership.PAGE:
        return False
    return (Path(vault_root) / rel).exists()


def holds(vault_root: Path, rel: str) -> bool:
    """Whether the vault has a file at ``rel``, as the store sees it.

    A page is held when the store holds it, whatever the disk shows: the projection trails the
    store, so a file left behind by a delete that is still queued is no page. A binary is held when
    the store records it or the disk has it, because binary bytes are written to disk first and the
    importer records them later. A path the store does not own is the disk's.
    """
    return stored(vault_root, rel) or _on_disk(vault_root, rel)


def resolve_existing(vault_root: Path, path: str) -> tuple[Path, str]:
    """``resolve_under_vault`` for an existing file, with the store's answer for a page.

    It raises the ``VaultPathError`` that the disk form raises: NOT_FOUND for an absent page and
    for a withheld one, whose text is the same, and NOT_A_FILE for a folder (`vault.not_a_file`). A path that the store
    holds a page or a binary record at is a file: only a file that the store does not hold is
    asked of the disk.
    """
    resolution = vault.resolve_under_vault(
        vault_root, path, refuse_withheld=True, return_details=True
    )
    assert isinstance(resolution, vault.VaultPathResolution)
    rel = resolution.relative
    withheld = vault.excluded_path(vault_root, path) or vault._write_target_withheld(
        vault_root, resolution.resolved, Path(vault_root).resolve()
    )
    in_store = not withheld and stored(vault_root, rel)
    if withheld or not (in_store or _on_disk(vault_root, rel)):
        raise vault.VaultPathError(code="NOT_FOUND", reason=vault.missing_path_reason(rel))
    if not in_store and resolution.candidate.exists() and not resolution.candidate.is_file():
        raise vault.not_a_file(vault_root, rel)
    return resolution.candidate, rel


class InboundCheck(NamedTuple):
    """The links to a stored page, and the linking pages that its delete commit must bind.

    ``unimported`` holds the links from files in the managed root that the store has no page
    for. No policy covers such a file yet, so the publication filter would hide it from every
    caller. The caller decides whether to count it, and must not name it to a restricted one.
    """

    links: list[vault.InboundLink]
    unimported: list[vault.InboundLink]
    bound: frozenset[str]
    #: The links that the calling restricted writer may count and name, read through its governed
    #: views (``released_inbound``) or its own release view at the same snapshot; None where the caller
    #: keeps the per-link filter: the owner, and a check read without ``governed``.
    released: list[vault.InboundLink] | None = None


def inbound_links(
    vault_root: Path, rels: Iterable[str], *, governed: bool = False
) -> dict[str, InboundCheck]:
    """The links to each stored page in ``rels``: the store's inbound rows, then each file that the
    store holds no rows for, read off the disk.

    The rows answer for every page that the store holds and every file that the importer's sweep
    reached, as of the snapshot, by the file index's own rule (``vault.store_inbound_wikilinks``),
    with line and context: a page that has no file yet counts, and a file that a queued delete has
    not removed yet does not. The walk leaves out every stored page's file unstatted. A file with
    no rows (a note that nothing has imported or swept yet) is read off the disk, and a bare
    ``[[name]]`` in it counts even when another page shares the
    name. Such a note outside what the store owns counts as a link; one in the managed root goes
    to ``unimported``. Each wrong count costs one ``force_orphan``. ``bound`` is every page that
    the rows name: the commit binds the same rule (``write.check``) and refuses a link from a page
    outside it. A folder's pages share one read of the rows and one walk of the disk, so the cost
    grows with the links and not with the pages times the vault.

    With ``governed``, a restricted caller whose governed views decide by page also gets ``released``:
    its owned linking pages come from ``released_inbound`` at the same snapshot, as in a vault without
    its withheld pages, so no owned link is decided one by one. ``bound`` stays the owner-wide set,
    because the commit compares it with every row. A restricted caller without such views, a bound writer
    among them, gets ``released`` from the same rows filtered by its own view, so the commit names the
    links that its preview named. Pass it only when the caller's own release view
    (``egress.restricted_release_filter``) is the one that decides the links, never another principal's.
    """
    from ..governance import egress
    from ..graph_released import governed_reads

    root = Path(vault_root)
    targets = list(dict.fromkeys(rels))
    if not targets:
        return {}  # nothing is linked to: no row to read and no file to walk
    # A form names the pages that a link in that form reaches: two pages may share a basename.
    reached: dict[str, set[str]] = {}
    for rel in targets:
        for form in vault.page_link_names(rel):
            reached.setdefault(form, set()).add(rel)
    unimported: dict[str, list[vault.InboundLink]] = {rel: [] for rel in targets}
    released: dict[str, list[vault.InboundLink]] | None = None
    with ExitStack() as scope:
        # `governed_reads` is False for the owner, a file-mode vault, a bound writer and while admission rows are
        # behind (D9). A bound store filters the owner too, who keeps the per-link filter of `visible_links`.
        visible = egress.restricted_release_filter(root) if governed and egress.caller_restricted(root) else None
        governed = visible is not None and scope.enter_context(governed_reads(root))
        view = scope.enter_context(read.snapshot(root))
        links = vault.store_inbound_wikilinks(view.connection, targets)
        if visible is not None:
            released = vault.store_inbound_wikilinks(
                view.connection, targets, visible, governed_root=root if governed else None,
            )
        # The rows answer for each stored page, so the walk leaves out their files unstatted: it
        # lists only what the store holds no page for.
        held = view.page_paths()
        candidates = {
            vault.relative_posix(path, root): path
            for path in vault.walk_vault_md(
                root, skip=lambda child: vault.relative_posix(child, root) in held
            )
        }
        derived = vault.store_inbound_sources(view.connection, candidates)
    # The files are read with no store view held open; only a link in another letter case opens one again.
    scanned = _unread_links(root, {rel: path for rel, path in candidates.items() if rel not in derived})
    spelled = {vault._inbound_bucket_key(link[2]) for found in scanned.values() for link in found} - reached.keys()
    case_reached = vault.case_reached(root, targets, spelled, None)
    case_shown = case_reached if released is None else vault.case_reached(root, targets, spelled, visible)
    bound = {rel: frozenset(link.path for link in links[rel]) for rel in targets}
    for source, found in scanned.items():
        owned = ownership.classify(source) is ownership.Ownership.PAGE
        # A file outside the store's rows keeps its own release check (D9): one decision for each such file.
        shown = released is not None and not owned and visible(source)
        for line, context, target in found:
            key = vault._inbound_bucket_key(target)
            link = vault.InboundLink(source, line, context, target)
            for rel in (*reached.get(key, ()), *case_reached.get(key, ())):
                if rel != source:
                    (unimported if owned else links)[rel].append(link)
            for rel in (*reached.get(key, ()), *case_shown.get(key, ())) if shown else ():
                if rel != source:
                    released[rel].append(link)
    return {
        rel: InboundCheck(links[rel], unimported[rel], bound[rel], None if released is None else released[rel])
        for rel in targets
    }


def _unread_links(root: Path, paths: Mapping[str, Path]) -> dict[str, list[tuple[int, str, str]]]:
    """The links of each file that the store holds no rows for, read off the disk; an unreadable file is absent."""
    found: dict[str, list[tuple[int, str, str]]] = {}
    for source, path in paths.items():
        try:
            # The descriptor read refuses a symlink, which a file swapped after the walk could be;
            # `read_guarded_text` would look for the file in the store instead.
            raw, _guard = vault._read_bounded_guarded_snapshot(root, source, path.lstat().st_size)
        except (OSError, vault.PathGuardError):
            continue
        text = kept_secrets.without_text(source, raw.decode("utf-8", errors="replace"))
        found[source] = list(vault._scan_wikilinks(text))
    return found


def visible_links(
    vault_root: Path, checks: Mapping[str, InboundCheck]
) -> dict[str, list[vault.InboundLink]]:
    """The links of each check that the calling writer may count and name.

    A link from a page withheld from the caller, by a policy or by RAW, is dropped, so the writer
    orphans it as ``force_orphan`` would, and the owner's audit reports it. An unimported file has
    no policy, and the store's filter withholds it from every reader, so to a restricted caller it
    is absent: no count, no path. Only the owner counts it.
    A check read with ``governed`` already holds its released links, so this decides none of them.
    A page in an ``excluded`` folder is absent for every caller, the owner too: no count, no path.
    """
    from .. import access
    from ..governance import egress

    owner = caller_is_owner(vault_root)
    visible = None
    if any(check.released is None for check in checks.values()):
        visible = egress.restricted_release_filter(vault_root)
    indexable = access.indexable_filter(vault_root)[1]
    counted = {
        rel: (
            check.released
            if check.released is not None
            else [link for link in check.links if visible is None or visible(link.path)]
        )
        + (check.unimported if owner else [])
        for rel, check in checks.items()
    }
    if indexable is None:
        return counted
    return {rel: [link for link in links if indexable(link.path)] for rel, links in counted.items()}


def caller_is_owner(vault_root: Path) -> bool:
    """Whether nothing is withheld from the calling writer, by a policy or by RAW.

    A store-mode writer asks this, not whether ``restricted_release_filter`` returned a filter: a
    bound store filters every caller, the owner too. The principal and its authority decide it, as
    they do in file mode (``egress.caller_restricted``). Only the owner hears of a file that the
    store has not imported, and only the owner reads a row report that may name a page withheld
    from others.
    """
    from ..governance import egress

    return not egress.caller_restricted(vault_root)


#: The reasons a store form refuses, each named once for the page and the folder forms.
_LINKED = "the folder holds a symbolic link, which a folder write does not follow; remove it"

#: What a Markdown file below a folder that the store holds no page for is waiting on, most blocking
#: first, with the one action that clears it. The first two are the store's own states
#: (``store_held`` and ``store_projection_queue``); the third is a file that nothing has imported.
_UNSETTLED = (
    (
        "is held for your decision as an outside change",
        "Resolve the held item (mode held-resolve, keep-mine or keep-store), then repeat {operation}.",
    ),
    (
        "belongs to a page that the store has removed or moved, and the projector has not yet "
        "deleted its old file",
        "Repeat {operation} after the projector has run.",
    ),
    (
        "has not been imported yet",
        "Repeat {operation} after the next import sweep has imported it.",
    ),
)
_UNSETTLED_FOR_OTHERS = (
    "is no stored page yet",
    "Repeat {operation} later; if it still refuses, ask the vault owner.",
)


def evicted_original(vault_root: Path, rel: str, *, companions: Mapping[str, bytes] | None = None):
    """The original at ``rel`` whose record the store keeps while the media store holds its bytes,
    or None: a page, a binary on disk, or a vault with no originals binding. A caller that has read
    the pages beside ``rel`` in one batch passes them as ``companions``, so this reads no page."""
    from .. import originals

    root = Path(vault_root)
    if (
        ownership.classify(rel) is not ownership.Ownership.BINARY
        or (root / rel).exists()
        or originals.binding_for(root) is None
    ):
        return None
    candidate = originals.original_state(root, root / rel, companions=companions)
    return candidate if candidate.state == "evicted" else None


class FolderFiles(NamedTuple):
    """What sits below a folder besides its stored pages: what a folder write renames on disk.

    ``files`` are the binaries (recorded or not) and the files the store does not own; ``folders``
    are folders the store owns nothing in (a dot folder of parts, an empty folder), renamed whole.
    ``recorded`` is how many binary records the store holds below the folder, which the commit
    binds, and ``file_count`` how many files the renames move, the ones inside ``folders`` included.
    """

    files: tuple[str, ...]
    folders: tuple[str, ...]
    recorded: int
    file_count: int


def folder_files(
    vault_root: Path,
    view: read.StoreSnapshot,
    folder: str,
    pages: Collection[str],
    *,
    operation: str,
    error_class: Callable[..., Exception],
    failed_code: str,
    evicted: Callable[[str], bool] | None = None,
) -> FolderFiles:
    """The files and folders below ``folder`` that move on disk beside its stored ``pages``.

    The binaries that the store records come from one range read of ``view``; the disk is listed
    by name once, and only names are read. A Markdown file there is a stored page's projection,
    which moves with its page, or a file that the store holds no page for: a note that nothing
    has imported yet, or a page's old file that the projector has not removed yet. Moving the
    folder would leave it behind while the call reports the folder moved, so it refuses
    (``availability.FOLDER_UNSETTLED``), naming what the file waits on; a wrong refusal lasts
    until the importer or the projector runs. A symbolic link below the folder raises ``error_class`` with RESERVED_PATH, as file
    mode's folder read refuses one: neither form follows a link out of the folder or leaves it
    behind. A binary that the store records and the disk no longer holds raises ``failed_code``,
    which names the file to a caller that may see it; the importer's next sweep drops the record.
    A recorded binary that ``evicted`` accepts is listed as if the disk held it: the media store
    holds its bytes, and a writer that fetches nothing (a dry run) judges it from its record.
    An empty folder that holds no stored page moves whole, as file mode's rename keeps it.
    """
    root = Path(vault_root)
    recorded = [meta.path for meta in view.binaries(f"{folder}/")]
    # The folders that a stored page or record lies below: a folder empty on disk is one of them
    # until the projector writes the page's file, and the page's move takes care of it.
    held: set[str] = set()
    for rel in (*pages, *recorded):
        parent = rel.rpartition("/")[0]
        while parent and parent not in held:
            held.add(parent)
            parent = parent.rpartition("/")[0]
    files: set[str] = set()
    folders: list[str] = []
    unheld: list[str] = []
    inside = 0
    pending = [folder]
    while pending:
        current = pending.pop()
        try:
            entries = list(os.scandir(root / current))
        except OSError:
            continue  # as `os.walk` does: a folder that cannot be listed names nothing
        if not entries and current != folder and current not in held:
            folders.append(current)
        for entry in entries:
            rel = f"{current}/{entry.name}"
            if entry.is_symlink():
                raise error_class(code="RESERVED_PATH", reason=_LINKED)
            if entry.is_dir(follow_symlinks=False):
                if ownership.owns_folder(rel):
                    pending.append(rel)
                else:
                    folders.append(rel)
                    inside += sum(len(names) for _dir, _dirs, names in os.walk(entry.path))
            elif ownership.classify(rel) is ownership.Ownership.PAGE:
                if rel not in pages:
                    unheld.append(rel)
            else:
                files.add(rel)
    if unheld:
        raise _unsettled(root, view, operation, sorted(unheld))
    if evicted is not None:
        files.update(rel for rel in recorded if rel not in files and evicted(rel))
    gone = [rel for rel in recorded if rel not in files]
    if gone:
        raise error_class(code=failed_code, reason=_gone_reason(root, gone))
    return FolderFiles(
        tuple(sorted(files)), tuple(sorted(folders)), len(recorded), len(files) + inside
    )


def _unsettled(vault_root: Path, view: read.StoreSnapshot, operation: str, rels: list[str]):
    """The refusal of a folder write that would leave behind a Markdown file below the folder that
    the store holds no page for, by what that file waits on.

    Moving the folder would leave the file behind while the call reports the folder moved. The
    owner hears the most blocking state of ``rels``, the file's name and the one action that clears
    it. A restricted caller hears only that a file is no stored page yet: it learns neither a name
    nor a held change.
    """
    from ..cli_ops import OpError

    if not caller_is_owner(vault_root):
        waiting, action = _UNSETTLED_FOR_OTHERS
        return OpError(
            availability.FOLDER_UNSETTLED,
            f"{operation} would leave a Markdown file below the folder behind: it {waiting}.",
            action.format(operation=operation),
        )
    states: dict[str, int] = {}
    for start in range(0, len(rels), read.KEYS_PER_QUERY):
        batch = rels[start : start + read.KEYS_PER_QUERY]
        within = ", ".join("?" * len(batch))
        held = view.connection.execute(f"SELECT path FROM store_held WHERE path IN ({within})", batch)
        queued = view.connection.execute(
            "SELECT path FROM store_projection_queue "
            f"WHERE operation = 'delete' AND path IN ({within}) "
            "UNION SELECT from_path FROM store_projection_queue "
            f"WHERE operation = 'move' AND from_path IN ({within})",
            [*batch, *batch],
        )
        for (path,) in held:
            states[path] = 0
        for (path,) in queued:
            states.setdefault(path, 1)
    # A file that neither table names has not been imported, the last state.
    state = min(states.get(rel, len(_UNSETTLED) - 1) for rel in rels)
    named = next(rel for rel in rels if states.get(rel, len(_UNSETTLED) - 1) == state)
    waiting, action = _UNSETTLED[state]
    message = f"{operation} would leave {named} behind: it {waiting}."
    if len(rels) > 1:
        message += f" {len(rels) - 1} other Markdown files below the folder are no stored pages either."
    return OpError(availability.FOLDER_UNSETTLED, message, action.format(operation=operation))


def _first_visible(vault_root: Path, rels: Iterable[str]) -> str | None:
    """The first of ``rels`` that the caller may see, or None: a refusal names only that one."""
    from .. import access
    from ..governance import egress

    visible = access.outside_excluded(vault_root, egress.restricted_release_filter(vault_root))
    return next((rel for rel in rels if visible is None or visible(rel)), None)


def refuse_text_pages_below(vault_root: Path, operation: str, pages: Iterable[str]) -> None:
    """Refuse a folder trash that holds a page that is not Markdown, which only a trash of the file
    itself carries (``refuse_kind_change``).

    The folder's pages move to the trash as pages, and a trash path that is not Markdown is a
    binary's, so the commit would refuse after the preflight. It names the file, to the callers who
    may see it, and the one action that clears it. It reads nothing.
    """
    from ..cli_ops import OpError

    text_pages = [
        rel for rel in pages
        if ownership.classify(rel) is ownership.Ownership.PAGE and not ownership.is_markdown(rel)
    ]
    if text_pages:
        named = _first_visible(vault_root, text_pages) or "a file below the folder"
        raise OpError(
            availability.KIND_CHANGE,
            f"{operation} cannot move {named} with its folder: the store holds it as page text that "
            "is not Markdown, and only a trash of the file itself carries such a file.",
            f"Trash {named} with delete_file, then repeat {operation}.",
        )


def _gone_reason(vault_root: Path, gone: list[str]) -> str:
    """Why a folder write refused a binary record whose file is gone, naming only what the caller
    may see."""
    shown = _first_visible(vault_root, gone)
    named = "a file below the folder" if shown is None else shown
    more = f" and {len(gone) - 1} more" if len(gone) > 1 else ""
    return (
        f"the store records {named}{more}, but the disk no longer holds it; the next sweep drops "
        "the record, and the folder can move after it"
    )


def prepare_catalog(
    vault_root: Path,
    *,
    error_class: Callable[..., Exception],
    writes: tuple[vault.PlannedWrite, ...] = (),
    removals: tuple = (),
    content_paths: tuple[str, ...] = (),
    graph_replacement_provider: Callable[[], tuple] | None = None,
    part_folders: Mapping[str, str] | None = None,
) -> object | None:
    """The catalog publication that a store-mode lifecycle write must publish after its commit, or
    None when the vault publishes none (design D8).

    It is the preparation that file mode makes before it changes anything, with the same writes
    and removals, so the catalog names exactly what the commit holds. It reads only the bytes that
    it is given and the governance stores. The writer prepares it before its validation returns,
    commits, then publishes it with ``publish_catalog``. A catalog that cannot take the change
    raises ``error_class`` with GOVERNANCE_CATALOG_PUBLICATION_BLOCKED before anything changes.
    """
    from ..governance import catalog_publication

    # A served store-mode vault returns None here: `availability.require_no_governance_catalog` admits
    # no governance store at schema v4, and a v3 store prepares no catalog. Only a catalog enrolled by
    # library calls after the start reaches the publication, as the governed-writer trials do.
    try:
        return catalog_publication.prepare_catalog_membership_batch(
            vault_root,
            writes=writes,
            removals=removals,
            content_paths=content_paths,
            graph_replacement_provider=graph_replacement_provider,
            now=int(time.time()),
            part_folders=part_folders or {},
        )
    except catalog_publication.CatalogPublicationError as error:
        raise error_class(
            code="GOVERNANCE_CATALOG_PUBLICATION_BLOCKED", reason=str(error)
        ) from error


def publish_catalog(target: object | None, *, error_class: Callable[..., Exception], what: str) -> None:
    """Publish a prepared catalog after the commit that it names, as file mode does.

    The commit is durable, so a publication that fails raises ``error_class`` with
    GOVERNANCE_CATALOG_PUBLICATION_UNCERTAIN, and nothing repairs the catalog afterwards. That is
    why store mode admits no enrolled catalog (``availability.require_no_governance_catalog``).
    ``what`` names the committed change in that error ("the file was trashed").
    """
    from ..governance import catalog_publication

    if target is None:
        return
    try:
        catalog_publication.publish_markdown_batch(target)
    except Exception as error:  # noqa: BLE001 - the canonical change already committed
        raise error_class(
            code="GOVERNANCE_CATALOG_PUBLICATION_UNCERTAIN",
            reason=f"{what} but its active catalog publication did not reach a verified terminal",
        ) from error


def relative(vault_root: Path, path: str) -> str:
    """The vault-relative form of a path, or ``VaultPathError`` when it does not resolve."""
    resolution = vault.resolve_under_vault(vault_root, path, return_details=True)
    assert isinstance(resolution, vault.VaultPathResolution)
    return resolution.relative


def refuse_kind_change(operation: str, source: str, destination: str) -> None:
    """Refuse a store-mode move that the store has no form for, by the end to change.

    A page's bytes live in the store and a binary's stay on disk, so a move between the two is a
    delete of one and a create of the other. The move form carries a Markdown page to a Markdown
    page and a binary to a binary. A file that the store holds as a page without being Markdown (a
    schema overlay file) has a store form only through a trash and its recovery (``delete_file``,
    ``recover_from_trash``), so a move from one refuses too, to any destination. It reads nothing:
    a path's owner is a rule on its name.
    """
    from ..cli_ops import OpError

    kinds = ownership.classify(source), ownership.classify(destination)
    # A page that is not Markdown is the schema overlay's: the one page that file moves do not carry.
    text_page = kinds[0] is ownership.Ownership.PAGE and not ownership.is_markdown(source)
    if not text_page and kinds[0] is kinds[1] and (
        kinds[0] is ownership.Ownership.BINARY or ownership.is_markdown(destination)
    ):
        return
    if text_page:
        what = (
            f"{operation} cannot move {source}: the store holds it as page text that is not Markdown, "
            "and only a trash and its recovery carry such a file."
        )
        action = (
            f"Trash {source} with delete_file, then recover the entry with recover_from_trash, passing a "
            f"restore_path in the {vault.SCHEMA_OVERLAY_DIRNAME} folder or a path that is not Markdown."
        )
    elif kinds[0] is ownership.Ownership.PAGE:
        what = (
            f"{operation} cannot move {source}, a page, to {destination}: a page moves only to a "
            "Markdown name that the store holds as a page."
        )
        action = f"Give {destination} a Markdown name."
    else:
        what = (
            f"{operation} cannot move {source}, a binary, to {destination}: a binary moves only to a "
            "name that the store holds as a binary."
        )
        action = (
            f"Give {destination} a name that is not Markdown and not in the {vault.SCHEMA_OVERLAY_DIRNAME} folder."
        )
    raise OpError(availability.KIND_CHANGE, what, action)


def refuse_crossing(
    operation: str, pairs: Iterable[tuple[str, str]], *, copy_out: bool = False
) -> None:
    """Refuse a store-mode write that moves a file between a path that the store holds and one that
    it does not, by the end that is outside and the action that works.

    The store form moves a stored page, or a binary it records, from one path that it owns to
    another. A file that it does not own has no record to carry over, and a kill after the commit
    would leave a page deleted whose file was never created, so a move across that line has no
    safe store form. The commit refuses such a path too, but only after the preflight has judged
    the write and, for a recovery, after its relation-review slots have committed, so a writer
    refuses here first. A writer runs its reserved-path and view-path checks before this one, as
    file mode does. It reads nothing: a path's owner is a rule on its name.

    A move out of the store cannot be made by moving the file on disk (the store would keep the
    page and hold the delete that the sweep finds), so ``copy_out`` names the one way to put a
    file outside: copy it, then trash the stored one. A move into the store is the person's own
    file move, which the next import sweep adopts.
    """
    from ..cli_ops import OpError

    for source, destination in pairs:
        kinds = ownership.classify(source), ownership.classify(destination)
        if kinds[0] is ownership.Ownership.NONE:
            raise OpError(
                availability.PATH_UNOWNED,
                f"{operation} cannot use {source}: the store holds no record of that file.",
                f"Move {source} to a path that the store holds in the file system; the next import "
                f"sweep adopts the file there, and {operation} can use it after that.",
            )
        if kinds[1] is ownership.Ownership.NONE:
            action = "Choose a destination that the store holds."
            if copy_out:
                action += (
                    f" To put the file outside the store, copy it to {destination} in the file "
                    f"system, then trash {source} with delete_file."
                )
            raise OpError(
                availability.PATH_UNOWNED,
                f"{operation} cannot move {source} to {destination}: the store does not hold {destination}.",
                action,
            )


def owns_any(
    vault_root: Path, *, files: tuple[str, ...] = (), folders: tuple[str, ...] = ()
) -> bool:
    """Whether the vault is in store mode and the store owns any path that it was given.

    A file-mode vault and a path that the store does not own are the disk's. A path that does not
    resolve is no one's here, because the writer's own path check names that error.
    """
    if not mode.store_mode_active(vault_root):
        return False
    try:
        return any(
            ownership.classify(relative(vault_root, path)) is not ownership.Ownership.NONE
            for path in files
        ) or any(ownership.owns_folder(relative(vault_root, path)) for path in folders)
    except vault.VaultPathError:
        return False


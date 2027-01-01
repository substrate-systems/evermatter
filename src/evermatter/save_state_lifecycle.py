"""State what a delete of a page and its recovery take from the vault, as `src/note/lifecycle` reads it, and keep the
one file that such a save places.

The engine opens no file of the vault. So this process says what stands on the disk, which rules of a path or of a page
speak against the save, and which pages link to the page, by the functions that Python's own save asks. It writes the side
file of a page that goes to the bin into a temporary beside its place, and names it after the core's commit
(`vault_store.binaries.relocated`): a refused save leaves nothing, and a kill leaves the intent that the projector ends.

``asked`` is None wherever Python refuses the call or does more than the engine knows. Python then words the answer.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import unicodedata
from collections.abc import Callable, Iterator, Mapping
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import (
    access,
    compiled_history,
    delete_file,
    entity_recurrence,
    extraction_parts,
    index_paths,
    kbdir,
    layout,
    originals,
    preserve,
    recover_from_trash,
    reserved_paths,
    save_protocol,
    save_state_move,
    source_custody,
    trash_metadata,
    vault,
    writer_lease,
)
from .collection_store import authority
from .governance import lifecycle, raw_protection
from .vault_store import availability, binaries, ownership, read, sensitivity_lineage, targets

if TYPE_CHECKING:
    from .save_protocol import SaveReply

logger = logging.getLogger(__name__)

#: How long an answered save waits for the turn to end its intent. Without it the projector ends the intent.
_TURN_SECONDS = 0.5
DELETE, RECOVER = "files.delete", "files.recover"


class _Python(Exception):
    """Python refuses the call or does more for it than the engine knows, so Python serves it."""


#: What the engine reads of one call, and the file that waits for its commit.
_Asked = tuple[dict[str, Any], binaries.Placement | None]


@dataclass
class Placed:
    """The state of one call. After the save, ``left`` names the file that did not get its name."""

    state: dict[str, Any]
    left: list[str] = field(default_factory=list)

    def told(self, reply: SaveReply) -> SaveReply:
        """The reply with Python's warning about each file that stayed: the core answered before the rename."""
        if not self.left or reply.terminal is None:
            return reply
        warnings = [f"{rel}: {binaries.LEFT}" for rel in self.left]
        leaf = reply.terminal["leaf_result"]
        terminal = {
            **reply.terminal, "warnings_count": reply.terminal["warnings_count"] + len(warnings),
            "leaf_result": {**leaf, "warnings": [*leaf["warnings"], *warnings]},
        }
        return replace(reply, terminal=terminal)


def is_asked(call: Mapping[str, Any]) -> bool:
    """Whether the call takes a page into the bin or out of it."""
    return call.get("operation") in (DELETE, RECOVER)


@contextmanager
def placed(
    vault_root: Path, call: Mapping[str, Any], unplaced: Callable[[BaseException], Exception],
) -> Iterator[Placed]:
    """The state for ``call``, whose body asks the core and raises when the core did not save.

    A fault before the body is ``unplaced``'s to turn into what the caller gets: nothing was asked and nothing placed.
    """
    root = Path(vault_root).resolve()
    with ExitStack() as held:
        waiting = None
        try:
            stated, placement = _stated(root, call)
            if placement is not None:
                waiting = held.enter_context(place_side_file(root, placement))
                stated["asked"]["placed"] = {
                    "temporary": waiting.temporary, "destination": placement.dst, "text": placement.data.decode("utf-8"),
                }
        except save_protocol.FAILED as error:  # the caller names it
            raise unplaced(error) from None
        kept = Placed(stated)
        yield kept
    if waiting is not None:
        kept.left.extend(waiting.left)


@dataclass
class Waiting:
    """A file whose bytes wait in ``temporary`` for the core's commit. Afterwards, ``left`` names it if it did not get its
    name."""

    temporary: str
    left: list[str] = field(default_factory=list)


@contextmanager
def place_side_file(root: Path, placement: binaries.Placement) -> Iterator[Waiting]:
    """Put the finished file of a save into the vault, around the core's commit. The core itself writes no file there.

    The body asks the core. When it raises, the file goes, unless the store says that the commit stands.
    """
    writer = availability.page_writer(root)
    with read.snapshot(root) as view:
        relocation = binaries.plan(view, (), (placement,))
    with ExitStack() as held:
        moved = held.enter_context(binaries.relocated(root, relocation, writer))
        (move,) = moved.binary_moves
        waiting = Waiting(move.src)
        yield waiting
        with ExitStack() as turn:
            try:
                turn.enter_context(writer_lease.active_manager().projection_guard(
                    root, operation="manage_memory_file", holder_kind="command", acquire_seconds=_TURN_SECONDS))
            except Exception:  # noqa: BLE001 - the save stands: the file gets its name, and the projector ends the intent
                logger.debug("no turn to end the intent of a placed file", exc_info=True)
            held.close()
    waiting.left.extend(moved.left)


def _stated(root: Path, call: Mapping[str, Any]) -> tuple[dict[str, Any], binaries.Placement | None]:
    """What the engine reads of ``call``, and the file that it needs placed.

    The time is read once here, because the place in the bin and the side file both hold it.
    """
    now, arguments = dt.datetime.now(), call.get("arguments")
    read_call = _delete if call["operation"] == DELETE else _recover
    asked, placement = None, None
    try:
        if isinstance(arguments, Mapping):
            asked, placement = read_call(root, arguments, now)
    except (_Python, vault.VaultPathError, delete_file.DeleteFileError, recover_from_trash.RecoverError, lifecycle.LifecycleError,
            reserved_paths.ReservedPathLeafError, OSError, ValueError):
        # Python meets the same fault again and words it.
        logger.debug("the save core is not told of this call's page", exc_info=True)
    return {
        "folder": _folder(),
        "suffix": trash_metadata.METADATA_SUFFIX,
        "companion": preserve.MARKDOWN_NOTES_SUFFIX,
        "claims": sensitivity_lineage.claim_rules(root).digest(),
        "is_vault_wide": layout.of(root) is layout.Layout.ROOT,
        "tier": access.TIER_READ_WRITE,
        "now": now.isoformat(),
        "asked": asked,
    }, placement


def _folder() -> str:
    return f"{kbdir.managed_join(trash_metadata.TRASH_SUBPATH)}/"


def _require(holds: bool) -> None:
    if not holds:
        raise _Python


def _ordinary(root: Path, rel: str) -> None:
    """Refuse a path that Python refuses, or for which it does more than it does for a page of the vault's own."""
    _require(save_state_move.is_place_of_a_page(root, rel) and rel.endswith(".md"))
    _require(Path(rel).name.casefold() not in index_paths.SKIP_MARKDOWN_NAMES)  # every save writes them, or lists pages there
    _require(not rel.startswith(entity_recurrence.entities_prefix()))
    _require(not ownership.is_schema_overlay(rel) and not raw_protection.marked(rel))
    _require(not rel.startswith(f"{compiled_history.history_root()}/"))
    _require(not vault.in_append_only_tree(rel) and not vault.in_curated_tree(rel))
    authority.refuse_view_paths(root, (rel,), vault.VaultPathError)
    lifecycle.assert_not_protected(root, rel)
    # Any policy or tombstone: Python keeps a receipt around the move.
    _require(lifecycle._governs_nothing(root) and not lifecycle.tombstoned_paths(root))  # noqa: SLF001


def _whole(root: Path, view: read.StoreSnapshot, rel: str, fields: Mapping[str, Any]) -> None:
    """Refuse a page that is one of several files: with parts, or bound to an original."""
    parts = extraction_parts.folder_for(Path(rel)).as_posix()
    _require(not view.holds_below(parts) and not (root / parts).exists())
    _require(originals.note_original(fields) is None and "stored_object" not in fields)


def _delete(root: Path, arguments: Mapping[str, Any], now: dt.datetime) -> _Asked:
    """`delete_file._delete_file_local` up to its commit, for one page of the store."""
    with read.request_snapshot(root), read.snapshot(root) as view:
        _path, rel = targets.resolve_existing(root, arguments["path"])
        # The engine reads no name that Unicode writes in two ways. It says so only after the side file has been placed.
        _require(all(unicodedata.is_normalized("NFKC", name) for name in (str(arguments["path"]), rel)))
        _require(not rel.startswith(_folder()))
        _ordinary(root, rel)
        # A folder may have the name of a page.
        _require(not (root / rel).is_dir() and not view.holds_below(rel))
        page = view.page(rel)
        _require(page is not None)
        text = page.body.decode("utf-8")
        _require(source_custody.erase_refusal_at(root, rel) is None)
        fields = vault.parse_frontmatter(text)[0]
        _whole(root, view, rel, fields)
        _require(_has_words_for_keys(fields))
        _require(originals.digest_addressed(root, rel[:-3]) is None)

        checks = targets.inbound_links(root, [rel], governed=True)
        links = targets.visible_links(root, checks)[rel]
        bases = {path: view.page_meta(path) for path in {link.path for link in links}}
        folder = (root / delete_file.planned_trash_path(root, rel, now)).parent
        stated = {
            "path": rel,
            "sha256": page.meta.sha256,
            "links": [
                {**link.as_dict(),
                 "base": None if (held := bases[link.path]) is None else [held.revision, held.sha256]}
                for link in links
            ],
            "linked_from": sorted(checks[rel].bound),
            "taken": sorted(vault.relative_posix(entry, root) for entry in folder.iterdir()
                            if entry.name.startswith(f"{now:%H%M%S}-")) if folder.is_dir() else [],
            "placed": None,
            "stored_links": "{}",
        }
        # A page that nobody imported yet has no row that the commit could bind.
        _require(all(held is not None for held in bases.values()))
        expected = _expected(arguments.get("expected_dead_inbound"))
        ignored = [link for link in links if link.path in expected]
        left = [link for link in links if link.path not in expected]
        flags = {name: arguments.get(name, False) for name in ("force_orphan", "force_superseded")}
        if left and not flags["force_orphan"] or fields.get("superseded_by") and not flags["force_superseded"] \
                or arguments.get("confirm") is not True:
            return stated, None  # Python refuses it, so there is nothing to place

        # As text, because the engine reads a state without the order of its keys, and the answer has them in Python's.
        stated["stored_links"] = json.dumps(
            delete_file._stored_links_before_delete(root, (rel,), original=rel), ensure_ascii=False)  # noqa: SLF001
        place = delete_file.free_trash_path(
            root / delete_file.planned_trash_path(root, rel, now), lambda slot: _is_taken(root, slot))
        data = delete_file._trash_metadata_bytes(  # noqa: SLF001
            rel, now, links, ignored, left, fm=fields, allow_curated=False, **flags)
    meta = f"{vault.relative_posix(place, root)}{trash_metadata.METADATA_SUFFIX}"
    return stated, binaries.Placement(meta, data)


def _has_words_for_keys(value: Any) -> bool:
    """Whether every key in a header is a text. The engine reads no other one."""
    if isinstance(value, Mapping):
        return all(isinstance(key, str) and _has_words_for_keys(held) for key, held in value.items())
    return not isinstance(value, list) or all(map(_has_words_for_keys, value))


def _is_taken(root: Path, slot: Path) -> bool:
    rel = vault.relative_posix(slot, root)
    return targets.holds(root, rel) or read.holds_case_key(root, rel)


def _expected(paths: Any) -> set[str]:
    """The pages whose links the caller expects to break, by the paths that Python makes of them."""
    plain = (str(path).strip().replace("\\", "/").lstrip("/") for path in paths or ())
    return {kbdir.managed_form(path if path.endswith(".md") else f"{path}.md") for path in plain}


def _recover(root: Path, arguments: Mapping[str, Any], _now: dt.datetime) -> _Asked:
    """`recover_from_trash._recover_in_store` up to its preflight, for one page of the store."""
    target = arguments.get("trash_path") or arguments.get("path")
    with read.request_snapshot(root), read.snapshot(root) as view:
        entry, rel = targets.resolve_existing(root, target)
        _require(rel.startswith(_folder()) and rel.endswith(".md"))
        _require(not view.holds_below(rel) and not (root / rel).is_dir())
        page = view.page(rel)
        _require(page is not None)
        recover_from_trash._refuse_reference_companion(page.body)  # noqa: SLF001
        side, meta, _guard, _proof, text, _identity = recover_from_trash._read_sidecar(root, entry)  # noqa: SLF001
        side_rel = vault.relative_posix(side, root)
        held = view.binary(side_rel)
        # Python removes a side file that the store does not know by itself, after the commit.
        _require(text is not None and held is not None)
        _place, restored, _curated = recover_from_trash._restore_destination(  # noqa: SLF001
            root, restore_path=arguments.get("restore_path"), meta=meta, sidecar_name=side.name, allow_curated=False,
            fold=False, page=True, identity=recover_from_trash._page_identity(page.body),  # noqa: SLF001
        )
        recover_from_trash._admit_publication(root, restored, page.body)  # noqa: SLF001
        _ordinary(root, restored)
        _whole(root, view, rel, vault.parse_frontmatter(page.body.decode("utf-8"))[0])
        targets.refuse_crossing("recover_from_trash", [(rel, restored)])
        # The commit moves a file on the disk aside only where it knows it.
        _require(not recover_from_trash._restore_taken(root, "file", restored))  # noqa: SLF001
    return {
        "path": rel,
        "restored": restored,
        "sha256": page.meta.sha256,
        "side": {"path": side_rel, "text": text, "base": [held.revision, held.sha256]},
    }, None

"""Prepare canonical and file-owned collection declarations for an offline layout move."""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from sqlite3 import Connection
from typing import TYPE_CHECKING

from .. import held_fs, kbdir, layout, structured_collections, vault
from ..cli_ops import OpError
from ..collection_store import authority, chain, views
from ..collection_store.writer import CollectionWriter
from ..vault_store import projector
from . import disk_entries, repoint, reverse_links
from .links import LinkEdit
from .pointers import PointerEdit

if TYPE_CHECKING:
    from .plan import RelayoutPlan


@dataclass(frozen=True, slots=True)
class ManifestMove:
    before: structured_collections.CollectionManifest
    after: structured_collections.CollectionManifest
    body: bytes
    inverse: tuple[repoint.TextEdit, ...]
    link_image: dict | None


@dataclass(frozen=True, slots=True)
class Transfer:
    manifests: tuple[ManifestMove, ...]
    projections: Mapping[str, str]
    marker: dict
    previous_sha256: str
    previous_head: tuple[int, str | None]
    retained_marker: str | None = None

    def commit(
        self, writer: CollectionWriter, source: kbdir.Managed, destination: kbdir.Managed, reason: str,
    ) -> tuple[str, ...]:
        raw = authority.read_marker(writer.root, layout=source.layout)
        if raw is None or hashlib.sha256(raw).hexdigest() != self.previous_sha256:
            raise OpError("RELAYOUT_COLLECTION_MARKER_CHANGED", "Run relayout --plan again against the collection marker.")
        require_marker_destination(writer.root, destination.layout, self.retained_marker)
        if chain.recorded_head(writer.connection) != self.previous_head:
            raise OpError("RELAYOUT_COLLECTION_STORE_CHANGED", "Run relayout --plan again against the collection store.")
        stage(writer, self.manifests, self.projections, self.marker, destination, reason=reason)
        return tuple(path for (path,) in writer.connection.execute(
            "SELECT path FROM projection_state WHERE state = 'pending' ORDER BY path",
        ))


def prepare(
    root: Path, connection: Connection, previous: dict, target: dict, moved: Mapping[str, str], *,
    source: kbdir.Managed, destination: kbdir.Managed, history: Mapping[str, dict],
    link_edits: Sequence[LinkEdit] = (),
) -> tuple[ManifestMove, ...]:
    """Prove that the new declarations route the same collections through the new paths."""
    moves = []
    links: dict[str, list[LinkEdit]] = defaultdict(list)
    for edit in link_edits:
        links[edit.page].append(edit)
    for old_entry, new_entry in zip(previous["collections"], target["collections"], strict=True):
        before, text = authority.require_selected(connection, previous, old_entry, root=root, managed=source)
        prior = history.get(before.collection_id, {})
        restore = repoint.scalar_edits(prior.get("scalar_positions", ()), prior.get("inverse_edits", ()))
        after, body, inverse = _rewrite(
            root, before, text.encode(), new_entry["manifest_path"], new_entry["source_path"], destination, moved,
            links=links[before.path], restore=restore,
        )
        image = reverse_links.capture(body, [edit.start for edit in links[before.path]], inverse) if links[before.path] else None
        moves.append(ManifestMove(before, after, body, inverse, image))
    return tuple(moves)


def stage(
    writer: CollectionWriter, manifests: Sequence[ManifestMove], projections: Mapping[str, str],
    marker: dict, managed: kbdir.Managed, *, reason: str,
) -> None:
    """Stage the admitted collection moves in the same store transaction as the layout record."""
    if not writer.handle._owns_transaction or writer._publication is not None:
        raise RuntimeError("relayout collection writes need the offline vault store transaction")
    writer.handle.require_write_authority()
    root = Path(writer.root)
    batch = views.PublicationBatch(writer, defer_physical=True)
    writer._publication = batch
    try:
        with writer._authorization():
            writer._preflight_views(move.before.path for move in manifests)
            if batch.pending:
                raise OpError("RELAYOUT_PROJECTION_QUEUED", "Finish settling the collection manifests before relayout.")
            views.rekey_layout_paths(writer, projections)
            for move in manifests:
                batch.move_captured(move.before.path, move.after.path)
                writer._revise_layout_manifest(move.before, move.after, move.body.decode(), why=reason, managed=managed)
            for entry in marker["collections"]:
                authority.require_selected(writer.connection, marker, entry, root=root, managed=managed)
            authority.require_projection_ownership(writer.connection, marker, root=root, managed=managed)
            for guard, publication in tuple(batch.guards.values()):
                writer._recheck_guard(guard, publication=publication)
    finally:
        writer._publication = None
        batch.close()


def _rewrite(
    root: Path, before: structured_collections.CollectionManifest, data: bytes, path: str, source: str,
    managed: kbdir.Managed, moved: Mapping[str, str], *, links: Sequence[LinkEdit] = (),
    pointers: Sequence[PointerEdit] = (), restore: Mapping[repoint.Locator, repoint.TextEdit] | None = None,
) -> tuple[structured_collections.CollectionManifest, bytes, tuple[repoint.TextEdit, ...]]:
    edits, expected_templates = _scalars(root, before, data, path, source, managed, moved, restore or {})
    body, inverse = repoint.prepare(
        before.path, data, links=links, pointers=pointers, scalars=edits, restore=restore,
    )
    after = structured_collections.parse_manifest_bytes(root, path, body, managed=managed)
    if after.storage != replace(before.storage, source=source):
        raise OpError("RELAYOUT_COLLECTION_SOURCE", f"Fix storage.source in {before.path} before relayout.")
    if after.templates != expected_templates:
        raise OpError("RELAYOUT_COLLECTION_TEMPLATE", f"Resolve the template paths in {before.path} before relayout.")
    return after, body, inverse


def _scalars(
    root: Path, before: structured_collections.CollectionManifest, data: bytes, path: str, source: str,
    managed: kbdir.Managed, moved: Mapping[str, str], restore: Mapping[repoint.Locator, repoint.TextEdit],
) -> tuple[list[repoint.ScalarEdit], tuple[structured_collections.TemplateSpec, ...]]:
    fields, _, _ = vault.parse_frontmatter(data.decode(), strict=True)
    restored = repoint.restored_values(data, restore)
    expected_templates = tuple(
        replace(template, path=moved.get(template.path, _destination(template.path, managed)))
        for template in before.templates
    )
    edits = []

    def select(locator: repoint.Locator, authored: str, expected: str, field: str, *, in_layer: bool = False) -> None:
        for value in (restored.get(locator), authored, expected):
            if value is None:
                continue
            try:
                resolved = structured_collections._vault_relative_path(root, path, value, field, managed, in_layer=in_layer)
            except structured_collections.CollectionError:
                continue
            if resolved == expected:
                if value != authored:
                    edits.append(repoint.ScalarEdit(locator, authored, value))
                return
        raise OpError("RELAYOUT_COLLECTION_PATH", f"Resolve {field} in {before.path} before relayout.")

    select(("storage", "source"), fields["storage"]["source"], source, structured_collections.STORAGE_SOURCE_FIELD, in_layer=True)
    for index, (declared, expected) in enumerate(zip(fields.get("templates") or (), expected_templates, strict=True)):
        select(("templates", index, "path"), declared["path"], expected.path, "templates.path")
    return edits, expected_templates


def _destination(path: str, managed: kbdir.Managed) -> str:
    below = kbdir.managed_relative(path, layout=kbdir.Layout.NESTED)
    return kbdir.managed_join(below, layout=managed.layout)


def _manifest_path(path: str, source: kbdir.Layout, target: kbdir.Layout) -> str | None:
    below = kbdir.managed_split(path, layout=source)
    if not below or below.rsplit("/", 1)[-1] != structured_collections.MANIFEST_FILENAME:
        return None
    if not layout.in_collection_layer(below):
        return None
    return kbdir.managed_join(below, layout=target)


def plan_pointers(
    root: Path, path: str, data: bytes, source: kbdir.Managed, destination: kbdir.Managed,
    moved: Mapping[str, str], history: dict, prior_path: str | None,
) -> list[PointerEdit]:
    """Use the collection writer's declaration rules to preview each changed path field."""
    target = _manifest_path(path, source.layout, destination.layout)
    if target is None:
        return []
    before = structured_collections.parse_manifest_bytes(root, path, data, managed=source)
    prior = history.get("collection_authority", {}).get("manifests", {}).get(before.collection_id)
    if prior is None:
        prior = history.get("file_manifests", {}).get(prior_path, {})
    restore = repoint.scalar_edits(prior.get("scalar_positions", ()), prior.get("inverse_edits", prior.get("inverse", ())))
    edits, _ = _scalars(root, before, data, target, _destination(before.storage.source, destination), destination, moved, restore)
    # The plan refuses here what the apply would: a rewritten declaration must read back as planned.
    repoint.prepare(path, data, links=(), pointers=(), scalars=edits, restore=restore)
    return [
        PointerEdit(path, ".".join(map(str, edit.locator)), edit.old, edit.new, locator=edit.locator) for edit in edits
    ]


def rendered_histories(root: Path, managed: kbdir.Managed, paths: Iterable[str]) -> frozenset[str]:
    """The pages among `paths` that hold the history of a collection in the store.

    The store renders them again after the move, with each link at its new path, and nobody else can edit them.
    """
    marker = authority.read_marker(root, layout=managed.layout)
    if marker is None:
        return frozenset()
    return authority.history_pages(authority.parse_marker(root, marker, managed=managed), paths)


def prepare_files(root: Path, draft: RelayoutPlan, previous: dict | None, target: kbdir.Managed, history: dict) -> dict:
    """Record the exact rewrites of manifests whose files own the declarations."""
    links: dict[str, list[LinkEdit]] = defaultdict(list)
    pointers: dict[str, list[PointerEdit]] = defaultdict(list)
    for edit in draft.collection_links.edits:
        links[edit.page].append(edit)
    for pointer in draft.pointers.edits:
        pointers[pointer.page].append(pointer)
    edits = {}
    with held_fs.acquire(projector.anchor(root)).require() as fs:
        for old, new in draft.moved.items():
            target_path = _manifest_path(old, draft.current, target.layout)
            if target_path is None or (previous is not None and authority.owned_entry(root, previous, old) is not None):
                continue
            if new != target_path:
                raise OpError("RELAYOUT_COLLECTION_PATH", f"Keep {old} within its collection before relayout.")
            observed = disk_entries.observe_page(fs, old)
            assert observed.body is not None
            before = structured_collections.parse_manifest_bytes(root, old, observed.body)
            source = _destination(before.storage.source, target)
            prior = history.get("file_manifests", {}).get(draft.restored_from.get(old), {})
            restore = repoint.scalar_edits(prior.get("scalar_positions", ()), prior.get("inverse", ()))
            _, body, inverse = _rewrite(
                root, before, observed.body, new, source, target, draft.moved,
                links=links[old], pointers=pointers[old], restore=restore,
            )
            if inverse:
                link_image = reverse_links.capture(body, [edit.start for edit in links[old]], inverse) if links[old] else None
                edits[old] = {
                    "previous_sha256": observed.sha256,
                    "target_sha256": hashlib.sha256(body).hexdigest(),
                    "inverse": [asdict(edit) for edit in inverse],
                    "scalar_positions": repoint.scalar_positions(body, inverse),
                    "link_image": link_image,
                }
    return edits


def _installed_path(fs: held_fs.HeldFilesystem, old: str, source: kbdir.Layout, target: kbdir.Layout) -> str:
    path = _manifest_path(old, source, target)
    if path is None or projector.witness(fs, old) is not None:
        raise OpError("RELAYOUT_COLLECTION_PATH", f"Finish moving the collection layer containing {old}.")
    return path


def install_files(
    root: Path, source: kbdir.Layout, target: kbdir.Layout, edits: dict, check: Callable[[], None],
) -> None:
    """Publish the journaled edits after moving the collection layers, or recognise their replay."""
    with held_fs.acquire(projector.anchor(root)).require() as fs:
        for old, change in edits.items():
            path = _installed_path(fs, old, source, target)
            disk_entries.install_page(fs, root, path, change, check)


def verify_files(root: Path, source: kbdir.Layout, target: kbdir.Layout, edits: dict) -> int:
    """Check that each file-owned declaration still has its exact planned bytes."""
    with held_fs.acquire(projector.anchor(root)).require() as fs:
        for old, change in edits.items():
            path = _installed_path(fs, old, source, target)
            if disk_entries.observe_page(fs, path).sha256 != change["target_sha256"]:
                raise OpError("RELAYOUT_BYTES_CHANGED", f"{path} differs from the planned collection manifest.")
    return len(edits)


def require_marker_destination(root: Path, target: kbdir.Layout, retained: str | None = None) -> None:
    raw = authority.read_marker(root, layout=target)
    if raw is not None and hashlib.sha256(raw).hexdigest() != retained:
        path = authority.marker_path(root, layout=target).relative_to(root).as_posix()
        raise OpError("RELAYOUT_DISK_COLLISION", f"Move the existing {path} before relayout.")


def install_authority(
    root: Path, source: kbdir.Layout, target: kbdir.Layout, expected: str,
    marker: dict, check: Callable[[], None], *, retained: str | None = None,
) -> None:
    """Publish the proved target marker while retaining the source marker for older builds."""
    old = authority.marker_path(root, layout=source).relative_to(root).as_posix()
    new = authority.marker_path(root, layout=target).relative_to(root).as_posix()
    body = _marker_bytes(marker)
    with held_fs.acquire(projector.anchor(root)).require() as fs:
        source_file = projector.observe(fs, old)
        if source_file is None or source_file.sha256 != expected:
            raise OpError("RELAYOUT_COLLECTION_MARKER_CHANGED", f"Restore the proven marker at {old}.")

        def check_source() -> None:
            check()
            if projector.witness(fs, old) != source_file.version:
                raise OpError("RELAYOUT_COLLECTION_MARKER_CHANGED", f"Restore the proven marker at {old}.")

        current = projector.observe(fs, new, keep_body=True)
        if current is None:
            projector._publish(fs, new, body, None, check_source, rename_new=True)
        else:
            if current.identity.link_count != 1 or projector.witness(fs, new) != current.version:
                raise OpError("RELAYOUT_DISK_COLLISION", f"Move the existing {new} before relayout.")
            if current.body != body:
                if current.sha256 != retained:
                    raise OpError("RELAYOUT_DISK_COLLISION", f"Move the existing {new} before relayout.")
                projector._publish(fs, new, body, current, check_source)
        check_source()
    held_fs.flush_directory_path((root / new).parent).require()


def _marker_bytes(marker: dict) -> bytes:
    return json.dumps(marker, sort_keys=True, separators=(",", ":")).encode()


def recover_authority(root: Path, conn: Connection, source: kbdir.Layout, target: kbdir.Managed, audit: dict) -> dict:
    """Prove the journaled collection transfer against both its source marker and its committed rows."""
    previous_raw = authority.read_marker(root, layout=source)
    if previous_raw is None or hashlib.sha256(previous_raw).hexdigest() != audit["previous_sha256"]:
        raise OpError("RELAYOUT_COLLECTION_MARKER_CHANGED", (
            f"Restore {authority.marker_path(root, layout=source).relative_to(root).as_posix()} from the vault tree of "
            "before the relayout, then run the same command again."
        ))
    previous = authority.parse_marker(
        root, previous_raw, managed=kbdir.Managed(source, tuple(audit["previous_unmanaged"])),
    )
    expected = authority.relayout_marker(previous, source, target.layout)
    marker = authority.parse_marker(root, _marker_bytes(audit["target"]), managed=target)
    if marker != expected:
        raise OpError(
            "RELAYOUT_COLLECTION_MARKER_CHANGED",
            f"The store holds another collection marker for this relayout. {disk_entries.RESTORE_IT}",
        )
    _require_revision_chain(conn, audit["previous_head"], len(marker["collections"]))
    for entry in marker["collections"]:
        authority.require_selected(conn, marker, entry, root=root, managed=target)
    authority.require_projection_ownership(conn, marker, root=root, managed=target)
    return marker


def _require_revision_chain(current: Connection, previous: Sequence, count: int) -> None:
    before_seq, before_head = previous
    try:
        after_seq, _ = chain.verify_store_chain_range(current, before_seq, before_head)
    except chain.StoreChainError as error:
        raise OpError(
            "RELAYOUT_COLLECTION_HISTORY_CHANGED", f"The collection history is damaged. {disk_entries.RESTORE_IT}",
        ) from error
    if after_seq != before_seq + count:
        raise OpError(
            "RELAYOUT_COLLECTION_HISTORY_CHANGED",
            f"The collection history changed during the relayout. {disk_entries.RESTORE_IT}",
        )


def authority_installed(root: Path, target: kbdir.Layout, marker: dict, *, retained: str | None = None) -> bool:
    raw = authority.read_marker(root, layout=target)
    if raw is None or hashlib.sha256(raw).hexdigest() == retained:
        return False
    if raw != _marker_bytes(marker):
        path = authority.marker_path(root, layout=target).relative_to(root).as_posix()
        raise OpError("RELAYOUT_DISK_COLLISION", f"Move the existing {path} before relayout.")
    return True


def require_authority(root: Path, managed: kbdir.Managed, target: dict) -> dict:
    marker = authority.parse_marker(root, _marker_bytes(target), managed=managed)
    if authority.read_marker(root, layout=managed.layout) != _marker_bytes(marker):
        raise OpError("RELAYOUT_COLLECTION_MARKER_CHANGED", "Restore the proved destination collection marker.")
    return marker


def verify_revisions(root: Path, saved: Connection, current: Connection, managed: kbdir.Managed, audit: dict) -> int:
    """Verify the exact new declaration and its unchanged predecessor against the source backup."""
    marker = require_authority(root, managed, audit["target"])
    before_seq, before_head = audit["previous_head"]
    if chain.recorded_head(saved) != (before_seq, before_head):
        raise OpError("RELAYOUT_BACKUP_STALE", "Supply the collection store backup from before the relayout.")
    _require_revision_chain(current, (before_seq, before_head), len(marker["collections"]))
    for entry in marker["collections"]:
        cid = entry["collection_id"]
        change = audit["manifests"][cid]
        version = change["previous_version"]
        old = saved.execute(
            "SELECT manifest_text, manifest_hash FROM collection_manifests WHERE collection_id = ? AND manifest_version = ?",
            (cid, version),
        ).fetchone()
        retained = current.execute(
            "SELECT manifest_text, manifest_hash FROM collection_manifests WHERE collection_id = ? AND manifest_version = ?",
            (cid, version),
        ).fetchone()
        active = current.execute("SELECT manifest_version FROM collections WHERE collection_id = ?", (cid,)).fetchone()
        if old is None or old != retained or old[1] != change["previous_sha256"] or active != (version + 1,):
            raise OpError("RELAYOUT_COLLECTION_HISTORY_CHANGED", f"Recover the collection history for {entry['manifest_path']}.")
        after, text = authority.require_selected(current, marker, entry, root=root, managed=managed)
        inverse = tuple(repoint.TextEdit(**edit) for edit in change["inverse_edits"])
        expected = repoint.apply_inverse_plan(change["previous_path"], old[0].encode(), inverse)
        if text.encode() != expected or after.manifest_version.hash != change["target_sha256"]:
            raise OpError("RELAYOUT_BYTES_CHANGED", f"{after.path} differs from the planned collection declaration.")
    authority.require_projection_ownership(current, marker, root=root, managed=managed)
    return len(marker["collections"])

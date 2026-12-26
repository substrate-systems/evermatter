"""Host-owned connector ceilings over the existing canonical Scope membership."""

from __future__ import annotations

import hashlib
import json
import os
import stat
import threading
from collections import Counter, OrderedDict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath
from typing import Any

from .. import (
    access,
    activation_manifest,
    find_corpus,
    reserved_paths,
    state_migration,
    state_paths,
)
from .. import structured_collections as collections
from ..cli_ops import target_unavailable
from ..kbdir import managed_join, managed_split, managed_state
from . import companions, membership, policy
from .decisions import Decision, decide
from .principal import OWNER_AUDIENCE, ClientBinding, RequestPrincipal, effective_principal

CONFIG_ENV = "EVERMATTER_CONNECTOR_BOUNDARY_CONFIG"
COMPATIBILITY_ID = state_migration.CONNECTOR_BOUNDARY_COMPATIBILITY_ID
DESCRIPTOR_ID = reserved_paths.CONNECTOR_BOUNDARY_DESCRIPTOR_ID
# This is a parser resource bound, not a limit on customer vocabulary.
_MAX_CONFIG_BYTES = 1_048_576


class BoundaryUnavailable(ValueError):
    """Invalid security configuration; the host must repair its configuration."""

    def __init__(self) -> None:
        super().__init__("connector content boundary is unavailable")


class RegistryStorageRefused(ValueError):
    """A page write to a vocabulary registry's own file or history, which only the schema tool changes."""

    def __init__(self, subject: str) -> None:
        super().__init__("WRITE_REFUSED: use the vocabulary registry to change this path")
        self.subject = subject

    def as_public_dict(self) -> dict[str, str]:
        # The code's shared remediation says to read the page and resend, which can never pass here.
        from .. import capabilities

        return {
            "code": "WRITE_REFUSED",
            "message": "use the vocabulary registry to change this path",
            "remediation": (
                f"Change these entries with {capabilities.active_tools_text('schema_memory', 'write')} "
                f"and subject \"{self.subject}\", and leave this file where it is."
            ),
        }


@dataclass(frozen=True, slots=True)
class Snapshot:
    revision: str
    default_denied_scope_ids: frozenset[str]
    clients: tuple[tuple[ClientBinding, frozenset[str]], ...]
    capture_paths: tuple[str, ...]
    vocabulary: dict | None = None
    writable: tuple[tuple[ClientBinding, frozenset[str]], ...] = ()

    def capture_folders(self) -> tuple[str, ...]:
        """Use the served layout for routing while retaining the authored requirement bytes."""
        from .. import layout

        return layout.read_selectors(self.capture_paths)

    def _denied_scopes(self, who: RequestPrincipal) -> frozenset[str]:
        # Private to `ceiling`: a reader that built a ceiling from this alone would drop the caller's read view.
        if who.administrative_ingress:
            return frozenset()
        if who.resolved and who.client_binding is not None and who.origin_session is not None:
            for binding, denied in self.clients:
                if binding == who.client_binding:
                    return denied
        return self.default_denied_scope_ids

    def writable_scopes(self, who: RequestPrincipal) -> frozenset[str]:
        """The scopes the matched client entry lets `who` write; none without an entry."""
        if who.resolved and who.client_binding is not None and who.origin_session is not None:
            for binding, writable in self.writable:
                if binding == who.client_binding:
                    return writable
        return frozenset()


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise BoundaryUnavailable()
        result[key] = value
    return result


def _scope_ids(value: object, compiled: policy.Policy) -> frozenset[str]:
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise BoundaryUnavailable()
    ids = frozenset(value)
    if len(ids) != len(value) or not ids <= compiled.scopes.keys():
        raise BoundaryUnavailable()
    return ids


def _capture_paths(value: object) -> tuple[str, ...]:
    if not isinstance(value, list) or any(not isinstance(path, str) for path in value):
        raise BoundaryUnavailable()
    for path in value:
        logical = PurePosixPath(path)
        if (not logical.parts or logical.is_absolute() or logical.as_posix() != path
                or ".." in logical.parts or "\\" in path
                or reserved_paths.classify_logical(path).disposition is not reserved_paths.PathDisposition.ORDINARY):
            raise BoundaryUnavailable()
    if len({collections._portable_path_key(path) for path in value}) != len(value):
        raise BoundaryUnavailable()
    return tuple(sorted(value))


_FileSignature = tuple[int, int, int, int, int] | None
# Keyed by vault and maintenance mode. An entry is reused only while every input
# keeps its stat signature: the configuration file, the requirement, the state
# manifest and the compiled policy. A refusal is never cached; it is re-decided
# each call. Least recently used entries go first, as in the governance store's
# sidecar cache: a service needs two entries for its one vault, and 64 keeps a
# multi-vault process warm without one entry for every vault root it ever saw.
_SNAPSHOTS_MAX = 64
_SNAPSHOTS: OrderedDict[tuple[str, bool], tuple[tuple, Snapshot | None]] = OrderedDict()
_SNAPSHOTS_LOCK = threading.Lock()
# Where the state manifest lives is placement: a function of the vault path and
# the placement environment, both in the key. Only its contents are evidence,
# and those are re-checked by stat signature on every call.
_MANIFEST_PATHS: dict[tuple, Path] = {}


def _file_signature(path: Path, *, follow: bool = True) -> _FileSignature:
    try:
        found = path.stat() if follow else path.lstat()
    except FileNotFoundError:
        return None
    # Size, both times, device and inode: an atomic replace changes the inode,
    # an in-place rewrite changes ctime, which no caller can set back.
    return (found.st_mtime_ns, found.st_ctime_ns, found.st_size, found.st_dev, found.st_ino)


def _manifest_location(root: Path) -> Path:
    key = (str(root), state_paths._placement_environment())
    found = _MANIFEST_PATHS.get(key)
    if found is None:
        found = state_migration._manifest_path(state_paths.vault_state_dir(root))
        _MANIFEST_PATHS[key] = found
    return found


def _configuration_signature(root: Path, configured: str) -> tuple:
    """The independent host inputs to the connector ceiling."""
    config = _file_signature(Path(configured)) if configured else None
    requirement = _file_signature(Path(root) / requirement_relative_path(), follow=False)
    manifest = _file_signature(_manifest_location(root))
    return configured, config, requirement, manifest


def forget() -> None:
    """Drop every snapshot this process holds, so the next question reads the configuration again."""
    with _SNAPSHOTS_LOCK:
        _SNAPSHOTS.clear()


def release_stamp(root: Path) -> tuple:
    return _configuration_signature(root, os.environ.get(CONFIG_ENV, "").strip())


def _input_signature(root: Path, configured: str) -> tuple:
    """Every input `_read_snapshot` decides from, without reading any of them."""
    configuration = _configuration_signature(root, configured)
    fingerprint = policy.load(root).fingerprint if configured else None
    return (*configuration, fingerprint)


def snapshot(root: Path, compiled: policy.Policy | None = None, *, maintenance: bool = False) -> Snapshot | None:
    """Read current host configuration; never infer authority from vault content.

    Invalid security state withholds content until the host repairs it. This
    costs connector availability, rather than exposing the protected corpus.
    Content admission asks once per path, so an unchanged answer is reused.
    """
    configured = os.environ.get(CONFIG_ENV, "").strip()
    try:
        fingerprint, current = state_paths.request_memo(
            "connector_boundary.snapshot", (str(root), maintenance, configured),
            lambda: _current_snapshot(root, configured, maintenance),
        )
    except (OSError, ValueError) as error:
        if isinstance(error, BoundaryUnavailable):
            raise
        state_paths.note_live_read()  # this read is outside the request's pinned host state
        return _read_snapshot(root, compiled, maintenance=maintenance)
    if compiled is not None and configured and compiled.fingerprint != fingerprint:
        raise BoundaryUnavailable()
    return current


def _current_snapshot(
    root: Path, configured: str, maintenance: bool,
) -> tuple[str | None, Snapshot | None]:
    signature = _input_signature(root, configured)
    key = (str(root), maintenance)
    with _SNAPSHOTS_LOCK:
        cached = _SNAPSHOTS.get(key)
    if cached is None or cached[0] != signature:
        cached = (signature, _read_snapshot(root, None, maintenance=maintenance))
    with _SNAPSHOTS_LOCK:
        _SNAPSHOTS[key] = cached
        _SNAPSHOTS.move_to_end(key)
        while len(_SNAPSHOTS) > _SNAPSHOTS_MAX:
            _SNAPSHOTS.popitem(last=False)
    return signature[-1], cached[1]


def _read_snapshot(
    root: Path, compiled: policy.Policy | None, *, maintenance: bool,
) -> Snapshot | None:
    configured = os.environ.get(CONFIG_ENV, "").strip()
    required = read_requirement(root)
    enrolled = COMPATIBILITY_ID in (state_migration.recorded_descriptor_ids(root) or ())
    if not configured:
        if required is not None or enrolled:
            raise BoundaryUnavailable()
        return None
    if enrolled and required is None and not maintenance:
        raise BoundaryUnavailable()
    try:
        path = Path(configured)
        if not path.is_absolute() or path.resolve().is_relative_to(Path(root).resolve()):
            raise BoundaryUnavailable()
        with path.open("rb") as stream:
            raw = stream.read(_MAX_CONFIG_BYTES + 1)
        if len(raw) > _MAX_CONFIG_BYTES:
            raise BoundaryUnavailable()
        data = json.loads(raw, object_pairs_hook=_object)
        # Version and field names are the closed configuration protocol.
        if (not isinstance(data, dict) or not {"version", "default_denied_scope_ids", "clients"} <= set(data)
                or set(data) - {"version", "default_denied_scope_ids", "clients", "capture_paths", "vocabulary"}):
            raise BoundaryUnavailable()
        if type(data["version"]) is not int or data["version"] != 1 or not isinstance(data["clients"], list):
            raise BoundaryUnavailable()
        active = policy.load(root)
        if compiled is not None and compiled.fingerprint != active.fingerprint:
            raise BoundaryUnavailable()
        compiled = active
        if compiled.blocked:
            raise BoundaryUnavailable()
        default = _scope_ids(data["default_denied_scope_ids"], compiled)
        capture_paths = _capture_paths(data.get("capture_paths", []))
        vocabulary = data.get("vocabulary", (required or {}).get("vocabulary"))
        if vocabulary is not None:
            from ..vocabulary import instances

            instances.validate(vocabulary, compiled)
            if not set(vocabulary["private"]) <= default:
                raise BoundaryUnavailable()
        if not default or required is not None and not set(required["protected_scopes"]) <= default:
            raise BoundaryUnavailable()
        residual = compiled.residual_scope_id
        if residual is not None and residual not in default:
            raise BoundaryUnavailable()
        if required is not None and not maintenance:
            active = policy.protective_scope_documents(compiled, frozenset(required["protected_scopes"]))
            if active != required["protected_scopes"]:
                raise BoundaryUnavailable()
            if set(required["protected_scopes"]) != default or list(capture_paths) != required["capture_paths"]:
                raise BoundaryUnavailable()
        clients = []
        writable_by_client = []
        seen = set()
        for item in data["clients"]:
            # nosemgrep: ep-word-set -- the closed field names of the host configuration schema; `writable_scope_ids` is optional.
            if (not isinstance(item, dict) or not {"issuer", "client_id", "denied_scope_ids"} <= set(item)
                    or set(item) - {"issuer", "client_id", "denied_scope_ids", "writable_scope_ids"}):
                raise BoundaryUnavailable()
            binding = ClientBinding(item["issuer"], item["client_id"])
            denied = _scope_ids(item["denied_scope_ids"], compiled)
            writable = _scope_ids(item.get("writable_scope_ids", []), compiled)
            if binding in seen or not denied <= default:
                raise BoundaryUnavailable()
            # A writable scope is exclusive to its client: it is outside the client's own denied set,
            # on a fenced client, never the residual scope, and denied to the default context. A writer
            # needs a default-closed vault: with no residual scope an unclassified page is open, and a
            # workflow record that names the writer's inbox pages would land in it.
            if writable and (residual is None or not denied or writable & denied or residual in writable
                             or not writable <= default):
                raise BoundaryUnavailable()
            seen.add(binding)
            clients.append((binding, denied))
            writable_by_client.append((binding, writable))
        for binding, writable in writable_by_client:
            for other, other_denied in clients:
                if other != binding and other_denied and not writable <= other_denied:
                    raise BoundaryUnavailable()
        return Snapshot(hashlib.sha256(raw + compiled.fingerprint.encode()).hexdigest(), default, tuple(clients),
                        capture_paths, vocabulary, tuple(writable_by_client))
    except (OSError, ValueError, TypeError, KeyError) as error:
        raise BoundaryUnavailable() from error


class ReadViewUndeclared(BoundaryUnavailable):
    """A call selected a read view that no scope of the active policy serves; every floor withholds."""


@dataclass(frozen=True, slots=True)
class Ceiling:
    """What the connector ceiling withholds from one caller: the scopes it denies, and under a read view the
    scope that a page must belong to. Built only by `ceiling`, so no reader can leave the view out."""

    denied: frozenset[str] = frozenset()
    #: The id of the scope that serves the caller's read view, or None without a view.
    view: str | None = None

    @property
    def restricts(self) -> bool:
        """Whether the ceiling can withhold anything; an empty ceiling with no view admits every page."""
        return bool(self.denied) or self.view is not None

    def admits(self, scopes: frozenset[str]) -> bool:
        return not self.denied.intersection(scopes) and (self.view is None or self.view in scopes)

    def key(self) -> tuple:
        """A stable, serializable key: the sorted denied scopes alone without a view, as before views existed."""
        denied = tuple(sorted(self.denied))
        return denied if self.view is None else (*denied, ("read_view", self.view))


_UNREAD = object()


def ceiling(root: Path, who: RequestPrincipal, compiled: policy.Policy | None = None, *,
            current: Snapshot | None | object = _UNREAD, view: bool = True) -> Ceiling:
    """The connector ceiling of `who`: the one way to read what it withholds. Raises `BoundaryUnavailable`.

    `view=False` reads it without the caller's read view, for the first write check of a view call
    (`write_ceiling`). `current` passes a snapshot the caller already read.
    """
    if current is _UNREAD:
        current = snapshot(root, compiled)
    if current is not None and not isinstance(current, Snapshot):
        # Anything else would deny nothing, so a wrong value would admit every page.
        raise TypeError(f"connector ceiling needs a Snapshot or None, not {type(current).__name__}")
    denied = current._denied_scopes(who) if current is not None else frozenset()
    if not view or who.read_view is None:
        return Ceiling(denied)
    from . import read_view

    state_paths.note_live_read()  # the view is served by the live policy
    active = compiled if compiled is not None else policy.load(Path(root))
    scope_id = None if active.blocked else read_view.serving_scope(active, who.read_view)
    if scope_id is None:
        raise ReadViewUndeclared()
    return Ceiling(denied, scope_id)


def _principal_identity(who: RequestPrincipal, current: Snapshot | None) -> tuple:
    # The read view sits before the revision, which readers take as the last element.
    return (who.client_binding, who.origin_session, who.administrative_ingress, who.read_view,
            current.revision if current is not None else None)


def cache_identity(root: Path, who: RequestPrincipal, compiled: policy.Policy | None = None) -> tuple:
    return _principal_identity(who, snapshot(root, compiled))


def release_view(root: Path, who: RequestPrincipal) -> tuple[tuple, bool]:
    """Read the connector revision and access decision from one host snapshot."""
    current = snapshot(root)
    try:
        open_ceiling = not ceiling(root, who, current=current).restricts
    except ReadViewUndeclared:
        open_ceiling = False
    return _principal_identity(who, current), open_ceiling


def ceiling_identity(root: Path, who: RequestPrincipal) -> tuple | None:
    """The ceiling's key (`Ceiling.key`); None when the ceiling cannot be read.

    Callers denied the same scopes under the same view see the same pages through the ceiling, whichever client or
    login they come by, so a value kept per reader that must follow what the reader sees can key on this and outlive
    a login.
    """
    try:
        return ceiling(root, who).key()
    except BoundaryUnavailable:
        return None


def admission_identity(root: Path, who: RequestPrincipal, compiled: policy.Policy | None = None) -> tuple:
    """Name the ceiling, configuration revision and registry assignment.

    `cache_identity` closes over the whole principal, one value per login. The
    floors read the principal only through `ceiling`, so callers with the same
    ceiling share verdicts under the same assignment.
    """
    current = snapshot(root, compiled)
    requirement = read_requirement(root)
    # Registry assignments can move an unchanged page into a different scope.
    assignment = json.dumps((requirement or {}).get("vocabulary"), sort_keys=True,
                            separators=(",", ":"), ensure_ascii=False)
    return (ceiling(root, who, compiled, current=current), current.revision if current is not None else None,
            assignment)


def unrestricted(root: Path, who: RequestPrincipal, *, report_unreadable: bool = False) -> bool:
    try:
        return not ceiling(root, who).restricts
    except BoundaryUnavailable:
        if report_unreadable:
            raise
        return False


def require_global_observation(root: Path) -> None:
    """Global usage checks cannot expose hidden contributors through save outcomes.

    A limited owner loses this operation until an admitted projection exists;
    ordinary owner identity and point-write authority remain separate.
    """
    from .principal import effective_principal

    if not unrestricted(root, effective_principal()):
        raise ValueError("GOVERNANCE_OPERATION_UNAVAILABLE: global observation is unavailable")


#: A connector input that cannot be read decides nothing; its caller withholds.
UNDECIDED = (BoundaryUnavailable, membership.MembershipUnresolved, OSError)


def decide_scopes(root: Path, who: RequestPrincipal, scope_ids, *, compiled: policy.Policy,
                   mutation: bool = False, capture: frozenset[str] | None = None, strict: bool = False) -> Decision:
    """The connector ceiling over ``scope_ids``; ``capture`` is the subject's ``capture_membership``.

    ``strict`` raises the ``UNDECIDED`` error instead, for a caller that must not remember the withholding.
    """
    try:
        scope_ids = frozenset(scope_ids)
        bound = ceiling(root, who, compiled)
        if mutation and (ceiling_refuses(root, who, scope_ids) or capture_refuses(scope_ids, capture, compiled=compiled)):
            return Decision(policy.DISCLOSURE_MIN)
        return Decision(policy.DISCLOSURE_MAX if bound.admits(scope_ids) else policy.DISCLOSURE_MIN)
    except UNDECIDED:
        if strict:
            raise
        return Decision(policy.DISCLOSURE_MIN)


def ceiling_refuses(root: Path, who: RequestPrincipal, scope_ids) -> bool:
    """Whether the write ceiling refuses ``who`` a write to a subject in ``scope_ids``. Raises one of ``UNDECIDED``."""
    # Canonical SQL subjects need the same write ceiling without relying on a projected file's existence.
    ceiling = write_ceiling(root, who)
    return ceiling is not None and not _writable(ceiling, frozenset(scope_ids))


def capture_refuses(scope_ids, capture: frozenset[str] | None, *, compiled: policy.Policy) -> bool:
    """Whether a capture folder refuses a write to a subject in ``scope_ids``; ``capture`` is its ``capture_membership``.

    A capture page keeps the placement membership its path gives. Class membership follows the item and can
    still restrict its disclosure.
    """
    return capture is not None and frozenset(scope_ids) - compiled.class_scope_ids != capture


def write_follows_read(root: Path, who: RequestPrincipal, path: str, compiled: policy.Policy) -> bool:
    """Whether `decide_scopes` decides ``who``'s write to a subject at ``path`` as it decides the read, whatever its scopes."""
    try:
        return write_ceiling(root, who) is None and capture_membership(root, path, compiled) is None
    except UNDECIDED:
        return False


def capture_membership(root: Path, path: str, compiled: policy.Policy) -> frozenset[str] | None:
    """The membership a write to a subject at ``path`` must keep, or None outside every capture folder.

    A capture page keeps exactly the membership its path gives. Raises one of ``UNDECIDED``.
    """
    current = snapshot(root, compiled)
    if current is None or _capture_destination(current, path) is None:
        return None
    return frozenset(membership.evaluate_path_selectors(Path(root), path, compiled))


#: An admission that cannot be decided withholds the path.
_ADMISSION_REFUSALS = (*UNDECIDED, reserved_paths.ReservedPathLeafError)


def permits(root: Path, path: str, who: RequestPrincipal, *, content: bytes | None = None,
            artifact_copy: reserved_paths.GenericFileCopy | None = None, resolve_bytes: bool = True) -> bool:
    """Admit a named file through the shared membership kernel before disclosure."""
    try:
        root = Path(root)
        bound = ceiling(root, who)
        if bound.restricts and not resolve_bytes and content is None:
            if root / path == activation_manifest.manifest_path(root):
                return False
            scopes = membership.evaluate_path_only(root, path, policy.load(root), resolve_bytes=False)
            return permits_scopes(bound, scopes.require_classified())
        return _permits_denied(root, path, bound, who, content=content, artifact_copy=artifact_copy)
    except _ADMISSION_REFUSALS:
        return False


def permits_filter(root: Path, who: RequestPrincipal) -> Callable[[str], bool]:
    """`permits` for each path of one walk.

    Inside a request scope every snapshot read returns the request's pinned
    answer (`state_paths.request_memo`), so the filter reads it once instead of
    once per admitted path, a cost that grew with the corpus. Outside that scope,
    including after it ends, each path reads the live host configuration, so an
    existing filter follows a change.
    """
    root = Path(root)
    scope = state_paths.request_memo_scope()
    if scope is None:
        return lambda path: permits(root, path, who)
    try:
        bound: Ceiling | None = ceiling(root, who)
    except _ADMISSION_REFUSALS:
        bound = None

    def admit(path: str) -> bool:
        if state_paths.request_memo_scope() is not scope:
            return permits(root, path, who)
        if bound is None:
            return False
        try:
            return _permits_denied(root, path, bound, who)
        except _ADMISSION_REFUSALS:
            return False

    return admit


def _ceiling_gate(root: Path, path: str, bound: Ceiling) -> bool | None:
    """The ceiling's fast answers: an empty ceiling without a view admits, the activation manifest refuses."""
    if not bound.restricts:
        return True
    if root / path == activation_manifest.manifest_path(root):
        return False
    return None


def permits_scope_sets(root: Path, path: str, who: RequestPrincipal,
                       scope_sets: tuple[frozenset[str], ...]) -> bool:
    """`permits` for a caller that already holds the subject scope sets: no bytes, no parse."""
    return _scope_sets_filter(root, who)(path, scope_sets)


def scopes_filter(root: Path, who: RequestPrincipal) -> Callable[[str, frozenset[str]], bool]:
    """`permits_scope_sets` for each page of one batch with its one scope set, reading the ceiling once.

    An unreadable ceiling refuses every page, as `permits` does.
    """
    admit_sets = _scope_sets_filter(root, who)
    return lambda path, scopes: admit_sets(path, (scopes,))


def _scope_sets_filter(root: Path, who: RequestPrincipal) -> Callable[[str, tuple[frozenset[str], ...]], bool]:
    """The one rule behind `permits_scope_sets` and `scopes_filter`; it reads the ceiling once."""
    root = Path(root)
    try:
        bound = ceiling(root, who)
    except _ADMISSION_REFUSALS:
        return lambda _path, _scope_sets: False

    def admit(path: str, scope_sets: tuple[frozenset[str], ...]) -> bool:
        gated = _ceiling_gate(root, path, bound)
        if gated is not None:
            return gated
        return bool(scope_sets) and all(permits_scopes(bound, scopes) for scopes in scope_sets)

    return admit


def _permits_denied(root: Path, path: str, bound: Ceiling, who: RequestPrincipal,
                    *, content: bytes | None = None, artifact_copy: reserved_paths.GenericFileCopy | None = None) -> bool:
    gated = _ceiling_gate(root, path, bound)
    if gated is not None:
        return gated
    state_paths.note_live_read()  # a restricted caller's membership reads the live policy and the page
    compiled = policy.load(root)
    return _permits_membership(root, path, bound, compiled, content=content, who=who, artifact_copy=artifact_copy)


def _membership_sets(root: Path, path: str, compiled: policy.Policy,
                     *, content: bytes | None = None, who: RequestPrincipal | None = None,
                     proposed_companion: companions.BoundCompanion | None = None,
                     artifact_copy: reserved_paths.GenericFileCopy | None = None,
                     authored: bool = False) -> tuple[frozenset[str], ...]:
    """The scope set of each subject that `path` names for `who`; raises when membership cannot be decided.

    A parent that `_access.yaml` withholds from `who` lends none, as in a read (`egress.excluded_parents`).
    """
    from ..collection_store.preview import bound_writer
    from . import egress

    writer = bound_writer(root)
    if writer is not None and content is None and proposed_companion is None and artifact_copy is None:
        with writer.read_snapshot():
            operation = writer._operation
            if who != operation.who:
                raise BoundaryUnavailable()
            try:
                targets = operation.projection_subjects(path)
            except collections.CollectionError:
                # The store refuses an owned path that it cannot release to this caller, such as a
                # summary withheld from it. No subject is admitted, as `projection_decision` holds.
                return ()
            if targets is not None:
                return tuple(membership.evaluate_metadata(target.basis.subject, compiled) for target in targets)
    with egress.excluded_parents(root, who or effective_principal()):
        if path.lower().endswith(".md") and artifact_copy is None:
            if content is None and _unwritten_capture_slot(root, path, who):
                # The capture invariant gives every page there the membership of its path, so a name no page holds yet has it too.
                return (membership.evaluate_path_selectors(root, path, compiled),)
            raw = (content if content is not None
                   else reserved_paths.read_generic_bytes(root, path, retries=reserved_paths.FLOOR_READ_RETRIES).data)
            page = find_corpus.parse_page(root / path, 0, root, content=raw)
            if page is None:
                raise BoundaryUnavailable()
            return (membership.evaluate_snapshot(
                page, compiled, content_hash=hashlib.sha256(raw).hexdigest(), authored=authored,
            ),)
        # A stored original is admitted with its page: each has to be, so neither lends the other a view or a write.
        return membership.evaluate_path_only(root, path, compiled, proposed_companion=proposed_companion,
                                             artifact_copy=artifact_copy).require_subjects()


def _permits_membership(root: Path, path: str, bound: Ceiling, compiled: policy.Policy,
                        *, content: bytes | None = None, who: RequestPrincipal | None = None,
                        proposed_companion: companions.BoundCompanion | None = None,
                        artifact_copy: reserved_paths.GenericFileCopy | None = None) -> bool:
    try:
        sets = _membership_sets(root, path, compiled, content=content, who=who,
                                proposed_companion=proposed_companion, artifact_copy=artifact_copy)
    except _ADMISSION_REFUSALS:
        # Under a view alone, a name that no page holds withholds no page, such as a create preview's own
        # destination; the same caller sees every name without the view. Denied scopes keep the refusal.
        return (bound.view is not None and not bound.denied and content is None and proposed_companion is None
                and artifact_copy is None and path.lower().endswith(".md") and _page_absent(root, path))
    return bool(sets) and all(permits_scopes(bound, scopes) for scopes in sets)


def permits_scopes(bound: Ceiling, scopes: frozenset[str]) -> bool:
    """Apply the connector ceiling to an already established scope set."""
    return bound.admits(scopes)


def _unwritten_capture_slot(root: Path, path: str, who: RequestPrincipal | None) -> bool:
    """Whether `path` is a free slot in this restricted writer's own inbox."""
    # An existing path is never a free slot. Ask that first: every disclosure of an existing page
    # passes here, and the ceiling and inbox checks re-read host state on each call.
    if who is None:
        return False
    if not _page_absent(root, path):
        return False
    ceiling = write_ceiling(root, who)
    return ceiling is not None and _in_inbox(root, path, ceiling)


def _page_absent(root: Path, path: str) -> bool:
    """Whether no page holds `path`: no stored page where the store serves it, else no file. Raises ``OSError``."""
    from ..vault_store import read

    return not (read.page_exists(root, path) if read.serves(root, path) else os.path.lexists(Path(root) / path))


def _capture_destination(current: Snapshot, path: str) -> str | None:
    portable = collections._portable_path_key(path)
    for folder in current.capture_folders():
        key = collections._portable_path_key(folder)
        if portable == key or portable.startswith(f"{key}/"):
            return folder
    return None


@dataclass(frozen=True, slots=True)
class WriteCeiling:
    """What one restricted writer may write, with the host state that decides it."""

    who: RequestPrincipal
    writable: frozenset[str]
    current: Snapshot | None
    compiled: policy.Policy
    purpose: str | None


def write_ceiling(root: Path, who: RequestPrincipal) -> WriteCeiling | None:
    """The one definition of a restricted writer: `None` when the boundary does not confine `who`.

    A restricted writer is a non-owner under a non-empty policy, or any caller,
    the owner included, whose connector entry denies a scope. Administrative ingress, an
    unfenced owner client and every caller on a vault with an empty policy and no connector
    configuration are not. Writable scopes come only from the host configuration.
    """
    if who.administrative_ingress:
        return None
    current = snapshot(root)
    non_owner = who.audience_id != OWNER_AUDIENCE
    if current is None and not non_owner:
        return None
    compiled = policy.load(root)
    # The caller's own ceiling without its read view: a view only narrows a write, by a second check after this one.
    fenced = bool(ceiling(root, who, compiled, current=current, view=False).denied)
    if not fenced and (compiled.empty or not non_owner):
        return None
    from . import egress

    try:
        purpose = egress._declared_purpose(root, who, who.purpose)
    except egress.AuthorizationSessionDecisionUnavailable as error:
        raise BoundaryUnavailable() from error
    return WriteCeiling(who, current.writable_scopes(who) if current is not None else frozenset(), current, compiled,
                        purpose=purpose)


def require_in_view(root: Path, path: str, *, content: bytes) -> None:
    """The second write check of a call under a read view: the proposed page belongs to the view's scope.

    The first check is the caller's write ceiling without the view (`write_ceiling`), so a view never
    admits a write that the caller could not make without it. This one is decided from the proposed
    page alone: its path and its bytes. Raises `READ_VIEW_WRITE_OUTSIDE`; a call without a view passes.
    """
    from . import read_view
    from .principal import effective_principal

    who = effective_principal()
    if who.read_view is None:
        return
    compiled = policy.load(Path(root))
    try:
        bound = ceiling(root, who, compiled)
        sets = _membership_sets(Path(root), path, compiled, who=who, content=content,
                                authored=bool(compiled.class_scope_ids))
    except _ADMISSION_REFUSALS:
        sets = ()
    if not sets or not all(bound.view in scopes for scopes in sets):
        raise read_view.write_outside()


def view_name_tag(draft_id: str) -> str | None:
    """Under a read view, the tail of a created note's file name (`read_view.name_tag`).

    The name is then never numbered, so it never depends on another page: a number would tell a view caller
    that an outside page holds the name (read views design D6). None for a call without a view. Raises
    `ValueError` for a draft id that is not a UUID.
    """
    from . import read_view
    from .principal import effective_principal

    if effective_principal().read_view is None:
        return None
    tag = read_view.name_tag(draft_id)
    if tag is None:
        raise ValueError("a draft id under a read view must be a UUID")
    return tag


def _writable(ceiling: WriteCeiling, scopes: frozenset[str]) -> bool:
    """A scope set that is non-empty, inside the writable scopes, and read in full by the writer."""
    who = ceiling.who
    # Class scopes can restrict the current target's read. Placement comes from the other scopes.
    classes = scopes & ceiling.compiled.class_scope_ids
    if classes and ceiling.current is not None and ceiling.current._denied_scopes(who) & classes:
        return False
    placement = scopes - classes
    return (bool(placement) and placement <= ceiling.writable and who.resolved and not ceiling.compiled.blocked
            and decide(scopes, audience=who.audience_id, purpose=ceiling.purpose,
                       policy=ceiling.compiled).level >= policy.DISCLOSURE_MAX)


def _in_inbox(root: Path, path: str, ceiling: WriteCeiling, *, directory: bool = False) -> bool:
    """Whether `path` lies in a capture path whose own membership the writer may write."""
    current = ceiling.current
    if current is None or read_requirement(root) is None:
        return False
    folder = _capture_destination(current, path)
    if folder is None or not (path.startswith(f"{folder}/") or directory and path == folder):
        return False
    probe = f"{path}/x" if directory else path  # a directory is judged by a leaf it would hold
    try:
        return _writable(ceiling, membership.evaluate_path_selectors(Path(root), probe, ceiling.compiled))
    except _ADMISSION_REFUSALS:
        return False


def _is_writable_page(root: Path, path: str, ceiling: WriteCeiling, *, missing_allowed: bool = False) -> bool:
    """Whether `path` is an existing page that the writer reads in full inside its writable scopes."""
    from ..vault_store import read

    try:
        if not read.page_exists(root, path):
            return missing_allowed
        sets = _membership_sets(Path(root), path, ceiling.compiled, who=ceiling.who)
    except _ADMISSION_REFUSALS:
        return False
    return bool(sets) and all(_writable(ceiling, scopes) for scopes in sets)


def _is_policy_storage(root: Path, path: str, *, adds: bool = False) -> bool:
    """Whether `path` holds rules about what a caller may do: the policy tree, the manifest or the access file.

    A folder that the access file links into holds them too, except for a call that only `adds` a file to the folder.

    No writable scope admits it, because these files confine the writer.
    """
    return (
        policy.is_governance_path(path)
        or Path(root) / path == activation_manifest.manifest_path(root)
        or access.holds_access_rules(root, path)
        or not adds and access.holds_linked_rules(Path(root), path)
    )


def _target_admitted(
    root: Path, path: str, ceiling: WriteCeiling, *, existing: bool, directory: bool = False, adds: bool = False,
) -> bool:
    if _is_policy_storage(root, path, adds=adds):
        return False
    inbox = _in_inbox(root, path, ceiling, directory=directory)
    if inbox and (not existing or directory or not ceiling.compiled.class_scope_ids):
        return True
    # An existing inbox page can inherit classes after capture. Recheck them before changing the page.
    return existing and _is_writable_page(root, path, ceiling, missing_allowed=inbox)


def _require_target(
    root: Path, path: str, *, existing: bool, directory: bool = False, moving_tree: bool = False, adds: bool = False,
) -> None:
    """Refuse a registry path, then a target outside the caller's ceiling.

    `moving_tree` runs the registry check as for a folder that a move or trash carries along,
    when the caller cannot tell a folder from a file without a stat.
    """
    from ..vocabulary import instances
    from .principal import effective_principal

    tree = moving_tree or (existing and directory)
    if (registry := instances.cross_registry_storage(Path(root), path, moving_tree=tree)) is not None:
        raise RegistryStorageRefused(registry.name)
    try:
        ceiling = write_ceiling(root, effective_principal())
        if ceiling is None or _target_admitted(root, path, ceiling, existing=existing, directory=directory, adds=adds):
            return
    except BoundaryUnavailable:
        pass
    # One answer for a withheld, an absent and a read-only target, decided from scope sets alone.
    raise target_unavailable()


def _changes_the_trash(path: str) -> bool:
    """Whether a write at `path` changes what the trash holds, under any spelling of the folder.

    An entry comes back as the file that was deleted, so a restricted writer may delete and restore,
    but never put its own bytes in an entry that the owner restores.
    """
    from .. import trash_metadata

    return trash_metadata.is_inside_trash(path, key=str.casefold)


def _refuse_trash_change(root: Path, path: str) -> None:
    from .principal import effective_principal

    if not _changes_the_trash(path):
        return
    try:
        if write_ceiling(root, effective_principal()) is None:
            return
    except BoundaryUnavailable:
        pass
    raise target_unavailable()


def require_create(
    root: Path, path: str, *, replace_existing: bool = False, directory: bool = False, adds: bool = False,
) -> None:
    """Decide destination eligibility before revealing existence or allocating names.

    `adds` says that the call puts a new file into the folder `path` and leaves the folder as it is.
    """
    _refuse_trash_change(root, path)
    _require_target(root, path, existing=replace_existing, directory=directory, adds=adds)


def require_no_rules(root: Path, paths: Iterable[str]) -> None:
    """Refuse a restricted writer when one of `paths` is a place of the rules that confine it.

    A folder that lands whole asks it for each file and folder inside, because its own admission names the folder alone.
    """
    from .principal import effective_principal

    if write_ceiling(root, effective_principal()) is not None and any(_is_policy_storage(root, path) for path in paths):
        raise target_unavailable()


def effect_admission(root: Path) -> Callable[[str | Path], bool]:
    """Decide where a door's side effects may land, once for one plan.

    The returned test takes a page, vault-relative or absolute. A restricted writer's effect
    lands only inside its write ceiling and is skipped, neither written nor refused,
    anywhere else; an unavailable boundary skips every effect. Every other caller's effects
    all land. A door that plans an effect on another page (an activity log or index entry, a
    back-reference, a link rewrite) asks this one test and plans nothing when it says no.
    """
    from .principal import effective_principal

    root = Path(root)

    def relative(page: str | Path) -> str | None:
        try:
            return Path(page).relative_to(root).as_posix() if Path(page).is_absolute() else str(page)
        except ValueError:
            return None

    try:
        ceiling = write_ceiling(root, effective_principal())
    except BoundaryUnavailable:
        return lambda page: False
    if ceiling is None:
        return lambda page: True
    return lambda page: (
        (rel := relative(page)) is not None
        and not _changes_the_trash(rel) and _target_admitted(root, rel, ceiling, existing=True)
    )


def capture_folders(root: Path, *, tree: str | None = None) -> tuple[str, ...]:
    """The configured capture paths, none when the boundary is absent or unavailable.

    `tree` keeps the capture paths that lie under `<knowledge base>/<tree>/`.
    """
    try:
        current = snapshot(root)
    except BoundaryUnavailable:
        return ()
    if current is None:
        return ()
    folders = current.capture_folders()
    return folders if tree is None else tuple(folder for folder in folders if _in_tree(folder, tree))


def _in_tree(path: str, tree: str) -> bool:
    """Whether `path` lies under `<knowledge base>/<tree>/`, under any portable spelling."""
    key = collections._portable_path_key(path)
    prefix = collections._portable_path_key(managed_join(tree))
    return key == prefix or key.startswith(prefix + "/")


def inbox_destination(root: Path, folder: str, leaf: str) -> str | None:
    """Where a restricted writer's page that a door places in `folder/leaf` goes: its inbox, as a vault folder.

    `folder` is the shared destination `<knowledge base>/<tree>/<rest>`. It redirects to
    `<capture path>/<rest>`: the first capture path, in sorted order, that lies under
    `<knowledge base>/<tree>/` and where the writer may create. A destination already
    inside a capture path stays. `None` when the boundary does not confine the caller;
    with no capture path to use, the write is refused. Only a door that generates its
    own destination calls this: an explicit destination is never redirected.
    """
    from .principal import effective_principal

    try:
        ceiling = write_ceiling(root, effective_principal())
        if ceiling is None:
            return None
        if _in_inbox(root, f"{folder}/{leaf}", ceiling):
            return folder
        tree, _, rest = (managed_split(folder) or "").partition("/")
        if tree and ceiling.current is not None:
            for capture in ceiling.current.capture_folders():
                target = f"{capture}/{rest}" if rest else capture
                if _in_tree(capture, tree) and _in_inbox(root, f"{target}/{leaf}", ceiling):
                    return target
    except BoundaryUnavailable:
        pass
    raise target_unavailable()


def require_target(root: Path, path: str) -> None:
    """Decide an existing target before a write door resolves or reads it."""
    # A folder can hold registry storage, so the check treats every path as one a move carries
    # along. That check is lexical, so it also matches the table and its history files.
    _require_target(root, path, existing=True, moving_tree=True)


def capture_namespace(root: Path, path: str) -> bool:
    """Whether `path` lies in a configured capture namespace, under any spelling of it."""
    current = snapshot(root)
    return current is not None and _capture_destination(current, path) is not None


def _keeps_path_membership(root: Path, path: str, compiled: policy.Policy, **evidence) -> bool:
    """Whether the item at `path` has exactly the membership its path alone gives."""
    try:
        sets = _membership_sets(Path(root), path, compiled, **evidence)
        placement = membership.evaluate_path_selectors(Path(root), path, compiled)
        return bool(sets) and not any(capture_refuses(scopes, placement, compiled=compiled) for scopes in sets)
    except _ADMISSION_REFUSALS:
        return False


def verify_capture_namespaces(root: Path, current: Snapshot) -> None:
    """Establish the all-writer membership invariant of capture namespaces during stopped maintenance."""
    folders = current.capture_folders()
    if not folders:
        raise BoundaryUnavailable()
    if current.vocabulary is not None:
        from ..vocabulary import instances

        instances.verify_legacy_assignment(root, current.vocabulary)
    compiled = policy.load(root)
    if compiled.class_scope_ids:
        # A stopped host can prove placement from files even when their stored class lineage is pending.
        compiled = replace(compiled, fingerprint=f"{compiled.fingerprint}:placement", scopes={
            key: scope for key, scope in compiled.scopes.items() if not scope.sensitivity
        })
    for folder in folders:
        parent = Path(root)
        for part in PurePosixPath(folder).parts:
            if not parent.exists():
                break
            if parent.is_symlink() or not parent.is_dir():
                raise BoundaryUnavailable()
            key = collections._portable_path_key(part)
            if any(child.name != part and collections._portable_path_key(child.name) == key for child in parent.iterdir()):
                raise BoundaryUnavailable()
            parent /= part
        target = Path(root) / folder
        if not os.path.lexists(target):
            continue
        if target.is_symlink() or not target.is_dir():
            raise BoundaryUnavailable()
        for directory, directories, files in os.walk(target, followlinks=False):
            for name in directories:
                if (Path(directory) / name).is_symlink():
                    raise BoundaryUnavailable()
            for name in files:
                item = Path(directory) / name
                if (not stat.S_ISREG(item.lstat().st_mode)
                        or not _keeps_path_membership(root, item.relative_to(root).as_posix(), compiled)):
                    raise BoundaryUnavailable()


def _proposed_companion(root: Path, artifact: str, proposed: dict) -> companions.BoundCompanion:
    sibling = f"{artifact}.md"
    page_write = proposed.get(sibling)
    page = (page_write.content.encode("utf-8") if page_write is not None and isinstance(page_write.content, str)
            else reserved_paths.read_generic_bytes(root, sibling).data)
    binary_write = proposed.get(artifact)
    if binary_write is not None and not isinstance(binary_write.content, str):
        digest, size = binary_write.content.sha256, binary_write.content.size
    else:
        raw = (binary_write.content.encode("utf-8") if binary_write is not None
               else reserved_paths.read_generic_bytes(root, artifact).data)
        digest, size = hashlib.sha256(raw).hexdigest(), len(raw)
    return companions.classify_proposed_sibling(artifact, artifact_sha256=digest,
                                               artifact_size=size, companion=page)


def require_write(
    root: Path, path: str, *, content: bytes | None, proposed: dict | None = None,
    granted: bool = False, registry_authoring: bool = False,
) -> None:
    """Preserve both current and proposed membership at the publication owner.

    A restricted writer keeps its target inside its writable scopes before and after the
    write. Every writer keeps a capture page's membership equal to its path's. A refused
    write cannot reveal or remove protective membership. A restricted writer's record of
    workflow state is admitted here without a membership check: no audience is served it, a
    door writes it, and a JSON record has no content or companion for a scope to select.
    Registry storage that the vocabulary authority granted to this caller for this change
    (`granted`) skips the writable-scope rule only; the caller passes it for that one path,
    never for a whole write.
    """
    from ..vocabulary import instances
    from . import egress
    from .principal import effective_principal

    if not registry_authoring and (registry := instances.cross_registry_storage(Path(root), path)) is not None:
        raise RegistryStorageRefused(registry.name)
    who = effective_principal()
    ceiling = write_ceiling(root, who)
    current = ceiling.current if ceiling is not None else snapshot(root)
    folder = _capture_destination(current, path) if current is not None else None
    # The gated read's own call: whoever reads a reference as the marker must not write the marker back, with or
    # without a write ceiling. Passing `who` instead would refuse an unbound internal writer the read never gates.
    keeps_hidden = content is not None and path.lower().endswith(".md") and egress.caller_restricted(Path(root))
    if ceiling is None and folder is None:
        _require_views_kept(root, path, content)
        if keeps_hidden:
            _require_hidden_references_kept(root, path, content)
        return
    refused = target_unavailable()
    # Portable aliases could expose hidden collision state. All writers use
    # the configured folder spelling; choosing that spelling costs no content.
    if folder is not None and not path.startswith(f"{folder}/"):
        raise refused
    if ceiling is not None and policy.is_workflow_state_path(path):
        return
    if ceiling is not None and (_is_policy_storage(root, path) or _changes_the_trash(path)):
        raise refused
    scope_exempt = ceiling is not None and granted
    if ceiling is not None and not scope_exempt and not _target_admitted(root, path, ceiling, existing=True):
        raise refused
    compiled = ceiling.compiled if ceiling is not None else policy.load(root)
    if content is not None and compiled.class_scope_ids and path.lower().endswith(".md"):
        _require_owner_removal(root, path, content)
    # Both are checked after the scope admission, so a refusal never tells a writer what a page outside its scopes
    # holds. The views come first: a statement withheld from the writer reads as an absent key, not as the marker.
    _require_views_kept(root, path, content)
    if keeps_hidden:
        _require_hidden_references_kept(root, path, content)

    def admitted(target: str, *, authored: bool = False, **evidence) -> bool:
        try:
            sets = _membership_sets(Path(root), target, compiled, who=who, authored=authored, **evidence)
        except _ADMISSION_REFUSALS:
            return False
        if folder is not None:
            placement = membership.evaluate_path_selectors(Path(root), target, compiled)
            if any(capture_refuses(scopes, placement, compiled=compiled) for scopes in sets):
                return False
        return bool(sets) and (ceiling is None or scope_exempt or all(_writable(ceiling, scopes) for scopes in sets))

    proposed = proposed or {}
    companion = None
    try:
        if not path.lower().endswith(".md"):
            with egress.excluded_parents(Path(root), who):
                outcome = membership.evaluate_path_only(root, path, compiled)
            if outcome.state != "classified" or f"{path}.md" in proposed:
                companion = _proposed_companion(root, path, proposed)
        elif content is not None:
            try:
                descriptor = companions._descriptor(content)
            except companions.CompanionClassificationError as error:
                if error.reason != "descriptor_missing":
                    raise
            else:
                artifact = descriptor.get("artifact_path")
                if not isinstance(artifact, str) or path != f"{artifact}.md":
                    raise companions.CompanionClassificationError("descriptor_invalid")
                bound = _proposed_companion(root, artifact, proposed)
                if not admitted(artifact, proposed_companion=bound):
                    raise companions.CompanionClassificationError("descriptor_invalid")
    except (companions.CompanionClassificationError, reserved_paths.ReservedPathLeafError, OSError):
        raise refused from None
    if not admitted(path, content=content, proposed_companion=companion,
                    authored=content is not None and bool(compiled.class_scope_ids)):
        raise refused


def _labels(raw: bytes) -> tuple[str, ...]:
    from .. import sensitivity_classes, vault

    try:
        frontmatter, _, _ = vault.parse_frontmatter(raw.decode("utf-8"))
    except (UnicodeDecodeError, vault.FrontmatterError):
        return ()  # labels that cannot be read cannot be compared; the lineage reads them as unknown
    return sensitivity_classes.classes_of(frontmatter) if isinstance(frontmatter, dict) else ()


def _require_owner_removal(root: Path, path: str, content: bytes) -> None:
    """Refuse a page write that drops a class label of the stored page, unless the owner writes it."""
    from .. import sensitivity_classes
    from ..vault_store import read

    try:
        stored = read.owned_bytes(Path(root), path)
    except FileNotFoundError:
        return  # A new path has no stored labels to remove.
    if stored is not None:
        sensitivity_classes.require_owner_removal(root, _labels(stored), _labels(content), item=path)


#: What a restricted writer is told when its write would put `egress.UNAVAILABLE_REFERENCE` over a reference: why, and
#: what to send instead. It says nothing about whether a page answers that reference.
HIDDEN_REFERENCE_REFUSAL = "this text puts [unavailable] where the stored text holds a reference that you cannot open."
HIDDEN_REFERENCE_REMEDY = (
    "Leave the text around that reference as it is: on a page, append or replace other text; in a record, leave that "
    "field out of the changes. A property is written whole, so leave a list that shows [unavailable] as it is, and ask "
    "the owner to add an entry to it. To remove the reference on purpose, send the text without [unavailable]."
)


class HiddenReferenceRefused(ValueError):
    """A restricted writer's page write that would put the marker over a reference it reads as that marker."""

    def __init__(self) -> None:
        super().__init__(f"WRITE_REFUSED: {HIDDEN_REFERENCE_REFUSAL} {HIDDEN_REFERENCE_REMEDY}")


def page_overwrites_hidden_references(root: Path, stored: str, proposed: str) -> bool:
    """`overwrites_hidden_references` for the text of one page. A marker more than before in the frontmatter always
    counts: the read put it there, whichever of its rules hid the entry, and no property has the marker as its value.
    A reference that goes from a frontmatter which holds a marker counts too, whoever wrote that marker."""
    from .. import vault
    from . import egress

    def markers(value: Any) -> int:
        if isinstance(value, str):
            return value.replace(f"[{egress.UNAVAILABLE_REFERENCE}]", "").count(egress.UNAVAILABLE_REFERENCE)
        if isinstance(value, Mapping):
            return sum(map(markers, value)) + sum(map(markers, value.values()))
        # A marker without quotes parses as a list of one word. As a property's whole value it is that list.
        return sum(1 if item == [egress.UNAVAILABLE_REFERENCE[1:-1]] else markers(item)
                   for item in value) if isinstance(value, list) else 0

    if stored == proposed or not egress.caller_restricted(Path(root)):
        return False  # The owner's write parses nothing here.
    old, new = (vault.parse_frontmatter(text)[0] for text in (stored, proposed))
    if markers(new) > markers(old):
        return True
    if markers([*new, *new.values()]):  # In a list, so that a property which is one marker without quotes counts.
        before, after = egress.unavailable_references(root, [egress.reference_text(held, None, page=True) for held in (old, new)])
        if Counter(before) - Counter(after):
            return True
    texts = egress.page_reference_text(stored), egress.page_reference_text(proposed)
    return overwrites_hidden_references(root, [texts])[0]


def overwrites_hidden_references(root: Path, changes: Sequence[tuple[str, str]]) -> list[bool]:
    """For each `(stored, proposed)` text, whether the caller is restricted and `proposed` puts the marker over a
    reference that the caller reads as the marker: it holds the reference fewer times than `stored`, and a line with
    the marker that `stored` does not hold. A count of the markers would let a stored literal one pay for the reference.
    One gate decides every text, so a batch costs one.

    A plain deletion passes. The caller cannot tell its own link to no page from a link to a withheld page, and neither
    may this answer, so refusing one deletion would refuse both.
    """
    from . import egress

    def marked(text: str) -> Counter[str]:
        return Counter(line.strip() for line in text.splitlines() if egress.UNAVAILABLE_REFERENCE in line)

    overwritten = [False] * len(changes)
    # Only a text that gains such a line costs a gate, which can build the link index of the whole vault.
    changed = [index for index, (stored, proposed) in enumerate(changes) if marked(proposed) - marked(stored)]
    if not changed or not egress.caller_restricted(Path(root)):
        return overwritten
    # The gate reads both texts: a search of `proposed` for a dropped path would find it inside a link that stays.
    hidden = egress.unavailable_references(root, [text for index in changed for text in changes[index]])
    for index, before, after in zip(changed, hidden[::2], hidden[1::2], strict=True):
        overwritten[index] = bool(Counter(before) - Counter(after))
    return overwritten


def require_preview_keeps_hidden_references(root: Path, path: str, proposed: str) -> None:
    """Refuse in a preview the page text that the commit would refuse over a reference that the caller cannot open."""
    from . import egress

    if path.lower().endswith(".md") and egress.caller_restricted(Path(root)):
        _require_hidden_references_kept(root, path, proposed.encode("utf-8"))


def _require_hidden_references_kept(root: Path, path: str, content: bytes) -> None:
    """Refuse a restricted writer's page write that puts the marker over a reference.

    Its read shows each reference that it cannot open as the marker, so writing that view back would erase the owner's
    link. An edit applied to the stored text keeps them and passes.
    """
    from ..vault_store import read

    try:
        # The store's page when the store serves it, else the file: a file-mode vault has no stored copy.
        stored = read.owned_bytes(Path(root), path)
        if stored is None:
            stored = (Path(root) / path).read_bytes()
    except (FileNotFoundError, NotADirectoryError):
        return  # A new page holds no reference yet.
    try:
        before, after = stored.decode("utf-8"), content.decode("utf-8")
    except UnicodeDecodeError:
        return  # Text that is not UTF-8 holds no reference that the gate reads.
    if page_overwrites_hidden_references(root, before, after):
        raise HiddenReferenceRefused()


def _require_views_kept(root: Path, path: str, content: bytes | None) -> None:
    """Refuse a write of a collection manifest page that changes a saved SQL view whose statement is withheld from the
    writer, or that writes a SQL view's statement or read set (`sql_views.require_page_kept`). Collection-store
    edit-back adopts such a page as the owner's revise, so this admission is the only check that sees who wrote it."""
    from .. import vault
    from ..query_engine import sql_views

    if content is None or not sql_views.on_manifest(path):
        return
    try:
        stored, _guard = vault.read_guarded_bytes(Path(root), Path(root) / path)
    except FileNotFoundError:
        stored = None  # a new manifest page keeps no view, and may bring none that no save wrote
    except (OSError, ValueError):
        raise target_unavailable() from None  # a stored view that cannot be read cannot be shown to be kept
    sql_views.require_page_kept(root, None if stored is None else stored.decode("utf-8", "replace"),
                                content.decode("utf-8", "replace"))


def requirement_relative_path() -> str:
    return managed_join(reserved_paths.CONNECTOR_BOUNDARY_REQUIREMENT_NAME)


#: The exact documents that passed every check of `parse_requirement`, each with the managed root it was checked
#: under. Those checks read nothing else, and a request with several scopes reads the same document many times.
_CHECKED_MAX = 8
_CHECKED: OrderedDict[tuple, None] = OrderedDict()
_CHECKED_LOCK = threading.Lock()


def parse_requirement(raw: bytes) -> dict:
    key = (bytes(raw), managed_state())
    with _CHECKED_LOCK:
        checked = key in _CHECKED
    if checked:
        return json.loads(raw)
    data = _parse_requirement(raw)
    with _CHECKED_LOCK:
        _CHECKED[key] = None
        while len(_CHECKED) > _CHECKED_MAX:
            _CHECKED.popitem(last=False)
    return data


def _parse_requirement(raw: bytes) -> dict:
    try:
        data = json.loads(raw, object_pairs_hook=_object)
        if not isinstance(data, dict) or type(data.get("version")) is not int:
            raise BoundaryUnavailable()
        fields = {"version", "protected_scopes", "selectors_sha256", "capture_paths"}
        if data["version"] == 2:
            fields.add("vocabulary")
        elif data["version"] != 1:
            raise BoundaryUnavailable()
        if set(data) != fields:
            raise BoundaryUnavailable()
        compiled = policy.compile_protective_scopes(data["protected_scopes"])
        if data["version"] == 2:
            from ..vocabulary import instances

            instances.validate(data["vocabulary"], compiled)
        if list(_capture_paths(data["capture_paths"])) != data["capture_paths"] or not data["capture_paths"]:
            raise BoundaryUnavailable()
        if data["selectors_sha256"] != _selectors_fingerprint(data["protected_scopes"]):
            raise BoundaryUnavailable()
        return data
    except (ValueError, TypeError, KeyError) as error:
        raise BoundaryUnavailable() from error


def read_requirement(root: Path) -> dict | None:
    """The arming record; only a stopped host changes it, so a request reads it once."""
    return state_paths.request_memo(
        "connector_boundary.requirement", (str(root), requirement_relative_path()),
        lambda: _read_requirement(root),
    )


def _read_requirement(root: Path) -> dict | None:
    target = Path(root) / requirement_relative_path()
    try:
        target.lstat()
    except FileNotFoundError:
        return None
    except OSError as error:
        raise BoundaryUnavailable() from error
    try:
        with reserved_paths._subsystem_authority_scope("governance.connector_boundary"):
            raw = reserved_paths._read_owner_bytes(root, target, DESCRIPTOR_ID, limit=_MAX_CONFIG_BYTES)
        return parse_requirement(raw)
    except (OSError, RuntimeError, ValueError) as error:
        raise BoundaryUnavailable() from error


def _selectors_fingerprint(documents: dict) -> str:
    return hashlib.sha256(json.dumps(documents, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=False, allow_nan=False).encode("utf-8")).hexdigest()


def publish_requirement(root: Path, current: Snapshot) -> None:
    documents = policy.protective_scope_documents(policy.load(root), current.default_denied_scope_ids)
    requirement = {"version": 1, "protected_scopes": documents,
                   "selectors_sha256": _selectors_fingerprint(documents), "capture_paths": list(current.capture_paths)}
    if current.vocabulary is not None:
        requirement.update(version=2, vocabulary=current.vocabulary)
    data = json.dumps(requirement, sort_keys=True, separators=(",", ":")).encode()
    with reserved_paths._subsystem_authority_scope("governance.connector_boundary"):
        reserved_paths._publish_owner_bytes(root, Path(root) / requirement_relative_path(), DESCRIPTOR_ID, data)


def require_startup(root: Path, compatibility: frozenset[str]) -> None:
    """Serve only a complete armed state; a stopped host can repair any interruption."""
    try:
        required = read_requirement(root)
        configured = bool(os.environ.get(CONFIG_ENV, "").strip())
        enrolled = COMPATIBILITY_ID in compatibility
        if not (required is not None or configured or enrolled):
            # Readiness has just verified the state manifest. Caching the
            # answer here spares each request a read of machine-local state.
            snapshot(root)
            return
        if required is None or not enrolled or snapshot(root) is None:
            raise BoundaryUnavailable()
    except BoundaryUnavailable as error:
        raise state_migration.StateMigrationOfflineRequired("connector boundary arming is incomplete") from error

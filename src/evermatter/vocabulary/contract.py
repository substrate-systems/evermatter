"""The `schema_memory` contract every vocabulary registry shares.

`inspect`, `propose`, `save`, `history` and `restore` over one `RegistrySpec`.
`commands.op_schema_memory` routes a registry subject here; the old operation
names keep their own handlers.

Mutation authority uses the bound owner principal and the activated v2 writer.
Disclosure admission runs separately before any private registry bytes are read.
A resolved nonowner may queue an admitted, validated proposal for the owner.
An unresolved caller cannot mutate or queue a proposal.

Every registry write answers with `vocabulary_receipt`: one line per key it
registered or changed, naming the registry, the key, the parent and the
restore that reverts it. The line belongs to that write's response only, so it
appears once and asks for nothing.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import instances, registry
from .registry import Entry, RegistryError, RegistrySpec, Snapshot

if TYPE_CHECKING:
    from ..governance.membership import MembershipOutcome
    from ..governance.principal import RequestPrincipal
    from ..vault import PathGuard

INSPECT_DEFAULT_LIMIT = 20
INSPECT_MAX_LIMIT = 200
#: The longest delta a restricted principal's pending proposal can carry.
PENDING_MAX_CHARS = 2000
#: Near-duplicates are keys within this edit distance of a proposed key or alias.
NEAR_DUPLICATE_DISTANCE = 2
# Continuations use the fixed v1 protocol: a digest prefix, a bounded page offset and, for a
# domain-filtered list, the domain's digest prefix.
_CONTINUATION_RE = re.compile(r"^v1:([0-9a-f]{16}):(\d{1,6})(?::([0-9a-f]{16}))?$")


def queues_for_owner(vault_root: Path) -> str | None:
    """Why a save should be queued for the owner instead of written, or None.

    A vault that activated v2 additive authority decided delegation already:
    its writer gate admits a save only under an exact approval or a current
    grant, so a restricted save goes to that gate rather than to the queue.
    """
    from ..governance.principal import effective_principal
    from ..governance.raw_protection import is_owner
    from ..vocabulary_authority import VocabularyAuthority

    who = effective_principal()
    if not who.resolved:
        raise RegistryError("UNRESOLVED_PRINCIPAL: registry mutation requires a bound principal")
    if is_owner(who):
        return None
    try:
        mode = VocabularyAuthority(Path(vault_root)).runtime_status().mode
    except Exception:  # noqa: BLE001 — unreadable authority: the writer gate refuses
        return None
    return "audience_restricted" if mode == "v1" else None


@contextmanager
def _caller_without_view() -> Iterator[None]:
    """Bind the caller without its read view while a registry is admitted, or its admission is witnessed.

    A served read view is a narrowing that its caller selects and may always omit (owner-memory-read-view D2),
    so vocabulary admission under it is that caller's admission without it: readers and publication witnesses
    alike, or a witness would refuse what its reader admitted. The principal is bound, not passed beside the
    view, because a bound store writer and a witness recheck each hold one principal for the whole operation.
    Sound only while every served view is one its caller can drop (`read_view.SERVED`): a view that a gateway
    imposes on a member must not inherit this.
    """
    from ..governance.principal import effective_principal, request_scope

    who = effective_principal()
    if who.read_view is None:
        yield
        return
    with request_scope(who.without_read_view()):
        yield


def admission_refusal(
    vault_root: Path, spec: RegistrySpec, *, policy: Any | None = None,
    tombstones: frozenset[str] | None = None,
) -> dict[str, Any] | None:
    """Admit the adapter's complete overlay before hashes, aliases or entries are read.

    Each S1 adapter reads only its declared overlay and shipped packs. The two
    taxonomy subjects share one overlay, so admission covers both axes together.
    A withheld overlay makes the operation unavailable until domain-aware delivery.

    A pass over many registries reads the compiled `policy` and the `tombstones`
    once and hands them in, as `egress.release_walk_filter` does: the governance
    plane does not move while one pass runs, and each omitted read costs a walk
    of the governance tree. Omitting both keeps the per-call read.
    """
    with _caller_without_view():
        return _unviewed_admission_refusal(vault_root, spec, policy=policy, tombstones=tombstones)


def _unviewed_admission_refusal(
    vault_root: Path, spec: RegistrySpec, *, policy: Any | None, tombstones: frozenset[str] | None,
) -> dict[str, Any] | None:
    from ..governance import egress
    from ..governance.principal import effective_principal

    who = effective_principal()
    return _admission_refusal(
        vault_root, spec,
        release_level=lambda path: egress.release_level_for_path_only(
            vault_root, path, principal=who, policy=policy, tombstones=tombstones,
            _registry_projection=spec.cross_registry,
            **_overlay_fingerprint(vault_root, path, who),
        ),
        history_storage_level=lambda: _history_storage_level(
            vault_root, spec, policy=policy, tombstones=tombstones,
        ),
    )


def _overlay_fingerprint(root: Path, path: str, who: RequestPrincipal) -> dict[str, str | None]:
    """Use canonical store metadata or a guarded absence instead of opening a verified overlay."""
    if who.verified_authorization_session is None:
        return {}
    from .. import vault
    from ..vault_store import read

    try:
        if read.serves(root, path):
            guard = vault.PathGuard.capture_store(root, path)
        else:
            guard = vault.PathGuard.capture(root, path, leaf_policy="absent")
        guard.recheck(root)
    except vault.PathGuardError:
        return {}
    return {"content_fingerprint": guard.expected_content_hash}


def _recheck_verified_session(root: Path, who: RequestPrincipal) -> None:
    from ..governance import authorization_custody, authorization_session_lifecycle, store

    context = who.verified_authorization_session
    if context is None:
        return
    if (not who.resolved or who.audience_id != context.principal_id
            or who.authorization_session_id != context.session_id
            or who.issuer_family != context.issuer_family):
        raise RegistryError("REGISTRY_UNAVAILABLE: publication session principal changed")
    # Owner and open-policy shortcuts must still prove current session custody.
    now = int(time.time())
    custody = authorization_custody.load_authorization_custody(root, now=now)
    connection = store.open_authorization_session_connection(root)
    try:
        authorization_session_lifecycle.status_verified_session(
            connection, custody=custody, context=context, now=now,
        )
    finally:
        connection.close()


def _history_storage_level(
    vault_root: Path, spec: RegistrySpec, *, principal: RequestPrincipal | None = None,
    purpose: str | None = None, policy: Any | None = None,
    tombstones: frozenset[str] | None = None,
) -> tuple[int, bool]:
    """Return metadata admission and proven absence for the declared history directory."""
    import sqlite3

    from .. import registry_history, reserved_paths, vault
    from ..governance import authorization_custody, authorization_session_lifecycle, egress, store
    from ..governance.principal import effective_principal

    root = Path(vault_root)
    who = principal if principal is not None else effective_principal()
    directory = registry_history.history_dir(root, spec.stem).relative_to(root).as_posix()
    absent = False
    try:
        _recheck_verified_session(root, who)
        try:
            identity = reserved_paths.inspect_generic_path(root, directory)
        except reserved_paths.ReservedPathLeafError as error:
            if error.code != "MISSING":
                return egress.LEVEL_NONE, False
            vault.PathGuard.capture(root, directory, leaf_policy="absent").recheck(root)
            absent = True
        else:
            if identity.kind != "directory":
                return egress.LEVEL_NONE, False
    except (
        RegistryError, vault.PathGuardError, authorization_custody.AuthorizationCustodyUnavailable,
        authorization_session_lifecycle.AuthorizationSessionUnavailable,
        OSError, sqlite3.Error, store.UnsupportedGovernanceSchema,
    ):
        return egress.LEVEL_NONE, False
    # Directory metadata has no content fingerprint; each history file retains byte admission.
    level = egress._release_level_for_path_only_snapshot(
        root, directory, principal=who, purpose=purpose, policy=policy, tombstones=tombstones,
        content_fingerprint=None,
    )
    return level, absent


def _admission_refusal(
    vault_root: Path, spec: RegistrySpec, *, release_level: Callable[[str], int],
    history_storage_level: Callable[[], tuple[int, bool]],
) -> dict[str, Any] | None:
    """Keep instance admission branches shared by readers and publication witnesses."""
    from ..governance.egress import LEVEL_FULL, unrestricted_content_access
    from ..governance.principal import effective_principal
    from ..governance.raw_protection import is_owner

    root = Path(vault_root)
    who = effective_principal()
    if spec.binding_revision is not None:
        document = instances.configuration(root)
        if document is None or instances.revision(document) != spec.binding_revision:
            return {"subject": spec.name, "available": False, "reason": "registry_binding_changed"}
        # Admit both storage owners before any definition, digest or history read.
        path = spec.overlay(root).relative_to(root).as_posix()
        if release_level(path) < LEVEL_FULL or history_storage_level()[0] < LEVEL_FULL:
            return {"subject": spec.name, "available": False, "reason": "audience_restricted"}
        return None
    if is_owner(who) and unrestricted_content_access(root, who):
        return None
    if instances.unassigned_pack_only(root, spec):
        # No overlay or history exists and none can be written unassigned, so
        # the shipped pack is the whole public instance: nothing is withheld.
        return None
    path = spec.overlay(root).relative_to(root).as_posix()
    if release_level(path) < LEVEL_FULL:
        return {"subject": spec.name, "available": False, "reason": "audience_restricted"}
    return None


@dataclass(frozen=True)
class RegistryAdmission:
    """Revalidate one admitted preimage during its synchronous publication only."""

    root: Path
    spec: RegistrySpec
    principal: RequestPrincipal
    purpose: str | None
    policy_fingerprint: str
    before_sha256: str | None
    memberships: tuple[MembershipOutcome, ...]
    requirement_guard: PathGuard

    def _recheck_requirement(self) -> None:
        from .. import vault

        guard = self.requirement_guard
        try:
            if guard.missing_parents:
                # The writer pins new parents; retain old ancestry and prove the requirement still absent.
                guard.recheck_ancestors(self.root)
                vault.PathGuard.capture(self.root, guard.target, leaf_policy="absent").recheck(self.root)
            else:
                guard.recheck(self.root)
        except vault.PathGuardError as error:
            raise RegistryError("REGISTRY_UNAVAILABLE: selected instance changed or is unavailable") from error

    def recheck(self) -> None:
        with _caller_without_view():
            self._recheck()

    def _recheck(self) -> None:
        from .. import registry_history
        from ..governance import egress, membership, policy
        from ..governance.principal import effective_principal

        root = self.root
        who = effective_principal()
        self._recheck_requirement()
        instances.recheck_binding(root, self.spec)
        compiled = policy.load(root)
        if (who != self.principal or compiled.fingerprint != self.policy_fingerprint
                or egress._declared_purpose(root, who, None) != self.purpose):
            raise RegistryError("REGISTRY_UNAVAILABLE: publication admission changed")
        _recheck_verified_session(root, who)
        paths = (self.spec.overlay(root).relative_to(root).as_posix(),)
        if self.spec.binding_revision is not None:
            paths += (registry_history.history_dir(root, self.spec.stem).relative_to(root).as_posix(),)
        current_memberships = tuple(
            membership.evaluate_path_only(root, path, compiled) for path in paths
        )
        # Creating missing parents can change a refusal reason without changing its authority.
        if any(current.state != before.state or current.scope_ids != before.scope_ids
               for current, before in zip(current_memberships, self.memberships, strict=True)):
            raise RegistryError("REGISTRY_UNAVAILABLE: publication membership changed")
        refusal = _admission_refusal(
            root, self.spec,
            release_level=lambda path: egress._release_level_for_path_only_snapshot(
                root, path, principal=who, purpose=self.purpose, policy=compiled,
                content_fingerprint=self.before_sha256,
            ),
            history_storage_level=lambda: _history_storage_level(
                root, self.spec, principal=who, purpose=self.purpose, policy=compiled,
            ),
        )
        if refusal is not None:
            raise RegistryError("REGISTRY_UNAVAILABLE: publication admission is unavailable")
        self._recheck_requirement()
        if policy.load(root).fingerprint != self.policy_fingerprint:
            raise RegistryError("REGISTRY_UNAVAILABLE: publication policy changed")


def capture_admission(root: Path, spec: RegistrySpec, before: bytes | None) -> RegistryAdmission:
    """Prove ordinary admission and the exact preimage before retaining a witness."""
    with _caller_without_view():
        return _capture_admission(root, spec, before)


def _capture_admission(root: Path, spec: RegistrySpec, before: bytes | None) -> RegistryAdmission:
    from .. import registry_history, vault
    from ..governance import connector_boundary, egress, membership, policy
    from ..governance.principal import effective_principal
    from ..vault_store import read

    root = Path(root)
    requirement_path = connector_boundary.requirement_relative_path()
    try:
        (root / requirement_path).lstat()
    except FileNotFoundError:
        requirement = None
        requirement_guard = vault.PathGuard.capture(root, requirement_path, leaf_policy="absent")
    else:
        raw, requirement_guard = vault.read_bounded_guarded_bytes(
            root, requirement_path, limit=connector_boundary._MAX_CONFIG_BYTES,
        )
        requirement = connector_boundary.parse_requirement(raw)
    if requirement != connector_boundary.read_requirement(root):
        raise RegistryError("REGISTRY_UNAVAILABLE: publication binding changed")
    instances.recheck_binding(root, spec)
    who = effective_principal()
    compiled = policy.load(root)
    purpose = egress._declared_purpose(root, who, None)
    refusal = _admission_refusal(
        root, spec,
        release_level=lambda path: egress.release_level_for_path_only(
            root, path, principal=who, purpose=purpose, policy=compiled,
            **_overlay_fingerprint(root, path, who),
        ),
        history_storage_level=lambda: _history_storage_level(
            root, spec, principal=who, purpose=purpose, policy=compiled,
        ),
    )
    if refusal is not None:
        raise RegistryError("REGISTRY_UNAVAILABLE: publication admission is unavailable")
    path = spec.overlay(root).relative_to(root).as_posix()
    if read.serves(root, path):
        preimage_guard = vault.PathGuard.capture_store(root, path)
        current = None if preimage_guard.expects_absence else vault.read_bounded_guarded_bytes(
            root, path, limit=registry.MAX_OVERLAY_BYTES, expected_hash=preimage_guard.expected_content_hash,
        )[0]
    else:
        try:
            (root / path).lstat()
        except FileNotFoundError:
            current = None
            preimage_guard = vault.PathGuard.capture(root, path, leaf_policy="absent")
        else:
            current, preimage_guard = vault.read_bounded_guarded_bytes(root, path, limit=registry.MAX_OVERLAY_BYTES)
    if current != before:
        raise vault.PathGuardError("PATH_GUARD_CONTENT", "publication preimage changed")
    paths = (path,)
    if spec.binding_revision is not None:
        paths += (registry_history.history_dir(root, spec.stem).relative_to(root).as_posix(),)
    witness = RegistryAdmission(
        root, spec, who, purpose, compiled.fingerprint,
        hashlib.sha256(before).hexdigest() if before is not None else None,
        tuple(membership.evaluate_path_only(root, item, compiled) for item in paths), requirement_guard,
    )
    witness.recheck()
    preimage_guard.recheck(root)
    return witness


def selection_refusal(subject: str, error: RegistryError) -> dict[str, Any]:
    """The refusal for an instance that cannot be selected; it names no definition."""
    reason = ("registry_assignment_required" if isinstance(error, instances.AssignmentRequired)
              else "audience_restricted")
    return {"subject": subject, "available": False, "reason": reason}


def selected_admission_refusal(vault_root: Path, spec: RegistrySpec) -> dict[str, Any] | None:
    """Admit the public instance that a read of `spec` selects, the one `registry.load` reads.

    A selection or binding error makes the registry unavailable instead of
    escaping the caller.
    """
    if not Path(vault_root).is_dir():
        return None  # A vault that does not exist holds no overlay to withhold; reads get the pack.
    try:
        spec = instances.select(Path(vault_root), spec)
    except RegistryError as error:
        return selection_refusal(spec.name, error)
    return admission_refusal(vault_root, spec)


def raw_registry_refusal(
    vault_root: Path, spec: RegistrySpec, *, principal: RequestPrincipal | None = None,
) -> dict[str, Any] | None:
    """Keep whole-table state and raw mutations behind authority independent of the stored rows.

    The answer never depends on the path that asks, so a read request computes it once per caller
    and table under its policy snapshot: an egress walk asks it for every tie-table file it touches.
    """
    if not spec.cross_registry:
        return None
    from ..governance import policy
    from ..governance.principal import effective_principal

    who = effective_principal() if principal is None else principal
    answer = policy.request_snapshot_memo(
        # A session or a purpose grant compares integer wall time, so for such a caller the verdict lasts
        # one second at most; a caller with neither keeps it for the read.
        ("raw_registry_refusal", str(vault_root), spec.name, spec.instance_id, spec.binding_revision, who,
         int(time.time()) if who.authorization_session_id or who.verified_authorization_session or who.purpose
         else None),
        lambda: _raw_registry_refusal(vault_root, spec, who),
    )
    return None if answer is None else dict(answer)


def _authoring_refusal(vault_root: Path, spec: RegistrySpec) -> dict[str, Any] | None:
    """A propose or save refusal; a raw refusal names the step its adapter declares, if any.

    The step depends on the table alone, never on the caller or the rows, so it says nothing that
    the bare refusal does not.
    """
    refusal = raw_registry_refusal(vault_root, spec)
    if refusal is None:
        return admission_refusal(vault_root, spec)
    step = getattr(spec.adapter, "refusal_remediation", None)
    return {**refusal, "remediation": step} if isinstance(step, str) else refusal


def _raw_registry_refusal(vault_root: Path, spec: RegistrySpec, who: RequestPrincipal) -> dict[str, Any] | None:
    from ..governance import egress, lifecycle, policy, raw_protection
    from . import registry_specs

    refused = {"subject": spec.name, "available": False, "reason": "audience_restricted"}
    if not raw_protection.is_owner(who) or not egress.unrestricted_content_access(vault_root, who):
        return refused
    compiled = policy.load(vault_root)
    if compiled.blocked:
        return refused
    tombstones = lifecycle.tombstoned_paths(vault_root)
    # Authorize from declared storage rather than from the table's entries. The answer must
    # stay the same when a caller cannot see a dependent key being tied or removed.
    try:
        document = instances.configuration(vault_root)
        if document is None and compiled.empty and not tombstones:
            return None
        scopes = (None,) if document is None else (None, *document["private"])
        candidates = [
            instances.select(vault_root, target, scope, configured=lambda: document)
            for target in registry_specs().values() if not target.cross_registry for scope in scopes
        ]
    except RegistryError:
        return refused
    checked_paths: set[str] = set()
    checked_history: set[str] = set()
    for target in candidates:
        path = target.overlay(vault_root).relative_to(vault_root).as_posix()
        if path not in checked_paths:
            if egress._release_level_for_path_only_snapshot(
                vault_root, path, principal=who, policy=compiled, tombstones=tombstones,
                _registry_projection=True, **_overlay_fingerprint(vault_root, path, who),
            ) < egress.LEVEL_FULL:
                return refused
            checked_paths.add(path)
        if target.binding_revision is not None and target.stem not in checked_history:
            if _history_storage_level(
                vault_root, target, principal=who, policy=compiled, tombstones=tombstones,
            )[0] < egress.LEVEL_FULL:
                return refused
            checked_history.add(target.stem)
    return None


def history_refusal(
    vault_root: Path, spec: RegistrySpec, *, policy: Any | None = None,
    tombstones: frozenset[str] | None = None,
) -> dict[str, Any] | None:
    """Admit every kept snapshot before a history producer reads its header or bytes.

    `policy` and `tombstones` are handed in for a pass over many registries, as for
    `admission_refusal`.
    """
    from .. import registry_history
    from ..governance import egress

    root = Path(vault_root)
    directory = registry_history.history_dir(root, spec.stem).relative_to(root).as_posix()
    try:
        root.lstat()
    except FileNotFoundError:
        # No vault holds history; later files still require consumed-byte admission.
        return None
    except OSError:
        return {"subject": spec.name, "available": False, "reason": "audience_restricted"}
    level, absent = _history_storage_level(root, spec, policy=policy, tombstones=tombstones)
    if level < egress.LEVEL_FULL:
        return {"subject": spec.name, "available": False, "reason": "audience_restricted"}
    # A version that only the store holds yet is listed and restored from there, so it is admitted by that name here.
    names = registry_history.stored_names(root, spec.stem)
    if names is None:
        if absent:
            return None
        names = registry_history.kept_names(root, directory, suffix=".yaml")
    if names is None or any(
        egress.release_level_for_path_only(
            root, f"{directory}/{name}", policy=policy, tombstones=tombstones,
        ) < egress.LEVEL_FULL
        for name in names[: registry_history.HISTORY_KEEP]
    ):
        return {"subject": spec.name, "available": False, "reason": "audience_restricted"}
    return None


def _usage(
    vault_root: Path, spec: RegistrySpec, snapshot: Snapshot, *, for_removal: bool = False,
) -> Any:
    from .usage import Usage

    if spec.binding_revision is not None and not spec.usage_per_instance:
        # Existing aggregate projections have no instance identity; never union their counts.
        return Usage(available=False, reason="instance_projection_unavailable")
    read = spec.removal_usage if for_removal and spec.removal_usage is not None else spec.usage
    if read is None:
        return Usage(available=False, reason="not_counted")
    return read(vault_root, snapshot)


def _ordered(entries: list[Entry], usage: Any) -> list[Entry]:
    if usage.available:
        return sorted(
            entries,
            key=lambda entry: (
                entry.status != "active",
                -usage.counts.get(entry.key, 0),
                entry.key,
            ),
        )
    return entries


def save_contract(spec: RegistrySpec) -> dict[str, Any]:
    """What a `save` delta for this registry may carry, for a caller to read."""
    return {
        # `remove` reverts a vault key in every registry: one with a usage check takes an unused
        # key out and deprecates a used one; one without deprecates every key it names.
        "verbs": list(registry.delta_schema()["properties"]),
        "fields": sorted(spec.fields),
        "attributes": sorted(spec.attributes - spec.owner_attributes),
        "fixed_once_saved": sorted(spec.immutable),
        "replacement_required": spec.replacement_required,
        "promotion": spec.promotion,
    }


def inspect(
    vault_root: Path,
    spec: RegistrySpec,
    *,
    limit: int | None = None,
    continuation: str | None = None,
    domain: str | None = None,
) -> dict[str, Any]:
    """The live registry in the generic entry shape, paginated, with usage counts.

    A registry whose adapter has `inspect_view` decides which entries this caller sees, and
    takes `domain` to list only the entries that apply to it, with marks on each row.
    """
    if spec.binding_revision is None:
        spec = instances.select(vault_root, spec, authoring=True)
    size = INSPECT_DEFAULT_LIMIT if limit is None else int(limit)
    if not 1 <= size <= INSPECT_MAX_LIMIT:
        raise RegistryError(f"INVALID_REGISTRY_ARGUMENT: limit must be 1 to {INSPECT_MAX_LIMIT}")
    view = getattr(spec.adapter, "inspect_view", None)
    if domain is not None and view is None:
        raise RegistryError(f"INVALID_REGISTRY_ARGUMENT: {spec.name} inspect takes no domain")
    refusal = admission_refusal(vault_root, spec)
    if refusal is not None:
        return refusal
    raw_refusal = raw_registry_refusal(vault_root, spec)
    snapshot = registry.load(spec, vault_root)
    # A domain-filtered list is another list, so its continuation names its domain.
    listed = None if domain is None else hashlib.sha256(str(domain).encode()).hexdigest()[:16]
    offset = 0
    match = None
    if continuation is not None:
        match = _CONTINUATION_RE.fullmatch(str(continuation))
        if match is None:
            raise RegistryError(
                "STALE_REGISTRY_CONTINUATION: the registry changed; inspect again from the start"
            )
        if match.group(3) != listed:
            raise RegistryError(
                "INVALID_REGISTRY_CONTINUATION: this continuation pages a list with another "
                "context.domain; pass the same context.domain, or inspect again from the start"
            )
        offset = int(match.group(2))
    usage = _usage(vault_root, spec, snapshot)
    if view is None:
        shown, marks, view_findings = list(snapshot.entries.values()), {}, []
    else:
        shown, marks, view_findings = view(vault_root, spec, snapshot, domain)
    ordered = _ordered(shown, usage)
    effective_digest = snapshot.effective_digest if raw_refusal is None else None
    cursor_digest = effective_digest[:16] if effective_digest is not None else ""
    if view is not None:
        cursor_digest = registry.content_hash(json.dumps(
            [cursor_digest, [(entry.as_dict(), marks.get(entry.key)) for entry in ordered]], sort_keys=True,
        ))[:16]
    if match is not None and match.group(1) != cursor_digest:
        raise RegistryError(
            "STALE_REGISTRY_CONTINUATION: the registry view changed; inspect again from the start"
        )
    page = ordered[offset : offset + size]
    entries = []
    for entry in page:
        row = entry.as_dict()
        if usage.available:
            row["count"] = usage.counts.get(entry.key, 0)
        row.update(marks.get(entry.key, {}))
        entries.append(row)
    # A registry whose rows name something the caller may not see decides what each row serves of it.
    served = getattr(spec.adapter, "served_rows", None)
    if served is not None:
        entries = served(vault_root, entries)
    following = offset + len(page)
    out: dict[str, Any] = {
        "subject": spec.name,
        "content_hash": snapshot.content_hash if raw_refusal is None else None,
        "effective_digest": effective_digest,
        "total": len(ordered),
        "returned": len(page),
        "counts": "available" if usage.available else "unavailable",
        "entries": entries,
        "findings": [*(dict(item) for item in snapshot.findings if raw_refusal is None), *view_findings],
        "save": save_contract(spec) if raw_refusal is None else raw_refusal,
        "continuation": (
            f"v1:{cursor_digest}:{following}" + ("" if listed is None else f":{listed}")
            if following < len(ordered) else None
        ),
    }
    if usage.available:
        out["count_source"] = usage.source
    else:
        out["reason"] = usage.reason
    extra = getattr(spec.adapter, "inspect_extra", None)
    if extra is not None:
        out.update(extra(vault_root))
    return out


def _tokens(entry: Entry) -> dict[str, str]:
    """Each comparison token an entry claims, with the field that claims it."""
    tokens: dict[str, str] = {registry.token(entry.key): "key"}
    if entry.label:
        tokens.setdefault(registry.token(entry.label), "label")
    for alias in entry.aliases:
        tokens.setdefault(registry.token(alias), "aliases")
    for name in ("folder", "path_label"):
        value = entry.attributes.get(name)
        if isinstance(value, str) and value:
            tokens.setdefault(registry.token(value), f"attributes.{name}")
    tokens.pop("", None)
    return tokens


def _collisions(snapshot: Snapshot, proposed: Entry) -> list[dict[str, str]]:
    owners: dict[str, tuple[str, str]] = {}
    for entry in snapshot.entries.values():
        if entry.key == proposed.key:
            continue
        for value, field_name in _tokens(entry).items():
            owners.setdefault(value, (entry.key, field_name))
    out = []
    for value, field_name in _tokens(proposed).items():
        owner = owners.get(value)
        if owner is not None:
            out.append(
                {"key": owner[0], "field": field_name, "value": value, "existing_field": owner[1]}
            )
    return out


def _near_duplicates(
    snapshot: Snapshot, proposed: Entry, usage: Any, exact: set[str]
) -> list[dict[str, Any]]:
    from ..project_keys import _levenshtein

    mine = set(_tokens(proposed))
    out: list[dict[str, Any]] = []
    for entry in snapshot.entries.values():
        if entry.key == proposed.key or entry.key in exact:
            continue
        theirs = set(_tokens(entry))
        distance = min(
            (
                _levenshtein(left, right, max_dist=NEAR_DUPLICATE_DISTANCE)
                for left in mine
                for right in theirs
            ),
            default=NEAR_DUPLICATE_DISTANCE + 1,
        )
        if distance <= NEAR_DUPLICATE_DISTANCE:
            row: dict[str, Any] = {"key": entry.key, "distance": distance, "status": entry.status}
            if usage.available:
                row["count"] = usage.counts.get(entry.key, 0)
            out.append(row)
    return sorted(out, key=lambda row: (row["distance"], row["key"]))


def _inherited(spec: RegistrySpec, snapshot: Snapshot, entry: Entry, candidate: Any) -> dict[str, Any]:
    """Attributes the entry takes from its parent because it does not set them."""
    from ..relation_registry import RelationRegistry

    parent = snapshot.entries.get(entry.parent or "")
    if parent is None:
        return {}
    inherited = {
        name: registry._plain(value)
        for name, value in parent.attributes.items()
        if name in spec.attributes and name not in entry.attributes
    }
    if isinstance(candidate, RelationRegistry):
        inherited.pop("behaviours", None)
        behaviours = candidate.inherited_behaviours(entry.parent)
        if behaviours:
            inherited["behaviours"] = sorted(behaviours)
    return inherited


#: Most pages a removal report lists for one still-used key.
DEPENDANT_PAGES = 20
#: Pages one receipt line names; the full report carries `DEPENDANT_PAGES`.
_RECEIPT_PAGES = 3


def _removal_report(
    spec: RegistrySpec, after_entries: Mapping[str, Entry], delta: object, usage: Any
) -> dict[str, dict[str, Any]]:
    """What a `remove` delta did to each key it named: removed, or deprecated with its pages.

    A registry without a usage check counts nothing, so its deprecations list no dependants.
    """
    names = delta.get("remove") if isinstance(delta, Mapping) else None
    report: dict[str, dict[str, Any]] = {}
    for key in names or ():
        entry = after_entries.get(key)
        if entry is None:
            report[key] = {"action": "removed"}
            continue
        if entry.origin == "pack":
            # The overlay's own row for a shipped key is gone, so the shipped entry applies.
            report[key] = {"action": "removed", "shipped": True}
            continue
        if spec.usage is None:
            report[key] = {"action": "deprecated", "replaced_by": entry.replaced_by}
            continue
        pages = usage.holders(key, DEPENDANT_PAGES) if usage.holders is not None else None
        report[key] = {
            "action": "deprecated",
            "replaced_by": entry.replaced_by,
            "dependants": {
                "count": usage.count(key),
                "source": usage.source,
                "pages": None if pages is None else list(pages),
            },
        }
    return report


def _refuse_owner_attributes(spec: RegistrySpec, delta: object) -> None:
    """Refuse a delta that sets an attribute only the owner's settings tool may set.

    One check in `_candidate`, which `propose` and `save` share, so a proposal never validates what the
    save then refuses.
    """
    upserts = delta.get("upsert") if isinstance(delta, Mapping) else None
    if not isinstance(upserts, Mapping):
        return
    for key, row in upserts.items():
        attributes = row.get("attributes") if isinstance(row, Mapping) else None
        if not isinstance(attributes, Mapping):
            continue
        named = sorted(set(attributes) & spec.owner_attributes)
        if named:
            raise RegistryError(
                f"OWNER_SETTING_ONLY: upsert.{key}.attributes.{', '.join(named)} is the owner's setting; "
                "remove it from this save and change it with memory_settings "
                '(change {"saving_without_asking": {"value": "off|advisory|silent", "domain": "<domain>"}})'
            )


def _moved_excludes(root: Path, spec: RegistrySpec, before: Any, after: Any) -> list[dict[str, str]]:
    """A notice for each path exclude of a scope that the change from `before` to `after` gives another folder.

    In a `root` vault an exclude `Notes/<X>/...` is read as `<X>/...` while a registry names `<X>`, and as written while
    none does (`layout.read_selectors`). That decides what it lets out of a scope that selects both folders, such as
    `**`. The notice names a scope, so it is for the owner only. It never refuses the change: when another file cannot
    be read, it says that the excludes were not checked.
    """
    from .. import layout, vault
    from ..governance import egress, policy
    from . import registry_specs

    folders = getattr(spec.adapter, "area_folders", None)
    if folders is None or spec.instance_id != registry.PUBLIC_INSTANCE:  # a private instance names no area
        return []
    if folders(before) == folders(after) or layout.of(root) is not layout.Layout.ROOT:
        return []
    if egress.caller_restricted(root):
        return []
    scopes = [
        (scope, excludes) for scope in policy.load(root).scopes.values()
        if (excludes := (*scope.exclude_paths, *scope.exclude_refs))
    ]
    if not scopes:
        return []
    # Two registries can name one area (a home below a compiled area), so the area stays while the other names it.
    kept: frozenset[str] = frozenset()
    for other in registry_specs().values():
        if other.name == spec.name or not hasattr(other.adapter, "area_folders"):
            continue
        try:
            kept |= other.adapter.area_folders(registry.load(other, root).typed)
        except (RegistryError, vault.PathGuardError, OSError, UnicodeDecodeError) as error:
            return [{
                "code": "SCOPE_EXCLUDES_UNCHECKED",
                "path": other.name,
                "severity": "warning",
                "detail": (
                    f"the {other.name} registry cannot be read ({type(error).__name__}), so nothing says whether this "
                    "change gives an exclude of a scope another folder; run `evermatter doctor`, then compare the scopes"
                ),
            }]
    old, new = (
        layout.Reading(layout.Layout.ROOT, layout.areas_of(kept | folders(typed))) for typed in (before, after))
    folder = policy.governance_root(root).relative_to(root)
    return [
        {
            "code": "SCOPE_EXCLUDE_MOVES",
            "path": f"scopes.{scope.id}",
            "severity": "warning",
            "detail": (
                f"with this change the exclude `{value}` of the scope {scope.name or scope.id} lets out `{now}` and no "
                f"longer `{then}`, where another value of the scope, such as `**`, selects them; change the scope in "
                f"{folder / scope.source} if that is not what you want"
            ),
        }
        for scope, excludes in scopes
        for value, then, now in zip(
            excludes, layout.read_selectors(excludes, old), layout.read_selectors(excludes, new), strict=True)
        if then != now
    ]


def _candidate(
    vault_root: Path, spec: RegistrySpec, snapshot: Snapshot, delta: object, *, owner_setting: bool = False
) -> tuple[
    dict[str, Any], dict[str, Entry], Any, list[dict[str, Any]], dict[str, dict[str, Any]],
    list[dict[str, Any]],
]:
    """The overlay document after a delta, its typed registry, blocking findings, removals and notices.

    The adapter's optional `save_findings` reads the vault for the entries this delta touched: an
    error among them refuses the save, and any other is a notice that the save reports.
    """
    if not owner_setting:
        _refuse_owner_attributes(spec, delta)
    removing = isinstance(delta, Mapping) and bool(delta.get("remove"))
    usage = _usage(vault_root, spec, snapshot, for_removal=True) if removing else None
    document, touched, reverted = registry.apply_delta(spec, snapshot, delta, usage=usage)
    candidate = spec.adapter.parse_document(document)
    after_entries = spec.adapter.entries(candidate)
    registry.validate_replacements(
        spec, after_entries, unreplaced=registry.unreplaced(snapshot.entries) | reverted
    )
    blocking = registry.new_findings(snapshot.findings, spec.adapter.findings(candidate))
    removal = _removal_report(spec, after_entries, delta, usage) if removing else {}
    continuity = getattr(spec.adapter, "continuity", None)
    if continuity is not None:
        # A key the delta removed after counting it unused is no continuity break.
        gone = {key for key, outcome in removal.items() if outcome["action"] == "removed"}
        blocking.extend(dict(item) for item in continuity(snapshot.typed, candidate, gone))
    admission = getattr(spec.adapter, "admission", None)
    live = {k: v for k, v in touched.items() if k not in removal}
    if admission is not None:
        # Checks that read the vault run for the entries this delta touched, so state that moved
        # since an earlier save never blocks an unrelated one.
        blocking.extend(dict(item) for item in admission(vault_root, candidate, live))
    save_findings = getattr(spec.adapter, "save_findings", None)
    found = [] if save_findings is None else [dict(item) for item in save_findings(vault_root, spec, candidate, live)]
    blocking.extend(item for item in found if item.get("severity") == "error")
    notices = [item for item in found if item.get("severity") != "error"]
    notices += _moved_excludes(vault_root, spec, snapshot.typed, candidate)
    vault_entries = sum(1 for entry in after_entries.values() if entry.origin == "vault")
    if vault_entries > spec.cap:
        blocking.append(
            {
                "code": "registry_cap",
                "path": spec.name,
                "severity": "error",
                "detail": f"{spec.name} holds at most {spec.cap} vault entries",
            }
        )
    return document, touched, candidate, blocking, removal, notices


def propose(vault_root: Path, spec: RegistrySpec, delta: object) -> dict[str, Any]:
    """Read-only: what a save of `delta` would register, and what it resembles.

    It never takes `owner_setting`: the owner's settings tool saves without proposing first.
    """
    if spec.binding_revision is None:
        spec = instances.select(vault_root, spec, authoring=True)
    refusal = _authoring_refusal(vault_root, spec)
    if refusal is not None:
        return refusal
    snapshot = registry.load(spec, vault_root)
    out: dict[str, Any] = {"subject": spec.name, "expected_hash": snapshot.content_hash}
    try:
        _document, touched, candidate, blocking, removal, notices = _candidate(
            vault_root, spec, snapshot, delta
        )
    except RegistryError as exc:
        code, _, detail = str(exc).partition(": ")
        return {
            **out,
            "valid": False,
            "entries": [],
            "collisions": [],
            "near_duplicates": [],
            "findings": [{"code": code, "severity": "error", "detail": detail or str(exc)}],
            "save": save_contract(spec),
        }
    usage = _usage(vault_root, spec, snapshot)
    candidate_entries = spec.adapter.entries(candidate)
    rows: list[dict[str, Any]] = []
    collisions: list[dict[str, str]] = []
    near: list[dict[str, Any]] = []
    for key, proposed in touched.items():
        if key in removal:
            rows.append(
                {"key": key, "exists": True, "valid": True, "entry": proposed.as_dict(),
                 "action": removal[key]["action"]}
            )
            continue
        # The validated entry when it survived validation, else the proposal as sent.
        entry = candidate_entries.get(key, proposed)
        found = _collisions(snapshot, entry)
        collisions.extend(found)
        near.extend(_near_duplicates(snapshot, entry, usage, {item["key"] for item in found}))
        rows.append(
            {
                "key": key,
                "exists": key in snapshot.entries,
                "valid": key in candidate_entries,
                "entry": entry.as_dict(),
                "inherited": _inherited(spec, snapshot, entry, candidate),
            }
        )
    # A registry whose entries change what a search returns says what this delta would bring.
    reply_extra = getattr(spec.adapter, "reply_extra", None)
    extra = {} if reply_extra is None or blocking else reply_extra(
        vault_root, spec, candidate, {key: entry for key, entry in touched.items() if key not in removal}
    )
    return {
        **out,
        "valid": not blocking,
        "entries": rows,
        "collisions": collisions,
        "near_duplicates": near,
        "counts": "available" if usage.available else "unavailable",
        "findings": [*blocking, *notices],
        "save": save_contract(spec),
        **({"removal": removal} if removal else {}),
        **extra,
    }


def _restore_route(spec: RegistrySpec, version: str) -> str:
    """The restore call, written the way the serving surface spells it."""
    from .. import capabilities

    scope = {} if spec.instance_id == registry.PUBLIC_INSTANCE else {"registry_scope": spec.instance_id}
    return capabilities.active_call_text("schema_memory", {
        "subject": spec.name, "operation": "restore", "version": version,
        "expected_hash": "<hash>", "why": "<reason>", **scope,
    })


def _restore_line(spec: RegistrySpec, what: str, route: str, owner_notes: list[str]) -> str:
    """The receipt line for a restore: the longest owner-value sentence that keeps it within the terminal's bound."""
    from .. import mutation_terminal

    bound = mutation_terminal._VOCABULARY_RECEIPT_CHARS  # a line past it would drop the whole receipt
    head = f"{spec.name}: {what}. Pages keep their bytes; a page using a removed key is now unregistered debt. "
    for note in [*(f"{note} " for note in owner_notes), ""]:
        line = f"{head}{note}Undo: {route}"
        if len(line) <= bound:
            return line
    return line


def _removal_line(
    spec: RegistrySpec, key: str, outcome: Mapping[str, Any], route: str, carried: str | None = None
) -> str:
    """The receipt line for a removed or deprecated key; a pages list that is too long drops.

    `carried` says where an owner's value on the key went; it comes before the revert route and stays
    when the pages list drops.
    """
    tail = f"{carried} Revert: {route}" if carried else f"Revert: {route}"
    if outcome.get("shipped"):
        return f"{spec.name}: removed this vault's own row for {key}; the shipped {key} applies now, also to what is stored under that key. {tail}"
    if outcome["action"] == "removed":
        return f"{spec.name}: removed {key}, which nothing used. {tail}"
    successor = f" in favour of {outcome['replaced_by']}" if outcome["replaced_by"] else ""
    dependants = outcome.get("dependants")
    if dependants is None:
        return f"{spec.name}: deprecated {key}{successor}. {tail}"
    pages = dependants["pages"] or []
    shown = ", ".join(pages[:_RECEIPT_PAGES])
    more = f" and {len(pages) - _RECEIPT_PAGES} more" if len(pages) > _RECEIPT_PAGES else ""
    uses = f"; {dependants['count']} {dependants['source']} still use it"
    line = f"{spec.name}: deprecated {key}{successor}{uses}"
    full = f"{line}: {shown}{more}. {tail}" if shown else f"{line}. {tail}"
    from .. import mutation_terminal

    # A receipt line past the terminal's bound would drop the whole receipt.
    bound = mutation_terminal._VOCABULARY_RECEIPT_CHARS
    return full if len(full) <= bound else f"{line}. {tail}"


def receipt_lines(
    spec: RegistrySpec,
    before: Snapshot,
    after_entries: Mapping[str, Entry],
    touched: tuple[str, ...],
    version: str,
    removal: Mapping[str, Mapping[str, Any]] | None = None,
) -> list[str]:
    """One line per key a write registered or changed, with its revert route."""
    lines: list[str] = []
    owner_note = getattr(spec.adapter, "owner_note", None)
    for key in touched:
        entry = after_entries.get(key)
        previous = before.entries.get(key)
        # A key that left service while it carried an owner's value says where the value went.
        left_service = entry is None or (entry.status == "deprecated" and (previous is None or previous.status != "deprecated"))
        carried = owner_note(previous, entry) if owner_note is not None and previous is not None and left_service else None
        if removal and key in removal:
            lines.append(_removal_line(spec, key, removal[key], _restore_route(spec, version), carried))
            continue
        if entry is None:
            continue
        if previous is None:
            verb = "registered"
        elif entry.status == "deprecated" and previous.status != "deprecated":
            verb = (
                f"deprecated in favour of {entry.replaced_by}"
                if entry.replaced_by
                else "deprecated"
            )
        else:
            verb = "changed"
        parent = f"parent {entry.parent}" if entry.parent else "no parent"
        lines.append(
            f"{spec.name}: {verb} {key} ({parent}); in effect now for every agent. "
            f"{carried + ' ' if carried else ''}Revert: {_restore_route(spec, version)}"
        )
    return lines


def receipt(
    spec: RegistrySpec,
    before: Snapshot,
    after_entries: Mapping[str, Entry],
    touched: tuple[str, ...],
    version: str,
    removal: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """A registry save's receipt lines and, when it registered a key, the tie as its next step.

    The step rides `next_action`, which agents act on; as a receipt line they read past it.
    """
    from .. import vocabulary_topics

    # A rename's new key keeps the old key's ties, or its lack of them, so it is not offered.
    renamed = {entry.replaced_by for key in touched if (entry := after_entries.get(key)) is not None
               and entry.status == "deprecated" and entry.replaced_by}
    added = [key for key in registry.added_keys(before.entries, after_entries)
             if key in touched and key not in renamed]
    step = vocabulary_topics.tie_offer(spec, added)
    return {
        "vocabulary_receipt": receipt_lines(spec, before, after_entries, touched, version, removal),
        **({"next_action": step} if step is not None else {}),
    }


def warnings_of(notices: Sequence[Mapping[str, Any]]) -> dict[str, list[str]]:
    """A save's notices as the `warnings` its compact response carries, so they reach the agent at default detail."""
    return {"warnings": [f"{item['code']}: {item['detail']}" for item in notices]} if notices else {}


def first_use_lines(added: Mapping[str, Sequence[str]], version: str) -> list[str]:
    """One line per key a write registered on first use, with its revert route.

    An open registry (source kinds, domains) registers a key the first time a
    write uses it. The line is the write's own receipt: it appears once, in
    that write's response, and asks for nothing.
    """
    from . import registry_spec

    return [
        f"{name}: registered {key} on first use; in effect now for every agent. "
        f"Revert: {_restore_route(registry_spec(name), version)}"
        for name, keys in added.items()
        for key in keys
    ]


def queue_for_owner(
    vault_root: Path,
    spec: RegistrySpec,
    snapshot: Snapshot,
    proposal: object,
    why: str,
    reason: str,
    *,
    operation: str = "save",
) -> dict[str, Any]:
    """Queue a restricted principal's save for the owner; change nothing.

    The pending item carries the operation, the reason and the proposal as the
    caller sent them, so the owner reviews exactly what was asked.
    """
    if spec.family is None:
        return {"subject": spec.name, "available": False, "reason": reason, "saved": None}
    from .. import vocabulary_review
    from ..vocabulary_state import VocabularyState
    from ..vocabulary_workflow import Evidence, make_item

    question = json.dumps(
        {"registry": spec.name, "operation": operation, "why": why, "proposal": proposal},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    if len(question) > PENDING_MAX_CHARS:
        raise RegistryError(
            f"PENDING_PROPOSAL_TOO_LARGE: a proposal for the owner holds at most "
            f"{PENDING_MAX_CHARS} characters; save one entry at a time"
        )
    root = Path(vault_root)
    if spec.binding_revision is None:
        spec = instances.select(root, spec, authoring=True)
    target = spec.overlay(root).relative_to(root).as_posix()
    item = make_item(
        family=spec.family,
        signal=vocabulary_review.REGISTRY_PROPOSAL_SIGNAL,
        targets={target: snapshot.content_hash},
        evidence=[
            Evidence(target, snapshot.content_hash, vocabulary_review.REGISTRY_PROPOSAL_SIGNAL)
        ],
        # Validation reads only this target overlay; its server hash binds currency.
        registry_hashes={},
        projection_status="current",
        paths={target: target},
        question=question,
        logical_identity=f"registry-proposal:{spec.name}:{registry.content_hash(target + ':' + question)[:32]}",
    )
    VocabularyState(root).observe(item)
    return {
        "subject": spec.name,
        "state": "pending_review",
        "item_ref": item.ref,
        "reason": reason,
        "saved": None,
        "vocabulary_receipt": [
            f"{spec.name}: proposal queued for the owner as {item.ref}; the registry is "
            "unchanged. Write with the raw label meanwhile."
        ],
    }


def _promotion_removal(root: Path, spec: RegistrySpec, delta: object) -> tuple[object, tuple[Any, ...]]:
    from .. import promotion_proof, promotions

    if not isinstance(delta, Mapping) or "_promotion" not in delta:
        return delta, ()
    binding = promotion_proof.metadata(delta["_promotion"])
    # nosemgrep: ep-word-set, ep-word-membership -- the reserved undo protocol fixes this removal shape.
    if set(delta) != {"remove", "_promotion"} or not isinstance(delta["remove"], list):
        raise RegistryError("PROMOTION_SUBJECT_UNVERIFIED: undo requires a removal-only proposal")
    _promotion_id, entry = promotions.find(root, binding["ref"])
    if entry["kind"] != "registry" or any(
        item.get("registry") != spec.name
        or (item.get("scope") or registry.PUBLIC_INSTANCE) != spec.instance_id
        for item in entry["subjects"]
    ):
        raise RegistryError("PROMOTION_SUBJECT_UNVERIFIED: registry undo binding does not match")
    proofs = [promotion_proof.registry(root, item, spec=spec) for item in entry["subjects"]]
    if any(proof.status == "unverified" for proof in proofs):
        raise RegistryError("PROMOTION_SUBJECT_UNVERIFIED: original registry continuity is unavailable")
    keys = [item["key"] for item, proof in zip(entry["subjects"], proofs, strict=True) if proof.status == "same"]
    if delta["remove"] != keys or not keys or binding["expected_fingerprint"] != promotion_proof.fingerprint(proofs):
        raise RegistryError("PROMOTION_SUBJECT_CHANGED: original registry subjects changed")
    return {"remove": keys}, tuple(guard for proof in proofs for guard in proof.guards)


def save(
    vault_root: Path,
    spec: RegistrySpec,
    *,
    delta: object,
    expected_hash: str | None,
    why: str | None,
    review: str | None = None,
    owner_setting: bool = False,
) -> dict[str, Any]:
    """Apply one hash-guarded delta with its reason, keeping history.

    `owner_setting` is passed only by the owner's settings tool, which may set `spec.owner_attributes`.

    An adapter that declares `takeover` has a save that adds heading spellings return a preview
    first; the save commits only when `review` is that preview's `review_token`.
    """
    if not isinstance(why, str) or not why.strip():
        raise RegistryError("WHY_REQUIRED: save requires why")
    if not isinstance(expected_hash, str) or not expected_hash:
        raise RegistryError(
            "EXPECTED_HASH_REQUIRED: save requires expected_hash from inspect or propose"
        )
    root = Path(vault_root)
    reason = queues_for_owner(root)
    if spec.binding_revision is None:
        spec = instances.select(root, spec, authoring=True)
    refusal = _authoring_refusal(root, spec)
    if refusal is not None:
        return refusal
    snapshot = registry.load(spec, root)
    if expected_hash != snapshot.content_hash:
        raise RegistryError(
            f"STALE_REGISTRY: {spec.name} changed since expected_hash was read; inspect again"
        )
    delta, proof_guards = _promotion_removal(root, spec, delta)
    document, touched, candidate, blocking, removal, notices = _candidate(
        root, spec, snapshot, delta, owner_setting=owner_setting
    )
    if blocking:
        return {"subject": spec.name, "valid": False, "findings": [*blocking, *notices], "saved": None}
    if reason is not None:
        # Validated like the owner's save, so the owner reviews only deltas that apply.
        return queue_for_owner(root, spec, snapshot, delta, why.strip(), reason)
    rendered = spec.adapter.render(document)
    if len(rendered.encode("utf-8")) > registry.MAX_OVERLAY_BYTES:
        raise RegistryError(
            f"REGISTRY_TOO_LARGE: {spec.name} overlay would exceed "
            f"{registry.MAX_OVERLAY_BYTES} bytes"
        )
    takeover = getattr(spec.adapter, "takeover", None)
    taken = takeover(snapshot.typed, candidate) if takeover is not None else {}
    if taken:
        from .. import kind_takeover

        preview = kind_takeover.preview_for_save(
            root, spec=spec, operation="delta",
            change=[delta, rendered], before=snapshot.typed, after=candidate,
            taken=taken, review=review,
        )
        if preview is not None:
            return preview
    after_entries = spec.adapter.entries(candidate)
    added = registry.added_keys(snapshot.entries, after_entries)
    history = registry.commit(
        spec,
        root,
        rendered,
        operation="save",
        why=why.strip(),
        before_hash=snapshot.content_hash,
        previous=snapshot.overlay_text,
        added=added,
        required_guards=proof_guards,
    )
    _mark_committed()
    after = registry._build(spec, rendered)
    reply_extra = getattr(spec.adapter, "reply_extra", None)
    try:
        extra = {} if reply_extra is None else reply_extra(
            root, spec, candidate, {key: entry for key, entry in touched.items() if key not in removal}
        )
    except Exception:  # noqa: BLE001 - the save went through, so its reply never reports an error
        logging.getLogger(__name__).debug("registry save: reply extra unavailable", exc_info=True)
        extra = {}
    return {
        "subject": spec.name,
        "valid": True,
        "findings": notices,
        **warnings_of(notices),
        "why": why.strip(),
        "changed_keys": list(touched),
        **({"removal": removal} if removal else {}),
        **receipt(spec, snapshot, after.entries, tuple(touched), history["version"], removal),
        "saved": {
            "path": spec.overlay(root).relative_to(root).as_posix(),
            "content_hash": after.content_hash,
            "previous_hash": snapshot.content_hash,
            "effective_digest": after.effective_digest,
            "history": history,
        },
        **extra,
    }


def history(vault_root: Path, spec: RegistrySpec) -> dict[str, Any]:
    """The kept versions, newest first; reasons and principals for the owner only."""
    from .. import registry_history

    root = Path(vault_root)
    if spec.binding_revision is None:
        spec = instances.select(root, spec, authoring=True)
    refusal = raw_registry_refusal(root, spec) or admission_refusal(root, spec) or history_refusal(root, spec)
    if refusal is not None:
        return refusal
    snapshot = registry.load(spec, root)
    try:
        view = registry_history.history_view(
            root, stem=spec.stem, instance_admitted=spec.binding_revision is not None,
        )
    except registry_history.HistoryAdmissionRefused:
        return {"subject": spec.name, "available": False, "reason": "audience_restricted"}
    return {
        "subject": spec.name,
        "content_hash": snapshot.content_hash,
        **view,
    }


def restore(
    vault_root: Path,
    spec: RegistrySpec,
    *,
    version: str | None,
    expected_hash: str | None,
    why: str | None,
    review: str | None = None,
) -> dict[str, Any]:
    """Write a kept version's exact bytes back as a governed save of its own.

    Reverting is the point, so the in-place meaning rules do not apply; pages
    are never touched, and a page that used a removed key becomes debt.
    """
    from .. import kind_takeover, registry_history, semantic_language_registry

    if not version:
        raise RegistryError("INVALID_REGISTRY_ARGUMENT: restore requires version from history")
    if not isinstance(why, str) or not why.strip():
        raise RegistryError("WHY_REQUIRED: restore requires why")
    if not isinstance(expected_hash, str) or not expected_hash:
        raise RegistryError("EXPECTED_HASH_REQUIRED: restore requires expected_hash")
    root = Path(vault_root)
    from ..governance.principal import effective_principal
    from ..governance.raw_protection import is_owner

    if not is_owner(effective_principal()):
        return {"subject": spec.name, "available": False, "reason": "audience_restricted"}
    if spec.binding_revision is None:
        spec = instances.select(root, spec, authoring=True)
    refusal = raw_registry_refusal(root, spec) or admission_refusal(root, spec) or history_refusal(root, spec)
    if refusal is not None:
        return refusal
    snapshot = registry.load(spec, root)
    if expected_hash != snapshot.content_hash:
        raise RegistryError(
            f"STALE_REGISTRY: {spec.name} changed since expected_hash was read; inspect again"
        )
    try:
        text = registry_history.read_version(root, stem=spec.stem, version=version)
    except registry_history.HistoryAdmissionRefused:
        return {"subject": spec.name, "available": False, "reason": "audience_restricted"}
    restored = spec.adapter.parse(text, registry.content_hash(text))
    # Restore preserves legacy reader meaning, but never republishes invalid bytes.
    semantic_language = isinstance(restored, semantic_language_registry.SemanticLanguageRegistry)
    findings = (
        tuple(finding.as_dict() for finding in restored.findings)
        if semantic_language else spec.adapter.findings(restored)
    )
    blocking = registry.new_findings((), findings)
    after_entries = spec.adapter.entries(restored)
    notices = []
    save_findings = getattr(spec.adapter, "save_findings", None)
    if spec.cross_registry and save_findings is not None:
        changed = {key: entry for key, entry in after_entries.items() if snapshot.entries.get(key) != entry}
        notices = save_findings(root, spec, restored, changed)
        blocking.extend(item for item in notices if item.get("severity") == "error")
    notices = [*notices, *_moved_excludes(root, spec, snapshot.typed, restored)]
    if semantic_language:
        blocking.extend(semantic_language_registry.new_reserved_heading_findings(snapshot.typed, restored))
    if blocking:
        return {"subject": spec.name, "valid": False, "findings": blocking, "saved": None}
    if semantic_language:
        taken = kind_takeover.added_spellings(snapshot.typed, restored)
        if taken:
            preview = kind_takeover.preview_for_save(
                root, spec=spec, operation="restore",
                change=[version, text], before=snapshot.typed, after=restored,
                taken=taken, review=review,
            )
            if preview is not None:
                return preview
    removed = sorted(set(snapshot.entries) - set(after_entries))
    # A restore can set, change or drop an owner's value on a domain: the receipt says so.
    owner_changes = getattr(spec.adapter, "owner_changes", None)
    owner_notes = owner_changes(snapshot.typed, restored) if owner_changes is not None else []
    # Taxonomy subjects share one overlay; an exact restore can remove keys on both axes.
    from . import registry_specs

    removed_by_registry = {}
    for related in registry_specs().values():
        if spec.binding_revision is not None:
            related = instances.select(root, related,
                                       None if spec.instance_id == registry.PUBLIC_INSTANCE else spec.instance_id)
        if related.overlay(root) != spec.overlay(root):
            continue
        before = related.adapter.entries(
            related.adapter.parse(
                snapshot.overlay_text,
                snapshot.content_hash,
            )
        )
        after_related = related.adapter.entries(
            related.adapter.parse(text, registry.content_hash(text))
        )
        missing = sorted(set(before) - set(after_related))
        if missing:
            removed_by_registry[related.name] = missing
    added = registry.added_keys(snapshot.entries, after_entries)
    history = registry.commit(
        spec,
        root,
        text,
        operation="restore",
        why=why.strip(),
        before_hash=snapshot.content_hash,
        previous=snapshot.overlay_text,
        added=added,
    )
    _mark_committed()
    after = registry._build(spec, text)
    return {
        "subject": spec.name,
        "valid": True,
        "why": why.strip(),
        "restored": version,
        "removed_keys": removed,
        "removed_by_registry": removed_by_registry,
        "findings": [*(dict(item) for item in after.findings), *notices],
        **warnings_of(notices),
        "vocabulary_receipt": [
            _restore_line(
                spec,
                # Registries that share this overlay lose keys too: name each one only when several do.
                f"restored version {version}{_removed_clause(removed_by_registry, removed)}",
                _restore_route(spec, history["version"]),
                owner_notes,
            )
        ],
        "saved": {
            "path": spec.overlay(root).relative_to(root).as_posix(),
            "content_hash": after.content_hash,
            "previous_hash": snapshot.content_hash,
            "effective_digest": after.effective_digest,
            "history": history,
        },
    }


def _removed_clause(removed_by_registry: dict[str, list[str]], removed: list[str]) -> str:
    """The receipt's "removed" clause: bare keys; each registry is named when several lost keys."""
    if len(removed_by_registry) > 1:
        return "; removed " + "; ".join(
            f"{name} {', '.join(keys)}" for name, keys in sorted(removed_by_registry.items())
        )
    keys = next(iter(removed_by_registry.values()), removed)
    return f"; removed {', '.join(keys)}" if keys else ""


def _mark_committed() -> None:
    from ..writer_lease import mark_active_mutation_committed

    mark_active_mutation_committed()

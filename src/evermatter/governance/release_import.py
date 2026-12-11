"""The destination half of a directed release: the per-transfer key, the import and its idempotent outcome.

The control plane asks for a recipient, then delivers the source's ciphertext, and a retry after a lost answer asks again.
All of it lives in one non-rebuildable state family beside the vault (`reserved_paths.RELEASE_IMPORT_DIRNAME`), so a
restart or a restore of the vault keeps the key of a release in flight and the outcome of each transfer ID.

Each transfer keeps one key file and one record. The record names the outcome and the item; the import writes the item
first and the record second, so the record is the commit point. The key goes after the record, and the record outlives
the item and the key, so a retry answers the first outcome and never writes a second item.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from .. import cloud_cell, memory_refs, note_types, private_state, reserved_paths, vault
from ..kbdir import managed_form, managed_join
from . import membership, release_transfer, workspace_members
from . import policy as policy_module
from . import principal as principal_module
from .decisions import decide
from .principal import RequestPrincipal
from .release_transfer import (
    FAILED,
    IMPORTED,
    ReleaseRefused,
    checked_transfer_id,
    now_iso,
    read_json,
    state_unreadable,
)
from .transaction import fsync_directory

# The kept transfer's third state, before the destination holds an outcome; the release protocol fixes it.
AWAITING = "awaiting-import"
# The body of a recipient request is one small object, `{"purpose": "..."}`.
MAX_RECIPIENT_BODY_BYTES = 1024
# A key that sees no ciphertext for this long is discarded and its transfer recorded as failed, so the control plane
# must deliver a transfer's ciphertext within it. A transfer settles in minutes; a day leaves room for a control-plane retry.
KEY_LIFETIME_SECONDS = 24 * 3600
# The ciphertext holds the manifest, a newline and the approved bytes. The manifest names two workspaces and a purpose of
# at most 256 characters each, which JSON may spell in 12 bytes a character, so 8 KiB covers its widest form. Age adds one
# header of about 200 bytes and 16 bytes of tag for each 64 KiB chunk, so 1 KiB covers its framing for the largest payload.
_MANIFEST_BUDGET = 8 * 1024
_AGE_FRAMING = 1024
# The one payload cap is the source's; this adds only the framing that sits above it.
MAX_CIPHERTEXT_BYTES = release_transfer.MAX_PAYLOAD_BYTES + _MANIFEST_BUDGET + 1 + _AGE_FRAMING
_AGE_TIMEOUT_SECONDS = 60
_MANIFEST_FIELDS = frozenset(  # nosemgrep: ep-word-set -- the manifest contract's closed field names.
    {"transfer_id", "source_workspace", "destination_workspace", "content_sha256", "purpose"}
)
# Where a release lands when its scope names no folder: the notes area the typed writer files under.
_DEFAULT_FOLDER = note_types.NOTES_FOLDER
# The frontmatter key that each metadata selector reads, and whether it holds a list; the page parser fixes both.
_SELECTOR_FIELDS = (  # nosemgrep: ep-word-set -- the closed frontmatter keys of the scope selector kinds.
    ("tags", "tags", True), ("projects", "project", False), ("types", "type", False), ("classes", "classes", True),
)


_EXPIRED_REASON = "The release expired before it was delivered."


class _ImportFailed(ReleaseRefused):
    """A refusal that settles the transfer: the destination records `failed` and discards the key, never retries it."""


def _final(code: str, sentence: str, fix: str) -> _ImportFailed:
    return _ImportFailed(code, sentence, fix, status=409)


def _key_path(store: Path, transfer_id: str) -> Path:
    return store / f"key-{transfer_id}.txt"


def _record_path(store: Path, transfer_id: str) -> Path:
    return store / f"transfer-{transfer_id}.json"


def _held(store: Path, transfer_id: str) -> dict[str, Any] | None:
    return read_json(_record_path(store, transfer_id))


def _current_policy(root: Path) -> policy_module.Policy:
    """The policy as it stands now. A policy that cannot compile is transient, so a release in flight never fails on it."""
    with policy_module.outside_request_policy_snapshot():
        current = policy_module.load(root)
    if current.blocked:
        raise ReleaseRefused(
            "RELEASE_POLICY_UNAVAILABLE", "This workspace cannot read its policy right now.",
            "Retry in a few seconds; if it fails again, ask an administrator to fix the policy documents.",
            status=503, retry_after=5)
    return current


def _permission(current: policy_module.Policy, source_workspace: str, purpose: str) -> policy_module.ImportPermission:
    """The one import permission that admits this source and purpose under the policy now, or a refusal that names the fix."""
    if not current.transfers_enabled("import"):
        raise _final(
            "RELEASE_IMPORTS_OFF", "This workspace does not accept releases because imports are switched off.",
            "Ask an administrator to switch imports on in policy.")
    admitting = [
        item for item in current.import_permissions
        if item.source_workspace == source_workspace and item.purpose == purpose
    ]
    if not admitting:
        raise _final(
            "RELEASE_NO_PERMISSION", "This workspace has no import permission for that source and purpose.",
            "Ask an administrator to write an import permission for the source workspace and the purpose.")
    if len(admitting) > 1:
        raise _final(
            "RELEASE_PERMISSION_AMBIGUOUS", "More than one import permission admits that source and purpose.",
            "Ask an administrator to keep one import permission for the source workspace and the purpose.")
    return admitting[0]


def _own_workspace(root: Path) -> str:
    """This cell's workspace (tenant) ID; a vault with no applied membership revision is not a workspace."""
    applied = workspace_members.applied(root)
    if applied is None:
        raise _final(
            "RELEASE_NOT_A_WORKSPACE", "This vault is not a workspace, so it cannot take a release.",
            "Release to a workspace that has members.")
    return applied.tenant


def _make_key(store: Path, transfer_id: str) -> bytes:
    """Create the transfer's age identity without replacing one, and return the identity that the transfer now holds."""
    path = _key_path(store, transfer_id)
    temporary = store / f"key-{transfer_id}.{uuid.uuid4().hex}.tmp"
    try:
        # `age-keygen -o` writes the file owner-only, as the import path's key creation relies on.
        subprocess.run(["age-keygen", "-o", str(temporary)], check=True, capture_output=True, timeout=10)
        with temporary.open("rb+") as sink:
            os.fsync(sink.fileno())
        try:
            os.link(temporary, path)
        except FileExistsError:
            pass  # a repeat of the recipient request won the link; its key is the transfer's key
        fsync_directory(store)
    except (OSError, subprocess.SubprocessError):
        raise ReleaseRefused(
            "RELEASE_KEY_FAILED", "This workspace could not make the key for this release.",
            "Retry in a few seconds; if it fails again, ask the workspace operator to check `age-keygen` on the cell.",
            status=503) from None
    finally:
        temporary.unlink(missing_ok=True)
    return path.read_bytes()


def _public_recipient(identity: bytes) -> str:
    from .. import cloud_import_job

    try:
        return cloud_import_job.recipient_of_identity(identity)
    except ValueError:
        raise state_unreadable() from None


def _write_record(store: Path, record: dict[str, Any]) -> None:
    try:
        private_state.write_record(store, f"transfer-{record['transfer_id']}", record, temp_suffix=".tmp", durable=True)
        private_state.sync_directory(store)
    except OSError:
        raise state_unreadable() from None


def _close(store: Path, record: dict[str, Any], state: str, **extra: Any) -> dict[str, Any]:
    """Hold the outcome, then discard the key; the record is the commit, so a crash before the unlink leaves a key that the sweep removes."""
    closed = {**record, "state": state, "closed_at": now_iso(), **extra}
    _write_record(store, closed)
    _key_path(store, record["transfer_id"]).unlink(missing_ok=True)
    return closed


def _expired(record: dict[str, Any]) -> bool:
    return record["expires_at"] <= int(time.time())


def sweep(vault_root: Path) -> None:
    """Close each transfer whose key outlived its lifetime as failed, and remove each key that no open transfer needs.

    The destination runs it on every request it serves, so an idle cell keeps an expired key only until its next one.
    """
    store = state_dir(Path(vault_root))
    for key in store.glob("key-*.txt"):
        transfer_id = key.name.removeprefix("key-").removesuffix(".txt")
        record = _held(store, transfer_id)
        if record is None:
            # A key with no record is a recipient request that stopped before its record: its own age bounds it.
            if key.stat().st_mtime + KEY_LIFETIME_SECONDS <= time.time():
                key.unlink(missing_ok=True)
        elif record["state"] != AWAITING:
            key.unlink(missing_ok=True)
        elif _expired(record):
            _close(store, record, FAILED, code="RELEASE_EXPIRED", reason=_EXPIRED_REASON)


def recipient(vault_root: Path, transfer_id: str, source_workspace: str, body: bytes) -> dict[str, str]:
    """Make this transfer's key and answer its public recipient, when an import permission admits the source and purpose.

    A repeat for the same transfer answers the same recipient. A refusal leaves no key.
    """
    from ..writer_lease import get_manager

    root = Path(vault_root)
    transfer_id = checked_transfer_id(transfer_id)
    source_workspace = checked_workspace(source_workspace)
    purpose = _recipient_purpose(body)
    with get_manager().absorbing_mutation_guard(root, operation="release_recipient"):
        sweep(root)
        _permission(_current_policy(root), source_workspace, purpose)
        _own_workspace(root)
        store = state_dir(root)
        held = _held(store, transfer_id)
        if held is not None:
            if (held["source_workspace"], held["purpose"]) != (source_workspace, purpose):
                raise ReleaseRefused(
                    "RELEASE_RECIPIENT_CONFLICT", "This transfer already has a key for another source or purpose.",
                    "Start a new transfer instead of changing this one.")
            if held["state"] != AWAITING:
                raise ReleaseRefused(
                    "RELEASE_TRANSFER_CLOSED", "This transfer already has an outcome, so its key is gone.",
                    "Read the outcome instead of asking for a key again.", status=410)
            return {"transfer_id": transfer_id, "recipient": held["recipient"]}
        recipient_key = _public_recipient(_make_key(store, transfer_id))
        _write_record(store, {
            "transfer_id": transfer_id, "source_workspace": source_workspace, "purpose": purpose,
            "recipient": recipient_key, "state": AWAITING, "received_at": now_iso(),
            "expires_at": int(time.time()) + KEY_LIFETIME_SECONDS,
        })
    return {"transfer_id": transfer_id, "recipient": recipient_key}


def checked_workspace(value: object) -> str:
    """The source workspace a request names: a tenant ID, which the membership revision's contract fixes as a canonical id."""
    workspace = cloud_cell.canonical_app_id(value)
    if workspace is None:
        raise ReleaseRefused(
            "RELEASE_WORKSPACE_INVALID", "That is not a workspace ID.", "Name the source workspace by its ID.", status=400)
    return workspace


def _recipient_purpose(body: bytes) -> str:
    invalid = ReleaseRefused(
        "RELEASE_RECIPIENT_REQUEST_INVALID", "The recipient request is not valid.",
        'Send {"purpose": "<the release purpose>"}.', status=400)
    if len(body) > MAX_RECIPIENT_BODY_BYTES:
        raise invalid
    try:
        data = json.loads(body)
    except ValueError:
        raise invalid from None
    purpose = data.get("purpose") if isinstance(data, dict) and set(data) == {"purpose"} else None
    if not release_transfer.is_bounded_text(purpose):
        raise invalid
    return purpose


@dataclass(frozen=True, slots=True)
class _Page:
    path: str
    text: str
    ref: str


def _identity_of(transfer_id: str) -> str:
    """The item's stable identity, derived from the transfer so that a retry after a crash builds the same bytes."""
    return str(uuid.uuid5(uuid.UUID(transfer_id), "release-import"))


def _literal_folder(pattern: str) -> str:
    """The folder that a path selector spells before its first wildcard, or "" when it spells none."""
    wild = min((index for index in map(pattern.find, "*?[") if index >= 0), default=len(pattern))
    return pattern[:wild].rpartition("/")[0]


def _candidates(scope: policy_module.Scope, name: str):
    """The (path, extra frontmatter) pairs that the scope's own selectors name, the most direct first."""
    for pattern in scope.paths:
        folder = _literal_folder(pattern)
        if folder:
            # An authored selector is relative to the managed root or spells it, so the page lands inside the root either way.
            yield f"{managed_form(folder)}/{name}", {}
    default = f"{managed_join(_DEFAULT_FOLDER)}/{name}"
    for selector, field, is_list in _SELECTOR_FIELDS:
        for value in getattr(scope, selector):
            yield default, {field: [value] if is_list else value}
    # A residual scope selects what nothing else selects, so a plain page in the default folder is its member.
    yield default, {}


def _land_page(
    root: Path, current: policy_module.Policy, permission: policy_module.ImportPermission, transfer_id: str, content: bytes,
) -> _Page:
    """The page that puts `content` in the permission's scope alone, or a refusal when no spelling of it is that scope's only member."""
    scope = current.scopes.get(permission.scope_id)
    try:
        body = content.decode("utf-8")
    except UnicodeError:
        raise _final(
            "RELEASE_NOT_TEXT", "This workspace could not import the release because it is not UTF-8 text.",
            "Ask the source to release a text draft.") from None
    identity = _identity_of(transfer_id)
    name = f"release-{transfer_id}.md"
    for path, extra in () if scope is None else _candidates(scope, name):
        frontmatter = {memory_refs.ID_FIELD: identity, **extra}
        text = f"---\n{yaml.safe_dump(frontmatter, sort_keys=False, allow_unicode=True)}---\n\n{body}"
        # The scopes come from the bytes as written, so frontmatter in the draft could not add a scope.
        written, _body, _text = vault.parse_frontmatter(text)
        if (
            reserved_paths.classify_logical(path).disposition is not reserved_paths.PathDisposition.ORDINARY
            or policy_module.is_governance_path(path)
        ):
            continue
        try:
            scopes = membership.prospective_scopes(root, path, written, policy=current)
        except membership.MembershipUnresolved:
            continue
        if scopes == frozenset({permission.scope_id}):
            return _Page(path, text, memory_refs.memory_ref(identity))
    raise _final(
        "RELEASE_SCOPE_UNUSABLE", "This workspace could not import the release because its scope cannot take a new page.",
        "Ask an administrator to give the import permission a scope that selects a folder or a tag.")


def _decrypt(store: Path, transfer_id: str, ciphertext: bytes) -> bytes:
    try:
        result = subprocess.run(
            ["age", "-d", "-i", str(_key_path(store, transfer_id))], input=ciphertext, capture_output=True,
            timeout=_AGE_TIMEOUT_SECONDS)
    except (OSError, subprocess.SubprocessError):
        raise ReleaseRefused(
            "RELEASE_DECRYPTION_UNAVAILABLE", "This workspace could not open the release right now.",
            "Retry in a few seconds; if it fails again, ask the workspace operator to check `age` on the cell.",
            status=503) from None
    if result.returncode != 0:
        raise _final(
            "RELEASE_UNDECRYPTABLE", "This workspace could not import the release because its key does not open it.",
            "Start a new release.")
    return result.stdout


def _manifest(plain: bytes, record: dict[str, Any], own: str) -> bytes:
    """The content, once the manifest inside the ciphertext names this transfer, both workspaces and the purpose and its digest matches."""
    mismatch = _final(
        "RELEASE_MANIFEST_MISMATCH", "This workspace could not import the release because it is not the one this transfer expects.",
        "Start a new release.")
    head, newline, content = plain.partition(b"\n")
    try:
        manifest = json.loads(head) if newline else None
    except ValueError:
        raise mismatch from None
    if not isinstance(manifest, dict) or set(manifest) != _MANIFEST_FIELDS:
        raise mismatch
    expected = {
        "transfer_id": record["transfer_id"], "source_workspace": record["source_workspace"],
        "destination_workspace": own, "purpose": record["purpose"],
    }
    if any(manifest[field] != value for field, value in expected.items()):
        raise mismatch
    if len(content) > release_transfer.MAX_PAYLOAD_BYTES:
        raise _final(
            "RELEASE_TOO_LARGE",
            f"This workspace could not import the release because it is larger than {release_transfer.MAX_PAYLOAD_BYTES // 1024} KiB.",
            "Release a shorter draft.")
    if manifest["content_sha256"] != hashlib.sha256(content).hexdigest():
        raise _final(
            "RELEASE_DIGEST_MISMATCH", "This workspace could not import the release because its bytes do not match the manifest.",
            "Start a new release.")
    return content


def _commit_page(root: Path, page: _Page, principal: RequestPrincipal) -> None:
    """Write the page whole in one batch, under a principal that names the permission and never the owner or a member."""
    try:
        with principal_module.request_scope(principal):
            vault.batch_atomic_write(
                [vault.PlannedWrite(path=root / page.path, content=page.text, create_only=True)], vault_root=root)
    except vault.CreateOnlyConflict:
        raise _final(
            "RELEASE_ITEM_EXISTS", "This workspace could not import the release because its page name is taken.",
            "Start a new release.") from None


def _landed(root: Path, record: dict[str, Any]) -> dict[str, str] | None:
    """The item that an earlier attempt wrote before the outcome was recorded, or None when its page is not there.

    An attempt records where it will write, then writes. When it stopped between the write and the outcome, the page
    is already admitted, so the retry records it as imported and does not read the policy again.
    """
    landing = record.get("landing")
    if landing is None:
        return None
    try:
        written, _body, _text = vault.parse_frontmatter((root / landing).read_text(encoding="utf-8"))
    except (OSError, UnicodeError):
        return None
    identity = _identity_of(record["transfer_id"])
    if written.get(memory_refs.ID_FIELD) != identity:
        return None
    return {"item_path": landing, "item_ref": memory_refs.memory_ref(identity)}


def import_release(vault_root: Path, transfer_id: str, source_workspace: str, ciphertext: bytes) -> dict[str, str]:
    """Open the release with the transfer's key, check it, import it in one transaction and answer `imported` or `failed`.

    A transfer that holds an outcome answers it again without reading the body.
    """
    from ..writer_lease import get_manager

    root = Path(vault_root)
    transfer_id = checked_transfer_id(transfer_id)
    source_workspace = checked_workspace(source_workspace)
    with get_manager().absorbing_mutation_guard(root, operation="release_import"):
        sweep(root)
        store = state_dir(root)
        record = _held(store, transfer_id)
        if record is None:
            raise ReleaseRefused(
                "RELEASE_NO_RECIPIENT", "This workspace has no key for this transfer.",
                "Ask for a recipient before delivering the release.")
        if record["state"] != AWAITING:
            return _answer(record)
        if record["source_workspace"] != source_workspace:
            raise ReleaseRefused(
                "RELEASE_SOURCE_MISMATCH", "This transfer's key was made for another source workspace.",
                "Deliver the release from the source workspace that asked for the key.")
        try:
            closed = _close(store, record, IMPORTED, **(_landed(root, record) or _import(root, store, record, ciphertext)))
        except _ImportFailed as failure:
            closed = _close(store, record, FAILED, code=failure.code, reason=failure.reason)
    return _answer(closed)


def _import(root: Path, store: Path, record: dict[str, Any], ciphertext: bytes) -> dict[str, str]:
    """Every check and the one write of an import; a settled refusal is `_ImportFailed`, an unavailable store is not."""
    current = _current_policy(root)
    permission = _permission(current, record["source_workspace"], record["purpose"])
    own = _own_workspace(root)
    content = _manifest(_decrypt(store, record["transfer_id"], ciphertext), record, own)
    # The permission's audience must read what lands, or the release would publish a page that no one could open.
    if decide(frozenset({permission.scope_id}), audience=permission.audience, policy=current).level <= policy_module.DISCLOSURE_MIN:
        raise _final(
            "RELEASE_AUDIENCE_CLOSED", "This workspace could not import the release because the permission's audience cannot read its scope.",
            "Ask an administrator to give that audience a rule on the scope.")
    page = _land_page(root, current, permission, record["transfer_id"], content)
    _write_record(store, {**record, "landing": page.path})
    _commit_page(root, page, principal_module.release_import_principal(
        transfer_id=record["transfer_id"], scope_id=permission.scope_id))
    return {"item_path": page.path, "item_ref": page.ref}


_SENTENCES = {
    AWAITING: "This workspace holds the key for this release and has not received it yet.",
    IMPORTED: "This workspace imported the release.",
    FAILED: "This workspace could not import the release.",
}


def _answer(record: dict[str, Any]) -> dict[str, str]:
    """The control plane's reply: the transfer's first outcome, which a retry repeats."""
    answer = {"transfer_id": record["transfer_id"], "outcome": record["state"]}
    if record["state"] == FAILED:
        answer["reason"] = record["reason"]
    return answer


def status(vault_root: Path, transfer_id: str, who: RequestPrincipal) -> dict[str, Any] | None:
    """The state of one received transfer for a workspace owner or administrator, or None when this cell received none.

    Nobody else reads it, and a reader without that authority learns nothing of whether the transfer exists.
    """
    root = Path(vault_root)
    transfer_id = checked_transfer_id(transfer_id)
    if not release_transfer.is_approver(root, who):
        raise release_transfer.refuse_unauthorised()
    record = _held(state_dir(root), transfer_id)
    if record is None:
        return None
    if record["state"] == AWAITING and _expired(record):
        # A read writes nothing; the next request the cell serves records this and discards the key.
        record = {**record, "state": FAILED, "reason": _EXPIRED_REASON}
    view: dict[str, Any] = {
        "outcome": _SENTENCES[record["state"]], "state": record["state"], "transfer_id": transfer_id,
        "purpose": record["purpose"], "received_at": record["received_at"],
    }
    if record["state"] == IMPORTED:
        view["item_ref"] = record["item_ref"]
    if record["state"] == FAILED:
        view["reason"] = record["reason"]
    return view


def state_dir(vault_root: Path) -> Path:
    """The destination's release-import state family, created owner-only."""
    return private_state.store(Path(vault_root), reserved_paths.RELEASE_IMPORT_DIRNAME)

"""Intrinsic release floor for explicitly protected immutable artifacts."""

from __future__ import annotations

import hashlib
import os
import re
import sqlite3
import time
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import unquote

import yaml

from .. import context_refs, layout, memory_refs, request_budget, reserved_paths, state_paths, vault
from ..kbdir import managed_split
from . import (
    authorization_custody,
    authorization_session_authority,
    authorization_session_lifecycle,
    store,
)
from .principal import OWNER_AUDIENCE, RequestPrincipal

if TYPE_CHECKING:
    from .policy import ReleaseGrant

PREFIX = "__exomem_raw_v1__"
#: The frontmatter key of a protected companion's binding block, which the RAW protection format fixes.
FIELD = "raw_protection"
#: The block's key that names the protected original.
ARTIFACT_PATH_KEY = "artifact_path"
COMPATIBILITY_ID = "raw-protection-v1"
_DIGEST = re.compile(r"[0-9a-f]{64}\Z")


class AuthorityUnreadable(RuntimeError):
    """The protected authority stores could not be checked."""


@dataclass(slots=True)
class ReferenceAuthority:
    """Share the authority check for one reply's duplicate-owner decisions."""

    root: Path
    who: RequestPrincipal
    checked: int | None = None
    result: tuple[bool, str | None] = (False, None)

    @contextmanager
    def batch(self):
        token = _REFERENCE_AUTHORITY.set(self)
        try:
            yield
        finally:
            _REFERENCE_AUTHORITY.reset(token)

    def read(self) -> tuple[bool, str | None]:
        # Session, purpose and custody all compare integer wall time. Recheck as that input moves.
        now = int(time.time())
        if self.checked != now:
            self.result = _authority(self.root, self.who)
            self.checked = now
        return self.result


_REFERENCE_AUTHORITY: ContextVar[ReferenceAuthority | None] = ContextVar("raw_reference_authority", default=None)


def marked(path: str) -> bool:
    """Recognize the copy-stable floor without reading any file or registry."""
    # Exact fast refusal: without an escape, unquoting changes nothing, and a
    # component whose casefold starts with the prefix puts it in the whole
    # path's casefold, because casefold maps each code point independently.
    if "%" not in path and PREFIX not in path.casefold():
        return False
    return any(part.casefold().startswith(PREFIX) for part in unquote(path).replace("\\", "/").split("/"))


def required_compatibility(root: Path) -> frozenset[str]:
    """Bounded launch-only name probe; missing companions/state do not erase the floor."""
    pending = [Path(root)]
    visited = 0
    while pending:
        directory = pending.pop()
        try:
            with os.scandir(directory) as entries:
                for entry in entries:
                    visited += 1
                    if marked(entry.name) or visited > 250_000:
                        return frozenset({COMPATIBILITY_ID})
                    if entry.is_dir(follow_symlinks=False):
                        pending.append(Path(entry.path))
        except FileNotFoundError:
            continue
        except OSError:
            # A reader unable to prove absence must understand the format.
            return frozenset({COMPATIBILITY_ID})
    return frozenset()


def is_owner(who: RequestPrincipal) -> bool:
    """The owner on any surface: local, a remote connector, the REST key or the
    transfer bearer. Every other audience needs a whole-artifact release."""
    return who.resolved and who.audience_id == OWNER_AUDIENCE


def has_unrestricted_access(root: Path, who: RequestPrincipal, *, report_unreadable: bool = False) -> bool:
    """Keep owner recall unrestricted only while its authority remains valid."""
    return is_owner(who) and _authority(root, who, report_unreadable=report_unreadable)[0]


def protect(page: str, *, artifact_path: str, digest: str) -> str:
    """Bind the companion's existing identity to its immutable original."""
    block = {
        "version": 1,
        "original_ref": memory_refs.ref_from_markdown(page),
        "artifact_path": artifact_path,
        "artifact_sha256": digest,
        "revision": uuid.uuid4().hex,
    }
    return page.replace("---\n", "---\n" + yaml.safe_dump({FIELD: block}, sort_keys=False), 1)


def _binding_candidates(path: str, *, artifact_copy: reserved_paths.GenericFileCopy | None = None) -> list[str]:
    """The companion locations fixed by the RAW protection format."""
    candidates = [path] if path.endswith(".md") and artifact_copy is None else []
    candidates.append(path + ".md")
    if path.endswith(".md"):
        candidates.append(path[:-3] + "-notes.md")
    return candidates


def binding(root: Path, path: str, *, artifact_copy: reserved_paths.GenericFileCopy | None = None,
            page_snapshot: bytes | None = None) -> tuple[dict, str, str] | None:
    """Resolve only the named pair; an orphan never acquires a release."""
    candidates = (path,) if page_snapshot is not None else _binding_candidates(path, artifact_copy=artifact_copy)
    for candidate in candidates:
        try:
            raw = (reserved_paths.read_generic_bytes(root, candidate, retries=reserved_paths.FLOOR_READ_RETRIES).data
                   if page_snapshot is None else page_snapshot)
            fm, _, _ = vault.parse_frontmatter(raw.decode("utf-8"), strict=True)
            block = fm.get(FIELD)
            if not isinstance(block, dict) or set(block) != {
                "version", "original_ref", "artifact_path", "artifact_sha256", "revision"
            }:
                continue
            original = block[ARTIFACT_PATH_KEY]
            if (type(block["version"]) is not int or block["version"] != 1
                    or not isinstance(original, str) or not marked(original)
                    or path not in {original, candidate}
                    or context_refs.stored(memory_refs.ref_from_markdown(raw.decode("utf-8")))
                    != context_refs.stored(block["original_ref"])
                    or memory_refs.parse_memory_ref(block["original_ref"]) is None
                    or not isinstance(block["artifact_sha256"], str)
                    or not _DIGEST.fullmatch(block["artifact_sha256"])
                    or not isinstance(block["revision"], str)
                    or not re.fullmatch(r"[0-9a-f]{32}", block["revision"])):
                continue
            # The companion must be beside the bytes, not a foreign identity.
            if candidate not in {original + ".md", original.removesuffix(".md") + "-notes.md"}:
                continue
            return block, candidate, hashlib.sha256(raw).hexdigest()
        except (OSError, ValueError, TypeError, vault.FrontmatterError,
                reserved_paths.ReservedPathLeafError):
            continue
    return None


def release_matches_binding(grant: ReleaseGrant, found: tuple[dict, str, str]) -> bool:
    """Whether the approved location, identity, revision and companion bytes match."""
    block, companion, companion_hash = found
    spec = grant.raw_protection
    return bool(spec is not None
                and context_refs.stored(grant.ref) == context_refs.stored(block["original_ref"])
                and grant.path == companion and grant.content_hash == companion_hash
                and spec["artifact_sha256"] == block["artifact_sha256"] and spec["revision"] == block["revision"])


def _authority(
    root: Path, who: RequestPrincipal, *, report_unreadable: bool = False,
) -> tuple[bool, str | None]:
    """Verify issuer and live session once, retaining its trusted release purpose."""
    if not who.resolved or not who.issuer_family:
        return False, None
    trusted_purpose = None
    context = who.verified_authorization_session
    if who.authorization_session_id is not None and context is None:
        return False, None
    if context is not None:
        checkpoint = request_budget.current_checkpoint()
        connection = None
        try:
            if context.issuer_family != who.issuer_family:
                return False, None
            connection = store.open_authorization_session_read_connection(root)
            now = int(time.time())
            custody = authorization_custody.load_authorization_custody(
                root, now=now, require_readable_membership=report_unreadable,
            )
            authorization_session_lifecycle.status_verified_session(
                connection, custody=custody, context=context, now=now,
            )
            trusted_purpose = authorization_session_authority.active_session_purpose(
                connection, context=context, audience=who.audience_id, now=now,
            )
        except (OSError, sqlite3.Error,
                authorization_custody.AuthorizationCustodyUnreadable,
                authorization_session_lifecycle.AuthorizationSessionUnreadable):
            if report_unreadable:
                raise AuthorityUnreadable("authorization session could not be checked") from None
            if checkpoint is not None:
                # An unproved live recheck of a verified credential cannot admit a preview
                # or send it down the restricted path. Transport verifies it again on retry.
                raise request_budget.ReadBudgetExhausted() from None
            return False, None
        except (store.UnsupportedGovernanceSchema,
                authorization_custody.AuthorizationCustodyUnavailable,
                authorization_session_lifecycle.AuthorizationSessionUnavailable):
            if checkpoint is not None:
                raise request_budget.ReadBudgetExhausted() from None
            return False, None
        finally:
            if connection is not None:
                connection.close()
        if checkpoint is not None:
            checkpoint()
    return True, trusted_purpose


def import_record(path: str) -> bool:
    """Whether `path` is a record that an import keeps for itself: its run, the index of the run of each stage, the
    report page of a run, or the series file at the root of a stage.

    It holds the names, the hashes and the captions of every staged file, or counts them, whoever may see that file. A
    caller reads the import through its replies, which show each caller their own view.
    """
    folded = path.casefold()
    if "_adoption/runs" in folded or "_adoption/stage-runs" in folded:
        below = managed_split(path, key=str.casefold)
        return below is not None and f"{below.casefold()}/".startswith(("_adoption/runs/", "_adoption/stage-runs/"))
    if "_adoption/" in folded and "-adoption-run-" in folded:
        below = managed_split(path, key=str.casefold)
        return below is not None and below.casefold().startswith("_adoption/")
    return folded.endswith("/.exomem-series.json") and folded.startswith("_imports/")


def pack_state(path: str) -> bool:
    """Whether `path` is a file, or the folder of files, that a domain pack operation keeps (`record.is_pack_state_path`)."""
    if "_packs" not in path.casefold():
        return False
    from ..domain_packs import record  # imports modules that import this one

    return record.is_pack_state_path(f"{path}/")


def owner_only(path: str) -> bool:
    """Whether only a caller from whom nothing is withheld may know of `path`, whatever the rules say of it."""
    return layout.at_former_place(path) or import_record(path) or pack_state(path)


def floored(path: str) -> bool:
    """Whether `permits` has to ask who reads the item at `path`; for any other path it admits everybody."""
    return marked(path) or owner_only(path)


def permits(
    root: Path, path: str, who: RequestPrincipal, *,
    snapshot: bytes | None = None, derived: bool = False,
    artifact_copy: reserved_paths.GenericFileCopy | None = None,
    resolve_bytes: bool = True,
) -> bool | None:
    """Meet with ordinary policy; never let a caller-declared purpose widen RAW.

    No-byte admission can defer an original release until it establishes its authority
    and binding. Derived pixels require current owner authority and need no bytes.
    An item at a former place, the record of an import and the files of a pack operation (`owner_only`) are for the
    unrestricted owner alone: this floor also decides for a guest of a vault without a policy, whom no scope describes.
    """
    if not floored(path):
        return True
    state_paths.note_live_read()  # the live session, the page's binding and the original are read where they lie
    if owner_only(path):
        from . import egress  # imports this module, so it loads on use

        if not egress.unrestricted_content_access(root, who):
            return False
        if not marked(path):
            return True
    owner = is_owner(who)
    # RAW release never approves extracted pixels for another audience.
    if derived and not owner:
        return False
    batch = _REFERENCE_AUTHORITY.get()
    valid, trusted_purpose = (
        batch.read() if batch is not None and batch.root == root and batch.who == who else _authority(root, who)
    )
    if not valid:
        return False if resolve_bytes or derived else None
    if owner:
        return True
    from . import policy

    current = policy.load(root)
    if current.blocked or current.conflicted:
        return False if resolve_bytes else None
    grants = [grant for grant in current.release_grants
              if grant.raw_protection is not None and grant.to_audience == who.audience_id
              and grant.raw_protection["surface"] == who.surface
              and grant.raw_protection["issuer_family"] == who.issuer_family
              and grant.raw_protection["purpose"] == trusted_purpose]
    if not grants:
        return False
    if not resolve_bytes:
        candidates = _binding_candidates(path, artifact_copy=artifact_copy)
        return None if any(grant.path in candidates for grant in grants) else False
    found = binding(root, path, artifact_copy=artifact_copy)
    if found is None:
        return False
    block, companion, companion_hash = found
    for grant in grants:
        if not release_matches_binding(grant, found):
            continue
        try:
            if artifact_copy is not None:
                if (artifact_copy.vault_root != root or artifact_copy.relative_path != block["artifact_path"]
                        or artifact_copy.sha256 != block["artifact_sha256"]):
                    return False
            else:
                from .. import media_store

                original = media_store.read_original_bytes(root, block["artifact_path"]).data
                if hashlib.sha256(original).hexdigest() != block["artifact_sha256"]:
                    return False
            if snapshot is not None:
                expected = block["artifact_sha256"] if path == block["artifact_path"] else companion_hash
                if hashlib.sha256(snapshot).hexdigest() != expected:
                    return False
        except (OSError, reserved_paths.ReservedPathLeafError):
            return False
        return True
    return False

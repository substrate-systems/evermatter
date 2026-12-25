"""Keep a saved image's parent citation separate from private proof of how it was rendered."""

from __future__ import annotations

import hashlib
import json
import threading
import time
from collections.abc import Mapping
from pathlib import Path, PurePosixPath

from . import request_budget

# A process remembers digests only. Eviction costs a verdict, never an upload or its provenance.
_MAX_RENDERS = 4096
_RENDERS: dict[bytes, tuple[str, str]] = {}
_LOCK = threading.Lock()
# Each is a ceiling for a store that does not answer: a read that ends returns at once. The page gets no parent link
# when one runs out, so both must cover the first read of a process on a busy machine, not only a warm one.
_READ_SECONDS = 2.0
_RECHECK_SECONDS = 1.0
_READERS = threading.BoundedSemaphore(2)


def validate(arguments: Mapping) -> dict | None:
    """Check a save's recipe before fetching a file, also on the direct writer path."""
    from . import source_capture, upload_tokens

    claim = arguments.get("derivative")
    if claim is None:
        return None
    files = arguments.get("files")
    # These save_source fields select incompatible input and receipt protocols.
    excludes = ("adoption", "upload", "passages", "correction", "source_identity", "capture_reservation", "import_identity")
    if (not files or len(files) != 1 or arguments.get("content") or arguments.get("fetch_link")
            or any(arguments.get(name) is not None for name in excludes)):
        raise ValueError("INVALID_DERIVATIVE: send the view's derivative with exactly one file in a new Source")
    error = "INVALID_DERIVATIVE: copy derivative from the region or tile that the image view returned"
    if not isinstance(claim, dict):
        raise ValueError(error)
    path = claim.get("path")
    if (not isinstance(path, str) or not path or path != path.strip() or len(path) > 1024
            or path.startswith("/") or "\\" in path or "\x00" in path or path.splitlines() != [path]
            or path != PurePosixPath(path).as_posix() or ".." in PurePosixPath(path).parts):
        raise ValueError(error)
    try:
        digest = source_capture.validate_sha256(claim.get("original_sha256"))
        path.encode()
    except ValueError:
        raise ValueError(error) from None
    recipe = {k: v for k, v in claim.items() if k not in ("path", "original_sha256")}
    checked = upload_tokens.image_recipe(recipe)
    if checked is None:
        raise ValueError(error)
    return {"path": path, "original_sha256": digest, **checked}


def _key(root: Path, claim: dict) -> bytes:
    from .artifact_recovery import deployment

    return hashlib.sha256(json.dumps([deployment(root), claim], sort_keys=True).encode()).digest()


def rendered(root: Path, path: str, original_sha256: str, recipe: dict, part, decoder: str, *,
             digest: str | None = None) -> dict:
    """Return a ready-to-save claim, remembering only the exact PNGs the server actually rendered."""
    claim = {"path": path, "original_sha256": original_sha256, **recipe}
    if part.format == "png" and part.scale == 1 and not part.lossy:
        key = _key(root, claim)
        proof = digest or hashlib.sha256(part.data).hexdigest(), decoder
        with _LOCK:
            _RENDERS[key] = proof
            if len(_RENDERS) > _MAX_RENDERS:
                del _RENDERS[next(iter(_RENDERS))]
    return claim


class ParentChanged(Exception):
    """The Source batch must roll back its provisional citation before keeping the same upload."""


def declared(claim: dict) -> dict:
    return {name: value for name, value in claim.items() if name != "decoder"} | {"verdict": "declared"}


class LineageCheck:
    """One sender, a read of the parent at preparation, and the rechecks around publication, which share one ceiling."""

    def __init__(self, root: Path, claim: dict):
        from . import artifact_recovery

        self.root = root
        self.claim = claim
        self.recheck_left = _RECHECK_SECONDS
        self.who = artifact_recovery.delegated_principal()
        self.parent = None

    def plan(self, digest: str) -> tuple[str | None, dict]:
        self.parent = self._bounded_read(self._read_parent, _READ_SECONDS)
        if self.parent is None:
            return None, declared(self.claim)
        key = _key(self.root, self.claim)
        with _LOCK:
            proof = _RENDERS.get(key)
        if proof is None or proof[0] != digest:
            return self.parent[0], declared(self.claim)
        return self.parent[0], {**self.claim, "verdict": "verified", "decoder": proof[1]}

    def require_current(self) -> None:
        if self.parent is None:
            return
        started = time.monotonic()
        current = self._bounded_read(self._parent_is_current, self.recheck_left)
        self.recheck_left -= time.monotonic() - started
        if not current:
            raise ParentChanged

    def _bounded_read(self, operation, seconds: float):
        from . import artifact_recovery, cloud_origin, reserved_paths, vault
        from .collection_store.connection import CollectionStoreError

        call = request_budget.current()
        if call is not None:
            seconds = min(seconds, call.remaining() - request_budget.DELIVERY_RESERVE_SECONDS)
        if not self.who.resolved or seconds <= 0:
            return None
        request_origin = cloud_origin.current()
        origin = cloud_origin.RequestOrigin(request_origin.origin, None) if request_origin is not None else None
        try:
            with request_budget.bound_to(seconds) as budget:
                def read():
                    # The read needs the verified login and actual deadline, without the caller's writer authority.
                    token = request_budget.set_current(budget)
                    try:
                        with cloud_origin.bound(origin):
                            return operation()
                    finally:
                        request_budget.reset_current(token)

                # The worker may finish late, but it never writes a citation or verdict.
                return request_budget.bounded_blocking_call(
                    read, remaining=budget.remaining, slots=_READERS, wait_for_slot=False,
                    thread_name="image-lineage",
                )
        except (artifact_recovery.RecoveryUnavailable, reserved_paths.ReservedPathLeafError, vault.FrontmatterError,
                vault.VaultPathError, CollectionStoreError, request_budget.ReadBudgetExhausted,
                TimeoutError, OSError, UnicodeError):
            return None

    def _read_parent(self) -> tuple | None:
        from . import artifact_recovery, duplicates, originals, transcript_links
        from .governance.principal import request_scope
        from .vault_store import read as store_read

        path = self.claim["path"]
        store_read.leave_request_scope()
        with request_scope(self.who):
            if not self._session_active():
                return None
            revisions = []
            with store_read.request_snapshot(self.root, holder="image_lineage"), artifact_recovery.stage(
                self.root, path, self.who, expected_sha256=self.claim["original_sha256"],
                materialize=False, strict_exit=True, bound_revision=revisions,
            ) as (held, descriptor):
                parent = originals.bound_companion(self.root, path)
                if held.relative_path != path or parent is None or duplicates.withheld(self.root, parent[0]):
                    return None
                page = parent[0]
                target = page.removesuffix(".md")
                # A wiki link with a fragment, alias or a second link would name a different parent.
                if (page != target + ".md" or not target or target.strip() != target or target.endswith(".md")
                        or any(char in target for char in "[]|#\n\r")):
                    return None
                return transcript_links.link_to(page), held, descriptor, revisions[0]

    def _session_active(self) -> bool:
        import asyncio

        from . import auth_sessions

        return self.who.origin_session is None or asyncio.run(auth_sessions.origin_session_active(self.who))

    def _parent_is_current(self) -> bool:
        from . import artifact_recovery

        _, held, descriptor, revision = self.parent
        # The login comes last, so a login that ends during the slower binding read is still seen.
        return (
            artifact_recovery.require_retained_binding(self.root, held, self.who, descriptor) == revision
            and self._session_active()
        )

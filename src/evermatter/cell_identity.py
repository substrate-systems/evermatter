"""Content-free discovery for the composed Cloud cell and its service contract."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from pathlib import Path

from starlette.requests import Request
from starlette.responses import JSONResponse

from . import __version__, capabilities

DISCOVERY_PATH = "/.well-known/exomem-cell"
# Earlier cell images serve only the exomem spelling, so both stay routed.
DISCOVERY_PATH_ALIAS = "/.well-known/evermatter-cell"
# Concurrent discovery reads take one store lock in turn, each in milliseconds. This wait
# lets them queue; a store a capture holds longer reports an unknown recall space.
RECALL_SPACE_WAIT_SECONDS = 0.5
# The package's byte copy of infra/contracts/upgrade-barriers-v1.json; tests/test_upgrade_barriers.py keeps it equal.
UPGRADE_BARRIERS = Path(__file__).parent / "_contracts" / "upgrade-barriers-v1.json"
# The barrier schema fixes this version pattern; cellctl parses it the same way, but the cell does not install cellctl.
_RELEASE_RE = re.compile(r"(\d+)\.(\d+)\.(\d+)")


def software_identity(package_root: Path | None = None) -> dict:
    """Fingerprint package files once at composition, without an install registry."""
    root = package_root or Path(__file__).parent
    digest = hashlib.sha256()
    files = 0
    try:
        for path in sorted(root.rglob("*")):
            relative = path.relative_to(root)
            # Python's interpreter cache and bytecode formats do not identify package source.
            if "__pycache__" in relative.parts or path.suffix in (".pyc", ".pyo") or not path.is_file():
                continue
            digest.update(relative.as_posix().encode("utf-8") + b"\0")
            digest.update(hashlib.sha256(path.read_bytes()).digest())
            files += 1
        if not files:
            raise FileNotFoundError("package files are unavailable")
    except (OSError, UnicodeError):
        return {"state": "unknown", "version": __version__, "sha256": None,
                "scope": "package-files-at-server-composition"}
    return {"state": "observed", "version": __version__, "sha256": digest.hexdigest(),
            "scope": "package-files-at-server-composition"}


def service_contract(surface: capabilities.ActiveSurfaceDescriptor) -> dict:
    """Read service features from their command declarations, never a second allowlist."""
    from . import capture_inventory, guarded_notes, passage_evidence, source_capture
    from .governance import read_view

    features = sorted({feature for command in surface.contributing_commands
                       for feature in command.mcp_meta.get(capabilities.SERVICE_CAPABILITIES_META_KEY, ())})
    limits = {}
    # These are the service protocol's feature names, not a content vocabulary.
    if "declared_passages" in features:
        limits.update(passages_per_capture=source_capture.MAX_PASSAGES,
                      passage_key_utf8_bytes=source_capture.MAX_PASSAGE_KEY_BYTES)
    if "passage_results" in features:
        limits["passage_results"] = passage_evidence.MAX_RESULTS
    if "captured_source_inventory" in features:
        limits["captured_source_inventory_page"] = capture_inventory.MAX_PAGE_SIZE
    if guarded_notes.FEATURE in features:
        limits.update(guarded_note_text_bytes=guarded_notes.MAX_TEXT_BYTES,
                      guarded_note_history_page=guarded_notes.MAX_HISTORY_PAGE)
    contract = {"operations": features, "limits": limits, "surface_sha256": surface.fingerprint}
    if surface.for_openai is not None:
        contract["openai_surface_sha256"] = surface.for_openai.fingerprint
    if read_view.FEATURE in features:
        contract["read_views"] = list(read_view.SERVED)
    return contract


def register_identity_route(mcp, *, cell_id: str, vault_root: Path,
                            surface: capabilities.ActiveSurfaceDescriptor) -> None:
    """Register the credential-free route only from Cloud composition."""
    software = software_identity()
    barrier = upgrade_barrier_state()

    @mcp.custom_route(DISCOVERY_PATH, methods=["GET"])
    @mcp.custom_route(DISCOVERY_PATH_ALIAS, methods=["GET"])
    async def identity(request: Request) -> JSONResponse:  # noqa: ARG001
        space = await asyncio.to_thread(recall_space_state, vault_root)
        return JSONResponse({"protocol_version": 1, "cell_id": cell_id, "software": software,
                             **service_contract(surface), "upgrade_barrier": barrier,
                             "recall_space": space},
                            headers={"Cache-Control": "no-store"})


def upgrade_barrier_state(path: Path | None = None, version: str = __version__) -> dict:
    """The barrier entries at or below the running release, read once at composition.

    A missing or invalid copy, or a version that does not parse, is unknown: never no barrier.
    """
    unknown = {"state": "unknown", "entries": None}
    running = _release(version)
    if running is None:
        return unknown
    try:
        barriers = json.loads((path or UPGRADE_BARRIERS).read_text(encoding="utf-8"))["barriers"]
        entries = [{"id": entry["id"], "version": entry["version"], "scope": entry["scope"],
                    "kind": entry["kind"]} for entry in barriers]
    except (OSError, UnicodeError, ValueError, KeyError, TypeError):
        return unknown
    releases = [_release(entry["version"]) for entry in entries]
    if None in releases or not all(isinstance(value, str) for entry in entries for value in entry.values()):
        return unknown
    return {"state": "observed",
            "entries": [entry for entry, release in zip(entries, releases, strict=True) if release <= running]}


def _release(version: object) -> tuple[int, int, int] | None:
    match = _RELEASE_RE.fullmatch(version) if isinstance(version, str) else None
    return (int(match[1]), int(match[2]), int(match[3])) if match else None


def recall_space_state(vault_root: Path) -> dict:
    """The published recall space; a store that stays busy is unknown, never unpublished."""
    from .embedding_index import RecallSpaceUnread, read_published_identity

    # These states belong to this discovery response schema.
    try:
        space = read_published_identity(vault_root, wait_seconds=RECALL_SPACE_WAIT_SECONDS)
    except RecallSpaceUnread:
        return {"state": "unknown", "id": None}
    if space is None:
        return {"state": "unavailable", "id": None}
    return {"state": "observed", "id": space.identity_digest}

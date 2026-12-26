"""Where a pack comes from (design D12): a zip kept in the vault, or on the CLI a local folder or zip.

A remote caller never makes the service read a host path, and a held upload is no source because it is redeemable
once and a pack must outlive preview, install and resume. A pack kept in the vault is a zip, which is no ``SKILL.md``
page and so exposes no skill; a pack folder inside managed knowledge would expose its skill live, so it is refused.
"""

from __future__ import annotations

import io
import zipfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .. import vault
from . import format as pack_format
from . import record as record_mod
from .errors import PackError

ZIP_KEY = "zip"
PATH_KEY = "path"
#: The two kinds of caller a source rule tells apart: a remote surface (MCP, REST) and the owner's own shell.
REMOTE, LOCAL = "remote", "local"
_FIXED_TIME = (1980, 1, 1, 0, 0, 0)


@dataclass(frozen=True, slots=True)
class OpenedSource:
    pack: pack_format.Pack
    #: The bytes that install keeps as the source zip: a zip's own bytes, or a zip built from a folder.
    zip_bytes: bytes


def open_source(root: Path, source: object, *, surface: str) -> OpenedSource:
    """Read the pack that ``source`` names. ``source`` is ``{zip: <vault path>}``, or on ``LOCAL`` also ``{path: <path>}``."""
    if not isinstance(source, Mapping) or len(source) != 1 or next(iter(source)) not in (ZIP_KEY, PATH_KEY):
        raise PackError("PACK_SOURCE_INVALID", "the source must be one of {zip: <path of a zip in the vault>} or, in the CLI, {path: <local path>}.",
                        "Store the pack zip in the vault with the upload flow, then pass {zip: <its vault path>}.")
    kind, value = next(iter(source.items()))
    if not isinstance(value, str) or not value.strip():
        raise PackError("PACK_SOURCE_INVALID", f"the source {kind!r} must be a path.", f"Pass the path as text, such as {{{kind}: Evidence/packs/reading-list.zip}}.")
    if kind == PATH_KEY:
        if surface != LOCAL:
            raise _host_path_refused()
        return _local(Path(root), Path(value).expanduser())
    return _vault_zip(Path(root), value)


def zip_bytes(files: Mapping[str, bytes]) -> bytes:
    """A zip of ``files`` that is the same bytes for the same files, so a kept source compares by content."""
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for name in sorted(files):
            info = zipfile.ZipInfo(name, date_time=_FIXED_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            archive.writestr(info, files[name])
    return out.getvalue()


def _host_path_refused() -> PackError:
    return PackError("PACK_SOURCE_NOT_ALLOWED", "a remote call cannot name a path on the host.",
                     "Store the pack zip in the vault with the existing upload flow, then pass {zip: <its vault path>}.")


def _vault_zip(root: Path, value: str) -> OpenedSource:
    try:
        if vault.excluded_path(root, value):
            raise vault.VaultPathError("NOT_FOUND", vault.missing_path_reason(value))
        path, relative = vault.resolve_under_vault(root, value, must_exist=True, must_be_file=True)
    except vault.VaultPathError as error:
        raise PackError("PACK_SOURCE_NOT_FOUND", f"{value} is no file in the vault ({error.reason}).",
                        "Store the pack zip in the vault with the existing upload flow, then pass its vault path as {zip: <path>}.") from error
    if path.stat().st_size > pack_format.MAX_ZIP_BYTES:
        raise PackError("PACK_TOO_LARGE", f"{relative} is larger than the pack bounds allow.", f"Remove files from the pack so its content stays within {pack_format.MAX_TOTAL_BYTES // (1024 * 1024)} MiB.")
    data, _guard = vault.read_guarded_bytes(root, path)
    return OpenedSource(pack_format.read_zip(data), data)


def _local(root: Path, path: Path) -> OpenedSource:
    resolved = path.resolve()
    if resolved.is_dir():
        if resolved.is_relative_to(vault.kb_root(root).resolve()):
            raise PackError("PACK_SOURCE_IN_KNOWLEDGE", "the pack folder lies inside the vault's managed knowledge, where its skill would be live.",
                            "Keep the pack as a zip, or move the folder out of the vault, then preview again.")
        pack = pack_format.read_folder(resolved)
        return OpenedSource(pack, zip_bytes(pack.files))
    if not resolved.is_file():
        raise PackError("PACK_SOURCE_NOT_FOUND", f"{path} is neither a folder nor a file.", "Pass the pack's folder or the zip of it.")
    if resolved.stat().st_size > pack_format.MAX_ZIP_BYTES:
        raise PackError("PACK_TOO_LARGE", f"{path.name} is larger than the pack bounds allow.", f"Remove files from the pack so its content stays within {pack_format.MAX_TOTAL_BYTES // (1024 * 1024)} MiB.")
    data = resolved.read_bytes()
    return OpenedSource(pack_format.read_zip(data), data)


def describe(source: Any) -> str:
    """A short label for a result: the path that the source named."""
    return str(next(iter(source.values()))) if isinstance(source, Mapping) and source else "the source"


def read_kept(root: Path, relative: str, digest: str | None) -> pack_format.Pack:
    """Verify the archived source against the plan that put it there."""
    try:
        if digest is None:
            raise ValueError("the record has no confirmed digest for this source")
        raw, _ = vault.read_bounded_guarded_bytes(root, relative, limit=pack_format.MAX_ZIP_BYTES)
        pack = pack_format.read_zip(raw)
        if pack.digest != digest:
            raise ValueError("the source differs from the confirmed plan")
        return pack
    except (OSError, ValueError, PackError, vault.VaultPathError) as error:
        raise PackError("PACK_KEPT_SOURCE_UNAVAILABLE", f"The confirmed source at {relative} is missing, unreadable or changed.",
                        f"Restore {relative} from the original pack and rerun the operation.") from error


def read_kept_version(root: Path, entry: record_mod.PackRecord, version: str) -> pack_format.Pack:
    relative = entry.source if version == entry.version else record_mod.source_rel(entry.id, version)
    return read_kept(root, relative, entry.source_digest(version))

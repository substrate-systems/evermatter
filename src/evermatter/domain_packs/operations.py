"""The pack operations behind one leaf: the grouped command, the CLI and REST all call ``run``.

``run`` owns what the surfaces share: the owner check, the surface a caller reaches the vault from, and the way a
refusal reaches the caller. The operations themselves stay in their own modules.
"""

from __future__ import annotations

from collections.abc import Mapping
from contextlib import AbstractContextManager, nullcontext
from pathlib import Path
from typing import Any

from .. import capabilities, writer_lease
from ..cli_ops import OpError
from ..collection_store import ownership, preview, runtime
from ..governance import egress
from ..governance.principal import effective_principal
from . import disable as disable_mod
from . import export as export_mod
from . import install as install_mod
from . import plan as plan_mod
from . import upgrade as upgrade_mod
from .errors import PackError
from .source import LOCAL, REMOTE

#: The leaf operation every result names. The mutation terminal reads it to lead with the result's own sentence, not "Saved".
OPERATION = "manage_packs"
#: The keys of an export's ``selection``: the pack's own words, and what to export from the vault.
_SELECTION_KEYS = ("version", "title", "description", "collections", "skills", "vocabulary", "capabilities")  # nosemgrep: ep-word-set -- the closed argument names of pack.export, fixed by its tool schema.
_REQUIRED_SELECTION = ("version", "title", "description")  # nosemgrep: ep-word-set -- the closed argument names of pack.export, fixed by its tool schema.
#: The actions that go on from what they kept: a repeat of a confirmed install reads the vault as it is now and finishes
#: only what is left. `upgrade` is absent: a repeat of a finished upgrade is refused as not a higher version.
_CONTINUING_ACTIONS = ("install",)  # nosemgrep: ep-word-set -- the closed action names of manage_packs, fixed by its tool schema.


def continues_when_repeated(command_name: str, arguments: Mapping[str, Any]) -> bool:
    """Whether the same pack call made again goes on from what the first one finished.

    Only a confirmed install without resolutions does: it has a plan id, and each part it landed is read back from the
    vault, not from a stored answer. A repeat that carries resolutions is refused once the install has finished. A caller whose answer was not confirmed is told to make the same call again.
    """
    return command_name == OPERATION and arguments.get("action") in _CONTINUING_ACTIONS and bool(arguments.get("plan_id")) and not arguments.get("resolutions")


#: The surface name that the CLI binds; every other caller, and a call no surface bound, is remote.
_CLI_SURFACE = "cli"


def run(
    vault_root: Path, action: str, *, source: object = None, resolutions: object = None, plan_id: str | None = None,
    cursor: str | None = None, pack: str | None = None, selection: Mapping[str, Any] | None = None, accept: list[str] | None = None, to: str | None = None,
) -> dict[str, Any]:
    """Run one pack operation for the owner, and say what changed or what to change.

    A refusal raised before anything was written reaches the caller as an error that names the fix. One that stops a
    run after parts landed returns a result instead: the record names what landed, a rerun resumes it, and the
    mutation wrapper would otherwise report the stop as an unknown commit.
    """
    with _export_boundary(Path(vault_root), action):
        return _run(Path(vault_root), action, source, resolutions, plan_id, cursor, pack, selection, accept, to)


def _export_boundary(root: Path, action: str) -> AbstractContextManager[object]:
    """The mutation boundary around an export, from the check of the caller to the zip's name. The dispatcher takes it for
    every other action. Only a call through the dispatcher takes it here, as `commands._new_entity_boundary` says."""
    if action != "export" or (request_id := writer_lease.active_mutation_request_id()) is None:
        return nullcontext()
    return writer_lease.active_manager().mutation_guard(root, request_id=request_id, operation=OPERATION)


def _run(
    root: Path, action: str, source: object, resolutions: object, plan_id: str | None, cursor: str | None,
    pack: str | None, selection: Mapping[str, Any] | None, accept: list[str] | None, to: str | None,
) -> dict[str, Any]:
    try:
        _require_owner(root)
        if action == "list":
            from . import pack_list

            return {"operation": OPERATION, **pack_list.page(root, cursor)}
        if action != "preview" and preview.bound_writer(root) is None:
            proof = ownership.current(root)
            if proof.marker is not None:
                runtime.refuse_unserved_create(root, proof.marker)
        return {"operation": OPERATION, **_dispatch(root, action, _surface(), source, resolutions, plan_id, pack, selection, accept, to)}
    except (PackError, OpError) as error:
        if writer_lease.active_mutation_committed():
            return _stopped(action, error)
        raise _refusal(error) from error
    except RecursionError as error:
        # A text that nests deeper than Python recurses: the gate bounds the depth it can see, and this names the fix for the rest.
        raise _refusal(PackError("PACK_SOURCE_INVALID", "a pack text nests too deeply to read.", "Flatten the nested lists and mappings of the pack.")) from error


def _dispatch(
    root: Path, action: str, surface: str, source: object, resolutions: object, plan_id: str | None,
    pack: str | None, selection: Mapping[str, Any] | None, accept: list[str] | None, to: str | None,
) -> dict[str, Any]:
    if action == "preview":
        return plan_mod.preview(root, source, resolutions, surface=surface)
    if action == "install":
        return install_mod.install(root, source, resolutions, plan_id, surface=surface)
    if action == "upgrade":
        return upgrade_mod.upgrade(root, source, resolutions, plan_id, surface=surface)
    if action == "disable":
        return disable_mod.disable(root, _pack_id(pack, action))
    if action == "enable":
        return disable_mod.enable(root, _pack_id(pack, action))
    if action == "export":
        return _export(root, surface, pack, selection, accept, to)
    raise PackError("PACK_ACTION_UNKNOWN", f"{action!r} is not a pack operation.", "Use list, preview, install, upgrade, disable, enable or export.")


def _surface() -> str:
    active = capabilities.current_active_surface()
    return LOCAL if active is not None and active.surface == _CLI_SURFACE else REMOTE


def _require_owner(root: Path) -> None:
    # Pack operations are owner-only: an installed skill changes what every later turn serves.
    if not egress.unrestricted_content_access(root, effective_principal()):
        raise PackError("PACK_OWNER_ONLY", "only the owner can manage domain packs, so nothing ran.",
                        "Ask the owner to run this from their own connection.")


def _pack_id(pack: str | None, action: str) -> str:
    if not isinstance(pack, str) or not pack.strip():
        raise PackError("PACK_ID_REQUIRED", f"pack.{action} needs the id of the installed pack.", f"Pass pack, the id that pack.preview named, to pack.{action}.")
    return pack


def require_selection(pack: object, selection: object) -> None:
    """Refuse a call of pack.export that names no pack, or whose selection lacks a field or has one that is not known."""
    if not isinstance(pack, str) or not pack.strip() or not isinstance(selection, Mapping):
        raise PackError("PACK_EXPORT_SELECTION_INVALID", "pack.export needs pack, the id of the new pack, and selection, what to export.",
                        "Pass pack as text and selection as {version, title, description, collections, skills, vocabulary}; the last three may be left out.")
    unknown = set(selection) - set(_SELECTION_KEYS)
    missing = [key for key in _REQUIRED_SELECTION if not isinstance(selection.get(key), str) or not selection[key].strip()]
    if unknown or missing:
        # An arbitrary field name can look like a vault path to terminal redaction.
        problem = f"selection has no {', '.join(missing)}" if missing else "selection contains an unrecognised field"
        raise PackError("PACK_EXPORT_SELECTION_INVALID", f"{problem}, so nothing was exported.",
                        f"Pass selection with version, title and description, and any of {', '.join(_SELECTION_KEYS[3:])}.")


def _export(root: Path, surface: str, pack: str | None, selection: Mapping[str, Any] | None, accept: list[str] | None, to: str | None) -> dict[str, Any]:
    from .. import cloud_cell

    if cloud_cell.cloud_mode_enabled():
        raise PackError("PACK_EXPORT_SELF_HOSTED_ONLY", "pack export is not available on a Cloud vault, so nothing was exported.",
                        "Run pack.export on a self-hosted vault that holds the parts you want to export.")
    require_selection(pack, selection)
    result = export_mod.export(
        root, pack_id=pack, version=selection["version"], title=selection["title"], description=selection["description"],
        collections=selection.get("collections", ()), skills=selection.get("skills", ()), vocabulary=selection.get("vocabulary"),
        capabilities=selection.get("capabilities", ()), accept=accept or (), to=to, surface=surface,
    )
    if result.get("written") and surface != LOCAL:
        result["outcome"] += f" On a self-hosted vault, fetch it with GET /download?path={result['path']} using the vault's own credential."
    return result


def _refusal(error: PackError | OpError) -> OpError:
    """A refusal before any write, as the error every surface already renders: the reason, then the fix."""
    if isinstance(error, PackError):
        return OpError(error.code, error.reason, error.fix, details=error.details)
    return error


def _stopped(action: str, error: PackError | OpError) -> dict[str, Any]:
    """A run that stopped after parts landed: lead with the cause and the fix, and say a rerun resumes."""
    progress, again = error.details.pop(disable_mod.UNFINISHED, ("", ""))
    # A refusal that only the commit makes cannot be fixed by a rerun, so every stop names the way out.
    way_out = f" If it cannot be fixed, pack.disable drops the unfinished {action}." if action in ("install", "upgrade") else ""
    if isinstance(error, PackError):
        shown = error.as_dict()
        outcome = shown["outcome"] + ("" if way_out in shown["outcome"] else way_out)
        return {"operation": OPERATION, **shown, "outcome": f"{progress} {outcome} {again}".strip(), "stopped": True}
    # A switch has no source, and its own words name the call that ends it.
    fix = error.remediation or ("Fix that." if again else f"Fix that, then run pack.{action} again with the same source.")
    return {"operation": OPERATION, "outcome": f"{progress} pack.{action} stopped: {error.message} {fix}{way_out} {again}".strip(), "stopped": True, "diagnostics": {"code": error.code, **error.details}}

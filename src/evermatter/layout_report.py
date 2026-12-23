"""What `evermatter status` and `evermatter doctor` say about a vault's layout.

`report` reads the layout through `layout.inspect` and turns every outcome into a result that
leads with a short sentence: a resolved layout, a layout that the record and folders cannot yet
decide, or a layout that could not be read at all. It never raises and never refuses. The
refusal that vault resolution and service start raise for a vault-root schema folder without a
record is a finding here, and its remedy names the record to write. A vault-root schema folder
beside the wrapper's, with no record, is reported as a leftover beside a `nested` vault. A
`root` record entry under `unmanaged` that holds a name Evermatter keeps is reported with its fix,
and an unreadable registry leaves that check unknown, never empty. A file in the folder that a relayout
moved the vault out of is reported with what to do about it, because only the unrestricted owner reads it.

The report reads the disk through `layout.inspect` each time and keeps no cache: it must show
what the vault holds now, which `layout.of` (the cached answer that service start uses) may not.
"""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path
from typing import Any

from . import held_operation, kbdir, layout
from .cli_ops import OpError
from .held_fs import vault_name_key

#: The report's `layout` value when the record and folders cannot decide a layout, or when
#: the read failed: both are states to show, never a guess at `nested` or `root`. A closed
#: pair that this report fixes; the other values come from `layout.Layout`.
UNRESOLVED = "unresolved"
UNKNOWN = "unknown"
#: How many files in the former managed folder the report names, each with its repair.
_SAMPLE = 5


def _leftover_remedy(folders: tuple[str, ...], record: layout.LayoutRecord) -> str:
    """What to do about a second schema folder, which depends on whether the record sits where its layout keeps it."""
    holder = record.path.rpartition("/")[0]
    fitting = layout.schema_folder(record.layout)
    if holder != fitting:
        # The record sits in the other layout's folder, so the folder that its own layout keeps is the leftover.
        return (
            f"The record in {holder}/ says {record.layout.value}, and a {record.layout.value} vault keeps "
            f"its schema folder at {fitting}/. Move {record.path} to {fitting}/{layout.RECORD_NAME}. "
            f"Then check that {holder}/ holds nothing that {fitting}/ lacks, and remove {holder}/. "
            "A relayout in progress leaves both until it finishes."
        )
    where = ", ".join(f"{folder}/" for folder in folders)
    return (
        f"The record in {holder}/ decides the layout, so {where} changes nothing. A relayout "
        "in progress leaves it until it finishes. Afterwards, check that it holds nothing "
        f"that {holder}/ lacks, then remove it."
    )


def _stray_remedy(folders: tuple[str, ...]) -> str:
    """What to do about a schema folder at the vault root beside a `nested` vault that has no record."""
    stray = ", ".join(f"{folder}/" for folder in folders)
    wrapper = layout.schema_folder(layout.Layout.NESTED)
    record = f"{layout.schema_folder(layout.Layout.ROOT)}/{layout.RECORD_NAME}"
    return (
        f"This vault reads as nested: its schema sits in {wrapper}/ and no record says otherwise. "
        f"If {stray} is a stray folder, check that it holds nothing that {wrapper}/ lacks, then remove it. "
        f"If the vault root is the managed root, write {record} with `layout: root` instead: "
        "a record that names the wrong layout hides every page."
    )


def settled(found: dict[str, Any]) -> bool:
    """Whether a `report` result shows a layout that nothing leaves in doubt.

    It is resolved, with no second schema folder, no `unmanaged` entry that holds a product name, no
    file in the former managed folder and no other name for that folder, and those last checks ran.
    """
    former = found["former_folder"]
    return (
        found["layout"] not in (UNRESOLVED, UNKNOWN)
        and not found["leftover_schema_folders"]
        and found["owned_unmanaged"] == []
        and (former is None or (former["files"] == 0 and former["moved_from"] is None))
    )


def unknown_remedy(error: Exception, reason: str, *, retry: str = "Repeat the check") -> str:
    """What to do about a layout read that failed: name the store only when the store failed.

    ``retry`` names the step to repeat; a command that refused its vault for this failure names itself.
    """
    from .collection_store import connection

    # What a failed store read raises: the collection store's own errors, the database's and the filesystem's.
    store_failures = (
        connection.CollectionStoreError,
        connection.CollectionStoreUnavailable,
        sqlite3.Error,
        OSError,
    )
    if isinstance(error, store_failures):
        return f"{retry} once the vault's store answers ({reason})."
    return f"{retry}. If {reason} comes back, report it: the layout code does not handle it."


def _unknown(outcome: str, remedy: str | None, diagnostics: dict[str, Any]) -> dict[str, Any]:
    """The result for a layout that could not be read: shown as unknown, never as `nested` or `root`."""
    return {
        "outcome": outcome,
        "layout": UNKNOWN,
        "record": None,
        "leftover_schema_folders": [],
        "owned_unmanaged": [],
        "former_folder": None,
        "remedy": remedy,
        "diagnostics": diagnostics,
    }


def report(vault_root: Path) -> dict[str, Any]:
    """The layout of the vault at `vault_root` as a JSON-ready result, outcome first.

    Keys: `outcome` (a sentence to repeat as it is), `layout` (`nested`, `root`, `unresolved`
    or `unknown`), `record` (its `path`, `layout` and `unmanaged`, or None when the vault has
    none), `leftover_schema_folders` (a second schema folder beside a record), `owned_unmanaged`
    (record entries that hold a name the product writes into; None when that was not checked), `former_folder`
    (`_former_folder`), `remedy` (what
    to change, or None when nothing needs a person) and `diagnostics` (the error's code, with
    its message when the layout is unresolved, else None).
    """
    try:
        resolved = layout.inspect(vault_root)
    except layout.LayoutError as error:
        return {
            "outcome": f"The layout of this vault is not resolved. {error.message}",
            "layout": UNRESOLVED,
            "record": None,
            "leftover_schema_folders": [],
            "owned_unmanaged": [],
            "former_folder": None,
            "remedy": error.remediation,
            "diagnostics": {"code": error.code, "message": error.message},
        }
    except Exception as error:  # noqa: BLE001 - a failure that the layout code does not classify is unknown, never a guess
        reason = getattr(error, "code", None) or type(error).__name__
        return _unknown(
            f"The layout of this vault could not be read ({reason}).",
            unknown_remedy(error, str(reason)),
            {"code": str(reason)},
        )
    record = resolved.record
    leftover = resolved.leftover_schema_folders
    outcome = (
        f"This vault uses the {resolved.layout.value} layout. It has no layout record, "
        "which is how a vault reads until a record is written."
        if record is None
        else f"This vault uses the {resolved.layout.value} layout, as its record at {record.path} says."
    )
    remedy = None
    if leftover:
        outcome += f" A second schema folder remains at {', '.join(f'{folder}/' for folder in leftover)}."
        remedy = _leftover_remedy(leftover, record) if record is not None else _stray_remedy(leftover)
    owned, unchecked = _owned_unmanaged(vault_root, record)
    diagnostics = None
    if unchecked is not None:
        diagnostics = _diagnostics(unchecked)
        outcome += (
            f" Whether an `unmanaged` entry holds a name Evermatter keeps was not checked: its registries could not "
            f"be read ({diagnostics['code']})."
        )
        unread_remedy = _unread_remedy(vault_root, unchecked)
        remedy = unread_remedy if remedy is None else f"{remedy} {unread_remedy}"
    if owned:
        # Resolution accepts such a record (a later release can add the name), so the report is where it shows:
        # the trash and the collection writers would write into the entry or refuse their own feature there.
        names = ", ".join(repr(entry) for entry in owned)
        if len(owned) == 1:
            outcome += f" The record lists {names} under `unmanaged`, and Evermatter keeps its own files under that name."
            owned_remedy = f"Move your own files out of {names}, then remove it from `unmanaged` in {record.path}"
        else:
            outcome += (
                f" The record lists {names} under `unmanaged`, and Evermatter keeps its own files under each of those names."
            )
            owned_remedy = (
                f"For each of {names}: move your own files out of it, then remove it from `unmanaged` in {record.path}"
            )
        owned_remedy += ", so that Evermatter manages it."
        remedy = owned_remedy if remedy is None else f"{remedy} {owned_remedy}"
    former, unread = _former_folder(vault_root, resolved)
    if former is not None:
        sentence, former_remedy = _former_outcome(former)
        outcome += sentence
        if unread is not None:
            diagnostics = diagnostics or _diagnostics(unread)
            former_remedy = (
                f"Make {unread.filename} readable for this user. Then run status again."
                if isinstance(unread, OSError) and unread.filename else _unread_remedy(vault_root, unread)
            )
        if former_remedy:
            remedy = former_remedy if remedy is None else f"{remedy} {former_remedy}"
    return {
        "outcome": outcome,
        "layout": resolved.layout.value,
        "record": (
            None
            if record is None
            else {"path": record.path, "layout": record.layout.value, "unmanaged": list(record.unmanaged)}
        ),
        "leftover_schema_folders": list(leftover),
        "owned_unmanaged": owned,
        "former_folder": former,
        "remedy": remedy,
        "diagnostics": diagnostics,
    }


def _diagnostics(error: Exception) -> dict[str, str]:
    return {"code": str(getattr(error, "code", None) or type(error).__name__), "message": str(error)}


def _unread_remedy(vault_root: Path, error: Exception) -> str:
    """What to do about a check that did not run.

    A failure that names its own fix keeps it, so a busy store says retry; any other failed read names the registry files.
    """
    named = error if isinstance(error, OpError) else layout.registry_read_error(vault_root)
    return f"{named.remediation} Then run status again."


def _former_folder(
    vault_root: Path, resolved: layout.Resolved,
) -> tuple[dict[str, Any] | None, Exception | None]:
    """The folder that a relayout moved this vault out of, or None when none did, and the error when it was not read.

    `files` counts the pages and binaries that lie there now (None when that is unknown), and `sample` names some with
    their repair. Only a caller from whom nothing is withheld reads them (`layout.at_former_place`). `withheld` is False
    when that rule is off: the product uses the folder's name at the root (`layout.former_folder`), or the vault moved
    out of the folder `moved_from` and `EVERMATTER_KB_DIRNAME` names another one now. The count is 0 there.
    """
    if resolved.layout is not layout.Layout.ROOT or not layout.was_moved(vault_root):
        return None, None
    name = kbdir.managed_root_key(layout=layout.Layout.NESTED)
    found: dict[str, Any] = {"name": name, "withheld": True, "files": None, "sample": [], "moved_from": None}
    try:
        record = _relayout_record(vault_root)
        moved_from = _other_wrapper(record, name)
        if moved_from is not None or vault_name_key(name) in layout.product_names(vault_root):
            return {**found, "withheld": False, "files": 0, "moved_from": moved_from}, None
        files = _files_below(vault_root, name)
        sample = _repairs(vault_root, files[:_SAMPLE], record) if files else []
    except Exception as error:  # noqa: BLE001 - status and doctor report a failed read; they never raise on it
        return found, error
    return {**found, "files": len(files), "sample": sample}, None


def _relayout_record(vault_root: Path) -> bytes:
    from . import reserved_paths
    from .vault_store import read

    record = f"{layout.schema_folder(layout.Layout.ROOT)}/{reserved_paths.RELAYOUT_RECORD_NAME}"
    text = read.owned_bytes(vault_root, record)
    return (vault_root / record).read_bytes() if text is None else text


def _other_wrapper(record: bytes, name: str) -> str | None:
    """The folder of the recorded old paths, when none of them lies in the managed folder `name`."""
    from . import relayout_record

    if f"old_path: {name}/".encode() in record:
        return None  # the ordinary case, without a parse of a record that holds a row for each page
    old_paths = tuple(relayout_record.new_places(record))
    if not old_paths or any(kbdir.managed_split(old, layout=layout.Layout.NESTED) is not None for old in old_paths):
        return None
    return old_paths[-1].partition("/")[0]


def _files_below(vault_root: Path, name: str) -> list[str]:
    """Each page and binary in the top-level folder `name`, whose spelling can differ in case or Unicode form."""
    from .vault_store import ownership

    def unread(error: OSError) -> None:
        raise error

    with os.scandir(vault_root) as entries:
        tops = [entry.path for entry in entries
                if vault_name_key(entry.name) == vault_name_key(name) and entry.is_dir(follow_symlinks=False)]
    files = [
        (Path(folder) / leaf).relative_to(vault_root).as_posix()
        for top in tops for folder, _folders, leaves in os.walk(top, onerror=unread) for leaf in leaves
    ]
    kinds = ownership.classify_many(files, kbdir.Managed(layout.Layout.ROOT))
    return sorted(path for path, kind in kinds.items() if kind is not ownership.Ownership.NONE)


def _repairs(vault_root: Path, files: list[str], record: bytes) -> list[dict[str, str]]:
    """What the owner does about each file: it goes to its new place only when no other file is there and no trace
    says that the file was deleted or moved again after the relayout."""
    from . import relayout_record
    from .governance import lifecycle

    recorded = relayout_record.new_places(record)
    registry = layout.load_registry(vault_root)
    tombstones = lifecycle.tombstoned_paths(vault_root)
    # Damaged markers answer yes for every path, which proves no deletion.
    deleted = "can have been deleted" if lifecycle.FAIL_CLOSED_TOMBSTONE in tombstones else "was deleted"
    found = []
    for path in files:
        old, new = layout.new_place(path, recorded, registry)
        if any(lifecycle.is_tombstoned_in(tombstones, place) for place in (path, old, new)):
            repair = f"{path} {deleted}. If you do not want this copy, move it out of the vault."
        elif os.path.lexists(vault_root / new):
            repair = f"{new} already exists. Keep there what you need of {path}, then move {path} out of the vault."
        elif old in recorded:
            repair = (
                f"The relayout moved {old} to {new}, where it is no longer: it was deleted or moved again. "
                f"If you do not want the copy at {path}, move it out of the vault."
            )
        else:
            repair = f"Move {path} to {new}. If you made its folder yourself, leave the file there."
        found.append({"path": path, "repair": repair})
    return found


def _former_outcome(former: dict[str, Any]) -> tuple[str, str]:
    """The sentence for the former managed folder, and what to do about the files in it; both empty when it holds none."""
    name, files = former["name"], former["files"]
    if (old := former["moved_from"]) is not None:
        return (
            f" A relayout moved this vault out of {old}/, but the managed folder's name is {name} now. A file that comes "
            f"back to {old}/ is therefore not withheld from anyone who may read an ordinary file there."
        ), f"Set EVERMATTER_KB_DIRNAME to {old} again, then restart the service."
    if not former["withheld"]:
        return (
            f" A relayout moved this vault out of {name}/, and Evermatter also uses that folder name at the vault root. A "
            "file that comes back to its old place there looks like one at its new place, so its path decides who reads it."
        ), ""
    if files is None:
        return f" Whether files lie in {name}/, the folder that a relayout moved this vault out of, was not checked.", ""
    if not files:
        return "", ""
    count = "1 file lies" if files == 1 else f"{files} files lie"
    more = " Then run status again for the others." if files > len(former["sample"]) else ""
    keep = (
        " Do not delete such a file with Evermatter, because that can block a later relayout --revert. "
        + held_operation.REMOVE_THE_PAGE_TOO
    )
    return (
        f" {count} in {name}/, the folder that a relayout moved this vault out of. No scope is proven there, so only the "
        "unrestricted owner reads them, also in a folder of that name that you made yourself."
    ), " ".join(item["repair"] for item in former["sample"]) + keep + more


def _owned_unmanaged(
    vault_root: Path, record: layout.LayoutRecord | None
) -> tuple[list[str] | None, Exception | None]:
    """The record's `unmanaged` entries that hold a name the product owns, and the error when that was not checked.

    The product names include the vault's own registries; a report never fails on what it reads, so an
    unreadable registry leaves the answer unknown (None) with its error, never an empty list.
    """
    if record is None or record.layout is not layout.Layout.ROOT or not record.unmanaged:
        return [], None
    try:
        owned = layout.product_names(vault_root)
    except Exception as error:  # noqa: BLE001 - status and doctor report a failed read; they never raise on it
        return None, error
    return [entry for entry in record.unmanaged if vault_name_key(entry) in owned], None

"""The private-identity change log: its records are written, read and trimmed only here.

The log sits beside the identity generation token. Each advance of the token appends a link
``{"from": previous, "to": token}``. Each advancing scope that ends normally appends a done record
``{"done": token, "names": [[owner, name], ...], "families": [owner, ...]}``, or
``{"done": token, "overflow": true}`` when it changed too many names to list. A promotion follows the
links from a carried inventory's stamp to the current token and rereads the names the done records
list. A lost or torn record only costs that promotion its carry, so every failure here degrades to a
walk and never to a wrong inventory.
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Iterable
from pathlib import Path

logger = logging.getLogger(__name__)

#: The log restarts past this size, so a standby stamped before then walks again at promotion.
LIMIT = 1 << 20


def path_for(token_path: Path) -> Path:
    # Tenant state beside the token, like the inventory it carries.
    return Path(token_path).with_suffix(".changes")


def _trim_copy(path: Path) -> Path:
    # One fixed name: a trim cut short before its swap leaves its copy of the records where forget finds it.
    return path.with_name(f".{path.name}.trim")


def _append(token_path: Path, record: dict[str, object], *, restart: bool = False) -> None:
    line = (json.dumps(record, separators=(",", ":"), sort_keys=True) + "\n").encode("utf-8")
    try:
        descriptor = os.open(path_for(token_path), os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            if restart and os.fstat(descriptor).st_size > LIMIT:
                os.ftruncate(descriptor, 0)
            os.write(descriptor, line)
        finally:
            os.close(descriptor)
    except OSError as error:
        logger.warning("reserved identity change log could not record: %s", type(error).__name__)


def append_link(token_path: Path, previous: str | None, token: str) -> None:
    """Link the token an advance replaced to the new one; the caller holds the identity gate.

    A full log restarts first. Only the gate holder restarts it, so no other advance's link is lost.
    """
    _append(token_path, {"from": previous, "to": token}, restart=True)


def append_done(
    token_path: Path, token: str, *, names: Iterable[tuple[str, str]], families: Iterable[str], overflow: bool,
) -> None:
    """Record the private names one advancing scope changed under its token."""
    record: dict[str, object] = {"done": token}
    if overflow:
        record["overflow"] = True
    else:
        record["names"] = sorted([owner, name] for owner, name in names)
        record["families"] = sorted(families)
    _append(token_path, record)


def _read(token_path: Path) -> list[dict[str, object]] | None:
    """Every whole record in the log, or None when it cannot be read."""
    try:
        with path_for(token_path).open("rb") as log:
            data = log.read(2 * LIMIT)
    except FileNotFoundError:
        return []
    except OSError:
        return None
    records = []
    for line in data.splitlines():
        try:
            record = json.loads(line)
        except ValueError:
            continue  # A record torn by a crash proves nothing.
        if isinstance(record, dict):
            records.append(record)
    return records


def _links(records: list[dict[str, object]]) -> dict[object, object]:
    links: dict[object, object] = {}
    for record in records:
        if "to" in record and "done" not in record:
            source = record.get("from")
            # A source token seen twice, as after a lost token file, makes the chain ambiguous.
            links[source] = None if source in links else record["to"]
    return links


def changes_since(token_path: Path, stamp: str, current: str) -> tuple[set[tuple[str, str]], set[str]] | None:
    """The names and whole families changed from ``stamp`` to ``current``, or None when the log cannot say.

    The caller holds the gate and every owner domain, so no record is appended while this reads.
    """
    records = _read(token_path)
    if records is None:
        return None
    links = _links(records)
    done = {record["done"]: record for record in records if "done" in record}
    names: set[tuple[str, str]] = set()
    families: set[str] = set()
    step: object = stamp
    try:
        for _ in range(len(links)):
            if step == current:
                break
            following = links.get(step)
            change = done.get(following) if following is not None else None
            if change is None or change.get("overflow"):
                return None
            names.update((str(owner), str(name)) for owner, name in change["names"])
            families.update(str(owner) for owner in change["families"])
            step = following
    except (KeyError, TypeError, ValueError):
        return None  # A record of another shape proves nothing.
    if step != current:
        return None
    return names, families


def trim(token_path: Path, proof: str) -> None:
    """Keep only the records that lead on from ``proof``, the token an installed inventory proves.

    A carry stamped before that token walks at promotion instead, as after a restart, so retired
    private names stay in the log only until the next proof. The caller holds the gate and has
    drained every owner domain, so no record is appended while this rewrites the log.
    """
    records = _read(token_path)
    if not records:
        return
    links = _links(records)
    chain: set[object] = set()
    step: object = proof
    while (following := links.get(step)) is not None and following not in chain and following != proof:
        chain.add(following)
        step = following
    kept = [
        record for record in records
        if ("done" in record and record["done"] in chain)
        or ("done" not in record and "to" in record and record["to"] in chain)
    ]
    if len(kept) == len(records):
        return
    path = path_for(token_path)
    temporary = _trim_copy(path)
    data = b"".join(
        (json.dumps(record, separators=(",", ":"), sort_keys=True) + "\n").encode("utf-8") for record in kept
    )
    try:
        # The gate admits one trim or forget at a time, so a copy here is one that a trim left.
        temporary.unlink(missing_ok=True)
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            os.write(descriptor, data)
        finally:
            os.close(descriptor)
        os.replace(temporary, path)
    except OSError as error:
        logger.warning("reserved identity change log could not be trimmed: %s", type(error).__name__)
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass


def forget(token_path: Path) -> bool:
    """Drop every record, so the log names nothing that existed before; False when it cannot.

    It also removes the copy of the records that a trim cut short before its swap left. Every carry
    stamped before then walks at promotion. A record appended meanwhile is lost the same way, which
    costs only a carry.
    """
    path = path_for(token_path)
    try:
        _trim_copy(path).unlink(missing_ok=True)
        with path.open("r+b") as log:
            log.truncate(0)
    except FileNotFoundError:
        return True
    except OSError as error:
        logger.warning("reserved identity change log could not be emptied: %s", type(error).__name__)
        return False
    return True

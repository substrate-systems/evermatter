"""The request that `evermatter cell-remove` reads, built from the cluster, the plan before and the approval.

It holds references, ids and sizes, and no word of the account. `cloud_item_removal.py` writes it, so that no operator
copies an id by hand.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterable

import cloud_removal_cases as cases

#: How `cellctl` names a volume with a key of its own, in `custody_observation`.
OWN_KEY = "per-cell-key"
#: The time between an approval and the run, in which the account holder can still say that it was not them.
WAIT, WAIT_WITH_SECOND_FACTOR = dt.timedelta(days=7), dt.timedelta(hours=24)
#: From the start of a run to the last day of the last older backup copy: two days until every copy is hidden, then the
#: lock, the lifecycle rule and the provider.
LAST_COPY = dt.timedelta(days=2) + cases.LOCK + cases.LIFECYCLE + cases.PROVIDER
_UNITS = {"": 1, "Ki": 2**10, "Mi": 2**20, "Gi": 2**30, "Ti": 2**40}


def size_of(quantity: str) -> int:
    number = quantity.rstrip("KMGTi")
    return int(number) * _UNITS[quantity[len(number):]]


def volumes(found: Iterable[dict], *, namespace: str, serving: str, own_claims: Iterable[str], custody: dict,
            local_classes: Iterable[str]) -> list[dict]:
    """Every disk that belongs to the cell or belonged to it, without the ones that this run made.

    `found` is every volume of the cluster. `custody` adds the ones that the cluster no longer knows and that `cellctl`
    still keeps a record of."""
    own, local = set(own_claims), set(local_classes)
    by_name = {each["metadata"]["name"]: each["spec"] for each in found}
    if serving not in by_name:
        raise ValueError("the volume that serves the cell is not in the cluster's list")
    its_class = by_name[serving].get("storageClassName")
    listed, handles = [], set()
    for name, spec in sorted(by_name.items()):
        claim = spec.get("claimRef") or {}
        if claim.get("namespace") != namespace or claim.get("name") in own and name != serving:
            continue
        # cellctl reports the key of the serving volume alone. Another one of the same class has its key from the same place.
        key = custody.get("volume") if spec.get("storageClassName") == its_class else None
        handles |= {name, (spec.get("csi") or {}).get("volumeHandle")}
        listed.append({"name": name, "serving": name == serving, "key": key or "unknown",
                       "local": spec.get("storageClassName") in local, "bytes": size_of(spec["capacity"]["storage"])})
    for kept in custody.get("retained_volumes") or []:
        name = kept.get("volume_id") if isinstance(kept, dict) else None
        if name is None or name not in handles:
            listed.append({"name": name or "a volume without a name", "serving": False, "key": "unknown", "local": False,
                           "bytes": 0})
    return listed


def first(*, case: str, account: str, cell: str, repository: str, note: str, recipient: str, disks: list[dict],
          custody: dict, speeds: tuple[int, int, int], start: dt.date, window: str, retired: Iterable[tuple[str, str]],
          free_bytes: int | None) -> dict:
    """The request of a plan. A node that does not say whether it has swap or writes core dumps gives None."""
    serving = next(each for each in disks if each["serving"])
    return {
        "case": case, "account": account, "cell": cell, "repository": repository, "note": note,
        "operator_recipients": [recipient], "volumes": disks,
        "swap": {"inactive": False, "active": True}.get(custody.get("node_swap")),
        "core_dumps": {"controlled": False, "absent": True}.get(custody.get("node_core_policy")),
        # A rented volume brings its own room. Only a node's own disk can be too full for two more.
        "free_bytes": 2 * serving["bytes"] if free_bytes is None else free_bytes,
        "speeds": dict(zip(("fixed_seconds", "seconds_per_gib", "seconds_per_thousand_pages"), speeds, strict=True)),
        "window": f"{start.isoformat()} {window}", "expires_by": (start + LAST_COPY).isoformat(),
        "retired": [list(each) for each in retired],
    }


def _ids(part: dict, name: str) -> list[str]:
    return sorted(each["id"] for each in part[name])


def after(request: dict, part: dict, approved_goes: list[str] | None) -> dict:
    """What a plan adds when one was made before: `part` is the operator's part of that one, and `approved_goes` is what
    goes in the plan whose approval started the wait."""
    return {**request, "earlier_lines": _ids(part, "lines"), "earlier_goes": _ids(part, "goes"),
            "earlier_places": sorted({place for line in part["lines"] for place in line["covers"]}),
            **({"approved_goes": approved_goes, "binding": part["binding"]} if approved_goes is not None else {})}


def to_apply(request: dict, part: dict, approved_goes: list[str], disks: list[dict]) -> dict:
    """The request of the run that carries out the plan in `part`. The disks are listed again, because one can have come."""
    return {**after(request, part, approved_goes), "approved": part["digest"], "volumes": disks}


def approve(part: dict, *, digest: str, at: dt.datetime, second_factor: bool,
            running: tuple[str, list[str]] | None) -> tuple[str, list[str], str]:
    """The approval from which the wait runs, what goes with it, and the end of the wait.

    `running` is the same for the plan before, when that one was approved. A plan with something new on its list of what
    goes starts a wait of its own."""
    if part["digest"] is None or digest != part["digest"]:
        raise ValueError("the account holder approved another digest than this plan offers")
    if part["open"] or part["blocks"]:
        raise ValueError("the plan still has open lines or blocks")
    if running is None or part["wait_again"]:
        since, goes = at, _ids(part, "goes")
    else:
        since, goes = cases.moment(running[0]), running[1]
    ends = since + (WAIT_WITH_SECOND_FACTOR if second_factor else WAIT)
    return since.isoformat(), goes, ends.isoformat()

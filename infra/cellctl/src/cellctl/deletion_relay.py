"""automate-cell-storage-deletion D1: cellctl relays each deletion grant into the ConfigMap that the key
custodian and the media edge read.

cellctl holds no grant public key and needs none: each executor verifies a grant before it acts, so a
token that cellctl relays wrongly can only delay a deletion. cellctl reads two claims of each token without
verifying them: the cell ID, to list the cell's prefix, and `purge_after`, to keep the grant through the grace.

A grant leaves the ConfigMap only after cellctl's list-only views of both buckets show no `upload` and no
`start` entry under the cell's prefix. Until then an executor may still have work to do. A platform with
no media bucket has no media view, and that view counts as empty.

Each pass reads the whole listing of the cells it lists and returns what it shows about the backups' end
(`BackupEvidence`). The purge's hide time and the first listing without a version are the evidence that the
key-expiry date of a deleted cell counts from (make-cloud-cells-operator-resistant D2).
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import jwt
from keycustodian.deletion_grant import DELETIONS_CONFIGMAP, GRANTS_KEY, MAX_GRANT_CHARS
from keycustodian.storage.interface import (
    HIDE_ACTION,
    cell_object_prefix,
    current_names,
    holds_stored_entry,
)

from .db import CELL_ID_RE
from .errors import describe_error
from .manifests import GATEWAY_NAMESPACE

logger = logging.getLogger("cellctl")

# A cell whose prefix still held an entry, or whose listing failed, is listed again after this long. The
# provider deletes the versions days after the hide, so a slower recheck only delays a drop, which costs nothing.
RELAY_RECHECK = timedelta(hours=1)
# The cells one pass lists. After a restart every finished deletion is listed once more, and that must not
# stall the pass that also serves the live cells.
RELAY_LISTINGS_PER_PASS = 4
_NEVER = datetime.min.replace(tzinfo=UTC)


@dataclass
class RelayMemory:
    """What this process learned from its listings. A restart forgets it and lists each cell once more.

    A cell in `empty` showed only hide markers in both views. No writer is left for a deleted cell, so that
    stays true. A cell in `remaining` showed an entry at its latest listing. `next_listing` says when a cell
    with an entry, or with a failed listing, is listed again."""

    empty: set[str] = field(default_factory=set)
    remaining: set[str] = field(default_factory=set)
    next_listing: dict[str, datetime] = field(default_factory=dict)


@dataclass(frozen=True)
class BackupEvidence:
    """What one listing of every view showed about a cell's backups. `hidden_at` is the newest hide marker of
    the backup view, set only when neither view shows a current file, so a held or crashed purge sets none; it
    is None too when a marker carries no time. `absent` means neither view shows an `upload` or a `start` entry."""

    hidden_at: datetime | None
    absent: bool


@dataclass(frozen=True)
class _Listing:
    versions: list

    @property
    def holds_entry(self) -> bool:
        return holds_stored_entry(self.versions)

    @property
    def has_current_file(self) -> bool:
        return bool(current_names(self.versions))

    @property
    def newest_hide(self) -> datetime | None:
        hides = [version.uploaded_at for version in self.versions if version.action == HIDE_ACTION]
        return None if not hides or None in hides else max(hides)


def relay_target(token: object) -> tuple[str, int] | None:
    """The cell ID and `purge_after` of a token, read without verification; None for a token that no executor
    could accept, because it has no cell ID of the right shape or no integer `purge_after`."""

    if not isinstance(token, str) or len(token) > MAX_GRANT_CHARS:
        return None
    try:
        claims = jwt.decode(token, options={"verify_signature": False})
    except jwt.PyJWTError:
        return None
    cell_id, purge_after = claims.get("cell_id"), claims.get("purge_after")
    if not isinstance(cell_id, str) or not CELL_ID_RE.fullmatch(cell_id) or type(purge_after) is not int:
        return None
    return cell_id, purge_after


def render_cell_deletions(tokens: list[str]) -> dict:
    return {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {
            "name": DELETIONS_CONFIGMAP,
            "namespace": GATEWAY_NAMESPACE,
            "labels": {"app.kubernetes.io/name": "cellctl", "app.kubernetes.io/part-of": "exomem-cloud"},
        },
        "data": {GRANTS_KEY: json.dumps(tokens)},
    }


def _relayed(data: dict[str, str] | None) -> list[str]:
    if data is None:
        return []
    try:
        tokens = json.loads(data.get(GRANTS_KEY, "[]"))
    except ValueError:
        tokens = None
    if not isinstance(tokens, list):
        logger.error("cellctl: %s holds no JSON list; the relay rebuilds it from the database", DELETIONS_CONFIGMAP)
        return []
    return [token for token in tokens if isinstance(token, str)]


def _list_views(cell_id: str, views: list) -> list[_Listing | None]:
    """The whole listing of each view under the cell's prefix; None for a view that is missing or whose
    listing failed. The whole listing is read, because the hide time is the newest marker."""

    listings: list[_Listing | None] = []
    for view in views:
        if view is None:
            listings.append(None)
            continue
        try:
            listings.append(_Listing(list(view.iter_object_versions(cell_object_prefix(cell_id)))))
        except Exception as error:  # noqa: BLE001 - a failed listing proves nothing; the grant stays
            logger.warning("cellctl could not list cell %s for its deletion grant: %s", cell_id, describe_error(error))
            listings.append(None)
    return listings


def _holds_entries(listings: list[_Listing | None]) -> bool | None:
    """Whether a view shows an entry but a hide marker; None when a view is missing or its listing failed and no
    other view showed an entry."""

    if any(listing is not None and listing.holds_entry for listing in listings):
        return True
    return None if None in listings else False


def _evidence(listings: list[_Listing | None]) -> BackupEvidence | None:
    """The backup view is first. None unless every view was listed: a partial listing shows no absence."""

    if None in listings:
        return None
    hidden = None if any(listing.has_current_file for listing in listings) else listings[0].newest_hide
    return BackupEvidence(hidden_at=hidden, absent=not any(listing.holds_entry for listing in listings))


def relay_grants(cluster, stored: list[str], now: datetime, memory: RelayMemory, *,
                 backup_listing, media_listing, media_bucket: bool) -> dict[str, BackupEvidence]:
    """One relay pass. `stored` holds the grants in the database, and `media_bucket` says whether the platform
    has a media bucket. The ConfigMap changes only on evidence: a cell is dropped only after a listing that
    shows no entry, and it is added again only after a listing that shows one. Returns the evidence of each
    cell that this pass listed in every view."""

    try:
        current = cluster.read_cell_deletions()
    except Exception as error:  # noqa: BLE001 - the relay waits; the grants stay as they are
        logger.error("cellctl could not read %s: %s", DELETIONS_CONFIGMAP, describe_error(error))
        return {}
    relayed = _relayed(current)
    grants: dict[str, tuple[str, int]] = {}
    # The database's grant comes last, so it replaces a relayed one for the same cell.
    for token in [*relayed, *stored]:
        if (target := relay_target(token)) is not None:
            grants[target[0]] = (token, target[1])
    unusable = sum(relay_target(token) is None for token in stored)
    if unusable:
        logger.error("cellctl: %d stored deletion grant(s) carry no usable cell ID or purge_after", unusable)
    was_relayed = {target[0] for token in relayed if (target := relay_target(token)) is not None}

    epoch = now.timestamp()
    due = sorted((cell_id for cell_id, (_, purge_after) in grants.items()
                  if epoch >= purge_after and cell_id not in memory.empty
                  and memory.next_listing.get(cell_id, _NEVER) <= now),
                 key=lambda cell_id: (memory.next_listing.get(cell_id, _NEVER), cell_id))
    views = [backup_listing, media_listing] if media_bucket else [backup_listing]
    found: dict[str, BackupEvidence] = {}
    for cell_id in due[:RELAY_LISTINGS_PER_PASS]:
        listings = _list_views(cell_id, views)
        if (evidence := _evidence(listings)) is not None:
            found[cell_id] = evidence
        holds = _holds_entries(listings)
        if holds is False:
            memory.empty.add(cell_id)
            memory.remaining.discard(cell_id)
            memory.next_listing.pop(cell_id, None)
            continue
        if holds:
            memory.remaining.add(cell_id)
        memory.next_listing[cell_id] = now + RELAY_RECHECK

    members = sorted(cell_id for cell_id, (_, purge_after) in grants.items()
                     if epoch < purge_after or cell_id in memory.remaining
                     or (cell_id in was_relayed and cell_id not in memory.empty))
    tokens = [grants[cell_id][0] for cell_id in members]
    if (current is None and not tokens) or (current is not None and current.get(GRANTS_KEY) == json.dumps(tokens)):
        return found
    try:
        cluster.apply_cell_deletions(render_cell_deletions(tokens))
    except Exception as error:  # noqa: BLE001 - the next pass applies again
        logger.error("cellctl could not write %s: %s", DELETIONS_CONFIGMAP, describe_error(error))
        return found
    added, dropped = sorted(set(members) - was_relayed), sorted(was_relayed - set(members))
    logger.info("cellctl: %s relays %d grant(s); added %s; dropped %s", DELETIONS_CONFIGMAP, len(tokens),
                added or "none", dropped or "none")
    return found

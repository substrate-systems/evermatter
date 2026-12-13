"""Attach readings: the text a client or a person read in regions of an image, saved on the image's Source page.

The call binds to the original by SHA-256 and size, as an attached speech result does. Its readings and
retractions append one batch to the page's readings block (`media_readings`); nothing earlier is rewritten. A
revision names the reading it corrects, which must be the latest of its chain; a retraction withdraws a chain's
text from search and keeps its history. Server readings are the OCR's own words: a caller corrects them by
attaching a reading for their region, which outranks them there. A repeat of the same call writes nothing while
what it saved is still current; once a reading it saved was revised or retracted, the same call saves it again.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any

from . import media_engines, media_readings, state_migration
from .media_readings import ATTACHED_KINDS, Batch, Block, Unit
from .readings_schema import (
    ATTACH_READINGS_OPERATION,
    MAX_ALTERNATIVES,
    MAX_ID_DIGITS,
    MAX_ITEMS_PER_CALL,
    MAX_TEXT_CHARS,
)
from .speech_attach import Source, bind, commit_under_guard, refuse, resolve
from .speech_attach_schema import MAX_ENGINE_CHARS
from .vault import PlannedWrite, content_hash, parse_frontmatter, read_guarded_text, with_newline

log = logging.getLogger(__name__)

#: How long an attach waits for the state lock to record the readings format before it answers busy.
_ENROL_SECONDS = 2.0
_NOT_NARROWED = (
    "The image's text has no word boxes, so these readings were added beside it: search finds them, and the words "
    "they correct still match searches too."
)


def attach(
    vault_root: Path,
    path: str,
    *,
    binary_sha256: str,
    binary_size: int,
    readings: Sequence[Mapping[str, Any]],
    retract: Sequence[str],
    engine: str,
    reader: str,
    commit_guard: Callable[[], AbstractContextManager[object]],
) -> dict[str, Any]:
    """Save `readings` and `retract` the named readings of the image at `path`; the reply names each new reading."""
    vault = Path(vault_root).resolve()
    request = _request(readings, retract, engine, reader)
    digest = hashlib.sha256(
        json.dumps({**request, "original": [binary_sha256.lower(), binary_size]}, sort_keys=True).encode("utf-8")
    ).hexdigest()
    source = _image(vault, path)
    bind(vault, source, binary_sha256, binary_size)
    # The call's own checks run before the format is recorded, so a refused call records nothing. The guarded
    # unit runs them again on the page as it then stands.
    block = _readable(read_guarded_text(vault, source.sidecar)[0])
    if _repeated(block, digest, source.sha256) is None:
        _check_room(block, _batch(block, request, source, digest))
    try:
        # Recorded before the first block exists, so no managed downgrade runs a release that drops it. A repeat
        # records it too: its page holds a block, as a page restored from an export does before any write.
        media_readings.enrol(vault, lock_timeout=_ENROL_SECONDS)
    except TimeoutError as error:
        raise refuse("READINGS_STATE_BUSY", "the vault's state is busy with another change; call again") from error
    except (state_migration.StateMigrationOfflineRequired, state_migration.StateMigrationManifestError) as error:
        raise refuse("READINGS_STATE_UNAVAILABLE", f"the vault's state cannot record the readings format: {error}") from error

    def unit(commit: Callable[[Sequence[PlannedWrite]], None]) -> dict[str, Any]:
        current = _image(vault, path)
        bind(vault, current, binary_sha256, binary_size)
        before, guard = read_guarded_text(vault, current.sidecar)
        block = _readable(before)
        earlier = _repeated(block, digest, current.sha256)
        if earlier is not None:
            return _reply(current, before, block, earlier, outcome="unchanged")
        batch = _batch(block, request, current, digest)
        _check_room(block, batch)
        attached = [b for b in block.batches if b.kind in ATTACHED_KINDS]
        server = [b for b in block.batches if b.kind not in ATTACHED_KINDS]
        page = media_readings.with_block(before, [*attached, batch, *server])
        after = media_readings.read(page, parse_frontmatter(page)[0])
        if after is None or after.damaged is not None:
            # A defect here: the page must never take a block that would then read as damaged.
            raise RuntimeError(f"the readings block this attach rendered does not read: {after and after.damaged}")
        commit([PlannedWrite(current.sidecar, page, guard=guard, expected_hash=content_hash(before))])
        return _reply(current, page, after, batch, outcome="saved")

    return commit_under_guard(vault, commit_guard, "media_attach_readings_commit", unit)


def _image(vault: Path, path: str) -> Source:
    return resolve(vault, path, engine=media_engines.OCR, what="an image")


def _readable(page: str) -> Block:
    """The page's readings; an attach is refused while its block does not read."""
    block = media_readings.read(page, parse_frontmatter(page)[0]) or Block((), None)
    if block.damaged is not None:
        raise refuse(
            "READINGS_DAMAGED",
            f"{block.damaged}. Restore the page's readings block from its history before attaching readings.",
        )
    return block


def _repeated(block: Block, digest: str, sha256: str) -> Batch | None:
    """The batch an earlier identical call saved, while every reading it saved is still current; else None.

    A retraction stays in force, since no reading revises one. Once a reading the call saved was revised or
    retracted, the call is not a retry: it saves its readings again, which restores their text.
    """
    earlier = next((batch for batch in reversed(block.batches) if batch.digest == digest), None)
    if earlier is None:
        return None
    current = {unit.id for _batch, unit in block.current(sha256)}
    return earlier if all(unit.retracted or unit.id in current for unit in earlier.units) else None


def _request(
    readings: Sequence[Mapping[str, Any]], retract: Sequence[str], engine: str, reader: str,
) -> dict[str, Any]:
    """The call in one canonical shape, held to the bounds the stored block reads (`media_readings._unit`).

    The door's schema checks the same bounds; a direct caller meets them here, so no call writes a block that
    would then read as damaged.
    """
    if reader not in ATTACHED_KINDS:
        raise refuse("READINGS_ARGUMENTS", f"reader is one of {list(ATTACHED_KINDS)}")
    engine = engine.strip() if isinstance(engine, str) else ""
    if not engine or len(engine) > MAX_ENGINE_CHARS or len(engine.splitlines()) != 1:
        raise refuse("READINGS_ARGUMENTS", f"engine names who or what read the text, on one line of at most {MAX_ENGINE_CHARS} characters")
    if not readings and not retract:
        raise refuse("READINGS_ARGUMENTS", "attach-readings needs readings, retract or both")
    if len(readings) + len(retract) > MAX_ITEMS_PER_CALL:
        raise refuse("READINGS_ARGUMENTS", f"one call carries at most {MAX_ITEMS_PER_CALL} readings and retractions")
    items = [_item(index, item) for index, item in enumerate(readings)]
    for reading_id in retract:
        if not _is_attached_id(reading_id):
            raise refuse("READING_UNKNOWN", f"retract names attached reading ids such as c1, not {reading_id!r}")
    targets = [item["revises"] for item in items if item["revises"] is not None] + list(retract)
    if len(set(targets)) != len(targets):
        raise refuse("READING_CONFLICT", "one call revises or retracts each reading once")
    return {"engine": engine, "reader": reader, "readings": items, "retract": list(retract)}


def _item(index: int, item: Mapping[str, Any]) -> dict[str, Any]:
    where = f"readings[{index}]"
    if not isinstance(item, Mapping) or not {"region", "text"} <= set(item) <= {
        "region", "text", "confidence", "alternatives", "revises",
    }:
        raise refuse("READINGS_ARGUMENTS", f"{where} holds region and text, and may hold confidence, alternatives and revises")
    region = media_readings.attached_region(item["region"])
    if region is None:
        raise refuse(
            "READING_REGION_INVALID",
            f"{where}.region must be left, top, width, height as fractions of the upright image, "
            f"with a width and height of at least {media_readings.MIN_SIDE:.5f} that stay inside it",
        )
    text, alternatives = item["text"], list(item.get("alternatives") or ())
    if not _is_text(text) or len(alternatives) > MAX_ALTERNATIVES or not all(_is_text(alt) for alt in alternatives):
        raise refuse(
            "READINGS_ARGUMENTS",
            f"{where} needs a text of 1 to {MAX_TEXT_CHARS} characters and at most {MAX_ALTERNATIVES} such alternatives",
        )
    confidence = item.get("confidence")
    if confidence is not None and not (type(confidence) in (int, float) and 0 <= confidence <= 1):
        raise refuse("READINGS_ARGUMENTS", f"{where}.confidence is between 0 and 1, or null when the reader measured none")
    revises = item.get("revises")
    if revises is not None and not _is_attached_id(revises):
        raise refuse(
            "READING_NOT_REVISABLE",
            f"{where}.revises names an attached reading such as c1; to correct the OCR's words, attach a reading "
            "for their region",
        )
    return {
        "region": list(region),
        "text": text,
        "confidence": None if confidence is None else float(confidence),
        "alternatives": alternatives,
        "revises": revises,
    }


def _is_text(value: object) -> bool:
    return isinstance(value, str) and 0 < len(value) <= MAX_TEXT_CHARS


def _is_attached_id(value: object) -> bool:
    return isinstance(value, str) and value[:1] == "c" and value[1:].isdigit() and len(value) <= 1 + MAX_ID_DIGITS


def _batch(block: Block, request: Mapping[str, Any], source: Source, digest: str) -> Batch:
    """The new batch, after each target of a revision or retraction is checked against the page."""
    units = {unit.id: (batch, unit) for batch, unit in block.units()}
    revised = {unit.revises: unit.id for _batch, unit in block.units() if unit.revises is not None}
    numbers = [int(unit.id[1:]) for batch, unit in block.units() if batch.kind in ATTACHED_KINDS]
    next_number = max(numbers, default=0) + 1

    def target(reading_id: str) -> Unit:
        found = units.get(reading_id)
        if found is None or found[0].kind not in ATTACHED_KINDS:
            raise refuse("READING_UNKNOWN", f"the image holds no attached reading {reading_id}")
        batch, unit = found
        if batch.sha256 != source.sha256:
            raise refuse("READING_STALE", f"{reading_id} read an earlier version of the image; attach a new reading")
        if unit.retracted:
            raise refuse("READING_STALE", f"{reading_id} is a retraction; attach a new reading instead")
        if reading_id in revised:
            head = reading_id
            while head in revised:
                head = revised[head]
            raise refuse("READING_STALE", f"{reading_id} was revised; its chain's latest reading is {head}")
        return unit

    new: list[Unit] = []
    for item in request["readings"]:
        if item["revises"] is not None:
            target(item["revises"])
        new.append(Unit(
            f"c{next_number + len(new)}", tuple(item["region"]), item["text"], item["confidence"],  # type: ignore[arg-type]
            tuple(item["alternatives"]), item["revises"],
        ))
    for reading_id in request["retract"]:
        withdrawn = target(reading_id)
        new.append(Unit(f"c{next_number + len(new)}", withdrawn.region, "", None, revises=reading_id, retracted=True))
    return Batch(source.sha256, source.size, request["engine"], request["reader"], None, tuple(new), digest)


def _check_room(block: Block, batch: Batch) -> None:
    """Refuse `batch` when the image's current bytes would hold more attached units than the page keeps.

    Only readings of the current bytes count: readings of earlier bytes stay on the page as history, and no call
    can revise or retract them, so counting them would close the image to readings for good.
    """
    held = [b for b in block.batches if b.kind in ATTACHED_KINDS and b.sha256 == batch.sha256]
    units = sum(len(b.units) for b in held)
    size = media_readings.encoded_size(held)
    if units + len(batch.units) <= media_readings.MAX_ATTACHED_UNITS \
            and size + media_readings.encoded_size([batch]) <= media_readings.MAX_ATTACHED_BYTES:
        return
    bound = (
        f"An image keeps at most {media_readings.MAX_ATTACHED_UNITS} attached readings, revisions and retractions "
        f"in {media_readings.MAX_ATTACHED_BYTES // 1024} KiB, and this image holds {units}."
    )
    if units < media_readings.MAX_ATTACHED_UNITS and size < media_readings.MAX_ATTACHED_BYTES:
        raise refuse("READINGS_FULL", f"{bound} Send fewer readings, or shorter ones, in one call.")
    raise refuse(
        "READINGS_FULL",
        f"{bound} It is at its bound: no more readings fit, and a revision or retraction would not free room, "
        "since every reading stays on the page.",
    )


def _state(unit: Unit, revised: Mapping[str, Unit]) -> dict[str, Any]:
    """Whether a reading is searched now (`current`), or which later unit of its chain `revised` or `retracted` it."""
    head = unit
    while head.id in revised:
        head = revised[head.id]
    if head is unit:
        return {"state": "current"}
    return {"state": "retracted" if head.retracted else "revised", "by": head.id}


def _reply(source: Source, content: str, block: Block, batch: Batch, *, outcome: str) -> dict[str, Any]:
    """The reply, read from the page as it stands: each reading of this call, and whether it narrowed the text."""
    words = media_readings.server_words_in_text(with_newline(content, "\n"), block, source.sha256)
    revised = {unit.revises: unit for _batch, unit in block.units() if unit.revises is not None}
    entries = []
    for unit in batch.units:
        entry: dict[str, Any] = {"id": unit.id}
        if unit.revises is not None:
            entry["revises"] = unit.revises
        if unit.retracted:
            entry["retracted"] = True
        else:
            entry.update(_state(unit, revised))
            entry["text"] = unit.text
            entry["base_words_replaced"] = (
                None if words is None else sum(1 for word in words if media_readings.covered(word.region, unit.region))
            )
        entries.append(entry)
    narrowed = words is not None
    reply: dict[str, Any] = {
        "operation": ATTACH_READINGS_OPERATION,
        "path": source.relative,
        "outcome": outcome,
        "sidecar_path": source.sidecar_relative,
        "readings": entries,
        "current_readings": len(block.current(source.sha256)),
        "base_text_narrowed": narrowed,
    }
    if not narrowed and any(not unit.retracted for unit in batch.units):
        reply["note"] = _NOT_NARROWED
    return reply

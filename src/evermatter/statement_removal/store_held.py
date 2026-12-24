"""Cut a held entry: the candidate of a refused write, or the bytes of an edit that waits for a decision."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from .. import records, vault
from ..collection_store import held_sources, views
from ..collection_store.writer import CollectionWriter
from . import store_text
from .marks import changed_since, spans
from .store_text import Group
from .wordings import REMOVED, Wordings

_WHY = ("why",)


def read(conn: Any, cid: str, held: str) -> dict[str, Any]:
    cursor = conn.execute("SELECT * FROM held_candidates WHERE collection_id=? AND held_id=?", (cid, held))
    row = cursor.fetchone()
    if row is None:
        raise changed_since()
    return dict(zip([column[0] for column in cursor.description], row, strict=True))


def without(writer: CollectionWriter, manifest: Any, row: Mapping[str, Any], groups: Sequence[Group],
            wordings: Wordings) -> dict[str, Any]:
    """The columns of a held entry without the marked text, with every number that names its content made again."""
    raw, candidate = bytes(row["held_bytes"]), json.loads(row["candidate_json"])
    for path, marks in groups:
        if not path:
            raw = store_text.cut_document(store_text.readable(raw), marks).encode()
    fields = manifest.schema.fields
    inner = [(path, marks) for path, marks in groups if path and path != _WHY]
    # The first step names a part of the request, such as the changes; the row's own fields stand below it.
    candidate, _ = store_text.applied(
        candidate, None, inner, lambda path: len(path) == 1 or store_text.holds_text(fields, path[1:]))
    diagnostics = _quoted(json.loads(row["diagnostics_json"] or "[]"), [mark.stretch for _, own in groups for mark in own],
                          wordings)
    if row["kind"] == "write-refusal" and any(path for path, _ in groups):
        raw = _refusal(writer, store_text.readable(raw), candidate, diagnostics,
                       [mark for path, marks in groups if path == _WHY for mark in marks])
    encoded = json.dumps(candidate, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    body = candidate.get("body")
    facts = held_sources.raw_facts(body.encode() if isinstance(body, str) else raw)
    return {
        "candidate_json": encoded, "held_bytes": raw, "governance_hash": hashlib.sha256(raw).hexdigest(),
        "diagnostics_json": json.dumps(diagnostics, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
        **({} if row["dependency_json"] is None else {"dependency_json": held_sources.create(
            store_id=views.store_identity(writer.connection)["store_id"], collection_id=row["collection_id"],
            held_id=row["held_id"], candidate=encoded, raw=raw, facts=facts)}),
    }


def _refusal(writer: CollectionWriter, text: str, candidate: Any, diagnostics: Any, why: Sequence[Any]) -> bytes:
    """The held file of a refused write, in the one form that both the store and the file history write."""
    front, _body, _ = vault.parse_frontmatter(text, strict=True)
    body = json.dumps(candidate, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False,
                      default=records._held_json_default)
    digest = hashlib.sha256(body.encode()).hexdigest()
    if why:
        spans(front["why"], why)
        front["why"] = REMOVED
    front["candidate_sha256"] = digest
    front["diagnostics"] = json.dumps(diagnostics, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    if "exomem_view" in front:
        front["exomem_view"] = views.stamp(views.store_identity(writer.connection), 1, digest)
    return f"---\n{vault.serialize_frontmatter(front)}\n---\n\n```json\n{body}\n```\n".encode()


def _quoted(value: Any, stretches: Sequence[str], wordings: Wordings) -> Any:
    """Diagnostics quote what was refused, so a quotation goes with the text that it quotes."""
    return _each_text(wordings.redacted(value), lambda text: any(stretch in text for stretch in stretches))


def _each_text(value: Any, holds: Callable[[str], bool]) -> Any:
    if isinstance(value, dict):
        return {name: _each_text(item, holds) for name, item in value.items()}
    if isinstance(value, list):
        return [_each_text(item, holds) for item in value]
    return REMOVED if isinstance(value, str) and holds(value) else value


def show_again(writer: CollectionWriter, manifest: Any, before: Mapping[str, Any]) -> None:
    """Queue the entry's file, and the file that still shows a held edit, now that the entry is cut."""
    if before["kind"] != "write-refusal":
        writer._rerender_discarded(before, manifest)
    now = read(writer.connection, before["collection_id"], before["held_id"])
    writer._preflight_views([now["view_path"]])
    writer._pending(now["view_path"], now["collection_id"], "held", 1,
                    views.held_view(now, writer._publication.identity), manifest=manifest)

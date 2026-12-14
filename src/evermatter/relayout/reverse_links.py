"""Locate audited link spans in the page that exists when an owner reverts."""

from __future__ import annotations

import hashlib
from bisect import bisect_left
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from ..cli_ops import OpError
from . import repoint

_CONTEXT = 40
_FRAME_CONTEXT = 2 * _CONTEXT


def capture(updated: bytes, link_starts: Sequence[int], inverse: Sequence[repoint.TextEdit]) -> dict:
    """Keep the image digest and surrounding text; the inverse records the exact span bytes."""
    text = updated.decode("utf-8")
    wanted = set(link_starts)
    anchors = {}
    frames = {}
    for index, (forward, edit) in enumerate(zip(repoint.forward_edits(inverse), inverse, strict=True)):
        if forward.start not in wanted:
            continue
        previous = inverse[index - 1] if index else None
        following = inverse[index + 1] if index + 1 < len(inverse) else None
        end = edit.start + len(edit.old)
        earliest = previous.start + len(previous.old) if previous else 0
        latest = following.start if following else len(text)
        left = max(edit.start - _CONTEXT, earliest)
        right = min(end + _CONTEXT, latest)
        anchors[str(edit.start)] = [text[left:edit.start], text[end:right]]
        before = text[max(edit.start - _FRAME_CONTEXT, earliest):left]
        after = text[right:min(end + _FRAME_CONTEXT, latest)]
        if before.strip() and after.strip():
            frames[str(edit.start)] = [before, after]
    return {"sha256": hashlib.sha256(updated).hexdigest(), "anchors": anchors, "frames": frames}


@dataclass(frozen=True, slots=True)
class RecordedLinks:
    """The audited span and its context in one page's post-move image."""

    digest: str
    links: dict[int, tuple[repoint.TextEdit, str, str]]
    frames: dict[int, tuple[str, str]]

    @classmethod
    def read(cls, path: str, evidence: dict, inverse: Sequence[dict]) -> RecordedLinks:
        try:
            edits = (repoint.TextEdit(**raw) for raw in inverse)
            offsets = {edit.start: edit for edit in edits}
            links = {}
            for key, (left, right) in evidence["anchors"].items():
                start = int(key)
                if not isinstance(left, str) or not isinstance(right, str):
                    raise ValueError
                links[start] = (offsets[start], left, right)
            frames = {}
            for key, (left, right) in evidence.get("frames", {}).items():
                start = int(key)
                if start not in links or not isinstance(left, str) or not isinstance(right, str) or not left or not right:
                    raise ValueError
                frames[start] = (left, right)
            digest = evidence["sha256"]
            if not isinstance(digest, str):
                raise ValueError
        except (AttributeError, KeyError, TypeError, ValueError) as error:
            raise OpError("RELAYOUT_AUDIT_INVALID", f"Recover the link audit for {path} before reverting.") from error
        return cls(digest, links, frames)

    def edits(self, data: bytes, text: str, live: Mapping[int, str]) -> tuple[dict[int, str | None], tuple[int, ...]]:
        """Restore a proven unchanged link and preserve a proven subsequent edit in place."""
        if hashlib.sha256(data).hexdigest() == self.digest:
            return (
                {start: edit.new for start, (edit, _, _) in self.links.items() if live.get(start) == edit.old},
                tuple(start for start, (edit, _, _) in self.links.items() if live.get(start) != edit.old),
            )
        actions = {}
        unresolved = []
        contexts = {}
        offsets = sorted(live)
        frame_offsets = _unique_frames(text, self.frames)
        for start, (edit, left, right) in self.links.items():
            first = last = None
            if frame := self.frames.get(start):
                # Both anchors must identify one region in the whole page, even when a nearby link looks identical.
                if any(anchor in frame_offsets and frame_offsets[anchor] is None for anchor in frame):
                    unresolved.append(start)
                    continue
                first, last = (frame_offsets.get(anchor) for anchor in frame)
                if first is not None:
                    first += len(frame[0])
                if first is not None and last is not None:
                    if not 0 <= last - first <= 2 * (_FRAME_CONTEXT + _CONTEXT) + len(edit.old):
                        unresolved.append(start)
                        continue
                    inside = offsets[bisect_left(offsets, first):bisect_left(offsets, last)]
                    if inside:
                        offset = inside[0]
                        if len(inside) == 1 and offset not in actions and offset + len(live[offset]) <= last:
                            actions[offset] = edit.new if live[offset] == edit.old else None
                        else:
                            unresolved.append(start)
                    continue
            widths = len(left), len(right)
            if widths not in contexts:
                index = defaultdict(list)
                for offset, inner in live.items():
                    end = offset + len(inner)
                    index[(text[max(0, offset - widths[0]):offset], text[end:end + widths[1]])].append(offset)
                contexts[widths] = index
            positions = contexts[widths].get((left, right), ())
            if len(positions) == 1 and positions[0] not in actions:
                offset = positions[0]
                end = offset + len(live[offset])
                margin = _FRAME_CONTEXT + _CONTEXT
                if ((first is not None and not offset - margin <= first <= offset)
                        or (last is not None and not end <= last <= end + margin)):
                    unresolved.append(start)
                else:
                    actions[offset] = edit.new if live[offset] == edit.old else None
            elif positions or not _deleted(text, left, right):
                unresolved.append(start)
        return actions, tuple(unresolved)


def _unique_frames(text: str, frames: Mapping[int, tuple[str, str]]) -> dict[str, int | None]:
    """Index frame strings by length so an edited page is scanned once per frame width."""
    by_width: dict[int, set[str]] = defaultdict(set)
    for pair in frames.values():
        for anchor in pair:
            by_width[len(anchor)].add(anchor)
    seen: dict[str, int | None] = {}
    for width, anchors in by_width.items():
        for offset in range(len(text) - width + 1):
            candidate = text[offset:offset + width]
            if candidate not in anchors:
                continue
            if candidate in seen:
                seen[candidate] = None  # Retain ambiguity so a local context cannot overrule it.
                anchors.remove(candidate)
            else:
                seen[candidate] = offset
    return seen


def _deleted(text: str, left: str, right: str) -> bool:
    # Each context borders the inner text, so an intact unique boundary proves the link was emptied or removed.
    if not left.endswith("[[") or not right.startswith("]]"):
        return False
    return text.count(left + right) + text.count(left[:-2] + right[2:]) == 1


def recorded_pages(audit: dict, recorded_paths: Mapping[str, str]) -> dict[str, RecordedLinks]:
    """Use the prior paths to find each current page's original link spans."""
    owned = audit["link_images"]
    inverse = audit["inverse_edits"]
    parts = {
        f"{folder}/{name}": page for folder, move in audit["part_moves"].items()
        for name, page in move["pages"].items() if page.get("link_image") is not None
    }
    file_manifests = audit.get("file_manifests", {})
    collection_manifests = {
        value["previous_path"]: value
        for value in audit.get("collection_authority", {}).get("manifests", {}).values()
    }
    found = {}
    for current, prior in recorded_paths.items():
        if prior in owned:
            found[current] = RecordedLinks.read(prior, owned[prior], inverse[prior])
        elif prior in parts:
            part = parts[prior]
            found[current] = RecordedLinks.read(prior, part["link_image"], part["inverse"])
        elif (manifest := file_manifests.get(prior)) is not None and manifest.get("link_image") is not None:
            found[current] = RecordedLinks.read(prior, manifest["link_image"], manifest["inverse"])
        elif (manifest := collection_manifests.get(prior)) is not None and manifest.get("link_image") is not None:
            found[current] = RecordedLinks.read(prior, manifest["link_image"], manifest["inverse_edits"])
    return found

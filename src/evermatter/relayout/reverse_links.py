"""Locate audited link spans in the page that exists when an owner reverts."""

from __future__ import annotations

import hashlib
from bisect import bisect_left
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field

from ..cli_ops import OpError
from . import repoint
from .links import LinkEdit

_CONTEXT = 40
_FRAME_CONTEXT = 2 * _CONTEXT


def capture_links(updated: bytes, edits: Sequence[LinkEdit], inverse: Sequence[repoint.TextEdit]) -> dict:
    """The evidence of a page's planned link edits, marking those that turned a link into plain text."""
    return capture(
        updated, [edit.start for edit in edits], inverse, unlinked=[edit.start for edit in edits if edit.unlinks],
    )


def capture(
    updated: bytes, link_starts: Sequence[int], inverse: Sequence[repoint.TextEdit], unlinked: Sequence[int] = (),
) -> dict:
    """Keep the image digest and surrounding text; the inverse records the exact span bytes.

    `unlinked` names the starts whose link became plain text. The image lists where that text now begins,
    because no live link marks the place. It keeps no frame for such a span: plain text has no link to count.
    """
    text = updated.decode("utf-8")
    wanted = set(link_starts)
    gone = set(unlinked)
    anchors = {}
    frames = {}
    plain = []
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
        if forward.start in gone:
            plain.append(edit.start)
            continue
        before = text[max(edit.start - _FRAME_CONTEXT, earliest):left]
        after = text[right:min(end + _FRAME_CONTEXT, latest)]
        if before.strip() and after.strip():
            frames[str(edit.start)] = [before, after]
    image = {"sha256": hashlib.sha256(updated).hexdigest(), "anchors": anchors, "frames": frames}
    # An image of live links only keeps its shape, so that an audit written before unlinking still compares equal.
    return {**image, "unlinked": plain} if plain else image


@dataclass(frozen=True, slots=True)
class RecordedLinks:
    """The audited span and its context in one page's post-move image."""

    digest: str
    links: dict[int, tuple[repoint.TextEdit, str, str]]
    frames: dict[int, tuple[str, str]]
    #: The spans that the move turned from a link into plain text, by where that text begins in the image.
    unlinked: dict[int, tuple[repoint.TextEdit, str, str]] = field(default_factory=dict)

    @classmethod
    def read(cls, path: str, evidence: dict, inverse: Sequence[dict]) -> RecordedLinks:
        try:
            edits = (repoint.TextEdit(**raw) for raw in inverse)
            offsets = {edit.start: edit for edit in edits}
            links = {}
            unlinked = {}
            plain = set(evidence.get("unlinked", ()))
            for key, (left, right) in evidence["anchors"].items():
                start = int(key)
                if not isinstance(left, str) or not isinstance(right, str):
                    raise ValueError
                (unlinked if start in plain else links)[start] = (offsets[start], left, right)
            if len(plain) != len(unlinked):
                raise ValueError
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
        return cls(digest, links, frames, unlinked)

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
        frame_offsets = _unique_contexts(text, (anchor for pair in self.frames.values() for anchor in pair))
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

    def relinks(self, data: bytes, text: str) -> tuple[list[repoint.TextEdit], tuple[int, ...]]:
        """Find each span that the move turned into plain text, and the edit that makes it the link again.

        An unchanged page holds each span at its recorded place. In a page edited since, a span is found by the
        text around it: a span that no longer reads as recorded was edited, and keeps its edit, as an edited link
        does; a span that the text around it cannot place is unresolved.
        """
        found = []
        lost = []
        unchanged = hashlib.sha256(data).hexdigest() == self.digest
        positions = {} if unchanged else _unique_contexts(
            text, (anchor for _, left, right in self.unlinked.values() for anchor in (left, right) if anchor),
        )
        for start, (edit, left, right) in self.unlinked.items():
            if unchanged:
                if text[start:start + len(edit.old)] == edit.old:
                    found.append(repoint.TextEdit(start, edit.old, edit.new))
                else:
                    lost.append(start)
                continue
            left_at = positions.get(left)
            right_at = positions.get(right)
            if right and right_at is None:
                lost.append(start)
                continue
            if left_at is None:
                if left or right_at is None:
                    lost.append(start)
                    continue
                first = right_at - len(edit.old)
            else:
                first = left_at + len(left)
            last = right_at if right_at is not None else first + len(edit.old)
            if not (0 <= first <= last <= len(text)) or last - first > len(edit.old) + 2 * _CONTEXT:
                lost.append(start)
            elif text[first:last] == edit.old:
                found.append(repoint.TextEdit(first, edit.old, edit.new))
            elif not (left and right):
                # With only one boundary there is no evidence for where the changed span ends.
                lost.append(start)
        return found, tuple(lost)


def _unique_contexts(text: str, contexts: Iterable[str]) -> dict[str, int | None]:
    """Scan an edited page once per context width, regardless of the number of spans."""
    by_width: dict[int, set[str]] = defaultdict(set)
    for anchor in contexts:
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

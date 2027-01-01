"""Apply a page's planned link and pointer edits to its original bytes."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from .. import record_formats, vault
from ..cli_ops import OpError
from .facts import INGESTED_INTO
from .links import _CLOSE, _OPEN, LinkEdit, quoted_text
from .pointers import PointerEdit

Locator = tuple[str | int, ...]


def _changed(path: str) -> OpError:
    return OpError("RELAYOUT_PAGE_CHANGED", f"{path} differs from the plan. Run relayout --plan again.")


def _unsafe(path: str, locator: Locator) -> OpError:
    field = ".".join(str(part) for part in locator)
    return OpError(
        "RELAYOUT_FRONTMATTER",
        f"{path}: the relayout cannot rewrite the frontmatter value `{field}` so that it still reads as planned. "
        "Put that value in double quotes, then run relayout --plan again.",
    )


def _escaped(style: str, text: str) -> str:
    """`text` as it must stand inside a YAML scalar of `style` to read back as itself."""
    if style == "'":
        return text.replace("'", "''")
    if style == '"':
        return json.dumps(text, ensure_ascii=False)[1:-1]
    return text


def _read_as(path: str, locator: Locator, style: str, text: str) -> str:
    """The text that `text`, written inside a scalar of `style`, reads back as."""
    value = quoted_text(style, text)
    if value is None:
        raise _unsafe(path, locator)
    return value


def _quoted(old: str, value: str) -> str:
    """A pointer's whole scalar as one double-quoted value, keeping the line ending that its old span held."""
    new = json.dumps(value, ensure_ascii=False)
    if old.endswith("\n"):
        new += "\r\n" if old.endswith("\r\n") else "\n"
    return new


@dataclass(frozen=True, slots=True)
class TextEdit:
    start: int
    old: str
    new: str

    def __post_init__(self) -> None:
        if type(self.start) is not int or self.start < 0 or not isinstance(self.old, str) or not isinstance(self.new, str):
            raise ValueError("a relayout edit needs a nonnegative offset and two text values")


@dataclass(frozen=True, slots=True)
class ScalarEdit:
    locator: Locator
    old: str
    new: str


def _splice(path: str, text: str, edits: Sequence[TextEdit]) -> tuple[str, tuple[TextEdit, ...]]:
    pieces: list[str] = []
    inverse: list[TextEdit] = []
    cursor = 0
    shift = 0
    for edit in sorted(edits, key=lambda edit: edit.start):
        start, old, new = edit.start, edit.old, edit.new
        end = start + len(old)
        if start < cursor or text[start:end] != old:
            raise _changed(path)
        pieces.extend((text[cursor:start], new))
        inverse.append(TextEdit(start + shift, new, old))
        shift += len(new) - len(old)
        cursor = end
    pieces.append(text[cursor:])
    return "".join(pieces), tuple(inverse)


def _resolve_pointers(
    path: str, spans: Mapping[Locator, tuple[str, int, int]], edits: Sequence[PointerEdit],
) -> list[ScalarEdit]:
    resolved: dict[Locator, ScalarEdit] = {}
    for edit in edits:
        if edit.locator is not None:
            locators = [edit.locator] if edit.locator in spans else []
        elif edit.field == INGESTED_INTO:
            locators = [key for key, (value, _, _) in spans.items() if key and key[0] == INGESTED_INTO and value == edit.old]
        else:
            locators = [key for key in spans if ".".join(map(str, key)) == edit.field]
        if not locators:
            raise _changed(path)
        for locator in locators:
            resolved[locator] = ScalarEdit(locator, edit.old, edit.new)
    return list(resolved.values())


def pointer_declarations(path: str, text: str, edits: Sequence[PointerEdit]) -> list[ScalarEdit]:
    """Resolve each named pointer to the exact YAML scalars used for its governed write proof."""
    if not edits:
        return []
    header = vault._FM_PATTERN.match(text)
    if header is None:
        raise _changed(path)
    return _resolve_pointers(path, record_formats.frontmatter_string_spans(header.group(1)), edits)


def _pointers(
    path: str, text: str, edits: Sequence[PointerEdit], scalars: Sequence[ScalarEdit], restore: Mapping[Locator, TextEdit],
) -> tuple[list[TextEdit], dict[Locator, str]]:
    header = vault._FM_PATTERN.match(text)
    if header is None:
        raise _changed(path)
    block = header.group(1)
    spans = record_formats.frontmatter_string_spans(block)
    resolved = (*scalars, *_resolve_pointers(path, spans, edits))
    changes = {}
    values = {}
    for edit in resolved:
        span = spans.get(edit.locator)
        if span is None or span[0] != edit.old:
            raise _changed(path)
        _, start, end = span
        old = block[start:end]
        recovered = restore.get(edit.locator)
        new = _restored_scalar(old, edit.new, recovered)
        changes[start] = TextEdit(header.start(1) + start, old, _quoted(old, edit.new) if new is None else new)
        values[edit.locator] = edit.new
    return list(changes.values()), values


def _frontmatter_links(path: str, text: str, links: Sequence[LinkEdit]) -> tuple[list[TextEdit], dict[Locator, str]]:
    """The edits for links inside frontmatter values, and the value each touched scalar must read as.

    A link's new text is escaped for its scalar's quoting. A plain scalar cannot escape, so inserted text
    such as `: ` that changes what it means is refused, and the owner quotes the value. Each edit stays at
    its link, where the revert finds it.
    """
    header = vault._FM_PATTERN.match(text)
    if header is None:
        raise _changed(path)
    block, base = header.group(1), header.start(1)
    spans = record_formats.frontmatter_string_spans(block)
    grouped: dict[Locator, list[LinkEdit]] = {}
    for edit in links:
        offset = edit.start - base
        locator = next((key for key, (_, start, end) in spans.items() if start <= offset < end), None)
        if locator is None:
            raise _changed(path)
        grouped.setdefault(locator, []).append(edit)
    edits: list[TextEdit] = []
    values: dict[Locator, str] = {}
    for locator, group in grouped.items():
        value, start, end = spans[locator]
        old = block[start:end]
        raw_links = [base + start + match.start() + len(_OPEN) for match in vault.iter_body_wikilinks(old)]
        read_links = list(vault.iter_body_wikilinks(value))
        style = old[:1]
        new_inner = {
            edit.start: _read_as(path, locator, style, edit.new) if edit.recorded else edit.new for edit in group
        }
        if len(raw_links) != len(read_links) or not new_inner.keys() <= set(raw_links):
            raise _unsafe(path, locator)
        pieces, cursor = [], 0
        for raw_start, match in zip(raw_links, read_links, strict=True):
            pieces.append(value[cursor:match.start() + len(_OPEN)])
            pieces.append(new_inner.get(raw_start, value[match.start() + len(_OPEN):match.end() - len(_CLOSE)]))
            cursor = match.end() - len(_CLOSE)
        pieces.append(value[cursor:])
        values[locator] = "".join(pieces)
        if style and style in "'\"|>":
            if style in "|>" and any("\n" in edit.new for edit in group):
                raise _unsafe(path, locator)
            edits.extend(
                TextEdit(edit.start, edit.old, edit.new if edit.recorded else _escaped(style, edit.new)) for edit in group
            )
        else:
            edits.extend(TextEdit(edit.start, edit.old, edit.new) for edit in group)
    return edits, values


def _misread(text: str, values: Mapping[Locator, str]) -> set[Locator]:
    """The planned scalars that the rewritten frontmatter does not read back as planned."""
    header = vault._FM_PATTERN.match(text)
    try:
        if header is None:
            return set(values)
        vault.parse_frontmatter(text, strict=True)
        spans = record_formats.frontmatter_string_spans(header.group(1))
    except (vault.FrontmatterError, record_formats.FrontmatterSpliceError, vault.yaml.YAMLError):
        return set(values)
    return {locator for locator, value in values.items() if spans.get(locator, (None,))[0] != value}


def _restored_scalar(old: str, value: str, recovered: TextEdit | None) -> str | None:
    if recovered is None or old != recovered.old:
        return None
    try:
        return recovered.new if vault.yaml.safe_load(recovered.new) == value else None
    except vault.yaml.YAMLError:
        return None


def scalar_positions(updated: bytes, inverse: Sequence[TextEdit]) -> list[dict]:
    """Record YAML locators for exact scalar inverses while the after-image is available."""
    text = updated.decode("utf-8")
    header = vault._FM_PATTERN.match(text)
    if header is None:
        return []
    by_offset = {edit.start: edit.old for edit in inverse}
    offset = header.start(1)
    return [
        {"locator": list(locator), "offset": start + offset}
        for locator, (_, start, end) in record_formats.frontmatter_string_spans(header.group(1)).items()
        if by_offset.get(start + offset) == text[start + offset:end + offset]
    ]


def scalar_edits(positions: Sequence, inverse: Sequence) -> dict[Locator, TextEdit]:
    """Read exact inverse scalars keyed by their structural field locators."""
    edits = (TextEdit(**value) for value in inverse)
    by_offset = {edit.start: edit for edit in edits}
    return {tuple(position["locator"]): by_offset[position["offset"]] for position in positions}


def recorded_scalars(audit: dict, previous: str | None) -> dict[Locator, TextEdit]:
    if previous is None:
        return {}
    positions = audit.get("scalar_positions", {}).get(previous, ())
    return scalar_edits(positions, audit["inverse_edits"][previous]) if positions else {}


def recorded_values(audit: dict, previous: str | None) -> dict[Locator, tuple[str, str]]:
    """Each value that the recorded move changed, by its place: as it left it, and as it was before."""
    values = {}
    for locator, edit in recorded_scalars(audit, previous).items():
        try:
            after, before = (vault.yaml.safe_load(text) for text in (edit.old, edit.new))
        except vault.yaml.YAMLError:
            continue
        if isinstance(after, str) and isinstance(before, str):
            values[locator] = after, before
    return values


def restored_values(data: bytes, restore: Mapping[Locator, TextEdit]) -> dict[Locator, str]:
    """The decoded values of still-exact audited scalar spans in a current declaration."""
    if not restore:
        return {}
    header = vault._FM_PATTERN.match(data.decode("utf-8"))
    if header is None:
        return {}
    raw = header.group(1)
    result = {}
    for locator, (_, start, end) in record_formats.frontmatter_string_spans(raw).items():
        prior = restore.get(locator)
        if prior is not None and prior.old == raw[start:end]:
            try:
                value = vault.yaml.safe_load(prior.new)
            except vault.yaml.YAMLError:
                continue
            if isinstance(value, str):
                result[locator] = value
    return result


def page_bytes(
    path: str, data: bytes, *, links: Sequence[LinkEdit], pointers: Sequence[PointerEdit],
    scalars: Sequence[ScalarEdit] = (),
) -> bytes:
    """Apply exact link spans and check each planned pointer's old value before writing it."""
    return prepare(path, data, links=links, pointers=pointers, scalars=scalars)[0]


def prepare(
    path: str, data: bytes, *, links: Sequence[LinkEdit], pointers: Sequence[PointerEdit],
    scalars: Sequence[ScalarEdit] = (), restore: Mapping[Locator, TextEdit] | None = None,
) -> tuple[bytes, tuple[TextEdit, ...]]:
    """Apply the plan and capture the exact inverse edits in the resulting page."""
    if not links and not pointers and not scalars:
        return data, ()
    text = data.decode("utf-8")
    front = [edit for edit in links if edit.region == "frontmatter"]
    if front or pointers or scalars:
        try:
            vault.parse_frontmatter(text, strict=True)
        except vault.FrontmatterError as error:
            raise OpError(
                "RELAYOUT_FRONTMATTER",
                f"{path}: its frontmatter does not read ({error}). Fix it, for example a repeated key, "
                "then run relayout --plan again.",
            ) from error
    edits = [TextEdit(edit.start, edit.old, edit.new) for edit in links if edit.region != "frontmatter"]
    values: dict[Locator, str] = {}
    if pointers or scalars:
        changed, values = _pointers(path, text, pointers, scalars, restore or {})
        edits.extend(changed)
    linked, link_values = _frontmatter_links(path, text, front) if front else ([], {})
    rewritten, inverse = _splice(path, text, [*edits, *linked])
    # Every rewritten frontmatter value must read back as planned.
    misread = _misread(rewritten, {**values, **link_values}) if values or link_values else set()
    if misread:
        raise _unsafe(path, min(misread, key=str))
    return rewritten.encode("utf-8"), inverse


def apply_inverse_plan(path: str, original: bytes, inverse: Sequence[TextEdit]) -> bytes:
    """Recover the forward edits from the journal's exact inverse plan."""
    return _splice(path, original.decode(), forward_edits(inverse))[0].encode()


def forward_edits(inverse: Sequence[TextEdit]) -> tuple[TextEdit, ...]:
    """Restore the original offsets, accounting for the length changes in earlier edits."""
    forward = []
    shift = 0
    for edit in inverse:
        forward.append(TextEdit(edit.start + shift, edit.new, edit.old))
        shift += len(edit.new) - len(edit.old)
    return tuple(forward)

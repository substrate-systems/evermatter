"""Pack symbols: ``@<part id>`` stands for what the target vault assigns to that part.

A symbol takes two places. A manifest value that the manifest schema types as a collection identity
(``references.collection``) and ``capture.method`` take only a symbol. In prose, a wiki link to another part is
written ``[[@<part id>]]``. Resolution replaces each symbol with the identity or path the vault assigned.
"""

from __future__ import annotations

import copy
import re
from collections.abc import Callable, Iterator, Mapping
from typing import Any

from .. import kbdir, vault
from . import yaml_text

PREFIX = "@"
#: A part id and a pack id: lowercase words joined by single hyphens. A format check, not a vocabulary.
SLUG = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
#: The manifest keys that carry a symbol; the manifest schema fixes both names.
_REFERENCE_KEY = "collection"
_METHOD_KEY = "method"


def is_symbol(value: object) -> bool:
    return isinstance(value, str) and value.startswith(PREFIX) and SLUG.match(value[1:]) is not None


def symbol_of(part_id: str) -> str:
    return f"{PREFIX}{part_id}"


def part_id_of(symbol: str) -> str:
    return symbol[len(PREFIX):]


def reference_holders(frontmatter: Mapping[str, Any]) -> Iterator[tuple[str, Mapping[str, Any]]]:
    """Each field spec that may declare ``references``, with its location in the manifest.

    The slots are those of ``structured_collections.declared_references``: a string field, an array of strings,
    and a string property of the objects in an array.
    """
    schema = frontmatter.get("item_schema")
    fields = schema.get("fields") if isinstance(schema, Mapping) else None
    if not isinstance(fields, Mapping):
        return
    for name, spec in fields.items():
        if not isinstance(spec, Mapping):
            continue
        yield f"item_schema.fields.{name}", spec
        items = spec.get("items")
        properties = items.get("properties") if isinstance(items, Mapping) else None
        if isinstance(properties, Mapping):
            for member, child in properties.items():
                if isinstance(child, Mapping):
                    yield f"item_schema.fields.{name}.items.properties.{member}", child


def reference_values(frontmatter: Mapping[str, Any]) -> list[tuple[str, object]]:
    """Every declared ``references.collection`` value, with the location of the field that holds it."""
    found: list[tuple[str, object]] = []
    for location, spec in reference_holders(frontmatter):
        declared = spec.get("references")
        if isinstance(declared, Mapping) and _REFERENCE_KEY in declared:
            found.append((f"{location}.references.{_REFERENCE_KEY}", declared[_REFERENCE_KEY]))
    return found


def method_value(frontmatter: Mapping[str, Any]) -> object | None:
    capture = frontmatter.get("capture")
    return capture.get(_METHOD_KEY) if isinstance(capture, Mapping) else None


def below_managed_root(page: str) -> str:
    """A link target as the managed root's own path: the root's name and a trailing ``.md`` are dropped."""
    parts = page.strip().strip("/").split("/")
    below = kbdir.managed_split_parts(parts, key=str.casefold)
    text = "/".join(parts if below is None else below)
    return text.removesuffix(".md")


def prose_targets(text: str) -> list[tuple[str, tuple[int, int]]]:
    """The page of each wiki link in ``text`` with the span of the link target, code spans skipped."""
    found = []
    for match in vault.find_body_wikilinks(text):
        page, _anchor = vault.split_wikilink_target(match.group(1))
        found.append((page, match.span(1)))
    return found


def document_targets(front: Mapping[str, Any], body: str) -> Iterator[str]:
    for text in (*yaml_text.strings(front), body):
        if "[[" in text:
            for page, _span in prose_targets(text):
                yield page


def map_prose(value: Any, transform: Callable[[str, str], str], where: str = "") -> Any:
    """Rewrite decoded string values before serialisation, preserving types and field names."""
    if isinstance(value, Mapping):
        return {key: map_prose(child, transform, yaml_text.field_path(where, key)) for key, child in value.items()}
    if isinstance(value, list):
        return [map_prose(child, transform, yaml_text.field_path(where, index)) for index, child in enumerate(value)]
    return transform(where, value) if isinstance(value, str) and "[[" in value else value


def resolve_fields(front: Mapping[str, Any], links: Mapping[str, str]) -> dict[str, Any]:
    return map_prose(front, lambda _where, text: resolve_prose(text, links))


def resolve_prose(text: str, links: Mapping[str, str]) -> str:
    """``text`` with each ``[[@id]]`` link target replaced by ``links[id]``; the anchor and the alias stay."""
    pieces: list[str] = []
    at = 0
    for match in vault.find_body_wikilinks(text):  # one pass: rebuilding the text for each link costs the text's length per link
        page, anchor = vault.split_wikilink_target(match.group(1))
        if is_symbol(page) and part_id_of(page) in links:
            start, end = match.span(1)
            pieces.extend((text[at:start], links[part_id_of(page)], anchor))
            at = end
    pieces.append(text[at:])
    return "".join(pieces)


def symbolise_prose(text: str, part_of: Callable[[str], str | None]) -> tuple[str, list[tuple[int, str]]]:
    """``text`` with each link to a selected part written ``[[@id]]``, and each other link as ``(line, target)``.

    ``part_of`` gives the part id that a link target names, or None. The anchor and the alias stay. A link that
    names no selected part stays as written, because it cannot travel; the caller refuses the pack for it.
    """
    outside: list[tuple[int, str]] = []
    for match in reversed(vault.find_body_wikilinks(text)):
        page, anchor = vault.split_wikilink_target(match.group(1))
        part_id = part_of(page)
        if part_id is None:
            outside.append((text.count("\n", 0, match.start()) + 1, page))
            continue
        start, end = match.span(1)
        text = f"{text[:start]}{symbol_of(part_id)}{anchor}{text[end:]}"
    return text, outside[::-1]


def symbolise_manifest(
    frontmatter: Mapping[str, Any], identity_of: Callable[[str], str | None], method_of: Callable[[str], str | None],
) -> tuple[dict[str, Any], list[tuple[str, str]]]:
    """A copy of a manifest's frontmatter with each reference and capture method written as a symbol.

    ``identity_of`` and ``method_of`` give the part id that a value names, or None. A value that names no selected
    part stays as written and comes back as ``(location, value)``.
    """
    symbolised = copy.deepcopy(dict(frontmatter))
    outside: list[tuple[str, str]] = []
    for location, spec in reference_holders(symbolised):
        declared = spec.get("references")
        if isinstance(declared, dict) and isinstance(declared.get(_REFERENCE_KEY), str):
            part_id = identity_of(declared[_REFERENCE_KEY])
            if part_id is None:
                outside.append((f"{location}.references.{_REFERENCE_KEY}", declared[_REFERENCE_KEY]))
            else:
                declared[_REFERENCE_KEY] = symbol_of(part_id)
    capture = symbolised.get("capture")
    if isinstance(capture, dict) and isinstance(capture.get(_METHOD_KEY), str):
        part_id = method_of(capture[_METHOD_KEY])
        if part_id is None:
            outside.append((f"capture.{_METHOD_KEY}", capture[_METHOD_KEY]))
        else:
            capture[_METHOD_KEY] = symbol_of(part_id)
    return symbolised, outside


def resolve_manifest(
    frontmatter: Mapping[str, Any], identities: Mapping[str, str], methods: Mapping[str, str],
    links: Mapping[str, str], *, leave_out: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """A copy of a manifest's frontmatter with each symbol replaced by what the vault assigned.

    A reference symbol becomes the target collection's identity and a method symbol becomes a wiki link to the skill
    page. ``leave_out`` names the part ids whose references are dropped, which is how install creates a collection
    in a reference cycle without the references that close the cycle.
    """
    resolved = resolve_fields(frontmatter, links)
    for _location, spec in reference_holders(resolved):
        declared = spec.get("references")
        if not isinstance(declared, dict) or _REFERENCE_KEY not in declared:
            continue
        part_id = part_id_of(str(declared[_REFERENCE_KEY]))
        if part_id in leave_out:
            del spec["references"]
        elif part_id in identities:
            declared[_REFERENCE_KEY] = identities[part_id]
    capture = resolved.get("capture")
    if isinstance(capture, dict) and is_symbol(capture.get(_METHOD_KEY)):
        capture[_METHOD_KEY] = methods.get(part_id_of(capture[_METHOD_KEY]), capture[_METHOD_KEY])
    return resolved


def render_document(frontmatter: Mapping[str, Any], body: str, links: Mapping[str, str]) -> str:
    """A page's text from its frontmatter and body, with each ``[[@id]]`` link resolved through ``links``.

    The frontmatter is serialised again rather than edited as text: it is YAML, so no pattern can tell a symbol
    from prose that quotes one.
    """
    block = yaml_text.dump(frontmatter).rstrip("\n")
    return vault.render_frontmatter_document(block, resolve_prose(body, links), blank_line=True)

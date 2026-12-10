"""What export checks in the text it would write (design D11; task 4.2): findings that refuse, findings that are listed.

A refused finding stops the export. A listed finding has an id, and the export writes only when the caller accepts every
listed id. The checks read exported text and the vault's own person and organisation pages, never rows.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from linkify_it import LinkifyIt

from .. import (
    entity_recurrence,
    kbdir,
    markdown_regions,
    name_mentions,
    owner_identity,
    semantic_contract,
    vault,
)

REFUSED, LISTED = "refused", "listed"

#: What the checks leave unread, said in every export result. The first four are the design's; the rest are the limits of
#: the path, vocabulary and link checks, so a reader does not take them for more than they are.
NOT_COVERED = (
    "code, HTML, image text and headings are not read for names",
    "a name that two pages of this vault share matches neither of them",
    "the names of pages marked name_mentions: skip are not matched",
    "a personal detail that matches no page of this vault is not found",
    "YAML keys are not read, and a host path is found only when it is this vault's own root or starts with a drive letter",
    "a collection part is checked for the relations its link fields use, and for no other vocabulary key",
    "a collection identity is found only in references.collection, and a page link only in a body",
)

# A drive-absolute Windows path: the grammar (a drive letter, a colon, a separator) is fixed by the operating system, and the
# lookbehind keeps a URL scheme such as `http://` from matching.
_DRIVE_PATH = re.compile(r"(?<![A-Za-z0-9])[A-Za-z]:[\\/]")


@dataclass(frozen=True, slots=True)
class Text:
    """One string that the export writes: the part it belongs to, where it sits in that part, and its value."""

    part: str
    where: str
    value: str


@dataclass(frozen=True, slots=True)
class Finding:
    effect: str
    kind: str
    part: str
    where: str
    found: str
    fix: str
    #: How often the same finding repeats in the part, so one name that appears often is one finding to accept.
    occurrences: int = 1
    #: What the matched name belongs to (a page title), for a name finding.
    of: str | None = None

    @property
    def id(self) -> str:
        """A listed finding's id: the same text gives the same id on every call, so a caller can accept it on the next."""
        digest = hashlib.sha256("\0".join((self.kind, self.part, self.found)).encode()).hexdigest()
        return f"L-{digest[:8]}"

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"kind": self.kind, "part": self.part, "where": self.where, "found": self.found, "fix": self.fix}
        if self.effect == LISTED:
            out = {"id": self.id, **out}
        if self.occurrences > 1:
            out["occurrences"] = self.occurrences
        if self.of is not None:
            out["of"] = self.of
        return out


@dataclass(frozen=True, slots=True)
class NameCheck:
    """The names of the pages whose entity type carries `self_identity`, and what the owner check could say."""

    owner_state: str
    owner_path: str | None
    index: name_mentions.NameIndex
    #: A page's path to the name it answers to first, for a finding that says whose name it found.
    called: Mapping[str, str]


def name_check(root: Path) -> NameCheck:
    """Index the names of the self-identity pages with the matcher the graph uses, so both read one set of names."""
    root = Path(root)
    types = semantic_contract.entity_type_registry(root)
    pages = {
        path: front for path, front in _entity_pages(root, types)
        if types.carries_self_mark(str(front.get("entity_type") or ""))
    }
    owner = owner_identity.resolve(root)
    return NameCheck(
        owner.state,
        owner.pages[0].path if owner.state == owner_identity.IDENTIFIED else None,
        name_mentions.index_frontmatter(root, pages.items()),
        {path: Path(path).stem for path in pages},
    )


def _entity_pages(root: Path, types: Any) -> Iterator[tuple[str, Mapping[str, Any]]]:
    """The frontmatter of each page in the folders of the types that carry `self_identity`: the only names the check reads."""
    prefix = entity_recurrence.entities_prefix()
    for folder in sorted({item.folder for item in types.active_definitions if item.self_identity}):
        for page in sorted((root / prefix / folder).rglob("*.md")):
            try:
                text, _guard = vault.read_guarded_text(root, page)
            except (OSError, UnicodeError, vault.PathGuardError):
                continue
            yield page.relative_to(root).as_posix(), vault.parse_frontmatter(text)[0]


def frontmatter_texts(part: str, front: Mapping[str, Any]) -> Iterator[Text]:
    """Every string value of a frontmatter, with its place as a dotted field path."""
    yield from _strings(part, front, "")


def _strings(part: str, node: object, where: str) -> Iterator[Text]:
    if isinstance(node, str):
        yield Text(part, where, node)
    elif isinstance(node, Mapping):
        for key, child in node.items():
            yield from _strings(part, child, f"{where}.{key}" if where else str(key))
    elif isinstance(node, (list, tuple)):
        for index, child in enumerate(node):
            yield from _strings(part, child, f"{where}[{index}]")


def check_texts(root: Path, texts: list[Text], names: NameCheck) -> list[Finding]:
    """The path, URL and name findings of every text, one per kind, part and found value."""
    found: dict[tuple[str, str, str], Finding] = {}
    links = LinkifyIt()  # one matcher for the call: building one compiles its patterns

    def add(finding: Finding) -> None:
        key = (finding.kind, finding.part, finding.found)
        held = found.get(key)
        found[key] = finding if held is None else replace(held, occurrences=held.occurrences + 1)

    for text in texts:
        for offset, path in _paths(root, text.value):
            add(Finding(REFUSED, "vault_path", text.part, _place(text, offset), path,
                        "Remove the path, or name the place without its location in the vault."))
        for match in links.match(text.value) or ():
            add(Finding(LISTED, "url", text.part, _place(text, match.index), match.url,
                        "Accept it when the pack may carry this address, or remove it."))
        for mention in _mentions(text.value, names):
            owner = mention.path == names.owner_path
            add(Finding(
                REFUSED if owner else LISTED, "owner_name" if owner else "name", text.part, _place(text, mention.start), mention.written,
                "Replace the owner's name with a neutral example, or remove it." if owner else
                "Accept it when the pack may carry this person or organisation, or replace it with a neutral example.",
                of=names.called.get(mention.path),
            ))
    return list(found.values())


def _place(text: Text, offset: int) -> str:
    """Where a finding sits: the field, and the line when the value is the body or holds several lines."""
    if text.where != "body" and "\n" not in text.value.strip("\n"):  # nosemgrep: ep-lexical-intent -- body is an export location label, and the newline check chooses its display format.
        return text.where
    return f"{text.where} line {text.value.count(chr(10), 0, max(offset, 0)) + 1}"


def _paths(root: Path, value: str) -> Iterator[tuple[int, str]]:
    """The vault paths in a text, each with its offset: the managed root's name, this vault's own root, a drive-absolute path."""
    lowered = value.casefold()
    prefix = kbdir.managed_join("")
    if prefix and (at := lowered.find(prefix.casefold())) >= 0:
        yield at, prefix
    for spelling in sorted({str(root), str(Path(root).resolve())}):
        if (at := value.find(spelling)) >= 0:
            yield at, spelling
    if match := _DRIVE_PATH.search(value):
        yield match.start(), value[match.start():match.start() + 3]


def _mentions(value: str, names: NameCheck) -> list[name_mentions.Mention]:
    if not names.index.owners:
        return []
    # Most strings of a manifest name nobody, so the cheap pass over the whole text comes before the markdown parse.
    if not name_mentions.find_mentions(value, names.index, ()):
        return []
    try:
        mask = name_mentions.prose_regions(value).mask
    except markdown_regions.MarkdownPositionError:
        mask = ()
    return name_mentions.find_mentions(value, names.index, mask)


def owner_unchecked(names: NameCheck) -> Finding | None:
    """The listed finding for an owner page that could not be named: the owner's own name was not checked."""
    if names.owner_state == owner_identity.IDENTIFIED:
        return None
    return Finding(LISTED, "owner_unchecked", "pack.yaml", "owner page", names.owner_state,
                   f"The owner page is {names.owner_state}, so the owner's own name was not checked. Accept it after you read every exported text for the owner's name.")


# --- literals a saved view filters on -------------------------------------------------------------------------------------


def view_literals(part: str, front: Mapping[str, Any]) -> list[Finding]:
    """Each literal that a saved view filters on, in either view form: `{column, op, value}` nodes and `{column: literal}`."""
    views = front.get("views")
    return [
        Finding(LISTED, "view_literal", part, where, str(literal),
                "Accept it when the pack may carry this value, or replace it with one that any user could use.")
        for where, literal in _literals(views, "views")
    ]


def _literals(node: object, where: str) -> Iterator[tuple[str, object]]:
    if isinstance(node, Mapping):
        if "value" in node and ("op" in node or "column" in node):
            yield from _scalars(node["value"], f"{where}.value")
        for key, child in node.items():
            if key == "filters" and isinstance(child, Mapping):
                for column, literal in child.items():
                    yield from _scalars(literal, f"{where}.filters.{column}")
            elif key in ("date_from", "date_to"):
                yield from _scalars(child, f"{where}.{key}")
            else:
                yield from _literals(child, f"{where}.{key}")
    elif isinstance(node, (list, tuple)):
        for index, child in enumerate(node):
            yield from _literals(child, f"{where}[{index}]")


def _scalars(value: object, where: str) -> Iterator[tuple[str, object]]:
    if isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            yield from _scalars(item, f"{where}[{index}]")
    elif isinstance(value, (str, int, float)):
        yield where, value

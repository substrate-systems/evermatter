"""What export checks in the text it would write (design D11; task 4.2): findings that refuse, findings that are listed.

A refused finding stops the export. A listed finding has an id, and the export writes only when the caller accepts every
listed id. The checks read exported text, the identified owner page and published name spellings.
"""

from __future__ import annotations

import datetime
import hashlib
import html
import re
import unicodedata
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any
from urllib import parse

from linkify_it import LinkifyIt

from .. import (
    activation_conventions,
    entity_recurrence,
    epistemic_graph,
    freshness,
    kbdir,
    markdown_regions,
    name_mentions,
    owner_identity,
    page_fields,
    semantic_contract,
    vault,
    working_set_index,
    working_set_runtime,
)
from . import yaml_text

REFUSED, LISTED = "refused", "listed"

#: What the checks leave unread, said in every export result. The first four are the design's; the rest are the limits of
#: the path, vocabulary and link checks, so a reader does not take them for more than they are.
NOT_COVERED = (
    "image text is not read for names",
    "other people's names in code, HTML or headings are not checked",
    "other people's names shared by several pages or excluded from the name index are not matched",
    "a personal detail that matches no page of this vault is not found",
    "a host path is found only when it is this vault's own root or starts with a drive letter",
    "a folder path inside the vault is found only when it starts with the managed root's name, so a vault without one has none found",
    "a collection part is checked for the relations its link fields use, and for no other vocabulary key",
    "a rule that withholds a part from an audience is not read; only the part's own sensitivity mark is listed",
    "a name written with a letter that has no accent decomposition (such as ł, ø or đ) in its plain-letter spelling, a name in a script without spaces, and a name in reversed order ('Smith, Alice') are not matched",
    "a name with an invisible character inside it, such as a soft hyphen, is not matched",
    "the owner's one-word name or alias is matched in the case it is registered in, and a name of two words or more in any case",
    "the check finds collection identities in references.collection and page links in the body and frontmatter values",
)

# A drive-absolute Windows path: the grammar (a drive letter, a colon, a separator) is fixed by the operating system, and the
# lookbehind keeps a URL scheme such as `http://` from matching.
_DRIVE_PATH = re.compile(r"(?<![A-Za-z0-9])[A-Za-z]:[\\/]")

# Bound both indexed seeks and name facts read, even for a long pack or a common alias. A run-together name can end its first
# word anywhere in a token, so every prefix is a seek: one skill of a few hundred words yields thousands. The cap fits a pack
# of full-length skills; each prefix costs a few index seeks, so the check stays well under a second at the cap.
_MAX_NAME_PREFIXES = 65_536
_MAX_PATHS_PER_PREFIX = 16
_MAX_NAME_PAGES = 128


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
    owner_index: name_mentions.NameIndex
    index: name_mentions.NameIndex | None
    index_complete: bool


def name_check(root: Path, texts: list[Text]) -> NameCheck:
    """Read the owner's names directly and look up candidate names in published indexes."""
    root = Path(root)
    owner = owner_identity.resolve(root)
    index, complete = _indexed_names(root, texts)
    empty = name_mentions.index_spellings(())
    if owner.state != owner_identity.IDENTIFIED:
        return NameCheck(owner.state, None, empty, index, complete)
    page = owner.pages[0]
    try:
        raw, _ = vault.read_guarded_bytes(root, root / page.path)
        front = yaml_text.frontmatter(raw.decode("utf-8"), strict=True)[0]
        if not any(front.get(field) is True for field in page_fields.identity_fields(root)):
            return NameCheck(owner_identity.UNKNOWN, None, empty, index, complete)
    except (OSError, UnicodeError, vault.PathGuardError, vault.FrontmatterError, vault.VaultPathError):
        return NameCheck(owner_identity.UNKNOWN, None, empty, index, complete)
    current_title = vault.display_title_from_bytes(raw, page.path)
    names = (page.title, current_title or "", Path(page.path).stem, *entity_recurrence.alias_values(front.get("aliases")))
    owner_index = name_mentions.index_spellings(((page.path, names),))
    return NameCheck(owner.state, page.path, owner_index, index, complete)


def _name_prefixes(value: str) -> Iterator[str]:
    """The published index seeks a whole first word. A joined name can end that word anywhere in a token."""
    for variant in _variants(value):
        for spelling in dict.fromkeys((variant, _as_words(variant))):
            for word in name_mentions.lookup_words(spelling):
                if parts := working_set_index.normalize(word).split():
                    for end in range(1, len(parts[0]) + 1):
                        yield parts[0][:end]


def _indexed_names(root: Path, texts: list[Text]) -> tuple[name_mentions.NameIndex | None, bool]:
    checkpoint = freshness.live_recall_checkpoint(root, "kb")
    if checkpoint is None:
        return None, False
    prefixes: set[str] = set()
    reached_end = False
    for prefix in (prefix for text in texts for prefix in _name_prefixes(text.value)):
        if prefix not in prefixes and len(prefixes) == _MAX_NAME_PREFIXES:
            break
        prefixes.add(prefix)
    else:
        reached_end = True
    convention = activation_conventions.load_conventions(root)
    paths, complete = working_set_index.WorkingSetIndex(root).paths_for_name_prefixes(
        prefixes, stamp=working_set_runtime.name_lookup_stamp(checkpoint), conventions_hash=convention.conventions_hash,
        limit=_MAX_PATHS_PER_PREFIX,
    )
    entity_prefix = entity_recurrence.entities_prefix()
    candidates = sorted(path for path in paths if path.startswith(entity_prefix))
    types = semantic_contract.entity_type_registry(root)
    index = (epistemic_graph.published_entity_name_index(root, candidates[:_MAX_NAME_PAGES], types)
             if candidates else name_mentions.index_spellings(()))
    skipped = convention.conventions.skip_folders
    # A vault can exclude entity pages from activation even while the graph keeps their names.
    entity_folders = {part for definition in types.active_definitions for part in Path(definition.folder).parts}
    entity_folders.add(Path(entity_prefix).name)
    exclusions = skipped - activation_conventions.shipped_conventions().conventions.skip_folders
    coverage = not (entity_folders & skipped or exclusions or convention.findings)
    return index, (index is not None and reached_end and complete and len(candidates) <= _MAX_NAME_PAGES
                   and coverage and freshness.recall_checkpoint_is_current(root, "kb", checkpoint))


def frontmatter_texts(part: str, front: Mapping[str, Any]) -> Iterator[Text]:
    """Every string value of a frontmatter, with its place as a dotted field path."""
    yield from _strings(part, front, "")


def _strings(part: str, node: object, where: str) -> Iterator[Text]:
    if isinstance(node, str):
        yield Text(part, where, node)
    elif isinstance(node, Mapping):
        for key, child in node.items():
            here = yaml_text.field_path(where, str(key))
            # A field, view or vocabulary key is where a personal name most often sits in a manifest, so keys are read too.
            yield Text(part, here, str(key))
            yield from _strings(part, child, here)
    elif isinstance(node, (list, tuple)):
        for index, child in enumerate(node):
            yield from _strings(part, child, yaml_text.field_path(where, index))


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
        for mention in _name_matches(text.value, names.owner_index, owner=True):
            add(Finding(REFUSED, "owner_name", text.part, _place(text, mention.start), mention.written,
                        "Replace the owner's name with a neutral example, or remove it.", of=Path(mention.path).stem))
        for mention in _name_matches(text.value, names.index):
            if mention.path != names.owner_path:
                add(Finding(LISTED, "name", text.part, _place(text, mention.start), mention.written,
                            "Accept it when the pack may carry this person or organisation, or replace it with a neutral example.",
                            of=Path(mention.path).stem))
    return list(found.values())


def _variants(value: str) -> list[str]:
    """``value`` and, when it differs, ``value`` as a reader of the page sees it: percent escapes and HTML entities decoded, composed form.

    A link target or an entity writes a name that prose spells plainly, and a name may carry combining marks in a decomposed form.
    """
    seen = unicodedata.normalize("NFC", html.unescape(parse.unquote(value)))
    return [value] if seen == value else [value, seen]


def _as_words(value: str) -> str:
    """``value`` with every character that is not a letter, a digit or whitespace read as a space, and every whitespace as a space.

    One character stays one character, so an offset in the result is an offset in ``value``. A name that a path, a slug, a dotted
    file name, a possessive, an address or a line break joins is then read as the words that it is; the name matcher splits on
    whitespace only and never spans a line, so a list of joiners could never be complete.
    """
    return "".join(character if character.isalnum() else " " for character in value)


def _name_matches(value: str, index: name_mentions.NameIndex | None, *, owner: bool = False) -> Iterator[name_mentions.Mention]:
    """Count a name once when more than one spelling finds it at the same place."""
    if index is None or not index.owners:
        return

    def find(text: str) -> list[name_mentions.Mention]:
        return name_mentions.find_mentions(text, index, ()) if owner else _mentions(text, index)

    seen: set[tuple[str, int]] = set()
    for variant in _variants(value):
        for mention in _spaced(variant, find) + _run_together(variant, index):
            key = (mention.path, mention.start)
            if key not in seen:
                seen.add(key)
                yield mention


def _spaced(value: str, find: Callable[[str], list[name_mentions.Mention]]) -> list[name_mentions.Mention]:
    """The mentions in ``value`` and in ``value`` read as words, each reported as written."""
    found = {mention.start: mention for mention in find(value)}
    spaced = _as_words(value)
    if spaced != value:
        for mention in find(spaced):
            found.setdefault(mention.start, replace(mention, written=value[mention.start:mention.end]))
    return sorted(found.values(), key=lambda mention: mention.start)


def _squash(value: str) -> tuple[str, list[int]]:
    """``value`` with only its letters and digits, case- and accent-folded, and the offset in ``value`` of each kept character.

    The name index keeps a name's own punctuation (a hyphen, an apostrophe), so a name is matched in this form on both sides.
    """
    kept: list[str] = []
    places: list[int] = []
    for at, character in enumerate(value):
        for part in unicodedata.normalize("NFKD", character):
            if part.isalnum() and unicodedata.category(part) != "Mn":
                folded = part.casefold()
                kept.append(folded)
                places.extend([at] * len(folded))
    return "".join(kept), places


def _run_together(value: str, index: name_mentions.NameIndex | None) -> list[name_mentions.Mention]:
    """The mentions of a name of two words or more that nothing separates, such as ``AliceSmith`` or ``alice+smith``.

    Both sides keep only their letters and digits, case-folded; a hit maps back to its span in ``value``. A one-word name is
    left to the word matcher, because a short word hides inside longer ones.
    """
    if index is None or not index.owners:
        return []
    squashed, places = _squash(value)
    found: list[name_mentions.Mention] = []
    for key, paths in index.owners.items():
        words = key.split()
        target = _squash(key)[0]
        if len(words) < 2 or len(paths) != 1 or not target:
            continue
        at = squashed.find(target)
        while at >= 0:
            start, end = places[at], places[at + len(target) - 1] + 1
            found.append(name_mentions.Mention(paths[0], start, end, value[start:end], len(words), key))
            at = squashed.find(target, at + len(target))
    return found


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


def _mentions(value: str, index: name_mentions.NameIndex | None) -> list[name_mentions.Mention]:
    if index is None or not index.owners:
        return []
    # Most strings of a manifest name nobody, so the cheap pass over the whole text comes before the markdown parse.
    if not name_mentions.find_mentions(value, index, ()):
        return []
    try:
        mask = name_mentions.prose_regions(value).mask
    except markdown_regions.MarkdownPositionError:
        mask = ()
    return name_mentions.find_mentions(value, index, mask)


def owner_unchecked(names: NameCheck) -> Finding | None:
    """The listed finding for an owner page that could not be named: the owner's own name was not checked."""
    if names.owner_state == owner_identity.IDENTIFIED:
        if names.index_complete:
            return None
        return Finding(LISTED, "names_unchecked", "pack.yaml", "name index", "incomplete",
                       "The indexed name check could not finish. Read every exported text for other people's names before accepting.")
    indexed = " The indexed name check was also incomplete." if not names.index_complete else ""
    return Finding(LISTED, "owner_unchecked", "pack.yaml", "owner page", names.owner_state,
                   f"The owner page is {names.owner_state}, so the owner's name was not checked.{indexed} Read every exported text for names before accepting.")


# --- literals a saved view filters on -------------------------------------------------------------------------------------


# The page field that marks a page as sensitive; the schema fixes this key, and its classes are the vault's own vocabulary.
SENSITIVITY_FIELD = "sensitivity"


def sensitivity_marks(part: str, front: Mapping[str, Any]) -> list[Finding]:
    """A listed finding for a part whose frontmatter marks it sensitive: the zip keeps that mark, and the owner decides."""
    marked = front.get(SENSITIVITY_FIELD)
    if not marked:
        return []
    shown = ", ".join(str(item) for item in marked) if isinstance(marked, (list, tuple)) else str(marked)
    return [Finding(LISTED, "sensitivity", part, SENSITIVITY_FIELD, shown,
                    "Accept it when the pack may carry this part and its sensitivity mark, or leave the part out.")]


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
    elif isinstance(value, (str, int, float, datetime.date)):  # a YAML date is a literal that a view filters on as much as a string
        yield where, value

"""A vault skill as the MCP skills extension serves it, or the reason it cannot serve it exactly.

The extension and the audit share the checks on the page. Only the extension reads and digests each supporting file.
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
import threading
from collections import OrderedDict
from collections.abc import Iterable
from datetime import date
from pathlib import Path
from typing import Any, NamedTuple

import yaml

from . import request_budget, reserved_paths, skill_files, vault
from .governance import scrubber

#: Why a skill cannot be served exactly. A closed set that `serve` decides and the audit words for the owner.
NO_JSON = "no_json"
KEY_COLLISION = "key_collision"
CREDENTIAL = "credential"
LONG_KEY = "long_key"
UNREADABLE = "unreadable"
FRONTMATTER_LIMIT = "frontmatter_limit"

#: YAML refuses an implicit key whose text, as written, passes 1,024 characters, and the served front matter writes
#: every key as one: a longer key makes the served page unreadable to every YAML reader.
KEY_MAX_CHARS = 1024


class Page(NamedTuple):
    """A skill page as it is served: the front matter it is written with, the front matter the list carries, and its body."""

    head: str
    frontmatter: dict[str, Any]
    body: str


class Skill(NamedTuple):
    """A skill as it is served: its page, and the digest and length of each file's served bytes in the order asked."""

    page: Page
    digests: tuple[tuple[str, int], ...]


class Withheld(NamedTuple):
    """Why a skill is withheld: one of the reasons above and, for an unreadable file, its path in the skill's folder."""

    reason: str
    path: str | None = None


class _KeyCollision(ValueError):
    """Two front-matter keys would become one JSON entry."""


def serve(root: Path, skill_path: str, files: Iterable[skill_files.FolderFile]) -> Skill | Withheld:
    """The skill whose page is at `skill_path`, with `files` from its folder, as served, or why it is withheld."""
    served = serve_page(root, skill_path)
    if isinstance(served, Withheld):
        return served
    digests = []
    for file in files:
        request_budget.checkpoint()
        digested = file_digest(root, file)
        if digested is None:
            return Withheld(UNREADABLE, file.path)
        digests.append(digested)
    return Skill(served, tuple(digests))


def serve_page(root: Path, skill_path: str) -> Page | Withheld:
    """Read the skill page and check whether its front matter can be served."""
    checked = _checked(root, skill_path)
    if isinstance(checked, Withheld):
        return checked
    head, frontmatter, body = checked
    return Page(head, frontmatter, scrubber.scrub_text(body)[0])


def check_page(root: Path, skill_path: str) -> dict[str, Any] | Withheld:
    """The front matter that `serve_page` would serve, or why it is withheld, without scrubbing the body it never reads."""
    checked = _checked(root, skill_path)
    return checked if isinstance(checked, Withheld) else checked[1]


def _checked(root: Path, skill_path: str) -> tuple[str, dict[str, Any], str] | Withheld:
    raw = read(root, skill_path)
    page = None if raw is None else text(raw)
    if page is None:
        return Withheld(UNREADABLE, skill_path.rpartition("/")[2])
    return _page(page)


def _page(page: str) -> tuple[str, dict[str, Any], str] | Withheld:
    """The served head and front matter with the unscrubbed body, or why it is withheld, before any file is read."""
    try:
        # A permissive YAML mapping can discard a duplicate key before JSON conversion sees it.
        parsed, body, original_head = vault.parse_frontmatter(page, strict=True, skill_header=True)
        if original_head is not None and scrubber.scrub_text(original_head)[1]:
            return Withheld(CREDENTIAL)
        frontmatter = _json_safe(parsed)
        head = _served_frontmatter(frontmatter)
        # The scrubber reads a labelled secret, such as `password: ...`, only beside a bare key, and the head quotes
        # every key. No line is folded, so a label and its value stay on one line.
        bare = yaml.safe_dump(frontmatter, allow_unicode=True, sort_keys=False, width=sys.maxsize)
        long_key = _long_key(frontmatter)
    except vault.FrontmatterError as error:
        if error.code == "FRONTMATTER_WORK_LIMIT":
            return Withheld(FRONTMATTER_LIMIT)
        return Withheld(KEY_COLLISION if error.code == "DUPLICATE_FRONTMATTER_KEY" else NO_JSON)
    except _KeyCollision:
        return Withheld(KEY_COLLISION)
    except (ValueError, TypeError, RecursionError):
        # A NaN or infinite float has no JSON spelling, a binary key has no text, and an anchor that refers to itself
        # never ends: this skill drops out alone, not the whole list.
        return Withheld(NO_JSON)
    if scrubber.scrub_text(head)[0] != head or scrubber.scrub_text(bare)[0] != bare:
        # The page was scrubbed as written, and a YAML escape such as `\x41` spells a credential only once decoded.
        # A scrubbed head would no longer match the list, so the skill is withheld, which keeps it out of the list too.
        return Withheld(CREDENTIAL)
    if long_key:
        return Withheld(LONG_KEY)
    return head, frontmatter, body


def _long_key(value: Any) -> bool:
    """Whether a map at any depth has a key whose written text passes `KEY_MAX_CHARS`."""
    if isinstance(value, dict):
        return any(len(_yaml_json(key)) > KEY_MAX_CHARS or _long_key(item) for key, item in value.items())
    if isinstance(value, list):
        return any(_long_key(item) for item in value)
    return False


#: The characters YAML does not take raw or reads as a line break (YAML 1.2.2, sections 5.1 and 5.4; YAML 1.1 adds
#: U+0085): a closed set the specification fixes. JSON leaves them raw, so they are escaped inside its strings.
_YAML_UNSAFE = re.compile(f"[{vault.SKILL_HEADER_UNSAFE}]")


def _yaml_json(value: Any) -> str:
    """A value as JSON that every YAML reader reads back unchanged. Escaping all non-ASCII would split a character
    past U+FFFF into a surrogate pair, which libyaml refuses, so only the unsafe set is escaped."""
    return _YAML_UNSAFE.sub(lambda match: f"\\u{ord(match.group()):04x}", _json_text(value))


def _json_text(value: Any) -> str:
    """`json.dumps`, except that a float's mantissa always has a dot: YAML 1.1 reads `1e-07` as text, `1.0e-07` as the
    number, and JSON reads both as the number. `json.dumps` has no hook for floats, so maps and lists are walked here."""
    if isinstance(value, dict):
        return "{" + ", ".join(f"{_json_text(key)}: {_json_text(item)}" for key, item in value.items()) + "}"
    if isinstance(value, list):
        return "[" + ", ".join(_json_text(item) for item in value) + "]"
    written = json.dumps(value, ensure_ascii=False, allow_nan=False)
    if isinstance(value, float):
        mantissa, exponent, power = written.partition("e")
        if exponent and "." not in mantissa:
            return f"{mantissa}.0e{power}"
    return written


def _served_frontmatter(frontmatter: dict[str, Any]) -> str:
    """The served page's frontmatter, written from the listed values, each as JSON.

    The client reads the served `SKILL.md` and compares its frontmatter with the list field by field, and YAML readers
    differ: a YAML 1.1 reader takes an unquoted `2026-03-14T08:30:00Z` as a date and `yes` as true, the 1.2 core
    schema takes both as text. A JSON value reads the same in all of them, so the check holds whatever the client's
    reader.
    """
    # Keys too: a bare `on` is a boolean to YAML 1.1.
    lines = [f"{_yaml_json(key)}: {_yaml_json(value)}" for key, value in frontmatter.items()]
    return "---\n" + "\n".join(lines) + "\n---\n"


def _json_safe(value: Any) -> Any:
    """A frontmatter value as JSON carries it: a date is its ISO text, and every map key is text.

    The vault's YAML 1.1 reader makes a date of a key such as `2026-03-14:`, and `json.dumps` converts values only,
    never keys, so the keys are converted here.
    """
    if isinstance(value, dict):
        encoded = {}
        for key, item in value.items():
            name = _json_key(key)
            if name in encoded:
                # YAML keys of different types can share one JSON spelling.
                raise _KeyCollision
            encoded[name] = _json_safe(item)
        return encoded
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    if value is None or isinstance(value, (str, bool, int, float)):
        return value
    if isinstance(value, date):
        return value.isoformat()
    raise TypeError("front matter value has no JSON spelling")


def _json_key(key: Any) -> str:
    if isinstance(key, str):
        return key
    return key.isoformat() if isinstance(key, date) else json.dumps(key, allow_nan=False)


def text(raw: bytes) -> str | None:
    """The bytes as UTF-8 text, or None when they are not text."""
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return None


def served_bytes(raw: bytes) -> bytes:
    """A file as it is served: text goes through the credential scrubber that every other read passes, bytes that are no text do not."""
    decoded = text(raw)
    if decoded is None:
        return raw
    cleaned, _hit = scrubber.scrub_text(decoded)
    return raw if cleaned == decoded else cleaned.encode("utf-8")


def resource_digest(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def read(root: Path, ref: str) -> bytes | None:
    """Read through the vault's file layer. Let the caller retry a changed file."""
    try:
        return reserved_paths.read_generic_bytes(root, ref).data
    except reserved_paths.ReservedPathLeafError as error:
        if error.code in reserved_paths.CHANGE_CODES:
            raise
        return None


_CACHE_MAX = 4096
_LOCK = threading.Lock()
#: `(root, ref) -> (size on disk, modified, digest of the served bytes, length of the served bytes)`. The least recently
#: used entry leaves first, so a list of more files than the cache holds no longer drops every digest at once.
_DIGESTS: OrderedDict[tuple[str, str], tuple[int, float, str, int]] = OrderedDict()


def forget_file_digest(root: Path, ref: str) -> None:
    """Drop a digest when a resource read finds different bytes under the same file metadata."""
    with _LOCK:
        _DIGESTS.pop((str(root), ref), None)


def file_digest(root: Path, file: skill_files.FolderFile) -> tuple[str, int] | None:
    """The digest and length of a file's served bytes, read again only when its size or modification time moved; None
    when the file layer will not read the file."""
    key = (str(root), file.ref)
    with _LOCK:
        known = _DIGESTS.get(key)
        if known is not None:
            _DIGESTS.move_to_end(key)
    if known is not None and known[:2] == (file.size, file.modified):
        return known[2], known[3]
    raw = read(root, file.ref)
    if raw is None:
        return None
    data = served_bytes(raw)
    digest = resource_digest(data)
    with _LOCK:
        _DIGESTS[key] = (file.size, file.modified, digest, len(data))
        _DIGESTS.move_to_end(key)
        if len(_DIGESTS) > _CACHE_MAX:
            _DIGESTS.popitem(last=False)
    return digest, len(data)

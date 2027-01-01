"""Pure construction of a bounded episode recap. No I/O, no model, no write.

A recap is what the recording agent says a conversation did: what was worked
on, what was decided, what was left open, and what the person stated. It is a
summary of a session, never the conversation. Its bounds are the subject cap, the
Decided cap and one body bound; each line is kept whole, because every reader that
shows less clips its own view. Every bound is enforced after normalisation and
before anything is written, so a refusal leaves the vault exactly as it was.

The server authors nothing in a recap. It renders the agent's own fields into a
fixed shape, digests them, and derives the filename from the episode key, the
recording time and the digest, so the filename alone groups revisions of one
episode (`filename_parts`) and orders them without a read.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
import secrets
import unicodedata
from collections.abc import Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from typing import Any

import yaml

from . import bounded_yaml, memory_refs
from .episode_model import EpisodeError
from .governance import scrubber
from .one_line import fold_line_breaks
from .vault import (
    _FM_PATTERN,
    _YAML_SAFE_LOADER,
    FrontmatterError,
    parse_frontmatter,
    slugify_title,
)

EPISODE_KEY_RE = re.compile(r"^ep-[0-9a-f]{32}$")
CLIENT_LABEL_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,31}$")

#: The subject becomes the page title and the file name, which lists and links show whole.
MAX_SUBJECT_CHARS = 120
#: Coverage asks the agent to compile or dismiss every Decided item, so that work stays bounded.
MAX_DECIDED = 20
MAX_ABOUT = 3
#: The most `about` entries read before the page refs are counted; the rest are refused unread.
MAX_ABOUT_ENTRIES = MAX_ABOUT * 4
#: The longest `about` entry read; a page ref is far shorter.
_MAX_ABOUT_ENTRY_CHARS = 2048
#: The summary and the rendered body together, in UTF-8 bytes: a summary of a session, not
#: its transcript. The summary counts because it is stored beside the body. Every reader of a
#: recap clips or pages what it shows, and `read_page` serves this much in its first window
#: (`extraction_parts.WINDOW_CHARS`), so no reader needs a smaller bound.
MAX_BODY_BYTES = 32 * 1024
_SUBJECT_SLUG_CHARS = 40
_FALLBACK_SLUG = "episode"
# Keeps its bytes: stored or signed data derives from it, so the rename never changes it.
_DIGEST_LABEL = "exomem-episode-recap-v1"
_HOOK_KEY_LABEL = "exomem-episode-key-v1"
_ORDER_FORMAT = "%Y%m%dt%H%M%S%f"
# These fields are fixed by the recorder's atomic retirement protocol, not vault vocabulary.
_RETIREMENT_FIELDS = frozenset({"status", "updated", "superseded_by"})

#: The bidirectional overrides and isolates. Not control characters to `unicodedata`, but
#: each makes the rendered text read differently from the bytes a reviewer checks.
_REFUSED_FORMAT_CHARS = frozenset(chr(point) for point in (*range(0x202A, 0x202F), *range(0x2066, 0x206A)))

#: `<subject>-ep<group>-<order>-<digest>[-n].md`: the episode key's group, the
#: UTC recording time to the microsecond (lexicographically ordered), and the
#: recap digest. The order token is what picks an episode's newest revision
#: without a read: retiring an older revision rewrites its frontmatter, so
#: modification time cannot.
FILENAME_RE = re.compile(
    r"-ep(?P<group>[0-9a-f]{12})-(?P<order>\d{8}t\d{12})-(?P<digest>[0-9a-f]{8})(?:-\d+)?\.md$"
)

_SECTIONS: tuple[tuple[str, str], ...] = (
    ("worked_on", "Worked on"),
    ("decided", "Decided"),
    ("open", "Open"),
)
_SAID_HEADING = "Said"
#: The arguments whose emptiness raises `EPISODE_EMPTY`: the three lists of a recap and `said`.
CONTENT_ARGUMENTS: tuple[str, ...] = (*(name for name, _heading in _SECTIONS), "said")


@dataclass(frozen=True)
class Recap:
    """One validated recap revision, ready for the Source writer."""

    key: str
    subject: str
    summary: str
    body: str
    digest: str
    slug: str
    group: str
    stem: str
    about: tuple[str, ...] = ()
    #: `about` entries that name no page; the recorder skips them with a warning.
    about_refused: tuple[str, ...] = ()
    #: The validated Decided items, as written: `episode_coverage` matches them to the cited revisions.
    decided: tuple[str, ...] = ()
    client: str | None = None
    frontmatter: dict[str, Any] = field(default_factory=dict)

    def slug_at(self, order: str) -> str:
        """This recap's slug with recording-order token `order`."""
        return f"{self.stem}-ep{self.group}-{order}-{self.digest[:8]}"


def _error(code: str, reason: str) -> EpisodeError:
    return EpisodeError(code, reason)


def mint_key() -> str:
    """A fresh server-side episode key for a client that holds none."""
    return f"ep-{secrets.token_hex(16)}"


def hook_key(client: str, session_id: str) -> str:
    """The episode key a hook derives from identifiers it already holds.

    A pure function of `(client, session_id)`, so it survives compaction and
    resumption without the hook reading a single transcript record. The
    standalone Stop hook carries a copy; `tests/test_capture_nudge_episode.py`
    pins the two together.
    """
    material = f"{_HOOK_KEY_LABEL}\0{client}\0{session_id}".encode("utf-8", "surrogatepass")
    return "ep-" + hashlib.sha256(material).hexdigest()[:32]


def key_group(key: str, audience: str) -> str:
    """The 12-hex filename token every revision of one episode shares, per audience.

    Scoped by the recording audience, so one key continued by two audiences is
    two groups: neither lists, supersedes nor replays the other's revisions.
    The owner's stdio, CLI and REST doors are one audience, so the owner's
    conversation is one group on every door.
    """
    material = f"{audience}\0{key}".encode("utf-8", "surrogatepass")
    return hashlib.sha256(material).hexdigest()[:12]


def order_token(when: dt.datetime, *, after: str | None = None) -> str:
    """The UTC recording-order token for `when`, always after `after`.

    Revisions are ordered by this token alone, so a clock that stepped back (an
    NTP step, a second machine running behind) yields the microsecond after
    the newest revision already on disk instead of a token before it.
    """
    token = when.astimezone(dt.UTC).strftime(_ORDER_FORMAT)
    if after is None or token > after:
        return token
    newest = dt.datetime.strptime(after, _ORDER_FORMAT).replace(tzinfo=dt.UTC)
    return (newest + dt.timedelta(microseconds=1)).strftime(_ORDER_FORMAT)


def _subject_slug(title: str) -> str:
    slug = slugify_title(title, max_length=_SUBJECT_SLUG_CHARS)
    return _FALLBACK_SLUG if slug == "untitled" and "untitled" not in title.casefold() else slug


def filename_parts(name: str) -> tuple[str, str, str] | None:
    """`(group, order, digest8)` from a recap filename, or `None`."""
    match = FILENAME_RE.search(name)
    if match is None:
        return None
    return match.group("group"), match.group("order"), match.group("digest")


def replacement(
    path: str, metadata: Mapping[str, Any], *, title: str, content: str, when: dt.datetime
) -> tuple[str, dict[str, Any]] | None:
    """The slug and the frontmatter that file a correction of the recap at `path` as a recap of the same episode.

    None when the page is not one that the recorder filed. The new title is also the summary: the old summary may
    hold what the correction takes out.
    """
    parts, key = filename_parts(path), metadata.get("episode")
    if parts is None or not isinstance(key, str) or EPISODE_KEY_RE.fullmatch(key) is None:
        return None
    group, order, _digest = parts
    material = json.dumps([_DIGEST_LABEL, title, content], ensure_ascii=False, separators=(",", ":"))
    digest = hashlib.sha256(material.encode("utf-8")).hexdigest()
    fields = {"summary": fold_line_breaks(title), "episode": key, "episode_digest": digest}
    if isinstance(client := metadata.get("client"), str):
        fields["client"] = client
    return f"{_subject_slug(title)}-ep{group}-{order_token(when, after=order)}-{digest[:8]}", fields


def is_retired_revision(path: str, frontmatter: dict[str, Any], *, audience: str) -> bool:
    """Recognize the reserved recorder tombstone in this audience's filename group."""
    key = frontmatter.get("episode")
    digest = frontmatter.get("episode_digest")
    parts = filename_parts(path)
    # This recorder writes these Source, episode and superseded tokens itself.
    return (
        frontmatter.get("type") == "source"
        and frontmatter.get("source_type") == "episode"
        and frontmatter.get("status") == "superseded"
        and isinstance(key, str)
        and EPISODE_KEY_RE.fullmatch(key) is not None
        and isinstance(digest, str)
        and len(digest) == 64
        and all(char in "0123456789abcdef" for char in digest)
        and parts is not None
        and parts[0] == key_group(key, audience)
        and parts[2] == digest[:8]
    )


def rewrite_fields(
    block: str, lines: Mapping[str, str | None], *, newline: str = "\n", after: str | None = None
) -> str | None:
    """A frontmatter block with named top-level fields replaced, dropped or added, byte-preserving elsewhere.

    `lines[name]` is the field's whole new `name: value` line, or `None` to drop it.
    A field the block lacks is added after the line of `after`. The result is
    `None` when the block is not a block-style mapping, a key shares its line
    with other text, or `after` is needed and missing. Editing spans instead of
    dumping the parsed mapping keeps every other byte, quoting and timestamp as written.
    """
    try:
        # libyaml reports the same spans as SafeLoader at a tenth of the cost;
        # a corpus build drops the id line of every page through here.
        root = bounded_yaml.compose(block, Loader=_YAML_SAFE_LOADER)
    except yaml.YAMLError:
        return None
    if not isinstance(root, yaml.MappingNode) or root.flow_style:
        return None
    wanted = set(lines) | ({after} if after else set())
    spans: dict[str, tuple[int, int]] = {}
    for key, value in root.value:
        if not isinstance(key, yaml.ScalarNode) or key.value not in wanted:
            continue
        start = block.rfind("\n", 0, key.start_mark.index) + 1
        if block[start:key.start_mark.index].strip():
            return None
        end = value.end_mark.index
        if end < len(block) and (end == 0 or block[end - 1] != "\n"):
            line_end = block.find("\n", end)
            end = len(block) if line_end == -1 else line_end + 1
        spans[key.value] = (start, end)
    edits: list[tuple[int, int, str]] = []
    for name, line in lines.items():
        if name in spans:
            start, end = spans[name]
            ending = block[start:end][len(block[start:end].rstrip("\r\n")):]
            edits.append((start, end, "" if line is None else line + ending))
        elif line is not None:
            if after not in spans:
                return None
            end = spans[after][1]
            edits.append((end, end, line + newline if block[end - 1:end] == "\n" else newline + line))
    for start, end, text in sorted(edits, reverse=True):
        if not text and end == len(block) and start:
            # The envelope owns the fence newline; appended fields own this separator.
            start -= 2 if block[:start].endswith("\r\n") else 1
        block = block[:start] + text + block[end:]
    return block


def pre_retirement_content(content: str) -> str | None:
    """One byte-preserving candidate; only a retained digest can prove it was original."""
    match = _FM_PATTERN.match(content)
    if match is None:
        return None
    try:
        before, body, _raw = parse_frontmatter(content, strict=True)
        block = rewrite_fields(match.group(1), dict.fromkeys(_RETIREMENT_FIELDS))
        if block is None:
            return None
        candidate = content[:match.start(1)] + block + content[match.end(1):]
        after, candidate_body, _raw = parse_frontmatter(candidate, strict=True)
    except FrontmatterError:
        return None
    expected = {key: value for key, value in before.items() if key not in _RETIREMENT_FIELDS}
    return candidate if after == expected and candidate_body == body else None


def _line(value: Any, name: str, *, position: int | None = None, maximum: int | None = None) -> str:
    """One line of a recap, its breaks folded and its spaces collapsed, or a named refusal.

    `position` counts the item in its list from 1, so a refusal names the one item to change.
    """
    where = name if position is None else f"{name} item {position}"
    if not isinstance(value, str):
        raise _error("EPISODE_INVALID", f"{where} must be a string")
    text = fold_line_breaks(value)
    if not text:
        raise _error("EPISODE_INVALID", f"{where} must not be empty")
    refused = next(
        # nosemgrep: ep-lexical-intent -- Unicode fixes these bidirectional format characters; not a reading of meaning.
        (char for char in text if unicodedata.category(char) == "Cc" or char in _REFUSED_FORMAT_CHARS),
        None,
    )
    if refused is not None:
        raise _error(
            "EPISODE_INVALID",
            f"{where} holds the character U+{ord(refused):04X}, which a recap line may not hold; remove it",
        )
    # After the refusals, which see the raw text less its folded breaks: no-break, narrow and
    # runs of spaces collapse to one, so every line accepted here is one the Source
    # writer's one-line rule accepts too.
    text = " ".join(text.split())
    if maximum is not None and len(text) > maximum:
        raise _error("EPISODE_TOO_LARGE", f"{where} holds {len(text)} characters, past the cap of {maximum}")
    return text


def recap_items(value: Any) -> Any:
    """The items that a recap section sent as text plainly holds; any other value is returned as it came.

    The JSON text of a list is that list, a Markdown list is one item per line, and one line is one item. Text that
    opens as a list of quoted strings but is no JSON, and any other text of several lines, can be one item or several,
    so it stays text and the list check refuses it.
    """
    if not isinstance(value, str):
        return value
    from . import markdown_relations

    if (text := value.strip()).startswith("["):
        with suppress(ValueError, RecursionError):
            if isinstance(items := json.loads(text), list):
                return items
        if text[1:].lstrip().startswith(("'", '"')):
            return value
    lines = [line for line in value.splitlines() if line.strip()]
    if len(lines) > 1 and not all(markdown_relations.opens_list_item(line) for line in lines):
        return value
    # A number that opens a line can be part of its text, so only a bullet is taken off.
    return [line[markdown_relations.bullet_marker_length(line):] if line.lstrip().startswith(("-", "*", "+")) else line
            for line in lines] or [value]


def _lines(value: Any, name: str, *, count: int | None = None, maximum: int | None = None) -> tuple[str, ...]:
    if value is None:
        return ()
    value = recap_items(value)  # The tool's own schema accepts the same text.
    if not isinstance(value, (list, tuple)):
        raise _error("EPISODE_INVALID", f"{name} must be a list of strings")
    if count is not None and len(value) > count:
        raise _error("EPISODE_TOO_LARGE", f"{name} holds {len(value)} items, past the cap of {count}")
    return tuple(_line(item, name, position=index, maximum=maximum) for index, item in enumerate(value, 1))


def _sections(supplied: Mapping[str, Any]) -> dict[str, tuple[str, ...]]:
    """The three lists of a recap; only the Decided list has a count cap."""
    return {
        name: _lines(supplied.get(name), name, count=MAX_DECIDED if name == "decided" else None)
        for name, _heading in _SECTIONS
    }


def _body_refusal(summary: str, body: str) -> EpisodeError | None:
    """`EPISODE_TOO_LARGE` when the summary and the body together pass the body bound."""
    size = len(summary.encode("utf-8")) + len(body.encode("utf-8"))
    if size <= MAX_BODY_BYTES:
        return None
    return _error(
        "EPISODE_TOO_LARGE",
        f"the summary and the recap body hold {size} bytes, past the bound of {MAX_BODY_BYTES} bytes; "
        "shorten the summary or the longest lines until they fit",
    )


def _about(value: Any) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """The page refs in `value`, and the entries that are not page refs.

    The links are optional and the recap is the durable record, so an entry that names no page
    (a project anchor, a map ref, a path) is set aside for the caller's warning, not refused.
    """
    refs = _lines(value, "about", count=MAX_ABOUT_ENTRIES, maximum=_MAX_ABOUT_ENTRY_CHARS)
    # Keyed by id: one page spelled in both schemes is one entry.
    by_id: dict[str, str] = {}
    refused: list[str] = []
    for ref in refs:
        memory_id = memory_refs.canonical_id(ref)
        if memory_id is None:
            refused.append(ref)
            continue
        by_id.setdefault(memory_id, ref)
    unique = tuple(by_id.values())
    if len(unique) > MAX_ABOUT:
        raise _error("EPISODE_TOO_LARGE", f"about holds {len(unique)} page refs, past the cap of {MAX_ABOUT}")
    return unique, tuple(refused)


def _render(sections: dict[str, tuple[str, ...]], said: Sequence[str]) -> str:
    blocks: list[str] = []
    for name, heading in _SECTIONS:
        items = sections[name]
        if items:
            blocks.append(f"### {heading}\n\n" + "\n".join(f"- {item}" for item in items))
    if said:
        blocks.append(f"### {_SAID_HEADING}\n\n" + "\n".join(f"- {statement}" for statement in said))
    return "\n\n".join(blocks)


@dataclass(frozen=True)
class ParsedRecap:
    """The agent's fields as `parse` read them back from a rendered body."""

    sections: dict[str, tuple[str, ...]]
    said: tuple[str, ...]


def parse(body: str) -> ParsedRecap | None:
    """The fields `_render` made `body` from, or `None` when it is anything else.

    This parses the closed format the server itself writes, never free prose. A
    body is accepted only if it renders back to the same bytes, so a recap that
    anyone edited by hand yields nothing.
    """
    # The body bound only, never a writer cap, so every body that `prepare` writes reads back.
    if len(body.encode("utf-8")) > MAX_BODY_BYTES:
        return None
    items: dict[str, list[str]] = {name: [] for name, _heading in _SECTIONS}
    said: list[str] = []
    bins = {heading: items[name] for name, heading in _SECTIONS}
    bins[_SAID_HEADING] = said
    current: list[str] | None = None
    for line in body.split("\n"):
        if line.startswith("### "):
            current = bins.get(line[4:])
            if current is None:
                return None
        elif current is not None and line[:2] in ("- ", "> "):
            current.append(line[2:])
        elif line:
            return None
    try:
        sections = {name: _lines(items[name], name) for name, _heading in _SECTIONS}
        statements = _lines(said, "said")
    except EpisodeError:
        return None
    # Recaps written before the Said section became a list quote each item. They stay on disk
    # unchanged, so the quoted form still parses.
    listed = _render(sections, statements)
    quoted = listed.replace(
        f"### {_SAID_HEADING}\n\n" + "\n".join(f"- {statement}" for statement in statements),
        f"### {_SAID_HEADING}\n\n" + "\n\n".join(f"> {statement}" for statement in statements),
    )
    if not (any(sections.values()) or statements) or body not in (listed, quoted):
        return None
    return ParsedRecap(sections, statements)


def prepare(
    *,
    episode: str | None,
    subject: Any,
    summary: Any,
    worked_on: Any = None,
    decided: Any = None,
    open: Any = None,  # noqa: A002 - the recap's own field name
    said: Any = None,
    about: Any = None,
    client: Any = None,
    when: dt.datetime,
    audience: str,
) -> Recap:
    """Validate, render and digest one recap revision, or refuse it.

    Refusal codes: `EPISODE_KEY_INVALID`, `EPISODE_INVALID` (shape, a control
    character or a bidirectional override, named with its field, item and code
    point; a line break or tab folds into a space instead), `EPISODE_TOO_LARGE`
    (the subject cap, the Decided cap, the `about` cap or the body bound, each
    named with the size that passed it),
    `EPISODE_EMPTY` (no line in `worked_on`, `decided`, `open` or `said`, named in the refusal) and
    `EPISODE_CREDENTIAL` (a credential-shaped value anywhere the agent wrote
    prose, or as the `client` label). An otherwise invalid `client` label is
    dropped rather than refused: attribution is optional and never costs the
    record.
    """
    if episode is None:
        key = mint_key()
    elif isinstance(episode, str) and EPISODE_KEY_RE.fullmatch(episode):
        key = episode
    else:
        raise _error("EPISODE_KEY_INVALID", "episode must be an ep- key of 32 lowercase hex")

    title = _line(subject, "subject", maximum=MAX_SUBJECT_CHARS)
    line = _line(summary, "summary")
    sections = _sections({"worked_on": worked_on, "decided": decided, "open": open})
    statements = _lines(said, "said")
    refs, refused = _about(about)
    # Scrubbed whatever its shape: a valid-looking label is written to the page.
    if isinstance(client, str) and scrubber.scrub_text(client)[1]:
        raise _error("EPISODE_CREDENTIAL", "a recap may not carry credential-shaped text")
    label = client if isinstance(client, str) and CLIENT_LABEL_RE.fullmatch(client) else None

    if not (any(sections.values()) or statements):
        listed = ", ".join(f"`{name}`" for name in CONTENT_ARGUMENTS)
        raise _error("EPISODE_EMPTY", f"a recap needs at least one line in one of {listed}; each takes a list of one-line strings")
    prose = (title, line, *(item for items in sections.values() for item in items), *statements)
    if any(scrubber.scrub_text(text)[1] for text in prose):
        raise _error("EPISODE_CREDENTIAL", "a recap may not carry credential-shaped text")

    body = _render(sections, statements)
    if (refusal := _body_refusal(line, body)) is not None:
        raise refusal

    digest = hashlib.sha256(
        json.dumps(
            [
                _DIGEST_LABEL,
                title,
                line,
                [list(sections[name]) for name, _heading in _SECTIONS],
                list(statements),
                list(refs),
                label,
            ],
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    subject_slug = _subject_slug(title)
    group = key_group(key, audience)
    slug = f"{subject_slug}-ep{group}-{order_token(when)}-{digest[:8]}"

    frontmatter: dict[str, Any] = {"summary": line, "episode": key, "episode_digest": digest}
    if label is not None:
        frontmatter["client"] = label
    # `refs` stay off the page: the recorder's ledger holds them
    # (`EpisodeInputOwner.bind_committed_input`), and they are digested above so
    # a changed set is still a new revision.
    return Recap(
        key=key,
        subject=title,
        summary=line,
        body=body,
        digest=digest,
        slug=slug,
        group=group,
        stem=subject_slug,
        about=refs,
        about_refused=refused,
        decided=sections["decided"],
        client=label,
        frontmatter=frontmatter,
    )

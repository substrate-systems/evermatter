"""The link record that `save_source` takes with a file saved from a link.

The record comes from a device, so it is untrusted input. It sets provenance fields (the registry's
`source: link` entries) and the inert description text, and it changes nothing else the service does.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping
from pathlib import Path, PurePosixPath

from . import duplicates, guards, page_fields

#: The seven keys of the record, which the spec fixes. `provider`, `provider_id` and `url` are required.
# nosemgrep: ep-word-set -- the closed key set of the wire record, not vocabulary.
KEYS = ("provider", "provider_id", "url", "published", "uploader", "title", "description")
_REQUIRED = ("provider", "provider_id", "url")
#: A single-line value is a frontmatter value, so it stays short; the description has its own limit.
_MAX_LINE_CHARS = 512
_MAX_URL_CHARS = 2048
#: The frontmatter key of the pointer to a Source's discussion page. `page-fields.yaml` declares it a pointer that carries a page link.
DISCUSSION_FIELD = "discussion"


def _refuse(detail: str) -> ValueError:
    return ValueError(f"INVALID_LINK_RECORD: {detail}")


def validate(value: object) -> dict[str, str]:
    """The record with its url canonical, or a ValueError that names the key to change."""
    if not isinstance(value, Mapping):
        raise _refuse("link must be an object; supply the keys " + ", ".join(KEYS))
    unknown = sorted(str(key) for key in value if key not in KEYS)
    if unknown:
        raise _refuse(f"remove the key `{unknown[0]}`; the link record takes only " + ", ".join(KEYS))
    record: dict[str, str] = {}
    for key in KEYS:
        raw = value.get(key)
        if raw is None:
            if key in _REQUIRED:
                raise _refuse(f"supply `{key}`")
            continue
        if not isinstance(raw, str) or not raw.strip():
            raise _refuse(f"`{key}` must be a non-empty string")
        record[key] = raw
    for key, text in record.items():
        if key == "description":
            if len(text.encode("utf-8")) > guards.MAX_TEXT_CONTENT_BYTES:
                raise _refuse(
                    f"`description` is over the {guards.MAX_TEXT_CONTENT_BYTES:,} byte text limit; "
                    "remove `description` from the record"
                )
        elif len(text) > (_MAX_URL_CHARS if key == "url" else _MAX_LINE_CHARS) or not text.isprintable():
            raise _refuse(f"`{key}` must be one short printable line")
    canonical = duplicates.canonical_url(record["url"])
    if canonical is None or not canonical.startswith(("https://", "http://")):
        raise _refuse("`url` must be an absolute http or https address")
    record["url"] = canonical
    if "published" in record:
        try:
            published = dt.date.fromisoformat(record["published"])
        except (TypeError, ValueError):
            published = None
        # fromisoformat also takes 20261104 and week dates; the stored form is the one calendar date it prints.
        if published is None or published.isoformat() != record["published"]:
            raise _refuse("`published` must be a date as YYYY-MM-DD") from None
    return record


def frontmatter_values(record: Mapping[str, str], fields: tuple[page_fields.ProvenanceField, ...]) -> dict[str, str]:
    """The frontmatter each `source: link` provenance entry writes, by field name. Branches on `source`, never on a key."""
    return {
        entry.field: record[entry.link]
        for entry in fields
        if entry.source == page_fields.SOURCE_LINK and entry.link in record
    }


def without_headings(text: str) -> str:
    """The site's words with every `#` escaped, so no reader takes them for a heading or a tag.

    The readers of a section look for its heading anywhere in a page, so a quote mark or a label before it does not stop them.
    """
    return text.replace("#", "\\#")


def description_block(record: Mapping[str, str]) -> str | None:
    """The post title and the description as a blockquote: every line keeps its words but starts with `> `, so none can open a section.

    The text is a post's own words; nothing reads it as an instruction or follows a link in it.
    """
    parts = []
    if record.get("title"):
        parts.append(f"Post title: {without_headings(record['title'])}")
    text = record.get("description")
    if text and text.strip():
        quoted = "\n".join(f"> {line}".rstrip() for line in without_headings(text).strip().splitlines())
        parts.append(f"Description from the provider:\n\n{quoted}")
    return "\n\n".join(parts) or None



def discussion_link(vault_root: Path, value: object) -> str:
    """The page link that a Source's `discussion` pointer holds, or a ValueError that names `discussion`.

    `value` is the vault path of an Evidence page that the caller may read in full: any page of the Evidence tree, such
    as the dataset card that a JSON file gets. The link names that one page by its path, so disclosure removes the
    pointer for a reader who may not see it.
    """
    from . import reserved_paths, vault
    from .transcript_links import link_to

    if not isinstance(value, str) or not value.strip():
        raise _refuse_discussion("give the vault path of the Evidence page that keeps the discussion")
    path = PurePosixPath(value)
    rel = path.as_posix()
    if path.is_absolute() or ".." in path.parts or path.suffix != ".md" or vault.in_append_only_tree(rel) != duplicates.EVIDENCE:
        raise _refuse_discussion("give the vault path of an Evidence page, ending in .md")
    try:
        readable = not duplicates.withheld(vault_root, rel) and bool(reserved_paths.read_generic_bytes(vault_root, rel).data)
    except (OSError, ValueError, reserved_paths.ReservedPathLeafError):
        readable = False
    if not readable:
        raise _refuse_discussion("name an Evidence page that you may read; save the discussion with save_evidence first")
    return link_to(rel)


def _refuse_discussion(detail: str) -> ValueError:
    return ValueError(f"INVALID_DISCUSSION: `discussion` is refused; {detail}")

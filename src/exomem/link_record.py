"""The link record that `save_source` takes with a file saved from a link.

The record comes from a device, so it is untrusted input. It sets provenance fields (the registry's
`source: link` entries) and the inert description text, and it changes nothing else the service does.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping

from . import duplicates, guards, page_fields

#: The seven keys of the record, which the spec fixes. `provider`, `provider_id` and `url` are required.
# nosemgrep: ep-word-set -- the closed key set of the wire record, not vocabulary.
KEYS = ("provider", "provider_id", "url", "published", "uploader", "title", "description")
_REQUIRED = ("provider", "provider_id", "url")
#: A single-line value is a frontmatter value, so it stays short; the description has its own limit.
_MAX_LINE_CHARS = 512
_MAX_URL_CHARS = 2048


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


def description_block(record: Mapping[str, str]) -> str | None:
    """The post title and the description as a blockquote: every line keeps its words but starts with `> `, so none can open a section.

    The text is a post's own words; nothing reads it as an instruction or follows a link in it.
    """
    parts = []
    if record.get("title"):
        parts.append(f"Post title: {record['title']}")
    text = record.get("description")
    if text and text.strip():
        quoted = "\n".join(f"> {line}".rstrip() for line in text.strip().splitlines())
        parts.append(f"Description from the provider:\n\n{quoted}")
    return "\n\n".join(parts) or None


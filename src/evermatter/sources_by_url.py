"""The read-only lookup that `evermatter save` makes before it downloads: which Sources already hold a web address.

Each Source reports `holds_content`: whether it stores the content itself (an original file, or a document form
that holds the work's text) and not only the link. Only such a Source stops a fetch of the same address.

It answers for the caller only. A raw-protected Source counts for the owner and is never disclosed to another
caller, because `evermatter save` marks every save that used a browser login as raw-protected.

The same answer carries what `evermatter save --file` needs before it uploads: whether each Source keeps its original,
which unprotected Source already keeps a given file's bytes, and the owner's settings for the discussion of a post.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any

from . import (
    acquisition_policy,
    document_forms,
    duplicates,
    originals,
    preserve,
    query_data,
    upload_sessions,
)
from .governance import raw_protection
from .governance.principal import effective_principal

log = logging.getLogger(__name__)

#: The most Sources one answer lists.
LIMIT = 5
#: The service settings that `discussion_settings` reads. `env_compat` renames an `EXOMEM_` spelling to these on import.
MAX_COMMENTS_ENV = "EVERMATTER_LINK_DISCUSSION_MAX_COMMENTS"
SCOPE_ENV = "EVERMATTER_LINK_DISCUSSION_SCOPE"
CATEGORY_ENV = "EVERMATTER_LINK_DISCUSSION_CATEGORY"
#: The most comments an owner may set. A comment's text has no length bound, so the count needs a ceiling that a typo
#: such as an extra zero cannot lift.
#: It equals the rows dataset.query parses, so every kept comment stays readable.
MAX_COMMENTS_CEILING = query_data.MAX_PARSED_ROWS
#: Keep a post's whole discussion by default; the ceiling still guards a typo in an owner's setting.
DEFAULT_MAX_COMMENTS = MAX_COMMENTS_CEILING
DEFAULT_SCOPE = "links"
DEFAULT_CATEGORY = "discussions"


def discussion_settings(default_max_comments: int = DEFAULT_MAX_COMMENTS) -> dict[str, Any]:
    """Where the discussion of a post is filed, and how many comments a save keeps.

    `evermatter save` runs on the person's own machine without a time limit and keeps the whole discussion by default.
    The service's own read has a time limit, so it passes a smaller default. The owner's setting replaces either.

    The owner sets each value in the service's environment. A malformed value falls back to its default and logs a
    warning, so a typo never refuses a save and never silently changes the destination.
    """
    return {
        "max_comments": _setting(MAX_COMMENTS_ENV, default_max_comments, _comment_limit),
        "scope": _setting(SCOPE_ENV, DEFAULT_SCOPE, _segment("scope")),
        "category": _setting(CATEGORY_ENV, DEFAULT_CATEGORY, _segment("category")),
    }


def _setting(name: str, default: Any, accept) -> Any:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    value = accept(raw)
    if value is None:
        log.warning("%s is not valid; using %s", name, default)
        return default
    return value


def _positive_int(raw: str) -> int | None:
    return int(raw) if raw.isascii() and raw.isdigit() and int(raw) > 0 else None


def _comment_limit(raw: str) -> int | None:
    value = _positive_int(raw)
    return value if value is not None and value <= MAX_COMMENTS_CEILING else None


def _segment(field: str):
    # One clean destination segment is what `preserve` itself accepts for a scope or category.
    return lambda raw: raw if preserve.destination_segment_refusal(raw, field=field) is None else None


def lookup(vault_root: Path, url: str, sha256: str | None = None) -> dict[str, Any]:
    """The Sources the caller may see for `url`'s canonical form, the largest file the service accepts, and the discussion settings.

    With `sha256`, the reply also says whether an unprotected Source keeps a file with those bytes.
    """
    plain = duplicates.canonical_url(url)
    if plain is None:
        raise ValueError("INVALID_URL: give an absolute http or https address")
    item = acquisition_policy.item_of(url)
    canonical = item.address if item is not None else plain
    if sha256 is not None and not originals.is_sha256(sha256):
        raise ValueError("INVALID_SHA256: give the file's SHA-256 as 64 lowercase hexadecimal characters")
    who = effective_principal()
    # The owner's raw-protected Sources are asked for; `readable_page` still drops one the caller may not read.
    # A Source saved under the address as given counts too: its save may be older than the row that maps the address.
    found_by_ref: dict[str, Any] = {}
    count, indexed = 0, True
    for address in dict.fromkeys((canonical, plain)):
        matches, answered = duplicates.sources_by_url(
            vault_root, address, limit=LIMIT, include_protected=raw_protection.is_owner(who)
        )
        indexed = indexed and answered
        if matches:
            count += matches.count
            found_by_ref |= {match.ref: match for match in matches.sources if match.ref not in found_by_ref}
    visible = list(found_by_ref.values())[:LIMIT] if indexed else []
    sources = [
        {
            "ref": match.ref,
            "path": match.path,
            "title": str(match.payload.frontmatter.get("title") or ""),
            "captured": str(match.payload.frontmatter.get("captured") or ""),
            "raw_protected": bool(match.payload.protected),
            # What stops `save --file`: only an original file; a note that keeps the text still lets the person's own copy in.
            "keeps_original": match.payload.artifact_path is not None,
            # What stops a fetch (`link-acquisition`): an original file, or a form that holds the work's text.
            "holds_content": match.payload.artifact_path is not None
            or document_forms.holds_work_text(match.payload.frontmatter.get("document_form")),
        }
        for match in visible
    ]
    # `unknown` is not `none`: when the catalogue cannot answer, an earlier save may exist.
    state = "found" if sources else "none" if indexed else "unknown"
    summary = {
        "found": f"Already saved: {count} Source(s) hold {canonical}.",
        "none": f"Not saved: no Source you can read holds {canonical}.",
        "unknown": f"Unknown: the index could not answer whether {canonical} is saved.",
    }[state]
    reply: dict[str, Any] = {
        "user_summary": summary,
        "state": state,
        "url": canonical,
        "count": count if indexed else 0,
        "sources": sources,
        "max_upload_bytes": upload_sessions.max_bytes_from_env(),
        "discussion": discussion_settings(),
    }
    if sha256 is not None:
        reply["same_bytes"] = _same_bytes(vault_root, sha256)
    from . import link_comments  # imported here: `link_comments` reads this module's settings

    return link_comments.with_parts(
        reply, canonical, lambda: link_comments.parts_for(
            vault_root, canonical, [(match.payload.frontmatter, link_comments.has_text(match.payload.text)) for match in visible]
        ) if indexed else None)


def _same_bytes(vault_root: Path, sha256: str) -> dict[str, Any]:
    """The unprotected Source that keeps a file with these bytes. A raw-protected Source is never named or reused."""
    # The indexed hash and a fresh read of each candidate page answer this advisory read; a stale index entry then
    # reads as absent. The original is not re-hashed: that would read up to the upload limit on every call of a read route.
    found = duplicates.find_duplicate(
        vault_root, sha256=sha256, lane=duplicates.SOURCES, protected=False, keeps_original=True, rehash=False
    )
    if not found.available:
        # Not `none`: an earlier save of the same bytes may exist.
        return {"state": "unknown"}
    if found.hit is None:
        return {"state": "none"}
    return {"state": "found", "ref": found.hit.ref, "path": found.hit.path}

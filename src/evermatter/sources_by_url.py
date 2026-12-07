"""The read-only lookup that `evermatter save` makes before it downloads: which Sources already hold a web address.

Each Source reports `holds_content`: whether it stores the content itself (an original file, or a document form
that holds the work's text) and not only the link. Only such a Source stops a fetch of the same address.

It answers for the caller only. A raw-protected Source counts for the owner and is never disclosed to another
caller, because `evermatter save` marks every save that used a browser login as raw-protected.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from . import document_forms, duplicates, upload_sessions
from .governance import raw_protection
from .governance.principal import effective_principal

#: The most Sources one answer lists.
LIMIT = 5


def lookup(vault_root: Path, url: str) -> dict[str, Any]:
    """The Sources the caller may see for `url`'s canonical form, and the largest file the service accepts."""
    canonical = duplicates.canonical_url(url)
    if canonical is None:
        raise ValueError("INVALID_URL: give an absolute http or https address")
    who = effective_principal()
    # The owner's raw-protected Sources are asked for; `readable_page` still drops one the caller may not read.
    matches, indexed = duplicates.sources_by_url(
        vault_root, canonical, limit=LIMIT, include_protected=raw_protection.is_owner(who)
    )
    sources = [
        {
            "ref": match.ref,
            "path": match.path,
            "title": str(match.payload.frontmatter.get("title") or ""),
            "captured": str(match.payload.frontmatter.get("captured") or ""),
            "raw_protected": bool(match.payload.protected),
            # What stops a fetch (`link-acquisition`): an original file, or a form that holds the work's text.
            "holds_content": match.payload.artifact_path is not None
            or document_forms.holds_work_text(match.payload.frontmatter.get("document_form")),
        }
        for match in (matches.sources if matches else ())
    ]
    # `unknown` is not `none`: when the catalogue cannot answer, an earlier save may exist.
    state = "found" if sources else "none" if indexed else "unknown"
    summary = {
        "found": f"Already saved: {matches.count if matches else 0} Source(s) hold {canonical}.",
        "none": f"Not saved: no Source you can read holds {canonical}.",
        "unknown": f"Unknown: the index could not answer whether {canonical} is saved.",
    }[state]
    return {
        "user_summary": summary,
        "state": state,
        "url": canonical,
        "count": matches.count if matches else 0,
        "sources": sources,
        "max_upload_bytes": upload_sessions.max_bytes_from_env(),
    }

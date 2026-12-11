"""What a release payload may not carry: any target that the source vault's reference resolvers find.

The seal reads the exact bytes that the export approval fingerprints and refuses them, with a phrase that names
what to remove, when one resolver of this vault finds a target in them. Each check calls the resolver that the
vault already owns for that kind of reference, so a new reference form joins the refusal when its resolver does.

The cost follows the payload, not the vault: the references are found in the text first, and each is resolved through
the vault's shared page resolver or by one file lookup. Only a wikilink that names an attachment (`![[chart.png]]`)
walks the vault, because no resolver keeps an index of attachments by name (`obsidian_links.build_attachment_index`
takes a file listing), and that walk happens once, only for a payload that has such a link.
"""

from __future__ import annotations

import os
import posixpath
import string
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .. import (
    context_refs,
    download_links,
    find_results,
    markdown_regions,
    obsidian_links,
    page_ids,
    upload_tokens,
)
from .. import find as find_module
from .. import vault as vault_module

# The version markers of the signed grants that `upload_tokens` mints (`v1.`, `v2.`, `v4.`); a closed set the minter fixes.
_GRANT_VERSIONS = frozenset({upload_tokens.PREFIX.rstrip("."), upload_tokens.BOUND_PREFIX.rstrip("."), "v4"})  # nosemgrep: ep-word-set -- protocol markers fixed by upload_tokens, not authored vocabulary.
# A grant's signature is one hex HMAC-SHA256, 64 digits (`upload_tokens` signs every grant version that way).
_SIGNATURE_DIGITS = 64


def _is_signed_grant(token: str) -> bool:
    """Whether `token` has the shape of a signed upload, download or artifact grant that `upload_tokens` mints."""
    parts = token.split(".")
    return (
        len(parts) in (3, 4)
        and parts[0] in _GRANT_VERSIONS
        and parts[1].isascii()
        and parts[1].isdigit()
        and len(parts[-1]) == _SIGNATURE_DIGITS
        and all(char in string.hexdigits for char in parts[-1])
    )


def _is_grant_url(url: str) -> bool:
    """Whether `url` carries the `grant` query parameter that the `/download` route reads."""
    return "grant" in parse_qs(urlsplit(url).query)


def _vault_files(vault_root: Path) -> set[str]:
    """Every visible file of the vault as a vault-relative POSIX path: the listing that the attachment index is built from."""
    files: set[str] = set()
    for folder, subfolders, names in os.walk(vault_root):
        # Obsidian lists no dot-named folder or file (`obsidian_links.visible`), so a link cannot name one.
        subfolders[:] = [name for name in subfolders if not name.startswith(".")]
        relative = Path(folder).relative_to(vault_root).as_posix()
        files.update(
            posixpath.join("" if relative == "." else relative, name) for name in names if not name.startswith(".")
        )
    return files


def _is_vault_file(vault_root: Path, relative: str) -> bool:
    """Whether the vault-relative POSIX path `relative` names a visible file inside the vault, by one lookup."""
    if not relative or relative.startswith(("/", "../")) or relative == "..":
        return False
    # Obsidian lists no dot-named folder or file (`obsidian_links.visible`), so a link cannot name one.
    return not any(part.startswith(".") for part in relative.split("/")) and (vault_root / relative).is_file()


def source_identity(vault_root: Path, item_path: str, content: bytes) -> str | None:
    """The first kind of source identity that `content` carries, as a phrase to say to the approver, else None."""
    try:
        text = content.decode("utf-8")
    except UnicodeError:
        return "is not UTF-8 text, so the seal cannot check it for source identity"
    if vault_module.parse_frontmatter(text)[2] is not None:
        return "starts with source frontmatter"
    for match in context_refs.ARTIFACT_REFERENCE_TOKEN.finditer(text):
        # A `[[...]]` token is a wikilink, which the vault's own wikilink grammar reads below.
        if not match.group(0).startswith("[[") and context_refs.parse_ref(match.group(0)) is not None:
            return "holds a memory, source or vault reference"
    # Both are made on the first link that needs them, so a payload without that kind of link reads no vault listing.
    attachments: obsidian_links.IndexResolver | None = None
    resolver: vault_module.WikilinkResolver | None = None
    for reference in find_results.wikilink_references(text):
        if not reference.target:
            continue
        if obsidian_links.names_attachment(reference.target):
            attachments = attachments or obsidian_links.IndexResolver(
                obsidian_links.build_attachment_index(_vault_files(vault_root)))
            if attachments.resolve(reference.target).outcome is not obsidian_links.Resolution.UNRESOLVED:
                return "holds a wikilink or embed of a file in this vault"
        # The writers' process-shared page resolver, kept fresh by the vault's own events, so a seal builds no index of its own.
        resolver = resolver or find_module.shared_resolver(vault_root)
        if vault_module.wikilink_candidate_paths(reference.target, vault_root, resolver):
            return "holds a wikilink to a page in this vault"
    folder = posixpath.dirname(item_path)
    for link in markdown_regions.local_links(text):
        named = (posixpath.normpath(posixpath.join(folder, link.target)), posixpath.normpath(link.target.lstrip("/")))
        if any(_is_vault_file(vault_root, relative) for relative in named):
            return "holds a Markdown link or embed to a file in this vault"
    for token in text.split():
        bare = token.strip(string.punctuation)
        # A collection row id has the same shape as a page id, so the shape check is the vault's own resolver of it.
        if page_ids.is_page_id(bare):
            return "holds a collection row reference"
        # A short download id names a live grant only while the serving process holds it; `expand` is that lookup.
        if _is_signed_grant(bare) or (download_links.ID_PATTERN.fullmatch(bare) and download_links.expand(bare) is not None):
            return "holds a download or media grant"
        if "://" in bare and _is_grant_url(bare):
            return "holds a download or media grant"
    if any(_is_grant_url(link.url) for link in markdown_regions.external_links(text)):
        return "holds a download or media grant"
    return None

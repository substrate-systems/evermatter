"""The vault's live skills served through the MCP skills extension (SEP-2640).

A client that declared `io.modelcontextprotocol/skills` lists each skill the way it lists its own: `skills/list` and
`skills/get` return a skill's frontmatter and a manifest of its files with their sizes and SHA-256 digests, and
`resources/read` on `skill://<name>/<file>` returns a file. The client refuses a skill whose bytes differ from the
digest it was told, so every digest here covers exactly the bytes a read serves, and one function builds both.

Only a caller with an unrestricted view is served. Serving a restricted caller would need its own redacted bytes and
its own digest for every skill, so that caller gets an empty list and a not-found read, and keeps the catalogue and
`read_page`, which apply egress to each link. `EXOMEM_ACTIVATION_SKILLS=off` empties the list for every caller.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import mimetypes
import threading
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NamedTuple
from urllib.parse import quote

import anyio
from fastmcp import FastMCP
from fastmcp.exceptions import NotFoundError
from fastmcp.resources import ResourceContent, ResourceResult
from fastmcp.server.extensions import MethodBinding, ServerExtension
from mcp.shared.exceptions import MCPError
from mcp_types import INVALID_PARAMS, PaginatedRequestParams, RequestParams

from . import (
    context_catalogue,
    context_views,
    reserved_paths,
    served_context,
    skill_block,
    skill_files,
    skills_context,
    vault,
    vault_skills,
)
from .collection_store import ownership
from .governance import connector_boundary, egress, lifecycle, principal, scrubber
from .governance import policy as policy_module
from .working_set_runtime import READY

IDENTIFIER = "io.modelcontextprotocol/skills"
#: The base protocol revision the extension is defined for; an older connection never lists skills.
PROTOCOL_VERSION = "2026-07-28"
SCHEME = "skill://"
#: A page of the list; an entry is atomic, so the count is of skills and never of their files.
PAGE_SIZE = 100

#: What marks the trailer that a served `SKILL.md` carries beyond its page.
TRAILER_BEGIN = "<!-- evermatter:skill-notes:begin -->"
TRAILER_END = "<!-- evermatter:skill-notes:end -->"

#: The cached offers, skills and file digests are rebuilt on demand, so a full cache is emptied instead of evicted entry by entry.
_CACHE_MAX = 4096
_LOCK = threading.Lock()

#: How long an offer serves its folder listings. Every page edit moves the catalogue's token and ends the offer at once;
#: in a file-mode vault nothing moves when a script or an image changes, so such an edit reaches the list within this.
RELIST_SECONDS = 30.0
_now = time.monotonic


class _Skill(NamedTuple):
    """One skill the caller is offered: its name, its page and the catalogue's signature of that page."""

    name: str
    path: str
    ref: str
    signature: str


@dataclass(slots=True)
class _Offer:
    """What one caller is offered under one token: the skills by name, the digest of that set (the trailer of one skill
    depends on the others) and, built on first use, each skill as it is served."""

    token: tuple[Any, ...]
    listed_at: float
    view: context_views.CallerView
    skills: dict[str, _Skill]
    skillset: str
    served: dict[str, _Served | None]


@dataclass(frozen=True, slots=True)
class _Served:
    """One skill as the caller is served it: the bytes of `SKILL.md`, its frontmatter and its manifest."""

    stamp: tuple[Any, ...]
    skill_md: bytes
    frontmatter: dict[str, Any]
    resources: tuple[dict[str, Any], ...]
    #: The path of each supporting file, relative to the skill's folder, to its vault ref.
    files: dict[str, str]


_SERVED: dict[tuple[str, str], _Served] = {}
#: `(root, audience, purpose) -> offer`: a list, a get and every read after them reuse one offer while its token holds.
_OFFERS: dict[tuple[str, str, str | None], _Offer] = {}
#: `(root, ref) -> (size on disk, modified, digest of the served bytes, length of the served bytes)`.
_DIGESTS: dict[tuple[str, str], tuple[int, float, str, int]] = {}


def uri(name: str, path: str = vault_skills.SKILL_FILE) -> str:
    """The URI of one file of a skill; a path is escaped as a URI path is."""
    return f"{SCHEME}{name}/{quote(path, safe='/')}"


def _offered(root: Path, who: principal.RequestPrincipal) -> tuple[_Offer, context_views.CallerView] | None:
    """The skills this caller is offered and the caller's view, or None when the extension serves it none.

    A caller from whom egress could withhold anything, or whose connector has a ceiling, is served none: its bytes
    would need a redaction of their own, and the client refuses bytes that differ from the digest it holds. The view's
    own filter does not decide this, because a bound store gives the owner's view one too. None is also answered
    while the catalogue is not ready, and when `EXOMEM_ACTIVATION_SKILLS=off`.

    The offer is computed once per token: the catalogue's own token and pending paths, which move on every page edit,
    the governance policy and tombstones that decide each skill's release, and whether the view filters. A list, a get
    and each read reuse it, and each skill's manifest built under it, for at most `RELIST_SECONDS`.
    """
    if not vault_skills.enabled() or not connector_boundary.unrestricted(root, who):
        return None
    if egress.caller_restricted(root, principal=who):
        return None
    view = context_views.CallerView.current(root)
    state, catalogue, _stale = context_catalogue.ensure(root)
    if state != READY or catalogue is None:
        return None
    key = (str(root), who.audience_id, view.purpose)
    try:
        pending = catalogue.pending()
        token = (
            catalogue.token(), tuple(sorted(pending)), policy_module.load(root).fingerprint,
            lifecycle.tombstone_snapshot(root).fingerprint, view.visible is None,
        )
        with _LOCK:
            held = _OFFERS.get(key)
        if held is not None and held.token == token and _now() - held.listed_at < RELIST_SECONDS:
            return held, view
        entries = skills_context.live_skills(view, catalogue, set(pending))
    finally:
        catalogue.close()
    # A name outside the Agent Skills format is refused by the client; a name two skills share names no one of them.
    named = [entry for entry in entries if vault_skills.name_fits_format(entry.skill)]
    shared = {name for name, count in Counter(entry.skill for entry in named).items() if count > 1}
    named = [entry for entry in named if entry.skill not in shared]
    # The unit decision that admits a catalogue line, so a release-gated vault withholds a skill here as it does there.
    verdicts = egress.classify_units(
        root,
        [skills_context.served_unit({"ref": entry.ref or entry.path, "name": entry.skill}, entry.path) for entry in named],
        purpose=view.purpose,
    )
    skills = {
        entry.skill: _Skill(entry.skill, entry.path, entry.ref or entry.path, entry.source_signature)
        for entry, verdict in zip(named, verdicts, strict=True)
        if verdict == egress.UNIT_KEPT
    }
    skillset = hashlib.sha256(json.dumps(sorted((skill.path, skill.name) for skill in skills.values())).encode()).hexdigest()
    offer = _Offer(token, _now(), view, skills, skillset, {})
    with _LOCK:
        if len(_OFFERS) >= _CACHE_MAX:
            _OFFERS.clear()
        _OFFERS[key] = offer
    return offer, view


def _text(raw: bytes) -> str | None:
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return None


def _served_bytes(raw: bytes) -> bytes:
    """A file as it is served: text goes through the credential scrubber that every other read passes, bytes that are no text do not."""
    text = _text(raw)
    if text is None:
        return raw
    cleaned, _hit = scrubber.scrub_text(text)
    return raw if cleaned == text else cleaned.encode("utf-8")


def _read(root: Path, ref: str) -> bytes | None:
    try:
        return reserved_paths.read_generic_bytes(root, ref).data
    except reserved_paths.ReservedPathLeafError:
        return None


def _file_digest(root: Path, file: skill_files.FolderFile) -> tuple[str, int] | None:
    """The digest and length of a file's served bytes, read again only when its size or modification time moved."""
    key = (str(root), file.ref)
    with _LOCK:
        known = _DIGESTS.get(key)
    if known is not None and known[:2] == (file.size, file.modified):
        return known[2], known[3]
    raw = _read(root, file.ref)
    if raw is None:
        return None
    data = _served_bytes(raw)
    digest = "sha256:" + hashlib.sha256(data).hexdigest()
    with _LOCK:
        if len(_DIGESTS) >= _CACHE_MAX:
            _DIGESTS.clear()
        _DIGESTS[key] = (file.size, file.modified, digest, len(data))
    return digest, len(data)


def _trailer(root: Path, offer: _Offer, skill: _Skill, body: str) -> str:
    """The `skill` block of a read, as the delimited text that ends a served `SKILL.md`.

    A client reads this file and never calls `read_page`, so the follow text and the linked skills arrive here. The
    follow text is the one `skill_block` gives a page read. A linked skill is named only when this extension lists it,
    because the client reaches no other, and as "from this server" because the client chooses the server's key.
    """
    block = skill_block.live(root, skill.path, body, caller=offer.view)
    linked = [item["name"] for item in block["skills"] if item["name"] in offer.skills and item["name"] != skill.name]
    lines = [TRAILER_BEGIN, block["follow"]]
    if linked:
        lines.append("Skills this skill links: " + "; ".join(f"the skill `{name}` from this server" for name in linked) + ".")
    lines.append(TRAILER_END)
    return "\n\n" + "\n".join(lines) + "\n"


def _json_safe(value: Any) -> Any:
    """A frontmatter value as JSON carries it; a date is its ISO text, as a YAML 1.2 reader reads an unquoted date."""
    return json.loads(json.dumps(value, default=lambda item: item.isoformat() if hasattr(item, "isoformat") else str(item)))


def _build(root: Path, offer: _Offer, skill: _Skill, listed: skill_files.FolderFiles, stamp: tuple[Any, ...]) -> _Served | None:
    raw = _read(root, skill.path)
    page = None if raw is None else _text(raw)
    if page is None:
        return None
    page = scrubber.scrub_text(page)[0]
    frontmatter, body, _ = vault.parse_frontmatter(page)
    # The client compares the served frontmatter with the listed one field by field, so the list is read from the served bytes.
    if frontmatter.get("name") != skill.name or not isinstance(frontmatter.get("description"), str):
        return None
    data = (page + _trailer(root, offer, skill, body)).encode("utf-8")
    resources = [{"uri": uri(skill.name), "digest": "sha256:" + hashlib.sha256(data).hexdigest(), "size": len(data)}]
    total = len(data)
    for file in listed.files:
        digested = _file_digest(root, file)
        if digested is None:
            return None
        total += digested[1]
        resources.append({"uri": uri(skill.name, file.path), "digest": digested[0], "size": digested[1]})
    if total > skill_files.SERVED_MAX_BYTES:
        return None
    return _Served(stamp, data, _json_safe(frontmatter), tuple(resources), {file.path: file.ref for file in listed.files})


def _serve(root: Path, offer: _Offer, skill: _Skill) -> _Served | None:
    """The skill as served, or None when it cannot be served whole: a manifest must list every file, so a skill past the limits is not offered.

    The offer keeps the answer, so the folder is listed once per offer. When a new offer lists it again, the digests
    of files whose size and modification time have not moved, and the bytes of a page and its trailer whose catalogue
    signature and offered set have not moved, are not read or hashed again.
    """
    with _LOCK:
        if skill.name in offer.served:
            return offer.served[skill.name]
    served = _listed(root, offer, skill)
    with _LOCK:
        offer.served[skill.name] = served
    return served


def _listed(root: Path, offer: _Offer, skill: _Skill) -> _Served | None:
    listed = skill_files.served_files(root, skill.path)
    if listed is None:
        return None
    stamp = (skill.signature, offer.skillset, tuple((file.path, file.size, file.modified) for file in listed.files))
    key = (str(root), skill.path)
    with _LOCK:
        held = _SERVED.get(key)
    if held is not None and held.stamp == stamp:
        return held
    built = _build(root, offer, skill, listed, stamp)
    if built is not None:
        with _LOCK:
            if len(_SERVED) >= _CACHE_MAX:
                _SERVED.clear()
            _SERVED[key] = built
    return built


def _entry(skill: _Skill, served: _Served) -> dict[str, Any]:
    return {"uri": uri(skill.name), "frontmatter": served.frontmatter, "resources": list(served.resources)}


def _not_found(target: str) -> MCPError:
    return MCPError(code=INVALID_PARAMS, message=f"Skill not found: {target!r}", data={"uri": target})


def _cursor(name: str) -> str:
    return base64.urlsafe_b64encode(json.dumps({"after": name}).encode()).decode().rstrip("=")


def _after(cursor: str | None) -> str:
    """The name a cursor resumes after; INVALID_PARAMS for a cursor this list did not issue."""
    if cursor is None:
        return ""
    try:
        after = json.loads(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))["after"]
    except (ValueError, KeyError, TypeError, binascii.Error):
        after = None
    if not isinstance(after, str):
        raise MCPError(code=INVALID_PARAMS, message="Invalid cursor")
    return after


#: A list is never cached by the client: a skill the owner just wrote must show at its next fetch. The list is of one caller.
_RESULT = {"resultType": "complete", "ttlMs": 0, "cacheScope": "private"}


def list_skills(root: Path, who: principal.RequestPrincipal, cursor: str | None) -> dict[str, Any]:
    """One page of the caller's skills, by name; empty for a caller the extension does not serve."""
    after = _after(cursor)
    with principal.request_scope(who):
        offered = _offered(root, who)
        offer = None if offered is None else offered[0]
        entries: list[dict[str, Any]] = []
        last = ""
        more = False
        for name in sorted(offer.skills) if offer is not None else ():
            if name <= after:
                continue
            if len(entries) == PAGE_SIZE:
                more = True
                break
            served = _serve(root, offer, offer.skills[name])
            if served is not None:
                entries.append(_entry(offer.skills[name], served))
                last = name
    return {**_RESULT, "skills": entries, **({"nextCursor": _cursor(last)} if more else {})}


def _located(root: Path, who: principal.RequestPrincipal, name: str) -> tuple[context_views.CallerView, _Skill, _Served]:
    offered = _offered(root, who)
    skill = None if offered is None else offered[0].skills.get(name)
    served = None if offered is None or skill is None else _serve(root, offered[0], skill)
    if offered is None or skill is None or served is None:
        raise NotFoundError(f"Skill not found: {name!r}")
    return offered[1], skill, served


def get_skill(root: Path, who: principal.RequestPrincipal, target: str) -> dict[str, Any]:
    """The entry of the skill whose `SKILL.md` is at `target`; INVALID_PARAMS for any other URI or a skill not offered."""
    name, _, path = target.removeprefix(SCHEME).partition("/")
    if not target.startswith(SCHEME) or path != vault_skills.SKILL_FILE:
        raise _not_found(target)
    with principal.request_scope(who):
        try:
            _view, skill, served = _located(root, who, name)
        except NotFoundError:
            raise _not_found(target) from None
    return {**_RESULT, "skill": _entry(skill, served)}


def read_skill_file(root: Path, who: principal.RequestPrincipal, name: str, path: str) -> ResourceResult:
    """The bytes of one file of a skill, as its manifest digests them; NotFoundError for a skill or file not offered.

    `path` is the URI's path after the transport has decoded it, as the folder lists it.

    A read of the skill's `SKILL.md` records one invocation row (`served_context.record_invocation`).
    """
    with principal.request_scope(who):
        view, skill, served = _located(root, who, name)
        if path == vault_skills.SKILL_FILE:
            served_context.record_invocation(root, ref=skill.ref, audience=who.audience_id, binding=view.binding)
            data, mime = served.skill_md, "text/markdown"
        else:
            ref = served.files.get(path)
            raw = None if ref is None else _read(root, ref)
            if raw is None:
                raise NotFoundError(f"Skill file not found: {uri(name, path)!r}")
            data, mime = _served_bytes(raw), mimetypes.guess_type(path)[0] or "text/plain"
    text = _text(data)
    return ResourceResult([ResourceContent(data if text is None else text, mime_type=mime if text is not None else "application/octet-stream")])


class _GetParams(RequestParams):
    uri: str


class SkillsExtension(ServerExtension):
    """Declares the extension and answers its two methods; the reads are the `skill://` resource registered beside it."""

    identifier = IDENTIFIER

    def __init__(self, root: Path) -> None:
        self._root = root
        self._versions = frozenset({PROTOCOL_VERSION})

    def methods(self) -> tuple[MethodBinding, ...]:
        return (
            MethodBinding("skills/list", PaginatedRequestParams, self._on_list, protocol_versions=self._versions),
            MethodBinding("skills/get", _GetParams, self._on_get, protocol_versions=self._versions),
        )

    async def _on_list(self, _ctx: Any, params: PaginatedRequestParams) -> dict[str, Any]:
        return await _in_thread(self._root, list_skills, params.cursor)

    async def _on_get(self, _ctx: Any, params: _GetParams) -> dict[str, Any]:
        return await _in_thread(self._root, get_skill, params.uri)


async def _in_thread(root: Path, work: Callable[..., Any], *arguments: Any) -> Any:
    """Run one blocking read off the event loop for the caller this request resolves to.

    The caller is resolved here, inside the request context the extension machinery bound, and passed in: the worker
    thread builds its own request scope from it.
    """
    who = principal.resolve_mcp_principal()
    return await anyio.to_thread.run_sync(ownership.reader(lambda: work(root, who, *arguments), vault_root=root))


def register(mcp: FastMCP, *, vault_root: Path) -> None:
    """Declare the extension on `mcp` and register the `skill://` resource that serves its files."""
    mcp.add_extension(SkillsExtension(vault_root))

    # The library calls a plain function on the event loop, so the read is a coroutine that runs it on a worker thread,
    # as the two methods do: a folder listing or a large file must not stall the worker's other requests.
    @mcp.resource(
        f"{SCHEME}{{name}}/{{path*}}",
        name="skill_file",
        description="A file of a skill the extension lists, by the URI its manifest gives.",
    )
    async def skill_file(name: str, path: str) -> ResourceResult:
        return await _in_thread(vault_root, read_skill_file, name, path)


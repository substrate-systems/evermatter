"""The vault's live skills served through the MCP skills extension (SEP-2640).

A client that declared `io.modelcontextprotocol/skills` lists each skill the way it lists its own: `skills/list` and
`skills/get` return a skill's frontmatter and a manifest of its files with their sizes and SHA-256 digests, and
`resources/read` on `skill://<name>/<file>` returns a file. The client refuses a skill whose bytes differ from the
digest it was told, so every digest here covers exactly the bytes a read serves, and one function builds both.

Only a caller with an unrestricted view is served. Serving a restricted caller would need its own redacted bytes and
its own digest for every skill, so that caller gets an empty list and a not-found read, and keeps the catalogue and
`read_page`, which apply egress to each link. `EVERMATTER_ACTIVATION_SKILLS=off` empties the list for every caller.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import mimetypes
import re
import threading
import time
from collections import Counter, OrderedDict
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
#: A page of the list; an entry is atomic, so the count is of skills and never of their files. A new offer walks and
#: releases every folder on the page, so the size bounds a cold page's cost; the design's list budget sets it.
PAGE_SIZE = skill_files.SKILLS_PER_PAGE

#: What marks the trailer that a served `SKILL.md` carries beyond its page.
TRAILER_BEGIN = "<!-- evermatter:skill-notes:begin -->"
TRAILER_END = "<!-- evermatter:skill-notes:end -->"

#: The cached offers and skills are rebuilt on demand, so a full cache of them is emptied; the file digests evict their
#: least recently used entry instead.
_CACHE_MAX = 4096
_LOCK = threading.Lock()

#: How long an offer serves its folder listings. Every page edit moves the catalogue's token and ends the offer at once;
#: in a file-mode vault nothing moves when a script or an image changes, so such an edit reaches the list within this,
#: and a read of the changed file at once (`read_skill_file`).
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

    #: `(root, audience, purpose)`: whose offer this is.
    key: tuple[str, str, str | None]
    token: tuple[Any, ...]
    listed_at: float
    view: context_views.CallerView
    skills: dict[str, _Skill]
    skillset: str
    served: dict[str, _Served | None]


@dataclass(frozen=True, slots=True)
class _Served:
    """One skill as the caller is served it: the bytes of `SKILL.md`, its frontmatter and its manifest."""

    #: The page's catalogue signature and the offered set that its trailer was written for.
    stamp: tuple[str, str]
    skill_md: bytes
    frontmatter: dict[str, Any]
    resources: tuple[dict[str, Any], ...]
    #: Each supporting file by its path relative to the skill's folder, with the size and modification time it was digested at.
    files: dict[str, skill_files.FolderFile]


@dataclass(frozen=True, slots=True)
class _Held:
    """A skill's folder as one caller was last served it, kept across offers.

    `walk` is the folder's walk with the governance it was released under; while a new offer walks the same, the egress
    pass is not run again for it, and while the page and the offered set are also unchanged, neither is the build.
    """

    walk: tuple[Any, ...]
    files: skill_files.FolderFiles | None
    served: _Served | None


#: `(root, audience, purpose, skill page) -> what that caller was last served of the skill`.
_HELD: dict[tuple[str, str, str | None, str], _Held] = {}
#: `(root, audience, purpose) -> offer`: a list, a get and every read after them reuse one offer while its token holds.
_OFFERS: dict[tuple[str, str, str | None], _Offer] = {}
#: `(root, ref) -> (size on disk, modified, digest of the served bytes, length of the served bytes)`. The least recently
#: used entry leaves first, so a list of more files than the cache holds no longer drops every digest at once.
_DIGESTS: OrderedDict[tuple[str, str], tuple[int, float, str, int]] = OrderedDict()


def uri(name: str, path: str = vault_skills.SKILL_FILE) -> str:
    """The URI of one file of a skill; a path is escaped as a URI path is."""
    return f"{SCHEME}{name}/{quote(path, safe='/')}"


def _offered(root: Path, who: principal.RequestPrincipal) -> tuple[_Offer, context_views.CallerView] | None:
    """The skills this caller is offered and the caller's view, or None when the extension serves it none.

    A caller from whom egress could withhold anything, or whose connector has a ceiling, is served none: its bytes
    would need a redaction of their own, and the client refuses bytes that differ from the digest it holds. The view's
    own filter does not decide this, because a bound store gives the owner's view one too. None is also answered
    while the catalogue is not ready, and when `EVERMATTER_ACTIVATION_SKILLS=off`.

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
    offer = _Offer(key, token, _now(), view, skills, skillset, {})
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
        if known is not None:
            _DIGESTS.move_to_end(key)
    if known is not None and known[:2] == (file.size, file.modified):
        return known[2], known[3]
    raw = _read(root, file.ref)
    if raw is None:
        return None
    data = _served_bytes(raw)
    digest = "sha256:" + hashlib.sha256(data).hexdigest()
    with _LOCK:
        _DIGESTS[key] = (file.size, file.modified, digest, len(data))
        _DIGESTS.move_to_end(key)
        if len(_DIGESTS) > _CACHE_MAX:
            _DIGESTS.popitem(last=False)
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


#: The characters YAML does not take raw or reads as a line break (YAML 1.2.2, sections 5.1 and 5.4; YAML 1.1 adds
#: U+0085): a closed set the specification fixes. JSON leaves them raw, so they are escaped inside its strings.
_YAML_UNSAFE = re.compile("[\x7f-\x9f\u2028\u2029\ud800-\udfff\ufffe\uffff]")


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
    text = json.dumps(value, ensure_ascii=False, allow_nan=False)
    if isinstance(value, float):
        mantissa, exponent, power = text.partition("e")
        if exponent and "." not in mantissa:
            return f"{mantissa}.0e{power}"
    return text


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
        return {_json_key(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    if value is None or isinstance(value, (str, bool, int, float)):
        return value
    return value.isoformat() if hasattr(value, "isoformat") else str(value)


def _json_key(key: Any) -> str:
    if isinstance(key, str):
        return key
    return key.isoformat() if hasattr(key, "isoformat") else json.dumps(key)


def _build(root: Path, offer: _Offer, skill: _Skill, listed: skill_files.FolderFiles) -> _Served | None:
    raw = _read(root, skill.path)
    page = None if raw is None else _text(raw)
    if page is None:
        return None
    page = scrubber.scrub_text(page)[0]
    parsed, body, _ = vault.parse_frontmatter(page)
    try:
        frontmatter = _json_safe(parsed)
        head = _served_frontmatter(frontmatter)
    except (ValueError, TypeError, RecursionError):
        # A NaN or infinite float has no JSON spelling, a binary key has no text, and an anchor that refers to itself
        # never ends: this skill drops out alone, not the whole page.
        return None
    if frontmatter.get("name") != skill.name or not isinstance(frontmatter.get("description"), str):
        return None
    if scrubber.scrub_text(head)[0] != head:
        # The page was scrubbed as written, and a YAML escape such as `\x41` spells a credential only once decoded.
        # A scrubbed head would no longer match the list, so the skill is withheld, which keeps it out of the list too.
        return None
    data = (head + "\n" + body + _trailer(root, offer, skill, body)).encode("utf-8")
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
    return _Served(
        (skill.signature, offer.skillset), data, frontmatter, tuple(resources),
        {file.path: file for file in listed.files},
    )


def _serve(root: Path, offer: _Offer, skills: list[_Skill]) -> dict[str, _Served | None]:
    """Each skill as served, by name, or None for one that cannot be served whole: a manifest must list every file, so a
    skill past the limits is not offered.

    The offer keeps each answer, so a list, a get and the reads after them walk a folder once per offer. The skills an
    offer has not served yet are walked together and released in one egress pass (`_manifests`).
    """
    with _LOCK:
        known = {skill.name: offer.served[skill.name] for skill in skills if skill.name in offer.served}
    missing = [skill for skill in skills if skill.name not in known]
    if missing:
        built = _manifests(root, offer, missing)
        with _LOCK:
            offer.served.update(built)
        known.update(built)
    return known


def _manifests(root: Path, offer: _Offer, skills: list[_Skill]) -> dict[str, _Served | None]:
    """The skills built for an offer: one walk of their folders and one egress pass over the folders whose walk moved.

    A folder whose walk is unchanged under the same governance keeps the files it was released with, so a new offer
    after a page edit or `RELIST_SECONDS` runs no egress pass for it. A skill whose files, page signature and offered set
    are all unchanged keeps its built bytes and digests.
    """
    walks = skill_files.walk_folders(root, [skill.path for skill in skills])
    # The policy, the tombstones and whether the view filters: what decides a file's release besides the walk.
    governance = offer.token[2:]
    with _LOCK:
        held = {skill.name: _HELD.get((*offer.key, skill.path)) for skill in skills}
    stamps = {skill.name: (governance, walks[skill.path]) for skill in skills}
    moved = {
        skill.path: walks[skill.path] for skill in skills
        if held[skill.name] is None or held[skill.name].walk != stamps[skill.name]
    }
    # One download consult serves the folder pass and the SKILL.md check; it reads the policy and the
    # tombstones once for the whole pass (`egress.release_download_filter`).
    downloadable = egress.release_download_filter(root)
    released = skill_files.release_folders(root, moved, downloadable=downloadable) if moved else {}
    built: dict[str, _Served | None] = {}
    for skill in skills:
        prior = held[skill.name]
        files = released[skill.path] if skill.path in moved else prior.files
        served = None
        if files is not None:
            reusable = prior is not None and prior.served is not None and prior.files == files
            served = prior.served if reusable and prior.served.stamp == (skill.signature, offer.skillset) else _build(root, offer, skill, files)
            if served is not None:
                # The manifest must not promise a page the read refuses; the listing consult leaves no receipt.
                if not downloadable(skill.path, snapshot=served.skill_md):
                    served = None
        built[skill.name] = served
        with _LOCK:
            if len(_HELD) >= _CACHE_MAX:
                _HELD.clear()
            _HELD[(*offer.key, skill.path)] = _Held(stamps[skill.name], files, served)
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
        names = [name for name in sorted(offer.skills) if name > after] if offer is not None else []
        page = names[:PAGE_SIZE]
        # A page holds fewer entries than its size when a skill on it cannot be served whole; the cursor still moves past it.
        served = _serve(root, offer, [offer.skills[name] for name in page]) if offer is not None else {}
        entries = [_entry(offer.skills[name], served[name]) for name in page if served[name] is not None]
    return {**_RESULT, "skills": entries, **({"nextCursor": _cursor(page[-1])} if len(names) > PAGE_SIZE else {})}


def _located(root: Path, who: principal.RequestPrincipal, name: str) -> tuple[_Offer, _Skill, _Served]:
    offered = _offered(root, who)
    skill = None if offered is None else offered[0].skills.get(name)
    served = None if offered is None or skill is None else _serve(root, offered[0], [skill])[skill.name]
    if offered is None or skill is None or served is None:
        raise NotFoundError(f"Skill not found: {name!r}")
    return offered[0], skill, served


def get_skill(root: Path, who: principal.RequestPrincipal, target: str) -> dict[str, Any]:
    """The entry of the skill whose `SKILL.md` is at `target`; INVALID_PARAMS for any other URI or a skill not offered."""
    name, _, path = target.removeprefix(SCHEME).partition("/")
    if not target.startswith(SCHEME) or path != vault_skills.SKILL_FILE:
        raise _not_found(target)
    with principal.request_scope(who):
        try:
            _offer, skill, served = _located(root, who, name)
        except NotFoundError:
            raise _not_found(target) from None
    return {**_RESULT, "skill": _entry(skill, served)}


def read_skill_file(root: Path, who: principal.RequestPrincipal, name: str, path: str) -> ResourceResult:
    """The bytes of one file of a skill, as its manifest digests them; NotFoundError for a skill or file not offered.

    `path` is the URI's path after the transport has decoded it, as the folder lists it.

    A read of the skill's `SKILL.md` records one invocation row (`served_context.record_invocation`).

    Any other file is read from the vault, so it may have changed since the offer digested it. A file whose size or
    modification time moved ends the caller's offer, and the read is answered from a new offer whose manifest digests the
    current bytes; a second move during that read is a not-found, so no read serves bytes its listed digest does not cover.
    """
    with principal.request_scope(who):
        offer, skill, served = _located(root, who, name)
        if path == vault_skills.SKILL_FILE:
            ref, data, mime = skill.path, served.skill_md, "text/markdown"
        else:
            ref, data = _current_file(root, who, name, path, offer, served)
            mime = mimetypes.guess_type(path)[0] or "text/plain"
        # A read hands over a file's complete bytes, so it needs full disclosure, not the listing floor.
        if not egress.release_allows_download(root, ref, principal=who, snapshot=data):
            raise NotFoundError(f"Skill file not found: {uri(name, path)!r}")
        if path == vault_skills.SKILL_FILE:
            served_context.record_invocation(root, ref=skill.ref, audience=who.audience_id, binding=offer.view.binding)
    text = _text(data)
    return ResourceResult([ResourceContent(data if text is None else text, mime_type=mime if text is not None else "application/octet-stream")])


def _current_file(root: Path, who: principal.RequestPrincipal, name: str, path: str, offer: _Offer, served: _Served) -> tuple[str, bytes]:
    """A supporting file's vault-relative ref and its served bytes, as the manifest of the caller's current offer digests them."""
    for attempt in range(2):
        file = served.files.get(path)
        try:
            snapshot = None if file is None else reserved_paths.read_generic_bytes(root, file.ref)
        except reserved_paths.ReservedPathLeafError:
            snapshot = None
        if file is None or snapshot is None:
            break
        if (len(snapshot.data), snapshot.mtime) == (file.size, file.modified):
            return file.ref, _served_bytes(snapshot.data)
        if attempt == 0:
            with _LOCK:
                if _OFFERS.get(offer.key) is offer:
                    del _OFFERS[offer.key]
            offer, _skill, served = _located(root, who, name)
    raise NotFoundError(f"Skill file not found: {uri(name, path)!r}")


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


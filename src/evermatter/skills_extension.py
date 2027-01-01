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
import threading
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NamedTuple
from urllib.parse import quote, unquote

import anyio
from fastmcp import FastMCP
from fastmcp.exceptions import NotFoundError
from fastmcp.resources import ResourceContent, ResourceResult
from fastmcp.server.extensions import MethodBinding, ServerExtension
from mcp.shared.exceptions import MCPError
from mcp_types import INVALID_PARAMS, PaginatedRequestParams, RequestParams

from . import (
    access,
    context_catalogue,
    context_views,
    find,
    reserved_paths,
    served_context,
    skill_block,
    skill_files,
    skill_serving,
    skills_context,
    state_paths,
    vault_skills,
)
from .collection_store import ownership
from .governance import connector_boundary, egress, lifecycle, principal
from .governance import policy as policy_module
from .vault_store import mode as store_mode
from .vault_store import read as store_read
from .working_set_runtime import DISABLED, READY, WARMING, name_lookup_stamp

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

#: The cached offers and skills are rebuilt on demand, so a full cache of them is emptied (`skill_serving` keeps the
#: file digests).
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
    #: Each supporting file and its advertised digest by path relative to the skill's folder.
    files: dict[str, tuple[skill_files.FolderFile, str]]


@dataclass(frozen=True, slots=True)
class _Held:
    """A skill's folder as one caller was last served it, kept across offers.

    `walk` is the folder's walk with the governance it was released under; while a new offer walks the same, the egress
    pass is not run again for it, and while the page and the offered set are also unchanged, neither is the build.
    """

    walk: tuple[Any, ...]
    files: skill_files.FolderFiles
    served: _Served | None


#: `(root, audience, purpose, skill page) -> what that caller was last served of the skill`.
_HELD: dict[tuple[str, str, str | None, str], _Held] = {}
#: `(root, audience, purpose) -> offer`: a list, a get and every read after them reuse one offer while its token holds.
_OFFERS: dict[tuple[str, str, str | None], _Offer] = {}


def uri(name: str, path: str = vault_skills.SKILL_FILE) -> str:
    """The URI of one file of a skill; a path is escaped as a URI path is."""
    return f"{SCHEME}{name}/{quote(path, safe='/')}"


def _offered(
    root: Path, who: principal.RequestPrincipal, *, catch_up: bool = False,
) -> tuple[_Offer, context_views.CallerView] | None:
    """The skills this caller is offered and the caller's view, or None when the extension serves it none.

    A caller from whom egress could withhold anything, or whose connector has a ceiling, is served none: its bytes
    would need a redaction of their own, and the client refuses bytes that differ from the digest it holds. The view's
    own filter does not decide this, because a bound store gives the owner's view one too. None is also answered
    while the catalogue is not ready, and when `EVERMATTER_ACTIVATION_SKILLS=off`.

    The offer is computed once per token: the catalogue's token and pending paths, the governance policy, the
    tombstones and the rules of `_access.yaml` that decide each skill's release, and whether the view filters. A list, a get and each read reuse it,
    and each skill's manifest built under it, for at most `RELIST_SECONDS`.
    """
    if not vault_skills.enabled() or not connector_boundary.unrestricted(root, who):
        return None
    if egress.caller_restricted(root, principal=who):
        return None
    # A store write acknowledges before derivation, so a list waits for it at its read door.
    with store_read.request_snapshot(root, catch_up=catch_up, holder="skills/offer"):
        return _catalogue_offer(root, who)


#: A retry sooner than this would meet the same build of the skill list, which reads every page.
_SKILL_LIST_RETRY_MS = 5000


class SkillListWarming(find.RetrievalIndexWarming):
    """A `skill://` address read before the list of skills is built. Every address gets it, so it names no skill."""

    # Declared again: the terminal filter reads each class's own declaration, not an inherited one.
    fixed_terminal = True
    MESSAGE = "The skill list is not ready yet; retry shortly. Nothing was read."
    REMEDIATION = "Retry the call shortly."

    def __init__(self) -> None:
        super().__init__(site="skill_list", retry_after_ms=_SKILL_LIST_RETRY_MS)


def _catalogue(root: Path) -> tuple[str, Any]:
    """The context catalogue's state, and the catalogue while it is ready. The one that takes it closes it."""
    # Without the current store stamp, even a held offer walks the whole catalogue on each unmanaged read.
    stamp = name_lookup_stamp(store_read.recall_checkpoint(root, "kb")) if store_mode.store_mode_for_reads(root) else ""
    state, catalogue, _stale = context_catalogue.ensure(root, freshness_stamp=stamp)
    return state, catalogue if state == READY else None


def _address_catalogue(root: Path) -> Any:
    """The catalogue to look a `skill://` address up in, or None while skills are switched off.

    While the list is being built every address is refused alike. A list that cannot be read is not promised to a retry.
    """
    if not vault_skills.enabled():
        return None
    state, catalogue = _catalogue(root)
    if state in (READY, DISABLED):
        return catalogue
    if state == WARMING:
        raise SkillListWarming()
    raise ValueError(
        "SKILL_LIST_UNAVAILABLE: the list of skills cannot be read on this server now, so no skill address opens. "
        "Search for the skill's name: reading its page lists its files with their refs. Nothing was read."
    )


def _offerable(root: Path, view: context_views.CallerView, entries: list[Any]) -> dict[str, _Skill]:
    """The catalogue's skill `entries` that a `skill://` address can name, by name."""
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
    return {
        entry.skill: _Skill(entry.skill, entry.path, entry.ref or entry.path, entry.source_signature)
        for entry, verdict in zip(named, verdicts, strict=True)
        if verdict == egress.UNIT_KEPT
    }


def file_path(root: Path, address: str) -> str:
    """The vault path of the file that `skill://<name>/<path>` names for the bound caller, for a page read to read.

    `<path>` is relative to the skill's folder, percent-encoded as `uri` writes it; no path and `SKILL.md` name the
    skill's page. The skill is looked up in the caller's own view and the read of the returned path takes its own release
    decision, so a caller this extension does not serve reads what that path gives it. A withheld, switched-off or
    unknown skill or file, or one in an `excluded` folder, is the same NOT_FOUND as any other address that names none. A file that is no UTF-8 text is
    UNREADABLE. Before the skill list is ready, the answer is one for every address (`_address_catalogue`).
    """
    name, _, path = address.removeprefix(SCHEME).partition("/")
    path = unquote(path) or vault_skills.SKILL_FILE
    catalogue = _address_catalogue(root)
    if catalogue is not None:
        view = context_views.CallerView.current(root)
        try:
            entries = skills_context.live_skills(view, catalogue, offer=vault_skills.served_to_client)
        finally:
            catalogue.close()
        # The catalogue can still hold a page of a folder that was closed since.
        shown = access.outside_excluded(root, view.sees) or view.sees
        skill = _offerable(root, view, [entry for entry in entries if entry.skill == name and shown(entry.path)]).get(name)
        if skill is not None:
            if path == vault_skills.SKILL_FILE:
                return skill.path
            # Only a listed file of this folder that the caller may read matches, so no `path` leads out of it.
            try:
                files = skill_files.list_files(root, skill.path, limit=skill_files.SCAN_MAX).files
            except skill_files.FolderUnread:
                files = ()  # such as a folder that changed during its walk: the refusal below says to retry
            file = next((file for file in files if file.path == path), None)
            if file is not None:
                if not skill_files.is_text(root, file):
                    raise ValueError(
                        f"UNREADABLE: file is not UTF-8 text, so a page read cannot open it. Open {address} with "
                        "this app's resource tool if it has one, or ask the person to open the file."
                    )
                return file.ref
    # One text for every address that finds nothing. The list can be behind the vault (`live_skills` leaves out a skill
    # page that waits for its fold), so it says to retry, and checks no state that would tell a withheld file apart.
    raise ValueError(
        f"NOT_FOUND: no skill file was found at {address}. A skill added or changed a moment ago can be missing for a "
        "short time, so retry shortly. `read_page` with `skill://<skill name>` lists that skill's files with their refs."
    )


def _catalogue_offer(root: Path, who: principal.RequestPrincipal) -> tuple[_Offer, context_views.CallerView] | None:
    view = context_views.CallerView.current(root)
    _state, catalogue = _catalogue(root)
    if catalogue is None:
        return None
    key = (str(root), who.audience_id, view.purpose)
    try:
        pending = catalogue.pending()
        token = (
            catalogue.token(), tuple(sorted(pending)), policy_module.load(root).fingerprint,
            lifecycle.tombstone_snapshot(root).fingerprint, access.policy_fingerprint(root), view.visible is None,
        )
        with _LOCK:
            held = _OFFERS.get(key)
        if held is not None and held.token == token and _now() - held.listed_at < RELIST_SECONDS:
            return held, view
        entries = skills_context.live_skills(view, catalogue, set(pending), offer=vault_skills.served_to_client)
    finally:
        catalogue.close()
    skills = _offerable(root, view, entries)
    skillset = hashlib.sha256(json.dumps(sorted((skill.path, skill.name) for skill in skills.values())).encode()).hexdigest()
    offer = _Offer(key, token, _now(), view, skills, skillset, {})
    with _LOCK:
        if len(_OFFERS) >= _CACHE_MAX:
            _OFFERS.clear()
        _OFFERS[key] = offer
    return offer, view


def _trailer(
    skill: _Skill, block: dict[str, Any], linked: list[str], files: tuple[skill_files.FolderFile, ...],
    left_out: list[skill_files.FolderFile], *, exact: bool,
) -> str:
    """The `skill` block of a read, as the delimited text that ends a served `SKILL.md`.

    A client reads this file and never calls `read_page`, so the follow text and the linked skills arrive here. The
    follow text is the one `skill_block` gives a page read. A linked skill is named only when this extension lists it,
    because the client reaches no other, and as "from this server" because the client chooses the server's key. An app
    without a resource tool reaches the skill's `files` by their addresses (`file_path`). Files that did not fit the extension's
    limits are named with the reason, and the same page read opens a text one of them.
    """
    lines = [TRAILER_BEGIN, block["follow"]]
    if linked:
        lines.append("Skills this skill links: " + "; ".join(f"the skill `{name}` from this server" for name in linked) + ".")
    if files:
        lines.append(f"Without a resource tool, `read_page` opens a supporting text file by `{SCHEME}{skill.name}/<path>`.")
    if "links_unchecked" in block:
        lines.append(block["links_unchecked"])
    if left_out:
        named = "; ".join(f"`{file.path}`" for file in left_out[:skill_files.BLOCK_FILES])
        more = len(left_out) - skill_files.BLOCK_FILES
        lines.append(
            "Not handed over with this skill, because its folder is too large: " + named
            + (f"; and {more} more" if more > 0 else "")
            + f". `read_page` opens a text file of them by `{SCHEME}{skill.name}/<path>`."
        )
    if not exact:
        lines.append(
            f"The skill's folder holds more than the {skill_files.SCAN_MAX} entries that were looked at, so further "
            "files are not named here. List the folder itself to see them."
        )
    lines.append(TRAILER_END)
    return "\n\n" + "\n".join(lines) + "\n"


def _build(root: Path, offer: _Offer, skill: _Skill, listed: skill_files.FolderFiles) -> _Served | None:
    served = skill_serving.serve(root, skill.path, listed.files)
    if isinstance(served, skill_serving.Withheld):
        return None
    page = served.page
    if page.frontmatter.get("name") != skill.name or not isinstance(page.frontmatter.get("description"), str):
        return None
    block = skill_block.live(root, skill.path, page.body, caller=offer.view)
    linked = [item["name"] for item in block["skills"] if item["name"] in offer.skills and item["name"] != skill.name]
    kept = list(zip(listed.files, served.digests, strict=True))
    left_out = list(listed.left_out)
    while True:
        trailer = _trailer(skill, block, linked, tuple(file for file, _ in kept), left_out, exact=listed.exact)
        data = (page.head + "\n" + page.body + trailer).encode("utf-8")
        if len(data) + sum(size for _file, (_digest, size) in kept) <= skill_files.SERVED_MAX_BYTES:
            break
        if not kept:
            return None
        # The page itself takes room too, and a file's served bytes can differ from its stored size.
        largest = max(kept, key=lambda item: item[1][1])
        kept.remove(largest)
        left_out = sorted([*left_out, largest[0]], key=lambda file: (file.path.lower(), file.path))
    resources = [{"uri": uri(skill.name), "digest": skill_serving.resource_digest(data), "size": len(data)}]
    resources += [
        {"uri": uri(skill.name, file.path), "digest": digest, "size": size} for file, (digest, size) in kept
    ]
    return _Served(
        (skill.signature, offer.skillset), data, page.frontmatter, tuple(resources),
        {file.path: (file, digest) for file, (digest, _size) in kept},
    )


def _serve(root: Path, offer: _Offer, skills: list[_Skill]) -> dict[str, _Served | None]:
    """Each skill as served, by name, or None for one whose page or listed files cannot be served exactly. A folder past
    the limits is served in part, and its `SKILL.md` names the files left out.

    The offer keeps each answer, so a list, a get and the reads after them walk a folder once per offer. The skills an
    offer has not served yet are walked together and released in one egress pass (`_manifests`). A skill that this pass
    leaves out is asked for again by the next call.
    """
    with _LOCK:
        known = {skill.name: offer.served[skill.name] for skill in skills if skill.name in offer.served}
    missing = [skill for skill in skills if skill.name not in known]
    if missing:
        # Pin after choosing the offer so a newer catalogue cannot label older bytes. Downloads check release afresh.
        with store_read.request_snapshot(root, holder="skills/manifest"):
            built = _manifests(root, offer, missing)
        with _LOCK:
            offer.served.update(built)
        known.update(built)
    return {skill.name: known.get(skill.name) for skill in skills}


def _manifests(root: Path, offer: _Offer, skills: list[_Skill]) -> dict[str, _Served | None]:
    """The skills built for an offer: one walk of their folders and one egress pass over the folders whose walk moved.

    A folder whose walk is unchanged under the same governance keeps the files it was released with, so a new offer
    after a page edit or `RELIST_SECONDS` runs no egress pass for it. A skill whose files, page signature and offered set
    are all unchanged keeps its built bytes and digests.

    A folder that is there and could not be listed now has files that nobody knows. Its skill keeps the ones that it was
    last released with under the same governance, and is left out when there are none: a manifest without them would tell
    the client that the skill has no such file. When one of those files changes while it is read, the manifest served before stands.
    """
    walks = skill_files.walk_folders(root, [skill.path for skill in skills])
    # The policy, the tombstones, the rules of `_access.yaml` and whether the view filters: what decides a file's release besides the walk.
    governance = offer.token[2:]
    with _LOCK:
        held = {skill.name: _HELD.get((*offer.key, skill.path)) for skill in skills}
    stamps = {skill.name: (governance, walks[skill.path]) for skill in skills}
    moved = {
        skill.path: walks[skill.path] for skill in skills
        if walks[skill.path].listed and (held[skill.name] is None or held[skill.name].walk != stamps[skill.name])
    }
    # One download consult serves the folder pass and the SKILL.md check; it reads the policy and the
    # tombstones once for the whole pass (`egress.release_download_filter`).
    downloadable = egress.release_download_filter(root)
    released = skill_files.release_folders(root, moved, downloadable=downloadable) if moved else {}
    built: dict[str, _Served | None] = {}
    for skill in skills:
        prior = held[skill.name]
        lasts = prior is not None and prior.walk[0] == governance
        if not walks[skill.path].listed:
            if not lasts:
                continue
            stamps[skill.name] = prior.walk
        files = released[skill.path] if skill.path in moved else prior.files
        served = None
        reusable = prior is not None and prior.served is not None and prior.files == files
        if reusable and prior.served.stamp == (skill.signature, offer.skillset):
            served = prior.served
        else:
            try:
                served = _build(root, offer, skill, files)
            except reserved_paths.ReservedPathLeafError:
                # The file changed during the read. Refresh this skill's walk and release once.
                refreshed = skill_files.walk_folders(root, [skill.path])
                if refreshed[skill.path].listed:
                    stamps[skill.name] = (governance, refreshed[skill.path])
                    files = skill_files.release_folders(root, refreshed, downloadable=downloadable)[skill.path]
                    try:
                        served = _build(root, offer, skill, files)
                    except reserved_paths.ReservedPathLeafError:
                        served = None
                elif lasts and prior.served is not None:
                    stamps[skill.name], files, served = prior.walk, prior.files, prior.served
                else:
                    continue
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
    with principal.request_scope(who), state_paths.resolution_scope():
        offered = _offered(root, who, catch_up=True)
        offer = None if offered is None else offered[0]
        names = [name for name in sorted(offer.skills) if name > after] if offer is not None else []
        page = names[:PAGE_SIZE]
        # A page holds fewer entries than its size when a skill on it cannot be served exactly; the cursor still moves past it.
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
    with principal.request_scope(who), state_paths.resolution_scope():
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
    with principal.request_scope(who), state_paths.resolution_scope():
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
    text = skill_serving.text(data)
    return ResourceResult([ResourceContent(data if text is None else text, mime_type=mime if text is not None else "application/octet-stream")])


def _current_file(root: Path, who: principal.RequestPrincipal, name: str, path: str, offer: _Offer, served: _Served) -> tuple[str, bytes]:
    """A supporting file's vault-relative ref and its served bytes, as the manifest of the caller's current offer digests them."""
    for attempt in range(2):
        listed = served.files.get(path)
        if listed is None:
            break
        file, digest = listed
        try:
            snapshot = reserved_paths.read_generic_bytes(root, file.ref)
        except reserved_paths.ReservedPathLeafError as error:
            if error.code not in reserved_paths.CHANGE_CODES:
                break
            snapshot = None
        if snapshot is not None and (len(snapshot.data), snapshot.mtime) == (file.size, file.modified):
            data = skill_serving.served_bytes(snapshot.data)
            if skill_serving.resource_digest(data) == digest:
                return file.ref, data
            # A replacement can keep the file's size and modification time.
            skill_serving.forget_file_digest(root, file.ref)
        if attempt == 0:
            with _LOCK:
                if _OFFERS.get(offer.key) is offer:
                    del _OFFERS[offer.key]
                _HELD.pop((*offer.key, offer.skills[name].path), None)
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


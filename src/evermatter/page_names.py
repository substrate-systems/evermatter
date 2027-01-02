"""Name a page by its title or a short id, wherever a tool takes a page path.

`resolve_page` is the one resolver for every parameter that names a page. A path, a memory ref and
a KB shorthand keep the meaning they had. Two more spellings now name a page:

* a title, found through the writer resolver (`_default_resolver`): in store mode the resident
  corpus that every commit advances, else `find.shared_resolver`, so a page created a second ago
  resolves; a call under a request budget never builds one itself, and refuses with
  `PageTitlesWarming` when the background build outlasts its short wait;
* a short id, `<7 base32 of exomem_id>.<4 base32 of the content hash>`: the head names the page and
  survives edits and moves, the tail names the version the caller read. The identity
  rows find it without the title index; only an id that they do not name is looked for there.

Disclosure comes first. The visibility filter runs before anything is counted or read, so a withheld
duplicate neither causes an ambiguity nor appears as a candidate, and a title that only withheld
pages hold resolves to nothing, exactly like an unknown title.
"""

from __future__ import annotations

import base64
import difflib
import time
import unicodedata
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from . import (
    access,
    call_spans,
    capabilities,
    context_refs,
    find,
    find_corpus,
    find_results,
    lifecycle_statuses,
    memory_refs,
    note_types,
    page_ids,
    read_door,
    request_budget,
    reserved_paths,
    semantic_contract,
    source_corrections,
    vault,
    vault_skills,
    writer_lease,
)
from .cli_ops import OpError
from .governance import egress, projection_runtime
from .governance.principal import invocation_served
from .kbdir import kb_page_target, managed_join

#: A refusal names at most this many pages to choose from.
MAX_CANDIDATES = 5
#: Newest-first ordering reads the frontmatter of the candidates, so the read is bounded.
_MAX_CANDIDATES_READ = 100
#: A refusal for a name that matches no page offers at most this many near titles.
MAX_NEAR_TITLES = 3
#: The retry names the id of the page the caller picks; the caller fills it in.
ID_PLACEHOLDER = "<id>"
#: Pages that share one id (a copied file) cannot be told apart by it, so the retry names a path.
PATH_PLACEHOLDER = "<path>"


@dataclass(frozen=True, slots=True)
class PageIdentity:
    """What one page's current bytes say about it."""

    path: str
    title: str
    type: str | None
    date: str | None
    id: str
    content_hash: str
    #: The skill's `name` when the page is a vault skill, whose file name is always `SKILL.md`.
    skill_name: str | None = None

    @property
    def write_title(self) -> str:
        """The name a write receipt gives the page: a skill's own name, since every skill's file title is `SKILL`."""
        return self.skill_name or self.title

    def row(self) -> dict[str, Any]:
        return {"title": self.title, "type": self.type, "date": self.date, "id": self.id}


def read_identity(root: Path, rel_path: str) -> PageIdentity | None:
    """The identity of the Markdown page at `rel_path`, read from its bytes; None if unreadable."""
    if not rel_path.endswith(".md"):
        return None
    try:
        raw = (Path(root) / rel_path).read_bytes()
    except OSError:
        return None
    identity = identity_from_bytes(root, rel_path, raw)
    # A reply gets these names after the release has judged it, so a title that names a page is judged here.
    if identity is not None and (by_view := egress.stored_values_by_view(root)) is not None:
        title, skill_name = by_view([identity.title, identity.skill_name])
        identity = replace(identity, title=title, skill_name=skill_name)
    return identity


def identity_from_bytes(root: Path, rel_path: str, raw: bytes) -> PageIdentity | None:
    """`read_identity` for a page's bytes, such as a stored page's, instead of its file."""
    if not rel_path.endswith(".md"):
        return None
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return None
    digest = vault.content_hash(text)
    frontmatter, body, _ = vault.parse_frontmatter(text.replace("\r\n", "\n").replace("\r", "\n"))
    row = memory_refs.identity_row(Path(root), rel_path, raw)
    exomem_id = row[1] if row is not None and row[4] == "valid" else None
    stamp = frontmatter.get("updated") or frontmatter.get("created")
    date = stamp.isoformat() if hasattr(stamp, "isoformat") else stamp
    kind = frontmatter.get("type")
    return PageIdentity(
        path=rel_path,
        title=vault.resolve_display_title(frontmatter, body, rel_path),
        type=str(kind) if kind else None,
        date=str(date) if date else None,
        id=page_ids.page_id(exomem_id, rel_path, digest),
        content_hash=digest,
        skill_name=skill.name if (skill := vault_skills.recognise(rel_path, frontmatter)) else None,
    )


class AmbiguousTitle(OpError):
    """Several pages the caller may see answer one name; the refusal lists up to `MAX_CANDIDATES`."""


#: How long a caller waits before it names the page again: the refusal started the one background
#: build of the title index, which reads every page, so an instant retry would meet the same miss.
_TITLES_WARMING_RETRY_MS = 5000
#: How long a call under a request budget waits for the background build of the title index before it
#: refuses: a small vault's build ends within it, and a large one's never holds a request for its whole run.
_TITLES_BUILD_WAIT_SECONDS = 3.0


class PageTitlesWarming(find.RetrievalIndexWarming):
    """A call under a request budget named a page by title, or by an id that no identity row holds, before the title index was ready.

    The resolver that answers such a name is built from every page of the vault, which a request must
    not wait for. A subclass, so it keeps the retryable `RETRIEVAL_INDEX_WARMING` code and retry fields
    and only its message differs; a path or id still names the page at once. The message and details
    are fixed text and the closed `site`, so the terminal filter has nothing in them to scan.
    """

    # Declared again: the terminal filter reads each class's own declaration, not an inherited one.
    fixed_terminal = True
    MESSAGE = "page titles are not ready yet; retry shortly, or name the page by its path or id"
    REMEDIATION = (
        "Retry the call shortly, or name the page by its path or id: those need no title index."
    )

    def __init__(self) -> None:
        super().__init__(site="page_names", retry_after_ms=_TITLES_WARMING_RETRY_MS)


class PageLookupDeadline(find.RetrievalIndexWarming):
    """A lookup needs to stop before spending its response allowance."""

    fixed_terminal = True
    MESSAGE = "The page lookup ran out of time."
    REMEDIATION = "Retry the same request shortly."

    def __init__(self) -> None:
        super().__init__(
            site="page_names", status="temporarily_unavailable", retry_after_ms=_TITLES_WARMING_RETRY_MS
        )


def non_page_reference_refusal(value: object) -> ValueError | None:
    """The `INVALID_REFERENCE` refusal for a reference that names no page, else None.

    A page parameter takes a path, a title, a memory ref (`memory/`), or a `vault/` or `source/` ref that
    names a path; those are the only reference namespaces that `memory_refs.resolve_identifier` answers
    with a page. Any other reference, such as the one a queued save answers with, names something else,
    and passing it on would only end as a note that does not exist. The refusal names what the caller passed
    and the input that names a note.
    """
    raw = str(value or "").strip()
    if not memory_refs.names_reference(raw):
        return None
    # The namespaces this lookup resolves to a page; they are fixed by `memory_refs.resolve_identifier`.
    page_namespaces = (memory_refs.NAMESPACE, context_refs.VAULT, context_refs.SOURCE)
    if any(context_refs.parse_ref(raw, namespace) is not None for namespace in page_namespaces):
        # `read_page` answers a unit as `<note ref>#<anchor>`: the note is the part before the `#`.
        unit_rest = context_refs.parse_ref(raw, memory_refs.NAMESPACE) or ""
        note_id = memory_refs.normalize_id(unit_rest.partition("#")[0]) if "#" in unit_rest else None
        if note_id is not None:
            return ValueError(
                f"INVALID_REFERENCE: {raw!r} is a reference to one unit of a note, not to the note. "
                f"Remediation: Name the note by its reference {memory_refs.memory_ref(note_id)}, its title or its path."
            )
        return None
    from . import write_intake

    held = context_refs.parse_ref(raw, write_intake.NAMESPACE) is not None
    what = (
        "a queued save's reference, not a note"
        if held else "a reference to something other than a note"
    )
    step = (
        " A queued save has no note until it is applied: wait until its receipt says it is applied, "
        "then use the note reference or path that the applied receipt gives."
        if held else ""
    )
    return ValueError(
        f"INVALID_REFERENCE: {raw!r} is {what}. "
        "Remediation: Name the note by its reference "
        f"{memory_refs.REF_PREFIX}<id> (read_page returns it), its title or its path.{step}"
    )


def resolve_reference(root: Path, value: str, *, serve_stale: bool = False) -> str:
    """Resolve a path or memory ref to the page a caller may see, as every page parameter did.

    A command that goes on to write from the answer keeps the default. A read passes `serve_stale`,
    so the lookup answers from the identity projection even while the watcher publishes an outside
    edit, rather than scanning the vault. A reference that names no page is refused first
    (`non_page_reference_refusal`).
    """
    if (refusal := non_page_reference_refusal(value)) is not None:
        raise refusal
    classification = reserved_paths.classify_logical(value)
    if classification.invalid_code == "UNSAFE_NAME":
        # A syntax refusal answers the caller's spelling without consulting whether a file exists.
        raise ValueError(f"{classification.invalid_code}: {classification.reason}")
    try:
        resolved = egress.resolve_visible_identifier(root, value, serve_stale=serve_stale)
    except memory_refs.ReferenceError as exc:
        raise ValueError(f"{exc.code}: {exc.reason}") from exc
    if reserved_paths.classify_logical(resolved).blocked:
        raise ValueError("NOT_FOUND: memory identifier is unavailable")
    return resolved


def _spellings_by_root(raw: str) -> tuple[tuple[str, str], ...]:
    """(root, vault-relative file) for each file that `raw` can name as a path, in the order `resolve_page` tries them."""
    stem = raw.removesuffix(".md")
    return tuple((base, candidate) for base in ("", managed_join("")) for candidate in (f"{base}{raw}", f"{base}{stem}.md"))


def path_spellings(raw: str) -> tuple[str, ...]:
    """The vault-relative files that `raw` can name as a path, in the order `resolve_page` tries them."""
    return tuple(candidate for _, candidate in _spellings_by_root(raw))


def _nameable(root: Path) -> Callable[[str], bool] | None:
    """Whether a name may mean a page for this caller, None when every page counts."""
    return access.outside_excluded(root, egress.visible_page_filter(root))


def _named_file(root: Path, raw: str, visible: Callable[[str], bool] | None) -> str | None:
    """The vault-relative path of the file the caller may see that `raw` names as a vault- or KB-relative
    path, else None.

    Such a call keeps its meaning and needs no resolver: a path that exists is never a title. A file
    the caller may not see counts as no file, so that a title shaped like its path is judged as it
    would be in a vault without the file. The answer is `raw` under the root at which a spelling
    matched: a caller that resolves the path against the vault root, as original recovery does,
    cannot supply the managed-root prefix that `raw` may leave out.
    """
    from .vault_store import read

    with egress.decide_without_receipt(root):
        for base, candidate in _spellings_by_root(raw):
            try:
                if read.holds_file(root, candidate) and (visible is None or visible(candidate)):
                    # Never the matched `.md` spelling itself: a pooled or evicted original has no file at its
                    # own path, so its companion page matches, and answering that would read the page instead.
                    return f"{base}{raw}"
            except (OSError, ValueError):
                return None
    return None


def names_file(root: Path, value: str) -> bool:
    """Whether `value` names a file the caller may see by its path, which `resolve_page` answers before any id or
    title lookup, so a save that adds a page cannot make `value` name another page."""
    raw = str(value or "").strip()
    return bool(raw) and _named_file(root, raw, _nameable(root)) is not None


def _held_identities(root: Path, serve_stale: bool) -> tuple[Iterable[str], Iterable[str]]:
    """Every well-formed `exomem_id` that a file-mode vault holds, and the path of every page, from the
    identity projection or one scan."""
    snapshot = semantic_contract.current_reference_identity_snapshot(
        root, tolerate_external_pending=serve_stale
    )
    if snapshot is not None:
        return snapshot.reference_owners, snapshot.reference_paths
    pages = memory_refs.scan_page_ids(root)
    return [owner for _path, owner in pages if owner is not None], [path for path, _owner in pages]


def _default_resolver(root: Path, *, wait_for_build: bool = True):
    """The resolver a title or id is looked up in, when the caller supplies none.

    In store mode the resident corpus is the resolver every commit already advanced, so it answers
    without reading the vault again; `find.shared_resolver` is keyed on the store revision, which
    each commit, derivation slice and registry batch moves, so it rebuilt from every page on
    nearly every save. A corpus that is absent, behind or unproven answers None (no disk build is
    allowed here).
    Under a request budget the call borrows a current index or waits a few seconds for the one
    background build, and when that has not ended it raises `PageTitlesWarming`: a build reads every page,
    so a build inside a request can outlast its budget and hold up every request that waits for the same
    build. Without a budget (the CLI, operations) the shared resolver answers, building when it must.
    A later hint after a stopped lookup only borrows a current resolver, if time remains.
    """
    budget = request_budget.current()
    if not wait_for_build:
        request_budget.checkpoint()
        if budget is not None and budget.remaining() <= 0:
            return None
    # A fixed phase label; its one field names the route taken, a count.
    with call_spans.span("page_names.resolver", {}) as route:
        stored = find_corpus.store_serves(root)
        if stored:
            resident = (
                find.writer_resolver_snapshot(root, allow_disk=False)
                if budget is None and wait_for_build else semantic_contract.current_store_writer_resolver(root)
            )
            if resident is not None:
                route["resident"] = 1
                return resident
        if budget is None and wait_for_build:
            route["shared"] = 1
            return find.shared_resolver(root)
        # A file-mode writer snapshot walks every path to prove corpus membership even with disk builds off.
        borrow = find.borrow_query_resolver if stored else find.borrow_preview_resolver
        borrowed = borrow(root, schedule_rebuild=False)
        if borrowed is not None:
            route["borrowed"] = 1
            return borrowed
        if not wait_for_build:
            return None
        wait = min(
            _TITLES_BUILD_WAIT_SECONDS, budget.remaining(),
            budget.request.remaining() - request_budget.DELIVERY_RESERVE_SECONDS,
        )
        checkpoint = request_budget.current_checkpoint()
        if checkpoint is not None:
            wait = min(wait, checkpoint.remaining())
        if wait <= 0:
            route["deadline"] = 1
            raise PageLookupDeadline()
        if stored and semantic_contract.corpus_context_cache_enabled():
            built = find.await_store_title_resolver(root, wait)
        else:
            built = find.await_query_resolver_build(root, wait)
        if built is not None:
            route["awaited"] = 1
            return built
        route["warming"] = 1
        # Never None here: `resolve_page` would answer NOT_FOUND for a page that exists.
        raise PageTitlesWarming()


def _leading_digits(head: str) -> str:
    """The first 8 hex digits of each stored id with the head `head`, which holds the first 35 bits of an id.

    They narrow the owners before each survivor is checked in full.
    """
    return base64.b32decode((head + "a").upper()).hex()[:8]


def _owners_for_head(
    root: Path, head: str, *, serve_stale: bool, held: Iterable[str] | None = None
) -> dict[str, str]:
    """The stored ids whose head is `head`, each with the path of the page this caller may see.

    `held` gives the ids of a file-mode vault that the caller has already read. The ids come from the
    store or the identity projection, never from a page's file, so a page the store holds before its
    file is written still answers.
    """
    leading = _leading_digits(head)
    found: dict[str, str] = {}
    if held is None:
        held = memory_refs.store_owners_by_prefix(root, leading)
    if held is None:
        held = _held_identities(root, serve_stale)[0]
    with egress.decide_without_receipt(root):
        for owner in held:
            if not owner.startswith(leading) or page_ids.id_head(owner, "") != head:
                continue
            try:
                found[owner] = egress.resolve_visible_identifier(
                    root, memory_refs.memory_ref(owner), serve_stale=serve_stale
                )
            except memory_refs.ReferenceError as exc:
                if exc.code == "AMBIGUOUS_REFERENCE":
                    raise ValueError(f"{exc.code}: {exc.reason}") from exc
                # Held only by pages this caller may not see, or by none that exists now.
                continue
    return found


def memory_ref_of_id(root: Path, value: str) -> str | None:
    """The memory ref of the one page this caller may see whose short id `value` names, else None.

    None covers an id that names no such page, or several (a shared 35-bit head), and a page with no
    stored id, which has no memory ref to give. While pending identity cannot be proven the lookup
    raises `RetrievalIndexWarming`, so the caller can say that it could not tell.
    """
    raw = str(value or "").strip()
    if not page_ids.is_page_id(raw):
        return None
    owners = _owners_for_head(Path(root), raw.split(".", 1)[0], serve_stale=False)
    return memory_refs.memory_ref(next(iter(owners))) if len(owners) == 1 else None


def _paths_for_head(root: Path, head: str, *, serve_stale: bool) -> list[str]:
    """The pages this caller may see whose id head is `head`, from the identity rows, never the title index.

    None found proves no absence (see `_titled_for_head`). A page with no id of its own is named by a hash of its path; a stored id with the same head wins over it.
    """
    visible = _nameable(root)
    hashed = memory_refs.paths_by_path_head(root, head)
    if find_corpus.store_serves(root):
        owners = _owners_for_head(root, head, serve_stale=serve_stale)
        with egress.decide_without_receipt(root):
            return sorted(set(owners.values())) or [
                path for path in hashed or () if visible is None or visible(path)
            ]

    def unowned(paths: Iterable[str]) -> list[str]:
        with egress.decide_without_receipt(root):
            return sorted(
                path for path in paths if (visible is None or visible(path)) and _has_head(root, path, head)
            )

    # A file-mode vault without a current projection reads its stored ids from every page, so for a page that
    # the sidecar names the sidecar gives the stored ids too. A miss takes the long way: the sidecar can trail
    # a file. The caller sees no page behind a longer answer, since a withheld page counts as a miss.
    if paths := unowned(hashed or ()):
        held = memory_refs.sidecar_owners_by_prefix(root, _leading_digits(head))
        return sorted(set(_owners_for_head(root, head, serve_stale=serve_stale, held=held).values())) or paths
    held, pages = _held_identities(root, serve_stale)
    owners = _owners_for_head(root, head, serve_stale=serve_stale, held=held)
    return sorted(set(owners.values())) or unowned(
        path for path in pages if page_ids.id_head(None, path) == head
    )


def _titled_for_head(root: Path, head: str, resolver: Any) -> list[str]:
    """The pages in the title index that this caller may see, that hold no id and whose path hashes to `head`.

    It covers a page that the identity rows do not name, such as one outside the managed folder.
    """
    visible = _nameable(root)
    with egress.decide_without_receipt(root):
        return sorted({
            candidate.path
            for candidates in resolver.candidates_by_key.values()
            for candidate in candidates
            if page_ids.id_head(None, candidate.path) == head
            and (visible is None or visible(candidate.path))
            and _has_head(root, candidate.path, head)
        })


def _current(root: Path, paths: list[str]) -> list[str]:
    """The pages among `paths` whose status is not historical (superseded or retired).

    A historical page keeps its title as history, so a title it shares with a current page names that page.
    A page whose status cannot be classified counts as current, so it still takes part in the choice.
    """
    basis = lifecycle_statuses.Basis(root)
    current: list[str] = []
    for path in paths:
        # Not from the file, which can trail the commit that made the page historical.
        page = find_corpus.CACHE.get(Path(root) / path, Path(root))
        if page is None:
            current.append(path)
            continue
        lifecycle = basis.classify(page.frontmatter.get("status"), path=path, frontmatter=page.frontmatter)
        if lifecycle.lifecycle_class is None or not lifecycle.historical:
            current.append(path)
    return current


def _has_head(root: Path, rel_path: str, head: str) -> bool:
    """Whether `head` is the head of the short id of the page at `rel_path`."""
    found = read_identity(root, rel_path)
    return found is not None and found.id.split(".", 1)[0] == head


def _ambiguous(root: Path, paths: list[str], field: str, *, named: str) -> AmbiguousTitle:
    """The refusal for several visible pages that one value names; `named` says what they share,
    by the step that matched them (`resolve_page`)."""
    identities = [
        found
        for found in (read_identity(root, path) for path in paths[:_MAX_CANDIDATES_READ])
        if found is not None
    ]
    identities.sort(key=lambda found: found.date or "", reverse=True)
    shown_pages = identities[:MAX_CANDIDATES]
    # A copied page repeats its source's id, so an id cannot choose between them; their paths can.
    twins = len({found.id for found in shown_pages}) < len(shown_pages)
    candidates = [
        {**found.row(), "path": found.path} if twins else found.row() for found in shown_pages
    ]
    return AmbiguousTitle(
        "AMBIGUOUS_REFERENCE",
        f"{len(paths)} pages {named}.",
        details={
            "candidates": candidates,
            "retry_with": {field: PATH_PLACEHOLDER if twins else ID_PLACEHOLDER},
        },
    )


#: How much of a title's slug `may_answer_to` looks for. Any cut that a file name takes keeps more than this.
_NAME_START = 16


def given_names(title: Any, slug: Any) -> tuple[str, ...] | None:
    """The title and the `slug`, if any, that a save gives the page it adds, for `may_answer_to`; None where it
    names no title, since the server then chooses one."""
    if not isinstance(title, str) or not title.strip():
        return None
    return (title.strip(), slug) if isinstance(slug, str) and slug else (title.strip(),)


def may_answer_to(given: Iterable[str], name: str) -> bool:
    """Whether the page that a save adds may be the one that the bare `name` names, by its title or its file name.

    `given` holds the title and the `slug`, if any, that the save gives the page. A file name is that slug, or the
    title's slug or cleaned text, cut to a cap, after an optional date and before an optional number or tag
    (`vault.resolve_filename_slug`). Which of them a save writes is known only when it lands, so this asks whether
    `name` holds the start of any of them, and says True when unsure. It cannot tell for a title that has no slug
    of its own, or one past the cap, whose cut may drop any long word.
    """
    whole = vault.slugify_title(name, max_length=0).replace("-", "")

    def may(text: str) -> bool:
        slug = vault.slugify_title(text, max_length=0)
        return (
            vault.title_key(text) == vault.title_key(name)
            or slug == vault.slugify_title("") or len(slug) > vault.SLUG_MAX_LENGTH
            or slug.replace("-", "")[:_NAME_START] in whole
        )

    return any(map(may, given))


def prefer_editable(rel_path: str) -> bool:
    """Whether an edit can change the page at `rel_path`: not raw material or navigation."""
    name = rel_path.replace("\\", "/").rsplit("/", 1)[-1]
    return (
        vault.in_append_only_tree(rel_path) is None
        and name.casefold() not in find_corpus.NAVIGATION_BASENAMES
    )


def prefer_source(rel_path: str) -> bool:
    return vault.in_append_only_tree(rel_path) is not None


def resolve_page(
    root: Path,
    value: str,
    *,
    prefer: Callable[[str], bool] | None = None,
    field: str = "path",
    serve_stale: bool = False,
    resolver_for: Callable[[], Any | None] | None = None,
    by_stem: bool = False,
    resident_only: bool = False,
) -> str:
    """The path of the page `value` names, as a title or a short id when it is neither a ref nor a path.

    Order: a memory ref; an existing file path, answered as the caller's path under the root where it matched,
    never as the `.md` companion that matched; a short id; in a read, a path or a bare stem that a moved page left,
    as a link to it resolves; a title; a page's stored id without its scheme, or the head of a short id without its
    version. A write keeps its value literal, so it never lands on the page that left it. A value that names nothing
    is returned as the path it always was, so today's NOT_FOUND and create-missing paths still apply.
    `prefer` narrows several title matches to the pages it accepts (an edit prefers a page it can
    edit) before the call refuses. `field` is the command argument that held `value`, which the
    refusal's retry replaces with the id of the page the caller picks.
    `resolver_for` gives the broad resolver that the title step reads. Left out it is
    `_default_resolver`, which a cold process without a request budget builds in full, as a write may, and
    which under a budget waits briefly for a background build, then refuses with `PageTitlesWarming`.
    A caller that passes a lookup which returns None leaves the title unresolved, as one that names nothing.
    `by_stem` adds one step after the title: a bare file name (no folder) that no title carries names the page
    whose file has that stem, as a wikilink to it resolves. Only a caller that never creates the page it names
    may ask for it, because a create would otherwise land on the page that holds the stem.
    `resident_only` allows only published identities and an already-current title resolver.
    """
    root = Path(root)
    raw = str(value or "").strip()
    visible = _nameable(root)
    if resident_only and memory_refs.has_ref_prefix(raw):
        owners = memory_refs.owners_without_walk(root, raw)
        if owners is None:
            raise PageTitlesWarming()
        with egress.decide_without_receipt(root):
            paths = [path for path in owners if visible is None or visible(path)]
        if len(paths) != 1:
            raise ValueError("NOT_FOUND: memory identifier is unavailable")
        return resolve_reference(root, paths[0])
    if not raw or memory_refs.names_reference(raw):
        return resolve_reference(root, value, serve_stale=serve_stale)
    if (named := _named_file(root, raw, visible)) is not None:
        return resolve_reference(root, named, serve_stale=serve_stale)
    if page_ids.is_page_id(raw):
        if resident_only:
            # A short id can need a walk of every owner or a scan for a path-derived head.
            raise PageTitlesWarming()
        head = raw.split(".", 1)[0]
        paths = _paths_for_head(root, head, serve_stale=serve_stale)
        if not paths:
            # The value may still name a page outside the managed folder, or be a title of the same shape. Only
            # the title index can tell, so until it is ready the answer is to retry, not that no page exists.
            ready = resolver_for() if resolver_for is not None else _default_resolver(root)
            paths = [] if ready is None else _titled_for_head(root, head, ready)

            def resolver_for():
                return ready
        if len(paths) > 1:
            # Two pages share a 35-bit head; the version the caller read tells them apart.
            paths = [
                path
                for path in paths
                if (found := read_identity(root, path)) is not None and found.id == raw
            ] or paths
        if len(paths) > 1:
            raise _ambiguous(root, paths, field, named=f"match the id {raw}")
        if paths:
            return resolve_reference(root, paths[0])
    if resolver_for is not None:
        resolver = resolver_for()
    elif resident_only:
        # Each commit advances the store's resident titles, and retires a borrowed query resolver.
        resolver = (
            semantic_contract.current_store_writer_resolver(root, walk=False)
            or find.borrow_query_resolver(root, schedule_rebuild=False)
        ) if find_corpus.store_serves(root) else find.borrow_preview_resolver(
            root, schedule_rebuild=False,
            # The save itself can hold these locks beside this lookup: wait within the lookup's own allowance.
            wait=check.remaining() if (check := request_budget.current_checkpoint()) is not None else 0.0,
        )
    else:
        resolver = _default_resolver(root)
    if resolver is None:
        if resident_only:
            raise PageTitlesWarming()
        return _page_of_stored_id(root, raw, field, serve_stale=serve_stale) or resolve_reference(root, raw)
    moved: list[str] = []
    # The resolver's own lineage steps. A short id has already won; a live stem or title wins
    # over a prior stem inside `prior_stem_pages`.
    lineage, left = (
        (vault.prior_path_pages, f"once lived at \u201c{raw}\u201d")
        if "/" in raw
        else (vault.prior_stem_pages, f"once had the file name \u201c{raw}\u201d")
    )
    if writer_lease.invocation_reads():
        with egress.decide_without_receipt(root):
            moved = lineage(root, raw, resolver, visible=visible)
    if len(moved) > 1 and prefer is not None:
        moved = [path for path in moved if prefer(path)] or moved
    if len(moved) > 1:
        raise _ambiguous(root, moved, field, named=left)
    if moved:
        return resolve_reference(root, moved[0], serve_stale=serve_stale)
    key = vault.title_key(raw)
    with egress.decide_without_receipt(root):
        matches = vault.wikilink_candidates(
            resolver.candidates_by_key,
            resolver.titles.get(key, ()),
            title_key=key,
            visible=visible,
        )
    # A page the vault never serves is no page: it counts for nothing, as an unknown title does.
    paths = [
        match.path for match in matches if not reserved_paths.classify_logical(match.path).blocked
    ]
    named = f"are titled \u201c{raw}\u201d"
    stem = vault.wikilink_page_key(raw)
    if not paths and by_stem and stem and "/" not in stem:
        with egress.decide_without_receipt(root):
            matches = vault.wikilink_candidates(resolver.candidates_by_key, resolver.stems.get(stem, ()), visible=visible)
        paths = [match.path for match in matches if not reserved_paths.classify_logical(match.path).blocked]
        named = f"have the file name \u201c{raw}\u201d"
    if len(paths) > 1 and prefer is not None:
        paths = [path for path in paths if prefer(path)] or paths
    if len(paths) > 1 and resident_only:
        # A corrected Source can need a scan to tell it from its replacement.
        if any(prefer_source(path) for path in paths):
            raise PageTitlesWarming()
    elif len(paths) > 1:
        # A corrected Source shares its title with its replacement as a rule: the name means the page that speaks.
        replaced = source_corrections.silence(root)
        paths = [path for path in paths if not replaced.covers(path)] or paths
    if 1 < len(paths) <= _MAX_CANDIDATES_READ:
        paths = _current(root, paths) or paths
    if len(paths) > 1:
        raise _ambiguous(root, paths, field, named=named)
    if not paths and not resident_only and (
        held := _page_of_stored_id(root, raw, field, serve_stale=serve_stale)
    ) is not None:
        return held
    return resolve_reference(root, paths[0] if paths else raw)


def _page_of_stored_id(root: Path, raw: str, field: str, *, serve_stale: bool) -> str | None:
    """The page this caller may see whose stored id `raw` is, without its scheme, or whose stored id has the head
    `raw`, a short id without its version; None when no such page holds it.

    Only a stored id counts for a head: it survives edits and moves, while a page without one takes a hash of its
    path. It runs after the title step, so a title spelled like an id keeps naming its page. Several visible pages
    refuse as ambiguous.
    """
    if page_ids.is_part_head(raw):
        paths = sorted(_owners_for_head(root, raw, serve_stale=serve_stale).values())
        if len(paths) > 1:
            raise _ambiguous(root, paths, field, named=f"have an id that starts with {raw}")
        return resolve_reference(root, paths[0], serve_stale=serve_stale) if paths else None
    if (memory_id := memory_refs.normalize_id(raw)) is None:
        return None
    try:
        owner = egress.resolve_visible_identifier(root, memory_refs.memory_ref(memory_id), serve_stale=serve_stale)
    except memory_refs.ReferenceError as exc:
        if exc.code != "REFERENCE_NOT_FOUND":
            raise ValueError(f"{exc.code}: {exc.reason}") from exc
        return None
    return resolve_reference(root, owner, serve_stale=serve_stale)


#: Titles that a value contains, or resembles, are looked for by one scan of the held titles. A resemblance costs a
#: string ratio per title, so its scan stops after this many seconds to stay within the 0.5 s that a call-time refusal
#: has, and ranks the titles it reached; a containment is one substring test per title and is always run. A time budget,
#: not a title count, because a count either drops every resemblance on a large vault or overruns on a slow machine.
RESEMBLANCE_BUDGET_S = 0.25
#: The titles scanned between two reads of the clock.
_RESEMBLANCE_CLOCK_STRIDE = 256
#: A value shorter than this contains in too many titles to name any of them.
MIN_CONTAINED_KEY = 3


def titles_nearest(
    key: str, held: Iterable[str], *, budget_s: float = RESEMBLANCE_BUDGET_S,
) -> tuple[list[str], bool]:
    """The held titles that `key` is contained in, shortest first, then those it resembles, best first.

    The resemblances are ranked over the titles that the scan reached within `budget_s`; the second value says
    whether it reached them all.
    """
    titles = list(held)
    containing = sorted(
        (title for title in titles if len(key) >= MIN_CONTAINED_KEY and key in title), key=lambda t: (len(t), t),
    )
    matcher = difflib.SequenceMatcher()
    matcher.set_seq2(key)
    scored: list[tuple[float, str]] = []
    deadline = time.monotonic() + budget_s
    complete = True
    for place, title in enumerate(titles):
        if place % _RESEMBLANCE_CLOCK_STRIDE == 0 and time.monotonic() >= deadline:
            complete = False
            break
        matcher.set_seq1(title)
        # The cheap upper bounds first, as `difflib.get_close_matches` does, so the full ratio runs rarely.
        if matcher.real_quick_ratio() >= 0.6 and matcher.quick_ratio() >= 0.6 and (score := matcher.ratio()) >= 0.6:
            scored.append((score, title))
    scored.sort(key=lambda item: (-item[0], item[1]))
    return list(dict.fromkeys([*containing, *(title for _score, title in scored)])), complete


def nearest_sentence(near: Iterable[tuple[str, str]], *, complete: bool, with_path: bool) -> str:
    """What a refusal says of the first `MAX_NEAR_TITLES` of the near titles, each a title and its path.

    The public tool shape names a page by its title everywhere, so there the path is left out. A title that several
    of them carry opens none of them, so each of these is named by its path as well.
    """
    near = list(near)
    carried = Counter(vault.title_key(title) for title, _path in near)
    shared = any(carried[vault.title_key(title)] > 1 for title, _path in near[:MAX_NEAR_TITLES])
    listed = "; ".join(
        f"\u201c{title}\u201d ({path})" if with_path or carried[vault.title_key(title)] > 1 else f"\u201c{title}\u201d"
        for title, path in near[:MAX_NEAR_TITLES])
    among = "" if complete else " among the titles checked in time"
    how = " Use the path where pages share a title." if shared else ""
    return f"The closest{among} are {listed}. Send the call again with one of them.{how}"


def loose_key(name: str) -> str:
    """The key under which a read takes a name that differs only in case and separators.

    It is the folder key (`vault.folder_lookalike_key`), except that a dash which is no separator counts: a minus
    before a number, as in `Freezer at -18`, and a dash at the end, as in `Blood type A-`. Without it a read would
    open `Freezer at 18`. Writes keep the folder key.
    """
    signs = (
        "\u2212" if unicodedata.category(char) == "Pd" and (
            not name[at + 1:].strip() or (name[at + 1].isdigit() and not name[at - 1:at].isalnum())) else char
        for at, char in enumerate(name))
    return vault.folder_lookalike_key("".join(signs))


def near_titles(
    root: Path, resolver: Any, raw: str, *, budget_s: float = RESEMBLANCE_BUDGET_S, editable: bool = True,
) -> tuple[list[tuple[str, str]], bool]:
    """The titles of visible pages that `raw` nearly spells, each with its path, closest first.

    A caller that only reads passes `editable` False, and then a page that no edit may change is named too.

    The pages of one title come together and uncut, so the caller can tell that they share it (`nearest_sentence`).
    A title that contains the value comes before a title that only resembles it. The pages are the ones
    `resolve_page` could have named: a withheld page is dropped as the list is walked, so it never takes a slot
    from a page the caller may see. A title that names a page which a restricted caller may not open is dropped the
    same way: the ranking reads stored titles, so naming one would confirm the letters in `raw`. The resemblance scan
    stops after `budget_s`; the second value says whether it
    reached every title, so a caller never reports a partial scan as the whole vault.
    """
    visible = _nameable(root)
    by_view = egress.stored_values_by_view(root)
    near: list[tuple[str, str]] = []
    with egress.decide_without_receipt(root):
        # The value is ranked against titles that the vault holds, so a spelling the vault lacks never decides anything.
        ranked, complete = titles_nearest(vault.title_key(raw), resolver.titles, budget_s=budget_s)
        for title in ranked:
            for candidate in vault.wikilink_candidates(
                resolver.candidates_by_key, resolver.titles[title], title_key=title, visible=visible,
            ):
                if (
                    candidate.display_title
                    and (not editable or prefer_editable(candidate.path))
                    and not reserved_paths.classify_logical(candidate.path).blocked
                    and (by_view is None or by_view([candidate.display_title]) == [candidate.display_title])
                ):
                    near.append((candidate.display_title, candidate.path))
            if len(near) >= MAX_NEAR_TITLES:
                break
    return near, complete


def note_read_as(sentence: str) -> None:
    """Keep, for this call's reply, which page or collection a name was taken for (`with_read_as`)."""
    if (served := invocation_served()) is not None:
        served[note_read_as] = sentence


def with_read_as(result: Any) -> Any:
    """`result` led by the sentence that `note_read_as` kept for this call, when it kept one."""
    # Left in place: the store runs a read again when a commit lands in the middle of it.
    sentence = (invocation_served() or {}).get(note_read_as)
    return {"read_as": sentence, **result} if sentence and isinstance(result, Mapping) else result


def loosely_named(root: Path, raw: str, *, field: str = "path") -> tuple[str, str] | None:
    """The one page that `raw`, which no exact rule found, still names, as what to call it and its path; else None.

    A page path that lacks its `.md`, or a skill's folder, names that page, which is then called by its path.
    Otherwise the title may differ from `raw` in case and separators only (`loose_key`). Several such
    pages refuse as ambiguous. Only pages the caller may see count. The title step looks at each held title once and
    reads no page.
    """
    root, raw = Path(root), raw.strip()
    visible = _nameable(root)
    bare = raw.rstrip("/")
    spellings = [spelling for spelling in path_spellings(bare) if spelling.endswith(".md")]
    skill_types = tuple(note_types.shipped(note_types.agent_skill))
    bases = ("", managed_join(""), *(managed_join(f"{kind.skill_folder}/") for kind in skill_types))
    spellings += [f"{base}{bare}/{vault_skills.SKILL_FILE}" for base in bases]
    from .vault_store import read

    with egress.decide_without_receipt(root):
        for path in spellings:
            if reserved_paths.classify_logical(path).blocked:
                continue
            if read.holds_file(root, path) and (visible is None or visible(path)):
                return path, path
        wanted = loose_key(raw)
        if not wanted:
            return None
        resolver = _default_resolver(root)
        matches = {
            candidate.path: f"\u201c{candidate.display_title}\u201d" if candidate.display_title else candidate.path
            # The full key costs a pass over each character, so a title that starts with another letter is left out first.
            for title in resolver.titles if not (title[:1].isalnum() and title[0] != wanted[0])
            and loose_key(title) == wanted
            for candidate in vault.wikilink_candidates(
                resolver.candidates_by_key, resolver.titles[title], title_key=title, visible=visible)
            if not reserved_paths.classify_logical(candidate.path).blocked
        }
    if len(matches) > 1:
        raise _ambiguous(root, sorted(matches), field, named=f"could be \u201c{raw}\u201d")
    return next(((called, path) for path, called in matches.items()), None)


def nearest_to(root: Path, raw: str) -> str | None:
    """What a refused read says of the pages whose titles `raw` nearly spells, or None when there is none.

    A path is compared by its file name. It uses the title index that the exact lookup of the name already needed.
    """
    name = raw.strip().rstrip("/").rpartition("/")[2].removesuffix(".md")
    if not name:
        return None
    resolver = _default_resolver(root)
    budget, budget_s = request_budget.current(), RESEMBLANCE_BUDGET_S
    if budget is not None:
        budget_s = min(budget_s, budget.remaining() / 2)
    near, complete = near_titles(root, resolver, name, budget_s=budget_s, editable=False)
    if not near:
        return None
    return nearest_sentence(near, complete=complete, with_path=not capabilities.shows_links_by_title())


def resolve_ref(root: Path, value: str, *, field: str = "ref") -> str:
    """The stable memory ref of the page `value` names, for a parameter that takes only a ref.

    A value that is a ref, or names no page that holds an id and that the caller may see, is
    returned unchanged, so the operation refuses it as before.
    """
    raw = str(value or "").strip()
    if memory_refs.names_reference(raw):
        return value
    path = resolve_page(Path(root), raw, field=field)
    visible = _nameable(Path(root))
    with egress.decide_without_receipt(Path(root)):
        # A link inside the vault can lead into an `excluded` folder, so its place is asked too.
        if visible is not None and (not visible(path) or vault.excluded_path(Path(root), path)):
            return value
    owner = memory_refs.read_reference_owner(Path(root), Path(root) / path)
    return memory_refs.memory_ref(owner) if owner else value


class InexactName(OpError):
    """A title or a file name where only an exact name serves (`exact_page`)."""

    #: A kept call would hold the same title.
    nothing_to_keep = True


def exact_page(root: Path, value: str, *, field: str) -> str:
    """The path of the page that `value` names exactly for an edit: by a path, a reference or a short id.

    Any other name that means a page now is refused with that page's reference: a save that lands before this call
    runs can give a title or a file name to another page, and the caller can mean either. A value that names no page,
    several, or one hidden from this caller, answers as in `resolve_page`, so the refusal shows nothing about it.
    """
    root, raw = Path(root), str(value or "").strip()
    exact = memory_refs.names_reference(raw) or names_file(root, raw)
    path = resolve_page(root, raw, prefer=prefer_editable, field=field, by_stem=True)
    if exact or page_ids.is_page_id(raw) and _has_head(root, path, raw.split(".", 1)[0]):
        return path
    if (now := _lasting_ref(root, path)) is None:
        return path
    raise InexactName(
        "AMBIGUOUS_REFERENCE",
        f"`{field}` takes a path, a memory reference or a short id, and \u201c{raw}\u201d is none of them. "
        "A title can mean another note by the time the call runs. Nothing was written.",
        remediation=f"If you mean the note that has this name now, send the call again with `{field}` set to {now}.",
    )


def _lasting_ref(root: Path, path: str) -> str | None:
    """The memory ref of the page at `path`, or its full path where it has no id that is its own alone; None where
    this caller sees no page there."""
    with egress.decide_without_receipt(root):
        path = kb_page_target(root, path)[1]
        if not names_file(root, path) or vault.excluded_path(root, path):
            return None
        owner = memory_refs.read_reference_owner(root, root / path)
        if owner is None:
            return path
        ref = memory_refs.memory_ref(owner)
        try:
            return ref if egress.resolve_visible_identifier(root, ref) == path else path
        except memory_refs.ReferenceError:
            return path


def lasting_name(root: Path, value: str, *, field: str) -> str:
    """The name that finds the page that `value` names exactly also after it moved (`exact_page`, `_lasting_ref`).

    Only a memory reference already is such a name: the address `evermatter://vault/<path>` names a page by its place,
    as a path does. A title is refused. A value that names no page, or whose lookup did not answer, is returned unchanged, and the
    operation refuses it as before.
    """
    if context_refs.parse_ref(str(value or "").strip(), memory_refs.NAMESPACE) is not None:
        return value
    root = Path(root)
    try:
        with egress.decide_without_receipt(root):
            return _lasting_ref(root, exact_page(root, value, field=field)) or value
    except InexactName:
        raise
    # `ReadBudgetExhausted` is a `BaseException`: the operation meets the same deadline and answers it.
    except (Exception, request_budget.ReadBudgetExhausted):  # noqa: BLE001 - the operation gives its own refusal
        return value


def bind_on_arrival(root: Path, roles: Iterable[reserved_paths.PathRole], arguments: Mapping[str, Any]) -> dict[str, str]:
    """The value that each argument whose role is `bound_on_arrival` carries from here on, by argument (`lasting_name`)."""
    return {
        role.argument: lasting_name(root, sent, field=role.argument)
        for role in roles
        if role.bound_on_arrival and isinstance(sent := arguments.get(role.argument), str) and sent.strip()
    }


def remember_arrival(value: str, sent: str | None) -> None:
    """Record that this call carries `value` since it arrived, and the name `sent` for it, None where that is not kept."""
    if (served := invocation_served()) is not None:
        served[(remember_arrival, value)] = sent


def arrival(value: str) -> tuple[bool, str | None]:
    """Whether this call carries `value` since it arrived, and the name it was sent by (`remember_arrival`)."""
    served = invocation_served() or {}
    key = (remember_arrival, value)
    return key in served, served.get(key)


def resolve_hints(root: Path, values: Iterable[str]) -> tuple[str, ...]:
    """For each value, the path of the one page it names as a title or short id, else the value.

    For values that only hint (the pages a conversation held): a hint that half-missed is still a
    hint, so nothing refuses and nothing is said about why it matched no page. A request with too
    little time left to look a title up leaves the hint unresolved the same way. Within one call,
    once a title lookup answers warming or deadline, later hints only use a resolver that is ready.
    """
    def borrow_resolver():
        return _default_resolver(root, wait_for_build=False)

    root = Path(root)
    resolver_for = None
    resolved: list[str] = []
    for value in values:
        raw = str(value or "").strip()
        if memory_refs.names_reference(raw):
            resolved.append(value)
            continue
        try:
            resolved.append(resolve_page(root, raw, resolver_for=resolver_for))
        except (PageTitlesWarming, PageLookupDeadline, request_budget.ReadBudgetExhausted):
            # The read door's engine finds the page in its rows, and then ranks by it.
            read_door.left_to_record(read_door.COLD_LEADS)
            resolver_for = borrow_resolver
            resolved.append(value)
        except (AmbiguousTitle, ValueError):
            resolved.append(value)
    return tuple(resolved)


def stale_edit(
    root: Path, path: str, *, path_field: str, guard_field: tuple[str, ...]
) -> OpError | None:
    """The refusal for a write whose short-id guard names a version the page has moved past.

    The refusal names the current id and a retry that carries it, spelled in the command's terms:
    `path_field` and the nested `guard_field`. `path` is a vault path or a KB shorthand. None when
    the caller may not see that page, or it cannot be read, so the leaf's own refusal stands: no
    door can give a caller the id of a page it may not see.
    """
    root = Path(root)
    rel_path = kb_page_target(root, path)[1]
    visible = _nameable(root)
    if visible is not None and not visible(rel_path):
        return None
    current = read_identity(root, rel_path)
    if current is None:
        return None
    guard: Any = current.id
    for name in reversed(guard_field):
        guard = {name: guard}
    return OpError(
        "STALE_EDIT",
        f"The page changed since that id was issued. Its current id is {current.id}. "
        "Read the page before retrying. Your earlier edit may already be there.",
        details={"retry_with": {path_field: current.id, **guard}},
    )


def id_of_read(reply: Mapping[str, Any]) -> str | None:
    """The short id of the Markdown page a read reply carries, from its path, ref and content hash.

    A page with no `ref` has no id of its own and takes its path hash. None when the reply holds
    no path or hash, or names a file that is not a page.
    """
    path, ref, digest = reply.get("path"), reply.get("ref"), reply.get("content_hash")
    if not (isinstance(path, str) and path.endswith(".md") and isinstance(digest, str)):
        return None
    owner = memory_refs.parse_memory_ref(ref) if isinstance(ref, str) else None
    try:
        return page_ids.page_id(owner, path, digest)
    except ValueError:
        return None


#: A reply that lists pages is bounded by what it was asked for; a write that reports more pages
#: than this keeps their paths, since naming each reads its bytes.
_MAX_NAMED_PAGES = 20


def _renamed(item: Mapping[str, Any], swaps: Mapping[str, Mapping[str, str]]) -> dict[str, Any]:
    """`item` with each key in `swaps` replaced, in place, by that mapping's entries."""
    out: dict[str, Any] = {}
    for key, value in item.items():
        out.update(swaps.get(key, {key: value}))
    return out


def _title_link_renderer(root: Path) -> Callable[[str], str] | None:
    """Shows the links of a text by title, as `read_page` shows a body; None with no resident resolver.

    A search reply only borrows the resident resolver: it never builds one, so a cold server keeps
    the stored links rather than pay a vault-sized build. A link that the excerpt ended inside goes,
    except where the search already cut its previews around their links (`commands.op_find` trims none in
    a vault that serves a projection): a half link that such a preview still has was kept for its words.
    """
    visible = egress.visible_page_filter(root)
    resolver = find.borrow_query_resolver(root, visible, schedule_rebuild=False)
    if resolver is None:
        return None
    by_view = egress.stored_values_by_view(root)
    trimmed = find_results.whole_links_for_caller(root) and not projection_runtime.has_preactivated_projection_runtime(root)

    def render(text: str) -> str:
        text = text if trimmed else _without_cut_link(text)
        shown = vault.render_title_links(text, root, resolver=resolver, visible=visible).text
        return shown if by_view is None else by_view([shown])[0]

    return render


def _without_cut_link(text: str) -> str:
    """`text` without a link that the excerpt ended inside: it would show half a stored path."""
    start = text.rfind("[[")
    if start == -1 or "]]" in text[start:]:
        return text
    return text[:start].rstrip() + "…"


def _name_hit(
    root: Path, hit: Any, *, keep_paths: bool, render: Callable[[str], str] | None = None
) -> Any:
    if not isinstance(hit, Mapping) or not isinstance(hit.get("path"), str):
        return hit
    found = read_identity(root, hit["path"])
    if found is None:
        return hit
    if keep_paths:
        return {**hit, "id": found.id}
    named = _renamed(hit, {"path": {"id": found.id}})
    excerpt = named.get("excerpt")
    if render is not None and isinstance(excerpt, str) and "[[" in excerpt:
        named["excerpt"] = render(excerpt)
    return named


def name_candidate(root: Path, candidate: Any) -> Any:
    """A candidate page with its title first, then its short id, beside its `ref` and its path.

    The title is the candidate's own or, for an alias or title match that has none, the page's.
    Clients read `path` from a candidate, so it stays. A candidate whose bytes cannot be read has no
    id to offer and comes back as it was.
    """
    if not isinstance(candidate, Mapping) or not isinstance(candidate.get("path"), str):
        return candidate
    found = read_identity(root, candidate["path"])
    if found is None:
        return candidate
    rest = {key: value for key, value in candidate.items() if key not in ("title", "id")}
    return {"title": candidate.get("title") or found.title, "id": found.id, **rest}


def candidates_by_handle(root: Path, candidates: list[dict[str, str]]) -> list[Any]:
    """Candidates for a refusal message: each by its title and id (and `ref`), with no path.

    An agent reads a message as text, and the id is the handle that every tool takes, so the path
    stays out. A candidate whose page cannot be read has no handle to offer and keeps its path.
    """
    out: list[Any] = []
    for item in candidates:
        named = name_candidate(root, item)
        out.append(named if named is item else {key: value for key, value in named.items() if key != "path"})
    return out


def _is_page_read(reply: Mapping[str, Any]) -> bool:
    """Whether `reply` reads a Markdown page: it carries the page's content hash and frontmatter."""
    return isinstance(reply.get("content_hash"), str) and isinstance(reply.get("frontmatter"), Mapping)


def _name_read(reply: dict[str, Any]) -> dict[str, Any]:
    """A page read with its `title` first, then its `id` and `ref`; `path` stays where clients read it.

    A reply with no `id` is not a Markdown page read: it has no handle to offer and comes back as it was.
    """
    path, frontmatter = reply.get("path"), reply.get("frontmatter")
    if not (isinstance(path, str) and isinstance(reply.get("id"), str) and isinstance(frontmatter, Mapping)):
        return reply
    body = reply.get("body")
    title = vault.resolve_display_title(dict(frontmatter), body if isinstance(body, str) else "", path)
    lead = {"title": title, **{key: reply[key] for key in ("id", "ref") if key in reply}}
    return {**lead, **{key: value for key, value in reply.items() if key not in lead}}


def _id_as_written(identity: PageIdentity, after_hash: Any) -> str:
    """The id of the version a write produced, not of the page as it is now.

    A replayed reply, or one that another writer raced, names a page that has moved on. An id of the
    current version would let a guarded edit overwrite that other change. A page the reply reports
    no `after_hash` for (the other pages of a supersede, a source) takes the current version.
    """
    if isinstance(after_hash, str):
        try:
            return f"{identity.id.partition('.')[0]}.{page_ids.id_version(after_hash)}"
        except ValueError:
            pass
    return identity.id


def _name_write(root: Path, reply: dict[str, Any]) -> dict[str, Any]:
    source = reply.get("source")
    path = reply.get("path")
    paths = reply.get("paths")
    wanted = [path] if isinstance(path, str) else []
    if isinstance(paths, list) and paths and len(paths) <= _MAX_NAMED_PAGES:
        wanted += [item for item in paths if isinstance(item, str)]
    if isinstance(source, Mapping) and isinstance(source.get("path"), str):
        wanted.append(source["path"])
    found = {item: read_identity(root, item) for item in dict.fromkeys(wanted)}
    named = {item: identity for item, identity in found.items() if identity is not None}
    if not named:
        return reply
    swaps: dict[str, Mapping[str, Any]] = {}
    moved: dict[str, Any] = {}
    # `after_hash` is the version of the page this write produced: `path`, or for a supersede the
    # last of `paths`, its successor. The superseded page takes the current version, since no
    # guarded edit can reach it.
    after_hash = reply.get("after_hash")
    produced = path
    if not isinstance(path, str) and isinstance(paths, list) and paths:
        produced = paths[-1]
    if isinstance(path, str) and path in named:
        swaps["path"] = {"title": named[path].write_title, "id": _id_as_written(named[path], after_hash)}
        moved["path"] = path
    if isinstance(paths, list) and len(named) and all(item in named for item in paths):
        swaps["paths"] = {
            "pages": [
                {
                    "title": named[item].write_title,
                    "id": _id_as_written(named[item], after_hash if item == produced else None),
                }
                for item in paths
            ]
        }
        moved["paths"] = paths
    if isinstance(source, Mapping) and source.get("path") in named:
        picked = named[source["path"]]
        swaps["source"] = {"source": {"title": picked.write_title, "id": picked.id}}
        moved["source_path"] = source["path"]
    out = _renamed(reply, swaps)
    summary = out.get("user_summary")
    if isinstance(summary, str):
        # The summary names each page once, by the exact path `_user_summary` was given; the longest
        # goes first so that no path is cut by another that is part of it.
        for item in sorted(named, key=len, reverse=True):
            summary = summary.replace(item, named[item].write_title)
        out["user_summary"] = summary
    diagnostics = out.get("diagnostics")
    if moved and isinstance(diagnostics, Mapping):
        operational = diagnostics.get("operational")
        out["diagnostics"] = {
            **diagnostics,
            "operational": {**(operational if isinstance(operational, Mapping) else {}), **moved},
        }
    return out


def name_released_reply(
    root: Path, reply: dict[str, Any], *, keep_paths: bool = False
) -> dict[str, Any]:
    """Name each page a released MCP reply reports by title and short id, not by vault path.

    A write reply swaps `path` for `title` and `id`; `response_detail="full"` still carries the
    path under `diagnostics.operational`. A search reply swaps each page hit's `path` for its `id`
    (the hit keeps its `title` and `ref`) and, on the public tool shape, shows the links in its
    excerpt by title where a resolver is resident. A resolve-entity reply puts each candidate's
    `title` and `id` first and a page read puts its `title` first; both keep the `path`, which clients
    read. `keep_paths`, set for `detail="full"`, adds the `id` to a hit and keeps the path and the
    stored links, for a harness that reads vault files. A page that cannot be read keeps its path.
    This runs after the egress release, so it names only what that filter let through. A reply that
    is none of these comes back unchanged.
    """
    root = Path(root)
    hits = reply.get("hits")
    if isinstance(hits, list):
        render = None
        if (
            not keep_paths
            and capabilities.shows_links_by_title()
            and any(isinstance(hit, Mapping) and "[[" in str(hit.get("excerpt", "")) for hit in hits)
        ):
            render = _title_link_renderer(root)
        with source_corrections.one_request():
            named = [_name_hit(root, hit, keep_paths=keep_paths, render=render) for hit in hits]
        return {**reply, "hits": named}
    candidates = reply.get("candidates")
    if isinstance(candidates, list):
        return {**reply, "candidates": [name_candidate(root, item) for item in candidates]}
    if _is_page_read(reply):
        return reply if keep_paths else _name_read(reply)
    return _name_write(root, reply)

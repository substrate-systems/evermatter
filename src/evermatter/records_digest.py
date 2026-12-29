"""The `records` block of a recall packet: current rows of the Records collections a turn reaches.

A turn that names a collection, routes to it by its claims, or selects it as a method used to get the pointer
"query it" and nothing else, so an agent answered a status question with "I don't know". This block serves the
newest released rows of such a collection with their read time and the call that reads the rest, so the agent
states what is recorded. It reads the store without a collection writer, and a file collection through the governed
Records query (`records_rows`).

Reach decides what a collection gets. A resolved collection anchor, an exact alias, a claims route, a
task-context collection method and a link from an Entity page the turn resolved are strong: each gets rows, up to
`records_max_collections` of them. Words of the turn that rows hold are a route too (`record_word_recall`):
such an entry serves only the rows that hold them, after the other strong ones. Every other route is weak (a lexical partial, an ambiguous, carried or named
match, a related lead, a skills-block turn item, a link from any other lead): the entry is a header and the call,
with no rows. A collection that matched only the similarity band never reaches the packet, so it has no entry.
Every entry says how it was reached. A served row carries, for a reader of whole rows, when it last changed
(`changed`), and an edit id only for a caller who may edit it whole (`records_rows.Row`); the entry sentence names
the rows whose `date` passed since (`record_currency`).

The block shares one reader slot and one wall-clock deadline with the other store reads of the request
(`runtime.SharedSnapshot`, opened by `open_reads`), and leaves one reader slot free for the agent's own query. It
reports what it could not read as `skipped` (the request budget was spent), `unavailable` (busy, unreadable, out of
time) or `partial` (the rows are there, the total was not counted), and a total it did not count is never zero.
A block with a strong reach has its own bound and is charged outside `used_chars`, as the skills catalogue is; a
block of weak routes only sits inside the packet's `limit_chars`. Room is shared out as rows, then headers, then a
counted `no_room`. `for_packet` returns the strong reaches it cut, so `read_next_action.settle_records` can name
the call that returns their rows.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import time
from collections import Counter
from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import ExitStack, closing, contextmanager, nullcontext
from dataclasses import dataclass, replace
from itertools import islice
from pathlib import Path
from typing import Any

from . import (
    activation_conventions,
    capabilities,
    memory_refs,
    record_currency,
    record_word_recall,
    records_rows,
    request_budget,
    row_name_recall,
    row_names,
)
from .collection_store import connection
from .context_catalogue import KIND_COLLECTION
from .context_task import METHOD_FIT
from .query_engine import runtime, sql_views
from .query_engine.errors import QueryError
from .records_rows import Read

log = logging.getLogger(__name__)

KEY = "records"
#: The timing span that measures the block in production.
SPAN = "working_set.records"
#: At most this many entries ride one block, in reach order; the rest are counted.
MAX_LISTED = 8

# The routes by which a turn reaches a collection, strongest first. Each is a closed token of the activation packet
# (an evidence kind, a match, a task selection or a block name), not a vocabulary a vault defines.
# nosemgrep: ep-word-set -- the closed evidence kinds and matches of the activation packet
EXACT_ALIAS, CLAIMS_MATCH, RESOLVED = "exact_alias", "claims_match", "resolved"
PARTIAL, AMBIGUOUS, CARRIED, NAMED, RELATED = "partial", "ambiguous", "carried", "named", "related"
SKILLS, LINKED, RETRIEVED = "skills", "linked", "retrieved"
#: Rows of the collection hold words of the turn, and no other strong route reached it.
WORDS = "words"
ROW_NAME = "row_name"
# nosemgrep: ep-word-set -- the closed routes this block ranks, strongest first
_ROUTES = (EXACT_ALIAS, CLAIMS_MATCH, RESOLVED, METHOD_FIT, PARTIAL, AMBIGUOUS, CARRIED, NAMED, RELATED, SKILLS,
           LINKED, RETRIEVED, ROW_NAME, WORDS)
_STRONG = frozenset(_ROUTES[:4])
# A match the packet gives a collection is weak whatever its evidence: the turn did not name it.
# nosemgrep: ep-word-set -- the closed matches of the activation packet
_WEAK_MATCHES = frozenset({AMBIGUOUS, CARRIED, NAMED, RELATED})

# What an entry says about how a weak route reached the collection, as a sentence the agent can repeat.
# nosemgrep: ep-word-set -- one sentence per closed route
_WEAK_REASONS = {
    PARTIAL: "The turn matched it only in part.",
    AMBIGUOUS: "The turn could mean it or another page.",
    CARRIED: "It was carried over from earlier in the conversation.",
    NAMED: "The turn touched on it without naming it.",
    RELATED: "It is linked to a page the turn reached.",
    SKILLS: "A skill the turn reached names it.",
    LINKED: "A page the turn reached links to it.",
    RETRIEVED: "It surfaced in retrieval for the task.",
}
_SERVED_ABOVE = "Its sums are served in subject_records above."
_SKIPPED = "The recall budget was spent before its rows could be read."
_CAPPED = "Rows are served for the first {n} collections only."
_NO_ROOM_ROWS = "Its rows did not fit this reply."
_NO_ROOM_MATCHED = "Its rows that hold words of this message did not fit this reply."
_NO_ROOM = "This reply had no room left for it."
#: At most this many words are named that rows hold and the reply does not show, each of at most this many characters.
NAMED_WORDS, NAMED_CHARACTERS = 2, 40
#: At most this many lists are named for each of these words. A longer title is not named, because the query needs it whole.
NAMED_LISTS, LIST_CHARACTERS = 2, 60
_BLOCK_SKIPPED = "The recall budget was spent before any rows could be read; read each collection with its call."
_BLOCK_UNAVAILABLE = "No rows could be read this time; read each collection with its call."

# The query-engine refusals that name why a read failed, and the reason each gives the agent.
# nosemgrep: ep-word-set -- the closed refusal codes of the query engine
_REASONS = {"QUERY_BUSY": records_rows.BUSY, "QUERY_TIMEOUT": records_rows.TIMED_OUT,
            "QUERY_PROJECTION_BUILDING": records_rows.BUILDING}


@dataclass(frozen=True, slots=True)
class _Settings:
    max_chars: int
    max_collections: int
    rows: int
    deadline_s: float
    scan_rows: int


@dataclass(frozen=True, slots=True)
class Reach:
    """One collection a turn reached, and the strongest route that reached it."""

    route: str
    title: str
    ref: str | None = None
    path: str | None = None
    #: For a linked collection, the lead whose graph links reach it.
    via: str | None = None
    #: For a linked collection, whether ``via`` is an Entity page the turn resolved, which makes the link strong.
    entity: bool = False
    #: For a collection that words or a name reached, the weak reach it stands for.
    instead: Reach | None = None
    #: The first name of the turn that the lookup of names found in it, for the call when its rows could not be read.
    name: str = ""

    @property
    def strong(self) -> bool:
        """Whether the entry carries rows."""
        return self.named or self.route in (WORDS, ROW_NAME)

    @property
    def named(self) -> bool:
        """Whether the turn reached the collection itself, and not only rows of it by their words."""
        return self.route in _STRONG or (self.route == LINKED and self.entity)

    @property
    def rank(self) -> tuple[bool, int]:
        """Strong before weak, then the stronger route first."""
        return (not self.strong, _ROUTES.index(self.route))

    @property
    def selector(self) -> str:
        return self.path or self.ref or self.title


@dataclass(frozen=True, slots=True)
class Cut:
    """A strongly reached collection whose entry shows no rows or fewer than exist, and the call that reads them."""

    title: str
    arguments: dict[str, Any]


@dataclass(frozen=True, slots=True)
class _Item:
    """One entry before it is fitted: the collection, what its read found, or the state it carries without one."""

    reach: Reach
    read: Read | None
    state: str

    @property
    def title(self) -> str:
        return (self.read.title if self.read is not None else "") or self.reach.title or self.reach.selector


def settings_for(vault_root: Path) -> _Settings | None:
    """The block's budgets from the activation conventions; None when the vault turns it off (a zero cap)."""
    conventions = activation_conventions.load_conventions(vault_root).conventions
    chars, collections, rows, deadline, scan = (
        conventions.budget(name) for name in ("records_max_chars", "records_max_collections", "records_rows",
                                              "records_deadline_ms", "records_scan_rows"))
    if None in (chars, collections, rows, deadline, scan) or not chars or not collections:
        return None
    return _Settings(int(chars), int(collections), int(rows), float(deadline) / 1000, int(scan))


def _window(settings: _Settings, bound: float | None = None) -> float:
    """Seconds the block may read: its own bound, or what the request has left beyond the guard's reserve."""
    bound = settings.deadline_s if bound is None else bound
    budget = request_budget.current()
    if budget is None:
        return bound
    return min(bound, budget.remaining() - request_budget.ACTIVATION_STAGE_RESERVE_SECONDS)


@contextmanager
def open_reads(vault_root: Path, purpose: str | None = None, *,
               bound: float | None = None) -> Iterator[runtime.SharedSnapshot | None]:
    """The request's shared store snapshot for its optional blocks, or None when none should read this request.

    It carries the block's wall-clock bound and leaves one reader slot free for the agent's own query, and it opens
    nothing until a block reads. None means the block is off, the recall budget is spent or the vault has no store;
    a block then reads on its own or not at all. `bound` takes the place of the block's own bound in seconds.
    """
    root = Path(vault_root)
    settings = settings_for(root)
    by_view = None
    if settings is not None and _window(settings, bound) > 0 and connection.store_path(root).exists():
        from .governance import egress
        from .governance.principal import declared_purpose_scope

        # A restricted caller's reader indexes the vault's links. The window is measured after that, so that a cold
        # index costs the request some of its own time and never costs the caller the block.
        try:
            with declared_purpose_scope(purpose):  # The blocks are decided under it.
                by_view = egress.stored_values_by_view(root, rows=True)
                if by_view is not None:
                    by_view.ready()
        except Exception:  # noqa: BLE001 - an optional block never fails recall; its read then makes its own reader
            log.debug("records digest: the caller's reader could not be made ready", exc_info=True)
            by_view = None
    with _reads_within(root, _window(settings, bound) if settings is not None else 0.0, by_view) as reads:
        yield reads


@contextmanager
def _reads_within(root: Path, seconds: float, by_view: Any = None) -> Iterator[runtime.SharedSnapshot | None]:
    """`open_reads` for a window of `seconds` that the caller has measured."""
    store = connection.store_path(root)
    if seconds <= 0 or not store.exists():
        yield None
        return
    limits = runtime.QueryLimits(profile="records")
    with runtime.SharedSnapshot(store, limits=limits, deadline=runtime.WallDeadline(seconds, limits.timeout_ms),
                                leave_free=1, by_view=by_view) as reads:
        yield reads


def lookup_names(root, packet, turn, focus, *, purpose=None):
    """The names of rows that the turn writes, or None when it is not looked up. It runs before the optional blocks open
    their shared reader, on a reader and a time of its own. A recall that is short of time keeps the block's part of it."""
    if not (turn.strip() or (focus or "").strip()) or packet.get("abstained") or not row_name_recall.applies(root):
        return None
    settings = settings_for(root)
    if settings is None:
        return row_name_recall.INCOMPLETE
    left = _window(settings, row_name_recall.SECONDS + settings.deadline_s)
    bound = max(left - settings.deadline_s, left * row_name_recall.SHORT_SHARE)
    with open_reads(root, purpose, bound=bound) as reads:
        seconds = _left(reads, time.monotonic(), _window(settings, bound))
        return row_name_recall.find(root, (focus or "", turn), reads, seconds)


def for_packet(vault_root: Path, packet: dict[str, Any], reads: runtime.SharedSnapshot | None = None, *,
               linked: Iterable[tuple[str, str]] = (), turn: str = "", focus: str = "", names: row_name_recall.Names | None = None) -> list[Cut]:
    """Attach `records` to a served packet and return its cut strong reaches. Never raises.

    A block that holds a strong reach has its own bound, `records_max_chars`, and is charged outside `used_chars`, as
    the skills catalogue is; a block of weak routes only is charged inside `limit_chars`. ``reads`` is the request's
    shared snapshot (`open_reads`); without it the block opens its own. ``linked`` holds (collection manifest path,
    reaching lead ref) pairs from the served leads' links (`linked_collections`), with the caller's visibility
    already applied. A link from an Entity page the turn resolved is strong; every other link is weak. For the
    unrestricted owner, the words of ``focus`` and ``turn`` find rows too, and `generation.record_words` says how far
    that lookup came. An entry that only they reached is never among the returned cuts.
    """
    looked_up: record_word_recall.Found | None = None
    held: dict[str, frozenset[str]] = {}
    titles: dict[str, str] = {}
    try:
        if packet.get("abstained"):
            return []
        root = Path(vault_root)
        focus = focus or ""
        check_names = bool(turn.strip() or focus.strip()) and row_name_recall.applies(root)
        if check_names:
            _machinery(packet)["row_names"] = record_word_recall.INCOMPLETE
        settings = settings_for(root)
        if settings is None:
            return []
        reached = _reached(packet, linked)
        texts = [text for text in (focus, turn) if text.strip()] if record_word_recall.applies(root) else []
        if not reached and not texts and not check_names:
            return []
        window = _window(settings)
        if not reached and window <= 0 and not (names and names.groups):
            # Only a lookup is missing, and `limits` says so. No entry was skipped.
            if texts:
                _note_lookup(root, packet, record_word_recall.Found(state=record_word_recall.INCOMPLETE))
            return []
        from . import working_set

        # `budget_exhausted` records the skip on the request budget, so the response names it.
        skipped = working_set.budget_exhausted(SPAN)
        skipped = skipped or window <= 0
        now = dt.datetime.now(dt.UTC)
        with ExitStack() as stack:
            if check_names and names is None and not skipped:
                names = lookup_names(root, packet, turn, focus)
            if reads is None and not skipped:
                reads = stack.enter_context(open_reads(root))
            found = record_word_recall.Found()
            if texts:
                reached, found = _by_words(root, reached, texts, reads, window, skipped=skipped)
                looked_up = found
                _note_lookup(root, packet, found)
            if names is not None:
                _note_lookup(root, packet, names.found, key="row_names")
                if names.weak:
                    _machinery(packet)["weak_row_name"] = names.weak
                if names.groups:
                    reached = _by_name(reached, names)
                    found = replace(found, matches=found.matches | names.found.matches, names=names.groups, totals=names.totals)
            items = _items(root, reached, reads, settings, skipped=skipped, window=window,
                           served=_served_ids(packet), found=found, held=held, titles=titles)
        if check_names and (skipped or any(item.state == records_rows.UNAVAILABLE for item in items)):
            _machinery(packet)["row_names"] = record_word_recall.INCOMPLETE
        if items:
            return _attach(packet, items, settings, now, record_currency.owner_day(root), skipped=skipped,
                           omitted=found.omitted)
    except Exception:  # noqa: BLE001 - an optional block never breaks an activation
        log.debug("records digest: unavailable for this packet", exc_info=True)
    finally:
        if looked_up is not None:
            try:
                _note_unshown(packet, looked_up, held, titles)
            except Exception:  # noqa: BLE001 - as above, also for a packet or an entry of an unexpected shape
                log.debug("records digest: the words of rows not shown could not be named", exc_info=True)
    return []


def reaches_strongly(packet: Mapping[str, Any], linked: Iterable[tuple[str, str]] = ()) -> bool:
    """Whether the packet reaches some collection by a strong route, before any read. Never raises."""
    try:
        return not packet.get("abstained") and any(reach.strong for reach in _reached(packet, linked))
    except Exception:  # noqa: BLE001 - an optional block never breaks an activation
        return False


def linked_collections(vault_root: Path, leads: Sequence[Mapping[str, Any]], *,
                       purpose: str | None = None) -> list[tuple[str, str]]:
    """Return the released Records manifests linked from the caller's visible leads. Never raises."""
    from .governance.principal import declared_purpose_scope

    try:
        root = Path(vault_root)
        settings = settings_for(root) if leads else None
        seconds = _window(settings) if settings is not None else 0.0
        if seconds <= 0:
            return []
        # Only a request that already runs under a budget gets this step's shorter bound: an unmanaged runtime binds
        # none (test_unmanaged_runtime_never_binds_a_door_budget), so there the step runs unbounded like its recall.
        bound = request_budget.bound_to(seconds) if request_budget.current() is not None else nullcontext()
        with declared_purpose_scope(purpose):
            with bound, request_budget.optional_read("activation.records_links") as allowed:
                if allowed:
                    return _linked(root, leads, seconds)
            return []
    except Exception:  # noqa: BLE001 - an optional route never breaks an activation
        log.debug("records digest: linked collections unavailable", exc_info=True)
        return []


def _linked(root: Path, leads: Sequence[Mapping[str, Any]], seconds: float) -> list[tuple[str, str]]:
    from . import context_views, find_corpus, find_results, obsidian_links, provenance
    from .page_citations import RECALL_HITS
    from .working_set_index import (
        MAX_LINKS_PER_ANCHOR,
        WorkingSetIndex,
        normalize,
        published_collection_manifests,
        read_token,
        records_manifests,
    )

    # The recall that served these leads opened the index this request; preparing it again costs more than the read.
    token = read_token(root)
    if token is None:
        return []
    index = WorkingSetIndex(root)
    published = published_collection_manifests(root, token[1], token=token)
    if published == ():
        return []
    caller = context_views.CallerView.current(root)
    leads = leads[:RECALL_HITS]
    unplaced = any(not lead.get("path") for lead in leads)
    paths = {row.ref: row.path for row in index.anchors() if row.ref} if unplaced else {}
    mentions: list[tuple[str, str]] = []
    for lead in leads:
        request_budget.checkpoint()
        ref = lead.get("ref")
        path = lead.get("path") or paths.get(ref)
        # An anchor with no page has an empty path; reading it would read the vault folder and log a failure.
        if not isinstance(ref, str) or not isinstance(path, str) or not path or not caller.sees(path):
            continue
        page = find_corpus.CACHE.get(root / path, root)
        if page is None:
            continue
        targets = dict.fromkeys(text for target in find_results.wikilink_targets(provenance.without_carriers(page.body))
                                if (text := target.split("#", 1)[0]).strip())
        mentions.extend((text, ref) for text in list(targets)[:MAX_LINKS_PER_ANCHOR])
    if not mentions:
        return []
    # Most leads link to no Records collection by any name; when none can, skip the name lookup and the store.
    mentioned = _link_keys(text for text, _ in mentions)
    if published is not None and not any(_names(manifest, mentioned) for manifest in published):
        return []

    names = {text: normalize(obsidian_links.without_suffix(text)) for text, _ in mentions}
    page_matches = index.resolve_names(names.values())
    visible: dict[str, bool] = {}
    unresolved = set()
    for text, key in names.items():
        matches = page_matches.get(key, ())
        if len(matches) > MAX_LINKS_PER_ANCHOR:
            continue  # An unchecked match could make the name ambiguous.
        for path in matches:
            request_budget.checkpoint()
            if path not in visible:
                visible[path] = caller.sees(path)
            if visible[path]:
                break
        else:
            unresolved.add(text)
    if not unresolved:
        return []

    # A new process can read an existing index before it has the generation's manifests in memory.
    if published is None:
        published = records_manifests(root, token[1], token=token)
    link_keys = _link_keys(unresolved)
    candidates = []
    for manifest in published:
        request_budget.checkpoint()
        if _names(manifest, link_keys):
            candidates.append(manifest)
            if len(candidates) > MAX_LINKS_PER_ANCHOR:
                return []  # A partial candidate batch cannot prove that a link is unique.
    if not candidates:
        return []
    # What is left of the step's own bound, else its whole window when no budget runs; `open_reads` here would take
    # the guard's reserve off a second time.
    budget = request_budget.current()
    with _reads_within(root, budget.remaining() if budget is not None else seconds) as reads:
        manifests = _released_link_manifests(root, candidates, reads)
    resolver = obsidian_links.IndexResolver(obsidian_links.build_index(manifests))
    by_name: dict[str, set[str]] = {}
    for path, manifest in manifests.items():
        for name in (manifest.title, Path(path).parent.name):
            by_name.setdefault(normalize(name), set()).add(path)
    resolved = {}
    for text in unresolved:
        match = resolver.resolve(text)
        path = match.path
        if match.outcome == obsidian_links.Resolution.UNRESOLVED and len(named := by_name.get(normalize(text), ())) == 1:
            path = next(iter(named))
        if path is not None:
            resolved[text] = path
    return list(dict.fromkeys((resolved[text], ref) for text, ref in mentions if text in resolved))


def _link_keys(texts: Iterable[str]) -> tuple[set[str], set[str]]:
    """The name keys and vault path keys that link texts can match a collection by."""
    from . import obsidian_links
    from .working_set_index import normalize

    texts = list(texts)
    return ({normalize(text) for text in texts},
            {obsidian_links.vault_name_key(obsidian_links.without_suffix(text)) for text in texts})


def _names(manifest: Any, link_keys: tuple[set[str], set[str]]) -> bool:
    """Whether a link key names this Records manifest: its title, its folder or a trailing part of its path."""
    from . import obsidian_links
    from .working_set_index import normalize

    if not manifest.path or manifest.semantic_profile != "records":
        return False
    keys, path_keys = link_keys
    parts = obsidian_links.vault_name_key(obsidian_links.without_suffix(manifest.path)).split("/")
    return (normalize(manifest.title) in keys or normalize(Path(manifest.path).parent.name) in keys
            or any("/".join(parts[start:]) in path_keys for start in range(len(parts))))


def _released_link_manifests(root: Path, manifests: Sequence[Any], reads) -> dict[str, Any]:
    """Check current store ownership and release in batches, then judge the remaining file collections."""
    from . import record_governance

    if not manifests:
        return {}
    stored, released = {}, {}
    if connection.store_path(root).exists():
        if reads is None:
            return {}
        with reads.session(root) as session:
            stored = _held_collections(session, [m.path for m in manifests], [m.collection_id for m in manifests])
            released = _released_store_manifests(session, manifests, stored)
    held_ids = set(stored.values())
    files = [manifest for manifest in manifests if manifest.path not in stored and manifest.collection_id not in held_ids]
    if not files:
        return released
    with record_governance.authorization_pass(root):
        for manifest in files:
            request_budget.checkpoint()
            current = record_governance.released_collection(root, manifest.path)
            if (current is not None and current.path == manifest.path and current.collection_id == manifest.collection_id
                    and current.manifest_version.hash == manifest.manifest_version.hash):
                released[manifest.path] = current
    return released


def _released_store_manifests(session, manifests, stored) -> dict[str, Any]:
    from .collection_store import governance
    from .governance import egress

    matching = {m.collection_id: m for m in manifests if stored.get(m.path) == m.collection_id}
    if not matching:
        return {}
    operation = session._authorization
    store_id, = session.connection.execute("SELECT value FROM store_meta WHERE key='store_id'").fetchone()
    operation._load_grants()
    released = {}
    with closing(governance.manifest_catalogue(operation, list(matching), store_id=store_id, check=session.check)) as subjects:
        for subject, _, _, _ in subjects:
            current = matching[subject.collection_id]
            basis = subject.basis
            connection.track_release_collection(session.connection, subject.collection_id)
            if (basis.identity == basis.subject.path == current.path
                    and basis.manifest_hash == current.manifest_version.hash):
                if egress.releases_body(operation.decision(subject, mutation=False)):
                    released[current.path] = current
    return released


# --- reach ---------------------------------------------------------------------------------------------------


def _reached(packet: Mapping[str, Any], linked: Iterable[tuple[str, str]]) -> list[Reach]:
    """The collections the packet reaches, strong routes first (strongest route first), each once."""
    found: list[Reach] = []
    for item in _items_of((packet.get("turn_slice") or {}).get("items")):
        if item.get("collection_profile") == "records":
            _add(found, _from_lead(item, item.get("match")))
    methods = ((packet.get("task_context") or {}).get("methods") or {}).get("items")
    for item in _items_of(methods):
        route = METHOD_FIT if item.get("selection") == METHOD_FIT else RETRIEVED
        path = item.get("source_ref")
        _add(found, Reach(route, str(item.get("title") or item.get("name") or ""), path=path if isinstance(path, str) else None))
    for item in _items_of((packet.get("skills") or {}).get("turn_items")):
        ref = str(item.get("ref") or "")
        is_ref = memory_refs.parse_memory_ref(ref) is not None
        _add(found, Reach(SKILLS, str(item.get("name") or ""), ref=ref if is_ref else None, path=None if is_ref else ref or None))
    for name, match in (("anchors", None), ("ambiguity", AMBIGUOUS), ("related", RELATED)):
        for item in _items_of(packet.get(name)):
            _add(found, _from_lead(item, match or item.get("match")))
    entities = _resolved_entities(packet)
    for path, via in linked:
        _add(found, Reach(LINKED, _folder_title(path), path=path, via=via, entity=via in entities))
    strong = sorted((reach for reach in found if reach.strong), key=lambda reach: reach.rank)
    return [*strong, *(reach for reach in found if not reach.strong)]


def _resolved_entities(packet: Mapping[str, Any]) -> frozenset[str]:
    """The refs of the Entity pages the turn resolved: the turn slice's leads matched `resolved` of the entity kind."""
    from .working_set_index import ENTITY_ANCHOR_KIND

    return frozenset(str(item["ref"]) for item in (packet.get("turn_slice") or {}).get("items") or ()
                     if isinstance(item, Mapping) and item.get("match") == RESOLVED
                     and item.get("anchor_kind") == ENTITY_ANCHOR_KIND and item.get("ref"))


def _items_of(value: object) -> list[Mapping[str, Any]]:
    """The collection items of a packet list; anything else in it is not a collection lead."""
    return [item for item in value or () if isinstance(item, Mapping) and item.get("kind") == KIND_COLLECTION]


def _from_lead(item: Mapping[str, Any], match: object) -> Reach:
    evidence = item.get("evidence") or ()
    route = PARTIAL
    if match in _WEAK_MATCHES:
        route = str(match)
    elif match in (RESOLVED, PARTIAL):
        route = next((kind for kind in (EXACT_ALIAS, CLAIMS_MATCH) if kind in evidence), RESOLVED if match == RESOLVED else PARTIAL)
    ref, path = item.get("ref"), item.get("path")
    return Reach(route, str(item.get("title") or ""), ref=ref if isinstance(ref, str) else None,
                 path=path if isinstance(path, str) else None)


def _add(found: list[Reach], new: Reach) -> None:
    """Add ``new``, or fold it into the entry that names the same collection by id or path; the stronger route wins."""
    for position, old in enumerate(found):
        if _same(old, new):
            keep, other = (new, old) if new.rank < old.rank else (old, new)
            found[position] = replace(keep, ref=keep.ref or other.ref, path=keep.path or other.path,
                                      title=keep.title or other.title, via=keep.via or other.via,
                                      name=keep.name or other.name)
            return
    found.append(new)


def _same(left: Reach, right: Reach) -> bool:
    if left.path and left.path == right.path:
        return True
    return bool(left.ref and right.ref and memory_refs.parse_memory_ref(left.ref) == memory_refs.parse_memory_ref(right.ref))


def _folder_title(path: str) -> str:
    """A collection's name read from its manifest path: the folder that holds `_collection.md`."""
    return Path(path).parent.name or Path(path).stem


def _served_ids(packet: Mapping[str, Any]) -> frozenset[str]:
    """The ids of the collections whose sums `subject_records` already serves this turn."""
    block = packet.get("subject_records")
    entries = block.get("entries") if isinstance(block, Mapping) else ()
    ids = (memory_refs.parse_memory_ref(str((entry.get("collection") or {}).get("ref") or ""))
           for entry in entries or () if isinstance(entry, Mapping) and entry.get("state") == records_rows.READY)
    return frozenset(found for found in ids if found)


# --- words ---------------------------------------------------------------------------------------------------


def _by_words(root: Path, reached: list[Reach], texts: Sequence[str], reads: runtime.SharedSnapshot | None,
              window: float, *, skipped: bool) -> tuple[list[Reach], record_word_recall.Found]:
    """``reached`` with the collections that only words of the turn reached, after the strong ones, and what they found.

    A weak reach that words reach too becomes strong by its rows; it falls back to its header when none is served.
    """
    none = record_word_recall.Found(state=record_word_recall.INCOMPLETE)
    if reads is None:
        # Without a store there is no row to look in; a spent budget leaves the rows unread.
        return reached, none if skipped or connection.store_path(root).exists() else record_word_recall.Found()
    try:
        with reads.session(root) as session:
            strong = [reach for reach in reached if reach.strong]
            held = _store_held(session, strong)
            found = record_word_recall.find(root, texts, named=frozenset(held.values()), store=session.connection,
                                            seconds=_left(reads, time.monotonic(), window))
            more = [collection_id for collection_id in found.matches if collection_id not in held.values()]
            paths = {collection_id: path for path, collection_id in _held_collections(session, [], more).items()}
            if lost := [collection_id for collection_id in more if collection_id not in paths]:
                # The store has no such collection, so its rows cannot be read. The others stand.
                more = [collection_id for collection_id in more if collection_id in paths]
                found = replace(found, state=record_word_recall.INCOMPLETE, matches={
                    collection_id: rows for collection_id, rows in found.matches.items() if collection_id not in lost})
    except QueryError as error:
        log.debug("records digest: words were not looked up: %s", error)
        return reached, none
    weak = [reach for reach in reached if not reach.strong]
    by_words = []
    for collection_id in more:
        new = Reach(WORDS, _folder_title(paths[collection_id]), ref=memory_refs.memory_ref(collection_id),
                    path=paths[collection_id])
        same = next((old for old in weak if _same(old, new)), None)
        by_words.append(new if same is None else replace(new, title=same.title or new.title, instead=same))
    replaced = [reach.instead for reach in by_words]
    return [*strong, *by_words, *(reach for reach in weak if reach not in replaced)], found


def _by_name(reached: list[Reach], names: row_name_recall.Names) -> list[Reach]:
    explicit = [job for job in reached if job.route in (EXACT_ALIAS, RESOLVED)]
    rest = [job for job in reached if job not in explicit]
    for cid, (title, path) in names.collections.items():
        new = Reach(ROW_NAME, title, ref=memory_refs.memory_ref(cid), path=path, name=names.groups[cid][0].text)
        if any(_same(job, new) for job in explicit):
            _add(explicit, new)
            continue
        same = next((job for job in rest if _same(job, new)), None)
        if same:
            rest.remove(same)
        if same and same.named:
            explicit.append(replace(same, ref=new.ref, name=new.name))
            continue
        # The weak reach that the name stands for comes back when the row no longer holds the name.
        explicit.append(replace(new, instead=same.instead if same and same.strong else same))
    return explicit + rest


def _machinery(packet: dict[str, Any]) -> dict[str, Any]:
    """The packet's `generation` to write in: a packet that has none, or null, gets one."""
    generation = packet.get("generation")
    if not isinstance(generation, dict):
        generation = packet["generation"] = {}
    return generation


def _note_lookup(root: Path, packet: dict[str, Any], found: record_word_recall.Found, key="record_words") -> None:
    """Say in the packet's machinery how far the lookup came; `recall_summary` turns it into words.

    File collections are looked for only when nothing else was found: only then does the reply speak of them.
    """
    from . import recall_summary

    state = found.state
    if (state == record_word_recall.COMPLETE and not found.matches and not recall_summary.found_leads(packet)
            and record_word_recall.keeps_file_collections(root)):
        state = record_word_recall.UNCOVERED
    _machinery(packet)[key] = state


def _list_titles(session, found: record_word_recall.Found, reads: Iterable[Read | None]) -> dict[str, str]:
    """The titles of lists whose rows hold words of the turn, by id: enough of them for each word that may be named.

    ``reads`` holds what was read of the lists: one whose rows may all be shown is not named (`_lists_of`), so a
    further list is looked up in its place, at most one for each list with rows.

    Each list passes the admission that also decides whether its rows are read, so a list that this caller may not see
    gets no title.
    """
    titles: dict[str, str] = {}
    refused: set[str] = set()
    read = Counter()
    for each in reads:
        if each is not None and each.rows:
            read[each.title] += len(each.rows)

    def admitted(collection_id: str) -> bool:
        if collection_id not in titles and collection_id not in refused:
            try:
                titles[collection_id] = session.admit_lookup(collection_id, visit_rows=False).manifest.title
            except QueryError as error:
                if error.code != "COLLECTION_NOT_FOUND":
                    raise
                refused.add(collection_id)
        return collection_id in titles

    try:
        # Words that found rows can lose them to the time or the room. Their lists were admitted already.
        for collection_id in list(found.matches)[:MAX_LISTED]:
            admitted(collection_id)
        for word in _nameable(found.left_out):
            rows_in = found.left_in.get(word, {})
            for _each in islice(filter(admitted, rows_in), NAMED_LISTS + len(read)):
                if len(_lists_of(rows_in, read, titles)) == NAMED_LISTS:
                    break
    except Exception:  # noqa: BLE001 - the time is spent or a list cannot be read; the words stand without further lists
        log.debug("records digest: not every list of a word could be named", exc_info=True)
    return titles


def _nameable(words: Iterable[str]) -> list[str]:
    return [word for word in words if len(word) <= NAMED_CHARACTERS][:NAMED_WORDS]


def _lists_of(rows_in: Mapping[str, int], shown: Mapping[str, int], titles: Mapping[str, str]) -> list[str]:
    """The lists to name for a word, at most two. They are examples: nothing counts the further lists that hold it.
    ``rows_in`` counts its known rows by list, and ``shown`` the rows of each entry by title.

    A list of which the reply shows as many rows as are known to hold the word is not named: these may be the same rows.
    """
    names = dict.fromkeys(titles[each] for each, rows in rows_in.items() if each in titles and rows > shown.get(titles[each], 0))
    return [name for name in names if name and len(name) <= LIST_CHARACTERS][:NAMED_LISTS]


def _note_unshown(packet: dict[str, Any], found: record_word_recall.Found, held: Mapping[str, frozenset[str]],
                  titles: Mapping[str, str]) -> None:
    """Say in the packet's machinery which words of the turn rows hold while no entry of the final block names them.

    An entry can lose its rows, or its place, after the words found them. ``held`` gives, for the collections whose
    matching rows were all read, the words that these rows still hold: a word that is gone from them is not named, and
    the lookup counts as incomplete. ``titles`` holds the lists that may be named (`_list_titles`).
    """
    generation = _machinery(packet)
    block = packet.get(KEY)
    entries = block["entries"] if isinstance(block, Mapping) else ()
    said = {word for entry in entries for word in (entry.get("matched") or {}).get("words", ())}
    unshown: dict[str, dict[str, int]] = {}
    for collection_id, matches in found.matches.items():
        for word, rows in Counter(word for match in matches for word in match.words).items():
            if collection_id in held and word not in held[collection_id]:
                generation["record_words"] = record_word_recall.INCOMPLETE
            elif word in found.telling and word not in said and collection_id not in found.behind:
                unshown.setdefault(word, {})[collection_id] = rows
    for word in found.left_out:
        if word not in said:
            unshown[word] = {**found.left_in.get(word, {}), **unshown.get(word, {})}
    if not unshown:
        return
    named = _nameable(unshown)
    generation["record_words_unshown"] = named
    shown = Counter()
    for entry in entries:
        shown[entry["collection"]["title"]] += len(entry.get("rows") or ())
    if lists := {word: where for word in named if (where := _lists_of(unshown[word], shown, titles))}:
        generation["record_words_unshown_in"] = lists
    if len(named) < len(unshown):
        generation["record_words_unshown_more"] = True


# --- reads ---------------------------------------------------------------------------------------------------


def _items(root: Path, reached: Sequence[Reach], reads: runtime.SharedSnapshot | None, settings: _Settings, *,
           skipped: bool, window: float, served: frozenset[str], found: record_word_recall.Found,
           held: dict[str, frozenset[str]], titles: dict[str, str]) -> list[_Item]:
    """Every entry of the block in reach order: the strong ones read, the rest as headers or counted stubs."""
    strong = [reach for reach in reached if reach.strong]
    reading, beyond = strong[:settings.max_collections], strong[settings.max_collections:]
    headers = [reach for reach in beyond if reach.route == ROW_NAME][:max(0, MAX_LISTED - len(reading))]
    reading += headers
    beyond = [reach for reach in beyond if reach not in headers]
    if skipped:
        reads_of: dict[Reach, Read | None] = {
            reach: Read(records_rows.HEADER, reach.title, _SKIPPED) for reach in reading}
    else:
        reads_of = _read_all(root, reading, reads, settings, served, window, found, held, titles)
    items = [_Item(reach, reads_of[reach], reads_of[reach].state) for reach in reading if reads_of.get(reach) is not None]
    items += [_Item(reach, None, "omitted") for reach in beyond]
    # No row of these could be served after all, so the weak route stands as it would without the words or the name.
    weak = [reach.instead for reach in reading if reach.instead is not None and reads_of.get(reach) is None]
    items += [_Item(reach, None, records_rows.HEADER) for reach in (*weak, *reached) if not reach.strong]
    return items


def _read_all(root: Path, jobs: Sequence[Reach], reads: runtime.SharedSnapshot | None, settings: _Settings,
              served: frozenset[str], window: float, found: record_word_recall.Found,
              words_held: dict[str, frozenset[str]], titles: dict[str, str]) -> dict[Reach, Read | None]:
    """Each job's read; None leaves a collection the caller may not read out of the block.

    One session classifies every job (a store-held collection is read through it, a file collection is not) and reads
    the store-held ones, then closes. The shared reader slot stays held until the request's reads end, so file reads
    run while it is held; that costs one slot for the length of the bounded block. A session that cannot open
    makes every job unavailable: without it a job cannot be told apart.
    """
    started = time.monotonic()
    out: dict[Reach, Read | None] = {}
    files: list[Reach] = []
    if reads is None:
        files = list(jobs)
    else:
        try:
            with reads.session(root) as session:
                held = _store_held(session, jobs)
                for at, job in enumerate(jobs):
                    if job not in held:
                        files.append(job)
                    elif held[job] in served and held[job] not in found.matches:
                        out[job] = Read(records_rows.HEADER, job.title, _SERVED_ABOVE)
                    else:
                        try:
                            header = at >= min(settings.max_collections, row_names.MAX_COLLECTIONS)
                            available = replace(settings, rows=0) if header and held[job] in found.names else settings
                            out[job] = _read_held(session, held[job], job, available, found, words_held,
                                                  above=held[job] in served)
                        except QueryError as error:
                            out[job] = _refused(error, job)
                # After the rows, which need the time more.
                titles |= _list_titles(session, found, out.values())
        except QueryError as error:
            log.debug("records digest: the store could not be read: %s", error)
            for job in jobs:
                if job not in out and job not in files:
                    out[job] = _refused(error, job)
    for job in files:
        left = _left(reads, started, window)
        if not job.path:
            out[job] = Read(records_rows.HEADER, job.title, records_rows.ROWS_NOT_READ)
        elif left <= 0:
            out[job] = Read(records_rows.UNAVAILABLE, job.title, records_rows.TIMED_OUT)
        else:
            out[job] = records_rows.read_file(root, job.path, rows=settings.rows, scan_rows=settings.scan_rows,
                                              seconds=left)
    return out


def _read_held(session, collection_id: str, job: Reach, settings: _Settings,
               found: record_word_recall.Found, words_held: dict[str, frozenset[str]], *, above: bool = False) -> Read | None:
    """A store-held collection's rows: those that hold words of the turn first, then the newest; only the former for a
    collection that nothing else reached, or whose sums stand `above` in `subject_records`. ``words_held`` takes the
    words that the matching rows hold now, when all of them were read."""
    matching = None
    if collection_id in found.matches:
        names = found.names.get(collection_id)
        matching = records_rows.read_matching(session, collection_id, found.matches[collection_id], found.words,
                                              rows=settings.rows, **({"names": names, "total": found.totals[collection_id]} if names else {}))
        if names and matching is not None and matching.state == records_rows.HEADER:
            return matching
        if matching is None or matching.matched is not None and len(found.matches[collection_id]) <= records_rows.MATCHES_READ:
            words_held[collection_id] = frozenset(matching.matched.words if matching is not None else ())
    if above and matching is not None and matching.state == records_rows.READY:
        return replace(matching, reason=_SERVED_ABOVE)
    if not job.named:
        return matching
    if above:
        return Read(records_rows.HEADER, job.title, _SERVED_ABOVE)
    newest = records_rows.read_store(session, collection_id, rows=settings.rows, scan_rows=settings.scan_rows)
    return records_rows.with_matches(newest, matching, rows=settings.rows)


def _left(reads: runtime.SharedSnapshot | None, started: float, window: float) -> float:
    """Seconds the block may still read: the shared deadline's own, else the window less what has passed."""
    deadline = getattr(reads, "deadline", None)
    if hasattr(deadline, "seconds_left"):
        return deadline.seconds_left()
    return max(0.0, window - (time.monotonic() - started))


def _store_held(session, jobs: Sequence[Reach]) -> dict[Reach, str]:
    """The jobs whose collection the store holds, with its id, from one statement over their paths and ids."""
    paths = [job.path for job in jobs if job.path]
    ids = [found for job in jobs if job.ref and (found := memory_refs.parse_memory_ref(job.ref))]
    by_path = _held_collections(session, paths, ids)
    by_id = set(by_path.values())
    held = {}
    for job in jobs:
        collection_id = by_path.get(job.path) if job.path else None
        found = memory_refs.parse_memory_ref(job.ref) if job.ref else None
        if collection_id is None and found in by_id:
            collection_id = found
        if collection_id is not None:
            held[job] = collection_id
    return held


def _held_collections(session, paths, ids) -> dict[str, str]:
    rows = session.connection.execute(
        "SELECT collection_id,manifest_path FROM collections WHERE manifest_path IN (SELECT value FROM json_each(?)) "
        "OR collection_id IN (SELECT value FROM json_each(?))", (json.dumps(paths), json.dumps(ids)))
    return {path: collection_id for collection_id, path in rows}


def _refused(error: QueryError, job: Reach) -> Read | None:
    """A refusal as the entry's state; a collection the caller may not read is left out, as if never reached."""
    if error.code == "COLLECTION_NOT_FOUND":
        return None
    log.debug("records digest: %s was refused: %s", job.selector, error)
    return Read(records_rows.UNAVAILABLE, job.title, _REASONS.get(error.code, records_rows.UNREADABLE))


# --- entries ---------------------------------------------------------------------------------------------------


def _compact(value: Any) -> str:
    """The compact form the packet is sent in."""
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _size(entry: Mapping[str, Any]) -> int:
    return len(_compact(entry)) + 1


def _plural(count: int) -> str:
    return f"{count} row" if count == 1 else f"{count} rows"


def _found_name(item: _Item) -> str:
    """The name of the turn whose rows the entry's call looks up. Without a read, it is the one that the lookup found."""
    read = item.read
    if read is not None and read.matched:
        return read.matched.title
    return item.reach.name if read is None or read.state in (records_rows.HEADER, records_rows.UNAVAILABLE) else ""


def _arguments(item: _Item, *, columns: bool = False) -> dict[str, Any]:
    """The Records query arguments that read the collection; with ``columns``, also the read's columns.

    A store-held read names its own order and a file read names its sort in the flat grammar, so the call starts
    with the rows read and goes on to the others. Anything else is the plain query, in the collection's own order.
    No call names a page size: one the size of the block returns only the rows the caller was already shown.
    """
    read, arguments = item.read, {"action": "query", "collection": item.reach.selector}
    if name := _found_name(item):
        return {"action": "find_title", "collection": item.reach.ref or item.reach.selector, "title": name}
    if item.reach.route == WORDS and read is not None and read.matched is not None:
        order, where = read.matched.order, read.matched.where
        return arguments | ({"filters": list(where)} if where else {}) | ({"sort_by": order, "descending": True} if order else {})
    chosen = list(read.select) if read is not None and read.select and (columns or read.last_change) else None
    if read is not None and read.order is not None and read.rows:
        if read.engine:
            arguments["query"] = {"version": 1, **({"select": chosen} if chosen else {}),
                                  "order_by": records_rows.order_request(read.order, last_change=read.last_change)}
        else:
            arguments |= {"sort_by": read.order, "descending": True, **({"columns": chosen} if chosen else {})}
    return arguments


def _call(item: _Item) -> str:
    """The call that reads the collection, spelled for the caller's surface."""
    args = _arguments(item)
    call = capabilities.active_call_text("record_memory", args)
    matched = item.read.matched if item.read else None
    if matched and matched.counts:
        # Titles that differ only in their signs share a key, and one call lists the rows of them all.
        titles: dict[tuple[str, ...], str] = {}
        for title in (matched.title, *dict(matched.counts)):
            titles.setdefault(row_names.keys(title, ()), title)
        return " and ".join(capabilities.active_call_text("record_memory", {**args, "title": title})
                            for title in titles.values())
    return call


def _entry(item: _Item, summary: str, state: str, **more: Any) -> dict[str, Any]:
    reach = item.reach
    entry = {"summary": summary, "collection": {"title": item.title, "ref": reach.ref or reach.path or ""},
             "reached_by": reach.route, "state": state, **more}
    if reach.via:
        entry["via"] = reach.via
    return entry


def _header(item: _Item, reason: str, state: str = records_rows.HEADER, *,
            views: tuple[str, dict[str, Any]] = ("", {})) -> dict[str, Any]:
    """A collection without rows: why, and the call that reads it; with ``views``, the saved views that run on it.

    Rows that hold words of the turn and only lack the room here were read, so the entry still counts them.
    """
    sentence, members = views
    matched = item.read.matched if item.read is not None else None
    if matched is not None and reason in (_NO_ROOM_ROWS, _NO_ROOM):
        reason = _NO_ROOM_MATCHED
    call = "Read it with" if not _found_name(item) and matched is None and item.reach.route != WORDS else _how_to_read(item, matched)
    summary = " ".join(part for part in (f"{item.title}: {reason} {call}: {_call(item)}.", sentence) if part)
    return _entry(item, summary, state, **_counted(matched), **members)


def _counted(matched: records_rows.Matched | None) -> dict[str, Any]:
    """The member that counts the rows that hold words of the turn."""
    if matched is None:
        return {}
    return {"matched": {"rows": matched.rows, "words": list(matched.words),
                        **({"title": matched.title} if matched.title else {}),
                        **({"counts": dict(matched.counts)} if matched.counts else {})}}


def _how_to_read(item: _Item, matched: records_rows.Matched | None) -> str:
    """What the entry's call returns of the rows that hold words of the turn, and whether one page holds it."""
    if _found_name(item):
        return "Read the matches page by page with"
    if item.reach.route != WORDS or matched is None or not matched.where:
        return "Read the collection page by page with"
    if matched.wide:
        return f"Read {'them' if matched.whole else 'some of them, not all'}, perhaps among others, page by page with"
    return "Read them whole with" if matched.whole else "Read some of them, not all, whole with"


def _views(item: _Item) -> tuple[str, list[dict[str, Any]]]:
    """The sentence for the saved views the read found, and their members from the fullest form to the smallest."""
    read = item.read
    sentence, members = sql_views.recalled_members(read.views if read is not None else (), item.reach.selector)
    return sentence, sql_views.recalled_forms(members)


def _forms(item: _Item, now: dt.datetime, settings: _Settings, day: record_currency.Day) -> list[list[dict[str, Any]]]:
    """An entry's forms, one group per shape from the most rows to the header. Each group holds that shape with its
    saved views from the fullest form to the smallest (`sql_views.recalled_forms`), then with only their count.
    """
    read = item.read
    if item.state == "omitted":
        return [[_header(item, _CAPPED.format(n=settings.max_collections) + " Read this one alone.", "omitted")]]
    if read is None:
        return [[_header(item, _WEAK_REASONS[item.reach.route])]]
    sentence, views = _views(item)
    listed = [(sentence, members) for members in views if members]
    # Without its views an entry still counts them, so a block with no room to name one never reads as "none saved".
    counted = ("", {"views_left": sql_views.recalled_count(views[0])} if listed else {})
    if read.state in (records_rows.HEADER, records_rows.UNAVAILABLE):
        return [[*(_header(item, read.reason, read.state, views=each) for each in listed),
                 _header(item, read.reason, read.state, views=counted)]]
    wide = max((len(row.values) for row in read.rows), default=0)
    shapes = [(count, wide) for count in range(len(read.rows), 0, -1)]
    shapes += [(1, fields) for fields in (6, 3, 1, 0) if fields < wide and read.rows]
    groups = [[*(_rows_entry(item, now, count, fields, wide, day, each) for each in listed),
               _rows_entry(item, now, count, fields, wide, day, counted)]
              for count, fields in dict.fromkeys(shapes or [(0, 0)])]
    return [*groups, [*(_header(item, _NO_ROOM_ROWS, views=each) for each in listed),
                      _header(item, _NO_ROOM_ROWS, views=counted)]]


def _served_row(row: records_rows.Row, fields: int) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if row.id is not None:
        out["id"] = row.id
    if row.key is not None:
        out["key"] = row.key
    if row.ref is not None:
        out["ref"] = row.ref
    if row.changed is not None:
        out["changed"] = row.changed
        if row.basis is not None:
            out["changed_basis"] = row.basis
    if row.values and fields:
        out["values"] = dict(row.values[:fields])
    return out


def _rows_entry(item: _Item, now: dt.datetime, count: int, fields: int, wide: int, day: record_currency.Day,
               views: tuple[str, dict[str, Any]]) -> dict[str, Any]:
    """A read collection with its first ``count`` rows, each cut to its first ``fields`` values, and ``views``."""
    read = item.read
    assert read is not None  # only a read collection has rows
    shown = read.rows[:count]
    left_rows, left_fields = len(read.rows) - count, read.fields_left + (wide - fields if count else 0)
    unknown = read.total is None
    truncated = unknown or (read.total or 0) > count
    more = _counted(read.matched)
    if read.more_than is not None:
        more["more_than"] = read.more_than
    if left_rows or left_fields:
        more["left_out"] = {"rows": left_rows, "fields": left_fields}
    if read.ages is not None:
        more["ages"] = read.ages
    rows = [_served_row(row, fields) for row in shown]
    # Only the units of the values this form serves: a file read can name a field that no row returned to the caller.
    served = {name for row in rows for name in row.get("values", ())}
    for member in ("units", "unresolved_units"):
        found = {name: unit for name, unit in getattr(read, member) if name in served}
        if found:
            more[member] = found
    sentence, members = views
    summary = " ".join(part for part in (_sentence(item, now, count, day), sentence) if part)
    return _entry(item, summary, read.state, order=read.order, read_at=now.strftime("%Y-%m-%dT%H:%M:%SZ"),
                  total=read.total, truncated=truncated, rows=rows, **more, **members)


# What an entry says when its rows carry no `changed`, keyed by `records_rows` age state.
_AGES = {records_rows.AGES_WITHHELD: record_currency.WHOLE_ROWS_ONLY,
         records_rows.AGES_LINK_HELD: record_currency.LINK_HELD,
         records_rows.AGES_UNKNOWN: record_currency.UNKNOWN}


def _sentence(item: _Item, now: dt.datetime, count: int, day: record_currency.Day) -> str:
    """A served entry in one sentence the agent can repeat: how many rows, of how many, in what order, read when.

    A shown row whose `date` value passed after the row last changed adds a clause (`record_currency`); an entry
    whose rows carry no age says why.
    """
    read = item.read
    assert read is not None
    by = "by last change" if read.last_change else f"by {read.order}"
    when = f"read at {now.strftime('%H:%M')} UTC"
    call = _call(item)
    rest = "read one page at a time with"
    if read.matched is not None:
        lead = _matched_lead(item, read.matched, count, by, when, call)
    elif read.total == 0:
        lead = f"{item.title} holds no rows, {when}; read again with: {call}."
    elif read.total is not None and read.total <= count:
        lead = f"All {_plural(count)} of {item.title}, {by}, {when}; to read again: {call}."
    elif read.total is not None:
        lead = f"Showing {count} of {read.total} rows of {item.title}, newest {by}, {when}; {rest}: {call}."
    else:
        unknown = f"more than {read.more_than} rows" if read.more_than is not None else "the total is unknown"
        lead = f"Showing {count} rows of {item.title}, newest {by}, {when} ({unknown}); {rest}: {call}."
    noted = record_currency.summary(
        (row.key or row.ref or row.id or "a row", row.changed or "",
         record_currency.notes((*row.key_values, *row.values), read.dates, row.changed, day))
        for row in read.rows[:count])
    return " ".join(part for part in (lead, noted, _AGES.get(read.ages or "")) if part)


def _matched_lead(item: _Item, matched: records_rows.Matched, count: int, by: str, when: str, call: str) -> str:
    """The first sentences of an entry whose rows hold words of the turn. Holding a word is not being what it asks for."""
    words = ", ".join(matched.words)
    read, first = item.read, min(count, matched.rows)
    assert read is not None
    if matched.counts:
        totals = ", ".join(f"{_plural(n)} matching {title}" for title, n in matched.counts)
        return f"{item.title} has {totals}. Read the matches with {call}."
    if matched.title:
        return f"{item.title} has {_plural(matched.rows)} matching {words}. Read the matches with {call}."
    checked = "They were not checked for relevance."
    if read.reason:
        # Its sums stand in `subject_records`, and this entry adds only the rows.
        checked += f" {read.reason}"
    if item.reach.route == WORDS or not (read.select and read.order):
        hold = f"{_plural(matched.rows)} of {item.title} {'holds' if matched.rows == 1 else 'hold'} words of this message ({words}), {when}."
        shown = f" Showing {first}." if first < matched.rows else ""
        # These rows are not the collection: nobody read or counted the others. That stands last, because "them" and
        # "they" mean the rows of the first sentence. Where the sums of the list stand above, all its rows were counted.
        others = "" if read.reason == _SERVED_ABOVE else " Any other rows of this list were not read or counted."
        return f"{hold}{shown} {checked} {_how_to_read(item, matched)}: {call}.{others}"
    total = f"of {read.total} rows" if read.total is not None else (
        f"rows of more than {read.more_than}" if read.more_than is not None else "rows")
    unknown = " (the total is unknown)" if read.total is None and read.more_than is None else ""
    newest = f", then the newest {by}" if count > first else ""
    return (f"Showing {count} {total} of {item.title}{unknown}, {when}: first {first} of the {matched.rows} that "
            f"{'holds' if matched.rows == 1 else 'hold'} words of this message ({words}){newest}. {checked} "
            f"{_how_to_read(item, matched)}: {call}.")


# --- attach ----------------------------------------------------------------------------------------------------


def _attach(packet: dict[str, Any], items: list[_Item], settings: _Settings, now: dt.datetime,
            day: record_currency.Day, *, skipped: bool, omitted: int = 0) -> list[Cut]:
    """Charge what fits of the block to the packet, and return the strong reaches whose rows it cut.

    Each entry takes its fullest form that fits, then its header, then a counted stub. The block's own state names
    what it could not read. Later entries keep room for their headers, so a collection's rows never crowd another
    collection out; `omitted` counts every collection the block lists no rows or header for.

    With a strong reach the block's room is its own bound and it charges nothing to `used_chars`, so no other lane
    gives room up for it; with weak routes only it takes what the packet has left, inside `limit_chars`.
    """
    from . import context_views

    budget = packet.setdefault("budget", {})
    own = any(item.reach.strong for item in items)
    room = settings.max_chars if own else min(
        int(budget.get("limit_chars") or 0) - int(budget.get("used_chars") or 0), settings.max_chars)
    listed = items[:MAX_LISTED]
    counted = len(items) + omitted
    omitted += len(items) - len(listed)
    forms = [_forms(item, now, settings, day) for item in listed]
    # The frame at its widest for this block: the key, the reason of the state that carries the longest one, and the
    # count of everything left out. A skipped block's reason is longer than an unavailable block's.
    frame = {"state": "skipped", "reason": _BLOCK_SKIPPED} if skipped else {"state": "unavailable", "reason": _BLOCK_UNAVAILABLE}
    spent = len(f'"{KEY}":,') + len(_compact({**frame, "entries": [], "omitted": counted}))
    if spent > room:
        # Not even the frame fits, so the reply's own gaps say rows were left out; a silent drop reads as "none held".
        gap = {"role": KEY, "reason": "budget"}
        missing = packet.setdefault("missing", [])
        if gap not in missing:
            missing.append(gap)
        return [_cut(item) for item in items if item.reach.named or item.reach.route == ROW_NAME]
    # Rows first, across the whole block: each entry takes the most rows that fit without its saved views, while
    # every later entry keeps room for its bare header. Saved views then share the room left, in lead order, and never
    # cost a row. One view on each of three collections otherwise took every row from the first.
    tail = sum(_size(groups[-1][-1]) for groups in forms)
    placed: list[tuple[_Item, list[list[dict[str, Any]]], dict[str, Any], int | None]] = []
    cuts: list[Cut] = []
    for item, groups in zip(listed, forms, strict=True):
        tail -= _size(groups[-1][-1])
        shape = next((number for number, group in enumerate(groups) if spent + _size(group[-1]) + tail <= room), None)
        fitted = groups[shape][-1] if shape is not None else None
        if fitted is None:
            # The stub keeps the count of the entry's saved views, so it never reads as a collection with none.
            left = groups[-1][-1].get("views_left")
            stub = _header(item, _NO_ROOM, "no_room", views=("", {"views_left": left} if left else {}))
            fitted = stub if spent + _size(stub) <= room else None
        if fitted is None or fitted["state"] in ("omitted", "no_room"):
            omitted += 1
        if fitted is not None:
            placed.append((item, groups, fitted, shape))
            spent += _size(fitted)
    kept: list[tuple[_Item, dict[str, Any]]] = []
    for item, groups, fitted, shape in placed:
        if shape is not None:
            viewed = next((form for form in groups[shape][:-1] if spent - _size(fitted) + _size(form) <= room), None)
            if viewed is not None:
                spent += _size(viewed) - _size(fitted)
                fitted = viewed
        kept.append((item, fitted))
    for item in listed:
        fitted = next((entry for each, entry in kept if each is item), None)
        matched = item.read.matched if item.read is not None else None
        # A name whose rows were not read has at least one.
        if _found_name(item) and len((fitted or {}).get("rows", ())) < (matched.rows if matched else 1):
            cuts.append(_cut(item))
        elif item.reach.named and _was_cut(item, fitted):
            cuts.append(_cut(item))
    cuts += [_cut(item) for item in items[MAX_LISTED:] if item.reach.named]
    entries = [entry for _, entry in kept]
    served = {**_block_state(kept, omitted, skipped), "entries": entries, "omitted": omitted}
    packet[KEY] = served
    # A strong reach's block is charged outside `used_chars`; the packet's measured length still counts it.
    context_views.count_attached(packet, 0 if own else len(f'"{KEY}":,') + len(_compact(served)))
    return cuts


def _was_cut(item: _Item, fitted: Mapping[str, Any] | None) -> bool:
    """Whether a strong reach's entry shows no rows or fewer rows than its collection holds for the caller."""
    if item.read is not None and item.read.reason == _SERVED_ABOVE:
        # A collection whose sums `subject_records` already serves is not cut: the ledger answers it above.
        return False
    if fitted is None or "rows" not in fitted:
        return True
    return bool(fitted.get("truncated"))


def _cut(item: _Item) -> Cut:
    """The cut and the call that returns the rows and columns the read reached, or the plain query."""
    return Cut(item.title, _arguments(item, columns=True))


def _block_state(kept: Sequence[tuple[_Item, Mapping[str, Any]]], omitted: int, skipped: bool) -> dict[str, str]:
    """The block's own state: skipped, unavailable (nothing read), partial (something unread) or ready."""
    if skipped:
        return {"state": "skipped", "reason": _BLOCK_SKIPPED}
    states = [entry["state"] for item, entry in kept if item.reach.strong]
    if states and set(states) == {records_rows.UNAVAILABLE}:
        return {"state": "unavailable", "reason": _BLOCK_UNAVAILABLE}
    lacking = {records_rows.PARTIAL, records_rows.UNAVAILABLE, "omitted", "no_room"}
    if omitted or any(entry["state"] in lacking for _, entry in kept):
        return {"state": records_rows.PARTIAL}
    return {"state": records_rows.READY}

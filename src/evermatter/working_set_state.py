"""The current-state resolver: what is true about an anchor right now.

This closes one specific failure the compiler exists to prevent: recommending a
resource that is no longer where the user can use it. Prose notes are written
once and stay written; observed state changes. So state is read Records-first —
the newest item in a collection that claims the anchor — then from the anchor
page's own status field, then from the newest active note in its neighbourhood.

Every entry NAMES its source, because "the sled is abroad, per a Records
observation dated 2026-09-10" and "the sled is abroad, per a note someone wrote
in March" are different claims and the agent must be able to tell them apart.
There is no lifecycle model here and no inference: three ordered lookups, each
one reading authored values only.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping, Sequence
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from . import lifecycle_statuses, source_corrections
from .collection_store.preview import (
    QUERY_RECEIPT_BOUNDARY,
    bound_writer,
    canonical_read,
    selected_projection_writer,
    selected_writer,
)
from .list_row_names import parts_of, said_in, spellings
from .working_set_index import normalize, terms_of, tokens_of

log = logging.getLogger(__name__)

RECORDS = "records"
PROFILE = "profile"
NOTE = "note"

#: Field names that state an observed status, most specific first.
_STATE_FIELDS: tuple[str, ...] = (
    "state",
    "status",
    "condition",
    "location",
    "value",
    "balance",
    "remaining",
)
#: Field names that date an observation, most specific first.
_DATE_FIELDS: tuple[str, ...] = ("observed_on", "occurred_on", "as_of", "date", "updated")

STATEMENT_MAX_CHARS = 200
#: Anchor kinds that HAVE a current state. A method or a precedent does not.
STATEFUL_KINDS = frozenset({"resource", "collection", "plan"})


#: Anchor kinds whose current state is a page, not a collection row: the
#: settled facts of an entity or hub live in the current-state page its own page
#: DECLARES. A project anchor has no page of its own, so it declares none.
CANONICAL_KINDS = frozenset({"project", "entity", "hub"})
CANONICAL = "canonical_page"
#: Frontmatter key on the anchor's own page that names its current-state page.
#: The only way a page becomes canonical: never "the newest page with a fact".
CURRENT_PAGE_FIELD = "current_state_page"
CANONICAL_CATEGORIES = ("fact", "config")
CANONICAL_UNIT_LIMIT = 64


#: What a shortened line ends with.
GOES_ON = " …"


def bounded_statement(text: str, limit: int = STATEMENT_MAX_CHARS) -> str:
    """`text` in at most `limit` characters, and a shortened line says that it goes on.

    A cut line ends at its last whole sentence, else its last whole word, followed by ` …`, so it never reads as a
    finished statement with its qualification gone. It is never cut inside a `[[link]]`: that leaves part of a page
    name with no closing brackets, which the egress guard cannot read as a link any more, so a withheld page's name
    would be served. The cut moves back to before the link instead.
    """
    if len(text) <= limit:
        return text
    # A boundary early in the room would keep too little: below half of it, the line is cut where the room ends.
    room, floor = limit - len(GOES_ON), limit // 2
    end = next((at + 1 for at in range(room - 1, floor - 1, -1) if text[at] in ".!?" and text[at + 1].isspace()), 0)
    end = end or next((at for at in range(room, floor - 1, -1) if text[at].isspace()), room)
    return without_open_link(text[:end]).rstrip() + GOES_ON


def without_open_link(text: str) -> str:
    """`text` with a trailing `[[link` that never closes removed, for any cut a caller made itself."""
    opened = text.rfind("[[")
    if opened != -1 and text.find("]]", opened) == -1:
        return text[:opened].rstrip()
    return text


def _named_current_page(
    vault_root: Path,
    anchor: Any,
    *,
    visible: Callable[[str], bool] | None = None,
) -> str:
    """The neighbourhood page the anchor's own page declares current, if any."""
    from . import find_corpus

    rel = str(getattr(anchor, "path", "") or "")
    if not rel.endswith(".md"):
        return ""
    page = find_corpus.CACHE.get(vault_root / rel, vault_root)
    frontmatter = getattr(page, "frontmatter", None)
    named = frontmatter.get(CURRENT_PAGE_FIELD) if isinstance(frontmatter, dict) else None
    if not isinstance(named, str):
        return ""
    target = normalize(named.strip().strip("[]").split("|")[0].split("#")[0].removesuffix(".md"))
    if not target:
        return ""
    matches = []
    for path in sorted(getattr(anchor, "neighbourhood", ()) or ()):
        if visible is not None and not visible(path):
            continue
        stem = path.removesuffix(".md")
        if target in (normalize(stem), normalize(stem.rsplit("/", 1)[-1])):
            matches.append(path)
    # A page that a correction replaced is not one of two candidates; when it is the only one, its
    # replacement holds the state, though nothing links to that page yet.
    replaced = source_corrections.silence(vault_root)
    speaking = sorted(replaced.without(matches))
    if len(matches) == 1 and not speaking:
        try:
            successor = source_corrections.speaking_path(vault_root, matches[0])
        except source_corrections.SourceCorrectionUnavailable:
            return ""
        speaking = [successor] if visible is None or visible(successor) else []
    # A bare name shared by two pages names neither unambiguously. The author
    # can use the full path to declare which page holds current state.
    return speaking[0] if len(speaking) == 1 else ""


def _from_canonical_page(
    vault_root: Path,
    anchor: Any,
    *,
    visible: Callable[[str], bool] | None = None,
    status_basis: lifecycle_statuses.Basis,
    freshness_snapshot: Any = None,
) -> dict[str, Any] | None:
    """The leading current-state unit of the page the anchor declares current.

    Read at the request's `freshness_snapshot` and the lexical checkpoint it
    pinned for a restricted reader, so a write that reader may not see cannot
    make this lookup abstain while the catalogue lags; without one, at a
    snapshot of its own.

    The entry carries the page's `path`, so the egress guard decides it like any
    other page reference, and the unit's OWN authored time as `as_of`; a unit
    that authors none is labelled with its page's time instead.
    """
    named = _named_current_page(vault_root, anchor, visible=visible)
    if not named:
        return None
    from . import find as find_module
    from . import ranking_config, structured_filters, working_set, working_set_currency
    from .governance import egress

    def in_view(hits: Sequence[Any]) -> list[Any]:
        admitted = working_set.hits_in_view(hits, visible)
        return [
            hit
            for hit in admitted
            if str(getattr(hit, "parent_path", "") or "") == named
            and not getattr(hit, "parent_superseded_by", None)
            and status_basis.classify(getattr(hit, "parent_status", None), path=named).live
        ]

    try:
        snapshot = (
            freshness_snapshot
            if freshness_snapshot is not None
            else find_module.FreshnessSnapshot(vault_root)
        )
        plan = structured_filters.compile_filter(
            None,
            shortcuts=structured_filters.FilterShortcuts(categories=CANONICAL_CATEGORIES),
        )
        checkpoint = snapshot.lexical_checkpoint("kb")

        def read(size: int) -> tuple[list[Any], bool]:
            hits = find_module._find_semantic_units(
                vault_root,
                query="",
                limit=size,
                scope="kb",
                plan=plan,
                snapshot=snapshot,
                prefer_active=True,
                config=ranking_config.DEFAULT_RANKING,
                status_basis=status_basis,
                mode="keyword",
                degraded_out=None,
                failed_out=None,
                allowed_parent_paths={named},
                recall_checkpoint=checkpoint,
                repair=False,
                max_catalog_candidates=size,
            )
            # A full raw window cannot prove exhaustion before reader filtering.
            return hits, len(hits) >= size

        if working_set._restricted(visible):
            hits, _ = working_set._read_in_view(
                read, in_view, CANONICAL_UNIT_LIMIT, restricted=True
            )
        else:
            hits = in_view(read(CANONICAL_UNIT_LIMIT)[0])
    except egress.ReaderViewUnavailable:
        raise
    except Exception:  # noqa: BLE001 - an unreadable unit index costs this entry only
        log.debug("current state: canonical page lookup failed", exc_info=True)
        return None
    if not hits:
        return None

    def _line(hit: Any) -> int:
        span = getattr(hit, "source_span", None) or {}
        return int(span.get("start_line", 0) or 0)

    lead = min(hits, key=_line)
    content = str(getattr(lead, "content", "") or getattr(lead, "excerpt", "") or "").strip()
    if not content:
        return None
    entry = {
        "anchor": _anchor_ref(anchor),
        "source": CANONICAL,
        "path": named,
        "as_of": working_set_currency.own_time(getattr(lead, "context", None)),
        "statement": bounded_statement(content),
    }
    page_updated = str(getattr(lead, "parent_updated", "") or "")
    if not entry["as_of"] and page_updated:
        entry["page_updated"] = page_updated
    return entry


@canonical_read(receipt_boundary=QUERY_RECEIPT_BOUNDARY)
def current_state_for(
    vault_root: Path,
    *,
    anchors: Sequence[Any],
    purpose: str | None = None,
    visible: Callable[[str], bool] | None = None,
    index_generation: int | None = None,
    index_token: tuple[int, int, int] | None = None,
    state_fields: Sequence[str] | None = None,
    date_fields: Sequence[str] | None = None,
    status_basis: lifecycle_statuses.Basis | None = None,
    freshness_snapshot: Any = None,
) -> tuple[dict[str, Any], ...]:
    """Resolve each stateful anchor's current state, Records first.

    `visible` filters canonical candidates before ambiguity resolution and
    neighbourhood pages before choosing the newest note. `None` retains the
    owner's unrestricted view. Each entry carries its source page's path for
    the release guard.

    `freshness_snapshot` is the request's: the canonical-page lookup reads the
    lexical catalogue at the checkpoint it pinned for a restricted reader.

    `index_generation` names the activation index generation whose published
    manifests this lookup may route with, and `index_token` the sidecar that
    issued it — a generation means nothing without the sidecar it came from. Routing is evidence and may be that
    stale; the collection it routes to is then read from disk again before any
    governed query runs against it. Left unset — a caller with no index at all
    — the manifests are discovered directly, exactly as they always were.

    `state_fields`/`date_fields` default to the vault's effective
    activation-conventions registry (`make-activation-conventions-vault-
    owned`), read here when either is omitted — the shipped values equal the
    module's former `_STATE_FIELDS`/`_DATE_FIELDS` constants exactly, so a
    vault with no override reads state precisely as before.
    """
    root = Path(vault_root)
    status_basis = status_basis or lifecycle_statuses.Basis(root)
    if state_fields is None or date_fields is None:
        from . import activation_conventions

        conventions = activation_conventions.load_conventions(root).conventions
        if state_fields is None:
            state_fields = conventions.state_fields
        if date_fields is None:
            date_fields = conventions.date_fields
    state_fields = tuple(state_fields)
    date_fields = tuple(date_fields)
    manifests = _records_manifests(root, index_generation, index_token)
    out: list[dict[str, Any]] = []
    for anchor in anchors:
        if getattr(anchor, "kind", "") in CANONICAL_KINDS:
            entry = _from_canonical_page(
                root,
                anchor,
                visible=visible,
                status_basis=status_basis,
                freshness_snapshot=freshness_snapshot,
            )
            if entry is not None:
                out.append(entry)
            continue
        if getattr(anchor, "kind", "") not in STATEFUL_KINDS:
            continue
        entry = _from_records(
            root,
            anchor,
            manifests,
            purpose=purpose,
            state_fields=state_fields,
            date_fields=date_fields,
        )
        if entry is _UNSCOPED:
            # A list speaks for this thing and says nothing of it, so the page or a neighbour does not say it instead.
            continue
        entry = (
            entry
            or _from_profile(root, anchor, state_fields=state_fields)
            or _from_neighbourhood(root, anchor, visible=visible, status_basis=status_basis)
        )
        if entry is not None:
            out.append(entry)
    return temper_weak_entries(out, anchors)


#: Evidence that names an anchor by shared WORDS alone. An anchor whose every
#: evidence kind is in this set resolved on vocabulary, which two unrelated
#: pages can share; its state is not vouched for by anything else.
WEAK_EVIDENCE = frozenset(
    {"lexical_overlap", "rare_term", "recency", "category_match", "usage_prior", "retrieval"}
)
#: A state older than this, on a weakly-resolved anchor, is held back rather
#: than served as current. Younger state is served labelled with its age.
WEAK_STATE_MAX_AGE_DAYS = 30


def temper_weak_entries(
    entries: Sequence[Mapping[str, Any]],
    anchors: Sequence[Any],
    *,
    today: date | None = None,
) -> tuple[dict[str, Any], ...]:
    """Hold back or age-label current state from weakly-resolved anchors.

    Strongly-resolved anchors (an alias, a claim, a vector band, corroboration,
    the agent's own pick) are untouched. A weak one's state older than
    `WEAK_STATE_MAX_AGE_DAYS` is dropped; recent state says how it was resolved
    and how old it is; undated state is served saying how it was resolved.
    """
    from datetime import date as _date

    now = today or _date.today()
    weak = {
        _anchor_ref(anchor)
        for anchor in anchors
        if (evidence := frozenset(getattr(anchor, "evidence", ()) or ()))
        and evidence <= WEAK_EVIDENCE
    }
    out: list[dict[str, Any]] = []
    for entry in entries:
        if entry.get("anchor") not in weak:
            out.append(dict(entry))
            continue
        as_of = str(entry.get("as_of") or "")
        if not as_of:
            # Undated is not old: most authored state carries no date of its
            # own. It is served, saying how it was resolved; a page time it
            # already carries (`page_updated`) stays beside it.
            out.append({**entry, "resolved_by": "lexical"})
            continue
        try:
            age = (now - _date.fromisoformat(as_of[:10])).days
        except ValueError:
            continue
        if age > WEAK_STATE_MAX_AGE_DAYS:
            continue
        out.append({**entry, "resolved_by": "lexical", "age_days": max(age, 0)})
    return tuple(out)


def _records_manifests(
    vault_root: Path,
    index_generation: int | None,
    index_token: tuple[int, int, int] | None = None,
) -> tuple[Any, ...]:
    """The Records manifests this lookup may ROUTE with — never govern with.

    Served from the activation index's published set when the caller named a
    generation, which is what keeps the request path off the filesystem: the
    sweep that produced it ran during the index update. Everything read from
    here is a claim used to decide WHICH collection a stateful anchor belongs
    to; the collection's governance is read fresh in `_governing_manifest`
    before a single record is queried.
    """
    if index_generation is not None and bound_writer(vault_root) is None:
        from . import working_set_index

        try:
            return working_set_index.records_manifests(
                vault_root, index_generation, token=index_token
            )
        except working_set_index.ManifestReadBudgetExhausted:
            raise  # a read the budget cut is unknown, not "no manifests": the caller marks state unavailable
        except Exception:  # noqa: BLE001 - an unreadable manifest costs its state entry
            log.debug("current state: collection discovery failed", exc_info=True)
            return ()
    from . import structured_collections, working_set_index

    try:
        # A bound writer discovers here once per row of a map or slice read, so each sweep carries the request's clock.
        with working_set_index.within_request_budget():
            manifests = structured_collections.discover_collections(vault_root)
    except working_set_index.ManifestReadBudgetExhausted:
        raise  # a read the budget cut is unknown, not "no manifests": the caller marks state unavailable
    except Exception:  # noqa: BLE001 - an unreadable manifest costs its state entry
        log.debug("current state: collection discovery failed", exc_info=True)
        return ()
    return tuple(
        manifest
        for manifest in manifests
        if str(getattr(manifest, "semantic_profile", "")) == "records"
    )


def _store_held_outside_a_bound_request(vault_root: Path, path: str) -> bool:
    """Whether reading this collection's latest row would cost its own collection-store request.

    A request that the store does not bind decides each store-held collection on the store thread, one
    request per collection and several per query. Recall offers such a collection without its latest row,
    as it offered none of them before the store's collections were anchored.
    """
    if bound_writer(vault_root) is not None:
        return False
    from .cli_ops import OpError
    from .collection_store.connection import CollectionStoreError
    from .collection_store.runtime import projection_route

    try:
        return projection_route(vault_root, path) is not None
    except (CollectionStoreError, OpError):
        return True  # an unreadable store is no cheaper to ask


def _governing_manifest(vault_root: Path, routed: Any) -> Any | None:
    """Re-read the routed collection's own manifest, for the governed query.

    The routing above may be as stale as the index; this may not. A manifest is
    a governance document — its profile, its schema, its policies decide what a
    query may return — so the collection that is about to be queried is read
    from disk on THIS request, not taken from a set discovered whenever the
    index last ran. One guarded read of one manifest (typically zero to two per
    request), never a sweep.

    Fails closed for its own collection only: a manifest that has vanished, no
    longer parses, or no longer declares the Records profile yields no
    current-state entry for that collection, and the packet still serves.

    There are deliberately TWO guards for this and neither may be removed on
    the strength of the other: `record_governance.query_collection` also
    re-resolves the collection from its path before querying it. This one
    exists so the freshness is a property of the caller that needs it rather
    than a coincidence of what its callee happens to do today, and so a profile
    change is refused before the query rather than inside it.
    """
    rel = str(getattr(routed, "path", "") or "")
    if not rel:
        return None
    from . import structured_collections

    try:
        manifest = structured_collections.load_manifest(vault_root, rel)
    except Exception:  # noqa: BLE001 - an unreadable manifest costs its state entry
        log.debug("current state: collection manifest could not be re-read", exc_info=True)
        return None
    if str(getattr(manifest, "semantic_profile", "")) != "records":
        return None
    return manifest


def _claiming_manifest(anchor: Any, manifests: Sequence[Any]) -> Any | None:
    """The collection that claims this anchor, through the existing claims router."""
    path = str(getattr(anchor, "path", "") or "")
    for manifest in manifests:
        if str(getattr(manifest, "path", "")) == path:
            return manifest
    if not manifests:
        return None
    from . import collection_claims, record_governance

    targets = []
    for manifest in manifests:
        claims = record_governance.effective_claims(manifest, None)
        if not claims:
            continue
        targets.append(
            collection_claims.RoutingTarget(
                collection=str(getattr(manifest, "path", "")),
                title=str(getattr(manifest, "title", "")),
                claims=claims,
                natural_key=tuple(getattr(getattr(manifest, "schema", None), "natural_key", ())),
            )
        )
    if not targets:
        return None
    decision = collection_claims.route_turn(
        terms_of(str(getattr(anchor, "title", ""))), targets
    )
    if not isinstance(decision, Mapping):
        return None
    winner = str(decision.get("collection") or "")
    for manifest in manifests:
        if str(getattr(manifest, "path", "")) == winner:
            return manifest
    return None


#: Said before a row of a list that states no day.
UNORDERED_ROW = "one row of the list"
#: The rows that a turn names which a list's line shows, and how much of each.
NAMED_ROWS = 5
NAMED_ROW_CHARS = 400


def _day_field(manifest: Any, date_fields: Sequence[str]) -> tuple[tuple[str, ...], str | None]:
    """A list's fields, and the one that is its day."""
    specs = getattr(getattr(manifest, "schema", None), "fields", {}) or {}
    # The list's own schema says which field is its day; the usual names decide only when it does not say just one.
    dated = [name for name, spec in specs.items() if getattr(spec, "type", "") in ("date", "datetime")]
    return tuple(specs), dated[0] if len(dated) == 1 else next((name for name in date_fields if name in specs), None)


def _governed_rows(
    vault_root: Path, manifest: Any, date_column: str | None, limit: int, *, only_files: frozenset[str] | None = None,
) -> tuple[list[Mapping[str, Any]], bool]:
    """The newest released rows of one list, or of `only_files` of it, and whether more of them were left out."""
    from . import record_governance

    result = record_governance.query_collection(
        vault_root,
        manifest,
        semantic_profile="records",
        sort_by=date_column,
        descending=True,
        limit=limit,
        # Bound the work: govern only the rows this lookup returns,
        # never every record in the collection, and never build link
        # governance's vault-wide candidate index to do it -- a bare
        # title or memory-reference link then resolves exactly as it
        # already does whenever that index is incomplete (withheld), so
        # this can only withhold more than the ordinary eager path,
        # never disclose more. See record_formats.query_collection's
        # `late_link_projection` docstring for the exact contract.
        late_link_projection=True,
        only_files=only_files,
    )
    return [row for row in result.rows if isinstance(row, Mapping)], result.truncated


def _files_with_a_name(
    vault_root: Path, path: str, said: frozenset[tuple[str, ...]], state_fields: Sequence[str],
) -> frozenset[str]:
    """The files of a file-held list whose rows hold a name from `said`."""
    from . import list_row_names

    try:
        return list_row_names.files_naming(vault_root, path, said, frozenset(state_fields))
    except Exception:  # noqa: BLE001 - a list that cannot be read now names nothing, as its query would refuse
        log.debug("current state: a list's names could not be read", exc_info=True)
        return frozenset()


def named_rows(
    vault_root: Path, path: str, *, said: frozenset[tuple[str, ...]], whole: bool,
    state_fields: Sequence[str], date_fields: Sequence[str],
) -> tuple[str, str] | None:
    """The rows of the list at `path` that hold a name from `said`: their statement, and the newest's day.

    None where no row holds one, or the list cannot be read now. A state value names nothing. Of a list that is kept in
    files, only the files that hold such a name are read, and only for a `whole` caller, one from whom nothing could be
    withheld. The index holds every row's names, and the read that follows from one takes time, so for any other caller
    nothing is looked up or read: every name costs the same, whoever holds it.
    """
    from . import list_row_names, query_data, working_set

    if _store_held_outside_a_bound_request(vault_root, path):
        return None
    only_files = None
    # A list that this request reads through the store has an index there, and its files may trail it.
    if selected_writer(vault_root, path) is None and not (
        whole and (only_files := _files_with_a_name(vault_root, path, said, state_fields))
    ):
        return None
    manifest = _governing_manifest(vault_root, SimpleNamespace(path=path))
    if manifest is None:
        return None
    fields, date_column = _day_field(manifest, date_fields)
    # A list that is one file is read whole anyway, so a row further back costs little more.
    limit = query_data.HARD_ROW_CAP if only_files == {manifest.storage.source} else _SUBJECT_ROWS
    try:
        rows, more = _governed_rows(vault_root, manifest, date_column, limit, only_files=only_files)
    except Exception:  # noqa: BLE001 - a refused or unreadable collection keeps the row it had
        log.debug("current state: records query failed", exc_info=True)
        return None
    skipped = {*state_fields, date_column}
    found = [
        row for row in rows
        if any(
            name in said for field in fields if field not in skipped for name in list_row_names.written_names(row.get(field))
        )
    ]
    if not found:
        return None
    lines = [_statement_from(row, fields, state_fields=(), limit=NAMED_ROW_CHARS) for row in found[:NAMED_ROWS]]

    def statement(shown: int) -> str:
        if len(found) == 1:
            return lines[0] if date_column else f"{UNORDERED_ROW} · {lines[0]}"
        head = f"{len(found)} rows of this list name it"
        if more:
            head = f"{head}, counted in {len(rows)} rows only"
        if len(found) > shown:
            head = f"{head}, {shown} of them shown"
        return f"{head}: " + " | ".join(f"({number}) {line}" for number, line in enumerate(lines[:shown], 1))

    told = statement(len(lines))
    if not working_set.cut_later():
        # Nobody cuts this packet afterwards, so the line keeps the length of every other state: the newest rows that fit
        # it whole, or the start of the newest one.
        told = next((text for shown in range(len(lines), 0, -1) if len(text := statement(shown)) <= STATEMENT_MAX_CHARS),
                    bounded_statement(statement(1)))
    return told, str(found[0].get(date_column) or "") if date_column else ""


def _from_records(
    vault_root: Path,
    anchor: Any,
    manifests: Sequence[Any],
    *,
    purpose: str | None,
    state_fields: Sequence[str] = _STATE_FIELDS,
    date_fields: Sequence[str] = _DATE_FIELDS,
) -> dict[str, Any] | None:
    routed = _claiming_manifest(anchor, manifests)
    if routed is None:
        return None
    # The routing decision above may be stale; what is governed below may not.
    manifest = _governing_manifest(vault_root, routed)
    if manifest is None:
        return None
    if _store_held_outside_a_bound_request(vault_root, str(manifest.path)):
        return None
    fields, date_column = _day_field(manifest, date_fields)
    own = str(manifest.path) == str(getattr(anchor, "path", "") or "")
    try:
        # One unfiltered read: a filter would leave the bounded link projection for the eager one.
        rows, more = _governed_rows(vault_root, manifest, date_column, 1 if own else _SUBJECT_ROWS)
    except Exception:  # noqa: BLE001 - a refused or unreadable collection costs its state entry
        log.debug("current state: records query failed", exc_info=True)
        # A list that the caller may not see is none at all. One that only cannot be read now may hold this thing's row.
        return _UNSCOPED if not own and _released(vault_root, str(manifest.path)) else None
    del purpose  # the release plane decides disclosure; purpose rides the principal
    if not own:
        # A list that claims a thing holds rows about other things too: only a row whose subject is this one says
        # anything about it. Without such a row nothing else passes for the thing's current state: the row may stand
        # further back, name the thing another way, or be one that this caller may not read.
        wanted, ref = _spellings(anchor), getattr(anchor, "ref", "")
        field = _tie_field(manifest, date_column, date_fields)
        tied: list[Mapping[str, Any]] = []
        for candidate in rows if field else ():
            value = candidate.get(field)
            if value in (None, "", []):
                return _UNSCOPED  # a withheld or empty subject may be this thing's: nothing older passes it
            if _names_thing(value, wanted, ref):
                tied = [candidate]
                break
        if not tied:
            return _UNSCOPED
        rows = tied
    if not rows:
        return None
    row = rows[0]
    statement = _statement_from(row, fields, state_fields=state_fields)
    if not statement:
        return None
    if own and (field := _tie_field(manifest, date_column, date_fields)):
        # A collection's newest row is about one of its things: say which, so nobody reads its state as another's.
        # Nothing needs saying where it has no other thing. Without a day no row is the newest, so it is always said.
        whose = _statement_from(row, [field], state_fields=())
        if whose and whose not in statement.split(" · ") and (
            not date_column or more and not _about_its_title(vault_root, manifest, date_column, field, row.get(field))
        ):
            statement = bounded_statement(f"{whose} · {statement}")
    if not date_column:
        # Without a day the rows have no order, so the one read is neither the newest nor the current one.
        statement = bounded_statement(f"{UNORDERED_ROW} · {statement}")
    return {
        "anchor": _anchor_ref(anchor),
        "source": RECORDS,
        "path": str(manifest.path),
        "as_of": str(row.get(date_column) or "") if date_column else "",
        "statement": statement,
    }


def _names_in(value: Any) -> frozenset[tuple[str, ...]]:
    """The names in a row's value, each as its words, a hyphen between two of them or not."""
    return frozenset(parts_of(tokens_of(spelling)) for spelling in spellings(value)) - {()}


def _about_its_title(vault_root: Path, manifest: Any, date_column: str, field: str, value: Any) -> bool:
    """Whether a list is named after the thing that `value` names, and each row of it is known to be about that thing.

    "Loft boiler log" is named after `loft-boiler`. The rows are read only for a list with such a title.
    """
    if not isinstance(value, str) or _names_in(value).isdisjoint(said_in(str(getattr(manifest, "title", "") or ""))):
        return False
    try:
        rows, more = _governed_rows(vault_root, manifest, date_column, _SUBJECT_ROWS)
    except Exception:  # noqa: BLE001 - the statement then says whose row it is
        log.debug("current state: a list's subjects could not be read", exc_info=True)
        return False
    subjects = [row.get(field) for row in rows]
    return not more and all(isinstance(subject, str) and _names_in(subject) & _names_in(value) for subject in subjects)


def _released(vault_root: Path, path: str) -> bool:
    """Whether the caller may read the page at `path`, and no where that cannot be decided now."""
    from . import record_governance

    try:
        return record_governance.path_released(vault_root, path)
    except Exception:  # noqa: BLE001 - an undecided page is none to this caller
        log.debug("current state: a list's release could not be decided", exc_info=True)
        return False


#: The spellings of one thing that a row is matched against, and the newest rows of a claimed list that are read for them.
_SUBJECT_NAMES = 4
_SUBJECT_ROWS = 100
#: A list claims the thing and no row of it can be tied to it: no other source may then pass for its current state.
_UNSCOPED: dict[str, Any] = {}


def _subject_keys(manifest: Any, date_column: str | None, date_fields: Sequence[str]) -> list[str]:
    """The fields that the collection declares as naming what a row is about.

    The link field of its `subject` summary says it outright: a row may cite another page in another field.
    Without one, its natural-key fields and its presentation title field. A date names no subject, and a field
    that the collection declares for none of these may name anything else.
    """
    presentation = getattr(manifest, "item_presentation", None)
    summed = getattr(manifest, "subject", None)
    declared = [summed.field] if summed is not None else [
        *(getattr(getattr(manifest, "schema", None), "natural_key", ()) or ()),
        *([presentation.title.field] if presentation is not None else []),
    ]
    return [key for key in dict.fromkeys(declared) if key not in date_fields and key != date_column]


def _tie_field(manifest: Any, date_column: str | None, date_fields: Sequence[str]) -> str | None:
    """The one field that the collection declares as saying whose a row is, or None.

    The link of its `subject` summary, else its presentation title, else a natural key of one field besides
    a date. A key of more fields identifies the row, and any of them may name a thing the row only mentions.
    """
    summed = getattr(manifest, "subject", None)
    presentation = getattr(manifest, "item_presentation", None)
    field = summed.field if summed is not None else presentation.title.field if presentation is not None else None
    if field is None:
        keys = _subject_keys(manifest, date_column, date_fields)
        field = keys[0] if len(keys) == 1 else None
    return field if field not in date_fields and field != date_column else None


def _spellings(anchor: Any) -> set[tuple[str, ...]]:
    aliases = sorted(getattr(anchor, "exact_alias_phrases", ()) or ())
    names = [name for name in (getattr(anchor, "title", ""), *aliases) if name][:_SUBJECT_NAMES]
    return {parts_of(tokens_of(str(name))) for name in names} - {()}


def _names_thing(value: Any, wanted: set[tuple[str, ...]], ref: str) -> bool:
    """Whether a row's value is one of the thing's names, a link to its page or its reference."""
    if isinstance(value, (list, tuple)):
        return any(_names_thing(item, wanted, ref) for item in value)
    if not isinstance(value, str):
        return False
    if ref and value.strip() == ref:
        return True
    return not wanted.isdisjoint(_names_in(value))


def _statement_from(
    row: Mapping[str, Any], fields: Sequence[str], *, state_fields: Sequence[str] = _STATE_FIELDS,
    limit: int = STATEMENT_MAX_CHARS,
) -> str:
    """Render the authored values, never a sentence the server invented."""
    for name in state_fields:
        value = row.get(name)
        if isinstance(value, (str, int, float)) and str(value).strip():
            return bounded_statement(f"{name}: {str(value).strip()}")
    parts = [
        f"{name}: {str(row[name]).strip()}"
        for name in fields
        if name in row
        and isinstance(row[name], (str, int, float))
        and str(row[name]).strip()
    ]
    return bounded_statement(" · ".join(parts), limit)


def _from_profile(
    vault_root: Path, anchor: Any, *, state_fields: Sequence[str] = _STATE_FIELDS
) -> dict[str, Any] | None:
    rel = str(getattr(anchor, "path", "") or "")
    if not rel or not rel.endswith(".md"):
        return None
    profile = _profile_data(vault_root, rel)
    if profile is None:
        return None
    frontmatter, _ = profile
    for name in state_fields:
        value = frontmatter.get(name)
        if isinstance(value, (str, int, float)) and str(value).strip():
            return {
                "anchor": _anchor_ref(anchor),
                "source": PROFILE,
                "path": rel,
                "as_of": str(frontmatter.get("updated") or ""),
                "statement": bounded_statement(f"{name}: {str(value).strip()}"),
            }
    return None


def _from_neighbourhood(
    vault_root: Path,
    anchor: Any,
    *,
    visible: Callable[[str], bool] | None = None,
    status_basis: lifecycle_statuses.Basis,
) -> dict[str, Any] | None:
    best: tuple[str, str, str] | None = None
    # A page that a correction replaced can still link to the anchor, and its title is no state.
    speaking = source_corrections.silence(vault_root).without(getattr(anchor, "neighbourhood", ()) or ())
    for rel in sorted(speaking):
        if not rel.endswith(".md") or (visible is not None and not visible(rel)):
            continue
        profile = _profile_data(vault_root, rel)
        if profile is None:
            continue
        frontmatter, page_title = profile
        if status_basis.classify(frontmatter.get("status"), path=rel, frontmatter=frontmatter).require() != "live":
            continue
        updated = str(frontmatter.get("updated") or "")
        title = str(frontmatter.get("title") or page_title or "").strip()
        if not title:
            continue
        if best is None or updated > best[0]:
            best = (updated, f"latest active note: {title}", rel)
    if best is None:
        return None
    return {
        "anchor": _anchor_ref(anchor),
        "source": NOTE,
        "path": best[2],
        "as_of": best[0],
        "statement": bounded_statement(best[1]),
    }


def _profile_data(vault_root: Path, rel: str) -> tuple[Mapping[str, Any], str] | None:
    """Read collection-owned profiles canonically; ordinary knowledge stays Markdown."""
    from . import find_corpus, recall_policy, structured_collections

    try:
        writer = selected_projection_writer(vault_root, rel)
    except structured_collections.CollectionError as error:
        if error.code != "COLLECTION_NOT_FOUND":
            raise
        return None
    if writer is not None and recall_policy.is_structured_only_path(vault_root, rel):
        from . import record_formats

        with writer.read_snapshot():
            identity = writer.connection.execute(
                "SELECT collection_id,item_key FROM items WHERE view_path=?", (rel,),
            ).fetchone()
            if identity is None:
                return None
            try:
                manifest = structured_collections.load_manifest(vault_root, identity[0])
                snapshot = record_formats.load_adapter(vault_root, manifest).read()
            except structured_collections.CollectionError:
                return None
            record = next((record for record in snapshot.records
                           if record.identity.key == identity[1]), None)
            if record is None:
                return None
            return record.values, str(record.values.get("title") or "")
    page = find_corpus.CACHE.get(vault_root / rel, vault_root)
    if page is None:
        return None
    return page.frontmatter if isinstance(page.frontmatter, dict) else {}, page.title


def _anchor_ref(anchor: Any) -> str:
    return str(
        getattr(anchor, "ref", None)
        or getattr(anchor, "path", "")
        or getattr(anchor, "anchor_id", "")
    )

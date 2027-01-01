"""The `evolution` view — "how did my view on X change over time?"

The vault already records how a conclusion moved: `replace` links every superseded note to
its successor (`superseded_by`) and predecessors (`supersedes`), and logs the reason to
`log.md`. This module reads that doubly-linked chain and surfaces it as an ordered
**timeline**: for a topic query, find the matching notes, resolve each into its supersession
chain, and return one timeline per chain — each version with its own structural claims, its
date, the recorded reason it was superseded, and the note that replaced it. One note can
replace several, so two neighbours in a timeline need not have replaced each other.

PURE ASSEMBLY (measurement), mirroring `attention.py` / `context_pack.py`:
- versions are ordered by the supersession POINTER spine (not by date — `replace` bumps the
  old page's `updated:` to the supersession date, so dates alone mis-order);
- each version's claims are extracted STRUCTURALLY (reused from `context_pack`);
- the transition reason is the RECORDED `log.md` `why:` (via `vault.read_log_entries`),
  surfaced verbatim — the server never generates a "here's how your thinking changed"
  narrative. The brain reads each version beside the one that replaced it and infers the evolution.

Nothing is mutated, no generative/reasoning model runs, and `find` ordering is untouched.
Chains of length 1 (a note never superseded) are dropped — there is no evolution to show.
Every cap that drops content is reported in `truncation`.
"""

from __future__ import annotations

import itertools
import os
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path

from . import access, context_pack, get_page, lifecycle_statuses, page_lineage, page_log, source_corrections
from . import find as find_module
from . import vault as vault_module
from .find import Hit, ParsedPage
from .kbdir import managed_form, managed_relative

_DEFAULT_MAX_CHAINS = 10
_DEFAULT_MAX_VERSIONS = 25
_OVERFETCH = 5  # find more candidates than chains, since members collapse into one chain


def _int_env(value: int | None, env: str, default: int) -> int:
    if value is not None:
        return value
    raw = os.environ.get(env)
    if raw is None:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


Keep = Callable[[str], bool] | None


def _load_link(vault_root: Path, raw_wikilink: str, keep: Keep = None) -> ParsedPage | None:
    """Resolve a `supersedes`/`superseded_by` wikilink to its parsed page (or None).

    `keep` is the caller's release decision (`None` for the owner): a page it
    refuses reads as a link to nothing, so a chain never crosses it. So does a replaced Source, and
    so does a page that the access rules exclude, for the owner too.
    """
    replaced = source_corrections.silence(vault_root)

    def load(resolver) -> ParsedPage | None:
        written = find_module.successor_link_paths(
            vault_root, raw_wikilink, resolver=resolver, visible=keep
        )
        return next((
            page for rel in written
            if (page := find_module._CACHE.get(vault_root / rel, vault_root)) is not None
            and access.is_indexable(vault_root, page.rel_path)
            and (keep is None or keep(page.rel_path)) and not replaced.covers_page(page)
        ), None)

    # A link that writes its page's path needs no resolver; any other goes by the vault's link rule.
    return load(None) or load(find_module.shared_resolver(vault_root))


def _onward(vault_root: Path, start: ParsedPage, keep: Keep) -> list[ParsedPage]:
    """`start` and each page that the first `superseded_by` link of the one before leads to; the head is last."""
    way, seen = [start], {start.rel_path}
    while way[-1].superseded_by:
        successor = _load_link(vault_root, way[-1].superseded_by[0], keep)
        if successor is None or successor.rel_path in seen:
            break
        seen.add(successor.rel_path)
        way.append(successor)
    return way


def _resolve_chain(vault_root: Path, way: list[ParsedPage], keep: Keep = None) -> list[ParsedPage]:
    """The whole chain that holds the pages of `way` (see `_onward`), oldest first and the head last, each once.

    From the head every `supersedes` link leads back: the pages that one page replaced come in the order of its
    list, each after its own predecessors. A page of `way` stays in the chain when the page that replaced it does
    not list it.
    """
    onward = {newer.rel_path: older for older, newer in itertools.pairwise(way)}
    head = way[-1]

    def predecessors(page: ParsedPage) -> list[ParsedPage]:
        older = [found for link in page.supersedes if (found := _load_link(vault_root, link, keep)) is not None]
        return [*older, *([onward[page.rel_path]] if page.rel_path in onward else [])]

    ordered: list[ParsedPage] = []
    seen = {head.rel_path}
    walk = [(head, iter(predecessors(head)))]
    while walk:
        page, older = walk[-1]
        following = next((found for found in older if found.rel_path not in seen), None)
        if following is None:
            ordered.append(page)
            walk.pop()
        else:
            seen.add(following.rel_path)
            walk.append((following, iter(predecessors(following))))
    return ordered


def current_version(vault_root: Path, page: ParsedPage, keep: Keep = None) -> ParsedPage | None:
    """The live page that the `superseded_by` chain of `page` ends at.

    None when the chain leads to no live page, or crosses a page that the caller may not be served: naming
    another page there would tell of that one.
    """
    head = _onward(vault_root, page, keep)[-1]
    status = lifecycle_statuses.Basis(vault_root).classify(
        head.frontmatter.get("status"), path=head.rel_path, frontmatter=head.frontmatter
    )
    return head if head is not page and not head.superseded_by and status.live else None


def links_shown(vault_root: Path, links: Iterable[str], keep: Keep = None) -> bool:
    """Whether a reply may say that a page holds these `superseded_by` links.

    It may when the caller may be served every page they name. A link to no page reads as one that is withheld
    for a restricted caller. The owner may hear of it, unless the access rules exclude the path it writes.
    """
    return all(
        _load_link(vault_root, link, keep) is not None
        or (keep is None and all(
            access.is_indexable(vault_root, path)
            for path in find_module.successor_link_paths(
                vault_root, link, resolver=find_module.shared_resolver(vault_root), visible=None
            ) or find_module.successor_link_paths(vault_root, link, resolver=None, visible=None)
        ))
        for link in links
    )


def _paths_in_time(log: list[dict[str, str]], page: ParsedPage) -> Iterator[str]:
    """The path of `page` when each entry of the log was written, newest first.

    The log holds each move in its order, so an entry about another note that stood at a former or a later path of
    this page is never taken for one about this page.
    """
    # Every path that the page left, also its current one: a page that moved back has left that too.
    path, left = page.rel_path, {page_lineage.entry_path(entry) for entry in page_lineage.entries(page.frontmatter)} - {None}
    for entry in log:
        yield path
        if entry["op"] == "move_file" and entry["title"] == managed_relative(path.removesuffix(".md")):
            path = next((old for old in left if _said(entry).startswith(f"Moved {old!r} ")), path)


def _said(entry: dict[str, str]) -> str:
    # The log quotes what a caller wrote, so an entry opens with a quote mark; older ones open without it.
    return entry["summary"].removeprefix("> ")


def _transition_reason(
    log: list[dict[str, str]], new_page: ParsedPage, old_page: ParsedPage, stands: Callable[[str], bool]
) -> tuple[str | None, str | None]:
    """The recorded reason `new_page` superseded `old_page` — read verbatim from the
    `log.md` entry `replace` writes under the new page (returns (reason, date)). `log` is the whole log.

    The newest `replace` entry that names `old_page` gives it, also from before either page moved. Without one, a page
    that replaced several has no reason to show, because the reason found may be that of another. A page that
    replaced only one then takes its newest `replace` entry whose note no longer `stands`, because a person may
    have moved the older page by hand; a note that stands was restored after its replacement. It falls back to a
    summary mention only if no such entry is there, so a later ordinary `edit` whose rationale happens to say
    "supersede" can't masquerade as the transition reason.
    """
    own = []
    for entry, newer, older in zip(log, _paths_in_time(log, new_page), _paths_in_time(log, old_page), strict=True):
        if entry["title"] != managed_relative(newer.removesuffix(".md")):
            continue
        spelled = {spelling(older.removesuffix(".md")) for spelling in (managed_form, managed_relative)}
        if entry["op"] == "replace" and _said(entry).startswith(tuple(f"Supersedes `{path}` " for path in spelled)):
            return entry["summary"], entry["date"]
        own.append(entry)
    if len(new_page.supersedes) > 1:
        return None, None
    for entry in own:
        if entry["op"] == "replace" and not stands(_said(entry).partition("`")[2].partition("`")[0]):
            return entry["summary"], entry["date"]
    for entry in own:
        if entry["op"] != "replace" and "supersede" in entry["summary"].lower():
            return entry["summary"], entry["date"]
    return None, None


#: How long one answer reads the archives of the log for reasons that the live log lacks.
_ARCHIVE_SECONDS = 0.5


class _Log:
    """The change log of one answer, read once: the live log, and its archives only for a reason that it lacks."""

    def __init__(self, vault_root: Path) -> None:
        self._root = vault_root
        self._live: list[dict[str, str]] | None = None
        self._whole: list[dict[str, str]] | None = None

    def reason(
        self, new_page: ParsedPage, old_page: ParsedPage, stands: Callable[[str], bool]
    ) -> tuple[str | None, str | None]:
        if self._live is None:
            self._live = vault_module.read_log(self._root)
        found = _transition_reason(self._live, new_page, old_page, stands)
        if found[0] is not None:
            return found
        if self._whole is None:
            self._whole = page_log.everything(self._root, max_seconds=_ARCHIVE_SECONDS)
        return _transition_reason(self._whole, new_page, old_page, stands) if len(self._whole) > len(self._live) else found


def _build_timeline(
    vault_root: Path,
    ordered: list[ParsedPage],
    *,
    anchor: str,
    max_versions: int,
    keep: Keep = None,
    log: _Log,
) -> tuple[dict, int]:
    """Assemble one chain's timeline dict; returns (timeline, dropped_versions)."""
    dropped = 0
    shown = ordered
    if max_versions > 0 and len(ordered) > max_versions:
        dropped = len(ordered) - max_versions
        shown = ordered[-max_versions:]  # keep the most recent versions (head matters most)

    versions: list[dict] = []
    for page in shown:
        transition = None
        if page.superseded_by:
            succ = _load_link(vault_root, page.superseded_by[0], keep)
            if succ is not None:
                reason, tdate = log.reason(
                    succ, page, lambda path: bool(path) and _load_link(vault_root, f"[[{path}]]") is not None)
                transition = {
                    "reason": reason, "date": tdate, "replaced_by": {"path": succ.rel_path, "title": succ.title},
                }
        versions.append({
            "path": page.rel_path,
            "title": page.title,
            "status": page.status or "active",
            "date": page.updated,
            "claims": context_pack._extract_claims(page),
            "transition": transition,
        })

    # span + n_versions describe the WHOLE chain (`ordered`), not just the shown window —
    # the truncation note carries the dropped count, so these stay chain-level facts.
    dates = [p.updated for p in ordered if p.updated]
    timeline = {
        "chain_id": ordered[-1].rel_path,   # the active head
        "topic_anchor": anchor,
        "span": {
            "from": min(dates) if dates else "",
            "to": max(dates) if dates else "",
            "n_versions": len(ordered),
        },
        "versions": versions,
    }
    return timeline, dropped


def build_timelines(
    vault_root: Path,
    hits: list[Hit],
    *,
    max_chains: int | None = None,
    max_versions: int | None = None,
    keep: Keep = None,
) -> dict:
    """Resolve the hits' supersession chains into ordered timelines. Pure measurement.

    Dedups hits that land on the same chain (keyed by active-head path), drops chains of
    length < 2, orders each by the pointer spine, caps to `max_chains` (find-relevance
    order) and each timeline to `max_versions`, reporting every drop in `truncation`.
    A hit or chain member `keep` refuses is treated as absent before anything is built
    or counted, so the anchor, the head and the caps rest on pages the caller may see.
    """
    max_chains = _int_env(max_chains, "EVERMATTER_EVOLUTION_MAX_CHAINS", _DEFAULT_MAX_CHAINS)
    max_versions = _int_env(max_versions, "EVERMATTER_EVOLUTION_MAX_VERSIONS", _DEFAULT_MAX_VERSIONS)

    seen_heads: set[str] = set()
    log = _Log(vault_root)
    built: list[tuple[dict, int]] = []  # (timeline, dropped_versions)
    for hit in hits:
        if keep is not None and not keep(hit.path):
            continue
        page = find_module._CACHE.get(vault_root / hit.path, vault_root)
        if page is None:
            continue
        way = _onward(vault_root, page, keep)
        head = way[-1].rel_path
        if head in seen_heads:
            continue  # another hit already surfaced this chain
        ordered = _resolve_chain(vault_root, way, keep)
        if len(ordered) < 2:
            continue  # nothing replaced, as far as this page tells; an older page may still link to it
        seen_heads.add(head)
        built.append(_build_timeline(
            vault_root, ordered, anchor=page.rel_path, max_versions=max_versions, keep=keep, log=log,
        ))

    # Apply the chains cap FIRST, so per-timeline version-truncation notes below can only
    # reference chains that are actually returned (never a dropped one).
    truncation: list[str] = []
    total = len(built)
    if max_chains > 0 and total > max_chains:
        built = built[:max_chains]
        truncation.append(
            f"showing {max_chains} of {total} chains "
            f"({total - max_chains} more not shown; raise `limit`)"
        )

    timelines: list[dict] = []
    for timeline, dropped in built:
        if dropped:
            truncation.append(
                f"timeline {timeline['chain_id']} capped at {max_versions} versions "
                f"({dropped} older not shown; raise EVERMATTER_EVOLUTION_MAX_VERSIONS)"
            )
        timelines.append(timeline)
    return {"timelines": timelines, "truncation": truncation}


def evolution(
    vault_root: Path,
    *,
    query: str,
    limit: int = 10,
    scope: str = "kb",
    projects: list[str] | None = None,
    tags: list[str] | None = None,
) -> dict:
    """Timelines of how the topic's conclusions changed, from supersession chains. Read-only.

    Finds the topic, resolves each hit's supersession chain, and returns one ordered
    timeline per chain. Empty `timelines` means nothing matching the topic has been
    superseded — honestly empty, not an error. Results are bounded by `find`'s candidate
    pool (≤100): a chain whose only matching members fall outside it won't surface.
    """
    from .governance import egress

    keep = egress.restricted_release_filter(vault_root)
    # Overfetch candidates since several hits collapse into one chain; `find` clamps to
    # 100, so an "uncapped" (limit<=0) call fetches that full pool.
    overfetch = 100 if limit <= 0 else min(max(limit * _OVERFETCH, 25), 100)
    hits = find_module.find(
        vault_root,
        query=query,
        scope=scope,
        projects=projects,
        tags=tags,
        limit=overfetch,
        # No graph lane for a caller other than the owner (see `op_find`).
        graph=not egress.caller_restricted(vault_root),
    )
    built = build_timelines(vault_root, hits, max_chains=limit, keep=keep)
    return {"query": query, **built}


def evolution_for_path(
    vault_root: Path,
    *,
    path: str,
    max_versions: int | None = None,
) -> dict:
    """Return the recorded supersession chain for one known page.

    This is the path-specific counterpart to :func:`evolution`: it avoids topic-search
    ambiguity when a caller already has a canonical review target. Assembly remains
    pointer-ordered and measurement-only; a page with no supersession history returns an
    honest empty timeline.
    """
    from .governance import egress

    try:
        canonical_path = get_page.get_page(vault_root, path=path).path
    except get_page.GetError as exc:
        raise ValueError(f"{exc.code}: {exc.reason}") from exc
    keep = egress.restricted_release_filter(vault_root)
    if keep is not None and not keep(canonical_path):
        # Refused exactly as a missing page, so the answer is the same whether
        # the page is withheld or was never written.
        raise ValueError(f"NOT_FOUND: file does not exist: {get_page.missing_path_for(path)}")
    page = find_module._CACHE.get(vault_root / canonical_path, vault_root)
    if page is None:
        raise ValueError(f"NOT_FOUND: no readable page at {canonical_path}")
    return evolution_for_page(
        vault_root,
        page=page,
        target_path=canonical_path,
        max_versions=max_versions,
    )


def evolution_for_page(
    vault_root: Path,
    *,
    page: ParsedPage,
    target_path: str | None = None,
    max_versions: int | None = None,
) -> dict:
    """Assemble one already-parsed page's recorded supersession chain.

    Review-context assembly uses this seam to avoid reparsing the selected target for
    each response section. Callers that only have a path use :func:`evolution_for_path`.
    """
    from .governance import egress

    canonical_path = target_path or page.rel_path
    keep = egress.restricted_release_filter(vault_root)
    ordered = _resolve_chain(vault_root, _onward(vault_root, page, keep), keep)
    if len(ordered) < 2:
        return {"target_path": canonical_path, "timelines": [], "truncation": []}

    resolved_max = _int_env(
        max_versions,
        "EVERMATTER_EVOLUTION_MAX_VERSIONS",
        _DEFAULT_MAX_VERSIONS,
    )
    timeline, dropped = _build_timeline(
        vault_root,
        ordered,
        anchor=canonical_path,
        max_versions=resolved_max,
        keep=keep,
        log=_Log(vault_root),
    )
    truncation = []
    if dropped:
        truncation.append(
            f"timeline {timeline['chain_id']} capped at {resolved_max} versions "
            f"({dropped} older not shown; raise max_versions)"
        )
    return {
        "target_path": canonical_path,
        "timelines": [timeline],
        "truncation": truncation,
    }

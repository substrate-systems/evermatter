"""The owner removes one saved Source for good (OpenSpec remove-saved-source, D1, D7 and D8).

``prepare`` backs ``sources.remove``. It changes nothing: it answers with the plan and a link, or with the progress of a
removal that was confirmed. Only the confirmation page completes a removal: ``session_oauth`` serves it after a fresh
sign-in of the owner, shows ``preview`` and calls ``confirm``. No operation and no ``evermatter`` command calls it.

The link is a signed, dated statement that names the Source, and no record of it is kept. It works once because a
removed Source has no page that a second use could take.
"""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from pathlib import Path, PurePosixPath
from sqlite3 import Connection
from typing import Any
from urllib.parse import quote

from . import access, artifact_recovery, memory_refs, upload_tokens, write_intake_settle
from .cli_ops import OpError
from .governance import trusted_views
from .vault_store import removal, removal_set, removal_stays, removal_work
from .vault_store.removal_stays import REMAINING, REMOVED, UNKNOWN, Place

#: What the link's signature covers besides the Source. A token made for another use never opens the page.
_LINK_SCOPE = "source-removal"
#: The fragment notice (D3): the plan, the page and every reply carry it.
NOTICE = (
    "Scraps of the Source's text can remain inside Evermatter's database files and in later backups, where no read or "
    "search reaches them."
)
#: What the plan and the progress add in each vault that closes a folder, whatever that folder holds (D7).
_CLOSED_PLAN = "Folders that the access file closes are left out of this answer. The page at the link lists all that goes."
_CLOSED_PROGRESS = (
    "Folders that the access file closes are left out of this answer. To check one, open it in the access file and ask again."
)
#: How many entries of a long list the plan, the page and the reply show. Each list states its full count.
SHOWN = 10
#: The code of a refusal after which the page shows the list again.
CHANGED = removal.CODE_CHANGED
_LINK_HINT = "Ask your assistant for a new link."


def unavailable(root: Path) -> OpError | None:
    """Why this install does not offer the removal of a Source, or None when it does.

    The operation, the confirmation page and each feature that depends on removal ask this one function (D8).
    """
    from . import write_intake_kept
    from .governance.principal import remote_owner_binding
    from .vault_store import mode

    if not write_intake_kept.person_parts_on():
        reason, hint = "it works on a personal server only", "Nothing more is needed from you."
    elif not mode.store_mode_for_reads(root):
        reason = "this vault keeps its pages in files, and only a vault in store mode can do it"
        hint = "Delete the Source in the ordinary way, or move the vault to store mode first."
    elif (base := write_intake_settle._service_base()) is None:  # noqa: SLF001 - the page's one address
        reason = "this service has no web address for its confirmation page"
        hint = "Set up the service's web address and owner sign-in, then try again."
    elif (owner := remote_owner_binding()) is None or owner.issuer != base or artifact_recovery.signing_root() is None:
        reason = "the owner sign-in that confirms it is missing"
        hint = "Set up the owner's sign-in of this service. Without it, nothing can confirm a removal."
    else:
        return None
    return OpError("SOURCE_REMOVAL_UNAVAILABLE", f"Nothing was removed: {reason}.", hint)


def gone(root: Path, named: str) -> OpError | None:
    """The answer for a reference or a link that led to a removed Source, for the owner. None for any other caller."""
    if not _owner_asks():
        return None
    with removal.reader(root) as conn:
        marker = None if conn is None else _find(root, conn, named)
    return None if marker is None else OpError(
        removal.CODE_REMOVED, f"This Source was removed on {_day(marker.removed_at)}.",
        "Call `sources.remove` with the same reference to see what is left of it.",
    )


def prepare(root: Path, named: str) -> dict[str, Any]:
    """The plan and the link for the Source that ``named`` names, or how far its removal is."""
    root = Path(root)
    if not _owner_asks():
        # One answer for every reference, so that it says nothing about what the vault holds.
        raise OpError("OWNER_ONLY", "Nothing was removed: only the owner can remove a Source.",
                      "Ask the owner of this memory.")
    if (refusal := unavailable(root)) is not None:
        raise refusal
    path = named if _identity(named) is not None else _path(root, named)
    with removal.reader(root) as conn:
        assert conn is not None
        # A question about a removal that was confirmed looks at the marker alone. The set reads every page of the vault.
        marker = None if _stored(conn, path) else _find(root, conn, named)
        if marker is None:
            try:
                return _prepared(root, conn, removal_set.read(root, conn, path, opened=_open_places(root)))
            except KeyError:
                raise OpError("NOT_FOUND", f"Nothing was removed: no Source has the name {named!r}.",
                              "Pass the reference or the path of the Source that the owner means.") from None
    return _progress(root, marker)


def _prepared(root: Path, conn: Connection, found: removal_set.SourceSet) -> dict[str, Any]:
    link = _link(found.confirmed.reference)
    opened = _open_places(root)
    notice = NOTICE if opened is None else f"{_CLOSED_PLAN} {NOTICE}"
    survey = removal_stays.survey(root, conn, found.confirmed)
    stays = _stays(root, conn, found, survey, opened)
    plan = {name: bounded(entries) for name, (_, entries) in _plan(conn, found, survey, stays, opened).items()}
    pages, files = (plan[name]["total"] for name in ("pages_that_go", "files_that_go"))
    return {
        "user_summary": (
            f"Nothing is removed yet. “{found.title}” goes for good, with {_count(pages, 'page')} and "
            f"{_count(files, 'file')} in all, when you confirm it at the link. {notice}"
        ),
        "for_the_person": f"Open this link, sign in and confirm: {link['url']} It works once, for 24 hours.",
        "state": "planned",
        "confirm": link,
        "source": {"title": found.title, "path": found.page, "ref": found.confirmed.reference},
        **plan,
        "notice": notice,
    }


def _stays(
    root: Path, conn: Connection, found: removal_set.SourceSet, survey: removal_stays.Survey,
    opened: Callable[[str], bool] | None = None,
) -> list[str]:
    """What the plan and the page say of each thing that will stay, from the list that the commit writes."""
    now = time.time()
    view = removal_stays.View(
        root, conn, survey.where, now, None, opened, frozenset() if opened is None else removal_stays.closed_now(root),
        names={sha256: path for path, sha256 in survey.files if opened is None or opened(path)},
        going=frozenset((*survey.identities, *found.confirmed.originals)),
    )
    return [f"{place.label} ({_end(place)}): {place.reason}." + (f" To delete it: {place.delete}." if place.delete else "")
            for place in removal_stays.look(view, (*survey.store, *survey.disk))]


def _plan(
    conn: Connection, found: removal_set.SourceSet, survey: removal_stays.Survey, stays: list[str],
    opened: Callable[[str], bool] | None = None,
) -> dict[str, tuple[str, list[str]]]:
    """What goes and what stays, for the operation's reply and for the page: a heading and the entries of each list.

    The reply passes ``opened``, so that it reads as if a closed folder held nothing. The page of the signed-in owner
    passes none: a person can only confirm what they see.
    """
    confirmed = found.confirmed
    if opened is not None:
        # Without the closed folder, no other Source keeps such a file.
        found = replace(found, shared={path: other for path, other in found.shared.items()
                                       if opened(path) and opened(other)})
        confirmed = replace(
            confirmed,
            pages={path: value for path, value in confirmed.pages.items() if opened(path)},
            parts={path: value for path, value in confirmed.parts.items() if opened(path)},
            originals={path: value for path, value in confirmed.originals.items() if opened(path)},
            rewrites=tuple(put for put in confirmed.rewrites if opened(put.rel)),
        )
    citing = sorted(path for path, targets in _citing(conn, found.confirmed).items()
                    if opened is None or (opened(path) and any(map(opened, targets))))
    pages = [found.page, *sorted({*confirmed.pages, *confirmed.parts} - {found.page})]
    return {
        "pages_that_go": ("Pages that go", pages),
        "files_that_go": ("Files that go", [
            *(path for path in confirmed.originals if path not in found.shared),
            *(path for path in survey.staged if opened is None or opened(path))]),
        "pages_that_lose_copied_text": ("Pages that stay and lose the text that they copied", [
            put.rel for put in confirmed.rewrites]),
        "cited_by": ("Pages that cite it. They stay, and may still quote it", citing),
        "what_stays": ("What stays, or can still hold a copy", stays),
    }


def _citing(conn: Connection, confirmed: removal.Confirmed) -> dict[str, set[str]]:
    """The pages that stay and the pages that each of them cites or relates to."""
    from . import vault

    going = {*confirmed.pages, *confirmed.parts}
    citing: dict[str, set[str]] = {}
    for target, links in vault.store_inbound_wikilinks(conn, going).items():
        for link in links:
            if link.path not in going:
                citing.setdefault(link.path, set()).add(target)
    for path, target in removal.related_page_pairs(conn, going):
        citing.setdefault(path, set()).add(target)
    return citing


# ------------------------------------------------------------------------------------------------------------- the page


@dataclass(frozen=True, slots=True)
class Option:
    """One thing that the person can confirm on the page."""

    label: str
    act: Callable[[], dict[str, Any]]
    #: The hash of the file that the option is about, which the page's digest covers with the label.
    about: str = ""


@dataclass(frozen=True, slots=True)
class Review:
    """What the confirmation page shows. ``shown`` is a digest of all that it lists, also what a long list leaves out."""

    heading: str
    text: str
    lists: list[tuple[str, dict[str, Any]]]
    options: list[Option]
    shown: str


def is_link(link: str) -> bool:
    """Whether a confirmation link is one of this module. A kept save's link holds no such token."""
    return link.startswith(upload_tokens.BOUND_PREFIX)


def preview(root: Path, link: str, *, details: bool) -> Review | None:
    """Check a link, and with ``details`` read what the page shows. It changes nothing."""
    reference = _opened(root, link)
    return _review(root, reference) if details else None


def confirm(root: Path, link: str, *, shown: str | None, choice: int | None) -> dict[str, Any]:
    """Do what the owner confirmed on the page: the option ``choice`` of the review whose digest is ``shown``.

    Only the confirmation page calls this. ``REMOVAL_SET_CHANGED`` says that the review is another one by now.
    """
    review = _review(root, _opened(root, link))
    if shown != review.shown:
        raise OpError(CHANGED, "Nothing was removed: the list changed after the page showed it.",
                      "Check the new list and confirm it.")
    if choice is None or not 0 <= choice < len(review.options):
        raise _stale("the page sent no choice")
    return review.options[choice].act()


def _review(root: Path, reference: str) -> Review:
    with removal.reader(root) as conn:
        if conn is None:
            raise _stale("the vault is not in store mode")
        marker = None if _stored(conn, reference) else _find(root, conn, reference)
        if marker is None:
            try:
                found = removal_set.read(root, conn, reference, opened=_open_places(root))
            except KeyError:
                raise _stale("this Source is not there") from None
            survey = removal_stays.survey(root, conn, found.confirmed)
            plan = _plan(conn, found, survey, _stays(root, conn, found, survey))
            return Review(
                "Remove this Source?", f"“{found.title}” goes for good. This cannot be undone. {NOTICE}",
                [(heading, bounded(entries)) for heading, entries in plan.values() if entries],
                [Option("Remove this Source", lambda: _remove(root, reference, found))],
                _digest(found, survey),
            )
    if not (choices := _choices(root, marker, _returned(root, marker))):
        raise _stale("this Source was already removed")
    return Review(
        "What should happen to these copies?", f"The Source was removed on {_day(marker.removed_at)}. {NOTICE}", [],
        choices, removal.digest(json.dumps([[option.label, option.about] for option in choices])),
    )


def _remove(root: Path, reference: str, found: removal_set.SourceSet) -> dict[str, Any]:
    with removal.reader(root) as conn:
        assert conn is not None
        citing = _citation_receipt(conn, _citing(conn, found.confirmed))

    def reread(tx: Connection) -> removal.Confirmed:
        try:
            return removal_set.read(root, tx, reference, opened=_open_places(root)).confirmed
        except KeyError:
            raise OpError(CHANGED, "Nothing was removed: the Source is not there any more.",
                          _LINK_HINT) from None

    removal.remove(root, replace(found.confirmed, citing=citing), reread=reread)
    return _progress(root, _marker(root, reference))


def _choices(root: Path, marker: removal.Marker, returned: list[removal.Returned]) -> list[Option]:
    """What only the owner can decide after a removal: each file that came back, and each media store that is away."""
    from .vault_store import projector, removal_replicas

    def after(act: Callable[[], None]) -> Callable[[], dict[str, Any]]:
        def run() -> dict[str, Any]:
            act()
            assert marker.reference is not None
            return _progress(root, _marker(root, marker.reference))
        return run

    options = []
    for file in returned[:SHOWN]:
        options += [
            Option(f"Delete {file.path}",
                   after(lambda file=file: removal.delete_returned(root, file)), file.sha256),
            Option(f"Keep {file.path} as a new Source",
                   after(lambda file=file: removal.keep_returned(root, file)), file.sha256),
        ]
    for store in removal_replicas.stores_away(marker):
        task = removal_work.Task(root, marker, projector.store_thread_runner(root, operation="source_removal"))
        options.append(Option(f"Stop waiting for the media store {store}, and keep its copy",
                              after(lambda task=task, store=store: removal_replicas.give_up(task, store))))
    return options


def _returned(root: Path, marker: removal.Marker) -> list[removal.Returned]:
    return removal.returned_files(root) if marker.returned else []


def _digest(found: removal_set.SourceSet, survey: removal_stays.Survey) -> str:
    # What stays too: when the other Source has gone by now, a file that the page showed as staying would go. The other
    # copies on this machine come and go with its work and say nothing about this Source, so they do not count.
    pages, originals, rewrites = found.confirmed.content()
    staged = [entry for entry in survey.disk if entry["kind"] == removal_stays.STAGED]
    return removal.digest(json.dumps([
        pages, originals, {rel: hashlib.sha256(body).hexdigest() for rel, body in rewrites.items()}, found.shared,
        survey.store, staged, survey.staged,
    ], sort_keys=True))


# ------------------------------------------------------------------------------------------------------------ the reply


def _progress(root: Path, marker: removal.Marker) -> dict[str, Any]:
    """What is left of a removed Source, place by place (D7)."""
    from .vault_store import removal_replicas

    opened = _open_places(root)
    notice = NOTICE if opened is None else f"{_CLOSED_PROGRESS} {NOTICE}"
    returned = [file for file in _returned(root, marker) if opened is None or opened(file.path)]
    closed = removal_stays.closed_now(root)
    with removal.reader(root) as conn:
        assert conn is not None
        places = removal_work.places_of(root, conn, marker, opened, closed)
    places += [Place(f"the file {file.path}", REMAINING, "a file of a removed Source came back",
                     "open the link to delete it or to keep it as a new Source") for file in returned]
    if marker.state != removal.REMOVED and all(place.kept or place.state == REMOVED for place in places):
        places.append(Place("the last check", REMAINING, "it has not run yet"))
    left = [place for place in places if place.state != REMOVED]
    with removal.reader(root) as conn:
        assert conn is not None
        identities = [
            item[0] if isinstance(item, list) else item
            for item in marker.work.get("citing", ())
            if opened is None or (
                isinstance(item, list) and removal_stays.seen(marker.work["where"], item[1], closed)
            )
        ]
        citing = [path for path in _paths(conn, identities) if opened is None or opened(path)]
        # Nothing tells where a page without a reference is, so its count could be that of a closed folder.
        cited_by = {**bounded(citing), "without_a_reference": identities.count("") if opened is None else None}
    reply = {
        "user_summary": f"{_first_sentence(left, everywhere=opened is None)} {notice}",
        # "removed" alone would tell an agent that no copy is left anywhere.
        "state": "cleaning" if marker.state != removal.REMOVED else "copies_remain" if left else (
            "removed" if opened is None else "removed_outside_closed_folders"),
        "removed_at": _moment(marker.removed_at),
        "left": [_shown(place) for place in left],
        "name_stays": {
            "reason": "These places and pages can still name the Source, and a page can still quote it.",
            "places": removal_work.names_kept(),
            "cited_by": cited_by,
        },
        "notice": notice,
        "diagnostics": {
            "places_checked": {place.label: place.state for place in places}, "removal_revision": marker.revision,
        },
    }
    # The link names the Source by its page, which a folder can have closed since.
    if marker.reference is not None and (returned or removal_replicas.stores_away(marker, closed)) and removal_stays.seen(
            marker.work["where"], removal.reference_digests(marker.reference), closed):
        link = _link(marker.reference)
        reply["confirm"] = link
        reply["for_the_person"] = f"Open this link, sign in and choose what happens to the copies: {link['url']}"
    return reply


def _first_sentence(left: list[Place], *, everywhere: bool) -> str:
    """The sentence that the agent can repeat. It names each place that still holds the Source, or that nobody could
    check. Without ``everywhere``, the reply leaves closed folders out, so it cannot speak for them."""
    subject = "The Source" if everywhere else "Outside the folders that the access file closes, the Source"
    if not left:
        return f"{subject} is removed."
    by_end: dict[str, list[str]] = {}
    for place in left:
        by_end.setdefault(_end(place), []).append(place.label)
    named = "; ".join(f"{', '.join(labels)} ({end})" for end, labels in by_end.items())
    if all(place.kept for place in left):
        return f"{subject} is removed from Evermatter, but these places keep some of it or can still hold a copy: {named}."
    return f"{subject} is gone from reading and search, but these places still hold it or could not be checked: {named}."


def _end(place: Place) -> str:
    if place.ends is not None:
        return place.ends
    if place.state == UNKNOWN:
        return "could not be checked"
    return "no end date" if place.kept else "end date not known yet"


def _shown(place: Place) -> dict[str, Any]:
    shown = {"place": place.label, "state": place.state, "ends": _end(place), "reason": place.reason}
    return {**shown, "to_delete_it": place.delete} if place.delete else shown


# -------------------------------------------------------------------------------------------------------------- helpers


def bounded(entries: Iterable[str]) -> dict[str, Any]:
    """The first entries of a list, with its full count."""
    entries = list(entries)
    return {"total": len(entries), "first": entries[:SHOWN]}


def _open_places(root: Path) -> Callable[[str], bool] | None:
    """Whether a path lies outside each ``excluded`` folder of ``_access.yaml``. None when no folder is closed."""
    return access.indexable_filter(Path(root))[1]


def _owner_asks() -> bool:
    from .governance import principal, raw_protection

    return raw_protection.is_owner(principal.effective_principal())


def _identity(named: str) -> str | None:
    return memory_refs.parse_memory_ref(named) or memory_refs.normalize_id(named)


def _path(root: Path, named: str) -> str:
    from . import page_names, vault

    # A Source often shares its title with the note compiled from it, and the Source is the one that is meant.
    path = page_names.resolve_page(
        root, named, prefer=lambda path: vault.in_append_only_tree(path) is not None, field="source")
    return path if PurePosixPath(path).suffix == ".md" else f"{path}.md"


def _link(reference: str | None) -> dict[str, Any]:
    root, identity = artifact_recovery.signing_root(), memory_refs.parse_memory_ref(reference)
    assert root is not None and identity is not None
    token = upload_tokens.mint_bound(
        root, audience=identity, scope=_LINK_SCOPE, ttl=write_intake_settle.LINK_SECONDS)
    base = write_intake_settle._service_base()  # noqa: SLF001 - the page's one address
    return {
        "url": f"{base}{write_intake_settle.CONFIRM_PATH}?link={quote(token, safe='')}",
        "expires_at": _moment(time.time() + write_intake_settle.LINK_SECONDS),
    }


def _opened(root: Path, link: str) -> str:
    """The reference that a link names."""
    if (refusal := unavailable(root)) is not None:
        raise refusal
    signing = artifact_recovery.signing_root()
    assert signing is not None
    identity = upload_tokens.bound_audience(link, signing, scope=_LINK_SCOPE)
    if identity is None:
        raise _stale("this link expired or was never issued")
    return memory_refs.memory_ref(identity)


def _stale(why: str) -> OpError:
    return OpError("CONFIRM_LINK_STALE", f"Nothing was removed: {why}.", _LINK_HINT)


def _find(root: Path, conn: Connection, named: str) -> removal.Marker | None:
    """The removal of what ``named`` led to. A page that lay in a closed folder is no answer for any caller."""
    return removal.find(conn, named, closed=removal_stays.closed_now(root))


def _stored(conn: Connection, named: str) -> bool:
    """Whether a page of the store has this reference or path now."""
    if (identity := _identity(named)) is None:
        return conn.execute(f"SELECT 1 FROM {trusted_views.source(conn, 'store_pages')} WHERE path = ?",  # noqa: S608
                            (named,)).fetchone() is not None
    return bool(_paths(conn, (identity,)))


def _marker(root: Path, reference: str) -> removal.Marker:
    with removal.reader(root) as conn:
        marker = None if conn is None else removal.find(conn, reference)
    assert marker is not None
    return marker


def _citation_receipt(conn: Connection, citing: dict[str, set[str]]) -> tuple[tuple[str, tuple[str, ...]], ...]:
    """Keep the citing page's ID and each target's path digest, without keeping any readable path."""
    return tuple((identity or "", tuple(sorted(map(removal.path_digest, citing[path]))))
                 for path, identity in conn.execute(
        "SELECT p.value, i.exomem_id FROM json_each(?) AS p "  # noqa: S608 - a trusted source name
        f"LEFT JOIN {trusted_views.source(conn, 'identities')} AS i ON i.path = p.value", (json.dumps(sorted(citing)),),
    ))


def _paths(conn: Connection, identities: Iterable[str]) -> list[str]:
    return [path for (path,) in conn.execute(
        f"SELECT path FROM {trusted_views.source(conn, 'identities')} "  # noqa: S608 - a trusted source name
        "WHERE exomem_id IN (SELECT value FROM json_each(?)) ORDER BY path",
        (json.dumps(list(identities)),),
    )]


def _count(number: int, noun: str) -> str:
    return f"{number} {noun}" if number == 1 else f"{number} {noun}s"


def _day(moment: float) -> str:
    return date.fromtimestamp(moment).isoformat()


def _moment(moment: float) -> str:
    return datetime.fromtimestamp(moment, UTC).isoformat(timespec="seconds")

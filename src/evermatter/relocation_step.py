"""A derived relocation's move step: the page and the links to it change in one step.

A relocation sealed in this shape (`SHAPE`, inside the plan's `derived_by`) moves each page with
the move leaf's own link rewrite, so the rename, the moved page's own transform and each linking
page's rewrite commit together, and a stop at any point leaves no link to a path that no longer
exists. The plan seals no page hash: each step reads the pages it writes once, with a guard, and
the leaf commits against those reads (`Reads`). The step checks only those pages, so a save to a
page that a later step writes never stops it.

This module holds what the step reads and checks; `curation` runs it and records its outcome.
"""

from __future__ import annotations

import difflib
import hashlib
import json
from collections.abc import Callable, Iterable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, Final

from . import vault
from .vault import PathGuard, PathGuardError

#: The `derived_by` value of a relocation whose move steps rewrite their own links. A derived plan
#: without it holds closing `repoint-links` steps and is refused at `apply`.
SHAPE: Final[str] = "relocate/2"
#: The most linking pages one move step rewrites. A move with more is not sealed: one step holds
#: the vault boundary while it rewrites them all. A generated vault measured a step at this size
#: (design.md, Measurements).
REFERRERS_PER_MOVE_STEP: Final[int] = 25
#: The reason a move over that bound is left out, as the review item and the reply show it.
TOO_MANY_LINKERS: Final[str] = "too many linking pages for one step"
#: How often a step reads again the pages whose guard failed before it refuses the move.
GUARD_RETRIES: Final[int] = 3
#: How long a retryable cause other than a busy vault may hold a step, from its first stop.
PENDING_LIMIT_SECONDS: Final[int] = 15 * 60
#: The receipt outcome of a move that wrote nothing and that the run passes.
REFUSED_KEPT: Final[str] = "refused-kept"
#: The receipt outcome of a step that a retryable cause held; the run stays `executing`.
PENDING: Final[str] = "pending"
#: How many characters around a rewritten link or mention its intent record keeps.
CONTEXT_CHARS: Final[int] = 40
#: What a paused step says when the page to repair is one the caller cannot see.
HIDDEN_REPAIR: Final[str] = (
    "A page this connection cannot see needs repair by the vault owner"
)
#: Why a page that is not UTF-8 text cannot be read.
NOT_TEXT: Final[str] = "it is not UTF-8 text"


def repair_reason(page: str, cause: str) -> str:
    """The reason of a step paused for a repair, which the run's reply leads with."""
    return f"Repair {page}: {cause}"


class StepRefused(Exception):
    """The move writes nothing and the run goes on with its next step (`refused-kept`)."""

    def __init__(self, code: str, reason: str) -> None:
        super().__init__(f"{code}: {reason}")
        self.code = code
        self.reason = reason


class StepPending(Exception):
    """A retryable cause held the move; it ran nothing and `resume` runs it again.

    `repair` names a page that someone must repair first: such a pause never counts toward
    `PENDING_LIMIT_SECONDS`.
    """

    def __init__(self, code: str, reason: str, repair: str | None = None) -> None:
        super().__init__(f"{code}: {reason}")
        self.code = code
        self.reason = reason
        self.repair = repair


class GuardFailed(Exception):
    """A page the step read changed before the commit, or a page started linking: read again."""


def links_move(binding: Mapping[str, Any]) -> bool:
    """Whether a sealed `move` or `unmove` binding rewrites its own links in this shape."""
    prepared = binding.get("prepared")
    return isinstance(prepared, Mapping) and prepared.get("links") is True


def current_shape(plan: Mapping[str, Any]) -> bool:
    return plan.get("derived_by") == SHAPE


def retired_shape(plan: Mapping[str, Any]) -> bool:
    """A derived plan sealed before this shape: its links wait for closing steps."""
    return plan.get("derived_by") is not None and plan.get("derived_by") != SHAPE


def run_key(root: Path) -> str | None:
    """The view a relocation run is sealed under, as one digest; None when it cannot be read.

    The audience, whether anything is withheld from the caller (`egress.caller_restricted`, which
    an owner without RAW authority is), the purpose, the connector ceiling (the denied scopes and
    the read view), the registry assignment, and the session's grants (`egress.session_view`,
    empty when none) decide which pages a caller sees and writes. The authorization session and the configuration
    revision are left out, so a run outlives a login and a configuration edit that leaves those
    alone. Only a caller under the same key applies or resumes the run, and a caller whose key
    cannot be read is refused: an unread input is never hashed into a shared key.
    """
    from .governance import connector_boundary, egress
    from .governance.principal import effective_principal

    root = Path(root)
    who = effective_principal()
    try:
        bound, _revision, assignment = connector_boundary.admission_identity(root, who)
    except connector_boundary.UNDECIDED:
        return None
    view = egress.session_view(root)
    if view is None:
        return None
    purpose, grants = view
    identity = {
        "audience": who.audience_id,
        "restricted": egress.caller_restricted(root),
        "purpose": purpose,
        "ceiling": list(bound.key()),
        "assignment": assignment,
        "grants": grants,
    }
    return hashlib.sha256(
        json.dumps(identity, sort_keys=True, separators=(",", ":"), default=str).encode()
    ).hexdigest()


def proposer() -> dict[str, str | None]:
    """Who proposed a run, as a refusal names it to a caller that sees the whole vault."""
    from .governance.principal import effective_principal

    who = effective_principal()
    binding = who.client_binding
    return {
        "audience": who.audience_id,
        "connector": None if binding is None else str(binding.client_id),
        "surface": who.surface,
    }


def span_pairs(text: str, old: str, new: str) -> list[list[str]]:
    """Each link that a move of `old` to `new` rewrites in `text`, as its text before and after."""
    from . import semantic_writes

    return sorted(
        [text[start:end], rewritten]
        for start, end, rewritten in semantic_writes.link_rewrites_for_move(text, old, new)
    )


def span_digest(path: str, pairs: Iterable[Sequence[str]]) -> str:
    """The digest an append-only page's rewrite is approved by: its path and its link rewrites."""
    body = {"path": path, "rewrites": sorted([str(a), str(b)] for a, b in pairs)}
    return hashlib.sha256(
        json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    ).hexdigest()


def regions(before: str, after: str) -> list[dict[str, Any]]:
    """The places where `after` differs from `before`, each with its text and the text around it.

    A link or mention rewrite changes text inside one line, so the regions are found line by line,
    trimmed to what differs. `line` and `at` place a region exactly (`rebuild`); `prefix` and
    `suffix` find it again by content after other edits moved it (`restore`).
    """
    old_lines = before.splitlines(keepends=True)
    new_lines = after.splitlines(keepends=True)
    found: list[dict[str, Any]] = []
    matcher = difflib.SequenceMatcher(None, old_lines, new_lines, autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            continue
        if tag == "replace" and i2 - i1 == j2 - j1:
            pairs = list(zip(old_lines[i1:i2], new_lines[j1:j2], strict=True))
            for offset, (a, b) in enumerate(pairs):
                if a != b:
                    found.append(_trimmed(a, b, i1 + offset))
        else:
            found.append(_trimmed("".join(old_lines[i1:i2]), "".join(new_lines[j1:j2]), i1))
    return found


def _trimmed(a: str, b: str, line: int) -> dict[str, Any]:
    prefix = 0
    limit = min(len(a), len(b))
    while prefix < limit and a[prefix] == b[prefix]:
        prefix += 1
    suffix = 0
    while suffix < limit - prefix and a[len(a) - 1 - suffix] == b[len(b) - 1 - suffix]:
        suffix += 1
    return {
        "line": line,
        "at": prefix,
        "before": a[prefix : len(a) - suffix],
        "after": b[prefix : len(b) - suffix],
        "prefix": a[max(0, prefix - CONTEXT_CHARS) : prefix],
        "suffix": a[len(a) - suffix : len(a) - suffix + CONTEXT_CHARS],
    }


def restore(
    text: str, recorded: Sequence[Mapping[str, Any]], *, forward: bool = False
) -> tuple[str, int, int]:
    """Put back each recorded region whose after text occurs exactly once with its context.

    A region is found by its text and the text around it, wherever its line now stands. One whose
    text or context someone changed is not found, and neither is one whose framed text occurs more
    than once, since nothing tells which occurrence the step wrote. `forward` applies the regions
    instead, from their before text to their after text, as a resumed move finishes them. It
    returns the text, the regions applied and the regions not found.
    """
    done = missed = 0
    for region in recorded:
        find, put = str(region["after"]), str(region["before"])
        if forward:
            find, put = put, find
        framed = f"{region['prefix']}{find}{region['suffix']}"
        first = text.find(framed) if (find or region["prefix"] or region["suffix"]) else -1
        if first >= 0 and text.find(framed, first + 1) < 0:
            text = f"{text[:first]}{region['prefix']}{put}{region['suffix']}{text[first + len(framed):]}"
            done += 1
        else:
            missed += 1
    return text, done, missed


def rebuild(after: str, recorded: Sequence[Mapping[str, Any]]) -> str:
    """The exact bytes a page held before the step, from its after bytes and its regions."""
    lines = after.splitlines(keepends=True)
    for region in sorted(recorded, key=lambda item: (item["line"], item["at"]), reverse=True):
        line = int(region["line"])
        if line >= len(lines):
            raise ValueError("the recorded region lies past the page's end")
        text = lines[line]
        at = int(region["at"])
        if text[at : at + len(region["after"])] != region["after"]:
            raise ValueError("the page does not hold the recorded rewrite")
        lines[line] = text[:at] + str(region["before"]) + text[at + len(region["after"]) :]
    return "".join(lines)


def advance(before: str, recorded: Sequence[Mapping[str, Any]]) -> str:
    """The bytes a step wrote, from the page's bytes before it and its regions, by position.

    A region's `line` and `at` place it in the bytes before the step, so this holds exactly for a
    page that still holds those bytes. It raises `ValueError` where a region's text is not there.
    """
    starts = [0]
    for line in before.splitlines(keepends=True):
        starts.append(starts[-1] + len(line))
    text = before
    for region in sorted(recorded, key=lambda item: (item["line"], item["at"]), reverse=True):
        line = int(region["line"])
        if line >= len(starts):
            raise ValueError("the recorded region lies past the page's end")
        offset = starts[line] + int(region["at"])
        if text[offset : offset + len(region["before"])] != region["before"]:
            raise ValueError("the page does not hold the recorded text")
        text = text[:offset] + str(region["after"]) + text[offset + len(region["before"]) :]
    return text


def undo_text(text: str, row: Mapping[str, Any]) -> tuple[str, bool]:
    """The text an undo writes from a linking page's text, and whether every region went back.

    A page that holds the bytes the step wrote, under rows that rebuild exactly, is rebuilt by
    position (`rebuild`). Any other page, a not-exact one included, gets back only the regions
    whose framed text occurs exactly once (`restore`).
    """
    recorded = list(row.get("regions") or ())
    if row.get("exact") is True and vault.content_hash(text) == row.get("after_hash"):
        with suppress(ValueError):
            return rebuild(text, recorded), True
    restored, _done, missed = restore(text, recorded)
    return restored, not missed


def _relative(root: Path, path: Path) -> str:
    try:
        return Path(path).resolve().relative_to(Path(root).resolve()).as_posix()
    except (ValueError, OSError):
        return Path(path).relative_to(Path(root)).as_posix()


@dataclass
class Reads:
    """The step's one guarded read of each page it writes, kept across its guard retries.

    The leaf reads through `read` (`move_file.ReferrerProof.read_text`), so it commits against
    exactly these bytes, and its intent record and witness name them too.
    """

    root: Path
    pages: dict[str, tuple[str, PathGuard]] = field(default_factory=dict)
    errors: dict[str, BaseException] = field(default_factory=dict)

    def read(self, root: Path, path: Path) -> tuple[str, PathGuard]:
        rel = _relative(root, path)
        if rel in self.pages:
            return self.pages[rel]
        try:
            text, guard = vault.read_guarded_text(root, path)
        except (OSError, UnicodeDecodeError, PathGuardError) as error:
            self.errors[rel] = error
            raise
        self.errors.pop(rel, None)
        self.pages[rel] = (text, guard)
        return text, guard

    def failed(self) -> list[str]:
        """The pages whose guard no longer holds: a save landed after the step read them."""
        stale = []
        for rel, (_text, guard) in self.pages.items():
            try:
                guard.recheck(self.root)
            except Exception:  # noqa: BLE001 - any failed recheck means the read is stale
                stale.append(rel)
        return stale

    def forget(self, paths: Iterable[str]) -> None:
        for rel in paths:
            self.pages.pop(rel, None)
            self.errors.pop(rel, None)

    def text(self, rel: str) -> str | None:
        found = self.pages.get(rel)
        return found[0] if found is not None else None


def unreadable(reads: Reads, paths: Iterable[str]) -> None:
    """Hold the move for a linking page that it could not read (`hold_unreadable`).

    Only pages the caller sees are read, so the page named is one it sees.
    """
    for rel in sorted(set(paths) & set(reads.errors)):
        hold_unreadable(
            rel, reads.errors[rel], shown=True, code="RELOCATE_LINKER_UNREADABLE", what="the linking page"
        )


def hold_unreadable(rel: str, error: BaseException, *, shown: bool, code: str, what: str) -> None:
    """Hold the step for a page it must read and could not: the moved page or a linking page.

    A page that cannot be decoded or that fails its path guard (a symlinked page) pauses the step
    until someone repairs it (`repair`), which never counts toward the pending limit: the vault's
    census refuses every later move too, so refusing this one would buy nothing. Any other read
    error may clear by itself, so it holds the step under the pending limit. The page is named
    only when the caller sees it (`shown`).
    """
    if isinstance(error, (UnicodeDecodeError, PathGuardError)):
        if not shown:
            raise StepPending(code, HIDDEN_REPAIR, repair="")
        cause = (
            NOT_TEXT
            if isinstance(error, UnicodeDecodeError)
            else "it fails its path guard, for example as a filesystem link"
        )
        raise StepPending(code, repair_reason(rel, cause), repair=rel)
    named = f"{what} {rel}" if shown else "a page this step reads"
    raise StepPending(code, f"{named} could not be read ({type(error).__name__}); resume retries it")


def field_state(frontmatter: Mapping[str, Any] | None, name: str) -> dict[str, Any]:
    """Whether a page's frontmatter holds a field, and its value as JSON, which a step seals."""
    present = isinstance(frontmatter, Mapping) and name in frontmatter
    value = frontmatter.get(name) if present else None
    return {
        "present": present,
        "value": json.loads(json.dumps(value, sort_keys=True, default=str, ensure_ascii=False)),
    }


def field_states(text: str | None, names: Iterable[str]) -> dict[str, dict[str, Any]]:
    """`field_state` of each named field of a page's text; a page with no text holds none."""
    frontmatter = vault.parse_frontmatter(text)[0] if text is not None else None
    return {name: field_state(frontmatter, name) for name in sorted(names)}


def page_title(text: str) -> str | None:
    frontmatter, body, _raw = vault.parse_frontmatter(text)
    return vault.authored_title(frontmatter, body)


def page_identity(text: str | None) -> str | None:
    """The moved page's `exomem_id`, which finds it again after an edit changed its bytes."""
    if text is None:
        return None
    from . import memory_refs

    frontmatter, _body, _raw = vault.parse_frontmatter(text)
    return memory_refs.read_identity(frontmatter).id if isinstance(frontmatter, Mapping) else None


def check_title(root: Path, old: str, sealed_title: str | None, text: str) -> None:
    """Refuse a rename-by-title move whose page's title no longer gives the sealed name."""
    if sealed_title is None:
        return
    from . import note_types, relocate

    title = page_title(text)
    if title == sealed_title:
        return
    frontmatter, _body, _raw = vault.parse_frontmatter(text)
    try:
        note_type = note_types.Basis(root).resolve(frontmatter.get("type")).require()
    except Exception:  # noqa: BLE001 - a page whose type no longer resolves keeps its name
        note_type = None
    if note_type is not None and title is not None and relocate.title_stem(
        root, old, note_type, title
    ) == relocate.title_stem(root, old, note_type, sealed_title):
        return
    raise StepRefused(
        "RELOCATE_TITLE_CHANGED",
        f"the title of {old} changed since the relocation was approved, so it no longer gives "
        "the approved name; relocate this page again",
    )


def check_destination(root: Path, source: str, destination: str) -> None:
    """Refuse a destination that a file or another live page's title now holds.

    The title-occupancy rule runs again (`title_occupancy.TitleCheck`); a collision refuses the
    move rather than taking a number that the person did not approve.
    """
    from . import title_occupancy

    try:
        PathGuard.capture(Path(root), destination, leaf_policy="absent")
        taken = False
    except PathGuardError:
        taken = True
    if taken:
        raise StepRefused(
            "RELOCATE_DESTINATION_TAKEN",
            f"{destination} exists now; the page stays at {source}. Relocate it again to choose "
            "another name",
        )
    try:
        titles = title_occupancy.TitleCheck(Path(root), None)
    except ValueError:
        return
    stem = PurePosixPath(destination).stem
    name = PurePosixPath(destination).name
    if titles.held(stem, excluding=source) or (
        titles.vault_wide and titles.name_held(name, excluding=source)
    ):
        raise StepRefused(
            "RELOCATE_DESTINATION_TAKEN",
            f"another live page holds the name of {destination} now; the page stays at {source}. "
            "Relocate it again to choose another name",
        )


@dataclass
class Planned:
    """What one attempt of a move step plans to write, as the leaf hands it to the checks."""

    #: Each linking page the step writes: its read text, its new text and its append-only tree.
    pages: dict[str, tuple[str, str, str | None]] = field(default_factory=dict)
    #: The linking pages the step's inbound read found, for the recheck before the commit.
    linking: frozenset[str] = frozenset()
    #: Pages whose links an undo found changed and left to the leaf's backward rewrite.
    unrestored: list[str] = field(default_factory=list)


def append_only_approved(
    item: Any,
    text: str,
    *,
    old: str,
    new: str,
    expected: str | None,
    row: Mapping[str, Any] | None = None,
) -> bool:
    """Whether the move's planned rewrite of an append-only page (`item`, the leaf's
    `InboundRewrite`) is the one its approval names, from the page's `text` as read.

    The rewrite must match the approved span digest (`expected`) and give exactly the text the
    move writes: the live links to the old path rewritten, or for an undo (`row`, the forward
    move's record of the page) every region the move wrote put back (`undo_text`). A pointer-write
    proof that refuses the rewrite now refused nothing at the seal, so the page changed since and
    its rewrite no longer matches. The step's checks and the finish of a stopped move share it.
    """
    if expected is None or item.refusal is not None:
        return False
    if row is not None:
        restored_text, whole = undo_text(text, row)
        pairs = [[str(region["after"]), str(region["before"])] for region in row.get("regions") or ()]
        return whole and span_digest(item.path, pairs) == expected and item.content == restored_text
    from . import semantic_writes

    return (
        span_digest(item.path, span_pairs(text, old, new)) == expected
        and item.content == semantic_writes.rewrite_wikilinks_for_move(text, old, new)[0]
    )


def verifier(
    root: Path,
    *,
    old: str,
    new: str,
    prepared: Mapping[str, Any],
    reads: Reads,
    planned: Planned,
    undo: bool,
    restored: Mapping[str, Mapping[str, Any]] | None = None,
) -> Callable[..., Callable[[], None]]:
    """The leaf's `ReferrerProof.verify` for a move step: every check the step makes at step time.

    A forward move checks the moved page's title, the destination under the title rule, each
    append-only page's rewrite against its span digest and the applier's scope and naming for each
    linking page. An undo checks the destination too (the old path), and each append-only page
    against its undo digest; it does not check the title, which never gives the old name.
    """
    spans: Mapping[str, str] = prepared.get("spans") or {}

    def verify(inbound, named_in, plans, visible, writable, _complete) -> Callable[[], None]:
        linking = {hit.path for hit in inbound}
        unreadable(reads, linking | set(named_in))
        unimported(root, old, visible)
        source = reads.text(old)
        if source is not None and not undo:
            check_title(root, old, prepared.get("title"), source)
        check_destination(root, old, new)
        planned.pages.clear()
        planned.linking = frozenset(linking)
        for item in plans:
            if item.kept and item.path in linking:
                raise StepRefused(
                    "RELOCATE_LINKER_WITHHELD",
                    f"the linking page {item.path} may not show the page's new name, so its link "
                    "would break; the page stays where it is",
                )
            if not (item.changes or item.mentions):
                continue
            if not writable(item.path):
                raise StepRefused(
                    "RELOCATE_LINKER_OUT_OF_SCOPE",
                    f"the linking page {item.path} is outside what this caller may write, so its "
                    "link would break; the page stays where it is",
                )
            text = reads.text(item.path)
            if text is None:
                raise GuardFailed(item.path)
            if item.append_only:
                expected = spans.get(item.path)
                matches = append_only_approved(
                    item, text, old=old, new=new, expected=expected,
                    row=((restored or {}).get(item.path) or {}) if undo else None,
                )
                if expected is None:
                    raise StepRefused(
                        "RELOCATE_NEW_APPEND_ONLY_LINKER",
                        f"the append-only page {item.path} started linking after the approval, so "
                        "its rewrite is not approved; the page stays where it is",
                    )
                if not matches:
                    raise StepRefused(
                        "RELOCATE_SPAN_CHANGED",
                        f"the rewrite of the append-only page {item.path} no longer matches the "
                        "approved links; the page stays where it is",
                    )
            planned.pages[item.path] = (text, item.content, item.append_only)

        def recheck() -> None:
            # The inbound set read again right before the commit: a page that started linking
            # since the step's read makes the step read again rather than leave its link. A page
            # the caller's ceiling withholds is left out here as the leaf left it out.
            found = inbound_paths(root, old)
            if found is not None:
                found = {path for path in found if visible(path)}
            if found is not None and not found <= planned.linking | set(planned.pages):
                raise GuardFailed(sorted(found - planned.linking - set(planned.pages))[0])

        return recheck

    return verify


def unimported(root: Path, old: str, visible: Callable[[str], bool]) -> None:
    """Hold the move while a store-mode vault has a linking file that the store has not imported.

    The store has no page to rewrite for such a file, so the move would leave its link broken;
    the import clears it, and the step's pending limit bounds the wait. A file the caller cannot
    see is not one its move rewrites, so it never holds the step.
    """
    from .vault_store import targets as store_targets

    if not store_targets.owns_any(Path(root), files=(old,)):
        return
    checks = store_targets.inbound_links(Path(root), [old])
    waiting = sorted(
        {link.path for item in checks.values() for link in item.unimported if visible(link.path)}
    )
    if waiting:
        raise StepPending(
            "RELOCATE_LINKER_UNIMPORTED",
            f"the linking file {waiting[0]} is not imported into the store yet; resume retries it",
        )


def inbound_paths(root: Path, target: str) -> set[str] | None:
    """The pages that link `target` now, by one inbound read; None when the read fails."""
    found = inbound_paths_many(root, [target])
    return None if found is None else found.get(target, set())


def inbound_paths_many(root: Path, targets: Iterable[str]) -> dict[str, set[str]] | None:
    """The pages that link each of `targets` now, by one inbound read for all of them; None when
    the read fails."""
    try:
        found = vault.find_inbound_wikilinks_many(Path(root), list(targets))
    except Exception:  # noqa: BLE001 - the commit's own guards still bind every planned page
        return None
    return {target: {hit.path for hit in hits} for target, hits in found.items()}


def intent_pages(planned: Planned) -> list[dict[str, Any]]:
    """Each linking page the step writes, as its intent record names it.

    A page's regions are its reverse delta, and the record keeps no other bytes of the page. Before
    the record is written, the page's previous bytes are rebuilt from its after bytes and those
    regions by position (`rebuild`) and compared with the bytes the step read. A page whose regions
    do not rebuild them is flagged not exact (`exact` false): its undo never rebuilds it by
    position and puts back only what it finds once (`undo_text`).
    """
    rows = []
    for rel, (before, after, append_only) in sorted(planned.pages.items()):
        changed = regions(before, after)
        try:
            exact = rebuild(after, changed) == before
        except ValueError:
            exact = False
        rows.append(
            {
                "path": rel,
                "before_hash": vault.content_hash(before),
                "after_hash": vault.content_hash(after),
                "append_only": append_only is not None,
                "regions": changed,
                "exact": exact,
            }
        )
    return rows

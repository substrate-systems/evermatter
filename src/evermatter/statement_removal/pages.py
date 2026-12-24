"""Cut marked statements out of pages and their kept versions, and delete marked pages whole.

``remove`` takes every marked page through the same steps, and a second run with the same progress
ends in the same state. All cuts come first, since a mark names the text as it was read; then each
page gets a path without the words, the links to it follow, and its records do.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterable
from pathlib import Path, PurePosixPath
from typing import Any

from .. import (
    access,
    compiled_history,
    memory_refs,
    move_file,
    originals,
    path_mentions,
    provenance,
    source_capture,
    source_custody,
    source_eraser,
    source_erasure,
    vault,
)
from ..cli_ops import OpError
from . import deletion, lineage, links, losses, memory, names, rename, review, text_cut
from .marks import Cut, Mark, Named, PageMarks, RemovalRefused, Whole, by_page, changed_since
from .progress import Progress, present_path
from .report import (
    KEPT_ACCESS,
    KEPT_CUSTODY,
    KEPT_FOLDER,
    KEPT_LETTERS,
    KEPT_LINK,
    KEPT_NAME,
    KEPT_ORIGINAL,
    KEPT_PROTECTION,
    KEPT_UNMARKED,
    KEPT_UNPROVEN,
    LOST_OUTSIDE_LINKS,
    WAITS_BIN,
    WAITS_BIN_FILES,
    WAITS_DELETION,
    WAITS_ERASURE,
    WAITS_OUTSIDE_EDIT,
    Report,
)
from .wordings import Wordings

__all__ = ["Cut", "Named", "Progress", "RemovalRefused", "Report", "Whole", "Wordings", "remove"]

_CUT = "cut"
_LINKS = "links"
_RECORDS = "records"
_HISTORY = "history"
_BIN = "bin"
_DONE = "done"

#: Changes the text of a page, or of the kept version with the given name (None for the page).
_Change = Callable[[str, str | None], str]


def remove(root: Path, marks: Iterable[Mark], wordings: Wordings, *, progress: Progress) -> Report:
    """Take every marked statement out of its page and that page's kept versions.

    The caller holds the vault's mutation boundary, and in a single store the store thread. It
    passes the same marks and wordings again to continue a removal that was cut off. A page that
    changed since it was marked refuses the run before anything is written.
    """
    run = _Removal(Path(root), wordings, progress)
    wanted = [marked for marked in by_page(marks) if run.admits(marked)]
    for marked in wanted:
        run.check(marked)
    for marked in wanted:
        if marked.whole is None:
            run.cut(marked)
    for marked in wanted:
        if marked.whole is None:
            run.name(marked)
        else:
            run.delete(marked)
    losses.of_origins(run.root, progress.get("sources", {}), run.report)
    for marked in wanted:
        if marked.whole is None:
            run.look_again(marked)
    for rel, text in memory.outside_edits(run.root):
        if text is None or wordings.stand_in_name(rel) or wordings.stand_in(text):
            run.report.add(run.report.waiting, rel, WAITS_OUTSIDE_EDIT)
        elif wordings.in_name(rel) or wordings.holds(text):
            run.report.add(run.report.staying, rel, KEPT_LETTERS, letters_only=True)
    return run.report


class _Removal:
    def __init__(self, root: Path, wordings: Wordings, progress: Progress) -> None:
        self.root, self.wordings, self.progress = root, wordings, progress
        self.report = Report(wordings, progress.state.setdefault("report", {}))

    # What may be written at all.

    def admits(self, marked: PageMarks) -> bool:
        """Whether the page may be changed; a page that may not stays, unchanged and named."""
        if access.writable_reason(self.root, marked.page) is not None:
            self.report.add(self.report.kept, marked.page, KEPT_ACCESS)
            return False
        found = memory.read(self.root, self.path(marked.page))
        if found is None or not _in_custody(self.root, found[0]):
            return True
        if marked.whole is not None and _erasable(self.root, found[0]):
            return True
        self.report.add(self.report.kept, marked.page, KEPT_CUSTODY)
        return False

    def check(self, marked: PageMarks) -> None:
        """Refuse before the first write when a mark does not fit its page or version."""
        place = self.progress.place(marked.page)
        if place:
            return
        found = memory.read(self.root, marked.page)
        if found is None:
            raise changed_since()
        text = found[0]
        if marked.whole is not None:
            if vault.content_hash(text) != marked.whole.content_hash:
                raise changed_since()
            return
        text_cut.cut(text, marked.of(None))
        held = {_name(path): path for path in self.versions(text)}
        for name in marked.versions:
            version = memory.version_of(self.root, held[name]) if name in held else None
            if version is None:
                raise changed_since()
            text_cut.cut(version[0]["prior"]["source"], marked.of(name))

    # Where a page is now.

    def path(self, marked: str) -> str:
        """The page's path now."""
        return present_path(self.progress.place(marked), marked) or marked

    def versions(self, text: str) -> list[str]:
        reference = memory.reference_of(text)
        return [] if reference is None else memory.versions(self.root, reference)

    # The steps of a page that stays.

    def cut(self, marked: PageMarks) -> None:
        place = self.progress.place(marked.page)
        if self.progress.done(place, _CUT) or not marked.cuts:
            return

        def change(text: str, version: str | None) -> str:
            cuts = marked.of(version)
            if not cuts or vault.content_hash(text) in self.progress.numbers.values():
                return text
            return text_cut.cut(text, cuts)

        self.write(marked.page, place, _CUT, change, counts={
            "pages cut": int(bool(marked.of(None))), "versions cut": len(marked.versions),
        })
        self.progress.finish(place, _CUT)

    def name(self, marked: PageMarks) -> None:
        """Take the words out of the page's name, title, older paths and records."""
        place = self.progress.place(marked.page)
        if self.progress.done(place, _DONE):
            return
        rel = self.renamed(marked, place, leaving=False)
        if rel is None:
            return
        text = self.text(rel)
        if self.wordings.stand_in_name(PurePosixPath(marked.page).parent.as_posix()):
            self.report.add(self.report.kept, marked.page, KEPT_FOLDER)
        if not self.progress.done(place, _LINKS):
            known = links.names(self.root, (marked.page, rel), self.texts(text), own=(marked.page, rel))
            self.relink(marked.page, rel, known.with_words(self.wordings), gone=False)
            self.progress.finish(place, _LINKS)

        def change(found: str, _version: str | None) -> str:
            return lineage.without_wordings(text_cut.retitle(found, self.wordings), self.wordings)

        self.write(rel, place, _RECORDS, change, former=marked.page)
        self.progress.finish(place, _DONE)

    def renamed(self, marked: PageMarks, place: dict[str, Any], *, leaving: bool) -> str | None:
        """The page's path once its name holds no words, or the same path where it keeps its name."""
        rel = self.path(marked.page)
        stands, below = self.wordings.stand_in_name, names.below_top(PurePosixPath(marked.page))
        held = stands(marked.page) or stands(below, inside=True) if leaving else stands(PurePosixPath(marked.page).name)
        if not held:
            if stands(below, inside=True) and not stands(marked.page):
                self.report.add(self.report.kept, rel, KEPT_LETTERS, letters_only=True)
            return rel
        if "name" not in place:
            text = self.text(rel)
            if _has_original(self.root, rel, text):
                self.report.add(self.report.kept, rel, KEPT_ORIGINAL)
                return rel
            new = names.choose(self.root, rel, text, self.wordings, leaving=leaving)
            if new is None:
                self.report.add(self.report.kept, rel, KEPT_NAME)
                return rel
            up = len(PurePosixPath(rel).parts) - len(PurePosixPath(new).parts)
            self.progress.record(place, name=PurePosixPath(new).name, up=up)
            rel = new
        if not self.progress.done(place, "renamed"):
            found = memory.read(self.root, marked.page)
            text = found[0] if found is not None else self.text(rel)
            rename.move(self.root, marked.page, rel, text)
            self.report.count("pages renamed", marked.page)
            self.report.add(self.report.lost, rel, LOST_OUTSIDE_LINKS)
            self.progress.finish(place, "renamed")
        return rel

    def look_again(self, marked: PageMarks) -> None:
        """Name a page that still holds a wording where no mark was."""
        rel = self.path(marked.page)
        found = memory.read(self.root, rel)
        kept = [] if found is None else [found[0], *(
            version[0] for path in self.versions(found[0])
            if (version := memory.version_of(self.root, path)) is not None
        )]
        if self.wordings.stand_in(kept):
            self.report.add(self.report.staying, rel, KEPT_UNMARKED)
        elif self.wordings.holds(kept):
            self.report.add(self.report.staying, rel, KEPT_LETTERS, letters_only=True)

    # The steps of a page that goes.

    def delete(self, marked: PageMarks) -> None:
        place = self.progress.place(marked.page)
        if self.progress.done(place, _DONE):
            return
        assert marked.whole is not None
        rel = self.path(marked.page)
        found = memory.read(self.root, marked.page) or memory.read(self.root, rel)
        if "operation" in place or found is not None and _in_custody(self.root, found[0]):
            self.erase(marked, place)
            return
        if found is not None and not self.progress.done(place, _BIN):
            rel = self.leave(marked, place, found[0])
        if not deletion.recorded(self.root, (rel,)):
            self.report.add(self.report.waiting, rel, WAITS_DELETION)
            return
        begun = self.progress.done(place, _BIN)
        placed = deletion.bin_entry(self.root, rel, marked.whole.content_hash, begun=begun)
        if placed is not None:
            self.progress.finish(place, _BIN)
            if deletion.empty_bin_entry(self.root, placed):
                self.report.add(self.report.waiting, rel, WAITS_BIN_FILES)
                return
        elif not begun:
            self.report.add(self.report.waiting, rel, WAITS_BIN)
            return
        self.report.count("pages deleted", marked.page)
        self.progress.finish(place, _DONE)

    def leave(self, marked: PageMarks, place: dict[str, Any], text: str) -> str:
        """Everything up to the page's way into the bin."""
        rel = self.renamed(marked, place, leaving=True)
        assert rel is not None and marked.whole is not None
        if not self.progress.done(place, _LINKS):
            known = links.names(self.root, (marked.page, rel), self.texts(text), own=(marked.page, rel))
            self.relink(marked.page, rel, known, gone=True)
            self.progress.finish(place, _LINKS)
        if rel != marked.page:
            self.write(rel, place, _RECORDS, lambda found, _version: found, former=marked.page)
        versions = self.versions(text)
        self.progress.record(place, versions=max(len(versions), place.get("versions", 0)))
        self.report.count("versions deleted", marked.page, place["versions"])
        memory.delete_versions(self.root, versions)
        self.progress.finish(place, _HISTORY)
        deletion.to_bin(self.root, rel, marked.whole.content_hash)
        self.progress.finish(place, _BIN)
        return rel

    def erase(self, marked: PageMarks, place: dict[str, Any]) -> None:
        """Remove a captured Source by its own operation, or leave it unchanged where that refuses.

        A page that refers to the Source is a reason to refuse, so no link is repaired before.
        """
        rel, found = marked.page, memory.read(self.root, marked.page)
        assert marked.whole is not None
        known = links.names(self.root, (rel,), [] if found is None else [found[0]], own=(rel,))
        if found is not None:
            self.progress.record(place, operation=place.get("operation") or str(uuid.uuid4()),
                                 reference=memory.reference_of(found[0]))
        target = place["operation"], place["reference"], marked.whole.content_hash
        try:
            # The page goes after the erasure has begun, so without it the same operation is there to be finished.
            answer = source_eraser.finish(self.root, *target) if found is None else source_eraser.erase(
                self.root, target[0], _identity(found[0]), *target[1:])
        except OpError:
            if _retired(self.root, place["reference"]):
                raise
            answer = {}
        if not _retired(self.root, place["reference"]):
            self.report.add(self.report.kept, rel, KEPT_CUSTODY)
        elif not answer["settled"]:
            self.report.add(self.report.waiting, rel, WAITS_ERASURE)
            return
        else:
            self.relink(rel, rel, known, gone=True)
            self.report.count("captured sources erased", rel)
            if answer["status"] != "complete":
                self.report.add(self.report.kept, rel, KEPT_UNPROVEN)
        self.progress.finish(place, _DONE)

    # Links, and the one write that every step shares.

    def relink(self, old: str, rel: str, known: links.Names, *, gone: bool) -> None:
        """Repair the links to the page in every page and kept version, each in one write of its own."""
        moves = path_mentions.renames(self.root, [(old, rel)]) if old != rel and not gone else ()
        visited: set[str] = set()

        def change(text: str, _version: str | None) -> str:
            if gone:
                return links.unlinked(text, known, self.wordings)[0]
            repointed = links.repointed(text, known, rel, self.wordings)[0]
            return path_mentions.rewrite(repointed, moves)[0]

        for page in list(memory.pages(self.root)):
            if memory.is_activity_log(page):
                continue
            found = memory.read(self.root, page)
            if found is None:
                continue
            text = found[0]
            visited.update(self.versions(text))
            if page == rel and gone:
                continue
            touched = [each for each in self.texts(text) if change(each, None) != each]
            place = self.progress.place(page)
            if not touched and not self.unfinished(place, _LINKS):
                continue
            if access.writable_reason(self.root, page) is not None:
                self.report.add(self.report.kept, page, KEPT_ACCESS)
            elif _in_custody(self.root, text):
                self.report.add(self.report.kept, page, KEPT_CUSTODY)
            elif any(_breaks(each, change(each, None)) for each in touched):
                self.report.add(self.report.kept, page, KEPT_LINK)
            else:
                self.write(page, place, _LINKS, change, counts={"pages with repaired links": 1})
        # What is kept of a page that is no longer in the memory.
        left = [path for path in memory.all_versions(self.root) if path not in visited]
        memory.commit(self.root, self.version_writes(left, change, None))

    def write(
        self, rel: str, place: dict[str, Any], step: str, change: _Change, *, former: str | None = None,
        counts: dict[str, int] | None = None,
    ) -> None:
        """Change one page with its kept versions, its review decision and its creation receipt.

        The numbers are recorded before the write, so a run that stops within it is finished and
        not repeated. What it did is reported in the same record that closes it.
        """
        found = memory.read(self.root, rel)
        if found is None:
            raise changed_since()
        live, guard = found
        recorded = place.get("write", {}) if self.unfinished(place, step) else {}
        if recorded and recorded["after"] == vault.content_hash(live):
            text = live
            before = review.Binding(rel, recorded["before"], recorded["print"])
        else:
            text = change(live, None)
            before = review.binding(rel, live)
            if text != live and not self.still_covered(rel, live, text):
                self.report.add(self.report.kept, rel, KEPT_PROTECTION)
                return
            recorded = {
                "step": step, "before": vault.content_hash(live), "after": vault.content_hash(text),
                "print": None if before is None else before.review_fingerprint,
                "keep": self.keeps_decision(rel, live, text), "open": True,
                "origin": losses.origin_changed(live, text),
            }
        self.progress.number(recorded["before"], recorded["after"])
        versions = self.version_writes(self.versions(text), change, rel)
        recorded.setdefault("versions", bool(versions))
        auxiliary = () if former is None and recorded["keep"] else review.receipt(
            self.root, text, replaced=lambda path: self.path_now(path, rel), lapsed=not recorded["keep"],
        )
        self.progress.record(place, write=dict(recorded))
        carried = review.Carried() if before is None else review.carry(
            self.root, before, text, live_text=live, guard=guard, keep=recorded["keep"], former=former,
        )
        page = [vault.PlannedWrite(self.root / rel, text, guard=guard)] if text != live else []
        writes = [*page, *carried.writes, *auxiliary, *versions]
        memory.commit(self.root, writes, guards=carried.guards, validate=carried.validate)
        if recorded["before"] != recorded["after"] or recorded["versions"]:
            for what, number in (counts or {}).items():
                self.report.count(what, rel, number)
            losses.of_page(self.root, rel, text, len(self.versions(text)), self.report)
        identity = memory_refs.identity_from_markdown(text) if recorded["origin"] else None
        if identity is not None:
            self.progress.state.setdefault("sources", {})[identity] = True
        self.progress.record(place, write={**recorded, "open": False})

    def version_writes(
        self, paths: Iterable[str], change: _Change, rel: str | None,
    ) -> list[vault.PlannedWrite]:
        """Each kept version with its text changed and its numbers computed again."""
        parsed = [(path, *found) for path in paths if (found := memory.version_of(self.root, path)) is not None]
        for path, entry, _text in parsed:
            source = entry["prior"]["source"]
            changed = change(source, _name(path))
            if changed != source:
                self.progress.number(vault.content_hash(source), vault.content_hash(changed))
                if entry.get("binding") is not None and entry["binding"] == _origin(source):
                    entry["binding"] = _origin(changed)
                entry["prior"] = {**entry["prior"], "source": changed}
                entry["before_hash"] = vault.content_hash(changed)
        writes = []
        for path, entry, text in parsed:
            if isinstance(entry.get("after_hash"), str):
                entry["after_hash"] = self.progress.current_number(entry["after_hash"])
            if isinstance(entry.get("reason"), str):
                entry["reason"] = self.wordings.replaced(entry["reason"])
            if rel is not None and isinstance(entry.get("path"), str):
                entry["path"] = self.path_now(entry["path"], rel)
            now = compiled_history._entry_text(entry)  # noqa: SLF001 - the owner's one spelling of an entry
            if now != text:
                writes.append(vault.PlannedWrite(
                    self.root / path, now, expected_hash=vault.content_hash(text),
                ))
        return writes

    def path_now(self, recorded: str, rel: str) -> str:
        """A recorded path of the page, or its present one where a wording stands in the recorded one alone."""
        stands = self.wordings.stand_in_name
        return rel if stands(recorded) and not stands(rel) else recorded

    def still_covered(self, rel: str, before: str, after: str) -> bool:
        """Whether each access rule that governs the page still does once its front matter changed."""
        if _front(before) == _front(after):
            return True
        guarded = names.Protection.of(self.root, rel, before)
        return guarded is not None and guarded.covers(self.root, rel, after)

    def keeps_decision(self, rel: str, before: str, after: str) -> bool:
        """False when the page loses its last connection here: its next ordinary edit asks a review."""
        if len(vault.rewritable_link_ranges(before)) == len(vault.rewritable_link_ranges(after)):
            return True
        return review.connected(self.root, rel, after) or not review.connected(self.root, rel, before)

    def unfinished(self, place: dict[str, Any], step: str) -> bool:
        recorded = place.get("write", {})
        return bool(recorded.get("open")) and recorded.get("step") == step

    def text(self, rel: str) -> str:
        found = memory.read(self.root, rel)
        if found is None:
            raise changed_since()
        return found[0]

    def texts(self, text: str) -> list[str]:
        """The page's text and that of each kept version."""
        kept = (memory.version_of(self.root, path) for path in self.versions(text))
        return [text, *(found[0]["prior"]["source"] for found in kept if found is not None)]


def _name(path: str) -> str:
    return path.rsplit("/", 1)[-1].removesuffix(".json")


def _origin(text: str) -> Any:
    return provenance.parse_origin(text, managed=True).payload


def _front(text: str) -> dict[str, Any] | None:
    try:
        return vault.parse_frontmatter(text, strict=True)[0]
    except ValueError:
        return None


def _breaks(before: str, after: str) -> bool:
    return _front(before) is not None and _front(after) is None


def _has_original(root: Path, rel: str, text: str) -> bool:
    return move_file._paired_artifact(root, rel) is not None or (  # noqa: SLF001 - the one judgement of a pair
        originals.note_original(_front(text) or {}) is not None
    )


def _in_custody(root: Path, text: str) -> bool:
    reference = memory.reference_of(text)
    return (
        reference is not None and source_custody.available()
        and source_custody.read_manifest(root, reference)[0] is not None
    )


def _retired(root: Path, reference: str) -> bool:
    manifest = source_custody.read_manifest(root, reference)[0]
    return manifest is not None and manifest.retirement is not None


def _identity(text: str) -> Any:
    return (_front(text) or {}).get("source_identity")


def _erasable(root: Path, text: str) -> bool:
    try:
        system = source_capture.validate_identity(_identity(text))["system"]
        policy = source_erasure.SourceErasurePolicy.from_env()
        return source_erasure.admission_refusal(root, policy, system) is None
    except (ValueError, source_capture.SourceCaptureError, OpError):
        return False

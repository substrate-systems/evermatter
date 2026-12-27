"""The second pass: every wikilink of a page, rewritten to the text that resolves after the relayout.

Today's resolver is built once. A link that it resolves to a page the plan moves gets that page's
file name when Obsidian's rule resolves the name to the page's new path (`obsidian_links.link_form`),
and else the page's full new path. It never gets a trailing part of the path, which only a
resolution by position can place, so every reader of a link finds the page. A link text that ends in a file extension other than `.md` names a file by its
full name, so it resolves against the files that are not Markdown by the same rule, and its new text
comes from the same link-form rule over those files after the move.
A frontmatter link written as a path always gets the new full path: a read that has no index of
page names at hand takes a frontmatter link as the path that it writes.
A link that it leaves unresolved or ambiguous keeps its bytes and is counted. Each planned text
is then resolved again under Obsidian's rule over the vault as it will be, and a text that does
not reach its page is reported as a plan failure with what the rule made of it. Pages are
scanned singly: a body is read, scanned and dropped.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING

from .. import bounded_yaml, kbdir, layout, obsidian_links, provenance, vault
from ..held_fs import vault_name_key

if TYPE_CHECKING:
    from .reverse_links import RecordedLinks

# The wikilink grammar fixes the brackets that wrap a link's text.
_OPEN, _CLOSE = "[[", "]]"


class Outcome(StrEnum):
    """What today's resolver makes of a link. The resolver's own three results, and the folder link."""

    RESOLVED = "resolved"
    UNRESOLVED = "unresolved"
    AMBIGUOUS = "ambiguous"
    #: A link to a folder (`[[Folder/]]`) names no page; the plan counts it and leaves it.
    FOLDER = "folder"


@dataclass(frozen=True, slots=True)
class Target:
    """The page a link text names today: its current path when the outcome is RESOLVED."""

    outcome: Outcome
    path: str | None = None
    #: The path names a file that is not Markdown, which a link reads by its full file name.
    attachment: bool = False


@dataclass(frozen=True, slots=True)
class LinkEdit:
    """A link whose text changes. `old` and `new` are the text between the brackets, alias included.

    `region` is `body` or `frontmatter`. `start` locates the first inner character in the page.
    `full_path` says the new text is a full vault path: the file name is not unique, or a frontmatter link
    keeps a path.
    `recorded` says `new` is the exact text an audit recorded for this place, already written for its quoting.
    `unlinks` says the edit turns the whole link, brackets included, into plain text: `old` and `new` are then
    the link's whole text and `start` locates its first bracket, so the revert can find the plain text again.
    """

    page: str
    region: str
    old: str
    new: str
    start: int
    full_path: bool = False
    attachment: bool = False
    target_path: str | None = None
    recorded: bool = False
    unlinks: bool = False


@dataclass(frozen=True, slots=True)
class LinkNote:
    """A link that the plan leaves as written, with the page that holds it."""

    page: str
    text: str


@dataclass(frozen=True, slots=True)
class LinkMiss:
    """A link whose planned text does not reach its page, with what an owner needs to act on it.

    `text` is the link text as written and `target` the page it resolves to today; `new_target`
    is that page's new path and `planned_text` the text the plan gives it. `rule_result` is what
    Obsidian's rule makes of `planned_text` and `matches` the files it names: none for an
    unresolved text, several for an ambiguous text, and another page for a text that resolves
    to the wrong page.
    """

    page: str
    text: str
    target: str
    new_target: str
    planned_text: str
    rule_result: obsidian_links.Resolution
    matches: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class OutsideLink:
    """A link from a page outside the managed root to a page inside it, and whether it breaks."""

    page: str
    text: str
    target: str
    new_target: str | None
    breaks: bool


@dataclass(slots=True)
class LinkCounts:
    """What the scan found, by outcome. `links` excludes links in code and in origin carriers.

    `attachment_links` and `attachment_edits` are the links that resolve to a file that is not
    Markdown, and the edits among them; both are part of `links` and `edits`, not apart from them.
    """

    pages_scanned: int = 0
    links: int = 0
    carrier_links: int = 0
    attachment_links: int = 0
    attachment_edits: int = 0
    edits: int = 0
    unchanged: int = 0
    to_outside: int = 0
    to_unmapped: int = 0
    unresolved: int = 0
    ambiguous: int = 0
    folder: int = 0
    to_retired_collection_paths: int = 0
    to_retired_pages: int = 0
    full_path_forms: int = 0
    edit_pages: int = 0
    append_only_edit_pages: int = 0
    frontmatter_edits: int = 0
    unreadable_pages: int = 0


@dataclass(slots=True)
class LinkScan:
    """The result of the second pass over every page, ready for a plan to hold."""

    counts: LinkCounts = field(default_factory=LinkCounts)
    edits: list[LinkEdit] = field(default_factory=list)
    unresolved: list[LinkNote] = field(default_factory=list)
    ambiguous: list[LinkNote] = field(default_factory=list)
    folder: list[LinkNote] = field(default_factory=list)
    retired_collection: list[LinkNote] = field(default_factory=list)
    #: Links to a page that the relayout removes, which the plan cannot turn into text: one in frontmatter or
    #: in a page with another owner.
    retired_unlinkable: list[LinkNote] = field(default_factory=list)
    outside: list[OutsideLink] = field(default_factory=list)
    outside_pages_scanned: int = 0
    failures: list[LinkMiss] = field(default_factory=list)
    unrestored: dict[str, tuple[int, ...]] = field(default_factory=dict)


def _names_collection_path(inner: str) -> bool:
    """Whether the link text names a path inside a collection layer, with or without the managed folder."""
    page = vault.split_wikilink_target(inner)[0]
    below = kbdir.managed_split(page, layout=kbdir.Layout.NESTED)
    return layout.in_collection_layer(page if below is None else below)


def _inner(text: str, start: int, end: int) -> str:
    return text[start + len(_OPEN) : end - len(_CLOSE)]


def quoted_text(style: str, text: str) -> str | None:
    """What `text`, written inside a YAML scalar quoted with `style`, reads back as; None when it does not read.

    A plain or block scalar reads as written. A link's text in a quoted value can hold an escape, such as
    `''` for an apostrophe, so it is read before it is resolved.
    """
    if style not in ("'", '"'):
        return text
    try:
        value = bounded_yaml.safe_load(f"{style}{text}{style}")
    except vault.yaml.YAMLError:
        return None
    return value if isinstance(value, str) else None


class LinkRewriter:
    """Rewrites the links of pages, against a single resolver and a single post-relayout index.

    `moved` maps the current path of each file the plan moves to its new path; `post_index` is
    Obsidian's basename index of the Markdown files of the vault as it will be, and
    `attachments_today` and `attachments_after` are the same index of the other files before and
    after the move. The resolver answers for today's Markdown files. `retired` is not consulted,
    because it asks the collection store, which a plan never opens: a link that resolves to no
    page and names a path inside a collection layer is counted as a link to a retired collection
    path instead of an unresolved link. `removed` holds the pages that the relayout deletes: a link
    to one becomes the text it showed.
    """

    def __init__(
        self,
        resolver: vault.WikilinkResolver,
        vault_root: Path,
        moved: Mapping[str, str],
        post_index: obsidian_links.Index,
        path_of_key: Mapping[str, str],
        attachments_today: obsidian_links.Index,
        attachments_after: obsidian_links.Index,
        *,
        source: kbdir.Managed,
        removed: Collection[str] = frozenset(),
    ) -> None:
        self._removed = removed
        self._resolver = resolver
        self._vault_root = vault_root
        self._source = source
        self._moved = moved
        self._forms = obsidian_links.link_forms(post_index)
        self._post_resolver = obsidian_links.IndexResolver(post_index)
        self._attachment_forms = obsidian_links.link_forms(attachments_after)
        self._attachments_today = obsidian_links.IndexResolver(attachments_today)
        self._post_attachments = obsidian_links.IndexResolver(attachments_after)
        self._path_of_key = path_of_key
        self._targets: dict[str, Target] = {}
        self._checked: dict[tuple[str, bool], obsidian_links.LinkMatch] = {}

    def target(self, inner: str) -> Target:
        """What today's resolver makes of the link text `inner`, answered once per page part."""
        page, _anchor = vault.split_wikilink_target(inner)
        found = self._targets.get(page)
        if found is None:
            found = self._targets[page] = self._resolve(inner, page)
        return found

    def _resolve(self, inner: str, page: str) -> Target:
        if page.endswith("/"):
            return Target(Outcome.FOLDER)
        if obsidian_links.names_attachment(page):
            found = self._attachments_today.resolve(page)
            if found.outcome is obsidian_links.Resolution.RESOLVED:
                return Target(Outcome.RESOLVED, found.path, attachment=True)
            if found.outcome is obsidian_links.Resolution.AMBIGUOUS:
                return Target(Outcome.AMBIGUOUS)
        try:
            canonical, _warning = vault.normalize_wikilink(
                inner,
                self._vault_root,
                resolver=self._resolver,
                strict=True,
                visible=vault.every_page,  # A closed page moves too, and the links to it follow.
                retired=lambda _path: None,
            )
        except vault.AmbiguousWikilinkError:
            return Target(Outcome.AMBIGUOUS)
        except vault.UnresolvedWikilinkError:
            return Target(Outcome.UNRESOLVED)
        path = self._path_of_key.get(vault.split_wikilink_target(canonical)[0])
        return Target(Outcome.RESOLVED, path) if path is not None else Target(Outcome.UNRESOLVED)

    def new_text(self, inner: str, target: Target, *, frontmatter: bool = False) -> tuple[str, bool] | None:
        """Find the target's link form in the destination namespace.

        `frontmatter` says the link sits in frontmatter, where a path stays a path.
        """
        path = target.path or ""
        new_path = self._moved.get(path, path)
        if path not in self._moved and self.reaches(inner, path, attachment=target.attachment):
            return inner, "/" in vault.split_wikilink_target(inner)[0]
        form = (self._attachment_forms if target.attachment else self._forms).get(new_path)
        if form is None:
            return None
        if "/" in form.text or form.full_path or (frontmatter and self._written_as_path(inner, path)):
            full = obsidian_links.literal_page_text(new_path)
            return obsidian_links.link_text(inner, full), form.full_path or "/" in full
        if not target.attachment and obsidian_links.names_attachment(form.text):
            if self._post_attachments.resolve(form.text).outcome is not obsidian_links.Resolution.UNRESOLVED:
                # The attachment and its companion share a name. Keep the companion's Markdown extension.
                return obsidian_links.link_text(inner, new_path), True
        return obsidian_links.link_text(inner, form.text), form.full_path

    def _written_as_path(self, inner: str, path: str) -> bool:
        """Whether a link names its page by path. The path of a page at the top of a root holds no folder."""
        page = vault.split_wikilink_target(inner)[0]
        named = vault_name_key(obsidian_links.without_suffix(page))
        return "/" in page or named in {
            vault_name_key(obsidian_links.without_suffix(spelled))
            for spelled in (path, kbdir.managed_relative(path, layout=self._source.layout))
        }

    def _match(self, text: str, *, attachment: bool) -> obsidian_links.LinkMatch:
        """What Obsidian's rule over the post-relayout vault makes of the link text, answered once per page part."""
        page, _anchor = vault.split_wikilink_target(text)
        key = (page, attachment)
        found = self._checked.get(key)
        if found is None:
            if attachment or obsidian_links.names_attachment(page):
                found = self._post_attachments.resolve(page)
            if found is None or (not attachment and found.outcome is obsidian_links.Resolution.UNRESOLVED):
                found = self._post_resolver.resolve(page)
            self._checked[key] = found
        return found

    def reaches(self, text: str, new_path: str, *, attachment: bool = False) -> bool:
        """Whether Obsidian's rule over the post-relayout vault resolves the link text to `new_path`."""
        return self._match(text, attachment=attachment).path == new_path

    def preserves_target(self, text: str, target: Target) -> bool:
        """Check that proposed text reaches the same file after the move."""
        path = target.path or ""
        return self.reaches(text, self._moved.get(path, path), attachment=target.attachment)

    def _entries(self, text: str, *, body: bool) -> tuple[list[tuple[str, int, bool]], int]:
        """The live links as `(inner, start, in_carrier)`, with the number that sit in carriers.

        A link in code is not live. A body link inside an origin carrier keeps its recorded
        bytes, so it is returned with its flag set and counted apart.
        """
        inside = provenance.in_carrier(text) if body else None
        found: list[tuple[str, int, bool]] = []
        carried = 0
        for match in vault.iter_body_wikilinks(text):
            in_carrier = bool(inside and inside(match.start(), match.end()))
            carried += in_carrier
            found.append((_inner(text, match.start(), match.end()), match.start() + len(_OPEN), in_carrier))
        return found, carried

    def scan_managed(
        self, scan: LinkScan, page: str, data: bytes, restore: RecordedLinks | None = None, *,
        preserve_valid: bool = False, unlinks: bool = True,
    ) -> None:
        """Count and plan the links of a page inside the managed root.

        `unlinks` says the page's own writer may turn a link to a removed page into text.
        """
        from ..record_formats import FrontmatterSpliceError, frontmatter_string_spans
        from .facts import INGESTED_INTO

        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            scan.counts.unreadable_pages += 1
            return
        counts = scan.counts
        counts.pages_scanned += 1
        _frontmatter, body, block = vault.parse_frontmatter(text)
        regions = [("body", body, len(text) - len(body))]
        if block is not None and _OPEN in block and (header := vault._FM_PATTERN.match(text)) is not None:
            try:
                spans = frontmatter_string_spans(block)
            except (FrontmatterSpliceError, vault.yaml.YAMLError):
                counts.unreadable_pages += 1
                return
            # Only authored string values carry links. The pointer planner handles ingested_into.
            regions.extend(
                ("frontmatter", block[start:end], header.start(1) + start)
                for key, (value, start, end) in spans.items()
                if key and key[0] != INGESTED_INTO and _OPEN in value
            )
        before = counts.edits
        live = []
        read: dict[int, str] = {}
        quoting: dict[int, str] = {}
        for region, region_text, offset in regions:
            links, carried = self._entries(region_text, body=region == "body")
            counts.carrier_links += carried
            for inner, start, in_carrier in links:
                if in_carrier:
                    continue
                live.append((region, inner, offset + start))
                if region == "frontmatter":
                    quoting[offset + start] = region_text[:1]
                    if (meant := quoted_text(region_text[:1], inner)) not in (None, inner):
                        read[offset + start] = meant
        actions = {}
        if restore is not None:
            actions, unresolved = restore.edits(data, text, {start: inner for _, inner, start in live})
            if unresolved:
                scan.unrestored[page] = unresolved
            if restore.unlinked:
                relinks, lost = restore.relinks(data, text)
                counts.edits += len(relinks)
                scan.edits.extend(
                    LinkEdit(page, "body", edit.old, edit.new, edit.start, recorded=True) for edit in relinks
                )
                if lost:
                    scan.unrestored[page] = (*scan.unrestored.get(page, ()), *lost)
        for region, inner, start in live:
            counts.links += 1
            if start in actions and actions[start] is None:
                counts.unchanged += 1
            else:
                self._plan_link(
                    scan, page, region, read.get(start, inner), start,
                    restore=actions.get(start), preserve_valid=preserve_valid, written=inner,
                    quoting=quoting.get(start, ""), unlinks=unlinks,
                    embedded=region == "body" and text[max(start - len(_OPEN) - 1, 0):start - len(_OPEN)] == "!",
                )
        if counts.edits > before:
            counts.edit_pages += 1
            counts.append_only_edit_pages += vault.in_append_only_tree(page, layout=self._source.layout) is not None

    def _plan_link(
        self, scan: LinkScan, page: str, region: str, inner: str, start: int, *,
        restore: str | None = None, preserve_valid: bool = False, written: str | None = None, quoting: str = "",
        unlinks: bool = True, embedded: bool = False,
    ) -> None:
        """Plan one link. `inner` is what the link reads as; `written` is its text in the page, when that differs.

        A link whose page is gone stays as it is, also when `restore` holds its earlier text.
        `quoting` is the quote that opens the frontmatter value holding the link: a recorded text is written for
        that quoting, so it is checked by what it reads as. `embedded` marks a body link written as an embed (`![[`).
        """
        written = inner if written is None else written
        counts = scan.counts
        target = self.target(inner)
        if restore is not None and target.outcome is not Outcome.UNRESOLVED and target.path not in self._moved:
            scan.unrestored[page] = (*scan.unrestored.get(page, ()), start)
            return
        note = LinkNote(page, inner)
        counts.attachment_links += target.attachment
        if target.outcome is Outcome.UNRESOLVED and _names_collection_path(inner):
            counts.to_retired_collection_paths += 1
            scan.retired_collection.append(note)
        elif target.outcome is Outcome.UNRESOLVED:
            counts.unresolved += 1
            scan.unresolved.append(note)
        elif target.outcome is Outcome.AMBIGUOUS:
            counts.ambiguous += 1
            scan.ambiguous.append(note)
        elif target.outcome is Outcome.FOLDER:
            counts.folder += 1
            scan.folder.append(note)
        elif target.path in self._removed:
            counts.to_retired_pages += 1
            if region == "body" and unlinks:
                # The whole link goes, so that the revert finds its text again from the span's own bytes. An embed's
                # `!` goes with it, or the page would show a stray `!` before the text.
                bang = "!" if embedded else ""
                counts.edits += 1
                scan.edits.append(LinkEdit(
                    page, region, f"{bang}{_OPEN}{written}{_CLOSE}", obsidian_links.link_label(inner),
                    start - len(_OPEN) - len(bang), target_path=target.path, unlinks=True,
                ))
            else:
                scan.retired_unlinkable.append(note)
        else:
            path = target.path or ""
            new_path = self._moved.get(path, path)
            stays_outside = path not in self._moved and vault.managed_split(
                path, layout=self._source.layout, unmanaged=self._source.unmanaged,
            ) is None
            counts.to_outside += stays_outside
            if (preserve_valid or stays_outside) and restore is None and self.reaches(inner, new_path, attachment=target.attachment):
                if stays_outside:
                    return
                counts.unchanged += 1
                return
            planned = self.new_text(inner, target, frontmatter=region == "frontmatter")
            if planned is None:
                counts.to_unmapped += 1
                if restore is not None:
                    scan.unrestored[page] = (*scan.unrestored.get(page, ()), start)
                return
            meant = None if restore is None else quoted_text(quoting, restore) or restore
            if meant is not None and not self._names_again(meant, target):
                restore = None  # It would name another page now: the link keeps its page and gets a new text.
            new, full_path = planned if restore is None else (restore, "/" in vault.split_wikilink_target(restore)[0])
            if restore is None:
                self._self_check(scan, page, inner, target, new)
            if new == (inner if restore is None else written):
                counts.unchanged += 1
                return
            counts.edits += 1
            counts.frontmatter_edits += region == "frontmatter"
            counts.full_path_forms += full_path
            counts.attachment_edits += target.attachment
            scan.edits.append(LinkEdit(
                page, region, written, new, start, full_path, target.attachment, target.path, recorded=restore is not None,
            ))

    def _names_again(self, recorded: str, target: Target) -> bool:
        """Whether a recorded link text names the page of the link that replaced it, in the vault as it will be.

        Obsidian's rule knows no titles, so a text that it finds nowhere counts when it is the title of this page alone.
        """
        match = self._match(recorded, attachment=target.attachment)
        path = target.path or ""
        if match.outcome is obsidian_links.Resolution.UNRESOLVED:
            title = vault.title_key(vault.wikilink_page_key(vault.split_wikilink_target(recorded)[0]))
            return self._resolver.titles.get(title) == (path.removesuffix(".md"),)
        return match.path == self._moved.get(path, path)

    def _self_check(self, scan: LinkScan, page: str, inner: str, target: Target, new: str) -> None:
        """Resolve a planned text again over the vault as it will be, and record it when it misses its page."""
        path = target.path or ""
        new_path = self._moved.get(path, path)
        match = self._match(new, attachment=target.attachment)
        if match.path == new_path:
            return
        scan.failures.append(
            LinkMiss(page, inner, target.path or "", new_path, new, match.outcome, match.paths)
        )

    def scan_outside(self, scan: LinkScan, page: str, data: bytes) -> None:
        """List the links of a page outside the managed root that resolve into it, and which of them break."""
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            return
        scan.outside_pages_scanned += 1
        for inner, _, _carrier in self._entries(text, body=False)[0]:
            target = self.target(inner)
            if target.outcome is Outcome.RESOLVED and target.path in self._removed:
                scan.outside.append(OutsideLink(page, inner, target.path or "", None, True))
                continue
            if target.outcome is not Outcome.RESOLVED or target.path not in self._moved:
                continue
            new_path = self._moved[target.path or ""]
            scan.outside.append(
                OutsideLink(
                    page,
                    inner,
                    target.path or "",
                    new_path,
                    not self.reaches(inner, new_path, attachment=target.attachment),
                )
            )

"""Choose a path without the words that is never more open than the one that it replaces."""

from __future__ import annotations

from pathlib import Path, PurePosixPath

from .. import access, extraction_parts, vault
from ..governance import lifecycle, membership, raw_protection
from ..governance import policy as access_policy
from ..vault_store import read as store_read
from . import text_cut
from .wordings import REMOVED, Wordings

_MOST_NUMBERED = 100


def choose(root: Path, rel: str, text: str, wordings: Wordings, *, leaving: bool) -> str | None:
    """The page's new path, or None when no path without the words is as protected as this one.

    A page that stays keeps its folder and each longer word of its name. One that goes whole may take any folder
    above it, and loses the letters inside a longer word too, for its last path stays in the proof of its deletion.
    """
    old = PurePosixPath(rel)
    before = old.name.removesuffix(".md")
    stem = text_cut.name_without(before, wordings, inside=leaving)
    if wordings.stand_in_name(stem, inside=leaving):
        stem = REMOVED
    folders = [old.parent]
    if leaving:
        above = [old.parent, *old.parent.parents]
        folders = sorted(above, key=lambda folder: wordings.stand_in_name(below_top(folder), inside=True))
    guarded = Protection.of(root, rel, text)
    if guarded is None:
        return None
    held = lifecycle.tombstoned_paths(root)
    for folder in folders:
        if folder == PurePosixPath(".") or wordings.stand_in_name(folder.as_posix()):
            continue
        if (folder, stem) == (old.parent, before):
            continue  # Only a number would tell the new path from the old one.
        names = _names_in(root, folder.as_posix())
        for number in range(1, _MOST_NUMBERED + 1):
            name = stem if number == 1 else f"{stem}{'-' if ' ' not in stem else ' '}{number}"
            candidate = (folder / f"{name}.md").as_posix()
            if lifecycle.is_tombstoned_in(held, candidate) or not _free(names, f"{name}.md"):
                continue
            if guarded.covers(root, candidate, text):
                return candidate
            break  # Another number changes nothing that an access rule on this folder reads.
    return None


def below_top(path: PurePosixPath) -> str:
    """What another path can change: every page lies in the top folder, whatever letters its name holds."""
    return "/".join(path.parts[1:])


def _names_in(root: Path, folder: str) -> frozenset[str]:
    """Every name that a page, a file or a folder has in ``folder``, in one letter case."""
    found = {entry.name for entry in (root / folder).iterdir()} if (root / folder).is_dir() else set()
    if store_read.serves(root, f"{folder}/page.md"):
        with store_read.snapshot(root) as view:
            found.update(page.path[len(folder) + 1 :].split("/", 1)[0] for page in view.pages(f"{folder}/"))
    return frozenset(name.casefold() for name in found)


def _free(names: frozenset[str], page: str) -> bool:
    """Whether the page's name, that of an original beside it and that of its part folder are free."""
    parts = extraction_parts.folder_for(Path(page)).name
    return not names & {name.casefold() for name in (page, page.removesuffix(".md"), parts)}


class Protection:
    """What covers a page now, so that a new path or a new text can be held against it."""

    def __init__(self, rel: str, policy: access_policy.Policy, classes: tuple[str, ...] | None,
                 scopes: frozenset[str]) -> None:
        self.rel, self.policy, self.classes, self.scopes = rel, policy, classes, scopes

    @classmethod
    def of(cls, root: Path, rel: str, text: str) -> Protection | None:
        """None when the policy cannot say what covers the page, so nothing may be taken for equal."""
        policy = access_policy.load(root)
        if policy.blocked:
            return None
        try:
            classes = membership.effective_classes(root, rel, policy, vault.content_hash(text))
            scopes = membership.prospective_scopes(root, rel, _front(text), classes=classes, policy=policy)
        except (membership.MembershipUnresolved, ValueError):
            return None
        return cls(rel, policy, classes, scopes)

    def covers(self, root: Path, rel: str, text: str) -> bool:
        """Whether every rule that governs the page now governs it at ``rel`` with ``text``.

        More scopes only ever withhold more, save one that declares a view, which hands pages out,
        and a scope that takes what no other selects: it stays only where it stood before.
        """
        if raw_protection.marked(self.rel) != raw_protection.marked(rel):
            return False
        if access.access_tier(root, self.rel) != access.access_tier(root, rel):
            return False
        if rel != self.rel and any(grant.path == rel for grant in self.policy.release_grants):
            return False
        try:
            scopes = membership.prospective_scopes(
                root, rel, _front(text), classes=self.classes, policy=self.policy,
            )
        except (membership.MembershipUnresolved, ValueError):
            return False
        added = scopes - self.scopes
        opens = {scope.id for scope in self.policy.scopes.values() if scope.serves_view is not None}
        return self.scopes <= scopes and not (added & opens)


def _front(text: str) -> dict:
    return vault.parse_frontmatter(text, strict=True)[0]

"""Owner findings about vault skills: a broken link, a shared name, a page that is no skill, and the skills the status filter hides.

An audit reads the catalogue's rows of `SKILL.md` pages, so the work grows with the number of skills and not with the
vault; it opens only the live skills' pages, to read their links. Each kind lists at most `PER_KIND` findings and says
how many it left out. The findings only report: nothing here blocks a write, a turn or the catalogue, and the audit
that carries them is served to the owner alone.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

from . import capture_method, context_catalogue, find, find_corpus, request_budget, vault_skills
from .audit import AuditFinding
from .governance import egress

CATEGORY = "skill_findings"

#: How many findings of one kind an audit lists; the rest are counted in a closing finding of that kind.
PER_KIND = 50

#: The kinds, as `meta.class` names them.
BROKEN_LINK = "broken_link"
DUPLICATE_NAME = "duplicate_name"
MISSING_FIELDS = "missing_fields"
HIDDEN = "hidden"
OMITTED = "omitted"
NOT_CHECKED = "not_checked"

#: How many of a finding's names or paths its text and `paths` carry.
_SHOWN = 5

#: How much of a link's authored target a finding quotes.
_TARGET_CHARS = 120


def check(vault_root: Path) -> tuple[list[AuditFinding], str]:
    """The skill findings of the vault and how complete they are: `complete`, `partial` or `unknown`.

    `unknown` says the catalogue is not built or this caller may not total the vault, never that no skill is broken.
    """
    root = Path(vault_root)
    if egress.owner_only_aggregate(root) is not None or not context_catalogue.sidecar_path(root).exists():
        return [], "unknown"
    catalogue = context_catalogue.ContextCatalogue(root)
    try:
        if not catalogue.built():
            return [], "unknown"
        pending = catalogue.pending()
        rows = [row for row in catalogue.skill_file_rows() if row[0] not in pending and vault_skills.is_skill_file(row[0])]
        behind = sorted(path for path in pending if vault_skills.is_skill_file(path))
    finally:
        catalogue.close()
    skills = [(path, name, lifecycle_class) for path, name, lifecycle_class in rows if name]
    live = [(path, name) for path, name, lifecycle_class in skills if not vault_skills.switched_off(lifecycle_class)]
    hidden = [path for path, _name, lifecycle_class in skills if vault_skills.switched_off(lifecycle_class)]
    kinds = {
        MISSING_FIELDS: _missing_fields(path for path, name, _class in rows if not name),
        DUPLICATE_NAME: _duplicate_names(live),
        BROKEN_LINK: _broken_links(root, live, {path: lifecycle_class for path, _name, lifecycle_class in skills}),
    }
    findings: list[AuditFinding] = []
    complete = not behind
    for kind, found in kinds.items():
        findings.extend(found[:PER_KIND])
        if len(found) > PER_KIND:
            complete = False
            findings.append(AuditFinding(
                category=CATEGORY, severity="info", path=found[PER_KIND].path,
                detail=f"{len(found) - PER_KIND} more {kind} findings are not listed.",
                meta={"class": OMITTED, "kind": kind, "omitted": len(found) - PER_KIND},
            ))
    if hidden:
        findings.append(_hidden(hidden))
    if behind:
        findings.append(AuditFinding(
            category=CATEGORY, severity="info", path=behind[0],
            detail=f"{len(behind)} skill pages changed since the catalogue last read them, so they are not checked yet.",
            paths=behind[:_SHOWN], meta={"class": NOT_CHECKED, "not_checked": len(behind)},
        ))
    return findings, "complete" if complete else "partial"


def _missing_fields(paths: Iterable[str]) -> list[AuditFinding]:
    return [
        AuditFinding(
            category=CATEGORY, severity="warn", path=path,
            detail="This SKILL.md page has no text name and text description in its frontmatter, so it is no skill and no turn offers it.",
            proposed_fix="Give the page a text name and a text description in its frontmatter.",
            meta={"class": MISSING_FIELDS},
        )
        for path in paths
    ]


def _duplicate_names(live: list[tuple[str, str]]) -> list[AuditFinding]:
    """One finding per name that two or more live skills share. A switched-off skill may keep its successor's name."""
    by_name: dict[str, list[str]] = {}
    for path, name in live:
        by_name.setdefault(name, []).append(path)
    return [
        AuditFinding(
            category=CATEGORY, severity="warn", path=paths[0],
            detail=f"{len(paths)} live skills share the name {name!r}, so a turn cannot tell them apart.",
            proposed_fix="Give each skill its own name, or switch one of them off by its status.",
            paths=paths[:_SHOWN], meta={"class": DUPLICATE_NAME, "name": name, "count": len(paths)},
        )
        for name, paths in sorted(by_name.items())
        if len(paths) > 1
    ]


def _broken_links(
    root: Path, live: list[tuple[str, str]], classes: dict[str, str | None],
) -> list[AuditFinding]:
    """One finding per link in a live skill's text that names a `SKILL` page that is missing or switched off.

    A bare title that names no page is normal in a vault and shows no skill was meant, so it is not reported.
    """
    resolver_for = lambda: find.borrow_query_resolver(root, schedule_rebuild=False)  # noqa: E731 - one lookup, named once
    found: list[AuditFinding] = []
    for path, _name in live:
        request_budget.checkpoint()
        page = find_corpus.CACHE.get(root / path, root)
        if page is None or "[[" not in page.body:
            continue
        for target in vault_skills.linked_pages(page.body):
            # The `SKILL` last segment is the file name the Agent Skills format fixes; it is how a link is known to name a skill.
            if not vault_skills.names_skill_file(target):
                continue
            resolved = capture_method.locate(root, target, resolver_for=resolver_for)
            if resolved is None:
                cause = "missing" if "/" in target else None
            elif resolved in classes and vault_skills.switched_off(classes[resolved]):
                cause = "switched_off"
            else:
                cause = None
            if cause is None:
                continue
            found.append(AuditFinding(
                category=CATEGORY, severity="warn", path=path,
                detail=(
                    f"A step links [[{target[:_TARGET_CHARS]}]], which "
                    + ("names no page." if cause == "missing" else "is a skill that is switched off.")
                ),
                proposed_fix=(
                    "Link the skill's current page, or remove the link." if cause == "missing"
                    else "Link a live skill, or switch the linked skill back on."
                ),
                meta={"class": BROKEN_LINK, "target": target[:_TARGET_CHARS], "cause": cause},
            ))
    return found


def _hidden(paths: list[str]) -> AuditFinding:
    return AuditFinding(
        category=CATEGORY, severity="info", path=paths[0],
        detail=f"{len(paths)} skills are switched off by their status, so no turn offers them.",
        proposed_fix="Give a skill a status whose class is live, or remove its status, to offer it again.",
        paths=paths[:_SHOWN], meta={"class": HIDDEN, "count": len(paths)},
    )

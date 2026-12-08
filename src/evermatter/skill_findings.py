"""Owner findings about vault skills: a broken link, a shared name, a name or description outside the Agent Skills format,
a folder past the skills extension's limits and a page that is no skill; and the skills the status filter hides.

An audit reads the catalogue's rows of `SKILL.md` pages in one native filter that opens no page (it scans the
catalogue's rows once, so that read grows with the catalogue), and opens only the live skills' pages, to read their
links and descriptions, and lists each live skill's folder once, so the reads grow with the number of skills and not
with the vault. Each kind lists at most `PER_KIND`
findings and says how many it left out. A skill the owner switched off by its status is no finding: it is information
that the audit reports beside its findings, because nothing in it is work to do. The findings only report: nothing here
blocks a write, a turn or the catalogue, and the audit that carries them is served to the owner alone.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from typing import Any

from . import (
    capture_method,
    context_catalogue,
    find,
    find_corpus,
    request_budget,
    skill_files,
    vault_skills,
)
from .audit import AuditFinding
from .governance import egress

CATEGORY = "skill_findings"

#: How many findings of one kind an audit lists; the rest are counted in a closing finding of that kind.
PER_KIND = 50

#: How many skills' folders one walk-and-release batch holds; the extension's page size bounds one cold page,
#: so it bounds one budgeted batch the same way (`skills_extension.PAGE_SIZE`).
_WALK_CHUNK = 50

#: The kinds, as `meta.class` names them.
BROKEN_LINK = "broken_link"
DUPLICATE_NAME = "duplicate_name"
MISSING_FIELDS = "missing_fields"
INVALID_NAME = "invalid_name"
LONG_DESCRIPTION = "long_description"
LARGE_FOLDER = "large_folder"
OMITTED = "omitted"
NOT_CHECKED = "not_checked"

#: The audit metadata key that carries the skills a status switched off.
SWITCHED_OFF = "switched_off_skills"

#: How many of a finding's names or paths its text and `paths` carry.
_SHOWN = 5

#: How much of a link's authored target a finding quotes.
_TARGET_CHARS = 120


def check(vault_root: Path) -> tuple[list[AuditFinding], str, dict[str, Any] | None]:
    """The skill findings of the vault, how complete they are (`complete`, `partial` or `unknown`) and the information
    about the skills a status switched off, or None when it switched none off.

    `unknown` says the catalogue is not built or this caller may not total the vault, never that no skill is broken.
    """
    root = Path(vault_root)
    if egress.owner_only_aggregate(root) is not None or not context_catalogue.sidecar_path(root).exists():
        return [], "unknown", None
    catalogue = context_catalogue.ContextCatalogue(root)
    try:
        if not catalogue.built():
            return [], "unknown", None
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
        INVALID_NAME: _invalid_names(live),
        LONG_DESCRIPTION: _long_descriptions(root, live),
        LARGE_FOLDER: _large_folders(root, live),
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
    if behind:
        findings.append(AuditFinding(
            category=CATEGORY, severity="info", path=behind[0],
            detail=f"{len(behind)} skill pages changed since the catalogue last read them, so they are not checked yet.",
            paths=behind[:_SHOWN], meta={"class": NOT_CHECKED, "not_checked": len(behind)},
        ))
    return findings, "complete" if complete else "partial", _switched_off(hidden) if hidden else None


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


def _invalid_names(live: list[tuple[str, str]]) -> list[AuditFinding]:
    """One finding per live skill whose name a client that lists skills would refuse; the skill stays in every other route.

    What it prevents: an owner who sees a skill in recall and never in the client's skill list. It only reports, so a
    wrong finding costs the owner one look at a name.
    """
    return [
        AuditFinding(
            category=CATEGORY, severity="warn", path=path,
            detail=(
                f"The skill name {name[:_TARGET_CHARS]!r} is outside the Agent Skills format, so a client that lists skills "
                "does not show it. Recall and read_page still offer it."
            ),
            proposed_fix=(
                f"Name it with 1 to {vault_skills.NAME_MAX_CHARS} lowercase letters, digits and single hyphens, "
                "such as plan-a-trip."
            ),
            meta={"class": INVALID_NAME, "name": name[:_TARGET_CHARS]},
        )
        for path, name in live
        if not vault_skills.name_fits_format(name)
    ]


def _long_descriptions(root: Path, live: list[tuple[str, str]]) -> list[AuditFinding]:
    """One finding per live skill whose description passes the format's length; recall offers only its first part.

    What it prevents: an owner whose skill never fits a turn because the words that say when it fits are cut. It only
    reports, so a wrong finding costs the owner one look at a description.
    """
    found: list[AuditFinding] = []
    for path, _name in live:
        request_budget.checkpoint()
        page = find_corpus.CACHE.get(root / path, root)
        skill = None if page is None else vault_skills.recognise(path, page.frontmatter)
        if skill is None or len(skill.description) <= vault_skills.DESCRIPTION_MAX_CHARS:
            continue
        found.append(AuditFinding(
            category=CATEGORY, severity="warn", path=path,
            detail=(
                f"The skill's description has {len(skill.description):,} characters, more than the Agent Skills format's "
                f"{vault_skills.DESCRIPTION_MAX_CHARS:,}, so recall offers only its first {vault_skills.DESCRIPTION_MAX_CHARS:,}."
            ),
            proposed_fix="Shorten the description to what the skill does and when to use it, and move the rest into its steps.",
            meta={"class": LONG_DESCRIPTION, "chars": len(skill.description)},
        ))
    return found


def _large_folders(root: Path, live: list[tuple[str, str]]) -> list[AuditFinding]:
    """One finding per live skill whose folder passes the skills extension's limits, so the extension does not offer it.

    What it prevents: an owner who sees a skill in recall and never in the client's skill list. It only reports.
    The folders are walked and released in chunks of the extension's page size, with the budget checked between
    chunks, so a long audit ends inside its deadline instead of after one pass over every skill.
    """
    found: list[AuditFinding] = []
    downloadable = egress.release_download_filter(root)
    for start in range(0, len(live), _WALK_CHUNK):
        request_budget.checkpoint()
        chunk = live[start:start + _WALK_CHUNK]
        released = skill_files.release_folders(
            root, skill_files.walk_folders(root, [path for path, _name in chunk]), downloadable=downloadable,
        )
        for path, _name in chunk:
            if released[path] is not None:
                continue
            found.append(AuditFinding(
                category=CATEGORY, severity="warn", path=path,
                detail=(
                    f"The skill's folder passes the skills extension's limits of {skill_files.SERVED_MAX_FILES} "
                    f"files, SKILL.md included, and {skill_files.SERVED_MAX_BYTES // (1024 * 1024)} MiB, so a "
                    "client that lists skills over MCP does not show it. Recall and read_page still offer it."
                ),
                proposed_fix="Move the files the skill does not need out of its folder.",
                meta={"class": LARGE_FOLDER},
            ))
    return found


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


def _switched_off(paths: list[str]) -> dict[str, Any]:
    """The skills a status switched off, as information beside the findings.

    A status is usually the owner's choice, so these are no finding and no work; the paths let the owner spot a skill
    that an imported status switched off by mistake. The list is cut at `_SHOWN` paths and says so when it is.
    """
    count = len(paths)
    if count == 1:
        detail = "1 skill is switched off by status, so no turn offers it. "
        undo = "To offer it again, give it a live status or remove its status."
    else:
        detail = f"{count} skills are switched off by status, so no turn offers them. "
        undo = "To offer one again, give it a live status or remove its status."
    shown = paths[:_SHOWN]
    cut = f" The first {len(shown)} of {count} paths are listed." if count > len(shown) else ""
    return {
        "count": count,
        "paths": shown,
        "detail": f"{detail}This is information, not work to do. {undo}{cut}",
    }

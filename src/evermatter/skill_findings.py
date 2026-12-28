"""Owner findings about vault skills: a broken link, a shared name, a name or description outside the Agent Skills format,
a page longer than the format's authoring guidance, a folder past the skills extension's or a Claude client's limits, a
skill the extension cannot serve exactly and a page that is no skill; and the skills the status filter hides.

An audit reads the catalogue's rows of `SKILL.md` pages in one native filter that opens no page (it scans the
catalogue's rows once, so that read grows with the catalogue), and opens only the live skills' pages, to read their
links and descriptions, and lists each live skill's folder once, so the reads grow with the number of skills and not
with the vault. Each kind lists at most `PER_KIND`
findings and says how many it left out. A skill the owner switched off by its status is no finding: it is information
that the audit reports beside its findings, because nothing in it is work to do. The findings only report: nothing here
blocks a write, a turn or the catalogue, and the audit that carries them is served to the owner alone.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from contextlib import ExitStack
from pathlib import Path
from typing import Any

from . import (
    capture_method,
    claude_skill_limits,
    context_catalogue,
    find,
    find_corpus,
    request_budget,
    reserved_paths,
    skill_files,
    skill_serving,
    vault_skills,
)
from .audit import AuditFinding
from .governance import egress

CATEGORY = "skill_findings"

#: How many findings of one kind an audit lists; the rest are counted in a closing finding of that kind.
PER_KIND = 50

#: The kinds, as `meta.class` names them.
BROKEN_LINK = "broken_link"
DUPLICATE_NAME = "duplicate_name"
MISSING_FIELDS = "missing_fields"
INVALID_FRONTMATTER = "invalid_frontmatter"
INVALID_NAME = "invalid_name"
LONG_DESCRIPTION = "long_description"
LONG_CORE = "long_core"
LARGE_FOLDER = "large_folder"
WITHHELD = "withheld"
CLIENT_LIMIT = "client_limit"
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
        behind = {path for path in pending if vault_skills.is_skill_file(path)}
    finally:
        catalogue.close()
    skills = [(path, name, lifecycle_class) for path, name, lifecycle_class in rows if name]
    live = [(path, name) for path, name, lifecycle_class in skills if not vault_skills.switched_off(lifecycle_class)]
    hidden = [path for path, _name, lifecycle_class in skills if vault_skills.switched_off(lifecycle_class)]
    from .vault_store import mode, read

    with ExitStack() as scope:
        scope.enter_context(read.request_snapshot(root, holder=CATEGORY))
        if mode.store_mode_for_reads(root):
            view = scope.enter_context(read.snapshot(root))
            # Skill-only inspection skips the corpus scan. Batch its guarded page reads in this same view.
            checked_paths = (path for path, name, state in rows if not name or not vault_skills.switched_off(state))
            scope.enter_context(view.prefetch(checked_paths, max_bytes=skill_files.SERVED_MAX_BYTES))
        kinds = {
            **_page_findings(root, (path for path, name, _class in rows if not name), behind),
            DUPLICATE_NAME: _duplicate_names(live),
            LONG_DESCRIPTION: _long_descriptions(root, live),
            LONG_CORE: _long_cores(root, live),
            **_folder_limits(root, live, behind),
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
                omitted_count=len(found) - PER_KIND,
            ))
    if behind:
        paths = sorted(behind)
        findings.append(AuditFinding(
            category=CATEGORY, severity="info", path=paths[0],
            detail=f"{len(paths)} skills changed before inspection could complete. Run the check again.",
            paths=paths[:_SHOWN], meta={"class": NOT_CHECKED, "not_checked": len(paths)},
            omitted_count=0,
        ))
    return findings, "complete" if complete else "partial", _switched_off(hidden) if hidden else None


def _page_findings(root: Path, paths: Iterable[str], behind: set[str]) -> dict[str, list[AuditFinding]]:
    found = {INVALID_FRONTMATTER: [], MISSING_FIELDS: []}
    for path in paths:
        request_budget.checkpoint()
        page = find_corpus.CACHE.get(root / path, root)
        if page is None:
            behind.add(path)
            continue
        if not page.frontmatter_valid:
            meta = {"class": INVALID_FRONTMATTER}
            detail = "YAML cannot read this skill's front matter"
            fix = "Correct the value YAML cannot read, such as a date that does not exist."
            if page.frontmatter_limit_hit:
                # The common reader bounds only YAML merges; the serving reader's size text does not apply here.
                meta["reason"] = skill_serving.FRONTMATTER_LIMIT
                detail = "The skill's front matter needs more YAML merges than the reader allows"
                fix = "Simplify its aliases and merged values."
            found[INVALID_FRONTMATTER].append(AuditFinding(
                category=CATEGORY, severity="warn", path=path,
                detail=f"{detail}, so it is no skill: no turn offers it and the client does not list it.",
                proposed_fix=fix,
                meta=meta,
            ))
        elif vault_skills.recognise(path, page.frontmatter) is None:
            found[MISSING_FIELDS].append(AuditFinding(
                category=CATEGORY, severity="warn", path=path,
                detail="This SKILL.md page has no text name and text description in its frontmatter, so it is no skill and no turn offers it.",
                proposed_fix="Give the page a text name and a text description in its frontmatter.",
                meta={"class": MISSING_FIELDS},
            ))
        else:
            behind.add(path)
    return found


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


def _invalid_name(path: str, name: str) -> AuditFinding:
    """Explain why a client that lists skills refuses the name."""
    shown = name[:_TARGET_CHARS]
    return AuditFinding(
        category=CATEGORY, severity="warn", path=path,
        detail=(
            f"The skill name {shown!r} is outside the Agent Skills format, so a client that lists skills "
            "does not show it. Recall and read_page still offer it."
        ),
        proposed_fix=(
            f"Name it with 1 to {vault_skills.NAME_MAX_CHARS} lowercase letters, digits and single hyphens, "
            "such as plan-a-trip."
        ),
        meta={"class": INVALID_NAME, "name": shown},
    )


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


def _long_cores(root: Path, live: list[tuple[str, str]]) -> list[AuditFinding]:
    """One finding per live skill whose `SKILL.md` body passes the provider's authoring limit in lines.

    What it prevents: a skill that costs every use its whole length because nothing told the owner to move its sections
    into files. The audit already opened these pages for `_long_descriptions`, so the check adds no read. It only
    reports, so a wrong finding costs the owner one look at a skill.
    """
    limit = claude_skill_limits.load().core_body_lines
    found: list[AuditFinding] = []
    for path, _name in live:
        request_budget.checkpoint()
        page = find_corpus.CACHE.get(root / path, root)
        lines = 0 if page is None else len(page.body.splitlines())
        if lines <= limit:
            continue
        found.append(AuditFinding(
            category=CATEGORY, severity="warn", path=path,
            detail=(
                f"The skill's page has {lines:,} lines, more than the {limit:,} the Agent Skills authoring guidance "
                "advises, so an agent reads all of them each time it uses the skill."
            ),
            proposed_fix=(
                "Keep the steps every use needs in the page, move each section into its own file in the skill's "
                "references/ folder, and link each file from the page. The core skill's "
                "references/skill-authoring.md says how."
            ),
            meta={"class": LONG_CORE, "lines": lines, "limit": limit},
        ))
    return found


def _folder_limits(root: Path, live: list[tuple[str, str]], behind: set[str]) -> dict[str, list[AuditFinding]]:
    """Folder findings and the estimated per-server count of skills this server lists.

    The per-server count leaves out the live skills the extension never lists for a name outside the format, a name
    two skills share, a folder past its limits, or a page or file it cannot serve exactly. It still counts a skill that
    egress would withhold: that needs each skill's egress verdict, which the audit does not compute, so the count may
    run high.

    What they prevent: an owner who sees a skill in recall and never in the client's skill list. They only report.
    Check the budget between chunks, skills, and file reads. The audit sniffs file prefixes and leaves full reads
    and digest calculation to the extension.
    """
    limits = claude_skill_limits.load()
    invalid = {path: name for path, name in live if not vault_skills.name_fits_format(name)}
    found = {
        LARGE_FOLDER: [], WITHHELD: [], CLIENT_LIMIT: [],
        INVALID_NAME: [_invalid_name(path, name) for path, name in invalid.items()],
    }
    shared = {name for name, count in Counter(name for _path, name in live).items() if count > 1}
    unlisted = set(invalid) | {path for path, name in live if name in shared}
    candidates = [(path, name) for path, name in live if path not in unlisted]
    downloadable = egress.release_download_filter(root)
    for start in range(0, len(candidates), skill_files.SKILLS_PER_PAGE):
        request_budget.checkpoint()
        chunk = candidates[start:start + skill_files.SKILLS_PER_PAGE]
        released = skill_files.release_folders(
            root, skill_files.walk_folders(root, [path for path, _name in chunk]), downloadable=downloadable,
        )
        inspectable: dict[str, tuple[skill_files.FolderFile, ...]] = {}
        for path, name in chunk:
            # A chunk of large skills sniffs many files, so the deadline is checked per skill as well.
            request_budget.checkpoint()
            listed = released[path]
            if listed is None:
                unlisted.add(path)
                # A skill the extension's own limits already keep unlisted has no client limits to break.
                found[LARGE_FOLDER].append(AuditFinding(
                    category=CATEGORY, severity="warn", path=path,
                    detail=(
                        f"The skill's folder passes the skills extension's limits of {skill_files.SERVED_MAX_FILES} "
                        f"files, SKILL.md included, and {skill_files.SERVED_MAX_BYTES // (1024 * 1024)} MiB, so a "
                        "client that lists skills over MCP does not show it. Recall and read_page still offer it."
                    ),
                    proposed_fix="Move the files the skill does not need out of its folder.",
                    meta={"class": LARGE_FOLDER},
                ))
                continue
            try:
                frontmatter = skill_serving.check_page(root, path)
            except reserved_paths.ReservedPathLeafError:
                # The read found a changed path. The next audit checks the new version.
                unlisted.add(path)
                behind.add(path)
                continue
            if isinstance(frontmatter, skill_serving.Withheld):
                unlisted.add(path)
                found[WITHHELD].append(_withheld(path, frontmatter))
                continue
            recognised = vault_skills.recognise(path, frontmatter)
            authored_name = frontmatter.get("name")
            if recognised is None or recognised.name != name:
                # The current page no longer matches the catalogue row.
                unlisted.add(path)
                behind.add(path)
            elif isinstance(authored_name, str) and not vault_skills.name_fits_format(authored_name):
                unlisted.add(path)
                found[INVALID_NAME].append(_invalid_name(path, authored_name))
            else:
                inspectable[path] = listed.files
        # Check canonical file prefixes across the chunk in one pass and retain only their text flags.
        refs = (file.ref for files in inspectable.values() for file in files)
        stored_text = {
            ref: None if prefix is None else skill_files.is_text_prefix(prefix)
            for ref, prefix in reserved_paths.iter_stored_generic_prefixes(
                root, refs, max_bytes=skill_files.SNIFF_BYTES,
            )
        }
        for path, files in inspectable.items():
            request_budget.checkpoint()
            try:
                withheld = _client_findings(root, path, files, stored_text, limits, found[CLIENT_LIMIT])
            except reserved_paths.ReservedPathLeafError:
                unlisted.add(path)
                behind.add(path)
                continue
            if withheld is not None:
                unlisted.add(path)
                found[WITHHELD].append(_withheld(path, withheld))
    listable = [path for path, _name in live if path not in unlisted]
    if len(listable) > limits.skills_per_server:
        # First of its kind, so the cap on findings per kind never drops the one warning among the information.
        found[CLIENT_LIMIT].insert(0, AuditFinding(
            category=CATEGORY, severity="warn", path=listable[limits.skills_per_server],
            detail=(
                f"Inspection estimates that {len(listable)} skills can appear in the client's list. "
                f"A Claude client lists up to {limits.skills_per_server} skills per server. Recall and read_page still offer them."
            ),
            proposed_fix="Switch skills off by their status, or serve some of them from another server.",
            meta={"class": CLIENT_LIMIT, "limit": "skills_per_server"},
        ))
    return found


#: What the owner reads for each reason `skill_serving.serve` withholds a skill: the closed set it returns. No text
#: quotes the front matter, so a finding never repeats a credential it found there.
_WITHHELD_TEXT = {
    skill_serving.NO_JSON: (
        "The skill's front matter holds a value the skills extension cannot write exactly",
        "Quote the value as text, or remove it.",
    ),
    skill_serving.KEY_COLLISION: (
        "Two front-matter keys would become one field in the skills extension",
        "Give the keys distinct text names.",
    ),
    skill_serving.CREDENTIAL: (
        "The skill's front matter holds what reads as a credential, so the skills extension does not send it",
        "Remove the credential from the front matter.",
    ),
    skill_serving.LONG_KEY: (
        f"A key in the skill's front matter, written with its quotes, is longer than the {skill_serving.KEY_MAX_CHARS:,} "
        "characters YAML allows a key",
        "Shorten the key.",
    ),
    skill_serving.UNREADABLE: (
        "The server cannot read one of the skill's files",
        "Check the file's read permissions, rename it if the server rejects its name, or move it out of the skill's folder.",
    ),
    skill_serving.FRONTMATTER_LIMIT: (
        "The skill's front matter exceeds the size, nesting, or merge limit; the size limit counts each value as it is "
        "served, escapes included, and each alias at the full size of what it repeats",
        "Shorten the front matter and simplify its aliases and nested values.",
    ),
}


def _withheld(path: str, withheld: skill_serving.Withheld) -> AuditFinding:
    """The one finding for a live skill that the skills extension withholds, naming why and what to change."""
    detail, fix = _WITHHELD_TEXT[withheld.reason]
    return AuditFinding(
        category=CATEGORY, severity="warn", path=path,
        detail=(
            f"{detail}, so a client that lists skills over MCP does not show it. Recall and read_page still offer it."
        ),
        proposed_fix=fix,
        paths=[withheld.path] if withheld.path else None,
        meta={"class": WITHHELD, "reason": withheld.reason},
    )


def _client_findings(
    root: Path, path: str, files: tuple[skill_files.FolderFile, ...],
    stored_text: dict[str, bool | None], limits: claude_skill_limits.ClientLimits, out: list[AuditFinding],
) -> skill_serving.Withheld | None:
    """One finding per Claude client limit a served skill breaks.

    These limits hold only on a connector the client scans, such as a Directory connector on claude.ai; a server
    added with `claude mcp add` is not scanned and loads the skill. So each finding is information, not a warning.

    Open each manifest file and sniff its prefix to check readability and text. The audit excludes unscanned
    types and estimates which names identify dependency lock files. It counts `SKILL.md` as scanned text.
    """
    over: list[str] = []
    refused: list[str] = []
    scanned = 0
    md_bytes = _skill_page_bytes(root, path)
    if md_bytes is not None:
        # `SKILL.md` sits at the skill folder's root, so no folder the client refuses text in can hold it.
        scanned += md_bytes
        if md_bytes > limits.text_file_bytes:
            over.append(vault_skills.SKILL_FILE)
    for file in files:
        request_budget.checkpoint()
        if file.ref in stored_text and stored_text[file.ref] is None:
            # The store serves no body for the file. A file deleted during the audit reads this way, and a fresh walk
            # no longer lists it, so the skill waits for the next audit. A file the walk still lists reads the same on
            # every repeat, so the skill is withheld, as the extension withholds it.
            if file.ref not in {listed.ref for listed in skill_files.walk_folders(root, [path])[path].files}:
                raise reserved_paths.ReservedPathLeafError("MISSING")
            return skill_serving.Withheld(skill_serving.UNREADABLE, file.path)
        try:
            is_text = stored_text[file.ref] if file.ref in stored_text else skill_files.sniff_text(root, file)
        except reserved_paths.ReservedPathLeafError as error:
            if error.code not in reserved_paths.CHANGE_CODES:
                return skill_serving.Withheld(skill_serving.UNREADABLE, file.path)
            raise
        name = file.path.rpartition("/")[2]
        if (f".{name.rpartition('.')[2].casefold()}" in limits.unscanned_suffixes
                or name.casefold() in limits.dependency_lock_files):
            continue
        if _blocked_text(file.path, limits) or not is_text:
            refused.append(file.path)
            continue
        scanned += file.size
        if file.size > limits.text_file_bytes:
            over.append(file.path)
    if over:
        out.append(AuditFinding(
            category=CATEGORY, severity="info", path=path,
            detail=(
                f"{len(over)} of the skill's files {'has' if len(over) == 1 else 'have'} more than "
                f"{_size_text(limits.text_file_bytes)} of text, a limit a scanned connector sets per text file, so "
                f"{_SCANNED_ONLY}"
            ),
            proposed_fix="Split the file, or move it out of the skill's folder.",
            paths=over[:_SHOWN], meta={"class": CLIENT_LIMIT, "limit": "text_file"},
        ))
    if scanned > limits.skill_bytes:
        out.append(AuditFinding(
            category=CATEGORY, severity="info", path=path,
            detail=(
                f"The skill's scanned files total more than {_size_text(limits.skill_bytes)}, a limit a scanned "
                f"connector sets per skill, so {_SCANNED_ONLY}"
            ),
            proposed_fix="Move the files the skill does not need out of its folder.",
            meta={"class": CLIENT_LIMIT, "limit": "skill_bytes"},
        ))
    if refused:
        out.append(AuditFinding(
            category=CATEGORY, severity="info", path=path,
            detail=(
                f"The skill holds {len(refused)} {'file' if len(refused) == 1 else 'files'} a scanned connector "
                f"refuses — an archive or another binary, or text in a folder such as `dist/` — so {_SCANNED_ONLY}"
            ),
            proposed_fix="Move the files the skill does not need out of its folder, or serve them another way.",
            paths=refused[:_SHOWN], meta={"class": CLIENT_LIMIT, "limit": "unsupported_file"},
        ))
    return None


#: The end of each scanned-connector finding: the limit holds only where the client scans the skill.
_SCANNED_ONLY = (
    "a scanned connector, such as a Directory connector on claude.ai, refuses the skill, while a server added with "
    "`claude mcp add` loads it. Recall and read_page still offer it."
)


def _size_text(byte_count: int) -> str:
    """A byte count for a finding's text: whole KB when it reaches one, else bytes."""
    return f"{byte_count // 1000} KB" if byte_count >= 1000 else f"{byte_count} bytes"


def _blocked_text(path: str, limits: claude_skill_limits.ClientLimits) -> bool:
    """A file under a folder such as `dist/`, where a scanned connector loads no text; `path` is relative to the
    skill's folder, as the client sees it, so a skill that itself sits under such a folder is not caught."""
    return any(part.casefold() in limits.blocked_text_folders for part in path.split("/")[:-1])


def _skill_page_bytes(root: Path, path: str) -> int | None:
    """The size in bytes of the canonical skill page, else the body's length in the corpus cache, else None (the
    byte checks then cover only the folder's files). The served page is a little larger: the extension appends the
    skill-block trailer, which this does not count."""
    try:
        return find_corpus.page_stat(root / path, root).st_size
    except OSError:
        page = find_corpus.CACHE.get(root / path, root)
        return None if page is None else len(page.body.encode("utf-8"))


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

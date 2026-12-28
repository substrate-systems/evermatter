"""Authorization-safe closure for explicit compiled-note source claims."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import Any

from . import find as find_module
from . import memory_refs, note_types, reserved_paths, source_corrections, vault
from .kbdir import managed_relative

PUBLIC_UNRESOLVED_LIMIT = 8
PUBLIC_SOURCE_VALUE_BYTES = 256
UNRESOLVED_CODE = "UNRESOLVED_SOURCE_CITATION"
UNRESOLVED_MESSAGE = "one or more explicit sources do not resolve to captured material"
UNRESOLVED_REMEDIATION = (
    "Capture the original material as a governed Source or Evidence first, then retry the unchanged "
    "write. Cite a page saved a moment ago by the path its save reply names (`cite_as` after "
    "save_source), not by its title: a title can fail until search catches up. Otherwise remove the "
    "unsupported citation."
)

#: A URL names no page. Any other text before a colon may start a title ("Evidence: plan.txt"), so it is looked up.
_EXTERNAL_LOCATOR = re.compile(r"^[a-z][a-z0-9+.-]*://", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class ResolvedSource:
    supplied_value: str
    path: str
    source: str
    guard: vault.PathGuard
    supports_backref: bool
    resolution_guards: tuple[vault.PathGuard, ...] = ()


@dataclass(frozen=True, slots=True)
class SourceClosureInspection:
    asserted_values: tuple[str, ...]
    resolved: tuple[ResolvedSource, ...]
    unresolved_values: tuple[str, ...]

    @property
    def closed(self) -> bool:
        return not self.unresolved_values

    @property
    def resolved_paths(self) -> tuple[str, ...]:
        return tuple(item.path for item in self.resolved)

    def public_details(self) -> dict[str, Any]:
        retained = self.unresolved_values[:PUBLIC_UNRESOLVED_LIMIT]
        return {
            "unresolved_sources": [_bounded_value(value) for value in retained],
            "unresolved_source_count": len(self.unresolved_values),
            "unresolved_sources_truncated": len(retained) < len(self.unresolved_values),
        }


@dataclass(frozen=True, slots=True)
class SourceClosurePlan:
    required: bool
    inspection: SourceClosureInspection
    prior_inspection: SourceClosureInspection
    backref_writes: tuple[vault.PlannedWrite, ...]
    fingerprint: str
    required_guards: tuple[vault.PathGuard, ...] = ()
    #: Cited Sources whose back-reference was skipped because the writer may not write them.
    skipped_backrefs: tuple[str, ...] = ()


# Not frozen: contextlib assigns __traceback__ when an exception leaves a generator context manager.
@dataclass(eq=False, slots=True)
class SourceClosureViolation(Exception):
    code: str
    reason: str
    details: dict[str, Any]


def _fingerprint(
    inspection: SourceClosureInspection,
    writes: tuple[vault.PlannedWrite, ...],
) -> str:
    digest = sha256()
    for value in inspection.asserted_values:
        digest.update(b"value\0" + value.encode("utf-8", errors="replace") + b"\0")
    for item in inspection.resolved:
        digest.update(b"path\0" + item.path.encode("utf-8") + b"\0")
        digest.update(vault.content_hash(item.source).encode("ascii"))
        for guard in item.resolution_guards:
            digest.update(guard.target.encode("utf-8") + b"\0")
            digest.update((guard.expected_content_hash or guard.leaf_policy).encode("ascii"))
    for write in writes:
        digest.update(write.path.as_posix().encode("utf-8") + b"\0")
        digest.update(vault.content_hash(write.content).encode("ascii"))
    return digest.hexdigest()


def _bounded_value(value: str) -> str:
    raw = value.encode("utf-8", errors="replace")
    if len(raw) <= PUBLIC_SOURCE_VALUE_BYTES:
        return raw.decode("utf-8")
    suffix = "…"
    prefix = raw[: PUBLIC_SOURCE_VALUE_BYTES - len(suffix.encode("utf-8"))]
    return prefix.decode("utf-8", errors="ignore") + suffix


def _source_values(markdown: str, type_basis: note_types.Basis) -> tuple[str, ...]:
    frontmatter, _body, _frontmatter_text = vault.parse_frontmatter(markdown)
    return claims_in(frontmatter, type_basis)


def claims_in(frontmatter: Mapping[str, Any], type_basis: note_types.Basis) -> tuple[str, ...]:
    """Normalized explicit source values from the frontmatter of a parsed compiled page."""
    if not type_basis.selects(frontmatter.get("type"), note_types.compiled):
        return ()
    raw = frontmatter.get("sources")
    if raw is None or raw == "":
        return ()
    values = raw if isinstance(raw, list | tuple) else [raw]
    return tuple(_target(str(value)) for value in values if _target(str(value)))


def _target(value: str) -> str:
    # Sensitivity lineage reads a claim by the same rule (`claim_keys`), so a cited unit names its page in both.
    return vault.split_wikilink_target(value)[0]


def source_claims(markdown: str, type_basis: note_types.Basis) -> tuple[str, ...]:
    """Return normalized explicit source values from a compiled page."""
    return _source_values(markdown, type_basis)


def _default_authorizer(root: Path) -> Callable[[str], bool]:
    from . import record_governance

    return record_governance.full_release_filter(root)


def _eligible_path(path: str) -> bool:
    relative = managed_relative(path)
    return relative.startswith("Sources/") or relative.startswith("Evidence/")


def locate(
    root: Path,
    supplied: str,
    *,
    resolver: vault.WikilinkResolver | None,
    visible: Callable[[str], bool] | None = None,
) -> str | None:
    """The vault-relative Markdown path a reference names, or None when it names none.

    Apply `visible` while selecting a candidate, so a withheld match cannot add ambiguity.
    A caller that has already admitted every candidate can omit the filter.
    With no resolver, only a canonical reference can name a page.
    """
    target = _target(supplied)
    if not target:
        return None
    try:
        if memory_refs.has_ref_prefix(target):
            relative = memory_refs.identifier_resolver_read_only(root, (target,), keep=visible)(target)
            if visible is not None and not visible(relative):
                return None
        else:
            if resolver is None or _EXTERNAL_LOCATOR.match(target):
                return None
            canonical = ""
            try:
                if "/" in target:
                    # The exact Source may be newer than the title index. Check that path first.
                    canonical, _warning = vault.normalize_wikilink(
                        target, root, strict=True, visible=visible,
                        targeted_namespace_contains=lambda key: (
                            (visible is None or visible(key + ".md"))
                            and vault.names_markdown_file(root, key)
                        ),
                    )
            except vault.UnresolvedWikilinkError:
                pass
            if not canonical:
                canonical, warning = vault.normalize_wikilink(
                    target, root, resolver=resolver, strict=True, visible=visible,
                )
                if warning:
                    return None
            relative = canonical.split("#", 1)[0] + ".md"
    except (
        memory_refs.ReferenceError,
        vault.UnresolvedWikilinkError,
        vault.AmbiguousWikilinkError,
        OSError,
        UnicodeError,
        ValueError,
    ):
        return None
    return relative.replace("\\", "/").lstrip("/")


def names_several(root: Path, supplied: object, *, visible: Callable[[str], bool] | None = None) -> bool:
    """Whether `supplied` is an id that several pages which the caller may see hold, so that `locate` can name none."""
    target = _target(supplied) if isinstance(supplied, str) else ""
    if not target or not memory_refs.has_ref_prefix(target):
        return False
    try:
        memory_refs.identifier_resolver_read_only(root, (target,), keep=visible)(target)
    except memory_refs.ReferenceError as error:
        return error.code == "AMBIGUOUS_REFERENCE"
    return False


def resolve_reference(
    root: Path,
    supplied: str,
    *,
    resolver: vault.WikilinkResolver,
    visible: Callable[[str], bool] | None = None,
) -> str | None:
    """The path a visible source claim names, or None when it names no captured location.

    `_resolve_one` checks the current correction and the Source type after locating the claim.
    """
    relative = locate(root, supplied, resolver=resolver, visible=visible)
    return relative if relative is not None and _eligible_path(relative) else None


def governed_page(
    root: Path,
    supplied: str,
    *,
    resolver: vault.WikilinkResolver,
    visible: Callable[[str], bool] | None = None,
) -> str | None:
    """The page that a citation of `supplied` has to name instead, without `.md`; None when it names no other page.

    A capture kept as Markdown is two files: the original, which its save reply and a search name, and the page beside
    it, which holds the identity, the classes and the back-references. A citation is stored on that page. The title of
    such a page may end in `.md`, which a link drops as a file ending, so it is also looked up as written.
    """
    from . import originals

    relative = resolve_reference(root, supplied, resolver=resolver, visible=visible)
    if relative is None:
        target = _target(supplied)
        if not target.endswith(".md"):
            return None
        key = vault.title_key(target)
        titled = vault.wikilink_candidates(
            resolver.candidates_by_key, resolver.titles.get(key, ()), title_key=key, visible=visible,
        )
        if len(titled) != 1 or not _eligible_path(titled[0].path):
            return None
        return titled[0].path.removesuffix(".md")
    try:
        bound = originals.bound_companion(root, relative)
    except (OSError, UnicodeError, vault.FrontmatterError, reserved_paths.ReservedPathLeafError):
        return None
    if bound is None or (visible is not None and not visible(bound[0])):
        return None
    return bound[0].removesuffix(".md")


def governed_citations(root: Path, value: Any) -> Any:
    """A `sources` value as an edit sends it, with each entry that names an original changed to its governed page."""
    if not isinstance(value, str | list):
        return value
    resolver = find_module.writer_resolver_snapshot(root)
    visible = vault.writer_link_visibility(root)

    def cited(entry: Any) -> Any:
        page = governed_page(root, entry, resolver=resolver, visible=visible) if isinstance(entry, str) else None
        return entry if page is None else f"[[{vault.render_wikilink_target(page, root, resolver=resolver)}]]"

    return cited(value) if isinstance(value, str) else [cited(entry) for entry in value]


def _resolve_one(
    root: Path,
    supplied: str,
    *,
    resolver: vault.WikilinkResolver,
    authorize_path: Callable[[str], bool],
    type_basis: note_types.Basis,
) -> ResolvedSource | None:
    relative = resolve_reference(root, supplied, resolver=resolver, visible=authorize_path)
    if relative is None:
        return None
    try:
        current = source_corrections.resolve_current(root, relative, authorize_path=authorize_path)
        relative, source, guard = current.selected_path, current.source, current.guard
    except (OSError, UnicodeError, vault.PathGuardError, source_corrections.SourceCorrectionUnavailable):
        return None
    frontmatter, _body, frontmatter_text = vault.parse_frontmatter(source)
    if frontmatter_text is None or not type_basis.selects(frontmatter.get("type"), note_types.raw):
        return None
    reference = memory_refs.ref_from_markdown(source)
    if reference is not None:
        from . import source_custody

        source_custody.require_publishable(root, reference)
    return ResolvedSource(
        supplied,
        relative,
        source,
        guard,
        "ingested_into" in frontmatter,
        tuple(retained for retained in current.guards if retained is not guard),
    )


def custody_references(plan: SourceClosurePlan) -> tuple[str, ...]:
    """Include resolved historical and skipped back-references, not only writable Sources."""
    return tuple(dict.fromkeys(reference for item in (*plan.inspection.resolved, *plan.prior_inspection.resolved)
                               if (reference := memory_refs.ref_from_markdown(item.source)) is not None))


def inspect_source_closure(
    vault_root: Path,
    markdown: str,
    *,
    authorize_path: Callable[[str], bool] | None = None,
    resolver: vault.WikilinkResolver | None = None,
) -> SourceClosureInspection:
    """Resolve final explicit source claims without exposing failed candidates."""
    root = Path(vault_root)
    type_basis = note_types.Basis(root)
    values = _source_values(markdown, type_basis)
    if not values:
        return SourceClosureInspection((), (), ())
    authorize = authorize_path or _default_authorizer(root)
    resolver = resolver or find_module.writer_resolver_snapshot(root)
    resolved: list[ResolvedSource] = []
    unresolved: list[str] = []
    for supplied in values:
        item = _resolve_one(
            root,
            supplied,
            resolver=resolver,
            authorize_path=authorize,
            type_basis=type_basis,
        )
        if item is None:
            unresolved.append(supplied)
        else:
            resolved.append(item)
    return SourceClosureInspection(values, tuple(resolved), tuple(unresolved))


def _remove_backref(source: str, wikilink: str) -> str:
    escaped = re.escape(wikilink)
    updated = re.sub(
        rf'(?m)^\s*-\s*["\']?{escaped}["\']?\s*\n?',
        "",
        source,
    )
    inline = re.search(r"(?m)^(ingested_into:\s*)\[([^\n]*)\]\s*$", updated)
    if inline is None:
        return updated
    entries = [item.strip() for item in inline.group(2).split(",") if item.strip()]
    retained = [item for item in entries if item.strip("\"'") != wikilink]
    replacement = inline.group(1) + "[" + ", ".join(retained) + "]"
    return updated[: inline.start()] + replacement + updated[inline.end() :]


def _backref_writes(
    root: Path,
    *,
    inspection: SourceClosureInspection,
    prior: SourceClosureInspection,
    destination: str,
) -> tuple[tuple[vault.PlannedWrite, ...], tuple[ResolvedSource, ...]]:
    """The guarded back-reference writes, and the Sources a restricted writer may not write.

    A skipped Source stays unchanged and is neither written nor refused; the plan still guards
    its version through `required_guards`.
    """
    if not inspection.closed:
        return (), ()
    from .governance import connector_boundary

    admitted = connector_boundary.effect_admission(root)
    target = destination.removesuffix(".md")
    rendered = vault.render_wikilink_target(target, root)
    wikilink = f"[[{rendered}]]"
    final_by_path = {item.path: item for item in inspection.resolved}
    prior_by_path = {item.path: item for item in prior.resolved}
    writes: list[vault.PlannedWrite] = []
    skipped: list[ResolvedSource] = []
    for path in sorted(set(final_by_path) | set(prior_by_path)):
        item = final_by_path.get(path) or prior_by_path[path]
        if not admitted(path):
            skipped.append(item)
            continue
        updated = item.source
        if path in final_by_path and item.supports_backref:
            updated = vault.append_frontmatter_list_item(updated, "ingested_into", wikilink)
        elif path not in final_by_path and item.supports_backref:
            updated = _remove_backref(updated, wikilink)
        # A no-op guarded write is intentional for captured material without a
        # supported back-reference field: it rechecks the source version in the
        # same atomic batch as the derived page.
        writes.append(vault.PlannedWrite(root / path, updated, guard=item.guard))
    return tuple(writes), tuple(skipped)


def prepare_source_closure(
    vault_root: Path,
    final_markdown: str,
    *,
    destination: str,
    prior_markdown: str | None = None,
    required: bool = True,
    authorize_path: Callable[[str], bool] | None = None,
    resolver: vault.WikilinkResolver | None = None,
) -> SourceClosurePlan:
    """Prepare deterministic guarded back-references before writer authority."""
    root = Path(vault_root)
    if not required:
        empty = SourceClosureInspection((), (), ())
        return SourceClosurePlan(False, empty, empty, (), _fingerprint(empty, ()))
    inspection = inspect_source_closure(
        root,
        final_markdown,
        authorize_path=authorize_path,
        resolver=resolver,
    )
    prior = (
        inspect_source_closure(
            root, prior_markdown, authorize_path=authorize_path, resolver=resolver
        )
        if prior_markdown is not None
        else SourceClosureInspection((), (), ())
    )
    writes, skipped = _backref_writes(
        root,
        inspection=inspection,
        prior=prior,
        destination=destination,
    )
    return SourceClosurePlan(
        True,
        inspection,
        prior,
        writes,
        _fingerprint(inspection, writes),
        (
            *(
                guard for item in (*inspection.resolved, *prior.resolved)
                for guard in item.resolution_guards
                if guard.target not in {write.path.relative_to(root).as_posix() for write in writes}
            ),
            *(item.guard for item in skipped),
        ),
        tuple(item.path for item in skipped),
    )


def enforce_source_closure(
    vault_root: Path,
    final_markdown: str,
    *,
    destination: str,
    prepared: SourceClosurePlan,
    prior_markdown: str | None = None,
    authorize_path: Callable[[str], bool] | None = None,
) -> None:
    """Re-resolve under writer authority and reject unresolved or stale plans."""
    if not prepared.required:
        return
    current = prepare_source_closure(
        vault_root,
        final_markdown,
        destination=destination,
        prior_markdown=prior_markdown,
        required=True,
        authorize_path=authorize_path,
    )
    if not current.inspection.closed:
        raise SourceClosureViolation(
            UNRESOLVED_CODE,
            UNRESOLVED_MESSAGE,
            current.inspection.public_details(),
        )
    if current.fingerprint != prepared.fingerprint:
        raise SourceClosureViolation(
            "STALE_SEMANTIC_WRITE",
            "a cited source changed after source closure; retry the operation",
            {},
        )


def skipped_warnings(plan: SourceClosurePlan) -> list[str]:
    """One warning when the plan skipped a cited Source's back-reference, with no path in it: the caller sent the
    paths, and a restricted caller would read the marker in place of most of them."""
    if not plan.skipped_backrefs:
        return []
    count = len(plan.skipped_backrefs)
    return [f"ingested_into back-ref skipped for {count} cited source{'s' if count != 1 else ''} outside your write scope"]


def merge_backref_writes(
    existing: tuple[vault.PlannedWrite, ...] | list[vault.PlannedWrite],
    source_writes: tuple[vault.PlannedWrite, ...],
) -> tuple[vault.PlannedWrite, ...]:
    """Join source writes to an auxiliary batch without ambiguous duplicates."""
    merged = list(existing)
    by_path = {write.path: write for write in merged}
    for write in source_writes:
        prior = by_path.get(write.path)
        if prior is not None:
            if prior.content != write.content:
                raise SourceClosureViolation(
                    "STALE_SEMANTIC_WRITE",
                    "a cited source also has a conflicting planned update",
                    {},
                )
            continue
        by_path[write.path] = write
        merged.append(write)
    return tuple(merged)


__all__ = [
    "PUBLIC_UNRESOLVED_LIMIT",
    "ResolvedSource",
    "SourceClosureInspection",
    "SourceClosurePlan",
    "SourceClosureViolation",
    "UNRESOLVED_CODE",
    "UNRESOLVED_MESSAGE",
    "UNRESOLVED_REMEDIATION",
    "claims_in",
    "enforce_source_closure",
    "inspect_source_closure",
    "locate",
    "merge_backref_writes",
    "prepare_source_closure",
    "resolve_reference",
    "skipped_warnings",
    "source_claims",
]

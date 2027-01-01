"""The `link` MCP tool: create a registered typed entity under Entities/.

Name is **Title Case**, not slugified — entities are named after the thing
they are (e.g., `Ada Lovelace.md`, `Agentic RAG.md`, `pgvector.md`).

v1 is create-only. If the entity file already exists, this raises
`ENTITY_EXISTS` — use `replace` to supersede an existing entity.

Sub-folder index maintenance (e.g. categorizing concepts by domain in
`Entities/Concepts/index.md`) is deferred — handled by audit follow-up.
"""

from __future__ import annotations

import datetime as dt
import functools
import logging
import re
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from . import (
    access,
    bounded_yaml,
    capabilities,
    entity_candidates,
    indexes,
    life_dates,
    markdown_relations,
    memory_refs,
    note_types,
    origin_bindings,
    page_fields,
    promotions,
    provenance,
    relation_barrier,
    relation_endpoints,
    relation_registry,
    semantic_contract,
    semantic_writes,
    tag_variants,
    temporal,
    vocabulary_resolution,
)
from .entity_types import (
    ENTITIES_FOLDER,
    ENTITY_WRITER_OPTIONAL_FRONTMATTER,
    MAX_FACET_TEXT_CHARS,
    MAX_FACET_VALUES,
    RESERVED_ENTITY_FRONTMATTER,
    EntityTypeDefinition,
    EntityTypeRegistry,
    load_entity_types,
)
from .kbdir import managed_join, managed_relative
from .vault import (
    InvalidSlugError,
    PlannedWrite,
    WikilinkResolver,
    canonical_vault_rel,
    escape_wikilinks_for_log,
    filename_adjusted_warning,
    kb_root,
    name_twins,
    normalize_body_wikilinks,
    normalize_wikilink,
    parse_frontmatter,
    plan_log_writes,
    read_guarded_text,
    relative_posix,
    render_wikilink_target,
    resolve_filename_slug,
    sibling_name_variants,
    split_wikilink_target,
    writer_link_visibility,
    yaml_flow_list,
    yaml_json,
    yaml_scalar,
)

log = logging.getLogger(__name__)


@dataclass
class LinkResult:
    path: str  # vault-relative
    ref: str
    warnings: list[str]
    creation: dict | None = None
    # The filename slug actually written, after truncation/normalisation.
    # See NoteResult.slug — callers must link by this, not by re-slugging.
    # Declared last so the positional LinkResult(...) construction stays valid.
    slug: str = ""
    # The explicit shared-name decision this creation committed under, if any.
    identity_decision: dict | None = None
    # How the requested entity type resolved and where it projects.
    vocabulary_resolution: dict[str, str] | None = None
    # The edges the barrier refused that the entity was saved without (`relation_barrier.LeftOutEdge`).
    relations_left_out: tuple[relation_barrier.LeftOutEdge, ...] = ()
    # The entity's display name, which the left-out edges' next action names the page by.
    name: str = ""
    # Whether this is a preview, which saved nothing.
    preview: bool = False
    # Whether the page keeps an `affiliation` as frontmatter text, which names no page and adds no edge.
    affiliation_as_text: bool = False
    # Whether the page also keeps a typed relation, which may already link what the affiliation names.
    relations_saved: bool = False

    def as_dict(self) -> dict:
        value: dict[str, object] = {
            "path": self.path,
            "ref": self.ref,
            "warnings": self.warnings,
        }
        if self.slug:
            value["slug"] = self.slug
        if self.creation is not None:
            value["creation"] = self.creation
        if self.identity_decision is not None:
            value["identity_decision"] = self.identity_decision
        if self.vocabulary_resolution is not None:
            value["vocabulary_resolution"] = self.vocabulary_resolution
        page = self.name or self.path
        outcomes: list[str] = []
        next_actions: list[str] = []
        if self.relations_left_out:
            value["relations_left_out"] = [edge.as_dict() for edge in self.relations_left_out]
            outcomes.append(
                relation_barrier.left_out_outcome(value["relations_left_out"], preview=self.preview)
            )
            next_actions.append(relation_barrier.left_out_next_action(page, self.relations_left_out))
        if self.affiliation_as_text:
            value["affiliation_as_text"] = True
            outcomes.append(
                relation_barrier.affiliation_text_outcome(preview=self.preview, relations=self.relations_saved)
            )
            next_actions.append(relation_barrier.affiliation_text_next_action(page, relations=self.relations_saved))
        if outcomes:
            value["outcome"] = ". ".join(outcomes)
            value["next_action"] = " ".join(next_actions)
        return value


@dataclass
class LinkError(Exception):
    code: str
    missing: list[str]
    reason: str
    candidates: list[dict[str, str]] | None = None
    # Present when the refusal can be overridden by an explicit `distinct`
    # decision bound to exactly these candidates.
    candidate_fingerprint: str | None = None

    def as_dict(self) -> dict:
        value: dict[str, object] = {
            "code": self.code,
            "missing": self.missing,
            "reason": self.reason,
        }
        if self.candidates:
            value["candidates"] = self.candidates
        if self.candidate_fingerprint is not None:
            value["candidate_fingerprint"] = self.candidate_fingerprint
        return value


IDENTITY_DECISION_OUTCOMES = ("distinct",)
_FINGERPRINT_RE = re.compile(r"^[0-9a-f]{64}$")


@dataclass(frozen=True)
class IdentityPreparation:
    """A shared-name decision point. Nothing was written.

    The requested name already denotes active entities of other types. The
    active agent decides from its own context whether the new identity is
    distinct (and re-submits with an `identity_decision` bound to the
    fingerprint), reuses a candidate, or abstains.
    """

    evidence: dict[str, object]

    def as_dict(self) -> dict[str, object]:
        return {
            "mutated": False,
            "identity_preparation": self.evidence,
            "identity_decision": "required",
        }


def _identity_decision(value: object) -> dict[str, str] | None:
    if value is None:
        return None
    if (
        not isinstance(value, dict)
        or set(value) != {"outcome", "candidate_fingerprint"}
        or value.get("outcome") not in IDENTITY_DECISION_OUTCOMES
        or not isinstance(value.get("candidate_fingerprint"), str)
        or not _FINGERPRINT_RE.fullmatch(value["candidate_fingerprint"])
    ):
        raise LinkError(
            "INVALID_IDENTITY_DECISION",
            ["identity_decision"],
            "identity_decision must be {outcome: 'distinct', candidate_fingerprint: "
            "<the 64-hex fingerprint a preparation or refusal returned>}",
        )
    return {"outcome": value["outcome"], "candidate_fingerprint": value["candidate_fingerprint"]}


def _facet_error(reason: str) -> LinkError:
    return LinkError("INVALID_ENTITY_FACET", ["facets"], reason)


def check_facets(registry: EntityTypeRegistry, entity_type: str, facets: Mapping[str, Any]) -> None:
    """Refuse values that the type's own declarations of these facets do not take."""
    _validated_facets(registry, entity_definition(registry, entity_type), dict(facets), date_fields={})


def _validated_facets(
    registry: EntityTypeRegistry,
    definition: EntityTypeDefinition,
    facets: object,
    *,
    date_fields: Mapping[str, str],
) -> list[tuple[str, str, list[str], bool]]:
    """Check `facets` against the type's declarations; wikilinks stay raw.

    Returns `(name, value_kind, values, multi)`. A life date uses the page field's
    format even if the vault already declared a facet with that name, unless that facet takes several values.
    """
    if facets is None:
        return []
    if not isinstance(facets, dict) or any(not isinstance(key, str) for key in facets):
        raise _facet_error("facets must be an object of declared facet names")
    declared = {facet.name: facet for facet in registry.facets_for(definition.id)}
    date_fields = {
        name: bound for name, bound in date_fields.items()
        if name not in declared or declared[name].cardinality == "single"
    }
    undeclared = sorted(set(facets) - set(declared) - set(date_fields))
    if undeclared:
        raise LinkError(
            "ENTITY_FACET_UNDECLARED",
            ["facets"],
            f"entity_type {definition.id!r} declares no facet {undeclared}; "
            f"accepted names: {sorted(set(declared) | set(date_fields))}. "
            "Declare the facet in the registry's `facets` first.",
        )
    out: list[tuple[str, str, list[str], bool]] = []
    for name, bound in date_fields.items():
        if name in facets:
            value = facets[name]
            try:
                date = life_dates.parse_field(value, name, bound)
            except life_dates.LifeDateError as error:
                raise LinkError(life_dates.INVALID_LIFE_DATE, [name], str(error)) from error
            out.append((name, page_fields.LIFE_DATE_ROLE, [value if isinstance(value, str) else date.period], False))
    for name, facet in declared.items():
        if name not in facets or name in date_fields:
            continue
        raw = facets[name]
        if facet.cardinality == "single":
            if not isinstance(raw, str):
                raise _facet_error(f"facet {name!r} takes one string value")
            values = [raw]
        else:
            if (
                not isinstance(raw, list)
                or not 0 < len(raw) <= MAX_FACET_VALUES
                or any(not isinstance(item, str) for item in raw)
            ):
                raise _facet_error(
                    f"facet {name!r} takes a list of 1-{MAX_FACET_VALUES} string values"
                )
            values = list(raw)
        cleaned: list[str] = []
        for item in values:
            value = item.strip()
            if not value or len(value) > MAX_FACET_TEXT_CHARS or "\n" in value or "\r" in value:
                raise _facet_error(
                    f"facet {name!r} values are single-line, 1-{MAX_FACET_TEXT_CHARS} characters"
                )
            if facet.value == "date":
                try:
                    parsed = dt.date.fromisoformat(value)
                except ValueError:
                    parsed = None
                if parsed is None or parsed.isoformat() != value:
                    raise _facet_error(f"facet {name!r} takes YYYY-MM-DD dates")
            elif facet.value == "wikilink":
                value = value.removeprefix("[[").removesuffix("]]").strip()
                if not value or "[" in value or "]" in value:
                    raise _facet_error(f"facet {name!r} takes wikilink targets")
            if value not in cleaned:
                cleaned.append(value)
        out.append((name, facet.value, cleaned, facet.cardinality == "multi"))
    return out


def _name_holder(vault_root: Path, rel: str, path: Path) -> str | None:
    """The name in the entity folder that already takes `path`'s name, or None.

    The store answers for a page that it serves: a saved entity takes its name before its file is written, and a
    file that no entity owns takes none.
    """
    from .vault_store import directory as store_directory
    from .vault_store import read as store_read

    if store_read.serves(vault_root, rel):
        names = store_directory.stored_children(vault_root, rel.rpartition("/")[0])
        return path.name if path.name in names else next(iter(name_twins(names, path.name)), None)
    if path.exists():
        return path.name
    return next(iter(sibling_name_variants(path.parent, path.name)), None)


def _entity_exists_reason(vault_root: Path, rel_entity: str) -> str:
    """The occupied-destination refusal, naming no path to a restricted writer.

    For a writer other than the owner the destination may be occupied by a
    page it may not see; the refusal is then the same whatever occupies it.
    """
    from .governance import egress

    if egress.caller_restricted(vault_root):
        return (
            "an entity page already exists at this name's path. Entities are "
            "create-only via `link`; use `replace` to supersede."
        )
    return (
        f"{_occupant_name(vault_root, rel_entity)} already exists. Entities are create-only via `link`; "
        "use `replace` to supersede."
    )


def _refuse_reserved(vault_root: Path, rel_entity: str, *, newest: bool) -> None:
    """Refuse an entity path that a live page's lineage still claims (`prior_claims`)."""
    from . import prior_claims

    try:
        prior_claims.require_unreserved(vault_root, rel_entity, newest=newest)
    except prior_claims.ReservedPathError as error:
        code = "ENTITY_EXISTS" if error.code == "FILE_EXISTS" else error.code
        # The caller sent the name; another name is the remedy, not a missing field.
        raise LinkError(code, [], error.reason) from None


def _occupant_name(vault_root: Path, rel_entity: str) -> str:
    """How the refusal names the page that holds the name: by title for an agent on the public tool shape.

    That shape names pages by title everywhere else, so a storage path would be the one place that
    leaks it. Another caller, and a page whose title cannot be read, keep the path.
    """
    if capabilities.shows_links_by_title():
        from . import page_names

        found = page_names.read_identity(vault_root, rel_entity)
        if found is not None:
            return repr(found.title)
    return repr(rel_entity)


# ---------------- validation ----------------


@dataclass
class _Err:
    code: str
    missing: list[str]
    reason: str


def _validate(*, name: str, summary: str) -> _Err | None:
    missing: list[str] = []
    reasons: list[str] = []
    if not name or not name.strip():
        missing.append("name")
        reasons.append("name is empty")
    if not summary or not summary.strip():
        missing.append("summary")
        reasons.append("summary is empty")
    if missing:
        return _Err(code="INVALID_LINK", missing=missing, reason="; ".join(reasons))
    return None


def _validate_field_values(
    registry: EntityTypeRegistry,
    definition: EntityTypeDefinition,
    optional_values: Mapping[str, str | list[str] | None],
) -> _Err | None:
    """Refuse a value that the type's `frontmatter_values` does not allow for a field it takes.

    Only a field the type declares in `optional_frontmatter` is read into the page, so only
    that field is checked.
    """
    for field_name in definition.optional_frontmatter:
        value = optional_values.get(field_name)
        allowed = registry.allowed_values(definition.id, field_name)
        if value is None or allowed is None:
            continue
        for item in value if isinstance(value, list) else [value]:
            if item not in allowed:
                return _Err(
                    code="INVALID_LINK",
                    missing=[field_name],
                    reason=f"{field_name} {item!r} not valid. Valid: {list(allowed)}",
                )
    return None


# ---------------- render ----------------


def _entity_value(value: str) -> str:
    """The value as given when a header reads the same text back, so that a date stays a date, else in quotes."""
    value = value.strip()
    try:
        read = bounded_yaml.safe_load(f"value: {value}")["value"]
        plain = read == value or (type(read) in (int, dt.date) and str(read) == value)
    except (yaml.YAMLError, KeyError, TypeError):
        plain = False
    return value if plain else yaml_json(value)


def _render_entity(
    *,
    entity_type: str,
    name: str,
    summary: str,
    why_in_kb: str | None,
    date_iso: str,
    tags: list[str],
    connections: list[str],
    prose_links: tuple[str, ...] = (),
    relations: tuple[tuple[str, str], ...] = (),
    affiliation: str | None,
    relationship: str | None,
    domain: str | None,
    language: str | None,
    repo: str | None,
    license: str | None,
    used_in: list[str] | None,
    decided: str | None,
    project: str | None,
    decision_status: str | None,
    exomem_id: str,
    definition: EntityTypeDefinition,
    facets: list[tuple[str, list[str], bool]] | None = None,
    aliases: list[str] | None = None,
    origin_metadata: str | None = None,
) -> str:
    lines = ["---"]
    lines.append("type: entity")
    lines.append(": ".join(memory_refs.identity_entry(exomem_id)))
    lines.append(f"title: {yaml_scalar(name)}")
    lines.append(f"entity_type: {entity_type}")
    lines.append("status: active")
    lines.append(f"created: {date_iso}")
    lines.append(f"updated: {date_iso}")
    if aliases:
        lines.append("aliases: " + yaml_flow_list(aliases))

    optional_values = _entity_writer_optional_values(
        affiliation=affiliation,
        relationship=relationship,
        domain=domain,
        language=language,
        repo=repo,
        license=license,
        used_in=used_in,
        decided=decided,
        project=project,
        decision_status=decision_status,
    )
    for field in definition.optional_frontmatter:
        value = optional_values.get(field)
        if not value:
            continue
        if isinstance(value, list):
            lines.append(f"{field}: " + yaml_flow_list(value))
        else:
            lines.append(f"{field}: {_entity_value(value)}")
    # Declared facets, already validated and normalized: (name, values, multi).
    for field, values, multi in facets or ():
        if multi:
            lines.append(f"{field}: " + yaml_flow_list(values))
        else:
            lines.append(f"{field}: {yaml_scalar(values[0])}")

    if tags:
        lines.append("tags: " + yaml_flow_list(tags))
    else:
        lines.append("tags: []")
    lines.append("---")
    lines.append("")
    if origin_metadata is not None:
        lines.extend([origin_metadata, ""])
    lines.append(f"# {name}")
    lines.append("")
    lines.append("## Summary")
    lines.append("")
    lines.append(summary.strip())
    if why_in_kb and why_in_kb.strip():
        lines.append("")
        lines.append("## Why in the KB")
        lines.append("")
        lines.append(why_in_kb.strip())
    if prose_links:
        # A prose link is a mention: it connects the page without a `## Relations` bullet.
        lines.append("")
        lines.append("## See also")
        lines.append("")
        for target in prose_links:
            lines.append(f"- [[{target}]]")
    if relations or connections:
        lines.append("")
        lines.append("## Relations")
        lines.append("")
        for kind, target in relations:
            lines.append(_relation_line(kind, target))
        for c in connections:
            lines.append(_relation_line(relation_registry.link_relation_key(), c))
    lines.append("")
    return "\n".join(lines)


def _entity_pages(vault_root: Path, targets: list[str]) -> set[str]:
    """The canonical vault-relative targets that name an entity page the writer can see, by its role.

    A target the writer cannot see, one that names no page yet, and one whose note type cannot say
    read alike: none is an entity page, so nothing about a withheld page leaks.
    """
    if not targets:
        return set()
    visible = writer_link_visibility(vault_root)
    basis = note_types.Basis(vault_root)
    found: set[str] = set()
    for target in targets:
        rel = split_wikilink_target(target)[0] + ".md"
        if visible is not None and not visible(rel):
            continue
        try:
            text, _guard = read_guarded_text(vault_root, vault_root / rel)
            frontmatter, _body, _marker = parse_frontmatter(text)
        except (OSError, ValueError):
            continue
        resolved = basis.resolve(semantic_contract.normalized_compiled_type(frontmatter.get("type")))
        if resolved.note_type is not None and resolved.note_type.role == relation_endpoints.ENTITY_ROLE:
            found.add(target)
    return found


def _entity_writer_optional_values(
    *,
    affiliation: str | None = None,
    relationship: str | None = None,
    domain: str | None = None,
    language: str | None = None,
    repo: str | None = None,
    license: str | None = None,
    used_in: list[str] | None = None,
    decided: str | None = None,
    project: str | None = None,
    decision_status: str | None = None,
) -> dict[str, str | list[str] | None]:
    """Map the entity writer's supported optional values from one field registry."""
    values: tuple[str | list[str] | None, ...] = (
        affiliation,
        relationship,
        domain,
        language,
        repo,
        license,
        used_in,
        decided,
        project,
        decision_status,
    )
    return dict(
        zip(
            ENTITY_WRITER_OPTIONAL_FRONTMATTER,
            values,
            strict=True,
        )
    )


# ---------------- helpers ----------------


def _normalize_connections(
    connections: list[str] | None,
    *,
    vault_root: Path,
    resolver: WikilinkResolver,
    bullet_kind: str | None = None,
) -> tuple[list[str], list[str]]:
    """Canonicalize each connection wikilink to full vault-rooted form.

    Returns (canonical_connections, warnings). Same fall-through behaviour
    as `note._normalize_sources`: unresolved targets pass through with a
    warning so forward refs aren't blocked. With `bullet_kind`, each target
    must render as exactly one `## Relations` line, so no value can add one.
    Canonical memory references must resolve to one currently visible page.
    """
    if not connections:
        return [], []
    from .governance import egress

    visible = writer_link_visibility(vault_root)
    out: list[str] = []
    seen: set[str] = set()
    warnings: list[str] = []
    for index, c in enumerate(connections):
        c = (c or "").strip()
        if not c:
            continue
        target, anchor = split_wikilink_target(c)
        if memory_refs.has_ref_prefix(target):
            try:
                c = egress.resolve_visible_identifier(vault_root, target) + anchor
            except memory_refs.ReferenceError as exc:
                raise LinkError(exc.code, ["connections"], exc.reason) from exc
        canonical, warning = normalize_wikilink(
            c, vault_root, resolver=resolver, strict=False, visible=visible
        )
        if bullet_kind is not None and not _is_one_relation_line(
            bullet_kind, render_wikilink_target(canonical, vault_root, resolver=resolver)
        ):
            raise LinkError(
                "INVALID_LINK",
                ["connections"],
                f"connections[{index}] must be one single-line wikilink target",
            )
        if warning:
            warnings.append(warning)
        if canonical not in seen:
            seen.add(canonical)
            out.append(canonical)
    return out, warnings


def _relation_line(kind: str, target: str) -> str:
    return f"- {kind} [[{target}]]"


def _scan_relation_line(
    kind: str, target: str
) -> tuple[markdown_relations.MarkdownRelationCandidate, ...]:
    """The relation candidates that one rendered bullet yields when a page is read back."""
    return markdown_relations.scan_markdown_relations(
        f"## Relations\n{_relation_line(kind, target)}\n"
    ).candidates


def _is_one_relation_line(kind: str, target: str) -> bool:
    """Whether one rendered bullet reads back as exactly one valid relation to a single target.

    A value that packs two links, or breaks the line, reads back as a malformed relation, so it
    is refused whether the entry ends as a typed bullet or as a prose link.
    """
    document = markdown_relations.parse_markdown_relations(
        f"## Relations\n{_relation_line(kind, target)}\n", relation_types={kind}
    )
    return document.is_valid and len(document.canonical_relations) == 1


def _normalize_relations(
    relations: list[dict] | None,
    *,
    vault_root: Path,
    resolver: WikilinkResolver,
) -> tuple[list[tuple[str, str]], list[str]]:
    """Validate typed `{kind, target}` edges and canonicalize each target as
    `_normalize_connections` does.

    Each pair must render as exactly one canonical `## Relations` bullet that
    parses back to the same kind, so no value can add or reshape a line. Whether
    the kind is registered and in scope stays the creation preflight's decision.
    Identical pairs collapse; different kinds for one target stay distinct.
    """
    if relations is None:
        return [], []
    if not isinstance(relations, list):
        raise LinkError("INVALID_LINK", ["relations"], "relations must be a list of {kind, target}")
    pairs: list[tuple[str, str]] = []
    warnings: list[str] = []
    for index, item in enumerate(relations):
        # The two fields are the item shape the tool schema fixes, not a vocabulary.
        if (
            not isinstance(item, dict)
            or set(item) != {"kind", "target"}
            or not all(isinstance(item[key], str) and item[key].strip() for key in item)
        ):
            raise LinkError(
                "INVALID_LINK",
                ["relations"],
                f"relations[{index}] must contain a non-empty string kind and target",
            )
        targets, target_warnings = _normalize_connections(
            [item["target"]], vault_root=vault_root, resolver=resolver
        )
        warnings.extend(warning for warning in target_warnings if warning not in warnings)
        pair = (
            item["kind"].strip(),
            render_wikilink_target(targets[0], vault_root, resolver=resolver),
        )
        parsed = _scan_relation_line(*pair)
        if len(parsed) != 1 or not parsed[0].grammar_valid or parsed[0].kind != pair[0]:
            raise LinkError(
                "INVALID_LINK",
                ["relations"],
                f"relations[{index}] must be a lower snake_case relation key and one "
                "single-line wikilink target",
            )
        if pair not in pairs:
            pairs.append(pair)
    return pairs, warnings


def _clean_tags(tags: list[str] | None) -> list[str]:
    if not tags:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for t in tags:
        norm = str(t).strip().lower().replace(" ", "-").replace("_", "-")
        if norm and norm not in seen:
            seen.add(norm)
            out.append(norm)
    return out



#: Capture-time aliases share the learned-name bounds: at most this many per
#: page, each at most `MAX_ALIAS_CHARS` code points.
MAX_ALIASES = 8
MAX_ALIAS_CHARS = 64


def _clean_aliases(name: str, aliases: list[str] | None) -> list[str]:
    """The owner's alternate names for a new entity, in the order given.

    Another spelling of the name, in any script: a Japanese user's name for a
    page titled in English is what lets a Japanese turn reach it. Each is
    stripped; a repeat, or the name itself, by identity key (NFKC, casefold,
    collapsed spaces) or by the activation index's `normalize` is dropped. An
    empty one, one spanning lines, one over `MAX_ALIAS_CHARS`, or more than
    `MAX_ALIASES` refuses the whole write.
    """
    if not aliases:
        return []
    from .working_set_index import normalize

    out: list[str] = []
    seen = {entity_candidates.identity_key(name), normalize(name)}
    for raw in aliases:
        alias = str(raw).strip()
        if not alias or "\n" in alias or "\r" in alias or len(alias) > MAX_ALIAS_CHARS:
            raise LinkError(
                "INVALID_LINK",
                ["aliases"],
                f"alias {raw!r} must be one line of 1-{MAX_ALIAS_CHARS} characters",
            )
        keys = {entity_candidates.identity_key(alias), normalize(alias)}
        if keys & seen:
            continue
        seen |= keys
        out.append(alias)
    if len(out) > MAX_ALIASES:
        raise LinkError(
            "INVALID_LINK", ["aliases"], f"at most {MAX_ALIASES} aliases per entity"
        )
    return out

def _activity_summary(
    *,
    rel_entity_no_ext: str,
    name: str,
    entity_type: str,
    fields: Collection[str],
    domain: str | None,
    project: str | None,
) -> str:
    path_part = managed_relative(rel_entity_no_ext)
    modifier_parts: list[str] = [entity_type]
    if "domain" in fields and domain:
        modifier_parts.append(domain)
    if "project" in fields and project:
        modifier_parts.append(project)
    modifier = ", ".join(modifier_parts)
    return (
        f"`{path_part}` ({modifier}, mobile via evermatter) — \"{name}\""
    )


def _log_entry_body(
    *,
    entity_type: str,
    fields: Collection[str],
    name: str,
    domain: str | None,
    project: str | None,
    decision_status: str | None,
    tags: list[str],
    origin: Mapping[str, Any] | None = None,
) -> str:
    parts: list[str] = []
    parts.append(
        f"Mobile link via evermatter. entity_type={entity_type}. \"{name}\"."
    )
    if "domain" in fields and domain:
        parts.append(f"domain={domain}.")
    if "project" in fields and project:
        parts.append(f"project={project}.")
    if "decision_status" in fields and decision_status:
        parts.append(f"decision_status={decision_status}.")
    if tags:
        parts.append(f"tags: {tags}.")
    if origin is not None:
        parts.append(promotions.origin_clause(origin))
    return " ".join(parts)


def _prepend_log_entry(
    text: str, *, date_iso: str, rel_path: str, body: str
) -> str:
    """Insert `## [<date>] link | <kb-relative-path>` after the `---` separator."""
    title = managed_relative(rel_path)
    new_entry = f"## [{date_iso}] link | {title}\n\n{escape_wikilinks_for_log(body)}\n"
    if new_entry in text:
        return text
    sep_idx = text.find(indexes.LOG_SEPARATOR)
    if sep_idx == -1:
        return text.rstrip() + "\n\n" + new_entry + "\n"
    insertion_point = sep_idx + len(indexes.LOG_SEPARATOR)
    return text[:insertion_point] + "\n" + new_entry + "\n" + text[insertion_point:]


def _authored_entity(project: str | None, tags: list[str] | None) -> dict[str, object]:
    return {"type": "entity", "project": project, "tags": _clean_tags(tags)}


def entity_instance(
    vault_root: Path,
    *,
    project: str | None,
    tags: list[str] | None,
    registry_scope: str | None,
) -> str | None:
    """The registry instance a new entity selects; None is the public one.

    One selection for `link` and for every caller that must bind the same instance.
    """
    from .vocabulary import instances

    return instances.page_scope(
        vault_root,
        "",
        _authored_entity(project, tags),
        registry_scope=registry_scope,
        prospective=True,
    )


def entity_definition(registry: EntityTypeRegistry, entity_type: object) -> EntityTypeDefinition:
    """The active definition of `entity_type`; refuses a type the registry does not define."""
    definition = registry.resolve(entity_type) if isinstance(entity_type, str) else None
    if definition is None:
        raise LinkError(
            "ENTITY_TYPE_UNKNOWN",
            ["entity_type"],
            f"entity_type {entity_type!r} is not active. Active ids: {list(registry.active_ids)}",
        )
    return definition


def entity_folder(vault_root: Path, definition: EntityTypeDefinition) -> Path:
    """The folder that holds the entities of one type."""
    return kb_root(vault_root) / ENTITIES_FOLDER / definition.folder


def _without_path(resolution: dict[str, Any], path: str | None) -> dict[str, Any]:
    """`resolution` without the candidate at `path`: a page never shares a name with itself."""
    if path is None or not any(item.get("path") == path for item in resolution["candidates"]):
        return resolution
    candidates = [item for item in resolution["candidates"] if item.get("path") != path]
    count = len(candidates) + int(resolution.get("omitted_candidate_count") or 0)
    status = "no_match" if count == 0 else "match" if count == 1 else resolution["status"]
    return {**resolution, "candidates": candidates, "status": status}


def check_entity_names(
    vault_root: Path,
    *,
    name: str,
    entity_type: str,
    aliases: list[str],
    decision: dict | None,
    exclude_path: str | None = None,
) -> dict | None | IdentityPreparation:
    """The entity writer's name checks: the accepted `distinct` decision, or None when none applies.

    Refuses a name or alias another entity already answers to (ENTITY_EXISTS, ENTITY_AMBIGUOUS) and
    a decision whose candidates changed (STALE_IDENTITY_DECISION). A namesake of another type
    returns the `IdentityPreparation` that asks for a decision. `exclude_path` is a page that
    becomes the entity, so its own title and aliases claim nothing.
    """
    identity_resolution = _without_path(
        entity_candidates.resolve_entity_candidate(vault_root, name=name), exclude_path
    )
    candidates = list(identity_resolution["candidates"])
    fingerprint = entity_candidates.candidate_fingerprint(
        name=name, entity_type=entity_type, resolution=identity_resolution
    )
    # An alias is a name the page answers to: one any other page already
    # answers to would make a turn naming it resolve both. One lookup for all
    # of them, read as the resolver reads names (`claimed_names`).
    claimed = (
        entity_candidates.claimed_names(vault_root, aliases, exclude_path=exclude_path)
        if aliases
        else {}
    )
    # One decision covers the title and every claimed alias in this write: its
    # fingerprint binds the union of their claimants.
    if claimed:
        fingerprint = entity_candidates.claim_set_fingerprint(
            vault_root, list(claimed), exclude_path=exclude_path, title_resolution=identity_resolution
        )
    decision_covers = (
        decision is not None
        and decision["candidate_fingerprint"] == fingerprint
        and (identity_resolution["status"] != "no_match" or bool(claimed))
    )
    accepted_decision: dict | None = None
    if decision is not None and not decision_covers:
        raise LinkError(
            "STALE_IDENTITY_DECISION",
            ["identity_decision"],
            "what this name and its aliases resolve to changed since the decision; "
            "decide again against the returned candidates",
            candidates,
            None if identity_resolution["status"] == "no_match" and not claimed else fingerprint,
        )
    if decision_covers:
        distinct_from = [str(item.get("ref") or item["path"]) for item in candidates]
        for found in claimed.values():
            distinct_from.extend(path for path in found if path not in distinct_from)
        accepted_decision = {**decision, "distinct_from": distinct_from}
    elif identity_resolution["status"] != "no_match":
        same_type = identity_resolution["omitted_candidate_count"] or any(
            item["entity_type"] == entity_type for item in candidates
        )
        if not same_type:
            return IdentityPreparation(
                {
                    "name": name,
                    "entity_type": entity_type,
                    "candidates": candidates,
                    "omitted_candidate_count": identity_resolution["omitted_candidate_count"],
                    "candidate_fingerprint": fingerprint,
                    "outcomes": list(IDENTITY_DECISION_OUTCOMES),
                }
            )
        if identity_resolution["status"] == "match":
            raise LinkError(
                "ENTITY_EXISTS",
                ["name"],
                "an active entity already has this exact title or alias; update or link "
                "it instead, or pass identity_decision {outcome: distinct} with this "
                "candidate_fingerprint if it is a different identity",
                candidates,
                fingerprint,
            )
        raise LinkError(
            "ENTITY_AMBIGUOUS",
            ["name"],
            "the exact title or alias matches multiple active entities; reconcile the "
            "identity first, or pass identity_decision {outcome: distinct} with this "
            "candidate_fingerprint if it is a different identity",
            candidates,
            fingerprint,
        )
    if claimed and not decision_covers:
        alias = next(iter(claimed))
        raise LinkError(
            "ENTITY_EXISTS",
            ["aliases"],
            f"another page already answers to the alias {alias!r}; pass "
            "identity_decision {outcome: distinct} with this candidate_fingerprint if "
            "it is a different identity",
            [{"alias": name, "path": path} for name, found in claimed.items() for path in found],
            fingerprint,
        )
    return accepted_decision


@dataclass(frozen=True)
class EntityPageCheck:
    """What the entity writer's checks found on a page that becomes an entity."""

    definition: EntityTypeDefinition
    #: The frontmatter keys an entity of this type declares: the writer's own, its optional
    #: fields and its facets.
    declared: frozenset[str]


def check_entity_page(
    vault_root: Path, frontmatter: Mapping[str, Any], *, name: str, exclude_path: str | None
) -> EntityPageCheck | IdentityPreparation:
    """The entity writer's checks on an existing page whose frontmatter makes it an entity.

    The type must be registered, the type's field values and declared facets must be valid, and
    the name and aliases must pass `check_entity_names`, the page at `exclude_path` aside. A
    namesake of another type returns the `IdentityPreparation`; the caller decides whether it can
    record that decision.
    """
    from .vocabulary import instances

    # The page's own frontmatter selects its instance: a page of several projects is not public.
    instance = instances.page_scope(vault_root, "", {**frontmatter, "type": "entity"}, prospective=True)
    registry = load_entity_types(vault_root, registry_scope=instance)
    definition = entity_definition(registry, frontmatter.get("entity_type"))
    invalid = _validate_field_values(
        registry, definition, {key: frontmatter.get(key) for key in definition.optional_frontmatter}
    )
    if invalid is not None:
        raise LinkError(invalid.code, invalid.missing, invalid.reason)
    facets = {facet.name for facet in registry.facets_for(definition.id)}
    dates = set(page_fields.life_date_fields(vault_root).values()) if facets else set()
    dates -= {facet.name for facet in registry.facets_for(definition.id) if facet.cardinality == "multi"}
    _validated_facets(
        registry, definition,
        {key: frontmatter[key] for key in facets - dates if key in frontmatter},
        date_fields={},
    )
    aliases = frontmatter.get("aliases")
    checked = check_entity_names(
        vault_root,
        name=name,
        entity_type=definition.id,
        aliases=_clean_aliases(name, [alias for alias in aliases if isinstance(alias, str)] if isinstance(aliases, list) else None),
        decision=None,
        exclude_path=exclude_path,
    )
    if isinstance(checked, IdentityPreparation):
        return checked
    return EntityPageCheck(
        definition,
        RESERVED_ENTITY_FRONTMATTER | frozenset(definition.optional_frontmatter) | frozenset(facets),
    )


def link(
    vault_root: Path,
    *,
    entity_type: str,
    name: str,
    slug: str | None = None,
    summary: str,
    why_in_kb: str | None = None,
    tags: list[str] | None = None,
    connections: list[str] | None = None,
    affiliation: str | None = None,
    relationship: str | None = None,
    domain: str | None = None,
    language: str | None = None,
    repo: str | None = None,
    license: str | None = None,
    used_in: list[str] | None = None,
    decided: str | None = None,
    project: str | None = None,
    decision_status: str | None = None,
    identity_decision: dict | None = None,
    facets: dict | None = None,
    aliases: list[str] | None = None,
    today: dt.date | None = None,
    validate_only: bool = False,
    registry_scope: str | None = None,
    relations: list[dict] | None = None,
    origin: Mapping[str, Any] | None = None,
) -> LinkResult | IdentityPreparation:
    """Create an entity through detached structural preflight.

    `origin` is `{path, operation_id}` for the write that led here; `path` is
    None when the caller could not read that write. It goes in the log entry and
    the recent-promotions entry, and a call without one logs no origin.

    A name that already denotes active entities only of OTHER types returns a
    non-mutating `IdentityPreparation`; a same-type match stays ENTITY_EXISTS
    or ENTITY_AMBIGUOUS. Either commits only with an explicit `distinct`
    `identity_decision` bound to the current candidate fingerprint.
    """
    from . import find as find_module
    from . import title_occupancy
    from .vocabulary import instances

    authored = _authored_entity(project, tags)
    selected_scope = entity_instance(
        vault_root, project=project, tags=tags, registry_scope=registry_scope
    )
    registry = load_entity_types(vault_root, registry_scope=selected_scope)
    definition = entity_definition(registry, entity_type)
    requested_type = entity_type
    entity_type = definition.id
    try:
        # The vault's one naming path: an entity is named like any compiled note.
        filename_slug, slug_warnings = resolve_filename_slug(name, slug, vault_root=vault_root)
    except InvalidSlugError as error:
        raise LinkError("INVALID_SLUG", ["slug"], str(error)) from error
    folder = entity_folder(vault_root, definition)
    from .governance import connector_boundary

    def place(path: Path) -> str:
        """The destination's checked vault-relative path: the boundary admits it and it is in this registry."""
        prospective_path = path.relative_to(vault_root).as_posix()
        connector_boundary.require_create(vault_root, prospective_path)
        if (protected := access.writable_reason(vault_root, prospective_path)) is not None:
            raise LinkError("READONLY_PROTECTED", [], protected)
        placed = canonical_vault_rel(vault_root, prospective_path)
        if instances.page_scope(vault_root, placed, authored) != selected_scope:
            raise LinkError("REGISTRY_UNAVAILABLE", [], "destination uses a different registry instance")
        return placed

    identity = memory_refs.new_id()
    get_resolver = functools.cache(lambda: find_module.writer_resolver_snapshot(vault_root))
    title_check = title_occupancy.TitleCheck(vault_root, slug, resolver=get_resolver, title=name, identity=identity)
    entity_path = folder / f"{filename_slug}.md"
    # A restricted caller creates at the identity-suffixed path. Probing the plain name would disclose its occupant.
    rel_entity = None if title_check.restricted_name_suffix else place(entity_path)
    origin_block = None
    if isinstance(summary, str):
        try:
            summary, origin_block = origin_bindings.extract_origin_metadata(summary)
        except provenance.OriginError as error:
            raise LinkError(error.code, [], error.reason) from error
    err = _validate(name=name, summary=summary) or _validate_field_values(
        registry,
        definition,
        _entity_writer_optional_values(
            affiliation=affiliation,
            relationship=relationship,
            domain=domain,
            language=language,
            repo=repo,
            license=license,
            used_in=used_in,
            decided=decided,
            project=project,
            decision_status=decision_status,
        ),
    )
    if err is not None:
        raise LinkError(err.code, err.missing, err.reason)
    date_fields = (
        {field: bound for bound, field in page_fields.life_date_fields(vault_root).items()}
        if isinstance(facets, dict) and not page_fields.SHIPPED_LIFE_DATE_FIELDS.isdisjoint(facets)
        else {}
    )
    declared_facets = _validated_facets(registry, definition, facets, date_fields=date_fields)
    from . import project_keys as project_keys_module

    try:
        key_plan = project_keys_module.plan_project_keys(
            vault_root,
            [project] if "project" in definition.optional_frontmatter and project else [],
        )
    except project_keys_module.ProjectKeyTypoError as error:
        raise LinkError("PROJECT_KEY_TYPO", ["project"], str(error)) from error
    except ValueError as error:
        raise LinkError("INVALID_LINK", ["project"], str(error)) from error
    now = today or temporal.now()
    date_iso = temporal.render_date(now)
    stamp_iso = temporal.stamp(now)
    display_name = name.strip()
    decision = _identity_decision(identity_decision)
    aliases_clean = _clean_aliases(display_name, aliases)
    checked = check_entity_names(
        vault_root, name=display_name, entity_type=entity_type, aliases=aliases_clean, decision=decision
    )
    if isinstance(checked, IdentityPreparation):
        return checked
    accepted_decision = checked
    path_reserved = False
    # Windows and default macOS hold `Ada Lovelace.md` and `ada lovelace.md` as one file, so a
    # name that differs only by case or Unicode form is taken, not free.
    if rel_entity is not None:
        occupant = _name_holder(vault_root, rel_entity, entity_path)
        if occupant is not None:
            reason = _entity_exists_reason(
                vault_root,
                canonical_vault_rel(vault_root, (folder / occupant).relative_to(vault_root).as_posix()),
            )
            if accepted_decision is not None:
                reason += " A distinct identity needs its own `slug`."
            raise LinkError("ENTITY_EXISTS", ["name"], reason)
        try:
            _refuse_reserved(vault_root, rel_entity, newest=not validate_only)
        except LinkError as error:
            if accepted_decision is None or error.code != "ENTITY_EXISTS":
                raise
            # No page stands at a path that is only reserved, so a distinct identity takes the next free number.
            path_reserved = True
    semantic_contract.require_store_corpus_for_save(vault_root)
    if title_check.vault_wide or path_reserved or title_check.held(entity_path.stem):
        numbered = title_check.unique_page_path(folder, entity_path.stem)
        if numbered != entity_path or rel_entity is None:
            rel_entity = place(numbered)
            _refuse_reserved(vault_root, rel_entity, newest=not validate_only)
            entity_path = numbered
    resolver = get_resolver()
    type_resolution = vocabulary_resolution.entity_type_record(
        requested_type,
        definition,
        fingerprint=registry.fingerprint,
        destination=rel_entity.rsplit("/", 2)[-2],
    )
    rel_entity_no_ext = rel_entity.removesuffix(".md")
    resolver.add_pending(rel_entity_no_ext, title=display_name)
    connections_norm, connection_warnings = _normalize_connections(
        connections, vault_root=vault_root, resolver=resolver,
        bullet_kind=relation_registry.link_relation_key(),
    )
    relation_pairs, relation_warnings = _normalize_relations(
        relations, vault_root=vault_root, resolver=resolver
    )
    connection_warnings.extend(
        warning for warning in relation_warnings if warning not in connection_warnings
    )
    facet_values: list[tuple[str, list[str], bool]] = []
    for facet_name, value_kind, values, multi in declared_facets:
        if value_kind == "wikilink":
            targets, target_warnings = _normalize_connections(
                values, vault_root=vault_root, resolver=resolver
            )
            connection_warnings.extend(target_warnings)
            values = [
                f"[[{render_wikilink_target(item, vault_root, resolver=resolver)}]]"
                for item in targets
            ]
        facet_values.append((facet_name, values, multi))
    summary_clean, summary_warnings = normalize_body_wikilinks(
        summary, vault_root, resolver=resolver
    )
    why_clean: str | None = None
    why_warnings: list[str] = []
    if why_in_kb:
        why_clean, why_warnings = normalize_body_wikilinks(
            why_in_kb, vault_root, resolver=resolver
        )
    # Same refusal as the unclosed fence below: free text cannot carry relations.
    for field, text in (("summary", summary_clean), ("why_in_kb", why_clean)):
        if text and markdown_relations.scan_markdown_relations(text).canonical_section_present:
            raise LinkError(
                "INVALID_LINK",
                [field],
                f"{field} must not carry a Relations heading; "
                "pass edges as `relations` or `connections`",
            )
    # An entry that names an entity page is written as the plain link that the barrier refuses between
    # two entities, so the agent gets its menu and names the relation in `relations`. Any other entry is
    # a prose link.
    # Entity-ness is judged on the canonical vault-relative target: a rendered target is relative to the
    # managed root when Obsidian opens that folder, so it names no file from the vault root.
    entity_pages = _entity_pages(vault_root, connections_norm)
    # A connection to an entity page is rendered as the plain link that the barrier refuses between
    # two entities, so the barrier finds it, with every refused relation, and the page leaves it out.
    entity_connections = [
        render_wikilink_target(item, vault_root, resolver=resolver)
        for item in connections_norm
        if item in entity_pages
    ]
    prose_connections = tuple(
        render_wikilink_target(item, vault_root, resolver=resolver)
        for item in connections_norm
        if item not in entity_pages
    )
    registrations = tuple(
        semantic_writes.DraftRegistration(item.key, item.category, item.folder)
        for item in key_plan.introductions
    )
    token = semantic_writes.DraftToken(
        "link",
        "create",
        rel_entity,
        date_iso,
        registrations,
        render_stamp=stamp_iso,
    ).encode()

    def prepare(
        connected: list[str], typed: list[tuple[str, str]], *, leave_out: bool
    ) -> semantic_writes.CreationPreflight:
        """Render the page with these edges and judge it; `leave_out` lists the edges it must drop."""
        source = _render_entity(
            entity_type=entity_type,
            name=display_name,
            summary=summary_clean,
            why_in_kb=why_clean,
            date_iso=stamp_iso,
            tags=_clean_tags(tags),
            connections=connected,
            prose_links=prose_connections,
            relations=tuple(typed),
            affiliation=affiliation,
            relationship=relationship,
            domain=domain,
            language=language,
            repo=repo,
            license=license,
            used_in=used_in,
            decided=decided,
            project=project,
            decision_status=decision_status,
            exomem_id=identity,
            definition=definition,
            facets=facet_values,
            aliases=aliases_clean,
            origin_metadata=origin_block,
        )
        # Parse the rendered page once: an unclosed fence or a stray heading in the
        # summary or why_in_kb must not hide the edges this call authored. The
        # expected edges come from the rendered Relations block alone, so a malformed
        # connection still reaches the preflight's own relation finding.
        def _edges(markdown: str) -> set[tuple[str, str]]:
            return {
                (candidate.kind, candidate.target)
                for candidate in markdown_relations.scan_markdown_relations(markdown).candidates
                if candidate.canonical and candidate.grammar_valid
            }

        authored_block = source.rsplit("\n## Relations\n", 1)[1] if typed or connected else ""
        if not _edges("## Relations\n" + authored_block) <= _edges(source):
            raise LinkError(
                "INVALID_LINK",
                ["summary", "why_in_kb"],
                "summary or why_in_kb hides the Relations section; close every code fence",
            )
        written_metadata, _body, _marker = parse_frontmatter(source)
        if instances.page_scope(vault_root, rel_entity, written_metadata) != selected_scope:
            raise LinkError("REGISTRY_UNAVAILABLE", [], "authored page uses a different registry instance")
        try:
            return semantic_writes.preflight_creation(
                vault_root,
                path=rel_entity,
                source=source,
                operation="create",
                writer="link",
                draft_id=identity,
                draft_token=token,
                registrations=registrations,
                leave_out_refused=leave_out,
            )
        except semantic_writes.SemanticWriteError as error:
            raise LinkError(error.code, list(error.missing), error.reason) from error

    preflight = prepare(entity_connections, relation_pairs, leave_out=True)
    left_out = preflight.left_out
    if left_out:
        # The barrier names each edge by the relation and link text this page wrote. An edge it
        # finds that is not one of those bullets (a facet value) is judged again below, and refuses.
        dropped = {(edge.relation, edge.target) for edge in left_out}
        link_key = relation_registry.link_relation_key()
        preflight = prepare(
            [item for item in entity_connections if (link_key, item) not in dropped],
            [pair for pair in relation_pairs if pair not in dropped],
            leave_out=False,
        )
    # `affiliation` is this writer's own closed argument, not a vocabulary entry: saved only for a type
    # that declares it, it is text and adds no edge, so the receipt says so.
    affiliation_as_text = bool(affiliation and affiliation.strip()) and "affiliation" in (
        definition.optional_frontmatter
    )
    left_out_pairs = {(edge.relation, edge.target) for edge in left_out}
    relations_saved = any(pair not in left_out_pairs for pair in relation_pairs)
    adjusted = filename_adjusted_warning(
        name, slug, planned=filename_slug, final=entity_path.stem, vault_root=vault_root
    )
    warnings = (
        list(slug_warnings)
        + ([adjusted] if adjusted else [])
        + list(connection_warnings)
        + list(summary_warnings)
        + list(why_warnings)
        + tag_variants.advise_authored(vault_root, _clean_tags(tags))
    )
    auxiliary: list[PlannedWrite] = list(key_plan.writes)
    derived_auxiliaries: list[tuple[str, PlannedWrite]] = []
    kb = kb_root(vault_root)
    activity = _activity_summary(
        rel_entity_no_ext=rel_entity_no_ext,
        name=display_name,
        entity_type=entity_type,
        fields=definition.optional_frontmatter,
        domain=domain,
        project=project,
    )
    top_index = kb / "index.md"
    # A store-mode top index is a stored page that may have no file yet, so the store answers first.
    from .vault_store import read as store_read

    if not store_read.holds_file(vault_root, relative_posix(top_index, vault_root)):
        warnings.append(f"{managed_join('index.md')} missing; skipped Recent activity bump")
    elif connector_boundary.effect_admission(vault_root)(top_index):
        top_text, top_guard = read_guarded_text(vault_root, top_index)
        new_top, _ = indexes._prepend_recent_activity(
            top_text, date_iso=date_iso, summary=activity
        )
        sub_writes, counted_top = indexes.compute_subindex_writes(
            vault_root,
            top_index_text=new_top,
            pending_paths=[rel_entity_no_ext],
            include_unchanged=True,
        )
        index_writes = [PlannedWrite(top_index, counted_top or new_top, guard=top_guard), *sub_writes]
        auxiliary.extend(index_writes)
        derived_auxiliaries.extend(("index", write) for write in index_writes)
    try:
        from .relation_census import operation_provenance

        log_plan = plan_log_writes(
            vault_root,
            date_iso=stamp_iso,
            op="link",
            rel_path_no_ext=rel_entity_no_ext,
            body=_log_entry_body(
                entity_type=entity_type,
                fields=definition.optional_frontmatter,
                name=display_name,
                domain=domain,
                project=project,
                decision_status=decision_status,
                tags=_clean_tags(tags),
                origin=origin,
            ),
            operation_token=token,
            provenance=operation_provenance(preflight),
        )
    except (OSError, UnicodeError, ValueError) as error:
        raise LinkError(
            "LOG_PLAN_CONFLICT", [], "entity log update could not be planned safely"
        ) from error
    auxiliary.extend(log_plan.writes)
    derived_auxiliaries.extend(("operation-log", write) for write in log_plan.writes)
    if log_plan.warning is not None:
        warnings.append(log_plan.warning)
    if log_plan.rotation_note is not None:
        warnings.append(log_plan.rotation_note)
    if validate_only:
        return LinkResult(
            rel_entity,
            memory_refs.memory_ref(identity),
            warnings,
            preflight.as_dict(),
            slug=filename_slug if slug is not None else "",
            identity_decision=accepted_decision,
            vocabulary_resolution=type_resolution,
            relations_left_out=left_out,
            name=display_name,
            preview=True,
            affiliation_as_text=affiliation_as_text,
            relations_saved=relations_saved,
        )
    committed = semantic_writes.commit_creation(
        vault_root,
        preflight=preflight,
        auxiliary_writes=tuple(auxiliary),
        derived_auxiliary_writes=tuple(derived_auxiliaries),
        operation="create",
        promotion_origin=origin,
    )
    return LinkResult(
        rel_entity,
        memory_refs.memory_ref(identity),
        warnings,
        committed.as_dict(),
        slug=filename_slug if slug is not None else "",
        identity_decision=accepted_decision,
        vocabulary_resolution=type_resolution,
        relations_left_out=left_out,
        name=display_name,
        affiliation_as_text=affiliation_as_text,
        relations_saved=relations_saved,
    )

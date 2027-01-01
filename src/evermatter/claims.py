"""The claim a page states, the pins of the models that read claims, and the end of the old claim index.

- **Extraction.** `extract_claim_text` reads a page's conclusion from the sections that pages already
  have (`## Claim`, `## Conclusion`, `## Decision`), with a fall back to the H1 and the lead paragraph.
  It needs no special syntax and no model. The contradiction audit builds its sensing request from it.
- **Pins.** `VERIFIER_PINS` names the exact model revision, files and digest that the sensing
  instrument (`sensing_nli`) may load. It is a repository artifact, never runtime configuration.
- **The retired index.** An earlier version could write the claims of a vault to `.claims.sqlite`.
  Nothing reads that file any more, so `discard_retired_index` removes it. It holds page text, so it
  must not outlive a page that is deleted or withheld.
"""

from __future__ import annotations

import hashlib
import logging
import threading
from dataclasses import dataclass
from pathlib import Path

from . import (
    entity_types,
    markdown_regions,
    note_types,
    semantic_language_registry,
    semantic_units,
)

log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Claim extraction (deterministic, section-based — no LLM required for v1)
# ---------------------------------------------------------------------------

# Cap on the claim body carried into the embedding/polarity check. A claim is a
# single conclusion, not a whole section — keep it tight so the vector and the
# lexical overlap focus on the assertion, not the supporting prose.
CLAIM_MAX_WORDS = 120

# Per page type, the H2 section(s) that carry the page's CONCLUSION, in priority order, come from
# the note-type registry's `claim_sections` (page-types.md names the sections Evermatter pages
# already have; nothing new is imposed on the user). A type with none, or a page missing its
# preferred section, falls back to the union scan + H1/lead-paragraph in `extract_claim_text`,
# so extraction NEVER requires a particular section to be present.
# A `type: entity, entity_type: decision` page is a lightweight ADR whose conclusion lives under
# `## Decision`: an entity type's `claim_sections` carry that, as a note type's do.

# The union of every claim-bearing header, used when the page's kind is unknown
# (e.g. a draft at write time, where only title+body are in hand). Priority order.
_ANY_CLAIM_HEADERS: list[str] = [
    "claim", "conclusion", "decision", "solution", "summary", "mechanism",
    "what happened", "problem",
]


def _claim_sections(
    page_type: str | None,
    entity_type: str | None,
    basis: note_types.Basis,
    entity_registry: entity_types.EntityTypeRegistry | None = None,
) -> tuple[str, ...]:
    """The H2 sections that carry a page's conclusion, from its type's registry entry."""
    if note_types.entity_hub(page_type) and entity_type:
        registry = (
            entity_registry
            if entity_registry is not None
            else entity_types.load_entity_types(basis.root)
        )
        sections = registry.claim_sections_of(entity_type)
        if sections:
            return sections
    definition = basis.resolve(page_type).note_type
    return definition.claim_sections if definition is not None else ()


def _split_sections(body: str) -> tuple[str, dict[str, str]]:
    """Split a page body into `(h1_title, {h2+_header_lower: text})`.

    Header text is normalized to lowercase/stripped for matching. Section text is
    everything up to the next header of any level, trimmed. The H1 is returned
    separately (it's the page's own claim-as-a-title). Pure/deterministic; no
    dependency on the markdown flavor beyond ATX `#` headers.
    """
    h1 = ""
    sections: dict[str, str] = {}
    current: str | None = None
    buf: list[str] = []

    def _flush() -> None:
        if current is not None and current not in sections:
            sections[current] = "\n".join(buf).strip()

    for line in (body or "").splitlines():
        heading = markdown_regions.heading_line(line)
        if heading is not None:
            _flush()
            buf = []
            level, header = heading
            if level == 1 and not h1:
                h1 = header
                current = None
            else:
                current = header.lower()
        else:
            if current is not None:
                buf.append(line)
    _flush()
    return h1, sections


def _cap_words(text: str, limit: int = CLAIM_MAX_WORDS) -> str:
    words = text.split()
    return text if len(words) <= limit else " ".join(words[:limit])


def _first_paragraph(sections_absent_body: str) -> str:
    """First non-heading, non-empty paragraph of a body — the H1/lead fallback
    (the same shape `demo._excerpt` uses)."""
    para: list[str] = []
    for line in sections_absent_body.splitlines():
        s = line.strip()
        if s.startswith("#"):
            if para:
                break
            continue
        if not s:
            if para:
                break
            continue
        para.append(s)
    return " ".join(para).strip()


def extract_claim_text(
    title: str,
    body: str,
    *,
    page_type: str | None = None,
    entity_type: str | None = None,
    language: semantic_language_registry.SemanticLanguageRegistry | None = None,
    projects: tuple[str, ...] = (),
    basis: note_types.Basis | None = None,
    entity_registry: entity_types.EntityTypeRegistry | None = None,
) -> str | None:
    """Extract a page's CLAIM as `"{title}\\n\\n{claim body}"` (or None).

    Deterministic and section-based:
    1. Resolve the claim-bearing section from the page's note type (`claim_sections`);
       when the kind is unknown (a write-time draft), scan the union of known
       claim headers in priority order.
    2. Fall back to the H1 + first lead paragraph when no claim section is
       present — so a page in ANY writing shape still yields a claim and the user
       is never forced into a section layout.
    Title is always prepended (mirrors `embeddings.chunk_text`) so the claim
    carries its own topic. Returns None only when there is no usable text at all.

    A unit whose kind has the `page_claim` trait is the claim. `language` is the registry that
    names those kinds (core when absent) and `projects` the projects the page attaches.

    SEAM: an optional future LLM-distillation path replaces the body-selection
    here (title + a distilled one-sentence claim) WITHOUT changing any caller —
    the return contract (a short claim string, or None) stays the same.
    """
    title = (title or "").strip()
    language = language or semantic_language_registry.core_registry()
    document = semantic_units.parse_semantic_units(
        body or "",
        validate=False,
        # Without vault kinds or categories the parser's shipped headings and categories name the same
        # entries, and no shipped category carries `page_claim`, so the parse skips the per-unit resolution.
        language_registry=(
            semantic_language_registry.for_attached_projects(language, projects)
            if language.kinds or language.categories
            else None
        ),
    )
    semantic_claim = next(
        (
            unit.body
            for unit in document.rich_units
            if language.unit_has(unit, "page_claim") and unit.body and unit.body.strip()
        ),
        None,
    )
    if semantic_claim:
        claim_body = _cap_words(semantic_claim.strip())
        if title and claim_body:
            return f"{title}\n\n{claim_body}"
        return title or claim_body or None

    _, sections = _split_sections(body or "")

    preferred = _claim_sections(
        page_type, entity_type, basis or note_types.Basis(None), entity_registry
    )
    header_order = list(preferred) + [
        h for h in _ANY_CLAIM_HEADERS if not preferred or h not in preferred
    ]

    claim_body = ""
    for header in header_order:
        text = sections.get(header)
        if text:
            claim_body = text
            break

    if not claim_body:
        claim_body = _first_paragraph(body or "")

    claim_body = _cap_words(claim_body.strip())
    if title and claim_body:
        return f"{title}\n\n{claim_body}"
    return title or claim_body or None


def extract_claim_for_page(page, vault_root: Path) -> str | None:
    """`extract_claim_text` for a `find.ParsedPage` of the vault at `vault_root`.

    The ledger that this claim feeds is shared by every audience. So the claim reads the withheld
    search body, where an origin carrier is never a claim nor the lead-paragraph fallback, and it
    reads the vault's own kinds and the owner's view of the note types, never a private instance's.
    """
    from . import semantic_index

    return extract_claim_text(
        page.title,
        page.search_body,
        page_type=page.page_type,
        entity_type=page.frontmatter.get("entity_type"),
        language=semantic_language_registry.load_registry(vault_root),
        projects=semantic_index.page_projects(page.frontmatter),
        basis=note_types.Basis(vault_root, owner_local=True),
        entity_registry=entity_types.load_entity_types(vault_root),
    )


# ---------------------------------------------------------------------------
# The retired index: .claims.sqlite
# ---------------------------------------------------------------------------


def sidecar_path(vault_root: Path) -> Path:
    """Where an earlier version kept its claim index for this vault."""
    from . import state_paths

    return state_paths.vault_state_dir(vault_root) / ".claims.sqlite"


def discard_retired_index(vault_root: Path) -> bool:
    """Remove the claim index that an earlier version left, with its journal files.

    The whole file goes, not one page's rows: it is derived, and nothing reads it. Returns whether
    nothing of it remains, so that a caller which owes a page's removal keeps that debt when a file
    could not be removed.
    """
    path = sidecar_path(vault_root)
    gone = True
    # The database goes last: while it is there, a later pass still looks for what is beside it.
    for suffix in ("-wal", "-shm", "-journal", ""):
        target = path.with_name(path.name + suffix)
        try:
            target.unlink(missing_ok=True)
        except OSError as error:
            log.warning("could not remove the retired claim index file %s: %s", target.name, error)
            gone = False
    return gone


# ---------------------------------------------------------------------------
# The pin registry (design D1) — a REPOSITORY artifact, reviewed in diff
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class VerifierPin:
    """One `(model revision, artifacts, digest)` tuple that an instrument may load.

    Every field moves together. The label map and the fixture set that admit it
    belong to the question it answers (`sensing.QUESTIONS`). ``model_revision`` selects one exact resident
    snapshot and ``artifact_files`` declares the only files whose names and
    bytes make up its digest. Extra cache metadata and other resident revisions
    are outside the identity. A pin is only ever added or changed in a reviewed
    diff: no environment value, runtime configuration, or vault content may
    add, select, or alter one, which is what makes "an unpinned model never
    labels" a property of the code rather than deployment configuration.
    """

    model_name: str
    model_revision: str
    artifact_files: tuple[str, ...]
    weights_sha256: str


#: Every checkpoint this build may run. `sensing_nli` admits it only after its
#: fixture set passes on these declared bytes. The model card's broader language
#: list is prior evidence only; the fixture set is Evermatter's bounded
#: acceptance claim.
VERIFIER_PINS: tuple[VerifierPin, ...] = (
    VerifierPin(
        model_name="MoritzLaurer/mDeBERTa-v3-base-xnli-multilingual-nli-2mil7",
        model_revision="b5113eb38ab63efdd7f280f8c144ea8b13f978ce",
        artifact_files=(
            "config.json",
            "model.safetensors",
            "special_tokens_map.json",
            "spm.model",
            "tokenizer.json",
            "tokenizer_config.json",
        ),
        weights_sha256=(
            "b1dbf445f78e823534f864406b773a5a6b46d04dd32b558588c29e3195349d22"
        ),
    ),
)


def _active_pin() -> VerifierPin | None:
    """The pin this build runs, or None.

    Reads the repository artifact and nothing else. Deliberately free of any
    environment or vault read: this function is the whole surface through which
    a model identity can be selected, so keeping it configuration-blind is the
    mechanism behind "runtime configuration cannot supply a model".
    """
    return VERIFIER_PINS[0] if VERIFIER_PINS else None


# ---------------------------------------------------------------------------
# Resolve-and-hash: the pinned digest, computed once per process
# ---------------------------------------------------------------------------

_WeightsIdentity = tuple[str, str, tuple[str, ...]]

_WEIGHTS_DIGEST_CACHE: dict[_WeightsIdentity, tuple[str | None, str]] = {}
_WEIGHTS_DIGEST_LOCK = threading.Lock()


def _pin_identity(pin: VerifierPin) -> _WeightsIdentity:
    return (pin.model_name, pin.model_revision, pin.artifact_files)


def _safe_relative_artifact(relative: str) -> bool:
    path = Path(relative)
    return bool(relative) and not path.is_absolute() and ".." not in path.parts


def _artifact_manifest_digest(root: Path, artifact_files: tuple[str, ...]) -> str:
    """Hash the reviewed ordered manifest as ``relative-name + NUL + bytes``."""
    digest = hashlib.sha256()
    for relative in artifact_files:
        digest.update(relative.encode("utf-8"))
        digest.update(b"\0")
        with open(root / relative, "rb") as handle:
            for chunk in iter(lambda: handle.read(1 << 20), b""):
                digest.update(chunk)
        digest.update(b"\0")
    return digest.hexdigest()


def _hash_resident_snapshot(pin: VerifierPin) -> tuple[str | None, str]:
    """``(digest, detail)`` for the pin's exact offline snapshot and manifest.

    Other revisions and undeclared files are deliberately ignored: neither can
    change the identity that the repository reviewed. A missing, unsafe,
    duplicated, or unreadable declared artifact refuses admission.
    """
    from . import model_cache

    revision_path = Path(pin.model_revision)
    if (
        not pin.model_revision
        or revision_path.is_absolute()
        or len(revision_path.parts) != 1
        or pin.model_revision in {".", ".."}
    ):
        return None, (
            f"pinned revision {pin.model_revision!r} for {pin.model_name!r} "
            "is not one exact cache directory name"
        )
    if not pin.artifact_files:
        return None, f"pin for {pin.model_name!r} declares no artifact files"
    if len(set(pin.artifact_files)) != len(pin.artifact_files):
        return None, f"pin for {pin.model_name!r} declares duplicate artifact files"
    unsafe = next(
        (relative for relative in pin.artifact_files if not _safe_relative_artifact(relative)),
        None,
    )
    if unsafe is not None:
        return None, f"pin for {pin.model_name!r} declares unsafe artifact {unsafe!r}"

    root = (
        model_cache.hub_dir()
        / model_cache.snapshot_dirname(pin.model_name)
        / "snapshots"
        / pin.model_revision
    )
    try:
        for relative in pin.artifact_files:
            artifact = root / relative
            if not artifact.is_file():
                return None, (
                    f"declared artifact {relative!r} is missing from the pinned "
                    f"snapshot {root}"
                )
        return _artifact_manifest_digest(root, pin.artifact_files), str(root)
    except OSError as error:
        return None, f"weights for {pin.model_name!r} are unreadable: {error}"


def _resolve_weights(pin: VerifierPin) -> tuple[str | None, str]:
    """Memoized `_hash_resident_snapshot` — hashed once per process."""
    identity = _pin_identity(pin)
    cached = _WEIGHTS_DIGEST_CACHE.get(identity)
    if cached is not None:
        return cached
    with _WEIGHTS_DIGEST_LOCK:
        cached = _WEIGHTS_DIGEST_CACHE.get(identity)
        if cached is not None:
            return cached
        resolved = _hash_resident_snapshot(pin)
        _WEIGHTS_DIGEST_CACHE[identity] = resolved
    return resolved


def reset_verifier_cache() -> None:
    """Drop the digests cached for this process, for a caller that changed the files on disk."""
    with _WEIGHTS_DIGEST_LOCK:
        _WEIGHTS_DIGEST_CACHE.clear()

"""Open source-kind and subject-domain vocabularies, and the path they project to.

Two orthogonal axes classify a captured source: what the artifact **is**
(`source_kind`) and what it is **about** (`domain`). Both are open. Any value
that normalizes to a safe canonical key is accepted, including one this code has
never seen, and it auto-registers into the selected source-taxonomy overlay on
first use. Unbound vaults use `<managed root>/_Schema/source-taxonomy.yaml`;
bound vaults use their instance's configured overlay. This is the same contract
that `project_keys` already gives the project axis.

The semantic keys are authoritative; the directory layout is a *projection* of
them. A canonical machine key (`research-report`) is deliberately separate from
its display label (`Research report`) and from the path segment it projects to
(`Reports`), so the filesystem never becomes the classification model.

Safety is structural rather than a filter list: a path segment is only ever
derived from a key that already matched `_KEY_RE`, so nothing a caller supplies
can reach a path segment as path input. Two guards remain, because a valid slug
can still be a bad directory name — a filesystem-reserved device name, and a
segment that would collide case-insensitively with another key's.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from functools import lru_cache
from pathlib import Path
from types import MappingProxyType
from typing import Any

import yaml
from slugify import slugify as _slugify

from . import bounded_yaml, envelope, unicode_forms, word_match
from .kbdir import Layout, managed_root
from .project_keys import _title_case_slug
from .vault import (
    PathGuard,
    PlannedWrite,
    read_guarded_text,
    yaml_scalar,
)
from .vocabulary import registry as vocabulary_registry

log = logging.getLogger(__name__)

SCHEMA_VERSION = 1

#: Where a legacy-vault import files its copies. Every page there is still
#: unclassified: reclassifying one moves it to its new kind's folder.
IMPORTED_PATH_LABEL = "Imported"

# One runtime migration rule serves bootstrap, including old profiles.
CAPTURE_KIND_RULE = "Set source_kind/source_type: known/new slug, not 'other'/'unclassified'."
CAPTURE_KIND_MIGRATION = "Replaces optional-kind capture."

_HUMAN_CAPTURE = ContextVar("human_capture", default=False)


@contextmanager
def human_capture() -> Iterator[None]:
    """Mark the capture of a person's own screen, which has no field for a kind and no agent to ask."""
    token = _HUMAN_CAPTURE.set(True)
    try:
        yield
    finally:
        _HUMAN_CAPTURE.reset(token)


def is_human_capture() -> bool:
    return _HUMAN_CAPTURE.get()


#: Canonical keys are hyphenated slugs, matching the project-key and tag
#: conventions rather than the underscore form `semantic_language_registry`
#: uses for semantic categories. Both are user-facing vault identifiers.
_KEY_RE = re.compile(r"^[a-z][a-z0-9-]{0,40}$")
MAX_KEY_LENGTH = 41
#: The longest `domain` a tool accepts as the caller spells it, a label or a key,
#: before it normalizes to a canonical key.
MAX_DOMAIN_CHARS = 80

#: At most `Sources/<Kind>/<Domain>/`. Deepening this is a contract change.
MAX_PROJECTION_DEPTH = 2

SOURCES_ROOT = "Sources"
#: The kind a conversation recap is filed under, and the one directory it may
#: use. Reserved in both directions: the kind cannot be moved and no other kind
#: may claim the folder, because recent-context detection of a recap is a pure
#: path test (`working_set._recent_reason_for`) that must never need a read.
EPISODE_KIND = "episode"

_REGISTRY_FILENAME = "source-taxonomy.yaml"
_KIND_SECTION = "source_kinds"
_DOMAIN_SECTION = "domains"
# The YAML core-schema tag for an empty or `~`/`null` value (fixed by the YAML spec).
_YAML_NULL_TAG = "tag:yaml.org,2002:null"
_STATUSES = frozenset({"active", "deprecated"})

# Reserved on Windows regardless of case or extension. A perfectly valid slug
# such as `con` or `nul` would title-case into a directory that cannot be
# created or opened there, so it is refused rather than discovered at write
# time on one platform only.
_RESERVED_DEVICE_NAMES = frozenset(
    {"con", "prn", "aux", "nul"}
    | {f"com{n}" for n in range(1, 10)}
    | {f"lpt{n}" for n in range(1, 10)}
)

_GENERIC_CATEGORY_DESCRIPTION = "captured material"


class TaxonomyError(ValueError):
    """Base class for every refusal this module raises."""


class InvalidTaxonomyValue(TaxonomyError):
    """A supplied value cannot become a safe canonical key."""

    def __init__(self, axis: str, raw: object, reason: str) -> None:
        self.axis = axis
        self.raw = raw
        self.reason = reason
        super().__init__(f"{axis} {raw!r} is not usable: {reason}")


class KindTypoError(TaxonomyError):
    """A new source kind is close to a known one whose folder an access rule tells from the new one."""

    axis = "source_kind"

    def __init__(self, key: str, close_match: str) -> None:
        self.key = key
        self.close_match = close_match
        super().__init__(
            f"source kind {key!r} looks like a typo of existing kind {close_match!r}. Send {close_match!r} if you mean "
            f"that kind. For a new kind, send a word that is spelled more differently, such as {key!r} with one more word."
        )


class TaxonomyCollisionError(TaxonomyError):
    """Two distinct keys would project to the same directory."""

    def __init__(self, axis: str, key: str, other_key: str, segment: str) -> None:
        self.axis = axis
        self.key = key
        self.other_key = other_key
        self.segment = segment
        super().__init__(
            f"{axis} {key!r} would project to {segment!r}, which {other_key!r} "
            f"already uses (directory names collide case-insensitively). Give "
            f"one of them an explicit distinct path_label in "
            f"_Schema/{_REGISTRY_FILENAME}."
        )


@dataclass(frozen=True, slots=True)
class Definition:
    """One entry on one axis."""

    key: str
    label: str
    path_label: str
    description: str = ""
    aliases: tuple[str, ...] = ()
    status: str = "active"
    replaced_by: str | None = None
    builtin: bool = False
    requires_url: bool = False
    #: Pack-only (kinds): only the server files this kind, so its `path_label` folder is its alone
    #: and no capture, move or reclassification enters or leaves it.
    reserved_path: bool = False
    #: Pack-only (kinds): pages of this kind are the agent's own working record, not captured
    #: material.
    working_context: bool = False
    #: Pack-only (kinds): this kind says that nobody has named one yet.
    unchosen: bool = False
    #: Sensitivity class keys (kinds only) that a Source or Evidence capture of this kind takes when
    #: it declares none. A vault declares them; the shipped kinds declare none. A capture applies
    #: only the keys that the `sensitivity-classes` registry holds, and skips the rest.
    sensitivity: tuple[str, ...] = ()
    #: The domain this one sits under (domains only): its profile is served after this domain's own.
    parent: str | None = None
    #: The most this domain lets the agent save without asking (domains only), one of
    #: `envelope.RANGES["proactive_capture"]`. It only lowers the vault-wide value;
    #: `capture_scopes` reads it.
    proactive_capture: str | None = None

    def as_dict(self) -> dict[str, object]:
        out: dict[str, object] = {
            "key": self.key,
            "label": self.label,
            "path_label": self.path_label,
            "status": self.status,
        }
        if self.description:
            out["description"] = self.description
        if self.parent:
            out["parent"] = self.parent
        if self.aliases:
            out["aliases"] = sorted(self.aliases)
        if self.replaced_by:
            out["replaced_by"] = self.replaced_by
        if self.builtin:
            out["builtin"] = True
        if self.requires_url:
            out["requires_url"] = True
        if self.sensitivity:
            out["sensitivity"] = list(self.sensitivity)
        return out


@dataclass(frozen=True, slots=True)
class Resolution:
    """The outcome of resolving one supplied value on one axis.

    `status` is one of `builtin`, `alias`, `registered`, `unregistered`, or
    `deprecated`. **`unregistered` is a success**: the key is safe and is used
    as-is. That is what makes the vocabulary open.
    """

    axis: str
    raw: str
    key: str
    label: str
    path_label: str
    status: str
    definition: Definition | None = None
    replaced_by: str | None = None
    close_match: str | None = None
    selected_spec: vocabulary_registry.RegistrySpec | None = field(
        default=None, compare=False, repr=False
    )
    #: The deprecated key a writer skipped to reach this resolution, for the finding it reports.
    deprecated_from: str | None = field(default=None, compare=False)
    #: The word a caller sent when this entry was read from a slip of it, for the line a writer reports.
    slip_from: str | None = field(default=None, compare=False)
    #: The sensitivity classes of the known kind that an unregistered one is close to. The new kind takes them, so a
    #: word that misses a labelled kind by a letter never files its source with less protection.
    close_sensitivity: tuple[str, ...] = field(default=(), compare=False)

    @property
    def requires_url(self) -> bool:
        return bool(self.definition and self.definition.requires_url)

    @property
    def reserved_path(self) -> bool:
        return bool(self.definition and self.definition.reserved_path)

    @property
    def sensitivity(self) -> tuple[str, ...]:
        """The sensitivity class keys this kind gives a capture that declares none."""
        return self.definition.sensitivity if self.definition else self.close_sensitivity

    def as_dict(self) -> dict[str, object]:
        out: dict[str, object] = {
            "axis": self.axis,
            "key": self.key,
            "label": self.label,
            "path_label": self.path_label,
            "status": self.status,
        }
        if self.replaced_by:
            out["replaced_by"] = self.replaced_by
        if self.close_match:
            out["close_match"] = self.close_match
        return out


# --------------------------------------------------------------------------
# Built-in vocabulary
#
# The built-in kinds and domains ship as packs (`vocabulary/packs/core/
# source-kinds.yaml` and `domains.yaml`). They are a useful default, never the
# permitted set.
# --------------------------------------------------------------------------
def _pack_definitions(name: str) -> tuple[Definition, ...]:
    return tuple(
        Definition(
            key=entry.key,
            label=entry.label,
            path_label=str(entry.attributes["path_label"]),
            description=entry.description,
            aliases=entry.aliases,
            status=entry.status,
            builtin=True,
            requires_url=bool(entry.attributes.get("requires_url", False)),
            reserved_path=bool(entry.attributes.get("reserved_path", False)),
            working_context=bool(entry.attributes.get("working_context", False)),
            unchosen=bool(entry.attributes.get("unchosen", False)),
            parent=entry.parent,
        )
        for entry in vocabulary_registry.pack_entries(name)
    )


@lru_cache(maxsize=1)
def builtin_kinds() -> Mapping[str, Definition]:
    return MappingProxyType({item.key: item for item in _pack_definitions("source-kinds.yaml")})


@lru_cache(maxsize=1)
def builtin_domains() -> Mapping[str, Definition]:
    return MappingProxyType({item.key: item for item in _pack_definitions("domains.yaml")})


def unchosen_kinds() -> frozenset[str]:
    """The keys of the shipped kinds with `unchosen`: a source under one still needs a kind."""
    return frozenset(item.key for item in builtin_kinds().values() if item.unchosen)


def open_kind() -> str:
    """The kind of a source whose kind nobody has named yet: the shipped `unchosen` kind that is active."""
    return next(item.key for item in builtin_kinds().values() if item.unchosen and item.status == "active")


def reserved_path_kinds() -> frozenset[str]:
    """The keys of the shipped kinds with `reserved_path`: only the server files them."""
    return frozenset(item.key for item in builtin_kinds().values() if item.reserved_path)


def reserved_path_labels() -> frozenset[str]:
    """The casefolded `Sources/` folder names that shipped kinds with `reserved_path` own."""
    return frozenset(
        item.path_label.casefold() for item in builtin_kinds().values() if item.reserved_path
    )


def working_context_path_labels() -> frozenset[str]:
    """The `Sources/` folder names of the shipped kinds whose pages are working context."""
    return frozenset(item.path_label for item in builtin_kinds().values() if item.working_context)


#: The folder of the kind a conversation recap is filed under (`EPISODE_KIND`), from its pack entry.
EPISODE_PATH_LABEL = builtin_kinds()[EPISODE_KIND].path_label


def _alias_table(definitions: Iterable[Definition]) -> dict[str, str]:
    table: dict[str, str] = {}
    for definition in definitions:
        for alias in definition.aliases:
            table[alias] = definition.key
    return table


@lru_cache(maxsize=1)
def _builtin_kind_aliases() -> Mapping[str, str]:
    return MappingProxyType(_alias_table(builtin_kinds().values()))


@lru_cache(maxsize=1)
def _builtin_domain_aliases() -> Mapping[str, str]:
    return MappingProxyType(_alias_table(builtin_domains().values()))


# --------------------------------------------------------------------------
# Normalization
# --------------------------------------------------------------------------
def normalize(raw: object, *, axis: str = "value") -> str:
    """Return the canonical key for `raw`, or raise `InvalidTaxonomyValue`.

    NFKC-fold, then run the value through the same slugifier the vault already
    uses for filenames, then require the result to match `_KEY_RE`. That single
    gate is what eliminates traversal segments, absolute and drive-qualified
    paths, network shares, embedded separators, dot segments, trailing dots and
    spaces, control characters, and pathological Unicode — none of them can
    survive it, so none can reach a path segment.
    """
    if not isinstance(raw, str):
        raise InvalidTaxonomyValue(axis, raw, "must be a string")
    folded = unicode_forms.normalize("NFKC", raw).strip()
    if not folded:
        raise InvalidTaxonomyValue(axis, raw, "is empty")
    # `word_boundary` is off here: truncating a canonical identifier at a word
    # boundary would silently produce a *different* key. Over-length is refused
    # below instead, so the caller learns rather than being surprised.
    key = _slugify(folded, max_length=0, lowercase=True)
    if not key:
        raise InvalidTaxonomyValue(
            axis, raw, "contains no characters usable in a canonical key"
        )
    if len(key) > MAX_KEY_LENGTH:
        raise InvalidTaxonomyValue(
            axis,
            raw,
            f"normalizes to {len(key)} characters, over the "
            f"{MAX_KEY_LENGTH}-character canonical-key limit",
        )
    if not _KEY_RE.fullmatch(key):
        raise InvalidTaxonomyValue(
            axis, raw, f"normalizes to {key!r}, which does not match {_KEY_RE.pattern}"
        )
    if key in _RESERVED_DEVICE_NAMES:
        raise InvalidTaxonomyValue(
            axis,
            raw,
            f"normalizes to {key!r}, a filesystem-reserved device name that "
            f"cannot be used as a directory. Choose a more specific key",
        )
    return key


def is_canonical_key(value: object) -> bool:
    """Whether `value` already is a canonical key, without normalizing it."""
    return isinstance(value, str) and _KEY_RE.fullmatch(value) is not None


def _validate_path_label(axis: str, key: str, label: str) -> str:
    """Accept a registry-declared path segment only if it is a safe directory name."""
    cleaned = unicode_forms.normalize("NFKC", str(label)).strip().strip(".")
    if not cleaned:
        raise InvalidTaxonomyValue(axis, label, f"path_label for {key!r} is empty")
    if any(char in cleaned for char in '<>:"/\\|?*') or any(
        ord(char) < 32 for char in cleaned
    ):
        raise InvalidTaxonomyValue(
            axis, label, f"path_label for {key!r} contains a reserved character"
        )
    if cleaned.split(".")[0].casefold() in _RESERVED_DEVICE_NAMES:
        raise InvalidTaxonomyValue(
            axis, label, f"path_label for {key!r} is a reserved device name"
        )
    return cleaned


def derive_label(key: str) -> str:
    """`marine-biology` -> `Marine biology`. Display, never a path segment."""
    words = key.split("-")
    return " ".join([words[0].capitalize(), *words[1:]])


def derive_path_label(key: str) -> str:
    """`marine-biology` -> `Marine Biology`, reusing the project-key convention."""
    return _title_case_slug(key)


# --------------------------------------------------------------------------
# Registry
# --------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class SourceTaxonomy:
    """A snapshot of both axes: built-ins overlaid by the vault registry."""

    schema_version: int = SCHEMA_VERSION
    kinds: Mapping[str, Definition] = field(default_factory=dict)
    domains: Mapping[str, Definition] = field(default_factory=dict)
    kind_aliases: Mapping[str, str] = field(default_factory=dict)
    domain_aliases: Mapping[str, str] = field(default_factory=dict)
    findings: tuple[str, ...] = ()
    #: False when the overlay could not be parsed, so this is the built-ins alone and an
    #: owner's row may be missing.
    readable: bool = True
    #: Domain keys whose row holds a saving value that cannot be read: a row of the wrong
    #: shape or a `proactive_capture` that is not one of the closed range. `capture_scopes`
    #: resolves each to ask-first.
    unreadable_domains: frozenset[str] = frozenset()
    #: Values derived from this snapshot, kept with it. A copy made by `replace` shares the
    #: dict, and a new snapshot starts empty, so an entry is never read after the overlay
    #: changed.
    derived: dict[str, Any] = field(default_factory=dict, compare=False, repr=False)
    selected_spec: vocabulary_registry.RegistrySpec | None = field(
        default=None, compare=False, repr=False
    )

    def __post_init__(self) -> None:
        for name in ("kinds", "domains", "kind_aliases", "domain_aliases"):
            object.__setattr__(
                self, name, MappingProxyType(dict(getattr(self, name)))
            )
        object.__setattr__(self, "findings", tuple(self.findings))

    # -- resolution --------------------------------------------------------
    def resolve_kind(self, raw: object, held: str | None = None) -> Resolution:
        """Resolve a source kind. A word is never refused for being close to a known key.

        The plural of a kind that a person added, and what can only be a slip of one shipped kind, are that kind, and the
        resolution says from which word (`word_match.meant_word`). Any other near word, such as
        `recipe` beside `receipt`, is a new kind, and the close one is on the resolution.

        `held` is the kind of a source that a caller corrects. A word that reads as that kind stays as it was sent,
        because the caller sends it to say that the reading was wrong.
        """
        resolution = self._resolve(
            "source_kind", raw, self.kinds, self.kind_aliases
        )
        if resolution.status != "unregistered":
            return resolution
        # The server files a reserved kind by itself, and an unchosen one says nothing, so neither is read from a slip.
        spellings = {
            spelling: key for spelling, key in word_match.known(self.kinds, self.kind_aliases).items()
            if key in self.kinds and not self.kinds[key].reserved_path and not self.kinds[key].unchosen
        }
        # The privacy label of every private kind near the word is kept, by a wider measure, so no slip files it as open.
        private = [key for key in word_match.near_words(resolution.key, spellings, widely=True)
                   if self.kinds[key].sensitivity]
        meant = word_match.other_form(resolution.key, spellings)
        if meant is None:
            slip = word_match.typed_slip(resolution.key, spellings, core_taxonomy().kinds)
            meant = slip if not any(key != slip for key in private) else None
        if meant is not None and meant != held:
            read = self._resolve("source_kind", meant, self.kinds, self.kind_aliases)
            return replace(read, raw=resolution.raw, slip_from=resolution.key)
        if near := word_match.near_words(resolution.key, spellings) or private:
            labels = tuple(dict.fromkeys(label for key in private for label in self.kinds[key].sensitivity))
            return replace(resolution, close_match=near[0], close_sensitivity=labels)
        return resolution

    def kinds_give_labels(self) -> bool:
        """Whether a kind that a capture can name gives its sources a privacy label."""
        return any(kind.sensitivity for kind in self.kinds.values() if not kind.unchosen and not kind.reserved_path)

    def resolve_domain(self, raw: object) -> Resolution:
        """Resolve a subject domain by the rule of `resolve_kind`, where only a slip of a shipped one is read.

        Near domains are often distinct real words, `wealth` beside `health` or `customs` beside a person's `custom`, so
        a near word stays a new domain and the close one is reported on the resolution, for a warning.
        """
        resolution = self._resolve("domain", raw, self.domains, self.domain_aliases)
        if resolution.status == "unregistered":
            spellings = word_match.known(self.domains, self.domain_aliases)
            if (slip := word_match.typed_slip(resolution.key, spellings, core_taxonomy().domains)) is not None:
                read = self._resolve("domain", slip, self.domains, self.domain_aliases)
                return replace(read, raw=resolution.raw, slip_from=resolution.key)
            if near := word_match.near_words(resolution.key, spellings):
                return replace(resolution, close_match=near[0])
        return resolution

    def resolve_kind_for_write(self, raw: object, vault_root: Path, held: str | None = None) -> Resolution:
        """`resolve_kind` for a writer: it never files a source under a deprecated kind.

        A new kind is refused when an access rule tells its folder from that of a known kind that is close: a slip must
        not file a source outside its rule (`KindTypoError`).
        """
        resolution = self._for_write(self.resolve_kind(raw, held), self.kinds, self.kind_aliases)
        # A retired kind without a successor is unregistered here too, and the vault holds it: it is no slip.
        if resolution.status == "unregistered" and resolution.key not in self.kinds:
            from .governance import membership

            above = (managed_root(vault_root) / SOURCES_ROOT).relative_to(vault_root).as_posix()
            spellings = word_match.known(self.kinds, self.kind_aliases)
            for close in word_match.near_words(resolution.key, spellings, widely=True):
                if close not in self.kinds:
                    continue
                folders = (f"{above}/{self.kinds[close].path_label}/", f"{above}/{resolution.path_label}/")
                if membership.told_apart(vault_root, [folders]):
                    raise KindTypoError(resolution.key, close)
        return resolution

    def resolve_domain_for_write(self, raw: object) -> Resolution:
        """`resolve_domain` for a writer: it never files a source under a deprecated domain."""
        return self._for_write(self.resolve_domain(raw), self.domains, self.domain_aliases)

    def _for_write(
        self,
        resolution: Resolution,
        definitions: Mapping[str, Definition],
        aliases: Mapping[str, str],
    ) -> Resolution:
        """A writer takes a deprecated key's active replacement, or records the value as
        unregistered when the key has none. Readers keep resolving the deprecated key, because
        pages still carry it.

        An unregistered value keeps the key's stored label, folder and attributes, so a new
        capture lands beside the pages that already carry the key.
        """
        if resolution.status != "deprecated":
            return resolution
        seen = {resolution.key}
        current = resolution
        while current.status == "deprecated":
            target = current.replaced_by
            if target is not None:
                target = aliases.get(target, target)
            if target is None or target in seen or target not in definitions:
                return replace(
                    resolution,
                    status="unregistered",
                    replaced_by=None,
                    deprecated_from=resolution.key,
                )
            seen.add(target)
            current = self._resolve(resolution.axis, target, definitions, aliases)
        return replace(current, raw=resolution.raw, deprecated_from=resolution.key)

    def domain_ancestors(self, key: str) -> tuple[str, ...]:
        """The domains above `key`, nearest first. The one resolver for a domain's parent chain.

        A deprecated parent is replaced by its `replaced_by` when it has one. The walk stops at an
        unknown key or a repeat, so a registry that was hand-edited into a cycle cannot loop it.
        """
        ancestors: list[str] = []
        current = self.domains.get(key)
        while current is not None and current.parent is not None:
            parent = self.domains.get(current.parent)
            deprecated = parent is not None and parent.status == "deprecated"
            replacement = parent.replaced_by if deprecated and parent is not None else None
            if replacement is not None and replacement in self.domains:
                parent = self.domains[replacement]
            if parent is None or parent.key == key or parent.key in ancestors:
                break
            ancestors.append(parent.key)
            current = parent
        return tuple(ancestors)

    def _resolve(
        self,
        axis: str,
        raw: object,
        definitions: Mapping[str, Definition],
        aliases: Mapping[str, str],
    ) -> Resolution:
        key = normalize(raw, axis=axis)
        canonical = aliases.get(key, key)
        definition = definitions.get(canonical)
        if definition is None:
            core = core_taxonomy()
            shipped = (word_match.known(core.domains, core.domain_aliases) if axis == "domain"
                       else word_match.known(core.kinds, core.kind_aliases))
            if same := word_match.same_word(key, word_match.known(definitions, aliases), shipped):
                canonical, definition = same, definitions.get(same)
        if definition is None:
            # Open vocabulary: an unknown but safe key is accepted as itself.
            return Resolution(
                axis=axis,
                raw=str(raw),
                key=key,
                label=derive_label(key),
                path_label=derive_path_label(key),
                status="unregistered",
                selected_spec=self.selected_spec,
            )
        if definition.status == "deprecated":
            status = "deprecated"
        elif canonical != key:
            status = "alias"
        elif definition.builtin:
            status = "builtin"
        else:
            status = "registered"
        return Resolution(
            axis=axis,
            raw=str(raw),
            key=canonical,
            label=definition.label,
            path_label=definition.path_label,
            status=status,
            definition=definition,
            replaced_by=definition.replaced_by,
            selected_spec=self.selected_spec,
        )

    # -- browsing ----------------------------------------------------------
    def kind_for_path_label(self, segment: str) -> Definition | None:
        wanted = segment.casefold()
        for definition in self.kinds.values():
            if definition.path_label.casefold() == wanted:
                return definition
        return None

    def category_description(self, segment: str) -> str:
        """Description for a top-level `Sources/<segment>/` folder."""
        definition = self.kind_for_path_label(segment)
        if definition is not None and definition.description:
            return definition.description
        return _GENERIC_CATEGORY_DESCRIPTION

    def category_descriptions(self) -> dict[str, str]:
        """`{path_label: description}` for every kind that declares one."""
        return {
            definition.path_label: definition.description
            for definition in sorted(self.kinds.values(), key=lambda item: item.key)
            if definition.description
        }


def registry_path(vault_root: Path) -> Path:
    from . import layout  # imported here: `layout` imports modules that import this module

    return Path(vault_root) / layout.schema_relpath(Path(vault_root), _REGISTRY_FILENAME)


def core_taxonomy() -> SourceTaxonomy:
    """Built-ins only — the vocabulary before any vault registry is read."""
    return SourceTaxonomy(
        kinds=dict(builtin_kinds()),
        domains=dict(builtin_domains()),
        kind_aliases=dict(_builtin_kind_aliases()),
        domain_aliases=dict(_builtin_domain_aliases()),
    )


def load_taxonomy(vault_root: Path, *, registry_scope: str | None = None) -> SourceTaxonomy:
    """Read the vault registry and overlay it on the built-ins.

    Never raises on a malformed file: the built-ins alone are a working
    vocabulary, so a broken registry degrades to defaults with a finding rather
    than refusing every capture. Read and cached through the vocabulary loader.
    """
    selected = None
    try:
        from .vocabulary import instances

        selected = instances.select(Path(vault_root), KIND_SPEC, registry_scope)
        return replace(
            vocabulary_registry.load(selected, Path(vault_root)).typed, selected_spec=selected
        )
    except OSError as exc:
        path = registry_path(vault_root)
        log.warning("%s unreadable (%s); using built-in source taxonomy", path, exc)
        return replace(_unreadable(exc), selected_spec=selected)


def _unreadable(exc: Exception) -> SourceTaxonomy:
    return SourceTaxonomy(
        kinds=dict(builtin_kinds()),
        domains=dict(builtin_domains()),
        kind_aliases=dict(_builtin_kind_aliases()),
        domain_aliases=dict(_builtin_domain_aliases()),
        findings=(f"{_REGISTRY_FILENAME} is unreadable: {exc}",),
        readable=False,
    )


def clear_cache() -> None:
    """Drop every vault's cached source-taxonomy snapshot."""
    vocabulary_registry.invalidate_registry(KIND_SPEC.name)
    vocabulary_registry.invalidate_registry(DOMAIN_SPEC.name)


def _parse_overlay_text(text: str | None) -> SourceTaxonomy:
    if text is None:
        return core_taxonomy()
    try:
        data = bounded_yaml.safe_load(text) or {}
    except yaml.YAMLError as exc:
        log.warning("%s unreadable (%s); using built-in source taxonomy", _REGISTRY_FILENAME, exc)
        return _unreadable(exc)
    return taxonomy_from_data(data)


def taxonomy_from_data(data: object, *, governed: bool = False) -> SourceTaxonomy:
    findings: list[str] = []
    if not isinstance(data, dict):
        return SourceTaxonomy(
            kinds=dict(builtin_kinds()),
            domains=dict(builtin_domains()),
            kind_aliases=dict(_builtin_kind_aliases()),
            domain_aliases=dict(_builtin_domain_aliases()),
            findings=(f"{_REGISTRY_FILENAME} is not a mapping",),
            readable=False,
        )
    kinds = _merge_section(
        "source_kind", builtin_kinds(), data.get(_KIND_SECTION), findings
    )
    unread: set[str] = set()
    domains = _merge_section(
        "domain", builtin_domains(), data.get(_DOMAIN_SECTION), findings, unread
    )
    domains = _validate_parents(domains, findings)
    _report_segment_collisions("source_kind", kinds, findings)
    _report_segment_collisions("domain", domains, findings)
    if governed:
        for axis, definitions in (("source_kind", kinds), ("domain", domains)):
            tokens = {key: key for key in definitions}
            for definition in definitions.values():
                for alias in definition.aliases:
                    owner = tokens.setdefault(alias, definition.key)
                    if owner != definition.key:
                        findings.append(
                            f"{axis} alias {alias!r} names both {owner!r} and {definition.key!r}"
                        )
    section = data.get(_DOMAIN_SECTION)
    return SourceTaxonomy(
        kinds=kinds,
        domains=domains,
        kind_aliases=_alias_table(kinds.values()),
        domain_aliases=_alias_table(domains.values()),
        findings=tuple(findings),
        # A domains section that is not a mapping may hold any owner's value, so nothing in it
        # can be told apart.
        readable=section is None or isinstance(section, dict),
        unreadable_domains=frozenset(unread),
    )


def _merge_section(
    axis: str,
    builtins: Mapping[str, Definition],
    section: object,
    findings: list[str],
    unread: set[str] | None = None,
) -> dict[str, Definition]:
    """Overlay one axis's rows on the built-ins.

    `unread` collects each domain row that holds a value it cannot read.
    """
    merged = dict(builtins)
    unread = set() if unread is None else unread
    if section is None:
        return merged
    if not isinstance(section, dict):
        findings.append(f"{axis} section is not a mapping; ignored")
        return merged
    for raw_key, entry in section.items():
        try:
            key = normalize(raw_key, axis=axis)
        except TaxonomyError as exc:
            findings.append(str(exc))
            continue
        if isinstance(entry, str):
            entry = {"label": entry}
        if entry is None:
            entry = {}
        if not isinstance(entry, dict):
            findings.append(f"{axis} {key!r} entry is not a mapping; ignored")
            if axis == "domain":
                unread.add(key)  # a row of the wrong shape may have held the owner's value
            continue
        existing = merged.get(key)
        try:
            merged[key] = _definition_from_entry(axis, key, entry, existing, findings, unread)
        except TaxonomyError as exc:
            findings.append(str(exc))
            if axis == "domain" and "proactive_capture" in entry:
                unread.add(key)  # the row is dropped whole, and its value with it
    return merged


def _validate_parents(
    domains: Mapping[str, Definition], findings: list[str]
) -> dict[str, Definition]:
    """Drop a parent that names no registered domain or that closes a cycle, and say which.

    The read stays lenient: an entry with a bad parent is a root, so no resolver loops or serves a
    stranger.
    """
    valid = dict(domains)
    for key, definition in sorted(domains.items()):
        if definition.parent is not None and definition.parent not in domains:
            findings.append(
                f"domain {key!r} has parent {definition.parent!r}, which is not a registered "
                f"domain; register {definition.parent!r} or remove the parent of {key!r}"
            )
            valid[key] = replace(definition, parent=None)
    cycled: set[str] = set()
    for key in sorted(valid):
        chain = [key]
        while (parent := valid[chain[-1]].parent) is not None and parent not in chain:
            chain.append(parent)
        if parent == key and key not in cycled:
            cycled.update(chain)
            findings.append(
                f"the parents of domains {', '.join(repr(item) for item in chain)} form a cycle; "
                f"remove the parent of one of them"
            )
    return {
        key: replace(definition, parent=None) if key in cycled else definition
        for key, definition in valid.items()
    }


def _definition_from_entry(
    axis: str,
    key: str,
    entry: Mapping[str, object],
    existing: Definition | None,
    findings: list[str],
    unread: set[str],
) -> Definition:
    label = str(entry.get("label") or "").strip()
    if not label:
        label = existing.label if existing else derive_label(key)
    raw_segment = entry.get("path_label")
    if raw_segment:
        path_label = _validate_path_label(axis, key, str(raw_segment))
    elif existing is not None:
        path_label = existing.path_label
    else:
        path_label = derive_path_label(key)
    if axis == "source_kind":
        reserved_owner = next(
            (
                item.key
                for item in builtin_kinds().values()
                if item.reserved_path and item.path_label.casefold() == path_label.casefold()
            ),
            None,
        )
        shipped = builtin_kinds().get(key)
        shipped_reserved = bool(shipped and shipped.reserved_path)
        if reserved_owner != key and (reserved_owner is not None or shipped_reserved):
            owner = builtin_kinds()[reserved_owner or key]
            raise TaxonomyError(
                f"{axis} {key!r} cannot use path_label {path_label!r}: "
                f"Sources/{owner.path_label}/ is reserved for the {owner.key!r} kind"
            )
    status = str(entry.get("status") or "active").strip().casefold()
    if status not in _STATUSES:
        findings.append(f"{axis} {key!r} has unknown status {status!r}; using active")
        status = "active"
    aliases: list[str] = []
    for candidate in _string_list(entry.get("aliases")):
        try:
            aliases.append(normalize(candidate, axis=f"{axis} alias"))
        except TaxonomyError as exc:
            findings.append(str(exc))
    if existing is not None:
        aliases.extend(existing.aliases)
    description = str(entry.get("description") or "").strip() or (
        existing.description if existing else ""
    )
    requires_url = entry.get("requires_url")
    if requires_url is None:
        requires_url = bool(existing.requires_url) if existing else False
    sensitivity = existing.sensitivity if existing else ()
    if axis == "source_kind" and "sensitivity" in entry:
        declared = _string_list(entry["sensitivity"])
        sensitivity = tuple(dict.fromkeys(item.strip() for item in declared))
    parent = existing.parent if existing else None
    if axis == "domain" and entry.get("parent"):
        try:
            parent = normalize(entry["parent"], axis="domain")
        except TaxonomyError as exc:
            findings.append(f"domain {key!r} parent is ignored: {exc}")
    proactive_capture = existing.proactive_capture if existing else None
    if axis == "domain" and "proactive_capture" in entry:
        stated = entry["proactive_capture"]
        if stated is None:
            proactive_capture = None
        elif str(stated).strip() in envelope.RANGES["proactive_capture"]:
            proactive_capture = str(stated).strip()
        else:
            findings.append(
                f"domain {key!r} proactive_capture is ignored: {stated!r} is not one of "
                f"{', '.join(envelope.RANGES['proactive_capture'])}"
            )
            # YAML 1.1 reads an unquoted off as false: the value is the owner's, so it asks
            # first, not silent.
            unread.add(key)
    return Definition(
        key=key,
        label=label,
        path_label=path_label,
        description=description,
        aliases=tuple(dict.fromkeys(alias for alias in aliases if alias != key)),
        status=status,
        replaced_by=(str(entry.get("replaced_by")).strip() or None)
        if entry.get("replaced_by")
        else (existing.replaced_by if existing else None),
        builtin=bool(existing.builtin) if existing else False,
        requires_url=bool(requires_url),
        reserved_path=bool(existing.reserved_path) if existing else False,
        working_context=bool(existing.working_context) if existing else False,
        unchosen=bool(existing.unchosen) if existing else False,
        sensitivity=sensitivity,
        parent=parent,
        proactive_capture=proactive_capture,
    )


def _string_list(value: object) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, (list, tuple)):
        return [str(item) for item in value if str(item).strip()]
    return []


def _report_segment_collisions(
    axis: str, definitions: Mapping[str, Definition], findings: list[str]
) -> None:
    seen: dict[str, str] = {}
    for key in sorted(definitions):
        segment = definitions[key].path_label.casefold()
        if segment in seen and seen[segment] != key:
            findings.append(
                f"{axis} {key!r} and {seen[segment]!r} both project to "
                f"{definitions[key].path_label!r}"
            )
            continue
        seen.setdefault(segment, key)


# --------------------------------------------------------------------------
# Projection
# --------------------------------------------------------------------------
def source_segments(
    kind: Resolution, domain: Resolution | None = None, *, layout: Layout | str | None = None
) -> tuple[str, ...]:
    """`Sources/<Kind>[/<Domain>]` as path segments.

    Every segment comes from a `Resolution`, whose `path_label` is either a
    registry value already checked by `_validate_path_label` or one derived from
    a key that matched `_KEY_RE`. Raw caller input never reaches here.

    A `root` vault files a source by its kind alone: the domain is frontmatter there, so
    correcting it moves no file (decision O1). `nested`, which `layout=None` means, keeps the
    folder.
    """
    segments = [SOURCES_ROOT, kind.path_label]
    if domain is not None and not (layout is not None and Layout(layout) is Layout.ROOT):
        segments.append(domain.path_label)
    depth = len(segments) - 1
    if depth > MAX_PROJECTION_DEPTH:  # pragma: no cover - structural guard
        raise TaxonomyError(
            f"source projection depth {depth} exceeds {MAX_PROJECTION_DEPTH}"
        )
    return tuple(segments)


def source_directory(
    vault_root: Path, kind: Resolution, domain: Resolution | None = None
) -> Path:
    """Absolute destination directory for a capture with this classification."""
    from . import layout  # imported here: `layout` imports modules that import this module

    lay = layout.of(Path(vault_root))
    segments = source_segments(kind, domain, layout=lay)
    return managed_root(Path(vault_root), layout=lay).joinpath(*segments)


# --------------------------------------------------------------------------
# Registration
# --------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class TaxonomyIntroduction:
    axis: str
    key: str
    label: str
    path_label: str
    sensitivity: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class TaxonomyPlan:
    taxonomy: SourceTaxonomy
    introductions: tuple[TaxonomyIntroduction, ...] = ()
    writes: tuple[PlannedWrite, ...] = ()
    #: The registry text the writes were planned against; None when the
    #: registry did not exist. Meaningful only when there are writes.
    source_text: str | None = None
    #: The kept version of the replaced registry, when there are writes.
    version: str | None = None
    selected_spec: vocabulary_registry.RegistrySpec | None = None

    def recheck_bindings(self, root: Path) -> None:
        if self.selected_spec is not None:
            from .vocabulary import instances

            instances.recheck(root, self.selected_spec)

    @property
    def introduced_keys(self) -> tuple[str, ...]:
        return tuple(item.key for item in self.introductions)

    def added(self) -> dict[str, list[str]]:
        """Introduced keys per registry name (`source-kinds`, `domains`)."""
        out: dict[str, list[str]] = {}
        for item in self.introductions:
            out.setdefault(_spec_for_axis(item.axis).name, []).append(item.key)
        return out

    def receipt(self) -> list[str]:
        """One `vocabulary_receipt` line per key this write registered."""
        if self.version is None:
            return []
        from .vocabulary import contract as vocabulary_contract

        return vocabulary_contract.first_use_lines(self.added(), self.version)

    def record_promotions(self, root: Path) -> None:
        """Record the keys this plan registered, as a registry save does. Call it once the
        plan's writes have committed."""
        if not self.writes or self.version is None or self.selected_spec is None:
            return
        from . import promotions

        rendered = self.writes[0].content
        for axis in dict.fromkeys(item.axis for item in self.introductions):
            spec = _spec_for_axis(axis)
            # The two axes share one file; the selected binding decides where it lives.
            spec = replace(
                spec,
                instance_id=self.selected_spec.instance_id,
                binding_revision=self.selected_spec.binding_revision,
                overlay=self.selected_spec.overlay,
                stem=self.selected_spec.stem,
            )
            added = tuple(item.key for item in self.introductions if item.axis == axis)
            promotions.record_registry(root, spec, added, rendered, version=self.version)


_BOOTSTRAP_HEADER = f"""\
# Source-taxonomy vocabulary for captured sources.
#
# Two independent axes: `{_KIND_SECTION}` is what an artifact IS, `{_DOMAIN_SECTION}`
# is what it is ABOUT. Both are OPEN — any slug-shaped key is accepted and
# auto-registers here on first use. Evermatter ships useful defaults in code; this
# file records what your vault added, and lets you override how any key is
# displayed or where it is filed.
#
# Per entry: label (display), path_label (the Sources/ directory segment),
# description, aliases, status (active|deprecated), replaced_by, requires_url, and for a kind
# `sensitivity`: the sensitivity class keys a capture of that kind takes when it declares none.
schema_version: {SCHEMA_VERSION}
{_KIND_SECTION}: {{}}
{_DOMAIN_SECTION}: {{}}
"""


def plan_registrations(
    vault_root: Path,
    *,
    kind: Resolution | None = None,
    domain: Resolution | None = None,
    domains: Iterable[Resolution] = (),
) -> TaxonomyPlan:
    """Plan a folded registry update for any unregistered resolution.

    Returns an empty plan when nothing new is used, so the common case adds no
    write at all. When something is new the returned `PlannedWrite` is folded
    into the caller's existing atomic batch, exactly as `plan_project_keys`
    does, so a capture and its vocabulary land together or not at all.

    `domains` adds more domain resolutions beside `domain`, so a write that
    names several topics registers every new one in this one plan. Two new
    domains that would share a directory segment refuse as a collision, the
    same refusal two separate captures would meet.
    """
    root = Path(vault_root)
    used = (kind, domain, *domains)
    pending = [
        resolution
        for resolution in used
        if resolution is not None and resolution.status == "unregistered"
    ]
    from .vocabulary import instances

    # Resolutions retain the first consumed binding; planning must never repin them.
    observed = [resolution.selected_spec for resolution in used
                if resolution is not None and resolution.selected_spec is not None]
    selected = observed[0] if observed else instances.select(root, KIND_SPEC)
    for previous in observed:
        instances.recheck(root, previous)
        if (
            previous.instance_id,
            previous.binding_revision,
            previous.stem,
            previous.overlay(root),
        ) != (
            selected.instance_id,
            selected.binding_revision,
            selected.stem,
            selected.overlay(root),
        ):
            raise vocabulary_registry.RegistryError(
                "REGISTRY_UNAVAILABLE: taxonomy resolutions have different bindings"
            )
    if not pending:
        taxonomy = replace(vocabulary_registry.load(selected, root).typed, selected_spec=selected)
        return TaxonomyPlan(taxonomy, selected_spec=selected)

    instances.select(root, KIND_SPEC, selected.instance_id, authoring=True)
    spec = selected
    instances.recheck(root, spec)
    path = spec.overlay(root)
    try:
        text, guard = read_guarded_text(root, path)
        path_exists = True
        vocabulary_registry.require_readable(path.name, text)
    except FileNotFoundError:
        text = _BOOTSTRAP_HEADER
        guard = PathGuard.capture(
            root, path.relative_to(root).as_posix(), leaf_policy="absent"
        )
        path_exists = False
    # The guarded text decides what is new and is what the new entries join: one read for both.
    taxonomy = replace(spec.adapter.parse(text, vocabulary_registry.content_hash(text)), selected_spec=spec)

    introductions: list[TaxonomyIntroduction] = []
    definitions = {"source_kind": dict(taxonomy.kinds), "domain": dict(taxonomy.domains)}
    for resolution in pending:
        axis = resolution.axis
        known = definitions[axis]
        if resolution.key in known:
            continue
        _refuse_segment_collision(axis, resolution, known)
        introductions.append(
            TaxonomyIntroduction(
                axis=axis,
                key=resolution.key,
                label=resolution.label,
                path_label=resolution.path_label,
                sensitivity=resolution.close_sensitivity,
            )
        )
        known[resolution.key] = Definition(
            key=resolution.key,
            label=resolution.label,
            path_label=resolution.path_label,
            sensitivity=resolution.close_sensitivity,
        )

    if not introductions:
        return TaxonomyPlan(taxonomy, selected_spec=spec)

    updated = _append_introductions(text, introductions)
    write = PlannedWrite(
        path,
        updated,
        create_only=not path_exists,
        guard=guard,
    )
    # The capture's batch also keeps the replaced registry, so bootstrap can
    # mark the keys new and the owner can restore the version before them.
    from . import registry_history

    plan = TaxonomyPlan(taxonomy, introductions=tuple(introductions))
    version, kept = registry_history.plan_snapshot(
        root,
        path=path,
        stem=spec.stem,
        previous=text if path_exists else None,
        operation="auto-register",
        before_hash=(
            vocabulary_registry.content_hash(text)
            if path_exists
            else vocabulary_registry.NO_OVERLAY_HASH
        ),
        after_hash=vocabulary_registry.content_hash(updated),
        rendered=updated,
        added=plan.added(),
    )
    return TaxonomyPlan(
        taxonomy=SourceTaxonomy(
            kinds=definitions["source_kind"],
            domains=definitions["domain"],
            kind_aliases=_alias_table(definitions["source_kind"].values()),
            domain_aliases=_alias_table(definitions["domain"].values()),
            findings=taxonomy.findings,
            selected_spec=spec,
        ),
        introductions=tuple(introductions),
        writes=(write, kept),
        source_text=text if path_exists else None,
        version=version,
        selected_spec=spec,
    )


def _refuse_segment_collision(
    axis: str, resolution: Resolution, known: Mapping[str, Definition]
) -> None:
    wanted = resolution.path_label.casefold()
    for key in sorted(known):
        if key != resolution.key and known[key].path_label.casefold() == wanted:
            raise TaxonomyCollisionError(
                axis, resolution.key, key, resolution.path_label
            )


def _append_introductions(
    text: str, introductions: Iterable[TaxonomyIntroduction]
) -> str:
    """Insert entries under their axis heading, keeping the file readable.

    An empty `{}` placeholder heading is rewritten to a block heading the first
    time that axis gains an entry.
    """
    for introduction in introductions:
        section = (
            _KIND_SECTION if introduction.axis == "source_kind" else _DOMAIN_SECTION
        )
        entry = (
            "# auto-registered by evermatter",
            f"{yaml_scalar(introduction.key)}:",
            f"  label: {yaml_scalar(introduction.label)}",
            f"  path_label: {yaml_scalar(introduction.path_label)}",
            *((f"  sensitivity: [{', '.join(map(yaml_scalar, introduction.sensitivity))}]",) if introduction.sensitivity else ()),
        )
        text = _insert_in_section(text, section, entry)
    return text


def _insert_in_section(text: str, section: str, entry: Sequence[str]) -> str:
    """Add `entry` under the top-level `section` key and keep the rest of the file.

    The YAML parser locates the key: a text search cannot tell it from the
    commented example in the file header, or from a heading that carries a
    trailing comment, and a missed match would append a second `section:` key
    that silently replaces the owner's entries. Comments, the line ending and
    the entries' indent are kept.
    """
    newline = "\r\n" if "\r\n" in text else "\n"

    def block(indent: int) -> str:
        return "".join(f"{' ' * indent}{line}{newline}" for line in entry)

    try:
        root = bounded_yaml.compose(text)
    except yaml.YAMLError as exc:
        raise vocabulary_registry.RegistryError(
            f"INVALID_REGISTRY_OVERLAY: {_REGISTRY_FILENAME} does not parse; fix it or "
            f"restore a kept version ({exc})"
        ) from exc
    if root is not None and (not isinstance(root, yaml.MappingNode) or root.flow_style):
        raise vocabulary_registry.RegistryError(
            f"INVALID_REGISTRY_OVERLAY: {_REGISTRY_FILENAME} is not a block mapping; "
            "fix it or restore a kept version"
        )
    # The last duplicate key wins, as it does when the file is loaded.
    value = None
    if root is not None:
        value = next((node for key, node in reversed(root.value) if key.value == section), None)
    if value is None:
        separator = "" if text.endswith("\n") or not text else newline
        return f"{text}{separator}{section}:{newline}{block(2)}"

    start, end = value.start_mark.index, value.end_mark.index
    placeholder = (
        isinstance(value, yaml.MappingNode) and value.flow_style and not value.value
    ) or (isinstance(value, yaml.ScalarNode) and value.tag == _YAML_NULL_TAG)
    if placeholder:
        # `section: {}` or a bare `section:` becomes a block heading. The entry goes
        # on the next line and the heading line keeps its trailing comment.
        while start > 0 and text[start - 1] in " \t":
            start -= 1
        line_end = text.find("\n", end)
        line_end = len(text) if line_end == -1 else line_end + 1
        rest = text[end:line_end]
        if not rest.endswith("\n"):
            rest += newline
        return f"{text[:start]}{rest}{block(2)}{text[line_end:]}"
    if isinstance(value, yaml.MappingNode) and not value.flow_style:
        first = value.start_mark
        line_start = first.index - first.column
        return text[:line_start] + block(first.column) + text[line_start:]
    raise vocabulary_registry.RegistryError(
        f"INVALID_REGISTRY_OVERLAY: `{section}` in {_REGISTRY_FILENAME} is not a block "
        f"mapping; write `{section}:` followed by indented entries so Evermatter can add to "
        "it and keep your comments"
    )


def register(
    vault_root: Path,
    *,
    kind: str | None = None,
    domain: str | None = None,
) -> tuple[TaxonomyIntroduction, ...]:
    """Resolve and persist vocabulary outside a capture. Idempotent."""
    from .vault import batch_atomic_write

    taxonomy = load_taxonomy(vault_root)
    kind_resolution = taxonomy.resolve_kind_for_write(kind, vault_root) if kind is not None else None
    domain_resolution = taxonomy.resolve_domain(domain) if domain is not None else None
    plan = plan_registrations(
        vault_root, kind=kind_resolution, domain=domain_resolution
    )
    if plan.writes:
        batch_atomic_write(
            list(plan.writes),
            vault_root=Path(vault_root),
            _validate_prepared_bindings=lambda: plan.recheck_bindings(Path(vault_root)),
        )
    return plan.introductions


# --------------------------------------------------------------------------
# The registry adapters (`add-vocabulary-registries`)
#
# Source kinds and domains are two registries over one overlay file, so they
# share its history: restoring either restores both sections.
# --------------------------------------------------------------------------
class _Adapter:
    """One axis of `_Schema/source-taxonomy.yaml` as generic entries."""

    def __init__(self, axis: str, section: str) -> None:
        self.axis = axis
        self.section = section

    def _definitions(self, typed: SourceTaxonomy) -> Mapping[str, Definition]:
        return typed.kinds if self.axis == "source_kind" else typed.domains

    def parse(self, text: str | None, digest: str) -> SourceTaxonomy:
        return _parse_overlay_text(text)

    def save_findings(
        self, vault_root: Path, spec: Any, candidate: SourceTaxonomy, live: Mapping[str, Any]
    ) -> list[dict[str, str]]:
        """A notice for each touched domain whose unread saving value this save rewrites away.

        The adapter rebuilds a row from the fields it read, so an unread value does not survive
        the rewrite.
        """
        if self.axis != "domain":
            return []
        unread = load_taxonomy(vault_root).unreadable_domains
        return [
            {
                "code": "capture_value_dropped",
                "path": key,
                "severity": "warning",
                "detail": (
                    f"{key}'s saving value could not be read, and this save rewrote its row "
                    "without it. The owner can set it again with memory_settings."
                ),
            }
            for key in sorted(set(live) & unread)
            if (definition := candidate.domains.get(key)) is None
            or definition.proactive_capture is None
        ]

    def parse_document(self, document: Mapping[str, Any]) -> SourceTaxonomy:
        return taxonomy_from_data(dict(document), governed=True)

    def entries(self, typed: SourceTaxonomy) -> dict[str, vocabulary_registry.Entry]:
        out: dict[str, vocabulary_registry.Entry] = {}
        for key, definition in self._definitions(typed).items():
            attributes: dict[str, Any] = {"path_label": definition.path_label}
            if definition.requires_url:
                attributes["requires_url"] = True
            if definition.reserved_path:
                attributes["reserved_path"] = True
            if definition.working_context:
                attributes["working_context"] = True
            if definition.unchosen:
                attributes["unchosen"] = True
            if definition.sensitivity:
                attributes["sensitivity"] = list(definition.sensitivity)
            if definition.proactive_capture:
                attributes["proactive_capture"] = definition.proactive_capture
            out[key] = vocabulary_registry.Entry(
                key=key,
                label=definition.label,
                description=definition.description,
                aliases=definition.aliases,
                status=definition.status,
                replaced_by=definition.replaced_by,
                parent=definition.parent,
                attributes=MappingProxyType(attributes),
                origin="pack" if definition.builtin else "vault",
            )
        return out

    def findings(self, typed: SourceTaxonomy) -> tuple[dict[str, str], ...]:
        return tuple(
            {
                "code": "taxonomy_entry_ignored",
                "path": _REGISTRY_FILENAME,
                "severity": "error",
                "detail": detail,
            }
            for detail in typed.findings
        )

    def document(self, text: str | None) -> dict[str, Any]:
        source = _BOOTSTRAP_HEADER if text is None else text
        try:
            data = bounded_yaml.safe_load(source) or {}
        except yaml.YAMLError as exc:
            raise vocabulary_registry.RegistryError(
                f"INVALID_REGISTRY_OVERLAY: {_REGISTRY_FILENAME} does not parse; fix it or "
                f"restore a kept version ({exc})"
            ) from exc
        if not isinstance(data, dict):
            raise vocabulary_registry.RegistryError(
                f"INVALID_REGISTRY_OVERLAY: {_REGISTRY_FILENAME} is not a mapping; fix it or "
                "restore a kept version"
            )
        data.setdefault("schema_version", SCHEMA_VERSION)
        for section in (_KIND_SECTION, _DOMAIN_SECTION):
            value = data.get(section)
            data[section] = dict(value) if isinstance(value, dict) else {}
        return data

    def put(
        self,
        document: dict[str, Any],
        key: str,
        entry: vocabulary_registry.Entry,
        *,
        existing: bool,
    ) -> None:
        row: dict[str, Any] = {"label": entry.label or derive_label(key)}
        path_label = entry.attributes.get("path_label")
        if path_label:
            row["path_label"] = path_label
        if entry.description:
            row["description"] = entry.description
        if entry.aliases:
            row["aliases"] = list(entry.aliases)
        row["status"] = entry.status
        if entry.replaced_by:
            row["replaced_by"] = entry.replaced_by
        if entry.parent:
            row["parent"] = entry.parent
        if entry.attributes.get("requires_url"):
            row["requires_url"] = True
        if entry.attributes.get("sensitivity"):
            row["sensitivity"] = list(entry.attributes["sensitivity"])
        if entry.attributes.get("proactive_capture"):
            row["proactive_capture"] = entry.attributes["proactive_capture"]
        document[self.section][key] = row

    def remove(self, document: dict[str, Any], key: str) -> None:
        document[self.section].pop(key, None)

    def owner_note(
        self, previous: vocabulary_registry.Entry, entry: vocabulary_registry.Entry | None
    ) -> str | None:
        """Where the owner's value on a key went when the key was deprecated or removed.

        None when the key held no value.
        """
        value = previous.attributes.get("proactive_capture")
        if self.axis != "domain" or not value:
            return None
        from . import capture_scopes

        return capture_scopes.carried_note(
            value, entry.replaced_by if entry else None, removed=entry is None
        )

    def owner_changes(self, before: SourceTaxonomy, after: SourceTaxonomy) -> list[str]:
        """What a restore did to the owner's domain values, longest sentence first.

        Empty when it touched none.

        Both axes share one overlay, so a restore through either axis can change a domain's value.
        """
        from . import capture_scopes

        return capture_scopes.restore_notes(before, after)

    def render(self, document: Mapping[str, Any]) -> str:
        header = "".join(
            line + "\n" for line in _BOOTSTRAP_HEADER.splitlines() if line.startswith("#")
        )
        return header + yaml.safe_dump(dict(document), sort_keys=False, allow_unicode=True)

    def normalize_key(self, raw: str) -> str:
        try:
            return normalize(raw, axis=self.axis)
        except TaxonomyError as exc:
            raise vocabulary_registry.RegistryError(f"INVALID_REGISTRY_KEY: {exc}") from exc


def _kind_usage(vault_root: Path, snapshot: vocabulary_registry.Snapshot) -> Any:
    from .vocabulary import usage

    return usage.catalogue_axis(vault_root, snapshot, column="source_kind")


def _domain_usage(vault_root: Path, snapshot: vocabulary_registry.Snapshot) -> Any:
    from .vocabulary import usage

    return usage.catalogue_axis(vault_root, snapshot, column="domain")


def _domain_removal_usage(vault_root: Path, snapshot: vocabulary_registry.Snapshot) -> Any:
    from .vocabulary import usage

    return usage.domain_references(vault_root, snapshot)


_LABEL_FIELDS = frozenset(
    {"label", "description", "aliases", "status", "replaced_by", "attributes"}
)

def domain_read_as(resolution: Resolution) -> str | None:
    """`read_as` for a subject: what a save tells its caller about a domain that it read from a slip or that is near one."""
    if resolution.slip_from is not None:
        return f"Its subject is {resolution.key}, read from {resolution.slip_from!r}"
    if resolution.close_match:
        return f"Its subject is the new {resolution.key}, close to the known {resolution.close_match}"
    return None


def read_as(resolution: Resolution) -> str | None:
    """What a save tells its caller about a source kind that it read from a slip or kept although it is close to one.

    One sentence for the reply's first line, with the call that changes the kind; None when the kind needs no remark.
    """
    from . import capabilities

    if resolution.slip_from is not None:
        said, other = f"Its kind is {resolution.key}, read from {resolution.slip_from!r}", "<the kind you mean>"
    elif resolution.status == "unregistered" and resolution.close_match:
        said, other = f"Its kind is the new {resolution.key}, close to the known {resolution.close_match}", resolution.close_match
        if resolution.close_sensitivity:
            said += (f". It takes the privacy label of the kinds close to it ({', '.join(resolution.close_sensitivity)}) "
                     "unless the save names one")
    else:
        return None
    call = capabilities.active_call_text("manage_memory_file", {
        "operation": "reclassify", "path": "<page>", "source_kind": other, "reason": "<why>",
    })
    return f"{said}. If that is wrong, change it with {call}"


def deprecation_warning(resolution: Resolution) -> str:
    """The finding a writer reports when it skipped a deprecated key.

    The skipped key is `Resolution.deprecated_from`.
    """
    axis = resolution.axis.upper()
    if resolution.status == "unregistered":
        return (
            f"DEPRECATED_{axis}: {resolution.deprecated_from!r} is deprecated and has no "
            "replacement; recorded as an unregistered value."
        )
    return (
        f"DEPRECATED_{axis}: {resolution.deprecated_from!r} is deprecated; "
        f"recorded as {resolution.key!r}."
    )


def _spec_for_axis(axis: str) -> vocabulary_registry.RegistrySpec:
    return KIND_SPEC if axis == "source_kind" else DOMAIN_SPEC


KIND_SPEC = vocabulary_registry.RegistrySpec(
    name="source-kinds",
    stem="source-taxonomy",
    overlay=registry_path,
    adapter=_Adapter("source_kind", _KIND_SECTION),
    fields=_LABEL_FIELDS,
    attributes=frozenset({"path_label", "requires_url", "sensitivity"}),
    # Captured sources keep their path; moving a kind's folder is not a relabel. A kind's default
    # sensitivity stays editable: it applies to later captures only.
    immutable=frozenset({"attributes.path_label", "attributes.requires_url"}),
    promotion="auto-register",
    cap=512,
    usage=_kind_usage,
)

DOMAIN_SPEC = vocabulary_registry.RegistrySpec(
    name="domains",
    stem="source-taxonomy",
    overlay=registry_path,
    adapter=_Adapter("domain", _DOMAIN_SECTION),
    # A domain may name its parent: profile serving reads the chain nearest first.
    fields=_LABEL_FIELDS | {"parent"},
    attributes=frozenset({"path_label", "proactive_capture"}),
    # A value the owner did not set would change the owner's saving setting unasked;
    # `memory_settings` writes it.
    owner_attributes=frozenset({"proactive_capture"}),
    immutable=frozenset({"attributes.path_label"}),
    promotion="auto-register",
    cap=512,
    usage=_domain_usage,
    removal_usage=_domain_removal_usage,
)

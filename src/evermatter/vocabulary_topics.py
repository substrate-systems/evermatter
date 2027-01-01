"""Domain ties: the domains that an entry of another registry belongs to.

A tie is one entry of the `vocabulary-topics` registry, `_Schema/vocabulary-topics.yaml`,
overlay-only with an empty shipped pack. Each names a `registry`, a `key` in it and the
domain keys in `topics`. Ties live in one table, so a tie changes no hash that a page binds.

A tie is soft: it never makes its entry invalid, and an entry with no tie is global. A
domain inherits the ties of its ancestors. Structure is checked on every load. What the
vault holds (domains and tied keys) is checked only for the ties a save touches, and a miss
is a finding that never refuses the save. A tie to a key that its registry no longer holds
is ignored with a finding.

A tie lives in the registry instance of the entry it ties, as every registry entry does: a
tie to a private key is saved into that private instance (`registry_scope`). Instance
storage and admission then keep its bytes, history, promotion record, bootstrap lines and
hashes from a caller who cannot admit that instance, as they do for the private key. A save
refuses a tie whose key or topic only another private instance holds, because the tie's
bytes would carry that name into this instance. A read resolves each tie in its own
instance; a caller who cannot read the tied registry's overlay reads its shipped pack, as
every other read does, so a tie to an overlay key is left out with no finding.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .vault import PathGuardError, kb_root
from .vocabulary import registry

if TYPE_CHECKING:
    from .vault_store.read import PageMeta

NAME = "vocabulary-topics"
PACK = "vocabulary-topics.yaml"

#: One tie per tied entry across every registry: a large vault outgrows the default cap of
#: 512, so this is higher; the overlay's byte bound still limits the file.
CAP = 2048
#: A tied key is a registry key, never prose; relation keys carry a namespace prefix.
MAX_KEY_CHARS = 128


def registry_path(root: Path) -> Path:
    return kb_root(root) / "_Schema" / "vocabulary-topics.yaml"


@dataclass(frozen=True, slots=True)
class Tie:
    """One tie that applies to a domain."""

    #: The tied registry and its key now: a renamed key is followed to its active replacement.
    registry: str
    key: str
    #: The domain the tie names: the requested domain itself, or the nearest ancestor.
    via: str
    #: The tie's own entry key in `vocabulary-topics`.
    tie: str
    #: Whether `via` is an ancestor of the requested domain.
    inherited: bool


@dataclass(frozen=True, slots=True)
class Register:
    """The ties that apply to one domain, ordered by registry then key."""

    #: The domain as the domain registry resolves it, or the requested value when it does not.
    domain: str
    ties: tuple[Tie, ...] = ()
    available: bool = True


def _tieable() -> frozenset[str]:
    """The registries a tie may name: every registered subject except a table of ties, this one too."""
    from .vocabulary import registry_specs

    return frozenset(name for name, spec in registry_specs().items() if not spec.cross_registry) - {NAME}


def _tied(entry: registry.Entry) -> tuple[str, str]:
    """The `(registry, key)` a tie names, checked for shape."""
    name, key = entry.attributes.get("registry"), entry.attributes.get("key")
    if not isinstance(name, str) or name not in _tieable():
        raise registry.RegistryError(
            f"INVALID_TIE_REGISTRY: {entry.key} registry must name a tieable vocabulary registry, "
            f"one of: {', '.join(sorted(_tieable()))}"
        )
    if not isinstance(key, str) or not key or key != key.strip() or len(key) > MAX_KEY_CHARS:
        raise registry.RegistryError(
            f"INVALID_TIE_KEY: {entry.key} key must be one {name} key of at most {MAX_KEY_CHARS} characters"
        )
    return name, key


def _topics(entry: registry.Entry) -> tuple[str, ...]:
    value = entry.attributes.get("topics")
    # A topic is a domain key, already in the registry token form.
    if (
        not isinstance(value, list)
        or not value
        or not all(isinstance(item, str) and item and len(item) <= 64 and registry.token(item) == item
                   for item in value)
    ):
        raise registry.RegistryError(
            f"INVALID_TIE_TOPICS: {entry.key} topics must be a non-empty list of lowercase domain keys"
        )
    return tuple(dict.fromkeys(value))


def _check(entry: registry.Entry, entries: Mapping[str, registry.Entry]) -> None:
    _tied(entry)
    _topics(entry)


def _finding(code: str, entry: registry.Entry, detail: str, *, severity: str = "warning") -> dict[str, str]:
    # A tie only ranks its entry, so what the vault holds refuses no save or read; only a name
    # that would leave its private instance does.
    return {"code": code, "path": f"entries.{entry.key}", "severity": severity, "detail": detail}


def _scope(spec: registry.RegistrySpec) -> str | None:
    return None if spec.instance_id == registry.PUBLIC_INSTANCE else spec.instance_id


def _selected_spec(root: Path, base: registry.RegistrySpec, scope: str | None) -> registry.RegistrySpec | None:
    from .vocabulary import instances
    try:
        return instances.select(root, base, scope)
    except registry.RegistryError:
        return None


def _spec_admitted(root: Path, spec: registry.RegistrySpec) -> bool:
    from .governance import egress, policy
    from .vocabulary import contract

    try:
        compiled = policy.load(root)
        if contract.admission_refusal(root, spec, policy=compiled) is not None:
            return False
        if spec.binding_revision is None and not compiled.empty:
            path = spec.overlay(root).relative_to(root).as_posix()
            return egress.release_level_for_path_only(
                root, path, policy=compiled, _registry_projection=spec.cross_registry,
            ) >= egress.LEVEL_FULL
        return True
    except registry.RegistryError:
        return False


def _admitted_spec(root: Path, base: registry.RegistrySpec, scope: str | None) -> registry.RegistrySpec | None:
    """Select storage for an admitted instance before asking for its contents."""
    spec = _selected_spec(root, base, scope)
    return spec if spec is not None and _spec_admitted(root, spec) else None

def _admitted(root: Path, base: registry.RegistrySpec, scope: str | None) -> registry.Snapshot | None:
    spec = _admitted_spec(root, base, scope)
    try:
        return registry.load(spec, root) if spec is not None else None
    except (OSError, UnicodeError, PathGuardError) as error:
        raise registry.RegistryError("REGISTRY_UNAVAILABLE: a vocabulary register could not be read; retry") from error


def _taxonomy(root: Path, scope: str | None) -> Any:
    """The domain registry the caller reads: the instance it admits, or the shipped pack."""
    from . import source_taxonomy

    domains = _admitted(root, source_taxonomy.DOMAIN_SPEC, scope)
    return (domains or registry.load(source_taxonomy.DOMAIN_SPEC, None)).typed


def _survivor(entries: Mapping[str, registry.Entry], key: str) -> str | None:
    """The active key a tie reaches: the key, or the end of its replacement chain."""
    seen: set[str] = set()
    current = entries.get(key)
    while current is not None and current.status != "active":
        if current.replaced_by is None or current.key in seen:
            return None
        seen.add(current.key)
        current = entries.get(current.replaced_by)
    return None if current is None else current.key


@dataclass(frozen=True, slots=True)
class _Resolved:
    entry: registry.Entry
    #: The active tied key, or None when the tie is ignored.
    key: str | None
    #: The domains its topics resolve to in the caller's domain registry.
    named: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class _View:
    """The ties one caller may see, with the domain registry that caller reads."""

    taxonomy: Any
    ties: tuple[_Resolved, ...]
    findings: tuple[dict[str, str], ...]
    by_domain: Mapping[str, tuple[_Resolved, ...]]

    def domain(self, value: str) -> str | None:
        from . import vocabulary_resolution

        resolved = vocabulary_resolution.resolve_topics(self.taxonomy, (value,)).resolved
        return resolved[0] if resolved else None

    def chain(self, domain: str) -> tuple[str, ...]:
        """The domain and its ancestors, nearest first."""
        return (domain, *self.taxonomy.domain_ancestors(domain))

    def applying(self, domain: str) -> list[tuple[_Resolved, str]]:
        """Each active tie that applies to `domain`, with the domain it names: itself or the nearest ancestor."""
        out = {}
        for via in self.chain(domain):
            for tie in self.by_domain.get(via, ()):
                out.setdefault(tie.entry.key, (tie, via))
        return list(out.values())


def _usable_snapshot(snapshot: registry.Snapshot | None) -> bool:
    """A tie table whose admitted overlay failed to parse is unavailable. A withheld overlay still uses the pack."""
    return snapshot is None or all(item.get("severity") != "error" for item in snapshot.findings)


def _raw_reader(root: Path, scope: str | None) -> Callable[[], bool]:
    """Whether the caller may read this instance's raw ties, decided once when first asked."""
    answer: list[bool] = []

    def read() -> bool:
        if not answer:
            from .vocabulary import contract

            spec = _selected_spec(root, SPEC, scope)
            answer.append(spec is not None and contract.raw_registry_refusal(root, spec) is None)
        return answer[0]

    return read


def _unavailable(root: Path, spec: registry.RegistrySpec, snapshot: registry.Snapshot) -> registry.RegistryError:
    """The error for a tie table that cannot be read; its finding is shown only to a caller who may read raw ties.

    A finding names tie entries and tied keys, so a caller without complete registry access gets the remedy alone.
    """
    from .vocabulary import contract

    remedy = "fix the overlay or restore an earlier version"
    if contract.raw_registry_refusal(root, spec) is not None:
        return registry.RegistryError(f"REGISTRY_UNAVAILABLE: {NAME} could not be read; {remedy}")
    first = next(item for item in snapshot.findings if item.get("severity") == "error")
    return registry.RegistryError(
        f"REGISTRY_UNAVAILABLE: {NAME} could not be read ({first.get('code')}: {first.get('detail')}); {remedy}"
    )


def _view(
    root: Path, snapshot: registry.Snapshot, *, registries: Collection[str] | None = None,
    inspecting: bool = False,
) -> _View:
    """Resolve every tie of `snapshot` once, reading each tied registry once.

    Only `inspecting` lists rows that may name what a caller cannot read, so only it asks for raw access:
    a register or a menu uses ties with a live key and their resolved topics, and asks nothing more.
    """
    from . import source_taxonomy, vocabulary_resolution
    from .vocabulary import registry_specs

    scope = None if snapshot.instance_id == registry.PUBLIC_INSTANCE else snapshot.instance_id
    admitted_domains = _admitted(root, source_taxonomy.DOMAIN_SPEC, scope)
    taxonomy = (admitted_domains or registry.load(source_taxonomy.DOMAIN_SPEC, None)).typed
    raw = _raw_reader(root, scope)
    grouped: dict[str, list[tuple[registry.Entry, frozenset[str]]]] = {}
    for entry in snapshot.entries.values():
        name = str(entry.attributes["registry"])
        if registries is not None and name not in registries:
            continue
        topics = vocabulary_resolution.resolve_topics(taxonomy, _topics(entry))
        if topics.unresolved and inspecting and not raw():
            # An unresolved topic may name a domain this caller cannot read, so only a caller who may read
            # the raw ties is shown such a tie's row. Registers and menus rank by its resolved topics alone,
            # also for a caller who cannot admit the domain overlay and so resolves fewer topics.
            continue
        grouped.setdefault(name, []).append((entry, frozenset(topics.resolved)))
    specs = registry_specs()
    ties: list[_Resolved] = []
    findings: list[dict[str, str]] = []
    for name, entries in grouped.items():
        held = _admitted(root, specs[name], scope)
        # A caller who cannot admit the overlay reads the shipped pack, as every other read does.
        tied = (held or registry.load(specs[name], None)).entries
        for entry, topics in entries:
            key = _survivor(tied, str(entry.attributes["key"]))
            if key is not None:
                ties.append(_Resolved(entry, key, topics))
            elif held is not None and inspecting and raw():
                # The key may be one that only another instance defines, so only a caller who may read
                # the raw ties sees the dangling tie and the key it names.
                ties.append(_Resolved(entry, None))
                findings.append(_finding(
                    "TIE_KEY_MISSING", entry,
                    f"{name} holds no active {entry.attributes['key']!r}, so the tie is ignored; "
                    f"tie an active {name} key instead or remove {entry.key}",
                ))
            # Otherwise the caller cannot admit the key or read the raw ties: the tie is omitted.
    by_domain: dict[str, list[_Resolved]] = {}
    for tie in ties:
        if tie.key is not None and tie.entry.status == "active":
            for domain in tie.named:
                by_domain.setdefault(domain, []).append(tie)
    return _View(taxonomy, tuple(ties), tuple(findings),
                 {key: tuple(value) for key, value in by_domain.items()})


class _Elsewhere:
    """The private instances, other than the saver's own, that the saver admits, each read once."""

    def __init__(self, root: Path, scope: str | None) -> None:
        self._root = root
        self._scope = scope
        self._scopes: tuple[str, ...] | None = None
        self._read: dict[tuple[str, str], registry.Snapshot | None] = {}
        self._taxonomies: dict[str, Any] = {}

    def _others(self) -> tuple[str, ...]:
        from .vocabulary import instances

        if self._scopes is None:
            try:
                document = instances.configuration(self._root)
            except registry.RegistryError:
                document = None
            names = () if document is None else sorted(document["private"])
            self._scopes = tuple(name for name in names if name != self._scope)
        return self._scopes

    def holder(self, name: str, key: str | None, topics: Iterable[str]) -> str | None:
        """The first other private instance that holds `key` in `name` or resolves one of `topics`."""
        from . import source_taxonomy, vocabulary_resolution
        from .vocabulary import registry_specs

        topics = tuple(topics)
        if key is None and not topics:
            return None
        for other in self._others():
            if key is not None:
                if (name, other) not in self._read:
                    self._read[(name, other)] = _admitted(self._root, registry_specs()[name], other)
                snapshot = self._read[(name, other)]
                if snapshot is not None and key in snapshot.entries:
                    return other
            if topics:
                if other not in self._taxonomies:
                    domains = _admitted(self._root, source_taxonomy.DOMAIN_SPEC, other)
                    self._taxonomies[other] = None if domains is None else domains.typed
                taxonomy = self._taxonomies[other]
                if taxonomy is not None and (
                    any(topic in taxonomy.domains for topic in topics)
                    or vocabulary_resolution.resolve_topics(taxonomy, topics).resolved
                ):
                    return other
        return None


def tie_offer(spec: registry.RegistrySpec, added: Sequence[str]) -> str | None:
    """The next step that names the call tying a save's new keys to a domain.

    An agent that promotes a term rarely ties it unprompted, and the save's response is the one
    place every promotion reads. The domain registry holds the domains a tie names, so its saves
    carry no step.
    """
    from . import capabilities, source_taxonomy

    if not added or spec.name not in _tieable() or spec.name == source_taxonomy.DOMAIN_SPEC.name:
        return None
    scope = {} if spec.instance_id == registry.PUBLIC_INSTANCE else {"registry_scope": spec.instance_id}
    key = added[0] if len(added) == 1 else "<key>"
    inspect = capabilities.active_call_text("schema_memory", {"subject": NAME, "operation": "inspect", **scope})
    save = capabilities.active_call_text("schema_memory", {
        "subject": NAME, "operation": "save", "expected_hash": "<hash>", "why": "<reason>",
        "proposal": {"upsert": {"<tie-name>": {
            "description": "<why it belongs>",
            "attributes": {"registry": spec.name, "key": key, "topics": ["<domain-key>"]},
        }}},
        **scope,
    })
    subject = added[0] if len(added) == 1 else "each new key"
    lead = (f"Next, tie {subject} to the domain of the notes you are working in, so agents there "
            f"reuse it; skip this only for a term used across domains")
    return f"{lead}. Read the hash with {inspect}, then {save}."


def registers(
    vault_root: Path,
    domains: Iterable[str],
    *,
    scope: str | None = None,
    registries: Collection[str] | None = None,
) -> dict[str, Register]:
    """The ties that apply to each domain, for the bound caller: the one read for menus and maps.

    Each requested domain maps to its `Register`: the active ties to it and to its ancestors,
    ordered by registry then key, each tied key followed to its active replacement. `scope`
    selects the one instance whose ties and tied registries are read: pass the page's instance
    (`instances.page_scope`), as a page's registry reads do. `registries` limits the read to
    the named tied registries, so a caller that ranks only relations loads only relations.
    Admission reads the bound principal; a caller who cannot admit the instance's ties gets
    empty registers. The read is bounded by the registries' caps and loads each registry once
    from its cached snapshot.
    """
    root = Path(vault_root)
    wanted = tuple(dict.fromkeys(str(domain) for domain in domains if domain))
    if not wanted:
        return {}
    try:
        snapshot = _admitted(root, SPEC, scope)
        if snapshot is None:
            return {domain: Register(domain) for domain in wanted}
        if _usable_snapshot(snapshot):
            return _registers(_view(root, snapshot, registries=registries), wanted)
    except registry.RegistryError:
        pass  # An admitted dependency failed. Keep any generation the caller previously held.
    return {domain: Register(domain, available=False) for domain in wanted}


def _registers(view: _View, wanted: Iterable[str]) -> dict[str, Register]:
    out: dict[str, Register] = {}
    for requested in wanted:
        domain = view.domain(requested)
        if domain is None:
            out[requested] = Register(requested)
            continue
        best: dict[tuple[str, str], Tie] = {}
        chain = view.chain(domain)
        for tie, via in view.applying(domain):
            name = str(tie.entry.attributes["registry"])
            found = Tie(name, str(tie.key), via, tie.entry.key, via != domain)
            held = best.get((name, found.key))
            # Two ties that reach one key keep the nearer domain.
            if held is None or chain.index(via) < chain.index(held.via):
                best[(name, found.key)] = found
        out[requested] = Register(domain, tuple(best[identity] for identity in sorted(best)))
    return out


def _menu_overlays(
    root: Path, registry_name: str, scope: str | None, *, entity_types_needed: bool,
) -> dict[str, registry.RegistrySpec]:
    from . import entity_types, source_taxonomy, topic_carriers
    from .vocabulary import registry_spec

    inputs = [(SPEC, scope), (source_taxonomy.DOMAIN_SPEC, scope),
              (registry_spec(registry_name), scope), (topic_carriers.SPEC, None)]
    if entity_types_needed:
        inputs.append((entity_types.SPEC, None))
    selected = {}
    for base, bound in inputs:
        spec = _selected_spec(root, base, bound)
        if spec is not None:
            selected[spec.overlay(root).relative_to(root).as_posix()] = spec
    return selected


def _menu_metadata(root: Path, overlays: Iterable[str]) -> Mapping[str, PageMeta]:
    from . import document_containers, project_keys
    from .vault_store import read

    paths = (*overlays, project_keys.registry_relpath(root))
    candidates = (*paths, *(document_containers.claim_page_path(path) for path in paths))
    owned = read.owned_as_pages(root, candidates)
    with read.snapshot(root) as view:
        return view.page_metas(path for path in candidates if owned[path])


def prime_menu_metadata(
    root: Path, registry_name: str, scope: str | None, interpretation_subjects: Iterable[str],
) -> None:
    """Share the existing graph definition reads with a later menu in the same store request."""
    from .vault_store import read
    from .vocabulary import registry_spec

    if read.request_memo(root) is None:
        return
    paths = _menu_overlays(root, registry_name, scope, entity_types_needed=True)
    for subject in interpretation_subjects:
        if (spec := _selected_spec(root, registry_spec(subject), scope)) is not None:
            paths[spec.overlay(root).relative_to(root).as_posix()] = spec
    _menu_metadata(root, paths)


class PageTieSelection:
    """One caller's page-to-domain lookup and admitted tie view for each registry instance."""

    def __init__(self, root: Path, registry_name: str) -> None:
        self._root = root
        self._registry_name = registry_name
        self._scopes: dict[str, str | None | registry.RegistryError] = {}
        self._views: dict[str | None, _View | None] = {}
        self._registers: dict[tuple[str | None, str], Register] = {}

    @cached_property
    def _configuration(self) -> dict[str, Any] | None:
        from .vocabulary import instances

        try:
            return instances.configuration(self._root)
        except instances.AssignmentRequired:
            return None

    @cached_property
    def _policy(self) -> Any:
        from .governance import policy

        return policy.load(self._root) if self._configuration is not None else None

    def scope(self, path: str, frontmatter: Mapping[str, Any]) -> str | None:
        """One scope per authored page, under the same configuration and policy."""
        from .vocabulary import instances

        if path not in self._scopes:
            try:
                self._scopes[path] = instances.page_scope(
                    self._root, path, dict(frontmatter), configured=lambda: self._configuration,
                    compiled_policy=self._policy,
                )
            except registry.RegistryError as error:
                self._scopes[path] = instances.kept_refusal(error)
        result = self._scopes[path]
        if isinstance(result, registry.RegistryError):
            instances.raise_refusal(result)
        return result

    @contextmanager
    def menu_read(
        self, path: str, frontmatter: Mapping[str, Any], *, entity_types_needed: bool = False,
    ) -> Iterator[None]:
        """Prepare admitted menu inputs beside the existing registry load at one pinned revision."""
        from . import project_keys
        from .vault_store import mode, read

        try:
            scope = self.scope(path, frontmatter)
        except registry.RegistryError:
            yield
            return
        if scope in self._views:
            yield
            return
        with read.request_snapshot(self._root):
            if mode.store_mode_for_reads(self._root):
                selected = _menu_overlays(
                    self._root, self._registry_name, scope, entity_types_needed=entity_types_needed,
                )
                metadata = _menu_metadata(self._root, selected)
                # The metadata batch gives custody and the parsed registries their current stamp.
                # Fetch bodies only for admitted inputs without a current parse.
                bodies = [
                    path for path, spec in selected.items()
                    if _spec_admitted(self._root, spec)
                    and registry.store_overlay_needs_body(self._root, spec, metadata.get(path))
                ]
                project_path = self._project_registry_path
                project = metadata.get(project_path) if project_path is not None else None
                if (project is not None and project.size <= registry.MAX_OVERLAY_BYTES
                        and project_keys.cached_project_domains(self._root, project) is None):
                    bodies.append(project.path)
                read.prefetch_pages(self._root, bodies, max_bytes_each=registry.MAX_OVERLAY_BYTES)
            self._select_view(scope)
            _ = self._project_topics
            yield

    @cached_property
    def _project_registry_path(self) -> str | None:
        return project_registry_path(self._root)

    @cached_property
    def _project_topics(self) -> tuple[Mapping[str, tuple[str, ...]], dict[str, tuple[str, ...]]]:
        return project_topics(self._root, self._project_registry_path)

    def _domains(self, frontmatter: Mapping[str, Any]) -> tuple[str, ...]:
        return page_domains(frontmatter, lambda: self._project_topics)

    def keys(self, path: str, frontmatter: Mapping[str, Any]) -> frozenset[str]:
        """The tied keys for the page's domains, reusing the request's admitted snapshots."""
        domains = self._domains(frontmatter)
        if not domains:
            return frozenset()
        try:
            scope = self.scope(path, frontmatter)
        except registry.RegistryError:
            return frozenset()
        view = self._select_view(scope)
        if view is None:
            return frozenset()
        missing = [domain for domain in domains if (scope, domain) not in self._registers]
        for domain, register in _registers(view, missing).items():
            self._registers[(scope, domain)] = register
        return frozenset(tie.key for domain in domains for tie in self._registers[(scope, domain)].ties)

    def _select_view(self, scope: str | None) -> _View | None:
        if scope not in self._views:
            try:
                snapshot = _admitted(self._root, SPEC, scope)
                self._views[scope] = (
                    _view(self._root, snapshot, registries=(self._registry_name,))
                    if snapshot is not None and _usable_snapshot(snapshot) else None
                )
            except registry.RegistryError:
                self._views[scope] = None  # The base relation menu remains available without ties.
        return self._views[scope]


#: Where a page's domain came from: its own topics, a project's declared domains, or a project's topic carrier.
FROM_TOPIC, FROM_DECLARED, FROM_CARRIER = "topic", "declared", "carried"


def page_domain_origins(
    frontmatter: Mapping[str, Any],
    project_topics: Callable[[], tuple[Mapping[str, tuple[str, ...]], Mapping[str, tuple[str, ...]]]],
) -> dict[str, str]:
    """A page's domains, each with where it came from: its own topics, then each project's declared and carried domains.

    `project_topics` supplies `(declared, carried)` and is called only when the page names a project, so the
    caller reads that data as its own admission allows: a request's admitted view, or the resolver's owner read.
    A domain reached two ways keeps the first.
    """
    from . import context_catalogue, vocabulary_resolution

    found = dict.fromkeys(vocabulary_resolution.declared_topics(frontmatter.get("topics")), FROM_TOPIC)
    projects = sorted(context_catalogue.page_projects(frontmatter))
    if projects:
        declared, carried = project_topics()
        for origin, by_project in ((FROM_DECLARED, declared), (FROM_CARRIER, carried)):
            for key in projects:
                for domain in by_project.get(key, ()):
                    found.setdefault(domain, origin)
    return found


def page_domains(
    frontmatter: Mapping[str, Any],
    project_topics: Callable[[], tuple[Mapping[str, tuple[str, ...]], Mapping[str, tuple[str, ...]]]],
) -> tuple[str, ...]:
    """A page's domains by the one page-domain rule (`page_domain_origins`), without their origins."""
    return tuple(page_domain_origins(frontmatter, project_topics))


def project_registry_path(root: Path) -> str | None:
    """The project registry's path when the caller may read it, else None: a caller that cannot sees no project."""
    from . import project_keys
    from .governance import egress

    visible = egress.restricted_release_filter(root)
    if project_keys.registry_admitted(root, unrestricted=visible is None):
        return project_keys.registry_relpath(root)
    return None


def project_topics(
    root: Path, registry_path: str | None,
) -> tuple[Mapping[str, tuple[str, ...]], dict[str, tuple[str, ...]]]:
    """Each project's topics as the caller may read them: the registry's `domain:` entries and the project topic carriers.

    `registry_path` is `project_registry_path(root)`, which the caller has already asked for.
    """
    from . import project_keys

    declared = (project_keys.load_project_domains(root, max_bytes=registry.MAX_OVERLAY_BYTES)
                if registry_path is not None else {})
    return declared, project_carried_topics(root)


def project_carried_topics(root: Path) -> dict[str, tuple[str, ...]]:
    """Each project's topics from the project topic carriers the caller may read."""
    from . import topic_carriers

    if _admitted_spec(root, topic_carriers.SPEC, None) is None:
        return {}
    return {item.match: item.topics for item in topic_carriers.load(root).of_kind(topic_carriers.KIND_PROJECT)}


@dataclass(frozen=True, slots=True)
class WorkingSubject:
    """One project a request works on: its key, its display name, how it was found and its topics."""

    project: str
    label: str
    how: str
    topics: tuple[str, ...]


def working_subjects(
    root: Path, *, repository: str | None, workspace: str | None, repositories: Sequence[str] = (),
) -> tuple[WorkingSubject, ...]:
    """The projects a request works on, each with its topics resolved as a page's projects are.

    A project works in the request when it lists one of the request's `repositories` or its `repository` key, when its
    registered key equals the request's workspace, or when it lists the workspace as a folder key. A caller that cannot
    read the project registry gets none.
    """
    return read_working_subjects(root, repository=repository, workspace=workspace, repositories=repositories)[0]


def read_working_subjects(
    root: Path, *, repository: str | None, workspace: str | None, repositories: Sequence[str] = (),
) -> tuple[tuple[WorkingSubject, ...], bool]:
    """`working_subjects`, and whether the project registry could be read.

    A caller that may not read the registry gets True: a reply must not tell that caller about the registry's state.
    """
    from . import project_keys

    if not repository and not workspace and not repositories:
        return (), True
    registry_path = project_registry_path(root)
    if registry_path is None:
        return (), True
    bindings = project_keys.load_project_bindings(root, max_bytes=registry.MAX_OVERLAY_BYTES)
    found = bindings.working_subjects(repository=repository, workspace=workspace, repositories=repositories)
    if not found:
        return (), bindings.readable
    declared, carried = bindings.domains, project_carried_topics(root)  # the registry is read once per request
    return tuple(
        WorkingSubject(
            project, bindings.labels.get(project, project), how,
            tuple(dict.fromkeys((*declared.get(project, ()), *carried.get(project, ())))),
        )
        for project, how in found
    ), bindings.readable


class _Adapter(registry.FixedPackAdapter):
    """The fixed-pack grammar plus the domain view and the save-time findings."""

    def parse_document(self, document: Mapping[str, Any]) -> Any:
        typed = super().parse_document(document)
        # One pass over the entries: a per-entry check against every other entry is quadratic at the cap.
        seen: dict[tuple[str, str], str] = {}
        for entry in typed.entries.values():
            identity = _tied(entry)
            if identity in seen:
                raise registry.RegistryError(
                    f"TIE_DUPLICATE: {identity[0]} {identity[1]!r} is already tied by {seen[identity]}; "
                    "change that tie's topics instead"
                )
            seen[identity] = entry.key
        return typed

    def save_findings(
        self, vault_root: Path, spec: registry.RegistrySpec, candidate: Any,
        touched: Mapping[str, registry.Entry],
    ) -> list[dict[str, str]]:
        """Findings on the ties a save touches, read from the saver's own view of the vault.

        A topic or key this instance does not hold is a warning that never refuses the save. It is
        an error when another private instance that the saver admits holds it.
        """
        from . import vocabulary_resolution
        from .vocabulary import registry_specs

        root = Path(vault_root)
        scope = _scope(spec)
        entries = self.entries(candidate)
        live = [entries[key] for key in touched if key in entries]
        if not live:
            return []
        taxonomy = _taxonomy(root, scope)
        held: dict[str, registry.Snapshot | None] = {}
        elsewhere = _Elsewhere(root, scope)
        findings: list[dict[str, str]] = []
        for entry in live:
            name, key = _tied(entry)
            unresolved = [topic for topic in _topics(entry)
                          if not vocabulary_resolution.resolve_topics(taxonomy, (topic,)).resolved]
            for topic in unresolved:
                findings.append(_finding(
                    "TIE_TOPIC_UNRESOLVED", entry,
                    f"{topic!r} is not a registered domain, so the tie reaches no domain through it; "
                    "register it through the domains registry",
                ))
            if name not in held:
                held[name] = _admitted(root, registry_specs()[name], scope)
            snapshot = held[name]
            missing = snapshot is not None and _survivor(snapshot.entries, key) is None
            if missing:
                findings.append(_finding(
                    "TIE_KEY_MISSING", entry,
                    f"{name} holds no active {key!r}, so the tie is ignored; tie a registered key",
                ))
            other = elsewhere.holder(name, key if missing else None, unresolved)
            if other is not None:
                findings.append(_finding(
                    "TIE_PRIVATE_NAME", entry,
                    f"the private instance {other} defines what {entry.key} names, so a tie here would "
                    f"carry that name out of it; save the tie with registry_scope={other}",
                    severity="error",
                ))
        return findings

    def inspect_view(
        self, vault_root: Path, spec: registry.RegistrySpec, snapshot: registry.Snapshot,
        domain: str | None,
    ) -> tuple[list[registry.Entry], dict[str, dict[str, Any]], list[dict[str, str]]]:
        """The instance's ties; with `domain`, those that apply to it, marked inherited.

        A tie to an overlay key whose registry the caller cannot read is left out with no finding.
        """
        if not _usable_snapshot(snapshot):
            raise _unavailable(Path(vault_root), spec, snapshot)
        view = _view(Path(vault_root), snapshot, inspecting=True)
        if domain is None:
            return [tie.entry for tie in view.ties], {}, list(view.findings)
        canonical = view.domain(domain)
        if canonical is None:
            raise registry.RegistryError(
                f"UNKNOWN_DOMAIN: {domain!r} is not a registered domain; inspect subject domains for its key"
            )
        shown: list[registry.Entry] = []
        extras: dict[str, dict[str, Any]] = {}
        for tie, via in view.applying(canonical):
            shown.append(tie.entry)
            extras[tie.entry.key] = {
                "inherited": via != canonical,
                "via": via,
                **({"resolved_key": tie.key} if tie.key != tie.entry.attributes["key"] else {}),
            }
        return shown, extras, list(view.findings)


def _usage(vault_root: Path, snapshot: registry.Snapshot) -> Any:
    from .vocabulary.usage import Usage

    # No page names a tie's key, so removing a tie strands nothing.
    return Usage(True, {}, source="no page names a tie key")


SPEC: registry.RegistrySpec = registry.RegistrySpec(
    name=NAME,
    stem=NAME,
    overlay=registry_path,
    adapter=_Adapter(PACK, lambda: SPEC, _check),
    fields=frozenset({"description", "status", "attributes"}),
    # The vocabulary-topics schema fixes these attribute names.
    attributes=frozenset({"registry", "key", "topics"}),
    # A tie keeps what it ties; another entry is another tie.
    immutable=frozenset({"attributes.registry", "attributes.key"}),
    cap=CAP,
    usage=_usage,
    usage_per_instance=True,
    summarize_keys=False,
    cross_registry=True,
    # A tie ranks its entry at request time only; no page's rows read it.
    page_input=False,
)

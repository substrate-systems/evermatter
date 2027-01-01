"""Document forms: what a captured document is as a record of a work.

A form is one entry of the `document-forms` registry: a shipped pack plus the vault overlay
`_Schema/document-forms.yaml`. `save_source` takes an optional form; a key the registry does not
know yet registers in the same atomic write that captures the Source, as a new source kind does.
Code never branches on a form key: a Source records the resolved key and readers show it.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from . import word_match
from .source_taxonomy import derive_label
from .vault import PathGuard, PlannedWrite, kb_root, read_guarded_text
from .vocabulary import registry

PACK = "document-forms.yaml"


def registry_path(root: Path) -> Path:
    return kb_root(root) / "_Schema" / "document-forms.yaml"


def _check(entry: registry.Entry, entries: object) -> None:
    """A form carries labels and, in the shipped pack only, the boolean `holds_work_text`."""
    unknown = set(entry.attributes) - {"holds_work_text"}
    if unknown or not isinstance(entry.attributes.get("holds_work_text", False), bool):
        raise registry.RegistryError(
            f"INVALID_DOCUMENT_FORM: {entry.key}: the only attribute is holds_work_text, true or false"
        )


SPEC = registry.RegistrySpec(
    name="document-forms",
    stem="document-forms",
    overlay=registry_path,
    adapter=registry.FixedPackAdapter(PACK, lambda: SPEC, _check),
    fields=frozenset({"label", "description", "aliases", "status", "replaced_by"}),
    # Labels only: a form carries no behaviour, so a vault's new key never needs review.
    promotion="auto-register",
)

#: The form of the record a link-only fetch files; the duplicate check tells it from a Source that holds the content.
CITATION_RECORD = "citation-record"
#: The form of a Source whose original is the work's own text, such as the captions of a video.
FULL_TEXT = "full-text"


def holds_work_text(form: object) -> bool:
    """Whether a Source of this form holds the work's text itself, as the shipped pack declares it.

    Only the shipped pack sets the attribute (the registry's `attributes` set is empty, so an overlay
    entry cannot), so a form that a vault adds, an unknown key and a Source with no form hold none.
    """
    if not isinstance(form, str):
        return False
    wanted = form.strip().casefold()
    return any(
        bool(entry.attributes.get("holds_work_text", False))
        for entry in registry.pack_entries(PACK)
        if wanted == entry.key or wanted in entry.aliases
    )


@dataclass(frozen=True, slots=True)
class FormPlan:
    """The key a capture records and the registry write that must land with it, if any."""

    key: str | None = None
    introduced: bool = False
    writes: tuple[PlannedWrite, ...] = ()
    #: The overlay text the writes were planned against; None when the overlay did not exist.
    source_text: str | None = None
    version: str | None = None
    selected_spec: registry.RegistrySpec | None = None
    #: The deprecated key this capture would have used, which it records as unregistered instead.
    skipped: str | None = None

    def recheck_bindings(self, root: Path) -> None:
        if self.selected_spec is not None:
            from .vocabulary import instances

            instances.recheck(root, self.selected_spec)

    def receipt(self) -> list[str]:
        """The `vocabulary_receipt` line for a key this capture registered."""
        if not self.introduced or self.version is None or self.key is None:
            return []
        from .vocabulary import contract

        return contract.first_use_lines({SPEC.name: [self.key]}, self.version)

    def record_promotions(self, root: Path) -> None:
        """Record the form this capture registered, as a registry save does. Call it once the
        capture's writes have committed."""
        if not self.introduced or not self.writes or self.version is None or self.key is None:
            return
        from . import promotions

        # `writes` holds the overlay first, then its kept version.
        promotions.record_registry(
            root, self.selected_spec or SPEC, (self.key,), self.writes[0].content, version=self.version
        )


def plan(vault_root: Path, supplied: str | None) -> FormPlan:
    """Resolve a supplied form to its key and plan the registration of a new one.

    A key or alias in the registry resolves to its entry, following `replaced_by` when the entry is
    deprecated. A well-formed key that nothing names is new. A malformed key, or an overlay that
    does not parse, raises `RegistryError` and writes nothing.
    """
    if supplied is None or not supplied.strip():
        return FormPlan()
    from . import registry_history
    from .vocabulary import instances

    root = Path(vault_root)
    spec = instances.select(root, SPEC)
    snapshot = registry.load(spec, root)
    try:
        key = spec.adapter.normalize_key(supplied)
    except registry.RegistryError:
        raise registry.RegistryError(
            "INVALID_DOCUMENT_FORM: document_form starts with a letter and names the kind of record, "
            "such as full-text or citation-record"
        ) from None
    by_alias = {registry.token(alias): entry for entry in snapshot.entries.values() for alias in entry.aliases}
    known = snapshot.entries.get(key) or by_alias.get(key)
    if known is None:
        spellings = word_match.known(snapshot.entries, {alias: entry.key for alias, entry in by_alias.items()})
        core = registry.load(spec, None).entries
        shipped = word_match.known(
            core, {registry.token(alias): entry.key for entry in core.values() for alias in entry.aliases})
        if (meant := word_match.same_word(key, spellings, shipped)) is not None:
            known = snapshot.entries[meant]
        elif (meant := word_match.typed_slip(key, spellings, core)) is not None:
            known = snapshot.entries[meant]
            word_match.note(f"Its document form is {meant}, read from {supplied!r}")
    if known is not None:
        if known.status != "deprecated":
            return FormPlan(key=known.key, selected_spec=spec)
        replacement = snapshot.entries.get(known.replaced_by or "")
        if replacement is not None:
            return FormPlan(key=replacement.key, selected_spec=spec)
        # A deprecated form with no replacement is no longer chosen: the capture records the value
        # as unregistered and leaves the registry as it is.
        return FormPlan(key=known.key, selected_spec=spec, skipped=known.key)
    if snapshot.findings:
        raise registry.RegistryError(
            "INVALID_DOCUMENT_FORMS: fix _Schema/document-forms.yaml before a new form can register; "
            + str(snapshot.findings[0].get("detail") or snapshot.findings[0].get("code"))
        )

    instances.select(root, SPEC, spec.instance_id, authoring=True)
    instances.recheck(root, spec)
    path = spec.overlay(root)
    try:
        text, guard = read_guarded_text(root, path)
        existed = True
    except FileNotFoundError:
        text = None
        guard = PathGuard.capture(root, path.relative_to(root).as_posix(), leaf_policy="absent")
        existed = False
    document = spec.adapter.document(text)
    spec.adapter.put(document, key, registry.Entry(key=key, label=derive_label(key), origin="vault"), existing=False)
    spec.adapter.parse_document(document)
    updated = spec.adapter.render(document)
    version, kept = registry_history.plan_snapshot(
        root,
        path=path,
        stem=spec.stem,
        previous=text,
        operation="auto-register",
        before_hash=registry.content_hash(text) if existed else registry.NO_OVERLAY_HASH,
        after_hash=registry.content_hash(updated),
        rendered=updated,
        added={SPEC.name: (key,)},
    )
    write = PlannedWrite(path, updated, create_only=not existed, guard=guard)
    return FormPlan(key, True, (write, kept), text, version, spec)

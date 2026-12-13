"""Relationship roles: the words that name a relative or partner of the vault's owner.

A person page's `relationship` field is relative to the OWNER of the vault: `relationship: mother` says
that the person is the owner's mother. The `relationship-roles` registry (a shipped pack plus the vault
overlay `_Schema/relationship-roles.yaml`) lists the roles and the forms that name each one. Recall reads
an owner-marked form ("my mother", "minu emal") as a reference to the owner's holders of the role.

An entry's forms are its key, its label and its aliases, each folded the way every lexical comparison
key is. An overlay adds forms to a shipped role (aliases only ever grow), sets the role's `bare` forms,
or retires the role; a role that the pack lacks is a new entry. Code never branches on a role key: it
maps a value to a role and reads the forms and bare forms the entry lists.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .vault import kb_root
from .vocabulary import registry

PACK = "relationship-roles.yaml"
#: Bounds on one role's forms. A phrase is an owner marker followed by a form, and the turn's n-grams stop at
#: four words, so a form has at most three; the count bounds the phrase lexicon each request builds.
MAX_FORMS = 48
MAX_FORM_TOKENS = 3
MAX_FORM_CHARS = 48
#: What an overlay may change on a shipped role besides its forms: its bare forms and its retirement.
_BARE = "bare"


def registry_path(root: Path) -> Path:
    return kb_root(root) / "_Schema" / "relationship-roles.yaml"


def _fold(text: str) -> str:
    from .working_set_index import normalize

    return normalize(text).strip()


def _tokens(form: str) -> tuple[str, ...]:
    from .working_set_index import tokens_of

    return tokens_of(form)


def forms_of(entry: registry.Entry) -> tuple[str, ...]:
    """The folded forms that name the role: its key, its label and its aliases, without repeats."""
    names = (entry.key, entry.label, *entry.aliases)
    return tuple(dict.fromkeys(folded for name in names if (folded := _fold(name))))


def _bare_forms(entry: registry.Entry) -> tuple[str, ...]:
    raw = entry.attributes.get(_BARE) or ()
    if not isinstance(raw, (list, tuple)) or not all(isinstance(item, str) for item in raw):
        raise registry.RegistryError("INVALID_RELATIONSHIP_ROLE: bare must list forms of this role")
    return tuple(dict.fromkeys(folded for item in raw if (folded := _fold(item))))


def _check(entry: registry.Entry, entries: Mapping[str, registry.Entry]) -> None:
    forms = forms_of(entry)
    if len(forms) > MAX_FORMS:
        raise registry.RegistryError(f"INVALID_RELATIONSHIP_ROLE: {entry.key} has more than {MAX_FORMS} forms")
    for form in forms:
        tokens = _tokens(form)
        # A form that tokenising would reshape (punctuation, a stray symbol) could never match a turn's words.
        if not form.isprintable() or len(form) > MAX_FORM_CHARS or not 1 <= len(tokens) <= MAX_FORM_TOKENS or " ".join(tokens) != form:
            raise registry.RegistryError(
                f"INVALID_RELATIONSHIP_ROLE: form {form!r} of {entry.key} must be one to {MAX_FORM_TOKENS} plain words"
            )
    bare = _bare_forms(entry)
    for form in bare:
        if form not in forms:
            raise registry.RegistryError(
                f"INVALID_RELATIONSHIP_ROLE: bare form {form!r} is not a form of {entry.key}; add it as an alias first"
            )
        if len(_tokens(form)) != 1:
            raise registry.RegistryError(f"INVALID_RELATIONSHIP_ROLE: bare form {form!r} must be one word")
    if entry.status != "active":
        return
    for other in entries.values():
        if other.key != entry.key and other.status == "active":
            if taken := sorted(set(forms) & set(forms_of(other))):
                raise registry.RegistryError(
                    f"INVALID_RELATIONSHIP_ROLE: {taken[0]!r} names {entry.key} and {other.key}; one form names one role"
                )


def _narrowed(entry: registry.Entry, base: registry.Entry) -> None:
    """A shipped role changes by added forms, bare forms or retirement; what the pack says it is stays shipped."""
    fixed = lambda held: (held.label, held.description, held.parent, held.guidance)  # noqa: E731
    others = lambda held: {name: value for name, value in held.attributes.items() if name != _BARE}  # noqa: E731
    if fixed(entry) != fixed(base) or others(entry) != others(base):
        raise registry.RegistryError(
            f"PACK_ENTRY_FIXED: a vault may only add forms to shipped role {entry.key}, set its bare forms or retire it"
        )
    _check(entry, {})


class _Adapter(registry.FixedPackAdapter):
    """The fixed-pack grammar, widened so a shipped role takes added forms and bare forms.

    A row that the rules refuse is reported as a finding on its own key and the other rows stay in force, so one
    bad row never hides a shipped role or the owner's other roles.
    """

    def parse_document(self, document: Mapping[str, Any]) -> registry.PackRegistry:
        shipped = self._shipped()
        entries = dict(shipped)
        findings: list[dict[str, str]] = []
        for raw_key, row in document["entries"].items():
            try:
                if not isinstance(raw_key, str) or self.normalize_key(raw_key) != raw_key:
                    raise registry.RegistryError("INVALID_REGISTRY_KEY: overlay key is not canonical")
                base = shipped.get(raw_key)
                entry = registry._patch(SPEC, raw_key, row, base)  # noqa: SLF001
                if base is None:
                    _check(entry, entries)
                else:
                    _narrowed(entry, base)
                    _check(entry, {key: held for key, held in entries.items() if key != raw_key})
                entries[raw_key] = entry
            except registry.RegistryError as error:
                findings.append({
                    "code": "invalid_registry_overlay", "path": f"entries.{raw_key}", "severity": "error",
                    "detail": str(error),
                })
        return registry.PackRegistry(entries, tuple(findings))

    def put(self, document: dict[str, Any], key: str, entry: registry.Entry, *, existing: bool) -> None:
        base = self._shipped().get(key)
        if base is None:
            super().put(document, key, entry, existing=existing)
            return
        _narrowed(entry, base)
        row: dict[str, Any] = {"status": entry.status}
        if added := [alias for alias in entry.aliases if alias not in base.aliases]:
            row["aliases"] = added
        if _BARE in entry.attributes:
            row["attributes"] = {_BARE: registry._plain(entry.attributes[_BARE])}  # noqa: SLF001
        document["entries"][key] = row


SPEC = registry.RegistrySpec(
    name="relationship-roles",
    stem="relationship-roles",
    overlay=registry_path,
    adapter=_Adapter(PACK, lambda: SPEC, _check),
    fields=frozenset({"label", "description", "aliases", "status", "attributes"}),
    attributes=frozenset({_BARE}),
    # Agents meet roles through recall, not the bootstrap, and the pack's forms would outgrow its byte budget.
    summarize_keys=False,
)


@dataclass(frozen=True, slots=True)
class Role:
    """One active role: its key, the folded forms that name it, and those of them that need no marker."""

    key: str
    forms: tuple[str, ...]
    bare: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Roles:
    """The active roles of one vault, with the identity of the registry they came from."""

    roles: tuple[Role, ...]
    #: The registry's effective digest: two overlays that mean the same share it, and any change to a form,
    #: a bare form or a role changes it.
    digest: str
    #: The folded `relationship` value of each form, mapped to its role's key.
    by_value: Mapping[str, str]

    def role_of(self, value: object) -> str | None:
        """The role that an entity's `relationship` value names, or None. The value is folded and must equal a form."""
        if not isinstance(value, str):
            return None
        return self.by_value.get(_fold(value))


_ROLES: dict[str, Roles] = {}


def load(vault_root: Path | None) -> Roles:
    """The active roles for a vault (the shipped pack alone without one). A malformed overlay row leaves the rest."""
    snapshot = registry.load(SPEC, vault_root)
    cached = _ROLES.get(snapshot.effective_digest)
    if cached is not None:
        return cached
    roles = tuple(Role(entry.key, forms_of(entry), _bare_forms(entry)) for entry in snapshot.active)
    built = Roles(
        roles=roles,
        digest=snapshot.effective_digest,
        by_value={form: role.key for role in roles for form in role.forms},
    )
    if len(_ROLES) >= 16:
        _ROLES.clear()
    _ROLES[snapshot.effective_digest] = built
    return built


@dataclass(frozen=True, slots=True)
class Phrase:
    """What one role phrase names: the role, and the words of the form itself (never the marker)."""

    role: str
    tokens: tuple[str, ...]


def phrase_table(roles: Roles, markers: Iterable[str]) -> Mapping[str, Phrase]:
    """Every phrase that names a role, by its folded text: `marker form` for each marker and form, and each bare form alone.

    `markers` are folded single words. The table is a few hundred short strings.
    """
    table: dict[str, Phrase] = {}
    for role in roles.roles:
        for form in role.forms:
            phrase = Phrase(role.key, _tokens(form))
            for marker in markers:
                table.setdefault(f"{marker} {form}", phrase)
        for form in role.bare:
            table.setdefault(form, Phrase(role.key, _tokens(form)))
    return table


def role_proposal(value: str, entries: Mapping[str, registry.Entry]) -> dict[str, Any] | None:
    """A delta that makes `value` a new role, or None when its words cannot form one.

    The role's key is the value's registry token and its label is the value as written, so the folded value
    equals the label's folded form and maps to the new role.
    """
    label = value.strip()
    key = registry.token(label)
    if not key or not key[0].isalpha() or len(key) > 64 or key in entries:
        return None
    try:
        _check(registry.Entry(key=key, label=label, origin="vault"), entries)
    except registry.RegistryError:
        return None
    return {"upsert": {key: {"label": label}}}

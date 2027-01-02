"""Sensitivity classes: the label a page carries when it holds material an owner may later restrict.

A class is one entry of the `sensitivity-classes` registry: a shipped pack plus the vault overlay
`_Schema/sensitivity-classes.yaml`. A page records its classes in the `sensitivity` frontmatter
field. The agent that captures the material decides them, because only reading the material says
what it is; the server validates the keys and never infers one from content. A captured page is
kept in full whatever its class.

Code holds no class key and no class carries behaviour here: a class is a label. Who may read a
page of a class is a governance policy decision, which a later change lets a policy scope select.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import capabilities, word_match
from .vault import kb_root, parse_frontmatter
from .vocabulary import registry

PACK = "sensitivity-classes.yaml"
#: The `sensitivity` frontmatter field, which the `page-fields` pack declares a classify-only pointer.
FIELD = "sensitivity"
UNKNOWN_CODE = "SENSITIVITY_CLASS_UNKNOWN"
#: What the refusal of a class also says to the call that declares the row's `sensitivity` field.
OTHER_COLUMN = "if the value is no privacy label, give the column another name"
#: The refusal of a write by a caller other than the owner that removes a class label under a class policy.
REMOVAL_CODE = "SENSITIVITY_REMOVAL_OWNER_ONLY"
#: The class that stands for "this item's classes cannot be read": its own `sensitivity` field does not
#: parse, holds no list of strings or names an unregistered key. No registry token can equal it, because a
#: token holds only lowercase letters, digits and hyphens (`registry.token`).
UNKNOWN = "?unknown"
#: How a result says where a page's classes came from.
# nosemgrep: ep-word-set -- The closed `basis` values of the capture result schema, not vocabulary.
BASIS_DECLARED, BASIS_KIND_DEFAULT, BASIS_COLLECTION_FLOOR, BASIS_NONE = (
    "declared", "kind-default", "collection-floor", "none")


class SensitivityError(ValueError):
    """A class that no capture or classify call may apply; the message starts with a stable code."""

    def __init__(self, code: str, reason: str) -> None:
        super().__init__(f"{code}: {reason}")
        self.code = code
        self.reason = reason


def registry_path(root: Path) -> Path:
    return kb_root(root) / "_Schema" / "sensitivity-classes.yaml"


def _check(entry: registry.Entry, entries: Mapping[str, registry.Entry]) -> None:
    """An entry has no attribute to check: a class is a label."""


SPEC = registry.RegistrySpec(
    name="sensitivity-classes",
    stem="sensitivity-classes",
    overlay=registry_path,
    adapter=registry.FixedPackAdapter(PACK, lambda: SPEC, _check),
    fields=frozenset({"label", "description", "status", "attributes"}),
    attributes=frozenset(),
    # A policy scope will name classes, so a new key is a deliberate save, never a typo that a capture registers.
    promotion="propose-save",
)


def _save_steps() -> str:
    """The two calls that register a class, written the way the serving surface spells them."""
    inspect = capabilities.active_call_text("schema_memory", {"subject": SPEC.name, "operation": "inspect"})
    save = capabilities.active_call_text("schema_memory", {
        "subject": SPEC.name, "operation": "save", "expected_hash": "<hash>", "why": "<reason>",
        "proposal": {"upsert": {"<class>": {"label": "<name>", "description": "<what it covers>"}}},
    })
    return f"read the hash with {inspect}, then {save}."


def active_keys(vault_root: Path | None) -> tuple[str, ...]:
    """The keys a page may carry: every active entry, in registry order.

    A malformed overlay leaves every shipped class in force (its finding reaches the owner through
    the registry), so a capture never loses a shipped class to an overlay typo.
    """
    return tuple(entry.key for entry in registry.load(SPEC, vault_root).active)


def held_keys(vault_root: Path | None) -> tuple[str, ...]:
    """Every key the registry holds, active or deprecated: the classes a page or row may still carry."""
    return tuple(registry.load(SPEC, vault_root).entries)


def policy_keys(vault_root: Path) -> tuple[str, ...]:
    """The public instance's class keys as an input to compiling its vault policy."""
    from .collection_store import preview
    from .governance.principal import owner_local_producer
    from .vocabulary import instances

    # Registry delivery uses the compiled policy. Read its owned definition as a compiler input instead.
    with preview.unbound(), owner_local_producer(vault_root, "compile_sensitivity_scopes"):
        selected = instances.select(vault_root, SPEC)
        compiled = registry._load_selected(selected, vault_root)
        instances.recheck_binding(vault_root, selected)
        return tuple(compiled.entries)


def validated(
    vault_root: Path | None, supplied: object, carried: Iterable[object] = (), *, as_keys: bool = False
) -> tuple[str, ...]:
    """The canonical classes of a supplied list, or a refusal that names the registered keys.

    A key is compared in registry token form, so `Identity` names `identity`. A duplicate counts
    once and the list keeps the caller's order. An empty list is no class. `carried` is what the
    page or row being written already holds: a deprecated class in it stays, because a revert never
    strips a label, but a write cannot add one.

    A caller stores the keys that this returns and never the words that were sent, because a policy reads the keys.
    One that keeps the sent text, such as a manifest, passes `as_keys`: then a plural is no key.
    """
    if supplied is None:
        return ()
    if not isinstance(supplied, Sequence) or isinstance(supplied, str | bytes):
        raise SensitivityError(
            "INVALID_SENSITIVITY", f"sensitivity is a list of class keys, such as {_example(vault_root)}")
    known = active_keys(vault_root)
    kept = {registry.token(item) for item in carried if isinstance(item, str)}
    permitted = (*known, *(key for key in held_keys(vault_root) if key in kept)) if kept else known
    classes: list[str] = []
    for raw in supplied:
        key = registry.token(raw) if isinstance(raw, str) else ""
        if key not in permitted and isinstance(raw, str) and not as_keys:
            key = _meant(raw, permitted) or key
        if key not in permitted:
            raise SensitivityError(
                UNKNOWN_CODE,
                f"{raw!r} is not a registered sensitivity class. The registered classes are "
                f"{', '.join(known)}. When none of them fits, save a new one first: {_save_steps()}")
        if key not in classes:
            classes.append(key)
    return tuple(classes)


def _meant(raw: str, permitted: Iterable[str]) -> str | None:
    """The class that `raw` names in another spelling. A near word is refused: another class has other readers.

    A plural names a shipped class only, because `partner` and `partners` can be two classes of a person.
    """
    return word_match.same_word(raw, word_match.known(permitted), active_keys(None))


def takes_list(field: Any) -> bool:
    """Whether a collection's own `sensitivity` field (a `FieldSpec`, or None) holds its rows' classes. Only an array
    of strings does: a column of the same name and another type is an ordinary column, and no class."""
    return field is not None and field.type == "array" and field.items is not None and field.items.type == "string"


def is_lone(row: object) -> bool:
    """Whether a row writes its own `sensitivity` as one string, a list of one where the field takes a list."""
    return isinstance(row, Mapping) and isinstance(row.get(FIELD), str)


def listed(row: Mapping[str, Any]) -> dict[str, Any]:
    """`row` with its lone class as a list of one."""
    return {**row, FIELD: [row[FIELD]]}


def _example(vault_root: Path | None) -> str:
    return ", ".join(active_keys(vault_root)[:2])


@dataclass(frozen=True, slots=True)
class Classification:
    """The classes a page takes at capture and where they came from."""

    classes: tuple[str, ...] = ()
    basis: str = BASIS_NONE
    #: Kind-default keys the registry does not hold, which the capture skipped; a result names them.
    skipped: tuple[str, ...] = ()

    def frontmatter(self) -> dict[str, list[str]]:
        """The field the page records, or nothing when it is unclassified."""
        return {FIELD: list(self.classes)} if self.classes else {}


def classify_capture(
    vault_root: Path | None, declared: object, *, kind_default: Iterable[str] = ()
) -> Classification:
    """The classes of a capture: the caller's own judgement, else its Source kind's default, else none.

    An empty declaration is a decision of its own: the caller read the material and found it
    unclassified, so the kind default does not apply. A kind default that names no registered class
    applies only its registered keys and never refuses the capture: a label must not stop the material
    from being kept.
    """
    if declared is not None:
        classes = validated(vault_root, declared)
        return Classification(classes, BASIS_DECLARED if classes else BASIS_NONE)
    known = active_keys(vault_root)
    keys = tuple(dict.fromkeys(map(registry.token, kind_default)))
    defaults = tuple(key for key in keys if key in known)
    skipped = tuple(key for key in keys if key not in known)
    return Classification(defaults, BASIS_KIND_DEFAULT if defaults else BASIS_NONE, skipped)


def report(vault_root: Path, classification: Classification, *, rel_path: str | None) -> dict[str, Any]:
    """`sensitivity` as a capture or classify result states it: the classes, their basis and the disclosure in force."""
    out: dict[str, Any] = {
        "classes": list(classification.classes),
        "basis": classification.basis,
        "disclosure": disclosure(vault_root, rel_path, declared=classification.classes),
    }
    if classification.skipped:
        out["skipped_defaults"] = {
            "keys": list(classification.skipped),
            "statement": "The Source kind's default names classes the registry does not hold, so they were not "
                         "applied. Register them or fix the kind, then classify this page.",
        }
    return out


def disclosure(
    vault_root: Path, rel_path: str | None, *, declared: tuple[str, ...] | None = None,
) -> dict[str, Any]:
    """Report the caller's ceiling and the class scopes that apply. Only the owner sees scope identities."""
    from .governance import egress, membership, policy, raw_protection

    root = Path(vault_root)
    loaded = policy.load(root)
    if loaded.empty:
        return {
            "governance": "off",
            "statement": "Governance is off, so every client signed in as the owner reads this page.",
        }
    level = None if rel_path is None else egress.release_level_for(root, rel_path, record=False, policy=loaded)
    result: dict[str, Any] = {"governance": "on", "your_ceiling": "unknown" if level is None else level}
    if not loaded.class_scope_ids and not loaded.blocked:
        return {**result, "classes_restrict": False,
                "statement": "Governance is on. No policy scope selects a sensitivity class."}
    basis = egress.release_basis(root)
    effective = membership.effective_classes(root, rel_path, loaded) if rel_path else None
    try:
        scopes = membership.class_scopes(loaded, declared if rel_path is None else effective)
    except membership.ClassesUnproven:
        scopes = None
    if not loaded.blocked and not basis.withheld and raw_protection.is_owner(basis.who) and scopes is not None:
        result["matching_class_scopes"] = sorted(scopes)
    if loaded.blocked or basis.withheld or level is None or effective is None or scopes is None:
        return {**result, "classes_restrict": None,
                "statement": "Governance is on. The effect of sensitivity classes on your access is still unknown."}
    restricted = bool(scopes) and level < policy.DISCLOSURE_MAX and (
        egress.scope_set_level(basis, scopes) < policy.DISCLOSURE_MAX
    )
    return {
        **result,
        "classes_restrict": restricted,
        "statement": ("A sensitivity class limits your access to this page." if restricted else
                      "The current sensitivity rules do not limit your access to this page."),
    }


def classes_of(frontmatter: Mapping[str, object]) -> tuple[str, ...]:
    """The classes a page records, exactly as stored; none for a page that has no `sensitivity` field."""
    value = frontmatter.get(FIELD)
    return tuple(str(item) for item in value) if isinstance(value, list) else ()


def stored_report(
    vault_root: Path, rel_path: str, frontmatter: Mapping[str, object] | None = None
) -> dict[str, Any] | None:
    """`sensitivity` for a capture that wrote nothing, read from the page it returned.

    The page does not record how its classes were chosen, so a reused capture reports the stored classes as
    `declared`. An unreadable page reports nothing rather than a guess.
    """
    if frontmatter is None:
        try:
            frontmatter = parse_frontmatter((vault_root / rel_path).read_text(encoding="utf-8"))[0]
        except (OSError, UnicodeDecodeError):
            return None
    classes = classes_of(frontmatter)
    return report(vault_root, Classification(classes, BASIS_DECLARED if classes else BASIS_NONE), rel_path=rel_path)


def owner_must_make(vault_root: Path) -> bool:
    """Whether a change that can lift a class is the owner's alone here: the policy holds a class scope, and the
    current caller is not the unrestricted owner (question 2).

    An owner connector whose deny list withholds a class is restricted (`egress.caller_restricted`): a removal or a
    claim-rule change could release items that its deny list withholds from it. An assessment of a retired name
    asks the same question (`sensitivity_lineage.assess_retired`)."""
    from .governance import egress, policy

    return bool(policy.load(Path(vault_root)).class_scope_ids) and egress.caller_restricted(Path(vault_root))


def require_owner_removal(
    vault_root: Path, before: Iterable[object], after: Iterable[object], *, item: str,
) -> None:
    """Refuse a write that removes a class label, under a class policy, by any caller but the unrestricted owner
    (question 2).

    `before` holds the classes that the stored item names itself and `after` those that the write proposes. A
    removal lifts a restriction from the item and its citers, so only the unrestricted owner may make it
    (`owner_must_make`); any caller may still add a label. With no class scope in the policy, any writer may remove
    one.
    """
    removed = sorted(
        {registry.token(key) for key in before if isinstance(key, str)}
        - {registry.token(key) for key in after if isinstance(key, str)} - {""}
    )
    if not removed or not owner_must_make(vault_root):
        return
    raise SensitivityError(
        REMOVAL_CODE,
        f"this write removes the sensitivity class {', '.join(removed)} from {item}. Under the current policy only "
        "the vault owner may remove a class label; keep the label, or ask the owner to remove it",
    )

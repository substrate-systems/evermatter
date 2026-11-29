"""Classify a page: record which sensitivity classes it holds, and nothing else.

A class is metadata. This operation writes the page's `sensitivity` field, or its
`inherited_sensitivity` floor or `sensitivity_mask`, through the governed pointer write and no other byte, so a captured Source or Evidence page keeps its body, its path
and every other frontmatter line. It is the only operation that writes the field on a page in an
append-only tree (`page-fields` names it the field's `classify` writer). The page never moves.

One reason record lets a revert return the exact earlier bytes. An empty list clears the field to
`[]` rather than deleting it, because a pointer write that removes a field cannot be reverted.
The page then reads as unclassified.

A restricted caller meets an existing page it may not see exactly as an absent one: the same
refusal as a missing path, never a different one.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import page_fields, sensitivity_classes, set_frontmatter_field
from .vault import VaultPathError, parse_frontmatter, read_guarded_text, resolve_under_vault


@dataclass
class ClassifyError(Exception):
    code: str
    reason: str

    def __str__(self) -> str:  # pragma: no cover - trivial
        return f"{self.code}: {self.reason}"


#: The classify-only fields, each a frontmatter list of class keys.
FLOOR = page_fields.INHERITED_SENSITIVITY_FIELD
MASK = sensitivity_classes.MASK_FIELD


def _held(front: Mapping[str, Any], field: str = sensitivity_classes.FIELD) -> tuple[str, ...]:
    value = front.get(field)
    return tuple(item for item in value if isinstance(item, str)) if isinstance(value, list) else ()


def _owner(root: Path) -> bool:
    """The unrestricted owner: a fenced connector or any other audience cannot widen a page."""
    from .governance import egress, raw_protection
    from .governance.principal import effective_principal

    who = effective_principal()
    return raw_protection.is_owner(who) and not egress.caller_restricted(root, principal=who)


def _inherited_now(root: Path, rel: str, text: str) -> frozenset[str]:
    """The classes the store proves this exact page representation inherits; none when unproven."""
    from .governance import membership

    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    try:
        proof = membership.sensitivity_proofs(root, {rel: digest}).get(rel)
    except membership.MembershipUnresolved:
        return frozenset()
    return proof.classes.inherited if proof is not None else frozenset()


def _check_transition(root: Path, rel: str, text: str, before: Mapping[str, Any], after: Mapping[str, Any]) -> None:
    """Refuse a change that could widen access unless the unrestricted owner makes it.

    Clearing a floor class and adding a mask class always need the owner. Removing an own class
    needs the owner while a policy selects by class. A mask names only a class the page holds now.
    """
    from .governance import policy

    own_removed = set(_held(before)) - set(_held(after))
    floor_removed = set(_held(before, FLOOR)) - set(_held(after, FLOOR))
    masked = set(_held(after, MASK)) - set(_held(before, MASK))
    widening = []
    if floor_removed:
        widening.append(f"clearing {', '.join(sorted(floor_removed))} from `{FLOOR}`")
    if masked:
        widening.append(f"masking {', '.join(sorted(masked))}")
    if own_removed and policy.load(root).sensitivity_scopes:
        widening.append(f"removing own class {', '.join(sorted(own_removed))} while a policy selects by class")
    if widening and not _owner(root):
        raise ClassifyError(
            "SENSITIVITY_OWNER_REQUIRED",
            f"{'; '.join(widening)} on {rel} can release it to more readers, so only the owner can do it "
            "without a connector restriction. Ask the owner to run this classify, or leave the classes as they are.",
        )
    if masked:
        held = set(_held(after, FLOOR)) | _inherited_now(root, rel, text)
        unheld = sorted(masked - held)
        if unheld:
            raise ClassifyError(
                "SENSITIVITY_MASK_NOT_HELD",
                f"{rel} does not hold {', '.join(unheld)} by floor or inheritance now, so there is nothing to mask. "
                "Mask a class only after the page holds it.",
            )


def classify(
    vault_root: Path,
    *,
    path: str,
    reason: str | None,
    sensitivity: list[str] | None = None,
    inherited_sensitivity: list[str] | None = None,
    sensitivity_mask: list[str] | None = None,
    revert_record: str | None = None,
    expected_hash: str | None = None,
    validate_only: bool = False,
) -> dict[str, Any]:
    """Set a page's classes, its floor or its mask, or revert an earlier classification.

    Give exactly one of `sensitivity` (the page's own classes; `[]` clears), `inherited_sensitivity`
    (the floor, which classify can only shrink), `sensitivity_mask` (the owner's exception to floor
    and inherited classes; `[]` clears) or `revert_record` (the `pointer_write` id of an earlier
    classify of this page). `reason` is required because a classification restates a judgement and
    its record explains it later. With `validate_only` nothing is written and the result is the preview.
    """
    root = Path(vault_root)
    why = " ".join((reason or "").split())
    if not why:
        raise ClassifyError(
            "REASON_REQUIRED",
            "classifying a captured page records a judgement; supply `reason` naming why it holds these classes.",
        )
    given = {name: value for name, value in (
        (sensitivity_classes.FIELD, sensitivity), (FLOOR, inherited_sensitivity), (MASK, sensitivity_mask),
    ) if value is not None}
    if len(given) + (revert_record is not None) != 1:
        raise ClassifyError(
            "INVALID_CLASSIFY",
            f"give exactly one of `{sensitivity_classes.FIELD}`, `{FLOOR}`, `{MASK}` (each a list of class keys, "
            "`[]` to clear) or `revert_record`.",
        )
    try:
        # A page the caller may not see is answered exactly as a missing one.
        _absolute, rel = resolve_under_vault(
            root, path, must_exist=True, must_be_file=True, refuse_withheld=True
        )
        field, requested = next(iter(given.items())) if given else (None, None)
        classes = sensitivity_classes.validated(root, requested) if field is not None else ()
    except VaultPathError as error:
        raise ClassifyError(error.code, error.reason) from None
    except sensitivity_classes.SensitivityError as error:
        raise ClassifyError(error.code, error.reason) from None
    try:
        text, _guard = read_guarded_text(root, root / rel)
    except (OSError, UnicodeError):
        raise ClassifyError("UNREADABLE", f"could not safely read {rel}") from None
    front = parse_frontmatter(text)[0]
    report_field = field or sensitivity_classes.FIELD
    previous = _held(front, report_field)
    try:
        if revert_record is not None:
            restored: dict[str, Any] = {}

            def check(before: Mapping[str, Any], after: Mapping[str, Any]) -> None:
                _check_transition(root, rel, text, before, after)
                restored.update(after)

            written = set_frontmatter_field.revert_pointer_field(
                root, path=rel, record_id=revert_record, fields={sensitivity_classes.FIELD, FLOOR, MASK}, why=why,
                expected_hash=expected_hash, validate_only=validate_only, check=check,
            )
            report_field = next((name for name in (sensitivity_classes.FIELD, FLOOR, MASK)
                                 if _held(front, name) != _held(restored, name)), report_field)
            previous = _held(front, report_field)
            now = _held(restored, report_field)
        elif tuple(classes) == previous:
            return _report(root, rel, report_field, previous, previous, changed=False)
        else:
            added = sorted(set(classes) - set(previous))
            if field == FLOOR and added:
                raise ClassifyError(
                    "SENSITIVITY_FLOOR_GROWS_BY_CARRY_OVER",
                    f"`{FLOOR}` gains {', '.join(added)} only when an authored write cites a page that holds it. "
                    f"Name that page in the write's `sources`, or set the page's own `{sensitivity_classes.FIELD}`.",
                )
            _check_transition(root, rel, text, front, {**front, field: list(classes)})
            written = set_frontmatter_field.set_pointer_field(
                root, path=rel, field=field, value=list(classes), why=why,
                expected_hash=expected_hash, validate_only=validate_only,
                writer=page_fields.WRITER_CLASSIFY,
            )
    except set_frontmatter_field.SetFrontmatterError as error:
        raise ClassifyError(error.code, error.reason) from None
    if revert_record is None:
        now = tuple(written.new_value) if isinstance(written.new_value, list) else ()
    return _report(
        root, rel, report_field, previous, now, changed=True, validate_only=validate_only,
        record=None if validate_only else written.pointer_write, semantic=written.semantic,
    )


def _report(
    root: Path,
    rel: str,
    field: str,
    previous: tuple[str, ...],
    now: tuple[str, ...],
    *,
    changed: bool,
    validate_only: bool = False,
    record: str | None = None,
    semantic: dict | None = None,
) -> dict[str, Any]:
    result: dict[str, Any] = {"path": rel, "changed": changed, "previous_classes": list(previous)}
    if field == sensitivity_classes.FIELD:
        result["sensitivity"] = sensitivity_classes.report(
            root,
            sensitivity_classes.Classification(
                now, sensitivity_classes.BASIS_DECLARED if now else sensitivity_classes.BASIS_NONE
            ),
            rel_path=rel,
        )
    else:
        result[field] = list(now)
    if validate_only:
        result["validate_only"] = True
    if record is not None:
        result["pointer_write"] = record
        result["revert_with"] = {"operation": "classify", "path": rel, "revert_record": record}
    if semantic is not None:
        result["semantic"] = semantic
    return result

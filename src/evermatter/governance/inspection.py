"""Caller-projected, content-free governance inspection handlers."""

from __future__ import annotations

import stat
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from .. import access, cloud_cell
from . import cloud_rules, egress, schema_v4, store
from . import policy as policy_module
from .principal import OWNER_AUDIENCE, RequestPrincipal, effective_principal


class InspectionError(RuntimeError):
    def __init__(self, code: str, reason: str) -> None:
        super().__init__(f"{code}: {reason}")
        self.code = code
        self.reason = reason


def _canonical_vault_path(vault_root: Path, raw_path: object) -> str:
    """Return one existing, non-symlinked vault-relative identity."""
    if not isinstance(raw_path, str) or not raw_path or "\\" in raw_path:
        raise InspectionError("INVALID_INSPECTION_PATH", "path must be canonical")
    candidate = Path(raw_path)
    if candidate.is_absolute() or any(part in {"", ".", ".."} for part in candidate.parts):
        raise InspectionError("INVALID_INSPECTION_PATH", "path must be canonical")
    root = Path(vault_root)
    if access.refuse_if_excluded(root, candidate.as_posix()):  # An excluded item is absent, for the owner too.
        raise InspectionError("INVALID_INSPECTION_PATH", "path must be canonical")
    from ..vault_store import read as store_read

    if store_read.serves(root, candidate.as_posix()):
        # The store's page is the identity: its projection is no evidence, and no link reaches it.
        if not store_read.holds_file(root, candidate.as_posix()):
            raise InspectionError("INVALID_INSPECTION_PATH", "path must be canonical")
        return candidate.as_posix()
    target = root / candidate
    current = root
    try:
        for part in candidate.parts:
            current = current / part
            mode = current.lstat().st_mode
            if stat.S_ISLNK(mode):
                raise InspectionError("INVALID_INSPECTION_PATH", "path must be canonical")
        if not stat.S_ISREG(target.lstat().st_mode):
            raise InspectionError("INVALID_INSPECTION_PATH", "path must be canonical")
        target.resolve(strict=True).relative_to(root.resolve(strict=True))
    except InspectionError:
        raise
    except (OSError, RuntimeError, ValueError):
        raise InspectionError("INVALID_INSPECTION_PATH", "path must be canonical") from None
    return candidate.as_posix()


def _absent_for_caller(decision: egress.Decision | None, *, store_mode: bool) -> bool:
    """Store mode treats withheld paths as missing. File mode retains its default-deny inspection rule."""
    if decision is None:
        return store_mode
    return (
        decision.level <= policy_module.DISCLOSURE_MIN
        and decision.release_reason is None
        and (store_mode or bool(decision.default_deny_scope_ids))
    )


def _sensitivity(vault_root: Path, rel_path: str) -> dict[str, Any]:
    """Why a page holds each sensitivity class, for the owner: lineage names an item, which a scope withholds."""
    from ..vault_store import sensitivity_lineage

    if not rel_path.lower().endswith(".md"):
        classes = sensitivity_lineage.file_classes(vault_root, rel_path)
        return {
            "classes": None if classes is None else list(classes),
            "why": "a file holds the classes of the pages it belongs to and the pages that link it",
        }
    return sensitivity_lineage.explain(vault_root, rel_path)


def _withdrawal_note(vault_root: Path, kinds: Iterable[str]) -> str:
    version = store.authorization_session_schema_version_if_readable(vault_root)
    return cloud_rules.withdrawal_note(kinds, revocable=version != schema_v4.SCHEMA_USER_VERSION)


def inspect_operation(
    vault_root: Path, operation: str, **kwargs: Any
) -> dict[str, Any]:
    from ..vault_store.mode import store_mode_for_reads

    pol = policy_module.load(vault_root)
    if pol.empty:
        return {"enabled": False, "rules": [], "scopes": [], "grants": []}
    principal = kwargs.get("principal")
    who = principal if isinstance(principal, RequestPrincipal) else effective_principal()
    owner = who.resolved and who.audience_id == OWNER_AUDIENCE
    requested_audience = str(kwargs.get("audience") or "").strip()
    if operation in {"explain", "simulate"} and not requested_audience:
        raise InspectionError("INVALID_INSPECTION", "audience is required")
    if requested_audience and not owner and requested_audience != who.audience_id:
        raise InspectionError(
            "UNSUPPORTED_INSPECTION_AUDIENCE",
            "non-owner inspection only evaluates the caller's audience",
        )
    audience = requested_audience or who.audience_id
    if operation != "list" and owner and audience != OWNER_AUDIENCE and cloud_cell.cloud_mode_enabled():
        # The kernel would report a rule for this audience as if a request could meet it.
        raise InspectionError(
            cloud_rules.CODE, f"{cloud_rules.EXPLANATION} The audience `owner` shows what every app reads.")
    if operation == "list":
        marked = cloud_rules.without_effect(pol) if owner else {}
        # Rule and grant ids name policy a non-owner cannot inspect: only the owner needs them.
        return {
            "enabled": True,
            "fingerprint": pol.fingerprint if owner else None,
            "scopes": sorted(pol.scopes) if owner else [],
            "rules": sorted(rule.id for rule in pol.rules) if owner else [],
            "grants": sorted(
                [grant.id for grant in pol.grants]
                + [grant.id for grant in pol.release_grants]
            ) if owner else [],
            **({"without_effect": {"message": _withdrawal_note(vault_root, marked), **marked}} if marked else {}),
        }
    if pol.blocked:
        raise InspectionError("GOVERNANCE_BLOCKED", "current policy cannot be evaluated")

    cross_audience = audience != who.audience_id
    purpose = (
        kwargs.get("purpose")
        if cross_audience
        else egress._declared_purpose(vault_root, who, kwargs.get("purpose"))
    )

    def projected(rel_path: str):
        return egress._decide_path(
            vault_root,
            rel_path,
            policy=pol,
            audience=audience,
            purpose=purpose,
            grants_hash=egress._grants_hash(pol),
            authorization_session=(
                None if cross_audience else who.authorization_session_id
            ),
            authorization_context=(
                None if cross_audience else who.verified_authorization_session
            ),
        )

    if operation == "explain":
        rel_path = _canonical_vault_path(vault_root, kwargs.get("path"))
        decision = projected(rel_path)
        if not owner and _absent_for_caller(decision, store_mode=store_mode_for_reads(vault_root)):
            # Match the exact refusal for a path that does not exist. Returning
            # a successful explanation of a withheld path here would disclose
            # that the caller named an existing item.
            raise InspectionError(
                "INVALID_INSPECTION_PATH", "path must be canonical"
            )
        level = policy_module.DISCLOSURE_MIN if decision is None else decision.level
        rule_ids = [] if decision is None else list(decision.rule_ids)
        # A scope carrying `default_deny` is invisible until someone is denied:
        # no rule matched, so `rule_ids` is legitimately empty and a bare
        # "nothing matched" would read as a missing item. Name the declaring
        # scope instead of attributing the outcome to a rule that does not
        # exist. Owner-only, matching `list`, which withholds scope, rule and
        # grant ids from a non-owner — a default denial must not become the one
        # place a third party learns the scope structure.
        declaring_scopes = [] if decision is None else list(decision.default_deny_scope_ids)
        scope_contributions = (
            []
            if decision is None
            else [
                {
                    "scope_id": contribution.scope_id,
                    "purpose_branch": contribution.purpose_branch,
                    "standing_floor": contribution.standing_floor,
                    "default_deny_supplied_floor": (
                        contribution.default_deny_supplied_floor
                    ),
                    "standing_rule_ids": list(contribution.standing_rule_ids),
                    "grant_ids": list(contribution.grant_ids),
                    "grant_ceiling": contribution.grant_ceiling,
                    "grant_contribution": contribution.grant_contribution,
                    "organization_cap_ids": list(
                        contribution.organization_cap_ids
                    ),
                    "organization_cap": contribution.organization_cap,
                    "option_values": dict(contribution.option_values),
                    "option_ambiguities": list(contribution.option_ambiguities),
                    "final_ceiling": contribution.final_ceiling,
                }
                for contribution in decision.scope_contributions
            ]
        )
        return {
            "enabled": True,
            "effective_ceiling": level,
            "rule_ids": rule_ids,
            "participating_chain": rule_ids,
            **(
                {"default_deny_scope_ids": declaring_scopes}
                if owner and declaring_scopes
                else {}
            ),
            **(
                {"scope_contributions": scope_contributions}
                if owner
                else {}
            ),
            **(
                {"release_reason": decision.release_reason}
                if decision is not None and decision.release_reason
                else {}
            ),
            **(
                {"sensitivity": _sensitivity(vault_root, rel_path)}
                if owner and pol.class_scope_ids
                else {}
            ),
        }

    raw_paths = kwargs.get("paths")
    if not isinstance(raw_paths, list) or not all(
        isinstance(path, str) for path in raw_paths
    ):
        raise InspectionError("INVALID_INSPECTION", "paths must be a list of strings")
    canonical_paths = [_canonical_vault_path(vault_root, path) for path in raw_paths]
    decisions = [projected(path) for path in canonical_paths]
    if not owner:
        store_mode = store_mode_for_reads(vault_root)
        if any(_absent_for_caller(decision, store_mode=store_mode) for decision in decisions):
            # Keep the batch surface on the same success-vs-error boundary as `explain`.
            raise InspectionError("INVALID_INSPECTION_PATH", "path must be canonical")
    withheld = sum(
        decision is None or decision.level < policy_module.DISCLOSURE_MAX
        for decision in decisions
    )
    return {
        "enabled": True,
        "evaluated_count": len(decisions),
        "withheld_count": withheld,
        "released_count": len(decisions) - withheld,
        "release_reasons": sorted(
            {
                decision.release_reason
                for decision in decisions
                if decision is not None and decision.release_reason
            }
        ),
    }

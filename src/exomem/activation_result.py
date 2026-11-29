"""Content-free observations of the final activation packet."""

from collections.abc import Mapping
from dataclasses import dataclass

from .call_spans import FIELD_KEY_PATTERN

# The call-ledger specification fixes these protocol values, not vault vocabulary.
AMBIGUOUS = "ambiguous"
UNRESOLVED = "unresolved"
INDEX_WARMING = "index_warming"
UNAVAILABLE = "unavailable"
DISABLED = "disabled"
WITHHELD = "withheld"
REASONS = frozenset({AMBIGUOUS, UNRESOLVED, INDEX_WARMING, UNAVAILABLE, DISABLED, WITHHELD})


def project_block(value: object) -> dict[str, object] | None:
    """Copy only the protocol's observations, including optional due item delivery."""
    if not isinstance(value, Mapping):
        return None
    abstained, limited = value.get("abstained"), value.get("budget_limited")
    if type(abstained) is not bool or type(limited) is not bool:
        return None
    reason = value.get("reason")
    projected: dict[str, object] = {
        "abstained": abstained,
        "reason": reason if type(reason) is str and reason in REASONS else None,
        "budget_limited": limited,
    }
    delivered = value.get("due_delivered")
    if type(delivered) is bool:
        projected["due_delivered"] = delivered
        category = value.get("due_category")
        if delivered and isinstance(category, str) and FIELD_KEY_PATTERN.fullmatch(category):
            projected["due_category"] = category
    return projected


def validate_stored_result(row: Mapping[str, object]) -> dict[str, object] | None:
    """Validate a stored observation; an absent key means historical unknown."""
    if "activation_result" not in row:
        return None
    observation = project_block(row["activation_result"])
    if observation is None or observation != row["activation_result"]:
        raise ValueError("invalid ledger activation result")
    if row.get("tool") != "activate_context" or row.get("outcome") == "error":
        raise ValueError("unexpected ledger activation result")
    observed_outcome = "abstained" if observation["abstained"] else "ok"
    if row.get("outcome") in {"ok", "abstained"} and row["outcome"] != observed_outcome:
        raise ValueError("ledger activation result disagrees with outcome")
    return observation


def of_packet(packet: object) -> dict[str, object] | None:
    """The content-free observation of a final activation packet, or None when it is not observable."""
    if not isinstance(packet, Mapping):
        return None
    abstention = packet.get("abstention")
    budget = packet.get("request_budget")
    limited = (
        False if "request_budget" not in packet
        else budget.get("applied") if isinstance(budget, Mapping) else None
    )
    return project_block({
        "abstained": packet.get("abstained"),
        "reason": abstention.get("reason") if isinstance(abstention, Mapping) else None,
        "budget_limited": limited,
    })


@dataclass
class Observation:
    """One request's shared cell; never retains the packet or its material."""

    abstained: bool | None = None
    result: dict[str, object] | None = None

    def capture(self, packet: object) -> None:
        if not isinstance(packet, Mapping):
            return
        flag = packet.get("abstained")
        self.abstained = flag if type(flag) is bool else None
        self.result = of_packet(packet)
        if self.result is None:
            return
        # This cell sees the released response. of_packet also serves earlier diagnostic logs.
        refs = packet.get("relevant_due_refs", [])
        if not isinstance(refs, list):
            return
        self.result["due_delivered"] = bool(refs)
        if refs and isinstance(refs[0], Mapping):
            from .review_state import registered_families

            category = refs[0].get("category")
            if isinstance(category, str) and category in registered_families():
                self.result["due_category"] = category

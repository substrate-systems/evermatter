"""One raw case result in, one outcome out.

Every case ends in exactly one outcome: `matched`, `diff:<class>`, `not_served:<op>` or
`uncompared:<reason>`. A diff case may carry several classes; its outcome names the first (governance
first, then by class name) and `classes` lists them all, so porting work sees every class a case needs.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .classify import classify

MATCHED = "matched"
NOT_SERVED = "not_served"
DIFF = "diff"
UNCOMPARED = "uncompared"


@dataclass(frozen=True)
class Scored:
    id: str
    op: str
    fixture: str
    outcome: str
    classes: tuple[str, ...] = ()
    examples: dict[str, str] = field(default_factory=dict)

    @property
    def kind(self) -> str:
        return self.outcome.partition(":")[0]

    def row(self) -> dict[str, Any]:
        return {"id": self.id, "op": self.op, "fixture": self.fixture, "outcome": self.outcome,
                "classes": list(self.classes)}


def _revision_skew(result: dict[str, Any], engine: dict[str, Any]) -> bool:
    """The engine answered at a store revision other than the one Python was asked at."""
    revision = result.get("revision") or {}
    return not (revision.get("before") == revision.get("after") == engine.get("revision"))


def score(result: dict[str, Any]) -> Scored:
    """The outcome of one case, from the child's raw result."""
    base = {"id": result["id"], "op": result["op"], "fixture": result["fixture"]}
    python, engine = result["python"], result["engine"]
    if not result["served"]:
        return Scored(**base, outcome=f"{NOT_SERVED}:{result['op']}")
    if "refused" in result["translated"]:
        return Scored(**base, outcome=f"{UNCOMPARED}:door_refusal")
    if "crash" in python:
        return Scored(**base, outcome=f"{UNCOMPARED}:python_crash")
    # A loaded machine makes Python pass its own time bound: that answer says nothing about the vault.
    refusal = python["reply"].get("error") if isinstance(python["reply"], dict) else None
    if isinstance(refusal, dict) and refusal.get("code") == "QUERY_TIMEOUT":
        return Scored(**base, outcome=f"{UNCOMPARED}:python_timeout")
    if engine is None:
        return Scored(**base, outcome=f"{UNCOMPARED}:engine_absent")
    if engine["status"] != "served":
        return Scored(**base, outcome=f"{UNCOMPARED}:engine_{engine['reason'] or engine['status']}")
    if _revision_skew(result, engine):
        return Scored(**base, outcome=f"{UNCOMPARED}:revision_skew")
    diffs = classify(python, engine)
    if not diffs:
        return Scored(**base, outcome=MATCHED)
    classes = tuple(dict.fromkeys(diff.cls for diff in diffs))
    examples = {diff.cls: diff.example for diff in reversed(diffs)}
    return Scored(**base, outcome=f"{DIFF}:{classes[0]}", classes=classes, examples=examples)


def has_class(scored: Scored, cls: str) -> bool:
    return cls in scored.classes

"""The case file: one JSON object per line, the same shape for the public and the private half.

A public page read may name its page as ``{"ref": <title>}`` or ``{"id": <title>}``: the child puts in what the page has
in the vault that it built.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# The engine's read operations (its protocol's closed `op` set) and the public tool that serves each. One public tool
# carries the lookups, and a case of theirs names the operation in its arguments.
OPS: dict[str, str] = {
    "read": "read_page", "records": "query_records", "recall": "recall_context", "search": "search_memory",
    **dict.fromkeys(("browse", "dataset", "connect", "address", "review", "suggest", "lists", "registry_reads", "map",
                     "collection", "drift", "episode"),
                    "inspect_memory"),
}
PRINCIPALS = ("owner",)


class CaseError(ValueError):
    """A case file that the runner cannot trust: it names the line and what to change."""


@dataclass(frozen=True)
class Case:
    """``args`` are the wire arguments an MCP client sends to ``tool``, a public tool unless the row says otherwise."""

    id: str
    op: str
    principal: str
    args: dict[str, Any]
    fixture: str
    tool: str

    def row(self) -> dict[str, Any]:
        row = {"id": self.id, "op": self.op, "principal": self.principal, "args": self.args, "fixture": self.fixture}
        if self.tool != OPS[self.op]:
            row["tool"] = self.tool
        return row


def parse(line: str, number: int, default_fixture: str | None = None) -> Case:
    try:
        row = json.loads(line)
    except json.JSONDecodeError as error:
        raise CaseError(f"line {number}: not JSON ({error.msg})") from None
    if not isinstance(row, dict):
        raise CaseError(f"line {number}: a case is a JSON object")
    op, args = row.get("op"), row.get("args")
    if op not in OPS:
        raise CaseError(f"line {number}: op must be one of {', '.join(OPS)}")
    if not isinstance(args, dict):
        raise CaseError(f"line {number}: args must be an object")
    principal = row.get("principal", "owner")
    if principal not in PRINCIPALS:
        raise CaseError(f"line {number}: principal must be one of {', '.join(PRINCIPALS)}")
    fixture = row.get("fixture", default_fixture)
    if not isinstance(fixture, str):
        raise CaseError(f"line {number}: fixture must name a fixture")
    case_id = row.get("id")
    if not isinstance(case_id, str) or not case_id:
        raise CaseError(f"line {number}: id must be a non-empty string")
    return Case(case_id, op, principal, args, fixture, row.get("tool") or OPS[op])


def load(path: Path, default_fixture: str | None = None) -> list[Case]:
    cases: list[Case] = []
    seen: set[str] = set()
    with Path(path).open(encoding="utf-8") as stream:
        for number, line in enumerate(stream, 1):
            if not line.strip():
                continue
            case = parse(line, number, default_fixture)
            if case.id in seen:
                raise CaseError(f"line {number}: id {case.id} appears twice")
            seen.add(case.id)
            cases.append(case)
    return cases

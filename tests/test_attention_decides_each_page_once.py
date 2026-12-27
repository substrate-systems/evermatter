"""A review asks once whether the caller may see a page, however many findings name it."""

from __future__ import annotations

from collections import Counter
from pathlib import Path

import pytest

from evermatter import attention
from evermatter.audit import AuditFinding
from evermatter.governance import egress


def test_a_page_that_many_findings_name_is_decided_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    asked: Counter[str] = Counter()

    def visible(path: str) -> bool:
        asked[path] += 1
        return path != "hidden.md"

    monkeypatch.setattr(egress, "visible_page_filter", lambda root: visible)
    findings = [
        AuditFinding(category="stale", severity="info", path=path, detail="", proposed_fix="", paths=["hub.md", other])
        for path, other in (("a.md", "b.md"), ("a.md", "hidden.md"), ("b.md", "a.md"), ("hidden.md", "a.md"))
    ]

    kept = attention._decided_findings(tmp_path, findings)

    assert kept == [findings[0], findings[2]]
    assert set(asked.values()) == {1}, asked

"""A move compares each page's standing before and after it, and compares it once."""

from __future__ import annotations

from collections import Counter
from pathlib import Path

import pytest
from test_access_doors import NOTES, RULES, _owner, _page, _twins

from evermatter import semantic_writes


@pytest.mark.parametrize("rules", ["readonly: []\n", RULES], ids=["no-closed-folder", "a-closed-folder"])
def test_a_move_judges_each_page_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, rules: str) -> None:
    pages = {
        f"{NOTES}/Pier/p{at}.md": _page(f"Pier {at}", f"Word {at}.\n\n## Relations\n- supports [[p{(at + 1) % 6}]]", type="insight", status="active")
        for at in range(6)
    }
    vault = _twins(tmp_path, rules, {}, pages)[0]
    judged: Counter[tuple[int, str]] = Counter()
    signature = semantic_writes._move_dependency_signature

    def counted(corpus, path, **options):
        judged[id(corpus), path] += 1
        return signature(corpus, path, **options)

    monkeypatch.setattr(semantic_writes, "_move_dependency_signature", counted)
    moved = _owner(vault, "manage_memory_file", {"operation": "move", "old_path": f"{NOTES}/Pier/p3.md", "new_path": f"{NOTES}/Pier/moved.md"})
    assert "__error__" not in moved, moved
    assert judged and set(judged.values()) == {1}, judged
    assert "[[moved" in (vault / NOTES / "Pier/p2.md").read_text(encoding="utf-8")

"""The weekly refresh of the Python locks refuses what needs a change of its own (scripts/refresh_python_locks.py)."""

from __future__ import annotations

import pytest

from scripts import refresh_python_locks as refresh


def _lock(*packages: tuple[str, str]) -> dict[str, set[str]]:
    source = 'source = { registry = "https://pypi.org/simple" }'
    return refresh.versions("\n\n".join(f'[[package]]\nname = "{n}"\nversion = "{v}"\n{source}' for n, v in packages))


@pytest.mark.parametrize(("before", "after", "reason"), [
    (("torch", "2.9.1"), ("torch", "2.9.2"), "torch 2.9.2"),
    (("example", "1.9.0"), ("example", "2.0.0"), "example 2.0.0"),
    (("example", "0.22.4"), ("example", "0.23.0"), "example 0.23.0"),
])
def test_a_held_package_or_a_new_major_version_stops_the_lock(before, after, reason) -> None:
    assert refresh.refused(_lock(before), _lock(after)) == [reason]


def test_a_second_version_of_a_package_is_seen() -> None:
    before = _lock(("example", "1.1.0"), ("example", "1.2.0"))
    assert before == {"example": {"1.1.0", "1.2.0"}}
    assert refresh.refused(before, _lock(("example", "1.1.0"), ("example", "2.0.0"))) == ["example 2.0.0"]
    assert refresh.refused(before, _lock(("example", "1.1.0"), ("example", "1.3.0"), ("another", "5.0"))) == []
    assert refresh.below_next_major("example", before["example"]) == "example<2"

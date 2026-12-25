"""The two ways to hide a page from a restricted caller: a rule, or an entry of `_access.yaml`.

Both must give the same answers, so a module that imports `hidden_by` runs each of its tests once
for each way. The helper that writes a rule at level zero passes its globs through `rule_globs`.
"""

from pathlib import Path

import pytest

#: How the vault of the current test hides its pages. A module that does not import `hidden_by`
#: keeps the rule.
_WAY = "rule"


@pytest.fixture(autouse=True, params=("rule", "excluded"))
def hidden_by(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setitem(globals(), "_WAY", request.param)
    return request.param


def rule_globs(vault: Path, *globs: str, places: tuple[str, ...] = ()) -> list[str]:
    """The globs that the rule keeps once `_access.yaml` has taken those that name a place.

    An entry names a place, so a glob of names, such as `Notes/draft-*`, stays with the rule, unless
    `places` gives every folder that the globs select. A rule with no glob left selects an empty
    folder: the vault keeps a policy, and nothing but the exclusion hides the pages.
    """
    if _WAY == "rule":
        return list(globs)
    taken = [glob for glob in globs if places or "*" not in glob.removesuffix("/**")]
    entries = places or [glob.removesuffix("/**") for glob in taken]
    managed = vault / "Knowledge Base"  # In the `root` layout the vault root is the managed root.
    ((managed if managed.is_dir() else vault) / "_access.yaml").write_text(
        "excluded:\n" + "".join(f"  - {entry}\n" for entry in entries), encoding="utf-8"
    )
    return [glob for glob in globs if glob not in taken] or ["Notes/Sealed/**"]

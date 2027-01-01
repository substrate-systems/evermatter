"""A rule that protects a page also stops the save of a second page of that name, by the engine as by Python.

A new page whose name is taken gets a number. Python asks the rules about the name without the number before it looks
whether the name is taken, so it refuses such a save. The engine has to ask the same question.

Each kind of save that numbers a name runs on the twins of `test_evidence_save_hunt.py`: once without a rule, where the engine
makes the numbered page, and once with a rule that names the first page.

Run it with the engine that ``EVERMATTER_READ_ENGINE_BINARY`` names:
``PYTHONPATH=src:tests:benchmarks:native pytest -p conftest native/test_numbered_names.py``.
"""

from __future__ import annotations

import os
from typing import Any

import pytest
import test_evidence_save_hunt as hunt
from test_evidence_save_hunt import bytes_that_are_no_pickle, twins, vault  # noqa: F401 - fixtures
from write_conformance import served
from write_conformance.sources import START

pytestmark = [
    pytest.mark.timeout(900),
    pytest.mark.skipif(served.BINARY not in os.environ, reason=f"{served.BINARY} names no engine"),
]

Step = dict[str, Any]


def _note(title: str, finding: str, tool: str = "create_note", **more: str) -> Step:
    # The names of the fields are not in the order of the alphabet, as those of a real caller are not.
    return {"tool": tool, "arguments": {
        "type": "insight", "title": title, "content": f"## Observations\n- [finding] {finding} ^one\n", **more,
        "unlinked_reason": "An invented page that stands alone."}}


def _source(title: str, content: str) -> Step:
    return {"tool": "save_source", "arguments": {"title": title, "source_kind": "app-note", "content": content}}


#: The first save of a store differs from the later ones, so another page comes before those that are compared.
WARM = _note("First of all", "The rope is dry")
#: For each kind of save: the page that takes the name, the steps before, the save of that page, and the save that
#: wants the same name.
KINDS: dict[str, tuple[str, list[Step], Step, Step]] = {
    "create_note": (
        "Insights/Pier ropes.md", [WARM],
        _note("Pier ropes", "Nine ropes hang on the pier"), _note("Pier ropes", "Two anchors were lost in fog")),
    "supersede_note": (
        "Insights/Pier ropes.md", [WARM, _note("Pier chains", "Four chains hang on the pier")],
        _note("Pier ropes", "Nine ropes hang on the pier"),
        _note("Pier ropes", "Two anchors were lost in fog", "supersede_note", note="Pier chains", why="An invented change.")),
    "save_source": (
        f"Sources/App notes/{START.date()}-pier-parts.md", [WARM],
        _source("Pier parts", "Nine planks were counted.\n"), _source("Pier parts", "Two ropes were cut.\n")),
}


def _third(kind: str) -> Step:
    """One more save that wants the name, by the tool that numbers it without a page to replace."""
    if kind == "save_source":
        return _source("Pier parts", "Six nails were bent.\n")
    return _note("Pier ropes", "Six knots came loose")


def _placed(plain: str, layout: str) -> str:
    """The page below the folder of the vault's rules. Only a nested vault keeps its insights in `Notes`."""
    return f"Notes/{plain}" if layout == "nested" and plain.startswith("Insights/") else plain


def _rule(path: str, base: str = "") -> Step:
    return {"tool": hunt.DISK, "arguments": {"path": f"{base}_access.yaml", "text": f"readonly: ['{path}']\n"}}


def _made(found: hunt.Twins) -> list[str | None]:
    """Who made each save: None is the engine, a reason is Python."""
    return [step.python_made for step in found.run.steps if step.tool in KINDS]


def _path(reply: dict[str, Any]) -> str:
    """The page that a save made. The reply of a note that takes the place of an older one names both, the older one first."""
    return reply["paths"][-1] if "paths" in reply else reply["path"]


@pytest.mark.parametrize("layout", hunt.LAYOUTS)
@pytest.mark.parametrize("kind", KINDS)
def test_more_pages_of_a_free_name_are_numbered_by_the_engine(twins: Any, kind: str, layout: str) -> None:  # noqa: F811
    plain, before, first, second = KINDS[kind]
    third = _third(kind)
    found = twins(layout, [*before, first, second, third])
    assert found.differences() == []
    assert _made(found) == [None] * (len(before) + 3)
    held, *numbered = (_path(step["reply"]) for step in found.engine["steps"][-3:])
    assert held == hunt.LAYOUTS[layout] + _placed(plain, layout)
    assert len({held, *numbered}) == 3


@pytest.mark.parametrize("layout", hunt.LAYOUTS)
@pytest.mark.parametrize("kind", KINDS)
def test_another_page_of_a_protected_name_is_refused_as_python_does(twins: Any, kind: str, layout: str) -> None:  # noqa: F811
    """The third save finds two pages of the name, so its number is not the first one that a page can get."""
    plain, before, first, second = KINDS[kind]
    base = hunt.LAYOUTS[layout]
    third = _third(kind)
    found = twins(layout, [*before, first, third, _rule(_placed(plain, layout), base), second])
    assert _made(found) == [None] * (len(before) + 2) + ["governance"]
    assert found.differences() == []
    reply = str(found.engine["steps"][-1]["reply"])
    assert "READONLY_PROTECTED" in reply, reply


def test_a_rule_for_another_page_leaves_the_numbered_page_to_the_engine(twins: Any) -> None:  # noqa: F811
    plain, before, first, second = KINDS["create_note"]
    found = twins("root", [_rule("Insights/Pier lamps.md"), *before, first, second])
    assert found.differences() == []
    assert _made(found) == [None] * 3
    assert _path(found.engine["steps"][-1]["reply"]) != plain

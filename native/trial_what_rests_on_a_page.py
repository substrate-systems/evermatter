"""What ``graph_context`` answers today to "what rests on this page", in an invented vault, and what plain links cost it.

The vault's own traversal profile follows dependency relations against their direction. The first part shows what the
answer holds for each way in which a page can rest on another. The second part adds pages that only link the page, and
counts how many of the pages that rest on it the answer still names. No limit here is a new one: the trial takes the
defaults of the call and the largest bounds that a profile may have. The engine must agree with Python on each answer.

``PYTHONPATH=src:tests pytest -s -p conftest native/trial_what_rests_on_a_page.py`` runs it.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_graph_context_parity import (  # noqa: E402
    Side,
    built_engine,  # noqa: F401
    coordinator_url,  # noqa: F401
    engine,  # noqa: F401
    overlay,
    page,
    release,  # noqa: F401
    run,
    runtime_dir,  # noqa: F401
    side,  # noqa: F401
)

pytestmark = pytest.mark.timeout(1500)

DEPENDENCY = ("depends_on", "derived_from", "evidenced_by")
PROFILES = {"schema_version": 1, "profiles": {"rests": {
    "extends": "decision", "direction": "incoming",
    "remove_families": ["implementation", "use", "mitigation", "resolution"]}}}
#: The defaults of the call, and the most that a profile lets a call ask for.
BOUNDS = {"defaults": {}, "largest": {"max_nodes": 200, "max_edges": 400}}


def name(key: str) -> str:
    """The name of the page or the line at the end of an edge."""
    return key.rsplit("/", 1)[-1].removesuffix(".md")


def related(*lines: str) -> str:
    return "\n## Relations\n" + "".join(f"- {line}\n" for line in lines)


def said(graph: dict) -> str:
    files = [node["title"] for node in graph["nodes"] if node["kind"] == "file"]
    return f"pages {files}; edges {len(graph['edges'])}; excluded {graph['excluded']}; truncation {graph['truncation']}"


@pytest.mark.parametrize("side", ["nested"], indirect=True)
def test_what_rests_on_a_page(side: Side) -> None:  # noqa: F811
    notes = side.notes
    footing = f"{notes}/Footing.md"
    pages = {
        **overlay(side, "traversal-profiles.yaml", PROFILES),
        footing: page(1, "Footing", "It carries [[Harbour wall]].\n\n## Observations\n- [finding] It bears ten tonnes ^load\n"
                      + related("depends_on [[Bedrock]]", "supports [[Harbour wall]]")),
        f"{notes}/Bedrock.md": page(2, "Bedrock", "Old stone."),
        f"{notes}/Harbour wall.md": page(3, "Harbour wall", "Long."),
        # One step away, each in its own way.
        f"{notes}/By a relation.md": page(10, "By a relation", related("depends_on [[Footing]]")),
        f"{notes}/By a line.md": page(11, "By a line", related("depends_on [[Footing#^load]]")),
        f"{notes}/By its header.md": page(12, "By its header", "Text.", sources=[f"[[{footing}]]"], evidence=[f"[[{footing}]]"]),
        f"{notes}/By a decision.md": page(
            13, "By a decision", "## Decision\n- id: pour\n- relations: depends_on: [[Footing]]\n\nPour it in May."),
        f"{notes}/Until last year.md": page(
            14, "Until last year", "## Decision\n- id: old\n- as_of: 2020-01-01\n- until: 2021-01-01\n- relations: depends_on: [[Footing]]\n\nIt stood."),
        f"{notes}/By another word.md": page(15, "By another word", related("rests_on [[Footing]]")),
        f"{notes}/Only a link.md": page(16, "Only a link", "See [[Footing]]."),
        # Two steps and three steps away.
        f"{notes}/Second step.md": page(20, "Second step", related("depends_on [[By a relation]]")),
        f"{notes}/After the decision.md": page(21, "After the decision", related("depends_on [[By a decision]]")),
        f"{notes}/Third step.md": page(22, "Third step", related("depends_on [[Second step]]")),
    }

    async def scenario() -> None:
        await side.fill(pages)
        for depth in (1, 2, 3):
            graph = await side.around(footing, traversal_profile="rests", depth=depth)
            print(f"\nTRIAL answer, depth {depth}: {said(graph)}")
            for edge in graph["edges"]:
                print(f"TRIAL   {edge['source_path'].rsplit('/', 1)[-1]}: {name(edge['src_key'])} --{edge['relation_type']}--> "
                      f"{name(edge['dst_key'])}{' (ended)' if edge['metadata'].get('history') else ''}")
            print(f"TRIAL   warnings {graph['warnings']}")

    run(side, scenario)


@pytest.mark.parametrize("side", ["nested"], indirect=True)
def test_what_plain_links_cost_the_answer(side: Side) -> None:  # noqa: F811
    notes = side.notes
    footing = f"{notes}/Footing.md"
    rests = {f"{kind} {at}": kind for kind in DEPENDENCY for at in range(8)}

    async def scenario() -> None:
        await side.fill({
            **overlay(side, "traversal-profiles.yaml", PROFILES),
            footing: page(1, "Footing", "It carries."),
            **{f"{notes}/{title}.md": page(100 + at, title, related(f"{kind} [[Footing]]"))
               for at, (title, kind) in enumerate(rests.items())}})
        plain = 0
        for upto in (0, 200, 400, 600, 1200, 3000):
            await side.fill({f"{notes}/Plain {at}.md": page(1000 + at, f"Plain {at}", "See [[Footing]].") for at in range(plain, upto)})
            plain = upto
            touching = side.rows("SELECT count(*) FROM graph_edges WHERE src_key = ?1 OR dst_key = ?1", f"file:{footing}")[0][0]
            for bounds, given in BOUNDS.items():
                for asked, more in (("profile", {}), ("profile and relation_types", {"relation_types": list(DEPENDENCY)})):
                    graph = await side.around(footing, traversal_profile="rests", **given, **more)
                    found = {node["title"] for node in graph["nodes"]} & set(rests)
                    print(f"\nTRIAL cost: {plain} plain links, {touching} edges at the page, {bounds}, by {asked}: "
                          f"{len(found)} of {len(rests)} found; {graph['truncation']}")

    run(side, scenario)

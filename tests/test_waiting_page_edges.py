"""What each reader of graph edges answers about a page that waits for indexing (OpenSpec change
`keep-recall-available-during-pending-recovery`).

A saved page waits until its index work is done. The graph can then hold the edges of its older text, or none yet.
Above the hydration limit a plain search finds such a page by its words. A search that reads edges does not: it
answers as if the word index did not hold the page either, so no edge of the page is served and none is missed.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import test_pending_recall_delta as delta
from test_pending_recall_delta import _lane2_state, managed_runtime  # noqa: F401

from evermatter import (
    commands,
    corpus_aware,
    entity_registry,
    epistemic_graph,
    freshness,
    lexstore,
    memory_context,
    pending_recall,
    topic_brief,
)
from evermatter import (
    find as find_module,
)

pytestmark = [
    pytest.mark.skipif(not lexstore.fts5_available(), reason="SQLite build lacks FTS5"),
    pytest.mark.usefixtures("managed_runtime"),
]

NOTES = "Knowledge Base/Notes"
HARBOUR, PIER, LAMP, WICK = (f"{NOTES}/{name}.md" for name in ("harbour", "pier", "lamp", "wick"))
KEEPER = "Knowledge Base/Entities/People/aria-vale.md"
PAGES = {HARBOUR: "harbour", PIER: "pier", LAMP: "lamp", WICK: "wick", KEEPER: "keeper"}
#: The relations that the older text of `HARBOUR`, which the graph holds, and its newest text name.
RELATIONS = {"kept": (True, True), "dropped": (True, False), "new": (False, True)}
CURRENCY = {"unit.dimension": {"$eq": "currency"}}


def _page(name: str, word: str, *, day: int = 1, relations: str = "") -> str:
    return delta._page(
        title=name.capitalize(), updated=f"2026-03-{day:02d}",
        exomem_id=f"11111111-aaaa-4aaa-8aaa-{len(name):08d}{ord(name[0]):04d}",
        body=(
            f"Two coastal friends wrote {word} in the {name} log.\n\n- [config] The {name} is {word} ^{name}\n"
            + (f"\n## Relations\n\n{relations}" if relations else "")
        ),
    )


def _harbour(word: str, *, day: int, related: bool) -> str:
    relations = f"- supersedes [[{PIER[:-3]}]]\n- relates_to [[{KEEPER[:-3]}]]\n" if related else ""
    return _page("harbour", word, day=day, relations=relations)


def _names(hits: list[dict[str, Any]]) -> set[str]:
    return {PAGES[path] for hit in hits if (path := hit.get("path") or hit.get("parent_path")) in PAGES}


def _supersedes(edges: list[dict[str, Any]]) -> set[str]:
    """`source > target` of each such relation."""
    def name(key: str) -> str:
        return next((name for path, name in PAGES.items() if path in str(key)), str(key))

    return {
        f"{name(edge['src_key'])} > {name(edge['dst_key'])}"
        for edge in edges if edge["relation_type"] == "supersedes"
    }


def _ask(vault: Path, query: str = "", **options: Any) -> dict[str, Any]:
    return commands.op_ask_memory(vault, query=query, scope="kb-only", detail="full", **options)


def _related(vault: Path, **options: Any) -> set[str]:
    return _names(_ask(vault, mode="keyword", **options)["hits"])


def _in_dimension(vault: Path, operator: str) -> set[str]:
    condition = {"unit.dimension": {operator: "currency"}}
    return _names(_ask(vault, "coastal", mode="keyword", result_level="unit", filters=condition)["hits"]) | _names(
        _ask(vault, mode="keyword", filters={"$and": [condition, {"unit.category": {"$eq": "config"}}]})["hits"]
    )


def _replaced(vault: Path) -> set[str]:
    """The units that the group of the dimension marks as replaced by another one."""
    hits = _ask(vault, mode="keyword", filters=CURRENCY)["hits"]
    return {PAGES[hit.get("path") or hit["parent_path"]] for hit in hits if "replaced" in str(hit)}


def _graph_lane(vault: Path) -> set[str]:
    """`seed > page` of each page that a search finds through the graph."""
    found = [hit for word in ("zetanew", "zetapier") for hit in _ask(vault, word, mode="hybrid")["hits"]]
    return {f"{PAGES[hit['graph']['seed']]} > {PAGES[hit['path']]}" for hit in found if hit.get("graph")}


def _referents(vault: Path) -> set[str]:
    """The pages whose edges name a person that the question asks for."""
    # The service builds the registry of the persons beside the first question.
    now = freshness.recall_checkpoint(vault, "kb")
    entity_registry.load_entity_registry(vault, freshness_key=now, expected_recall_checkpoint=now)
    block = _ask(vault, "my two coastal friends", mode="hybrid")["referents"]
    assert block["resolved"] or block["candidates"], "control: the question names a person"
    return {name for path, name in PAGES.items() if path != KEEPER and path in str(block)}


def _pack(vault: Path) -> set[str]:
    packed = _ask(vault, "coastal", mode="keyword", deep=True)["pack"]["packed_paths"]
    return {PAGES[path] for path in packed if path == HARBOUR}


def _pack_edges(vault: Path) -> set[str]:
    graph = _ask(vault, "zetanew", mode="keyword", deep=True, graph_enrich=True)["pack"]["graph"]
    return _supersedes(graph["edges"])


def _context(vault: Path) -> set[str]:
    return _supersedes((memory_context.assemble_context(vault, query="zetanew").get("graph") or {}).get("edges") or [])


def _brief(vault: Path) -> set[str]:
    """The pages of the brief that the words find, each marked when the brief says that it is stale."""
    brief = topic_brief.read(vault, "zetanew")
    if not brief.get("seed"):
        return {brief["state"]}
    pages = {brief["seed"]["path"], *(item["path"] for item in brief["items"])}
    return {PAGES[path] + ("?" if brief["stale"] else "") for path in pages}


def _suggested(vault: Path) -> set[str]:
    """The pages that a draft with the page's words should link to."""
    suggestions = corpus_aware.suggest_related(vault, title="zetanew", body="")
    return {PAGES[item.path] for item in suggestions if item.path in PAGES}


READERS: dict[str, Callable[[Path], set[str]]] = {
    "relation filter": lambda vault: _related(vault, relations=["supersedes"]),
    "relations of the page at the other end": lambda vault: _related(vault, relation_of=PIER),
    "relations of the waiting page": lambda vault: _related(vault, relation_of=HARBOUR),
    "units in a dimension": lambda vault: _in_dimension(vault, "$eq"),
    "units not in a dimension": lambda vault: _in_dimension(vault, "$ne"),
    "marks of a dimension group": _replaced,
    "graph lane": _graph_lane,
    "referents": _referents,
    "pack": _pack,
    "pack with graph": _pack_edges,
    "context of a question": _context,
    "topic brief": _brief,
    "related pages": _suggested,
}


@pytest.fixture
def low_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pending_recall, "PENDING_HYDRATION_LIMIT", 2)


def _forget() -> None:
    pending_recall.reset()
    find_module.reset_page_and_result_caches()
    topic_brief._CACHE.clear()


def _publish(vault: Path, batch_id: str, *changes: tuple[str, str | None, str]) -> None:
    delta._publish_change(
        vault, batch_id=batch_id, generation="generation-edges",
        changes=tuple((rel, before, after, None) for rel, before, after in changes),
    )


def _settled(vault: Path, harbour: str) -> None:
    """Every index holds each page as it is, and no page waits."""
    delta._seed_corpus(vault)
    delta._write(vault, HARBOUR, harbour)
    delta._write(vault, PIER, _page("pier", "zetapier"))
    delta._write(vault, LAMP, _page("lamp", "zetalamp", relations=f"- supersedes [[{WICK[:-3]}]]\n"))
    delta._write(vault, WICK, _page("wick", "zetawick"))
    delta._write(vault, KEEPER, (
        "---\ntype: entity\ntitle: Aria Vale\nentity_type: person\nstatus: active\nrelationship: friend\n"
        "updated: 2026-03-01\n---\n# Aria Vale\n\nKeeps the books.\n"
    ))
    delta._prime(vault)
    epistemic_graph.EpistemicGraphIndex(vault).rebuild_all()


def _saved(vault: Path, relation: str, *, above: bool) -> str:
    """`HARBOUR` is saved again and waits. The graph and the word index hold its older text."""
    before, after = RELATIONS[relation]
    old = _harbour("zetaold", day=1, related=before)
    new = _harbour("zetanew", day=2, related=after)
    _settled(vault, old)
    _publish(vault, "batch-harbour", (HARBOUR, old, new))
    if above:
        _publish(vault, "batch-burst", *(
            (f"{NOTES}/waiting-{index}.md", None, _page(f"waiting-{index}", "zetawaits")) for index in range(3)
        ))
    _forget()
    assert pending_recall.overlay(vault).outcome == ("degraded" if above else "ready")
    return new


def _index(vault: Path, text: str) -> None:
    """The word index takes the newest text. The page keeps waiting, because the graph does not have it."""
    store = lexstore.get_store(vault)
    assert store.upsert_paths([vault / HARBOUR]) is True
    assert store.page_content_hashes([HARBOUR])[HARBOUR] == delta._digest(text)
    _forget()


def _answers(vault: Path) -> dict[str, set[str]]:
    answers = {}
    for name, read in READERS.items():
        _forget()
        answers[name] = read(vault)
    return answers


#: Above the limit the answers name no edge of the page itself. The page at the other end answers from the edges that
#: the graph holds, which is all that main knows too.
ABOVE: dict[bool, dict[str, set[str]]] = {
    True: {
        "relation filter": {"lamp", "pier", "wick"},
        "relations of the page at the other end": set(),
        "relations of the waiting page": {"keeper", "pier"},
        "units in a dimension": {"lamp", "pier", "wick"},
        "units not in a dimension": set(),
        "marks of a dimension group": {"pier", "wick"},
        "graph lane": set(),
        "referents": set(),
        "pack": set(),
        "pack with graph": set(),
        "context of a question": set(),
        "topic brief": {"index_warming"},
        "related pages": set(),
    },
}
ABOVE[False] = ABOVE[True] | {
    "relation filter": {"lamp", "wick"},
    "relations of the waiting page": set(),
    "units in a dimension": {"lamp", "wick"},
    "units not in a dimension": {"pier"},
    "marks of a dimension group": {"wick"},
}
#: Below the limit the page is found, and it answers relation and dimension filters by the edges that the graph holds,
#: also when its newest text says otherwise. That is a known gap, and the reply says that pages are still being indexed.
BELOW: dict[bool, dict[str, set[str]]] = {
    True: ABOVE[True] | {
        "relation filter": {"harbour", "lamp", "pier", "wick"},
        "relations of the page at the other end": {"harbour"},
        "units in a dimension": {"harbour", "lamp", "pier", "wick"},
        "pack": {"harbour"},
        "pack with graph": {"harbour > pier"},
        "context of a question": {"harbour > pier"},
        "topic brief": {"harbour?"},
        "related pages": {"harbour"},
    },
    False: ABOVE[False] | {
        "units not in a dimension": {"harbour", "pier"}, "pack": {"harbour"}, "topic brief": {"harbour?"},
        "related pages": {"harbour"},
    },
}


@pytest.mark.parametrize("relation", RELATIONS)
@pytest.mark.parametrize("above", [True, False], ids=["above-the-limit", "below-the-limit"])
def test_no_reader_of_edges_takes_a_waiting_page_for_a_settled_one(
    tmp_path: Path, low_limit: None, relation: str, above: bool
) -> None:
    """Above the limit no answer changes when the word index takes the newest text of the page."""
    text = _saved(tmp_path, relation, above=above)
    in_graph, _in_text = RELATIONS[relation]
    if above:
        assert _answers(tmp_path) == ABOVE[in_graph]
    _index(tmp_path, text)
    assert _answers(tmp_path) == (ABOVE if above else BELOW)[in_graph]


def test_each_reader_answers_from_the_edges_of_a_settled_page(tmp_path: Path) -> None:
    """The control: the same questions find the edges when no page waits."""
    _settled(tmp_path, _harbour("zetanew", day=2, related=True))
    assert _answers(tmp_path) == BELOW[True] | {
        "graph lane": {"harbour > keeper", "harbour > pier", "pier > harbour"},
        "referents": {"harbour"},
        "topic brief": {"harbour"},
        "related pages": {"harbour", "keeper", "pier"},
    }


@pytest.mark.parametrize("mode", ["keyword", "hybrid"])
def test_a_plain_search_above_the_limit_finds_the_page_by_its_words(
    tmp_path: Path, low_limit: None, mode: str
) -> None:
    """The other half of the rule: a search that reads no edge does not wait for the graph."""
    text = _saved(tmp_path, "dropped", above=True)
    assert _names(_ask(tmp_path, "zetanew", mode=mode)["hits"]) == set()
    _index(tmp_path, text)
    _forget()
    assert _names(_ask(tmp_path, "zetanew", mode=mode)["hits"]) == {"harbour"}

"""The list of the functions that decide what a caller sees of a page.

Each entry stands under what withholds an excluded page there.

`_access.yaml` withholds a page from a restricted caller in two places: the content floor of a
decision about one path, and the inner governed view of the store. A new function that decides in
another way would answer for an excluded page.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from pathlib import Path

import evermatter
from evermatter.vault_store import governed_views

SOURCE = Path(evermatter.__file__).parent
#: The functions that decide: about one path, about the scopes that a path is in, and about a class
#: of paths.
KERNEL = {"_decide_path", "_decision_from_scopes", "scope_set_level"}
_VIEW = re.compile(rf"\b({'|'.join(sorted(governed_views.PUBLIC_VIEWS))})\b")
_EGRESS = "governance/egress.py"

#: Every function that calls one, or that names a governed view in a text. A new function is added
#: here with its reason. One that decides from scopes or classes alone knows no path, so it must ask
#: `_access.yaml` itself.
DECIDERS = {
    "`_decide_path` asks the content floor of the path": {
        *(
            f"{_EGRESS}:{name}"
            for name in (
                "_ArtifactReferenceGate._permits",
                "_PacketRelease.decide",
                "_annotate_page",
                "_annotate_page._below_floor",
                "_decide_path",
                "_visible_candidates",
                "annotate_dataset",
                "annotate_hits.decide",
                "container_parent_allows",
                "direct_text_references_verdict",
                "filter_withheld_entries._permitted",
                "guard_graph_context",
                "guard_referents",
                "owner_only_aggregate",
                "page_release_filter.released",
                "page_visibility",
                "path_levels",
                "pointer_release.releasable",
                "release_level_for",
                "release_strip_resolver.strip_for",
                "release_walk_filter._verdict",
            )
        ),
        "governance/inspection.py:inspect_operation.projected",
    },
    "it decides many paths by their scopes, and asks `_access.yaml` for each path": {
        f"{_EGRESS}:_stored_admission_many",
        f"{_EGRESS}:reply_reference_index.admit_owners",
    },
    "it decides a class or a set of scopes, and answers for no page": {
        f"{_EGRESS}:scope_set_level",
        "sensitivity_classes.py:disclosure",
    },
    "it fills the inner governed view, which asks `_access.yaml` before a level": {
        "governance/admitted_view.py:AdmittedView.ensure_built",
        "governance/admitted_view.py:AdmittedView.stale_level",
    },
    "it reads a view over the inner governed view": {
        *(
            f"embedding_index.py:EmbeddingIndex.{name}"
            for name in (
                "_search",
                "best_chunks",
                "page_scorer",
                "search",
                "search_many",
                "search_semantic_units",
                "select_chunks",
            )
        ),
        "epistemic_graph.py:GraphView._unit_parent_rows",
        "find.py:FreshnessSnapshot._named_cut",
        "find.py:_released_parents",
        "find_candidates.py:collect_candidates.score_listed",
        "find_candidates.py:collect_candidates.search_rows",
        f"{_EGRESS}:request_caller_cut",
        "graph_released.py:Released.edge",
        "graph_released.py:Released.node",
        "graph_released.py:Released.page",
        "lexstore.py:_released_cut",
        "vault.py:_released_inbound_candidates",
        "vault_store/unit_anchors.py:lookup_many",
        "viewer_map.py:_viewer_map",
        "viewer_map.py:_viewer_map.store_edge_rows",
    },
    "a table that a module declares: the views, and what the guard and the registry say of them": {
        "vault_store/governed_views.py:",
        "vault_store/sidecar_registry.py:",
        "vault_store/store_guard.py:",
    },
}


def _deciding(tree: ast.Module) -> Iterator[str]:
    """The functions of a module that use the kernel or name a view. A docstring names no view."""

    def visit(node: ast.AST, inside: tuple[str, ...]) -> Iterator[str]:
        for child in ast.iter_child_nodes(node):
            if isinstance(node, ast.Expr) and isinstance(child, ast.Constant):
                continue
            called = (
                getattr(child, "attr", getattr(child, "id", None))
                if isinstance(child, ast.Attribute | ast.Name)
                else None
            )
            text = (
                child.value
                if isinstance(child, ast.Constant) and isinstance(child.value, str)
                else ""
            )
            if called in KERNEL or _VIEW.search(text):
                yield ".".join(inside)
            named = isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef)
            yield from visit(child, (*inside, child.name) if named else inside)

    return visit(tree, ())


def test_each_function_that_decides_what_a_caller_sees_of_a_page_is_in_the_list() -> None:
    found = set()
    for path in SOURCE.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        if _VIEW.search(text) or any(name in text for name in KERNEL):
            found |= {
                f"{path.relative_to(SOURCE).as_posix()}:{name}"
                for name in _deciding(ast.parse(text))
            }
    listed = set().union(*DECIDERS.values())
    assert (found - listed, listed - found) == (set(), set())


def test_the_list_finds_a_new_decider() -> None:
    """A call, a call through a module, a reference handed on, and the text of a statement."""
    source = '''
class Reader:
    """Reads released_pages."""
    def rows(self): return self.conn.execute(f"SELECT path FROM released_inbound {self.where}")
def one(path):
    def inner(): return egress._decide_path(path)
    return inner
def many(paths): return map(scope_set_level, paths)
def neither(released_pages): return released_pages
'''
    assert set(_deciding(ast.parse(source))) == {"Reader.rows", "one.inner", "many"}

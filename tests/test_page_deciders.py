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
KERNEL = {
    "_decide_markdown_snapshot",
    "_decide_path",
    "_decision_from_scopes",
    "_release_level_for_path_only_snapshot",
    "evaluate_path_only",
    "scope_set_level",
}
#: The policy's own decision. Other modules have a `decide` too, so it counts by where it comes from.
_DECISION, _DECISION_HOMES = "decide", {"decisions", "governance"}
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
    "it asks `_access.yaml` for the path itself, or a content floor that does": {
        *(
            f"{_EGRESS}:{name}"
            for name in (
                "_release_level_for_markdown_snapshot",
                "_release_level_for_path_only_snapshot",
                "_release_level_for_path_only_snapshot.place",
                "browse_path_concealment.concealed",
                "pending_identity_candidates",
                "preview_may_materialize",
                "store_notice_filter.permits",
            )
        ),
        "artifact_recovery.py:permits_restore_notice",
        "deferred_write_advisory.py:_path_authority_allows",
        "read_engine_client.py:_released_whole",
        "registry_history.py:_require_snapshot_admission",
    },
    "it takes the level from one of those functions, or runs after one": {
        *(
            f"{_EGRESS}:{name}"
            for name in (
                "_decide_markdown_snapshot",
                "release_level_for_file",
                "release_level_for_path_only",
            )
        ),
        "source_imports.py:_released_upload_payload",
        "source_imports.py:upload_receipt_releasable",
        "upload_handoff.py:visible_saved_receipt",
        "vocabulary/contract.py:_history_storage_level",
        "vocabulary/contract.py:_raw_registry_refusal",
    },
    "a collection asks `_access.yaml` for the paths of its rows (`content_available`)": {
        "collection_store/governance.py:OperationAuthorization._allows_path_metadata",
        "collection_store/governance.py:OperationAuthorization._projection_decision",
        "collection_store/governance.py:OperationAuthorization._scope_decision",
        "collection_store/governance.py:OperationAuthorization._scopes_decision",
        "collection_store/history.py:PageContext._allows",
    },
    "it answers a restricted caller nothing": {
        f"{_EGRESS}:browse_omission_visibility.visibility",
    },
    "one part of the content floor, which asks `_access.yaml` before it": {
        "governance/connector_boundary.py:permits",
    },
    "it decides a class or a set of scopes, or names the scopes, and answers for no page": {
        *(
            f"{_EGRESS}:{name}"
            for name in (
                "_decision_from_scopes",
                "file_scopes",
                "scope_set_level",
            )
        ),
        "governance/connector_boundary.py:_writable",
        "governance/lifecycle.py:_scope_ids",
        "governance/membership.py:_container_membership",
        "governance/membership.py:_describing_scopes",
        "governance/membership.py:_path_only_outcome",
        "governance/membership.py:live_inherited_scopes",
        "governance/name_disclosure.py:withholder.reaches_a_reader_that_may_not_read",
        "governance/projection_authorization.py:build_authorization_map",
        "governance/projections.py:enumerate_projection_variants",
        "governance/projections.py:page_reader_states",
        "sensitivity_classes.py:disclosure",
        "source_capture.py:require_authority",
        "vocabulary/contract.py:RegistryAdmission._recheck",
        "vocabulary/contract.py:_capture_admission",
    },
    "it asks for the parents that `_access.yaml` withholds from the caller, and the page's own place is asked before": {
        "governance/connector_boundary.py:_membership_sets",
    },
    "it guards a write or a restore, or shows the owner a change of the policy": {
        "governance/connector_boundary.py:require_write",
        "governance/lifecycle.py:_is_governed_for_restore",
        "governance/tool.py:_FileMembership.decide",
        "governance/tool.py:_memberships_for_path",
    },
    "the reference form of the policy's decision, which no reader calls": {
        "governance/__init__.py:",
        "governance/__init__.py:decide_paths",
    },
    "it fills the inner governed view, which asks `_access.yaml` before a level": {
        "governance/admitted_view.py:AdmittedView.ensure_built",
        "governance/admitted_view.py:AdmittedView._judge_stale",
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
        "find_candidates.py:_waiting_pages",
        "find_candidates.py:collect_candidates.score_listed",
        "find_candidates.py:collect_candidates.search_rows",
        f"{_EGRESS}:request_caller_cut",
        "graph_released.py:Released.edge",
        "graph_released.py:Released.edges_by_page",
        "graph_released.py:Released.node",
        "graph_released.py:Released.page",
        "lexstore.py:_released_cut",
        "vault.py:_released_inbound_candidates",
        "vault_store/unit_anchors.py:lookup_many",
        "viewer_map.py:_viewer_map",
        "viewer_map.py:_viewer_map.store_edge_rows",
        "viewer_map.py:released_file_nodes",
    },
    "a table that a module declares: the views, and what the guard and the registry say of them": {
        "vault_store/governed_views.py:",
        "vault_store/sidecar_registry.py:",
        "vault_store/store_guard.py:",
    },
}


#: The kernel's reads of a page's scopes, which take in the scopes of its parent. `resolve_bytes=False` reads no parent.
_SCOPES = {
    "evaluate_path_only", "evaluate_snapshot", "file_scopes", "held_scope_basis", "live_inherited_scopes", "page_scopes",
    "_markdown_scopes",
}
#: What reads them without a parent that `_access.yaml` withholds: from one caller, or from every later reader.
_FOR_A_CALLER = {"deciding_scopes", "excluded_parents", "excluded_parents_absent"}
#: Every other function that reads them. A new function that decides for one caller is not added here: it asks
#: `egress.excluded_parents`, or a restricted caller could tell an excluded parent from a missing one.
CALLER_INDEPENDENT = {
    "part of a read that its caller puts under one": {
        f"{_EGRESS}:_markdown_scopes",
        f"{_EGRESS}:file_scopes",
        f"{_EGRESS}:page_scopes",
        "governance/lifecycle.py:_scope_ids",
        "governance/membership.py:ParentSubjects.scopes",
        "governance/membership.py:_container_membership",
        "governance/membership.py:_describing_scopes",
        "governance/membership.py:_path_only_outcome",
        "governance/membership.py:_split_scope_basis",
        "governance/membership.py:held_scope_basis",
        "governance/membership.py:live_inherited_scopes",
    },
    "it keeps or records scopes that are the same for every caller, and a later read decides": {
        "governance/catalog_publication.py:catalog_item",
        "governance/scope_sets.py:_inheriting_row",
        "reclassify_source.py:_record_held_row",
    },
    "it compares the readers of two pages, and names the access tier of each beside the scopes": {
        "transcript_links.py:disclosure_of",
    },
    "it shows the owner a change of the policy": {
        "governance/tool.py:_memberships_for_path",
    },
    "a collection's row or a registry's file has no parent page": {
        "collection_store/governance.py:OperationAuthorization._projection_decision",
        "vocabulary/contract.py:RegistryAdmission._recheck",
        "vocabulary/contract.py:_capture_admission",
    },
}


def _reading_scopes(tree: ast.Module) -> Iterator[str]:
    """The functions of a module that read a page's scopes with its parent's, and not for one caller."""
    def called(node: ast.AST) -> str:
        if not isinstance(node, ast.Call):
            return ""
        name = getattr(node.func, "attr", getattr(node.func, "id", ""))
        if name == "evaluate" and getattr(getattr(node.func, "value", None), "id", "").startswith("membership"):
            return "evaluate_snapshot"
        bytes_unread = any(
            word.arg == "resolve_bytes" and isinstance(word.value, ast.Constant) and word.value.value is False
            for word in node.keywords
        )
        return "" if bytes_unread else name

    def visit(node: ast.AST, inside: tuple[str, ...], asked: bool) -> Iterator[str]:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            asked = asked or any(called(item) in _FOR_A_CALLER for item in ast.walk(node))
        for child in ast.iter_child_nodes(node):
            if called(child) in _SCOPES and not asked:
                yield ".".join(inside)
            named = isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef)
            yield from visit(child, (*inside, child.name) if named else inside, asked)

    return visit(tree, (), False)


def _decision_names(tree: ast.Module) -> set[str]:
    """The names under which a module imports the policy's decision."""
    return {
        alias.asname or alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
        and (node.module or "").split(".")[-1] in _DECISION_HOMES
        for alias in node.names
        if alias.name == _DECISION
    }


def _deciding(tree: ast.Module) -> Iterator[str]:
    """The functions of a module that use the kernel or name a view. A docstring names no view."""
    decisions = _decision_names(tree)

    def decides(node: ast.AST, own: bool) -> bool:
        if isinstance(node, ast.Attribute):
            return node.attr in KERNEL or (
                node.attr == _DECISION
                and getattr(node.value, "id", None) in {*_DECISION_HOMES, "egress"}
            )
        return isinstance(node, ast.Name) and (
            node.id in KERNEL or (node.id in decisions and not own)
        )

    def visit(node: ast.AST, inside: tuple[str, ...], own: bool = False) -> Iterator[str]:
        # A function can define a `decide` of its own, and calls inside it then mean that one.
        own = own or (
            isinstance(node, ast.FunctionDef)
            and any(isinstance(item, ast.FunctionDef) and item.name in decisions for item in ast.walk(node)
                    if item is not node)
        )
        for child in ast.iter_child_nodes(node):
            if isinstance(node, ast.Expr) and isinstance(child, ast.Constant):
                continue
            text = (
                child.value
                if isinstance(child, ast.Constant) and isinstance(child.value, str)
                else ""
            )
            if decides(child, own) or _VIEW.search(text):
                yield ".".join(inside)
            named = isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef)
            yield from visit(child, (*inside, child.name) if named else inside, own)

    return visit(tree, ())


def test_each_function_that_decides_what_a_caller_sees_of_a_page_is_in_the_list() -> None:
    found = set()
    for path in SOURCE.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        if _VIEW.search(text) or any(name in text for name in {*KERNEL, _DECISION}):
            found |= {
                f"{path.relative_to(SOURCE).as_posix()}:{name}"
                for name in _deciding(ast.parse(text))
            }
    listed = set().union(*DECIDERS.values())
    assert (found - listed, listed - found) == (set(), set())


def test_the_list_finds_a_new_decider() -> None:
    """A call, a call through a module, a reference handed on, and the text of a statement."""
    source = '''
from .governance.decisions import decide as verdict
class Reader:
    """Reads released_pages."""
    def rows(self): return self.conn.execute(f"SELECT path FROM released_inbound {self.where}")
def alone(scopes): return verdict(scopes)
def by_module(scopes): return egress.decide(scopes)
def scoped(root, path): return membership.evaluate_path_only(root, path)
def level(root, path): return egress._release_level_for_path_only_snapshot(root, path)
def another(row):
    def decide(row): return row
    return decide(row)
def one(path):
    def inner(): return egress._decide_path(path)
    return inner
def many(paths): return map(scope_set_level, paths)
def neither(released_pages): return released_pages
'''
    assert set(_deciding(ast.parse(source))) == {
        *("Reader.rows", "alone", "by_module", "level", "many", "one.inner", "scoped")
    }


def test_each_function_that_reads_scopes_asks_for_the_parents_of_its_caller_or_says_why_not() -> None:
    found = set()
    for path in SOURCE.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        if "membership" in text or any(name in text for name in _SCOPES):
            found |= {f"{path.relative_to(SOURCE).as_posix()}:{name}" for name in _reading_scopes(ast.parse(text))}
    listed = set().union(*CALLER_INDEPENDENT.values())
    assert (found - listed, listed - found) == (set(), set())


def test_a_new_read_of_scopes_is_found_unless_it_asks_for_its_caller() -> None:
    source = '''
def bare(page): return membership.evaluate_snapshot(page)
def short(page): return membership_module.evaluate(page)
def path_alone(path): return membership.evaluate_path_only(path, resolve_bytes=False)
def under(page):
    with egress.excluded_parents(root, who):
        return membership.evaluate_snapshot(page)
def handed(page): return deciding_scopes(root, who, lambda unproven: file_scopes(page))
class Reader:
    def by_path(self, path): return membership.evaluate_path_only(path)
'''
    assert set(_reading_scopes(ast.parse(source))) == {"bare", "short", "Reader.by_path"}

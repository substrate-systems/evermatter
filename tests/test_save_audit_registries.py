"""What the daily audit says of a save of a registry and of the binding of a project (`save_audit_registries`).

Python's own tool makes each save, in a vault of either layout, and the test leaves beside it what the core leaves. For a wrong one
the test commits another text than Python's plan has, changes the reply, or keeps another request in the journal than the one that
was carried out.
"""

from __future__ import annotations

import copy
from collections.abc import Callable, Mapping
from dataclasses import replace
from typing import Any

import pytest
from test_managed_collections_migration import coordinator_url  # noqa: F401 - a fixture
from test_save_audit import audited, room  # noqa: F401 - a fixture
from test_save_audit_asked import judged
from test_save_audit_files import marked
from test_save_audit_moves import (  # noqa: F401 - a fixture among them
    Harbour,
    called,
    harbour,
    left_by_core,
    planned,
)
from test_vault_store_default_migration import vault_root  # noqa: F401 - a fixture

from evermatter import kbdir, save_audit_registries
from evermatter.save_audit_names import OTHER_VERSION
from evermatter.save_audit_others import OTHER_PAGE
from evermatter.save_audit_pages import PYTHON_REFUSES, REPLACED_TEXT
from evermatter.vault_store import write

pytestmark = pytest.mark.timeout(900)

COMMAND = "schema_memory"
SAVE, RESTORE, BIND, UNBIND = "schema.save", "schema.restore", "schema.bind_project", "schema.unbind_project"
FORMS = {"subject": "document-forms", "why": "An invented harbour word."}
CHART = {"upsert": {"pilot-chart": {"label": "Pilot chart", "aliases": ["pilot charts"]}}}
PLAN = {"upsert": {"berth-plan": {"label": "Berth plan"}}}
KITE, LAMP = "example.org/tools/kite", "https://example.org/tools/lamp.git"
PROJECTS = "projects:\n  harbour:\n    folder: Harbour\n    category: uncategorized\n  quay:\n    folder: Quay\n    category: uncategorized\n"


def saved(
    harbour: Harbour, operation: str, arguments: Mapping[str, Any], *, journal: Mapping[str, Any] | None = None,  # noqa: F811
    reply: Callable[[dict[str, Any]], None] | None = None,
) -> tuple[str, dict[str, Any]]:
    """Have Python make a save and leave what the core leaves with it: its token, and Python's reply. The journal has ``journal`` for
    the arguments that differ, and ``reply`` changes what the core answered."""
    mark, arguments = marked(harbour.root), dict(arguments)
    leaf = called(harbour.root, operation, arguments)
    told = copy.deepcopy(leaf)
    if reply is not None:
        reply(told)
    return left_by_core(harbour, operation, {**arguments, **(journal or {})}, told, mark, command=COMMAND), leaf


def chart(harbour: Harbour) -> tuple[str, dict[str, Any]]:  # noqa: F811
    """The first save of the registry of document forms."""
    return saved(harbour, SAVE, {**FORMS, "proposal": CHART, "expected_hash": "none"})


def hash_of(leaf: Mapping[str, Any]) -> str:
    return leaf["saved"]["content_hash"]


def with_projects(harbour: Harbour) -> None:  # noqa: F811
    harbour.write({kbdir.managed_join("_Schema/project-keys.yaml"): PROJECTS})


def test_right_saves_of_registries_and_bindings_have_no_difference(harbour):  # noqa: F811
    """Catches a rule that blames what Python itself saves: a new overlay, one that stands, a version that comes back, the binding
    of a folder and of a repository, and the end of one."""
    with_projects(harbour)
    _, first = chart(harbour)
    _, second = saved(harbour, SAVE, {**FORMS, "proposal": {**PLAN, "alias": {"pilot-chart": ["pilot map"]}}, "expected_hash": hash_of(first)})
    _, third = saved(harbour, RESTORE, {**FORMS, "version": second["saved"]["history"]["version"], "expected_hash": hash_of(second)})
    saved(harbour, SAVE, {**FORMS, "proposal": {"remove": ["pilot-chart"]}, "expected_hash": hash_of(third)})
    for target in (KITE, LAMP, "/srv/invented/harbour"):
        saved(harbour, BIND, {"project": "harbour", "target": target})
    saved(harbour, UNBIND, {"target": KITE})
    assert judged(audited(harbour.root)) == ({}, {}, 8)


def _said(change: Callable[[dict[str, Any]], None]) -> Callable[[dict[str, Any]], None]:
    return lambda leaf: change(leaf["saved"])


#: What the journal or the reply of a save of ``PLAN`` has in place of the truth, and the classes that the audit names for it. The
#: header of a kept version is judged by the overlay that stands, so a request for another key does not blame it.
WRONG: dict[str, tuple[dict[str, Any], Callable[[dict[str, Any]], None] | None, set[str]]] = {
    "another text was read": ({"expected_hash": "0" * 64}, None, {OTHER_VERSION}),
    "another label was asked for": ({"proposal": {"upsert": {"berth-plan": {"label": "Berth list"}}}}, None, {REPLACED_TEXT}),
    "another key was asked for": (
        {"proposal": {"upsert": {"sail-plan": {"label": "Sail plan"}}}}, None, {REPLACED_TEXT, save_audit_registries.SAID}),
    "a proposal that Python refuses": ({"proposal": {"upsert": {"Berth Plan": {}}}}, None, {PYTHON_REFUSES}),
    "another reason was given": ({"why": "Another reason."}, None, {save_audit_registries.KEPT_HEADER}),
    "the reply has another hash": ({}, _said(lambda told: told.update(content_hash="0" * 64)), {save_audit_registries.SAID}),
    "the reply has another key": ({}, lambda leaf: leaf.update(changed_keys=["sail-plan"]), {save_audit_registries.SAID}),
    "the reply has no kept version": ({}, _said(lambda told: told.update(history=None)), {save_audit_registries.KEPT, OTHER_PAGE}),
}


@pytest.mark.parametrize("case", WRONG)
def test_a_registry_that_was_saved_otherwise_than_asked_is_found(harbour, case):  # noqa: F811
    journal, reply, classes = WRONG[case]
    _, first = chart(harbour)
    token, _ = saved(
        harbour, SAVE, {**FORMS, "proposal": PLAN, "expected_hash": hash_of(first)}, journal=journal, reply=reply)
    found, unchecked, _ = judged(audited(harbour.root))
    assert ({name: {*each} for name, each in found.items()}, unchecked) == ({token: classes}, {})


#: What a wrong core does to a page of Python's plan for a save, by the class that the audit names: whether it is the overlay or
#: the kept version, and what becomes of its text.
SPOILED: dict[str, tuple[bool, Callable[[bytes], bytes]]] = {
    REPLACED_TEXT: (True, lambda body: body.replace(b"Berth plan", b"Berth plot")),
    save_audit_registries.KEPT_TEXT: (False, lambda body: body.replace(b"Pilot chart", b"Pilot chant")),
}


def _pages(change: write.StoreChange) -> tuple[str, str]:
    """The pages of the overlay and of the kept version in Python's plan."""
    overlay = next(put.rel for put in change.puts if put.rel.endswith("/document-forms.yaml"))
    return overlay, next(put.rel for put in change.puts if put.rel.endswith(".yaml") and put.rel != overlay)


@pytest.mark.parametrize("fault", [*SPOILED, OTHER_PAGE])
def test_a_page_that_the_core_wrote_otherwise_is_found(harbour, fault, monkeypatch):  # noqa: F811
    """Catches an audit that believes the reply: a wrong overlay, a kept version with another text, and a page that the save had no
    reason to change."""
    log = harbour.at("Keel log")
    harbour.write({log: "---\ntype: insight\n---\n\n# Keel log\n\nAll is well.\n"})
    _, first = chart(harbour)
    arguments = {**FORMS, "proposal": PLAN, "expected_hash": hash_of(first)}
    change = planned(harbour.root, SAVE, arguments, monkeypatch, {})
    overlay, kept = _pages(change)
    if fault == OTHER_PAGE:
        puts = (*change.puts, write.PagePut(log, b"---\ntype: insight\n---\n\n# Keel log\n\nAll is lost.\n"))
    else:
        is_overlay, spoil = SPOILED[fault]
        page = overlay if is_overlay else kept
        puts = tuple(replace(put, body=spoil(put.body)) if put.rel == page else put for put in change.puts)
        assert puts != change.puts, "the fault changed nothing"
    mark = marked(harbour.root)
    write.commit(harbour.writer, replace(change, reason=COMMAND, expect={}, puts=puts))
    history = {"version": kept.rpartition("/")[2].removesuffix(".yaml"), "snapshot": kept}
    leaf = {**first, "changed_keys": ["berth-plan"], "saved": {**first["saved"], "previous_hash": hash_of(first), "history": history}}
    token = left_by_core(harbour, SAVE, arguments, leaf, mark, command=COMMAND)
    found, unchecked, _ = judged(audited(harbour.root))
    # The reply still has the hash of the first save, which the audit blames too. The header of the kept version has the hash of the
    # overlay that Python makes.
    others = {save_audit_registries.SAID} | ({save_audit_registries.KEPT_HEADER} if fault == REPLACED_TEXT else set())
    assert ({name: {*each} for name, each in found.items()}, unchecked) == ({token: {fault, *others}}, {})


#: A binding that was something else, by its operation, what the journal has for it, and the classes that the audit names.
BINDINGS: dict[str, tuple[str, dict[str, Any], set[str]]] = {
    "another project": (BIND, {"project": "quay"}, {REPLACED_TEXT, save_audit_registries.SAID}),
    "another repository": (BIND, {"target": "https://example.org/tools/lantern.git"}, {REPLACED_TEXT, save_audit_registries.SAID}),
    "a project that does not exist": (BIND, {"project": "pier"}, {PYTHON_REFUSES}),
    "a binding that did not stand": (UNBIND, {"target": LAMP}, {PYTHON_REFUSES}),
}


@pytest.mark.parametrize("case", BINDINGS)
def test_a_binding_that_was_made_otherwise_than_asked_is_found(harbour, case):  # noqa: F811
    operation, journal, classes = BINDINGS[case]
    with_projects(harbour)
    given = {"project": "harbour", "target": LAMP}
    if operation == UNBIND:
        given = {"target": KITE}
        saved(harbour, BIND, {"project": "harbour", "target": KITE})
    token, _ = saved(harbour, operation, given, journal=journal)
    found, unchecked, _ = judged(audited(harbour.root))
    assert ({name: {*each} for name, each in found.items()}, unchecked) == ({token: classes}, {})

"""A part of the state that a door sends with a save is stated again once what it is read from changed.

The save core cannot notice such a change: it would answer from the old part, and Python from the new. Each test makes
one change through Python's own commands, on a store that a service serves.
"""

from __future__ import annotations

import contextlib
import json
import re
import sqlite3
import threading
import traceback
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from test_collection_store_s1_gate import _until
from test_collection_store_writer import CID, manifest_path, manifest_text
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_served import call, store_thread, stored, worker_writes  # noqa: F401

from evermatter import (
    access,
    capabilities,
    due_state,
    due_state_queue,
    find,
    held_fs,
    indexes,
    project_keys,
    relation_registry,
    review_state,
    save_route,
    save_state,
    save_state_notes,
    save_state_rows,
    save_state_typed,
    semantic_contract,
    semantic_language_registry,
    structured_collections,
    vocabulary_resolution,
)
from evermatter import vault as vault_module
from evermatter.collection_store import admission, capability, connection, replica, runtime
from evermatter.governance.principal import owner_principal, request_scope
from evermatter.vault import kb_root
from evermatter.vault_store import projector, read, rederive, write
from evermatter.vocabulary import instances

FAUNA = manifest_path().replace("Work", "Fauna")
WHY = "an invented census"


class Door:
    """The state of one vault, as a door keeps it."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.kept = save_state.Kept(root)

    def now(self, owner: str = "note") -> dict[str, Any]:
        with request_scope(owner_principal(surface="mcp")), read.snapshot(self.root) as view:
            return self.kept.at(view)[owner]

    def settled(self) -> dict[str, Any]:
        """The state once nothing moves any more. A state that is read again for no change never settles."""
        found: list[dict[str, Any]] = [self.now()]

        def stands() -> bool:
            found.append(self.now())
            return all(found[-1][name] is value for name, value in found[-2].items())

        _until(stands, seconds=30)
        return found[-1]

    def target(self) -> dict[str, Any]:
        (target,) = self.settled()["routing"]["targets"]
        return target

    def reconcile(self) -> None:
        """Rebuild the due-state projection. The store thread never waits for the queue, so wait here until the queue
        has published the rebuild: until then a reader, Python's own route too, finds the projection before it."""
        queue = due_state_queue._held(self.root)
        published = queue.publishes
        with request_scope(owner_principal(surface="mcp")):
            runtime._SERVERS[self.root.resolve()].call(lambda: due_state.reconcile(self.root))
        with queue.lock:
            assert queue.lock.wait_for(lambda: queue.publishes > published and not (
                queue.building or queue.handed or queue.build or queue.items), timeout=60), "the rebuild was not published"


@pytest.fixture
def door(stored, monkeypatch):  # noqa: F811
    worker_writes(monkeypatch)
    monkeypatch.delenv("EVERMATTER_DISABLE_CORPUS_CACHE", raising=False)
    monkeypatch.setattr(capability, "RELEASED", capability.RELEASED | {capability.RECORDS_SUMMARY_V1})
    with store_thread(stored, shutdown_seconds=120):
        semantic_contract.warm_corpus_context(stored)
        yield Door(stored)


def remember(door: Door, title: str, text: str) -> dict[str, Any]:
    return call(door.root, "remember", title=title, status="active", summary=f"{title}.", content=(
        f"## Observations\n\n- {text}\n"), relation_disposition="reviewed_none", relation_review_reason=WHY)


def declare(door: Door, method: str | None = None) -> None:
    """A collection whose rows cite pages, and which says that a page with a finding is one of its own."""
    create(door, method)
    set_up(door)
    door.reconcile()
    semantic_contract.warm_corpus_context(door.root)


def set_up(door: Door) -> None:
    """Wait until the service has set up the collection. A create that runs out of time to copy the store answers
    `pending`, and until the store thread ends it, neither Python nor the core names the collection."""
    _until(lambda: runtime._SERVERS[door.root.resolve()].pending_create is None, seconds=120)


def create(door: Door, method: str | None = None) -> None:
    text = manifest_text().replace(CID, "77777777-7777-4777-8777-777777777777").replace("title: Work", "title: Fauna census")
    text = text.replace("strategy: markdown-items\n  source: Items\n", "strategy: sqlite\n  source: Summary\n")
    text = text.replace("    count: {type: integer}\n", "    count: {type: integer}\n    page: {type: link}\n")
    capture = f"capture:\n  method: '{method}'\n" if method else ""
    text = f"{text.removesuffix('---' + chr(10))}claims:\n  terms: [quokka, census]\n  match: {{category: [finding]}}\n{capture}---\n"
    call(door.root, "record_memory", action="create", why=WHY, manifest_path=FAUNA, manifest_text=text)


def _public() -> capabilities.ActiveSurfaceDescriptor:
    return capabilities.ActiveSurfaceDescriptor(
        surface="mcp", profile="product", tier2_enabled=True, product_commands=(), tool_shape="public")


def test_the_state_of_a_vault_is_the_same_for_every_surface_and_each_save_gets_the_words_of_its_own(door, monkeypatch):
    """Catches advice that names a tool as another caller spells it: from a part that the vault keeps, and from a part that is
    read in the route's own thread, which has no caller."""
    declare(door)
    remember(door, "Quokka census", "[finding] The quokka population grew.")
    door.reconcile()
    monkeypatch.setattr(save_route.Route, "_keep_fresh", lambda _route: None)
    route = save_route.Route(door.root, door.root / "no.sock")
    for _ in range(20):
        with request_scope(owner_principal(surface="mcp")), read.snapshot(door.root) as view:
            grouped = save_state.Kept(door.root).at(view)
            with capabilities.active_surface(_public()):
                reads = {"public": save_state.Kept(door.root).at(view), "thread": route.state(save_state.OWNERS)}
            if save_state.Kept(door.root).at(view) == grouped:
                break  # else the service put a file of its own into the vault between two of the reads
    else:
        pytest.fail("the vault does not stand still")
    for name, state in reads.items():
        for owner, parts in grouped.items():
            assert [part for part in parts if state[owner][part] != parts[part]] == [], (name, owner)

    said = {}
    for surface in (_public(), None, _public()):
        with capabilities.active_surface(surface):
            note = save_route._state(route, "add_observation")["note"]
            assert {name: note[name] for name in save_state_notes.missing()} == save_state_notes.missing()
            said[surface is None] = note["untyped"]
    assert said[True] != said[False]


def test_no_part_that_the_vault_keeps_asks_for_the_surface_of_its_reader(door, monkeypatch):
    """Catches a kept part that hangs on the caller's surface, also where this small vault gives the same words for each."""
    asked, surface = [], capabilities._ACTIVE_SURFACE

    def get(*default: Any) -> Any:
        asked.append("".join(traceback.format_stack(limit=6)))
        return surface.get(*default)

    monkeypatch.setattr(capabilities, "_ACTIVE_SURFACE", SimpleNamespace(get=get))
    save_state_notes._missing.cache_clear()
    save_state_notes.missing()
    assert asked, "the note of who asks does not work"
    asked.clear()
    with request_scope(owner_principal(surface="mcp")), read.snapshot(door.root) as view:
        save_state.Kept(door.root).at(view)
    assert not asked, asked[0]


def test_a_page_whose_citing_row_is_gone_is_no_longer_filed(door):
    """Catches a plain answer where Python asks for the row. The core looks for the row in its own store, at the place
    that is stated."""
    declare(door)
    page = remember(door, "Quokka census", "[finding] The quokka population grew.")["path"]
    call(door.root, "record_memory", action="append", collection=FAUNA, why=WHY,
         item={"title": "Dawn count", "page": f"[[{page.removesuffix('.md')}]]"})
    door.reconcile()
    [(cited, rows)] = door.settled()["filed"][FAUNA][page]
    assert cited.startswith("exomem://") or cited.startswith("evermatter://"), cited
    with closing(sqlite3.connect(connection.store_path(door.root))) as store:
        stands = ("SELECT ? IN (SELECT manifest_path FROM collections UNION SELECT source_path FROM collections"
                  " UNION SELECT view_path FROM items)")
        assert rows and all(store.execute(stands, (row,)).fetchone()[0] for row in rows), rows

    [row] = call(door.root, "record_memory", action="query", collection=FAUNA)["rows"]
    call(door.root, "record_memory", action="retract", collection=FAUNA, item_id=row["id"], why=WHY)
    door.reconcile()  # Python too counts the row until the projection has followed

    assert door.settled()["filed"] == {}


def test_a_collection_with_a_row_that_cannot_be_read_counts_none(door):
    """Catches words of rows that Python no longer counts, which send a page to another collection."""
    declare(door)
    assert door.target()["has_whole_rows"] is True
    manifest = runtime.read_served(
        door.root, lambda: structured_collections.load_manifest(door.root, door.root / FAUNA), queue=True)

    with request_scope(owner_principal(surface="mcp")):
        due_state.apply_manifest_write_delta(
            door.root, manifest, snapshot=SimpleNamespace(records=(), diagnostics=("a row that cannot be read",)))

    _until(lambda: door.target()["has_whole_rows"] is False)


def test_a_collection_that_is_set_up_after_its_create_answered_is_a_target_then(door, monkeypatch):
    """Catches a save that never asks whether its page belongs to a collection, once the state was read too early."""
    covering, is_copied = replica.covering_head, threading.Event()
    monkeypatch.setattr(admission, "_attempt_deadline", lambda manager, root: 0.0)
    monkeypatch.setattr(replica, "covering_head", lambda *asked: covering(*asked) if is_copied.is_set() else None)
    create(door)
    assert door.settled()["routing"]["targets"] == []

    is_copied.set()
    set_up(door)

    assert door.target()["path"] == FAUNA


def test_a_method_that_is_gone_is_not_named(door):
    """Catches an answer that sends its reader to a page that the vault no longer has."""
    page = remember(door, "Quokka method", "[technique] Count at dawn.")["path"]
    declare(door, page.removesuffix(".md"))
    assert door.target()["method"][0] == "Quokka method"

    call(door.root, "manage_memory_file", operation="delete", path=page, confirm=True)

    assert door.target()["method"] is None


def test_a_method_that_is_renamed_or_written_later_is_named_as_it_is_now(door):
    """Catches an answer that names the page of a method by its old title, or that never names a page that came later."""
    declare(door, "Quokka method")
    assert door.target()["method"] is None

    page = remember(door, "Quokka method", "[technique] Count at dawn.")["path"]
    assert door.target()["method"][0] == "Quokka method"

    call(door.root, "edit_memory", path=page, why=WHY, operation={
        "kind": "patch_frontmatter", "field": "title", "value": "Dawn method"})
    method = door.target()["method"]
    assert method is None or method[0] == "Dawn method"
    assert method == Door(door.root).target()["method"]


def test_a_save_of_a_page_leaves_what_the_collections_declare_as_it_is(door):
    """Catches each save paying again for reading every collection of the vault, though it changed none of them."""
    declare(door)
    before = door.settled()

    page = remember(door, "Quokka count", "[technique] Count at dawn.")["path"]
    call(door.root, "observe_memory", path=page, operation="add", category="technique", content="Count at dusk.")

    after = door.settled()
    assert all(after[name] is before[name] for name in ("routing", "is_routing_off"))


def test_a_collection_that_declares_other_pages_now_is_stated_so(door):
    """Catches a page sent to a collection by a declaration that its owner has changed."""
    declare(door)
    assert door.target()["declares"] == {"category": ["finding"]}

    text = (door.root / FAUNA).read_text(encoding="utf-8")
    text = re.sub(r"(match:\W+category:\W+)finding", r"\1technique", text)
    guards = call(door.root, "record_memory", action="inspect", collection=FAUNA)["lifecycle_guards"]
    call(door.root, "record_memory", action="revise", collection=FAUNA, manifest_text=text, why=WHY, **guards)
    door.reconcile()  # Python too names no collection whose rows the projection holds under an older manifest

    assert door.target()["declares"] == {"category": ["technique"]}


def test_the_owner_turns_the_question_off(door):
    """Catches a question that the owner has turned off."""
    assert door.settled()["is_routing_off"] is False

    call(door.root, "triage_memory", ref=review_state.family_ref(save_state_notes.CLAIMED), action="off",
         why=f"intentional: {WHY}")

    assert door.settled()["is_routing_off"] is True


def test_a_page_in_the_trash_is_a_file_that_an_editor_lists(door):
    """Catches a short link to a name that an editor now finds twice."""
    page = remember(door, "Quokka map", "[technique] Draw the burrows.")["path"]
    before = door.settled()["editor"]["others"]

    call(door.root, "manage_memory_file", operation="delete", path=page, confirm=True)

    (trashed,) = set(door.settled()["editor"]["others"]) - set(before)
    assert trashed.endswith(Path(page).name)


def test_a_file_that_the_store_does_not_hold_is_a_page_that_a_link_may_name(door):
    """Catches a link that the engine reads as one page where Python finds two, or none."""
    before = door.settled()["loose"]
    file = door.root / "Drawings" / "Burrow map.md"
    file.parent.mkdir()

    file.write_text("---\ntitle: Burrows in spring\n---\n\nFour of them.\n", encoding="utf-8")

    name, holds_name = "Drawings/Burrow map.md", False  # it stands beside the folder that the vault's notes are in
    _until(lambda: door.settled()["loose"] == {**before, name: ("Burrows in spring", holds_name)}, seconds=30)


def test_a_stored_page_without_a_row_is_found_by_what_changed_since(door, monkeypatch):
    """Catches a page that a link may name while Python has not yet written its row, and one that keeps the title it had
    before; also a state that looks through every page of the vault again after each commit."""
    held = remember(door, "Quokka dens", "[technique] Look for the burrows.")["path"]
    page, asked, among = f"{Path(held).parent.as_posix()}/Quokka cliffs.md", [], save_state._Loose._among

    def counted(view: read.StoreSnapshot, paths: Any) -> dict[str, str]:
        asked.append(paths)
        return among(view, paths)

    def titles() -> list[str | None]:
        found = door.now()["loose"]
        assert found == Door(door.root).now()["loose"]
        return [title for path, (title, _holds) in found.items() if path == page]

    def beside(writer: Any) -> None:
        for title in ("Cliffs", "High cliffs"):
            write.commit(writer, write.StoreChange(
                write.Origin.GOVERNED, WHY, puts=(write.PagePut(page, f"# {title}\n".encode()),)))
            assert titles() == [title]

    door.settled()
    assert not titles()
    projector.store_thread_runner(door.root, operation="test")(beside)
    _until(lambda: not titles(), seconds=30)

    monkeypatch.setattr(save_state._Loose, "_among", staticmethod(counted))
    remember(door, "Quokka tracks", "[technique] Follow the burrows.")
    door.now()
    assert asked and all(paths is not None and len(paths) < 9 for paths in asked)


def test_a_project_that_a_save_adds_is_known_to_the_next_one(door):
    """Catches a note that goes back to Python for good because its project looks new."""
    assert "burrows" not in door.settled()["new"]["projects"]

    call(door.root, "remember", title="Burrow count", status="active", summary="Counted.", project="burrows", content=(
        "## Observations\n\n- [finding] Four burrows are in use.\n"), relation_disposition="reviewed_none",
        relation_review_reason=WHY)

    assert "burrows" in door.now()["new"]["projects"]


def test_a_change_of_any_registry_or_of_the_access_rules_is_one_that_the_core_looks_for(stored):  # noqa: F811
    """Catches a rule that another writer changes after the core read the state: the core would commit under the old one."""
    trail, access_rules = save_state_rows.trail(stored, 1), access.access_config_path(stored).relative_to(stored).as_posix()
    rules = {access_rules, *rederive.configured_overlays(stored)}

    # The core looks for each of them, also for one that no page's rows read.
    assert len([rule for rule in rules if rederive.is_overlay_source(stored, rule)]) > 1
    assert {rule for rule in rules if not rule.startswith(tuple(trail["read_from"]))} == set()
    assert not any(rule.startswith(tuple(trail["not_from"])) for rule in rules)


@pytest.mark.parametrize(("words", "is_as_shipped", "warns"), [
    ({}, True, False),
    ({"categories": {"weather": {"description": "What the sky did"}}}, True, False),
    ({"categories": {"fact": {"description": "An invented second meaning"}}}, False, True),
    ({"categories": {"fact": {"traits": ["assertion"]}}}, False, False),
    ({"kinds": {"field_log": {"description": "A log of the field", "heading_aliases": ["observations"]}}}, False, False),
    ({"kinds": {"claim": {"labels": {"no": "Fastslått"}}}}, False, False),
    ({"verdicts": {"refuted": {"labels": {"no": "Tilbakevist"}}}}, False, False),
])
def test_the_engine_gets_no_vault_whose_pages_it_reads_otherwise(words, is_as_shipped, warns):
    """Catches a remark that the engine calls saved below a heading that a kind of the vault owns. Python refuses it."""
    language = semantic_language_registry.load_registry(proposal={"schema_version": 1, "categories": {}, "kinds": {}, **words})
    assert bool(language.findings) is warns, language.findings
    assert save_state_notes._reads_as_shipped(language) is is_as_shipped


@pytest.mark.parametrize(("definition", "is_known"), [
    ({}, True),
    ({"traits": ["position"], "teach": "What the sky did that day.", "skill": "sky-watch"}, True),
    ({"traits": ["standing"]}, True),
    ({"traits": ["standing", "page_claim"]}, False),
    ({"traits": ["question"]}, False),
    ({"aliases": ["sky"]}, False),
    ({"scope": {"projects": ["burrows"]}}, False),
    ({"scope": {"page_types": ["insight"]}}, False),
    ({"status": "deprecated", "replaced_by": "fact"}, False),
])
def test_the_engine_gets_a_category_of_the_vault_only_when_it_reads_it_as_python_does(definition, is_known):
    """Catches a unit that the engine files under a category which Python reads otherwise on some page or by some name."""
    language = semantic_language_registry.load_registry(proposal={"schema_version": 1, "kinds": {}, "categories": {
        "weather": {"description": "What the sky did", **definition}}})
    assert not language.findings

    known, others = save_state_notes._own_categories(language)

    assert (known, others) == (({"weather"}, []) if is_known else (set(), sorted({"weather", *definition.get("aliases", [])})))
    named = save_state_notes._categories(language, known).get("weather")
    assert named == (["weather", "extension"] if is_known else None)


def govern(door: Door, overlay: Path, document: dict[str, Any]) -> None:
    """Write a registry of the vault as another writer does."""
    path = overlay.relative_to(door.root).as_posix()
    projector.store_thread_runner(door.root, operation="test")(lambda writer: write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, WHY, puts=(write.PagePut(path, json.dumps(document).encode()),))))


def test_a_vault_whose_pages_differ_in_their_registries_gives_its_own_words_to_python(door, monkeypatch):
    """Catches a page that has registries of its own, whose units the engine files by the words of the public ones."""
    govern(door, kb_root(door.root) / "_Schema/semantic-language-registry.yaml", {
        "schema_version": 1, "kinds": {}, "categories": {"weather": {"description": "What the sky did"}}})
    govern(door, relation_registry.extension_registry_path(door.root), {
        "schema_version": 1, "extensions": {"vault.leans_on": LEANS_ON}})
    public = door.now()
    assert "weather" in public["categories"] and public["own_categories"] == []
    assert public["own_relations"]["vault.leans_on"]["semantic_relation"]["status"] == "extension"

    def bound(_root: Path) -> dict[str, Any]:
        return {"public": {}, "private": {"an-invented-scope": {}}}

    with monkeypatch.context() as patched:
        patched.setattr(instances, "configuration", bound)
        assert not instances.is_every_page_public(door.root)
    monkeypatch.setattr(instances, "is_every_page_public", lambda _root: False)
    private = Door(door.root).now()

    assert "weather" not in private["categories"] and private["own_categories"] == ["weather"]
    assert private["own_relations"] == {"vault.leans_on": {}}
    assert private["is_sound"]  # a save without such a word still goes to the engine


def test_a_vault_that_no_owner_has_assigned_yet_is_all_public(tmp_path, monkeypatch):
    """Catches a vault that never goes to the engine with its own words, though each page there reads the public ones."""
    def unassigned(_root: Path) -> None:
        raise instances.AssignmentRequired("an invented vault")

    monkeypatch.setattr(instances, "configuration", unassigned)
    assert instances.is_every_page_public(tmp_path)


def test_a_kind_that_the_vault_adds_sends_its_next_save_to_python(door):
    """Catches a vault that still goes to the engine after its owner gave it a kind of its own."""
    assert door.settled()["is_sound"]
    overlay = (kb_root(door.root) / "_Schema/semantic-language-registry.yaml").relative_to(door.root).as_posix()
    text = b"schema_version: 1\ncategories: {}\nkinds:\n  recipe: {description: A recipe for glue}\n"

    projector.store_thread_runner(door.root, operation="test")(lambda writer: write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, WHY, puts=(write.PagePut(overlay, text),))))

    assert not door.now()["is_sound"]


LEANS_ON = {"parent": "supports", "description": "What a thing leans on"}


@pytest.mark.parametrize(("extension", "more", "lets", "found"), [
    ({**LEANS_ON}, {}, True, []),
    ({**LEANS_ON, "aliases": ["depends_on"]}, {}, True, ["core_shadowed"]),
    ({**LEANS_ON, "aliases": ["depends_on"], "hue": "red"}, {"season": "spring"}, True,
     ["core_shadowed", "unknown_field", "unknown_field"]),
    # The engine counts plain links, and reads which note replaces which, without a look at the registry.
    ({**LEANS_ON, "aliases": ["links_to"]}, {}, False, ["core_shadowed"]),
    ({**LEANS_ON, "aliases": ["supersedes"]}, {}, False, ["core_shadowed"]),
    ({"parent": "supports", "aliases": ["depends_on"]}, {}, False, ["core_shadowed", "missing_description"]),
    ({**LEANS_ON, "parent": "no_such_relation"}, {}, False, ["invalid_parent"]),
])
def test_a_warning_about_the_vaults_relations_leaves_its_saves_with_the_engine(tmp_path, extension, more, lets, found):
    """Catches a vault that sends each save to Python for good over a warning, which stops no save there either, and one
    whose saves go to the engine beside an error, for which Python refuses a new note."""
    overlay = relation_registry.extension_registry_path(tmp_path)
    overlay.parent.mkdir(parents=True)
    overlay.write_text(json.dumps({"schema_version": 1, "extensions": {"vault.leans_on": extension}, **more}), encoding="utf-8")

    relations = relation_registry.load_registry(tmp_path)

    assert sorted(finding["code"] for finding in relations.findings) == found
    assert save_state_notes._lets_the_engine_relate(relations, save_state_notes._own_relations(relations)) is lets


@pytest.mark.parametrize(("extension", "is_known"), [
    ({}, True),
    ({"parent": "derived_from"}, True),
    ({"parent": "relates_to"}, True),
    ({"parent": "supersedes"}, False),
    ({"scope": {"projects": ["burrows"]}}, False),
    ({"scope": {"page_types": ["insight"]}}, False),
    ({"source_kinds": ["page"]}, False),
    ({"target_kinds": ["page"]}, False),
    ({"status": "deprecated", "replaced_by": "vault.rests_on"}, False),
])
def test_the_engine_gets_a_relation_of_the_vault_only_when_it_reads_it_as_python_does(tmp_path, extension, is_known):
    """Catches a relation that the engine counts on a page where Python does not, or whose older note it leaves as it is."""
    overlay = relation_registry.extension_registry_path(tmp_path)
    overlay.parent.mkdir(parents=True)
    overlay.write_text(json.dumps({"schema_version": 1, "extensions": {
        "vault.leans_on": {**LEANS_ON, "aliases": ["lies_against"], **extension}, "vault.rests_on": LEANS_ON}}), encoding="utf-8")
    relations = relation_registry.load_registry(tmp_path)
    assert not relations.findings

    own = save_state_notes._own_relations(relations)

    assert set(own) == {"vault.leans_on", "vault.rests_on", "lies_against"}
    named = {label: meanings.get("semantic_relation") for label, meanings in own.items()}
    whole = {"canonical": "vault.leans_on", "parent": extension.get("parent", "supports"), "replacement": None, "findings": []}
    assert named["vault.leans_on"] == ({**whole, "status": "extension"} if is_known else None)
    assert named["lies_against"] == ({**whole, "status": "alias"} if is_known else None)
    assert named["vault.rests_on"]["status"] == "extension"


def test_a_relation_that_a_place_does_not_allow_says_so_there(tmp_path):
    """Catches a relation that the engine counts at a place where the vault does not allow it."""
    overlay = relation_registry.extension_registry_path(tmp_path)
    overlay.parent.mkdir(parents=True)
    overlay.write_text(json.dumps({"schema_version": 1, "extensions": {
        "vault.leans_on": {**LEANS_ON, "origins": ["markdown_relation"]}}}), encoding="utf-8")

    (own,) = save_state_notes._own_relations(relation_registry.load_registry(tmp_path)).values()

    assert {origin: meaning["status"] for origin, meaning in own.items() if meaning["status"] != "scope_violation"} \
        == {"markdown_relation": "extension"}


def test_a_warning_about_the_vaults_relations_is_stated_with_the_next_save(door):
    """Catches an answer of the engine that says nothing of a relation of the vault that hides a shipped one."""
    assert door.settled()["registry_findings"] == []
    overlay = relation_registry.extension_registry_path(door.root).relative_to(door.root).as_posix()
    text = json.dumps({"schema_version": 1, "extensions": {"vault.leans_on": {**LEANS_ON, "aliases": ["depends_on"]}}})

    projector.store_thread_runner(door.root, operation="test")(lambda writer: write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, WHY, puts=(write.PagePut(overlay, text.encode()),))))

    after = door.now()
    assert (after["is_sound"], [finding["code"] for finding in after["registry_findings"]]) == (True, ["core_shadowed"])
    assert "depends_on" in after["own_relations"] and "depends_on" not in after["relations"]


def test_a_type_of_entities_that_the_vault_adds_is_known_to_the_next_save(door):
    """Catches a page of a new type whose names the core takes for no Entity's, or a save that never tells the types."""
    before = door.now("inputs")["entity_types"]
    assert before["folders"] and "Burrow wardens" not in before["folders"]
    assert door.now("inputs")["entity_types"] is before  # read once while nothing changes

    reply = call(door.root, "schema_memory", operation="save-entity-types", why=WHY, proposal={
        "schema_version": 1, "entity_types": {
            "burrow-warden": {"folder": "Burrow wardens", "label": "Burrow warden", "aliases": ["den keeper"],
                              "capture_guidance": "One page for each keeper of a burrow."}}})
    assert not reply.get("findings"), reply

    after = door.now("inputs")["entity_types"]
    assert set(after["folders"]) - set(before["folders"]) == {"Burrow wardens"}
    assert set(after["tokens"]) > set(before["tokens"])


DOMAINS = """version: 1
domains:
  nets: {label: Nets, path_label: Net shed, aliases: [mesh]}
  cords: {label: Cords, status: deprecated, replaced_by: nets}
"""


@pytest.mark.parametrize(("there", "moved"), [
    ((), {}),
    (("equipment", "Pier food"), {"equipment": "equipment"}),
    (("mesh",), {"nets": "mesh"}),
    (("Nets", "Net shed"), {"nets": None}),
    (("Netshed",), {"nets": None}),
])
def test_the_engine_files_a_note_by_its_domain_where_python_does(tmp_path, there, moved):
    """Catches a second folder beside the one that a domain has, and a note in one of two that would both do.

    Between two folders Python chooses by what they hold, which the engine does not know, so such a note stays with Python.
    Python also files by a domain that is out of use, and says no word of it.
    """
    overlay = vocabulary_resolution.source_taxonomy.KIND_SPEC.overlay(tmp_path)
    overlay.parent.mkdir(parents=True)
    overlay.write_text(DOMAINS, encoding="utf-8")
    parent = vocabulary_resolution._experiments_parent(tmp_path)
    for name in there:
        (parent / name).mkdir(parents=True)

    stated = save_state_typed.domains(tmp_path)

    known = vocabulary_resolution._strict_taxonomy(tmp_path)[0].domains
    assert {"nets", "cords", "food", *moved} <= set(known)
    asked = {}
    for key in (*known, "mesh"):
        with contextlib.suppress(vocabulary_resolution.VocabularyResolutionError):
            asked[key] = vocabulary_resolution.resolve_notes_domain(tmp_path, key).as_dict()
    assert stated["places"] == {key: bound["destination"] for key, bound in asked.items() if bound["match_kind"] == "exact"
                                and bound["canonical"] == key and moved.get(key, "") is not None}
    assert {stated["snapshot"]} == {bound["snapshot"] for bound in asked.values()}
    assert {key: stated["places"].get(key) for key in ("nets", "food", *moved)} == {"nets": "Net shed", "food": "Food", **moved}
    assert "mesh" not in stated["places"]


@pytest.mark.parametrize(("text", "entries"), [("domains: [", 0), (DOMAINS, vocabulary_resolution.MAX_PARENT_ENTRIES + 1)])
def test_the_engine_files_no_note_by_its_domain_where_python_refuses_to(tmp_path, text, entries):
    """Catches a note that the engine saves in a vault whose registry is broken, or whose folder holds too much to watch."""
    overlay = vocabulary_resolution.source_taxonomy.KIND_SPEC.overlay(tmp_path)
    overlay.parent.mkdir(parents=True)
    overlay.write_text(text, encoding="utf-8")
    parent = vocabulary_resolution._experiments_parent(tmp_path)
    parent.mkdir(parents=True)
    for number in range(entries):
        (parent / f"Trial {number}.md").touch()

    assert save_state_typed.domains(tmp_path) is None
    with pytest.raises((vocabulary_resolution.VocabularyResolutionError, vault_module.PathGuardError)):
        vocabulary_resolution.resolve_notes_domain(tmp_path, "food")


def test_the_folder_of_a_domain_is_known_to_the_next_save(door):
    """Catches a note beside the folder that another program just made for its domain."""
    def folder() -> str:
        return door.now()["new"]["types"]["experiment"]["by_part"]["equipment"]

    assert folder().endswith("/Equipment")

    (kb_root(door.root) / "Notes" / "Experiments" / "equipment").mkdir(parents=True)

    assert folder().endswith("/equipment")


def test_the_index_pages_are_the_ones_that_the_last_save_left(door):
    """Catches a new note that is never planned, or counted from a number that another save already raised."""
    remember(door, "Quokka census", "[finding] The quokka population grew.")
    first = door.settled()["listing"]

    remember(door, "Quokka diet", "[finding] The quokkas eat leaves.")

    listing = door.now()["listing"]
    assert listing["top"] in listing["pages"]
    assert listing["pages"][listing["top"]] != first["pages"][first["top"]]


def test_an_editor_that_opens_the_managed_folder_changes_how_a_recap_is_linked(door):
    """Catches a recap whose link the editor then does not find."""
    assert not door.now("source")["is_inside"]

    (kb_root(door.root) / ".obsidian").mkdir()

    assert door.now("source")["is_inside"]


def test_the_rows_of_notes_are_out_of_step_until_python_has_written_them(door):
    """Catches a recap that leaves a count in the vault's index which Python would have put right."""
    remember(door, "Quokka tracks", "[technique] Follow the burrows.")
    before = door.now("source")["listed"]
    assert before["is_in_step"], before

    def beside(writer: Any) -> None:
        folder = next(path for path in before["census"]["folders"] if path.endswith("/Insights/") or path == "Insights/")
        change = write.StoreChange(write.Origin.GOVERNED, WHY, puts=(write.PagePut(f"{folder}Quokka dens.md", b"# Dens\n"),))
        write.commit(writer, change)

    projector.store_thread_runner(door.root, operation="test")(beside)
    assert not door.now("source")["listed"]["is_in_step"]

    remember(door, "Quokka food", "[technique] They eat leaves.")
    assert door.now("source")["listed"]["is_in_step"]


def test_an_empty_folder_of_sources_is_listed_while_the_disk_has_it(door):
    """Catches an index of sources without a folder that Python lists there."""
    folder = kb_root(door.root) / "Sources" / "Burrow drawings"
    assert folder.name not in door.now("source")["on_disk"]

    folder.mkdir(parents=True)
    assert folder.name in door.now("source")["on_disk"]

    folder.rmdir()
    assert folder.name not in door.now("source")["on_disk"]


def test_the_folder_of_a_domain_counts_before_its_page_is_on_the_disk(door):
    """Catches a source that the engine files under the registry's name beside the folder that Python files into. Between
    two folders Python chooses by what they hold, so such a source stays with Python."""
    stated = door.now("source")["originals"]
    name, kind = next(iter(stated["kinds"].items()))
    domain, label = next(iter(stated["domains"].items()))
    folder = (kb_root(door.root) / "Sources" / kind["folder"]).relative_to(door.root).as_posix()
    seen = []

    def beside(writer: Any) -> None:
        for spelled, title in ((label.upper(), "Old reed"), (f"({label})", "New reed")):
            page = f"{folder}/{spelled}/{title}.md"
            write.commit(writer, write.StoreChange(
                write.Origin.GOVERNED, WHY, puts=(write.PagePut(page, f"# {title}\n".encode()),)))
            assert not (door.root / page).exists(), "control: the page has no file yet"
            seen.append(door.now("source")["originals"]["kinds"][name]["domain_folders"])

    projector.store_thread_runner(door.root, operation="test")(beside)
    assert seen == [{domain: label.upper()}, {domain: None}]


def test_only_a_folder_that_python_lists_is_a_folder_of_sources(door):
    """Catches a row in the index of sources for a scratch folder, or for an empty folder that is named like a page."""
    names = ("Burrow drawings", ".left", "_left", ".exomem-batch-left", f"{held_fs.PROBE_ENTRY_PREFIX}{'0f' * 16}", "Old burrows.md")
    sources = kb_root(door.root) / "Sources"
    for name in names:
        (sources / name).mkdir(parents=True)
    found = set(indexes._count_sources(sources, vault_root=door.root))
    assert {name for name in names if name in found} == {"Burrow drawings", ".left"}
    assert set(door.now("source")["on_disk"]) & {*names} == found & {*names}


def test_a_remark_names_the_page_inputs_of_its_state(door, monkeypatch):
    """A rule read from another page must invalidate a plan when that page changes, even on a cache hit."""
    seen = set()
    file_mark, page, bodies = save_state._file, read.StoreSnapshot.page, read.StoreSnapshot.iter_bodies

    def marked(root, view, path):
        seen.add(path)
        return file_mark(root, view, path)

    def looked_up(view, rel):
        seen.add(rel)
        return page(view, rel)

    def looked_up_many(view, rels):
        paths = tuple(rels)
        seen.update(paths)
        yield from bodies(view, paths)

    monkeypatch.setattr(save_state, "_file", marked)
    monkeypatch.setattr(read.StoreSnapshot, "page", looked_up)
    monkeypatch.setattr(read.StoreSnapshot, "iter_bodies", looked_up_many)
    with request_scope(owner_principal(surface="mcp")), read.snapshot(door.root) as view:
        state = door.kept.at(view, save_route._PORTED["add_observation"])
    trail = state["inputs"]["trail"]
    assert project_keys.registry_relpath(door.root) in seen
    assert not {path for path in seen if not path.startswith(tuple(trail["read_from"]))
                or path.startswith(tuple(trail["not_from"]))}, sorted(seen)


def test_a_remark_reads_no_index_page_after_another_save(door, monkeypatch):
    """Catches each remark in a large vault paying for what only a new page needs: the rows and counts of its indexes."""
    read_again = []
    compute = indexes.compute_subindex_writes
    monkeypatch.setattr(
        indexes, "compute_subindex_writes", lambda *given, **more: read_again.append(given) or compute(*given, **more))

    def stated(command: str) -> dict[str, Any]:
        with request_scope(owner_principal(surface="mcp")), read.snapshot(door.root) as view:
            return door.kept.at(view, save_route._PORTED[command])["note"]

    remark = stated("add_observation")
    assert "routing" in remark and read_again == []
    for command in ("create_note", "edit_note"):
        assert stated(command).keys() - remark.keys() == {"new", "listing"}
    assert read_again


def test_the_corpus_follows_the_store_over_a_few_commits_and_nothing_else(door, monkeypatch):
    """Catches a page that the core saves while Python's own save would be refused because the notes in memory are not
    those of the vault, and a question about it that derives them again before each save."""
    page = remember(door, "Quokka count", "[technique] Count at dawn.")["path"]
    semantic_contract.warm_corpus_context(door.root)

    def follows() -> bool:
        with request_scope(owner_principal(surface="mcp")):
            return semantic_contract.corpus_follows(door.root, save_state.walk(door.root))

    assert follows()
    monkeypatch.setattr(find, "advance_corpus", lambda *_: None)  # nobody brings it up to the next commit
    call(door.root, "observe_memory", path=page, operation="add", category="technique", content="Count at dusk.")
    with monkeypatch.context() as patch:
        patch.setattr(semantic_contract, "_reconcile_markdown_delta", None)
        assert follows()
        read_again = []
        patch.setattr(semantic_contract, "_strict_page_identity", lambda path, _source: read_again.append(path))
        assert follows() and page in read_again, "a page that Python's derivation stops at"
        patch.setattr(semantic_contract, "_PAGE_DELTA_LIMIT", 0)
        assert not follows(), "more pages than a save derives"

    loose = door.root / "Invented loose page.md"
    loose.write_text("# Invented loose page\n", encoding="utf-8")
    assert not follows()
    loose.unlink()
    assert follows()
    policy = access.access_config_path(door.root)
    policy.write_text("readonly:\n  - Archive\n", encoding="utf-8")
    assert not follows()
    policy.unlink()
    assert follows()
    with monkeypatch.context() as patch:
        other = SimpleNamespace(core_version="1", extension_hash="an invented vocabulary of the release")
        patch.setattr(semantic_contract.relation_registry, "core_registry", lambda: other)
        assert not follows()
    semantic_contract.reset_corpus_context_cache()
    assert not follows()


def test_a_corpus_behind_the_files_is_brought_up_from_the_walk_of_the_save(door, monkeypatch):
    """Catches a large vault that is walked twice for the first save after a file outside the store changed, which the
    store's own index pages do after each save, and a corpus that stays behind so that every later save asks again."""
    semantic_contract.warm_corpus_context(door.root)
    loose = door.root / "Invented loose page.md"
    loose.write_text("# Invented loose page\n", encoding="utf-8")
    walked, walk = save_state.walk(door.root), semantic_contract._disk_page_census
    with request_scope(owner_principal(surface="mcp")):
        assert not semantic_contract.corpus_follows(door.root, walked)
        monkeypatch.setattr(semantic_contract, "_disk_page_census", None)
        semantic_contract.require_corpus(door.root, walked)
        assert semantic_contract.corpus_follows(door.root, walked)
    monkeypatch.setattr(semantic_contract, "_disk_page_census", walk)
    assert loose.name in semantic_contract.build_corpus_context(door.root).pages


def test_a_save_that_has_walked_the_files_walks_them_no_second_time(door, monkeypatch):
    """Catches a large vault that is walked twice for one save, and a state that keeps to the files of an older walk."""
    def at(files: object) -> str:
        with request_scope(owner_principal(surface="mcp")), read.snapshot(door.root) as view:
            return json.dumps(door.kept.at(view, files=files), default=str)

    page = door.root / "Invented loose page.md"
    assert page.stem not in at(save_state.walk(door.root))
    page.write_text("# Invented loose page\n", encoding="utf-8")
    walked = save_state.walk(door.root)
    monkeypatch.setattr(semantic_contract, "_disk_page_census", None)
    assert page.stem in at(walked)


def test_a_state_is_read_from_the_view_that_the_save_opened(door, monkeypatch):
    """Catches a state after a commit that opens the store once more for a part of it: the save waits for each opening,
    and the part may hold a later commit than its marks say."""
    opened, inner, me = [], read.connection.store_reader, threading.get_ident()

    def counted(*given: Any, **named: Any) -> Any:
        if threading.get_ident() == me:
            opened.append(given)
        return inner(*given, **named)

    def stated() -> dict[str, Any]:
        with request_scope(owner_principal(surface="mcp")), read.snapshot(door.root) as view:
            opened.clear()
            return door.kept.at(view)["note"]

    declare(door)
    before, marks = door.settled(), dict(door.kept._held)
    remember(door, "Quokka diet", "[technique] Weigh the leaves.")
    settled = door.settled()
    monkeypatch.setattr(read.connection, "store_reader", counted)
    # Every part that the commit moved is read once more here.
    door.kept._held = {part: held for part, held in door.kept._held.items() if held[0] == marks[part][0]}
    assert "listing" not in {part.name for part in door.kept._held}
    after = stated()
    assert not opened
    assert after["listing"] == settled["listing"] != before["listing"]
    with read.snapshot(door.root, join_request=False):
        assert opened  # it is counted here


def test_the_places_that_the_core_asks_for_are_those_of_the_next_state(door):
    """Catches a core that is told another place than the state would say, one that is told a place of a collection's own page,
    which only its text gives, one that is told a place by another policy than its state is of, and a save that has to ask
    again for the pages of the save before it."""
    page = remember(door, "Quokka count", "[technique] Count at dawn.")["path"]
    declare(door)
    door.kept._places.forget()

    def placed() -> dict[str, Any]:
        with request_scope(owner_principal(surface="mcp")), read.snapshot(door.root) as view:
            return door.kept.at(view)["inputs"]["places"]

    def said() -> dict[str, Any]:
        with request_scope(owner_principal(surface="mcp")), read.snapshot(door.root) as view:
            return door.kept.places(view, [page, FAUNA])

    placed()  # what it loads for the first time gives the next one other registries
    assert save_state_rows.place(placed(), page) is None
    before = said()
    assert set(before) == {page}
    assert save_state_rows.place(placed(), page) == before[page]
    access.access_config_path(door.root).write_text(f"readonly:\n  - {page}\n", encoding="utf-8")
    assert said() == {}
    placed()
    after = said()
    assert save_state_rows.place(placed(), page) == after[page] != before[page]


def test_the_places_that_a_save_lacked_go_into_the_state_that_it_was_sent_with(door):
    """Catches a second ask of one save that waits until all of its state has been read again, and places that are put
    into a state which a commit or another access policy has made old since."""
    page = remember(door, "Quokka count", "[technique] Count at dawn.")["path"]

    def asked(stated: dict[str, Any]) -> dict[str, Any] | None:
        with request_scope(owner_principal(surface="mcp")), read.snapshot(door.root) as view:
            return door.kept.with_places(view, stated, [page])

    def stated() -> dict[str, Any]:
        with request_scope(owner_principal(surface="mcp")), read.snapshot(door.root) as view:
            return {**door.kept.at(view), "file": {"path": "a staged file"}}

    door.settled()
    door.kept._places.forget()
    first = stated()
    assert save_state_rows.place(first["inputs"]["places"], page) is None
    second = asked(first)
    assert second is not None and save_state_rows.place(second["inputs"]["places"], page)["admitted"]
    assert all(part is first[owner][name] for owner in second for name, part in second[owner].items() if name != "places")

    remember(door, "Wombat count", "[technique] Count at dusk.")
    assert asked(first) is None

    first = stated()
    assert asked(first) is not None
    access.access_config_path(door.root).write_text(f"readonly:\n  - {page}\n", encoding="utf-8")
    assert asked(first) is None


def test_a_start_works_out_the_places_of_the_pages_of_a_save_and_of_no_other(door, monkeypatch):
    """Catches a first save after a start that waits until each page of a large vault has been looked at."""
    with closing(sqlite3.connect(connection.store_path(door.root))) as store, store:
        columns = [name for _, name, *_ in store.execute("PRAGMA table_info(store_pages)") if name != "path"]
        store.execute(
            "WITH RECURSIVE numbers(number) AS (SELECT 1 UNION ALL SELECT number + 1 FROM numbers WHERE number < 40000)"
            f" INSERT INTO store_pages(path, {', '.join(columns)})"  # noqa: S608 - the table's own columns
            " SELECT printf('Knowledge Base/Notes/Insights/Invented page %05d.md', number), " + ", ".join(columns)
            + " FROM numbers, (SELECT * FROM store_pages WHERE path LIKE '%.md' LIMIT 1)")
    looked_at = []
    look = save_state_rows._place

    def looking(root: Path, path: str, *rest: Any) -> Any:
        if "Invented page" in path:
            looked_at.append(path)
        return look(root, path, *rest)

    monkeypatch.setattr(save_state_rows, "_place", looking)
    page = "Knowledge Base/Notes/Insights/Invented page 00007.md"

    def places(*asked: str) -> dict[str, Any]:
        with request_scope(owner_principal(surface="mcp")), read.snapshot(door.root) as view:
            return door.kept.at(view, ("inputs",), asked)["inputs"]["places"]

    first = door.now("inputs")["places"]
    assert len(looked_at) == 0
    assert save_state_rows.place(first, page) is None
    assert save_state_rows.place(places(page), page)["admitted"]
    assert save_state_rows.place(places(), page)["admitted"], "a later save asks for it again"
    assert looked_at == [page]

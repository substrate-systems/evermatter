"""A page that is deleted, moved, superseded or rewritten leaves the very next recall of the same process.

A managed runtime answers a recall from the map it holds, and a background pass brings that map to the vault later.
Every background pass is switched off here once the map is held, so only the recall itself can notice the change.
The four changes go through the commands an agent uses, in a vault of files and in a store.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import test_store_mode_skill_fold as store
from test_managed_collections_migration import (
    coordinator_url,  # noqa: F401 - the store fixtures' dependency
)
from test_relation_endpoints import _served
from test_store_mode_skill_fold import stored  # noqa: F401 - the store-mode vault
from test_vault_store_migration import vault  # noqa: F401 - the store fixtures' dependency

from evermatter import (
    commands,
    context_catalogue,
    context_views,
    freshness,
    readiness,
    working_set_runtime,
)
from evermatter.collection_store import connection
from evermatter.collection_store.writer import CollectionWriter
from evermatter.governance import principal
from evermatter.vault import walk_vault_md
from evermatter.writer_lease import invoke_command

OWNER = principal.owner_principal(surface="library")
KB = "Knowledge Base"
PEOPLE = f"{KB}/Entities/People"
DELETED, MOVED, SUPERSEDED, REWRITTEN = (
    f"{PEOPLE}/{name}.md" for name in ("quillon-harrow", "isolde-fennimore", "barnaby-thistlewood", "ottoline-crabtree")
)
MOVED_TO = f"{PEOPLE}/fennimore-the-tuner.md"
MILL, KILN = f"{KB}/Products/tidewater-mill.md", f"{KB}/Products/lime-kiln.md"
WHEEL_TALK, BELLOWS_TALK = f"{KB}/Notes/wheel-repair.md", f"{KB}/Notes/bellows-repair.md"
PROJECT = f"{KB}/Notes/pier-lantern-works.md"
WHEEL, BELLOWS = "Copper wheel ordered", "Leather bellows ordered"
OLD, NEW = "Counts the winter herring", "Keeps the lighthouse ledger"


def _page(title: str, summary: str, kind: dict, ident: int, body: str = "Kept in the harbour register.") -> tuple[dict, str]:
    fields = {
        "title": title, "exomem_id": f"00000000-0000-4000-8000-{ident:012d}", "summary": summary,
        "updated": f"2026-03-{ident:02d}", **kind,
    }
    return fields, f"{body}\n"


PERSON = {"type": "entity", "entity_type": "person", "status": "active"}
PRODUCT = {"type": "note"}
TALK = {"type": "note", "status": "active"}
HUB = {**TALK, "tags": ["hub"]}
PAGES = {
    DELETED: _page("Quillon Harrow", "Repairs the marmalade barometer", PERSON, 3),
    MOVED: _page("Isolde Fennimore", "Tunes the harbour bells", PERSON, 4),
    SUPERSEDED: _page("Barnaby Thistlewood", "Paints the ferry signs", PERSON, 5),
    REWRITTEN: _page("Ottoline Crabtree", OLD, PERSON, 6),
    MILL: _page("Tidewater Mill", "Grinds the harbour flour", PRODUCT, 7),
    KILN: _page("Lime Kiln", "Burns the quarry lime", PRODUCT, 8),
    WHEEL_TALK: _page(WHEEL, "The mill waits for a wheel", TALK, 9, "The [[tidewater-mill]] waits."),
    PROJECT: _page("Pier Lantern Works", "Mends every lantern on the pier", HUB, 11),
    BELLOWS_TALK: _page(BELLOWS, "The kiln waits for its bellows", TALK, 10, "The [[lime-kiln]] waits."),
}


def _text(page: tuple[dict, str]) -> str:
    fields, body = page
    return "---\n" + "".join(f"{key}: {value}\n" for key, value in fields.items()) + f"---\n\n{body}"


def _command(name: str):
    return next(command for command in commands.PRODUCT_COMMANDS if command.name == name)


def _recall(root: Path, turn: str) -> dict:
    with principal.request_scope(OWNER):
        return invoke_command(_command("activate_context"), root, turn=turn, max_chars=8000)


class Served:
    """A vault served in one process, and the commands that change it."""

    def __init__(self, root: Path, writer=None) -> None:
        self.root, self.writer = root, writer

    def run(self, name: str, **arguments):
        if self.writer is None:
            with principal.request_scope(OWNER):
                return invoke_command(_command(name), self.root, **arguments)
        with store._store_thread(self.root, self.writer), principal.request_scope(OWNER):
            result = invoke_command(_command(name), self.root, **arguments)
        store._settle(self.root, self.writer)
        return result

    def warm(self) -> dict:
        for _turn in range(store.WARM_TURNS):  # the first recalls build the index, the catalogue and then the map
            packet = _recall(self.root, "")
            working_set_runtime.join_builds(self.root)
            if context_views._OWNER_MAPS and not packet["map"]["stale"] and "index_stale" not in packet["generation"]:
                return packet
        raise AssertionError(packet["generation"])


@pytest.fixture(params=["files", "store"])
def served(request, tmp_path, monkeypatch):
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    monkeypatch.setenv(working_set_runtime.WARM_COALESCE_ENV, "0.05")
    if request.param == "files":
        root, _call = _served(tmp_path, monkeypatch)
    else:
        root = request.getfixturevalue("stored")
    working_set_runtime.reset_caches_for_tests()
    context_catalogue.reset_behind_for_tests()
    with context_views._OWNER_MAPS_LOCK:
        context_views._OWNER_MAPS.clear()
    readiness.manage_runtime()
    try:
        if request.param == "files":
            for rel, page in PAGES.items():
                (root / rel).parent.mkdir(parents=True, exist_ok=True)
                (root / rel).write_text(_text(page), encoding="utf-8")
            # The service's file watcher keeps this registry live; each write below publishes to it.
            pages = [(str(page), freshness.stat_signature(page)) for page in walk_vault_md(root)]
            freshness.seed(root, "vault", pages)
            freshness.seed(root, "kb", [entry for entry in pages if Path(entry[0]).is_relative_to(root / KB)])
            yield Served(root)
        else:
            with connection.open_writer(connection.store_path(root), lease_check=lambda: True) as handle:
                served = Served(root, CollectionWriter(root, handle))
                for rel, (fields, body) in PAGES.items():
                    served.run("manage_memory_file", operation="create", path=rel, content=body, frontmatter=fields)
                yield served
        working_set_runtime.join_builds(root)
    finally:
        readiness.unmanage_runtime()
        context_catalogue.reset_behind_for_tests()


def _delete(served: Served, rel: str) -> None:
    served.run("manage_memory_file", operation="delete", path=rel, confirm=True, force_orphan=True)


def _move(served: Served) -> None:
    served.run("manage_memory_file", operation="move", old_path=MOVED, new_path=MOVED_TO)


def _set(served: Served, rel: str, field: str, value: str) -> None:
    served.run("edit_memory", path=rel, why="The page says it otherwise now.", operation={
        "kind": "patch_frontmatter", "field": field, "value": value,
    })


def _change_all(served: Served) -> None:
    _delete(served, DELETED)
    _move(served)
    _set(served, SUPERSEDED, "status", "superseded")
    _set(served, PROJECT, "status", "archived")
    _set(served, REWRITTEN, "summary", NEW)
    _delete(served, WHEEL_TALK)
    _set(served, BELLOWS_TALK, "title", "Leather bellows cancelled")


#: What no recall may say after `_change_all`. The moved page keeps its text, under its new path only.
UNSAID = (
    "Quillon Harrow", "Repairs the marmalade barometer", DELETED, MOVED, "Paints the ferry signs",
    "Mends every lantern on the pier", OLD, WHEEL, WHEEL_TALK, BELLOWS,
)
#: The session overview, a turn that names each changed page, and one that names nothing here.
TURNS = (
    "", "What does Quillon Harrow do?", "What does Isolde Fennimore do?", "What does Barnaby Thistlewood do?",
    "What does Ottoline Crabtree do?", "What is new at the Tidewater Mill and the Lime Kiln?",
    "How did my last sourdough bake turn out?",
)


def _freeze(monkeypatch) -> None:
    """From here on no background pass runs, so only the recall itself can notice a change."""
    monkeypatch.setattr(working_set_runtime, "_schedule_build", lambda *_args, **_kwargs: False)


def _said(root: Path) -> dict[str, dict]:
    """The next session overview and the next recalls, whole."""
    return {turn: _recall(root, turn) for turn in TURNS}


def _still(said: object, at: str = "") -> list[str]:
    """Each place in a reply that says what the changes took away."""
    if isinstance(said, dict):
        return [hit for key, value in said.items() for part in (key, value) for hit in _still(part, f"{at}/{key}")]
    if isinstance(said, (list, tuple)):
        return [hit for position, value in enumerate(said) for hit in _still(value, f"{at}/{position}")]
    return [f"{at}: {words}" for words in UNSAID if words in str(said)]


def test_the_next_recall_says_nothing_that_a_change_took_away(served, monkeypatch):
    """Catches the held map, its states and turn slice, the map as a page, and the packet without a map: each may be
    read from rows that are older than the change."""
    served.warm()
    before = _recall(served.root, "")["map"]["items"]
    listed = {item.get("path"): item for item in before}
    assert {DELETED, MOVED, SUPERSEDED, PROJECT, REWRITTEN} <= listed.keys(), "control: the overview lists them"
    assert listed[MILL]["state"]["path"] == WHEEL_TALK and listed[KILN]["state"]["path"] == BELLOWS_TALK, "control"
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "anchors")
    assert "Quillon Harrow" in str(_said(served.root)[TURNS[1]]), "control: the turn reaches the page"
    _freeze(monkeypatch)

    _change_all(served)

    for turn, packet in _said(served.root).items():
        assert _still(packet) == [], f"without a map: {turn}"
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    for turn, packet in _said(served.root).items():
        assert _still(packet) == [], f"with the map: {turn}"
        assert packet["map"]["stale"] is True, "control: the map is the one from before"
        said = str(packet["map"])
        assert NEW in said and "Grinds the harbour flour" in said, "the changed page as it reads now, and one that stayed"
    with principal.request_scope(OWNER):
        view = context_views.read_view(served.root, "evermatter://map")
    assert _still(view) == [] and NEW in str(view) and "Grinds the harbour flour" in str(view)


def test_a_delete_and_a_move_themselves_bring_the_held_map_to_the_vault(served):
    """No recall asks for anything here: the change schedules the index build, and the held map follows it."""
    served.warm()

    _delete(served, DELETED)
    _move(served)
    working_set_runtime.join_builds(served.root)

    ((_key, held),) = context_views._OWNER_MAPS.values()
    paths = {row.path for row in held.world.rows}
    assert MOVED_TO in paths and not paths & {DELETED, MOVED}


@pytest.mark.parametrize("served", ["files"], indirect=True)
def test_a_changed_page_is_read_again_once_and_past_the_bound_it_loses_its_old_text(served, monkeypatch):
    """A burst of edits must neither make every recall read the changed pages, nor let one quote them."""
    served.warm()
    _freeze(monkeypatch)
    monkeypatch.setattr(context_views, "READ_AGAIN_MAX", 1)
    asked: list[list[str]] = []
    read_again = context_catalogue.ContextCatalogue.read_again
    monkeypatch.setattr(
        context_catalogue.ContextCatalogue, "read_again",
        lambda catalogue, paths: (asked.append(list(paths)), read_again(catalogue, asked[-1]))[1],
    )
    for rel in (REWRITTEN, MOVED):
        _set(served, rel, "summary", NEW)

    said = []
    for _recall_of_many in range(3):
        items = {item.get("path"): item for item in _recall(served.root, "")["map"]["items"]}
        said.append({items[rel]["title"]: items[rel]["description"] for rel in (REWRITTEN, MOVED)})

    read, waiting = asked
    assert sorted(read + waiting) == sorted([REWRITTEN, MOVED])
    assert sorted(said[0].values()) == ["", NEW]
    assert said[1] == said[2] == {"Ottoline Crabtree": NEW, "Isolde Fennimore": NEW}

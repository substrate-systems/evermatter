"""What a page said before it was deleted, moved, retired or rewritten leaves the very next recall of the same process.

A managed runtime answers a recall from the map it holds, and a background pass brings that map to the vault later.
Every background pass is switched off here once the map is held, so only the recall itself can notice the change.
The changes go through the commands an agent uses, in a vault of files and in a store.
"""

from __future__ import annotations

import threading
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from pathlib import Path

import pytest
import test_store_mode_skill_fold as store
from test_governance_egress import _external, _reset_caches
from test_managed_collections_migration import (
    coordinator_url,  # noqa: F401 - the store fixtures' dependency
)
from test_relation_endpoints import _served
from test_store_mode_skill_fold import stored  # noqa: F401 - the store-mode vault
from test_vault_store_migration import vault  # noqa: F401 - the store fixtures' dependency
from test_working_set_withheld_twins import _withhold

from evermatter import (
    commands,
    context_catalogue,
    context_views,
    epistemic_graph,
    freshness,
    graph_sync,
    readiness,
    reserved_paths,
    schema,
    working_set,
    working_set_index,
    working_set_runtime,
)
from evermatter.collection_store import connection
from evermatter.collection_store.writer import CollectionWriter
from evermatter.governance import principal
from evermatter.vault import walk_vault_md
from evermatter.vault_store import projector
from evermatter.writer_lease import invoke_command

pytestmark = pytest.mark.timeout(300)  # a vault with a store starts slowly on a busy machine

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


#: The domain of the one page here that is filed in one.
DOMAIN = "business"
RETITLED = "Ottoline Bran"
EPISODE = {"action": "record", "episode": "ep-" + "ab" * 16, "subject": "Quay plan", "worked_on": ["Read the plan once more."]}
EARLIER, NEWEST = "The quay plan waits for the surveyor", "The quay plan is approved and work starts on Monday"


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
    SUPERSEDED: _page("Barnaby Thistlewood", "Paints the ferry signs", {**PERSON, "topics": [DOMAIN]}, 5),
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


def _recall(root: Path, turn: str, caller=OWNER) -> dict:
    with principal.request_scope(caller):
        return invoke_command(_command("activate_context"), root, turn=turn, max_chars=8000)


def _view(root: Path, ref: str, caller=OWNER) -> dict:
    with principal.request_scope(caller):
        return invoke_command(_command("read_memory"), root, path=ref)


class Served:
    """A vault served in one process, and the commands that change it."""

    def __init__(self, root: Path, writer=None) -> None:
        self.root, self.writer = root, writer

    def invoke(self, name: str, **arguments):
        """One command as the owner, with what the server injects into it."""
        command = _command(name)
        injected = (self.root, schema.load_source_schema(self.root)) if command.needs_schema else (self.root,)
        with principal.request_scope(OWNER):
            return invoke_command(command, *injected, **arguments)

    def run(self, name: str, **arguments):
        if self.writer is None:
            return self.invoke(name, **arguments)
        with store._store_thread(self.root, self.writer):
            result = self.invoke(name, **arguments)
        store._settle(self.root, self.writer)
        return result

    def write_files(self) -> None:
        """A store writes a page's file after its commit; the readers that list a folder see the page from then on."""
        if self.writer is not None:
            with store._store_thread(self.root, self.writer):
                projector.Projector(self.root, run=lambda work: work(self.writer)).run_pass()

    def warm(self) -> dict:
        for _turn in range(store.WARM_TURNS):  # the first recalls build the index, the catalogue and then the map
            packet = _recall(self.root, "")
            working_set_runtime.join_builds(self.root)
            if context_views._OWNER_MAPS and not packet["map"]["stale"] and "index_stale" not in packet["generation"]:
                return packet
        raise AssertionError(packet["generation"])


@contextmanager
def _managed(root: Path, monkeypatch):
    """A process that serves `root`: it answers from the map it holds and brings that map to the vault behind a recall."""
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    monkeypatch.setenv(working_set_runtime.WARM_COALESCE_ENV, "0.05")
    working_set_runtime.reset_caches_for_tests()
    context_catalogue.reset_behind_for_tests()
    with context_views._OWNER_MAPS_LOCK:
        context_views._OWNER_MAPS.clear()
    readiness.manage_runtime()
    try:
        # A managed process serves once it has the names of the private pages. Until then it refuses a save.
        reserved_paths.schedule_identity_catalogue_warm(root)
        assert reserved_paths.await_identity_catalogue_warm(root, 60)
        yield
        working_set_runtime.join_builds(root)
    finally:
        readiness.unmanage_runtime()
        context_catalogue.reset_behind_for_tests()


def _watched(root: Path) -> None:
    """The service's file watcher keeps this registry live; each write of a command publishes to it."""
    pages = [(str(page), freshness.stat_signature(page)) for page in walk_vault_md(root)]
    freshness.seed(root, "vault", pages)
    freshness.seed(root, "kb", [entry for entry in pages if Path(entry[0]).is_relative_to(root / KB)])


@pytest.fixture(params=["files", "store"])
def served(request, tmp_path, monkeypatch):
    if request.param == "files":
        root, _call = _served(tmp_path, monkeypatch)
        with _managed(root, monkeypatch):
            for rel, page in PAGES.items():
                (root / rel).parent.mkdir(parents=True, exist_ok=True)
                (root / rel).write_text(_text(page), encoding="utf-8")
            _watched(root)
            yield Served(root)
        return
    root = request.getfixturevalue("stored")
    with (
        _managed(root, monkeypatch),
        connection.open_writer(connection.store_path(root), lease_check=lambda: True) as handle,
    ):
        served = Served(root, CollectionWriter(root, handle))
        for rel, (fields, body) in PAGES.items():
            served.run("manage_memory_file", operation="create", path=rel, content=body, frontmatter=fields)
        yield served
        working_set_runtime.join_builds(root)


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
UNSAID = ("Quillon Harrow", "Repairs the marmalade barometer", DELETED, MOVED, OLD, WHEEL, WHEEL_TALK, BELLOWS)
#: What the map no longer says of the two pages that retired. The views that list retired pages keep them.
RETIRED = ("Paints the ferry signs", "Mends every lantern on the pier")
NEWS = "What is new at the Tidewater Mill and the Lime Kiln?"
#: The session overview, a turn that names each changed page, and one that names nothing here.
TURNS = (
    "", "What does Quillon Harrow do?", "What does Isolde Fennimore do?", "What does Barnaby Thistlewood do?",
    "What does Ottoline Crabtree do?", NEWS,
    "How did my last sourdough bake turn out?",
)


def _freeze(monkeypatch) -> None:
    """From here on no background pass runs, so only the recall itself can notice a change."""
    monkeypatch.setattr(working_set_runtime, "_schedule_build", lambda *_args, **_kwargs: False)


def _said(root: Path) -> dict[str, dict]:
    """The next session overview and the next recalls, whole."""
    return {turn: _recall(root, turn) for turn in TURNS}


def _still(said: object, at: str = "") -> list[str]:
    """Each place in a reply that says what the changes took away, or on the map what a retired page says."""
    if isinstance(said, dict):
        return [hit for key, value in said.items() for part in (key, value) for hit in _still(part, f"{at}/{key}")]
    if isinstance(said, (list, tuple)):
        return [hit for position, value in enumerate(said) for hit in _still(value, f"{at}/{position}")]
    unsaid = (*UNSAID, *RETIRED) if at.startswith("/map/") else UNSAID
    return [f"{at}: {words}" for words in unsaid if words in str(said)]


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
    assert _still({"map": view}) == [] and NEW in str(view) and "Grinds the harbour flour" in str(view)


def test_a_delete_and_a_move_themselves_bring_the_held_map_to_the_vault(served):
    """No recall asks for anything here: the change schedules the index build, and the held map follows it."""
    served.warm()

    _delete(served, DELETED)
    _move(served)
    working_set_runtime.join_builds(served.root)

    ((_key, held),) = context_views._OWNER_MAPS.values()
    paths = {row.path for row in held.world.rows}
    assert MOVED_TO in paths and not paths & {DELETED, MOVED}


def _status(items: list[dict]) -> dict[str, tuple[str, str | None]]:
    """The title and the status that a view or a packet gives each page."""
    return {
        item["path"]: (item["title"], item.get("lifecycle_class", item.get("lifecycle"))) for item in items if item.get("path")
    }


def _views(root: Path, caller=OWNER) -> dict[str, dict[str, tuple[str, str | None]]]:
    """Every view that lists retired pages, with the turns that name one."""
    refs = {
        "domain": context_views.topic_ref(DOMAIN), "unfiled": context_views.UNFILED_REF,
        "domain profile": context_views.topic_profile_ref(DOMAIN),
        "superseded page": context_views.anchor_profile_ref(SUPERSEDED),
        "archived page": context_views.anchor_profile_ref(PROJECT),
    }
    said = {name: _status(_view(root, ref, caller)["items"]) for name, ref in refs.items()}
    for turn in ("What does Barnaby Thistlewood do?", "How is Pier Lantern Works doing?", "What does Ottoline Crabtree do?"):
        said[turn] = _status(_recall(root, turn, caller)["turn_slice"]["items"])
    return said


def _packets(root: Path, monkeypatch) -> dict[str, dict[str, tuple[str, str | None]]]:
    """The packets without a map, for the same turns."""
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "anchors")
    said = {
        turn: _status(_recall(root, turn)["anchors"])
        for turn in ("What does Barnaby Thistlewood do?", "How is Pier Lantern Works doing?", "What does Ottoline Crabtree do?")
    }
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    return said


def test_a_page_that_retired_or_was_renamed_shows_its_new_status_and_title(served, monkeypatch):
    """Only the map leaves a retired page out. Every other view keeps it, as it does once the background pass is done."""
    served.warm()
    with monkeypatch.context() as held:
        _freeze(held)
        _set(served, SUPERSEDED, "status", "superseded")
        _set(served, PROJECT, "status", "archived")
        _set(served, REWRITTEN, "title", RETITLED)

        listed = _status(_recall(served.root, "")["map"]["items"])
        views, packets = _views(served.root), _packets(served.root, held)

    served.warm()
    assert listed[REWRITTEN][0] == RETITLED and not listed.keys() & {SUPERSEDED, PROJECT}
    assert views == _views(served.root)
    assert packets == _packets(served.root, monkeypatch)


def test_a_page_made_where_one_was_deleted_never_has_the_old_title(served, monkeypatch):
    served.warm()
    _freeze(monkeypatch)
    _delete(served, REWRITTEN)
    fields, body = _page(RETITLED, NEW, PERSON, 12)
    served.run("manage_memory_file", operation="create", path=REWRITTEN, content=body, frontmatter=fields)

    for mode in ("anchors", "maps"):
        monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", mode)
        for turn, packet in _said(served.root).items():
            assert "Ottoline Crabtree" not in str(packet) and OLD not in str(packet), (mode, turn)


@pytest.mark.parametrize("reader", ["a recall", "the background pass"])
def test_a_page_deleted_while_its_state_is_read_is_named_by_no_later_recall(served, monkeypatch, reader):
    """Catches a state that is signed after it was read: the page is gone by then, and a missing page stays missing."""
    served.warm()
    test = threading.get_ident()
    read, deleted = threading.Event(), threading.Event()
    states = context_views._anchor_states

    def slow(root, anchors, *rest):
        found = states(root, anchors, *rest)
        if threading.get_ident() != test and WHEEL in str(found) and not read.is_set():
            read.set()
            assert deleted.wait(60)
        return found

    monkeypatch.setattr(context_views, "_anchor_states", slow)
    with ThreadPoolExecutor(1) as other:
        if reader == "a recall":
            _freeze(monkeypatch)
            _set(served, WHEEL_TALK, "summary", "The mill still waits for a wheel")  # the held state is read again
            recall = other.submit(_recall, served.root, "")
            assert read.wait(60)
        else:
            _set(served, REWRITTEN, "summary", NEW)
            _recall(served.root, "")
            assert read.wait(60)
            _freeze(monkeypatch)
        _delete(served, WHEEL_TALK)
        deleted.set()
        if reader == "a recall":
            recall.result(60)
    working_set_runtime.join_builds(served.root)

    for _later in range(2):
        assert WHEEL not in str(_recall(served.root, "")["map"])


def test_a_changed_page_is_read_again_once_and_past_the_bound_it_is_left_out(served, monkeypatch):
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
        shown = _recall(served.root, "")["map"]
        items = {item.get("path"): item for item in shown["items"]}
        said.append(({rel: items[rel]["description"] for rel in (REWRITTEN, MOVED) if rel in items}, shown["overflow"]))

    read, waiting = asked
    assert sorted(read + waiting) == sorted([REWRITTEN, MOVED])
    assert said[0][0] == {read[0]: NEW} and said[0][1].startswith("Not shown: 1.")
    assert said[1] == said[2] and said[1][0] == {REWRITTEN: NEW, MOVED: NEW} and said[1][1].startswith("Not shown: 0.")


@pytest.mark.parametrize("served", ["store"], indirect=True)
def test_a_page_whose_file_is_written_after_the_commit_has_not_changed(served, monkeypatch):
    """The store gives a page the time of its file once that is written. Every page of a large save then read as
    changed, and a recall left out all of them but the few that it could read again."""
    served.warm()
    _freeze(monkeypatch)
    for module in (working_set_index, context_views):
        monkeypatch.setattr(module, "READ_AGAIN_MAX", 0)
    signed = working_set_index.page_signatures(served.root, PAGES)

    served.write_files()
    _set(served, REWRITTEN, "summary", NEW)

    now = working_set_index.page_signatures(served.root, PAGES)
    assert not [rel for rel in PAGES if now[rel] == signed[rel]], "control: each page has the time of its file"
    shown = _recall(served.root, "")["map"]
    assert {item.get("path") for item in shown["items"]} >= {DELETED, MOVED, SUPERSEDED, PROJECT, MILL, KILN}
    assert shown["overflow"].startswith("Not shown: 1."), "only the page that did change is left out"


def test_a_save_leaves_the_names_of_the_other_pages_known(served, monkeypatch):
    """The index signed a page of the store in one way and a recall in another. So after each save every page read as
    changed, and until the index followed, a turn found only the few that the recall could read again."""
    served.warm()
    _freeze(monkeypatch)
    monkeypatch.setattr(working_set_index, "READ_AGAIN_MAX", 0)
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "anchors")

    def known(turn: str) -> set[str]:
        """The pages that the index names for a turn. A search may still find the others, as a plain page."""
        return {item["path"] for item in _recall(served.root, turn)["anchors"] if item["kind"] != "page"}

    asked = "What does Ottoline Crabtree do?"
    assert REWRITTEN in known(asked), "control: the index names the page"

    _set(served, REWRITTEN, "summary", NEW)

    assert REWRITTEN not in known(asked), "control: a recall compares the pages, and may read none again"
    assert DELETED in known("What does Quillon Harrow do?")


def test_a_rewritten_recap_is_shown_in_its_new_text(served, monkeypatch):
    """Whoever saves where the work stands and asks at once in a new conversation is told where it stood before."""
    served.warm()  # a process that has just started refuses a save
    served.run("episode_memory", summary=EARLIER, **EPISODE)
    served.write_files()
    served.warm()
    assert EARLIER in str(_recall(served.root, "")["map"]["items"]), "control: the map quotes the recap"
    _freeze(monkeypatch)

    served.run("episode_memory", summary=NEWEST, **EPISODE)
    served.write_files()

    shown = _recall(served.root, "")["map"]
    assert shown["stale"] and EARLIER not in str(shown) and NEWEST in str(shown["items"])


@pytest.mark.parametrize("served", ["files"], indirect=True)
def test_a_catalogue_that_an_earlier_pass_brought_to_the_vault_is_not_behind(served):
    """A pass that an earlier recall asked for reads what was written since. The next one finds nothing left to read."""
    served.warm()
    _set(served, REWRITTEN, "title", RETITLED)
    working_set_runtime.join_builds(served.root)
    with (
        closing(context_catalogue.ContextCatalogue(served.root)) as catalogue,
        closing(working_set_index.WorkingSetIndex(served.root)) as index,
    ):
        def behind(asked: str, fold: str) -> bool:
            return context_catalogue._advance_delta(served.root, catalogue, index, asked, fold)

        assert not behind("the key before the write", context_catalogue.FOLD_BACKGROUND)
        assert behind("the key after it", context_catalogue.FOLD_DEFER), "control: no pass has seen this key"
        assert not behind("the key after it", context_catalogue.FOLD_BACKGROUND)
        assert not behind("the key after it", context_catalogue.FOLD_DEFER)


def test_a_recall_abstains_when_the_pages_cannot_be_compared(served, monkeypatch):
    served.warm()
    _freeze(monkeypatch)
    _delete(served, DELETED)
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "anchors")

    def refuse(*_asked, **_which):
        raise RuntimeError("no signature could be read")

    monkeypatch.setattr(working_set_index.WorkingSetIndex, "follow_the_vault", refuse)

    packet = _recall(served.root, TURNS[1])

    assert not packet["anchors"] and "Quillon Harrow" not in str(packet)


def _wait_for_the_graph(root: Path) -> None:
    """The graph follows a change of the pages in a thread of its own, and a recall in that time has no connections."""
    graph_sync.await_active_rebuild(root)
    assert epistemic_graph.EpistemicGraphIndex(root).available()


def _replies(root: Path, monkeypatch, caller) -> dict[tuple[str, str], object]:
    """Every whole reply that a caller can ask for here, without the tokens and the id that are new in each reply."""
    refs = (
        "evermatter://map", context_views.UNFILED_REF, context_views.topic_ref(DOMAIN), context_views.topic_profile_ref(DOMAIN),
        *(context_views.anchor_profile_ref(rel) for rel in (SUPERSEDED, PROJECT, REWRITTEN)),
    )
    said: dict[tuple[str, str], object] = {("view", ref): _view(root, ref, caller) for ref in refs}
    for mode in ("anchors", "maps"):
        monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", mode)
        for turn in (*TURNS, "What does the Lime Kiln burn?"):
            packet = _recall(root, turn, caller)
            said[mode, turn] = packet
            for own in ("continuity", "served_context_id"):
                packet.pop(own, None)
    return said


TURNS_OF_CHANGED = {"What does Barnaby Thistlewood do?": SUPERSEDED, "How is Pier Lantern Works doing?": PROJECT}


def _change_what_the_caller_sees(served: Served) -> None:
    """Two pages retire, and one gets a title whose raw text names the page that the caller may not see."""
    _set(served, SUPERSEDED, "status", "superseded")
    _set(served, PROJECT, "status", "archived")
    _set(served, REWRITTEN, "title", f"{RETITLED} of the [[lime-kiln]]")


#: Every way in which a reply could name the withheld page, or quote it.
WITHHELD = ("lime-kiln", "Lime Kiln", "quarry lime", "Burns nothing now")


def _apart(one: object, other: object, at: tuple = ()) -> list[tuple]:
    """Where two replies differ, by the keys that lead there."""
    if isinstance(one, Mapping) and isinstance(other, Mapping):
        return [found for key in sorted({*one, *other}, key=str) for found in _apart(one.get(key), other.get(key), (*at, key))]
    if isinstance(one, list) and isinstance(other, list) and len(one) == len(other):
        return [found for i, pair in enumerate(zip(one, other, strict=True)) for found in _apart(*pair, (*at, i))]
    return [] if one == other else [(at, str(one)[:80], str(other)[:80])]


def _names_withheld(said: Mapping) -> list[tuple]:
    # A turn is the caller's own words, so a reply may repeat them; it is the key here, and no value may hold them.
    return [(asked, words) for asked, reply in said.items() for words in WITHHELD if words in str(reply)]


def test_a_change_of_a_withheld_page_changes_no_word_that_a_restricted_caller_hears(served, monkeypatch):
    """A caller who may not see a page is told neither what it says nor that it is among the pages that changed.

    While pages that this caller sees wait for the background pass it is answered that the index is warming, and never
    from the older map.
    """
    _withhold(served.root, KILN, ceiling=0)
    _reset_caches()
    served.warm()
    caller = _external()
    items = _recall(served.root, "", caller)["map"]["items"]
    assert {SUPERSEDED, PROJECT, REWRITTEN} <= _status(items).keys(), "control: this caller has a map"
    with monkeypatch.context() as held:
        _freeze(held)
        _change_what_the_caller_sees(served)
        _wait_for_the_graph(served.root)
        without = _replies(served.root, held, caller)
        pointers = without["anchors", NEWS]["pointers"]
        assert WHEEL in [pointer["title"] for pointer in pointers if pointer["role"] == "connections"], "control"

        _set(served, KILN, "summary", "Burns nothing now")
        # No wait here: whether the graph that follows this change takes a connection away is the question.
        said = _replies(served.root, held, caller)

    assert not (apart := _apart(without, said)), apart
    assert _names_withheld(said) == []
    assert said["maps", ""]["abstention"]["reason"] == "index_warming", "this caller is never served the older map"
    served.warm()
    _wait_for_the_graph(served.root)
    later = {("maps", turn): _recall(served.root, turn, caller) for turn in ("", *TURNS_OF_CHANGED, f"What does {RETITLED} do?")}
    listed = _status(later["maps", ""]["map"]["items"])
    assert listed[REWRITTEN][0].startswith(RETITLED) and not listed.keys() & {SUPERSEDED, PROJECT}
    of_turn = {rel: _status(later["maps", turn]["turn_slice"]["items"])[rel][1] for turn, rel in TURNS_OF_CHANGED.items()}
    assert of_turn == {SUPERSEDED: "superseded", PROJECT: "retired"} and _names_withheld(later) == []


@pytest.mark.parametrize("served", ["files"], indirect=True)
def test_a_restricted_caller_is_served_the_changed_pages_that_it_sees_and_no_count_of_the_others(served, monkeypatch):
    """A burst leaves pages waiting by name. The catalogue can then tell this caller its lag, and serves it older rows."""
    _withhold(served.root, KILN, ceiling=0)
    _reset_caches()
    served.warm()
    caller = _external()
    _freeze(monkeypatch)
    # Only what waits by name is behind. Here the index is behind too, and then this caller hears that it warms.
    monkeypatch.setattr(
        context_catalogue, "ensure_unlisted",
        lambda root, **_how: (context_catalogue.READY, context_catalogue.ContextCatalogue(root), False),
    )

    def wait(*changed: tuple[str, str, str]) -> dict:
        # The file watcher has not reported these writes, so the catalogue's own list is all that knows of them.
        for rel, old, new in changed:
            text = (served.root / rel).read_text(encoding="utf-8")
            assert old in text
            (served.root / rel).write_text(text.replace(old, new), encoding="utf-8")
        with closing(context_catalogue.ContextCatalogue(served.root)) as catalogue:
            catalogue.update([rel for rel, _old, _new in changed], (), limit=0)
            assert {rel for rel, _old, _new in changed} <= set(catalogue.pending())
        return _replies(served.root, monkeypatch, caller)

    without = wait(
        (SUPERSEDED, "status: active", "status: superseded"), (PROJECT, "status: active", "status: archived"),
        (REWRITTEN, "title: Ottoline Crabtree", f"title: {RETITLED} of the [[lime-kiln]]"),
    )
    said = wait((KILN, "Burns the quarry lime", "Burns nothing now"))

    shown = said["maps", ""]["map"]
    assert shown["stale"] is True, "control: this caller is served, from rows that are older than the change"
    listed = _status(shown["items"])
    assert listed[REWRITTEN][0].startswith(RETITLED) and not listed.keys() & {SUPERSEDED, PROJECT}
    unfiled = _status(said["view", context_views.UNFILED_REF]["items"])
    assert unfiled[PROJECT][1] == "retired" and unfiled[REWRITTEN][0].startswith(RETITLED)
    assert _status(said["view", context_views.topic_ref(DOMAIN)]["items"])[SUPERSEDED][1] == "superseded"
    assert not (apart := _apart(without, said)), apart
    assert _names_withheld(said) == []


def test_a_changed_title_is_read_again_without_its_links(served, monkeypatch):
    """The turn slice's connections name a page by this title, and a link in it may name a page that is withheld."""
    served.warm()
    _freeze(monkeypatch)
    _set(served, BELLOWS_TALK, "title", "Bellows of the [[lime-kiln]]")
    with closing(context_catalogue.ContextCatalogue(served.root)) as catalogue:
        entries = list(catalogue.entries_by_id([BELLOWS_TALK, MILL]))

    (title,) = working_set._titles_now(served.root, entries).values()

    assert title and "lime-kiln" not in title


def _filed(root: Path) -> tuple[str | None, dict[str, str]]:
    """The date that the next overview gives the domain of these pages, None where it lists no such domain, and the date
    of each page that it lists."""
    shown = _recall(root, "")["map"]
    [topic] = [item["activity"] for item in shown["items"] if item["ref"].endswith(f"/topic/{DOMAIN}")] or [None]
    return topic, {item["path"]: item["activity"] for item in shown["items"] if "path" in item}


def test_a_topic_takes_its_date_from_the_pages_that_are_left(served, monkeypatch):
    """Catches a topic with the date of a page that is gone, also where the page with the next date is gone too, and a
    topic that is listed when none of its pages is left. The next recall says it as the next build does."""
    newest, second = (f"{PEOPLE}/{name}.md" for name in ("perpetua-gannet", "lorcan-fulmar"))
    for rel, name, day in ((newest, "Perpetua Gannet", 28), (second, "Lorcan Fulmar", 27)):
        fields, body = _page(name, "Rows the pilot boat", {**PERSON, "topics": [DOMAIN]}, day)
        served.run("manage_memory_file", operation="create", path=rel, content=body, frontmatter=fields)
    served.warm()
    topic, dates = _filed(served.root)
    assert topic == dates[newest] > dates[second] > dates[SUPERSEDED], "control: each page has a date of its own"
    schedule = working_set_runtime._schedule_build
    _freeze(monkeypatch)

    _delete(served, newest)
    _delete(served, second)
    held_back = _filed(served.root)
    assert held_back[0] == dates[SUPERSEDED]
    _set(served, SUPERSEDED, "summary", NEW)
    assert _filed(served.root)[0] == dates[SUPERSEDED], "a page that only changed still lends its date"
    _delete(served, SUPERSEDED)
    assert _filed(served.root)[0] is None

    monkeypatch.setattr(working_set_runtime, "_schedule_build", schedule)
    served.warm()
    assert _filed(served.root)[0] is None, "control: so says the build"


@pytest.mark.parametrize("served", ["files"], indirect=True)
def test_a_project_shows_as_the_registry_has_it_now(served, monkeypatch):
    """Catches a recall that goes on with a project that was taken off the list, or with the name that one had before.
    The new name shares no word with the old one, so only a recall that knows it finds the project by it."""
    registry = served.root / KB / "_Schema/project-keys.yaml"
    entry = "  {}:\n    folder: {}\n    category: works\n"
    kept, removed = ("slate-quay", "Slate Quay"), ("kelp-farm", "Kelp Farm")
    registry.write_text(f"projects:\n{entry.format(*kept)}{entry.format(*removed)}", encoding="utf-8")
    shown = str(served.warm()["map"])
    assert "Slate Quay" in shown and "Kelp Farm" in shown, "control: the overview lists both"
    _freeze(monkeypatch)

    registry.write_text(f"projects:\n{entry.format(kept[0], 'Granite Pier')}", encoding="utf-8")

    for turn in ("", "what is new at the kelp farm?", "what is new at the slate quay?"):
        packet = _recall(served.root, turn)
        assert "Granite Pier" in str(packet["map"]) and packet["map"]["stale"] is True, turn
        assert "Kelp Farm" not in str(packet) and "Slate Quay" not in str(packet), turn
    assert "Granite Pier" in str(_recall(served.root, "what is new at the granite pier?")["turn_slice"])

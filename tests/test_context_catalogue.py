"""The context catalogue: raw declarations per entry, folded the same way however it is reached.

The workflow under test is a vault edit reaching a reader's memberships and
description coverage. The checks below name what only a real vault catches: a
topic declared through the wrong door, an incremental update that drifts from a
full build, a kill switch that still builds, and a stale parse published as
current.
"""

from __future__ import annotations

import itertools
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest
from conftest import _drain_background_threads
from test_working_set_index import _seed_planning

from evermatter import context_catalogue as cc
from evermatter import (
    episode_capture,
    episode_memory,
    epistemic_graph,
    foreground_priority,
    freshness,
    request_budget,
    working_set_index,
    working_set_runtime,
)
from evermatter.governance import principal

KB = "Knowledge Base"
INSIGHTS = f"{KB}/Notes/Insights"


def _write(vault: Path, rel: str, text: str) -> str:
    path = vault / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return rel


def _page(vault: Path, name: str, frontmatter: str = "", body: str = "Body.\n", folder: str = INSIGHTS) -> str:
    return _write(vault, f"{folder}/{name}.md", f"---\ntype: insight\nstatus: active\n{frontmatter}---\n\n# {name}\n\n{body}")


def _seed(vault: Path) -> None:
    """One page for each way the spec says a page does, or does not, join a topic."""
    _write(
        vault,
        f"{KB}/_Schema/source-taxonomy.yaml",
        "schema_version: 1\n"
        "domains:\n"
        "  harbour: {label: Harbour, path_label: Harbour, description: Quays and moorings.}\n"
        "  fleet: {label: Fleet, path_label: Fleet}\n"
        "  old-harbour: {label: Old harbour, path_label: Old Harbour, status: deprecated, replaced_by: harbour}\n",
    )
    _write(
        vault,
        f"{KB}/_Schema/project-keys.yaml",
        "projects:\n"
        "  harbour-ops: {folder: Harbour Ops, category: domain, domain: harbour}\n"
        "  fleet-ops: {folder: Fleet Ops, category: domain, domain: [fleet, no-such-domain]}\n"
        "  plain: {folder: Plain, category: product}\n",
    )
    # A `topics` field, with an authored one-line summary.
    _page(vault, "mooring-lines", "topics: [harbour]\nsummary: How the quay lines are rated.\n")
    # Membership through a project key whose registry entry names a domain.
    _page(vault, "tide-work", "project: harbour-ops\n")
    # An authored `member_of` relation: it takes the topics its target declares.
    _page(vault, "dock-roster", body="## Relations\n\n- member_of [[Knowledge Base/Notes/Insights/mooring-lines]]\n")
    # One resolvable (a deprecated key maps to its replacement), one unresolved value.
    _page(vault, "crane-notes", "topics: [old-harbour, tug-schedules]\n")
    # A `domain` field is not a declaration; the page has no topics.
    _page(vault, "buoy-trial", "domain: ops\n")
    # A mention is not an edge.
    _page(vault, "quay-mention", body="See [[mooring-lines]] for the ratings.\n")
    # Membership does not chain: the first page joins the second, the second joins a topic.
    _page(vault, "chain-first", body="## Relations\n\n- member_of [[Knowledge Base/Notes/Insights/chain-second]]\n")
    _page(vault, "chain-second", body="## Relations\n\n- member_of [[Knowledge Base/Notes/Insights/mooring-lines]]\n")
    # Unfiled, and a project whose only domain does not resolve.
    _page(vault, "loose-end")
    _page(vault, "fleet-notes", "project: fleet-ops\n")
    # Navigation pages, whatever their case: activation keeps them from becoming anchors, so they are not notes.
    _page(vault, "index", "topics: [harbour]\n")
    _page(vault, "README", "topics: [harbour]\n")
    # An anchor, a page the walk skips, and raw material.
    _page(vault, "harbour-hub", "tags: [hub]\ntopics: [harbour]\n")
    _page(vault, "skipped", folder=f"{KB}/Templates")
    _write(vault, f"{KB}/Sources/Articles/raw-capture.md", "---\ntype: source\ntopics: [harbour]\n---\n\nRaw.\n")


def _graph(vault: Path) -> None:
    # A planning or episode write starts a background graph rebuild; a second owner would be refused.
    _drain_background_threads()
    epistemic_graph.EpistemicGraphIndex(vault).rebuild_all()


def _anchors(vault: Path) -> None:
    """The activation index the catalogue mirrors its anchors from; `ensure` brings it current first."""
    working_set_index.WorkingSetIndex(vault).update()


def _built(vault: Path) -> cc.ContextCatalogue:
    from evermatter.vault_store import mode

    # Store-mode writes already derive the graph that the catalogue reads.
    if not mode.store_mode_active(vault):
        _graph(vault)
    working_set_index.WorkingSetIndex(vault).rebuild()
    catalogue = cc.ContextCatalogue(vault)
    catalogue.rebuild()
    return catalogue


def _topics(catalogue: cc.ContextCatalogue) -> dict[str, tuple[str, ...]]:
    return {path.rsplit("/", 1)[-1].removesuffix(".md"): keys for path, keys in catalogue.memberships().topics.items()}


def test_a_page_joins_a_topic_only_by_the_declarations_the_spec_names(vault: Path) -> None:
    _seed(vault)
    catalogue = _built(vault)

    stored = {entry.path.rsplit("/", 1)[-1].removesuffix(".md"): entry for entry in catalogue.entries()}
    assert stored["crane-notes"].topics == ("old-harbour", "tug-schedules")  # raw, not resolved
    assert stored["tide-work"].projects == ("harbour-ops",)
    assert "raw-capture" not in stored and "skipped" not in stored
    assert "index" not in stored and "README" not in stored

    topics = _topics(catalogue)
    assert topics["mooring-lines"] == ("harbour",)
    assert topics["tide-work"] == ("harbour",)
    assert topics["dock-roster"] == ("harbour",)  # through its authored member_of
    assert topics["crane-notes"] == ("harbour",)  # deprecated key reads as its replacement
    assert topics["buoy-trial"] == ()  # `domain:` declares nothing
    assert topics["quay-mention"] == ()  # a mention does not spread
    assert topics["chain-second"] == ("harbour",)
    assert topics["chain-first"] == ()  # not transitive
    assert topics["loose-end"] == ()

    joined = catalogue.memberships()
    assert {path.rsplit("/", 1)[-1]: values for path, values in joined.unresolved.items()} == {
        "crane-notes.md": ("tug-schedules",)
    }
    assert dict(joined.unresolved_project_domains) == {"fleet-ops": ("no-such-domain",)}
    assert topics["fleet-notes"] == ("fleet",)


def test_switched_off_skills_cannot_hide_a_live_name_at_the_lookup_limit(vault: Path) -> None:
    for folder, status in (("earlier", "archived"), ("next", "draft"), ("today", "published")):
        _write(vault, f"{KB}/Skills/{folder}/SKILL.md",
               f"---\nname: berth-check\ndescription: Check a berth.\nstatus: {status}\n---\n\nCheck it.\n")

    with closing(_built(vault)) as catalogue:
        matches, complete = catalogue.skills_named(["berth-check"], limit=1)

    assert complete
    assert matches == {"berth-check": [f"{KB}/Skills/today/SKILL.md"]}


def test_an_existing_catalogue_rederives_the_profile_of_its_collections(vault: Path) -> None:
    _seed(vault)
    planning_path = _seed_planning(vault)
    catalogue = _built(vault)
    catalogue.close()
    with closing(sqlite3.connect(catalogue.path)) as conn, conn:
        conn.execute("ALTER TABLE entries DROP COLUMN collection_profile")
        # Older entry digests predate the profile field as well.
        conn.execute("UPDATE entries SET entry_digest = 'previous format' WHERE path = ?", (planning_path,))

    with closing(cc.ContextCatalogue(vault)) as upgraded:
        assert planning_path in upgraded.pending()
        upgraded.update([])
        collection, = upgraded.entries_by_id([planning_path])
        assert planning_path not in upgraded.pending()
        assert collection.collection_profile == "planning"


def test_an_incremental_update_equals_a_fresh_build_after_every_kind_of_edit(vault: Path, tmp_path: Path) -> None:
    _seed(vault)
    _seed_planning(vault)
    (vault / f"{KB}/Sources/Episodes").mkdir(parents=True, exist_ok=True)
    catalogue = _built(vault)
    kinds = {entry.kind for entry in catalogue.entries()}
    assert kinds == {cc.KIND_ANCHOR, cc.KIND_NOTE, cc.KIND_COLLECTION}  # a thread arrives in the last step

    def snapshot(target: cc.ContextCatalogue):
        return target.entries(), target.membership_edges(), target.pending()

    def fresh_build(label: str):
        reference = cc.ContextCatalogue(vault, path=tmp_path / f"{label}.sqlite")
        reference.rebuild()
        return snapshot(reference)

    def update(*args, **kwargs) -> None:
        _anchors(vault)
        catalogue.update(*args, **kwargs)

    def check(label: str) -> None:
        assert snapshot(catalogue) == fresh_build(label), label

    created = _page(vault, "new-berth", "topics: [fleet]\n")
    _graph(vault)
    update([created])
    check("create")

    edited = _page(vault, "loose-end", "topics: [harbour]\n", body="Now filed.\n")
    update([edited])
    check("set-topics")

    old, new = f"{INSIGHTS}/quay-mention.md", f"{INSIGHTS}/quay-notes.md"
    (vault / old).rename(vault / new)
    _graph(vault)
    update([new], [old])
    check("rename")

    (vault / f"{INSIGHTS}/buoy-trial.md").unlink()
    update(deleted=[f"{INSIGHTS}/buoy-trial.md"])
    check("delete")

    generation = catalogue.generation()
    _write(
        vault,
        f"{KB}/_Schema/project-keys.yaml",
        "projects:\n  harbour-ops: {folder: Harbour Ops, category: domain, domain: fleet}\n"
        "  fleet-ops: {folder: Fleet Ops, category: domain}\n  plain: {folder: Plain, category: product}\n",
    )
    update()
    check("project-key-domain")
    assert catalogue.generation() == generation  # nothing stored changed; the topics moved at read time
    assert _topics(catalogue)["tide-work"] == ("fleet",)

    for revision in ("First recap.", "Second recap."):
        with principal.request_scope(principal.owner_principal(surface="library")):
            episode_memory.record(
                vault, _source_schema(vault), episode="ep-" + "ab" * 16, subject="Berth planning", summary=revision,
                worked_on=[revision],
            )
        _graph(vault)
        update()
        check(f"episode: {revision}")
    assert len(catalogue.entries(cc.KIND_THREAD)) == 1  # a recap revision rewrites the episode's one page

    # An older release wrote one file per revision, and those files stay beside the live page in one thread.
    (live,) = (vault / f"{KB}/Sources/Episodes").glob("*.md")
    _group, order, _digest = episode_capture.filename_parts(live.name)
    earlier = live.with_name(live.name.replace(order, "20200101t000000000000"))
    earlier.write_bytes(live.read_bytes())
    _graph(vault)
    update([earlier.relative_to(vault).as_posix()])
    check("older-layout-revision")
    threads = catalogue.entries(cc.KIND_THREAD)
    assert len(threads) == 2 and len({entry.thread_key for entry in threads}) == 1

    _write(vault, f"{KB}/Templates/skipped.md", "---\ntype: insight\n---\n\nEdited.\n")
    generation = catalogue.generation()
    update([f"{KB}/Templates/skipped.md"])
    assert catalogue.generation() == generation
    check("skipped-folder")


def _source_schema(vault: Path):
    from evermatter import schema

    return schema.load_source_schema(vault)


def test_a_description_serves_no_part_of_a_page_it_links_to(vault: Path) -> None:
    """A link is removed whole before the cut, which would otherwise fall inside it and serve half a page name."""
    run_up = "a" * 230 + " see [[Harbour wiki page]] now"
    _page(vault, "authored-cut", f"summary: {run_up}\n")
    _page(vault, "lede-cut", body=run_up + "\n")
    catalogue = _built(vault)

    descriptions = {entry.path.rsplit("/", 1)[-1]: entry.description for entry in catalogue.entries()}

    assert descriptions["authored-cut.md"] == "a" * 230 + " see now"
    assert descriptions["lede-cut.md"] == "a" * 230 + " see now"


def test_the_kill_switch_builds_and_reads_nothing(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _seed(vault)
    monkeypatch.setenv("EVERMATTER_DISABLE_WORKING_SET", "1")

    state, catalogue, stale = cc.ensure(vault)

    assert (state, catalogue, stale) == ("disabled", None, False)
    assert cc.ContextCatalogue(vault).update()["disabled"] is True
    assert not cc.sidecar_path(vault).exists()


def test_a_file_that_changes_between_parse_and_commit_stays_pending(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed(vault)
    catalogue = _built(vault)
    target = _page(vault, "mooring-lines", "topics: [harbour]\nsummary: Before.\n")
    catalogue.update([target])
    read = cc._read_page

    def read_then_rewrite(absolute: Path, vault_root: Path):
        page = read(absolute, vault_root)
        absolute.write_text(absolute.read_text(encoding="utf-8") + "\nAppended after the parse.\n", encoding="utf-8")
        return page

    _write(vault, target, (vault / target).read_text(encoding="utf-8").replace("Before.", "After."))
    monkeypatch.setattr(cc, "_read_page", read_then_rewrite)
    catalogue.update([target])
    monkeypatch.undo()

    held = next(entry for entry in catalogue.entries() if entry.path == target)
    assert held.description == "Before." and catalogue.pending() == {target: cc.PENDING_CHANGED}

    catalogue.update([])
    settled = next(entry for entry in catalogue.entries() if entry.path == target)
    assert settled.description == "After." and catalogue.pending() == {}


def test_coverage_counts_descriptions_by_origin_and_serves_the_owner_only(vault: Path) -> None:
    _seed(vault)
    catalogue = _built(vault)

    coverage = catalogue.owner_coverage()

    assert coverage["available"] is True
    assert coverage["descriptions"][cc.KIND_NOTE][cc.ORIGIN_AUTHORED] == 1  # mooring-lines carries a summary
    assert coverage["unresolved_declarations"] == {
        "topics": 1, "project_domains": 1, "carrier_topics": 0, "home_topics": 0,
    }
    guest = principal.RequestPrincipal("principal:" + "ab" * 32, surface="mcp", issuer_family="mcp-oauth:synthetic")
    with principal.request_scope(guest):
        assert catalogue.owner_coverage() == {"available": False, "reason": "audience_restricted"}


def test_ensure_builds_inline_when_unmanaged_and_in_the_background_when_managed(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed(vault)
    monkeypatch.setattr(cc, "_managed", lambda: True)

    state, catalogue, _ = cc.ensure(vault)
    assert (state, catalogue) == ("index_warming", None)  # the request thread did not walk the vault
    working_set_runtime.join_builds(vault)
    state, catalogue, stale = cc.ensure(vault)
    assert state == cc.READY and catalogue is not None and catalogue.built()

    monkeypatch.setattr(cc, "_managed", lambda: False)
    cc.ContextCatalogue(vault).reset()
    state, catalogue, stale = cc.ensure(vault)
    assert state == cc.READY and catalogue is not None and catalogue.built() and not stale


ROSTER, MOORING = f"{INSIGHTS}/dock-roster.md", f"{INSIGHTS}/mooring-lines.md"


def _recall(vault: Path, stamp: str = "one", fold: str = cc.FOLD_INLINE) -> cc.ContextCatalogue:
    """What one read of an unchanged vault opens, once the background work that it asked for is done."""
    state, catalogue, unlisted = cc.ensure_unlisted(vault, freshness_stamp=stamp, fold=fold)
    working_set_runtime.join_builds(vault)
    assert state == cc.READY and catalogue is not None and not unlisted
    return catalogue


def _pulls(monkeypatch: pytest.MonkeyPatch) -> list[threading.Thread]:
    """The thread of each question for the edges of the graph."""
    asked: list[threading.Thread] = []
    relation_edges = epistemic_graph.EpistemicGraphIndex.relation_edges

    def pull(self: Any, *args: Any, **named: Any) -> Any:
        asked.append(threading.current_thread())
        return relation_edges(self, *args, **named)

    monkeypatch.setattr(epistemic_graph.EpistemicGraphIndex, "relation_edges", pull)
    return asked


@pytest.mark.parametrize("fold", cc.FOLD_MODES)
@pytest.mark.parametrize("managed", [False, True], ids=["unmanaged", "managed"])
def test_a_graph_that_is_ready_late_brings_its_edges_and_no_page_is_read_again(
    vault: Path, monkeypatch: pytest.MonkeyPatch, managed: bool, fold: str
) -> None:
    """Catches a page that stays out of the topic it inherits until the vault moves again."""
    _seed(vault)
    first = _recall(vault, fold=cc.FOLD_BACKGROUND)
    assert first.graph_state() == cc.EDGES_WARMING and first.freshness_stamp() == "one", "the pages are folded"
    monkeypatch.setattr(working_set_runtime, "warm_coalesce_seconds", lambda: 0.0)
    monkeypatch.setattr(cc, "_managed", lambda: managed)
    monkeypatch.setattr(cc, "_read_page", lambda path, _root: pytest.fail(f"read {path} again"))
    asked = _pulls(monkeypatch)
    before = first.generation()

    assert _recall(vault, fold=fold).graph_state() == cc.EDGES_WARMING
    assert asked == [], "a graph with no rows is not asked for edges"
    _graph(vault)
    _recall(vault, fold=fold)
    catalogue = _recall(vault, fold=fold)

    assert catalogue.graph_state() == cc.EDGES_AVAILABLE and catalogue.generation() > before
    assert catalogue.memberships().topics[ROSTER] == ("harbour",)
    on_request = [thread is threading.current_thread() for thread in asked]
    assert on_request == [not managed or fold == cc.FOLD_BACKGROUND], "one question, and never on a managed request"


def test_a_graph_that_no_proof_admits_costs_one_proof_and_no_fold(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a proof of the whole graph, or a fold, in front of every recall while a graph is not ready."""
    _seed(vault)
    _recall(vault)
    _graph(vault)
    epistemic_graph.clear_publication_memos()
    freshness.clear()  # another process published the graph, so this one proves it from the page bytes
    proofs: list[str] = []
    asked = _pulls(monkeypatch)
    with monkeypatch.context() as unready:
        unready.setattr(
            epistemic_graph.EpistemicGraphIndex, "_snapshot_sources_match_disk",
            lambda *_args, **_named: proofs.append("proof") or False,
        )
        for _read in range(5):
            assert _recall(vault).graph_state() == cc.EDGES_WARMING
    assert (len(proofs), asked) == (1, [])

    _graph(vault)
    assert _recall(vault).memberships().topics[ROSTER] == ("harbour",)


def test_a_graph_that_is_rebuilt_beside_the_fold_is_asked_again(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches the edges of one graph stored under the token of another, which no later read of the same vault asks for."""
    _seed(vault)

    def stamp() -> str:
        return working_set_runtime.name_lookup_stamp(freshness.recall_checkpoint(vault, "kb"))

    original = stamp()
    _recall(vault, original)
    _graph(vault)
    relation_edges = epistemic_graph.EpistemicGraphIndex.relation_edges
    without: list[bool] = []

    def pull_from_a_rebuilt_graph(self: Any, *args: Any, **named: Any) -> Any:
        if not without:
            (vault / INSIGHTS).rename(tmp_path / "held")
            _graph(vault)
            without.append(True)
        return relation_edges(self, *args, **named)

    with monkeypatch.context() as rebuilt:
        rebuilt.setattr(epistemic_graph.EpistemicGraphIndex, "relation_edges", pull_from_a_rebuilt_graph)
        assert _recall(vault, original).memberships().topics[ROSTER] == ()
    assert without
    (tmp_path / "held").rename(vault / INSIGHTS)
    _graph(vault)
    assert stamp() == original, "no read after this one sees that the vault moved"

    catalogue = _recall(vault, original)
    assert catalogue.graph_state() == cc.EDGES_AVAILABLE
    assert catalogue.memberships().topics[ROSTER] == ("harbour",)


def test_edges_of_a_graph_that_moved_before_the_commit_are_not_stored(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed(vault)
    _recall(vault)
    _graph(vault)
    compare = cc._Fold._diff_edges
    moves = [lambda: _graph(vault)]

    def compare_then_rebuild(fold: Any) -> None:
        compare(fold)
        if moves:
            moves.pop()()

    monkeypatch.setattr(cc._Fold, "_diff_edges", compare_then_rebuild)
    refused = _recall(vault)
    assert (refused.graph_state(), refused.membership_edges()) == (cc.EDGES_WARMING, {})
    settled = _recall(vault)
    assert settled.graph_state() == cc.EDGES_AVAILABLE
    assert settled.membership_edges()[ROSTER] == (MOORING,)


def test_two_readers_and_a_pending_rerun_take_owed_edges_once(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a reader that found edges owed and folds them after another reader already has."""
    _seed(vault)
    _recall(vault)
    _graph(vault)
    asked = _pulls(monkeypatch)
    lock, both_found_them_owed = cc._inline_lock, threading.Barrier(2, timeout=60)

    def enter(root: Path) -> threading.Lock:
        both_found_them_owed.wait()
        return lock(root)

    with monkeypatch.context() as together:
        together.setattr(cc, "_inline_lock", enter)
        with ThreadPoolExecutor(max_workers=2) as readers:
            states = list(readers.map(lambda _reader: _recall(vault).graph_state(), range(2)))
    assert (states, len(asked)) == ([cc.EDGES_AVAILABLE] * 2, 1)

    _graph(vault)
    jobs: list[Any] = []
    monkeypatch.setattr(cc, "_managed", lambda: True)
    monkeypatch.setattr(working_set_runtime, "_schedule_build", lambda _root, *, job, **_named: jobs.append(job))
    for _reader in range(2):
        assert _recall(vault).graph_state() == cc.EDGES_WARMING, "the stored edges are an earlier graph's"
    for job in jobs:
        job()
    assert (len(jobs), len(asked)) == (2, 2)
    assert _recall(vault).graph_state() == cc.EDGES_AVAILABLE


def test_a_page_removed_beside_the_owed_edges_leaves_no_edge_behind(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches edges stored for an entry that another writer removed after they were compared with it."""
    _seed(vault)
    _recall(vault)
    _graph(vault)
    compare = cc._Fold._diff_edges
    pages = [vault / ROSTER]

    def compare_then_remove_the_member(fold: Any) -> None:
        compare(fold)
        if pages:
            assert (ROSTER, MOORING) in fold.edge_changes[1]
            pages.pop().unlink()
            cc.fold_paths(vault, [ROSTER])  # a write's own fold, which reads no graph

    with monkeypatch.context() as beside:
        beside.setattr(cc._Fold, "_diff_edges", compare_then_remove_the_member)
        catalogue = _recall(vault)
    assert pages == [] and ROSTER not in {entry.path for entry in catalogue.entries()}
    assert ROSTER not in catalogue.membership_edges(), "an entry that is gone holds no edge"

    _graph(vault)
    assert _recall(vault).membership_edges() == {
        f"{INSIGHTS}/chain-first.md": (f"{INSIGHTS}/chain-second.md",), f"{INSIGHTS}/chain-second.md": (MOORING,),
    }


def test_stopping_the_runtime_abandons_a_running_catalogue_pass(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A service that is shutting down must not wait for, or let through, a half-finished fold."""
    _seed(vault)
    _anchors(vault)
    monkeypatch.setattr(cc, "_managed", lambda: True)
    stop = threading.Event()
    read = cc._read_page

    def read_then_stop(absolute: Path, vault_root: Path):
        stop.set()  # the runtime stops while the first page is being folded
        return read(absolute, vault_root)

    monkeypatch.setattr(cc, "_read_page", read_then_stop)
    working_set_runtime.bind_shutdown(vault, stop)
    try:
        assert cc.ensure(vault)[0] == "index_warming"
        working_set_runtime.join_builds(vault)
    finally:
        working_set_runtime.reset_caches_for_tests()

    assert not cc.ContextCatalogue(vault).built()


def test_an_update_after_a_named_fold_leaves_the_edges_a_fresh_build_leaves(vault: Path, tmp_path: Path) -> None:
    """A source a named fold stored without its edges gets them from the next fold that reads the graph.

    The named fold reads no graph, and the graph does not move afterwards. The next fold pulls the edges only
    for another page it has not stored yet, so a commit that compared only the pages that fold touched would
    leave the first page without its edges for good.
    """
    _seed(vault)
    catalogue = _built(vault)
    relation = "## Relations\n\n- member_of [[Knowledge Base/Notes/Insights/mooring-lines]]\n"
    first = _page(vault, "berth-first", body=relation)
    second = _page(vault, "berth-second", body=relation)
    _graph(vault)
    _anchors(vault)
    catalogue.update([first, second], limit=0)  # both wait in `pending`; the graph's new token is stored
    assert set(catalogue.pending()) >= {first, second}

    cc.fold_paths(vault, [first])
    assert first not in catalogue.membership_edges()  # stored as an entry, without the graph's edges
    catalogue.update()

    reference = cc.ContextCatalogue(vault, path=tmp_path / "reference.sqlite")
    reference.rebuild()
    assert catalogue.membership_edges() == reference.membership_edges()
    assert catalogue.membership_edges()[first] == (f"{INSIGHTS}/mooring-lines.md",)
    assert (catalogue.entries(), catalogue.pending()) == (reference.entries(), reference.pending())


def test_a_background_fold_pauses_for_a_request_while_it_reads_the_stored_catalogue(vault: Path) -> None:
    """A warm-up over an unchanged vault folds no page, but still reads every stored row: it gives way there.

    A request in flight holds the fold at its next pause; the fold finishes once the request ends.
    """
    _seed(vault)
    _built(vault).close()
    waited: list[float] = []

    def warm() -> None:
        with foreground_priority.bulk(), closing(cc.ContextCatalogue(vault)) as catalogue:
            catalogue.update(fill_tags=True)
            waited.append(foreground_priority.pass_waited())

    fold = threading.Thread(target=warm, name="catalogue-warm-under-test")
    with foreground_priority.foreground():  # the activation in flight
        fold.start()
        fold.join(0.5)
        assert fold.is_alive(), "the fold did not give way to the request"
    fold.join(10)
    assert not fold.is_alive()
    assert waited and waited[0] > 0.0


def test_a_read_that_pauses_for_a_request_pairs_each_row_with_its_own_declarations(vault: Path) -> None:
    """The owner map's background read of the catalogue gives way to a request; a save committed meanwhile
    must reach that read whole or not at all, never as one moment's topics on another moment's summary."""
    _seed(vault)
    _built(vault).close()
    rel = f"{INSIGHTS}/mooring-lines.md"
    read: list[cc.Entry] = []

    def owner_map_read() -> None:
        with foreground_priority.bulk(), closing(cc.ContextCatalogue(vault)) as catalogue:
            read.extend(catalogue.entries(yielding=True))

    reader = threading.Thread(target=owner_map_read, name="owner-map-read-under-test")
    with foreground_priority.foreground():  # the request the read gives way to
        reader.start()
        time.sleep(0.2)  # the read takes its first table, then pauses
        _page(vault, "mooring-lines", "topics: [fleet]\nsummary: How the quay lines are rated now.\n")
        with closing(cc.ContextCatalogue(vault)) as writer:
            writer.update([rel])
    reader.join(10)

    entry = next(entry for entry in read if entry.path == rel)
    assert (entry.topics, entry.description) in {
        (("harbour",), "How the quay lines are rated."),
        (("fleet",), "How the quay lines are rated now."),
    }


def test_a_catalogue_with_no_rows_builds_without_waiting_out_the_coalescing_window(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its requests have nothing to serve, so the build that a recent build would hold back starts at once."""
    _seed(vault)
    monkeypatch.setattr(cc, "_managed", lambda: True)
    monkeypatch.setenv(working_set_runtime.WARM_COALESCE_ENV, "30")
    cc.ensure(vault)
    working_set_runtime.join_builds(vault)  # the slot's last build ended just now
    cc.ContextCatalogue(vault).reset()

    asked = time.monotonic()
    assert cc.ensure(vault)[0] == "index_warming"
    working_set_runtime.join_builds(vault)
    assert time.monotonic() - asked < 15
    assert cc.ContextCatalogue(vault).built()


@pytest.mark.parametrize("managed", (True, False), ids=("service", "library"))
@pytest.mark.parametrize("rules", ("status_dependency", "conventions_hash"))
def test_a_release_with_other_status_classes_or_conventions_refolds_the_rows(
    vault: Path, monkeypatch: pytest.MonkeyPatch, managed: bool, rules: str
) -> None:
    """Such a release moves no page and no file of the vault, so the stamp of the stored rows still stands."""
    _seed(vault)
    target = _page(vault, "mooring-lines", "status: archived\n")
    built = _built(vault)
    built.update(freshness_stamp="fresh")

    def held(catalogue: cc.ContextCatalogue) -> str | None:
        return next(entry.lifecycle_class for entry in catalogue.entries() if entry.path == target)

    ours = held(built)
    built.close()
    with closing(sqlite3.connect(cc.sidecar_path(vault))) as conn, conn:  # the rows as the release before left them
        conn.execute("UPDATE entries SET lifecycle_class = 'live', entry_digest = 'before' WHERE path = ?", (target,))
        conn.execute(
            "UPDATE catalogue_meta SET value = ? WHERE key = ?",
            ('["public", "before"]' if rules == "status_dependency" else "before", rules),
        )
    monkeypatch.setattr(cc, "_managed", lambda: managed)

    _state, catalogue, behind = cc.ensure_unlisted(vault, freshness_stamp="fresh")
    assert catalogue is not None and behind is managed  # the service answers first and says that it is behind
    working_set_runtime.join_builds(vault)
    _state, catalogue, behind = cc.ensure_unlisted(vault, freshness_stamp="fresh")

    assert catalogue is not None and not behind
    assert held(catalogue) == ours != "live"


def test_a_warm_managed_ensure_folds_the_pages_the_freshness_registry_saw(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed(vault)
    _graph(vault)
    pages = sorted((vault / KB).rglob("*.md"))
    freshness.seed(vault, "kb", [(str(page), freshness.stat_signature(page)) for page in pages])
    monkeypatch.setattr(cc, "_managed", lambda: True)
    cc.ensure(vault)
    working_set_runtime.join_builds(vault)

    target = _page(vault, "mooring-lines", "topics: [harbour]\nsummary: Rewritten while the service ran.\n")
    freshness.on_files_changed(vault, [vault / target])
    state, catalogue, stale = cc.ensure(vault)

    assert state == cc.READY and catalogue is not None and not stale
    held = next(entry for entry in catalogue.entries() if entry.path == target)
    assert held.description == "Rewritten while the service ran."


def test_a_busy_subject_is_read_newest_first_and_only_as_far_as_the_reader_takes_it(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A reader that kept the newest pages of a subject still loaded every page of it first, and no budget could stop it."""
    _seed(vault)
    total = cc.SHARING_CHUNK + 20
    # The newest page names the topic twice, and the next one files by project only: each is still one entry.
    plain = "topics: [harbour]\n"
    declared = {total - 1: "topics: [harbour, Harbour]\n", total - 2: "project: harbour-ops\n"}
    for index in range(total):
        updated = date(2024, 1, 1) + timedelta(days=index)
        _page(vault, f"quay-{index:03d}", f"{declared.get(index, plain)}updated: {updated}\n")
    catalogue = _built(vault)
    loaded: list[int] = []
    load = cc._load

    def counting_load(conn: sqlite3.Connection, **kwargs):
        loaded.append(len(kwargs["ids"]))
        return load(conn, **kwargs)

    monkeypatch.setattr(cc, "_load", counting_load)
    accepts = lambda raw: raw.casefold() == "harbour"  # noqa: E731 - the topic as a reader resolves it

    newest = [
        entry.path.rpartition("/")[2] for entry in itertools.islice(catalogue.entries_sharing(accepts, projects=["harbour-ops"]), 5)
    ]

    assert newest == [f"quay-{index:03d}.md" for index in range(total - 1, total - 6, -1)]
    assert sum(loaded) <= cc.SHARING_CHUNK, "the entries after the ones taken were loaded"

    everything = list(catalogue.entries_sharing(accepts, projects=["harbour-ops"]))
    activity = [entry.activity for entry in everything]
    assert activity == sorted(activity, reverse=True)
    assert len({entry.entry_id for entry in everything}) == len(everything)
    assert {entry.path.rpartition("/")[2] for entry in everything} >= {f"quay-{index:03d}.md" for index in range(total)}


def test_a_read_of_a_busy_subject_stops_when_its_budget_ends_instead_of_naming_the_rest(vault: Path) -> None:
    """A subject larger than the budget kept loading entries after the save's window had passed."""
    _seed(vault)
    for index in range(cc.SHARING_CHUNK + 20):
        _page(vault, f"quay-{index:03d}", "topics: [harbour]\n")
    catalogue = _built(vault)
    accepts = lambda raw: raw == "harbour"  # noqa: E731 - the topic as a reader resolves it

    with request_budget.bound_to(30) as budget, request_budget.checking(request_budget.ReadCheckpoint(budget)):
        entries = catalogue.entries_sharing(accepts)
        assert len([next(entries) for _ in range(cc.SHARING_CHUNK)]) == cc.SHARING_CHUNK
        budget.deadline = time.monotonic() - 1
        with pytest.raises(request_budget.ReadBudgetExhausted):
            list(entries)

    # A budget that ended before the read began ends it before the catalogue's topic list is walked.
    with request_budget.bound_to(30) as budget, request_budget.checking(request_budget.ReadCheckpoint(budget)):
        budget.deadline = time.monotonic() - 1
        with pytest.raises(request_budget.ReadBudgetExhausted):
            catalogue.entries_sharing(accepts)

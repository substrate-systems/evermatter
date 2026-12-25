"""A hub's edges take the request's page cut, and keep the rows that the governed views would keep.

`Released.edge` probes the governed views for the three members of each edge, and each probe decides its page again.
`Released.edges_by_page` applies the same rule to the rows that a statement read, with the released pages that the
request has read once. Both must keep the same edges in the same order, whatever state the store holds a member in.
"""

# Imported fixtures are requested by each test's arguments.
# ruff: noqa: F811
from __future__ import annotations

import pytest
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_graph_readers import run_owed_work
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_read_write import stored, writer  # noqa: F401
from test_vault_store_readers import EXTERNAL, restrict_external
from test_vault_store_scope_sets import commit

from evermatter import epistemic_graph, find
from evermatter.governance import policy
from evermatter.governance.principal import owner_principal, request_scope
from evermatter.graph_released import Released
from evermatter.vault_store import read

NOTES = "Knowledge Base/Notes/Insights"
HUB = f"{NOTES}/Harbour Hub.md"
OWNER = owner_principal(surface="library")
#: Pages that each support the hub, named for the state that a test puts them in.
CITING = {name: f"{NOTES}/Citing {name}.md" for name in (
    "released", "withheld", "moved on", "queued", "failed", "not stored", "authored elsewhere",
)}


def citing(title, front=""):
    return (
        f"---\ntitle: {title}\ntype: insight\n{front}---\n# {title}\n\nA note.\n\n## Relations\n\n"
        f"- supports [[{HUB[:-3]}]]\n"
    ).encode()


def arrange(root, bound):
    restrict_external(root, 'tags: ["secret"]')
    commit(bound, {HUB: (
        b"---\ntitle: Harbour Hub\ntype: insight\n---\n# Harbour Hub\n\nA hub.\n\n## Relations\n\n"
        b"- supports [[A page that nobody wrote]]\n"
    )})
    commit(bound, {
        path: citing(f"Citing {name}", "tags: [secret]\n" if name == "withheld" else "") for name, path in CITING.items()
    })
    run_owed_work(root, bound)


def unsettle(bound):
    """Put the citing pages in the states that a store passes through, or that a lost write leaves behind."""
    with bound.handle.transaction() as tx:
        def change(statement, *arguments):
            assert tx.execute(statement, arguments).rowcount > 0, statement

        change("UPDATE graph_nodes SET source_hash = 'earlier' WHERE path = ?", CITING["moved on"])
        for name, code in (("queued", None), ("failed", "refused")):
            change("INSERT INTO store_derivation_queue(path, revision, operation, queued_at, failed_code) "
                   "VALUES (?, 1, 'derive', 0, ?)", CITING[name], code)
        for table, column in (("graph_nodes", "path"), ("graph_edges", "source_path")):
            change(f"UPDATE {table} SET {column} = ? WHERE {column} = ?",
                   CITING["not stored"].replace("not stored", "gone"), CITING["not stored"])
        change("UPDATE graph_edges SET source_path = ? WHERE source_path = ?",
               CITING["withheld"], CITING["authored elsewhere"])


def hub_edges(root, who, monkeypatch):
    """The hub's candidate edges for `who`: by the page cut, by the governed views, and whether the cut was taken."""
    seen, real, by_page = [], epistemic_graph._anchor_candidates, Released.edges_by_page

    def both(conn, anchor_rel, released=None):
        taken = []

        def recording(self, *arguments):
            taken.append(by_page(self, *arguments))
            return taken[-1]

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(Released, "edges_by_page", recording)
            cut = real(conn, anchor_rel, released)
            patch.setattr(Released, "edges_by_page", lambda self, *arguments: None)
            views = real(conn, anchor_rel, released)
        seen.append((cut, views, bool(taken) and taken[0] is not None))
        return cut

    with pytest.MonkeyPatch.context() as patch, request_scope(who), read.request_snapshot(root):
        patch.setattr(epistemic_graph, "_anchor_candidates", both)
        find.find(root, query="", relation_of=HUB, limit=15)
    assert seen, "the read never asked for the hub's edges"
    return seen[-1]


def citing_names(edges):
    names = {path: name for name, path in CITING.items()} | {CITING["not stored"].replace("not stored", "gone"): "not stored"}
    return {names[source] for source, _target, _place, _edge in edges if source in names}


def test_a_hubs_edges_by_page_are_the_ones_that_the_governed_views_release(stored, writer, monkeypatch):
    """Defect: an edge that a withheld author or end authored, or an edge of a node whose page has moved on."""
    arrange(stored, writer)
    cut, views, taken = hub_edges(stored, EXTERNAL, monkeypatch)
    assert taken and cut == views
    assert citing_names(cut) == set(CITING) - {"withheld"}
    assert len(cut) == len(CITING), "the edge to a page that nobody wrote stays"

    unsettle(writer)
    cut, views, taken = hub_edges(stored, EXTERNAL, monkeypatch)
    assert taken and cut == views
    assert citing_names(cut) == {"released", "failed", "not stored"}

    cut, views, taken = hub_edges(stored, OWNER, monkeypatch)
    assert not taken and cut == views
    assert citing_names(cut) == set(CITING), "the owner's read takes no cut"


def test_a_hub_read_keeps_the_governed_views_where_the_request_takes_no_page_cut(stored, writer, monkeypatch):
    """A blocked policy withholds every page at once, so no page cut exists and the views decide each edge."""
    arrange(stored, writer)
    (policy.governance_root(stored) / ".policy-mutation.pending.json").write_text("{}")
    assert policy.load(stored).blocked
    with request_scope(EXTERNAL), read.request_snapshot(stored), read.snapshot(stored) as snapshot:
        conn = snapshot.governed()
        released = Released.of(conn)
        assert released.edges_by_page(conn, "e", "s", "d") is None
        assert epistemic_graph._anchor_candidates(conn, HUB, released) == []


@pytest.mark.parametrize("tag", ["", "tags: [secret]\n"])
def test_a_hubs_edges_follow_a_saved_page_and_the_next_policy(stored, writer, monkeypatch, tag):
    """The cut belongs to one request, so the next request's edges follow a save and a policy change."""
    arrange(stored, writer)
    commit(writer, {CITING["released"]: citing("Citing released", tag)})
    for work_owed in (True, False):
        cut, views, _taken = hub_edges(stored, EXTERNAL, monkeypatch)
        assert cut == views, work_owed
        assert not tag or "released" not in citing_names(cut)
        run_owed_work(stored, writer)
    assert ("released" in citing_names(cut)) is not bool(tag)

    scope = policy.governance_root(stored) / "scopes" / "secret.yaml"
    scope.write_text(scope.read_text().replace('tags: ["secret"]', 'paths: ["Notes/Insights/Citing failed.md"]'))
    cut, views, _taken = hub_edges(stored, EXTERNAL, monkeypatch)
    assert cut == views
    assert citing_names(cut) == set(CITING) - {"failed"}


def test_a_hubs_edges_leave_out_a_page_that_the_access_file_excludes(stored, writer, monkeypatch):
    """An excluded page is absent for a restricted caller, as an author, as either end of an edge and as the hub.

    No row of the store holds the exclusion, and the page cut of the request before it is kept, so the file must
    count with the next request in both directions. The owner's anchors take no cut and keep the edges.
    """
    arrange(stored, writer)
    shut = CITING["released"]
    commit(writer, {HUB: (
        "---\ntitle: Harbour Hub\ntype: insight\n---\n# Harbour Hub\n\nA hub.\n\n## Relations\n\n"
        f"- supports [[{shut[:-3]}]]\n"
    ).encode()})
    run_owed_work(stored, writer)
    access_file = stored / "Knowledge Base" / "_access.yaml"

    def exclude(path):
        access_file.write_text(f"excluded:\n  - {path.removeprefix('Knowledge Base/')}\n", encoding="utf-8")

    before, _views, _taken = hub_edges(stored, EXTERNAL, monkeypatch)
    owners, _views, _taken = hub_edges(stored, OWNER, monkeypatch)
    assert {(HUB, shut), (shut, HUB)} <= {(source, target) for source, target, _place, _edge in before}

    exclude(shut)
    cut, views, taken = hub_edges(stored, EXTERNAL, monkeypatch)
    assert taken and cut == views
    assert cut and cut == [edge for edge in before if shut not in edge[:2]]
    assert hub_edges(stored, OWNER, monkeypatch)[0] == owners

    exclude(HUB)
    with request_scope(EXTERNAL), read.request_snapshot(stored), read.snapshot(stored) as snapshot:
        conn = snapshot.governed()
        assert epistemic_graph._anchor_candidates(conn, HUB, Released.of(conn)) == []

    access_file.unlink()
    assert hub_edges(stored, EXTERNAL, monkeypatch)[0] == before

"""Search and recall keep answering while a registry pass records a newer parser.

OpenSpec serve-recall-during-parser-pass. A store whose parser record differs from this build's
re-derives its pages in a background pass. These cases run on a real store halfway through that
pass: the pass has re-derived the pages up to a cursor, and a page after it still holds the rows of
the earlier parser, one of which differs from what the current parser would derive. Reads go through
the real commands. The pass is driven one batch at a time, as the store thread's tick drives it.
"""

from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace

import httpx
import pytest
from fastmcp import FastMCP
from test_context_catalogue import _built
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_service_ingress import _body, _call, _scope
from test_vault_store_graph_readers import build_indexes, migrate_apply, write_pages
from test_vault_store_graph_readers import configured_boundary as configured_boundary  # noqa: F401
from test_vault_store_graph_readers import private_instances as private_instances  # noqa: F401
from test_vault_store_migration import ALPHA, BETA, vault  # noqa: F401
from test_vault_store_read_write import stored, writer  # noqa: F401
from test_vault_store_readers import EXTERNAL, restrict_external
from test_vault_store_rederive import project, rows, settle_to_the_end, store_writer

from evermatter import (
    commands,
    lexstore,
    recall_summary,
    semantic_index,
    semantic_language_registry,
    semantic_writes,
    server_assets,
    unit_edges,
    unit_moves,
    viewer_map,
)
from evermatter.cli_ops import OpError
from evermatter.governance import policy, principal
from evermatter.governance.principal import request_scope
from evermatter.governance.store import LineageUnsettled
from evermatter.local_ingress import LocalIngressMiddleware
from evermatter.service_ingress import ServiceIngress
from evermatter.vault_store import mode, read, rederive, write
from evermatter.vocabulary import registry as vocabulary_registry
from evermatter.vocabulary import usage

#: Sorts after the pass's cursor, so the pass has not reached it.
LATE = "Knowledge Base/Notes/Zulu.md"
#: Also after the cursor, and withheld from the external audience by the policy below.
SECRET = "Knowledge Base/Notes/Secret/Quiet.md"
ALPHA_BODY = (
    b"# Alpha\n\n## Claim\n- id: first\n\nThe beacon is lit.\n"
    b"\n## Open question\n- id: owner\n\nWho keeps watch?\n"
)
BETA_BODY = (
    b"# Beta\n\nSee [[Alpha#first]].\n"
    b"\n## Finding\n- relations: answers: [[Alpha#owner]]\n\nThe keeper watches.\n"
)
#: The only page that uses the `constraint` category, so a count that skips it reads zero.
LATE_BODY = (
    b"---\ntitle: Harbour Signal\ntags: [hub]\n---\n# Harbour Signal\n\n"
    b"## Claim\n- id: signal\n\nThe harbour signal is steady.\n\n## Rules\n\n- [constraint] Keep the lamp lit. ^lamp\n"
)
SECRET_BODY = b"# Quiet\n\n## Claim\n\nThe harbour signal code is hidden.\n"
#: What the earlier parser stored for the late page's unit: a key, a kind and a text that the current parse never yields.
DROPPED_UNIT = ALPHA_BODY.replace(b"- id: first\n", b"").decode()
STALE_UNIT = "obsolete-unit"
STALE_TEXT = "obsolete lantern wording"
STALE_KIND = "decision"


def envelope(found):
    """`op_find` answers a bare list of hits when it has nothing to add."""
    return found if isinstance(found, dict) else {"hits": found}


def search(root, query="harbour signal"):
    return envelope(commands.op_find(root, query=query, limit=15, graph=False, rerank=False))


def ask(root, query="harbour signal", *, filters=None, result_level="auto"):
    return commands.op_ask_memory(
        root, query=query, mode="keyword", scope="kb-only", result_level=result_level,
        filters=filters, limit=15, graph=False, detail="full",
    )


@pytest.fixture
def pass_halfway(stored, monkeypatch):  # noqa: F811
    """A store in store mode whose registry pass has re-derived the pages up to ``ALPHA`` for a newer parser."""
    restrict_external(stored, 'paths: ["Knowledge Base/Notes/Secret/**"]')
    previous = semantic_index.PARSER_VERSION
    with store_writer(stored) as bound:
        write.commit(bound, write.StoreChange(write.Origin.GOVERNED, "notes", puts=(
            write.PagePut(ALPHA, ALPHA_BODY), write.PagePut(BETA, BETA_BODY),
            write.PagePut(LATE, LATE_BODY), write.PagePut(SECRET, SECRET_BODY),
        )))
        project(bound, stored)
        snapshot = vocabulary_registry.load(semantic_language_registry.CATEGORY_SPEC, stored)
        with principal.library_scope(), pytest.raises(OpError) as refused:
            semantic_writes.preflight_existing(stored, path=ALPHA, after_source=DROPPED_UNIT, operation="edit")
        before = SimpleNamespace(
            found={hit["path"] for hit in search(stored)["hits"]}, edit_refusal=refused.value.code,
            constraints=usage.categories(stored, snapshot).count("constraint"),
            late_unit=commands.read_memory_stored(stored, path=LATE, units=True)["units"][0]["unit_ref"],
        )
        with bound.handle.transaction() as tx:
            through_alpha = tx.execute("SELECT COUNT(*) FROM store_pages WHERE path <= ?", (ALPHA,)).fetchone()[0]
            tx.execute(
                "UPDATE semantic_units SET unit_ref = ?, content = ?, kind = ? WHERE parent_path = ? AND kind = 'claim'",
                (STALE_UNIT, STALE_TEXT, STALE_KIND, LATE),
            )
        monkeypatch.setattr(rederive, "BATCH_PAGES", through_alpha)
        monkeypatch.setattr(semantic_index, "PARSER_VERSION", previous + 1)
        assert rederive.settle(stored, bound) == rederive.ADVANCED
        assert mode.status(stored)["parser_pass"]["state"] == "running"
        yield SimpleNamespace(root=stored, bound=bound, previous=previous, before=before)


def finish_the_pass(scene, monkeypatch):
    monkeypatch.setattr(rederive, "BATCH_PAGES", 32)
    settle_to_the_end(scene.root, scene.bound, limit=200)
    assert mode.status(scene.root)["parser_pass"] == {"state": "current", "pages_done": None, "pages_total": None}


async def readiness_probes():
    """The Unix socket gives the worker no peer IP, so only the manager can prove origin."""
    app = FastMCP("readiness")
    server_assets.register_health_routes(app)
    key = "fixture-manager"
    ingress = ServiceIngress(ingress_key=key)
    worker = LocalIngressMiddleware(app.http_app(transport="streamable-http"), proof_key=key)
    # Uvicorn presents this shape for both requests when the manager forwards over its Unix socket.
    transport = httpx.ASGITransport(app=worker, client=None)
    async with httpx.AsyncClient(transport=transport, base_url="http://worker") as client:
        ingress.resume(client)
        probes = []
        for peer in ("192.0.2.1", "127.0.0.1"):
            scope = _scope("GET", target="/health/ready", headers=[(b"host", b"127.0.0.1")])
            scope["client"] = (peer, 12345)
            response = await _call(ingress, scope=scope)
            probes.append(json.loads(_body(response)))
        return probes


def test_the_owner_searches_and_recalls_through_a_pass_and_the_notice_ends_with_it(
    pass_halfway, monkeypatch, capsys,
):
    """A page the pass has not reached must answer as a page hit, never through the unit rows of the earlier
    parser, and the answer must say that it may be incomplete, until the pass records the parser."""
    scene = pass_halfway
    root = scene.root
    _built(root).close()
    started = time.perf_counter()
    during = search(root)
    serving_seconds = time.perf_counter() - started

    assert {hit["path"] for hit in during["hits"]} == scene.before.found == {LATE, SECRET}, "the stale page still answers, as a page hit"
    assert during["degraded"] == [read.PARSER_PASS_LANE]
    assert "re-reading stored pages" in during["notice"]
    lag = during["lag"]
    assert 0 < lag["pages_done"] < lag["pages_total"]
    assert (lag["required_parser"], lag["recorded_parser"]) == (scene.previous + 1, scene.previous)

    # The earlier parser's unit: found by the words it was indexed under, and by the kind it carried.
    by_words = ask(root, result_level="unit")
    assert STALE_UNIT not in str(by_words["hits"]) and STALE_TEXT not in str(by_words["hits"])
    by_kind = ask(root, query="", result_level="unit", filters={"unit.kind": {"$eq": STALE_KIND}})
    assert by_kind["hits"] == [] and "no matches so far" in by_kind["user_summary"]
    assert "may be incomplete" in by_kind["user_summary"]
    assert "re-reading stored pages" in by_kind["notice"]
    pages = ask(root, query="", result_level="page", filters={"unit.kind": {"$eq": STALE_KIND}})
    assert pages["hits"] == [] and "notice" in pages
    by_dimension = ask(root, query="", result_level="unit", filters={"unit.dimension": {"$eq": "attribution"}})
    assert "notice" in by_dimension and STALE_UNIT not in str(by_dimension["hits"])
    # A page the pass did reach serves its units under the current parse.
    reached = ask(root, query="", result_level="unit", filters={"unit.kind": {"$eq": "claim"}})
    assert {hit["parent_path"] for hit in reached["hits"]} == {ALPHA}
    # The answer on Beta has not been re-read. Missing edges prove neither an open question nor a negative filter.
    questions = ask(root, query="", result_level="unit", filters={"unit.dimension": {"$eq": "uncertainty"}})
    [group] = questions["dimension_groups"]
    assert questions["hits"] and group["edges"] == "unknown" and "open" not in group
    for constraint in (
        {"unit.dimension": {"$ne": "provenance"}},
        {"$not": {"unit.dimension": {"$eq": "provenance"}}},
    ):
        excluded = ask(root, query="", result_level="unit", filters=constraint)
        assert excluded["hits"] == [] and "notice" in excluded

    with read.request_snapshot(root), read.serving_answers():
        assert lexstore.get_store(root).heading_unit_counts(["claim"]) is None, "a count over unreached pages is unknown"
    assert unit_edges.relationship_page(root, LATE, "missing").total is None
    graph = viewer_map.op_viewer_map(root)
    assert graph["state"] == "partial" and graph["counts"]["eligible_edges"] is None
    assert read.PARSER_PASS_LANE in graph["degraded"]
    anchored = commands.op_graph_context(root, path=LATE, kinds=["claim"])
    assert anchored["available"] and not anchored["seeds"]
    assert read.PARSER_PASS_LANE in anchored["degraded"]

    recalled = commands.op_activate_context(root, turn="What does Harbour Signal say?")
    assert recalled["abstained"] is False
    assert any(item.get("ref") == LATE for item in recalled["turn_slice"]["items"]), recalled["turn_slice"]
    assert read.PARSER_PASS_LANE in recalled["degraded"]
    assert "may be incomplete" in recalled["user_summary"]
    assert "re-reading stored pages" in recalled["notice"]
    assert recall_summary._LIMIT_STALE not in recalled.get("limits", [])
    assert recalled["lag"]["pages_done"] == lag["pages_done"]
    assert recalled["generation"]["store_registry"] == "unknown", "recall names the pass in its own diagnostics"

    page = commands.read_memory_stored(root, path=LATE, units=True)
    assert page["user_summary"].startswith("These results may be incomplete.")
    assert page["units"]["status"] == "unavailable" and "re-reading stored pages" in page["units"]["reason"]
    assert read.PARSER_PASS_LANE in page["degraded"]
    missing = commands.read_memory_stored(root, path=ALPHA, unit_ref="Alpha#absent")
    assert missing["status"] == "unavailable" and read.PARSER_PASS_LANE in missing["degraded"]
    unreached = commands.read_memory_stored(root, path=LATE, unit_ref=scene.before.late_unit)
    assert unreached["status"] == "unavailable" and "unit" not in unreached
    current_unit = commands.read_memory_stored(root, path=ALPHA, units=True)["units"][0]["unit_ref"]
    found = commands.read_memory_stored(root, path=ALPHA, unit_ref=current_unit)
    assert found["status"] == "found" and "re-reading stored pages" in found["user_summary"]

    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(root))
    remote, snapshot = asyncio.run(readiness_probes())
    assert remote["retrieval"]["parser_pass"] == {"state": "running"}
    assert snapshot["retrieval"]["parser_pass"] == {
        "state": "running", "pages_done": lag["pages_done"], "pages_total": lag["pages_total"],
        "required_parser": scene.previous + 1, "recorded_parser": scene.previous,
    }
    assert mode.status(root)["parser_pass"] == {
        "state": "running", "pages_done": lag["pages_done"], "pages_total": lag["pages_total"],
    }

    finish_the_pass(scene, monkeypatch)
    started = time.perf_counter()
    after = search(root)
    settled_seconds = time.perf_counter() - started
    with capsys.disabled():
        print(f"\nparser pass serving: search answered in {serving_seconds:.3f}s during the pass, {settled_seconds:.3f}s after")

    assert not {"degraded", "notice", "lag"} & set(after)
    assert commands.op_graph_context(root, path=LATE, kinds=["claim"])["seeds"]
    assert "notice" not in commands.op_activate_context(root, turn="the harbour signal")
    assert commands.read_memory_stored(root, path=ALPHA, unit_ref="Alpha#absent")["status"] == "missing"
    assert isinstance(commands.read_memory_stored(root, path=LATE, units=True)["units"], list)
    assert {hit["path"] for hit in after["hits"]} == {LATE, SECRET}
    settled_units = ask(root, query="", result_level="unit", filters={"unit.kind": {"$eq": "claim"}})["hits"]
    assert {hit["parent_path"] for hit in settled_units} >= {ALPHA, LATE}
    assert rows(root, "SELECT unit_ref FROM semantic_units WHERE parent_path = ? AND unit_ref = ?", LATE, STALE_UNIT) == []
    _, settled = asyncio.run(readiness_probes())
    assert settled["retrieval"]["parser_pass"]["state"] == "current"
    for figure in ("status", "reasons"):
        assert settled[figure] == snapshot[figure], "a running pass changes no readiness verdict"
    for figure in ("state", "admitted"):
        assert settled["retrieval"][figure] == snapshot["retrieval"][figure]


def test_a_restricted_caller_is_served_through_a_pass_without_the_pages_its_policy_withholds(pass_halfway):
    """Serving through the pass must not widen what a restricted caller sees: the policy still withholds its pages,
    and the notice reaches the caller without the vault's page counts or parser versions."""
    root = pass_halfway.root
    with request_scope(EXTERNAL):
        found = search(root)
        asked = ask(root)
        recalled = commands.op_activate_context(root, turn="the harbour signal")
        page = commands.read_memory_stored(root, path=LATE)
        graph = viewer_map.op_viewer_map(root)

    assert {hit["path"] for hit in found["hits"]} == {LATE}
    assert SECRET not in str(asked["hits"]) and SECRET not in str(recalled)
    assert found["degraded"] == [read.PARSER_PASS_LANE]
    assert "may be incomplete" in asked["user_summary"]
    for answer in (found, asked, recalled, page, graph):
        assert "re-reading stored pages" in answer["notice"]
        assert "lag" not in answer, "a restricted caller is shown no figure of the vault's writes or pages"


def test_an_upgrade_that_also_builds_owner_objects_keeps_answering_above_the_floor(pass_halfway, monkeypatch):
    """A release can raise the owner schema together with the parser, as one did on 2026-12-18. Answers must keep
    serving while the pass builds owner objects whose readers withhold what is not filled yet, and refuse when the
    stored owner objects are older than the floor, or when the build's owner objects were never checked. A caller
    under a class policy is refused while the store has no lineage to prove what it may see."""
    scene = pass_halfway
    with scene.bound.handle.transaction() as tx:
        tx.execute(
            "UPDATE store_meta SET value = ? WHERE key = ?",
            (str(rederive.SERVING_OWNER_FLOOR), rederive.OWNER_SCHEMA),
        )

    assert search(scene.root)["degraded"] == [read.PARSER_PASS_LANE]
    assert mode.status(scene.root)["parser_pass"]["state"] == "running"

    # A store at the floor has no lineage yet, so a caller under a class policy must be refused, never served.
    governance = policy.governance_root(scene.root)
    (governance / "scopes" / "health.yaml").write_text(
        'governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FC1\nname: Health\nsensitivity: ["health"]\n'
    )
    (governance / "rules" / "health-external.yaml").write_text(
        "governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FC2\n"
        'scope_ids: ["01ARZ3NDEKTSV4RRFFQ69G5FC1"]\naudience: external\nceiling: 0\n'
    )
    with scene.bound.handle.transaction() as tx:
        for kind, name in tx.execute("SELECT type, name FROM sqlite_master WHERE type IN ('trigger', 'table') "
                                     "AND name LIKE 'sensitivity_%' ORDER BY type = 'table'").fetchall():
            tx.execute(f"DROP {kind.upper()} {name}")
    with request_scope(EXTERNAL), pytest.raises(LineageUnsettled):
        search(scene.root)
    assert search(scene.root)["degraded"] == [read.PARSER_PASS_LANE]

    for name, value in (
        ("SERVING_OWNER_FLOOR", rederive.SERVING_OWNER_FLOOR + 1),
        ("SERVING_CHECKED_THROUGH", rederive.OWNER_SCHEMA_VERSION - 1),
    ):
        with monkeypatch.context() as patched:
            patched.setattr(rederive, name, value)
            with pytest.raises(OpError) as refused:
                search(scene.root)
            assert refused.value.code == "RETRIEVAL_INDEX_WARMING", name
            assert mode.status(scene.root)["parser_pass"]["state"] == "unknown", name


def test_a_published_collection_manifest_keeps_its_filtered_graph_during_a_pass(stored, monkeypatch):  # noqa: F811
    """Records manifests have graph rows but are not owned by store_pages."""
    manifest = "Knowledge Base/Records/Work/_collection.md"
    assert rows(stored, "SELECT path FROM store_pages WHERE path = ?", manifest) == []
    assert commands.op_graph_context(stored, path=manifest, kinds=["claim"])["available"]

    monkeypatch.setattr(semantic_index, "PARSER_VERSION", semantic_index.PARSER_VERSION + 1)
    answer = commands.op_graph_context(stored, path=manifest, kinds=["claim"])

    assert answer["available"]
    assert read.PARSER_PASS_LANE in answer["degraded"]


def test_a_stale_parent_hint_cannot_choose_the_vocabulary_of_a_current_unit(vault, private_instances, monkeypatch):  # noqa: F811
    """A public page still claims the reference. Only the private page has the current unit."""
    from test_connector_boundary import SCOPE

    from evermatter import memory_refs
    from evermatter.vault_store import derive
    from evermatter.vocabulary import instances, registry_spec

    identity = memory_refs.new_id()
    hint = "Knowledge Base/Notes/Before.md"
    current = "Knowledge Base/Notes/Insights/Procedure.md"
    write_pages(vault, {
        hint: "# Before\n\nFormer location.\n",
        current: (
            f"---\ntype: insight\nproject: private-project\nexomem_id: {identity}\n---\n"
            "# Procedure\n\n## Container\n\n### Protocol\n- id: local-protocol\n\nCheck the lamp.\n"
        ),
    })
    with request_scope(private_instances("full")):
        overlay = instances.select(vault, registry_spec("categories"), SCOPE).overlay(vault)
        overlay.parent.mkdir(parents=True, exist_ok=True)
        overlay.write_text("schema_version: 1\ncategories: {}\nkinds:\n  protocol:\n    description: Local procedure\n")
        build_indexes(vault)
        assert migrate_apply(vault) == 0
        monkeypatch.setattr(semantic_index, "PARSER_VERSION", semantic_index.PARSER_VERSION + 1)
        with store_writer(vault) as bound, bound.handle.transaction() as tx:
            derive.rederive_pages(tx, vault, [current])
            tx.execute(
                "INSERT OR REPLACE INTO graph_parent_refs(path, parent_ref) "
                "SELECT ?, parent_ref FROM graph_parent_refs WHERE path = ?", (hint, current),
            )
        answer = commands.op_graph_context(
            vault, unit_ref=f"{memory_refs.memory_ref(identity)}#local-protocol", kinds=["protocol"], depth=0,
        )
        assert read.PARSER_PASS_LANE in answer["degraded"]
        assert [node["path"] for node in answer["seeds"]] == [current], answer


def test_a_decision_is_refused_while_a_pass_runs_though_answers_are_served(pass_halfway):
    """An edit that drops a unit that another page links to, and the removal of a category on a zero count, must
    never read the rows of the earlier parser: they would clear an edit that breaks a link, or remove a category
    that stored pages still use."""
    scene = pass_halfway
    root = scene.root
    assert scene.before.edit_refusal == "REFERENCED_UNIT_CHANGED" and scene.before.constraints == 1
    snapshot = vocabulary_registry.load(semantic_language_registry.CATEGORY_SPEC, root)

    # Inside a request that answers, as a copied context of one would run it.
    with principal.library_scope(), read.serving_answers():
        with pytest.raises(OpError) as move:
            unit_moves.move(
                root, path=BETA, unit_ref="Alpha#owner", expected_hash=None, expected_revision=None,
                expected_fingerprint=None, reason="Keep the watch details together",
            )
        with pytest.raises(OpError) as refused:
            semantic_writes.preflight_existing(root, path=ALPHA, after_source=DROPPED_UNIT, operation="edit")
        counted = usage.categories(root, snapshot)

    assert move.value.code == refused.value.code == read.DERIVED_BEHIND
    assert counted.count("constraint") is None, "a count over pages the pass has not reached is not zero"

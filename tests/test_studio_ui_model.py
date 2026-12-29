"""Deterministic browser-model fixtures without making Node a runtime dependency."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from evermatter import evolution
from evermatter import find as find_module

ROOT = Path(__file__).parents[1]
MODEL = ROOT / "src/evermatter/studio/model.v4.js"
STATE = ROOT / "src/evermatter/studio/state.v2.js"
APP = ROOT / "src/evermatter/studio/app.v9.js"

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="Node is not installed")


def _node(source: str) -> dict:
    result = subprocess.run(
        ["node", "--input-type=module", "--eval", source],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
        # Node emits UTF-8. Without this the pipe is decoded with the host's
        # active code page, and a separator like U+00B7 arrives as mojibake.
        encoding="utf-8",
    )
    return json.loads(result.stdout)


def test_worklist_model_preserves_server_order_filters_and_honest_counts() -> None:
    source = f"""
      import {{visibleItems, categoriesFor, reportStatus}} from {MODEL.as_uri()!r};
      const report = {{
        items: [
          {{ref: 'exomem://review/c', categories: ['contradiction']}},
          {{ref: 'exomem://review/s', categories: ['stale_review', 'relation_debt']}},
          {{ref: 'exomem://review/u', categories: ['unprocessed_source']}},
        ],
        total: 8,
        truncated: 3,
        upstream_truncated: 2,
      }};
      console.log(JSON.stringify({{
        all: visibleItems(report).map((item) => item.ref),
        filtered: visibleItems(report, 'relation_debt').map((item) => item.ref),
        categories: categoriesFor(report),
        status: reportStatus(report, visibleItems(report).length),
        partialStatus: reportStatus({{total: null, truncated: null}}, 1),
      }}));
    """

    result = _node(source)

    assert result["all"] == [
        "exomem://review/c",
        "exomem://review/s",
        "exomem://review/u",
    ]
    assert result["filtered"] == ["exomem://review/s"]
    assert result["categories"] == [
        "contradiction",
        "relation_debt",
        "stale_review",
        "unprocessed_source",
    ]
    assert result["status"] == (
        "3 shown · 8 in this server view · 3 omitted by the requested limit · "
        "2 capped upstream"
    )
    assert result["partialStatus"] == "1 shown · total unknown"


def test_held_pack_diff_preserves_both_versions_and_the_response_bound() -> None:
    item = {"reasons": [{"meta": {"diff": {
        "base_to_yours": {"lines": ["+Keep the local note."], "cut": 2},
        "base_to_pack": {"lines": [], "cut": 0, "unreadable": "The kept source could not be read"},
    }}}]}
    source = f"""
      import {{heldPackDiff}} from {MODEL.as_uri()!r};
      console.log(JSON.stringify(heldPackDiff({json.dumps(item)})));
    """
    assert _node(source) == (
        "Base to your version\n+Keep the local note.\n2 more lines omitted.\n\n"
        "Base to pack version\nThe kept source could not be read"
    )


def test_worklist_filters_hidden_only_for_relation_queue_mode() -> None:
    # Bug: switching to the relation-queue tab left the Inbox/Activation
    # state+category filters live; changing one re-rendered the STALE
    # attention/activation report into the sidebar while the relation panel
    # stayed visible. The fix routes both "should this UI be interactive" and
    # "should the change handlers act" through this one predicate.
    source = f"""
      import {{worklistFiltersVisible}} from {MODEL.as_uri()!r};
      console.log(JSON.stringify({{
        attention: worklistFiltersVisible('attention'),
        activation: worklistFiltersVisible('activation'),
        relationQueue: worklistFiltersVisible('relation-queue'),
      }}));
    """

    result = _node(source)

    assert result == {"attention": True, "activation": True, "relationQueue": False}


def test_section_states_distinguish_empty_unavailable_and_truncated() -> None:
    source = f"""
      import {{sectionState}} from {MODEL.as_uri()!r};
      console.log(JSON.stringify({{
        empty: sectionState({{available: false, items: []}}),
        unavailable: sectionState({{available: false, reason: 'graph offline', nodes: []}}),
        truncated: sectionState({{available: true, items: [1], omitted: 2}}),
        available: sectionState({{available: true, items: [1]}}),
      }}));
    """

    assert _node(source) == {
        "empty": "empty",
        "unavailable": "unavailable",
        "truncated": "truncated",
        "available": "available",
    }


def test_relation_queue_model_distinguishes_every_server_state() -> None:
    source = f"""
      import {{relationQueueModel, relationQueueStatus}} from {MODEL.as_uri()!r};
      const response = (status, groups = []) => ({{
        status,
        groups,
        shown: groups.flatMap((group) => group.items).length,
        pages_shown: groups.length,
        retryable: status !== 'available',
        next_action: status !== 'available' ? 'retry-relation-queue' : null,
      }});
      const queues = {{
        available: response('available', [{{path: 'source.md', items: [{{ref: 'candidate'}}]}}]),
        empty: response('available'),
        warming: response('warming'),
        pending: response('pending'),
        unavailable: response('unavailable'),
      }};
      console.log(JSON.stringify(Object.fromEntries(
        Object.entries(queues).map(([name, queue]) => {{
          const model = relationQueueModel(queue);
          return [name, {{state: model.state, status: relationQueueStatus(model)}}];
        }}),
      )));
    """

    result = _node(source)

    assert {name: value["state"] for name, value in result.items()} == {
        "available": "available",
        "empty": "empty",
        "warming": "warming",
        "pending": "pending",
        "unavailable": "unavailable",
    }
    assert "retry" in result["warming"]["status"].lower()
    assert "retry" in result["pending"]["status"].lower()
    assert "retry" in result["unavailable"]["status"].lower()
    assert "loading" not in " ".join(value["status"].lower() for value in result.values())


def test_relation_queue_model_preserves_server_order_hints_and_bounded_truth() -> None:
    source = f"""
      import {{relationQueueModel, relationQueueStatus}} from {MODEL.as_uri()!r};
      const queue = {{
        status: 'available',
        shown: 3,
        pages_shown: 2,
        pages_truncated: 7,
        coverage: {{eligible_pages: 120, pages_with_candidates: 9}},
        groups: [
          {{
            path: 'z-source.md',
            source_path: 'z-source.md',
            source_content_hash: 'hash-z',
            items: [
              {{ref: 'z-second', source_path: 'z-source.md', source_content_hash: 'hash-z', fingerprint: 'fp-z2'}},
              {{ref: 'z-first', source_path: 'z-source.md', source_content_hash: 'hash-z', fingerprint: 'fp-z1'}},
            ],
          }},
          {{
            path: 'a-source.md',
            source_path: 'a-source.md',
            source_content_hash: 'hash-a',
            items: [
              {{ref: 'a-only', source_path: 'a-source.md', source_content_hash: 'hash-a', fingerprint: 'fp-a'}},
            ],
          }},
        ],
      }};
      const model = relationQueueModel(queue);
      console.log(JSON.stringify({{
        refs: model.groups.map((group) => group.items.map((item) => item.ref)),
        sourcePaths: model.groups.map((group) => group.source_path),
        hashes: model.groups.map((group) => group.source_content_hash),
        coverage: model.coverage,
        pagesTruncated: model.pagesTruncated,
        status: relationQueueStatus(model),
      }}));
    """

    result = _node(source)

    assert result == {
        "refs": [["z-second", "z-first"], ["a-only"]],
        "sourcePaths": ["z-source.md", "a-source.md"],
        "hashes": ["hash-z", "hash-a"],
        "coverage": {"eligible_pages": 120, "pages_with_candidates": 9},
        "pagesTruncated": 7,
        "status": (
            "3 candidates across 2 pages in this bounded server view. "
            "7 additional pages were omitted; this is not the complete vault backlog."
        ),
    }


def test_router_restores_mode_filter_panel_and_stable_review_reference() -> None:
    source = f"""
      global.window = {{
        location: {{pathname: '/studio/', search: '?mode=activation&state=all&category=relation_debt&ref=exomem%3A%2F%2Freview%2Fstable&panel=evolution'}},
        history: {{pushState: (_state, _title, target) => global.target = target}},
      }};
      const {{readRoute, writeRoute}} = await import({STATE.as_uri()!r});
      const route = readRoute();
      writeRoute(route);
      console.log(JSON.stringify({{route, target: global.target}}));
    """

    result = _node(source)

    # state.v2 gains view/run/astep; a legacy review URL must still round-trip
    # to the same query string (view=review default emits nothing).
    assert result["route"] == {
        "mode": "activation",
        "state": "all",
        "category": "relation_debt",
        "ref": "exomem://review/stable",
        "panel": "evolution",
        "view": "review",
        "run": "",
        "astep": "start",
    }
    assert result["target"].startswith("/studio/?mode=activation&state=all")
    assert "ref=exomem%3A%2F%2Freview%2Fstable" in result["target"]
    assert "view=" not in result["target"]


def test_the_version_history_of_a_note_shows_what_each_version_says(tmp_path: Path) -> None:
    """The view renders the timeline as the server sends it. A view that expects another shape opens no such item."""
    (tmp_path / "package.json").write_text('{"type": "module"}', encoding="utf-8")
    folder = tmp_path / "vault/Knowledge Base/Notes/Insights"
    folder.mkdir(parents=True)
    for title, link in (("Slow queue", 'status: superseded\nsuperseded_by: "[[Knowledge Base/Notes/Insights/Fast queue]]"'),
                        ("Fast queue", 'status: active\nsupersedes: "[[Knowledge Base/Notes/Insights/Slow queue]]"')):
        (folder / f"{title}.md").write_text(
            f"---\ntype: insight\ntitle: {title}\nupdated: 2026-05-01\n{link}\n---\n\n# {title}\n\nThe opening of {title}.\n\n"
            f"## Claim\n\nThe claim of {title}.\n", encoding="utf-8")
    find_module.clear_cache()
    sent = evolution.evolution_for_path(tmp_path / "vault", path="Knowledge Base/Notes/Insights/Fast queue.md")
    # The browser's absolute asset paths become files, and the view's start becomes an export of the one renderer.
    for asset in APP.parent.glob("*.js"):
        text = asset.read_text(encoding="utf-8").replace('"/studio/assets/', '"./')
        if asset == APP:
            text, start = text.split("\nwireEvents();")
            assert "authenticate" in start
            text += "\nexport {renderEvolution};\n"
        (tmp_path / asset.name).write_text(text, encoding="utf-8")

    rows = _node(f"""
      const node = () => ({{textContent: "", kept: [], append(...more) {{ this.kept.push(...more); }}}});
      const target = {{...node(), replaceChildren(...rows) {{ this.kept = rows; }}}};
      globalThis.window = {{location: {{pathname: "/studio/", search: ""}}}};
      globalThis.document = {{createElement: node, getElementById: () => target}};
      const {{renderEvolution}} = await import({(tmp_path / APP.name).as_uri()!r});
      renderEvolution({json.dumps(sent)});
      console.log(JSON.stringify(target.kept.map((row) => row.kept.map((line) => line.textContent))));
    """)

    assert [row[0] for row in rows] == ["Slow queue", "Fast queue"]
    for row in rows:
        assert row[2:4] == [f"The opening of {row[0]}.", f"Claim: The claim of {row[0]}."]

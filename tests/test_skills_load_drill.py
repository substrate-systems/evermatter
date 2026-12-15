"""Opt-in library measurements for the skills extension. Keep the report private."""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_read_write import stored, writer  # noqa: F401

from evermatter import commands, context_catalogue, skills_extension
from evermatter.governance import principal
from evermatter.latency_watch import nearest_rank
from evermatter.vault_store import read, write
from evermatter.writer_lease import invoke_command


def skill_pages():
    for index in range(2 * skills_extension.PAGE_SIZE):
        name = f"example-{index:03d}"
        folder = f"Knowledge Base/Skills/{name}"
        body = f"---\nname: {name}\ndescription: Check the example.\n---\n\n1. Read the steps.\n"
        yield write.PagePut(f"{folder}/SKILL.md", body.encode())
        for file in ("steps", "notes", "checklist"):
            yield write.PagePut(f"{folder}/{file}.md", f"# {file} for {name}\n".encode())


def timed(call, *args, **kwargs):
    wall, cpu = time.perf_counter(), time.process_time()
    answer = call(*args, **kwargs)
    return answer, {"wall_ms": (time.perf_counter() - wall) * 1000, "cpu_ms": (time.process_time() - cpu) * 1000}


def sample(root):
    source = Path(__file__).resolve().parents[1] / "src"
    assert Path(skills_extension.__file__).resolve().is_relative_to(source)
    owner = principal.owner_principal(surface="library")
    with principal.request_scope(owner):
        state, catalogue, stale = context_catalogue.ensure(root)
        assert catalogue is not None and state == skills_extension.READY and not stale
        catalogue.close()
        assert not skills_extension._OFFERS and not skills_extension._HELD
        first, start = timed(skills_extension.list_skills, root, owner, None)
        (offer,) = skills_extension._OFFERS.values()
        manifests = offer.served.copy()
        again, repeat = timed(skills_extension.list_skills, root, owner, None)
        (current,) = skills_extension._OFFERS.values()
        assert again == first and len(manifests) == skills_extension.PAGE_SIZE
        # A renewal can return identical bytes and even reuse manifests across offers.
        held = current is offer and all(
            entry is not None and current.served[name] is entry for name, entry in manifests.items()
        )
        assert current.served.keys() == manifests.keys()
        second, cold = timed(skills_extension.list_skills, root, owner, first["nextCursor"])
        (last,) = skills_extension._OFFERS.values()
        assert "nextCursor" not in second
        assert len(first["skills"]) == len(second["skills"]) == skills_extension.PAGE_SIZE
        entries = first["skills"] + second["skills"]
        assert len({entry["uri"] for entry in entries}) == len(entries)
        assert all(len(entry["resources"]) == 4 for entry in entries)
        command = next(item for item in commands.PRODUCT_COMMANDS if item.name == "read_memory")
        page, page_read = timed(invoke_command, command, root, path="Knowledge Base/Skills/example-000/SKILL.md")
        assert page.get("skill")
        return {
            "first_list": start,
            "held_list" if held else "rebuilt_list": repeat,
            "cold_page" if last is current else "renewed_cold_page": cold,
            "skill_page_read": page_read,
        }


@pytest.mark.skipif(not os.environ.get("EVERMATTER_SKILL_DRILL_REPORT"), reason="Explicit load drill")
@pytest.mark.timeout(7200)
def test_skills_load_drill(stored, writer):  # noqa: F811
    from test_context_catalogue import _built
    from test_vault_store_graph_readers import CLAIM, PAGES, commit_linked

    from evermatter.request_latency_contract import load_contract

    target = load_contract().references["store-load-drill"]
    pages = int(os.environ.get("EVERMATTER_READERS_DRILL_PAGES", target["pages_min"]))
    links = int(os.environ.get("EVERMATTER_ADMISSION_DRILL_LINKS", min(pages // 2, target["hub_links_min"])))
    repeats = int(os.environ.get("EVERMATTER_ADMISSION_DRILL_REPEATS", "3"))
    assert 0 < links <= pages and repeats > 0
    reached = pages >= target["pages_min"] and links >= target["hub_links_min"]
    if os.environ.get("EVERMATTER_SKILL_DRILL_REQUIRE_TARGET") and not reached:
        pytest.fail("The generated page or hub link count falls below the store load target")
    puts = (write.PagePut(CLAIM, PAGES[CLAIM].encode()), *skill_pages())
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "skills-drill", puts=puts))
    commit_linked(writer, pages, hub_links=links, link_cycle_pages=pages)
    with read.request_snapshot(stored):
        _built(stored).close()
    assert commands.op_list_inbound_links(stored, target=CLAIM)["count"] == links

    samples = []
    for _ in range(repeats):
        child = subprocess.run(
            [sys.executable, __file__, str(stored)],
            capture_output=True, text=True, timeout=900,
            env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")},
        )
        assert child.returncode == 0, child.stderr[-2000:]
        samples.append(json.loads(child.stdout.splitlines()[-1]))
    summary = {}
    for cell in sorted(set().union(*samples)):
        times = sorted(row[cell]["wall_ms"] for row in samples if cell in row)
        summary[cell] = {"samples": len(times), "p95_wall_ms": nearest_rank(times, 95)}
    report = {
        "pages": pages, "hub_links": links, "skills": 2 * skills_extension.PAGE_SIZE,
        "target_reached": reached, "summary": summary, "samples": samples,
    }
    Path(os.environ["EVERMATTER_SKILL_DRILL_REPORT"]).write_text(json.dumps(report, indent=2))
    if any("held_list" not in row or "cold_page" not in row for row in samples):
        pytest.fail("Offer changed during sampling. See the separate measurements in the private report.")


if __name__ == "__main__":
    print(json.dumps(sample(Path(sys.argv[1]))))

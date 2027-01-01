"""Compare complete recall packets for invented names.

Run with ``PYTHONPATH=tests uv run python -m pytest -s -p conftest native/test_equal_recall_names.py``.
Set ``EVERMATTER_NAME_SEEDS`` to comma-separated integers and ``EVERMATTER_NAME_REQUESTS`` to the count per seed.
"""

from __future__ import annotations

import asyncio
import json
import os
import random
import string
from collections import Counter
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

import pytest
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_read_page_parity import call, store_vault
from test_recall_hunt import compared
from test_recall_parity import (
    NOTES,
    at_one_time,
    built_engine,  # noqa: F401
    difference,
    engine,  # noqa: F401
    indexed,
    packets,  # noqa: F401
    release,  # noqa: F401
    runtime_dir,  # noqa: F401
    seed,
)
from test_search_parity import serving, settled

from evermatter import due_state, init, kbdir, read_engine_client, readiness

pytestmark = pytest.mark.parametrize("engine", [1 << 30], indirect=True)


def word(rng: random.Random) -> str:
    return "".join(rng.choice(string.ascii_lowercase) for _ in range(7)).title()


def page(path: str, title: str, front: str, text: str) -> str:
    return (
        f"---\nevermatter_id: {uuid5(NAMESPACE_URL, path)}\ntitle: {json.dumps(title, ensure_ascii=False)}\n"
        f"status: active\n{front}---\n\n# {title}\n\n## Summary\n\n{text}\n"
    )


def named_store(number: int, count: int) -> tuple[dict[str, str], list[str]]:
    rng = random.Random(number)
    short, first, second, project, thing, other = (word(rng) for _ in range(6))
    first = f"{short} {first}"
    second = f"{short} {second}"
    project = f"{project} Survey"
    thing = f"{thing} Winch"
    project_key = project.lower().replace(" ", "-")
    alias = f"{other} Rig"
    headings = [first, second, project, thing]
    people = "Knowledge Base/Entities/People"
    products = "Knowledge Base/Products"
    pages = {}
    for ordinal, title in enumerate((first, second, first) if number % 2 else (first, second), 1):
        path = f"{people}/roster-{ordinal}.md"
        front = "type: entity\nentity_type: person\n" + (f"aliases: [{short}]\n" if number % 2 else "")
        pages[path] = page(path, title, front, f"Maintains gauge {ordinal}.")
    for ordinal, folder in enumerate((products, "Knowledge Base/Systems"), 1):
        path = f"{folder}/{thing}.md"
        pages[path] = page(path, thing, f"type: note\naliases: [{alias}]\n", f"Uses bearing {ordinal}.")
    path = f"{NOTES}/{project_key}-brief.md"
    pages[path] = page(path, f"{project} brief", f"type: insight\nproject: {project_key}\n", "Check the gauge at dusk.")
    pages["Knowledge Base/_Schema/project-keys.yaml"] = (
        f"projects:\n  {project_key}:\n    folder: {project}\n    category: logistics\n"
    )

    # Cycle the forms so that a short run covers the collisions and punctuation.
    turns = []
    for index in range(count):
        name = rng.choice(headings)
        partner = rng.choice([title for title in headings if title != name])
        form = index % 8
        if form == 0:
            mention = name
        elif form == 1:
            mention = rng.choice((short, project.split()[0], thing.split()[0], alias))
        elif form == 2:
            mention = short if index % 16 == 2 else thing
        elif form == 3:
            suffix = rng.choice(("'s", "’s"))
            mention = f"{name}{suffix}"
        elif form == 4:
            mention = rng.choice((f'"{name}"', f"“{name}”", f"'{name}'"))
        elif form == 5:
            mention = f"{name} and {partner}"
        elif form == 6:
            mention = f"{name}’s {partner}"
        else:
            mention = f"{project}s" if index % 16 == 7 else f"{thing}es"
        if form != 2:
            mention = rng.choice((mention, mention.lower(), mention, mention.upper()))
            mention = rng.choice(("{}", "What do we know about {}?", "Notes on {}.", "Check {}, please.")).format(mention)
        turns.append(mention)
    return pages, turns


@pytest.mark.parametrize("number", [int(value) for value in os.getenv("EVERMATTER_NAME_SEEDS", "317,906").split(",")])
def test_named_recall_equals_python(engine, tmp_path, monkeypatch, coordinator_url, packets, number):  # noqa: F811
    count = int(os.getenv("EVERMATTER_NAME_REQUESTS", "16"))
    pages, turns = named_store(number, count)
    handed: Counter[str] = Counter()
    wrong = []
    matched = 0
    reached = 0
    monkeypatch.setattr(init, "NEW_VAULT_LAYOUT", kbdir.Layout.NESTED)
    engine_client = read_engine_client.ReadEngineClient(engine[1])
    engine_client.reopen_store(1)

    async def scenario(root: Path) -> None:
        nonlocal matched, reached
        async with serving() as client:
            # The engine needs the service's deferred-write store to prove there are no pending writes.
            await call(client, "create_note", {
                "title": "Kiln inspection", "type": "insight", "unlinked_reason": "standalone",
                "content": "The inner wall was sound.\n\n## Observations\n- [finding] No cracks in the lining #ceramics",
            })
            saved = await asyncio.to_thread(seed, root, pages)
            await settled(root, saved)
            await asyncio.to_thread(due_state.reconcile, root)
            await asyncio.to_thread(indexed, root)
            for index, turn in enumerate(turns):
                args = {"turn": turn, "response_detail": "full"}
                packet, served, _ = await compared(client, engine_client, root, packets, args)
                assert packet is not None, (number, index, args)
                assert served is not None, (number, index, args, packet.get("request_budget"))
                if not served.served:
                    assert served.status == "not_served" and served.reason, (number, index, args, served)
                    handed[served.reason] += 1
                elif delta := difference(packet, at_one_time(packet, served.reply)):
                    wrong.append(f"seed {number}, request {index}, turn={turn!r}\n{delta}")
                else:
                    matched += 1
                    reached += bool((packet.get("turn_slice") or {}).get("items"))

    readiness.reset()
    try:
        with store_vault(tmp_path, monkeypatch, coordinator_url) as root:
            asyncio.run(scenario(root))
    finally:
        readiness.reset()

    print(f"\nseed {number}: {count} requests, {matched} equal, {len(wrong)} different, handed back {dict(handed)}",
          flush=True)
    assert count == matched + len(wrong) + handed.total()
    if wrong:
        report = tmp_path / "name-differences.txt"
        report.write_text("\n\n".join(wrong), encoding="utf-8")
        pytest.fail(f"{report}\n" + "\n\n".join(wrong[:3]), pytrace=False)
    assert reached, "at least one equal reply must include a turn lead"

"""Whole recall replies for turns that point back and pages found by retrieval."""

import asyncio
import json
import os
import random
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from test_managed_collections_migration import coordinator_url  # noqa: E402,F401
from test_recall_behind import _close_to_everyone  # noqa: E402
from test_recall_conversation_parity import refreshed, said  # noqa: E402
from test_recall_hunt import compared  # noqa: E402
from test_recall_parity import (  # noqa: E402
    built_engine,  # noqa: F401
    engine,  # noqa: F401
    engine_recall,
    packets,  # noqa: F401
    release,  # noqa: F401
    runtime_dir,  # noqa: F401
    same_parts,
    vault_root,  # noqa: F401
)

from evermatter import read_door_recall, working_set  # noqa: E402
from evermatter.governance.principal import library_scope, owner_principal, request_scope  # noqa: E402


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
def test_recall_leads(vault_root, engine, tmp_path, packets, monkeypatch):  # noqa: F811
    rng = random.Random(int(os.environ.get("LEADS_SEED", "731")))
    subject = f"Zircon Barge {rng.randrange(10000)}"
    path = f"Knowledge Base/Systems/{subject}.md"
    # Both readers use this floor. Keep the fixture small enough for a service test.
    monkeypatch.setattr(working_set, "RETRIEVAL_CARRY_MIN_PAGES", 1)
    loose = "Knowledge Base/Notes/Insights/Weather loft.md"
    pages = {
        loose: "---\ntype: insight\nstatus: active\n---\n\n# Weather loft\n\nSee [[Amber Skiff]].\n\n"
               "## Summary\n\nThe cerulean windlass holds.\n",
        path: f"---\ntype: note\nstatus: active\n---\n\n# {subject}\n\n## Summary\n\nqz82371\n",
        "Knowledge Base/Products/Amber Skiff.md":
            "---\ntype: note\nstatus: active\naliases: [青空]\n---\n\n# Amber Skiff\n\n## Summary\n\nAn amber hull.\n",
    }
    turns = [
        said("Continue", f"u Open {subject}."),
        refreshed("Amber Skiff", f"u Open {subject}.", focus="Continue"),
        {"turn": "Where were we?"},
        refreshed("Resume", focus=subject),
        said("Status update", focus=subject),
        said("Carry on", f"u Compare {subject} with the Amber Skiff."),
        {"turn": "When does the cerulean windlass open?"},
        {"turn": "Is Zervin's cerulean windlass safe?"},
    ]
    turns = [dict(args, max_chars=rng.randint(6000, 12000))
             for _ in range(int(os.environ.get("LEADS_ROUNDS", "1"))) for args in turns]

    async def closed(client, reader):
        probes = turns[:2] + turns[6:8]
        before = [await asyncio.to_thread(engine_recall, reader, vault_root, args) for args in probes]
        await asyncio.to_thread(_close_to_everyone, vault_root, [path, loose])
        for args, reply in zip(probes, before, strict=True):
            with request_scope(owner_principal(surface="mcp")), library_scope():
                blocked = read_door_recall.withheld(vault_root, reply, args)
                if args in turns[:2]:
                    assert path in blocked
                elif args == turns[6]:
                    assert loose in blocked
            packet, refused, _ = await compared(client, reader, vault_root, packets, args)
            assert not packet["turn_slice"]["items"]
            assert "Weather loft" not in json.dumps(packet)
            assert subject not in json.dumps(packet) and "qz82371" not in json.dumps(packet)
            assert (refused.status, refused.reason, refused.reply) == ("not_served", "governance", None)

    # A service write gives the store a checkpoint for the first recall.
    steps = [("create_note", {"title": "River gauge", "type": "insight", "unlinked_reason": "standalone",
                              "content": "## Observations\n- [finding] The water rose twice #river"})]
    replies = same_parts(vault_root, engine, tmp_path, packets, pages, turns, steps=steps, then=closed)
    assert all(subject in json.dumps(reply["turn_slice"]["items"]) for reply in replies[:2])
    assert not replies[2]["turn_slice"]["items"]
    assert [item["match"] for item in replies[6]["turn_slice"]["items"]] == ["carried"]
    assert not replies[7]["turn_slice"]["items"]

"""Whole recalls for Records claims that the store publishes in block form."""

import os
import random

import pytest

from test_read_page_parity import coordinator_url  # noqa: F401
from test_recall_hunt import FIRST_NOTE, compared
from test_recall_parity import (  # noqa: F401
    LEDGER,
    NOTES,
    built_engine,
    compact,
    engine,
    ledger,
    packets,
    published,
    register,
    release,
    runtime_dir,
    same_parts,
    vault_root,
)
from evermatter import writer_lease


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
def test_authored_claims(vault_root, engine, tmp_path, packets, register, monkeypatch):  # noqa: F811
    rng = random.Random(int(os.getenv("ROUTING_SEED", "317")))
    a, b, c, d, e = (f"spire{i}" for i in rng.sample(range(10000), 5))
    flow = f"claims:\n  terms: [{a},\n    {b}, {c}]\n"
    block = f"claims:\n  terms:\n    - >-\n      {d}\n      {e}\n    - {c}\n"
    # A second create is refused until the first manifest has been published.
    invoke = writer_lease.invoke_command

    def after_publication(command, root, *args, **kwargs):
        if kwargs.get("action") == "create":
            published(root)
        return invoke(command, root, *args, **kwargs)

    monkeypatch.setattr(writer_lease, "invoke_command", after_publication)
    register(f"{LEDGER}/_collection.md", ledger("Glimmer log", flow, "b1"))
    register(f"{LEDGER} west/_collection.md", ledger("Vesper log", block, "b2"))

    path = f"{NOTES}/glaze.md"
    pages = {path: "---\ntype: insight\nstatus: active\n---\n\n# Glaze recipe\n\nThe kiln uses zyrvolite.\n"}
    turns = [f"{a} {b}", f"{d} {e}", "Glaze recipe", c, f"{a} {c} {d}"]
    for _ in range(int(os.getenv("ROUTING_DRAWS", "3"))):
        words = rng.sample((a, b, c, d, e), rng.randint(1, 5))
        turns.append(f"Which {' '.join(words)} for batch {rng.randrange(10000)}?")

    async def close_page(client, reader):
        rules = vault_root / "Knowledge Base/_access.yaml"
        rules.write_text(f"excluded: [{path.removeprefix('Knowledge Base/')}]\n", encoding="utf-8")
        for turn in turns[:3]:
            packet, result, _ = await compared(client, reader, vault_root, packets, {"turn": turn})
            assert packet and "zyrvolite" not in compact(packet)
            assert (result.status, result.reason, result.reply) == ("not_served", "governance", None)

    replies = same_parts(vault_root, engine, tmp_path, packets, pages, turns,
                         steps=[("create_note", FIRST_NOTE)], then=close_page)
    assert "zyrvolite" in compact(replies[2])
    assert "Glimmer log" in compact(replies[0]["turn_slice"])
    assert "Vesper log" in compact(replies[1]["turn_slice"])

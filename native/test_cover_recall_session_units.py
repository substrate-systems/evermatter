"""Whole recall replies for session-unit cases that used to defer."""
from __future__ import annotations

import os
import random

import pytest

from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_recall_units_parity import (
    NOTES,
    built_engine,  # noqa: F401
    engine,  # noqa: F401
    packets,  # noqa: F401
    page,
    release,  # noqa: F401
    runtime_dir,  # noqa: F401
    same_parts,
    vault_root,  # noqa: F401
)


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
def test_session_units(vault_root, engine, tmp_path, packets):  # noqa: F811
    rng = random.Random(int(os.environ.get("EVERMATTER_SESSION_UNITS_SEED", "3704")))
    count = int(os.environ.get("EVERMATTER_SESSION_UNITS_REQUESTS", "4"))
    title = "Rivet kiln"
    front = "type: insight\nstatus: active\nstance: true\n"
    old = "- [constraint] Use the brass jig. ^brass\n\n"
    rule = "Use the ceramic jig."
    fragment = f"unit-{rng.getrandbits(256):064x}"
    replacement = (
        "## Constraint\n- id: ceramic\n- category: Constraint, Decisions\n"
        f"- relations: supersedes: [[{title}#^brass]], supersedes: [[#{fragment}]]\n"
        "- context: ٣2026-04-04, 2026-03-01\n\n"
        f"{rule}\n"
    )
    hidden = f"{NOTES}/Sealed"
    # The standing block skips stance pages, so its date and predecessor need a page of their own.
    standing_title = "Rivet kiln instructions"
    pages = (
        page(title, front, old + replacement)
        | page(standing_title, front.removesuffix("stance: true\n"), old + replacement.replace(title, standing_title))
        | {"Knowledge Base/_access.yaml": f"readonly:\n  - {hidden.partition('/')[2]}/\n"}
    )
    for number, body in enumerate((
        old + replacement.replace(title, "Sealed jig"),
        "## Constraint\n- category: Constraint, Decisions\n\nSeal the finished rim.\n",
        "- [constraint] Seal the spare runner (٣2026-04-04, 2026-03-01) ^spare\n",
    )):
        name = "Sealed jig" if number == 0 else f"Sealed jig {number}"
        [(path, source)] = page(name, front, body).items()
        pages[f"{hidden}/{path.rsplit('/', 1)[-1]}"] = source
    steps = (("create_note", {
        "title": "Tile shelf",
        "type": "insight",
        "unlinked_reason": "standalone",
        "content": "## Observations\n- [finding] The shelf holds a sample tile.",
    }),)
    turns = [f"What are the {standing_title} for jig {rng.randrange(100_000)}?" for _ in range(count)]
    for packet in same_parts(vault_root, engine, tmp_path, packets, pages, turns, steps=steps):
        assert [(line["text"], line["categories"]) for line in packet["stance"]["items"]] == [
            (f"{rule} (٣2026-04-04, 2026-03-01)", ["constraint", "decision"]),
        ]
        [standing] = packet["standing_rules"]["items"]
        assert standing["date"] == "2026-03-01"
        assert standing["replaced"]["text"] == "Use the brass jig."

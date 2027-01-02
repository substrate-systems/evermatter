"""Whole search replies for page forms that used to send a read back to Python."""

import asyncio
import json
import os
import random
import uuid

import pytest
from test_search_hunt import (  # noqa: F401
    built_engine,
    coordinator_url,
    engine,
    release,
    runtime_dir,
    side,
)
from test_search_parity import file_page, same_search, serving

from evermatter import access, kbdir, ocr_facts, passage_evidence, source_corrections


def examples(token):
    body = f"# Ledger\n\nA {token} was delivered.\n"
    yield "marked", "\ufeff---\ntitle: Delivery\n---\n\n" + body
    yield "plain", "\ufeff" + body
    yield "empty", "---\n---\n\n" + body
    yield "blank", "---\n\n---\n" + body
    yield "flow", "---\n{title: Delivery}\n---\n" + body
    yield "indented", "---\n  title: Delivery\n---\n" + body
    yield "inline", "Élan<!-- exomem-origin:v1 hiddenpayload -->!" + body
    yield "open", body + "<!-- exomem-origin:v1 hiddenpayload"
    yield "origin", body + "\n<!-- exomem-origin:v1 hiddenpayload -->\n\nIt arrived early.\n"
    yield "title", (f"---\ntype: insight\ntitle: Draft{ocr_facts.INCOMPLETE_MARK}\n---\n" + body
                    + f"\n## Observations\n\n- [fact] Delivered {token}.\n")
    header = "---\ntype: source\ndeclared_passages: 1\n---\n\n# Ledger\n\n"
    keys = passage_evidence.render_key_block(["hiddenpayload"])
    yield "declared", header + keys + "## Capture\n\n" + body
    yield "broken", header + body + "\n" + keys
    yield "linked/SKILL", '---\nname: "Guide [[Lost|alias]]"\ndescription: Delivery\n---\n' + body
    yield "nested/SKILL", '---\nname: "[[Lost [[inner]] link]]"\ndescription: Delivery\n---\n' + body
    yield "quoted/SKILL", '---\nname: "2025-03-05"\ndescription: Delivery\n---\n' + body
    yield "date/SKILL", "---\nname: Guide\ndescription: 2025-03-05\n---\n" + body


@pytest.mark.parametrize("seed", [int(s) for s in os.getenv("SEARCH_PAGE_SEEDS", "941").split(",")])
def test_search_pages(side, seed):  # noqa: F811
    rng = random.Random(seed)

    async def run():
        async with serving() as client:
            await side.begin(client)
            pages, terms = {}, {}
            for name, text in examples("TOKEN"):
                token = f"vel{rng.getrandbits(44):011x}"
                path = f"{side.folder}/{name}.md"
                pages[path] = text.replace("TOKEN", token).replace("\n", rng.choice(("\n", "\r\n")))
                terms[token] = path
            # Every query also matches a Source. A receipt silences it even when the receipt is unreadable.
            old = "Knowledge Base/Sources/Articles/Withdrawn.md"
            identity = str(uuid.UUID(int=rng.getrandbits(128), version=4))
            pages[old] = file_page(1, "Withdrawn", " ".join(terms), exomem_id=identity)
            await side.write(pages)
            served, oracle, logged = await side.ask(client, {"query": "Withdrawn"})
            assert old in {row["path"] for row in logged["top_k"]}
            same_search(oracle, served, logged, old)
            receipt = source_corrections.receipt_root(side.root) / f"{identity}.json"
            receipt.parent.mkdir(parents=True, exist_ok=True)
            receipt.write_text("{}", encoding="utf-8")
            refused = {}
            for token, path in terms.items():
                args = {"query": token, "limit": rng.randint(1, 8)}
                served, oracle, logged = await side.ask(client, args)
                assert [hit["path"] for hit in logged["top_k"]] == [path], (path, oracle)
                assert "hiddenpayload" not in json.dumps(oracle)
                if not served.served:
                    refused[path] = served.reason
                else:
                    same_search(oracle, served, logged, path)
            assert not refused, json.dumps(refused)

            for args in ({"query": "", "limit": 100}, {"query": "Delivered", "options": {"categories": ["fact"]}}):
                served, oracle, _ = await side.ask(client, args)
                assert oracle["hits"] and "Withdrawn" not in json.dumps(oracle)
                assert "hiddenpayload" not in json.dumps(oracle)
                assert served.served, (args, served.reason)
                assert json.dumps(served.reply) == json.dumps(oracle)

            # Longer runs vary spelling, page size and detail without paying for a new vault per request.
            for _ in range(int(os.getenv("SEARCH_PAGE_EXTRA", "0"))):
                token = rng.choice(tuple(terms))
                query = "".join(c.upper() if rng.getrandbits(1) else c for c in token)
                args = {"query": query, "limit": rng.randint(1, 25), "detail": rng.choice(("compact", "full"))}
                served, oracle, logged = await side.ask(client, args)
                assert [hit["path"] for hit in logged["top_k"]] == [terms[token]], (args, oracle)
                same_search(oracle, served, logged, str(args))

            # Revoke after a successful read so the catalogue still has a matching row.
            rules = kbdir.managed_root(side.root) / access.ACCESS_FILENAME
            rules.write_text("excluded: [Notes/Insights]\n", encoding="utf-8")
            for token in terms:
                served, oracle, _ = await side.ask(client, {"query": token})
                assert (served.reason, served.reply, served.records) == ("governance", None, [])
                assert oracle["hits"] == []

    asyncio.run(run())

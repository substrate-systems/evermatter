"""Read sources, evidence and entity pages through Python and through the built read engine, and compare the replies.

A source keeps the text it was captured with, and its version is what a note cites it by: a version that differs from
Python's would make each citation of that page look stale. A source that another one replaced must never come back:
its bytes and rows are those of any other page, and only a receipt beside the store says so.
``PYTHONPATH=tests pytest -p conftest native/test_page_roles_parity.py``
"""

from __future__ import annotations

import asyncio

import pytest
from fastmcp import Client
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_read_engine import PATIENT, built_engine, engine, release, runtime_dir  # noqa: F401
from test_read_page_parity import (  # noqa: F401
    HEADER,
    LINKS,
    ODD,
    call,
    derived,
    engine_read,
    python_read,
    same_reply,
    save,
    stored,
    vault_root,
)

from evermatter import extraction_parts, read_engine_client, source_corrections
from evermatter import server as server_module

pytestmark = pytest.mark.timeout(400)

SOURCES = "Knowledge Base/Sources/Documents"
#: ODD without the number that no version can bind, and with the backlink that no version counts.
BOUND = ODD.replace("inf: .inf\n", "").replace("title:", "ingested_into: [a note]\n'a b': 1\n'a': 2\ntitle:", 1)
#: The page of a file that was kept, which has the file's whole name.
KEPT, KEPT_ID = "Knowledge Base/Evidence/Harbour/moorings.v2.txt.md", "00000000-0000-4000-8000-0000000000b1"

PAGES = {
    f"{SOURCES}/plain.md": "---\ntype: source\nsource_type: document\ntitle: Plain source\n---\n\nPlain text.\n",
    f"{SOURCES}/bound.md": BOUND.replace("type: insight", "type: source") + LINKS,
    f"{SOURCES}/unbound.md": ODD.replace("type: insight", "type: source"),
    f"{SOURCES}/extracted.md": f"---\ntype: source\n---\n\n# Extracted\n\n## Extracted text\n\nA short text.\n{LINKS}",
    "Knowledge Base/Evidence/Harbour/Letters/letter.md":
        f"---\ntype: evidence\ncreated: 2026-12-21T01:30:00+02:00\n---\n\n# Letter\n{LINKS}",
    KEPT: f"---\ntype: evidence\nexomem_id: {KEPT_ID}\n---\n\nThe moorings of the harbour.\n{LINKS}",
    "Knowledge Base/Entities/Places/quay.md":
        f"---\ntype: entity\nentity_type: place\nstatus: active\ntitle: North quay\n---\n\n# North quay\n{LINKS}",
    "Knowledge Base/Notes/Insights/Odd scalars.md": ODD,
}

#: A type of the vault's own, which leaves the shipped types as they are.
OVERLAY = """schema_version: 1
entries:
  tide-table:
    label: Tide table
    description: The high and low water of one harbour.
    attributes: {role: compiled, folder: Notes/Tides, sources: optional}
"""
TIDES = "Knowledge Base/Notes/Tides/north.md"

#: Pages that Python shows only a part of.
WINDOWED = {
    f"{SOURCES}/long.md":
        "---\ntype: source\n---\n\n## Extracted text\n\n" + "A line of text.\n" * (extraction_parts.WINDOW_CHARS // 16 + 1),
    f"{SOURCES}/parted.md": "---\ntype: source\nextraction_parts: 2\n---\n\n## Extracted text\n\nThe first part.\n",
}

#: The page of a picture, before and after the text in it was read.
PHOTO = (
    "---\ntype: source\nevidence_file: Knowledge Base/Evidence/photo.png\nbinary_sha256: '0'\nbinary_size: 12\n"
    "media_type: image\nextracted_by: ocr-v1:1:tesseract\nprocessing_state: {}\n---\n\n# Quay photo\n"
)
PHOTOS = {f"{SOURCES}/{state}-photo.md": PHOTO.format(state) for state in ("queued", "completed")}


def test_a_page_of_each_role_reads_as_python_shows_it(vault_root, engine):  # noqa: F811
    _, socket_path = engine
    engine_client = read_engine_client.ReadEngineClient(socket_path, **PATIENT)
    engine_client.reopen_store(1)
    (vault_root / "Knowledge Base/_Schema/note-types.yaml").write_text(OVERLAY, encoding="utf-8")

    async def scenario():
        async with Client(server_module.build_server(require_auth=False)) as client:

            async def both(page: str, **extra):
                args = {"page": page, **extra}
                return (await python_read(client, args, current=vault_root),
                        await asyncio.to_thread(engine_read, engine_client, vault_root, args))

            async def refused(page: str, reason: str, **extra) -> dict:
                oracle, served = await both(page, **extra)
                assert (served.status, served.reason, served.reply) == ("not_served", reason, None), page
                return oracle

            tides = {TIDES: "---\ntype: tide-table\n---\n\n# North tides\n"}
            for rel, text in {**PAGES, **WINDOWED, **PHOTOS, **tides}.items():
                await asyncio.to_thread(save, vault_root, rel, text)
            for rel in (*PAGES, *WINDOWED, *PHOTOS, *tides):
                await derived(vault_root, rel)
            replies = {}
            for rel in PAGES:
                replies[rel], served = await both(rel)
                same_reply(replies[rel], served, rel)
                same_reply(*await both(rel, **HEADER), rel)
            versioned = [rel.rsplit("/", 1)[-1] for rel, reply in replies.items() if "evidence_version" in reply]
            assert versioned == ["plain.md", "bound.md", "extracted.md", "letter.md", "moorings.v2.txt.md"]
            assert "[[Odd scalars.md]] -->" in replies[f"{SOURCES}/bound.md"]["body"], "a source keeps its links as captured"
            same_reply(*await both(f"evermatter://memory/{KEPT_ID}"), "the page of a kept file by its ref")
            same_reply(*await both(KEPT.removeprefix("Knowledge Base/")), "the page of a kept file below the managed root")
            # Without `.md` it is the name of the file itself.
            file = KEPT.removesuffix(".md")
            await asyncio.to_thread((vault_root / file).write_text, "North quay: 4\n")
            await refused(file, "name_unresolved")
            for rel in (*WINDOWED, *PHOTOS):
                # Python answers with a window of the first, names a missing part of the second, and shows a picture's file.
                await refused(rel, "page_unported")
            read_photo = f"{SOURCES}/completed-photo.md"
            for rel in {*WINDOWED, *PHOTOS} - {read_photo}:
                same_reply(*await both(rel, **HEADER), f"the frontmatter of {rel}")
            assert (await refused(read_photo, "page_unported", **HEADER))["ocr_text_available"] is True
            assert (await refused(TIDES, "page_unported"))["title"] == "North tides"

            # A saved source, by each name, until a correction takes its place. Nothing in the old page says so.
            first = await call(client, "save_source", {
                "title": "Harbour rules", "source_kind": "manual-documentation", "detail": "full",
                "content": "Moor at the north quay. See [[Odd scalars]].",
            })
            path = first["path"]
            await derived(vault_root, path)
            oracle, _ = await both(path)
            names = (path, oracle["ref"], oracle["id"], "Harbour rules")
            for name in names:
                same_reply(*await both(name), name)
            before = await asyncio.to_thread(stored, vault_root, path)
            corrected = await call(client, "save_source", {
                "title": "Harbour rules of 2026", "source_kind": "manual-documentation", "detail": "full",
                "content": "Moor at the south quay.",
                "options": {"correction": {
                    "supersedes": oracle["ref"], "expected_hash": oracle["content_hash"], "reason": "the wrong quay"}},
            })
            # At once, while the save's rows are still to be derived: a refusal, whatever its name.
            for name in names:
                for extra in ({}, HEADER):
                    early = await asyncio.to_thread(engine_read, engine_client, vault_root, {"page": name, **extra})
                    assert (early.status, early.reply) == ("not_served", None), (name, extra)
            assert corrected["path"] != path, corrected
            await derived(vault_root, corrected["path"])
            assert await asyncio.to_thread(stored, vault_root, path) == before, "the replaced page is as it was"
            for name in names:
                for extra in ({}, HEADER):
                    oracle = await refused(name, "replaced", **extra)
                    assert oracle["source_resolution"]["selected_path"] == corrected["path"], (name, extra)
            same_reply(*await both(corrected["path"]), "the corrected source")

            # A receipt that cannot be read says no less.
            receipt, = source_corrections.receipt_root(vault_root).glob("*.json")
            await asyncio.to_thread(receipt.write_text, "not a receipt")
            early = await asyncio.to_thread(engine_read, engine_client, vault_root, {"page": path})
            assert (early.status, early.reason, early.reply) == ("not_served", "replaced", None)

    asyncio.run(scenario())

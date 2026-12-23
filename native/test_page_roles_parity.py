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

from evermatter import (
    extraction_parts,
    page_ids,
    read_engine_client,
    skill_files,
    source_corrections,
)
from evermatter import server as server_module

pytestmark = pytest.mark.timeout(400)

SOURCES = "Knowledge Base/Sources/Documents"
#: ODD without the number that no version can bind, and with the backlink that no version counts.
BOUND = ODD.replace("inf: .inf\n", "").replace("title:", "ingested_into: [a note]\n'a b': 1\n'a': 2\ntitle:", 1)
#: The page of a file that was kept, which has the file's whole name.
KEPT, KEPT_ID = "Knowledge Base/Evidence/Harbour/moorings.v2.txt.md", "00000000-0000-4000-8000-0000000000b1"

#: The pages of kept files with their whole headers: what was heard in a recording, and a picture that was not read yet,
#: with the place that it was taken at.
FILED = """---
type: source
evidence_file: {file}
binary_sha256: '{digest}'
binary_size: 12
stored_object: {{version: 1, algorithm: sha256}}
governance_companion:
  version: 1
  artifact_path: {file}
  artifact_size: 12
  semantics: {{projects: [], tags: [harbour]}}
media_type: {media}
{more}---

# {title}

## Extracted text

{text}
"""
RECORDING = FILED.format(
    file="Knowledge Base/Evidence/Harbour/watch.mp4", digest="ab" * 32, media="video", title="The watch",
    more="extracted_by: whisper-v3\nprocessing_state: completed\ncaptured_at: 2026-12-21T01:30:05.5+02:00\n",
    text="[00:00:01] The tide turns at four.\n",
)
PICTURE = FILED.format(
    file="Knowledge Base/Evidence/Harbour/quay.png", digest="cd" * 32, media="image", title="The quay",
    more="processing_state: queued\ncapture_lat: 10.5\ncapture_lon: 20.25\n", text="",
)

PAGES = {
    "Knowledge Base/Evidence/Harbour/watch.mp4.md": RECORDING,
    "Knowledge Base/Evidence/Harbour/quay.png.md": PICTURE,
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
READ_PHOTO, READINGS = f"{SOURCES}/completed-photo.md", f"{SOURCES}/readings.md"
PHOTOS = {
    READ_PHOTO: PHOTO.format("completed"),
    # Python leaves the readings out of the text.
    READINGS: PHOTO.format("queued") + "\n## Readings\n\n```json\n[]\n```\n\n## Extracted text\n\nNorth quay.\n",
}

SKILLS = "Knowledge Base/Skills"
TIDE_LOG, WATCH = f"{SKILLS}/tide-log/SKILL.md", f"{SKILLS}/watch/SKILL.md"
WATCH_ID = "00000000-0000-4000-8000-0000000000b2"
#: Skill pages, and files by a skill's name that are none.
SKILLED = {
    TIDE_LOG: "---\nname: tide  log\ndescription: Write the tides down.\n---\n\n# Reading tides\n\n"
              "See [[Knowledge Base/Notes/Insights/Odd scalars]], not `[[watch]]`.\n",
    WATCH: f"---\nname: watch\ndescription: Keep a watch.\ntitle: The night watch\nexomem_id: {WATCH_ID}\n---\n\nStand by.\n",
    f"{SKILLS}/draft/SKILL.md": "---\nname: draft\n---\n\n# A draft\n",
    f"{SKILLS}/bare/SKILL.md": "# No header\n",
}
#: Skills that Python says more about, or shows less of: what it says beside the field that each of them has.
OTHER_SKILLS = {
    "retired": ("status: archived\n", "Stay ashore.", "switched_off"),
    "asked": ("disable-model-invocation: true\n", "Only when asked.", "explicit_only"),
    "steps": ("", f"First [[{WATCH}]].", "skills"),
    "titled": ("", "First [[The night watch]].", "skills"),
}

KIT, INNER, OLD_ID = f"{SKILLS}/kit", f"{SKILLS}/kit/inner", "00000000-0000-4000-8000-0000000000b3"
KIT_PAGES = {
    f"{KIT}/SKILL.md": "---\nname: kit\ndescription: Keep the kit.\n---\n\nRead `references/table.md`.\n",
    f"{KIT}/references/table.md": "# Depth table\n",
    f"{KIT}/references/Zinc.md": "# Zinc anode\n",
    f"{INNER}/SKILL.md": "---\nname: inner\ndescription: Another skill.\n---\n\nStand by.\n",
    f"{INNER}/notes.md": "# Notes on knots\n",
}
#: Files of the folder that are no pages, in the order that the disk may not give: what each shows is in the test.
KIT_FILES = {
    "Zeta.txt": b"last\n", "alpha.txt": b"first\n", "scripts/__init__.py": b"", "_private/notes.txt": b"kept\n",
    "quay.png": b"\x89PNG\xff", "references/table.md.evermatter-relations.jsonl": b"{}\n",
    # Text whose first bytes end inside a character, and a file that is no text only later on.
    "split.txt": b"a" * (skill_files.SNIFF_BYTES - 1) + "\u00e9".encode(), "late.bin": b"a" * skill_files.SNIFF_BYTES + b"\xff",
    # A copy of a page that the store does not have, alone in a folder and beside another file.
    "strays/copy.md": b"# Spare copy\n", "scripts/copy.md": b"# Spare copy\n",
    ".hidden.txt": b"no\n", ".cache/x.txt": b"no\n", "_attachments/x.txt": b"no\n", "inner/tool.sh": b"no\n",
}
#: Folders with more files than the field lists, and with more than Python looks at.
MANY, VAST = f"{SKILLS}/many", f"{SKILLS}/vast"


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
            assert versioned == [
                "watch.mp4.md", "quay.png.md", "plain.md", "bound.md", "extracted.md", "letter.md", "moorings.v2.txt.md"]
            assert "[[Odd scalars.md]] -->" in replies[f"{SOURCES}/bound.md"]["body"], "a source keeps its links as captured"
            same_reply(*await both(f"evermatter://memory/{KEPT_ID}"), "the page of a kept file by its ref")
            same_reply(*await both(KEPT.removeprefix("Knowledge Base/")), "the page of a kept file below the managed root")
            # The hash of its path does not name a page that holds an id.
            hashed = {"page": page_ids.page_id(None, KEPT, "0" * 64)}
            early = await asyncio.to_thread(engine_read, engine_client, vault_root, hashed)
            assert (early.status, early.reason, early.reply) == ("not_served", "name_unresolved", None)
            # Without `.md` it is the name of the file itself.
            file = KEPT.removesuffix(".md")
            await asyncio.to_thread((vault_root / file).write_text, "North quay: 4\n")
            await refused(file, "name_unresolved")
            for rel in (*WINDOWED, *PHOTOS):
                # Python answers with a window of the first, names a missing part of the second, says whether the text of
                # a picture was found, and leaves the readings of the last out.
                await refused(rel, "page_unported")
            # A page that holds no id is named by its path, whatever version the short id names.
            unnamed = [rel for rel, reply in replies.items() if "ref" not in reply]
            assert len(unnamed) > 5
            for rel in unnamed:
                head, _, version = replies[rel]["id"].partition(".")
                for name in (f"{head}.{version}", f"{head}.aaaa"):
                    same_reply(*await both(name), f"{rel} by a short id")
            for rel in {*WINDOWED, *PHOTOS} - {READ_PHOTO}:
                same_reply(*await both(rel, **HEADER), f"the frontmatter of {rel}")
            assert (await refused(READ_PHOTO, "page_unported", **HEADER))["ocr_text_available"] is True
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


def test_a_skill_reads_as_python_shows_it(vault_root, engine):  # noqa: F811
    """A skill without its field is read and not followed, and a skill that is off must never read as one that is on."""
    _, socket_path = engine
    engine_client = read_engine_client.ReadEngineClient(socket_path, **PATIENT)
    engine_client.reopen_store(1)

    async def scenario():
        async with Client(server_module.build_server(require_auth=False)) as client:

            async def both(page: str, **extra):
                args = {"page": page, **extra}
                return (await python_read(client, args, current=vault_root),
                        await asyncio.to_thread(engine_read, engine_client, vault_root, args))

            others = {
                f"{SKILLS}/{name}/SKILL.md": f"---\nname: {name}\ndescription: Do it.\n{keys}---\n\n{text}\n"
                for name, (keys, text, _) in OTHER_SKILLS.items()
            }
            linked = {"Knowledge Base/Notes/Insights/Odd scalars.md": ODD}
            captured = {f"{SOURCES}/SKILL.md": "---\ntype: source\nname: copy\ndescription: A copy.\n---\n\n# Spare copy\n"}
            for rel, text in {**SKILLED, **others, **linked, **captured}.items():
                await asyncio.to_thread(save, vault_root, rel, text)
            for rel in (*SKILLED, *others, *linked, *captured):
                await derived(vault_root, rel)
            replies = {}
            for rel in SKILLED:
                replies[rel], served = await both(rel)
                same_reply(replies[rel], served, rel)
                for name in (rel.removeprefix("Knowledge Base/").removesuffix(".md"), replies[rel]["id"]):
                    same_reply(*await both(name), f"{rel} as {name}")
                same_reply(*await both(rel, **HEADER), f"the frontmatter of {rel}")
            assert [reply["title"] for reply in replies.values()] == ["tide log", "The night watch", "A draft", "No header"]
            assert ["skill" in reply for reply in replies.values()] == [True, True, False, False]
            same_reply(*await both("tide log"), "a skill by its name")
            same_reply(*await both(f"evermatter://memory/{WATCH_ID}"), "a skill by its ref")
            same_reply(*await both(WATCH, part="units"), "a skill with its units")
            for rel, (_, _, field) in zip(others, OTHER_SKILLS.values(), strict=True):
                oracle, served = await both(rel)
                assert oracle["skill"].get(field), (rel, oracle["skill"])
                assert (served.status, served.reason, served.reply) == ("not_served", "page_unported", None), rel
            _, served = await both(f"{SOURCES}/SKILL.md")
            assert (served.status, served.reason, served.reply) == ("not_served", "page_unported", None)

    asyncio.run(scenario())


def test_the_files_of_a_skill_are_listed_as_python_lists_them(vault_root, engine):  # noqa: F811
    """An agent opens a script by its `ref`: a missing one is never run, and one from the wrong skill is run by mistake."""
    _, socket_path = engine
    engine_client = read_engine_client.ReadEngineClient(socket_path, **PATIENT)
    engine_client.reopen_store(1)

    def write(path: str, content: bytes) -> None:
        file = vault_root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(content)

    async def scenario():
        async with Client(server_module.build_server(require_auth=False)) as client:

            async def listed(page: str) -> dict:
                args = {"page": f"{page}/SKILL.md"}
                oracle = await python_read(client, args, current=vault_root)
                served = await asyncio.to_thread(engine_read, engine_client, vault_root, args)
                same_reply(oracle, served, page)
                files = oracle["skill"]["files"]
                assert {f"{page}/{file['path']}" for file in files} <= {one["path"] for one in served.records}, "each is decided"
                return oracle["skill"]

            async def refused(reason: str) -> None:
                answer = await asyncio.to_thread(engine_read, engine_client, vault_root, {"page": f"{KIT}/SKILL.md"})
                assert (answer.status, answer.reason, answer.reply) == ("not_served", reason, None)

            pages = {**KIT_PAGES, **{
                f"{folder}/SKILL.md": f"---\nname: {name}\ndescription: Do it.\n---\n\nStand by.\n"
                for folder, name in ((MANY, "many"), (VAST, "vast"))}}
            for rel, text in pages.items():
                await asyncio.to_thread(save, vault_root, rel, text)
            for rel in pages:
                await derived(vault_root, rel)
            for name, content in KIT_FILES.items():
                await asyncio.to_thread(write, f"{KIT}/{name}", content)
            for at in range(skill_files.BLOCK_FILES + 3):
                await asyncio.to_thread(write, f"{MANY}/{at}.txt", b"")
            for at in range(skill_files.SCAN_MAX + 5):
                await asyncio.to_thread(write, f"{VAST}/{at % 7}/{at}.txt", b"")

            kit = await listed(KIT)
            assert [(file["path"], "ref" in file) for file in kit["files"]] == [
                ("_private/notes.txt", True), ("alpha.txt", True), ("late.bin", True), ("quay.png", False),
                ("references/table.md", True), ("references/Zinc.md", True), ("scripts/__init__.py", True),
                ("split.txt", True), ("Zeta.txt", True)]
            many = await listed(MANY)
            assert (many["files_omitted"], "files_omitted_exact" in many) == (3, False)
            assert (await listed(VAST))["files_omitted_exact"] is False

            # Python follows no link and lists no file with two names, so what it shows here is its own to decide.
            link = vault_root / KIT / "link.txt"
            for make in (link.symlink_to, link.hardlink_to):
                make(vault_root / KIT / "alpha.txt")
                await refused("page_unported")
                link.unlink()
            await listed(KIT)
            old = f"{KIT}/references/old.md"
            await asyncio.to_thread(save, vault_root, old, f"---\ntype: source\nexomem_id: {OLD_ID}\n---\n\n# Old quay plan\n")
            await derived(vault_root, old)
            await listed(KIT)
            receipts = source_corrections.receipt_root(vault_root)
            await asyncio.to_thread(receipts.mkdir, parents=True, exist_ok=True)
            await asyncio.to_thread((receipts / f"{OLD_ID}.json").write_text, "{}")
            await refused("replaced")

    asyncio.run(scenario())

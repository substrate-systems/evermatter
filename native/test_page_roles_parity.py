"""Read sources, evidence and entity pages through Python and through the built read engine, and compare the replies.

A source keeps the text it was captured with, and its version is what a note cites it by: a version that differs from
Python's would make each citation of that page look stale. A source that another one replaced must never come back:
its bytes and rows are those of any other page, and only a receipt beside the store says so.
``PYTHONPATH=tests pytest -p conftest native/test_page_roles_parity.py``
"""

from __future__ import annotations

import asyncio
import os
import sqlite3
import string
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest
from fastmcp import Client
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_read_engine import PATIENT, built_engine, engine, release, runtime_dir  # noqa: F401
from test_read_page_parity import (  # noqa: F401
    HEADER,
    INSIGHTS,
    LINKS,
    ODD,
    call,
    derived,
    engine_read,
    owner_frame,
    python_read,
    same_reply,
    save,
    stored,
    vault_root,
)

from evermatter import (
    extraction_parts,
    page_ids,
    preserve,
    read_door_serve,
    read_engine_client,
    reserved_paths,
    skill_block,
    skill_files,
    source_corrections,
)
from evermatter import server as server_module
from evermatter.collection_store import connection
from evermatter.governance import egress, scrubber
from evermatter.vault_store import mode as store_mode
from evermatter.vault_store import rederive

pytestmark = pytest.mark.timeout(400)
#: The whole file beside the text.
WHOLE = {"options": {"include_raw": True}}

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

#: Two types of the vault's own: one for notes, and one whose pages keep a recorded text.
OVERLAY = """schema_version: 1
entries:
  tide-table:
    label: Tide table
    description: The high and low water of one harbour.
    attributes: {role: compiled, folder: Notes/Tides, sources: optional}
  tide-log:
    label: Tide log
    description: What a gauge wrote down.
    attributes: {role: source, folder: Tide logs}
"""
#: Pages of those types, of shipped ones that no entry gives a role, and of one that no registry has, each with whether
#: a read keeps its text as captured. Python reads a type in any case and without the spaces around it.
TYPED = {
    f"Knowledge Base/{folder}/tides {at}.md": (f"---\ntype: {written}\n---\n\n# Tides {at}\n{LINKS}", kept)
    for at, (folder, written, kept) in enumerate([
        ("Notes/Tides", "tide-table", False), ("Sources/Tides", "tide-log", True), ("Sources/Tides", "' Tide-LOG '", True),
        ("Sources/Tides", "Source", True), ("Notes/Insights", "plan", False), ("Notes/Insights", "skill", False),
        ("Notes/Insights", "harbour-map", False), ("Notes/Insights", "''", False),
    ])
}
#: Python compares the text that such a type prints as.
NUMBERED = f"{INSIGHTS}/numbered.md"

#: Folders and files whose names have a dot, a mark or a first letter that no address changes, each with its page's title.
SPELLED = {
    "Knowledge Base/Notes/v1.2/tides.md": "Tides of the second plan",
    "Knowledge Base/Notes/\u00dcbersicht/\u00c9t\u00e9.md": "Summer tides",
    f"{INSIGHTS}/(draft) Wait!.md": "Wait for the tide",
    f"{INSIGHTS}/50 \u20ac = half @ quay ~ {{north}} ^.md": "Half the fee",
    f"{INSIGHTS}/\u201cLow\u201d water & more.md": "Low water and more",
}
#: And names that Python reads by a rule that is left to it: a coded character, one with another form, and a mark.
MISSPELLED = [f"{INSIGHTS}/50%20tides.md", f"{INSIGHTS}/Low\u2026.md", f"{INSIGHTS}/~tides.md"]

#: More text than one window, which Python shows the start of: up to the last paragraph or line that ends in it, or cut
#: off where the only break comes too early. What a page holds after its text is no part of it.
LONG = extraction_parts.WINDOW_CHARS
ENDED = f"\n\n{preserve.SIDECAR_PRESERVED_NOTES_SENTINEL}\n## Preserved notes\n\nMy own note.\n"
TEXTS = {
    "paragraphs": "The tide at the n\u00f6rth quay.\nIt turns.\n\n" * (LONG // 30),
    "lines": "\u00f6" * 100 + "\n\n" + "A line of text.\n" * (LONG // 16 + 1) + ENDED,
    "unbroken": "Early.\n\n" + "\u00f6" * LONG,
    "withheld": "word " * (LONG // 5) + f"more words\n{preserve.low_confidence_block('A blurred word.')}{ENDED}",
}
WINDOWED = {
    f"{SOURCES}/{name}.md":
        f"---\ntype: source\nexomem_id: 00000000-0000-4000-8000-0000000000c{at}\n---\n\n# Harbour log\n\nSee [[Odd scalars]], not ## Extracted text.\n\n"
        f"## Extracted text\n\n{text}"
    for at, (name, text) in enumerate(TEXTS.items())
}
#: Text that fits a window alone, though not with what follows it.
FITTING = f"{SOURCES}/fitting.md"
FITTED = "---\ntype: source\n---\n\n## Extracted text\n\n" + "a" * LONG + ENDED
#: Texts that Python reads by the times of their lines once a read states an offset, however short they are: one that was
#: heard in a recording, one saved as text, one imported in a fence, and a page that is all text. The last is longer than
#: a window.
SAID = "[0:01] The tide turns.\n[1:00:09] [Pilot]: The gate closes.\n"
SPOKEN = {
    f"{SOURCES}/{name}.md": f"---\ntype: source\n{header}---\n\n{text}"
    for name, header, text in (
        ("heard", "media_type: audio\n", f"# Heard\n\n## Extracted text\n\n{SAID}{ENDED}"),
        ("typed", "", f"# Typed\n\nFrom the quay.\n\n## Capture\n\n{SAID}"),
        ("fenced", "", f"# Fenced\n\n## Capture\n\n```\n{SAID}\n```\n"),
        ("spoken", "", SAID),
        ("long", "", f"# Long\n\n## Capture\n\n{SAID * (LONG // len(SAID) + 2)}"),
    )
}
#: Whether the heading in this one is a heading is for a Markdown parser to say, which is left to Python.
CODED_TEXT = f"{SOURCES}/coded.md"
#: And these are no transcripts: a recording without its heading, and one line with a time.
UNSPOKEN = {
    f"{SOURCES}/unheard.md": f"---\ntype: source\nmedia_type: audio\n---\n\n{SAID}",
    f"{SOURCES}/once.md": "---\ntype: source\n---\n\n[0:01] The tide turns.\n[9] The gate closes.\n",
}

#: The page of a picture, before and after the text in it was read.
PHOTO = (
    "---\ntype: source\nevidence_file: Knowledge Base/Evidence/photo.png\nbinary_sha256: '0'\nbinary_size: 12\n"
    "media_type: image\nextracted_by: {}\nprocessing_state: {}\n---\n\n# Quay photo\n"
)
BLOCK, READ_TEXT = "\n## Readings\n\n```json\n[]\n```\n", "\n## Extracted text\n\nNorth quay.\n"
#: Each with what Python says of the text in the picture, and whether it leaves the readings out of the page.
PHOTOS = {
    f"{SOURCES}/found.md": (PHOTO.format("ocr-v1:1:tesseract", "completed"), True, False),
    f"{SOURCES}/empty.md": (PHOTO.format("ocr-v1:0:tesseract+eng", "completed") + BLOCK, False, True),
    f"{SOURCES}/caption.md": (PHOTO.format("ocr-v1:1:florence", "completed") + READ_TEXT, None, False),
    f"{SOURCES}/queued.md": (PHOTO.format("ocr-v1:1:tesseract", "queued") + BLOCK + READ_TEXT, None, True),
    f"{SOURCES}/counted.md":
        (PHOTO.format("tesseract\nreading_units: 2", "completed") + BLOCK + "\nA caption.\n" + READ_TEXT, None, True),
    # The same words in the text itself are no readings.
    f"{SOURCES}/quoted.md": (PHOTO.format("tesseract", "completed") + READ_TEXT + BLOCK, None, False),
}

FILMED = "https://www.youtube.com/watch?v=" + "t" * 11
#: Pages that Python cuts by a rule that is left to it: a text in parts, with an old end or with an origin comment, and
#: readings that are counted and not there.
LEFT = {
    f"{SOURCES}/parted.md": "---\ntype: source\nextraction_parts: 2\n---\n\n## Extracted text\n\nThe first part.\n",
    f"{SOURCES}/legacy.md":
        f"---\ntype: source\n---\n\n## Extracted text\n\n{'a' * LONG}b\n\n## Preserved notes\n\nMine.\n",
    f"{SOURCES}/credited.md":
        f"---\ntype: source\n---\n\n<!-- exomem-origin:v1 {{}} -->\n\n## Extracted text\n\n{'a' * LONG}b\n",
    f"{SOURCES}/lost.md": PHOTO.format("tesseract\nreading_units: 2", "completed") + READ_TEXT,
    # Python says beside it what is saved of the video.
    f"{SOURCES}/filmed.md": f"---\ntype: source\nurl: {FILMED}\n---\n\n# A tide on film\n\nHigh water.\n",
}

SKILLS = "Knowledge Base/Skills"
TIDE_LOG, WATCH, STEPS = f"{SKILLS}/tide-log/SKILL.md", f"{SKILLS}/watch/SKILL.md", f"{SKILLS}/steps/SKILL.md"
WATCH_ID = "00000000-0000-4000-8000-0000000000b2"
#: Skill pages, and files by a skill's name that are none.
SKILLED = {
    TIDE_LOG: "---\nname: tide  log\ndescription: Write the tides down.\n---\n\n# Reading tides\n\n"
              "See [[Knowledge Base/Notes/Insights/Odd scalars]], not `[[watch]]`.\n",
    WATCH: f"---\nname: watch\ndescription: Keep a watch.\ntitle: The night watch\nexomem_id: {WATCH_ID}\n---\n\nStand by.\n",
    f"{SKILLS}/draft/SKILL.md": "---\nname: draft\n---\n\n# A draft\n",
    f"{SKILLS}/bare/SKILL.md": "# No header\n",
    # Its links by path: a skill with an id, one without, the first again, a page that is no skill, and itself.
    STEPS: f"---\nname: steps\ndescription: Take the steps.\n---\n\nFirst [[{WATCH}|the watch]], then "
           f"[[{TIDE_LOG.removesuffix('.md')}#Reading tides]] and [[{WATCH}]], not [[{SKILLS}/draft/SKILL]]. "
           f"[[{SKILLS}/steps/SKILL]] is this page.\n",
}
#: Skills by the keys that say who may use them, and by their status, each with its mode and what Python says beside the
#: field that each of them has. It leaves the text out of one that is off. The last two link one of each mode.
MODES = {
    "retired": ("status: archived\n", "Stay ashore.", "disabled", "switched_off"),
    "laid-up": ("status: ' Laid UP '\n", f"Stay with [[{WATCH}]].", "disabled", "switched_off"),
    "closed": ("disable-model-invocation: true\nuser-invocable: false\n", "No one.", "disabled", "switched_off"),
    "asked": ("disable-model-invocation: true\nstatus: active\n", "Only when asked.", "explicit-only", "explicit_only"),
    "own": ("user-invocable: false\nstatus: ashore\n", "Unasked.", "agent-only", "follow"),
    "worded": ("disable-model-invocation: 'true'\nuser-invocable: 0\nstatus:\n", "As ever.", "default", "follow"),
    "pulls": ("", f"First [[{SKILLS}/asked/SKILL]], then [[{SKILLS}/retired/SKILL]].", "default", "skills"),
    "asks": ("disable-model-invocation: true\n", f"[[{SKILLS}/own/SKILL]] and [[{SKILLS}/asked/SKILL]].", "explicit-only",
             "explicit_only"),
}
#: A status of the vault's own.
LAID_UP = """schema_version: 1
entries:
  laid-up:
    label: Laid up
    description: Out of the water for the winter.
    attributes: {class: retired}
"""
#: Skills that name another by its title or by a part of its path, which Python looks up by a rule that is left to it.
OTHER_SKILLS = {"titled": "First [[The night watch]].", "short": "First [[Skills/watch/SKILL]]."}

#: Skills that are sources too, which a read shows a part of: a long text with a step in its first window and one in its
#: last, and a picture with readings.
LOGGED, CHARTED = f"{SKILLS}/quay-log/SKILL.md", f"{SKILLS}/quay-chart/SKILL.md"
LONG_SKILL = {
    LOGGED: "---\nname: quay  log\ndescription: Keep the log.\ntype: source\n---\n\n# Harbour log\n\n## Extracted text\n\n"
            f"First [[{WATCH}]].\n" + "A line of text.\n" * (LONG // 16 + 1) + f"Then [[{STEPS}]].\n",
}
PHOTO_SKILL = {
    CHARTED: (PHOTO.format("tesseract", "completed").replace("---\n", "---\nname: quay chart\ndescription: Read the chart.\n", 1)
              + BLOCK + f"\nFirst [[{WATCH}]].\n" + READ_TEXT, None, True),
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


def surveyed(text: str, header: str = "") -> str:
    return f"---\ntype: insight\n{header}---\n\n# Quay survey\n\n{text}\n"


#: Made-up secrets, in parts so that no scanner of the repository takes one for real: one of a known form, one that only
#: its characters give away, that one with a coded character, and the lines around a private key.
KNOWN, BARE = "AKIA" + "Q" * 16, (string.ascii_letters + string.digits)[-40:]
CODED = f"{BARE[:20]}%{ord(BARE[20]):02X}{BARE[21:]}"
FRAME = "-----{} PRIVATE" + " KEY-----"
#: Files with a secret or with what looks like one, and what Python does with the whole file.
HOLDING = {
    **{f"{spec.name} in the text": (surveyed(f"See {spec.samples[0]} there."), "refused")
       for spec in scrubber.CREDENTIAL_PATTERNS},
    "a bare token": (surveyed(BARE), "refused"),
    "with a percent sign in the text": (surveyed(f"See %41{KNOWN[1:]} there."), "refused"),
    "in a value of the header": (surveyed("Dry.", f"kept: {KNOWN}\n"), "refused"),
    # Only the whole file shows these: no field of the reply holds the secret and what makes it one.
    "in a comment of the header": (surveyed("Dry.", f"kept: a # {KNOWN}\n"), "refused"),
    "behind its label in the header": (surveyed("Dry.", f"api_key: {BARE[:20]}\n"), "refused"),
    "in the name of a linked page": (surveyed(f"See [[{INSIGHTS}/{BARE}]] there."), "refused"),
    "from the header into the text": (
        surveyed(FRAME.format("END"), f"kept: '{FRAME.format('BEGIN')}'\n"), "refused"),
    # And only a field shows these: Python masks the field, and the file goes out beside it.
    "over two lines of the header": (surveyed("Dry.", f'kept: "{KNOWN[:9]}\\\n  {KNOWN[9:]}"\n'), "scrubbed"),
    "with an escape in the header": (surveyed("Dry.", f'kept: "\\u0041{KNOWN[1:]}"\n'), "scrubbed"),
    "in a text that reads as an address": (f"---\ntype: insight\n---\nsee:{CODED}\n", "scrubbed"),
    "in the title of a linked page": (surveyed(f"See [[{INSIGHTS}/Quay key]] there."), "scrubbed"),
    # What only looks like one.
    "a label alone": (surveyed("Password and token: ask at the quay.", "api_key: quay\n"), "served"),
    "a hash and an id": (surveyed(f"{'ab' * 32} and 00000000-0000-4000-8000-0000000000d1"), "served"),
    "a token in two parts": (surveyed(f"{BARE[:20]}-{BARE[20:]}"), "served"),
    "a coded token in the text": (surveyed(f"see:{CODED}"), "served"),
    "a secret over two lines of the text": (surveyed(f"{KNOWN[:9]}\n{KNOWN[9:]}"), "served"),
    "a mask": (surveyed(f"token={scrubber.NOTICE}"), "served"),
}
#: The pages that those link to, which a reply shows by their titles.
NAMED = {f"{INSIGHTS}/{BARE}.md": "---\ntype: insight\n---\n\n# Quay letters\n",
         f"{INSIGHTS}/Quay key.md": f"---\ntype: insight\n---\n\n# {KNOWN}\n"}
#: A file without a header can itself read as an address.
ADDRESS = f"{SKILLS}/address/SKILL.md"
#: Folders with more files than the field lists, and with more than Python looks at.
MANY, VAST = f"{SKILLS}/many", f"{SKILLS}/vast"
#: The page has an id, so a read of it asks for its approval.
TIDE, TIDE_ID, LEDGERS = f"{SKILLS}/tide", "00000000-0000-4000-8000-0000000000b4", "Knowledge Base/_Approvals"


def opened(engine) -> read_engine_client.ReadEngineClient:  # noqa: F811
    _, socket_path = engine
    client = read_engine_client.ReadEngineClient(socket_path, **PATIENT)
    client.reopen_store(1)
    return client


def readers(client: Client, engine_client: read_engine_client.ReadEngineClient, root: Path):
    """One read by Python and by the engine, and one that the engine must leave to Python."""

    async def both(page: str, **extra):
        args = {"page": page, **extra}
        return (await python_read(client, args, current=root),
                await asyncio.to_thread(engine_read, engine_client, root, args))

    async def refused(page: str, reason: str, **extra) -> dict:
        oracle, served = await both(page, **extra)
        assert (served.status, served.reason, served.reply) == ("not_served", reason, None), page
        return oracle

    return both, refused


async def registered(root: Path, name: str, text: str) -> dict:
    """The frame's state of a read, once a registry of the vault's own is in force. It is saved as a page is: the store
    serves the registries, and a file that a test writes beside it counts for neither side. The save starts a pass over
    every page."""
    await asyncio.to_thread(save, root, f"Knowledge Base/_Schema/{name}", text)
    async with asyncio.timeout(120):
        while (await asyncio.to_thread(store_mode.status, root))["registry"] != rederive.CURRENT:
            await asyncio.sleep(0.1)
    return (await asyncio.to_thread(owner_frame, root))["state"]["read"]


def test_a_page_of_each_role_reads_as_python_shows_it(vault_root, engine):  # noqa: F811
    engine_client = opened(engine)

    async def scenario():
        async with Client(server_module.build_server(require_auth=False)) as client:
            both, refused = readers(client, engine_client, vault_root)
            state = await registered(vault_root, "note-types.yaml", OVERLAY)
            assert "tide-log" in state["registry"]["raw_types"], "Python takes the vault's own types"
            others = {rel: text for rel, (text, _) in TYPED.items()} | {
                rel: f"---\ntype: insight\ntitle: {title}\n---\n\nSee [[Odd scalars]].\n" for rel, title in SPELLED.items()
            } | {rel: "---\ntype: insight\n---\n\nPlain.\n" for rel in MISSPELLED} | {
                NUMBERED: "---\ntype: 3\n---\n\n# Numbered\n"}
            for rel, text in {**PAGES, **others}.items():
                await asyncio.to_thread(save, vault_root, rel, text)
            for rel in (*PAGES, *others):
                await derived(vault_root, rel)
            replies = {}
            for rel in PAGES:
                replies[rel], served = await both(rel)
                same_reply(replies[rel], served, rel)
                same_reply(*await both(rel, **HEADER), rel)
                oracle, served = await both(rel, **WHOLE)
                same_reply(oracle, served, f"the file of {rel}")
                assert oracle["content"].endswith(oracle["body"]), rel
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
            # A page that holds no id is named by its path, whatever version the short id names.
            unnamed = [rel for rel, reply in replies.items() if "ref" not in reply]
            assert len(unnamed) > 5
            for rel in unnamed:
                head, _, version = replies[rel]["id"].partition(".")
                for name in (f"{head}.{version}", f"{head}.aaaa"):
                    same_reply(*await both(name), f"{rel} by a short id")
            for rel, (_, kept) in TYPED.items():
                oracle, served = await both(rel)
                same_reply(oracle, served, rel)
                same_reply(*await both(rel, **HEADER), rel)
                assert ("evidence_version" in oracle) == kept, rel
            assert (await refused(NUMBERED, "page_unported"))["title"] == "Numbered"
            for rel, title in SPELLED.items():
                oracle, served = await both(rel)
                assert oracle["title"] == title, rel
                same_reply(oracle, served, rel)
                for name in (oracle["id"], title, rel.removesuffix(".md"), rel.removeprefix("Knowledge Base/")):
                    same_reply(*await both(name), f"{rel} by {name}")
            for rel in MISSPELLED:
                oracle = await refused(rel, "name_unresolved")
                assert oracle["path"] == rel
                await refused(oracle["id"], "page_unported")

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

            # A page that links the old one shows the link as stored, for the old title can hold what was taken back. A
            # second correction keeps its title, as most do, and the title names the page that speaks.
            note = "Knowledge Base/Notes/Insights/Where to moor.md"
            link = f"[[{path.removesuffix('.md')}]]"
            await asyncio.to_thread(save, vault_root, note, f"---\ntype: insight\ntitle: Where to moor\n---\n\nAs {link} says.\n")
            now = (await both(corrected["path"]))[0]
            last = await call(client, "save_source", {
                "title": now["title"], "source_kind": "manual-documentation", "detail": "full",
                "content": "Moor at the east quay.",
                "options": {"correction": {
                    "supersedes": now["ref"], "expected_hash": now["content_hash"], "reason": "the wrong quay again"}},
            })
            for rel in (note, last["path"]):
                await derived(vault_root, rel)
            shown = await asyncio.to_thread(engine_read, engine_client, vault_root, {"page": note})
            assert shown.reply["body"] == f"As {link} says.\n", shown
            named = await asyncio.to_thread(engine_read, engine_client, vault_root, {"page": now["title"]})
            assert named.reply["path"] == last["path"], named

            # A receipt that cannot be read says no less.
            for receipt in source_corrections.receipt_root(vault_root).glob("*.json"):
                await asyncio.to_thread(receipt.write_text, "not a receipt")
            early = await asyncio.to_thread(engine_read, engine_client, vault_root, {"page": path})
            assert (early.status, early.reason, early.reply) == ("not_served", "replaced", None)

    asyncio.run(scenario())


def test_a_whole_file_leaves_the_door_only_as_python_sends_it(vault_root, engine):  # noqa: F811
    """A masked copy that goes out as the whole file loses text at the next edit, and the file itself gives the secret
    away. Python scans the file's text, and the door has the engine's reply alone."""
    engine_client = opened(engine)
    pages = {f"{INSIGHTS}/Survey {at}.md": (name, *case) for at, (name, case) in enumerate(HOLDING.items())}
    pages[ADDRESS] = ("a file that reads as an address", f"see:{CODED}\n\n# No header\n", "refused")

    async def scenario():
        async with Client(server_module.build_server(require_auth=False)) as client:
            both, _ = readers(client, engine_client, vault_root)
            texts = {**NAMED, **{rel: text for rel, (_, text, _) in pages.items()}}
            for rel, text in texts.items():
                await asyncio.to_thread(save, vault_root, rel, text)
            for rel in texts:
                await derived(vault_root, rel)
            python, door = {}, {}
            for rel, (name, _, _) in pages.items():
                oracle, served = await both(rel, **WHOLE)
                assert (served.status, served.reason) == ("served", None), name
                assert ("error" in oracle) != ("content" in oracle) and "content" in served.reply, name
                if "error" in oracle:
                    assert oracle["error"]["code"] == "SECRET_BLOCKED", (name, oracle)
                    python[name] = "refused"
                else:
                    python[name] = "served" if oracle == served.reply else "scrubbed"
                released = await asyncio.to_thread(egress.postfilter, "read_memory", served.reply, vault_root)
                refused = read_door_serve._refuses_file(served)  # noqa: SLF001
                door[name] = "refused" if refused else "served" if released == served.reply else "scrubbed"
            assert python == {name: what for name, _, what in pages.values()}
            assert door == python

    asyncio.run(scenario())


def test_a_page_that_python_shows_a_part_of_reads_alike(vault_root, engine):  # noqa: F811
    """Text left out without a word reads as all there is, and a hash beside it would let an edit delete the rest."""
    engine_client = opened(engine)

    async def scenario():
        async with Client(server_module.build_server(require_auth=False)) as client:
            both, refused = readers(client, engine_client, vault_root)
            windowed, photos = {**WINDOWED, **LONG_SKILL}, {**PHOTOS, **PHOTO_SKILL}
            coded = {CODED_TEXT: f"---\ntype: source\n---\n\n```\nCode.\n```\n\n## Extracted text\n\n{SAID}"}
            pages = {**windowed, **LEFT, FITTING: FITTED, **SPOKEN, **UNSPOKEN, **coded,
                     **{rel: text for rel, (text, _, _) in photos.items()},
                     WATCH: SKILLED[WATCH], STEPS: SKILLED[STEPS]}
            for rel, text in pages.items():
                await asyncio.to_thread(save, vault_root, rel, text)
            for rel in pages:
                await derived(vault_root, rel)
            for rel in (*windowed, FITTING):
                same_reply(*await both(rel, **WHOLE), f"the file of {rel}")
                oracle, served = await both(rel)
                same_reply(oracle, served, rel)
                assert ("window" in oracle, "content_hash" in oracle) == ((True, False) if rel in windowed else (False, True)), rel
            # From window to window as a caller goes through a long text, and from inside one.
            steps = []
            for rel in windowed:
                offset, seen = 0, 0
                while offset is not None:
                    for start in (offset, offset + 3):
                        oracle, served = await both(rel, options={"offset": start})
                        same_reply(oracle, served, f"{rel} from {start}")
                        if start == offset:
                            following, seen = oracle["window"]["next_offset"], seen + 1
                            steps += [(rel, skill["name"]) for skill in oracle.get("skill", {}).get("skills", ())]
                    offset = following
                assert seen > 1, rel
                await refused(rel, "args_unported", options={"offset": 10 * LONG})
            assert steps == [(LOGGED, "watch"), (LOGGED, "steps")], "a window names the steps that it shows"
            same_reply(*await both(FITTING, options={"offset": 0}), "a text that fits, from its start")
            await refused(FITTING, "args_unported", options={"offset": 7})
            for rel in SPOKEN:
                for offset in (0, 9, 30):
                    oracle, served = await both(rel, options={"offset": offset})
                    assert oracle["window"]["offset"] == offset, rel
                    same_reply(oracle, served, f"{rel} at {offset}")
                same_reply(*await both(rel), f"{rel} without an offset")
                await refused(rel, "args_unported", options={"offset": 9 * LONG})
            for rel in UNSPOKEN:
                same_reply(*await both(rel, options={"offset": 0}), f"{rel} is no transcript")
            assert "window" in await refused(CODED_TEXT, "page_unported", options={"offset": 0})
            same_reply(*await both(CODED_TEXT), "without an offset")
            for rel, (_, found, cut) in photos.items():
                same_reply(*await both(rel, **WHOLE), f"the file of {rel}")
                for extra in ({}, HEADER):
                    oracle, served = await both(rel, **extra)
                    same_reply(oracle, served, f"{rel} {extra}")
                    assert oracle.get("ocr_text_available") is found, rel
                    assert ("readings_note" in oracle) is (cut and not extra), rel
            for rel in LEFT:
                await refused(rel, "page_unported")
                same_reply(*await both(rel, **HEADER), f"the frontmatter of {rel}")
            first = next(iter(WINDOWED))
            await refused(first, "page_unported", part="units")
            # These replies take the page's name from its file, which an edit by hand changes before the store knows it.
            before = [(await both(first, **extra))[0] for extra in ({}, HEADER)]
            await asyncio.to_thread((vault_root / first).write_text, WINDOWED[first] + "By hand.\n", encoding="utf-8")
            for extra, reply in zip(({}, HEADER), before, strict=True):
                assert (await refused(first, "derivation_behind", **extra))["id"] != reply["id"], extra

    asyncio.run(scenario())


def test_a_page_that_the_index_names_another_way_is_left_to_python(vault_root, engine):  # noqa: F811
    """Python shows such a page without its ref, for the index and the file disagree on which page it is. A ref from
    either alone would cite the page by a name that finds another one, or none."""
    engine_client = opened(engine)
    torn, odd = f"{INSIGHTS}/Torn chart.md", f"{INSIGHTS}/Odd chart.md"

    async def scenario():
        async with Client(server_module.build_server(require_auth=False)) as client:
            both, refused = readers(client, engine_client, vault_root)
            for rel, held in ((torn, "00000000-0000-4000-8000-0000000000e1"), (odd, "not-an-id")):
                await asyncio.to_thread(
                    save, vault_root, rel, f"---\ntype: insight\nexomem_id: {held}\n---\n\n# Chart\n\nKeep it dry.\n")
                await derived(vault_root, rel)
            oracle, served = await both(torn)
            same_reply(oracle, served, torn)
            assert oracle["ref"].endswith("e1")
            with closing(sqlite3.connect(connection.store_path(vault_root))) as store, store:
                store.execute("UPDATE identities SET status = 'missing', exomem_id = NULL WHERE path = ?", (torn,))
            for rel in (torn, odd):
                oracle = await refused(rel, "page_unported")
                assert "ref" not in oracle and "Keep it dry." in oracle["body"], rel

    asyncio.run(scenario())


def test_a_skill_reads_as_python_shows_it(vault_root, engine):  # noqa: F811
    """A skill without its field is read and not followed, and a skill that is off must never read as one that is on."""
    engine_client = opened(engine)

    async def scenario():
        async with Client(server_module.build_server(require_auth=False)) as client:
            both, refused = readers(client, engine_client, vault_root)
            state = await registered(vault_root, "statuses.yaml", LAID_UP)
            assert (state["skills"]["statuses"] or {}).get("laid-up") == "retired", "Python takes the vault's own statuses"
            moded, others = (
                {f"{SKILLS}/{name}/SKILL.md": f"---\nname: {name}\ndescription: Do it.\n{keys}---\n\n{text}\n"
                 for name, (keys, text) in skills.items()}
                for skills in ({name: said[:2] for name, said in MODES.items()},
                               {name: ("", text) for name, text in OTHER_SKILLS.items()})
            )
            linked = {"Knowledge Base/Notes/Insights/Odd scalars.md": ODD}
            captured = {f"{SOURCES}/SKILL.md": "---\ntype: source\nname: copy\ndescription: A copy.\n---\n\n# Spare copy\n"}
            for rel, text in {**SKILLED, **moded, **others, **linked, **captured}.items():
                await asyncio.to_thread(save, vault_root, rel, text)
            for rel in (*SKILLED, *moded, *others, *linked, *captured):
                await derived(vault_root, rel)
            replies = {}
            for rel in SKILLED:
                replies[rel], served = await both(rel)
                same_reply(replies[rel], served, rel)
                for name in (rel.removeprefix("Knowledge Base/").removesuffix(".md"), replies[rel]["id"]):
                    same_reply(*await both(name), f"{rel} as {name}")
                same_reply(*await both(rel, **HEADER), f"the frontmatter of {rel}")
                same_reply(*await both(rel, **WHOLE), f"the file of {rel}")
            assert [reply["title"] for reply in replies.values()] == [
                "tide log", "The night watch", "A draft", "No header", "steps"]
            assert ["skill" in reply for reply in replies.values()] == [True, True, False, False, True]
            assert replies[STEPS]["skill"]["skills"] == [
                {"name": "watch", "ref": f"evermatter://memory/{WATCH_ID}"}, {"name": "tide log", "ref": TIDE_LOG}]
            same_reply(*await both("tide log"), "a skill by its name")
            same_reply(*await both(f"evermatter://memory/{WATCH_ID}"), "a skill by its ref")
            same_reply(*await both(WATCH, part="units"), "a skill with its units")
            for rel, (_, _, mode, field) in zip(moded, MODES.values(), strict=True):
                off = mode == "disabled"
                oracle, served = await both(rel)
                same_reply(oracle, served, rel)
                assert (oracle["skill"]["mode"], "body" in oracle) == (mode, not off), rel
                assert field in oracle["skill"], (rel, oracle["skill"])
                same_reply(*await both(rel, **HEADER), f"the frontmatter of {rel}")
                if off:
                    # Each of these reads leaves out more than the text, or shows it to who edits the skill.
                    for reason, extra in (("page_unported", WHOLE), ("page_unported", {"part": "units"}),
                                          ("page_unported", {"part": "history"}),
                                          ("args_unported", {"options": {"for_edit": True}})):
                        await refused(rel, reason, **extra)
            pulled = (await both(f"{SKILLS}/pulls/SKILL.md"))[0]["skill"]
            assert [skill["mode"] for skill in pulled["skills"]] == ["explicit-only"], "one that is off is no step"
            assert pulled["follow"].endswith(skill_block.LINKED_EXPLICIT_ONLY)
            for rel in others:
                assert (await refused(rel, "page_unported"))["skill"]["skills"], rel
            await refused(f"{SOURCES}/SKILL.md", "page_unported")

    asyncio.run(scenario())


def test_the_files_of_a_skill_are_listed_as_python_lists_them(vault_root, engine):  # noqa: F811
    """An agent opens a script by its `ref`: a missing one is never run, and one from the wrong skill is run by mistake."""
    engine_client = opened(engine)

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
            # A read that has no more time ends in a large folder too: at a look at the clock for each of its files.
            looks = engine[1].with_name("looks")
            await asyncio.to_thread(looks.write_text, str(skill_files.SCAN_MAX))
            await listed(KIT)
            late = await asyncio.to_thread(engine_read, engine_client, vault_root, {"page": f"{VAST}/SKILL.md"})
            assert (late.status, late.reason, late.reply) == ("not_served", "deadline", None)
            await asyncio.to_thread(looks.unlink)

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


def mounted(request: pytest.FixtureRequest) -> bool:
    """Whether this process may mount a folder. When not, run the test that asks in a process that may."""
    if os.environ.get("EVERMATTER_TEST_MOUNTS"):
        return True
    if (tried := subprocess.run(["unshare", "-Urm", "true"], capture_output=True, text=True)).returncode:
        # The job that runs this test lifts the kernel's limit first, so there a skip would hide the test.
        (pytest.fail if os.environ.get("CI") else pytest.skip)(f"no mounts of a user's own here: {tried.stderr.strip()}")
    env = {name: value for name, value in os.environ.items() if not name.startswith("PYTEST")}
    ran = subprocess.run(
        ["unshare", "-Urm", sys.executable, "-m", "pytest", "-q", "-p", "conftest", "-p", "no:cacheprovider",
         f"{request.node.path}::{request.node.name}"],
        cwd=Path(__file__).parents[1], env={**env, "EVERMATTER_TEST_MOUNTS": "1"}, capture_output=True, text=True)
    assert ran.returncode == 0, ran.stdout[-6000:]
    return False


def test_a_page_with_a_mount_in_its_way_is_left_to_python(request):
    """Python opens nothing across a mount, so an engine that does lists files that are not the vault's own.

    Each place here is bound to itself: its bytes and its device stay the same, and only the kernel tells the mount."""
    if not mounted(request):
        return
    root, engine_client = request.getfixturevalue("vault_root"), opened(request.getfixturevalue("engine"))
    page, letter = f"{TIDE}/SKILL.md", f"{TIDE}/private/letter.txt"

    async def scenario():
        async with Client(server_module.build_server(require_auth=False)) as client:
            both, refused = readers(client, engine_client, root)
            await asyncio.to_thread(
                save, root, page,
                f"---\nname: tide\ndescription: Read the tide.\nexomem_id: {TIDE_ID}\n---\n\nStand by.\n")
            await derived(root, page)
            for folder in ((root / letter).parent, root / LEDGERS):
                await asyncio.to_thread(folder.mkdir, exist_ok=True)
            await asyncio.to_thread((root / letter).write_text, "Dear quay.\n")
            oracle, served = await both(page)
            same_reply(oracle, served, "before a mount")
            assert [file["path"] for file in oracle["skill"]["files"]] == ["private/letter.txt"]
            unlisted = {name: value for name, value in oracle["skill"].items() if name != "files"}
            unlisted["files_unchecked"] = skill_block.FILES_UNCHECKED
            for place in (f"{TIDE}/private", letter, TIDE, SKILLS, LEDGERS):
                at = root / place
                await asyncio.to_thread(subprocess.run, ["mount", "--bind", at, at], check=True)
                try:
                    # A warm inventory of the vault would not know the mount yet.
                    reserved_paths.invalidate_identity_catalogue(root)
                    oracle = await refused(page, "approval" if place == LEDGERS else "vault_layout")
                finally:
                    await asyncio.to_thread(subprocess.run, ["umount", "-l", at], check=True)
                if place == LEDGERS:
                    assert oracle["approval"] == "unapproved", "Python says so of a ledger that it cannot open"
                else:
                    assert oracle["skill"] == unlisted, place
            reserved_paths.invalidate_identity_catalogue(root)
            same_reply(*await both(page), "after the last mount")

    asyncio.run(scenario())

"""Compare the engine's audit of contradicting pages with Python's.

Python is the oracle: ``commands.op_audit`` on the same vault, for ``corpus_contradictions`` alone. A reply must be the
same text, with the keys in Python's order at every depth. Every case that the engine leaves to Python names the
reason, and each test counts what the engine served, so a test that compares nothing fails.

The vectors come from the pages themselves: a word ``v3x3072`` puts 3072 / 4096 at place 3 of its passage's vector. So
the products are known, and no model is needed.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import os
import random
import re
import subprocess
import sys
import time
from collections import Counter
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import yaml

REPOSITORY = Path(__file__).resolve().parents[1]
for entry in (REPOSITORY, REPOSITORY / "benchmarks", REPOSITORY / "native", REPOSITORY / "tests"):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

import conftest  # noqa: E402
from _public_call import public_call  # noqa: E402
from read_conformance import drawn_contradictions  # noqa: E402
from test_read_page_parity import (  # noqa: E402
    PATIENT,
    built_engine,  # noqa: F401
    coordinator_url,  # noqa: F401
    engine,  # noqa: F401
    owner_frame,
    release,  # noqa: F401
    runtime_dir,  # noqa: F401
    store_vault,
)
from test_review_parity import held_at, passed  # noqa: E402
from test_review_queue_parity import sent  # noqa: E402
from test_search_parity import serving, settled  # noqa: E402
from test_vector_search_parity import embedded  # noqa: E402

from evermatter import (  # noqa: E402
    access,
    audit,
    commands,
    embedding_backend,
    embeddings,
    init,
    read_engine_audit_state,
    read_engine_client,
    read_engine_search_state,
    readiness,
    recall_space,
    request_budget,
    review_state,
    source_corrections,
    vault,
)
from evermatter.collection_store import connection, ownership  # noqa: E402
from evermatter.governance import policy  # noqa: E402
from evermatter.vault_store import media as store_media  # noqa: E402

pytestmark = pytest.mark.timeout(400)

# `native/` has no conftest. The other modules here get the shared fixtures from `-p conftest`, which pytest refuses
# in one run with a file of `tests/`. Held by the module, they isolate its tests in both.
for _name, _held in vars(conftest).items():
    if isinstance(_held, type(conftest._isolate_state_root)):
        globals().setdefault(_name, _held)

LAYOUTS = {"nested": "Knowledge Base/", "root": ""}
ASKED = {"categories": ["corpus_contradictions"]}
FULL = {**ASKED, "detail": "full"}
OLD_ID = "0f8fad5b-d9cb-469f-a165-70867728950e"
#: A page with this word gets no vector: the encoder fails on it.
WAITING = "unspeakable"
MODEL, WIDTH, PARTS = "some-org/planted-encoder", 64, 4096
#: The places from here on are the texts' own.
NAMED = 16


class Side:
    """One vault with the engine open on it, and the two answers to an audit."""

    def __init__(self, root: Path, engine_client, managed: str) -> None:
        self.root, self.engine, self.managed = root, engine_client, managed
        self.told: Counter = Counter()

    def path(self, below: str) -> str:
        return self.managed + below

    async def write(self, pages: dict[str, str | bytes], wait: bool = True) -> None:
        """Write the exact bytes of these pages in one commit and wait for their rows, their files and their vectors."""
        def commit() -> None:
            writes = [vault.PlannedWrite(path=self.root / self.path(rel), content=text) for rel, text in pages.items()]
            vault.batch_atomic_write(writes, vault_root=self.root)
        await asyncio.to_thread(store_media.on_store_thread, self.root, commit)
        await settled(self.root, [self.path(rel) for rel in pages])
        if wait and not os.environ.get("EVERMATTER_DISABLE_EMBEDDINGS"):
            await embedded(self.root)

    async def opened(self, client) -> None:
        """The first write through the service makes the index of pending writes, which a deletion asks."""
        made = await client.call_tool(*public_call("create_note", {
            "title": "Anvil", "type": "insight", "unlinked_reason": "standalone", "content": "The forge has one.\n\n## Observations\n- [finding] An anvil rings #iron"}))
        assert "error" not in made.structured_content, made
        await settled(self.root, [])

    async def delete(self, below: str) -> None:
        def remove() -> None:
            commands.op_delete(self.root, path=self.path(below), confirm=True, allow_curated=True, force_orphan=True, force_superseded=True)
        await asyncio.to_thread(store_media.on_store_thread, self.root, remove)

    def python(self, args: dict) -> str:
        return json.dumps(commands.op_audit(self.root, **args), ensure_ascii=False)

    def frame(self, categories: object = None) -> dict:
        named = categories if isinstance(categories, list) and categories else ASKED["categories"]
        frame = owner_frame(self.root)
        frame["state"]["audit"] = read_engine_audit_state.audit_frame_state(self.root, named)
        search = frame["state"]["search"] = read_engine_search_state.search_frame_state(self.root)
        # The derived files that the state names are granted with the store's own.
        folder = Path(frame["store"]["root"])
        for name in (search["vectors"] and search["vectors"]["sidecar"]["file"], search["values"]["file"]):
            if name and (folder / name).exists():
                frame["store"]["files"][name] = read_engine_client.file_identity(folder / name)
        return json.loads(json.dumps(frame))

    def ask(self, args: dict, **frame) -> read_engine_client.EngineReply:
        for _ in range(300):
            request = self.frame(args.get("categories"))
            for name, change in frame.items():
                request[name] = change(request[name])
            reply = self.engine.request("audit", args, **request)
            # The engine reads the rows of the vectors into memory at the first request after a change.
            if reply.reason != "warming":
                return reply
            time.sleep(0.05)
        raise AssertionError("the engine did not load what it keeps")

    async def refused(self, args: dict, reason: str, **frame) -> None:
        served = await asyncio.to_thread(self.ask, args, **frame)
        # A frame that cannot be read is an error of the worker, not a shape that Python answers.
        status = "error" if reason == "bad_frame" else "not_served"
        assert (served.status, served.reason) == (status, reason), (args, served)
        self.told[reason] += 1

    async def same(self, args: dict, refusals: tuple[str, ...] = ()) -> dict | None:
        """Python's reply, which the engine gives too, or None where it refuses by one of ``refusals``."""
        for attempt in range(3):
            oracle = await asyncio.to_thread(self.python, args)
            served = await asyncio.to_thread(self.ask, args)
            # Work of the service between the two calls can change the vault.
            if served.status == "served" and json.dumps(served.reply, ensure_ascii=False) == oracle:
                self.told["served"] += 1
                self.recorded(served, json.loads(oracle))
                assert not passed({"mode": "audit", **args}, served), (args, oracle[:2000])
                return json.loads(oracle)
            if served.status != "served" and served.reason in refusals:
                self.told[served.reason] += 1
                return None
            await asyncio.sleep(0.3 * (attempt + 1))
        assert served.status == "served", (args, served.reason, oracle[:2000])
        assert json.dumps(served.reply, ensure_ascii=False, indent=1) == json.dumps(json.loads(oracle), ensure_ascii=False, indent=1), args
        raise AssertionError(args)

    def recorded(self, served: read_engine_client.EngineReply, reply: dict) -> None:
        """Each page that the reply names has a record."""
        self.records = {record["path"] if isinstance(record, dict) else record.path for record in served.records}
        named = {path for finding in reply["findings"] for path in finding.get("paths", ())}
        assert named <= self.records, (named, self.records)

    async def pairs(self, args: dict = FULL) -> list[tuple[str, str]]:
        """The pages of each finding that both give, in the order of the reply, without the folders."""
        reply = await self.same(args)
        return [tuple(Path(path).stem for path in finding["paths"]) for finding in reply["findings"] if "paths" in finding]


@pytest.fixture(params=list(LAYOUTS))
def side(request, tmp_path, monkeypatch, coordinator_url, engine):  # noqa: F811
    """A vault without vectors."""
    monkeypatch.setattr(init, "NEW_VAULT_LAYOUT", init.Layout(request.param))
    monkeypatch.setenv("EVERMATTER_DISABLE_EMBEDDINGS", "1")
    engine_client = read_engine_client.ReadEngineClient(engine[1], **PATIENT)
    engine_client.reopen_store(1)
    with store_vault(tmp_path, monkeypatch, coordinator_url) as root:
        yield Side(root, engine_client, LAYOUTS[request.param])


class Planted:
    """The vectors that the texts name. What a vector lacks to the length of one stands at a place that no other text has,
    so it adds nothing to a product with another. Each number is a multiple of one part, so the products are exact."""

    def __init__(self) -> None:
        self.places: dict[str, int] = {}

    def __call__(self, text: str) -> np.ndarray:
        row = np.zeros(WIDTH, dtype=np.float32)
        for place, parts in re.findall(r"\bv(\d+)x(-?[\d.]+)\b", text):
            row[int(place)] += float(parts) / PARTS
        rest = round(max(0.0, 1.0 - float(np.dot(row.astype(np.float64), row))) ** 0.5 * PARTS)
        if not row.any():
            row[-1] = 1.0
        elif rest > 8:
            place = self.places.setdefault(text, NAMED + len(self.places))
            assert place < WIDTH - 1, "too many texts for the width"
            row[place] = rest / PARTS
        return row


@pytest.fixture(params=list(LAYOUTS))
def meaning(request, tmp_path, monkeypatch, coordinator_url, engine):  # noqa: F811
    """A vault whose pages have the vectors that they name."""
    monkeypatch.setattr(init, "NEW_VAULT_LAYOUT", init.Layout(request.param))
    engine_client = read_engine_client.ReadEngineClient(engine[1], **PATIENT)
    engine_client.reopen_store(1)
    with store_vault(tmp_path, monkeypatch, coordinator_url) as root:
        plant(tmp_path / "model", monkeypatch)
        readiness.reset()
        try:
            yield Side(root, engine_client, LAYOUTS[request.param])
        finally:
            readiness.reset()


def plant(folder: Path, monkeypatch) -> None:
    """Put `Planted` in the place of the recall model, for the worker and for the frame. No search is made here, so the
    engine never opens the encoder that the frame names."""
    served = embedding_backend.ServedArtifact(
        revision="0" * 40, source=(), quantization=embedding_backend.ORT_DYNAMIC_INT8,
        file_format=embedding_backend.ONNX_EXTERNAL_DATA, allow_local_build=True,
    )
    monkeypatch.setenv(embedding_backend.ARTIFACT_DIR_ENV, str(folder / "artifacts"))
    monkeypatch.setitem(embedding_backend._SERVED, MODEL, served)
    monkeypatch.setitem(recall_space.DECLARED_DIMS, MODEL, WIDTH)
    artifact = embedding_backend.artifact_dir(MODEL, served)
    artifact.mkdir(parents=True)
    (artifact / embedding_backend._ARTIFACT_MANIFEST).write_text("{}")
    profile = embedding_backend.EncoderProfile(MODEL, "cls", "", "", 512, "<pad>")
    model = SimpleNamespace(texts_fit=lambda _texts: True, profile=profile)

    planted = Planted()

    def encode(texts: list[str], *, is_query: bool = False) -> np.ndarray:
        if any(WAITING in text for text in texts):
            raise RuntimeError("the encoder refused this text")
        rows = np.stack([planted(text) for text in texts])
        embeddings._record_producer(model, MODEL, rows)
        return rows

    monkeypatch.delenv("EVERMATTER_DISABLE_EMBEDDINGS", raising=False)
    monkeypatch.setattr(embeddings, "MODEL_NAME", MODEL)
    monkeypatch.setattr(embeddings, "_IMPORT_FAILED", False)
    monkeypatch.setattr(embeddings, "_MODEL", model)
    monkeypatch.setattr(embeddings, "get_model", lambda: model)
    monkeypatch.setattr(embeddings, "embed_texts", encode)
    settings = {"library": "none", "artifact": str(artifact), "files": list(served.files), "digest": "0" * 16,
                "tokenizer": "none", "max_tokens": 64, "query_prefix": "", "collapse_whitespace": False, "output": None,
                "quiet": False}
    monkeypatch.setattr(read_engine_search_state, "_encoder_files", lambda *_asked: (dict(settings), profile.fingerprint()))


def page(title: str, body: str, **front) -> str:
    fields = {"type": "insight", "title": title, "updated": "2026-02-03", **front}
    header = "".join(f"{name}: {json.dumps(value, ensure_ascii=False)}\n" for name, value in fields.items())
    # The engine reads no header with one of these line ends as it stands.
    header = header.replace("\u0085", "\\u0085").replace("\u2028", "\\u2028")
    return f"---\n{header}---\n\n{body}"


def against(*titles: str, relation: str = "contradicts") -> str:
    """A body that opposes the pages of these titles."""
    lines = "".join(f"- {relation} [[{title}]]\n" for title in titles)
    return f"# Claim\n\nThe bench is oak.\n\n## Relations\n\n{lines}"


# --- The pages that can contradict -----------------------------------------------------------


def raw(header: str, body: str = "") -> str:
    return f"---\n{header}---\n\n{body or against('Anchor')}"


ANCHOR = {"Shelf/Anchor.md": page("Anchor", "# Anchor\n\nThe bench is pine.\n")}
#: Pages that oppose the anchor, by whether they hold a conclusion.
HOLDING = {
    "Shelf/Zinc.md": page("Zinc", against("Anchor")), "Shelf/Loud.md": page("Loud", against("Anchor"), type="  INSIGHT "),
    "Shelf/Edited.md": page("Edited", against("Anchor"), status="Edited"),
    "Shelf/Blank.md": page("Blank", against("Anchor"), status="  "), "Shelf/Number.md": page("Number", against("Anchor"), status=3),
    "Shelf/List.md": page("List", against("Anchor"), status=["draft"]), "Shelf/None.md": page("None", against("Anchor"), status=None),
    "Shelf/Own.md": page("Own", against("Anchor"), status="Half  finished!"), "Shelf/deep/er/Pattern.md": page("Pattern", against("Anchor"), type="pattern"),
    "Shelf/Sources/Below.md": page("Below", against("Anchor")),
}
RESTING = {
    "Shelf/Source.md": page("Source", against("Anchor"), type="source"), "Shelf/Typeless.md": raw("title: Typeless\n"),
    "Shelf/Listed.md": page("Listed", against("Anchor"), type=["insight"]), "Shelf/Truth.md": page("Truth", against("Anchor"), type=True),
    "Shelf/Draft.md": page("Draft", against("Anchor"), status=" DRAFT "), "Shelf/Superseded.md": page("Superseded", against("Anchor"), status="superseded"),
    "Shelf/Archived.md": page("Archived", against("Anchor"), status="archived"), "Shelf/index.md": page("index", against("Anchor")),
    "Shelf/log.md": page("log", against("Anchor")), "_archive/Old.md": page("Old", against("Anchor")),
    "Sources/Notes/Kept.md": page("Kept", against("Anchor")), "Headless.md": against("Anchor"),
}


def test_only_a_page_that_holds_a_conclusion_contradicts(side):
    async def scenario():
        async with serving():
            await side.write(ANCHOR | RESTING)
            assert await side.pairs() == []
            await side.write(HOLDING)
            found = {name for pair in await side.pairs() for name in pair} - {"Anchor"}
            assert found == {Path(rel).stem for rel in HOLDING}
            # A page that names a registry of its own has its status judged by that one.
            await side.write({"Shelf/Bound.md": page("Bound", "", status="Half  finished!", registry_scope="other")})
            await side.refused(FULL, "page_unported")
            await side.write({"Shelf/Bound.md": page("Bound", "")})
            # A type that is a number is written out by Python, which the engine leaves to it.
            await side.write({"Shelf/Seven.md": page("Seven", "", type=7)})
            await side.refused(FULL, "page_unported")

    asyncio.run(scenario())
    assert side.told == {"served": 2, "page_unported": 2}


#: A header for each way to write a value. The version of a page hangs on how Python writes its header again.
HEADERS = {
    "Lined": "tools:\n- plane\n- saw\n\n- adze\nzone: z\n", "Dated": "made: 2026-01-02\nseen: 2026-01-02T10:11:12Z\nat: 2026-01-02 10:11:12.5+02:00\n",
    "Numbers": "a: 1.50\nb: 1.0e+20\nc: -0.0\nd: 0o17\ne: 017\nf: .inf\ng: 1_000\nh: 12:30\n",
    "Nested": "outer:\n  zeta: [a, b]\n  alpha: {x: 1, k: []}\n  empty: {}\n  deep:\n  - - one\n    - two\n  - k: v\n    a: b\n",
    "Words": "why: 'no'\nb: \"true\"\nc: '12'\nd: '2026-01-02'\ne: ''\nf: ~\ng: '- dash'\nh: 'a: b'\ni: 'a #b'\nj: \"it's\"\nk: '='\n",
    "Wide": f"text: {'long words here ' * 20}\nquoted: \"{'it: is wide ' * 20}\"\n{'key ' * 40}x: 1\n",
    "Odd": 'tab: "a\\tb"\nlines: "a\\nb\\n"\nspaced: " x "\nbell: "\\a"\nnbsp: "\\u00a0 x"\nsign: "\\u2028"\nland: \u5c71\nface: "\\U0001F600"\n',
}


def test_the_version_of_a_page_is_python_s_for_every_shape_of_a_header(side):
    async def scenario():
        async with serving():
            await side.write(ANCHOR | {f"Shelf/{name}.md": raw(f"type: insight\n{header}") for name, header in HEADERS.items()})
            assert len(await side.pairs()) == len(HEADERS)
            assert len((await side.same(ASKED))["findings"]) == len(HEADERS)
            for name, header in {"Anchored": "type: insight\na: &x 1\nb: *x\n", "Colonless": "type: insight\nno colon here\n",
                                 "Truthful": "type: insight\nyes: 1\n"}.items():
                await side.write({f"Shelf/{name}.md": raw(header)})
                await side.refused(FULL, "page_unported")
                await side.write({f"Shelf/{name}.md": raw("type: source\n")})
            assert len(await side.pairs()) == len(HEADERS)

    asyncio.run(scenario())
    assert side.told == {"served": 3, "page_unported": 3}


LETTERS = [*"ab c:#-?,[]{}&*!|>'\"%@`~=.0159_\\/", " ", " ", "  ", "\n", "\t", "\u00e9", "\u00a0", "\u2028", "\u0085", "\U0001F600", "words and", "yes", "null",
           "2026-01-02", "1e5", "0x1F", ": ", " #", "- ", " \n", "---", "...", "''", "plane saw adze chisel"]


@pytest.mark.parametrize("side", ["nested"], indirect=True)
def test_generated_headers_give_the_same_versions(side):
    rng = random.Random(23)

    def value(depth: int = 0):
        kind = rng.random()
        if depth < 3 and kind < 0.15:
            return [value(depth + 1) for _ in range(rng.randint(0, 3))]
        if depth < 3 and kind < 0.3:
            return {f"{rng.choice('zyxab')}{at}": value(depth + 1) for at in range(rng.randint(0, 3))}
        if kind < 0.4:
            return rng.choice((1, 0, -7, 1.5, 1e-7, 0.1, True, False, None))
        return "".join(rng.choices(LETTERS, k=rng.choice((0, 1, 2, 3, 5, 9, 25, 70))))

    async def scenario():
        async with serving():
            pages = {f"Shelf/Slip {at}.md": page(f"Slip {at}", against("Anchor"), **{f"{rng.choice('zyxab')}{part}": value() for part in range(5)})
                     for at in range(400)}
            await side.write(ANCHOR | pages)
            assert len(await side.pairs()) == len(pages)

    asyncio.run(scenario())
    assert side.told == {"served": 1}


# --- The pairs that an author opposed --------------------------------------------------------


OWN_RELATIONS = yaml.safe_dump({"schema_version": 1, "extensions": {
    "vault.rusts": {"parent": "contradicts", "description": "One tool rusts another", "direction": "directed", "aliases": ["corrodes"]},
    "vault.oils": {"parent": "relates_to", "description": "One tool oils another", "direction": "directed"},
}}, sort_keys=False)


def test_an_authored_pair_stands_once_whoever_wrote_it(side):
    async def scenario():
        async with serving():
            await side.write({"_Schema/relation-registry.yaml": OWN_RELATIONS})
            pages = {
                "Shelf/Zinc.md": page("Zinc", against("Awl", "Adze")), "Shelf/Awl.md": page("Awl", against("Zinc", "Awl")),
                "Shelf/Adze.md": page("Adze", "# Adze\n\nIt cuts.\n"), "Shelf/Saw's \u00e9.md": page("Saw's \u00e9", against("Adze")),
                "Shelf/Kin.md": page("Kin", against("Awl", relation="supports")), "Shelf/Lost.md": page("Lost", against("No such page")),
                "Shelf/Draft.md": page("Draft", against("Awl"), status="draft"),
                "Shelf/Rust.md": page("Rust", against("Adze", relation="vault.rusts")), "Shelf/Corrode.md": page("Corrode", against("Adze", relation="corrodes")),
                "Shelf/Oil.md": page("Oil", against("Adze", relation="vault.oils")), "Shelf/Core.md": page("Core", against("Adze", relation="core.contradicts")),
            }
            await side.write(pages)
            pairs = await side.pairs()
            assert pairs == sorted(set(pairs)) and ("Awl", "Zinc") in pairs and ("Adze", "Saw's \u00e9") in pairs, pairs
            assert {name for pair in pairs for name in pair}.isdisjoint({"Kin", "Lost", "Draft", "Oil"}), pairs
            assert {("Adze", "Rust"), ("Adze", "Core")} <= set(pairs), pairs
            for limit in (0, 7, 50):
                await side.same({**ASKED, "detail": "actionable", "legacy_sample_limit": limit})
            # A page of the pair stops to hold.
            await side.write({"Shelf/Zinc.md": page("Zinc", against("Awl", "Adze"), status="superseded")})
            assert "Zinc" not in {name for pair in await side.pairs() for name in pair}

    asyncio.run(scenario())
    assert side.told == {"served": 5}


def test_a_page_that_a_replaced_source_took_leaves_its_findings(side):
    async def scenario():
        async with serving():
            await side.write({"Shelf/Old lathe.md": page("Old lathe", "# Old\n", exomem_id=OLD_ID), "Shelf/New lathe.md": page("New lathe", against("Old lathe")),
                              "Shelf/Zinc.md": page("Zinc", against("New lathe"))})
            assert len(await side.pairs()) == 2
            receipts = source_corrections.receipt_root(side.root)
            receipts.mkdir(parents=True, exist_ok=True)
            (receipts / f"{OLD_ID}.json").write_text("{}")
            assert await side.pairs() == [("New lathe", "Zinc")]

    asyncio.run(scenario())
    assert side.told == {"served": 2}


# --- What lies on the disk and in the store --------------------------------------------------


def test_the_corpus_is_the_store_s_and_what_no_page_of_it_owns(side):
    layer = Path(ownership.layer_folders()[0]).name

    async def scenario():
        async with serving():
            await side.write(ANCHOR | {
                "Shelf/Zinc.md": page("Zinc", against("Anchor")), "Shelf/Endless.md": page("Endless", against("Anchor")).rstrip("\n"),
                "Shelf/Empty.md": "", "Shelf/Header.md": "---\ntype: insight\ntitle: Header\n---\n", "Shelf/Open.md": "---\ntype: insight\n",
                "Shelf/Shout.md": page("Shout", against("ANCHOR")), "Shelf/Cafe\u0301.md": page("Cafe\u0301", against("Anchor")),
                "Shelf/Accent.md": page("Accent", against("Caf\u00e9")),
            })
            pairs = await side.pairs()
            assert {"Zinc", "Endless"} <= {name for pair in pairs for name in pair}, pairs
            managed = side.root / side.managed
            for rel, text in {f"{layer}/Loose.md": page("Loose", against("Anchor")).encode(), "Shelf/.hidden/Dot.md": page("Dot", "x").encode(),
                              "Shelf/Beside.md": page("Beside", against("Anchor")).encode(), "Shelf/.hidden/Bytes.md": b"\xff"}.items():
                (managed / rel).parent.mkdir(parents=True, exist_ok=True)
                (managed / rel).write_bytes(text)
            assert await side.pairs() == pairs
            # The store decides a page whose file differs or is gone.
            (managed / "Shelf/Zinc.md").write_text(page("Zinc", "edited", status="draft"))
            (managed / "Shelf/Endless.md").unlink()
            assert await side.pairs() == pairs

    asyncio.run(scenario())
    assert side.told == {"served": 3}


def test_a_link_beside_the_store_is_no_page(side):
    """Neither walk follows a link or takes a file that has a second name."""
    async def scenario():
        async with serving():
            await side.write(ANCHOR | {"Shelf/Zinc.md": page("Zinc", against("Anchor"))})
            hidden = side.root / side.managed / "Shelf/.hidden"
            hidden.mkdir()
            # Either would hand the audit back if the engine read it.
            (hidden / "Dot.md").write_text(raw("type: insight\na: &x 1\n"))
            await side.refused(FULL, "page_unported")
            os.link(hidden / "Dot.md", hidden / "Twin.md")
            await side.same(FULL)
            (hidden / "Twin.md").unlink()
            (hidden / "Dot.md").rename(side.root.parent / "Outside.md")
            (hidden / "Dot.md").symlink_to(side.root.parent / "Outside.md")
            (hidden / "Folder").symlink_to(side.root.parent)
            await side.same(FULL)

    asyncio.run(scenario())
    assert side.told == {"served": 2, "page_unported": 1}


# --- The pairs whose vectors lie close -------------------------------------------------------


def near(title: str, *chunks: str, body: str = "", **front) -> str:
    """A page whose passages have these vectors."""
    return page(title, "\n\n".join(chunks) + body, **front)


@pytest.fixture
def band(monkeypatch):
    """A band between numbers that single precision holds."""
    monkeypatch.setenv("EVERMATTER_CONTRADICTION_FLOOR", "0.5")
    monkeypatch.setenv("EVERMATTER_DUP_THRESHOLD", "0.875")


#: An engine that may keep the rows of the vectors in memory. The others here may not, and refuse a sweep.
roomy = pytest.mark.parametrize("engine", [1 << 30], indirect=True)


def cosines(reply: dict) -> dict[tuple[str, ...], float]:
    return {tuple(Path(path).stem for path in finding["paths"]): finding["meta"]["cosine"]
            for finding in reply["findings"] if "cosine" in finding.get("meta", {})}


@roomy
def test_a_pair_is_near_from_the_lower_edge_up_to_the_upper(meaning, band, monkeypatch):
    side = meaning

    async def scenario():
        async with serving():
            edges = {"Below": 2047, "Floor": 2048, "Middle": 3000, "Top": 3583, "Ceiling": 3584, "Copy": 4096}
            await side.write({"Shelf/Anchor.md": near("Anchor", "v0x4096")})
            assert cosines(await side.same(FULL)) == {}, "one page alone"
            # Each stands on a place of its own beside the anchor's, so no two of them are near.
            await side.write({f"Shelf/{name}.md": near(name, f"v{at + 2}x4096") for at, name in enumerate(edges)})
            assert cosines(await side.same(FULL)) == {}
            before = {}
            for name, parts in edges.items():
                await side.write(before | {f"Shelf/{name}.md": near(name, f"v0x{parts}")})
                found = cosines(await side.same(FULL))
                inside = {name: round(parts / 4096, 4)} if name in ("Floor", "Middle", "Top") else {}
                assert {(set(pair) - {"Anchor"}).pop(): score for pair, score in found.items()} == inside
                before = {f"Shelf/{name}.md": near(name, "v9x1")}
            await side.write(before)
            for floor, ceiling in ((0.875, 0.5), (0.5, 0.5)):
                monkeypatch.setenv("EVERMATTER_CONTRADICTION_FLOOR", str(floor))
                monkeypatch.setenv("EVERMATTER_DUP_THRESHOLD", str(ceiling))
                assert cosines(await side.same(FULL)) == {}, "crossed edges"

    asyncio.run(scenario())
    assert side.told == {"served": 10}


#: Two chunks of each of two pages, and the pair's score as the numbers it is a product of.
GRIDS = {
    # Seen from the second page, its first chunk is a copy, which hides what that chunk has with the other one. Seen
    # from the first page, the same product is the best of its second chunk, and counts.
    "one copy with a neighbour": (("v0x4096", "v0x2048 v1x3546"), ("v0x3891 v1x1000", "v2x4096"), (2048 * 3891 + 3546 * 1000) / PARTS**2),
    # Two products lie in the band, and each stands beside a copy whichever page one looks from.
    "each chunk a copy": (("v0x4096", "v0x2048 v1x3546"), ("v0x4000 v1x500", "v0x2048 v1x3546"), None),
    "a copy apart": (("v0x4096", "v1x4096"), ("v0x3891", "v1x2458"), 2458 / PARTS),
    "a copy alone": (("v0x4096", "v1x4096"), ("v0x3891", "v2x4096"), None),
    "the best of two": (("v0x4096", "v1x4096"), ("v0x2458", "v1x2867"), 2867 / PARTS),
}


@roomy
@pytest.mark.parametrize("grid", GRIDS)
@pytest.mark.parametrize("meaning", ["nested"], indirect=True)
def test_a_copy_hides_a_lower_score_of_its_own_chunk_alone(meaning, band, grid):
    side = meaning
    first, second, score = GRIDS[grid]

    async def scenario():
        async with serving():
            # Either page can be the one whose path comes first.
            for one, other in ((first, second), (second, first)):
                await side.write({"Shelf/Awl.md": near("Awl", *one), "Shelf/Zinc.md": near("Zinc", *other)})
                assert cosines(await side.same(FULL)) == ({} if score is None else {("Awl", "Zinc"): round(score, 4)})

    asyncio.run(scenario())
    assert side.told == {"served": 2}


@roomy
def test_the_queue_is_ordered_and_cut_as_python_s_is(meaning, band, monkeypatch):
    side = meaning
    # The families of each pair, and the score. A home is one project, folded, whatever its letters.
    pairs = {
        "Zinc": (3000, {"project": "Forge"}, {"projects": ["forge"]}), "Yew": (2100, {"project": "Forge"}, {"project": "Quay"}),
        "Xylem": (3500, {"project": "Forge"}, {"project": "  FORGE "}), "Wax": (2500, {}, {}), "Vise": (2500, {"project": "Quay"}, {}),
        "Urn": (3200, {"projects": ["Forge", "Quay"]}, {"projects": ["Forge", "Quay"]}), "Teak": (2500, {"project": ["Quay"], "projects": ["Forge"]}, {"project": "quay"}),
        "Saw": (2300, {"project": 7}, {"project": "7"}),
    }

    async def scenario():
        async with serving():
            pages = {}
            for at, (name, (parts, one, other)) in enumerate(pairs.items()):
                pages[f"Shelf/{name} a.md"] = near(f"{name} a", f"v{at}x4096", **one)
                pages[f"Shelf/{name} b.md"] = near(f"{name} b", f"v{at}x{parts}", **other)
            await side.write(pages)
            order = [pair[0][:-2] for pair in await side.pairs()]
            assert order == ["Urn", "Vise", "Wax", "Yew", "Xylem", "Zinc", "Teak", "Saw"], order
            for cap in ("1", "3", "7", "8", "0", "-2", "none"):
                monkeypatch.setenv("EVERMATTER_CONTRADICTION_TOP_N", cap)
                reply = await side.same(FULL)
                await side.same(ASKED)
                rest = [finding["meta"] for finding in reply["findings"] if "paths" not in finding]
                shown = {"1": 1, "3": 3, "7": 7}.get(cap)
                assert rest == ([{"truncated": 8 - shown, "shown": shown, "total": 8}] if shown else []), (cap, rest)
                # The pages of the pairs that are only counted have a record too.
                assert side.records == {side.path(rel) for rel in pages}
            # An authored pair comes first, is not cut and stands once.
            await side.write({"Shelf/Yew a.md": near("Yew a", "v1x4096", body="\n\n## Relations\n\n- contradicts [[Yew b]]\n", project="Forge")})
            monkeypatch.setenv("EVERMATTER_CONTRADICTION_TOP_N", "2")
            reply = await side.same(FULL)
            assert [finding.get("meta", {}).get("provenance") for finding in reply["findings"]] == ["asserted", "proximity", "proximity", None]
            assert reply["findings"][-1]["meta"]["total"] == 7

    asyncio.run(scenario())
    assert side.told == {"served": 16}


def used(folder: Path, today: dt.date, pages: dict[str, list[int]]) -> None:
    """A log that names each page as read so many days ago."""
    folder.mkdir(exist_ok=True)
    rows = [{"ts": f"{today - dt.timedelta(days=days)}T10:00:00", "read_path": path} for path, ago in pages.items() for days in ago]
    (folder / "reads.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows))


@roomy
def test_a_near_page_that_was_replaced_leaves_the_queue_and_still_counts(meaning, band, monkeypatch):
    side = meaning

    async def scenario():
        async with serving():
            # The replaced page comes first in one pair and second in the other.
            await side.write({"Shelf/Awl.md": near("Awl", "v0x4096"), "Shelf/Bit.md": near("Bit", "v0x3500", exomem_id=OLD_ID),
                              "Shelf/Cog.md": near("Cog", "v0x3000")})
            assert await side.pairs() == [("Awl", "Bit"), ("Awl", "Cog"), ("Bit", "Cog")]
            receipts = source_corrections.receipt_root(side.root)
            receipts.mkdir(parents=True, exist_ok=True)
            (receipts / f"{OLD_ID}.json").write_text("{}")
            assert await side.pairs() == [("Awl", "Cog")]
            monkeypatch.setenv("EVERMATTER_CONTRADICTION_TOP_N", "1")
            [rest] = (await side.same(FULL))["findings"]
            assert rest["meta"] == {"truncated": 2, "shown": 1, "total": 3}

    asyncio.run(scenario())
    assert side.told == {"served": 3}


@roomy
def test_a_page_of_many_pairs_keeps_their_order_in_both_forms(meaning, band):
    side = meaning

    async def scenario():
        async with serving():
            await side.write({"Shelf/Awl.md": near("Awl", "v0x4096")} | {
                f"Shelf/{name}.md": near(name, f"v0x{parts}") for name, parts in (("Zinc", 3000), ("Bit", 2100), ("Yew", 3500), ("Cog", 2600))})
            order = await side.pairs()
            assert [pair for pair in order if pair[0] == "Awl"] == [("Awl", "Yew"), ("Awl", "Zinc"), ("Awl", "Cog"), ("Awl", "Bit")]
            assert await side.pairs(ASKED) == sorted(order, key=lambda pair: pair[0])
            assert order != sorted(order, key=lambda pair: pair[0])

    asyncio.run(scenario())
    assert side.told == {"served": 2}


@roomy
def test_the_review_of_the_pairs_tells_how_many_the_cap_left_out(meaning, band, monkeypatch):
    side = meaning

    def engine_s(args: dict) -> read_engine_client.EngineReply:
        for _ in range(300):
            request = side.frame()
            request["state"] |= json.loads(json.dumps(sent(side.root, args["mode"])))
            reply = side.engine.request("review", args, **request)
            if reply.reason != "warming":
                return reply
            time.sleep(0.05)
        raise AssertionError("the engine did not load what it keeps")

    async def reviewed(**more) -> dict:
        args = {"mode": "contradiction", **more}
        # Python stamps what it shows for the first time, which the engine leaves to it.
        for _ in range(2):
            oracle = json.dumps(await asyncio.to_thread(lambda: commands.op_review_memory(side.root, **args)), ensure_ascii=False)
        served = await asyncio.to_thread(engine_s, args)
        assert (served.status, served.reason) == ("served", None), (args, served)
        assert json.dumps(served.reply, ensure_ascii=False, indent=1) == json.dumps(json.loads(oracle), ensure_ascii=False, indent=1), args
        assert {side.path(f"Shelf/{name}.md") for name in ("Awl", "Bit", "Cog", "Dibber")} <= {record["path"] for record in served.records}
        return json.loads(oracle)

    async def scenario():
        async with serving():
            await side.write({f"Shelf/{name}.md": near(name, f"v0x{parts}", **({"exomem_id": OLD_ID} if name == "Dibber" else {}))
                              for name, parts in (("Awl", 4096), ("Bit", 3500), ("Cog", 3000), ("Dibber", 2900))})
            whole = await reviewed()
            assert (whole["total"], whole["upstream_truncated"], whole["note"]) == (3, 0, None) and all(reason["pair_ref"] for item in whole["items"] for reason in item["reasons"]), whole
            monkeypatch.setenv("EVERMATTER_CONTRADICTION_TOP_N", "4")
            for more, words in (({}, ("Showing all ", "(+2 ")), ({"limit": 1}, ("Showing top 1 of ", " (+2 ")), ({"state": "dismissed"}, ("Showing all 0 ", "(+2 "))):
                cut = await reviewed(**more)
                assert cut["upstream_truncated"] == 2 and all(word in cut["note"] for word in words), cut["note"]
            ledger = review_state.ReviewStateStore(side.root)
            for disposition, left_out in (("quiet", 2), ("off", 0)):
                ledger.set_disposition("corpus_contradictions", disposition, why="deferred: not now")
                assert (await reviewed())["upstream_truncated"] == left_out
            assert (await reviewed(state="all"))["upstream_truncated"] == 2

    asyncio.run(scenario())


@roomy
def test_a_call_with_a_budget_says_what_it_completed(meaning, band):
    side = meaning

    async def scenario():
        async with serving():
            await side.write({"Shelf/Awl.md": near("Awl", "v0x4096"), "Shelf/Bit.md": near("Bit", "v0x3000")})
            token = request_budget.set_current(request_budget.RequestBudget(seconds=60))
            try:
                for args in (ASKED, FULL):
                    reply = await side.same(args)
                    assert reply["metadata"]["coverage"]["complete"] is True and reply["findings"]
            finally:
                request_budget.reset_current(token)

    asyncio.run(scenario())
    assert side.told == {"served": 2}


@roomy
def test_an_audit_with_checks_of_other_groups_is_python_s(meaning, band):
    """The findings of each check come in the order of Python's stages, whatever the order of the names."""
    side = meaning
    names = ["index_drift", "corpus_contradictions", "bridge_review", "unfinished_experiments", "corpus_contradictions"]

    async def scenario():
        async with serving():
            await side.write({"Shelf/Awl.md": near("Awl", "v0x4096"), "Shelf/Bit.md": near("Bit", "v0x3000"),
                              "Shelf/Try.md": near("Try", "v1x4096", type="experiment", status="running", started="2020-01-02", duration="1 week")})
            for detail in ("full", "actionable"):
                reply = await side.same({"categories": names, "detail": detail})
                assert reply["summary"].get("corpus_contradictions") == 1, reply
                assert reply["summary"].get("unfinished_experiments") == 1, reply

    asyncio.run(scenario())
    assert side.told == {"served": 2}


@roomy
def test_a_page_in_use_sinks_in_the_queue(meaning, band, tmp_path, monkeypatch):
    side = meaning
    logs = tmp_path / "use"
    logs.mkdir()
    monkeypatch.setattr(audit, "_RELEVANCE_LOGS_DIR", logs)

    async def scenario():
        async with serving():
            pages = {}
            for at, name in enumerate(("Awl", "Bit", "Cog", "Dye")):
                pages[f"Shelf/{name} a.md"] = near(f"{name} a", f"v{at}x4096")
                pages[f"Shelf/{name} b.md"] = near(f"{name} b", f"v{at}x{3000 - 100 * at}")
            await side.write(pages)
            whole = await side.same(FULL)
            monkeypatch.delenv("EVERMATTER_DISABLE_RELEVANCE_CHECK", raising=False)
            assert audit._stale_access_events() is None
            assert await side.same(FULL) == whole, "no log"
            used(logs, dt.date.today(), {"Elsewhere/Other": [3]})
            assert audit._stale_access_events() is not None
            assert await side.same(FULL) == whole, "a log without a hit"
            both = lambda name, *ago: {side.path(f"Shelf/{name} {end}.md"): list(ago) for end in "ab"}  # noqa: E731
            used(logs, dt.date.today(), both("Awl", 1, 2, 3) | both("Bit", 40, 400) | {side.path("Shelf/Cog a.md"): [1]})
            reply = await side.same(FULL)
            order = [Path(finding["path"]).stem[:3] for finding in reply["findings"]]
            assert order == ["Cog", "Dye", "Bit", "Awl"], order
            assert [finding["meta"]["dormancy"] < 1 for finding in reply["findings"]] == [False, False, True, True]
            for name, value in (("EVERMATTER_STALE_DECAY", "0.37"), ("EVERMATTER_CONTRADICTION_W_DORMANCY", "-0.25"), ("EVERMATTER_STALE_W_READ", "2.5")):
                monkeypatch.setenv(name, value)
                await side.same(FULL)
            monkeypatch.setenv("EVERMATTER_STALE_W_READ", "-1")
            # Python has no logarithm of such a sum.
            await side.refused(FULL, "args_unported")

    asyncio.run(scenario())
    assert side.told == {"served": 7, "args_unported": 1}


@roomy
def test_the_rows_follow_every_write(meaning, band):
    side = meaning

    async def scenario():
        async with serving() as client:
            await side.opened(client)
            await side.write({"Shelf/Awl.md": near("Awl", "v0x4096"), "Shelf/Bit.md": near("Bit", "v0x3000"), "Shelf/Cog.md": near("Cog", "v1x3000")})
            assert await side.pairs() == [("Awl", "Bit")]
            await side.write({"Shelf/Cog.md": near("Cog", "v0x2900")})
            assert await side.pairs() == [("Awl", "Bit"), ("Awl", "Cog"), ("Bit", "Cog")]
            await side.write({"Shelf/Dye.md": near("Dye", "v0x2900")})
            assert len(await side.pairs()) == 6
            # The rows of a deleted page can still be there, and no longer count.
            await side.delete("Shelf/Awl.md")
            assert "Awl" not in {name for pair in await side.pairs() for name in pair}
            await embedded(side.root)
            assert "Awl" not in {name for pair in await side.pairs() for name in pair}
            # A page that waits for its vectors.
            await side.write({"Shelf/Bit.md": near("Bit", f"v0x4096 {WAITING}")}, wait=False)
            await side.refused(FULL, "vectors_behind")
            await side.write({"Shelf/Bit.md": near("Bit", f"v0x4096 {WAITING}", type="source")}, wait=False)
            assert "Bit" not in {name for pair in await side.pairs() for name in pair}

    asyncio.run(scenario())
    assert side.told == {"served": 6, "vectors_behind": 1}


@roomy
def test_scores_of_any_numbers_are_python_s_or_refused(meaning, monkeypatch):
    side = meaning
    rng = np.random.default_rng(5)
    monkeypatch.setenv("EVERMATTER_CONTRADICTION_FLOOR", "0.55")
    monkeypatch.setenv("EVERMATTER_DUP_THRESHOLD", "0.9")

    def passages(count: int) -> list[str]:
        rows = base + rng.standard_normal((count, 32)) * 0.6
        rows /= np.linalg.norm(rows, axis=1, keepdims=True)
        return [" ".join(f"v{place}x{value * PARTS:.6f}" for place, value in enumerate(row)) for row in rows]

    async def scenario():
        async with serving():
            nonlocal base
            for _ in range(4):
                base = rng.standard_normal(32)
                await side.write({f"Shelf/Slip {at}.md": near(f"Slip {at}", *passages(1 + at % 3)) for at in range(9)})
                for cap in ("40", "3", "1", "0"):
                    monkeypatch.setenv("EVERMATTER_CONTRADICTION_TOP_N", cap)
                    reply = await side.same(FULL, refusals=("vector_lane",))
                    found.append(len(reply["findings"]) if reply else 0)

    base, found = np.zeros(32), []
    asyncio.run(scenario())
    assert side.told["served"] >= 6 and sum(found) > 10, (side.told, found)


def test_python_s_product_lies_within_the_bound_of_the_exact_one():
    """The bound that `sweep.rs` takes, held against numpy at full precision, for the widths of the shipped models."""
    rng = np.random.default_rng(9)
    differed = 0
    for width in (32, 768, 1024):
        rows = rng.standard_normal((40, width)).astype(np.float32)
        rows /= np.linalg.norm(rows, axis=1, keepdims=True)
        whole = rows @ rows.T
        for one, other in ((int(a), int(b)) for a, b in rng.integers(0, 40, (60, 2))):
            products = [Fraction(float(x)) * Fraction(float(y)) for x, y in zip(rows[one], rows[other], strict=True)]
            exact, sizes = sum(products), sum(map(abs, products))
            bound = Fraction(width, 2**24) / (1 - Fraction(width, 2**24)) * sizes
            for score in (whole[one, other], rows[one] @ rows[other], (rows[one:one + 1] @ rows[other:other + 1].T)[0, 0]):
                assert abs(Fraction(float(score)) - exact) <= bound
                differed += Fraction(float(score)) != exact
    assert differed > 300


# --- What changes while the engine reads, and what it leaves to Python -----------------------


@roomy
@pytest.mark.parametrize("rule", ["access", "governance"])
def test_a_rule_that_comes_during_the_call_leaves_it_to_python(meaning, band, engine, rule):  # noqa: F811
    """The engine is stopped where it lists the receipts of the corrections, which it does after the sweep."""
    side = meaning

    async def scenario():
        async with serving():
            await side.write({"Shelf/Awl.md": near("Awl", "v0x4096"), "Shelf/Bit.md": near("Bit", "v0x3000")})
            receipts = source_corrections.receipt_root(side.root)
            receipts.mkdir(parents=True, exist_ok=True)
            # A long listing leaves the time to stop the engine in it.
            for at in range(20_000):
                (receipts / f"note {at}.txt").touch()
            rules = access.access_config_path(side.root) if rule == "access" else (
                policy.governance_root(side.root) / "rules" / "shelf.yaml")
            assert await side.pairs() == [("Awl", "Bit")]
            for _ in range(20):
                # The listing is kept while the folder does not change.
                (receipts / "note 0.txt").rename(receipts / "note.txt")
                (receipts / "note.txt").rename(receipts / "note 0.txt")
                frame = await asyncio.to_thread(side.frame)
                with held_at(receipts, engine[0]) as reached:
                    asking = asyncio.create_task(asyncio.to_thread(side.engine.request, "audit", FULL, **frame))
                    during = await asyncio.to_thread(reached)
                    if during:
                        rules.parent.mkdir(parents=True, exist_ok=True)
                        rules.write_text("readonly:\n  - Shelf/\n" if rule == "access" else "excluded:\n  - Shelf/\n")
                served = await asking
                if during:
                    break
            assert during and (served.status, served.reason) == ("not_served", "governance"), served

    asyncio.run(scenario())
    assert side.told == {"served": 1}


def test_a_read_only_folder_stays_with_python(side):
    async def scenario():
        async with serving():
            await side.write(ANCHOR | {"Shelf/Zinc.md": page("Zinc", against("Anchor"))})
            assert await side.pairs() == [("Anchor", "Zinc")]
            access.access_config_path(side.root).write_text("readonly:\n  - Shelf/\n")
            assert json.loads(await asyncio.to_thread(side.python, FULL))["findings"] == []
            await side.refused(FULL, "governance")

    asyncio.run(scenario())


@pytest.mark.parametrize("side", ["root"], indirect=True)
def test_a_page_back_in_the_folder_that_the_vault_left_stays_with_python(side):
    def moved(state: dict) -> dict:
        common = state["audit"]["common"]
        return {**state, "audit": {**state["audit"], "common": {**common, "corpus": {**common["corpus"], "former": "old base"}}}}

    async def scenario():
        async with serving():
            await side.write(ANCHOR | {"Shelf/Zinc.md": page("Zinc", against("Anchor"))})
            assert await side.pairs() == [("Anchor", "Zinc")]
            await side.write({"Old Base/Sources/Back.md": page("Back", against("Anchor"))})
            await side.refused(FULL, "vault_layout", state=moved)

    asyncio.run(scenario())


def test_a_file_on_another_mount_stays_with_python(side, engine, runtime_dir, tmp_path):  # noqa: F811
    """A second engine runs where a folder of the vault is a real bind mount, which the test's own processes do not see."""
    enter = ["unshare", "-Urm"]
    try:
        able = subprocess.run([*enter, "true"], capture_output=True, timeout=30, check=False).returncode == 0
    except FileNotFoundError:
        able = False
    if not able:
        pytest.skip("this machine lets no test make a mount of its own (`unshare -Urm`)")

    async def scenario():
        async with serving():
            await side.write(ANCHOR | {"Shelf/Zinc.md": page("Zinc", against("Anchor"))})
            hung = side.root / side.managed / "Shelf/.hung"
            hung.mkdir()
            elsewhere = tmp_path / "elsewhere"
            elsewhere.mkdir()
            (elsewhere / "Loose.md").write_text(page("Loose", "x"))
            await side.same(FULL)
            address = runtime_dir / "mounted.sock"
            started = [engine[0].args[0], "--socket", address, "--memory-grant-bytes", "1", "--watch-stdin"]
            process = subprocess.Popen(
                [*enter, "sh", "-ec", 'mount --bind "$1" "$2"; shift 2; exec "$@"', "sh", elsewhere, hung, *started],
                stdin=subprocess.PIPE)
            try:
                ends = time.monotonic() + 60
                while not address.exists():
                    assert process.poll() is None and time.monotonic() < ends, "the engine did not start"
                    await asyncio.sleep(0.01)
                side.engine = read_engine_client.ReadEngineClient(address, **PATIENT)
                side.engine.reopen_store(1)
                await side.refused(FULL, "vault_layout")
            finally:
                process.stdin.close()
                process.wait(timeout=60)

    asyncio.run(scenario())
    assert side.told == {"served": 1, "vault_layout": 1}


@pytest.mark.parametrize("meaning", ["root"], indirect=True)
def test_an_engine_without_room_for_the_rows_leaves_the_sweep_to_python(meaning, band):
    side = meaning

    async def scenario():
        async with serving():
            await side.write({"Shelf/Awl.md": near("Awl", "v0x4096"), "Shelf/Bit.md": near("Bit", "v0x3000")})
            await side.refused(FULL, "memory_grant")

    asyncio.run(scenario())


@roomy
def test_every_other_audit_and_caller_stays_with_python(meaning, band, monkeypatch):
    side = meaning

    async def scenario():
        async with serving():
            await side.write({"Shelf/Awl.md": near("Awl", "v0x4096"), "Shelf/Bit.md": near("Bit", "v0x3000")})
            assert await side.pairs() == [("Awl", "Bit")]
            for args in ({}, {"categories": None}, {"categories": []}, {"categories": ["orphans"]}, {"categories": "corpus_contradictions"},
                         {"categories": ["corpus_contradictions", "orphans"]}, {**ASKED, "unknown": 1},
                         {**ASKED, "detail": "Full"}, {**ASKED, "detail": None}, {**ASKED, "legacy_sample_limit": -1},
                         {**ASKED, "legacy_sample_limit": 51}, {**ASKED, "legacy_sample_limit": True}, {**ASKED, "legacy_sample_limit": 2.0},
                         {**ASKED, "legacy_sample_limit": None}):
                await side.refused(args, "args_unported")
            who = lambda **change: lambda principal: {**principal, **change}  # noqa: E731
            await side.refused(FULL, "not_owner", principal=who(is_owner=False))
            await side.refused(FULL, "connector_boundary", principal=who(unrestricted=False))
            held = lambda name, part, **change: lambda state: {  # noqa: E731
                **state, name: {**state[name], part: {**state[name][part], **change}}}
            await side.refused(FULL, "governance", state=held("read", "vault", policy_empty=False))
            await side.refused(FULL, "file_mode", state=held("read", "vault", store_mode=False))
            await side.refused(FULL, "vault_layout", state=held("read", "vault", layout="unmanaged"))
            await side.refused(FULL, "deadline", budget_ms=lambda _budget: 1)
            for part in ("audit", "search"):
                await side.refused(FULL, "bad_frame", state=lambda state, part=part: {name: kept for name, kept in state.items() if name != part})
            await side.refused(FULL, "bad_frame", state=held("audit", "common", today="2020-01-01"))
            await side.refused(FULL, "vector_lane", state=lambda state: {**state, "search": {**state["search"], "vectors": None}})
            monkeypatch.setenv("EVERMATTER_SENSING", "on")
            await side.refused(FULL, "surface")
            monkeypatch.delenv("EVERMATTER_SENSING")
            assert await side.pairs() == [("Awl", "Bit")]

    asyncio.run(scenario())
    assert side.told["served"] == 2


@roomy
@pytest.mark.parametrize("meaning", ["nested"], indirect=True)
def test_the_drawn_requests_are_the_same_for_a_seed_and_are_answered(meaning, band):
    side = meaning

    async def scenario():
        async with serving():
            await side.write({"Shelf/Awl.md": near("Awl", "v0x4096"), "Shelf/Bit.md": near("Bit", "v0x3000", body="\n\n## Relations\n\n- contradicts [[Awl]]\n"),
                              "Shelf/Cog.md": near("Cog", "v0x3500")})
            store = connection.store_path(side.root)
            drawn = list(drawn_contradictions.draw(random.Random(3), side.root, store))
            assert drawn == list(drawn_contradictions.draw(random.Random(3), side.root, store))
            assert drawn != list(drawn_contradictions.draw(random.Random(4), side.root, store))
            assert len({json.dumps(args) for args in drawn}) == len(drawn) == 105
            words = json.dumps(drawn)
            assert not any(name in words for name in ("Awl", "Bit", "Cog", "Shelf", str(side.root)))
            for args in drawn:
                assert (await side.same(args))["findings"]

    asyncio.run(scenario())
    assert side.told == {"served": 105}

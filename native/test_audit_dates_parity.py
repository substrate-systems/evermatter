"""Compare the engine's audit of dates and open questions with Python's.

Python is the oracle: ``commands.op_audit`` on the same vault. A reply must be the same text, with the keys in Python's
order at every depth. Every case that the engine leaves to Python names the reason, and each test counts what the engine
served, so a test that compares nothing fails.
"""

from __future__ import annotations

import asyncio
import datetime
import hashlib
import io
import json
import os
import random
import subprocess
import sys
import time
from contextlib import nullcontext
from pathlib import Path

import pytest

REPOSITORY = Path(__file__).resolve().parents[1]
for entry in (REPOSITORY, REPOSITORY / "native", REPOSITORY / "tests"):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

import conftest  # noqa: E402
from test_read_page_parity import (  # noqa: E402
    PATIENT,
    built_engine,  # noqa: F401
    coordinator_url,  # noqa: F401
    engine,  # noqa: F401
    owner_frame,
    release,  # noqa: F401
    runtime_dir,  # noqa: F401
    store_vault,
    underived,
)
from test_review_parity import LAYOUTS, OLD_ID, Side, held_at  # noqa: E402
from test_search_parity import serving  # noqa: E402

from evermatter import (  # noqa: E402
    access,
    commands,
    extraction_parts,
    init,
    read_engine_audit_state,
    read_engine_client,
    request_budget,
    source_corrections,
    vault,
)
from evermatter.collection_store import ownership  # noqa: E402
from evermatter.governance import policy  # noqa: E402
from evermatter.vault_store import derivation  # noqa: E402
from evermatter.vault_store import media as store_media  # noqa: E402

pytestmark = pytest.mark.timeout(400)

# As in `test_review_parity`: held by the module, the shared fixtures isolate its tests with and without `-p conftest`.
for _name, _held in vars(conftest).items():
    if isinstance(_held, type(conftest._isolate_state_root)):
        globals().setdefault(_name, _held)

EXPERIMENTS = "unfinished_experiments"


class Audit(Side):
    """One vault with the engine open on it, and the two answers to an audit."""

    mode = "audit"
    #: The read budget of the call in seconds, or None for a call without one.
    seconds: float | None = None

    async def write(self, pages: dict) -> None:
        """Bytes that are no text arrive as a stream, as a preserved file does, for a page that is not there yet."""
        def stream(rel: str, raw: bytes) -> vault.PlannedWrite:
            held = vault.PreparedBinaryContent(io.BytesIO(raw), len(raw), hashlib.sha256(raw).hexdigest())
            return vault.PlannedWrite(path=self.root / self.path(rel), content=held, create_only=True, expected_hash=vault.MISSING_CONTENT_HASH)

        raw = [stream(rel, text) for rel, text in pages.items() if isinstance(text, bytes)]
        if raw:
            await asyncio.to_thread(store_media.on_store_thread, self.root, lambda: vault.batch_atomic_write(raw, vault_root=self.root))
        await super().write({rel: text for rel, text in pages.items() if isinstance(text, str)})

    def budget(self):
        return nullcontext() if self.seconds is None else request_budget.window(self.seconds)

    def python(self, args: dict) -> str:
        with self.budget():
            return json.dumps(commands.op_audit(self.root, **args), ensure_ascii=False)

    def frame(self, categories: object = None) -> dict:
        frame = owner_frame(self.root)
        with self.budget():
            frame["state"]["audit"] = read_engine_audit_state.audit_frame_state(
                self.root, categories if isinstance(categories, list) else None)
        return frame

    def ask(self, args: dict, **frame) -> read_engine_client.EngineReply:
        request = self.frame(args.get("categories"))
        for name, change in frame.items():
            request[name] = change(request[name])
        return self.engine.request("audit", args, **request)

    async def found(self, *categories: str) -> list[str]:
        """The pages of the findings, in the report's own order, after both details gave Python's reply."""
        reply = await self.same({"categories": list(categories), "detail": "full"})
        shown = await self.same({"categories": list(categories)})
        # A record for each page that a finding names: the door takes the reply back by them.
        served = await asyncio.to_thread(self.ask, {"categories": list(categories)})
        assert {record["path"] for record in served.records} >= {finding["path"] for finding in shown["findings"]}
        return [finding["path"].removeprefix(self.managed) for finding in reply["findings"]]


@pytest.fixture(params=list(LAYOUTS))
def side(request, tmp_path, monkeypatch, coordinator_url, engine):  # noqa: F811
    monkeypatch.setattr(init, "NEW_VAULT_LAYOUT", init.Layout(request.param))
    monkeypatch.setenv("EVERMATTER_DISABLE_EMBEDDINGS", "1")
    engine_client = read_engine_client.ReadEngineClient(engine[1], **PATIENT)
    engine_client.reopen_store(1)
    with store_vault(tmp_path, monkeypatch, coordinator_url) as root:
        yield Audit(root, engine_client, LAYOUTS[request.param])


def ago(days: int) -> str:
    return (datetime.date.today() - datetime.timedelta(days=days)).isoformat()


def header(text: str, body: str = "# Bench\n\nOak.\n") -> str:
    return f"---\n{text}\n---\n\n{body}"


def trial(started: str, duration: str, *more: str) -> str:
    return header("\n".join(["type: experiment", "title: Glue trial", f"started: {started}", f"duration: {duration}", *more]))


# --- Trials ----------------------------------------------------------------------------------


def test_the_engine_finds_the_trials_that_are_over_exactly_as_python_does(side):
    async def scenario():
        async with serving():
            await side.write({"Notes/Plain.md": header("type: insight\ntitle: Plain", "Nothing is tried here.\n")})
            assert await side.found(EXPERIMENTS) == []
            await side.write({
                # The edge itself is inside the window.
                "Notes/Zinc day after.md": trial(ago(31), "30"), "Notes/Edge.md": trial(ago(30), "30"),
                "Notes/Day before.md": trial(ago(29), "30"),
                "Notes/Willow.md": trial(ago(90), "2 weeks"), "Notes/Alder.md": trial(ago(90), "3"),
                "Notes/Oldest.md": trial(ago(400), '"1 Year"', "status: concluded"),
                "Notes/Told.md": trial(ago(90), "3", "outcome: held"), "Notes/Blank.md": trial(ago(80), "3", 'outcome: "  "'),
                "Notes/Zero.md": trial(ago(79), "3", "outcome: 0"), "Notes/No.md": trial(ago(78), "3", "outcome: false"),
                "Notes/List.md": trial(ago(77), "3", "outcome: []"), "Notes/True.md": trial(ago(76), "3", "outcome: true"),
                "Notes/Open.md": trial(ago(90), "ongoing"), "Notes/Never.md": trial("soon", "3"),
                "Notes/Undated.md": header("type: experiment\nduration: 3"), "Notes/Endless.md": header(f"type: experiment\nstarted: {ago(9)}"),
                "Notes/Ahead.md": trial(ago(-3), "0"), "Notes/Spelled.md": trial(ago(75), "3").replace("experiment", "' ExperiMENT '"),
                "Notes/Other.md": trial(ago(75), "3").replace("experiment", "insight"),
                "Notes/Unknown.md": trial(ago(75), "3").replace("experiment", "tasting"),
                "Notes/Untyped.md": trial(ago(75), "3").replace("experiment", "0"),
                "Notes/index.md": trial(ago(75), "3"), "Notes/log.md": trial(ago(75), "3"), "Notes/Second/Index.md": trial(ago(74), "3"),
                "Sources/Kept.md": trial(ago(75), "3"), "Evidence/Kept.md": trial(ago(75), "3"),
                "Notes/Sources/Kept.md": trial(ago(73), "3"),
            })
            assert await side.found(EXPERIMENTS) == [
                "Notes/Oldest.md", "Notes/Alder.md", "Notes/Willow.md", "Notes/Blank.md", "Notes/Zero.md", "Notes/No.md",
                "Notes/List.md", "Notes/Spelled.md", "Notes/Second/Index.md", "Notes/Sources/Kept.md", "Notes/Zinc day after.md"]

    asyncio.run(scenario())
    assert side.told == {"served": 4}


def test_a_status_takes_a_trial_out_as_python_does(side):
    statuses = {
        "Live": "active", "Archived": "archived", "Shelved": "Archived ", "Draft": "draft", "Superseded": "superseded",
        "Dropped": "dropped", "Planned": "planned", "Unheard": "polished", "Number": "7", "Nothing": "", "List": "[archived]",
        "Empty": '""', "Quoted": "'done'",
    }

    async def scenario():
        async with serving():
            await side.write({f"Notes/{name}.md": trial(ago(50), "3", f"status: {status}") for name, status in statuses.items()})
            found = await side.found(EXPERIMENTS)
            assert "Notes/Live.md" in found and "Notes/Unheard.md" in found and "Notes/Number.md" in found
            assert not {"Notes/Archived.md", "Notes/Shelved.md", "Notes/Dropped.md", "Notes/Planned.md"} & set(found)

    asyncio.run(scenario())
    assert side.told == {"served": 2}


def test_a_duration_and_a_start_are_read_as_python_reads_them(side):
    durations = (
        "true", "-3", "3.9", "-0.5", "0", "'3'", "\"'3'\"", "2.5 days", "3.5 days", "0.5 week", "1.5 MONTHS", "2weeks", "3 weekss",
        "1_0", "0x10", "1e1", "2026-01-01", "[3]", "{a: 3}", "3 d", "~", "''", "'3.5'", "12345678901234567890 days", "00003", "1:30",
        "3 days or so", "+4", "3\\u00a0", "10 years",
    )
    today = datetime.date.today()
    late, early = today - datetime.timedelta(days=11), today - datetime.timedelta(days=9)
    # A window of nine days: a time near midnight decides by its zone whether the trial is over.
    starts = (
        f"{late}T23:30:00-01:00", f"{late}T23:30:00+01:00", f"{early}T00:30:00+01:00", f"{early}T00:30:00-01:00", f"{late} 23:30:00",
        f"{late}T23:30:00Z", f"'{late}'", f"'{late} 23:30:00-01:00'", f"'{late:%Y%m%d}'", f"' {late}T23:30 '", str(late.year), "true",
        f"'{late}T23:30-0100'", "[2026-01-01]", f"'{late:%G-W%V-%u}'", "2026-1-1", "'2026-13-01'", "''", "~", f"{late}T23:30:00.5-01:00",
    )

    async def scenario():
        async with serving():
            await side.write({
                **{f"Notes/Span {at}.md": trial(ago(12), text if "\\" not in text else f'"{text}"') for at, text in enumerate(durations)},
                **{f"Notes/Start {at}.md": trial(text, "9") for at, text in enumerate(starts)},
            })
            found = await side.found(EXPERIMENTS)
            assert "Notes/Start 0.md" in found and "Notes/Start 1.md" in found
            assert "Notes/Start 3.md" not in found and "Notes/Start 2.md" in found
            assert 15 < len(found) < 45

            # What only Python's own reader settles.
            for at, odd in enumerate((trial(ago(12), "'٣'"), trial(ago(12), "'3 days'".replace(" ", "\u00a0")), trial(ago(12), ".inf"),
                                      trial(f"'{late}T24:00'", "3"), trial(f"'{late}x10:00'", "3"))):
                await side.write({"Notes/Odd.md": odd})
                if at == 2:
                    # Python fails on it.
                    with pytest.raises(OverflowError):
                        side.python({"categories": [EXPERIMENTS]})
                await side.refused({"categories": [EXPERIMENTS]}, "page_unported")

    asyncio.run(scenario())
    assert side.told == {"served": 2, "page_unported": 5}


#: What a header can hold, for the exact text that a version is a hash over.
WORDS = (
    "oak", "ash wood", "Yes", "no", "null", "~", "12", "0x1F", "1_000", "3.50", "1e3", ".5", "2026-01-01", "2026-1-1 10:00:00", "=",
    "<<", "- dash", "-dash", "a: b", "a:b", "a #b", "a#b", "#b", "?x", "? x", ":x", "@x", "`x`", "%x", "!x", "&x", "*x", "'quoted'",
    'say "so"', "both ' and \"", "é accent", "日本", "🪵 log", "tab\there", "line\nbreak", "two\n\nbreaks", " lead", "trail ",
    "\nlead", "trail\n", "back\\slash", "nbsp\u00a0x", "bell\u0007", "line\u2028sep", "[x]", "{x}", "x, y", "a - b", "...", "---", "--- x",
    "", " ", "0o17", "1:30", "0b11", "+1", ".inf", ".nan", "off", "Off course", "bom\ufeffx", "del\u007f", "nel\u0085x", "a\n b", "a \nb",
)


def test_a_version_is_the_hash_that_python_makes_of_the_header(side):
    """Generated headers: each page is over, so each version must be Python's to the last byte of the YAML that it hashes."""
    dice = random.Random(20260301)

    def text() -> str:
        words = [dice.choice(WORDS) for _ in range(dice.choice((1, 1, 1, 2, 3, 30)))]
        return dice.choice((" ", " ", "  ", "", "\n")).join(words)

    def value(depth: int = 0):
        kind = dice.randrange(12 if depth < 3 else 8)
        if kind < 5:
            return text()
        if kind < 8:
            return dice.choice((None, True, False, 0, -7, 10**12, 0.1, 1e22, 1.5e-7, 100.0, -0.0, 123456789.125))
        if kind < 10:
            return [value(depth + 1) for _ in range(dice.randrange(4))]
        return {f"{dice.choice(('Zeta', 'alpha', 'é', 'yes', '1', 'a b', 'x-y', 'long ' * 9, 'q' * 118))} {at}".strip(): value(depth + 1)
                for at in range(dice.randrange(4))}

    def written(item) -> str:
        """The value as JSON, which both readers of YAML take when each character that ends a line is escaped."""
        shown = json.dumps(item, ensure_ascii=False)
        return "".join(f"\\u{ord(c):04x}" if c in "\u007f\u0085\u2028\ufeff" else c for c in shown)

    async def scenario():
        async with serving():
            pages = {}
            for at in range(300):
                more = [f"{name}: {written(value())}" for name in dice.sample(("zebra", "note", "Bench", "aliases", "tool-kit"), 3)]
                more.append(dice.choice((
                    "made: 2026-01-02", "made: 2026-01-02T03:04:05Z", "made: 2026-01-02 03:04:05.250000 +02:30", "size: 1e3", "size: .5",
                    "tags:\n- b\n- a: 1\n  c: [x, 'y z']\n- - deep\n  - er", "tools:\n  saw:\n    teeth: 9\n  plane: {}",
                    "note2: |\n  one\n  two\nend: x", "note3: >-\n  one\n  two\nend: x", "plain: " + "word " * 40 + "end",
                    "url: https://example.org/a?b=c#d")))
                pages[f"Notes/Page {at}.md"] = trial(ago(60), "3", *more)
            await side.write(pages)
            assert len(await side.found(EXPERIMENTS)) == 300

    asyncio.run(scenario())
    assert side.told == {"served": 2}


# --- The pages that an audit reads -----------------------------------------------------------


def test_the_engine_reads_the_pages_that_python_reads(side):
    """Each page is a trial that is over, so a page that one side leaves out is a finding that one side lacks."""
    layer = Path(ownership.layer_folders()[0]).name
    over = trial(ago(50), "3")
    composed, decomposed = "Notes/Caf\u00e9/Slow glue.md", "Notes/Cafe\u0301s/Slow glue.md"

    async def scenario():
        async with serving():
            await side.write({
                "Notes/Zebrano.md": over, "Bare.md": over, "Notes/deep/er/Fir.md": over, "_archive/Old.md": over, "_trash/Gone.md": over,
                "Notes/_archive/Older.md": over, "Notes/LOUD.MD": over, "Notes/Twice.md.md": over, composed: over, decomposed: over,
                "Notes/zebrano two.md": over, "Notes/Zebrano TWO b.md": over, "Notes/Empty.md": "", "Notes/Only header.md": f"---\ntype: experiment\nstarted: {ago(49)}\nduration: 3\n---",
                "Notes/No end.md": over.rstrip("\n"), "Notes/No header.md": "type: experiment", "Notes/Bytes.md": b"\xff" + over.encode(),
                "Notes/Late bytes.md": over.encode() + b"\xff", "Notes/Windows.md": over.replace("\n", "\r\n"), "Notes/Mark.md": "\ufeff" + over,
                "Notes/Bare header.md": "---\n---\n\nOak.\n", "Notes/Comment.md": "---\n# nothing\n---\nOak.\n", "Notes/Untitled.md": over.replace("title: Glue trial\n", ""),
            })
            found = await side.found(EXPERIMENTS)
            assert {composed, decomposed, "Notes/LOUD.MD", "Notes/Twice.md.md", "Notes/No end.md", "Notes/Only header.md", "Notes/Mark.md",
                    "Notes/Windows.md", "Bare.md"} <= set(found)
            assert not {"Notes/Bytes.md", "Notes/Late bytes.md", "_trash/Gone.md", "_archive/Old.md"} & set(found)

            # What lies on the disk beside the store's pages: hidden folders and the files of a layer are read there.
            managed = side.root / side.managed
            strays = {
                "Notes/.hidden/Dot.md": over, "Notes/.dot.md": over, f"{layer}/Loose.md": over, "Notes/.LOUD.MD": over, "Notes/.bytes.md": b"\xff",
                "Notes/.copy.sync-conflict-1.md": over, "Notes/.notes.txt": over, "Notes/.md": over, ".obsidian/Plug.md": over,
                "_Imports/Staged.md": over, ".leaf.md": over, "Notes/.hidden/_trash/Gone.md": over,
            }
            for rel, text in strays.items():
                (managed / rel).parent.mkdir(parents=True, exist_ok=True)
                (managed / rel).write_bytes(text if isinstance(text, bytes) else text.encode())
            (managed / "Notes/.symbolic.md").symlink_to(managed / "Notes/.dot.md")
            (managed / "Notes/.folder").symlink_to(managed / "Notes/.hidden")
            os.link(managed / "Notes/.hidden/Dot.md", managed / "Notes/.linked.md")
            more = set(await side.found(EXPERIMENTS)) - set(found)
            assert {"Notes/.dot.md", "Notes/.LOUD.MD"} <= more
            assert not more & {"Notes/.linked.md", "Notes/.hidden/Dot.md", "Notes/.symbolic.md", "_Imports/Staged.md"}, more

            # The store decides a page whose file differs or is not there, and a file that the store owns is no page yet.
            (managed / "Notes/Zebrano.md").write_text(over.replace("experiment", "insight"))
            (managed / "Bare.md").unlink()
            assert {"Notes/Zebrano.md", "Bare.md"} <= set(await side.found(EXPERIMENTS))

    asyncio.run(scenario())
    assert side.told == {"served": 6}


def test_a_file_that_the_store_does_not_have_is_read_as_python_reads_it(side):
    over = trial(ago(50), "3")

    async def scenario():
        async with serving():
            await side.write({"Notes/Zebrano.md": over})
            (side.root / side.managed / "Notes/Beside.md").write_text(over)
            # The service can take the file in between two calls, and `same` then asks both again.
            await side.found(EXPERIMENTS)

    asyncio.run(scenario())
    assert side.told == {"served": 2}


def test_a_header_that_only_python_reads_leaves_the_audit_to_python(side):
    over = trial(ago(50), "3")
    odd = {
        "list below an empty line": header("type: experiment\ntags:\n\n  - a\n b"),
        "no colon": header("type: experiment\njust words"), "anchor": header("type: experiment\na: &x 1\nb: *x"),
        "tab": header("type:\texperiment"), "twice": header("type: insight\ntype: experiment"), "list": header("- a\n- b"),
        "open": header("type: 'experiment"), "member": over.replace("title:", "container_member: x\ntitle:"),
        "origin": over.replace("title: Glue trial\n", "") + "<!-- exomem-origin tool:x -->\n",
    }

    async def scenario():
        async with serving():
            await side.write({"Notes/Over.md": over, "Notes/Listed.md": over.replace("title:", "tags:\n\n  - oak\n\n  - ash\ntitle:")})
            assert await side.found(EXPERIMENTS) == ["Notes/Listed.md", "Notes/Over.md"]
            # A title that is a number is the text that Python writes for it.
            await side.write({"Notes/Odd.md": over.replace("Glue trial", "1.5")})
            assert await side.found(EXPERIMENTS) == ["Notes/Listed.md", "Notes/Odd.md", "Notes/Over.md"]
            for text in odd.values():
                await side.write({"Notes/Odd.md": text})
                await side.refused({"categories": [EXPERIMENTS]}, "page_unported")

    asyncio.run(scenario())
    assert side.told == {"served": 4, "page_unported": len(odd)}


def test_a_replaced_source_and_a_part_of_one_owe_nothing(side):
    over = trial(ago(50), "3")

    async def scenario():
        async with serving():
            await side.write({"Notes/Old glue.md": over.replace("title:", f"exomem_id: {OLD_ID}\ntitle:"), "Notes/New glue.md": over})
            assert await side.found(EXPERIMENTS) == ["Notes/New glue.md", "Notes/Old glue.md"]
            receipts = source_corrections.receipt_root(side.root)
            receipts.mkdir(parents=True, exist_ok=True)
            (receipts / f"{OLD_ID}.json").write_text("{}")
            assert await side.found(EXPERIMENTS) == ["Notes/New glue.md"]

            page = Path(side.path("Notes/Scan.md"))
            folder = side.root / extraction_parts.folder_for(page)
            folder.mkdir(parents=True)
            part = over.replace("title:", "part_of: x\ntitle:")
            (folder / "part-01.md").write_text(part)
            (folder / "piece-01.md").write_text(part)
            (folder / "part-02.md").write_text(over)
            found = await side.found(EXPERIMENTS)
            name = folder.relative_to(side.root / side.managed).as_posix()
            assert f"{name}/part-01.md" not in found and {f"{name}/piece-01.md", f"{name}/part-02.md"} <= set(found)

    asyncio.run(scenario())
    assert side.told == {"served": 6}


def test_a_page_that_waits_for_its_index_is_read_from_the_store(side, monkeypatch):
    async def scenario():
        async with serving():
            await side.write({"Notes/Early.md": trial(ago(50), "3")})
            monkeypatch.setattr(derivation, "drain", lambda *_args, **_kwargs: 0)
            late = side.path("Notes/Late.md")
            writes = [vault.PlannedWrite(path=side.root / late, content=trial(ago(60), "3"))]
            await asyncio.to_thread(store_media.on_store_thread, side.root, lambda: vault.batch_atomic_write(writes, vault_root=side.root))
            assert await side.found(EXPERIMENTS) == ["Notes/Late.md", "Notes/Early.md"]
            assert underived(side.root, late), "the case reads a page that its derivation has not reached"

    asyncio.run(scenario())
    assert side.told == {"served": 2}


# --- What the engine leaves to Python --------------------------------------------------------


def test_every_other_audit_and_caller_stays_with_python(side):
    async def scenario():
        async with serving():
            await side.write({"Notes/Over.md": trial(ago(50), "3")})
            asked = {"categories": [EXPERIMENTS]}
            for args in (asked, {**asked, "legacy_sample_limit": 0}, {**asked, "legacy_sample_limit": 50, "detail": "actionable"},
                         {"categories": [EXPERIMENTS] * 2, "detail": "full"}):
                await side.same(args)
            for args in ({}, {"categories": None}, {"categories": []}, {"categories": [EXPERIMENTS, "name_drift"]}, {"categories": ["no such"]},
                         {"categories": EXPERIMENTS}, {"categories": [7]}, {**asked, "detail": "short"}, {**asked, "detail": None},
                         {**asked, "legacy_sample_limit": 51}, {**asked, "legacy_sample_limit": -1}, {**asked, "legacy_sample_limit": True},
                         {**asked, "legacy_sample_limit": 2.0}, {**asked, "legacy_sample_limit": None}, {**asked, "unknown": 1}):
                await side.refused(args, "args_unported")
            who = lambda **change: lambda principal: {**principal, **change}  # noqa: E731
            await side.refused(asked, "not_owner", principal=who(is_owner=False))
            await side.refused(asked, "connector_boundary", principal=who(unrestricted=False))
            held = lambda part, **change: lambda state: {  # noqa: E731
                **state, "read": {**state["read"], part: {**state["read"][part], **change}}}
            await side.refused(asked, "governance", state=held("vault", policy_empty=False))
            await side.refused(asked, "file_mode", state=held("vault", store_mode=False))
            await side.refused(asked, "vault_layout", state=held("vault", layout="unmanaged"))
            await side.refused(asked, "bad_frame", state=lambda state: {"read": state["read"]})
            await side.refused(asked, "deadline", budget_ms=lambda _budget: 1)

            # A page that nobody may write owes nothing, and Python says which that is.
            rules = access.access_config_path(side.root)
            rules.parent.mkdir(parents=True, exist_ok=True)
            for tier in ("readonly", "excluded"):
                rules.write_text(f"{tier}:\n  - Notes/\n")
                await side.refused(asked, "governance")
            rules.unlink()

            # Under a budget that is not spent the report says that it is whole.
            side.seconds = 60.0
            whole = await side.same(asked)
            assert whole["meta"]["coverage"]["complete"] is True and whole["metadata"]
            await side.same({**asked, "detail": "full"})

    asyncio.run(scenario())
    assert side.told["served"] == 6 and side.told["args_unported"] == 15 and side.told["governance"] == 3


@pytest.mark.parametrize("rule", ["access", "governance"])
def test_a_rule_that_comes_during_the_walk_leaves_the_audit_to_python(side, engine, rule):  # noqa: F811
    """The engine is stopped where it lists the receipts of the corrections, which it does after it let the request in
    and before it reads the first page. The rule comes then."""
    async def scenario():
        async with serving():
            await side.write({"Notes/Over.md": trial(ago(50), "3")})
            receipts = source_corrections.receipt_root(side.root)
            receipts.mkdir(parents=True, exist_ok=True)
            # A long listing leaves the time to stop the engine in it.
            for at in range(20_000):
                (receipts / f"note {at}.txt").touch()
            rules = access.access_config_path(side.root) if rule == "access" else (
                policy.governance_root(side.root) / "rules" / "notes.yaml")
            asked = {"categories": [EXPERIMENTS]}
            await side.same(asked)
            for _ in range(20):
                # The listing is kept while the folder does not change.
                (receipts / "note 0.txt").rename(receipts / "note.txt")
                (receipts / "note.txt").rename(receipts / "note 0.txt")
                frame = await asyncio.to_thread(side.frame)
                with held_at(receipts, engine[0]) as reached:
                    asking = asyncio.create_task(asyncio.to_thread(side.engine.request, "audit", asked, **frame))
                    during = await asyncio.to_thread(reached)
                    if during:
                        rules.parent.mkdir(parents=True, exist_ok=True)
                        rules.write_text("readonly:\n  - Notes/\n")
                served = await asking
                if during:
                    break
            assert during and (served.status, served.reason) == ("not_served", "governance"), served

    asyncio.run(scenario())
    assert side.told["served"] == 1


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
            await side.write({"Notes/Over.md": trial(ago(50), "3")})
            hung = side.root / side.managed / "Notes/.hung"
            hung.mkdir()
            elsewhere = tmp_path / "elsewhere"
            elsewhere.mkdir()
            (elsewhere / "Loose.md").write_text(trial(ago(50), "3"))
            asked = {"categories": [EXPERIMENTS]}
            await side.same(asked)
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
                await side.refused(asked, "vault_layout")
            finally:
                process.stdin.close()
                process.wait(timeout=60)

    asyncio.run(scenario())
    assert side.told == {"served": 1, "vault_layout": 1}


# --- Predictions and questions ---------------------------------------------------------------


def unit(heading: str, *rows: str, text: str = "The oak holds.") -> str:
    return "\n".join([f"## {heading}", "", *(f"- {row}" for row in rows), "", text, "", ""])


def dated(*units: str, front: str = "type: insight\ntitle: Bench") -> str:
    return header(front, "# Bench\n\n" + "".join(units))


#: The vault's own words: kinds with odd names, a category that asks, a relation that bears on a unit.
SEMANTICS = """schema_version: 1
categories:
  riddle: {description: Something to solve, aliases: [knot to untie], traits: [question]}
  timber_rule: {description: A rule of timber}
kinds:
  puzzle:
    description: A thing to solve
    heading_aliases: [knotty case, "ε α"]
    labels: {fr: énigme, ja: 木の謎, de: Straßenrätsel, fa: "\u0645\u06cc\u200c\u062e"}
    traits: [question]
"""
RELATIONS = """schema_version: 1
extensions:
  x.settles_it: {parent: resolves, description: Settles a question, aliases: [settles it], behaviours: [bears_on]}
  x.beside: {parent: relates_to, description: Lies beside}
"""


def test_the_engine_finds_the_predictions_that_are_due_exactly_as_python_does(side):
    late = f"check_by: {ago(5)}"

    async def scenario():
        async with serving():
            await side.write({"Notes/None.md": dated(unit("Prediction", "confidence: high"))})
            assert await side.found("prediction_window") == []
            await side.write({
                "Notes/Zinc.md": dated(unit("Prediction", late)), "Notes/Alder.md": dated(unit("Prediction", late)),
                "Notes/Today.md": dated(unit("Prediction", f"check_by: {ago(0)}")), "Notes/Tomorrow.md": dated(unit("Prediction", f"check_by: {ago(-1)}")),
                "Notes/Yesterday.md": dated(unit("Prediction", f"check_by: {ago(1)}")),
                "Notes/Spaces.md": dated(unit("Prediction", f"Check By: {ago(6)}")), "Notes/Hyphens.md": dated(unit("Claim", f"check-by: {ago(7)}")),
                "Notes/Dotless.md": dated(unit("Prediction", f"CHECK  BY: {ago(8)}")), "Notes/Joined.md": dated(unit("Prediction", f"checkby: {ago(8)}")),
                "Notes/Judged.md": dated(unit("Prediction", late, "verdict: confirmed")), "Notes/Odd verdict.md": dated(unit("Prediction", late, "verdict: maybe so")),
                "Notes/Empty verdict.md": dated(unit("Prediction", late, "verdict:")),
                "Notes/Settled.md": dated(unit("Prediction", late, "relations: resolves: [[Zinc]]")), "Notes/Backed.md": dated(unit("Prediction", late, "relations: Evidenced-By: [[Zinc]]")),
                "Notes/Core.md": dated(unit("Prediction", late, "relations: core.supports: [[Zinc]]")), "Notes/Beside.md": dated(unit("Prediction", late, "relations: relates_to: [[Zinc]]")),
                "Notes/No colon.md": dated(unit("Prediction", late, "relations: supports [[Zinc]]")), "Notes/No target.md": dated(unit("Prediction", late, "relations: supports:")),
                "Notes/Unheard relation.md": dated(unit("Prediction", late, "relations: outshines: [[Zinc]]")),
                "Notes/Page relation.md": dated(unit("Prediction", late), "## Relations\n\n- supports: [[Zinc]]\n"),
                "Notes/Not a day.md": dated(unit("Prediction", "check_by: soon")), "Notes/A time.md": dated(unit("Prediction", f"check_by: {ago(5)}T10:00:00")),
                "Notes/Compact.md": dated(f"## Observations\n\n- [prediction] Oak holds, check_by {ago(5)} #oak\n"),
                "Notes/Archived.md": dated(unit("Prediction", late), front="type: insight\nstatus: archived"),
                "Sources/Kept.md": dated(unit("Prediction", late)), "Notes/index.md": dated(unit("Prediction", late)),
                "Notes/Same words.md": dated(unit("Prediction", late), unit("Prediction", late), unit("Prediction", late, "id: named"),
                                             unit("Claim", late, "id: twice"), unit("Hypothesis", late, "id: twice"), unit("Hypothesis", f"check_by: {ago(9)}")),
                "Notes/Named Straße.md": dated(unit("Prediction", late, "id: grün-1")),
                "Notes/Caf\u00e9 & co #1.md": dated(unit("Prediction", late)),
            })
            found = await side.found("prediction_window")
            assert found[:3] == ["Notes/Same words.md", "Notes/Dotless.md", "Notes/Hyphens.md"] and found[-1] == "Notes/Today.md"
            assert found.count("Notes/Same words.md") == 6 and "Notes/Yesterday.md" in found
            assert {"Notes/Odd verdict.md", "Notes/Beside.md", "Notes/Unheard relation.md", "Notes/Page relation.md"} <= set(found)
            assert not {"Notes/Tomorrow.md", "Notes/Judged.md", "Notes/Settled.md", "Notes/Backed.md", "Notes/Core.md", "Notes/Compact.md",
                        "Notes/Archived.md", "Sources/Kept.md", "Notes/index.md"} & set(found)

    asyncio.run(scenario())
    assert side.told == {"served": 4}


def test_the_engine_finds_the_questions_that_are_old_exactly_as_python_does(side):
    asked = unit("Open question", text="Does the glue hold?")
    old = f"type: insight\ncreated: {ago(40)}"

    def born(front: str, *units: str) -> str:
        return dated(*(units or (asked,)), front=front)

    async def scenario():
        async with serving():
            await side.write({"Notes/None.md": born(old, unit("Claim"))})
            assert await side.found("question_aging") == []
            today = datetime.date.today()
            await side.write({
                "Notes/Zinc.md": born(old), "Notes/Alder.md": born(old), "Notes/Day before.md": born(f"created: {ago(29)}"),
                "Notes/Edge.md": born(f"created: {ago(30)}"), "Notes/Day after.md": born(f"created: {ago(31)}"),
                "Notes/Updated.md": born(f"updated: {ago(50)}"), "Notes/Both.md": born(f"created: {ago(3)}\nupdated: {ago(50)}"),
                "Notes/Empty created.md": born(f'created: ""\nupdated: {ago(51)}'), "Notes/Null created.md": born(f"created:\nupdated: {ago(52)}"),
                "Notes/Zero created.md": born(f"created: 0\nupdated: {ago(53)}"), "Notes/Bad created.md": born(f"created: long ago\nupdated: {ago(50)}"),
                "Notes/True created.md": born(f"created: true\nupdated: {ago(50)}"), "Notes/Undated.md": born("type: insight"),
                "Notes/East.md": born(f"created: {today - datetime.timedelta(days=29)}T00:30:00+01:00"),
                "Notes/West.md": born(f"created: {today - datetime.timedelta(days=30)}T23:30:00-01:00"),
                "Notes/Plural.md": born(old, unit("OPEN-QUESTIONS")), "Notes/Thread.md": born(old, unit("Open thread")),
                "Notes/By category.md": born(old, unit("Claim", "category: question")), "Notes/Second category.md": born(old, unit("Claim", "category: fact, Question")),
                "Notes/Only named.md": born(old, unit("Claim", text="An open question of taste.")), "Notes/Short.md": born(old, unit("Question")),
                "Notes/Answered.md": born(old, unit("Open question", "verdict: refuted")), "Notes/Backed.md": born(old, unit("Open question", "relations: contradicts: [[Zinc]]")),
                "Notes/Compact.md": born(old, "## Observations\n\n- [question] Does it hold? #glue\n"),
                "Notes/Archived.md": born(f"{old}\nstatus: archived"), "Evidence/Kept.md": born(old), "Notes/log.md": born(old),
                "Notes/Same words.md": born(old, asked, asked, asked), "Notes/Bare.md": born(old, "## Open question\n\n"),
            })
            found = await side.found("question_aging")
            assert found[:3] == ["Notes/Zero created.md", "Notes/Null created.md", "Notes/Empty created.md"]
            assert {"Notes/Edge.md", "Notes/Day after.md", "Notes/East.md", "Notes/Plural.md", "Notes/By category.md", "Notes/Second category.md"} <= set(found)
            assert not {"Notes/Day before.md", "Notes/West.md", "Notes/Both.md", "Notes/Undated.md", "Notes/Only named.md", "Notes/Answered.md",
                        "Notes/Backed.md", "Notes/Compact.md", "Evidence/Kept.md"} & set(found)
            assert found.count("Notes/Same words.md") == 3

    asyncio.run(scenario())
    assert side.told == {"served": 4}


def test_the_words_of_the_vault_make_questions_and_answers(side):
    old = f"created: {ago(40)}"
    late = f"check_by: {ago(5)}"

    async def scenario():
        async with serving():
            await side.write({"_Schema/semantic-language-registry.yaml": SEMANTICS, "_Schema/relation-registry.yaml": RELATIONS})
            headings = ("Énigme", "e\u0301nigme", "木の謎", "STRASSENRÄTSEL", "\u0645\u06cc\u200c\u062e", "Ｋnotty　case:", "knotty\tcase", "Ε α", "Puzzle")
            await side.write({
                **{f"Notes/Odd {at}.md": dated(unit(heading), front=old) for at, heading in enumerate(headings)},
                "Notes/Alias.md": dated(unit("Claim", "category: Knot to untie"), front=old), "Notes/Key.md": dated(unit("Claim", "category: riddle"), front=old),
                "Notes/Rule.md": dated(unit("Claim", "category: timber rule"), front=old),
                "Notes/Settled.md": dated(unit("Puzzle", "relations: settles it: [[Rule]]", late), front=old),
                "Notes/Settled by key.md": dated(unit("Puzzle", "relations: x.settles_it: [[Rule]]", late), front=old),
                "Notes/Beside.md": dated(unit("Puzzle", "relations: x.beside: [[Rule]]", late), front=old),
            })
            questions = await side.found("question_aging")
            # Python's look at the raw text misses the decomposed and the full-width heading.
            assert {f"Notes/Odd {at}.md" for at in range(len(headings))} - set(questions) == {"Notes/Odd 1.md", "Notes/Odd 5.md"}
            assert len(questions) == len(headings) - 2 + 3 and "Notes/Rule.md" not in questions and "Notes/Settled.md" not in questions
            assert await side.found("prediction_window") == ["Notes/Beside.md"]

            # Joined in the order of the stages, whatever the order of the call.
            await side.write({"Notes/Over.md": trial(ago(50), "3")})
            assert (await side.found("question_aging", "prediction_window", EXPERIMENTS))[:2] == ["Notes/Over.md", "Notes/Beside.md"]
            side.seconds = 60.0
            await side.found("question_aging", EXPERIMENTS)

            # A registry with a fault leaves both sides the shipped words. Units that the worker cannot tell go to Python.
            await side.write({"_Schema/semantic-language-registry.yaml": "schema_version: 1\nkinds: [\n"})
            assert "Notes/Key.md" not in await side.found("question_aging")
            untold = lambda state: {**state, "audit": {**state["audit"], "dates": {**state["audit"]["dates"], "statements": None}}}  # noqa: E731
            await side.refused({"categories": ["question_aging"]}, "registry_skew", state=untold)
            await side.found(EXPERIMENTS)

    asyncio.run(scenario())
    assert side.told == {"served": 12, "registry_skew": 1}


def test_a_vault_without_a_policy_has_no_bridge_to_review(side):
    async def scenario():
        async with serving():
            await side.write({"Notes/Over.md": trial(ago(50), "3")})
            assert await side.found("bridge_review") == []
            assert await side.found("bridge_review", EXPERIMENTS) == ["Notes/Over.md"]
            side.seconds = 60.0
            assert await side.found("bridge_review") == []
            # Which release needs a review is Python's to say.
            rules = policy.governance_root(side.root) / "rules" / "notes.yaml"
            rules.parent.mkdir(parents=True, exist_ok=True)
            rules.write_text("schema_version: 1\n")
            await side.refused({"categories": ["bridge_review"]}, "governance")

    asyncio.run(scenario())
    assert side.told == {"served": 6, "governance": 1}


def test_units_that_wait_for_their_index_stay_with_python(side, monkeypatch):
    late = dated(unit("Prediction", f"check_by: {ago(5)}"))

    async def scenario():
        async with serving():
            await side.write({"Notes/Early.md": late})
            (side.root / side.managed / "Notes/.hidden").mkdir(parents=True)
            (side.root / side.managed / "Notes/.hidden/Dot.md").write_text("Nothing is due.\n")
            assert await side.found("prediction_window") == ["Notes/Early.md"]
            (side.root / side.managed / "Notes/.hidden/Dot.md").write_text(late)
            await side.refused({"categories": ["prediction_window"]}, "derivation_behind")
            (side.root / side.managed / "Notes/.hidden/Dot.md").unlink()
            monkeypatch.setattr(derivation, "drain", lambda *_args, **_kwargs: 0)
            waiting = side.path("Notes/Waiting.md")
            writes = [vault.PlannedWrite(path=side.root / waiting, content=late)]
            await asyncio.to_thread(store_media.on_store_thread, side.root, lambda: vault.batch_atomic_write(writes, vault_root=side.root))
            await side.refused({"categories": ["prediction_window"]}, "derivation_behind")
            assert underived(side.root, waiting), "the case reads a page that its derivation has not reached"

    asyncio.run(scenario())
    assert side.told == {"served": 2, "derivation_behind": 2}


# --- The backlog of recaps -------------------------------------------------------------------

BACKLOG = "uncompiled_episode"
RECORDED = "### Worked on\n\n- Glued the frame\n\n### Decided\n\n- Use oak\n- Sand it twice\n\n### Open\n\n- Which wax"


def recap_path(group: int, order: int, *, name: str = "glue", folder: str = "Sources/Episodes", again: str = "") -> str:
    return f"{folder}/{name}-ep{group:012x}-20260301t{order:012d}-0a1b2c3d{again}.md"


def recap(*rows: str, body: str = RECORDED, episode: str = "ep-1", captured: str = "2026-03-01", capture: str = "## Capture") -> str:
    front = ["type: source", "source_type: episode", f"episode: {episode}", f"captured: {captured}", *rows]
    return header("\n".join(front), f"# Recap\n\nA day at the bench.\n\n{capture}\n\n{body}\n")


def compiled(source: str, *rows: str, kind: str = "insight") -> str:
    return header("\n".join([f"type: {kind}", "title: Joinery", f"sources: {source}", *rows]))


def decided(*lines: str, more: str = "") -> str:
    return "### Decided\n\n" + "\n".join(f"- {line}" for line in lines) + more


def test_the_engine_finds_the_recaps_that_no_page_cites_exactly_as_python_does(side):
    async def scenario():
        async with serving():
            await side.write({"Notes/Plain.md": header("type: insight"), "Sources/Episodes/Other.md": recap(),
                              recap_path(1, 1): recap(body="### Open\n\n- Which wax")})
            assert await side.found(BACKLOG) == []
            bodies = {
                "Quoted": "### Decided\n\n- Oak\n\n### Said\n\n> One\n\n> Two", "Listed": "### Decided\n\n- Oak\n\n### Said\n\n- One\n- Two",
                "Same twice": decided("Oak", "Oak"), "Café": decided("Émaux — 日本 🪵", "a - b", "> c", "### d"),
                # What the recorder never wrote holds no decision.
                "Order": "### Open\n\n- x\n\n### Decided\n\n- Oak", "Twice": decided("Oak") + "\n\n" + decided("Ash"), "Star": "### Decided\n\n* Oak",
                "Gap": "### Decided\n\n- Oak\n\n- Ash", "Tight": "### Decided\n- Oak", "Prose": decided("Oak") + "\n\nand more", "Before": "x\n\n" + decided("Oak"),
                "Heading": "### Settled\n\n- Oak", "Spaces": decided("Oak  and ash"), "Trail": decided("Oak "), "No-break": decided("Oak\u00a0x"),
                "Tab": decided("Oak\tx"), "Bidi": decided("Oak \u202e x"), "Separator": decided("Oak\u2028x"), "Blank": decided(""), "Quote": "### Decided\n\n> Oak",
                "Mixed": "### Decided\n\n- Oak\n\n### Said\n\n> One\n- Two", "Longer": decided("Oak") + "\n\n", "Joiner": decided("O\u200dak"),
                "Edge": decided("x" * (32 * 1024 - 15)), "Past": decided("x" * (32 * 1024 - 14)), "Wide": decided("é" * (16 * 1024 - 8)),
            }
            await side.write({recap_path(100 + at, 1, name=name): recap(body=body, episode=f"ep-{name}") for at, (name, body) in enumerate(bodies.items())})
            told = [Path(path).name.split("-ep")[0] for path in await side.found(BACKLOG)]
            assert set(told) == {"Quoted", "Listed", "Same twice", "Café", "Joiner", "Edge", "Wide"}, told
            await side.write({
                recap_path(200, 1, name="No capture"): recap(capture="## Captured"), recap_path(201, 1, name="First capture"): recap(body="x\n\n## Capture\n\n" + RECORDED),
                recap_path(202, 1, name="Second kind"): recap().replace("source_type: episode", "source_type: Episode"),
                recap_path(203, 1, name="No key"): recap(episode=""), recap_path(204, 1, name="Number"): recap(episode="7"),
                recap_path(205, 1, name="Short").replace("-20260301t", "-2026030t"): recap(), recap_path(206, 1, name="Again", again="-2"): recap(episode="ep-206"),
                recap_path(207, 1, name="Upper").replace("0a1b2c3d", "0A1B2C3D"): recap(),
                recap_path(208, 1, name="Elsewhere", folder="Notes/deep"): recap(episode="ep-208"),
                recap_path(209, 1, name="With id"): recap("exomem_id: 7b1d2f3a-5c6e-4d8f-9a0b-1c2d3e4f5a6b", episode="ep-209"),
            })
            more = {Path(path).name.split("-ep")[0] for path in await side.found(BACKLOG)} - set(told)
            assert more == {"Again", "Elsewhere", "With id"}, more

    asyncio.run(scenario())
    assert side.told == {"served": 6}


def test_the_backlog_is_ordered_by_the_day_of_the_recap(side):
    """An unknown day is the first of all, and episodes of one day keep the order in which Python reads the pages."""
    captured = {
        "Zeta": "2026-03-02", "Late": "2026-03-01T23:30:00-01:00", "Early": "2026-03-01T00:30:00+01:00", "Text": "'2026-03-01T23:30:00-01:00'",
        "Fine": "2026-03-01 10:00:00.250000", "None": "", "Soon": "soon", "Zero": "0", "Year": "2026", "True": "true", "Zulu": "2026-02-01T10:00:00Z",
    }

    async def scenario():
        async with serving():
            pages = {recap_path(at, 1, name=name): recap(captured=day, episode=f"ep-{name}") for at, (name, day) in enumerate(captured.items())}
            for at, folder in enumerate(("Sources/b", "Sources/Zeta", "Sources/a b", "Sources/a", "Sources/a/c", "Sources/a-b", "Sources/é", "Notes")):
                pages[recap_path(50 + at, 1, folder=folder)] = recap(episode=f"ep-{at}")
                pages[recap_path(80 + at, 1, folder=folder, name="Alder")] = recap(episode=f"ep-0{at}")
            await side.write(pages)
            found = await side.found(BACKLOG)
            assert len(found) == len(pages)
            first = {Path(path).name.split("-ep")[0] for path in found[:5]}
            assert first == {"None", "Soon", "Zero", "Year", "True"} and Path(found[-1]).name.startswith("Zeta")

            await side.write({EXPERIMENTS + ".md": trial(ago(50), "3")})
            assert (await side.found(EXPERIMENTS, BACKLOG))[-1] == EXPERIMENTS + ".md"

    asyncio.run(scenario())
    assert side.told == {"served": 4}


def test_a_citation_by_a_live_page_closes_what_the_recap_decided(side):
    base = "Notes/Insights"

    async def scenario():
        async with serving():
            link = lambda rel: f'"[[{side.path(rel).removesuffix(".md")}]]"'  # noqa: E731
            pages: dict[str, str] = {}

            def case(at: int, name: str, note: str | None, *, back: str | None = None, more: tuple[str, ...] = ()) -> None:
                recorded = recap_path(at, 1, name=name)
                rel = f"{base}/{name}.md"
                pages[recorded] = recap(f"ingested_into: [{link(rel) if back is None else back}]", *more, episode=f"ep-{name}")
                if note is not None:
                    pages[rel] = note.replace("RECAP", link(recorded))

            case(1, "Cited", compiled("[RECAP]"))
            case(2, "Bare text", compiled("RECAP"))
            case(3, "Archived", compiled("[RECAP]", "status: archived"))
            case(4, "Draft", compiled("[RECAP]", "status: draft"))
            case(5, "Unheard status", compiled("[RECAP]", "status: polished"))
            case(6, "Other source", compiled('["[[Nothing]]"]'))
            case(7, "No source", header("type: insight"))
            case(8, "Source kind", compiled("[RECAP]", kind="source"))
            case(9, "Missing", None)
            case(10, "By title", compiled("[RECAP]"), back='"[[By title]]"')
            case(11, "By stem", compiled("[RECAP]"), back="By stem.md")
            case(12, "Nested list", compiled("[RECAP]"), back="[Nested list]")
            case(13, "Alias", compiled("[RECAP]"), back=f'"[[{side.path(base)}/Alias#part|other]]"')
            case(14, "Below", compiled("[RECAP]"), back=f'"[[{base}/Below]]"')
            case(15, "Web", compiled("[RECAP]"), back='"https://example.org/a"')
            case(16, "Empty", compiled("[RECAP]"), back='""')
            case(17, "Second", compiled('["[[Nothing]]", RECAP]'))
            case(18, "Twice", compiled("[RECAP]"), back=f"{link(base + '/Twice.md')}, {link(base + '/Cited.md')}, {link(base + '/Twice.md')}")
            case(19, "Case", compiled("[RECAP]"), back='"[[bY oThEr CaSe]]"')
            pages[f"{base}/By other case.md"] = compiled(link(recap_path(19, 1, name="Case")))
            case(20, "Outside", compiled('["https://example.org/b"]'))
            await side.write(pages)
            found = {Path(path).name.split("-ep")[0] for path in await side.found(BACKLOG)}
            assert {"Cited", "Bare text", "By title", "By stem", "Alias", "Below", "Second", "Twice", "Case", "Nested list", "Unheard status"} & found == set()
            assert {"Archived", "Draft", "Other source", "No source", "Source kind", "Missing", "Web", "Empty", "Outside"} <= found

            # A reference that only Python follows leaves the audit to it, unless the recap decided nothing.
            odd = recap_path(30, 1, name="Odd")
            for back in ('"evermatter://memory/7b1d2f3a-5c6e-4d8f-9a0b-1c2d3e4f5a6b"', '"Exomem://memory/x"', '"Notes/../Cited"'):
                await side.write({odd: recap(f"ingested_into: [{back}]")})
                await side.refused({"categories": [BACKLOG]}, "page_unported")
            await side.write({odd: recap('ingested_into: ["evermatter://memory/x"]', body="### Open\n\n- Wax")})
            await side.found(BACKLOG)

    asyncio.run(scenario())
    assert side.told == {"served": 4, "page_unported": 3}


def test_the_newest_live_revision_speaks_for_its_episode(side):
    async def scenario():
        async with serving():
            link = lambda rel: f'"[[{side.path(rel).removesuffix(".md")}]]"'  # noqa: E731
            old, new, newest = (recap_path(1, order) for order in (1, 2, 3))
            await side.write({
                newest: recap("status: superseded", body=decided("Ash")), old: recap(body=decided("Use oak")), new: recap(body=decided("Use oak", "Sand it")),
                # The same key for another reader, and another key for the same reader.
                recap_path(2, 1): recap(body=decided("Elm")), recap_path(1, 9, name="Other key"): recap(episode="ep-9", body=decided("Fir")),
                recap_path(3, 1, name="All retired"): recap("status: superseded", episode="ep-3"),
            })
            assert await side.found(BACKLOG) == [recap_path(1, 9, name="Other key"), new, recap_path(2, 1)]
            # A citation of the older revision holds the line that both have, and one stays open.
            await side.write({old: recap(f"ingested_into: [{link('Notes/Joinery.md')}]", body=decided("Use oak")), "Notes/Joinery.md": compiled(f"[{link(old)}]")})
            assert new in await side.found(BACKLOG)
            await side.write({new: recap(body=decided("Use oak"))})
            assert new not in await side.found(BACKLOG)

            # A page that cites what the recap corrects cites the recap.
            await side.write({"Sources/Notes/First.md": header("type: source"), "Notes/Turning.md": compiled(f"[{link('Sources/Notes/First.md')}]"),
                              recap_path(2, 1): recap(f"ingested_into: [{link('Notes/Turning.md')}]", f"supersedes: {link('Sources/Notes/First.md')}", body=decided("Elm"))})
            assert recap_path(2, 1) not in await side.found(BACKLOG)

            # A replaced recap owes nothing.
            other = recap_path(1, 9, name="Other key")
            await side.write({other: recap(f"exomem_id: {OLD_ID}", episode="ep-9", body=decided("Fir"))})
            assert await side.found(BACKLOG) == [other]
            receipts = source_corrections.receipt_root(side.root)
            receipts.mkdir(parents=True, exist_ok=True)
            (receipts / f"{OLD_ID}.json").write_text("{}")
            assert await side.found(BACKLOG) == []

            # Where Python meets a recap that only the disk has is not told here.
            hidden = side.root / side.managed / recap_path(5, 1, folder="Sources/.hidden")
            hidden.parent.mkdir(parents=True)
            hidden.write_text(recap(episode="ep-5"))
            await side.refused({"categories": [BACKLOG]}, "page_unported")

    asyncio.run(scenario())
    assert side.told == {"served": 12, "page_unported": 1}

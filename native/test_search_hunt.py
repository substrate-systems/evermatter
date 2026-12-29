"""Compare the searches of generated vaults with Python's.

Python is the oracle, as in ``test_search_parity``. The generator makes small vaults and requests from a fixed seed,
in shapes that a hand-written test forgets, and compares each reply that the engine serves. A refusal is counted and
is no difference. The tests below the generator hold the differences that it found.
"""

from __future__ import annotations

import asyncio
import json
import random
import re
import sys
import time
from collections import Counter
from difflib import unified_diff
from pathlib import Path

import pytest

REPOSITORY = Path(__file__).resolve().parents[1]
for entry in (REPOSITORY, REPOSITORY / "native", REPOSITORY / "tests"):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

import conftest  # noqa: E402
from test_read_page_parity import (  # noqa: E402
    built_engine,  # noqa: F401
    call,
    coordinator_url,  # noqa: F401
    engine,  # noqa: F401
    release,  # noqa: F401
    runtime_dir,  # noqa: F401
    store_vault,
)
from test_search_parity import (  # noqa: E402
    KEPT,
    TALKS,
    engine_search,
    extracted,
    file_page,
    filed,
    python_search,
    same_search,
    serving,
    settled,
    with_a_collection,
)

from evermatter import commands, extraction_parts, init, read_engine_client, vault  # noqa: E402
from evermatter.collection_store import capability  # noqa: E402
from evermatter.governance import egress  # noqa: E402
from evermatter.vault_store import media as store_media  # noqa: E402

pytestmark = pytest.mark.timeout(400)

# `native/` has no conftest. The other modules here get the shared fixtures from `-p conftest`, which pytest refuses
# in one run with a file of `tests/`. Held by the module, they isolate its tests in both.
for _name, _held in vars(conftest).items():
    if isinstance(_held, type(conftest._isolate_state_root)):
        globals().setdefault(_name, _held)

LAYOUTS = {"nested": "Knowledge Base/Notes/Insights", "root": "Insights"}


# --- The two sides ---------------------------------------------------------------------------


@pytest.fixture(params=["nested"])
def side(request, tmp_path, monkeypatch, coordinator_url, engine):  # noqa: F811
    """A vault of the layout that the parameter names, with the engine open on it and the log of searches on."""
    monkeypatch.setattr(init, "NEW_VAULT_LAYOUT", init.Layout(request.param))
    monkeypatch.setenv("EVERMATTER_LOG_DIR", str(tmp_path / "log"))
    monkeypatch.delenv("EVERMATTER_DISABLE_QUERY_LOG", raising=False)
    monkeypatch.setenv("EVERMATTER_DISABLE_EMBEDDINGS", "1")
    engine_client = read_engine_client.ReadEngineClient(engine[1])
    engine_client.reopen_store(1)
    with store_vault(tmp_path, monkeypatch, coordinator_url) as root:
        monkeypatch.setattr(capability, "RELEASED", capability.RELEASED | {capability.RECORDS_SUMMARY_V1})
        yield Side(root, engine_client, tmp_path / "log" / "queries.jsonl", LAYOUTS[request.param])


def logged_searches(log: Path) -> list[dict]:
    """What the worker recorded of each search, without the writer's own stamps. A row can hold a line separator."""
    stamps = {"ts", "ts_utc", "outcome", "error_code", "duration_ms", "request_id", "session_id", "timings"}
    rows = [json.loads(line) for line in log.read_text(encoding="utf-8").split("\n") if line] if log.exists() else []
    return [{key: value for key, value in row.items() if key not in stamps} for row in rows]


class Side:
    def __init__(self, root: Path, engine_client, log: Path, folder: str) -> None:
        self.root, self.engine, self.log, self.folder = root, engine_client, log, folder
        #: How many of Python's replies said something of the matches that no hit shows, showed a hit, and were an error.
        self.notices = self.shown = self.errors = 0
        #: How many replies the engine gave while the release gate acted.
        self.gated = 0
        #: The last search with the value of its next page, if Python gave one.
        self.further: dict | None = None

    async def write(self, pages: dict[str, str]) -> None:
        """Write the exact bytes of these pages in one commit and wait for the index."""
        def commit() -> None:
            writes = [vault.PlannedWrite(path=self.root / rel, content=text) for rel, text in pages.items()]
            vault.batch_atomic_write(writes, vault_root=self.root)
        await self.on_store(commit)
        await settled(self.root, list(pages))

    async def begin(self, client, gated: bool = False) -> None:
        """The first write through the service makes the index of pending writes, which the engine asks."""
        await call(client, "create_note", {"title": "First slip", "type": "insight", "unlinked_reason": "standalone",
                                           "content": "A slip.\n\n## Observations\n- [finding] A first slip"})
        if gated:
            await with_a_collection(client, self.root)

    async def remove(self, rel: str) -> None:
        await self.on_store(lambda: commands.op_delete(self.root, path=rel, confirm=True, allow_curated=True, force_orphan=True,
                                                       force_superseded=True))

    async def move(self, rel: str, to: str) -> None:
        await self.on_store(lambda: commands.op_move_file(self.root, old_path=rel, new_path=to, allow_curated=True))

    async def on_store(self, work) -> None:
        await asyncio.to_thread(store_media.on_store_thread, self.root, work)

    async def ask(self, client, args: dict):
        """The engine's answer, Python's reply and what Python logged of the search."""
        served = await asyncio.to_thread(engine_search, self.engine, self.root, args)
        self.gated += served.status == "served" and egress.gate_state(self.root)[1]
        before = len(logged_searches(self.log))
        oracle = await python_search(client, args)
        rows = logged_searches(self.log)[before:]
        self.notices += "notice" in oracle
        self.shown += bool(oracle.get("hits"))
        self.errors += "error" in oracle
        self.further = {**args, "more": oracle["continuation"]} if "continuation" in oracle else None
        return served, oracle, rows[0] if rows else {}


def difference(served, oracle: dict, logged: dict) -> str:
    """How the engine's reply, the units that the door releases by and the row it logs differ from Python's."""
    def lines(value) -> list[str]:
        return json.dumps(value, indent=1, ensure_ascii=False).splitlines()

    found = list(unified_diff(lines(oracle), lines(served.reply), "python", "engine", n=2, lineterm=""))
    if not found and "hits" in oracle:
        units = [json.loads(record["fragment"] or "null") for record in served.records]
        found += [f"no record of hit {hit.get('title')!r}" for hit in oracle["hits"] if hit not in units]
    if bool(served.intents) != bool(logged):
        found.append("only one side logs the search")
    for intent in served.intents or ():
        expected = {"kind": "query_log", **logged}
        wrong = [key for key in {**intent, **expected} if intent.get(key) != expected.get(key)]
        found += unified_diff(lines({key: expected.get(key) for key in wrong}), lines({key: intent.get(key) for key in wrong}),
                              "python log", "engine log", n=2, lineterm="") if wrong else ()
    return "\n".join(found)


async def compared(side: Side, client, args: dict) -> tuple[str, str]:
    """`served`, `same` or the reason of the refusal, and the difference if there is one twice."""
    for attempt in range(2):
        served, oracle, logged = await side.ask(client, args)
        if served.status != "served":
            return f"{served.status}:{served.reason}", ""
        found = difference(served, oracle, logged)
        if not found:
            break
        await asyncio.sleep(0.3 * (1 - attempt))
        await settled(side.root, [])
    return "served", found


# --- The generator ---------------------------------------------------------------------------

#: Labels of observations as people write them: the shipped ones, other spellings of them, and one that nothing declares.
UNIT_LABELS = ("finding", "findings", "Finding", "decision", "risk", "fact", "constraint", "design", "zolvarn")
WORDS = ("harbor tide kelp crane winch barrel lantern quay pilot fee marks measured boats running ran runner stones holds "
         "the a of is what how who and for to on two 7 12 2025 2025-03-01 v1.2 3.5 e-mail don't it's co-op re_use C++ "
         "relational generously skies dying news inning early only singly bias").split()
OTHER = ("Zölvarn zolvarn straße STRASSE café CAFÉ cafe\u0301 naïve Ångström ﬁnch Zorblex™ 20℃ ½ x² №5 Ⅳ 灯台の料金 灯台 料金表 "
         "東京 ポンプ ﾎﾟﾝﾌﾟ 부두 요금 ท่าเรือ ค่าธรรมเนียม बंदरगाह दीपक رصيف الميناء שלום ᾳ λιμάνι порт морской İstanbul ılık "
         "é\u0301 a\u0323\u0302 👩‍🔧 ⚓harbor tide–table “lantern” ‘quay’ … — nbsp\u00a0word zero\u200bwidth soft\u00adhyphen "
         "line\u2028sep para\u2029sep vt\x0bword ff\x0cword nel\u0085word １２３ ＡＢＣ ʼn ǰ Ǆungla ß ẞ ı K Å").split(" ")
TITLES = ("Quay bell", "Tide table", "tide table", "Harbor fee", "Lantern rack", "Kelp plan v1.2", "Crane & winch", "L'été",
          "Fee (old)", "灯台の料金", "Zölvarn", "Zolvarn", "A/B quay", "Pilot: notes", "Quay #7", "The Harbor", "7", "2025-03-01",
          "Straße am Kai", "Cafe\u0301 table", "Café table", "Dr. Vane Holm", "Marta Vane", "index", "log", "Tide  table", "Quay.bell",
          "100% kelp", "Tide [draft]", "x" * 90, "ポンプ場", "ท่าเรือ", "Kelp_census", "“Quoted” fee", "Порт у моря", "fee.md")
DATES = ("2025-02-03", "2025-02-04", "2024-12-31", "2025-01-01", "2024-02-29", "2025-12-31T23:59:59Z", "2026-01-01T00:00:00+02:00",
         "2025-01-01T00:30:00+05:30", "2024-12-31T23:30:00-08:00", "2025-02-04 10:00:00", "2025-02-04T10:00", "2025-02", "2025",
         "'2025-02-04'", "\"2025-02-04T10:00:00Z\"", "2025-02-30", "4 Feb 2025", "", "null", "0001-01-01", "9999-12-31",
         "2025-02-04T10:00:00.5Z", "[2025-02-04]", "20250204", "2027-05-05", "2025-2-4", "true")
KINDS = ("insight", "Insight", " insight ", "source", "entity", "pattern", "decision", "experiment", "failure", "research-note",
         "production-log", "session", "nonsense type", "INSIGHT", "[insight]", "7", "''", "null", "évaluation", "fact")
STATES = ("active", "superseded", "Superseded", "archived", "draft", "retired", "deprecated", "'superseded '", "null", "[superseded]",
          "obsolete", "true", "3", "done", "replaced", "rejected", "resolved", "évolué", "''", "current",
          "2025-02-04", "2025-02-04T10:00:00Z")
TAGS = ("[kelp, harbor]", "kelp", "[Kelp]", "['#kelp']", "[]", "null", "kelp, harbor", "[7, kelp]", "{kelp: 1}", "[' kelp ']", "[[kelp]]",
        "\n  - kelp\n  - quay tag", "[Zölvarn, kelp]", "[2025-02-04]")
PROJECTS = ("tide-pool", "[tide-pool]", "Tide Pool", "[tide-pool, quay]", "null", "''", "7")


class Flavour:
    """The few odd values that one vault holds. One value that the engine does not read makes it refuse most searches,
    so a vault with every odd value would compare nothing."""

    def __init__(self, rng: random.Random) -> None:
        def few(values, plain: int, most: int):
            return (*values[:plain], *rng.sample(values[plain:], rng.randint(0, most)))

        self.other = few(OTHER, 0, 7) or OTHER[:1]
        self.dates, self.kinds, self.states = few(DATES, 6, 2), few(KINDS, 11, 2), few(STATES, 7, 2)
        self.tags, self.projects, self.titles = few(TAGS, 3, 3), few(PROJECTS, 2, 1), few(TITLES, 9, 12)


def some(rng: random.Random, low: int, high: int, odd: float, flavour: Flavour) -> list[str]:
    return [rng.choice(flavour.other) if rng.random() < odd else rng.choice(WORDS) for _ in range(rng.randint(low, high))]


def link_to(rng: random.Random, pages: dict[str, str]) -> str:
    """A link to one of the pages, as people write them, or to none."""
    path, title = rng.choice([*pages.items()]) if pages else ("Nowhere.md", "Nowhere")
    stem = path.removesuffix(".md")
    target = rng.choice((stem, stem, title, title, title.lower(), title.upper(), stem.rpartition("/")[2], path, stem.lower(),
                         "/".join(stem.split("/")[1:]), "/".join(stem.split("/")[-2:]), "No such page", f" {title} ", ""))
    return f"[[{target}{rng.choice(('', '', '', '#Part', '#', '^b1'))}{rng.choice(('', '', '', '|the fee', '|', '|a|b'))}]]"


def body(rng: random.Random, pages: dict[str, str], odd: float, flavour: Flavour) -> str:
    parts = []
    for _ in range(rng.choice((0, 1, 1, 2, 2, 3, 6))):
        text = " ".join(some(rng, 1, rng.choice((4, 12, 60)), odd, flavour))
        kind = rng.random()
        if kind < 0.35:
            parts.append(text + rng.choice((".", "", "!", "?")))
        elif kind < 0.6:
            parts.append(f"{text} {link_to(rng, pages)} {' '.join(some(rng, 0, 8, odd, flavour))}")
        elif kind < 0.68:
            relation = rng.choice(("supports", "contradicts", "Depends on", "supersedes", "relates_to", "part of", "nonsense word"))
            parts.append(f"## Relations\n\n- {relation}: {link_to(rng, pages)}\n- {relation} {link_to(rng, pages)}")
        elif kind < 0.74:
            parts.append(f"## Observations\n\n- [finding] {text} #kelp\n- [decision] {link_to(rng, pages)} {text}")
        elif kind < 0.8:
            parts.append("\n".join(f"[{at}:{rng.randint(0, 59):02}] {' '.join(some(rng, 1, 6, odd, flavour))}" for at in range(rng.randint(1, 5))))
        elif kind < 0.84:
            parts.append(f"```\n{text} {link_to(rng, pages)}\n```" if rng.random() < 0.5 else f"`{text}` and {text}")
        elif kind < 0.88:
            parts.append(f"<!-- {text} {link_to(rng, pages)} -->\n{text}")
        elif kind < 0.92:
            parts.append(f"| {text} | b |\n|---|---|\n| {link_to(rng, pages)} | {text} |")
        elif kind < 0.96:
            parts.append(rng.choice(("filler " * 400, "x" * 5000, "\n" * 40, " " * 300)) + text)
        else:
            parts.append(f"{'#' * rng.randint(1, 7)} {text}")
    return rng.choice(("\n\n", "\n", "\n\n\n")).join(parts)


def page(rng: random.Random, title: str, pages: dict[str, str], odd: float, flavour: Flavour) -> str:
    """The text of one page: front matter as people and tools leave it, then a body."""
    fields = {}
    quoted = rng.choice((title, json.dumps(title), json.dumps(title, ensure_ascii=False)))
    chances = (("type", 0.85, flavour.kinds), ("status", 0.35, flavour.states), ("updated", 0.85, flavour.dates), ("created", 0.3, flavour.dates), ("tags", 0.4, flavour.tags),
               ("project", 0.2, flavour.projects), ("projects", 0.1, flavour.projects), ("aliases", 0.1, flavour.tags), ("source_kind", 0.1, ("session", "paper", "7")))
    for name, chance, values in chances:
        if rng.random() < chance:
            # Most values are ordinary ones, so that most pages rank.
            fields[name] = values[0] if rng.random() < 0.4 else rng.choice(values)
    if rng.random() < 0.8:
        fields["title"] = quoted if rng.random() < 0.7 else json.dumps(title)
    if rng.random() < 0.5:
        fields["exomem_id"] = f"00000000-0000-4000-8000-{rng.randint(1, 10 ** 11):012d}"
    if rng.random() < 0.12:
        fields["superseded_by"] = json.dumps(rng.choice((link_to(rng, pages), [link_to(rng, pages)], "")), ensure_ascii=False)
    if rng.random() < 0.05:
        fields["supersedes"] = json.dumps(link_to(rng, pages), ensure_ascii=False)
    order = list(fields.items())
    rng.shuffle(order)
    header = "".join(f"{name}: {value}\n" for name, value in order)
    if rng.random() < 0.03:
        header += "broken: [a,\n"
    heading = rng.choice((f"# {title}\n\n", f"# {title}\n\n", f"# {title} again\n", "", f"{title}\n===\n\n"))
    text = f"---\n{header}---\n{rng.choice(('', chr(10)))}{heading}{body(rng, pages, odd, flavour)}{rng.choice(('', chr(10)))}"
    if rng.random() < 0.06:
        text = f"{heading}{body(rng, pages, odd, flavour)}\n"
    ends = rng.random()
    if ends < 0.06:
        text = text.replace("\n", "\r\n")
    elif ends < 0.09:
        text = "".join(line.replace("\n", rng.choice(("\n", "\r\n"))) for line in text.splitlines(keepends=True))
    return text if rng.random() > 0.03 else "\ufeff" + text


def file_or_person(rng: random.Random, at: int, base: str, odd: float, flavour: Flavour) -> dict[str, str]:
    """The pages of one file with its frames or parts, or the hub page of a person or a firm."""
    words = lambda low, high: " ".join(some(rng, low, high, odd, flavour))  # noqa: E731
    title = rng.choice(flavour.titles)
    name = f"{rng.choice(('tide table', 'log', 'call.v2', 'harbor'))} {at}"
    kind = rng.choice(("image", "document", "audio", "video", "person", "person", "organization", "talk"))
    if kind in ("person", "organization"):
        title = f"{rng.choice(('Marta', 'Ingrid', 'Oskar', 'Quill', 'Zoë'))} {rng.choice(('Vane', 'Holm', 'Lind', 'Harbor'))}"
        front = {"entity_type": kind, "aliases": rng.choice(([title.split()[0]], title.split()[1], [], None, [7], [f"{title[0]}. {title.split()[1]}"])),
                 "relationship": rng.choice((None, "colleague", "pilot and friend", "")), "status": rng.choice((None, None, "archived", "active")),
                 "affiliation": rng.choice((None, "Brightwater", "[[Tide table]]")), "tags": rng.choice((None, ["crane"], "kelp"))}
        folder = "People" if kind == "person" else "Organizations"
        return {f"{base}Entities/{folder}/{title}.md": file_page(at, title, words(0, 9), **{"type": "entity"} | {k: v for k, v in front.items() if v is not None})}
    turns = "\n".join(f"[{rng.choice(('0', '00', '1:00'))}:{minute:02}] {rng.choice(('', 'Mira: ', '[Tam]: '))}{words(1, 9)}" for minute in range(rng.randint(1, 6)))
    if kind == "talk":
        return {f"{base}Sources/Talks/{name}.md": file_page(at, title, rng.choice((turns, extracted(turns), f"{words(1, 5)}\n\n{turns}")), type="source")}
    suffix = {"image": "png", "document": "pdf", "audio": "m4a", "video": "mp4"}[kind]
    file = f"{base}Evidence/harbor/{name}.{suffix}"
    text = turns if kind in ("audio", "video") else "\n".join(words(1, 20) for _ in range(rng.randint(1, 40)))
    text = rng.choice((extracted(text), extracted(text, words(1, 6)), text, extracted("")))
    front = {"media_type": kind, "evidence_file": file, "updated": rng.choice(flavour.dates[:4])}
    if rng.random() < 0.4:
        front |= {"capture_date": rng.choice(("2024-12-31", "2025-01-01", "2024", "")), "capture_date_source": rng.choice(("exif", "user", "")),
                  "capture_time": rng.choice(("2024-12-31T23:59:59+03:00", "2025-01-01 00:00", "2025-01-01T00:00:00Z", "noon"))}
    if rng.random() < 0.4:
        front["ocr_confidence"] = rng.choice((41.5, 0, 99, "low"))
    made = {f"{file}.md": file_page(at, title, text, **front)}
    if kind == "video":
        for second in rng.sample((1.0, 12.5, 48.0, 3600.0), rng.randint(0, 3)):
            frame = f"{file}.frame-{int(second)}.png"
            made[f"{frame}.md"] = file_page(at + 10 ** 6 + int(second), f"{title} at {second}", extracted(words(1, 9)), parent_media=file,
                                            media_type="image", evidence_file=frame, frame_ts=second)
    if kind == "document" and rng.random() < 0.5:
        total = rng.randint(2, 3)
        made[f"{file}.md"] = file_page(at, title, extracted(words(1, 9)), **front, extraction_parts=rng.choice((total, total, 2)),
                                       next_part=f".{name}.pdf.parts/part-02.md")
        for number in range(2, total + 1):
            made[f"{base}Evidence/harbor/.{name}.pdf.parts/part-{number:02d}.md"] = extraction_parts.render_part(
                artifact_name=f"{name}.pdf", source_name=f"{name}.pdf.md", inherited={"type": "source"}, number=number, total=total,
                text=words(3, 60), next_link=None, exomem_id=f"00000000-0000-4000-8000-{at + 10 ** 7 * number:012d}", date_iso="2025-02-04")
    return made


def folders(layout: str) -> tuple[str, ...]:
    if layout == "nested":
        inside = ("Notes/Insights", "Notes/Insights", "Notes/Patterns", "Sources/Articles", "Sources/Sessions", "Entities/People",
                  "Evidence/harbor", "Notes/Insights/Old quay", "_archive/2024", "Capture")
        return (*(f"Knowledge Base/{name}" for name in inside), "Outside", "Knowledge Base")
    return ("Insights", "Insights", "Patterns", "Sources/Articles", "Sources/Sessions", "Entities/People", "Evidence/harbor",
            "Insights/Old quay", "_archive/2024", "Capture", "Loose folder")


def request(rng: random.Random, pages: dict[str, str], flavour: Flavour) -> dict:
    """A search as an agent may send it."""
    title = rng.choice([*pages.values()] or ["Lantern rack"])
    words = some(rng, 1, rng.choice((1, 2, 3, 5, 9)), 0.1, flavour)
    query = rng.choice((
        " ".join(words), " ".join(words), " ".join(words), title, title.lower(), f"{title} {words[0]}", f'"{" ".join(words)}"',
        f'"{title}" {words[0]}', f"latest {title}", f"links to {title}", f"what is {title}?", f"who is {title}", f"the colleague {title.split()[0]}", f"two colleagues at the {words[0]}", " ".join(words).upper(),
        f"[[{title}]]", f"when did the {words[0]} change", f"recent {words[0]}", f"{words[0]}s {words[-1]}ing", f"  {words[0]}\t{words[-1]}\n",
        f"{words[0]}, {words[-1]}.", f'{words[0]}"{words[-1]}', "the", f"what supports the {words[0]}", f"yesterday {words[0]}",
        f"{words[0]} in 2025", f"{words[0]} " * 20, words[0][:2], words[0][:1], f"-{words[0]}", f"{words[0]}*", f"NOT {words[0]} OR {words[-1]}",
    ))
    args = {"query": query}
    if rng.random() < 0.5:
        args["limit"] = rng.choice((1, 2, 3, 5, 10, 20, 100, 500))
    if rng.random() < 0.4:
        args["detail"] = rng.choice(("full", "full", "compact"))
    if rng.random() < 0.18:
        args["types"] = rng.sample(("insight", "Insight", "source", " pattern ", "entity", "7", "nonsense type", ""), rng.randint(1, 2))
    if rng.random() < 0.12:
        args["tags"] = rng.sample(("kelp", "Kelp", "#kelp", "harbor", "quay tag", " kelp ", "7"), rng.randint(1, 2))
    if rng.random() < 0.04:
        args["file_types"] = [rng.choice(("pdf", "image", "md", "note", "markdown"))]
    options = {}
    if rng.random() < 0.2:
        options["scope"] = rng.choice(("vault", "vault", "kb"))
    if rng.random() < 0.3 or len(query.split()) > 5:
        options["rerank"] = False
    if rng.random() < 0.04:
        options["exclude_file_types"] = [rng.choice(("pdf", "image", "md", "note"))]
    return {**args, "options": options} if options else args


def page_of_units(rng: random.Random, title: str, pages: dict[str, str], odd: float, flavour: Flavour) -> str:
    """A page as above that also holds observations and headed statements, as people write their labels."""
    units = []
    for _ in range(rng.choice((0, 1, 2, 5))):
        words = " ".join(some(rng, 1, 9, odd / 4, flavour))
        labels = rng.sample(UNIT_LABELS, rng.choice((1, 1, 2, 3)))
        end = rng.choice(("", "", " #kelp", " (at the quay)", " ^slip", f" {link_to(rng, pages)}" if rng.random() < 0.2 else ""))
        if rng.random() < 0.6:
            units.append(f"- [{rng.choice((', ', ',')).join(labels)}] {words}{end}")
        else:
            rows = rng.sample(("- id: plan", f"- category: {', '.join(labels)}", "- tags: kelp, harbor", "- context: at dusk"), rng.randint(0, 3))
            units.append("\n".join((f"\n## {rng.choice(('Decision', 'Finding', 'Open question', 'Tide', 'decision'))}\n", *rows, "", words, "")))
    return page(rng, title, pages, odd / 4, flavour) + "\n\n" + "\n".join(units) + "\n"


def newer_request(rng: random.Random, pages: dict[str, str], flavour: Flavour) -> dict:
    """A search in a form that the engine took over later: by category or kind, or with a limit below one."""
    args = request(rng, pages, flavour)
    if rng.random() < 0.25:
        return args | {"limit": rng.choice((0, 0, -1, -7, -(2 ** 63)))} | rng.choice(({}, {"more": None}))
    options = {name: args.get("options", {})[name] for name in ("scope", "rerank") if name in args.get("options", {})}
    axis = rng.random()
    if axis < 0.7:
        options["categories"] = rng.sample(UNIT_LABELS, rng.choice((1, 1, 2)))
    if axis > 0.5:
        options["kinds"] = rng.sample(("observation", "Observation", "decision", "finding", "open question", "tide"), rng.choice((1, 1, 2)))
    options |= rng.choice(({}, {}, {"mode": "keyword"}, {"mode": "hybrid"}, {"result_level": "unit"}, {"result_level": "auto"}))
    asked = {name: args[name] for name in ("limit", "detail", "types", "tags") if name in args}
    if rng.random() < 0.15:
        asked["projects"] = [rng.choice(("tide-pool", "quay", "nonsense"))]
    if rng.random() < 0.5:
        asked["query"] = rng.choice((args["query"], " ".join(some(rng, 1, 2, 0, flavour)), " "))
    if rng.random() < 0.15:
        asked["filters"] = expression(rng, 1)
    return asked | {"options": options}


def project_request(rng: random.Random, pages: dict[str, str], flavour: Flavour) -> dict:
    """A search within a project, which also counts the matches that belong to none."""
    return request(rng, pages, flavour) | {"projects": rng.choice((["tide-pool"], [" tide-pool "], ["quay", "tide-pool"], ["nonsense"]))}


#: What an expression can ask of a page, by the field.
STATED = {
    "page.type": (*KINDS[:5], "ins"), "page.status": (*STATES[:7], ""), "page.file_type": ("image", "Image", "pdf", "md", "video"),
    "page.source_kind": ("session", "paper", "Paper"), "page.domain": ("harbor", "Harbor works", "Zölvarn"), "page.capture_date_source": ("exif", "user"),
    "page.project": ("tide-pool", " Tide Pool ", "quay"), "page.tags": ("kelp", "Kelp", "quay tag", "harbor"), "page.speakers": ("Mira", "tam"),
}


def page_of_facts(rng: random.Random, title: str, pages: dict[str, str], odd: float, flavour: Flavour) -> str:
    """A page as above that also states its domain, its speakers and how its day was found."""
    values = {"domain": ("harbor", "Harbor works", "Zölvarn", "[harbor]"), "speakers": ("[Mira, Tam]", "Mira", "[]"),
              "capture_date_source": ("exif", "user", "null")}
    facts = "".join(f"{name}: {rng.choice(stated)}\n" for name, stated in values.items() if rng.random() < 0.4)
    return page(rng, title, pages, odd, flavour).replace("---\n", f"---\n{facts}", 1)


def expression(rng: random.Random, levels: int) -> dict:
    """Tests on what a page states of itself, alone or joined, and now and then one that the engine leaves to Python."""
    join = rng.choice(("$and", "$or", "$not")) if levels and rng.random() < 0.5 else None
    if join:
        return {join: expression(rng, levels - 1) if join == "$not" else [expression(rng, levels - 1) for _ in range(rng.randint(1, 3))]}
    tests = {}
    for field in rng.sample([*STATED], rng.choice((1, 1, 2))):
        values, many = STATED[field], field in ("page.project", "page.tags", "page.speakers")
        some_of = rng.sample(values, rng.randint(1, 2))
        tests[field] = rng.choice((
            {"$in": some_of}, {"$exists": rng.random() < 0.5}, {"$contains": some_of[0][:rng.choice((3, 99))]},
            {"$all": some_of} if many else {"$eq": some_of[0]}, {"$all": some_of[:1]} if many else {"$ne": some_of[0]},
            {"$in": values[:3], "$exists": True}))
    if rng.random() < 0.03:
        tests["page.updated"] = {"$exists": True}
    return tests


def filter_request(rng: random.Random, pages: dict[str, str], flavour: Flavour) -> dict:
    """A search whose pages must pass an expression, or that names a field which no page has."""
    args = rng.choice((request, request, project_request, listing_request))(rng, pages, flavour)
    unknown = rng.choice(("status", "type", "x-harbor.fee", "it's", "page.colour"))
    return args | {"filters": {unknown: rng.choice(("active", {"$eq": 1}, None))} if rng.random() < 0.15 else expression(rng, 2)}


def unit_request(rng: random.Random, pages: dict[str, str], flavour: Flavour) -> dict:
    """A search that ranks units by words, or a list of them that words or facts of the pages cut."""
    drawn = request(rng, pages, flavour)
    args = {name: drawn[name] for name in ("types", "tags") if name in drawn and rng.random() < 0.5}
    if rng.random() < 0.7:
        args["limit"] = rng.choice((1, 2, 3, 5, 100))
    if rng.random() < 0.3:
        args["filters"] = expression(rng, 1)
    options = {name: drawn["options"][name] for name in ("scope", "rerank") if name in drawn.get("options", {}) and rng.random() < 0.4}
    form = rng.random()
    if form < 0.5:
        return args | {"query": " ".join(some(rng, 1, 3, 0, flavour)), "options": options | {"result_level": "unit"}}
    if rng.random() < 0.3:
        args["projects"] = [rng.choice(("tide-pool", "quay", "nonsense"))]
    if form < 0.8:
        args["query"], options["mode"] = " ".join(some(rng, 1, 2, 0, flavour))[:rng.choice((2, 4, 99))], "keyword"
    if rng.random() < 0.5:
        options["categories"] = rng.sample(UNIT_LABELS, rng.choice((1, 3)))
        options |= rng.choice(({}, {}, {"widen_categories": True}))
    else:
        options["kinds"] = rng.sample(("observation", "Observation", "decision", "finding"), rng.choice((1, 2)))
    return args | {"options": options}


def counting_request(rng: random.Random, pages: dict[str, str], flavour: Flavour) -> dict:
    """A request for the numbers of the categories in place of hits, some of which Python refuses."""
    drawn = rng.choice((unit_request, filter_request, project_request))(rng, pages, flavour)
    args = {name: drawn[name] for name in ("types", "tags", "projects", "filters", "limit") if name in drawn and rng.random() < 0.5}
    options = {name: drawn["options"][name] for name in ("scope", "rerank", "kinds", "mode") if name in drawn.get("options", {})}
    if rng.random() < 0.5:
        options["categories"] = rng.sample((*UNIT_LABELS, "open question", "tide", "nowhere", ""), rng.choice((1, 2, 5)))
    if rng.random() < 0.1:
        options |= rng.choice(({"result_level": "unit"}, {"result_level": "passage"}, {"widen_categories": True}, {"categories": ["7"]}))
    if rng.random() < 0.1:
        args |= rng.choice(({"query": "kelp"}, {"query": " "}, {"more": "ul1.invented"}))
    return args | {"options": options | {"list_categories": True}}


def listing_request(rng: random.Random, pages: dict[str, str], flavour: Flavour) -> dict:
    """A search without words, which lists the newest pages."""
    args = request(rng, pages, flavour)
    del args["query"]
    args |= rng.choice(({}, {"query": ""}, {"query": ""}, {"query": None}, {"query": " \t"}))
    if rng.random() < 0.2:
        args["projects"] = [rng.choice(("tide-pool", "quay", "nonsense"))]
    if rng.random() < 0.05:
        args["limit"] = rng.choice((0, -1))
    return args


class Tally:
    """What the generator compared, and each difference with the vault that shows it."""

    def __init__(self) -> None:
        self.vaults = self.requests = self.further = 0
        self.outcomes: Counter = Counter()
        self.found: list[dict] = []


async def generate(side: Side, client, rng: random.Random, tally: Tally, until: float, asked: int = 40, layout: str = "nested",
                   asks=request, writes=page, compared=compared, walks: float = 0, least: int = 80) -> None:
    """Change the vault and ask it, again and again, until the time `until`, and at least `least` times: `writes` draws a page,
    `asks` a search or another request, and `compared` puts it to both sides. A share `walks` of the searches asks for the
    next page of the one before."""
    flavour = Flavour(rng)
    files = rng.random() < 0.6
    pages: dict[str, str] = {}
    texts: dict[str, str] = {}

    def leave(document: str) -> None:
        """The parts of a document go with it when it is deleted or moved."""
        folder = f"{extraction_parts.folder_for(Path(document)).as_posix()}/"
        for part in [path for path in pages if path.startswith(folder)]:
            pages.pop(part), texts.pop(part)

    while time.monotonic() < until or tally.requests < least:
        odd = rng.choice((0.0, 0.03, 0.2))
        batch = {}
        for _ in range(rng.choice((1, 3, 8, 14)) if pages else 10):
            title = rng.choice(flavour.titles)
            name = title if rng.random() < 0.6 else rng.choice(flavour.titles)
            name = "".join(c for c in name if c not in '/:#[]|"“”?*%')[:80].strip(" .") or "Loose"
            path = rng.choice([*pages]) if pages and rng.random() < 0.3 else f"{rng.choice(folders(layout))}/{name}.md"
            batch[path] = title
        known = {**pages, **batch}
        written = {path: writes(rng, title, known, odd, flavour) for path, title in batch.items()}
        for path, text in written.items():
            try:
                await side.write({path: text})
            except AssertionError:
                raise
            except Exception as refusal:  # noqa: BLE001 - the store refuses some names and texts; they make no vault
                tally.outcomes[f"write:{type(refusal).__name__}"] += 1
                continue
            pages[path], texts[path] = batch[path], text
        base = "Knowledge Base/" if layout == "nested" else ""
        for _ in range(rng.choice((0, 0, 1, 2, 4)) if files else 0):
            made = file_or_person(rng, rng.randint(1, 10 ** 5), base, odd, flavour)
            await side.write(made)
            texts |= made
            pages |= {path: re.search('title: "?(.*?)"?\n', text)[1] for path, text in made.items()}
        for path in rng.sample([*pages], min(len(pages), rng.choice((0, 0, 1, 2)))):
            try:
                await side.remove(path)
            except Exception as refusal:  # noqa: BLE001 - as above
                tally.outcomes[f"remove:{refusal}"[:60]] += 1
                continue
            pages.pop(path), texts.pop(path), leave(path)
            tally.outcomes["removed"] += 1
        for path in rng.sample([*pages], min(len(pages), rng.choice((0, 0, 1, 2)))):
            moved = f"{rng.choice(folders(layout))}/Moved {rng.randint(1, 99)}.md"
            try:
                await side.move(path, moved)
            except Exception as refusal:  # noqa: BLE001 - as above
                tally.outcomes[f"move:{refusal}"[:60]] += 1
                continue
            pages[moved], texts[moved] = pages.pop(path), texts.pop(path)
            leave(path)
            tally.outcomes["moved"] += 1
        await settled(side.root, [*pages])
        tally.vaults += 1
        for _ in range(asked):
            args = side.further if walks and side.further and rng.random() < walks else asks(rng, pages, flavour)
            tally.further += "more" in args
            outcome, found = await compared(side, client, args)
            tally.requests += 1
            tally.outcomes[outcome] += 1
            if found:
                tally.found.append({"args": args, "difference": found, "texts": dict(texts)})
            if time.monotonic() > until and tally.requests >= least:
                break


def test_generated_vaults_and_searches_agree(side):
    """A short run of the generator from a fixed seed. Each difference prints its search and its vault."""
    tally = Tally()

    async def run() -> None:
        async with serving() as client:
            await side.begin(client)
            await generate(side, client, random.Random(20250204), tally, time.monotonic() + 35)

    asyncio.run(run())
    assert not tally.found, json.dumps(tally.found[0], indent=1, ensure_ascii=False)
    assert tally.outcomes["served"] > 40, tally.outcomes


def test_generated_vaults_and_the_newer_searches_agree(side):
    """The same over pages with labelled statements, with searches by category and kind and limits below one.

    It gets twice the time, because about half of what it asks has an option that the engine leaves to Python."""
    tally = Tally()

    async def run() -> None:
        async with serving() as client:
            await side.begin(client)
            await generate(side, client, random.Random(20250311), tally, time.monotonic() + 70,
                           asks=newer_request, writes=page_of_units)

    asyncio.run(run())
    assert not tally.found, json.dumps(tally.found[0], indent=1, ensure_ascii=False)
    assert tally.outcomes["served"] > 30, tally.outcomes


def test_generated_vaults_and_the_lists_of_their_newest_pages_agree(side):
    """The same with searches without words."""
    tally = Tally()

    async def run() -> None:
        async with serving() as client:
            await side.begin(client)
            await generate(side, client, random.Random(20250408), tally, time.monotonic() + 35, asks=listing_request)

    asyncio.run(run())
    assert not tally.found, json.dumps(tally.found[0], indent=1, ensure_ascii=False)
    assert tally.outcomes["served"] > 20, tally.outcomes


def test_generated_vaults_and_the_searches_within_projects_agree(side):
    """The same with a project filter: Python counts the matches of no project by a second search, by the words alone."""
    tally = Tally()

    async def run() -> None:
        async with serving() as client:
            await side.begin(client)
            await generate(side, client, random.Random(20250602), tally, time.monotonic() + 35, asks=project_request)

    asyncio.run(run())
    assert not tally.found, json.dumps(tally.found[0], indent=1, ensure_ascii=False)
    assert tally.outcomes["served"] > 30, tally.outcomes
    assert side.notices > 15, f"control: Python counted such matches in {side.notices} replies"


def test_generated_vaults_and_the_searches_with_an_expression_agree(side):
    """The same with an expression of filters: a wrong test shows pages that the caller left out, or hides some."""
    tally = Tally()

    async def run() -> None:
        async with serving() as client:
            await side.begin(client)
            await generate(side, client, random.Random(20250714), tally, time.monotonic() + 35, asks=filter_request, writes=page_of_facts,
                           least=160)

    asyncio.run(run())
    assert not tally.found, json.dumps(tally.found[0], indent=1, ensure_ascii=False)
    assert tally.outcomes["served"] > 60, tally.outcomes
    assert side.shown > 20 and side.errors > 3, f"control: Python showed a hit in {side.shown} replies and refused {side.errors}"


@pytest.mark.parametrize("gated", (False, True))
def test_generated_vaults_and_the_searches_of_units_agree(side, gated):
    """The same with units ranked by words and cut lists of them, and their further pages: a wrong order or window loses or
    repeats a unit from one page to the next."""
    tally = Tally()

    async def run() -> None:
        async with serving() as client:
            await side.begin(client, gated)
            await generate(side, client, random.Random(20250821), tally, time.monotonic() + 45, asks=unit_request,
                           writes=page_of_units, walks=0.6, least=160)

    asyncio.run(run())
    assert not tally.found, json.dumps(tally.found[0], indent=1, ensure_ascii=False)
    assert tally.outcomes["served"] > 60, tally.outcomes
    assert side.shown > 40 and tally.further > 10, f"control: a hit in {side.shown} replies, {tally.further} further pages"
    assert (side.gated > 40) == gated, f"control: the release gate acted on {side.gated} replies"


@pytest.mark.parametrize("gated", (False, True))
def test_generated_vaults_and_the_numbers_of_their_categories_agree(side, gated):
    """The same with the numbers of the categories in place of hits: a wrong one tells a person that something is in use
    which no list then shows, or the other way round."""
    tally = Tally()
    counted: Counter = Counter()

    def asks(rng: random.Random, pages: dict[str, str], flavour: Flavour) -> dict:
        args = counting_request(rng, pages, flavour)
        counted["named" if args["options"].get("categories") else "most used"] += 1
        return args

    async def run() -> None:
        async with serving() as client:
            await side.begin(client, gated)
            await generate(side, client, random.Random(20250917), tally, time.monotonic() + 45, asks=asks, writes=page_of_units,
                           least=160)

    asyncio.run(run())
    assert not tally.found, json.dumps(tally.found[0], indent=1, ensure_ascii=False)
    assert tally.outcomes["served"] > 60 and min(counted.values()) > 20, (tally.outcomes, counted)
    assert side.errors > 3 and (side.gated > 40) == gated, f"control: {side.errors} refusals, {side.gated} replies while the gate acted"


# --- What the generator found ----------------------------------------------------------------

#: A search that only a dataset can answer. Python reads the kept values on it, so that later ones find them ready.
WARMING = {"query": "supplier 1234567"}


async def file_dataset(side: Side, client, name: str, held) -> str:
    card = await filed(side.root, name, held)
    await settled(side.root, [card])
    await python_search(client, WARMING)
    return card


def titles(reply: dict) -> list[str]:
    return [hit["title"] for hit in reply["hits"]]


def test_a_dataset_filed_after_the_first_value_search_is_found(side):
    """A person files a table, searches it, files a second table and searches a value of that one. An engine that keeps the
    list of tables while no collection is written says that there is no match."""
    async def run() -> None:
        async with serving() as client:
            await side.begin(client)
            await file_dataset(side, client, "first.json", [{"name": "Brightwater"}])
            served, oracle, _ = await side.ask(client, {"query": "brightwater"})
            assert served.status == "served" and titles(served.reply) == titles(oracle) == ["Evidence: first.json"]
            await file_dataset(side, client, "second.json", [{"name": "Merrow"}])
            # A note moves the revision of the pages and not that of the collections.
            await side.write({f"{side.folder}/Quay bell.md": file_page(1, "Quay bell", "A bell.", type="insight")})
            served, oracle, _ = await side.ask(client, {"query": "merrow"})
            assert titles(oracle) == ["Evidence: second.json"]
            assert served.status == "served" and titles(served.reply) == titles(oracle), served

    asyncio.run(run())


@pytest.mark.parametrize("field, value", [("inspection_status", "failed"), ("type", "insight")])
def test_a_dataset_that_no_longer_counts_is_not_shown(side, field, value):
    """The card of a searched table changes: its inspection failed, or it is no Source any more. An engine that keeps the
    list of tables goes on to show the values of this one, and says nothing of the change."""
    async def run() -> None:
        async with serving() as client:
            await side.begin(client)
            card = await file_dataset(side, client, "first.json", [{"name": "Brightwater"}])
            served, oracle, _ = await side.ask(client, {"query": "brightwater"})
            assert served.status == "served" and titles(served.reply) == titles(oracle) == ["Evidence: first.json"]
            text, changed = re.subn(rf"\n{field}: .*", f"\n{field}: {value}", (side.root / card).read_text(encoding="utf-8"), count=1)
            assert changed == 1
            await side.write({card: text})
            await python_search(client, WARMING)
            for _ in range(3):
                served, oracle, _ = await side.ask(client, {"query": "brightwater"})
                assert titles(oracle) == []
                if served.status == "served":
                    break
                await asyncio.sleep(0.3)
            assert served.status == "served" and titles(served.reply) == [], served

    asyncio.run(run())


def test_an_excerpt_of_a_dataset_keeps_a_link_as_it_is_recorded(side):
    """A table holds the text ``[[Page one]]``, the file name of a page with the title Harbor fee. A person who sees
    ``[[Harbor fee]]`` in the excerpt is told a value that the table does not hold."""
    async def run() -> None:
        async with serving() as client:
            await side.begin(client)
            await side.write({f"{side.folder}/Page one.md": file_page(1, "Harbor fee", "A fee.", type="insight")})
            await file_dataset(side, client, "birds.json", [{"name": "Avocet", "seen": "[[Page one]]"}])
            served, oracle, _ = await side.ask(client, {"query": "avocet"})
            assert [hit["excerpt"] for hit in oracle["hits"]] == ["name: Avocet seen: [[Page one]]"]
            assert served.status == "served", served.reason
            assert [hit["excerpt"] for hit in served.reply["hits"]] == ["name: Avocet seen: [[Page one]]"]

    asyncio.run(run())


@pytest.mark.parametrize("file, link, status", [
    ("Shed one.md", "Shed one.MD", "served"), ("Shed one.md", "Shed one.md.md", "served"), ("Shed one.MD", "Shed one", "not_served")])
def test_an_excerpt_shows_the_title_of_a_link_however_an_ending_is_written(side, file, link, status):
    """A link or a file ends in ``.MD``, or a link ends twice. Python shows the title of the page there. A person who sees
    the file name instead does not learn which page the note means. The engine leaves such a file to Python."""
    async def run() -> None:
        async with serving() as client:
            await side.begin(client)
            await side.write({
                f"{side.folder}/{file}": file_page(1, "Harbor fee", "A fee.", type="insight"),
                f"{side.folder}/Quay bell.md": file_page(2, "Quay bell", f"A numbat sat by [[{link}]] all day.", type="insight")})
            served, oracle, logged = await side.ask(client, {"query": "numbat"})
            assert "[[Harbor fee]]" in oracle["hits"][0]["excerpt"], "control: Python shows the title"
            assert served.status == status, served
            assert status == "not_served" or not difference(served, oracle, logged)

    asyncio.run(run())


#: What a page says of another page by a name that a file of the owner's own can have too: the pages of the vault without
#: their folder or with it, the search, the file, and what Python's hits hold only while no such file is there.
NAMESAKES = {
    "title": ({"Shed one.md": file_page(1, "Harbor fee", "A fee.", type="insight"),
               "Quay bell.md": file_page(2, "Quay bell", "A numbat sat by [[Shed one]] all day.", type="insight")},
              "numbat", "Shed one.md", "[[Harbor fee]]"),
    "picture": ({f"{KEPT}/mole.png.md": file_page(1, "Mole", "Worn stones.", media_type="image", evidence_file=f"{KEPT}/mole.png"),
                 "Stone album.md": file_page(2, "Stone album", "A numbat stands on [[mole.png]] here.", type="insight")},
                "numbat", "mole.png.md", '"pictures"'),
    "replacement": ({"Season lamp.md": file_page(1, "Season lamp", "A gas lamp for the pier.", type="insight"),
                     "Old lamp.md": file_page(2, "Old lamp", "A numbat holds it.", type="insight", status="superseded",
                                              superseded_by=["[[Season lamp]]"])},
                    "numbat", "Season lamp.md", ""),
    # A captured conversation leads the note that cites it.
    "conversation": ({f"{TALKS}/Hoist call.md": file_page(1, "Hoist call", extracted(
                          "[00:00] Mira: The foreman wants a second hoist.\n[00:20] Tam: The hoist costs too much.\n[00:40] Mira: Agreed.")),
                      "Hoist decision.md": file_page(2, "Foreman hoist", "The foreman hoist waits. The hoist costs. The foreman "
                                                     "wants a second hoist.", type="insight", sources=["[[Hoist call]]"])},
                     "foreman wants a second hoist", "Hoist call.md", None),
}


@pytest.mark.parametrize("name", NAMESAKES)
def test_a_link_by_a_name_that_a_file_outside_of_the_store_has_is_left_to_python(side, name):
    """The owner keeps files of their own beside the managed folder. When one has the name of a page, Python takes a link by
    that name for ambiguous: it shows no title and no picture, and moves no conversation above its note. An engine that
    asks the store alone tells the person of a page that the link may not mean."""
    pages, query, file, only = NAMESAKES[name]

    async def run() -> None:
        async with serving() as client:
            await side.begin(client)
            await side.write({at if "/" in at else f"{side.folder}/{at}": text for at, text in pages.items()})
            assert await compared(side, client, {"query": query}) == ("served", "")
            _, alone, _ = await side.ask(client, {"query": query})
            own = side.root / "Workshop" / file
            own.parent.mkdir()
            own.write_text(file_page(3, "What the tide brings", "Of my own.", type="insight"), encoding="utf-8")
            # Python makes its index of the names again after a commit.
            await side.write({f"{side.folder}/Quay flag.md": file_page(4, "Quay flag", "A flag.", type="insight")})
            served, beside, _ = await side.ask(client, {"query": query})
            if only is None:
                assert titles(alone) == [*reversed(titles(beside))], "control: Python changes the order of the two"
            else:
                assert only in json.dumps(alone["hits"]) and (not only or only not in json.dumps(beside["hits"])), "control"
            assert (served.status, served.reason) == ("not_served", "page_unported"), difference(served, beside, {})

    asyncio.run(run())


@pytest.mark.parametrize("letter", ["\u0c5c", "\u0cdc", "\u088f", "\u209e", "\U0002b73a", "\U0002cea2"],
                         ids=lambda letter: f"U+{ord(letter):04X}")
def test_a_letter_that_python_does_not_know_is_left_to_python(side, letter):
    """A query holds a letter that Unicode got after the version that Python carries. Python reads it as a gap, so it
    finds the page with the two words. An engine that reads one long word tells the person that nothing was found."""
    async def run() -> None:
        async with serving() as client:
            await side.begin(client)
            await side.write({
                f"{side.folder}/Quay {number}.md": file_page(number, f"Quay {number}", text, type="insight")
                for number, text in enumerate(("A kelpaq and a strand.", "Only a kelpaq.", "Only a strand."), start=1)})
            query = {"query": f"kelpaq{letter}strand"}
            served, oracle, _ = await side.ask(client, query)
            assert oracle["hits"]
            assert (served.status, served.reason) == ("not_served", "question_unicode_version")

    asyncio.run(run())


@pytest.mark.parametrize("status", ["2024-01-05", "2024-01-05T10:00:00Z", "7", "true", "[superseded]", "{superseded: 1}"])
def test_a_status_that_is_no_text_is_no_status(side, status):
    """A page has a bare date, a number or a list as its status. A search that shows it, or that ranks the page as a
    replaced one, says of the page what Python does not."""
    async def run() -> None:
        async with serving() as client:
            await side.begin(client)
            text = file_page(1, "Quay bell", "A brass lantern.", type="insight", status="dated")
            assert text.count("\nstatus: ") == 1
            await side.write({f"{side.folder}/Quay bell.md": re.sub(r"\nstatus: .*", f"\nstatus: {status}", text)})
            assert await compared(side, client, {"query": "lantern"}) == ("served", "")

    asyncio.run(run())


def test_the_statements_of_a_page_with_another_line_break_are_left_to_python(side):
    """A pasted text brings a line separator into the second of three statements. Python counts the lines of the third in two
    ways, gives none of the page's statements and says that pages may be missing. An engine that shows the first does not."""
    async def run() -> None:
        async with serving() as client:
            await side.begin(client)
            text = "## Observations\n\n- [risk] the lantern leaks\n- [fact] the kelp{}drifts\n- [fact] the tide turns"
            search = {"query": "lantern", "options": {"categories": ["risk"]}}
            await side.write({f"{side.folder}/Quay bell.md": file_page(1, "Quay bell", text.format(" "), type="insight")})
            served, oracle, logged = await side.ask(client, search)
            assert len(oracle["hits"]) == 1 and not difference(served, oracle, logged), "control"
            await side.write({f"{side.folder}/Quay bell.md": file_page(1, "Quay bell", text.format("\u2028"), type="insight")})
            served, oracle, _ = await side.ask(client, search)
            assert oracle["hits"] == [] and "may miss" in oracle["notice"], oracle
            assert (served.status, served.reason) == ("not_served", "page_unported"), served

    asyncio.run(run())


#: A question as a person writes one, of sixty-two words. It says ``the`` fifteen times.
ORDINARY = ("Which notes say what the harbor keeper wrote about the tide and the kelp on the morning when the storm took the old"
            " crane from the harbor wall, who repaired the crane after the tide went out, what did the repair of the wall and"
            " the crane cost the harbor, and where is the list of the people who helped with it?")


def test_a_pasted_text_does_not_hold_the_engine_where_a_page_is_long(side):
    """The long page used to block one FTS step. Preserve the ordinary answer and serve the pasted question in time."""
    async def run() -> None:
        async with serving() as client:
            await side.begin(client)
            pages = {f"{side.folder}/Bolt {at}.md": file_page(at, f"Bolt {at}", f"Harbor tide kelp crane {at}.", type="insight")
                     for at in range(1, 9)}
            pages[f"{side.folder}/Long tide.md"] = file_page(9, "Long tide", "harbor tide kelp. " * 16_000, type="insight")
            await side.write(pages)
            assert await compared(side, client, {"query": ORDINARY}) == ("served", "")
            pasted = {"query": "harbor tide " * 200}
            start = time.perf_counter()
            served = await asyncio.to_thread(engine_search, side.engine, side.root, pasted)
            assert (served.status, served.reason) == ("served", None)
            assert time.perf_counter() - start < 2
            assert served.reply["hits"] and served.records

    asyncio.run(run())


def test_drawn_questions_with_unicode_and_long_text(side):
    seed = 628_419
    draws = random.Random(seed)
    print(f"search questions seed={seed} requests=240")
    pairs = (
        ("cafe\u0301", "Café"), ("ǰavren", "ǰavren"), ("ſilmek", "silmek"),
        ("İldev", "İldev"), ("ꭰꭱ", "ᎠᎡ"), ("velk²", "velk²"),
        ("silmⅣ", "silmiv"), ("𐐀𐐁", "𐐨𐐩"), ("velk\u200d", "velk"),
        ("velk㐀字", "velk㐀字"), ("morlen™silm", "morlen silm"), ("morlenα", "morlenα"),
    )

    async def run():
        async with serving() as client:
            await side.begin(client)
            await side.write({
                f"{side.folder}/Ledger {index}.md": file_page(index, f"Ledger {index}", f"Zelquar {body} narvem.", type="insight")
                for index, (_, body) in enumerate(pairs, 40)
            })
            for at in range(240):
                needle, _ = draws.choice(pairs)
                gap = draws.choice((" ", "\t", "\u2002", "\x1c"))
                extra = draws.choice(("Zelquar", "narvem"))
                phrase = draws.choice((needle, f'" {needle} "', f'{needle}{gap}{extra}'))
                if at % 12 == 0:
                    phrase = gap.join([phrase, *([extra, needle] * 100)])
                args = {"query": phrase, "limit": draws.randint(1, 5), "options": {"rerank": False}}
                served, oracle, logged = await side.ask(client, args)
                same_search(oracle, served, logged, repr(args))
    asyncio.run(run())


@pytest.mark.parametrize(("query", "reason"), [
    ("ᾳνερα", "question_stemmer"), ("ꙗром", "question_stemmer"),
    ("մելվան", "question_stemmer"), ("２ colleague", "question_numeric_cue"),
])
def test_unported_question_forms_have_their_own_reason(side, query, reason):
    async def run():
        async with serving() as client:
            await side.begin(client)
            served, _, _ = await side.ask(client, {"query": query})
            assert (served.status, served.reason, served.reply) == ("not_served", reason, None)
    asyncio.run(run())


def test_a_deleted_hit_is_absent_from_the_reply_and_release_records(side):
    async def run():
        async with serving() as client:
            await side.begin(client)
            old, kept = (f"{side.folder}/{name}.md" for name in ("Velqen ledger", "Velqen inventory"))
            await side.write({
                old: file_page(32, "Velqen ledger", "Café velqen carries the lost receipt.", type="insight"),
                kept: file_page(33, "Velqen inventory", "Café velqen carries the parcel.", type="insight"),
            })
            args = {"query": "cafe\u0301 velqen", "options": {"rerank": False}}
            served, oracle, logged = await side.ask(client, args)
            same_search(oracle, served, logged, repr(args))
            assert {old, kept} <= {record["path"] for record in served.records}
            await side.remove(old)
            await settled(side.root, [kept])
            served, oracle, logged = await side.ask(client, args)
            same_search(oracle, served, logged, repr(args))
            assert {record["path"] for record in served.records} == {kept}
            assert "lost receipt" not in json.dumps(served.reply)
    asyncio.run(run())


def test_a_long_literal_checks_needles_beyond_the_trigram_prefix(side):
    async def run():
        async with serving() as client:
            await side.begin(client)
            terms = [f"velqen{index}" for index in range(25)]
            whole = " ".join(terms)
            await side.write({
                f"{side.folder}/Whole.md": file_page(31, "Whole", whole, type="insight"),
                f"{side.folder}/Prefix.md": file_page(32, "Prefix", " ".join(terms[:-1]), type="insight"),
            })
            args = {"query": whole, "limit": 4, "options": {"rerank": False}}
            served, oracle, logged = await side.ask(client, args)
            same_search(oracle, served, logged, repr(args))
            assert oracle["hits"][0]["title"] == "Whole"
    asyncio.run(run())

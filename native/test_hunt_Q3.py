"""Where the engine's `connect_memory` reads could differ from Python's, on stores that a hand-written test forgets.

Python is the oracle, as in ``test_connect_parity``, whose vault, frame and engine this file uses. The generator makes
small vaults and calls from a fixed seed and compares each reply that the engine serves. A refusal is counted and is no
difference. The tests below the generator hold the differences that it, or a reading of both sides, once found.

``PYTHONPATH=src:tests:benchmarks:native pytest -p conftest native/test_hunt_Q3.py`` runs it. ``HUNT_Q3_SECONDS`` and
``HUNT_Q3_SEED`` make the generator run longer, or from another seed.
"""

from __future__ import annotations

import asyncio
import json
import os
import random
import sys
import time
import unicodedata
from collections import Counter
from pathlib import Path

import pytest

REPOSITORY = Path(__file__).resolve().parents[1]
for entry in (REPOSITORY, REPOSITORY / "native"):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

from test_connect_parity import (  # noqa: E402
    OVERLAY,
    RELATIONS,
    Side,
    built_engine,  # noqa: F401
    coordinator_url,  # noqa: F401
    engine,  # noqa: F401
    entity,
    page,
    page_id,
    release,  # noqa: F401
    run,
    runtime_dir,  # noqa: F401
    side,  # noqa: F401
    silence,
)
from test_read_page_parity import derived  # noqa: E402

from evermatter import commands, memory_refs, page_ids, vault  # noqa: E402
from evermatter.vault_store import derivation  # noqa: E402
from evermatter.vault_store import media as store_media  # noqa: E402

pytestmark = pytest.mark.timeout(int(os.environ.get("HUNT_Q3_SECONDS", "15")) + 400)

NAMES = ("Mira Vane", "mira vane", "Mira Vane", "Quay Bell", "Quay bell", "Zoë Vane", "Zoe\u0308 Vane", "ＭＩＲＡ Ｖａｎｅ", "灯台 料金", "ランプ",
         "Straße Lamp", "STRASSE LAMP", "Λιμάνι Φάρος", "Порт Маяк", "Lamp v1.2", "Oar", "Tarn Tower", "7", "007", "true", "2025-01-01",
         "Vane", "Lamp, old", "o'Hara Lamp", "\ufb01nch Lamp", "Lamp & Bell", "null", "Sea Boat")
#: Titles that no file can have as its name.
TITLED = (*NAMES, "Lamp #2", "Lamp [old]", "Lamp | bell", "Quay/Bell", "Quay Bell.md", " Mira  Vane ", "Mira\u00a0Vane", "1.50", "Lamp: old",
          "Mira Vane " * 30, "")
LABELS = ("supports", "warms", "Warms", "warms up", "warms-up", "warms--up", "warms_up", "moors_at", "vault.moors_at", "berths", "vault.docks",
          "relates_to", "core.supports", "part of", "греет", "warms.up", "7up", "a", "x" * 90)
QUERIES = ("a boat at the quay", "berths", "boat", "灯台の光", "маяк", "ΛΆΜΠΕΙ quay", "nothing alike", "old word", "--", "moors at", "supports", "a")
KINDS = ("person", "person", "organization", "Person", " people ", "concept", "vessel", "Boats", "no such type", "7", "[person]", "null")
#: The one id with a receipt, which one page holds at most: two such pages with one title are a known difference, tested below.
REPLACED = page_id(40)
STATES = ("active", "active", "active", "active", "ACTIVE", "archived", "superseded", "' active'", "true", "null")


def spelled(rng: random.Random, text: str) -> str:
    """`text` as the value of a YAML key, in one of the many ways to write it, some of which change its type."""
    quoted = json.dumps(text, ensure_ascii=False)
    plain = text.strip() or "''"
    words = text.split() or ["x"]
    return rng.choice((
        quoted, quoted, quoted, json.dumps(text), "'" + text.replace("'", "''") + "'", plain, plain, f"{quoted} # a comment",
        "\n  ".join(words), ">-\n  " + "\n  ".join(words), "|-\n  " + plain, "|\n  " + plain, f"!!str {quoted}", f"&held {quoted}",
        '"' + "\\\n  ".join(json.dumps(word)[1:-1] + "\\x20" for word in words) + '"', f"[{quoted}]", f"{{a: {quoted}}}",
        f"{quoted}\ntitle: {quoted}", "null", "", "~", "2025-01-01", "1_000", "010", "0x1F", "1e3", ".inf", "12345678901234567890123",
    ))


def variant(rng: random.Random, text: str) -> str:
    """`text` as another person may type it."""
    return rng.choice((
        lambda: text, lambda: text, lambda: text, text.upper, text.lower, text.title, lambda: unicodedata.normalize("NFD", text),
        lambda: unicodedata.normalize("NFKC", text), lambda: f" {text} ", lambda: text.replace(" ", "  "), lambda: f"{text}.md",
        lambda: text.removesuffix(".md"), lambda: f"/{text}", lambda: f"{text}#Part", lambda: f"[[{text}]]", lambda: f"{text}|x", lambda: f"{text}/",
        lambda: text[1:], lambda: "".join(chr(ord(c) + 0xFEE0) if "!" <= c <= "~" else c for c in text), lambda: text.replace("/", "//"),
        lambda: f"./{text}", lambda: text.rpartition("/")[2], lambda: text.rpartition("/")[0], lambda: text.partition("/")[2],
    ))()


class Vault:
    """What the generator knows of the vault that it changes."""

    def __init__(self, side: Side, rng: random.Random) -> None:  # noqa: F811
        self.side, self.rng, self.texts = side, rng, {}
        self.ids = [page_id(at) for at in range(1, 40)]
        self.left = [f"{side.notes}/Left lamp.md", f"{side.base}Entities/People/Left Vane.md"]
        self.record = f"{side.base}_Schema/relayout-record.yaml"

    def folder(self) -> str:
        base, notes = self.side.base, self.side.notes
        return self.rng.choice((notes, notes, f"{notes}/Old", f"{base}Sources/Articles", f"{base}Entities/People", f"{base}Entities/People",
                                f"{base}Entities/Organizations", f"{base}Entities/Vessels", f"{base}_archive/2024", f"{base}Loose folder",
                                f"{base}Entities/People/Below"))

    def path(self) -> str:
        return self.rng.choice([*self.texts, *self.left]) if self.texts else self.left[0]

    def link(self) -> str:
        rng, path = self.rng, self.path()
        stem = path.removesuffix(".md")
        # A relation to a name that is too long for a file never leaves the queue of the store, and then every call is refused.
        named = rng.choice([title for title in TITLED if len(title) < 100])
        to = rng.choice((stem, stem, path, stem.removeprefix(self.side.base), stem.rpartition("/")[2], stem.rpartition("/")[2], named))
        return f"[[{to}{rng.choice(('', '', '', '#Part', '#', ' '))}{rng.choice(('', '', '', '|the lamp', '|'))}]]"

    def moved(self) -> str:
        """A value of `moved_from`, or of its older spelling."""
        rng = self.rng
        def one():
            path = rng.choice((self.path(), self.path(), f"/{self.path()}", self.path().replace("/", "\\"), 7, None, "", " ", "Gone/x.md", "../x.md"))
            return rng.choice((path, {"path": path}, {"path": path, "at": "2025-01-01"}, {"path": path, "original_path": None}, {"at": 1}))
        return json.dumps(rng.choice((one(), [one()], [one(), one(), one()], {"path": self.path()}, 7, [])), ensure_ascii=False)

    def passage(self, name: str) -> str:
        """One paragraph, list or section that links pages or says `name`."""
        rng = self.rng
        return rng.choice((
            lambda: f"{self.link()} and {self.link()} on one line.", lambda: f"On the quay {name} rang.", lambda: f"{name}le andis {name}.",
            lambda: f"昨日{name}が鳴った。", lambda: f"```\n{self.link()} {name}\n```", lambda: f"> {self.link()} {name}",
            lambda: f"| {self.link()} | b |\n|---|---|\n| {name} | c |", lambda: f"<!-- {self.link()} {name} -->", lambda: f"`{self.link()}`",
            lambda: "word " * 90 + self.link(), lambda: f"cut\u2028{self.link()}\x0c{self.link()}\x85x", lambda: f"{name} and {self.link()}",
            lambda: "\n".join(f"{rng.choice('-*+')} {rng.choice(LABELS)}{rng.choice((':', ':', '', ' :'))} {self.link()}" for _ in range(rng.randint(1, 5))),
            lambda: "## Relations\n\n" + "\n".join(f"- {rng.choice(LABELS)}{rng.choice(('', '', ':'))} {self.link()}" for _ in range(rng.randint(1, 5))),
            lambda: f"## Decision\n\nStay.\n\n- {rng.choice(LABELS)}: {self.link()}",
            lambda: f"## Observations\n\n- [finding] {name} rang {self.link()}\n  - {rng.choice(LABELS)}: {self.link()}",
        ))()

    def body(self) -> str:
        return "\n\n".join(self.passage(self.rng.choice(NAMES)) for _ in range(self.rng.choice((0, 1, 2, 3, 5))))

    def page(self, path: str) -> str:
        rng = self.rng
        among = "Entities/" in path
        # Most titles are the name of the file, so that a name finds something.
        title = path.rpartition("/")[2].removesuffix(".md") if rng.random() < 0.4 else rng.choice(TITLED)
        plain = rng.random() < 0.6
        fields = [f"type: {rng.choice(('entity', 'entity', 'entity', 'Entity', ' entity ', 'insight', '[entity]')) if among else rng.choice(('insight', 'source'))}"]
        if rng.random() < 0.85:
            fields.append(f"title: {json.dumps(title, ensure_ascii=False) if plain else spelled(rng, title)}")
        if among:
            fields.append(f"status: {'active' if plain else rng.choice(STATES)}")
            kind = "organization" if "Organizations" in path else "vessel" if "Vessels" in path else "person"
            fields.append(f"entity_type: {kind if plain else rng.choice(KINDS)}")
        if rng.random() < 0.4:
            alias = rng.choice(TITLED)
            fields.append(f"aliases: {json.dumps(rng.choice(([alias], alias, [alias, 7, None], [[alias]], [])), ensure_ascii=False) if plain else spelled(rng, alias)}")
        if rng.random() < 0.75:
            held = rng.choice(self.ids)
            if "Sources/" in path and rng.random() < 0.5 and not any(REPLACED in text for text in self.texts.values()):
                held = REPLACED
            fields.append(f"exomem_id: {held if rng.random() < 0.95 else rng.choice((held.upper(), 'x', '7', 'null'))}")
        if rng.random() < 0.25:
            fields.append(f"{rng.choice(('moved_from', 'moved_from', 'reclassified_from'))}: {self.moved()}")
        if rng.random() < 0.04:
            fields.append(rng.choice(("broken: [a,", "tab:\tx", "? odd", "when: 2025-13-01", f"{'long key ' * 100}: 1", "%x: 1")))
        rng.shuffle(fields)
        text = "---\n" + "\n".join(fields) + f"\n---\n{rng.choice(('', chr(10)))}# {title}\n\n{self.body()}\n"
        ends = rng.random()
        if ends < 0.05:
            text = text.partition("---\n")[2].partition("---\n")[2]
        elif ends < 0.12:
            text = text.replace("\n", "\r\n")
        return "\ufeff" + text if rng.random() < 0.03 else text

    def relayout(self) -> str:
        rng = self.rng
        def rows():
            return [{"exomem_id": rng.choice((None, rng.choice(self.ids), rng.choice(self.ids), "x", 7)), "old_path": self.path(), "new_path": self.path()}
                    for _ in range(rng.randint(0, 5))]
        moves = {name: {"reverted": rng.choice((False, False, True, 1, None)), "rows": rng.choice((rows(), rows(), rows(), None, {}))} for name in ("one", "two")}
        held = {"schema_version": rng.choice((1, 1, 1, 1, 2, "1", True, 1.0)), "relayouts": rng.choice((moves, moves, moves, moves, [], None))}
        return vault.yaml.safe_dump(held, sort_keys=False) if rng.random() < 0.9 else rng.choice(("", "x: [", "7\n"))

    async def store(self, work) -> None:
        await asyncio.to_thread(store_media.on_store_thread, self.side.root, work)

    async def write(self, pages: dict[str, str], *, wait: bool = True) -> None:
        root = self.side.root
        await self.store(lambda: vault.batch_atomic_write(
            [vault.PlannedWrite(path=root / rel, content=text) for rel, text in pages.items()], vault_root=root))
        self.texts |= pages
        if wait:
            for rel in pages:
                await derived(root, rel)
            await self.side.settled()

    async def change(self, tally: Tally) -> None:
        """Some pages written, removed and moved, as the store lets it."""
        rng, root = self.rng, self.side.root
        batch = {}
        for _ in range(rng.choice((1, 3, 6)) if self.texts else 14):
            path = self.path() if self.texts and rng.random() < 0.3 else f"{self.folder()}/{rng.choice(NAMES)}.md"
            batch[path] = self.page(path)
        if rng.random() < 0.15:
            batch[self.record] = self.relayout()
        if rng.random() < 0.3:
            batch[f"{self.side.base}_Schema/relation-registry.yaml"] = RELATIONS if rng.random() < 0.7 else RELATIONS.replace("berths", "sleeps")
        if rng.random() < 0.3:
            batch[f"{self.side.base}_Schema/entity-types.yaml"] = OVERLAY if rng.random() < 0.7 else OVERLAY.replace("sea boat", "sail boat")
        for path, text in batch.items():
            try:
                await self.write({path: text}, wait=False)
            except Exception as refusal:  # noqa: BLE001 - the store refuses some names and texts; they make no vault
                tally.outcomes[f"write: {type(refusal).__name__}"] += 1
        pages = [path for path in self.texts if "_Schema" not in path]
        for path in rng.sample(pages, min(len(pages), rng.choice((0, 0, 1, 2)))):
            to = f"{self.folder()}/{rng.choice(NAMES)}.md"
            away = rng.random() < 0.5
            work = (lambda path=path: commands.op_delete(root, path=path, confirm=True, allow_curated=True, force_orphan=True, force_superseded=True)) if away else (
                lambda path=path, to=to: commands.op_move_file(root, old_path=path, new_path=to, allow_curated=True))
            try:
                await self.store(work)
            except Exception as refusal:  # noqa: BLE001 - as above
                tally.outcomes[f"{'delete' if away else 'move'}: {type(refusal).__name__}"] += 1
                continue
            text = self.texts.pop(path)
            self.left.append(path)
            if not away:
                self.texts[to] = (root / to).read_text(encoding="utf-8") if (root / to).exists() else text
            tally.outcomes["deleted" if away else "moved"] += 1
        if rng.random() < 0.1:
            silence(self.side, 40)
        for path in [*self.texts]:
            await derived(root, path)
        await self.side.settled()

    def name(self) -> str:
        """A name of a page, or of none."""
        rng, path = self.rng, self.path()
        held = rng.choice(self.ids)
        head = page_ids.page_id(held, path, "0" * 64) if rng.random() < 0.5 else "abcdefg.aaaa"
        name = rng.choice((path, path, path.removesuffix(".md"), path.removeprefix(self.side.base), path.rpartition("/")[2].removesuffix(".md"),
                           rng.choice(TITLED), rng.choice(TITLED), memory_refs.memory_ref(held), held, head, head.partition(".")[0], "Nowhere/at all.md"))
        return name if rng.random() < 0.7 else variant(rng, name)

    def call(self) -> dict:
        rng = self.rng
        operation = rng.choice(("inbound-links", "inbound-links", "resolve-entity", "resolve-entity", "resolve-relation"))
        args: dict = {"operation": operation}
        if rng.random() < 0.4:
            args["limit"] = rng.choice((1, 1, 2, 3, 16, 64))
        if operation == "inbound-links":
            args[rng.choice(("target", "target", "path"))] = self.name()
            if rng.random() < 0.1:
                args["path"] = self.name()
            if rng.random() < 0.2:
                args["continuation"] = rng.choice(("", self.path(), "x"))
        elif operation == "resolve-entity":
            args["name"] = variant(rng, rng.choice(TITLED)) or "x"
            if rng.random() < 0.3:
                args["entity_type"] = rng.choice(("person", "People", "organization", "vessel", "sea-boat", "concept"))
            if rng.random() < 0.3:
                args["entity_family"] = rng.choice(("person", "Organizations", "concept", "vessel"))
        else:
            if rng.random() < 0.7:
                args["query"] = rng.choice(QUERIES)
            if rng.random() < 0.6 or "query" not in args:
                args["requested_relation"] = variant(rng, rng.choice((*LABELS, "vault.shelters", "ties up at", "ties-up at", "Λάμπει")))
            if rng.random() < 0.4:
                args["continuation"] = f"{rng.choice(('extensions', 'observations'))}:{rng.choice((0, 1, 2, 5, 99))}"
        return args


class Tally:
    """What the generator compared, and each difference with the vault that shows it."""

    def __init__(self) -> None:
        self.vaults = self.calls = 0
        self.outcomes: Counter = Counter()
        self.found: list[dict] = []
        self.slowest = (0.0, {})


async def compared(side: Side, args: dict) -> tuple[str, str]:  # noqa: F811
    """What the engine did with a call, and how its reply differs from Python's."""
    served = await side.ask(args)
    if served.status != "served":
        return f"{args['operation']} refused: {served.reason}", ""
    try:
        oracle = await side.oracle(args)
    except Exception as error:  # noqa: BLE001 - a call that Python refuses must not be served
        return f"{args['operation']} served", f"Python raises {error!r}, the engine says {json.dumps(served.reply, ensure_ascii=False)}"
    ours, theirs = json.dumps(served.reply, ensure_ascii=False), json.dumps(oracle, ensure_ascii=False)
    if ours != theirs:
        return f"{args['operation']} served", f"python: {theirs}\nengine: {ours}"
    # The door decides the release of each page that a record names.
    named = {row["path"] for part in (oracle.get("inbound"), oracle.get("candidates"), (oracle.get("derived_mentions") or {}).get("mentions"),
                                      *(row["examples"] for row in oracle.get("unregistered_pressure", ()))) for row in part or () if "path" in row}
    lacking = named - {record["path"] for record in served.records}
    filled = "" if any(oracle.get(key) for key in ("inbound", "candidates", "derived_mentions")) else " empty"
    return f"{args['operation']} served{filled}", f"no record of {sorted(lacking)}" if lacking else ""


async def generate(side: Side, rng: random.Random, tally: Tally, until: float, asked: int = 40) -> None:  # noqa: F811
    """Change the vault and ask of it, again and again, until the time `until`."""
    held = Vault(side, rng)

    async def ask(count: int, state: str) -> None:
        for _ in range(count):
            args = held.call()
            started = time.monotonic()
            outcome, found = await compared(side, args)
            tally.calls += 1
            tally.outcomes[outcome + state] += 1
            tally.slowest = max(tally.slowest, (time.monotonic() - started, args), key=lambda row: row[0])
            if found and len(tally.found) < 40:
                tally.found.append({"args": args, "difference": found, "state": state, "texts": dict(held.texts)})
            if time.monotonic() > until:
                return

    while time.monotonic() < until:
        if len(held.texts) > 70:
            for path in rng.sample([path for path in held.texts if "_Schema" not in path], 30):
                await held.write({path: page(None, "Plain slip")})
                held.texts.pop(path)
        await held.change(tally)
        tally.vaults += 1
        await ask(asked, "")
        if rng.random() < 0.3 and time.monotonic() < until:
            # Pages that were saved a moment ago, whose rows wait.
            with pytest.MonkeyPatch.context() as parked:
                parked.setattr(derivation, "drain", lambda *_a, **_k: None)
                for _ in range(2):
                    path = f"{held.folder()}/{rng.choice(NAMES)}.md"
                    try:
                        await held.write({path: held.page(path)}, wait=False)
                    except Exception:  # noqa: BLE001 - as above
                        tally.outcomes["write refused"] += 1
                await ask(asked // 3, " (rows wait)")


def test_generated_vaults_and_calls_agree(side):  # noqa: F811
    """A short run of the generator from a fixed seed. Each difference prints its call and its vault."""
    tally = Tally()
    seconds, seed = float(os.environ.get("HUNT_Q3_SECONDS", "15")), int(os.environ.get("HUNT_Q3_SEED", "20250204"))

    async def scenario():
        await generate(side, random.Random(seed), tally, time.monotonic() + seconds)
        side.served = sum(count for outcome, count in tally.outcomes.items() if " served" in outcome)

    run(side, scenario)
    if held := os.environ.get("HUNT_Q3_REPORT"):
        Path(f"{held}-{'nested' if side.nested else 'root'}-{seed}.json").write_text(json.dumps({
            "vaults": tally.vaults, "calls": tally.calls, "outcomes": dict(tally.outcomes.most_common()), "slowest": tally.slowest,
            "found": tally.found}, indent=1, ensure_ascii=False), encoding="utf-8")
    assert not tally.found, json.dumps(tally.found[0], indent=1, ensure_ascii=False)
    assert side.served > 20, tally.outcomes


def agree(side: Side, pages: dict[str, str], *calls: dict, replaced: tuple[int, ...] = ()) -> None:  # noqa: F811
    """Fill the vault, and hold each reply that the engine serves against Python's. The engine may refuse any of them."""
    differences = []

    async def scenario():
        await side.fill(pages)
        for at in replaced:
            silence(side, at)
        for args in calls:
            outcome, found = await compared(side, args)
            if found:
                differences.append(f"{args}\n{found}")
        side.served = 1  # A refusal repairs a difference too.

    run(side, scenario)
    assert not differences, "\n\n".join(differences)


def headed(line: str, text: str) -> str:
    """The page `text` with one more line at the start of its header."""
    return text.replace("---\n", f"---\n{line}\n", 1)


#: PyYAML reads no key of more than 1,024 characters, and so none of the header that holds one.
LONG_KEY = "k" * 1025 + ": 1"


@pytest.mark.parametrize("status", ["active", "superseded"])
def test_a_title_of_two_replaced_sources_is_still_a_title(side, status):  # noqa: F811
    """Two Sources share the title "Tide log", and corrections replaced both. A person who asks what links to "Tide log"
    is told by Python that two pages have the title, or gets the links of the one that is not superseded. The engine
    answered as if no page had the title, with a target that is no page and the links that spell it."""
    folder = f"{side.base}Sources/Articles"
    agree(side, {
        f"{folder}/One tide.md": page(1, "Tide log", type="source", status="active"),
        f"{folder}/Two tide.md": page(2, "Tide log", type="source", status=status),
        f"{side.notes}/Quay slip.md": page(3, "Quay slip", "[[Tide log]] and [[One tide]]"),
    }, {"operation": "inbound-links", "target": "Tide log"}, replaced=(1, 2))


def test_an_entity_with_an_overlong_key_in_its_header_has_no_identity(side):  # noqa: F811
    """A page of an entity has a key of 1,025 characters in its header, which Python cannot read. A person who asks for
    "Mira Vane" hears from Python that nobody has the name, and heard from the engine that this page is the one."""
    agree(side, {f"{side.base}Entities/People/Mira Vane.md": headed(LONG_KEY, entity(1, "Mira Vane"))},
          {"operation": "resolve-entity", "name": "Mira Vane"})


def test_a_page_with_an_overlong_key_at_an_old_path_takes_no_link(side):  # noqa: F811
    """A page moved, and another page, whose header Python cannot read for its overlong key, stands at the old path. A
    person who asks what links to the moved page gets the link by its old name from Python, and lost it with the engine."""
    old, new = f"{side.notes}/Old lamp.md", f"{side.notes}/New lamp.md"
    agree(side, {
        new: page(1, "New lamp", moved_from=[old]),
        old: headed(LONG_KEY, page(2, "Old lamp")),
        f"{side.notes}/Quay slip.md": page(3, "Quay slip", "[[Old lamp]]"),
    }, {"operation": "inbound-links", "target": new})


def test_a_page_with_an_overlong_key_tells_no_old_path(side):  # noqa: F811
    """The header of a page names its old path, where a page without an id stands, but Python cannot read that header for
    its overlong key. A person who asks what links to the page gets only the links by its name from Python, and got
    also those that name the other page from the engine."""
    old, new = f"{side.notes}/Old lamp.md", f"{side.notes}/New lamp.md"
    agree(side, {
        new: headed(LONG_KEY, page(1, "New lamp", moved_from=[old])),
        old: page(None, "Old lamp"),
        f"{side.notes}/Quay slip.md": page(3, "Quay slip", "[[Old lamp]] and [[New lamp]]"),
    }, {"operation": "inbound-links", "target": new})


@pytest.mark.parametrize(("title", "name"), [
    ("[2024-01-01T00:00:00Z]", "[datetime.datetime(2024, 1, 1, 0, 0, tzinfo=datetime.timezone.utc)]"),
    ('["Mira\tVane"]', "['Mira\\tVane']"),
], ids=["time_with_zone", "tab"])
def test_an_entity_whose_title_is_a_list_has_the_name_that_python_writes(side, title, name):  # noqa: F811
    """The title of an entity is a YAML list, and its name is then the text that Python writes for the list. A person who
    asks for that name gets the page from Python, and heard from the engine that nobody has the name."""
    text = entity(1, "Mira Vane").replace('title: "Mira Vane"', f"title: {title}")
    agree(side, {f"{side.base}Entities/People/Mira Vane.md": text}, {"operation": "resolve-entity", "name": name})

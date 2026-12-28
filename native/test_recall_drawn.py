"""Compare the read engine's recall with Python's on the calls that people and agents make, drawn over invented vaults.

``PYTHONPATH=tests pytest -s -p conftest native/test_recall_drawn.py`` runs it, and ``-s`` shows the counts. A vault and
each session with it come from their numbers alone. ``EVERMATTER_DRAWN_VAULTS=first:count`` and
``EVERMATTER_DRAWN_SESSIONS`` give a longer run, ``EVERMATTER_DRAWN_LOG`` a file for its counts and what it finds, and
``EVERMATTER_DRAWN_ONLY=vault:session`` repeats one session, as a failure names it.
"""

from __future__ import annotations

import asyncio
import json
import os
import random
import re
import sys
import unicodedata
from collections import Counter
from pathlib import Path

import pytest

sys.path[:0] = [folder for folder in (str(Path(__file__).parents[1] / "tests"), str(Path(__file__).parent))
                if folder not in sys.path]

import test_recall_parity as harness  # noqa: E402
from test_recall_hunt import FIRST, Tally, Vault, change, compared  # noqa: E402
from test_review_R1 import Town  # noqa: E402
from test_review_R3 import (  # noqa: E402
    LAYOUTS,
    World,
    built_engine,  # noqa: F401
    engine,  # noqa: F401
    layout,  # noqa: F401
    packets,  # noqa: F401
    release,  # noqa: F401
    review,  # noqa: F401
    runtime_dir,  # noqa: F401
)
from test_search_parity import settled  # noqa: E402

from evermatter import read_door_recall, reply_judge, working_set_runtime  # noqa: E402

pytestmark = [pytest.mark.timeout(4000), pytest.mark.parametrize("engine", [1 << 30], indirect=True)]

#: The word that all prose of one page carries and nothing else does. No request says it, so a reply that does shows the page.
MARK = re.compile(r"\bqz\d{4}\b")
PROSE = ("Paat seisab jääl ja ootab kevadet", "Die Straße zur Mühle bleibt gesperrt", "Le café ferme à la tombée du jour",
         "La niña guarda la llave del almacén", "Лодка стоит у причала до весны", "Το καΐκι δένει πριν τη δύση",
         "القارب عند الرصيف حتى الربيع", "הסירה עומדת ליד המזח", "船は春まで港にいる", "İskele kışın kapalı kalır", "नाव घाट पर है")
ABROAD = ("Kus on {}?", "Mis seisus on {}", "Was ist mit {}?", "Wann öffnet {}?", "¿Qué sabemos de {}?", "Où en est {} ?",
          "Что с {}?", "Πού είναι {};", "أين {}؟", "איפה {}?", "{}はどこですか", "{} nerede?", "关于{}的笔记", "{} कहाँ है?")
EMOJI = ("⚓", "👩🏽‍🔧", "🇪🇪", "❤️", "🪢", "1️⃣", "🙏🙏")


def forms(args: dict) -> list[str]:
    """The forms of this request that Python alone answers. The engine has to hand each of them back, so an engine that
    learns one takes it off this list."""
    blank, token = not args["turn"].strip(), working_set_runtime.decode_continuity(args.get("continuity")) or {}
    found = {
        **{name: args.get(name) is not None for name in ("anchor", "purpose", "pending_write_refs")},
        "include_timings": bool(args.get("include_timings")),
        "a conversation without a turn": blank and "conversation" in args,
        "a refresh without a turn": blank and args.get("trigger") == "task_refresh",
        "a token that names methods": bool(token.get("method_versions")),
    }
    return [name for name, there in found.items() if there]


class Counts(Tally):
    """What became of the requests. A request that the engine hands back agrees with nothing: it counts as a fallback."""

    def __init__(self) -> None:
        super().__init__()
        self.same = self.both_refuse = self.private = 0
        #: What differed at the first ask, and no longer when both sides were asked once more.
        self.later: list[dict] = []
        #: How often each form was asked that Python alone answers, and handed back.
        self.forms: Counter[str] = Counter()

    def add(self, more: Counts) -> None:
        for name in ("vaults", "asked", "served", "same", "later", "both_refuse", "private", "refused", "forms", "found"):
            setattr(self, name, getattr(self, name) + getattr(more, name))

    def said(self) -> dict:
        return {"asked": self.asked, "answered by the engine as Python does": self.same, "wrong": len(self.found),
                "wrong at the first ask alone": len(self.later), "pages that a rule hides": self.private,
                "fell back to Python": self.refused.total(), "why": dict(self.refused.most_common()),
                "refused by both": self.both_refuse, "forms that fell back": dict(self.forms.most_common())}


class Drawn(Town):
    """A vault of a person's pages, some of them private, retired, empty or under one title, and what is asked of it."""

    def __init__(self, number: int, nested: bool) -> None:
        super().__init__(random.Random(f"vault {number}"), nested)
        rng, self.number = self.rng, number
        if rng.random() < 0.4:
            self.first = FIRST
        #: The folder that a rule hides in one vault of five. The engine may answer nothing there, or nothing of that folder.
        self.hidden = ""
        self.world: World | None = None
        self.mark, self.marks, self.gone = "", 0, []

    # -- the pages ------------------------------------------------------------------------------------------------

    def name(self) -> str:
        return self.rng.choice((Town, Vault)).name(self)

    def words(self, least: int, most: int) -> str:
        said = super().words(least, most)
        if most > 5 and self.rng.random() < 0.08:
            said = f"{said} {self.rng.choice(PROSE)}"
        return f"{said} {self.mark}" if self.mark else said

    def page(self) -> tuple[str, str]:
        self.marks += 1
        self.mark = f"qz{self.marks:04}"
        path, text = super().page()
        self.mark = ""
        if self.rng.random() < 0.06:
            # Begun and left: a file with nothing in it, or with its properties alone.
            text = f"{text[:text.index('---', 3)]}---\n" if text.startswith("---") and self.rng.random() < 0.7 else ""
            if not text:
                self.ids.pop(path, None)
        return path, text

    def access(self) -> dict[str, str]:
        if self.number % 5:
            return super().access()
        self.hidden = self.rng.choice(sorted({path.rpartition("/")[0] for path in self.marked().values()})) + "/"
        return {f"{self.base}_access.yaml": f"excluded:\n  - {self.hidden.removeprefix(self.base)}\n"}

    def marked(self) -> dict[str, str]:
        """The page behind each mark that a reply may show."""
        return {mark: path for path, text in self.pages.items() for mark in MARK.findall(text)
                if not (self.hidden and path.startswith(self.hidden))}

    # -- the requests ---------------------------------------------------------------------------------------------

    def begin(self, session: int) -> None:
        self.rng, self.said = random.Random(f"vault {self.number} session {session}"), []
        if self.world:
            self.world.pick = self.rng
            self.world.moment()

    def reference(self) -> str:
        """A page as a caller names one: by its path, its id or its title. It can be gone, private or none at all."""
        rng = self.rng
        path = rng.choice([*self.pages, *self.gone])
        known = self.ids.get(path) or "0f7a4c52-9d1e-4b36-8a70-5c2e91d4b683"
        return rng.choice((path, path[:-3], Path(path).stem, self.thing(), known, f"evermatter://memory/{known}",
                           f"evermatter://memory/{known}", f"exomem://memory/{known}#u{rng.randint(1, 9)}", f"[[{Path(path).stem}]]"))

    def turn(self) -> str:
        rng, kind = self.rng, self.rng.random()
        said = super().turn()
        if kind < 0.1:
            said = rng.choice(ABROAD).format(self.thing())
        elif kind < 0.15:
            said = rng.choice(("{}", "Open {} please", "What follows from {}?")).format(self.reference())
        elif kind < 0.22:
            said = "\n\n".join(f"{super(Drawn, self).turn()} {self.words(5, 60)}" for _ in range(rng.randint(2, 9)))
        if rng.random() < 0.08:
            words = said.split(" ")
            words.insert(rng.randint(0, len(words)), rng.choice(EMOJI))
            said = " ".join(words)
        if rng.random() < 0.2:
            said = unicodedata.normalize(rng.choice(("NFC", "NFD")), said)
        return MARK.sub("", said)

    def request(self, last: dict | None) -> dict:
        rng = self.rng
        if self.world and rng.random() < 0.1:
            return self.world.ask()
        args, kind = super().request(last), rng.random()
        if kind < 0.1:
            # A hook asks before anybody wrote, or an agent has a new subject and no new message.
            args["turn"] = rng.choice(("", "", " \n"))
            if rng.random() < 0.6:
                args["conversation"] = {"focus": self.turn(), "refs": [self.reference()]} if rng.random() < 0.5 else {"focus": self.turn()}
            if rng.random() < 0.6:
                args["trigger"] = "task_refresh"
        elif kind < 0.15 and last:
            # Nobody asked: the agent sends what memory itself has just said.
            args["turn"] = MARK.sub("", last.get("user_summary") or json.dumps(last.get("turn_slice"), ensure_ascii=False)[:1500])
        for name, chance, value in (
            ("purpose", 0.08, lambda: rng.choice(("planning", "Answering a customer", "audit", "", "é" * 70))),
            ("anchor", 0.1, lambda: rng.choice((self.reference(), self.reference(), self.reference(), ""))),
            ("pending_write_refs", 0.02, lambda: [self.reference() for _ in range(rng.randint(0, 2))]),
            ("include_timings", 0.02, lambda: rng.random() < 0.8),
        ):
            if rng.random() < chance:
                args[name] = value()
        if "continuity" in args and rng.random() < 0.15:
            args["continuity"] = harness.with_a_method(args["continuity"], self.reference())
        return args

    # -- the judgement --------------------------------------------------------------------------------------------

    def refuted(self, args: dict, packet: dict | None, served) -> str:
        """What no second look excuses. First of all what the engine shows of a page whose release the door cannot decide."""
        if served.status != "served":
            if served.reason == "governance" and not self.hidden:
                return "the engine leaves this recall to a rule that hides a page, and this vault has none"
            known = served.reason != "args_unported" or packet is None or forms(args)
            return "" if known else "the engine refuses these arguments, and `forms` names none of them"
        lets_go, decided, pages = read_door_recall.let_go(served), {record["path"] for record in served.records}, self.marked()
        shown = [name for name in reply_judge.only_named(served.reply, {}) if not lets_go(name)]
        shown += [f"{mark}, of {pages.get(mark, 'a page that is private or gone')}"
                  for mark in sorted(set(MARK.findall(json.dumps(served.reply, ensure_ascii=False)))) if pages.get(mark) not in decided]
        if shown:
            return f"shown, and not among the records: {shown}"
        if packet is None:
            return "Python refuses this call, and the engine answers it"
        return f"the engine answers what Python alone is to answer: {forms(args)}" if forms(args) else ""


async def played(review, vault: Drawn, packets: list, session: int, tally: Counts) -> None:  # noqa: F811
    """One conversation of a few calls, each asked of both sides."""
    vault.begin(session)
    if vault.world:
        review.now, review.zone = vault.world.now, vault.world.zone
    last = None
    for step in range(vault.rng.randint(1, 6)):
        args, first = vault.request(last), ""
        for _ in range(3):
            packet, served, _took = await compared(review.client, review.engine, review.root, packets, args)
            if packet is None:
                served = await asyncio.to_thread(harness.engine_recall, review.engine, review.root, args)
            if (wrong := vault.refuted(args, packet, served)) or served.status != "served":
                break
            # Python leaves out what a busy process has not built yet. Such a difference goes, and is counted by itself.
            if not (wrong := harness.difference(packet, harness.at_one_time(packet, served.reply))):
                break
            first = first or wrong
        tally.asked += 1
        if served.status == "served":
            tally.served += 1
            tally.same += not wrong
        elif packet is None:
            tally.both_refuse += 1
        else:
            tally.refused[str(served.reason)] += 1
            tally.forms.update(forms(args))
        if packet is not None and vault.hidden:
            kept = vault.marked()
            assert all(mark in kept for mark in MARK.findall(json.dumps(packet, ensure_ascii=False))), "control: Python shows it"
        if wrong or first:
            (tally.found if wrong else tally.later).append({
                "repeat": f"EVERMATTER_DRAWN_ONLY={vault.number}:{session}", "step": step, "args": args, "wrong": wrong or first})
        last = packet or last


async def built(review, vault: Drawn, tally: Counts) -> None:  # noqa: F811
    """Write the vault as a person fills one: pages, plans and ledgers, then moves and deletions, and last the rules."""
    rng, root = vault.rng, review.root
    await review.opened()
    await asyncio.to_thread(harness.seed, root, vault.schema())
    pages = vault.add(rng.randint(8, 24))
    if rng.random() < 0.7:
        vault.world = World(rng.randrange(1 << 30), review)
        people = await asyncio.to_thread(vault.world.build)
        vault.pages |= people
        pages |= people
        vault.collections = vault.world.titles
        vault.names += [*vault.world.titles, *(name for name, _ in vault.world.people)]
    await review.settle(pages)
    moved = [path for _ in range(rng.randint(0, 3)) for path in await change(review.client, vault, tally)]
    await settled(root, [path for path in moved if path in vault.pages], files=False)
    vault.gone = [path for path in pages if path not in vault.pages]
    seen = vault.marked()
    await asyncio.to_thread(harness.seed, root, vault.access())
    tally.private = len(seen) - len(vault.marked())
    await settled(root, list(vault.pages), files=False)
    await asyncio.to_thread(review.follow)


def vaults() -> list:
    """The vaults of this run, in both layouts by turns."""
    first, _, count = os.environ.get("EVERMATTER_DRAWN_VAULTS", "1:5").partition(":")
    numbers = range(int(first), int(first) + int(count or 1))
    if only := os.environ.get("EVERMATTER_DRAWN_ONLY"):
        numbers = (int(only.partition(":")[0]),)
    return [pytest.param(number, tuple(LAYOUTS)[number % 2], id=f"vault-{number}") for number in numbers]


@pytest.fixture(scope="module")
def total():
    """The counts of all vaults of this process. A run in which the engine answered next to nothing proves nothing."""
    total = Counts()
    yield total
    print(f"\ndrawn recalls of {total.vaults} vaults: {total.said()}")
    assert total.asked == total.served + total.refused.total() + total.both_refuse
    if "EVERMATTER_DRAWN_ONLY" not in os.environ:
        # A process may see only vaults with a rule that hides a page, which the engine leaves to Python whole. One that sees
        # a few vaults may find in each a page that the engine does not read yet, so there a single answer is enough.
        could = total.asked - total.refused["governance"] - total.refused["args_unported"] - total.both_refuse
        least = could / 3 if total.vaults > 4 else min(could, 1)
        assert total.served >= least, "the engine handed nearly everything back, so this run proves nothing"


@pytest.mark.parametrize(("number", "layout"), vaults(), indirect=["layout"])
def test_every_drawn_recall_is_pythons_or_is_handed_back(review, packets, total, number, layout):  # noqa: F811
    """Catches an answer that differs from Python's, that shows a page whose release nothing decided, or that comes where
    Python refuses the call."""
    vault, tally = Drawn(number, layout == "nested"), Counts()
    only = os.environ.get("EVERMATTER_DRAWN_ONLY", "").partition(":")[2]
    sessions = [int(only)] if only else range(int(os.environ.get("EVERMATTER_DRAWN_SESSIONS", "6")))

    async def scenario() -> None:
        await built(review, vault, tally)
        for session in sessions:
            await played(review, vault, packets, session, tally)

    review.run(scenario)
    tally.vaults = 1
    total.add(tally)
    counts = {"vault": number, "layout": layout, **tally.said()}
    print(f"\n{counts}")
    if log := os.environ.get("EVERMATTER_DRAWN_LOG"):
        with open(log, "a", encoding="utf-8") as out:
            out.write(json.dumps({**counts, "writes refused": tally.refused_writes, "found": tally.found, "later": tally.later}, ensure_ascii=False) + "\n")
    # In a longer run some are to be expected, and the log names them. The few vaults that always run have none.
    wrong = tally.found or ([] if "EVERMATTER_DRAWN_VAULTS" in os.environ else tally.later)
    assert not wrong, "\n\n".join(f"{one['repeat']} step {one['step']}: {one['args']}\n{one['wrong'][:3000]}" for one in wrong[:4])

# The time of each kind of save by the core before and after one change, and by Python: two trees, one machine, an invented vault.
export T=$(mktemp -d /tmp/t.XXX) EVERMATTER_DISABLE_EMBEDDINGS=1; export CARGO_TARGET_DIR=$T/ct XDG_STATE_HOME="$T/xdg" XDG_CONFIG_HOME="$T/config" XDG_DATA_HOME="$T/data" TMPDIR=$T
export PAGES=3000 ROUNDS=30 END=$(($(date +%s) + 6870)); mkdir -p $T/bench
ulimit -Sn 8192 || ulimit -Sn "$(ulimit -Hn)"
cat > $T/bench/large.py <<'BENCH_END'
"""The oracle's own build of an invented vault, with as many more invented pages as the first argument says."""
import sys
from write_conformance import child
count, set_up = int(sys.argv[1]), child._set_up
def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True); path.write_text(text, encoding="utf-8")
def with_pages(root, *, why):
    kb = root / "Knowledge Base"
    for n in range(count):
        day = f"2026-0{1 + n % 9}-{1 + n % 28:02d}"
        body = "\n\n".join(f"Part {part} of page {n}: the crew of [[Invented harbor {n % 97}]] met the crew of [[Invented voyage {(n * 7 + part) % count}]] at pier {part}." for part in range(6))
        head = f"status: active\ncreated: {day}\nupdated: {day}\ntags: [harbor, voyage]\n---\n\n"
        if n % 10 == 0: write(kb / f"Entities/Concepts/Invented harbor {n // 10}.md", f"---\ntype: entity\nentity_type: concept\n{head}# Invented harbor {n // 10}\n\n{body}\n")
        elif n % 10 < 4: write(kb / f"Sources/Articles/{day}-invented-report-{n}.md", f"---\ntype: source\nsource_type: article\n{head}# Invented report {n}\n\n{body}\n")
        else: write(kb / f"Notes/Insights/Invented voyage {n}.md", f"---\ntype: insight\n{head}# Invented voyage {n}\n\n{body}\n")
    log = (kb / "log.md").read_text(encoding="utf-8").rstrip("\n")
    told = " ".join(f"The crew of day {{}} moved boat {part} from pier {part + 1} to pier {part + 2}." for part in range(20))
    write(kb / "log.md", log + "\n\n" + "\n".join(f"## [2026-02-{1 + n % 28:02d}] edit | Notes/Insights/Invented voyage {n}\n\n> {told.replace('{}', str(n))}\n" for n in range(80, 0, -1)))
    return migrate(root, why=why)
def patched(*given, **named):
    global migrate
    set_up(*given, **named)  # the product reads its places from the environment that this sets
    from evermatter.vault_store import default_migration
    migrate, default_migration.migrate_new_vault = default_migration.migrate_new_vault, with_pages
child._set_up = patched
raise SystemExit(child.main(sys.argv[2:]))
BENCH_END
cat > $T/bench/side.py <<'BENCH_END'
"""The service of one tree on its own copy of the invented vault. It makes each save that its input names, and answers with times.

A save is made as a service makes it: the order that the comparison of the rows gives a save is taken back, and so are its
short timers. Only the count of the vocabulary recovery stays, which tells when an opened copy is at rest.
"""

import asyncio
import json
import os
import sys
import time

from write_conformance import order as orders
from write_conformance import timed

KINDS = ("add_observation", "create_note", "edit_note", "supersede_note", "save_episode", "save_source", "save_evidence", "add_record",
         "edit_record", "add_plan_item", "edit_plan_item", "change_records", "manage_memory_file")
#: The two kinds that a caller asks of the grouped write door.
GROUPED = ("change_records", "manage_memory_file")
ALONE, WHY = "An invented page that stands by itself.", "An invented reason for a small change."
DELIVERIES, DREDGING = "Harbor deliveries", "Dredging season"


def said(**what):
    print("SAID " + json.dumps(what), flush=True)


class AsServed(orders.Order):
    def install(self):
        from evermatter import (
            due_state_queue,
            held_fs,
            mutation_lock,
            review_state,
            topic_carrier_considerations,
            write_advice,
        )
        from evermatter.collection_store import runtime
        from evermatter.vault_store import derivation, projector, rederive

        named = [(runtime.StoreServer, "_window_stop"), (runtime.StoreServer, "_views_tick"), (projector.Projector, "run_pass"),
                 (write_advice.Run, "before"), (held_fs, "publish_bytes"), (mutation_lock, "waiting_until"),
                 (review_state.ReviewStateStore, "locked"), (topic_carrier_considerations, "COUNT_TTL_SECONDS"),
                 (derivation, "_estimated_pages"), (derivation, "drain"), (derivation, "_outcome_of"), (rederive, "_derive_pieces")]
        for name, limits in orders._SHORT_LIMITS.items():
            named += [(__import__(f"evermatter.{name}", fromlist=["x"]), limit) for limit in limits]
        kept = [(owner, name, vars(owner)[name]) for owner, name in named]
        super().install()
        changed = [name for owner, name, value in kept if vars(owner)[name] is not value]
        for owner, name, value in kept:
            setattr(owner, name, value)
        self.timers = lambda: [setattr(owner, name, value) for owner, name, value in (
            (runtime, "IMPORT_IDLE_SECONDS", 1.0), (projector, "POLL_SECONDS", 1.0), (due_state_queue, "SAVE_INTERVAL_SECONDS", 10.0))]
        AsServed.last = self
        print("put back as the product has it:", ", ".join(changed), flush=True)


class Asking:
    """What the saves of one side need: pages of their own, and the rows that they change."""

    def __init__(self, door):
        self.door, self.rows, self.reply = door, {}, None
        call = door.door.call

        async def calling(tool, arguments):
            outcome = await call("manage_memory" if tool in GROUPED else tool, arguments)
            self.reply = outcome.reply
            return outcome

        door.door.call = calling
        self.voyages = [n for n in range(int(os.environ["PAGES"])) if n % 10 >= 4]

    async def python(self, command, arguments):
        """A save or a read that no figure counts."""
        self.door.setting(command, "off")
        outcome = await self.door.door.call(command, arguments)
        self.door.setting(command, "on")
        if outcome.error or not isinstance(outcome.reply, dict) or outcome.reply.get("error"):
            raise RuntimeError(f"{command} before a save was refused: {str(outcome.reply)[:300]}")
        return outcome.reply

    def voyage(self, part, number):
        """The title of an invented page that only this kind of save takes."""
        fifth = len(self.voyages) // 5
        return f"Invented voyage {self.voyages[part * fifth + number % fifth]}"

    async def before(self, kind, number):
        """Make what the two saves of this turn change, where a save makes it."""
        if kind == "edit_record" and kind not in self.rows:
            self.rows[kind] = (await self.python("add_record", self.row(f"pitch {number}", 1)))["id"]
        elif kind == "edit_plan_item" and kind not in self.rows:
            self.rows[kind] = (await self.python("add_plan_item", self.plan(f"Paint the lamp house {number}")))["id"]
        elif kind == "change_records":
            self.rows[kind] = [(await self.python("add_record", self.row(f"netting {number} {turn} {time.time_ns()}", 2)))["id"] for turn in (0, 1)]
        elif kind == "manage_memory_file":
            # An append says no reason why its page stands alone, so the page has one from its first save.
            body = "\n\n".join(f"Paragraph {n} of the store: the pilot of [[Harbor tide log]] took {n + 3} planks in." for n in range(12))
            self.rows[kind] = (await self.python("create_note", {
                "title": f"Plank store method {time.time_ns()}", "type": "insight", "unlinked_reason": ALONE,
                "content": f"{body}\n\n## Observations\n- [finding] Oak planks outlast pine #harbor"}))["path"]
        else:
            return
        await self.door.settled()

    def row(self, item, quantity):
        return {"collection": DELIVERIES, "item": {"item": item, "date": "2026-03-04", "quantity": quantity}, "why": "An invented delivery."}

    def plan(self, title):
        return {"collection": DREDGING, "why": "An invented aim.", "item": {
            "title": title, "kind": "outcome", "status": "planned", "commitment": "committed", "horizon": "quarter"}}

    def arguments(self, kind, number, by, turn):
        """``number`` is the round. Its four saves of one side are two of the core and two of Python, on one page where the kind has a page."""
        part = 2 * (by == "python") + turn
        name = f"{number} {'abcd'[part]}"
        if kind == "add_observation":
            return {"note": self.voyage(0, number), "category": "finding", "text": f"The crew of round {name} counted the invented ropes",
                    "unlinked_reason": ALONE}
        if kind == "create_note":
            body = "\n\n".join(f"Paragraph {n} of round {name}: the pilot of [[Harbor tide log]] took {n + 3} boats in." for n in range(12))
            return {"title": f"Invented pilot page {name}", "type": "insight", "unlinked_reason": ALONE,
                    "content": f"{body}\n\n## Observations\n- [finding] The pilot of round {name} stood at the pier #harbor"}
        if kind == "edit_note":
            again = number // (len(self.voyages) // 5)
            return {"note": self.voyage(1, number), "action": "replace_text", "why": WHY, "unlinked_reason": ALONE,
                    "old_text": f"at pier {part}." if not again else f"at dock {part}.",
                    "new_text": f"at dock {part}." if not again else f"at pier {part}."}
        if kind == "supersede_note":
            return {"note": self.voyage(2, 4 * number + part), "title": f"Invented voyage told anew {name}", "why": "An invented change.",
                    "unlinked_reason": ALONE, "content": f"The crew of round {name} went another way, past [[Harbor tide log]].\n\n"
                                                         f"## Observations\n- [finding] The new way of round {name} is shorter #harbor"}
        if kind == "save_episode":
            return {"subject": f"Invented harbor talk {name}", "summary": f"The pilot said on day {name} that the invented boats came late.",
                    "worked_on": ["Counted the invented ropes"], "decided": ["The ropes hang by length"]}
        if kind == "save_source":
            return {"title": f"Letter of round {name}", "source_kind": "letter",
                    "content": f"Dear harbor,\n\nin round {name} the pilot saw the ice, and it was thin.\n"}
        if kind == "save_evidence":
            return {"scope": "harbor", "category": "logs", "name": f"lamp-hours-{name.replace(' ', '-')}.txt",
                    "text": f"In round {name} the lamp burned nine hours\n"}
        if kind == "add_record":
            return self.row(f"tar {name}", number + 1)
        if kind == "edit_record":
            return {"collection": DELIVERIES, "record": self.rows[kind], "changes": {"quantity": 10 * number + part + 5}, "why": "An invented miscount."}
        if kind == "add_plan_item":
            return self.plan(f"Clear the channel {name}")
        if kind == "edit_plan_item":
            return {"collection": DREDGING, "plan_item": self.rows[kind], "why": "An invented turn of the weather.",
                    "changes": {"due": f"2027-{1 + number % 12:02d}-{1 + part + 4 * (number // 12):02d}"}}
        if kind == "change_records":
            return {"operation": "records.retract", "arguments": {"collection": DELIVERIES, "item_id": self.rows[kind][turn], "why": "An invented second look."}}
        return {"operation": "files.append", "arguments": {
            "path": self.rows[kind], "content": f"\nThe crew of round {name} counted the invented ropes again.\n"}}

    async def turn(self, kind, number, by):
        """Two saves: one that finds the service at rest, and one that comes as soon as the first is answered."""
        await self.before(kind, number)
        settled, found, crowding = self.door.settled, [], timed._crowding()

        async def at_once():
            return True

        for turn in (0, 1):
            self.door.settled = settled if turn else at_once
            try:
                times, reason = await self.door.save(by, kind, self.arguments(kind, number, by, turn))
            finally:
                self.door.settled = settled
            reply = self.reply if isinstance(self.reply, dict) else {}
            if kind in ("edit_record", "edit_plan_item") and not (reason or "").startswith(timed._NO_SAVE):
                self.rows[kind] = reply["id"]
            found.append({"times": {name: round(value, 2) for name, value in times.items()}, "reason": reason,
                          **({"refused": str(self.reply)[:400]} if (reason or "").startswith(timed._NO_SAVE) else {})})
        return {"saves": found, "crowding": round((crowding + timed._crowding()) / 2, 3)}


async def serve(door, _saves, _first, until):
    asking = Asking(door)
    AsServed.last.timers()
    for turn, by in enumerate(("core", "python")):
        for number in range(1000 * (turn + 1), 1000 * (turn + 1) + 60):
            times, reason = await door.save(by, "save_episode", asking.arguments("save_episode", number, by, 0))
            print(f"the first save after the start by {by}: {reason or 'made'}, {times['call']:.0f} ms", flush=True)
            if not (reason or "").startswith(timed._NO_SAVE):
                break
            await asyncio.sleep(3)
    import evermatter

    said(ready=os.path.dirname(evermatter.__file__))
    while line := await asyncio.to_thread(sys.stdin.readline):
        given = json.loads(line)
        try:
            said(**await asking.turn(**given))
        except Exception as error:  # noqa: BLE001 - the vault is invented, and the other kinds go on
            said(error=f"{type(error).__name__}: {error}"[:500])
    return {}


if __name__ == "__main__":
    orders.Order = AsServed
    timed._COMMANDS, timed._pairs, timed._report = KINDS, serve, lambda _found: None
    code = timed.main(sys.argv[1:])
    sys.stdout.flush()
    os._exit(code)
BENCH_END
cat > $T/bench/conduct.py <<'BENCH_END'
"""Time each kind of save made by the core before and after one change of it, and by Python in both trees, in turn on one machine.

    conduct.py TOP ROUNDS ENDS    TOP holds what run.sh made: the two trees, their engines and their vaults. ENDS is in seconds since 1970.

A round has four turns of each kind: the core and Python in each tree, in an order that changes. Only one of them saves at a time.
"""

import json
import os
import random
import statistics
import subprocess
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

from side import KINDS

TOP, ROUNDS, ENDS = Path(sys.argv[1]), int(sys.argv[2]), float(sys.argv[3])
SIDES, WRITERS = ("before", "after"), ("core", "python")
WAYS = [(side, by) for side in SIDES for by in WRITERS]
HERE = Path(__file__).resolve().parent
#: A turn beside more waiting for a processor than this says more of the machine than of the save.
CROWDED = 0.2


class Side:
    def __init__(self, name):
        self.name, tree, copy = name, TOP / f"tree-{name}", TOP / f"vault-{name}"
        env = {**os.environ, "PYTHONPATH": f"{tree}/src:{tree}/benchmarks", "EVERMATTER_READ_ENGINE_BINARY": str(TOP / f"engine-{name}")}
        self.log = (TOP / f"side-{name}.txt").open("w")
        self.process = subprocess.Popen(
            [sys.executable, str(HERE / "side.py"), "--vault", str(copy / "vault"), "--state-root", str(copy / "state"),
             "--work", str(TOP / f"work-{name}")], cwd=tree, env=env, text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.log)

    def answer(self):
        for line in self.process.stdout:
            if line.startswith("SAID "):
                return json.loads(line[5:])
            print(f"{self.name}: {line.rstrip()[:400]}", flush=True)
        raise SystemExit(f"RED: the service of the tree {self.name} ended with {self.process.wait()}; see its log")

    def turn(self, **what):
        print(json.dumps(what), file=self.process.stdin, flush=True)
        return self.answer()


def middle(values):
    ordered = sorted(values)
    late = statistics.quantiles(ordered, n=20, method="inclusive")[18] if len(ordered) > 1 else ordered[0]
    return f"{len(ordered)} {statistics.median(ordered):.0f} {statistics.fmean(ordered):.0f} {late:.0f}"


def by_the_core(lines, kind, side, nth):
    return [line for line in lines if (line["kind"], line["side"], line["by"]) == (kind, side, "core") and "saves" in line
            and line["crowding"] <= CROWDED and line["saves"][nth]["reason"] is None]


def table(lines):
    """One line for each kind and place in a turn. A save of the core counts here where the core made it."""
    told = ["TABLE in ms, each cell n median mean 95th; R: the service at rest, O: at once after another save",
            "kind | core before | core after | Python, tree before | Python, tree after || median of the differences in a round, "
            "(rounds where the first is quicker/rounds): core after-before | core after-Python after | core before-Python before"]
    for kind in KINDS:
        for nth, place in enumerate("RO"):
            cells, by_round = [], defaultdict(dict)
            for way in (("before", "core"), ("after", "core"), ("before", "python"), ("after", "python")):
                times = {line["number"]: line["saves"][nth]["times"]["call"] for line in lines
                         if (line["side"], line["by"]) == way and line["kind"] == kind and "saves" in line
                         and line["crowding"] <= CROWDED and line["saves"][nth]["reason"] is None}
                cells.append(middle(times.values()) if times else "-")
                for number, value in times.items():
                    by_round[number][way] = value
            if set(cells) == {"-"}:
                continue
            less = []
            for one, two in ((("after", "core"), ("before", "core")), (("after", "core"), ("after", "python")),
                             (("before", "core"), ("before", "python"))):
                pairs = [ways[one] - ways[two] for ways in by_round.values() if one in ways and two in ways]
                less.append(f"{statistics.median(pairs):+.0f} ({sum(value < 0 for value in pairs)}/{len(pairs)})" if pairs else "-")
            told.append(f"{kind} {place} | " + " | ".join(cells) + " || " + " | ".join(less))
    return told


def parts(lines):
    names = ("state", "ask", "derive", "turn", "service_cpu", "after")
    told = ["PARTS of a save by the core, medians in ms, before>after the change: " + ", ".join(names)]
    for kind in KINDS:
        for nth, place in enumerate("RO"):
            both = []
            for name in names:
                values = [[line["saves"][nth]["times"][name] for line in by_the_core(lines, kind, side, nth) if name in line["saves"][nth]["times"]]
                          for side in SIDES]
                both.append(">".join(f"{statistics.median(one):.0f}" if one else "-" for one in values))
            if set(both) != {"->-"}:
                told.append(f"{kind} {place}: " + ", ".join(both))
    return told


def left(lines):
    """What the table leaves out, each with its number."""
    crowded = Counter(line["kind"] for line in lines if line.get("crowding", 0) > CROWDED)
    told = [f"LEFT OUT beside other work: {dict(crowded) or 'none'}; highest share of waiting {max((line.get('crowding', 0) for line in lines), default=0)}"]
    reasons, slow = Counter(), defaultdict(list)
    for line in lines:
        for nth, save in enumerate(line.get("saves", ())):
            if save["reason"] is not None and not (line["by"] == "python" and save["reason"] == "off"):
                key = f"NOT MADE BY {line['by']}", line["kind"], line["side"], "RO"[nth], save["reason"], save.get("refused", "")[:150]
                reasons[key] += 1
                slow[key].append(save["times"]["call"])
        if "error" in line:
            reasons["ERROR", line["kind"], line["side"], line["by"], line["error"][:200]] += 1
    rows = [" ".join((str(count), *key)) + (f" median {statistics.median(slow[key]):.0f}" if key in slow else "")
            for key, count in sorted(reasons.items(), key=lambda one: (-one[1], one[0]))]
    return told + rows[:10] + ([f"and {len(rows) - 10} more rows like these"] if len(rows) > 10 else [])


def result(lines):
    """All that the log's last 9,000 characters hold of the run: the table whole, and of the parts as much as fits."""
    ending = "\n".join([*left(lines), *table(lines)])
    fitting, size = [], len(ending)
    for line in parts(lines):
        if (size := size + len(line) + 1) > 8300:
            fitting.append("(the other parts did not fit)")
            break
        fitting.append(line)
    (TOP / "result.txt").write_text("\n".join([*fitting, ending]) + "\n")


def main():
    sides = {name: Side(name) for name in SIDES}
    for name, side in sides.items():
        print(f"{name} is ready with", side.answer()["ready"], f"at {time.time() - BEGAN:.0f} s", flush=True)
    lines, drawn, kinds = [], random.Random(27), list(KINDS)
    orders = [WAYS[turn:] + WAYS[:turn] for turn in range(4)]
    orders += [list(reversed(order)) for order in orders]
    with (TOP / "turns.jsonl").open("w") as out:
        for number in range(ROUNDS):
            for place, kind in enumerate(drawn.sample(kinds, len(kinds))):
                if time.time() > ENDS:
                    break
                for side, by in orders[(number + place) % len(orders)]:
                    line = {"kind": kind, "number": number, "side": side, "by": by, **sides[side].turn(kind=kind, number=number, by=by)}
                    lines.append(line)
                    print(json.dumps(line), file=out, flush=True)
            result(lines)  # a run that something ends has told this much
            if time.time() > ENDS:
                print(f"the time ended in round {number}")
                break
            for kind in list(kinds):
                of_core = [save["reason"] is None for line in lines if line["kind"] == kind and line["by"] == "core" for save in line.get("saves", ())]
                if number == 2 and not any(of_core):
                    kinds.remove(kind)
                    print(f"NO MORE OF {kind}: the core made none of its {len(of_core)} saves in three rounds")
            if number in (0, 1, 2) or number % 10 == 9:
                print(f"round {number} ended at {time.time() - BEGAN:.0f} s", flush=True)
    made = Counter((line["kind"], line["side"]) for line in lines if line["by"] == "core" for save in line.get("saves", ()) if save["reason"] is None)
    missing = [kind for kind in KINDS if not all(made[kind, side] for side in SIDES)]
    print("KINDS WITHOUT A SAVE OF THE CORE ON BOTH SIDES:", missing or "none", flush=True)
    for side in sides.values():
        side.process.stdin.close()
        for line in side.process.stdout:
            print(f"{side.name}: {line.rstrip()[:300]}")
    return 1 if missing else 0


BEGAN = time.time()
if __name__ == "__main__":
    sys.exit(main())
BENCH_END
cat > $T/speed.patch <<'PATCH_TEXT_END'
diff --git a/benchmarks/write_conformance/cases.py b/benchmarks/write_conformance/cases.py
index 7f4d4b8d05ac779074e721d30011254ec2b0e77e..c4db5dce179b642bdcf41966ff8e8947b1446df8 100644
--- a/benchmarks/write_conformance/cases.py
+++ b/benchmarks/write_conformance/cases.py
@@ -759,6 +759,12 @@ CASES: tuple[Case, ...] = (
         _observe(_CHECKLIST, "The ice is told in [[Ice watch notes]]", meanwhile=(_page("Ice watch notes", 0xD1),)),
         _read(_CHECKLIST), _read("Ice watch notes"),
     )),
+    Case("add_observation/meanwhile_linked_claim", (  # the link led to a claim, and now the claim has another name
+        _create("Ice lamp watch", "The lamp was watched.\n\n## Observations\n- [finding] The lamp was dim #harbor ^dim"),
+        _observe(_CHECKLIST, "The lamp is told in [[Ice lamp watch#^dim]]",
+                 meanwhile=(Edit("Ice lamp watch", " ^dim", " ^faint"),)),
+        _read(_CHECKLIST), _read(_CHECKLIST, "units"),
+    )),
     Case("add_observation/meanwhile_other_pages", (  # the pages of the cases below, which this save does not reach
         _observe(_ROSTER, "The rota was read before the ice came", meanwhile=(
             _page(_SAW, 0xD3), _page(_ICE_LINKS, 0xD4), _page("Ice sled", 0xD5, "Ice sled log"), _page("Ice rope notes", 0xD6),
@@ -856,8 +862,11 @@ CASES: tuple[Case, ...] = (
             _RECENT, Edit("log", "\n---\n", "\n---\n\n## [2026-03-01] another | ice\n\nAn invented entry.\n\n"))),
         _read("Ice drill method"),
     ), python=_OVERTAKEN),
-    Case("create_note/meanwhile_cited_page", (  # the source gets a line of another hand, and the save adds its link there
+    # The source gets a line of another hand, and the save adds its link there. A second letter lies beside it, since Python makes
+    # the save when the page that changed stands alone in its folder.
+    Case("create_note/meanwhile_cited_page", (
         Step("save_source", {"title": "Ice buyer letter", "source_kind": "letter", "content": "The ice is sold.\n"}, SAVED),
+        Step("save_source", {"title": "Ice carrier letter", "source_kind": "letter", "content": "The ice is on its way.\n"}, SAVED),
         _create("Ice sale method", "Sell it early.\n\n## Observations\n- [finding] Early ice sells #harbor",
                 sources=["[[Ice buyer letter]]"], meanwhile=(Edit("%ice-buyer-letter%", "The ice is sold.", "The ice is all sold."),)),
         _read("Ice sale method"), _read("Ice buyer letter"),
diff --git a/benchmarks/write_conformance/child.py b/benchmarks/write_conformance/child.py
index c78fb327b75b4f7a48b5188bdc61e645a67ed748..6566bd287f677ee97dea05e353c13cd4970b8e7f 100644
--- a/benchmarks/write_conformance/child.py
+++ b/benchmarks/write_conformance/child.py
@@ -29,7 +29,9 @@ from pathlib import Path
 from typing import Any
 
 from . import histories
+from . import order as orders
 from .cases import ANY, BY_ID, OUTSIDE, READ, SAVED, Case, Row, Step, plans, saves
+from .clock import Clock
 from .order import Order
 from .sources import Mint, Sources
 
@@ -463,6 +465,14 @@ async def _twin(arguments: argparse.Namespace, sources: Sources) -> dict[str, An
             from .doctored import Doctored
 
             candidate = Doctored(candidate, camera, vault, recorded)
+        from evermatter import call_spans, command_surface, semantic_contract
+
+        clock = Clock(Path(f"{arguments.out}.clock.jsonl"))
+        semantic_contract._build_corpus_context_with_census = clock.timed(
+            "corpus", semantic_contract._build_corpus_context_with_census)
+        orders._await_rows = clock.timed("rows_wait", orders._await_rows)
+        call_spans.MAX_NAMES_PER_CALL = 4096  # above the service's own limit it adds the rest up without their names
+        command_surface.pop_call_spans = clock.phases(command_surface.pop_call_spans)
         core: Any = None
         cores: Sequence[str] = ()  # the commands that the engine saves
         if arguments.served:
@@ -471,7 +481,7 @@ async def _twin(arguments: argparse.Namespace, sources: Sources) -> dict[str, An
             from .served import Served
 
             assert recorded is not None
-            candidate = core = Served(door, store, vault, recorded["steps"])
+            candidate = core = Served(door, store, vault, recorded["steps"], clock)
             core.install()
             cores = save_route.commands()
         if arguments.planned:
@@ -530,27 +540,37 @@ async def _twin(arguments: argparse.Namespace, sources: Sources) -> dict[str, An
                     raise  # an earlier save went another way: the history ends here, and what came before is compared
                 unasked.append(str(absent))
                 return False
-            started, again = time.perf_counter(), 0
+            again = 0
             async with order.reply_first():
+                clock.begin()
+                started = time.perf_counter()
                 if step.tool == histories.ANOTHER:
                     await asyncio.to_thread(between.before, vault, step.meanwhile)
-                    outcome = serve.Outcome(False, {})
+                    outcome, seconds = serve.Outcome(False, {}), time.perf_counter() - started
                 else:
                     if step.meanwhile and not arguments.served:
                         await asyncio.to_thread(between.before, vault, step.meanwhile)
                         await asyncio.to_thread(_titles_at_hand, vault)
+                        # The other writer's commit is no part of the save.
+                        clock.begin()
+                        started = time.perf_counter()
                     outcome = await asyncio.wait_for(candidate.call(at, step, sent), CALL_SECONDS)
                     # A large vault can still build its index when a save comes. Python saves nothing then and asks for the
                     # same call again, as a client sends it. Without it every later save starts from another store.
                     while arguments.real and _saves_later(outcome) and again < AGAIN:
                         again += 1
                         await asyncio.sleep(AGAIN_SECONDS)
+                        # The time of a save is that of the call that made it. The calls before it made none.
+                        clock.begin()
+                        started = time.perf_counter()
                         outcome = await asyncio.wait_for(candidate.call(at, step, sent), CALL_SECONDS)
+                    seconds = time.perf_counter() - started
                     if step.meanwhile:
                         # Another writer's page came at another point of each twin's save, and a page of a new collection moves
                         # no key: the service's file watcher would do that. So the next reader of each twin builds its map anew.
                         await asyncio.to_thread(find.evict_resolver_caches, vault)
-            seconds = time.perf_counter() - started
+            clock.end(tuple(at), step.tool, seconds, by=candidate.by(at) or "core" if arguments.served else "python",
+                      error=bool(outcome.error), again=again)
             spent("call")
             await _quiet(camera, store, vault, order)
             if candidate.settled(at, view.before):
diff --git a/benchmarks/write_conformance/clock.py b/benchmarks/write_conformance/clock.py
new file mode 100644
index 0000000000000000000000000000000000000000..393121136f6dce2dc09c6c40533bac060934747f
--- /dev/null
+++ b/benchmarks/write_conformance/clock.py
@@ -0,0 +1,143 @@
+"""What each save of a twin took, one line a save, on disk before the next one begins.
+
+A twin keeps its records in memory and stores them at its end, so a run that something stops loses the times of the saves
+that it made. A line holds numbers, the names of commands and the engine's own reasons, and nothing that a save said.
+"""
+
+from __future__ import annotations
+
+import json
+import os
+import sys
+import threading
+import time
+from collections import Counter
+from collections.abc import Callable, Iterator, Mapping
+from contextlib import contextmanager
+from pathlib import Path
+from typing import Any
+
+#: The spans of a call that only the comparison makes. A service has none of them, so a time without them is the save's.
+TOOL = ("recheck", "move_on", "pages", "read_ahead")
+#: A wait that only the comparison adds: the advice stands still until the rows of the save are there, and a service answers
+#: without them. What another thread does meanwhile is the save's work all the same, so its processor time stays.
+WAITS = ("rows_wait",)
+#: How often a look at the threads of the twin names the functions that a save is in, so that a part without a span has a name
+#: too. A look costs far less than its interval, the same in both twins.
+LOOK_SECONDS = 0.01
+#: A function that a save was in at fewer looks is left out of the line.
+LOOKS = 2
+
+
+class Clock:
+    """The spans of the save that runs, and the file that the save's line goes to.
+
+    A span can hold others, and `corpus` can stand in any of them: the pages, which no twin keeps in memory, read for a save.
+    ``time.perf_counter`` goes on in a twin whose clock stands still. The line also has the processor time of all threads of the
+    twin, which says more than the seconds do on a machine that other programs use. The engine tells its own.
+    """
+
+    def __init__(self, file: Path) -> None:
+        self._file = file
+        self._spans: dict[str, list[float]] = {}
+        self._asks: list[dict[str, Any]] = []
+        self._phases: dict[str, float] = {}
+        self._cpu = 0.0
+        #: Whether this thread is in a span that only the comparison makes. What runs in it is no part of the save either.
+        self._tool = threading.local()
+        #: How many spans of `TOOL` and `WAITS` are open. A look at the threads counts nothing meanwhile.
+        self._out = 0
+        self._lock, self._runs, self._looks = threading.Lock(), threading.Event(), Counter()
+        self._looker: threading.Thread | None = None
+
+    def _look(self) -> None:
+        """Count the product's functions that any thread is in, once a function and a look. It holds names alone."""
+        here = threading.get_ident()
+        while True:
+            self._runs.wait()
+            time.sleep(LOOK_SECONDS)
+            if self._out:
+                continue
+            found = set()
+            for thread, frame in sys._current_frames().items():
+                while frame is not None and thread != here:
+                    module = frame.f_globals.get("__name__", "")
+                    if module.startswith("evermatter."):
+                        found.add(f"{module.removeprefix('evermatter.')}.{frame.f_code.co_qualname}")
+                    frame = frame.f_back
+            with self._lock:
+                if self._runs.is_set():
+                    self._looks.update(found)
+
+    @contextmanager
+    def span(self, name: str) -> Iterator[None]:
+        if getattr(self._tool, "runs", False):
+            yield
+            return
+        began, spent = time.perf_counter(), time.process_time()
+        self._tool.runs, is_out = name in TOOL, name in (*TOOL, *WAITS)
+        with self._lock:
+            self._out += is_out
+        try:
+            yield
+        finally:
+            self._tool.runs = False
+            with self._lock:
+                self._out -= is_out
+            if name in TOOL:
+                self._cpu += time.process_time() - spent
+            self._spans.setdefault(name, []).append(round(time.perf_counter() - began, 4))
+
+    def timed(self, name: str, call: Callable[..., Any]) -> Callable[..., Any]:
+        """``call``, with each run of it as a span. A run inside another one of this name is a part of that one."""
+        open_here = threading.local()
+
+        def run(*arguments: Any, **options: Any) -> Any:
+            if getattr(open_here, "is_open", False):
+                return call(*arguments, **options)
+            open_here.is_open = True
+            try:
+                with self.span(name):
+                    return call(*arguments, **options)
+            finally:
+                open_here.is_open = False
+
+        return run
+
+    def asked(self, seconds: float, reason: str | None, timings: Mapping[str, float]) -> None:
+        """One question to the engine, with what the engine says of its own time."""
+        self._asks.append({"seconds": round(seconds, 4), "reason": reason, **{name: round(value, 1) for name, value in timings.items()}})
+
+    def phases(self, pop: Callable[[str | None], list[dict[str, Any]]]) -> Callable[[str | None], list[dict[str, Any]]]:
+        """``pop``, which gives the service the phases that it timed of a call by itself, with a copy of them for the line. A
+        phase holds what runs in it, so one of them can hold others and the waits of `WAITS`."""
+
+        def popped(token: str | None) -> list[dict[str, Any]]:
+            found = pop(token)
+            for phase in found:
+                self._phases[phase["name"]] = round(self._phases.get(phase["name"], 0.0) + phase["ms"], 1)
+            return found
+
+        return popped
+
+    def begin(self) -> None:
+        if self._looker is None:
+            self._looker = threading.Thread(target=self._look, name="clock-looks", daemon=True)
+            self._looker.start()
+        self._spans, self._asks, self._phases, self._cpu = {}, [], {}, time.process_time()
+        with self._lock:
+            self._looks.clear()
+        self._runs.set()
+
+    def end(self, at: tuple[str, int], command: str, seconds: float, **more: Any) -> None:
+        """Write the line of the save that ended."""
+        cpu = time.process_time() - self._cpu
+        with self._lock:
+            self._runs.clear()
+            looks = {name: count for name, count in self._looks.most_common() if count >= LOOKS}
+        own = sum(sum(self._spans.get(name, ())) for name in (*TOOL, *WAITS))
+        line = {"case": at[0], "step": at[1], "command": command, "seconds": round(seconds, 4), "save": round(seconds - own, 4),
+                "cpu": round(cpu, 4), "load": round(os.getloadavg()[0], 2), **self._spans, "engine": self._asks, **more,
+                "phases_ms": dict(sorted(self._phases.items(), key=lambda phase: -phase[1])), "looks": looks}
+        with self._file.open("a", encoding="utf-8") as out:
+            out.write(json.dumps(line) + "\n")
diff --git a/benchmarks/write_conformance/served.py b/benchmarks/write_conformance/served.py
index 57a5d29cb18185f36bee86b7d377a46650beebf8..c7080c3cecb910c6840291281cbe0e08195b11b7 100644
--- a/benchmarks/write_conformance/served.py
+++ b/benchmarks/write_conformance/served.py
@@ -8,18 +8,19 @@ Python's, and is counted with the reason.
 from __future__ import annotations
 
 import contextvars
-import dataclasses
 import fcntl
 import os
 import signal
 import sqlite3
 import subprocess
+import sys
 import tempfile
 import time
 from collections import Counter
 from collections.abc import Callable, Iterable, Mapping, Sequence
 from concurrent.futures import ThreadPoolExecutor
 from contextlib import closing
+from dataclasses import replace
 from functools import partial
 from itertools import count, islice
 from pathlib import Path
@@ -35,6 +36,7 @@ from evermatter.stored_rows import STORE
 from . import between, planned
 from .candidate import At, Python
 from .cases import Edit, Row, Step
+from .clock import Clock
 from .parts import new_bytes
 from .score import READS
 from .sources import ANOTHER
@@ -272,9 +274,11 @@ def made() -> Counter[str]:
 class Served(Python):
     """Python's service with the setting of each ported command on."""
 
-    def __init__(self, door: Any, store: Path, vault: Path, reference: Sequence[Mapping[str, Any]]) -> None:
+    def __init__(
+        self, door: Any, store: Path, vault: Path, reference: Sequence[Mapping[str, Any]], clock: Clock | None = None,
+    ) -> None:
         super().__init__(door, store)
-        self.vault, self.core = vault, Core(store)
+        self.vault, self.core, self.clock = vault, Core(store), clock or Clock(Path(os.devnull))
         self.timings: list[dict[str, float]] = []
         #: Who made each step's save, as `made` counts it. A step that asks for none is not in here.
         self._by: dict[At, str] = {}
@@ -283,6 +287,7 @@ class Served(Python):
         self._ids = {tuple(step["at"]): stored_ids(step) for step in reference}
         self._at: At | None = None
         self._derives = False
+        self._route: Any = None
         #: What another writer commits inside this step's save, until it did.
         self._edits: Sequence[Edit | Row] = ()
         #: Why that commit failed. The route tells its caller only that the save's outcome is not known.
@@ -295,6 +300,7 @@ class Served(Python):
             read_engine_client,
             save_door,
             save_protocol,
+            save_rebuild,
             save_route,
             save_settle,
             save_state,
@@ -304,7 +310,7 @@ class Served(Python):
         from evermatter.collection_store import connection, preview
 
         connection.wal_reset_fixed = lambda *_version: True  # as `planned.frame` says of it
-        core, vault, stated_now, asks = self.core, self.vault, stated, count()
+        core, vault, clock, stated_now, asks = self.core, self.vault, self.clock, stated, count()
 
         class Route(save_route.Route):
             def grant(self, manager: LeaseManager) -> dict[str, Any]:
@@ -313,22 +319,53 @@ class Served(Python):
                     self.client.reopen_store(read_engine_client._EPOCH)
                 return core.grant(manager)
 
-            def state(self, owners: tuple[str, ...], asked: Iterable[str] = ()) -> dict[str, dict[str, Any]]:
+            def state(
+                self, owners: tuple[str, ...], asked: Iterable[str] = (), files: object = None, *,
+                seconds: float | None = None,
+            ) -> dict[str, dict[str, Any]]:
                 """What the route states. A part that it kept too long is a fault of this run."""
-                held = super().state(owners, asked)
+                with clock.span("state"):
+                    held = super().state(owners, asked, files, seconds=seconds)
                 if next(asks) % RECHECK_EVERY:
                     return held
                 paths = held["inputs"]["places"]["paths"]
-                now = stated_now(vault, save_state.Kept(vault), owners, paths)
+                with clock.span("recheck"):
+                    now = stated_now(vault, save_state.Kept(vault), owners, paths)
                 stale = [name for owner in now for name in now[owner]
                          if name != "places" and held[owner][name] != now[owner][name]]
                 stale += [path for path in paths if save_state_rows.place(held["inputs"]["places"], path)
                           != save_state_rows.place(now["inputs"]["places"], path)]
                 if stale:
-                    raise RuntimeError(f"the kept state is stale: {', '.join(stale)}")
+                    told = f"the kept state is stale: {', '.join(stale)}"
+                    print(told, file=sys.stderr, flush=True)  # the route's log names only the type of the error
+                    raise RuntimeError(told)
                 return held
 
-        route = Route(vault, core.client.socket_path)
+            def places(self, paths: list[str]) -> dict[str, Any]:
+                with clock.span("places"):
+                    return super().places(paths)
+
+            def with_places(
+                self, held: dict[str, Any], asked: Iterable[str], *, seconds: float | None = None,
+            ) -> dict[str, Any] | None:
+                with clock.span("state"):
+                    return super().with_places(held, asked, seconds=seconds)
+
+        # What `state` holds: the marks of each part, which every save compares, and each part that is read again.
+        save_state._registries = clock.timed("marks registries", save_state._registries)  # `Kept.at` asks for these by name
+        for name in ("trail", "relayouts"):
+            setattr(save_state_rows, name, clock.timed(name, getattr(save_state_rows, name)))
+        save_state_rows.Places.at = clock.timed("placed", save_state_rows.Places.at)
+        marks = {save_state._registries: save_state._registries}
+
+        def named(part: save_state._Part) -> save_state._Part:
+            name = f"{part.owner} {part.name or 'rules'}"
+            basis = marks.setdefault(part.basis, clock.timed(f"marks {name}", part.basis))
+            return replace(part, basis=basis, read=clock.timed(name, part.read))
+
+        parts = tuple(map(named, save_state._parts()))
+        with patch.object(save_state, "_parts", lambda: parts):
+            route = self._route = Route(vault, core.client.socket_path)
         route.client = core.client
         ask, given = core.client.save, save_protocol.Given.here
 
@@ -349,7 +386,9 @@ class Served(Python):
         def asking(command: str, *arguments: Any, **options: Any) -> Any:
             again = partial(ask, command, *arguments, **options)
             for left in reversed(range(_ASKS)):
+                began = time.perf_counter()
                 reply = core.between(again, another()) if self._edits else again()
+                clock.asked(time.perf_counter() - began, reply.reason, reply.timings)
                 if reply.reason == _LATE and left:
                     save_settle._take_back(vault, preview.bound_writer(vault).connection, options["token"], [])
                 elif reply.reason not in _BUSY:
@@ -363,7 +402,7 @@ class Served(Python):
 
         def replayed(**named: Any) -> Any:
             assert self._at is not None
-            return dataclasses.replace(given(**named), ids=[*self._ids[tuple(self._at)], *islice(self._spare, _SPARE)], turn_ns=time.time_ns())
+            return replace(given(**named), ids=[*self._ids[tuple(self._at)], *islice(self._spare, _SPARE)], turn_ns=time.time_ns())
 
         serving = save_settle.serving
 
@@ -378,8 +417,17 @@ class Served(Python):
         core.client.save, save_protocol.Given.here = asking, replayed
         save_settle._journal = lambda _root, token: core.private / "journal" / f"{token}.jsonl"
         save_settle.serving = handed_back
-        # Neither twin keeps the pages in memory (`environment.isolate`), and Python's saves read them for their advice.
-        save_door._corpus_at_hand = semantic_contract.build_corpus_context
+        save_route._python_refuses = clock.timed("python_refuses", save_route._python_refuses)
+        # What the call does around the engine. `request` holds the spans of the state, and the ones that follow here.
+        save_route._request = clock.timed("request", save_route._request)
+        read_engine_client.governance_digest = clock.timed("digest", read_engine_client.governance_digest)
+        save_rebuild.admit = clock.timed("admit", save_rebuild.admit)
+        save_state.walk = clock.timed("walk", save_state.walk)
+        save_door.follow_saved = clock.timed("follow", save_door.follow_saved)
+        # Python's own save reads the pages that it does not have in memory for its advice, and a service's core save never
+        # does. Where the service has none, they are read here for the same advice, in the time of the comparison.
+        at_hand, read_all = save_door._corpus_at_hand, clock.timed("pages", semantic_contract.build_corpus_context)
+        save_door._corpus_at_hand = lambda root: at_hand(root) or read_all(root)
         save_protocol.new_token = _real_token(save_protocol.new_token)
         save_route._route, save_route.BUDGET_MS = lambda _root: route, _BUDGET_MS
         save_route._OPEN = tuple(save_route.commands())  # the commands that a release still keeps in the service too
@@ -404,7 +452,11 @@ class Served(Python):
                 raise RuntimeError(f"{at} cannot credit one save for {delta.total()} route outcomes")
             self.routed[at], self._by[at] = next(iter(delta))
         if self._by.get(at) == "core" and self._derives:
-            self._move_on()
+            with self.clock.span("move_on"):
+                self._move_on()
+        if delta:
+            with self.clock.span("read_ahead"):
+                self._read_ahead()
         return outcome
 
     def by(self, at: At) -> str | None:
@@ -412,6 +464,15 @@ class Served(Python):
         by = self._by.get(at)
         return READS if by is None else None if by == "core" else by.rpartition(" ")[2]
 
+    def _read_ahead(self) -> None:
+        """A service reads the state again half a second after each save (`Route._keep_fresh`). The next save comes sooner
+        here, and would else wait for that read, which no person's next save does."""
+        from evermatter import save_route
+
+        assert self._route is not None
+        owners = {owner for command in save_route.commands() for owner in save_route._PORTED[command]}
+        save_route.Route.state(self._route, tuple(sorted(owners)))
+
     def _move_on(self) -> None:
         """Python derives in a commit of its own (`planned.Transaction._commit`)."""
         between.with_writer(self.vault, planned.move_on)
diff --git a/benchmarks/write_conformance/timed.py b/benchmarks/write_conformance/timed.py
index 82dbc479221e57ca2c251b8f6e01bb45c56f89f9..88d585fd69d995086171880a694da0272ab9d53d 100644
--- a/benchmarks/write_conformance/timed.py
+++ b/benchmarks/write_conformance/timed.py
@@ -138,10 +138,22 @@ class _Door:
                 save_door.serve(vault, core)
                 return core.grant(manager)
 
-            def state(self, owners: tuple[str, ...], asked: Iterable[str] = ()) -> dict[str, dict[str, Any]]:
+            def state(
+                self, owners: tuple[str, ...], asked: Iterable[str] = (), files: object = None, *,
+                seconds: float | None = None,
+            ) -> dict[str, dict[str, Any]]:
                 began = time.perf_counter()
                 try:
-                    return super().state(owners, asked)
+                    return super().state(owners, asked, files, seconds=seconds)
+                finally:
+                    stated.append((time.perf_counter() - began) * 1000)
+
+            def with_places(
+                self, held: dict[str, Any], asked: Iterable[str], *, seconds: float | None = None,
+            ) -> dict[str, Any] | None:
+                began = time.perf_counter()
+                try:
+                    return super().with_places(held, asked, seconds=seconds)
                 finally:
                     stated.append((time.perf_counter() - began) * 1000)
 
diff --git a/native/read-engine/src/derive/inputs.rs b/native/read-engine/src/derive/inputs.rs
index d36f33e0e9ddf3f2c618cd868df00d399e9b2a74..138acbc6266f3a83290d68ad046d9451f07db286 100644
--- a/native/read-engine/src/derive/inputs.rs
+++ b/native/read-engine/src/derive/inputs.rs
@@ -134,22 +134,46 @@ fn is_alone(store: &Connection, path: &str) -> Derived<bool> {
     store.query_row(alone, params![path, folder, past], |row| row.get(0)).map_err(|_| UNREAD)
 }
 
-/// The paths whose place Python has still to state. A save that has one of them may not commit: it went on with
-/// `PRESUMED` in its place only to find the others, so that Python is asked once for all of them.
+/// The paths whose place Python has still to state, and the places that it has given for others since it stated the inputs.
+/// A save may not commit with one that is still to state: it went on with `PRESUMED` in its place only to find the others,
+/// so that Python is asked once for all of them.
 #[derive(Clone, Debug, Default)]
-pub struct Unplaced(Arc<Mutex<BTreeSet<String>>>);
+pub struct Unplaced(Arc<Mutex<Open>>);
+
+#[derive(Debug, Default)]
+struct Open {
+    paths: BTreeSet<String>,
+    given: BTreeMap<String, Place>,
+}
 
 impl Unplaced {
-    fn paths(&self) -> MutexGuard<'_, BTreeSet<String>> {
+    fn open(&self) -> MutexGuard<'_, Open> {
         self.0.lock().unwrap_or_else(|poisoned| poisoned.into_inner())
     }
 
     pub fn is_empty(&self) -> bool {
-        self.paths().is_empty()
+        self.open().paths.is_empty()
     }
 
     pub fn list(&self) -> Vec<String> {
-        self.paths().iter().cloned().collect()
+        self.open().paths.iter().cloned().collect()
+    }
+
+    /// Takes the places that Python gives for the paths. Whether everything that went on without them stands: each path has
+    /// the place that was presumed. If not, what starts again from `Inputs::with_given` has the right ones.
+    pub fn give(&self, places: BTreeMap<String, Place>) -> bool {
+        let mut open = self.open();
+        let stands = open.paths.iter().all(|path| places.get(path) == Some(&*PRESUMED));
+        open.paths.retain(|path| !places.contains_key(path));
+        open.given.extend(places);
+        stands
+    }
+
+    fn presume(&self, path: &str) {
+        let mut open = self.open();
+        if open.given.get(path) != Some(&*PRESUMED) {
+            open.paths.insert(path.to_owned());
+        }
     }
 }
 
@@ -395,7 +419,7 @@ impl Layout {
 }
 
 /// A path as the vault's layout and policy see it.
-#[derive(Clone, Default, Deserialize)]
+#[derive(Clone, Debug, Default, Deserialize, PartialEq)]
 pub struct Place {
     pub in_kb: bool,
     pub in_vault: bool,
@@ -453,11 +477,21 @@ impl Inputs {
     /// into `unplaced`, and has the place of an ordinary note until then.
     pub fn place(&self, store: &Connection, path: &str) -> Derived<&Place> {
         Ok(self.stated(store, path)?.unwrap_or_else(|| {
-            self.unplaced.paths().insert(path.to_owned());
+            self.unplaced.presume(path);
             &PRESUMED
         }))
     }
 
+    /// The inputs with the places that Python has given for `unplaced`.
+    pub fn with_given(mut self, unplaced: &Unplaced) -> Inputs {
+        for (path, place) in &unplaced.open().given {
+            self.places.paths.insert(path.clone(), self.places.kinds.len());
+            self.places.kinds.push(place.clone());
+        }
+        self.unplaced = unplaced.clone();
+        self
+    }
+
     /// The place of a page if Python stated it, for a reader that can do without.
     pub fn stated(&self, store: &Connection, path: &str) -> Derived<Option<&Place>> {
         let places = &self.places;
@@ -542,6 +576,25 @@ mod tests {
         trail.leaves(&store(changes)).unwrap()
     }
 
+    /// Catches a save that keeps what it made for an ordinary note though the page is another, and one that has to begin
+    /// again for a page that is what it was taken for.
+    #[test]
+    fn what_was_made_without_a_place_stands_only_for_an_ordinary_note() {
+        let source = Place { lane: Some(Lane::Sources), ..PRESUMED.clone() };
+        let given = |path: &str, place: &Place| BTreeMap::from([(path.to_owned(), place.clone())]);
+        let unplaced = Unplaced::default();
+        unplaced.presume("Notes/a.md");
+        assert!(unplaced.give(given("Notes/a.md", &PRESUMED)));
+        unplaced.presume("Notes/a.md");
+        assert!(unplaced.is_empty(), "it was given, and what was made with it stands");
+        unplaced.presume("Sources/b.md");
+        assert!(!unplaced.give(given("Notes/a.md", &PRESUMED)));
+        assert_eq!(unplaced.list(), ["Sources/b.md"], "nobody gave its place");
+        assert!(!unplaced.give(given("Sources/b.md", &source)) && unplaced.is_empty());
+        unplaced.presume("Sources/b.md");
+        assert!(!unplaced.is_empty(), "a plan that does not have the place that was given");
+    }
+
     /// A second plan that takes the names or the rules of before the other writer's commit is the wrong plan again.
     #[test]
     fn a_state_that_was_read_from_a_changed_page_is_out_of_date() {
diff --git a/native/read-engine/src/derive/land.rs b/native/read-engine/src/derive/land.rs
index bb3d5ee9e1651e67cda5418fe4ae6766221791ee..1d3d7056eabe6fde1d95ebad781b378fdc742d5f 100644
--- a/native/read-engine/src/derive/land.rs
+++ b/native/read-engine/src/derive/land.rs
@@ -9,7 +9,7 @@ use std::rc::Rc;
 
 use rusqlite::{Connection, OptionalExtension};
 
-use super::inputs::Inputs;
+use super::inputs::{Inputs, Place};
 use super::interpret::recognised;
 use super::lineage::Stated;
 use super::names::quoted;
@@ -37,9 +37,22 @@ pub struct Catalogue<'a> {
     /// Whether the store records relationships between units apart from their text.
     has_relationships: bool,
     targets: RefCell<HashMap<String, Rc<Derived<Option<Target>>>>>,
+    /// What another catalogue under the same inputs has read of the pages that links name. See `Read`.
+    before: HashMap<String, Read>,
+    /// What this one reads of them.
+    read: RefCell<HashMap<String, Read>>,
     pub entities: Index,
 }
 
+/// A page that a link names, as a catalogue read it: its place, its bytes, their revision, and what they make. A later
+/// catalogue takes what they made only if its own store holds the same three.
+pub struct Read {
+    place: Place,
+    body: String,
+    revision: Option<i64>,
+    target: Rc<Derived<Option<Target>>>,
+}
+
 /// The links of one page. What the page itself holds comes from its own reading and not from the store.
 pub struct Links<'a, 's> {
     pub page: &'a Page<'a>,
@@ -282,10 +295,21 @@ impl<'a> Catalogue<'a> {
             has_revisions: holds("SELECT 1 FROM pragma_table_info('store_pages') WHERE name = 'revision'")?,
             has_relationships: holds("SELECT 1 FROM sqlite_master WHERE name = 'store_relationships'")?,
             targets: RefCell::default(),
+            before: HashMap::new(),
+            read: RefCell::default(),
             entities,
         })
     }
 
+    /// The catalogue with the pages that another one has `read`, under the same inputs but for the names of the Entities.
+    pub fn with_read(self, read: HashMap<String, Read>) -> Catalogue<'a> {
+        Catalogue { before: read, ..self }
+    }
+
+    pub fn into_read(self) -> HashMap<String, Read> {
+        self.read.into_inner()
+    }
+
     /// The page's own relationships that the store records apart from its text: the graph edges of them, and the relation
     /// and target page of each that holds.
     pub(super) fn recorded(&self, path: &str) -> Derived<(Vec<Stated>, Vec<(String, String)>)> {
@@ -373,27 +397,42 @@ impl<'a> Catalogue<'a> {
         Ok(row.map_err(|_| UNREAD)?.is_some())
     }
 
-    fn read(&self, path: &str) -> Derived<Option<Target>> {
+    fn read(&self, path: &str) -> Rc<Derived<Option<Target>>> {
+        self.taken(path).unwrap_or_else(|refusal| Rc::new(Err(refusal)))
+    }
+
+    fn taken(&self, path: &str) -> Derived<Rc<Derived<Option<Target>>>> {
         let query = if self.has_revisions {
             "SELECT body, revision FROM store_pages WHERE path = ?1"
         } else {
             "SELECT body, NULL FROM store_pages WHERE path = ?1"
         };
-        let row = self.store.query_row(query, [path], |row| Ok((row.get_ref(0)?.as_bytes()?.to_vec(), row.get(1)?)));
-        let Some((body, revision)) = row.optional().map_err(|_| UNREAD)? else { return Ok(None) };
-        let Ok(text) = String::from_utf8(body) else { return Ok(None) };
+        let row = self.store.query_row(query, [path], |row| {
+            Ok((row.get_ref(0)?.as_bytes()?.to_vec(), row.get::<_, Option<i64>>(1)?))
+        });
+        let found = row.optional().map_err(|_| UNREAD)?;
+        let found = found.and_then(|(body, revision)| Some((String::from_utf8(body).ok()?, revision)));
+        let Some((body, revision)) = found else { return Ok(Rc::new(Ok(None))) };
         let place = self.inputs.place(self.store, path)?;
         if place.structured {
-            return Ok(None);
+            return Ok(Rc::new(Ok(None)));
+        }
+        let before = self.before.get(path);
+        if let Some(read) = before.filter(|read| read.body == body && read.revision == revision && read.place == *place) {
+            return Ok(read.target.clone());
         }
-        Target::new(path, &parse::read(text, self.inputs.grammar(place))?, revision, self.inputs)
+        let reading = parse::read(body.clone(), self.inputs.grammar(place))?;
+        let target = Rc::new(Target::new(path, &reading, revision, self.inputs));
+        let read = Read { place: place.clone(), body, revision, target: target.clone() };
+        self.read.borrow_mut().insert(path.to_owned(), read);
+        Ok(target)
     }
 
     fn target(&self, path: &str) -> Rc<Derived<Option<Target>>> {
         if let Some(target) = self.targets.borrow().get(path) {
             return target.clone();
         }
-        let target = Rc::new(self.read(path));
+        let target = self.read(path);
         self.targets.borrow_mut().insert(path.to_owned(), target.clone());
         target
     }
diff --git a/native/read-engine/src/derive/mod.rs b/native/read-engine/src/derive/mod.rs
index 30b50ac5eaffbd71319e2be7847a5114bfc9a40d..7ce7ed69ff6dd143dc8d92cb99d9221b893025a9 100644
--- a/native/read-engine/src/derive/mod.rs
+++ b/native/read-engine/src/derive/mod.rs
@@ -105,6 +105,52 @@ impl<'a> Source<'a> {
     }
 }
 
+/// What a page's bytes give by themselves: its reading and its own rows, made before a store has the page. They hold for
+/// these bytes at this place, under the `Inputs` that they were made with, but for the names of the Entities, which this
+/// step does not read.
+pub struct Ahead {
+    place: inputs::Place,
+    body: Vec<u8>,
+    source_hash: String,
+    reading: Option<parse::Reading>,
+    rows: Vec<rows::Row>,
+}
+
+impl Ahead {
+    pub fn make(
+        path: &str,
+        place: &inputs::Place,
+        body: &[u8],
+        inputs: &inputs::Inputs,
+        tokens: &mut tokens::Tokenizer,
+    ) -> Derived<Ahead> {
+        let source = Source::read(path, place, body, 0, inputs)?;
+        let rows = Derivation::new(&source, inputs)?.own(tokens)?;
+        let Source { source_hash, reading, .. } = source;
+        Ok(Ahead { place: place.clone(), body: body.to_vec(), source_hash, reading, rows })
+    }
+
+    pub fn holds(&self, place: &inputs::Place, body: &[u8]) -> bool {
+        self.place == *place && self.body == body
+    }
+
+    /// Read the pages that the page's links name, for a catalogue that takes over what this one has read.
+    pub fn read_linked(&self, path: &str, inputs: &inputs::Inputs, catalogue: &land::Catalogue) -> Derived<()> {
+        let Some(reading) = &self.reading else { return Ok(()) };
+        graph::rows(&page::Page::new(path, &self.place, reading, inputs)?, catalogue).map(drop)
+    }
+
+    /// The page and its own rows, as they are for a file of the time `mtime_ns`, which no other cell comes from.
+    pub fn at<'a>(self, path: &'a str, place: &'a inputs::Place, mtime_ns: i64) -> (Source<'a>, Vec<rows::Row>) {
+        let Ahead { source_hash, reading, mut rows, .. } = self;
+        let cells = rows.iter_mut().filter(|row| row.table == "pages").flat_map(|row| &mut row.cells);
+        for (_, cell) in cells.filter(|(name, _)| *name == "mtime_ns") {
+            *cell = mtime_ns.into();
+        }
+        (Source { path, place, mtime_ns, source_hash, reading }, rows)
+    }
+}
+
 /// Stage two: a page's rows, in the steps in which Python writes them. A later step of one page may read what an earlier
 /// step of every other page left in the store.
 pub struct Derivation<'a> {
diff --git a/native/read-engine/src/engine.rs b/native/read-engine/src/engine.rs
index e4c6952c594a3da797c28a6714d181ec56dde183..0ff70aaf88e7ec720005c77cf7682d1da027d028 100644
--- a/native/read-engine/src/engine.rs
+++ b/native/read-engine/src/engine.rs
@@ -21,7 +21,7 @@ use crate::recall;
 use crate::records;
 use crate::resident::Resident;
 use crate::review::approvals;
-use crate::save::{Saves, CONFIRM, MAY_WRITE};
+use crate::save::{Saves, CONFIRM, MAY_WRITE, PLACES};
 use crate::search;
 use crate::store::{Store, Window};
 
@@ -113,7 +113,7 @@ impl Engine {
                 let _ = line.send(&json_bytes(&self.refuse(id, Reason::HandshakeRequired)));
                 return;
             }
-            if op == ask::ANSWER || op == CONFIRM || op == MAY_WRITE {
+            if op == ask::ANSWER || [CONFIRM, MAY_WRITE, PLACES].contains(&op.as_str()) {
                 // It came after its question's time. The request or the save has had its reply.
                 continue;
             }
diff --git a/native/read-engine/src/note/mod.rs b/native/read-engine/src/note/mod.rs
index 90d118f9c2228b6ce0c373222cf78945f56a2abb..684d652ac0d15207c7b1de992fce892faa01af65 100644
--- a/native/read-engine/src/note/mod.rs
+++ b/native/read-engine/src/note/mod.rs
@@ -127,7 +127,8 @@ impl Vault {
         rules.routing.words.unicode = Some(inputs.versions.unicode);
         request.agrees(rules.is_sound, "the vault's vocabularies have errors, or kinds, labels or traits of their own")?;
         request.agrees(!rules.has_contracts, "the vault has contracts of its own")?;
-        request.agrees(rules.routing.fits(store)?, "the store's collections are not the ones of the state")?;
+        let fits = rules.is_routing_off || rules.routing.fits(store)?;
+        request.agrees(fits, "the store's collections are not the ones of the state")?;
         require(stored(store, &rules.manifest)?.is_some(), VaultLayout)?;
         Ok(Vault { inputs: Arc::new(inputs), rules })
     }
diff --git a/native/read-engine/src/note/routing.rs b/native/read-engine/src/note/routing.rs
index fd81bbfa38d876f1b5062251c47434905e067c06..3fd9b03b7ff716f06a98851d8e3f3e5e3c4c3843 100644
--- a/native/read-engine/src/note/routing.rs
+++ b/native/read-engine/src/note/routing.rs
@@ -36,8 +36,6 @@ const MAX_ROW_TAGS: usize = 256;
 /// What the collections declare, and how a page is compared with it. Python states all of it.
 #[derive(Deserialize)]
 pub struct Routing {
-    /// Whether the owner has turned off what this comparison finds.
-    is_quiet: bool,
     pub words: Words,
     /// Types that say where a page stands and not what it is about.
     layers: BTreeSet<String>,
@@ -69,8 +67,33 @@ struct Target {
     fields: BTreeMap<String, Counted>,
     /// The title and the reference of the page that says how to write such a row.
     method: Option<(String, String)>,
-    /// The pages that a row cites already, with their references.
-    filed: BTreeMap<String, String>,
+}
+
+/// The pages that rows link, by the collection's path and the page's: under which reference, and where the rows of one
+/// finding stand. Python names no row where one stands in a file, which it has looked at.
+#[derive(Deserialize)]
+pub struct Filed(BTreeMap<String, BTreeMap<String, Vec<(String, Vec<String>)>>>);
+
+impl Filed {
+    /// Whether a row that still stands (`due_state._page_exists`) links the page under this reference. Python keeps
+    /// such a row over the next save of the page.
+    fn holds(&self, store: &Connection, collection: &str, page: &str, reference: &str) -> Result<bool, Refusal> {
+        let Some(findings) = self.0.get(collection).and_then(|pages| pages.get(page)) else { return Ok(false) };
+        let mut stands = store.prepare(
+            "SELECT EXISTS (SELECT 1 FROM collections WHERE manifest_path = ?1 OR source_path = ?1) \
+             OR EXISTS (SELECT 1 FROM items WHERE view_path = ?1)",
+        )?;
+        for (cited, rows) in findings.iter().rev() {
+            let mut is_filed = rows.is_empty();
+            for row in rows {
+                is_filed = is_filed || stands.query_row([row], |found| found.get(0))?;
+            }
+            if is_filed {
+                return Ok(cited == reference);
+            }
+        }
+        Ok(false)
+    }
 }
 
 #[derive(Deserialize)]
@@ -117,14 +140,14 @@ type Facets = BTreeMap<String, BTreeSet<String>>;
 impl Routing {
     /// Whether the store has the collections that Python read this from, if the answer names one at all.
     pub fn fits(&self, store: &Connection) -> Result<bool, Refusal> {
-        Ok(self.is_quiet || manifests(store)? == self.manifests)
+        Ok(manifests(store)? == self.manifests)
     }
 
     /// What the answer says of the page's collection, if anything, and which rows that rests on.
     pub fn advice(
         &self, store: &Connection, page: &Page, note: &Side, units: &[&Unit], inputs: &Inputs, rules: &Rules,
     ) -> Result<(Option<J>, Basis), Refusal> {
-        if self.is_quiet {
+        if rules.is_routing_off {
             return Ok((None, Basis::default()));
         }
         let tags = strings(page.field("tags"))?;
@@ -145,8 +168,8 @@ impl Routing {
         let Some(found) = found else { return Ok((None, basis)) };
         // For a page of the collection that no row cites, Python goes on to ask for the row or to propose it, in the
         // words of the caller's surface.
-        let is_filed = found.target.filed.get(page.path) == Some(&note.stored_ref());
-        require(!found.is_whole || is_filed, Surface)?;
+        let is_filed = || rules.filed.holds(store, &found.target.path, page.path, &note.stored_ref());
+        require(!found.is_whole || is_filed()?, Surface)?;
         Ok((Some(self.answer(&found)), basis))
     }
 
@@ -402,3 +425,39 @@ impl Counted {
         }
     }
 }
+
+#[cfg(test)]
+mod tests {
+    use super::*;
+
+    /// A row that a later commit took away would let the engine answer where Python asks the caller for the row.
+    #[test]
+    fn a_page_is_filed_while_a_row_under_its_reference_stands() {
+        let store = Connection::open_in_memory().unwrap();
+        store
+            .execute_batch(
+                "CREATE TABLE collections(manifest_path, source_path); CREATE TABLE items(view_path);
+                 INSERT INTO collections VALUES ('Boats/_collection.md', 'Boats/Log.md');
+                 INSERT INTO items VALUES ('Boats/Items/eider.md'), ('Boats/Items/heron.md');",
+            )
+            .unwrap();
+        let filed: Filed = serde_json::from_value(serde_json::json!({"Boats/_collection.md": {
+            "in_an_item.md": [["ref-1", ["Boats/Items/eider.md"]]],
+            "in_a_log.md": [["ref-1", ["Boats/Log.md"]]],
+            "in_a_file.md": [["ref-1", []]],
+            "twice.md": [["ref-0", ["Boats/Items/heron.md"]], ["ref-1", ["Boats/Items/eider.md"]]],
+        }}))
+        .unwrap();
+        let holds = |page: &str, reference: &str| filed.holds(&store, "Boats/_collection.md", page, reference).unwrap();
+        for page in ["in_an_item.md", "in_a_log.md", "in_a_file.md", "twice.md"] {
+            assert!(holds(page, "ref-1"), "{page}");
+            assert!(!holds(page, "ref-0"), "{page} under an older reference");
+        }
+        assert!(!holds("unknown.md", "ref-1"));
+        assert!(!filed.holds(&store, "Quays/_collection.md", "in_an_item.md", "ref-1").unwrap());
+
+        store.execute("DELETE FROM items WHERE view_path = 'Boats/Items/eider.md'", []).unwrap();
+        assert!(!holds("in_an_item.md", "ref-1"), "its row is gone");
+        assert!(holds("twice.md", "ref-0") && !holds("twice.md", "ref-1"), "the row under the older reference stands");
+    }
+}
diff --git a/native/read-engine/src/note/rules.rs b/native/read-engine/src/note/rules.rs
index 51fc8c7d985525fa06eaa0bd39a8a40bd32462e1..046c7cdc2447848b4c6ae601b36596e47b88a48b 100644
--- a/native/read-engine/src/note/rules.rs
+++ b/native/read-engine/src/note/rules.rs
@@ -9,7 +9,7 @@ use serde::Deserialize;
 use super::entity::Ends;
 use super::naming::Naming;
 use super::page::stored;
-use super::routing::Routing;
+use super::routing::{Filed, Routing};
 use super::require;
 use crate::derive::inputs::Meaning;
 use crate::derive::unicode::{casefold, strip};
@@ -59,6 +59,9 @@ pub struct Rules {
     /// Whether the file of a row that Records refused has a header for which Python saves no note at all.
     pub has_torn_file: bool,
     pub routing: Routing,
+    pub filed: Filed,
+    /// Whether the owner has turned off what the comparison with the collections finds.
+    pub is_routing_off: bool,
     /// What an answer says of a note that no typed relation connects, and of one that states only relations which say
     /// no more than that two pages are related.
     pub untyped: Finding,
diff --git a/native/read-engine/src/save/canonical.rs b/native/read-engine/src/save/canonical.rs
index 39b191fed25ec07db6c06868cbeeb9d194b151ed..fc45a85436761966fb581b37034c12d1af898357 100644
--- a/native/read-engine/src/save/canonical.rs
+++ b/native/read-engine/src/save/canonical.rs
@@ -56,6 +56,12 @@ pub struct Image {
     body: Body,
 }
 
+impl Image {
+    pub fn bytes(&self) -> &[u8] {
+        self.body.bytes()
+    }
+}
+
 /// Every page of the plan as the turn finds it and leaves it. A file that is no page has no image. Refuses a page that is not what the command read, and
 /// one whose old text the same plan does not keep.
 pub fn images(tx: &Connection, plan: &Plan) -> Result<Vec<Image>, Refusal> {
diff --git a/native/read-engine/src/save/derived.rs b/native/read-engine/src/save/derived.rs
index 13f6fd5e3798c7c4f051cd00503f11eb787b6d93..7bb787e7072a3691968e51ee53d9aa8023e4d7c8 100644
--- a/native/read-engine/src/save/derived.rs
+++ b/native/read-engine/src/save/derived.rs
@@ -4,23 +4,26 @@
 //! A step of one page may read what the step before it left of every other page of the save, so each step goes over all
 //! pages before the next one begins.
 
-use std::collections::BTreeSet;
+use std::collections::{BTreeMap, BTreeSet, HashMap};
 use std::sync::Arc;
+use std::time::Instant;
 
 use rusqlite::types::ValueRef;
 use rusqlite::{params_from_iter, Connection, OptionalExtension, ToSql};
+use serde::Serialize;
 
-use super::canonical::exists;
+use super::canonical::{self, exists};
+use super::plan::Plan;
 use super::{lineage, names, Refusal};
 use crate::derive::graph::path_keys;
 use crate::derive::inputs::Inputs;
-use crate::derive::land::Catalogue;
+use crate::derive::land::{Catalogue, Read};
 use crate::derive::mentions::Index;
 use crate::derive::resolve::title_key;
 use crate::derive::rows::{Cell, Row};
 use crate::derive::tokens::Tokenizer;
 use crate::derive::unicode::{casefold, Version};
-use crate::derive::{standing, Derivation, Source};
+use crate::derive::{standing, Ahead, Derivation, Source};
 use crate::protocol::Reason;
 
 /// The catalogue whose rows this engine writes, `lexstore.SCHEMA_VERSION` as a text. A test compares the two.
@@ -53,9 +56,68 @@ impl Known {
     }
 }
 
+/// What is made of a plan's pages before the turn: what each gives by itself, by path, and the other pages that their
+/// links name. The turn takes a page only if the store then holds the very bytes that it was made of.
+#[derive(Default)]
+pub struct Ready {
+    pages: BTreeMap<String, Ahead>,
+    linked: HashMap<String, Read>,
+}
+
+impl Ready {
+    /// A page that cannot be read or made here is left out: the turn finds out why, and refuses the save for it.
+    pub fn of(store: &Connection, plan: &Plan, known: &Known) -> Ready {
+        let mut tokens = Tokenizer::default();
+        let images = canonical::images(store, plan).unwrap_or_default();
+        let made = images.iter().filter_map(|image| {
+            let path = image.page.as_str();
+            let place = known.inputs.place(store, path).ok()?;
+            let made = Ahead::make(path, place, image.bytes(), &known.inputs, &mut tokens).ok()?;
+            Some((path.to_owned(), made))
+        });
+        let pages = made.collect::<BTreeMap<_, _>>();
+        // The turn makes the graph rows again, because they need the store as it is then. These only read the pages that
+        // links name, and so bring the question for the places of those pages before the turn.
+        let catalogue = Catalogue::over(store, &known.inputs, Index::new(&BTreeMap::new())).ok();
+        let linked = catalogue.map(|catalogue| {
+            for (path, made) in &pages {
+                // What this finds wrong with a page, the turn finds again and refuses.
+                let _ = made.read_linked(path, &known.inputs, &catalogue);
+            }
+            catalogue.into_read()
+        });
+        Ready { pages, linked: linked.unwrap_or_default() }
+    }
+}
+
+/// The parts of a derivation, each with its milliseconds, and the page of the save that took the longest: its own
+/// milliseconds, bytes and rows. The reply names them so, and says nothing else of a page.
+#[derive(Debug, Default, Serialize)]
+#[serde(transparent)]
+pub struct Parts(BTreeMap<&'static str, f64>);
+
+impl Parts {
+    /// The part `name` ended, and the next one begins.
+    fn add(&mut self, name: &'static str, began: &mut Instant) -> f64 {
+        let ended = Instant::now();
+        let ms = (ended - std::mem::replace(began, ended)).as_secs_f64() * 1000.0;
+        *self.0.entry(name).or_default() += ms;
+        ms
+    }
+
+    fn page(&mut self, ms: f64, bytes: usize, rows: usize) {
+        if self.0.get("derive_page_ms").is_none_or(|longest| *longest < ms) {
+            self.0.extend([("derive_page_ms", ms), ("derive_page_bytes", bytes as f64), ("derive_page_rows", rows as f64)]);
+        }
+    }
+}
+
 /// Derive every page that the commit at `revision` queued, and the pages whose links the save moves. The queue then
-/// holds nothing of this save.
-pub fn write(tx: &Connection, known: Known, revision: i64) -> Result<(), Refusal> {
+/// holds nothing of this save. The rows stand only if the places that `Inputs::unplaced` lacks are the presumed ones.
+pub fn write(
+    tx: &Connection, known: Known, mut ready: Ready, revision: i64, parts: &mut Parts,
+) -> Result<(), Refusal> {
+    let mut at = Instant::now();
     let Known { mut inputs, mut entities } = known;
     settled(tx, &inputs)?;
     if names::settle(tx, &mut inputs)? {
@@ -63,6 +125,7 @@ pub fn write(tx: &Connection, known: Known, revision: i64) -> Result<(), Refusal
     }
     let inputs = &*inputs;
     let written = queued(tx, revision)?;
+    parts.add("derive_begin_ms", &mut at);
     // Python tells the owner which folder is protected. It decides there for every kind of page that a save makes.
     for path in &written {
         if inputs.place(tx, path)?.tier == READONLY {
@@ -71,28 +134,47 @@ pub fn write(tx: &Connection, known: Known, revision: i64) -> Result<(), Refusal
     }
     let texts = written.iter().map(|path| text(tx, path)?.ok_or(Reason::StoreError.into()));
     let texts = texts.collect::<Result<Vec<_>, Refusal>>()?;
-    let sources = written.iter().zip(&texts).map(|(path, text)| source(tx, path, text, inputs));
-    let sources = sources.collect::<Result<Vec<_>, Refusal>>()?;
+    let (mut sources, mut made) = (Vec::with_capacity(written.len()), Vec::with_capacity(written.len()));
+    for (path, text) in written.iter().zip(&texts) {
+        let (place, (body, mtime_ns)) = (inputs.place(tx, path)?, text);
+        let (source, rows) = match ready.pages.remove(path).filter(|ahead| ahead.holds(place, body)) {
+            Some(ahead) => ahead.at(path, place, *mtime_ns),
+            None => (source(tx, path, text, inputs)?, Vec::new()),
+        };
+        sources.push(source);
+        made.push(rows);
+    }
     let pages = sources.iter().map(|source| Derivation::new(source, inputs)).collect::<Result<Vec<_>, _>>()?;
     let follows = "SELECT 1 FROM graph_meta links LEFT JOIN graph_meta graph ON graph.key = 'generation' \
                    WHERE links.key = 'unit_links_generation' AND links.value = COALESCE(graph.value, '0')";
     let is_current = exists(tx, follows, [])?;
+    parts.add("derive_read_ms", &mut at);
 
     let mut tokens = Tokenizer::default();
     let mut moves = Vec::with_capacity(pages.len());
     let mut derived = Vec::with_capacity(pages.len());
-    for page in &pages {
+    let mut own_ms = Vec::with_capacity(pages.len());
+    for (page, made) in pages.iter().zip(made) {
         let path = page.path();
         let before = Named::of(tx, path)?;
         remove(tx, path)?;
-        let rows = page.own(&mut tokens)?;
+        let mut spent = parts.add("derive_remove_ms", &mut at);
+        let rows = if made.is_empty() { page.own(&mut tokens)? } else { made };
+        #[cfg(debug_assertions)]
+        assert_eq!(rows, page.own(&mut Tokenizer::default())?, "the rows of {path} that were made before the turn");
+        spent += parts.add("derive_rows_ms", &mut at);
         own(tx, &rows)?;
         moves.push(Move { path, before, after: Named::of(tx, path)? });
+        spent += parts.add("derive_insert_ms", &mut at);
+        own_ms.push(spent);
         derived.push(rows);
     }
-    let catalogue = Catalogue::over(tx, inputs, entities)?;
-    for (page, derived) in pages.iter().zip(&mut derived) {
+    let catalogue = Catalogue::over(tx, inputs, entities)?.with_read(ready.linked);
+    parts.add("derive_catalogue_ms", &mut at);
+    for (((page, derived), (body, _)), own_ms) in pages.iter().zip(&mut derived).zip(&texts).zip(own_ms) {
         derived.extend(graph(tx, page, &catalogue)?);
+        let spent = own_ms + parts.add("derive_graph_ms", &mut at);
+        parts.page(spent, body.len(), derived.len());
     }
     let mut others = dependents(tx, &moves, inputs)?;
     let covered = written.iter().chain(&others).cloned();
@@ -102,6 +184,7 @@ pub fn write(tx: &Connection, known: Known, revision: i64) -> Result<(), Refusal
         let source = source(tx, &path, &text, inputs)?;
         graph(tx, &Derivation::new(&source, inputs)?, &catalogue)?;
     }
+    parts.add("derive_others_ms", &mut at);
     if is_current {
         tx.execute(
             "INSERT OR REPLACE INTO graph_meta(key, value) \
@@ -114,6 +197,7 @@ pub fn write(tx: &Connection, known: Known, revision: i64) -> Result<(), Refusal
         lineage::write(tx, page.path(), &page.lineage(derived, &catalogue)?)?;
     }
     lineage::keep_naming(tx, &naming)?;
+    parts.add("derive_lineage_ms", &mut at);
     for page in &pages {
         tx.execute("DELETE FROM sensitivity_owed WHERE key = ?1", [page.path()])?;
     }
@@ -121,8 +205,8 @@ pub fn write(tx: &Connection, known: Known, revision: i64) -> Result<(), Refusal
         scopes(tx, page, &catalogue, inputs)?;
         tx.execute("DELETE FROM store_derivation_queue WHERE path = ?1", [page.path()])?;
     }
-    // Whatever presumed a place, in the plan or here, holds this commit back.
-    if inputs.unplaced.is_empty() { Ok(()) } else { Err(Refusal::Unplaced) }
+    parts.add("derive_scopes_ms", &mut at);
+    Ok(())
 }
 
 /// Refuse a store whose derived rows have another form than this engine's, or that Python still brings to its own.
diff --git a/native/read-engine/src/save/mod.rs b/native/read-engine/src/save/mod.rs
index 3f78fbf4cd9589429624d0e362ebe91e6b57401c..1750fb8df3e7ab2a563578c6b5878bf69ed1c6f2 100644
--- a/native/read-engine/src/save/mod.rs
+++ b/native/read-engine/src/save/mod.rs
@@ -48,6 +48,11 @@ use txn::Ask;
 pub use permission::MAY_WRITE;
 pub use txn::CONFIRM;
 
+/// The question which place each of some pages has (`derive::inputs::Place`).
+pub const PLACES: &str = "places";
+/// How many plans of one save are made again for a place, `save_route._ASKS_AGAIN`. Each can lead to other pages.
+const ASKS_AGAIN: usize = 4;
+
 /// The `store_meta` rows of each core commit, written in the save's own transaction. Python reads them in
 /// `save_settle` and `core_witness`, and writes only an outcome.
 pub mod rows {
@@ -383,17 +388,31 @@ impl Request {
         Refusal::Engine(Reason::RegistrySkew)
     }
 
-    /// What the pages' rows take from outside the pages. The reply names each path that this lacks the place of. The
+    /// What the pages' rows take from outside the pages. `settle` asks for each path that this lacks the place of. The
     /// worker's tables must be this engine's, and they must know every character of the call: titles, keys, names and
     /// hashes are made from it.
     pub fn inputs(&self) -> Result<Inputs, Refusal> {
-        let mut inputs: Inputs = self.stated("inputs")?;
-        inputs.unplaced = self.unplaced.clone();
+        let inputs = self.stated::<Inputs>("inputs")?.with_given(&self.unplaced);
         let inputs = inputs.checked().map_err(|what| self.skewed(what))?;
         require_assigned(inputs.versions.unicode, &self.args.to_string()).map_err(|_| Reason::ArgsUnported)?;
         Ok(inputs)
     }
 
+    /// Ask the worker for the places that the save went on without. What it made until now stands if each is the presumed
+    /// one. If not, it is `Unplaced`, and a new plan has the places that the worker gave.
+    fn settle(&self, ask: &Ask, until: Instant) -> Result<(), Refusal> {
+        let paths = self.unplaced.list();
+        if paths.is_empty() {
+            return Ok(());
+        }
+        let question = json!({"op": PLACES, "id": self.id, "token": self.token.as_str(), "paths": paths});
+        let mut answer = ask(&question, until).ok_or(Refusal::Unplaced)?;
+        let is_same = ["op", "id", "token"].iter().all(|field| answer.get(*field) == question.get(*field));
+        let places = answer.remove("places").filter(|_| is_same).ok_or(Refusal::Unplaced)?;
+        let places = serde_json::from_value(places).map_err(|_| self.skewed("the places of an answer".to_owned()))?;
+        if self.unplaced.give(places) { Ok(()) } else { Err(Refusal::Unplaced) }
+    }
+
     /// The answer to a save that was not made. Without a place that it lacked, any other reason to refuse it may be wrong.
     fn refused(&self, refusal: Refusal) -> Reply {
         let unplaced = if refusal.status() == Status::Refused { self.unplaced.list() } else { Vec::new() };
@@ -411,8 +430,33 @@ pub struct Timings {
     pub wait_ms: f64,
     pub turn_ms: f64,
     pub turn_cpu_ms: f64,
-    /// Deriving the pages' rows, inside the turn.
+    /// Reading the request and making the plan, before the turn. An answer that saves nothing spends all of its time so.
+    pub plan_ms: f64,
+    /// Reading the plan's pages and making the rows that their bytes give by themselves, before the turn.
+    pub ready_ms: f64,
+    /// The turn's own parts: the plan made again where the store has moved, the pages' bytes, their derived rows, and the
+    /// COMMIT with its sync.
+    pub again_ms: f64,
+    pub write_ms: f64,
     pub derive_ms: f64,
+    pub commit_ms: f64,
+    /// How often the save was planned from the start: once more for each round of places that were not the presumed ones.
+    pub attempts: usize,
+    #[serde(flatten)]
+    pub derived: derived::Parts,
+    /// When the turn began, and the processor time of its thread then. None before it.
+    #[serde(skip)]
+    began: Option<(Instant, f64)>,
+}
+
+impl Timings {
+    /// The turn has ended, with a commit or without one.
+    fn ended(&mut self) {
+        if let Some((began, spent)) = self.began.take() {
+            self.turn_ms = began.elapsed().as_secs_f64() * 1000.0;
+            self.turn_cpu_ms = thread_cpu_ms() - spent;
+        }
+    }
 }
 
 /// The answer to a `save` frame.
@@ -516,7 +560,9 @@ impl Saves {
         }
     }
 
-    fn serve(&self, request: &Request, store: &Arc<Store>, received: Instant, ask: &Ask) -> Result<Reply, Refusal> {
+    fn serve(
+        &self, request: &Request, store: &Arc<Store>, received: Instant, ask: &Ask, timings: &mut Timings,
+    ) -> Result<Reply, Refusal> {
         let decide = decider(request.command).ok_or(Refusal::Engine(Reason::NotPorted))?;
         if !request.principal.is_owner {
             return Err(Reason::NotOwner.into());
@@ -527,22 +573,35 @@ impl Saves {
         if !request.token.fresh(now_ms()) {
             return Err(Refusal::TokenOld);
         }
+        for attempts in 1.. {
+            *timings = Timings { attempts, ..Timings::default() };
+            match self.attempt(request, decide, store, received, ask, timings) {
+                // The worker has given another place than the save went on with.
+                Err(Refusal::Unplaced) if request.unplaced.is_empty() && attempts <= ASKS_AGAIN => {}
+                ended => return ended,
+            }
+        }
+        Err(Refusal::Unplaced)
+    }
+
+    fn attempt(
+        &self, request: &Request, decide: Decide, store: &Arc<Store>, received: Instant, ask: &Ask, timings: &mut Timings,
+    ) -> Result<Reply, Refusal> {
         self.leases.covering(&request.store)?;
         let deadline = received + Duration::from_millis(request.budget_ms);
         let (planned_at, decision) = {
             let mut window = store.begin_save(&request.store, deadline)?;
             let store = window.read(Path::new(STORE_FILE))?;
-            (txn::Point::of(store)?, decide(request, store)?)
+            (txn::Point::of(store)?, decide(request, store))
         };
-        if !request.unplaced.is_empty() {
-            return Err(Refusal::Unplaced);
-        }
+        request.settle(ask, deadline)?;
+        let decision = decision?;
+        timings.plan_ms = received.elapsed().as_secs_f64() * 1000.0;
         let mut reply = Reply::empty(Some(request.id.clone()), Some(request.token.as_str().to_owned()), Status::Answered);
         match decision {
             Decision::Answer(answer) => reply.reply = answer,
             Decision::Commit(plan) => {
                 let again = |store: &Connection| match decide(request, store)? {
-                    Decision::Commit(_) if !request.unplaced.is_empty() => Err(Refusal::Unplaced),
                     Decision::Commit(plan) => Ok(*plan),
                     Decision::Answer(_) => Err(Refusal::Conflict), // Python gives the answer
                 };
@@ -556,12 +615,13 @@ impl Saves {
                     turn_ns: request.given.turn_ns,
                     planned_at,
                     again: &again,
+                    settled: &|until| request.settle(ask, until),
                     governance: request.digests.governance.as_deref(),
                     ask,
                 };
                 let admitted = permission::Admitted::ask(&order, *plan, deadline)?;
                 let _turn = self.turn();
-                let saved = txn::commit(&order, admitted, &mut reply.timings)?;
+                let saved = txn::commit(&order, admitted, timings)?;
                 reply.status = Status::Saved;
                 (reply.terminal, reply.intents, reply.revision) = (saved.terminal, saved.intents, Some(saved.revision));
             }
@@ -607,13 +667,15 @@ impl Session<'_> {
     ) -> Reply {
         let token = frame.get("token").and_then(Value::as_str).map(str::to_owned);
         let spent = thread_cpu_ms();
+        let mut timings = Timings::default();
         let served = Request::parse(frame).and_then(|request| {
-            let served = self.saves.serve(&request, store, received, ask);
+            let served = self.saves.serve(&request, store, received, ask, &mut timings);
             Ok(served.unwrap_or_else(|refusal| request.refused(refusal)))
         });
         let mut reply = served.unwrap_or_else(|refusal| Reply::refused(id, token, refusal));
-        reply.timings.wall_ms = received.elapsed().as_secs_f64() * 1000.0;
-        reply.timings.cpu_ms = thread_cpu_ms() - spent;
+        timings.wall_ms = received.elapsed().as_secs_f64() * 1000.0;
+        timings.cpu_ms = thread_cpu_ms() - spent;
+        reply.timings = timings;
         self.saves.count(&reply);
         reply
     }
diff --git a/native/read-engine/src/save/proof.rs b/native/read-engine/src/save/proof.rs
index c5a6c0069d0e49a47ba113338a3dc32cd3002473..232bb1ecf67bcd9eeb9636e93390cb4985f26fec 100644
--- a/native/read-engine/src/save/proof.rs
+++ b/native/read-engine/src/save/proof.rs
@@ -298,6 +298,7 @@ fn commit_a_plan() {
     let leases = Leases::default();
     leases.take(0, grant).expect("the stand-in grant");
 
+    let unplaced = proof.inputs.unplaced.clone();
     let (token, command, args, turn_ns) = (proof.token.clone(), proof.command, proof.args.clone(), proof.turn_ns);
     let (anew, held) = (proof.anew.take(), Connection::open(store.root.join(STORE_FILE)).expect("the store"));
     if anew.is_some() {
@@ -316,9 +317,14 @@ fn commit_a_plan() {
         // The plan is Python's, and it holds as long as no page that it read has changed.
         planned_at: Point::of(&held).expect("its point"),
         again: &|_| match &anew {
-            Some(anew) => Ok(plan(serde_json::from_value(anew.clone()).expect("a plan"))),
+            Some(anew) => {
+                let mut proof: Proof = serde_json::from_value(anew.clone()).expect("a plan");
+                proof.inputs.unplaced = unplaced.clone();
+                Ok(plan(proof))
+            }
             None => Err(Refusal::Conflict),
         },
+        settled: &|_| if unplaced.is_empty() { Ok(()) } else { Err(Refusal::Unplaced) },
         governance: Some("proof"),
         ask: &placed,
     };
diff --git a/native/read-engine/src/save/txn.rs b/native/read-engine/src/save/txn.rs
index c78cb278e1f87b38393a74ed65602f3cfd888eec..ac14d75ebc67a64c56b4e2256928cf0a441fd86c 100644
--- a/native/read-engine/src/save/txn.rs
+++ b/native/read-engine/src/save/txn.rs
@@ -17,7 +17,7 @@ use serde_json::{json, Map, Value};
 
 use super::boundary::{self, Waiting};
 use super::canonical::{self, Stamp};
-use super::derived::{self, Known};
+use super::derived::{self, Known, Ready};
 use super::journal::{self, Journal};
 use super::lease::{Grant, Leases};
 use super::original::Stages;
@@ -60,6 +60,8 @@ pub struct Order<'a> {
     /// The point of the store that the plan was made from, and the way to make it from another one.
     pub planned_at: Point,
     pub again: Again<'a>,
+    /// Settles the places that a plan or its rows presumed. It refuses the commit when one of them is another.
+    pub settled: &'a dyn Fn(Instant) -> Result<(), Refusal>,
     /// `digests.governance` of the frame: the policy that the command decided under, for one that rests on it.
     pub governance: Option<&'a str>,
     pub ask: &'a Ask<'a>,
@@ -102,12 +104,18 @@ pub(super) fn commit(order: &Order, admitted: Admitted, timings: &mut Timings) -
     let _gate = hold_gate_under(order.store, Some(grant.fencing_token))?;
     let mut store = open(order.store)?;
     let known = plan.derived.take().map(Known::of);
+    // What needs no lock is done before the turn, and so is the question for the places of these pages.
+    let makes = Instant::now();
+    let ready = known.as_ref().map(|known| Ready::of(&store, &plan, known)).unwrap_or_default();
+    (order.settled)(Instant::now() + WAIT)?;
+    timings.ready_ms = since(makes);
     let mut journal = Journal::begin(&grant.journal, order.token, order.command, order.args)?;
     let mut stages = Stages::new(order.token);
     let saved = stages.fill(&plan).and_then(|()| keep(&store, &plan, &stages, &mut journal)).and_then(|()| {
         reached("journal");
-        turn(order, &grant, plan, known, &mut store, &mut journal, &mut stages, timings)
+        turn(order, &grant, plan, (known, ready), &mut store, &mut journal, &mut stages, timings)
     });
+    timings.ended();
     // Python needs the lines to take the files back.
     if !matches!(saved, Ok(_) | Err(Refusal::CommitUnknown | Refusal::FilesUnsettled)) {
         journal.discard();
@@ -133,8 +141,8 @@ fn keep(store: &Connection, plan: &Plan, stages: &Stages, journal: &mut Journal)
 
 #[allow(clippy::too_many_arguments)]
 fn turn(
-    order: &Order, grant: &Grant, mut plan: Plan, mut known: Option<Known>, store: &mut Connection, journal: &mut Journal,
-    stages: &mut Stages, timings: &mut Timings,
+    order: &Order, grant: &Grant, mut plan: Plan, (mut known, ready): (Option<Known>, Ready), store: &mut Connection,
+    journal: &mut Journal, stages: &mut Stages, timings: &mut Timings,
 ) -> Result<Saved, Refusal> {
     let asked = Instant::now();
     let until = asked + WAIT;
@@ -150,7 +158,8 @@ fn turn(
         }
     })?;
     drop(waiting);
-    let (began, spent) = (Instant::now(), thread_cpu_ms());
+    let began = Instant::now();
+    timings.began = Some((began, thread_cpu_ms()));
     timings.wait_ms = (began - asked).as_secs_f64() * 1000.0;
 
     reached("before");
@@ -160,13 +169,17 @@ fn turn(
     // The journal is behind when the plan is another one, or when a page that every save shares has moved.
     let mut moved = Point::of(&tx)? != order.planned_at;
     if moved {
-        let next = anew(order.again, &tx, &stop, began + HOLD)?;
-        plan = Admitted::ask(order, next, began + HOLD)?.take();
+        let plans = Instant::now();
+        let next = anew(order.again, &tx, &stop, began + HOLD);
+        (order.settled)(began + HOLD)?;
+        plan = Admitted::ask(order, next?, began + HOLD)?.take();
         known = plan.derived.take().map(Known::of);
         journal.anew()?;
         stages.fill(&plan)?;
         stages.note(&plan.writes, journal)?;
+        timings.again_ms = since(plans);
     }
+    let writes = Instant::now();
     let images = canonical::images(&tx, &plan)?;
     for image in &images {
         if let Some(before) = &image.before {
@@ -184,11 +197,14 @@ fn turn(
     if moves {
         canonical::write(&tx, &plan, &images, &stamp(&tx, &turn)?, known.as_ref().map(Known::unicode))?;
         reached("pages");
+        timings.write_ms = since(writes);
         tx.execute("UPDATE store_mode SET revision = ?1 WHERE id = 1", [turn.revision])?;
         if let Some(known) = known {
             let derives = Instant::now();
-            derived::write(&tx, known, turn.revision)?;
+            let derived = derived::write(&tx, known, ready, turn.revision, &mut timings.derived);
             timings.derive_ms = since(derives);
+            (order.settled)(began + HOLD)?;
+            derived?;
         }
     }
     for (key, value) in &plan.meta {
@@ -233,13 +249,13 @@ fn turn(
     let _still_open = still().map_err(|refusal| if files.is_empty() { refusal } else { Refusal::FilesUnsettled })?;
     reached("whole");
     // A failed COMMIT may stand, and then its files are the save's.
+    let commits = Instant::now();
     tx.commit().map_err(|_| Refusal::CommitUnknown)?;
+    timings.commit_ms = since(commits);
     reached("committed");
     boundary.advance(&grant.boundary.generation);
     reached("advanced");
     drop(boundary);
-    timings.turn_ms = since(began);
-    timings.turn_cpu_ms = thread_cpu_ms() - spent;
     Ok(Saved { revision: turn.revision, terminal, intents: plan.intents })
 }
 
@@ -446,7 +462,7 @@ mod tests {
             let order = Order {
                 id: "s1", token: &token, command: Command::AddObservation, args: &Value::Null, store: &store, leases: &leases,
                 turn_ns: None, planned_at: Point { pages: 1, collections: None }, again: &|_| Err(Refusal::Conflict),
-                governance: Some("p"), ask: &ask,
+                settled: &|_| Ok(()), governance: Some("p"), ask: &ask,
             };
             Admitted::ask(&order, canonical::tests::plan(writes), Instant::now() + HOLD).map(|_| ())
         };
@@ -519,7 +535,7 @@ mod tests {
             let order = Order {
                 id: "s1", token: &token, command: Command::SaveEvidence, args: &Value::Null, store: &store, leases: &leases,
                 turn_ns: None, planned_at: Point { pages: 1, collections: None }, again: &|_| Err(Refusal::Conflict),
-                governance: Some("p"), ask: &ask,
+                settled: &|_| Ok(()), governance: Some("p"), ask: &ask,
             };
             let unsigned = Order { governance: None, ..order };
             assert_eq!(confirmed(&unsigned, &grant, &[], Instant::now() + HOLD), Err(Reason::Governance.into()));
diff --git a/native/read-engine/src/source/evidence.rs b/native/read-engine/src/source/evidence.rs
index 3ccbfbe8db996562e6fff8d58e3830ae969adeb9..5cc198140c41ae8e9ce50fdd1770e8310a801468 100644
--- a/native/read-engine/src/source/evidence.rs
+++ b/native/read-engine/src/source/evidence.rs
@@ -99,6 +99,7 @@ pub(super) struct Tree {
 #[derive(Deserialize)]
 struct Routed {
     routing: Routing,
+    is_routing_off: bool,
 }
 
 /// What a save of an original is planned from, once the store is the one that it was read from.
@@ -501,9 +502,10 @@ fn routed(
     tags: &[String],
     description: Option<&str>,
 ) -> Result<Option<J>, Refusal> {
-    let mut routing = request.stated::<Routed>("note")?.routing;
+    let Routed { mut routing, is_routing_off } = request.stated("note")?;
     routing.words.unicode = Some(inputs.versions.unicode);
-    request.agrees(routing.fits(store)?, "the store's collections are not the ones of the state")?;
+    let fits = is_routing_off || routing.fits(store)?;
+    request.agrees(fits, "the store's collections are not the ones of the state")?;
     let title = format!("{}: {name}", tree.label);
     let written = [title.as_str()].into_iter().chain(tags.iter().map(String::as_str)).chain(description);
     let (found, basis) =
diff --git a/src/evermatter/due_state.py b/src/evermatter/due_state.py
index 6b982402e277881cc830df344db4243002c32740..99befde30b35ae5160ebd5cd734313d78bc3fef5 100644
--- a/src/evermatter/due_state.py
+++ b/src/evermatter/due_state.py
@@ -1722,6 +1722,7 @@ def routing_targets(
     require_visible_claims: bool = False,
     manifests: Mapping[str, Any] | None = None,
     page_facets: Mapping[str, Iterable[object]] | None = None,
+    counted: bool = True,
 ) -> list[Any]:
     """Recompose routing targets after filtering every supporting item.
 
@@ -1735,6 +1736,8 @@ def routing_targets(
     `manifests` are manifests by path that this caller's read already released; the others load here.
     `page_facets` keeps only the collections that `route_page` can name for a page with these facets.
     Deciding and normalising the items of every other collection made a save's cost grow with the vault.
+    Without `counted`, only the collections that declare their pages are named, and no item is read: each claims
+    the words that its manifest lists, for a caller that counts what the rows repeat itself.
     """
     from . import collection_claims, write_advice
     from . import structured_collections as collections_module
@@ -1781,12 +1784,14 @@ def routing_targets(
             continue
     if observed is not None:
         manifests = {path: manifest for path, manifest in manifests.items() if candidate(manifest)}
+    if not counted:
+        manifests = {path: manifest for path, manifest in manifests.items() if manifest.claim_match}
     # Naming the pages lets the store decide every store-owned one in one request, not one per page.
     # Only a page under a collection placement can be store-owned, and routing each other page costs time.
     named: list[str] = []
     if not ownership.file_only(root):
         for manifest_path, manifest in manifests.items():
-            items = rows[manifest_path].get("items")
+            items = rows[manifest_path].get("items") if counted else None
             item_paths = [
                 item["path"] for item in (items if isinstance(items, list) else ())
                 if isinstance(item, Mapping) and type(item.get("path")) is str
@@ -1796,11 +1801,12 @@ def routing_targets(
                 if ownership.relevant(path)
             )
     with published_admission.deciding(named):
-        return _routing_targets(root, rows, manifests, keep, checkpoint)
+        return _routing_targets(root, rows, manifests, keep, checkpoint, counted=counted)
 
 
 def _routing_targets(
-    root: Path, rows: Mapping[str, Any], manifests: Mapping[str, Any], keep: Any, checkpoint: Callable[[], None]
+    root: Path, rows: Mapping[str, Any], manifests: Mapping[str, Any], keep: Any, checkpoint: Callable[[], None],
+    *, counted: bool,
 ) -> list[Any]:
     from . import collection_claims, record_governance
 
@@ -1820,8 +1826,11 @@ def _routing_targets(
         stored_items = row.get("items")
         if not isinstance(stored_items, list):
             continue
-        items = [item for item in stored_items if isinstance(item, Mapping) and type(item.get("path")) is str]
-        if writer is not None:
+        items = [
+            item for item in (stored_items if counted else ())
+            if isinstance(item, Mapping) and type(item.get("path")) is str
+        ]
+        if writer is not None and counted:
             # Decided once per kind of row: a save routes over every item of every collection, and one
             # decision per item made each save's reply cost grow with the vault's rows.
             allowed = writer.released_item_keys(
@@ -1834,7 +1843,7 @@ def _routing_targets(
         visible = [dict(item) for item in items]
         claims = record_governance.effective_claims(
             manifest,
-            _observed_claim_counts(manifest, visible) if row.get("complete") is True else None,
+            _observed_claim_counts(manifest, visible) if counted and row.get("complete") is True else None,
         )
         if not record_governance.is_routing_target(manifest, claims):
             continue
diff --git a/src/evermatter/indexes.py b/src/evermatter/indexes.py
index ca1c60eb4c8b7a1a2db4ecae27d890e94a52adba..9994acedb24dca2da37e25d5cb68e3c1fee80ba1 100644
--- a/src/evermatter/indexes.py
+++ b/src/evermatter/indexes.py
@@ -1391,6 +1391,7 @@ def compute_subindex_writes(
     include_unchanged: bool = False,
     include_sources_index: bool = True,
     sources_counts: Mapping[str, int] | None = None,
+    stored_folders: Mapping[Path, Mapping[str, int]] | None = None,
 ) -> tuple[list[PlannedWrite], str | None]:
     """Build the planned writes for sub-folder + top-index count refreshes.
 
@@ -1405,7 +1406,8 @@ def compute_subindex_writes(
 
     `sources_counts` is a Sources census the caller already holds for the state
     before `pending_paths`; it replaces the walk, which a caller that commits many
-    batches in a row would otherwise repeat for each.
+    batches in a row would otherwise repeat for each. `stored_folders` is what the
+    caller has just read with `_stored_index_folders` of all three areas.
 
     Set `include_sources_index=False` when another planned write supplies that
     index. The census and guarded read still run; only its rendering is omitted.
@@ -1439,8 +1441,9 @@ def compute_subindex_writes(
     count_dirs: tuple[Path, ...] = (notes_dir, entities_dir)
     if sources_counts is None:
         count_dirs = (sources_dir, *count_dirs)
-    with call_spans.span("indexes.stored_folder_counts"):
-        stored_folders = _stored_index_folders(*count_dirs, vault_root=vault_root, only=areas.only) or {}
+    if stored_folders is None:
+        with call_spans.span("indexes.stored_folder_counts"):
+            stored_folders = _stored_index_folders(*count_dirs, vault_root=vault_root, only=areas.only) or {}
 
     with call_spans.span("indexes.listing_counts"):
         counts = _listing_counts(
diff --git a/src/evermatter/save_protocol.py b/src/evermatter/save_protocol.py
index fa6654443fdfb54ff279b85ea838b91b25b6af60..0f11bf5af56d61df6b1962185da07e9454ead3ca 100644
--- a/src/evermatter/save_protocol.py
+++ b/src/evermatter/save_protocol.py
@@ -170,10 +170,13 @@ class SaveClient(read_engine_client.ReadEngineClient):
         state: dict[str, Any] | None = None,
         confirm: Callable[[int], str | None] | None = None,
         place: Place | None = None,
+        places: Callable[[list[str]], dict[str, Any]] | None = None,
         write_root: Path | None = None,
     ) -> SaveReply:
         """Ask for one save. The caller has written ``token`` into the save's claim before this.
 
+        The core asks ``places`` where it found a page whose place ``state`` does not have (`save_state_rows.places`), and
+        plans once more if the page has another place than the one that it went on with.
         The core asks about the targets under ``write_root`` before it stages anything and again if it replans.
         The core asks ``confirm`` inside its transaction, right before the commit, with the grant's fencing token. It
         returns ``digests.governance`` as it is now, and raises when this process does not hold the lease any more. The
@@ -205,13 +208,15 @@ class SaveClient(read_engine_client.ReadEngineClient):
             self._fail(None, reason)
             return SaveReply(REFUSED, reason)
         try:
-            answer = connection.call(frame, deadline, body=body)
-            admitted = []
-            for _ in range(2):  # the plan and at most one replan
-                if answer.get("op") != "may_write":
+            answer, admitted = connection.call(frame, deadline, body=body), []
+            while True:  # until the deadline: each plan that the core makes can ask both
+                if answer.get("op") == "places":
+                    decision = _placed(places, frame, answer)
+                elif answer.get("op") == "may_write":
+                    decision = _permission(write_root, frame, answer)
+                    admitted = decision["allowed"] if decision["allowed"] == answer.get("targets") else []
+                else:
                     break
-                decision = _permission(write_root, frame, answer)
-                admitted = decision["allowed"] if decision["allowed"] == answer.get("targets") else []
                 answer = connection.call(decision, deadline)
             if answer.get("op") == "confirm":
                 # An older engine can ask to place files without ever asking about its plan.
@@ -282,6 +287,20 @@ class SaveClient(read_engine_client.ReadEngineClient):
             connection.close()
 
 
+def _placed(
+    places: Callable[[list[str]], dict[str, Any]] | None, frame: dict[str, Any], question: dict[str, Any],
+) -> dict[str, Any]:
+    """The places of the pages that the core names, for this call alone. Without them the core gives the save back."""
+    answer = {"op": "places", "id": frame["id"], "token": frame["token"]}
+    paths = question.get("paths")
+    if places is not None and isinstance(paths, list) and all(question.get(key) == value for key, value in answer.items()):
+        try:
+            answer["places"] = places(paths)
+        except FAILED as error:
+            logger.info("the places of a save's pages could not be read (%s)", type(error).__name__)
+    return answer
+
+
 def _permission(root: Path | None, frame: dict[str, Any], question: dict[str, Any]) -> dict[str, Any]:
     """Bind the answer to this call. No assumed access on a failed check or an incomplete question."""
     answer = {"op": "may_write", "id": frame["id"], "token": frame["token"],
diff --git a/src/evermatter/save_route.py b/src/evermatter/save_route.py
index 7e915b2bd888003f0ef192e4345b2163f814988b..c0c33ab62d4a0ef2ceeae8797ccbd36d0d1459d3 100644
--- a/src/evermatter/save_route.py
+++ b/src/evermatter/save_route.py
@@ -23,12 +23,13 @@ import sqlite3
 import sys
 import threading
 import time
-from collections.abc import Callable, Iterable, Mapping
-from contextlib import AbstractContextManager, nullcontext
+from collections.abc import Callable, Iterable, Iterator, Mapping
+from concurrent.futures import Future, wait
+from contextlib import AbstractContextManager, contextmanager, nullcontext, suppress
 from contextvars import Context
 from functools import partial
 from pathlib import Path
-from typing import TYPE_CHECKING, Any, NamedTuple
+from typing import TYPE_CHECKING, Any, NamedTuple, TypeVar
 
 from . import (
     __version__,
@@ -47,6 +48,7 @@ from .cli_ops import OpError
 from .collection_store import connection
 
 if TYPE_CHECKING:
+    from .vault_store.read import StoreSnapshot
     from .writer_lease import LeaseManager
 
 logger = logging.getLogger(__name__)
@@ -120,8 +122,10 @@ _CARRIED: dict[str, tuple[str, ...]] = {  # nosemgrep: ep-word-set -- the comman
 #: What the core may spend on a save. The client waits one second longer, and settling a silent core needs the rest of
 #: the five seconds within which this process has to save again.
 BUDGET_MS = 1500
-#: How often a save is asked again with the places of the pages that it lacked. The core names those of the note and its
-#: links first and then those that the commit reaches, so a save after a start takes three.
+#: How long a save waits for the state that the core plans from, before Python makes it.
+STATE_SECONDS = 10.0
+#: How often a save is asked again with the places of the pages that it lacked. The core asks for them itself (`places`), and
+#: gives the save back only where it got none.
 _ASKS_AGAIN = 4
 #: How long after a save the state is read again: what follows a commit has followed it by then.
 _FOLLOWED_SECONDS = 0.5
@@ -168,6 +172,28 @@ class _Passed(Exception):
     """This process serves the save, for the named reason."""
 
 
+_Read = TypeVar("_Read")
+
+
+def _in_time(read: Callable[[], _Read], seconds: float | None) -> _Read:
+    """What ``read`` returns. A save that has waited ``seconds`` for it passes, and the read goes on for the next one.
+    So it has nothing of this save: its caller's request can end first, and holds an older view of the store."""
+    if seconds is None:
+        return read()
+    done = Future[_Read]()
+
+    def run() -> None:
+        try:
+            done.set_result(read())
+        except BaseException as error:  # noqa: BLE001 -- the save that waits raises it
+            done.set_exception(error)
+
+    threading.Thread(target=Context().run, args=(run,), name="save-core-read", daemon=True).start()
+    if not wait([done], seconds).done:
+        raise _Passed("state_late")
+    return done.result()
+
+
 _LOCK = threading.Lock()
 _ROUTES: dict[Path, Route] = {}
 
@@ -350,15 +376,39 @@ class Route:
                 self._silent, self._resting = 0, False
             return
 
-    def state(self, owners: tuple[str, ...], asked: Iterable[str] = ()) -> dict[str, dict[str, Any]]:
-        """What the core plans from, with the places of the pages that it ``asked`` for."""
+    def state(
+        self, owners: tuple[str, ...], asked: Iterable[str] = (), files: object = None, *, seconds: float | None = None,
+    ) -> dict[str, dict[str, Any]]:
+        """What the core plans from, with the places of the pages that it ``asked`` for. ``files`` is this save's walk
+        (`save_state.walk`), where it has made one. ``seconds`` is how long a save waits for it."""
+        return self._kept_in_time(lambda view: self._kept.at(view, owners, asked, files), seconds)
+
+    def with_places(
+        self, stated: dict[str, Any], asked: Iterable[str], *, seconds: float | None = None,
+    ) -> dict[str, Any] | None:
+        """``stated`` with the places of the pages that the core ``asked`` for, or None where all of it is old."""
+        return self._kept_in_time(lambda view: self._kept.with_places(view, stated, asked), seconds)
+
+    def _kept_in_time(self, read_it: Callable[[StoreSnapshot], _Read], seconds: float | None) -> _Read:
+        from .governance import principal
+        from .vault_store import read
+
+        def of_the_vault() -> _Read:
+            # Whatever one request may see, the state is the vault's own, because the next request uses it too.
+            with principal.request_scope(principal.owner_principal(surface="library")), \
+                    read.snapshot(self.root, join_request=False) as view:
+                return read_it(view)
+
+        return _in_time(of_the_vault, seconds)
+
+    def places(self, paths: list[str]) -> dict[str, Any]:
+        """The places of the pages that the core asks for while it plans a save, or while it writes one."""
         from .governance import principal
         from .vault_store import read
 
-        # Whatever one request may see, the state is the vault's own, because the next request uses it too.
         with principal.request_scope(principal.owner_principal(surface="library")), \
                 read.snapshot(self.root, join_request=False) as view:
-            return self._kept.at(view, owners, asked)
+            return self._kept.places(view, paths)
 
     def saved(self) -> None:
         """The vault changed, so read again what went stale for the commands that go to the core."""
@@ -387,14 +437,22 @@ def _route(root: Path) -> Route:
 
 
 def _state(
-    route: Route, public: str, asked: Iterable[str] = (), call: Mapping[str, Any] | None = None,
+    route: Route, public: str, asked: Iterable[str] = (), call: Mapping[str, Any] | None = None, files: object = None,
+    *, seconds: float | None = None,
 ) -> dict[str, Any]:
     """What the core plans this command's save from, with the places of the pages that it ``asked`` for.
 
-    ``call`` is the save's own arguments, for the state that depends on them."""
+    ``call`` is the save's own arguments, for the state that depends on them. A save waits ``seconds`` for the state of the
+    vault, or `STATE_SECONDS`. The state of a collection is read from its own rows and files, and has no bound.
+    The vault's state is the same for every caller. What an answer says in the words of its caller's surface is added here,
+    in the request, because only the request knows its surface."""
+    from . import save_state_notes, save_state_records
+
     if "record" not in (owners := _PORTED[public]):
-        return route.state(owners, asked)
-    from . import save_state_records
+        stated = route.state(owners, asked, files, seconds=STATE_SECONDS if seconds is None else seconds)
+        if "note" in stated:
+            stated["note"].update(save_state_notes.missing())
+        return stated
 
     return save_state_records.state(route.root, plans="plans" in owners, call=call)
 
@@ -515,22 +573,32 @@ def _ask(
 ) -> save_protocol.SaveReply:
     """The core's reply, once it has the place of each page that it needs. A core that names a page has saved nothing."""
     until, named = time.monotonic() + BUDGET_MS / 1000, set[str]()
-    reply = route.client.save(public, wire, token=token, budget_ms=BUDGET_MS, confirm=confirm, place=place, **frame)
+    ask = partial(route.client.save, public, wire, token=token, confirm=confirm, place=place, places=route.places)
+
+    def left() -> float:
+        return max(until - time.monotonic(), 0.0)
+
+    reply = ask(budget_ms=BUDGET_MS, **frame)
     for _ in range(_ASKS_AGAIN):
         # A page that is named once more has no place, so asking again would not end.
         if reply.reason != save_protocol.UNPLACED or named.issuperset(reply.unplaced):
             break
         named.update(reply.unplaced)
         try:
-            held = {name: part for name, part in frame["state"].items() if name == "file"}
-            frame = {**frame, "state": {**_state(route, public, reply.unplaced, wire), **held}}
+            stated = frame["state"]
+            # What a row is planned from has no places, so all of it is read again.
+            placed = route.with_places(stated, reply.unplaced, seconds=left()) if "inputs" in stated else None
+            if placed is None:
+                held = {name: part for name, part in stated.items() if name == "file"}
+                placed = {**_state(route, public, reply.unplaced, wire, seconds=left()), **held}
+            frame = {**frame, "state": placed}
         except save_protocol.FAILED as error:  # the token is free, so the save is served here
             logger.warning("the places of a save's pages could not be read (%s)", type(error).__name__,
                            exc_info=logger.isEnabledFor(logging.DEBUG))
             break
-        if (left := int((until - time.monotonic()) * 1000)) <= 0:
+        if (budget := int(left() * 1000)) <= 0:
             break
-        reply = route.client.save(public, wire, token=token, budget_ms=left, confirm=confirm, place=place, **frame)
+        reply = ask(budget_ms=budget, **frame)
     return reply
 
 
@@ -565,15 +633,10 @@ def _is_open(root: Path, command: str, opening: str) -> bool:
     return window is not None and window.state == "open" and window.epoch == opening
 
 
-def _python_refuses(root: Path, owners: tuple[str, ...]) -> str | None:
+def _python_refuses(root: Path, owners: tuple[str, ...], files: object) -> str | None:
     """Why Python refuses every such save as things stand, whatever its page is, or None. The core knows none of these
-    reasons, so each one is asked of the function by which Python's own save refuses."""
-    from . import (
-        activation_manifest,
-        relation_registry,
-        semantic_contract,
-        semantic_language_registry,
-    )
+    reasons, so each one is asked of the function by which Python's own save refuses. ``files`` is this save's walk."""
+    from . import activation_manifest, semantic_contract
     from .governance import catalog_publication
 
     # Python's save of Evidence reads no manifest, and a corpus only for a vault whose catalog refused already.
@@ -592,11 +655,10 @@ def _python_refuses(root: Path, owners: tuple[str, ...]) -> str | None:
         activation_manifest.load_manifest(root)
     except activation_manifest.ActivationManifestError:
         return "activation_manifest"
-    if semantic_contract.refuses_build(root):  # elsewhere Python builds a corpus that is missing, and refuses nothing
-        registry, language = semantic_contract.corpus_registry_overrides(
-            root, relation_registry.load_registry(root), semantic_language_registry.load_registry(root))
+    # Elsewhere Python builds a corpus that is missing, and refuses nothing.
+    if semantic_contract.refuses_build(root):
         try:
-            semantic_contract.build_corpus_context(root, registry=registry, language_registry=language)
+            semantic_contract.require_corpus(root, files)
         except OpError as error:
             if error.code != "MUTATION_WARMING":
                 raise
@@ -604,6 +666,31 @@ def _python_refuses(root: Path, owners: tuple[str, ...]) -> str | None:
     return None
 
 
+@contextmanager
+def _claim_holds(manager: LeaseManager, key: str, token: str) -> Iterator[None]:
+    """Write ``token`` into the save's claim while the body reads what the save needs, and end once the claim holds it.
+
+    The write waits for the disk, and the reads do not need it. The core hears of the save only after both. A body that
+    fails has told the core nothing, so this process may save, once the claim is written and says so."""
+    written = Future[bool]()
+
+    def write() -> None:
+        try:
+            written.set_result(manager.idempotency.ask_core(key, token))
+        except BaseException as error:  # noqa: BLE001 -- the save that waits raises it
+            written.set_exception(error)
+
+    threading.Thread(target=Context().run, args=(write,), name="save-core-claim", daemon=True).start()
+    try:
+        yield
+    except BaseException:
+        if written.exception() is None and written.result():
+            manager.idempotency.core_refused(key)
+        raise
+    if not written.result():
+        raise _Passed("claimed_before")
+
+
 def _request(
     manager: LeaseManager, root: Path, public: str, token: str, wire: Mapping[str, Any], *,
     key: str | None, public_key: str | None,
@@ -612,7 +699,15 @@ def _request(
 
     The third part tells whether the command is still open as it was then, and of a row whether what its state was read
     from beside the store is still the same."""
-    from . import access, save_state_records, save_state_rows, vault, write_intake, writer_lease
+    from . import (
+        access,
+        save_state,
+        save_state_records,
+        save_state_rows,
+        vault,
+        write_intake,
+        writer_lease,
+    )
     from .governance import raw_protection
     from .governance.principal import effective_principal
 
@@ -631,28 +726,30 @@ def _request(
     digests = {"governance": read_engine_client.governance_digest(root)}
     if (opening := save_rebuild.activation(root, public)) is None or not save_rebuild.admit(root, public, opening):
         raise _Passed("opening_unavailable")
-    if refusal := _python_refuses(root, _PORTED[public]):
-        raise _Passed(refusal)
     if access.indexable_filter(root)[1] is not None:
         # No name, title or link leads to a page in an excluded folder, and the core reads them over every page of the
         # store. The engine reads nothing from such a vault either.
         raise _Passed("excluded_pages")
-    try:
-        row_stands = save_state_records.watch(root) if "record" in _PORTED[public] else None
-        state = _state(route, public, call=wire)
-    except save_state_rows.Unstated:
-        raise _Passed("unstated") from None
-    except OpError as error:
-        if error.code != "MUTATION_BUSY":
-            raise
-        # The core commits only while it holds the same boundary, and names it so.
-        raise _Passed("boundary_busy") from None
-    request_id, _name, receipt = trace
-    given = save_protocol.Given.here(
-        request_id=request_id, receipt_id=None if receipt == "none" else receipt, idempotency_key=public_key)
-    who_frame = read_engine_client.principal_frame(root, who)
-    if not manager.idempotency.ask_core(key, token):
-        raise _Passed("claimed_before")
+    with _claim_holds(manager, key, token):
+        # A large vault is walked once for a save. The walk comes before all that is read, so a file that changes after
+        # it has another stat at the next save.
+        files = None if "record" in _PORTED[public] else save_state.walk(root)
+        if refusal := _python_refuses(root, _PORTED[public], files):
+            raise _Passed(refusal)
+        try:
+            row_stands = save_state_records.watch(root) if "record" in _PORTED[public] else None
+            state = _state(route, public, call=wire, files=files)
+        except save_state_rows.Unstated:
+            raise _Passed("unstated") from None
+        except OpError as error:
+            if error.code != "MUTATION_BUSY":
+                raise
+            # The core commits only while it holds the same boundary, and names it so.
+            raise _Passed("boundary_busy") from None
+        request_id, _name, receipt = trace
+        given = save_protocol.Given.here(
+            request_id=request_id, receipt_id=None if receipt == "none" else receipt, idempotency_key=public_key)
+        who_frame = read_engine_client.principal_frame(root, who)
     try:
         # A queued save that stops after this point is settled by its claim's token, and never sent as a new one.
         write_intake.mark_replay_reached_commit()
@@ -668,6 +765,13 @@ def _request(
                    "write_root": root}, stands
 
 
+def read_ahead(vault_root: Path) -> None:
+    """A service began: read what the core's first save needs, which that save would else read from the start."""
+    if any(map(is_on, commands())):
+        with suppress(_Passed):  # without an engine every save stays in Python
+            _route(Path(vault_root).resolve()).saved()
+
+
 def committed(vault_root: Path | None) -> None:
     """A command of this process committed: once its reply is kept, read again what the core's next save needs."""
     if not _ROUTES or vault_root is None:
diff --git a/src/evermatter/save_state.py b/src/evermatter/save_state.py
index 1a09ced0d3fc658c66751c599cca31898d6082e5..33e67906e640b916f98a8ee3bbbb4f3448aba531 100644
--- a/src/evermatter/save_state.py
+++ b/src/evermatter/save_state.py
@@ -12,6 +12,7 @@ from __future__ import annotations
 import json
 import sqlite3
 import threading
+from collections import deque
 from collections.abc import Callable, Collection, Iterable
 from contextlib import closing
 from dataclasses import dataclass
@@ -22,41 +23,90 @@ if TYPE_CHECKING:
     from .vault_store.read import StoreSnapshot
 
 
-def _files(root: Path, view: StoreSnapshot) -> object:
+#: Where a view keeps the files that the request walked.
+_WALKED = ("save_state", "files")
+
+
+def walk(root: Path) -> object:
     """Every Markdown file that the store does not own, with its stat; a value of its own when the tree has an alias."""
     from . import semantic_contract
 
-    if (key := ("save_state", "files")) not in view.memo:
-        census = semantic_contract._disk_page_census(root)
-        view.memo[key] = object() if census is None else census
-    return view.memo[key]
+    census = semantic_contract._disk_page_census(root)
+    return object() if census is None else census
+
+
+def _files(root: Path, view: StoreSnapshot) -> object:
+    if _WALKED not in view.memo:
+        view.memo[_WALKED] = walk(root)
+    return view.memo[_WALKED]
+
+
+def _collections(view: StoreSnapshot) -> tuple[object, ...]:
+    """The collections of the store and their manifests. A commit that changes only rows moves nothing here."""
+    return tuple(view.connection.execute(
+        "SELECT c.collection_id, c.manifest_path, c.source_path, c.layout, m.manifest_hash FROM collections c"
+        " JOIN collection_manifests m ON m.collection_id = c.collection_id AND m.manifest_version = c.manifest_version"
+        " ORDER BY c.collection_id"))
 
 
-def _routing(root: Path, view: StoreSnapshot) -> tuple[object, ...]:
-    """Which collection a page belongs to, and whether a row cites it already.
+class _Declared:
+    """The collections that declare which pages are theirs, and the marks of what says so.
 
-    The claims and the citing rows come from the due-state projection, which follows a commit late, for Python's own
-    answer too. While there is none, the claims are worked out from the collections, so their own marks are here as
-    well, and whether one is still being set up: it is no target until then. The page that says how to write a row is a
-    stored page or a file, and the access policy decides who sees it.
+    That is their manifests, which of them the due-state projection holds as they are now, whether one is still being
+    set up, who may see them, and the pages that say how to write a row. A save moves none of it, so the marks name the
+    store's last commit only while a collection could not be read or shown, or while there is no projection: the cause
+    may be gone with any commit then.
     """
+
+    def __init__(self) -> None:
+        from . import save_state_notes as notes
+
+        self._last = notes.Declared([], (), is_whole=False)
+
+    def basis(self, root: Path, view: StoreSnapshot) -> tuple[object, ...]:
+        from . import access, capture_method, kbdir
+        from . import save_state_notes as notes
+        from .collection_store import authority
+        from .governance import policy
+        from .vault_store import sensitivity_lineage
+        from .vocabulary import registry
+
+        collections, rows = _collections(view), notes.claims(root)
+        stored = {manifest for _, manifest, *_ in collections}
+        methods = {named: capture_method.locate(root, named) for named in self._last.methods}
+        return (
+            collections,
+            rows and tuple((path, row.get("manifest_hash"), row.get("complete")) for path, row in rows.items()),
+            None if rows is None or stored.issuperset(rows) else _files(root, view),
+            authority.pending_create(view.connection) is None,
+            policy.load(root).fingerprint, access._policy_state(root)[0],
+            sensitivity_lineage.stamp(view.connection, sensitivity_lineage.PAGES_STAMP),
+            tuple((named, path, path and _file(root, view, path)) for named, path in methods.items()),
+            kbdir.managed_state(), registry.generation(),
+            self._last.is_whole or (view.audit_point(), tuple(view.connection.execute(
+                "SELECT collection_id, generation, updated_txn, audit_head FROM collections ORDER BY collection_id"))),
+        )
+
+    def read(self, root: Path, store: sqlite3.Connection) -> dict[str, object]:
+        from . import save_state_notes as notes
+
+        self._last = notes.declared(root)
+        return notes.route(self._last.targets, notes.manifests(store))
+
+
+def _filed(root: Path, view: StoreSnapshot) -> tuple[object, ...]:
+    """Which rows cite a page. The due-state projection says so, which follows a commit late, for Python's own answer
+    too. A row that is kept in a file stands while the file does."""
+    from . import due_state
+
+    return due_state._projection_token(root), _collections(view), _files(root, view)
+
+
+def _reviewed(root: Path, _view: StoreSnapshot) -> tuple[object, ...]:
+    """What the owner decided about whole families of findings."""
     from . import due_state, review_state
-    from .collection_store import authority
-    from .governance import policy
-    from .vocabulary import registry
 
-    return (
-        due_state._projection_token(root),
-        authority.pending_create(view.connection) is None,
-        tuple(view.connection.execute(
-            "SELECT collection_id, manifest_version, generation, updated_txn, audit_head FROM collections"
-            " ORDER BY collection_id")),
-        view.audit_point(),
-        _files(root, view),
-        due_state._file_token(review_state.state_path(root)),
-        policy.load(root).fingerprint,
-        registry.generation(),
-    )
+    return (due_state._file_token(review_state.state_path(root)),)
 
 
 def _editor(root: Path, view: StoreSnapshot) -> tuple[object, ...]:
@@ -101,19 +151,59 @@ def _listing(root: Path, view: StoreSnapshot) -> tuple[object, ...]:
     return held.content_hash, held.findings, view.audit_point(), _files(root, view), *_registries(root, view)
 
 
-def _loose(root: Path, view: StoreSnapshot) -> tuple[object, ...]:
-    """The pages that a link may name and that have no row: a file outside the store, or a stored page without one."""
-    from . import kbdir
-    from .governance import trusted_views
+class _Loose:
+    """The pages that a link may name and that have no row: a file outside the store, or a stored page without one.
+
+    To find those stored pages takes every page of the vault. Only a write to a page or to its row makes or ends one;
+    the store's log names the first and the catalogue's change journal the second. So this keeps what it found, and
+    looks again at the pages that the two name since. Where one of them does not reach that far, it looks at all.
+    """
+
+    def __init__(self) -> None:
+        self._point: int = 0
+        self._journal: Any = None
+        self._found: dict[str, str] = {}
+
+    def basis(self, root: Path, view: StoreSnapshot) -> tuple[object, ...]:
+        from . import kbdir
+
+        return _files(root, view), kbdir.managed_state(), tuple(sorted(self._stored(view).items()))
+
+    def beside(self, root: Path, view: StoreSnapshot) -> tuple[object, ...]:
+        return *_editor(root, view), *self.basis(root, view)
 
-    stored, pages = (trusted_views.source(view.connection, table) for table in ("store_pages", "pages"))
-    return _files(root, view), kbdir.managed_state(), tuple(view.connection.execute(
-        f"SELECT path, sha256 FROM {stored} WHERE path IN (SELECT path FROM {stored} WHERE path LIKE '%.md'"  # noqa: S608
-        f" EXCEPT SELECT path FROM {pages} WHERE in_vault = 1) ORDER BY path"))  # the store's own table names
+    def _stored(self, view: StoreSnapshot) -> dict[str, str]:
+        from . import lexstore
 
+        point, journal = view.audit_point(), lexstore._journal_position(view.connection)
+        changed = self._changed(view, journal)
+        if changed is None:
+            self._found = self._among(view, None)
+        else:
+            kept = {path: digest for path, digest in self._found.items() if path not in changed}
+            self._found = {**kept, **self._among(view, changed)}
+        self._point, self._journal = point, journal
+        return self._found
 
-def _beside(root: Path, view: StoreSnapshot) -> tuple[object, ...]:
-    return *_editor(root, view), *_loose(root, view)
+    def _changed(self, view: StoreSnapshot, journal: Any) -> frozenset[str] | None:
+        from . import lexstore
+
+        if journal is None or self._journal is None:
+            return None
+        pages, rows = view.pages_changed_since(self._point), lexstore._changed_paths(view.connection, self._journal, journal)
+        return None if pages is None or rows is None else pages[1].union(rows)
+
+    @staticmethod
+    def _among(view: StoreSnapshot, paths: Collection[str] | None) -> dict[str, str]:
+        """The stored pages without a row, with their digests: all of them, or those among ``paths``."""
+        from .governance import trusted_views
+
+        stored, rows = (trusted_views.source(view.connection, table) for table in ("store_pages", "pages"))
+        within, bounds = ("", ()) if paths is None else (
+            " AND path IN (SELECT value FROM json_each(?))", (json.dumps(sorted(paths)),))
+        return dict(view.connection.execute(
+            f"SELECT path, sha256 FROM {stored} AS page WHERE path LIKE '%.md'{within}"  # noqa: S608 - the store's own names
+            f" AND NOT EXISTS (SELECT 1 FROM {rows} AS held WHERE held.path = page.path AND held.in_vault = 1)", bounds))
 
 
 def _boundary(root: Path) -> str:
@@ -246,6 +336,7 @@ def _parts() -> tuple[_Part, ...]:
     from . import save_state_rows as rows
     from . import save_state_sources as sources
 
+    declared, loose = _Declared(), _Loose()
     return (
         _Part("inputs", None, _registries, lambda root, _store: rows.rules(root)),
         _Part("inputs", "policy", _scopes, lambda root, _store: rows.policy_scopes(root)),
@@ -254,15 +345,17 @@ def _parts() -> tuple[_Part, ...]:
         _Part("inputs", "loose_files", _outside, rows.loose_files),
         _Part("note", None, _registries, lambda root, _store: notes.rules(root)),
         _Part("note", "editor", _editor, lambda root, _store: notes.editor(root)),
-        _Part("note", "loose", _loose, notes.loose),
+        _Part("note", "loose", loose.basis, notes.loose),
         _Part("note", "has_torn_file", _outside, notes.has_torn_file),
-        _Part("note", "routing", _routing, notes.routing),
+        _Part("note", "routing", declared.basis, declared.read),
+        _Part("note", "filed", _filed, notes.filed),
+        _Part("note", "is_routing_off", _reviewed, lambda root, _store: notes.is_routing_off(root)),
         _Part("note", "new", _new, lambda root, _store: notes.new(root), only_for="new_page"),
         _Part("note", "listing", _listing, notes.listing, only_for="new_page"),
         _Part("source", None, _sources, lambda root, _store: sources.state(root)),
         _Part("source", "corrected", lambda root, _view: tuple(notes.corrected(root)),
               lambda root, _store: notes.corrected(root)),
-        _Part("source", "others", _beside, sources.others),
+        _Part("source", "others", loose.beside, sources.others),
         _Part("source", "on_disk", _source_folders, lambda root, _store: sources.on_disk(root)),
         _Part("source", "listed", _listings, sources.listed),
         _Part("source", "originals", originals.basis, lambda root, _store: originals.state(root)),
@@ -285,25 +378,35 @@ class Kept:
         self._held: dict[_Part, tuple[tuple[object, ...], Any]] = {}
         self._places = save_state_rows.Places(self._root)
         self._placed_by: object = None
+        #: The pages that the core has asked for since the last state, which the next one is to have the places of.
+        self._named: deque[str] = deque(maxlen=save_state_rows.Places.KEPT)
         self._lock = threading.Lock()
 
     def at(
-        self, view: StoreSnapshot, owners: Collection[str] = OWNERS, asked: Iterable[str] = (),
+        self, view: StoreSnapshot, owners: Collection[str] = OWNERS, asked: Iterable[str] = (), files: object = None,
     ) -> dict[str, dict[str, Any]]:
         """What the core reads under each of the names ``owners``, as the vault says it now.
 
         With ``new_page``, what makes a page and keeps the index pages goes with ``note``: it is read again after each
         commit, and a save of a remark reads none of it. ``asked`` are the pages whose places the core named as missing.
+        ``files`` is what `walk` found for this save, where the save has asked already.
         Call it for a save, and after one, so that the next save waits less. What it returns stays as it is: a part that
         is read again later is a new value.
         """
         from . import save_state_rows
         from .collection_store import connection
+        from .vault_store import read
 
+        if files is not None:
+            view.memo[_WALKED] = files
         parts = [part for part in self._parts if (part.only_for or part.owner) in owners]
         stated: dict[str, dict[str, Any]] = {part.owner: {} for part in parts}
         store_path = connection.store_path(self._root)
-        with self._lock, closing(connection.open_reader(store_path, governed=False)) as store:
+        # Pinned, so that a part is read from the view that its marks are of, and opens the store no second time.
+        with (
+            self._lock, closing(connection.open_reader(store_path, governed=False)) as store,
+            read.pinned(self._root, view),
+        ):
             bases: dict[object, tuple[object, ...]] = {}
             for part in parts:
                 # The marks first: what moves while the part is read then has it read again.
@@ -318,8 +421,37 @@ class Kept:
                 if self._placed_by != bases[_registries]:
                     self._places.forget()
                     self._placed_by = bases[_registries]
-                stated["inputs"]["places"] = self._places.at(store, asked)
+                named = [self._named.popleft() for _ in range(len(self._named))]
+                stated["inputs"]["places"] = self._places.at(store, [*named, *asked])
                 # The marks are of ``view``, so a change that it does not have may be missing in any part.
                 stated["inputs"]["trail"] = save_state_rows.trail(self._root, view.audit_point())
                 stated["inputs"]["relayouts"] = save_state_rows.relayouts(self._root, store)
         return stated
+
+    def places(self, view: StoreSnapshot, paths: Iterable[str]) -> dict[str, Any]:
+        """The places of the pages that the core asks for within a save. None of them once a registry or the policy, which
+        decide the places, is another than in the last state. It waits for no state that is being read, for the core holds
+        the store when it asks for the pages that its commit reaches."""
+        from . import save_state_rows
+
+        if self._placed_by != _registries(self._root, view):
+            return {}
+        found = save_state_rows.places(self._root, paths)
+        self._named.extend(found)
+        return found
+
+    def with_places(
+        self, view: StoreSnapshot, stated: dict[str, Any], asked: Iterable[str],
+    ) -> dict[str, Any] | None:
+        """``stated``, which `at` returned for a save, with the places of the pages ``asked`` too. None where the vault
+        has moved since then, so that all of it is to be read again: at a commit, or with a registry or the policy,
+        which decide the places."""
+        from .collection_store import connection
+
+        inputs = stated["inputs"]
+        if inputs["trail"]["after"] != view.audit_point():
+            return None
+        with self._lock, closing(connection.open_reader(connection.store_path(self._root), governed=False)) as store:
+            if self._placed_by != _registries(self._root, view):
+                return None
+            return {**stated, "inputs": {**inputs, "places": self._places.at(store, asked)}}
diff --git a/src/evermatter/save_state_notes.py b/src/evermatter/save_state_notes.py
index 9cbfd373f43e4e76992502747dcd34b57d86d2b8..22756f2adb029e48b6dc2c6a27dafa1f69b8c888 100644
--- a/src/evermatter/save_state_notes.py
+++ b/src/evermatter/save_state_notes.py
@@ -7,19 +7,22 @@ page types is left out, so the engine gives such a call back.
 
 from __future__ import annotations
 
+import contextlib
+import functools
 import inspect
 import itertools
 import json
 import os
 import sqlite3
 from collections.abc import Collection, Mapping
-from dataclasses import replace
+from dataclasses import dataclass, replace
 from pathlib import Path, PurePosixPath
 from types import SimpleNamespace
 from typing import TYPE_CHECKING
 
 from . import (
     activation_manifest,
+    capabilities,
     capture_method,
     collection_claims,
     commands,
@@ -68,7 +71,7 @@ from . import (
 from .collection_store import runtime
 from .governance import policy, scrubber
 from .kbdir import managed_join, managed_relative
-from .vault_store import ownership
+from .vault_store import ownership, read
 from .vault_store.read import snapshot
 from .vocabulary import instances, registry
 
@@ -219,7 +222,13 @@ def _lets_the_engine_relate(relations: relation_registry.RelationRegistry, own:
 
 
 def missing() -> dict[str, dict[str, object]]:
-    """What an answer says of a note that no typed relation connects, in the words of the surface that serves the call."""
+    """What an answer says of a note that no typed relation connects, in the words of the surface that serves the call. No
+    part of what a vault's state keeps, because the next save can come through another surface."""
+    return _missing(capabilities.current_tool_shape())
+
+
+@functools.lru_cache(maxsize=4)
+def _missing(_tool_shape: str) -> dict[str, dict[str, object]]:
     page = SimpleNamespace(path="")
     return {"untyped": semantic_contract._typed_edge_absent(page).as_dict(),
             "generic": semantic_contract._authored_all_generic(page).as_dict()}
@@ -282,39 +291,72 @@ def _counted(manifest: structured_collections.CollectionManifest) -> dict[str, d
     }
 
 
-def _filed(vault_root: Path, collection: str, claimed: Mapping[str, object]) -> dict[str, str]:
-    """The claimed pages that a row of the collection links, with their references.
+def filed(vault_root: Path, store: sqlite3.Connection) -> dict[str, dict[str, list[tuple[str, list[str]]]]]:
+    """The pages that rows link, by collection: under which reference, and where these rows stand.
 
-    `apply_observation_write_delta` keeps such a row over the next save of the page.
+    `apply_observation_write_delta` keeps such a row over the next save of the page while one of them stands. The engine
+    asks its own store for that. No paths are named where a row stands in a file, which only Python sees.
     """
-    filed = {}
-    for path, bucket in claimed.items():
+    projection = due_state._load_shared(vault_root) or {}
+    at, sources = set(), set()
+    for manifest, source, form in store.execute("SELECT manifest_path, source_path, layout FROM collections"):
+        at.update((manifest, source))
+        if form == "markdown-items":
+            sources.add(source)
+    found: dict[str, dict[str, list[tuple[str, list[str]]]]] = {}
+    for path, bucket in ((projection.get("categories") or {}).get(CLAIMED) or {}).items():
         for entry in due_state._unbucket(bucket):
             component = entry.get("component") or {}
-            rows = [row for row in component.get("reflecting_records") or () if row.get("support") == "link"]
-            if component.get("collection") == collection and any(
-                row.get("key") and row.get("path") and due_state._page_exists(vault_root, row["path"]) is not False
-                for row in rows
-            ):
-                filed[path] = context_refs.stored(component["observation_ref"])
-    return filed
+            rows = {
+                row["path"] for row in component.get("reflecting_records") or ()
+                if row.get("support") == "link" and row.get("key") and row.get("path")
+            }
+            stored = {row for row in rows if row in at or not sources.isdisjoint(map(str, PurePosixPath(row).parents))}
+            if any(read.page_exists(vault_root, row) for row in rows - stored):
+                stored = set()
+            elif not stored:
+                continue
+            pages = found.setdefault(component["collection"], {})
+            pages.setdefault(path, []).append((context_refs.stored(component["observation_ref"]), sorted(stored)))
+    return found
 
 
-def _targets(vault_root: Path) -> list[dict[str, object]]:
+@dataclass(frozen=True)
+class Declared:
     """The collections that declare which pages are theirs, as the route of a save sees them."""
-    projection = due_state._load_shared(vault_root) or {}
-    rows = projection.get("claims")
-    if not isinstance(rows, Mapping):
-        rows = due_state._recompute_claims(vault_root)
-    claimed = (projection.get("categories") or {}).get(CLAIMED) or {}
+
+    targets: list[dict[str, object]]
+    #: How their manifests name the pages that say how to write a row.
+    methods: tuple[str, ...]
+    #: Whether each projected collection could be read and shown. One that could not may be back without a change to it.
+    is_whole: bool
+
+
+def claims(vault_root: Path) -> Mapping[str, Mapping[str, object]] | None:
+    """What the due-state projection holds of each collection's rows. None while there is no projection."""
+    rows = (due_state._load_shared(vault_root) or {}).get("claims")
+    return rows if isinstance(rows, Mapping) else None
+
+
+def _declared(vault_root: Path) -> Declared:
+    projected = claims(vault_root)
+    rows = due_state._recompute_claims(vault_root) if projected is None else projected
+    manifests = {}
+    for path in rows:
+        with contextlib.suppress(structured_collections.CollectionError, OSError, ValueError):
+            manifests[path] = structured_collections.load_manifest(vault_root, vault_root / path)
     readable = due_state.routing_visibility(vault_root)
-    targets = []
-    for target in due_state.routing_targets(vault_root, payload={"claims": rows}, projected=True):
+    is_whole = projected is not None and len(manifests) == len(rows) and all(map(readable, manifests))
+    targets, methods = [], []
+    for target in due_state.routing_targets(
+        vault_root, payload={"claims": rows}, projected=True, manifests=manifests, counted=False,
+    ):
         if not target.match:
             continue
-        manifest = structured_collections.load_manifest(vault_root, vault_root / target.collection)
-        named = target.capture_method
-        method = capture_method.resolve(vault_root, named, readable=readable) if named else None
+        manifest, method = manifests[target.collection], None
+        if named := target.capture_method:
+            methods.append(named)
+            method = capture_method.resolve(vault_root, named, readable=readable)
         targets.append({
             "id": str(manifest.collection_id),
             "path": target.collection,
@@ -325,20 +367,20 @@ def _targets(vault_root: Path) -> list[dict[str, object]]:
             "has_whole_rows": rows[target.collection].get("complete") is True,
             "fields": _counted(manifest),
             "method": [method.title, method.ref] if method else None,
-            "filed": _filed(vault_root, target.collection, claimed),
         })
-    return targets
+    return Declared(targets, tuple(methods), is_whole)
+
+
+def declared(vault_root: Path) -> Declared:
+    return runtime.read_served(vault_root, lambda: _declared(vault_root), queue=True)
 
 
 def words() -> dict[str, list[str]]:
     return {"glue": sorted(structure_promotion._STOPWORDS), "singular": sorted(vocabulary_fold.EXCEPTIONS)}
 
 
-def route(
-    targets: list[dict[str, object]], manifests: dict[str, str], *, is_quiet: bool = False,
-) -> dict[str, object]:
+def route(targets: list[dict[str, object]], manifests: dict[str, str]) -> dict[str, object]:
     return {
-        "is_quiet": is_quiet,
         "words": words(),
         "layers": sorted(collection_claims.LAYER_TYPES),
         "hollow": sorted(structure_promotion.BREADTH_TAGS | record_governance._GENERIC_CLAIM_TERMS),
@@ -349,13 +391,17 @@ def route(
     }
 
 
-def routing(vault_root: Path, store: sqlite3.Connection) -> dict[str, object]:
-    manifests = store.execute(
+def manifests(store: sqlite3.Connection) -> dict[str, str]:
+    """Each collection of the store with its current manifest's digest."""
+    return dict(store.execute(
         "SELECT c.collection_id, m.manifest_hash FROM collections c JOIN collection_manifests m"
-        " ON m.collection_id = c.collection_id AND m.manifest_version = c.manifest_version")
-    reviewed = review_state.disposition_for(CLAIMED, payload=review_state.ReviewStateStore(vault_root).load())
-    targets = runtime.read_served(vault_root, lambda: _targets(vault_root), queue=True)
-    return route(targets, dict(manifests), is_quiet=reviewed != "normal")
+        " ON m.collection_id = c.collection_id AND m.manifest_version = c.manifest_version ORDER BY c.collection_id"))
+
+
+def is_routing_off(vault_root: Path) -> bool:
+    """Whether the owner has turned off what the route of a save finds."""
+    reviewed = review_state.ReviewStateStore(vault_root).load()
+    return review_state.disposition_for(CLAIMED, payload=reviewed) != "normal"
 
 
 def _areas(vault_root: Path) -> dict[str, tuple[note_types.NoteType, str]]:
@@ -513,7 +559,6 @@ def listing(vault_root: Path, store: sqlite3.Connection) -> dict[str, object] |
     None where Python's next refresh would change more than those counts, for the engine only adds one to each.
     """
     from .save_state_sources import census
-    from .vault_store import read
 
     pages = index_pages(vault_root)
     held = {name: store.execute("SELECT body, sha256 FROM store_pages WHERE path = ?", (path,)).fetchone()
@@ -521,14 +566,14 @@ def listing(vault_root: Path, store: sqlite3.Connection) -> dict[str, object] |
     if held["top"] is None:
         return None
     text = {name: bytes(page[0]).decode("utf-8") for name, page in held.items() if page is not None}
-    writes, refreshed = indexes.compute_subindex_writes(vault_root, top_index_text=text["top"])
-    if writes or refreshed != text["top"] or any("\r" in page for page in text.values()):
-        return None
     home_set, entity_registry = homes.load(vault_root), indexes.load_entity_types(vault_root)
     owners = indexes._notes_owners(home_set, vault_root)
     areas = indexes._listing_areas(vault_root, owners)
     stored = indexes._stored_index_folders(
         areas.sources, areas.notes, areas.entities, vault_root=vault_root, only=areas.only) or {}
+    writes, refreshed = indexes.compute_subindex_writes(vault_root, top_index_text=text["top"], stored_folders=stored)
+    if writes or refreshed != text["top"] or any("\r" in page for page in text.values()):
+        return None
     counts = indexes._listing_counts(vault_root, areas, stored, home_set=home_set, registry=entity_registry)
     # Each count gets a number of its own, so that a listing drawn with them shows which rows it drives.
     numbers = itertools.count(10**9)
@@ -543,7 +588,7 @@ def listing(vault_root: Path, store: sqlite3.Connection) -> dict[str, object] |
     headings = {owner.token: _heading(text["notes"].split("\n"), drawn["notes"], marked, owner)
                 # nosemgrep: ep-lexical-intent -- the key of an index page that the vault has or lacks
                 for owner in owners} if "notes" in text else {}
-    with read.snapshot(vault_root, join_request=False) as view:
+    with read.snapshot(vault_root) as view:
         counted = census(vault_root, view, areas, areas.sources)
     return {
         "pages": {pages[name]: page[1] for name, page in held.items() if page is not None},
@@ -600,7 +645,7 @@ def _heading(
 
 
 def rules(vault_root: Path) -> dict[str, object]:
-    """What the registries and the layout say, whatever the store holds."""
+    """What the registries and the layout say, whatever the store holds and whoever asks."""
     language, relations = semantic_language_registry.load_registry(vault_root), relation_registry.load_registry(vault_root)
     is_public, basis = instances.is_every_page_public(vault_root), note_types.Basis(vault_root)
     own_relations = _own_relations(relations, is_public=is_public)
@@ -641,7 +686,6 @@ def rules(vault_root: Path) -> dict[str, object]:
                   "is_profile": key in basis.keys(note_types.profile)}
             for key in basis.keys(lambda _type: True)
         },
-        **missing(),
         "reviews": managed_join("/".join(relation_review.REVIEW_FOLDER)),
         "history": compiled_history.history_root(),
         "log": managed_join("log.md"),
@@ -658,10 +702,13 @@ def rules(vault_root: Path) -> dict[str, object]:
 def state(vault_root: Path, store: sqlite3.Connection) -> dict[str, object]:
     return {
         **rules(vault_root),
+        **missing(),
         "editor": editor(vault_root),
         "loose": loose(vault_root, store),
         "has_torn_file": has_torn_file(vault_root, store),
-        "routing": routing(vault_root, store),
+        "routing": route(declared(vault_root).targets, manifests(store)),
+        "filed": filed(vault_root, store),
+        "is_routing_off": is_routing_off(vault_root),
         "new": new(vault_root),
         "listing": listing(vault_root, store),
     }
diff --git a/src/evermatter/save_state_rows.py b/src/evermatter/save_state_rows.py
index 5fee6a48d324ec651a5dc8c37739e262f43d039e..cc1cffeba25c5cdb7858896f00533c1f1392c5a4 100644
--- a/src/evermatter/save_state_rows.py
+++ b/src/evermatter/save_state_rows.py
@@ -273,11 +273,19 @@ def with_places(vault_root: Path, stated: Mapping[str, Any], pages: Mapping[str,
     return {**placed, "paths": {**placed["paths"], **found}}
 
 
+def places(vault_root: Path, paths: Iterable[str]) -> dict[str, dict[str, object]]:
+    """The place of each page as the vault stands now. A collection's own page has a place by its text. It gets none here,
+    so Python makes a save that needs it."""
+    by_path = [path for path in paths if not recall_policy.is_structured_only_path(vault_root, path)]
+    stated, found = _placed(vault_root, {"kinds": []}, by_path, lambda _path: b"")
+    return {path: stated["kinds"][kind] for path, kind in found.items()}
+
+
 class Places:
     """The places of the pages that saves touch, each worked out once the core has asked for it.
 
-    A save touches few pages, and only the core knows which: its reply names those that have no place here
-    (`SaveReply.unplaced`), and the save is asked again with them. So this work grows with the saves and not with the
+    A save touches few pages, and only the core knows which: it asks for those that have no place here (`places`), and the
+    next save is sent with them. So this work grows with the saves and not with the
     vault, also after a start. A place holds until a registry or the access policy changes, which `forget` is for.
     """
 
@@ -296,8 +304,7 @@ class Places:
         as_of = _trail_end(store)  # first, so that a page which comes from here on is one that the core asks for
         if self._stated is None:
             self._stated = _new_pages(self._root)
-        # A collection's own page has a place by its text. It gets none here, so Python makes a save that needs it.
-        by_path = [path for path in asked if not recall_policy.is_structured_only_path(self._root, path)]
+        by_path = [path for path in asked if not recall_policy.is_structured_only_path(self._root, path)]  # as `places`
         if by_path:
             stated, found = _placed(self._root, self._stated, by_path, lambda _path: b"")
             paths = [*{**stated["paths"], **found}.items()][-max(self.KEPT, len(found)):]
diff --git a/src/evermatter/save_state_sources.py b/src/evermatter/save_state_sources.py
index 2751e2fa8da01525ef7e0709eb06d25a868b962e..2fd3e8a661222e464fd06c31222aebf21b6afd8f 100644
--- a/src/evermatter/save_state_sources.py
+++ b/src/evermatter/save_state_sources.py
@@ -101,7 +101,7 @@ def listed(vault_root: Path, _store: sqlite3.Connection) -> dict[str, Any]:
     """Whether Python would leave the rows of notes and entities as they are, and what it found that by."""
     from .vault_store import read
 
-    with read.snapshot(vault_root, join_request=False) as view:
+    with read.snapshot(vault_root) as view:
         found = counted(vault_root, view)
     if found["index"] is None:
         return {**found, "is_in_step": False}
diff --git a/src/evermatter/semantic_contract.py b/src/evermatter/semantic_contract.py
index 20885cb3f053a1d7e0dbd642751d52cd68123102..fabccd4a55df77fc86cbb6ce305db55c50643321 100644
--- a/src/evermatter/semantic_contract.py
+++ b/src/evermatter/semantic_contract.py
@@ -2923,6 +2923,7 @@ def _store_resident_entry(
     *,
     writer_resolver: bool = False,
     writer_proof: tuple[Path, tuple[tuple, SemanticCorpusContext]] | None = None,
+    walked: frozenset[_FileEntry] | None = None,
 ) -> tuple[tuple, SemanticCorpusContext] | None:
     """In store mode, the resident entry when the store and the disk both stand where it was built.
 
@@ -2935,6 +2936,7 @@ def _store_resident_entry(
     freshness registry: a store-mode watcher seeds none. A file's entry holds what its build reads of it
     besides its bytes (``_file_entry``), so a chmod or a new hard link fails the proof as an edit does.
     When the walk finds only such files changed, the entry advances by them (``_advance_unowned_files``).
+    ``walked`` is a walk that the caller has just made. A file that changed after it differs at the next walk.
     """
     share = _WRITER_CENSUS.get() if writer_resolver else None
     if _store_census_owns(root) is None:
@@ -2949,7 +2951,7 @@ def _store_resident_entry(
         # take their own census.
         if writer_proof is not None and writer_proof[0] == root and writer_proof[1] is entry:
             return entry
-        disk = _disk_page_census(root)
+        disk = _disk_page_census(root) if walked is None else walked
         if disk is None:
             # DEBUG, as the census logs its cause: a tree that holds an alias declines every lookup until it goes.
             log.debug("semantic corpus advance declined reason=%s", "census_unsafe")
@@ -5582,6 +5584,61 @@ def refuses_build(vault_root: Path) -> bool:
     return runtime.worker_writes_enabled() and corpus_context_cache_enabled() and runtime.on_store_thread(vault_root)
 
 
+def require_corpus(vault_root: Path, files: object) -> None:
+    """Raise what refuses Python's own save of a page while the corpus is not at hand, for a save that needs none itself.
+
+    ``files`` is the walk that the save has made (`_disk_page_census`). A corpus that does not follow the vault is brought
+    up to it here, as Python's save does. What a caller's own registries say of the pages refuses no save, so it is not
+    worked out.
+    """
+    if not corpus_follows(vault_root, files):
+        _build_corpus_context_with_census(vault_root, walked=files if isinstance(files, frozenset) else None)
+
+
+def corpus_follows(vault_root: Path, files: object) -> bool:
+    """Whether the resident corpus stands but for a few commits, so that no save of a page is refused as warming.
+
+    It is for a save that needs no corpus itself: nothing is derived, and ``files`` is the walk that the save has made
+    (`_disk_page_census`). A page that changed since is read as `_reconcile_markdown_delta` reads it, so one that stops
+    that derivation raises here too. False proves nothing, and then the build says whether a save is refused.
+    """
+    from .vault_store import read
+
+    root = Path(vault_root)
+    cache_key = _corpus_cache_key(root)
+    relations = relation_registry.core_registry()
+    language = semantic_language_registry.core_registry()
+    with _CORPUS_CONTEXT_CACHE_LOCK:
+        entry = _CORPUS_CONTEXT_CACHE.get(cache_key)
+        language_hash = _CORPUS_CONTEXT_LANGUAGE_HASHES.get(cache_key)
+    if (
+        entry is None
+        or (point := _store_census_point(entry[0])) is None
+        or language_hash != f"{language.schema_version}:{language.content_hash}"
+        or (entry[1].registry.core_version, entry[1].registry.extension_hash)
+        != (relations.core_version, relations.extension_hash)
+        or files != frozenset(item for item in entry[0] if item[1] == "f")
+    ):
+        return False
+    with read.snapshot(root) as view, read.pinned(root, view):
+        config, named = _config_census(root), view.pages_changed_since(point)
+        if (
+            config is None
+            or _without_commit_point(config) != _without_commit_point(_stored_config_census(entry[0]))
+            or named is None
+            or len(named[1]) > _PAGE_DELTA_LIMIT
+        ):
+            return False
+        split = managed_splitter()
+        for path, body in view.bodies(tuple(sorted(named[1]))).items():
+            source, _included = _stored_corpus_source(root, split, path, body)
+            if source is not None:
+                _strict_page_identity(path, source)
+                _parse_page_state(root, path, source, relation_registry=relations, language_registry=language,
+                                  retain_candidates=False)
+    return True
+
+
 def resident_relation_uses(root: Path) -> StoreRelationUses | None:
     """Borrow the raw candidates without a walk. The writer must prove the store and audit point."""
     key = _corpus_cache_key(root)
@@ -6238,11 +6295,12 @@ def _build_corpus_context_with_census(
     join_deadline: float | None = None,
     writer_proof: tuple[Path, tuple[tuple, SemanticCorpusContext]] | None = None,
     lookups: int = _CORPUS_SWAP_ATTEMPTS,
+    walked: frozenset[_FileEntry] | None = None,
 ) -> tuple[SemanticCorpusContext, tuple | None]:
     """``build_corpus_context`` plus the exact census that validated it.
 
     ``lookups`` bounds how often it starts again because the vault moved while it reconciled the
-    resident entry; then it builds.
+    resident entry; then it builds. ``walked`` is as in ``_store_resident_entry``.
 
     Identical corpus/cache mechanics to ``build_corpus_context`` (that
     function is a thin wrapper over this one) — the only difference is a
@@ -6283,7 +6341,7 @@ def _build_corpus_context_with_census(
                 )
                 return event_entry[1], event_entry[0]
         store_entry = _store_resident_entry(
-            root, cache_key, relation_definitions, language, writer_proof=writer_proof
+            root, cache_key, relation_definitions, language, writer_proof=writer_proof, walked=walked
         )
         if (
             store_entry is None
@@ -6291,7 +6349,7 @@ def _build_corpus_context_with_census(
             and _store_census_owns(root) is not None
             and advance_corpus_to_audit_point(root, for_reader=True)
         ):
-            store_entry = _store_resident_entry(root, cache_key, relation_definitions, language)
+            store_entry = _store_resident_entry(root, cache_key, relation_definitions, language, walked=walked)
         if store_entry is not None:
             log.info(
                 "semantic corpus context store-hit pages=%d", len(store_entry[1].pages)
diff --git a/src/evermatter/vault.py b/src/evermatter/vault.py
index f5ef7efc8b996bccd8af988f736a366d46da228d..2d902044ed84171bf767700558399ebc33b02b95 100644
--- a/src/evermatter/vault.py
+++ b/src/evermatter/vault.py
@@ -8650,7 +8650,7 @@ def _respell_in_store(
     with read.snapshot(vault_root) as view:
         seen = _siblings_seen(vault_root, view)
 
-        def names_in(prefix: str, part: str, rest: list[str]) -> set[str]:
+        def names_in(prefix: str, part: str, rest: list[str]) -> Collection[str]:
             # A move that only respells its own folder may choose the spelling on disk, but one into a spelling that the
             # store holds (the merge of a split) stays in it.
             folder = (bool(rest) or leaf_is_folder) and not (
@@ -8749,13 +8749,17 @@ def folders_seen(vault_root: Path, parent: str, names: Iterable[str]) -> list[st
         return [name for name in names if hidden is None or not hidden(f"{parent}/{name}")]
 
 
-def stored_names(view: Any, prefix: str) -> set[str]:
+def stored_names(view: Any, prefix: str) -> frozenset[str]:
     """The names that the store holds in a folder: its pages, its binaries and the folders that hold either."""
-    names = _held_names(view, prefix)
-    keys = {vault_name_key(name) for name in names}
-    # `child_names` adds what other spellings of the folder hold, but gives one spelling for each key; the folder's
-    # own spellings stand.
-    return names | {name for name in view.child_names(prefix) if vault_name_key(name) not in keys}
+    asked = ("stored_names", prefix)
+    if asked not in view.memo:
+        names = _held_names(view, prefix)
+        keys = {vault_name_key(name) for name in names}
+        # `child_names` adds what other spellings of the folder hold, but gives one spelling for each key; the folder's
+        # own spellings stand.
+        others = (name for name in view.child_names(prefix) if vault_name_key(name) not in keys)
+        view.memo[asked] = frozenset(names).union(others)
+    return view.memo[asked]
 
 
 def _held_names(view: Any, prefix: str) -> set[str]:
diff --git a/src/evermatter/warmup.py b/src/evermatter/warmup.py
index e48fd8ef3f4d40e1ebd047bec9872c52597b251d..8a80371986fe7e40fe53a73e1a74bdfea6d37962 100644
--- a/src/evermatter/warmup.py
+++ b/src/evermatter/warmup.py
@@ -889,8 +889,10 @@ def warm_all(vault_root: Path) -> dict[str, float]:
         # parked-write drain waits on it, and outside the carry branches: a standby normally built them and
         # this finds them whole, but one whose build was cut short or re-proved leaves them to this step.
         # The cold-start budget is only a loose cap on a background step, not a readiness window.
+        from . import save_route
         from .service_manager import cold_start_budget
 
+        _run_step(durations, "save_core_state", lambda: save_route.read_ahead(vault_root))
         _run_step(durations, "store_reads", lambda: warm_store_reads(vault_root))
         _run_step(
             durations,
PATCH_TEXT_END
cat > $T/blobs-before <<'BLOBS_END'
7f4d4b8d05ac779074e721d30011254ec2b0e77e benchmarks/write_conformance/cases.py
c78fb327b75b4f7a48b5188bdc61e645a67ed748 benchmarks/write_conformance/child.py
57a5d29cb18185f36bee86b7d377a46650beebf8 benchmarks/write_conformance/served.py
82dbc479221e57ca2c251b8f6e01bb45c56f89f9 benchmarks/write_conformance/timed.py
d36f33e0e9ddf3f2c618cd868df00d399e9b2a74 native/read-engine/src/derive/inputs.rs
bb3d5ee9e1651e67cda5418fe4ae6766221791ee native/read-engine/src/derive/land.rs
30b50ac5eaffbd71319e2be7847a5114bfc9a40d native/read-engine/src/derive/mod.rs
e4c6952c594a3da797c28a6714d181ec56dde183 native/read-engine/src/engine.rs
90d118f9c2228b6ce0c373222cf78945f56a2abb native/read-engine/src/note/mod.rs
fd81bbfa38d876f1b5062251c47434905e067c06 native/read-engine/src/note/routing.rs
51fc8c7d985525fa06eaa0bd39a8a40bd32462e1 native/read-engine/src/note/rules.rs
39b191fed25ec07db6c06868cbeeb9d194b151ed native/read-engine/src/save/canonical.rs
13f6fd5e3798c7c4f051cd00503f11eb787b6d93 native/read-engine/src/save/derived.rs
3f78fbf4cd9589429624d0e362ebe91e6b57401c native/read-engine/src/save/mod.rs
c5a6c0069d0e49a47ba113338a3dc32cd3002473 native/read-engine/src/save/proof.rs
c78cb278e1f87b38393a74ed65602f3cfd888eec native/read-engine/src/save/txn.rs
3ccbfbe8db996562e6fff8d58e3830ae969adeb9 native/read-engine/src/source/evidence.rs
6b982402e277881cc830df344db4243002c32740 src/evermatter/due_state.py
ca1c60eb4c8b7a1a2db4ecae27d890e94a52adba src/evermatter/indexes.py
fa6654443fdfb54ff279b85ea838b91b25b6af60 src/evermatter/save_protocol.py
7e915b2bd888003f0ef192e4345b2163f814988b src/evermatter/save_route.py
1a09ced0d3fc658c66751c599cca31898d6082e5 src/evermatter/save_state.py
9cbfd373f43e4e76992502747dcd34b57d86d2b8 src/evermatter/save_state_notes.py
5fee6a48d324ec651a5dc8c37739e262f43d039e src/evermatter/save_state_rows.py
2751e2fa8da01525ef7e0709eb06d25a868b962e src/evermatter/save_state_sources.py
20885cb3f053a1d7e0dbd642751d52cd68123102 src/evermatter/semantic_contract.py
f5ef7efc8b996bccd8af988f736a366d46da228d src/evermatter/vault.py
e48fd8ef3f4d40e1ebd047bec9872c52597b251d src/evermatter/warmup.py
BLOBS_END
cat > $T/blobs-after <<'BLOBS_END'
c4db5dce179b642bdcf41966ff8e8947b1446df8 benchmarks/write_conformance/cases.py
6566bd287f677ee97dea05e353c13cd4970b8e7f benchmarks/write_conformance/child.py
393121136f6dce2dc09c6c40533bac060934747f benchmarks/write_conformance/clock.py
c7080c3cecb910c6840291281cbe0e08195b11b7 benchmarks/write_conformance/served.py
88d585fd69d995086171880a694da0272ab9d53d benchmarks/write_conformance/timed.py
138acbc6266f3a83290d68ad046d9451f07db286 native/read-engine/src/derive/inputs.rs
1d3d7056eabe6fde1d95ebad781b378fdc742d5f native/read-engine/src/derive/land.rs
7ce7ed69ff6dd143dc8d92cb99d9221b893025a9 native/read-engine/src/derive/mod.rs
0ff70aaf88e7ec720005c77cf7682d1da027d028 native/read-engine/src/engine.rs
684d652ac0d15207c7b1de992fce892faa01af65 native/read-engine/src/note/mod.rs
3fd9b03b7ff716f06a98851d8e3f3e5e3c4c3843 native/read-engine/src/note/routing.rs
046c7cdc2447848b4c6ae601b36596e47b88a48b native/read-engine/src/note/rules.rs
fc45a85436761966fb581b37034c12d1af898357 native/read-engine/src/save/canonical.rs
7bb787e7072a3691968e51ee53d9aa8023e4d7c8 native/read-engine/src/save/derived.rs
1750fb8df3e7ab2a563578c6b5878bf69ed1c6f2 native/read-engine/src/save/mod.rs
232bb1ecf67bcd9eeb9636e93390cb4985f26fec native/read-engine/src/save/proof.rs
ac14d75ebc67a64c56b4e2256928cf0a441fd86c native/read-engine/src/save/txn.rs
5cc198140c41ae8e9ce50fdd1770e8310a801468 native/read-engine/src/source/evidence.rs
99befde30b35ae5160ebd5cd734313d78bc3fef5 src/evermatter/due_state.py
9994acedb24dca2da37e25d5cb68e3c1fee80ba1 src/evermatter/indexes.py
0f11bf5af56d61df6b1962185da07e9454ead3ca src/evermatter/save_protocol.py
c0c33ab62d4a0ef2ceeae8797ccbd36d0d1459d3 src/evermatter/save_route.py
33e67906e640b916f98a8ee3bbbb4f3448aba531 src/evermatter/save_state.py
22756f2adb029e48b6dc2c6a27dafa1f69b8c888 src/evermatter/save_state_notes.py
cc1cffeba25c5cdb7858896f00533c1f1392c5a4 src/evermatter/save_state_rows.py
2fd3e8a661222e464fd06c31222aebf21b6afd8f src/evermatter/save_state_sources.py
fabccd4a55df77fc86cbb6ce305db55c50643321 src/evermatter/semantic_contract.py
2d902044ed84171bf767700558399ebc33b02b95 src/evermatter/vault.py
8a80371986fe7e40fe53a73e1a74bdfea6d37962 src/evermatter/warmup.py
BLOBS_END
tree() { mkdir -p "$T/tree-$1" && git archive HEAD | tar -x -C "$T/tree-$1"; }
tree after && tree before && (cd "$T/tree-before" && GIT_CEILING_DIRECTORIES=$T git apply -R --whitespace=nowarn "$T/speed.patch") || { echo "RED: NO TWO TREES, THE RUN ENDS HERE"; exit 1; }
for side in before after; do
  while read -r blob path; do [ "$(git hash-object "$T/tree-$side/$path")" = "$blob" ] || { echo "NOT THE TREE $side: $path"; exit 1; }; done < "$T/blobs-$side" || exit 1
  echo "THE TREE $side holds all $(wc -l < "$T/blobs-$side") files that the change touches as its commit has them"
done
for side in before after; do
  # A folder of its own: the sources of both trees have the same file times, so in one folder cargo takes the first engine for the second tree too.
  CARGO_TARGET_DIR="$T/target-$side" cargo build --release --locked --manifest-path "$T/tree-$side/native/read-engine/Cargo.toml" > "$T/build-$side.txt" 2>&1 &&
    cp "$T/target-$side/release/evermatter-read" "$T/engine-$side" ||
    { grep -aE -A14 "^(error|warning)" "$T/build-$side.txt" | head -80; tail -5 "$T/build-$side.txt"; echo "RED: NO ENGINE $side, THE RUN ENDS HERE"; exit 1; }
  echo "THE ENGINE $side is built, at ${SECONDS} s: $(sha256sum "$T/engine-$side" | cut -c1-12)"
done
cmp -s "$T/engine-before" "$T/engine-after" && { echo "RED: BOTH ENGINES ARE THE SAME"; exit 1; }
LD_PRELOAD=$(bash native/shared_store_sqlite.sh "$T" 2> "$T/sqlite.txt") || { cat "$T/sqlite.txt"; echo "RED: NO SQLITE"; exit 1; }
export LD_PRELOAD; python -c 'import sqlite3; print("SQLITE", sqlite3.sqlite_version)'
vault() { cd "$T/tree-$1" && EVERMATTER_READ_ENGINE_BINARY="$T/engine-$1" PYTHONPATH="$T/tree-$1/src:$T/tree-$1/benchmarks" python "$T/bench/large.py" "$PAGES" --work "$T/vault-$1" --build open --layout nested > "$T/vault-$1.txt" 2>&1; }
vault before & first=$!; vault after & second=$!; wait $first; one=$?; wait $second; two=$?
[ $one$two = 00 ] || { tail -n 15 "$T"/vault-*.txt; echo "RED: NO VAULT, THE RUN ENDS HERE"; exit 1; }
echo "TWO VAULTS with $PAGES more invented pages stand, at ${SECONDS} s; $(nproc) processors, load $(cut -d' ' -f1 /proc/loadavg)"
PYTHONPATH="$T/tree-after/src:$T/tree-after/benchmarks" timeout -k 30 $((END + 150 - $(date +%s))) python "$T/bench/conduct.py" "$T" "$ROUNDS" "$END"; rc=$?
[ $rc = 0 ] || { tail -n 8 "$T"/side-*.txt; for side in before after; do tail -n 12 "$T/work-$side"/*.log; done; } | cut -c1-300 | tail -c 5000
echo "CONDUCT exit $rc, at ${SECONDS} s, load $(cut -d' ' -f1 /proc/loadavg)"
python - "$T/turns.jsonl" <<'PY'
import json, sys
from collections import defaultdict
told = defaultdict(list)
for line in map(json.loads, open(sys.argv[1])):
    told[line["kind"], line["side"], line["by"]].append(
        [line["number"], *(round(save["times"]["call"], 1) if save["reason"] is None else save["reason"] for save in line.get("saves", ())), line.get("crowding")])
for key, turns in sorted(told.items()):
    print("RAW", *key, "[round, at rest, at once, share of waiting]:", json.dumps(turns, separators=(",", ":")))
PY
cat "$T/result.txt" # last, because some machines keep only the end of a log
exit $rc

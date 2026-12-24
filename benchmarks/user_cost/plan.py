"""The plan: one list of requests that every arm gets.

``python -m user_cost.plan --catalogue store.json --seed 7 --out plan.jsonl [--mix mix.json] [--pace 60]``

The arguments have the shapes of ``benchmarks/read_conformance/public_cases.jsonl``, spelled for the public tools, with
values from the catalogue of the built store. The default mix (every kind alike) and the default pace (60 requests an
hour, in clumps with quiet minutes between) are invented: nobody has measured what a user asks for. The report says so.

No request stands twice in a plan, because the second one would meet a cache. A search is new only with new words: the
same words with another limit would still meet the cache of the query's vector.

The same catalogue, seed and arguments give the same bytes. Each kind draws from its own random stream, so that the
weight of one kind does not change the requests of another.
"""

from __future__ import annotations

import argparse
import itertools
import json
import random
import sys
from collections import Counter
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from typing import Any

READING = ("page_read", "records_query", "search", "recall")
SAVING = ("observation", "note", "edit")
KINDS = READING + SAVING
PHASES = ("warm", "hour", "burst", "saves", "idle")
TOOLS = {
    "page_read": "read_page",
    "records_query": "query_records",
    "search": "search_memory",
    "recall": "recall_context",
    "observation": "add_observation",
    "note": "create_note",
    "edit": "edit_note",
}
#: Invented: every kind as often as every other.
DEFAULT_MIX = dict.fromkeys(KINDS, 1.0)
#: Invented: requests in an hour.
DEFAULT_PACE = 60
WARM_EACH = 3
SAVES_EACH = 20
CALLERS = 4
#: Requests for each caller of the burst, and the time between two of them. All four callers send at the same moment, five
#: times a second, so a fast arm is under load for the whole 60 s as a slow one is, and never has more than four at once.
#: A caller whose answer is late sends the next one when it has it. What is left after 60 s is not sent.
BURST_EACH = 300
BURST_GAP_MS = 200
HOUR_SECONDS = 3_600
#: Recalls under one name of a client. From the eighth recall of a client that saved no recap, Python puts the advice to save
#: one into the reply. When the reply is cut to its size, the advice goes and stays due, and Python keeps every recall of
#: that client from then on. Some are asked again in the warm-up, so there is room below seven.
RECALLS_OF_A_CLIENT = 5
#: The last of the 60 saves is then due before their 120 s end.
SAVE_GAP_MS = 2_000
#: Folders whose pages are kept as they came: a save does not go there.
_ORIGINALS = frozenset({"Sources", "Evidence"})

Arguments = dict[str, Any]


class PlanError(ValueError):
    """The catalogue or the mix cannot give this plan."""


def read_mix(path: Path | None) -> dict[str, float]:
    if path is None:
        return dict(DEFAULT_MIX)
    mix = json.loads(Path(path).read_text(encoding="utf-8"))
    return check_mix(mix)


def check_mix(mix: Any) -> dict[str, float]:
    if not isinstance(mix, Mapping) or set(mix) != set(KINDS):
        raise PlanError(f"a mix gives one weight for each of {', '.join(KINDS)}")
    for kind, weight in mix.items():
        if isinstance(weight, bool) or not isinstance(weight, (int, float)) or not 0 <= weight < float("inf"):
            raise PlanError(f"the weight of {kind} is not a number of 0 or more")
    if not sum(mix.values()):
        raise PlanError("every weight of the mix is 0")
    return {kind: float(mix[kind]) for kind in KINDS}


class Requests:
    """New requests of each kind, from one catalogue. It never gives the same one twice."""

    def __init__(self, catalogue: Mapping[str, Any], seed: int) -> None:
        self._seed = seed
        self._words = sorted(set(catalogue["words"]))
        if len(self._words) < 3:
            raise PlanError("the catalogue has under three words")
        self._collections = catalogue["collections"]
        titles = Counter(page["title"] for page in catalogue["pages"])
        pages = [page for page in catalogue["pages"] if titles[page["title"]] == 1]
        self._random("pages").shuffle(pages)
        # What is read and what is changed are different pages, so that no save changes a later read.
        # An edit changes a sentence of the page. To change the title would be another job: names and links move with it.
        changing = [page for page in pages if page.get("line") and not _ORIGINALS & set(page["path"].split("/"))]
        changing = changing[: max(2, len(changing) // 4)]
        taken = {page["path"] for page in changing}
        self._read = [page for page in pages if page["path"] not in taken]
        # Rust gives an observation on a page that cites a Source back to Python. So observations go to the other pages, or
        # no arm would measure one in Rust.
        self._observed = [page for page in changing if not page.get("cites")][: max(1, len(changing) // 2)]
        observed = {page["path"] for page in self._observed}
        self._edited = [page for page in changing if page["path"] not in observed]
        if not (self._read and self._observed and self._edited):
            raise PlanError("the catalogue has too few pages with a title of their own and a line that can be edited, "
                            "or too few of them that cite no Source")
        self._made: dict[str, Iterator[tuple[Any, Arguments]]] = {
            kind: make() for kind, make in self._makers().items()
        }
        self._seen: dict[str, set[Any]] = {kind: set() for kind in KINDS}

    def _random(self, name: str) -> random.Random:
        return random.Random(f"{self._seed}:{name}")

    def _makers(self) -> dict[str, Callable[[], Iterator[tuple[Any, Arguments]]]]:
        return {
            "page_read": self._page_reads, "records_query": self._records_queries, "search": self._searches,
            "recall": self._recalls, "observation": self._observations, "note": self._notes, "edit": self._edits,
        }

    def take(self, kind: str) -> dict[str, Any]:
        """The next new request of ``kind``."""
        seen = self._seen[kind]
        # A stream may repeat itself by chance. One that gives nothing new for this long has nothing new.
        for key, arguments in itertools.islice(self._made[kind], 10_000):
            if key not in seen:
                client = {"client": f"client-{len(seen) // RECALLS_OF_A_CLIENT + 1}"} if kind == "recall" else {}
                seen.add(key)
                return {"kind": kind, "tool": TOOLS[kind], "arguments": arguments, **client}
        raise PlanError(f"the catalogue has no more than {len(seen)} different requests of the kind {kind}")

    def _page_reads(self) -> Iterator[tuple[Any, Arguments]]:
        shapes: tuple[Callable[[dict[str, str]], Arguments], ...] = (
            lambda page: {"page": page["title"]},
            lambda page: {"page": page["path"]},
            lambda page: {"page": page["title"], "part": "units"},
            lambda page: {"page": page["path"], "part": "units"},
        )
        for turn in range(len(shapes)):
            for place, page in enumerate(self._read):
                arguments = shapes[(place + turn) % len(shapes)](page)
                yield tuple(arguments.values()), arguments

    def _records_queries(self) -> Iterator[tuple[Any, Arguments]]:
        if not self._collections:
            return
        rng = self._random("records_query")
        for turn in itertools.count():
            row = self._collections[turn % len(self._collections)]
            has_word = {"column": row["text"], "op": "icontains", "value": rng.choice(self._words)}
            from_number = {"column": row["number"], "op": "gte", "value": rng.randrange(1, max(2, row["rows"]))}
            limit = rng.randrange(5, 51)
            # The shape turns after each round over the collections, so that every collection meets every shape.
            arguments = (
                {"filters": [has_word], "limit": limit},
                {"filters": [from_number], "options": {"aggregate": f"sum:{row['number']}"}},
                {"filters": [has_word, from_number], "options": {"aggregate": f"sum:{row['number']}"}},
                {"filters": [from_number], "columns": [row["key"], row["number"]], "sort_by": row["number"],
                 "descending": True, "limit": limit},
            )[turn // len(self._collections) % 4]
            arguments = {"collection": row["name"], **arguments}
            yield json.dumps(arguments, sort_keys=True), arguments

    def _searches(self) -> Iterator[tuple[Any, Arguments]]:
        rng = self._random("search")
        single = rng.sample(self._words, len(self._words))
        while True:
            for words in (single.pop(),) if single else (), rng.sample(self._words, 3):
                if words:
                    yield frozenset(words), {"query": " ".join(words)}

    def _recalls(self) -> Iterator[tuple[Any, Arguments]]:
        rng = self._random("recall")
        sentences = (
            "What do we know about the {0} and the {1}?",
            "Which notes say how the {0} goes with the {1}?",
            "I am working on the {0} today, what did we decide about the {1}?",
        )
        while True:
            words = rng.sample(self._words, 2)
            yield frozenset(words), {"turn": rng.choice(sentences).format(*words)}

    def _observations(self) -> Iterator[tuple[Any, Arguments]]:
        rng = self._random("observation")
        for turn in itertools.count(1):
            page = self._observed[(turn - 1) % len(self._observed)]
            one, two, three = rng.sample(self._words, 3)
            text = f"Round {turn} found the {one} beside the {two}, and the {three} was in its place"
            yield turn, {"note": page["title"], "category": "finding", "text": text}

    def _notes(self) -> Iterator[tuple[Any, Arguments]]:
        rng = self._random("note")
        for turn in itertools.count(1):
            words = [rng.choice(self._words) for _ in range(12)]
            title = f"Round {turn} on the {words[0]} and the {words[1]}"
            content = (
                f"The {words[2]} and the {words[3]} were looked at in round {turn}. "
                f"The {words[4]} stood next to the {words[5]}.\n\n## Observations\n\n"
                f"- [finding] The {words[6]} works with the {words[7]} and the {words[8]}\n"
                f"- [decision] The {words[9]} goes before the {words[10]} and the {words[11]}\n"
            )
            yield turn, {"title": title, "content": content,
                         "unlinked_reason": "A note of a measured run that belongs to no other page."}

    def _edits(self) -> Iterator[tuple[Any, Arguments]]:
        rng = self._random("edit")
        for turn in itertools.count(1):
            page = self._edited[(turn - 1) % len(self._edited)]
            old = page["line"]
            # The new text holds the old one, so a second edit of the page finds it as well.
            yield turn, {"note": page["title"], "why": f"Round {turn} looked at it again", "action": "replace_text",
                         "old_text": old, "new_text": f"{old} (round {turn}, with the {rng.choice(self._words)})"}


def shares(mix: Mapping[str, float], count: int) -> dict[str, int]:
    """``count`` requests by weight: whole numbers, the largest remainders first."""
    total = sum(mix.values())
    exact = {kind: count * mix[kind] / total for kind in KINDS}
    whole = {kind: int(exact[kind]) for kind in KINDS}
    rest = sorted(KINDS, key=lambda kind: (whole[kind] - exact[kind], KINDS.index(kind)))
    for kind in rest[: count - sum(whole.values())]:
        whole[kind] += 1
    return whole


def moments(rng: random.Random, count: int, seconds: int = HOUR_SECONDS) -> list[int]:
    """``count`` times in the hour: clumps of two to five, a few seconds apart, and quiet between them."""
    clumps: list[int] = []
    while sum(clumps) < count:
        clumps.append(min(rng.randint(2, 5), count - sum(clumps)))
    times: list[int] = []
    for place, size in enumerate(clumps):
        slot = seconds * 1000 / len(clumps)
        at = place * slot + rng.random() * slot * 0.4
        for _ in range(size):
            times.append(int(at))
            at += rng.uniform(0.2, 1.0) * min(6_000, slot * 0.05)
    return times


def _lines(requests: list[tuple[str, dict[str, Any], int, int]]) -> list[dict[str, Any]]:
    return [
        {"n": n, "phase": phase, **request, "at_ms": at_ms, "caller": caller}
        for n, (phase, request, at_ms, caller) in enumerate(requests, 1)
    ]


def make(
    catalogue: Mapping[str, Any], seed: int, *, mix: Mapping[str, float] | None = None, pace: int = DEFAULT_PACE,
    burst_each: int = BURST_EACH, hour_seconds: int = HOUR_SECONDS,
) -> list[dict[str, Any]]:
    """The plan of a run, in the order of the phases. A kind with the weight 0 is in no phase."""
    mix = check_mix(mix or DEFAULT_MIX)
    if pace < 1 or burst_each < 1 or hour_seconds < 1:
        raise PlanError("the pace, the burst and the seconds of the hour are at least 1")
    source = Requests(catalogue, seed)
    reading, saving = ([kind for kind in kinds if mix[kind]] for kinds in (READING, SAVING))
    out: list[tuple[str, dict[str, Any], int, int]] = []
    for place, kind in enumerate(reading * WARM_EACH):
        out.append(("warm", source.take(kind), place * 1_000, 0))
    rng = random.Random(f"{seed}:hour")
    kinds = [kind for kind, count in shares(mix, pace).items() for _ in range(count)]
    rng.shuffle(kinds)
    for at_ms, kind in zip(moments(rng, pace, hour_seconds), kinds, strict=True):
        out.append(("hour", source.take(kind), at_ms, 0))
    if reading:
        # Every caller goes through the kinds in turn, each from another one.
        for turn in range(burst_each):
            for caller in range(CALLERS):
                out.append(("burst", source.take(reading[(turn + caller) % len(reading)]), turn * BURST_GAP_MS, caller))
    for place, kind in enumerate(saving * SAVES_EACH):
        out.append(("saves", source.take(kind), place * SAVE_GAP_MS, 0))
    return _lines(out)


def for_pairs(
    catalogue: Mapping[str, Any], seed: int, each: int, *, mix: Mapping[str, float] | None = None,
) -> list[dict[str, Any]]:
    """``each`` requests of every kind, the kinds in turn, so that a slow drift of the machine meets all of them alike.

    Nothing here waits for a time: every line stands in the phase ``hour`` at 0.
    """
    mix = check_mix(mix or DEFAULT_MIX)
    if each < 1:
        raise PlanError("a plan for pairs has at least one request of each kind")
    source = Requests(catalogue, seed)
    kinds = [kind for kind in KINDS if mix[kind]]
    return _lines([("hour", source.take(kind), 0, 0) for _ in range(each) for kind in kinds])


def text(plan: list[dict[str, Any]]) -> str:
    return "".join(json.dumps(line, ensure_ascii=False, sort_keys=True) + "\n" for line in plan)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m user_cost.plan", description=__doc__.split("\n")[0])
    parser.add_argument("--catalogue", type=Path, required=True, help="store.json, beside the built vault")
    parser.add_argument("--seed", type=int, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--mix", type=Path, help="a weight for each kind; without it all are alike, which is invented")
    parser.add_argument("--pace", type=int, default=DEFAULT_PACE, help="requests in the hour (invented)")
    parser.add_argument("--hour-seconds", type=int, default=HOUR_SECONDS,
                        help="how long the hour of the runs lasts, for a trial that shortens it with --phase-seconds")
    parser.add_argument("--burst", type=int, default=BURST_EACH, help="requests for each of the four callers")
    parser.add_argument("--for-pairs", type=int, metavar="N", help="N requests of each kind instead of the phases")
    args = parser.parse_args(argv)
    try:
        catalogue = json.loads(args.catalogue.read_text(encoding="utf-8"))
        mix = read_mix(args.mix)
        if args.for_pairs is not None:
            plan = for_pairs(catalogue, args.seed, args.for_pairs, mix=mix)
        else:
            plan = make(catalogue, args.seed, mix=mix, pace=args.pace, burst_each=args.burst,
                        hour_seconds=args.hour_seconds)
        args.out.parent.mkdir(parents=True, exist_ok=True)
        with args.out.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(text(plan))
    except (PlanError, OSError, KeyError, json.JSONDecodeError) as error:
        print(f"no plan: {type(error).__name__}: {error}", file=sys.stderr)
        return 2
    counts = Counter(line["phase"] for line in plan)
    print(f"{len(plan)} requests: " + ", ".join(f"{phase} {counts[phase]}" for phase in PHASES if counts[phase]))
    return 0


if __name__ == "__main__":
    sys.exit(main())

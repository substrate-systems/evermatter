"""The report: what each arm costs, how many cells a node holds, and a decision by rules that were fixed before.

``python -m user_cost.report RUNS... --out DIR --node node.json [--pairs pairs.jsonl] [--encoder-cost encoder.json]
[--mix mix.json] [--shares FILE] [--price X]``

``RUNS`` are folders that hold a ``manifest.jsonl`` and its runs, or single run folders inside one. Every hash of the
manifest is checked first. ``null`` is unknown, and so is every number that needs it. Cells are calculated with exact
fractions; rounding down to whole cells comes last and decides nothing.
"""

from __future__ import annotations

import argparse
import bisect
import hashlib
import json
import math
import re
import statistics
import sys
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Any

from . import pairs as pairs_module
from . import plan

MIB = 1024 * 1024
SECOND = 1_000_000_000
BUSY_NS = 300 * SECOND
#: How far an edge of a phase may lie outside the readings of the processor time.
EDGE_NS = SECOND
DECIDING_NOTES = 3_000
BLOCKS_NEEDED = 3
SMALL_ENCODER = "tiny-1024"
SET_OF = {"cell": "files", "cell-lean": "files", "worker": "store", "worker-lean": "store", "service": "store",
          "mix": "store", "engine": "store"}
#: The name of the folder of a run: block, order and arm.
RUN_NAME = re.compile(rf"\d+-\d+-({'|'.join(SET_OF)})(-again)?")
TWICE = frozenset({"cell", "cell-lean", "worker", "worker-lean"})
HAS_WORKER = frozenset(SET_OF) - {"engine"}
HAS_ENGINE = frozenset({"mix", "engine"})
#: Under this share a kind does not count as served by Rust.
RUST_FROM = Fraction(95, 100)
#: What is compared with what, the second being the base.
COUPLES = (("cell-lean", "cell"), ("worker-lean", "worker"), ("service", "worker"), ("mix", "worker"),
           ("engine", "worker"), ("engine", "worker-lean"))
AWAKE = (Fraction(10, 100), Fraction(30, 100), Fraction(1))
#: What is compared by its replies: an arm, and the one whose replies count as right.
JUDGED = {"mix": "worker", "service": "worker", "worker-lean": "worker", "cell-lean": "cell"}
#: How many replies of each verdict a bundle keeps for each arm, kind and block, with the replies they were held against.
KEPT = {"wrong": 10, "python_differs": 3}
#: What a search or a recall finds while an arm still loads its indexes depends on how far it has come, in Python alone too.
WARMING = ("search", "recall")
#: A page's short id: seven characters of its identity and four of its content's hash.
SHORT_ID = re.compile(r"^([a-z2-7]{7})\.[a-z2-7]{4}$")
#: The hash of a reply is cut to this many digits: it tells two replies apart, and thousands of them leave the machine.
REPLY_HASH = 16
#: Why `requests.jsonl` names nobody for a request of `mix`, as `arms.py` writes it.
SEVERAL = "several_callers"
#: Over this share of the charge the kernel memory that could be taken back must not be in it: the formula then changes.
RECLAIMABLE = Fraction(1, 20)

#: A setting whose value is a secret. The report names it and keeps the value back.
SECRET = re.compile(r"TOKEN|SECRET|PASSWORD|CREDENTIAL|_KEY(_|$)")

Number = int | float | Fraction | None


class ReportError(ValueError):
    """The files do not allow a report."""


# -------------------------------------------------------------------- files


def sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ReportError(f"{path}: {error}") from None


def read_lines(path: Path) -> list[dict[str, Any]]:
    """The lines of a ``.jsonl``. A last line that a broken-off run left unfinished is an error of the file."""
    try:
        with path.open(encoding="utf-8") as stream:
            return [json.loads(line) for line in stream if line.strip()]
    except (OSError, ValueError) as error:
        raise ReportError(f"{path}: {error}") from None


def read_manifest(folder: Path) -> dict[str, dict[str, Any]]:
    """The last word of the manifest on each run: its line of the end, or that of the beginning when it broke off."""
    runs: dict[str, dict[str, Any]] = {}
    for line in read_lines(folder / "manifest.jsonl"):
        name, state = line.get("run"), line.get("state")
        if not isinstance(name, str) or Path(name).name != name or state not in ("began", "ended"):
            raise ReportError(f"{folder / 'manifest.jsonl'}: a line names no run or no state: {line}")
        if name in runs and (state == "began" or runs[name]["state"] == "ended"):
            raise ReportError(f"{folder / 'manifest.jsonl'}: {name} stands there twice")
        runs[name] = line
    if not runs:
        raise ReportError(f"{folder / 'manifest.jsonl'} names no run")
    return runs


def read_bundle(folder: Path) -> dict[str, Any] | None:
    """What a bundle left out on purpose, and its verdicts on the replies. None when the folder never was in a bundle."""
    path = folder / "bundle.json"
    return read_json(path) if path.is_file() else None


def check_run(folder: Path, line: Mapping[str, Any], bundle: Mapping[str, Any] | None) -> dict[str, list[str]]:
    """The files of a run against the hashes of its line, and its replies against those in ``requests.jsonl``.

    The manifest has no line for each reply: ``requests.jsonl`` names the hash of each one, and stands in the manifest.
    """
    found: dict[str, list[str]] = {"missing": [], "changed": [], "left_out": [], "without_hash": []}
    left_out = {} if bundle is None else bundle["left_out"]
    hashes = dict(line.get("files") or {})
    for name, wanted in sorted(hashes.items()):
        path = folder / name
        if not path.is_file():
            found["left_out" if f"{folder.name}/{name}" in left_out else "missing"].append(name)
        elif sha256(path) != wanted:
            found["changed"].append(name)
    try:
        requests = read_lines(folder / "requests.jsonl")
    except ReportError:
        # The line above has named it when it should be there.
        requests = []
    for request in requests:
        if not request.get("reply"):
            continue
        name = f"replies/{request['n']}.json"
        hashes[name] = request["reply"]
        if not (folder / name).is_file():
            if line["state"] == "ended":
                found["missing" if bundle is None else "left_out"].append(name)
        elif len(request["reply"]) < REPLY_HASH or not sha256(folder / name).startswith(request["reply"]):
            found["changed"].append(name)
    if folder.is_dir():
        here = {path.relative_to(folder).as_posix() for path in folder.rglob("*") if path.is_file()}
        found["without_hash"] = sorted(here - set(hashes))
    return found


# ------------------------------------------------------------------- numbers


def exact(value: Number) -> Fraction | None:
    """The number as it stands in the file: 0.1 is a tenth, not the nearest binary fraction."""
    return None if value is None else Fraction(str(value)) if isinstance(value, float) else Fraction(value)


def add(*values: Number) -> Any:
    return None if any(value is None for value in values) else sum(values)  # type: ignore[type-var]


def median(values: Iterable[Number]) -> Any:
    values = list(values)
    return None if not values or None in values else statistics.median(values)


def highest(values: Iterable[Number]) -> Any:
    values = list(values)
    return None if not values or None in values else max(values)  # type: ignore[type-var]


def spread(values: Iterable[Number]) -> dict[str, Any]:
    values = list(values)
    if not values or None in values:
        return {"lowest": None, "median": None, "highest": None, "count": len(values)}
    return {"lowest": min(values), "median": statistics.median(values), "highest": max(values), "count": len(values)}


def ratio(first: Number, second: Number) -> Fraction | None:
    return None if first is None or not second else Fraction(first) / Fraction(second)


# ----------------------------------------------------------------- one run


def _phases(samples: list[dict[str, Any]], run: Mapping[str, Any]) -> tuple[dict[str, Any], int]:
    """The highest reading in each phase. A line stands for each look from ``t`` to ``last``: one, and ``same`` more."""
    phases = {}
    for phase in run["phases"]:
        inside = [line for line in samples if line["t"] <= phase["end"] and line.get("last", line["t"]) >= phase["begin"]]
        phases[phase["name"]] = {name: highest(line.get(name) for line in inside) for name in ("charge", "file", "current")}
        phases[phase["name"]]["seconds"] = (phase["end"] - phase["begin"]) / SECOND
    return phases, sum(1 + line.get("same", 0) for line in samples)


def _sweeps(lines: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """The looks at all processes: a new one begins when a process comes again."""
    sweeps: list[list[dict[str, Any]]] = []
    seen: set[int] = set()
    for line in lines:
        if not sweeps or line["pid"] in seen:
            sweeps.append([])
            seen = set()
        seen.add(line["pid"])
        sweeps[-1].append(line)
    return sweeps


def _processes(lines: list[dict[str, Any]], run: Mapping[str, Any], phases: dict[str, Any]) -> None:
    sweeps = _sweeps(lines)
    for phase in run["phases"]:
        inside = [sweep for sweep in sweeps if phase["begin"] <= sweep[0]["t"] <= phase["end"]]
        private: dict[str, list[Number]] = defaultdict(list)
        for sweep in inside:
            by_role: dict[str, list[Number]] = defaultdict(list)
            for line in sweep:
                by_role[line["role"]].append(line["private"])
            for role, values in by_role.items():
                private[role].append(add(*values))
        # The box at one time, not the sum of the peaks of its processes.
        phases[phase["name"]]["pss"] = highest(add(*(line["pss"] for line in sweep)) for sweep in inside)
        phases[phase["name"]]["private"] = {role: highest(values) for role, values in sorted(private.items())}


def _used(lines: list[dict[str, Any]]) -> Callable[[int], Fraction | None]:
    """The processor time of the box at a time, on the line between two readings."""
    lines = sorted(lines, key=lambda line: line["t"])
    times = [line["t"] for line in lines]

    def at(when: int) -> Fraction | None:
        after = bisect.bisect_left(times, when)
        if after < len(times) and times[after] == when:
            cpu = lines[after]["cpu"]
            return None if cpu is None else Fraction(cpu)
        if after in (0, len(times)):
            nearest = lines[0 if after == 0 else -1] if lines else None
            if nearest is None or abs(nearest["t"] - when) > EDGE_NS or nearest["cpu"] is None:
                return None
            return Fraction(nearest["cpu"])
        low, high = lines[after - 1], lines[after]
        if low["cpu"] is None or high["cpu"] is None:
            return None
        return low["cpu"] + Fraction((high["cpu"] - low["cpu"]) * (when - low["t"]), high["t"] - low["t"])

    return at


def _processor(lines: list[dict[str, Any]], run: Mapping[str, Any], phases: dict[str, Any]) -> dict[str, Any]:
    at = _used(lines)

    def spent(begin: int, end: int) -> Fraction | None:
        first, last = at(begin), at(end)
        return None if first is None or last is None else last - first

    for phase in run["phases"]:
        used = spent(phase["begin"], phase["end"])
        phases[phase["name"]]["cpu_seconds"] = None if used is None else used / SECOND
    hour = next((phase for phase in run["phases"] if phase["name"] == "hour"), None)
    if hour is None or hour["end"] <= hour["begin"]:
        return {"hour": None, "busiest": None}
    used = spent(hour["begin"], hour["end"])
    # The use between two readings is taken as even, so the busiest window begins or ends at a reading.
    edges = {hour["begin"], hour["end"] - BUSY_NS}
    for line in lines:
        edges |= {line["t"], line["t"] - BUSY_NS}
    windows = [spent(edge, edge + BUSY_NS) for edge in edges if hour["begin"] <= edge <= hour["end"] - BUSY_NS]
    busiest = highest(windows)
    return {"hour": None if used is None else used / (hour["end"] - hour["begin"]),
            "busiest": None if busiest is None else busiest / BUSY_NS}


def _shown(switches: Any) -> dict[str, dict[str, str]]:
    return {role: {name: "(kept back)" if SECRET.search(name) else value for name, value in values.items()}
            for role, values in (switches or {}).items()}


def _after(run: Mapping[str, Any], name: str) -> Fraction | None:
    first, last = run.get("started"), run.get(name)
    return None if first is None or last is None else Fraction(last - first, SECOND)


def load_run(folder: Path, line: Mapping[str, Any], check: Mapping[str, list[str]]) -> dict[str, Any]:
    """One run with its own numbers. What a void run does not have is unknown, with the reason beside it."""
    why = list(line.get("why_not") or [])
    own: dict[str, Any] = {}
    if (folder / "run.json").is_file():
        try:
            own = read_json(folder / "run.json")
        except ReportError:
            why.append("run.json cannot be read")
    else:
        why.append("run.json is missing")
    why += [reason for reason in own.get("why_not") or [] if reason not in why]
    if line["state"] != "ended":
        why.append("the run broke off: the manifest has no line of its end")
    elif line.get("switches_same_at_end") is not True:
        why.append("the settings at the end are not those of the beginning")
    if (line.get("valid") is False or own.get("valid") is False) and not why:
        why.append("not valid, and no reason is given")
    for name in ("arm", "block", "order", "again", "commit"):
        if own and own.get(name) != line.get(name):
            raise ReportError(f"{folder}: run.json says {name} {own.get(name)!r}, the manifest {line.get(name)!r}")
    if line["arm"] not in SET_OF:
        raise ReportError(f"{folder}: {line['arm']} is none of the seven arms")
    out: dict[str, Any] = {
        "run": folder.name, "folder": str(folder), "set": SET_OF[line["arm"]],
        **{name: line.get(name) for name in ("arm", "block", "order", "again", "commit", "engine_sha256", "plan_sha256",
                                             "began", "ended", "state")},
        "switches": _shown(line.get("switches")),
        **{name: own.get(name) for name in ("notes", "seed", "mode", "store_sha256", "encoder", "encoder_sha256", "python",
                                            "machine", "limits", "inclusive")},
        # The settings stand in the facts as well, by role.
        "facts": {name: _shown({name: value})[name] if isinstance(value, dict) else value
                  for name, value in (own.get("facts") or {}).items()},
        "vectors": own.get("vectors") or {"held": None, "on_disk": None},
        "processes": sorted({process["role"] for process in own.get("processes") or []}),
        "phases": {}, "looks": None, "gap": None, "charge": None, "peak_phase": None, "cores": {"hour": None, "busiest": None},
        "ready_seconds": _after(own, "ready"), "first_answer_seconds": _after(own, "first_answer"),
        "first_answer_cpu_seconds": None if own.get("cpu_to_first_answer") is None
        else Fraction(own["cpu_to_first_answer"], SECOND),
        "requests": [], "left_out": len(check["left_out"]), "without_hash": check["without_hash"],
        "burst": (own.get("served") or {}).get("burst"), "reclaimable": None,
    }
    files: dict[str, list[dict[str, Any]]] = {}
    for name in ("samples", "processes", "cpu", "requests"):
        try:
            files[name] = read_lines(folder / f"{name}.jsonl")
        except ReportError:
            why.append(f"{name}.jsonl is missing or cannot be read")
    if own.get("phases"):
        if "samples" in files:
            out["phases"], out["looks"] = _phases(files["samples"], own)
            out["gap"] = highest(sample.get("gap", 0) for sample in files["samples"])
            out["charge"] = highest(phase["charge"] for phase in out["phases"].values())
            if out["charge"] is None:
                why.append("a phase has a look without a charge, or no look")
            else:
                out["peak_phase"] = next(name for name, row in out["phases"].items() if row["charge"] == out["charge"])
                # Version 2 of the control groups states the reclaimable part, and the charge leaves it out from the start.
                freed = 0 if own.get("cgroup") == 2 else ((own.get("facts") or {}).get("kernel_reclaimable") or {}).get("bytes")
                out["reclaimable"] = None if freed is None else ratio(max(0, freed), out["charge"])
        for phase in own["phases"]:
            out["phases"].setdefault(phase["name"], {})
        if "processes" in files:
            _processes(files["processes"], own, out["phases"])
        if "cpu" in files:
            out["cores"] = _processor(files["cpu"], own, out["phases"])
    elif own:
        why.append("run.json names no phase")
    out["requests"] = files.get("requests", [])
    if out["burst"] is not None:
        out["burst"] = {**out["burst"], "sent": sum(request["phase"] == "burst" for request in out["requests"])}
    out["valid"], out["why_not"] = not why, why
    return out


# ------------------------------------------------------------- all the runs


def load(paths: Iterable[Path]) -> dict[str, Any]:
    """Every run that is named, after the check of the manifest."""
    given: dict[Path, set[str]] = defaultdict(set)
    for path in map(Path, paths):
        path = path.resolve()
        if (path / "manifest.jsonl").is_file():
            # A recording, a vault or anything else beside the runs is none of them.
            given[path] |= {entry.name for entry in path.iterdir() if entry.is_dir() and RUN_NAME.fullmatch(entry.name)}
        elif path.is_dir() and (path.parent / "manifest.jsonl").is_file():
            given[path.parent].add(path.name)
        else:
            raise ReportError(f"{path} has no manifest.jsonl, neither in it nor beside it")
    problems, checked, manifests = [], [], []
    for folder, names in sorted(given.items()):
        # A recording has its lines in the manifest, for its hashes, and is no run of an arm.
        manifest, bundle = {name: line for name, line in read_manifest(folder).items() if line.get("arm") != "recording"}, (
            read_bundle(folder))
        problems += [f"{folder}: {name} is in the manifest and not among the runs" for name in sorted(set(manifest) - names)]
        problems += [f"{folder}: {name} is among the runs and not in the manifest" for name in sorted(names - set(manifest))]
        for name in sorted(set(manifest) & names):
            check = check_run(folder / name, manifest[name], bundle)
            problems += [f"{folder}: {name}/{file} is {what}" for what in ("missing", "changed") for file in check[what]]
            checked.append((folder / name, manifest[name], check))
        manifests.append({"folder": str(folder), "sha256": sha256(folder / "manifest.jsonl"), "runs": len(manifest),
                          "used": len(names)})
    if not checked:
        problems.append("there is no run")
    if problems:
        raise ReportError("\n".join(problems))
    runs = [load_run(*one) for one in checked]
    _same_everywhere(runs)
    return {"runs": runs, "manifests": manifests}


BUILT = ("engine_sha256", "encoder_sha256", "store_sha256")


def _same_everywhere(runs: list[dict[str, Any]]) -> None:
    """Runs of two commits, sizes, plans or encoders are never mixed."""
    def one(rows: list[dict[str, Any]], name: str, words: str) -> None:
        values = {row[name] for row in rows} - {None}
        if len(values) > 1:
            raise ReportError(f"{words}: {', '.join(map(str, sorted(values)))}")

    one(runs, "commit", "the runs are of more than one commit")
    one(runs, "encoder", "the runs have more than one encoder")
    blocks: dict[tuple[str, str, int], list[dict[str, Any]]] = defaultdict(list)
    for run in runs:
        blocks[str(Path(run["folder"]).parent), run["set"], run["block"]].append(run)
    for (folder, name, block), rows in blocks.items():
        one(rows, "notes", f"{folder}: block {block} of the set {name} has more than one number of notes")
        # Each machine builds these itself, from one commit and one seed, and ids and times go into them. So they are the
        # same inside a block, where arms are compared, and the report names them all.
        for built in BUILT:
            one(rows, built, f"{folder}: block {block} of the set {name} has more than one {built.removesuffix('_sha256')}")
        for run in rows:
            # A run that broke off before it wrote run.json has the size of its block.
            run["notes"] = next((row["notes"] for row in rows if row["notes"] is not None), None)
            if run["notes"] is None:
                run["notes"] = next((row["notes"] for row in runs if row["notes"] is not None), None)
    for size in {run["notes"] for run in runs}:
        rows = [run for run in runs if run["notes"] == size]
        one(rows, "plan_sha256", f"the runs with {size} notes have more than one plan")
        one(rows, "seed", f"the runs with {size} notes have more than one seed")
    places: dict[tuple[Any, ...], str] = {}
    for run in runs:
        place = (run["notes"], run["block"], run["arm"], bool(run["again"]))
        if place in places and run["valid"]:
            raise ReportError(f"{places[place]} and {run['run']} stand in the same place of block {run['block']}")
        places.setdefault(place, run["run"])


# -------------------------------------------------------------------- node

#: The numbers of a node, each with the words of `sources` that say where it comes from.
_NODE = (("memory",), ("cores",), ("disk_cells",), ("shared_weights",), ("job", "memory"), ("job", "cores"),
         ("request", "cores"), ("least", "memory"), ("least", "cores"))

_BYTES = frozenset({"memory", "shared_weights", "job.memory", "least.memory"})


def _outlooks(raw: Mapping[str, Any]) -> tuple[list[dict[str, Any]], list[str]]:
    """Other limits that are printed beside the real ones and decide nothing: a name, a source, and what changes."""
    good, problems = [], []
    for row in raw.get("outlooks") or []:
        change = row.get("change") or {}
        if not row.get("name") or not row.get("source"):
            problems.append("an outlook has no name or no source")
        elif not change or set(change) - {".".join(keys) for keys in _NODE}:
            problems.append(f"the outlook {row['name']} changes no limit of a node")
        else:
            good.append({"name": row["name"], "source": row["source"],
                         "change": {name: exact(value) for name, value in change.items()}})
    return good, problems


def read_node(path: Path) -> dict[str, Any]:
    """The limits of a node. None has a default, and each has its source."""
    raw = read_json(path)
    values, sources, problems = {}, {}, []
    for keys in _NODE:
        name, value = ".".join(keys), raw
        for key in keys:
            value = value.get(key, "absent") if isinstance(value, dict) else "absent"
        source = (raw.get("sources") or {}).get(name) or (raw.get("sources") or {}).get(keys[0])
        if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0):
            problems.append(f"{name} is no number")
        elif not isinstance(source, str) or not source.strip():
            problems.append(f"{name} has no source")
        values[name], sources[name] = value, source
    outlooks, also = _outlooks(raw)
    if problems + also:
        raise ReportError(f"{path}: {'; '.join(problems + also)}")
    return {"values": {name: exact(value) for name, value in values.items()}, "sources": sources, "outlooks": outlooks}


def _per(above: Number, below: Number) -> Fraction | None:
    return None if above is None or below is None or below <= 0 else Fraction(above) / Fraction(below)


def cells(node: Mapping[str, Any], memory: Number, *, job: bool = True) -> dict[str, Any]:
    """Cells for one node: the smallest of three terms, and which one it is.

    When memory ties with another term the other one is named, because less memory would bring no cell.
    """
    limit = node["values"]
    room = None if limit["memory"] is None or limit["shared_weights"] is None else limit["memory"] - limit["shared_weights"]
    held = highest([memory, limit["least.memory"]])
    terms = {
        "processor": _per(limit["cores"], add(limit["request.cores"], limit["job.cores"])),
        "disk": limit["disk_cells"],
        "memory": _per(room, add(held, limit["job.memory"]) if job else held),
    }
    if None in terms.values():
        return {**terms, "cells": None, "term": None}
    term = min(terms, key=lambda name: terms[name])  # type: ignore[arg-type,return-value]
    return {**terms, "cells": terms[term], "term": term}


# ------------------------------------------------------------------- rules


@dataclass(frozen=True)
class Row:
    key: str
    when: str
    answer: str
    #: True, False, or None when a number that it needs is unknown.
    holds: Callable[[Mapping[str, Any]], bool | None]


@dataclass(frozen=True)
class Question:
    key: str
    words: str
    set: str
    first: str
    base: str
    rows: tuple[Row, ...]


def _more(facts: Mapping[str, Any], first: str, base: str, least: Fraction) -> bool | None:
    """Whether ``first`` has at least ``least`` times the cells of ``base``."""
    above, below = facts[first]["cells"], facts[base]["cells"]
    return None if above is None or below is None else above >= least * below


def _not(value: bool | None) -> bool | None:
    return None if value is None else not value


def _both(first: bool | None, second: Callable[[], bool | None]) -> bool | None:
    """And. The second one is not asked when the first one settles it, so what it needs may then be unknown."""
    return first if first is not True else second()


QUARTER_MORE, HALF_MORE, TWOFOLD = Fraction(125, 100), Fraction(150, 100), Fraction(2)

QUESTIONS = (
    Question("1", "Does the full Rust stack use less than Python, and by how much? engine against worker-lean", "store", "engine",
             "worker-lean", (
        Row("a", "the smallest term of worker-lean is processor or disk",
            "stop: less memory brings no cell until that moves",
            lambda f: None if f["base"]["term"] is None else f["base"]["term"] in ("processor", "disk")),
        Row("b", "engine gives under 25% more cells, and also when both are taken without their page vectors",
            "stop: Rust goes on for speed only",
            lambda f: _both(_not(_more(f, "first", "base", QUARTER_MORE)),
                            lambda: _not(_more(f, "first_bare", "base_bare", QUARTER_MORE)))),
        Row("c", "engine gives at least twice the cells, and with the door added at least 50% more",
            "a full stack is worth a design",
            lambda f: _both(_more(f, "first", "base", TWOFOLD), lambda: _more(f, "first_door", "base", HALF_MORE))),
        Row("d", "else", "no full stack: see the parts of Python by size", lambda f: True),
    )),
    Question("2", "Lean Python first? cell-lean against cell", "files", "cell-lean", "cell", (
        Row("yes", "cell-lean gives at least 25% more cells than cell", "yes: lean Python first",
            lambda f: _more(f, "first", "base", QUARTER_MORE)),
        Row("no", "else", "no", lambda f: True),
    )),
    Question("3", "The mix in cells? mix against worker", "store", "mix", "worker", (
        Row("no", "mix gives fewer cells than both runs of worker", "no",
            lambda f: None if f["first"]["cells"] is None or f["base"]["cells"] is None or f["base_twin"]["cells"] is None
            else f["first"]["cells"] < min(f["base"]["cells"], f["base_twin"]["cells"])),
        Row("else", "else", "possible: what it costs in memory stands below", lambda f: True),
    )),
)


def first_row(question: Question, facts: Mapping[str, Any]) -> str | None:
    """The first row that is true. Unknown when an earlier one is unknown."""
    for row in question.rows:
        holds = row.holds(facts)
        if holds is None:
            return None
        if holds:
            return row.key
    raise AssertionError("the last row of a question holds always")


class Costs:
    """The memory of the runs as the rules take it, and the cells that follow."""

    def __init__(self, runs: list[dict[str, Any]], node: Mapping[str, Any], encoder_cost: Mapping[str, Any] | None) -> None:
        self.runs, self.node = runs, node
        kinds = {run["encoder"] for run in runs} - {None}
        if kinds - {"served", SMALL_ENCODER}:
            raise ReportError(f"the encoder is one of served and {SMALL_ENCODER}, and not {', '.join(sorted(kinds))}")
        self.small = kinds == {SMALL_ENCODER}
        self.cost = encoder_cost if self.small else None
        self.places: dict[tuple[int | None, str, int], dict[str, list[dict[str, Any]]]] = defaultdict(
            lambda: defaultdict(list))
        for run in sorted(runs, key=lambda run: (run["block"], run["arm"], bool(run["again"]))):
            self.places[run["notes"], run["set"], run["block"]][run["arm"]].append(run)

    def more(self, arm: str) -> int | None:
        """What the served encoder costs an arm more than the small one that ran."""
        if not self.small:
            return 0
        if self.cost is None:
            return None
        roles = [role for role, arms in (("worker", HAS_WORKER), ("engine", HAS_ENGINE)) if arm in arms]
        return add(*(self.cost[role]["more"] for role in roles))

    def total(self, run: Mapping[str, Any], name: str = "charge") -> int | None:
        return add(run[name], self.more(run["arm"]))

    def bare(self, run: Mapping[str, Any]) -> int | None:
        held = run["vectors"].get("held")
        return add(self.total(run), None if held is None else -held)

    def with_door(self, run: Mapping[str, Any]) -> int | None:
        """The engine and the private memory of the door, from the mix of the same block."""
        mixes = self.places[run["notes"], run["set"], run["block"]].get("mix", [])
        if len(mixes) != 1 or not mixes[0]["valid"]:
            return None
        return add(self.total(run), door_of(mixes[0]))

    def sizes(self, name: str) -> list[int]:
        return sorted({notes for notes, of, _ in self.places if of == name and notes is not None})

    def blocks(self, notes: int, name: str) -> list[int]:
        return sorted({block for size, of, block in self.places if (size, of) == (notes, name)})

    def runs_of(self, notes: int, block: int, arm: str) -> tuple[list[dict[str, Any]], str | None]:
        """The runs of an arm in a block, and what is wrong with them."""
        runs = self.places[notes, SET_OF[arm], block].get(arm, [])
        broken = [run["run"] for run in runs if not run["valid"]]
        if broken:
            return runs, f"{' and '.join(broken)} is not valid"
        wanted = 2 if arm in TWICE else 1
        if len(runs) != wanted:
            return runs, f"{arm} has {len(runs)} of {wanted} runs"
        return runs, None


def door_of(run: Mapping[str, Any]) -> int | None:
    """The highest private memory of the door over the phases."""
    seen = [phase["private"]["door"] for phase in run["phases"].values() if "door" in (phase.get("private") or {})]
    return highest(seen)


def _facts(costs: Costs, question: Question, first: dict[str, Any], base: dict[str, Any], twin: dict[str, Any]
           ) -> dict[str, Any]:
    def of(memory: Number) -> dict[str, Any]:
        return cells(costs.node, memory)

    facts = {"first": of(costs.total(first)), "base": of(costs.total(base)), "base_twin": of(costs.total(twin))}
    if question.key == "1":
        facts |= {"first_bare": of(costs.bare(first)), "base_bare": of(costs.bare(base)),
                  "first_door": of(costs.with_door(first))}
    return facts


def _block_rows(costs: Costs, question: Question, notes: int, block: int) -> dict[str, Any]:
    """The row of a block: that of each comparison in it."""
    firsts, wrong = costs.runs_of(notes, block, question.first)
    bases, also = costs.runs_of(notes, block, question.base)
    out: dict[str, Any] = {"block": block, "row": None, "why": "; ".join(filter(None, (wrong, also))) or None, "each": [],
                           "whole": True}
    if out["why"]:
        return {**out, "whole": False}
    for first in firsts:
        for base in bases:
            twin = next((run for run in bases if run is not base), base)
            facts = _facts(costs, question, first, base, twin)
            out["each"].append({"first": first["run"], "base": base["run"], "row": first_row(question, facts),
                                "ratio": ratio(facts["first"]["cells"], facts["base"]["cells"]),
                                "ratio_by_memory": ratio(facts["first"]["memory"], facts["base"]["memory"]), "facts": facts})
    rows = {each["row"] for each in out["each"]}
    if None in rows:
        out["why"] = "a number that a rule needs is unknown"
        _, lacks = costs.runs_of(notes, block, "mix") if question.key == "1" else ([], None)
        if lacks:
            out |= {"why": f"{out['why']}: {lacks}", "whole": False}
    elif len(rows) > 1:
        out["why"] = f"the twin runs fall into the rows {' and '.join(sorted(rows))}"
    else:
        out["row"] = rows.pop()
    return out


def _in_the_way(question: Question, row: str | None, blocks: list[dict[str, Any]]) -> str | None:
    """What keeps a full Rust stack from twice the cells when its memory alone would give them."""
    each = [one for block in blocks for one in block["each"]]
    if question.key != "1" or row == "c" or len(blocks) < BLOCKS_NEEDED:
        return None
    if not all(one["ratio_by_memory"] is not None and one["ratio_by_memory"] >= TWOFOLD for one in each):
        return None
    terms = {one["facts"]["first"]["term"] for one in each}
    if terms == {"processor"}:
        return ("By memory alone engine gives at least twice the cells of worker-lean. What stands in the way is the "
                "processor request of a cell, not Rust.")
    return None


def decide(costs: Costs, question: Question) -> dict[str, Any]:
    sizes = {notes: [_block_rows(costs, question, notes, block) for block in costs.blocks(notes, question.set)]
             for notes in costs.sizes(question.set)}
    every = sizes.get(DECIDING_NOTES, [])
    # A block with a void run is made again as a whole under a new number. All whole blocks count: nobody chooses.
    here, void = [row for row in every if row["whole"]], [row for row in every if not row["whole"]]
    why: list[str] = []
    remarks = []
    if costs.small and costs.cost is None:
        why.append("the runs have the small encoder, and --encoder-cost is not given")
    if len(here) < BLOCKS_NEEDED:
        why.append(f"{len(here)} whole blocks at {DECIDING_NOTES} notes, and {BLOCKS_NEEDED} are needed")
    (why if len(here) < BLOCKS_NEEDED else remarks).extend(f"block {row['block']} does not count: {row['why']}" for row in void)
    why += [f"block {row['block']}: {row['why']}" for row in here if row["why"]]
    why += [f"{run['run']}: over {_percent(RECLAIMABLE)} of its charge could be taken back, so the formula has to change first"
            for run in costs.runs if run["valid"] and run["set"] == question.set and run["reclaimable"] is not None
            and run["reclaimable"] > RECLAIMABLE]
    rows = {row["row"] for row in here} - {None}
    if len(rows) > 1:
        why.append(f"the blocks fall into the rows {', '.join(sorted(rows))}")
    for notes, blocks in sizes.items():
        # A smaller vault is shown and undoes nothing: the rules name only the larger one.
        if notes <= DECIDING_NOTES:
            continue
        others = {each["row"] for block in blocks for each in block["each"]} - {None} - rows
        if len(rows) == 1 and others:
            why.append(f"at {notes} notes the row is {', '.join(sorted(others))}, at {DECIDING_NOTES} notes {min(rows)}")
        remarks += [f"block {row['block']} at {notes} notes says nothing: {row['why']}" for row in blocks if not row["whole"]]
    row = None if why else rows.pop()
    return {
        "question": question.key, "words": question.words, "row": row, "why_undecided": why, "remarks": remarks,
        "in_the_way": _in_the_way(question, row, here),
        "answer": next((entry.answer for entry in question.rows if entry.key == row), "undecided"),
        "rules": [{"row": entry.key, "when": entry.when, "answer": entry.answer} for entry in question.rows],
        "sizes": {str(notes): blocks for notes, blocks in sizes.items()},
    }


# ------------------------------------------------------ requests and replies


def served(runs: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """The share that Rust served, by kind: over all runs of an arm, and in its lowest run. Of the requests of the burst that
    nobody could be named for, `_burst_words` shows the sum."""
    out: dict[str, Any] = {}
    for run in runs:
        if run["arm"] not in HAS_ENGINE or not run["valid"]:
            continue
        counts: dict[str, list[int]] = defaultdict(lambda: [0, 0])
        for request in run["requests"]:
            if request["by"] is None and request["why"] == SEVERAL:
                continue
            counts[request["kind"]][0] += request["by"] == "rust"
            counts[request["kind"]][1] += 1
        for kind, (rust, every) in counts.items():
            row = out.setdefault(run["arm"], {}).setdefault(kind, {"rust": 0, "all": 0, "lowest": Fraction(1)})
            row["rust"] += rust
            row["all"] += every
            row["lowest"] = min(row["lowest"], Fraction(rust, every))
    for kinds in out.values():
        for row in kinds.values():
            row["share"] = Fraction(row["rust"], row["all"])
            row["is_rust"] = row["lowest"] >= RUST_FROM
    return out


def _reply(run: Mapping[str, Any], n: int) -> Any:
    try:
        return read_json(Path(run["folder"]) / "replies" / f"{n}.json")
    except ReportError:
        return None


def _differs(python: Any, other: Any) -> set[str]:
    """The classes of difference that forbid a switch, as the scoreboard of the reads judges them. A class is a path in the
    reply, or one of the two for the whole: a page that Python does not name, and a statement that changed."""
    from evermatter.reply_judge import blocks, classify

    found = classify({"reply": python, "intents": {}}, {"reply": other, "intents": {}})
    return {diff.cls for diff in found if blocks(diff.cls)}


def judge_replies(runs: Iterable[dict[str, Any]]) -> tuple[dict[str, Any], set[str]]:
    """The replies of the runs of one folder, by arm and kind, and the names of the files that a bundle keeps.

    A difference is not the arm's when the two runs of the base differ for the same request at the same place of the reply.
    Those are counted apart, and too many of them leave the kind unknown. To name a page that the base does not name is
    never excused. A reply is wrong when it is so against every run of the base in its block.
    """
    out: dict[str, Any] = {}
    keep: set[str] = set()
    blocks: dict[tuple[str, int], list[dict[str, Any]]] = defaultdict(list)
    for run in runs:
        if run["valid"]:
            blocks[run["set"], run["block"]].append(run)
    for (_, block), rows in sorted(blocks.items()):
        for run in rows:
            bases = [other for other in rows if other["arm"] == JUDGED.get(run["arm"])]
            by_n = [{request["n"]: request for request in base["requests"]} for base in bases]
            kept: dict[tuple[str, str], int] = defaultdict(int)
            for request in run["requests"] if bases else ():
                row = out.setdefault(run["arm"], {}).setdefault(request["kind"], {
                    "compared": 0, "same": 0, "python_differs": 0, "wrong": 0, "not_compared": 0, "examples": []})
                pairs = [(base, seen[request["n"]]) for base, seen in zip(bases, by_n, strict=True) if request["n"] in seen]
                if request["phase"] == "warm" and request["kind"] in WARMING:
                    pairs = []
                verdict, classes = _judge(run, request, pairs)
                row[verdict] += 1
                row["compared"] += verdict != "not_compared"
                if verdict == "wrong" and len(row["examples"]) < 5:
                    row["examples"].append({"block": block, "n": request["n"], "classes": sorted(classes)})
                place = verdict, request["kind"]
                if kept[place] < KEPT.get(verdict, 0):
                    kept[place] += 1
                    keep |= {f"{one['run']}/replies/{request['n']}.json" for one in (run, *(base for base, _ in pairs))}
    return out, keep


def wrong_replies(runs: Iterable[dict[str, Any]]) -> tuple[dict[str, Any], list[str]]:
    """The verdicts of every folder together. A bundle has its own: they were found where all the replies were."""
    out: dict[str, Any] = {}
    unknown = []
    folders: dict[Path, list[dict[str, Any]]] = defaultdict(list)
    for run in runs:
        folders[Path(run["folder"]).parent].append(run)
    for folder, rows in sorted(folders.items()):
        bundle = read_bundle(folder)
        judged = judge_replies(rows)[0] if bundle is None else bundle["judged"]
        if judged is None:
            unknown.append(f"{folder}: {bundle['not_judged']}" if bundle else str(folder))
            continue
        for arm, kinds in judged.items():
            for kind, row in kinds.items():
                into = out.setdefault(arm, {}).setdefault(kind, {**dict.fromkeys(row, 0), "examples": []})
                for name, value in row.items():
                    into[name] += value
                into["examples"] = into["examples"][:5]
    return out, unknown


def _of_a_save(reply: Any) -> Any:
    """A reply to a save without the hash of the page. The page holds the second in which it was saved, so two right runs
    never have the same one. A short id ends with four characters of it; the seven before them name the page and stay."""
    if not isinstance(reply, dict):
        return reply
    told = {name: value for name, value in reply.items() if name != "after_hash"}
    if isinstance(told.get("id"), str):
        told["id"] = SHORT_ID.sub(r"\1", told["id"])
    if isinstance(told.get("result"), dict):
        told["result"] = _of_a_save(told["result"])
    return told


def _judge(run: Mapping[str, Any], request: Mapping[str, Any], pairs: list[tuple[dict[str, Any], dict[str, Any]]]
           ) -> tuple[str, set[str]]:
    from evermatter.reply_judge import GOVERNANCE

    if not pairs:
        return "not_compared", set()
    if any(request["status"] == other["status"] and request["reply"] == other["reply"] is not None for _, other in pairs):
        return "same", set()
    if all(request["status"] != other["status"] for _, other in pairs):
        return "wrong", {f"status {request['status']}, and {pairs[0][1]['status']} from the base"}
    replies = [(other["reply"], _reply(base, request["n"])) for base, other in pairs if other["status"] == request["status"]]
    mine = _reply(run, request["n"])
    if mine is None or any(reply is None for _, reply in replies):
        return "not_compared", set()
    if request.get("kind") in plan.SAVING:
        mine, replies = _of_a_save(mine), [(name, _of_a_save(reply)) for name, reply in replies]
    found = [_differs(reply, mine) for _, reply in replies]
    if not all(found):
        return "same", set()
    noise: set[str] = set()
    if len(replies) == 2 and replies[0][0] != replies[1][0]:
        noise = (_differs(replies[0][1], replies[1][1]) | _differs(replies[1][1], replies[0][1])) - {GOVERNANCE}
    if any(classes <= noise for classes in found):
        return "python_differs", set()
    return "wrong", set.union(*found) - noise


def reply_verdict(row: Mapping[str, Any]) -> str:
    """Whether a kind counts: out with one wrong reply, unknown when over 5% could not be told apart from Python's noise."""
    if row["wrong"]:
        return "out"
    if not row["compared"] or row["python_differs"] > (1 - RUST_FROM) * row["compared"]:
        return "unknown"
    return "in"


# --------------------------------------------------------------- processor


def processor(lines: list[dict[str, Any]], mix: Mapping[str, float], rust: Mapping[str, Any], wrong: Mapping[str, Any]
              ) -> list[dict[str, Any]]:
    """Each couple of arms: the result for each kind, and the seconds for 1,000 requests of the mix."""
    couples: dict[tuple[str, ...], list[dict[str, Any]]] = defaultdict(list)
    for line in lines:
        couples[tuple(line["arms"])].append(line)
    out = []
    weight = sum(exact(value) for value in mix.values())  # type: ignore[misc]
    for arms, rows in couples.items():
        kinds = pairs_module.summary(rows)
        for kind, row in kinds.items():
            row["not_rust"] = _not_rust(arms, kind, row, rust, wrong)
        per_thousand = []
        for side in (0, 1):
            parts = [None if kind not in kinds or kinds[kind]["mean"][side] is None
                     else exact(share) / weight * 1_000 * exact(kinds[kind]["mean"][side]) / SECOND  # type: ignore[operator]
                     for kind, share in mix.items() if share]
            per_thousand.append(add(*parts))
        out.append({"arms": list(arms), "kinds": kinds, "seconds_for_1000": per_thousand})
    return out


def _not_rust(arms: tuple[str, ...], kind: str, row: Mapping[str, Any], rust: Mapping[str, Any], wrong: Mapping[str, Any]
              ) -> list[str]:
    """Why the number of a kind is not one of Rust, for a couple that has an arm with the engine."""
    why = []
    for side, name in enumerate(arms):
        arm = name.removesuffix("-again")
        if arm not in HAS_ENGINE:
            continue
        if row["rust"][side] < RUST_FROM:
            why.append(f"Rust served {float(row['rust'][side]):.1%} of the pairs")
        there = rust.get(arm, {}).get(kind)
        if there is not None and not there["is_rust"]:
            why.append(f"Rust served {float(there['lowest']):.1%} in a run")
        there = wrong.get(arm, {}).get(kind, {})
        if there.get("wrong"):
            why.append(f"{there['wrong']} wrong replies")
        elif there and reply_verdict(there) == "unknown":
            why.append(f"{there['python_differs']} of {there['compared']} replies differ where two runs of Python differ too")
    return why


# ----------------------------------------------------------------- the rest


def latency(runs: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """How long a caller waited, in nanoseconds, by arm and kind: an arm that is lean and slow has not won. The middle one of
    the hour, and of the burst the time under which 95 of 100 answers lay. Only what was answered counts.

    The replayer brings the store to the state of each request before it asks, so the arm ``engine`` has its own times."""
    seen: dict[tuple[str, str, str], list[int]] = defaultdict(list)
    for run in runs:
        own = (run.get("facts") or {}).get("engine_ns") if run["arm"] == "engine" else None
        for request in run["requests"]:
            if request["status"] != "ok":
                continue
            wait = request["end"] - request["begin"] if own is None else own.get(str(request["n"]))
            if wait is not None:
                seen[run["arm"], request["kind"], request["phase"]].append(wait)
    out: dict[str, Any] = {}
    for arm, kind, phase in seen:
        if phase in ("hour", "burst", "saves"):
            waits = sorted(seen[arm, kind, phase])
            out.setdefault(arm, {}).setdefault(kind, {})[phase] = {
                "count": len(waits), "middle": statistics.median_low(waits), "p95": waits[math.ceil(len(waits) * 0.95) - 1]}
    return out


def on_demand(costs: Costs, notes: int) -> dict[str, Any]:
    """Python asleep but for the share of the cells that is awake. Calculated, never measured."""
    memory = {arm: median(costs.total(run) for run in costs.runs if run["arm"] == arm and run["notes"] == notes
                          and run["valid"]) for arm in ("engine", "worker-lean")}
    limit = costs.node["values"]
    room = None if limit["memory"] is None or limit["shared_weights"] is None else limit["memory"] - limit["shared_weights"]
    rows = []
    for awake in AWAKE:
        python = None if memory["worker-lean"] is None else awake * memory["worker-lean"]
        with_engine = add(memory["engine"], python, limit["job.memory"])
        rows.append({"awake": awake, "with_engine": _per(room, with_engine),
                     "python_alone": _per(room, add(python, limit["job.memory"]))})
    return {"engine": memory["engine"], "worker_lean": memory["worker-lean"], "rows": rows}


def python_parts(shares: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The parts of Python's memory from ``scripts/cell_memory_profile.py``, the largest first.

    They are parts of the anonymous memory after the first save. The tracer's own memory is in none of them.
    """
    points = {point["name"]: point for point in shares["cell"]["points"]}
    if "import" not in points or "first_governed_write" not in points:
        raise ReportError("the report of cell_memory_profile.py has no point import or first_governed_write")
    begin, end = points["import"], points["first_governed_write"]

    def grown(read: Callable[[Mapping[str, Any]], Number]) -> Any:
        first, last = read(begin), read(end)
        return None if first is None or last is None else last - first

    base = (begin.get("smaps_rollup") or {}).get("anonymous_bytes")
    imports = None if base is None else base - begin["tracemalloc"]["overhead_bytes"]
    encoder = end["derived"]["model_native_bytes"]
    parts = [
        ("interpreter and imports", None, imports, "stays as long as Python runs"),
        ("encoder", encoder, encoder, "needs a change of code: no setting unloads it under service-v1"),
        ("objects made since the start: caches, indexes, state",
         *[grown(lambda point: point["tracemalloc"]["current_bytes"])] * 2, "caches and indexes can be made smaller"),
        ("kept by the allocator, and other native heaps",
         *[grown(lambda point: point["derived"]["unreturned_allocator_bytes"])] * 2, "a trim gives part of it back"),
    ]
    rows = [{"part": part, "frees_now": now, "frees_when_gone": gone, "remark": remark,
             "never_now": part == "interpreter and imports"} for part, now, gone, remark in parts]
    return sorted(rows, key=lambda row: -(row["frees_when_gone"] or 0))


def _burst(costs: Costs) -> list[str]:
    """Runs whose burst was over before the 60 s, because the plan had no more requests."""
    return [f"{run['run']}: {run['phases']['burst']['seconds']:.0f} s" for run in costs.runs
            if run["valid"] and run["phases"].get("burst", {}).get("seconds", 60) < 59]


def make(loaded: Mapping[str, Any], node: Mapping[str, Any], pair_lines: list[dict[str, Any]], *,
         encoder_cost: Mapping[str, Any] | None = None, mix: Mapping[str, float] | None = None,
         shares: Mapping[str, Any] | None = None, price: float | None = None) -> dict[str, Any]:
    from .replay import OMITTED

    runs = loaded["runs"]
    if encoder_cost is not None and not all("more" in encoder_cost.get(role, {}) for role in ("worker", "engine")):
        raise ReportError("the file of --encoder-cost has no `more` for worker and engine")
    costs = Costs(runs, node, encoder_cost)
    rust, (wrong, not_judged) = served(runs), wrong_replies(runs)
    invented, mix = mix is None, plan.check_mix(plan.DEFAULT_MIX if mix is None else mix)
    out: dict[str, Any] = {
        "form": 1, "manifests": loaded["manifests"], "node": node, "small_encoder": costs.small,
        "encoder_cost": encoder_cost, "encoder_cost_used": costs.cost is not None,
        "commit": next((run["commit"] for run in runs if run["commit"]), None),
        "encoder": next((run["encoder"] for run in runs if run["encoder"]), None),
        "built": {name: sorted({run[name] for run in runs} - {None}) for name in BUILT},
        "mix": mix, "mix_invented": invented, "price": price, "served": rust, "wrong_replies": wrong,
        "replies_not_judged": not_judged,
        "processor": processor(pair_lines, mix, rust, wrong), "engine_leaves_out": [row["what"] for row in OMITTED],
        "parts_of_python": None if shares is None else python_parts(shares), "short_bursts": _burst(costs),
        "decisions": [decide(costs, question) for question in QUESTIONS], "sizes": {}, "runs": [],
    }
    for run in runs:
        row = {name: value for name, value in run.items() if name not in ("requests", "folder")}
        row["more"], row["sum"] = costs.more(run["arm"]), costs.total(run)
        row["cells"] = cells(node, row["sum"])
        out["runs"].append(row)
    for notes in sorted({run["notes"] for run in runs if run["notes"] is not None}):
        out["sizes"][str(notes)] = _of_size(costs, notes, price)
    couples = out["sizes"].get(str(DECIDING_NOTES), {}).get("couples", [])
    for decision in out["decisions"]:
        asked = decision["question"] == "3" and decision["row"] == "else"
        decision["costs"] = next((row["memory"] for row in couples if asked and (row["first"], row["base"]) == ("mix", "worker")),
                                 None)
    return out


def _of_size(costs: Costs, notes: int, price: float | None) -> dict[str, Any]:
    good = [run for run in costs.runs if run["notes"] == notes and run["valid"]]
    arms = {}
    for arm in SET_OF:
        rows = [run for run in good if run["arm"] == arm]
        if not rows:
            continue
        total = median(costs.total(run) for run in rows)
        found = cells(costs.node, total)
        arms[arm] = {
            "runs": len(rows), "charge": median(run["charge"] for run in rows), "sum": total,
            "peak_phases": sorted({run["peak_phase"] for run in rows}), "cells": found,
            "whole_cells": None if found["cells"] is None else math.floor(found["cells"]),
            "memory_term_without_job": cells(costs.node, total, job=False)["memory"],
            "outlooks": {row["name"]: cells({"values": {**costs.node["values"], **row["change"]}}, total)
                         for row in costs.node.get("outlooks", [])},
            "memory_term_inclusive": cells(costs.node, median(costs.total(run, "inclusive") for run in rows))["memory"],
            "cores_hour": median(run["cores"]["hour"] for run in rows),
            "cores_busiest": median(run["cores"]["busiest"] for run in rows),
            "price_of_a_cell": None if price is None or not found["cells"] else exact(price) / found["cells"],
        }
    gaps, engines, couples = [], [], []
    for name in ("files", "store"):
        for block in costs.blocks(notes, name):
            for arm in sorted(TWICE):
                runs, wrong = costs.runs_of(notes, block, arm) if SET_OF[arm] == name else ([], "")
                if len(runs) == 2 and not wrong:
                    first, again = (costs.total(run) for run in runs)
                    apart = None if first is None or again is None else abs(first - again)
                    gaps.append({"block": block, "arm": arm, "gap": apart,
                                 "share": ratio(apart, None if apart is None else min(first, again))})
            if name == "store":
                for run in costs.runs_of(notes, block, "engine")[0]:
                    if run["valid"]:
                        engines.append({"block": block, "alone": costs.total(run), "without_vectors": costs.bare(run),
                                        "with_door": costs.with_door(run)})
    for first, base in COUPLES:
        memory, many = [], []
        for block in costs.blocks(notes, SET_OF[first]):
            firsts, bases = costs.runs_of(notes, block, first), costs.runs_of(notes, block, base)
            if firsts[1] or bases[1]:
                continue
            for one in firsts[0]:
                for other in bases[0]:
                    totals = costs.total(one), costs.total(other)
                    memory.append(None if None in totals else totals[0] - totals[1])
                    many.append(ratio(*(cells(costs.node, total)["cells"] for total in totals)))
        if memory:
            couples.append({"first": first, "base": base, "memory": spread(memory), "cells": spread(many)})
    return {
        "arms": arms, "twins": gaps, "couples": couples, "on_demand": on_demand(costs, notes),
        "latency": latency(good),
        "engine": {"blocks": engines, **{name: median(row[name] for row in engines)
                                         for name in ("alone", "without_vectors", "with_door")}},
    }


# --------------------------------------------------------------------- words


def _mib(value: Number, mark: str = "") -> str:
    return "unknown" if value is None else f"{float(value) / MIB:,.1f}{mark}"


def _num(value: Number, digits: int = 2) -> str:
    return "unknown" if value is None else f"{float(value):,.{digits}f}"


def _percent(value: Number) -> str:
    return "unknown" if value is None else f"{float(value):.1%}"


def _table(head: list[str], rows: Iterable[Iterable[Any]]) -> list[str]:
    def line(cells_: Iterable[Any]) -> str:
        return "| " + " | ".join(str(cell).replace("|", "\\|") for cell in cells_) + " |"

    return [line(head), line("---" for _ in head), *map(line, rows), ""]


def _facts_words(run: Mapping[str, Any]) -> str:
    switches = "; ".join(
        f"{role}: {', '.join(f'{name}={value}' for name, value in sorted(values.items()) if name.startswith(('EVERMATTER_', 'MALLOC_')))}"
        for role, values in sorted((run["switches"] or {}).items()))
    return switches or "none given"


def render(found: Mapping[str, Any]) -> str:
    """The report in words. Every number in it stands in ``report.json`` too."""
    small = found["small_encoder"]
    mark = " (sum)" if found["encoder_cost_used"] else ""
    node, runs = found["node"], found["runs"]
    out = ["# What one user costs", ""]
    out += [f"- {row['folder']}: the manifest names {row['runs']} runs, and {row['used']} are used here. Every hash is right."
            f" Manifest {row['sha256'][:16]}." for row in found["manifests"]]
    out += [
        f"- Commit {found['commit']}, encoder {found['encoder']}.",
        "- Built on each machine from that commit and one seed, and the same inside a block: " + "; ".join(
            f"{name.removesuffix('_sha256')} {', '.join(value[:16] for value in values) or 'none'}"
            for name, values in found["built"].items()) + ".",
        "- Memory is `charge`: anonymous, shared and kernel memory without what the kernel can reclaim. MiB everywhere.",
        "- Every median here is over runs, and every ratio of processor time is the ratio of the means.",
    ]
    if found["mix_invented"]:
        out.append("- The mix (every kind alike) and the pace of the hour are invented. Nobody measured what a user asks for.")
    else:
        out.append(f"- The mix is given: {found['mix']}. The pace of the hour is invented.")
    if small and not found["encoder_cost_used"]:
        out.append("- **The runs have the small encoder and `--encoder-cost` is not given: no question can be decided.**")
    elif small:
        more = {role: _mib(found["encoder_cost"][role]["more"]) for role in ("worker", "engine")}
        out.append(f"- The runs have the small encoder. The served one costs {more['worker']} MiB more in the worker and "
                   f"{more['engine']} MiB more in the engine. A total with that added is marked (sum); the rules use the sum.")
    unread = [run["run"] for run in runs if run["valid"] and run["reclaimable"] is None]
    if unread:
        out.append("- How much of the charge the kernel could take back is unknown, so its limit of "
                   f"{_percent(RECLAIMABLE)} is not checked, in: {', '.join(unread)}.")
    if found["short_bursts"]:
        out.append(f"- The burst ran out of requests before 60 s in: {', '.join(found['short_bursts'])}.")
    out += ["", "## Decisions", ""]
    for decision in found["decisions"]:
        out += [f"### {decision['question']}. {decision['words']}", ""]
        out.append(f"**{decision['answer']}**" + (f" (row {decision['row']})" if decision["row"] else ""))
        out += [f"- undecided: {why}" for why in decision["why_undecided"]]
        out += [f"- {remark}" for remark in filter(None, [decision["in_the_way"], *decision["remarks"]])]
        if decision["costs"] is not None:
            low, middle, high = (_mib(decision["costs"][name], mark) for name in ("lowest", "median", "highest"))
            out.append(f"- The mix costs {middle} MiB more than worker, from {low} to {high} over blocks and twins.")
        out += _table(["row", "holds when", "answer"], [[row["row"], row["when"], row["answer"]] for row in decision["rules"]])
        rows = []
        for notes, blocks in decision["sizes"].items():
            for block in blocks:
                each = [f"{one['first']} / {one['base']}: row {one['row'] or 'unknown'}, "
                        f"{_num(one['ratio'], 3)} times the cells" for one in block["each"]]
                rows.append([notes, block["block"], block["row"] or "none", block["why"] or "", "<br>".join(each)])
        out += _table(["notes", "block", "row", "why none", "each comparison"], rows)
    out += ["## The node", ""]
    out += _table(["limit", "value", "source"], [
        [name, "unknown" if value is None else f"{_mib(value)} MiB" if name in _BYTES else f"{float(value):g}",
         node["sources"][name]]
        for name, value in node["values"].items()])
    out += [
        "Cells = the smallest of: memory, (node memory - shared weights) / (the larger of the charge and the least request + "
        "the memory of one backup job); processor, cores / (the request of a cell + that of one backup job); disk, its number.",
    ]
    for notes, size in found["sizes"].items():
        out += _size_words(notes, size, found, mark)
    out += _run_words(runs, mark)
    out += _request_words(found)
    if found["parts_of_python"] is not None:
        out += ["## The parts of Python", "", "From `scripts/cell_memory_profile.py`. No total stands here, because its "
                "tracer adds memory."]
        out += _table(["part", "frees now", "frees when Python is gone", "remark"], [
            [row["part"], "-" if row["never_now"] else _mib(row["frees_now"]), _mib(row["frees_when_gone"]), row["remark"]]
            for row in found["parts_of_python"]])
    else:
        out += ["## The parts of Python", "", "Not given: `--shares` takes a report of `scripts/cell_memory_profile.py`. The "
                "private memory by role stands above.", ""]
    out += ["## Not in any arm", "",
            "- Encoder unloaded when idle: a change of code, because no setting unloads it under `service-v1`. Its size is "
            f"the memory of the encoder ({_encoder_words(found)}), and the lean arms get no credit for it.", ""]
    void = [run for run in runs if not run["valid"]]
    out += ["## Runs that are not valid", ""]
    out += [f"- {run['run']}: {'; '.join(run['why_not'])}" for run in void] or ["None."]
    return "\n".join(out) + "\n"


def _encoder_words(found: Mapping[str, Any]) -> str:
    parts = found["parts_of_python"] or []
    size = next((row["frees_when_gone"] for row in parts if row["part"] == "encoder"), None)
    return "unknown without --shares" if size is None else f"{_mib(size)} MiB"


def _size_words(notes: str, size: Mapping[str, Any], found: Mapping[str, Any], mark: str) -> list[str]:
    out = ["", f"## {notes} notes", "", "### Cells for one node, from the median of the runs"]
    head = ["arm", "runs", "charge", "charge that counts", "peak in", "memory term", "processor term", "disk term",
            "smallest", "which", "whole cells"]
    if found["price"] is not None:
        head.append("price of a cell")
    rows = []
    for arm, row in size["arms"].items():
        terms = row["cells"]
        rows.append([arm, row["runs"], _mib(row["charge"]), _mib(row["sum"], mark), ", ".join(map(str, row["peak_phases"])),
                     *(_num(terms[name]) for name in ("memory", "processor", "disk", "cells")), terms["term"] or "unknown",
                     "unknown" if row["whole_cells"] is None else row["whole_cells"],
                     *([_num(row["price_of_a_cell"])] if found["price"] is not None else [])])
    out += _table(head, rows)
    out += ["Beside it, and never for a decision:"]
    out += _table(["arm", "memory term", "without the backup job", "from the inclusive peak", "cores, mean of the hour",
                   "cores, busiest five minutes"], [
        [arm, _num(row["cells"]["memory"]), _num(row["memory_term_without_job"]), _num(row["memory_term_inclusive"]),
         _num(row["cores_hour"], 4), _num(row["cores_busiest"], 4)] for arm, row in size["arms"].items()])
    outlooks = found["node"].get("outlooks", [])
    if outlooks:
        out += ["Cells with other limits of the node, and never for a decision either: "
                + "; ".join(f"{row['name']} ({row['source']})" for row in outlooks) + "."]
        out += _table(["arm", *(name for row in outlooks for name in (row["name"], "which"))], [
            [arm, *(value for look in row["outlooks"].values() for value in (_num(look["cells"]), look["term"] or "unknown"))]
            for arm, row in size["arms"].items()])
    out += ["### Two arms, inside a block, with each twin", ""]
    out += _table(["first / base", "comparisons", "memory lowest", "median", "highest", "cells lowest", "median", "highest"], [
        [f"{row['first']} / {row['base']}", row["memory"]["count"],
         *(_mib(row["memory"][name], mark) for name in ("lowest", "median", "highest")),
         *(_num(row["cells"][name], 3) for name in ("lowest", "median", "highest"))] for row in size["couples"]])
    out += ["### The gap between twin runs", ""]
    out += _table(["block", "arm", "gap", "of the smaller"],
                  [[row["block"], row["arm"], _mib(row["gap"]), _percent(row["share"])] for row in size["twins"]])
    engine = size["engine"]
    out += ["### The engine, three times", ""]
    out += _table(["block", "alone", "without its page vectors", "with the door of the mix"], [
        *([row["block"], *(_mib(row[name], mark) for name in ("alone", "without_vectors", "with_door"))]
          for row in engine["blocks"]),
        ["median", *(_mib(engine[name], mark) for name in ("alone", "without_vectors", "with_door"))]])
    out += ["What the engine leaves out:", "", *(f"- {what}" for what in found["engine_leaves_out"]), "",
            "The last number is no upper limit: publishing, the file watcher and upkeep are in none of the three.", ""]
    def ms(row: Mapping[str, Any] | None, name: str) -> str:
        return "none" if row is None else _num(Fraction(row[name], 1_000_000), 1)

    out += ["### How long a caller waited, ms", ""]
    out += _table(["arm", "kind", "answers in the hour", "middle one of the hour", "95 of 100 in the burst",
                   "95 of 100 in the saves"], [
        [arm, kind, phases.get("hour", {}).get("count", 0), ms(phases.get("hour"), "middle"), ms(phases.get("burst"), "p95"),
         ms(phases.get("saves"), "p95")]
        for arm, kinds in sorted(size["latency"].items()) for kind, phases in sorted(kinds.items())])
    out += ["The replayer asks the engine directly, so the waits of `engine` leave out the door, the protocol and sign-in.", ""]
    demand = size["on_demand"]
    out += ["### On demand, calculated", ""]
    out += _table(["awake at once", "the engine always there, Python on demand", "Python on demand, no Rust"], [
        [_percent(row["awake"]), _num(row["with_engine"]), _num(row["python_alone"])] for row in demand["rows"]])
    out += [f"Cells by memory alone: the engine {_mib(demand['engine'], mark)}, worker-lean {_mib(demand['worker_lean'], mark)} "
            "times the share awake, and one backup job. This decides nothing. The front that would wake a cell was not "
            "measured, and the real share is not known. Today a stopped cell still takes its place in the admission count, so "
            "this needs a new rule there.", ""]
    return out


def _run_words(runs: list[dict[str, Any]], mark: str) -> list[str]:
    out = ["## Every run", "", "The order stands beside each run: the first of a block is not better or worse for being first."]
    out += _table(["run", "notes", "order", "charge", "charge that counts", "peak in", "inclusive", "vectors held",
                   "vectors on disk", "s to ready", "s to first answer", "processor s to it", "idle hour, processor s",
                   "looks", "longest gap, s", "could be taken back", "valid"], [
        [run["run"], run["notes"], run["order"], _mib(run["charge"]), _mib(run["sum"], mark), run["peak_phase"] or "unknown",
         _mib(run["inclusive"]), _mib(run["vectors"].get("held")), _mib(run["vectors"].get("on_disk")),
         _num(run["ready_seconds"]), _num(run["first_answer_seconds"]), _num(run["first_answer_cpu_seconds"]),
         _num(run["phases"].get("idle", {}).get("cpu_seconds")), run["looks"] or "unknown",
         _num(None if run["gap"] is None else Fraction(run["gap"], SECOND)), _percent(run["reclaimable"]),
         "yes" if run["valid"] else "no"]
        for run in runs])
    out += ["### By phase", ""]
    out += _table(["run", "phase", "charge", "file cache", "current", "PSS of the box", "private by role", "processor s"], [
        [run["run"], name, *(_mib(phase.get(key)) for key in ("charge", "file", "current", "pss")),
         ", ".join(f"{role} {_mib(value)}" for role, value in (phase.get("private") or {}).items()),
         _num(phase.get("cpu_seconds"))] for run in runs for name, phase in run["phases"].items()])
    out += _burst_words(runs)
    out += ["### Settings and processes", ""]
    shown = {}
    for run in runs:
        shown.setdefault((run["arm"], ", ".join(run["processes"]), _facts_words(run)), []).append(run["run"])
    out += _table(["arm", "processes", "settings as the processes had them", "runs"],
                  [[*key, ", ".join(names)] for key, names in shown.items()])
    return out


def _burst_words(runs: list[dict[str, Any]]) -> list[str]:
    """The burst of each run, in which an arm that is slow leaves requests over."""
    out = ["### The burst", "", "Four callers ask for 60 s. What an arm was too slow for is left over. The counters of the "
           "product belong to nobody then, so what Rust answered is known for all kinds together only."]
    rows = []
    for run in runs:
        if run["burst"] is not None:
            rust, python = run["burst"]["rust"], run["burst"]["python"]
            back = (run["facts"].get("given_back") or {}).get("burst") or {}
            rows.append([run["run"], run["burst"]["sent"],
                         (run["facts"].get("unsent") or {}).get("burst", 0), _percent(ratio(rust, rust + python)),
                         ", ".join(f"{name} {count}" for name, count in sorted(back.items()))])
    return out + _table(["run", "sent", "left over", "answered by Rust", "given back to Python for"], rows)


def _request_words(found: Mapping[str, Any]) -> list[str]:
    out = ["## Processor time, from the pairs", "",
           "The ratio is the ratio of the means, second arm over first arm. A difference is real when it is over 10% and the "
           "95% interval does not hold 1."]
    if not found["processor"]:
        out += ["", "No pairs."]
    for couple in found["processor"]:
        first, second = couple["arms"]
        rows = []
        for kind in plan.KINDS:
            row = couple["kinds"].get(kind)
            if row is None:
                rows.append([kind, 0, *["unknown"] * 7, "no pairs"])
                continue
            between = "unknown" if row["interval"] is None else " to ".join(_num(edge, 3) for edge in row["interval"])
            rows.append([
                kind, row["pairs"], *(_num(None if mean is None else mean / 1e6) for mean in row["mean"]),
                _num(row["ratio"], 3), between, _num(row["lowest"], 3), _num(row["highest"], 3),
                {True: "yes", False: "no", None: "unknown"}[row["real"]],
                "; ".join(filter(None, [row["why_not"], *(f"not Rust: {why}" for why in row["not_rust"])]))])
        out += ["", f"### {second} against {first}"]
        out += _table(["kind", "pairs", f"ms, {first}", f"ms, {second}", "ratio", "95% interval", "lowest pair", "highest pair",
                       "real", "remark"], rows)
        seconds = [_num(value) for value in couple["seconds_for_1000"]]
        out.append(f"1,000 requests of the mix: {first} {seconds[0]} s, {second} {seconds[1]} s.")
    out += ["", "## What Rust served", "", "Under 95% in any run a kind does not count as Rust, whatever its number. "
            "Requests of the burst for which nobody can be named are in the table of the burst."]
    out += _table(["arm", "kind", "served", "of", "share", "lowest run", "counts as Rust"], [
        [arm, kind, row["rust"], row["all"], _percent(row["share"]), _percent(row["lowest"]), "yes" if row["is_rust"] else "no"]
        for arm, kinds in found["served"].items() for kind, row in kinds.items()])
    out += ["Replies of an arm against those of worker or cell for the same request. A kind with a wrong one is out."]
    out += _table(["arm", "kind", "compared", "same", "two runs of the base differ alike", "wrong", "not compared", "verdict",
                   "examples"], [
        [arm, kind, row["compared"], row["same"], row["python_differs"], row["wrong"], row["not_compared"],
         reply_verdict(row),
         "; ".join(f"block {one['block']} n {one['n']}: {', '.join(one['classes'])}" for one in row["examples"])]
        for arm, kinds in found["wrong_replies"].items() for kind, row in kinds.items()])
    out += [f"- Replies not judged: {why}" for why in found["replies_not_judged"]]
    return out


def _plain(value: Any) -> Any:
    if isinstance(value, Fraction):
        return value.numerator if value.denominator == 1 else float(value)
    if isinstance(value, Mapping):
        return {str(key): _plain(item) for key, item in value.items()}
    return [_plain(item) for item in value] if isinstance(value, (list, tuple)) else value


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m user_cost.report", description=__doc__.split("\n")[0])
    parser.add_argument("runs", nargs="+", type=Path, metavar="RUNS")
    parser.add_argument("--pairs", type=Path, help="the pairs; without them the processor time of a request stays unknown")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--node", type=Path, required=True, help="the limits of a node, each with its source")
    parser.add_argument("--encoder-cost", type=Path, help="what the served encoder costs more than the small one")
    parser.add_argument("--mix", type=Path, help="a weight for each kind; without it all are alike, which is invented")
    parser.add_argument("--shares", type=Path, help="a report of scripts/cell_memory_profile.py")
    parser.add_argument("--price", type=float, help="the price of a node, to print that of a cell")
    args = parser.parse_args(argv)
    try:
        found = make(
            load(args.runs), read_node(args.node), read_lines(args.pairs) if args.pairs else [], price=args.price,
            encoder_cost=None if args.encoder_cost is None else read_json(args.encoder_cost),
            mix=None if args.mix is None else plan.read_mix(args.mix),
            shares=None if args.shares is None else read_json(args.shares),
        )
    except (ReportError, plan.PlanError) as error:
        print(f"no report: {error}", file=sys.stderr)
        return 2
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "report.json").write_text(json.dumps(_plain(found), indent=1, sort_keys=True) + "\n", encoding="utf-8")
    (args.out / "report.md").write_text(render(found), encoding="utf-8")
    for decision in found["decisions"]:
        print(f"{decision['question']}. {decision['words']}: {decision['answer']}")
        for why in decision["why_undecided"]:
            print(f"   {why}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

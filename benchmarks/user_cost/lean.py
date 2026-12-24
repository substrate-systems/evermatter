"""The leanest Python that could ship tomorrow: settings that the product has, and no change of code.

``settings(arm)`` gives them for ``cell-lean`` and ``worker-lean``. ``LEFT`` names the settings that were looked at and
left alone, each with its reason, so that nobody has to look again.

The encoder stays loaded. Under ``service-v1`` no setting unloads it (``model_reaper._should_unload``), and the peak of a
run, which is the number that counts, holds it in any case.

``python -m user_cost.lean --imports`` starts new processes and lists what each group of imported modules adds in private
memory to the worker. That is an estimate for the report: a group is charged with what its own modules add, in the order
in which the server imports them, so what two groups share is charged to the first of them.
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import subprocess
import sys
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any

MIB = 1024 * 1024
ARMS = ("cell-lean", "worker-lean")


@dataclass(frozen=True)
class Setting:
    name: str
    cell: str
    worker: str
    reason: str


TAKEN = (
    Setting("EVERMATTER_PASSAGE_MATRIX_BYTES", "0", "0",
            "No matrix of the passages in memory: a search reads the vectors from disk. The chart gives a cell 512 MiB; a "
            "personal service has none by default, and the 0 says so in both arms."),
    Setting("EVERMATTER_PAGE_CACHE_BYTES", str(8 * MIB), str(8 * MIB),
            "Parsed pages in memory. service-v1 holds 32 MiB, a personal service as much as 4,096 pages need."),
    Setting("EVERMATTER_SYNC_WORKERS", "4", "2",
            "Request threads, 8 by default. service-v1 refuses under 4, and the code refuses under 2. Fewer threads also "
            "mean fewer readers of the store, each with its own page cache, and fewer admitted model calls."),
    Setting("EVERMATTER_CPU_THREADS", "1", "1",
            "Threads of the encoder. A personal service takes 2 while this is unset."),
    Setting("EVERMATTER_EMBED_BATCH", "1", "1",
            "Texts in one call of the encoder, 8 by default on a processor. The memory of a call grows with it, and the "
            "peak of a save is such a call."),
)

#: Looked at and left alone.
LEFT = {
    "EVERMATTER_RELEASE_GPU_WHEN_IDLE": "Unloads the idle encoder of a personal service; service-v1 refuses it. The order "
        "keeps the encoder loaded in both arms, and the peak holds it in any case.",
    "EVERMATTER_IDLE_MINUTES": "Moves the time at which idle caches are dropped. It lowers the idle hour, not the peak.",
    "EVERMATTER_MODE": "quiet also puts off work on the indexes, so the arm would do less and not only hold less.",
    "EVERMATTER_FIND_CACHE_SIZE": "Keeps 32 answers of a search. No request stands twice in the plan, so the run would show "
        "the gain and hide the cost.",
    "EVERMATTER_PAGE_CACHE_SIZE": "Bounds the same cache by its count of pages; the bound in bytes is the tighter one.",
    "EVERMATTER_LISTING_CACHE_MAX_ENTRIES": "Under the size of the vault every read lists the folders again, for the memory "
        "of a few thousand names.",
    "EVERMATTER_DISABLE_CORPUS_CACHE": "Every save then builds the context of the whole vault again: the same peak, and more "
        "processor time.",
    "EVERMATTER_VEC_BACKEND": "sqlite-vec is an optional package, and without a matrix the vectors are read from disk "
        "already.",
    "EVERMATTER_VEC_QUANT": "Works only with sqlite-vec.",
    "EVERMATTER_LIVE_EMBED_MAX_CHUNKS": "Puts off the vectors of a long page; the pages here are far under the bound.",
    "EVERMATTER_STORE_WRITE_WORKER": "0 puts the saves back on the thread of the store: another path of a save, for one "
        "thread.",
    "EVERMATTER_DISABLE_WARMUP": "The first request then builds what the start would have built: the same peak, later.",
    "EVERMATTER_DISABLE_FILE_WATCHER": "Takes away a function: a change of a file from outside is not seen.",
    "EVERMATTER_DISABLE_GRAPH_INDEX": "Takes away a function: links between pages.",
    "MALLOC_ARENA_MAX": "Is 2 in every arm already, by the agreement of the three jobs.",
}


def settings(arm: str) -> dict[str, str]:
    """The settings of ``arm``, to put on top of those of ``cell`` or ``worker``."""
    if arm not in ARMS:
        raise ValueError(f"{arm} has no lean settings; {' and '.join(ARMS)} have")
    return {row.name: row.cell if arm == "cell-lean" else row.worker for row in TAKEN}


# ------------------------------------------------------------------ imports

#: What a worker imports: the server, and what the first use of the encoder brings.
WORKER_IMPORTS = ("evermatter.server", "evermatter.embeddings", "onnxruntime", "tokenizers")

#: Whether a worker without media and without sign-in by GitHub needs a group. Judged by reading, not measured.
NEEDED: dict[str, tuple[bool, str]] = {
    "onnxruntime": (True, "runs the encoder"),
    "tokenizers": (True, "runs the encoder"),
    "numpy": (True, "holds and compares the vectors"),
    "fastmcp": (True, "serves the tools; its sign-in part comes along and is not needed"),
    "mcp": (True, "the protocol under fastmcp"),
    "mcp_types": (True, "the protocol's types"),
    "pydantic": (True, "checks the arguments of the tools"),
    "pydantic_core": (True, "checks the arguments of the tools"),
    "pydantic_settings": (False, "only reads the settings of fastmcp; an import of another package brings it"),
    "cryptography": (False, "sign-in, grants and transfers; mcp imports it for the state of a request, so it stays "
                            "until that changes"),
    "text_unidecode": (True, "file names from titles; a title in plain ASCII needs none of its table"),
    "authlib": (False, "sign-in"),
    "joserfc": (False, "sign-in"),
    "evermatter.commands": (True, "the commands behind the tools"),
    "evermatter.governance": (True, "what a caller may see; asked on each read"),
    "evermatter.server": (True, "the server"),
    "evermatter.server_transfer": (False, "uploads and downloads of files; it could be loaded when the first one comes"),
    "evermatter.server_auth": (False, "sign-in"),
    "evermatter.vault_store": (True, "reads and saves pages"),
}

_CHILD = r"""
import importlib.machinery as machinery, json, sys
blocked = set(json.loads(sys.argv[2]))

def private():
    found = {"Private_Clean:": 0, "Private_Dirty:": 0, "Anonymous:": 0}
    with open("/proc/self/smaps_rollup") as stream:
        for line in stream:
            name, *rest = line.split()
            if name in found:
                found[name] = int(rest[0]) * 1024
    return found["Private_Clean:"] + found["Private_Dirty:"], found["Anonymous:"]

def group(name):
    # The product's own modules stand one by one: together they are the largest group and say nothing.
    parts = name.split(".")
    return ".".join(parts[:2]) if parts[0] == "evermatter" else parts[0]

own, first, stack = {}, {}, []

def measured(real):
    def call(self, module):
        name = getattr(module, "name", None) or module.__name__
        before = private()
        stack.append([name, 0, 0])
        try:
            return real(self, module)
        finally:
            after = private()
            _, *nested = stack.pop()
            total = [new - old for new, old in zip(after, before)]
            mine = own.setdefault(group(name), [0, 0, 0])
            mine[0] += total[0] - nested[0]
            mine[1] += total[1] - nested[1]
            mine[2] += 1
            above = next((entry[0] for entry in reversed(stack) if group(entry[0]) != group(name)), None)
            first.setdefault(group(name), above)
            if stack:
                stack[-1][1] += total[0]
                stack[-1][2] += total[1]
    return call

class Block:
    def find_spec(self, name, path=None, target=None):
        if group(name) in blocked:
            raise ModuleNotFoundError(f"No module named {name!r}", name=name)

sys.meta_path.insert(0, Block())
for loader, method in ((machinery.SourceFileLoader, "exec_module"), (machinery.ExtensionFileLoader, "create_module"),
                       (machinery.ExtensionFileLoader, "exec_module")):
    setattr(loader, method, measured(getattr(loader, method)))
start = private()
missing = {}
for name in json.loads(sys.argv[1]):
    try:
        __import__(name)
    except ImportError as error:
        missing[name] = str(error)
end = private()
print("\n" + json.dumps({"start": start, "end": end, "own": own, "first": first, "missing": missing}))
"""


def _child(modules: Iterable[str], blocked: Iterable[str] = ()) -> dict[str, Any]:
    env = {**os.environ, "MALLOC_ARENA_MAX": "2", "PYTHONDONTWRITEBYTECODE": "1"}
    done = subprocess.run(
        [sys.executable, "-c", _CHILD, json.dumps(list(modules)), json.dumps(list(blocked))],
        env=env, capture_output=True, text=True, timeout=300, check=False,
    )
    if done.returncode:
        raise RuntimeError(f"the process that imports broke off: {done.stderr[-2000:]}")
    return json.loads(done.stdout.splitlines()[-1])


def imports(modules: Iterable[str] = WORKER_IMPORTS, *, repeats: int = 3, least: int = 3 * MIB,
            without: bool = True) -> dict[str, Any]:
    """What each group of modules adds, the largest first, down to ``least`` bytes: medians over new processes.

    ``without`` also starts the server once without each of the groups, which shows whether it could be left out today.
    """
    modules = tuple(modules)
    # One after the other: processes side by side would share the pages of a library, which are private to one alone.
    looks = [_child(modules) for _ in range(repeats)]
    rows = []
    for name in {name for look in looks for name in look["own"]}:
        seen = [look["own"].get(name, [0, 0, 0]) for look in looks]
        private, anonymous, count = (int(statistics.median(values)) for values in zip(*seen, strict=True))
        needed, reason = NEEDED.get(name, (None, "not judged"))
        rows.append({"group": name, "private": private, "anonymous": anonymous, "modules": count,
                     "brought_by": looks[0]["first"].get(name), "needed": needed, "reason": reason})
    rows.sort(key=lambda row: (-row["private"], row["group"]))
    shown = [row for row in rows if row["private"] >= least]
    if without:
        with ThreadPoolExecutor(max_workers=max(1, min(4, (os.cpu_count() or 2) - 1))) as pool:
            tried = pool.map(lambda row: _child(modules, [row["group"]])["missing"].get(modules[0]), shown)
            for row, refusal in zip(shown, tried, strict=True):
                row["starts_without"] = refusal is None
    return {
        "interpreter": int(statistics.median(look["start"][0] for look in looks)),
        "whole": int(statistics.median(look["end"][0] for look in looks)),
        "whole_anonymous": int(statistics.median(look["end"][1] for look in looks)),
        "rest": sum(row["private"] for row in rows[len(shown):]),
        "missing": looks[0]["missing"],
        "groups": shown,
    }


def _table(found: dict[str, Any]) -> str:
    def mib(value: int) -> str:
        return f"{value / MIB:.1f}"

    lines = [
        f"interpreter {mib(found['interpreter'])} MiB, with every import {mib(found['whole'])} MiB private "
        f"(of it {mib(found['whole_anonymous'])} MiB anonymous); smaller groups together {mib(found['rest'])} MiB",
        "group | private MiB | anonymous MiB | modules | brought by | starts without it | needed | reason",
    ]
    words = {True: "yes", False: "no", None: "unknown"}
    for row in found["groups"]:
        lines.append(" | ".join([
            row["group"], mib(row["private"]), mib(row["anonymous"]), str(row["modules"]), str(row["brought_by"]),
            words[row.get("starts_without")], words[row["needed"]], row["reason"],
        ]))
    for name, reason in found["missing"].items():
        lines.append(f"not imported: {name}: {reason}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m user_cost.lean", description=__doc__.split("\n")[0])
    parser.add_argument("--imports", action="store_true", help="what the imported modules add to the worker")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    if args.imports:
        found = imports()
        print(json.dumps(found, indent=2) if args.json else _table(found))
        return 0
    if args.json:
        print(json.dumps({arm: settings(arm) for arm in ARMS}, indent=2))
        return 0
    for row in TAKEN:
        print(f"{row.name}: cell-lean {row.cell}, worker-lean {row.worker}. {row.reason}")
    for name, reason in LEFT.items():
        print(f"left: {name}. {reason}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

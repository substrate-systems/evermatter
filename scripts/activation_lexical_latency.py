"""Activation's lexical stage on long turns: unbounded vs bounded (roadmap U4).

`working_set_runtime.lexical_evidence` used to hand every content word of a
turn to one FTS5 MATCH. On long live turns rich in model numbers and ordinary
words that stage took 3.2-4.3 s. It now keeps at most
`ACTIVATION_LEXICAL_MAX_TERMS` units, rarest in the knowledge base first,
carrying at most `ACTIVATION_LEXICAL_MAX_STEMS` stems. This harness times both shapes
against the SAME synthetic catalogue, warm, so the difference reported is the
change and not a cold start. "Unbounded" is the shipped function with its
term budget switched off, which is exactly the pre-U4 query.

Synthetic only: it builds its own vault and state under a scratch root and
never reads a real vault. Do not point this at a live cell.

    uv run python scripts/activation_lexical_latency.py
    uv run python scripts/activation_lexical_latency.py --pages 5000 --json
    uv run python scripts/activation_lexical_latency.py --shared 3
    uv run python scripts/activation_lexical_latency.py --script japanese
    uv run python scripts/activation_lexical_latency.py --common-turn --turn-words 12

The corpus is Zipf-distributed invented words (so the head of the vocabulary
is on most pages, as ordinary English is) with rare model-number tokens, and
a turn is about `--turn-words` words drawn from the same distribution plus one
page's own rare words. `--shared N` also writes each rare word on N other
anchors, never both of one anchor's words on the same page, so the named page
is the only one holding both. `--script japanese` writes the corpus and the
turns as unspaced runs: invented kanji words joined by particles into
sentences, and each anchor named by two rare kanji words, each its own
sentence. `--common-turn` makes each turn `--turn-words` distinct words from
the head of the vocabulary and nothing else: at twelve words it is a short
turn the budget keeps whole, whose every word is on most pages. Each shape
reports p50/p95 wall time, how often the named page comes first (None for
common turns), and mean kept/dropped unit counts. The bounded shape also
reports wall time and per-span thread CPU separately for a cold pass. This
pass clears the file arm's term frequencies or the store arm's admitted
statistics and postings before each turn.

Arms, contention and repeats (OpenSpec move-store-hot-paths-to-rust, group 1):

    --arm file    the owner on a file-mode vault: no policy, so ranking runs on the catalogue
    --arm store   an external caller on a store-mode vault, one page in ten withheld from it:
                  ranking runs on admission. The vault goes through the real migration, on an
                  in-process coordinator, and the store thread serves it as the service does
    --contention none busy1 busy2 busy4 upload2
                  background work while a shape is timed: 1, 2 or 4 busy pure-Python threads at
                  the service's GIL switch interval, or 2 threads that send generated files
                  through the in-process upload door once at the start of each query pass
    --pairs 5     each comparison is that many A/B pairs, A the unbounded shape and B the bounded
                  one, run A,B then B,A alternately so drift lands on both. Every metric is
                  reported as min / median / max over the pairs

A fresh child builds each side of a pair from the same seed. Uploads run last.
Every timed result counts, including unavailable turns. A partial replay cannot qualify
an engine. In the upload condition each worker must finish one upload per pass and
share an active interval with the other worker and at least one query in that pass.
There is no separate cold-cache pass beside uploads.

Per shape it also reports the stage's thread CPU time and voluntary context switches, and the
wall and thread CPU time of `lexical.query` and of each of its stages (`lexical.query.admission`, `.catalogue_rows`,
`.match`, `.statistics`, `.postings`, `.scoring`), read from the same call trace the service
records. `other` is the time left in `lexical.query` after subtracting the stages. It includes
unit selection and SQL construction. Live calls also add other catalogue queries to that total,
including the carry term query and its own admission check. Compare `ranking_sha256` and
`cold_ranking_sha256` separately across revisions with the same inputs. They include each turn's
availability and its ordered hit paths with exact hexadecimal scores.
A stage that a path does not run is `None`, never 0. `rss_peak_mib` is the highest child peak
resident set. Each condition's `window` holds its UTC start and end and the host's 1-minute load
and CPU count at both: a number measured beside other work on the host says so. Native serve share and index update cost have no native path to measure today.

Each arm starts in a fresh process without inherited Evermatter settings. It builds its vault under `TMPDIR`. The optional Python audit reports the paths it
observes outside scratch under `outside_reads`. See `outside_reads_scope` for its limits.
`held_outside` checks native code apart from the Python events: the files the process holds open
or mapped at each sample, as the kernel resolves them. See `held_outside_scope`.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime
import hashlib
import io
import itertools
import json
import math
import mimetypes
import os
import random
import shutil
import socket
import statistics
import subprocess
import sys
import sysconfig
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from typing import Any, NamedTuple

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

if __name__ == "__main__":
    sys.dont_write_bytecode = (
        True  # a run writes nothing outside its scratch root, byte-code included
    )

import scratch_root  # noqa: E402

from evermatter import call_spans  # noqa: E402
from evermatter.call_spans import LEXICAL_QUERY as QUERY_SPAN  # noqa: E402
from evermatter.call_spans import LexicalStage  # noqa: E402

DEFAULT_PAGES = 4000
DEFAULT_TURNS = 20
DEFAULT_REPEAT = 3
DEFAULT_TURN_WORDS = 400
#: Invented vocabulary size and page length. The Zipf head is what makes
#: ordinary words ordinary: the top few hundred sit on most pages.
VOCABULARY = 6000
PAGE_WORDS = 220
#: One page in this many is an anchor, the catalogue activation ranks.
ANCHOR_EVERY = 8
#: The head of the vocabulary a `--common-turn` draws from: every word in it
#: sits on most pages.
COMMON_HEAD = 60
_SYLLABLES = ("ka", "lo", "mi", "ren", "tas", "vu", "dor", "pel", "sin", "qua", "bre", "zon")
#: The Japanese corpus: its vocabulary is written in `_KANJI`, joined by the
#: particles in `_PARTICLES` into sentences of `_SENTENCE_WORDS` words, and an
#: anchor is named by two words of `_RARE_KANJI`, which nothing else uses.
#: Four hundred ideographs make every word two characters, so a word's one
#: bigram is about as rare as the word; the question kanji 何 is left out,
#: since a bigram holding it is not content.
_KANJI = "".join(chr(code) for code in range(0x4E00, 0x4E00 + 401) if chr(code) != "何")
_PARTICLES = "のはをにがと"
_RARE_KANJI = ("鑑鑿鍔鎧鑼鐸錨鋸鉞鏑鐙鑓鍬鋏錐鎚", "鷲鷹鶴鵜鷺鶯鴨鵡鸚鴉鵬鶏鴇鳶鴫鵯")
_SENTENCE_WORDS = 12
#: One page in this many carries `SECRET_TAG`, which the store arm's external caller may not see.
#: An anchor is every eighth page and so even, while these are odd: no anchor is withheld.
WITHHELD_EVERY = 10
SECRET_TAG = "secret"


def _kanji_word(index: int) -> str:
    """A deterministic invented kanji word of at least two characters."""
    parts = []
    value = index + len(_KANJI)
    while value:
        value, digit = divmod(value, len(_KANJI))
        parts.append(_KANJI[digit])
    return "".join(parts)


def _kanji_name(index: int, which: int) -> str:
    """Anchor `index`'s rare name `which` (0 or 1): three rare kanji."""
    rare = _RARE_KANJI[which]
    return "".join(rare[index // len(rare) ** power % len(rare)] for power in range(3))


def _sentences(words: list[str], names: list[str], at: int) -> str:
    """Unspaced Japanese text: `words` joined by particles into sentences,
    with each of `names` its own sentence after the first `at` sentences."""
    sentences = [
        "".join(
            word + _PARTICLES[(start + offset) % len(_PARTICLES)]
            for offset, word in enumerate(words[start : start + _SENTENCE_WORDS])
        )
        for start in range(0, len(words), _SENTENCE_WORDS)
    ]
    sentences[at:at] = names
    return "。".join(sentences) + "。"


def _word(index: int) -> str:
    """A deterministic invented word for vocabulary slot `index`."""
    parts = []
    value = index + 1
    while value:
        value, digit = divmod(value, len(_SYLLABLES))
        parts.append(_SYLLABLES[digit])
    return "".join(parts) + ("x" if len(parts) < 2 else "")


def _zipf_weights(size: int) -> list[float]:
    return [1.0 / (rank + 1) for rank in range(size)]


def percentile(samples: list[float], share: float) -> float:
    """Nearest-rank percentile."""
    ordered = sorted(samples)
    if not ordered:
        return 0.0
    rank = max(1, min(len(ordered), math.ceil(share * len(ordered))))
    return ordered[rank - 1]


def build_vault(
    vault: Path, pages: int, seed: int, *, script: str = "latin", shared: int = 0
) -> tuple[list[str], dict[str, list[str]]]:
    """Write `pages` notes; return `(page paths, {anchor path: its rare words})`.

    With `shared`, anchor k also carries the first rare word of the `shared`
    anchors before it and the second of the `shared` before those, so each
    rare word sits on `shared` other anchors and no other page holds both.
    """
    rng = random.Random(seed)
    japanese = script == "japanese"
    words = [(_kanji_word if japanese else _word)(index) for index in range(VOCABULARY)]
    weights = _zipf_weights(VOCABULARY)
    kb = vault / "Knowledge Base" / "Notes"
    kb.mkdir(parents=True, exist_ok=True)
    paths: list[str] = []
    named: dict[str, list[str]] = {}
    for index in range(pages):
        body = rng.choices(words, weights=weights, k=PAGE_WORDS)
        rel = f"Knowledge Base/Notes/page-{index:05d}.md"
        rare: list[str] = []
        if index % ANCHOR_EVERY == 0:
            if japanese:
                rare = [_kanji_name(index // ANCHOR_EVERY, which) for which in (0, 1)]
            else:
                rare = [f"qx{index:05d}", f"{rng.choice('abcdefgh')}r{index * 7 % 99991:05d}"]
            earlier = list(named.values())
            borrowed = [earlier[-back][0] for back in range(1, shared + 1) if back <= len(earlier)]
            borrowed += [
                earlier[-back][1]
                for back in range(shared + 1, 2 * shared + 1)
                if back <= len(earlier)
            ]
            named[rel] = rare
            rare = rare + borrowed
        if japanese:
            text = _sentences(body, rare, 1)
        else:
            body[5:5] = rare
            text = " ".join(body)
        tags = f"tags: [{SECRET_TAG}]\n" if index % WITHHELD_EVERY == 3 else ""
        (vault / rel).write_text(
            f"---\ntype: note\nstatus: active\n{tags}---\n\n# Page {index:05d}\n\n{text}\n",
            encoding="utf-8",
        )
        paths.append(rel)
    return paths, named


def build_turns(
    named: dict[str, list[str]],
    count: int,
    turn_words: int,
    seed: int,
    *,
    script: str = "latin",
    common: bool = False,
) -> list[tuple[str, str | None]]:
    """`(turn text, the anchor it names)`: everyday words and one page's name,
    or with `common` only distinct head words, naming nothing."""
    rng = random.Random(seed + 1)
    japanese = script == "japanese"
    words = [(_kanji_word if japanese else _word)(index) for index in range(VOCABULARY)]
    weights = _zipf_weights(VOCABULARY)
    targets = rng.sample(sorted(named), min(count, len(named)))
    turns: list[tuple[str, str | None]] = []
    for target in targets:
        if common:
            head = rng.sample(words[:COMMON_HEAD], min(turn_words, COMMON_HEAD))
            turns.append(("".join(head) if japanese else " ".join(head), None))
            continue
        filler = rng.choices(words, weights=weights, k=turn_words)
        middle = len(filler) // 2
        if japanese:
            text = _sentences(filler, named[target], middle // _SENTENCE_WORDS)
        else:
            text = " ".join(filler[:middle] + named[target] + filler[middle:])
        turns.append((text, target))
    return turns


#: The remainder includes any other catalogue queries in the same call.
OTHER_SPAN = f"{QUERY_SPAN}.other"
SPAN_NAMES = (QUERY_SPAN, *LexicalStage, OTHER_SPAN)
#: Shape A and shape B of one comparison, in the order a pair runs them when it runs A first.
SHAPES = ("unbounded", "bounded")
ARMS = ("file", "store")
#: Background work per contention condition: (busy pure-Python threads, upload threads).
CONTENTIONS = {"none": (0, 0), "busy1": (1, 0), "busy2": (2, 0), "busy4": (4, 0), "upload2": (0, 2)}
DEFAULT_PAIRS = 5
#: How long background work runs before the stage is timed, so the stage meets it at full pace.
RAMP_SECONDS = 0.3
#: Words in one generated upload, about 30 KiB.
UPLOAD_WORDS = 3000
#: The coordinator's operator credential and the variable that carries it, set only around an apply.
OPERATOR_ENV = "EVERMATTER_LEASE_COORDINATOR_OPERATOR_TOKEN"
OPERATOR_SECRET = "harness-operator-credential"
#: The store needs one collection to migrate into; the harness makes the smallest valid one.
COLLECTION_PATH = "Knowledge Base/Records/Work/_collection.md"
COLLECTION_MANIFEST = """---
type: collection
exomem_id: 2db90f18-70df-4e41-986e-2d7d7db1caca
title: Work
semantic_profile: records
collection_version: 1
schema_version: 1
lifecycle: active
storage:
  strategy: markdown-items
  source: Items
  format_version: 1
item_schema:
  natural_key: [title]
  fields:
    title: {type: string, required: true}
    count: {type: integer}
---
"""


class ReadAudit:
    """Observe selected Python audit events only between confine and release."""

    SCOPE = (
        "Python open, directory listing and SQLite connection events with path arguments. "
        "Excludes code, interpreter, kernel paths, the temp directory itself and the directories above scratch. "
        "Relative paths use the working directory. Descriptor-relative opens, symlink targets "
        "and native I/O can escape observation."
    )
    HELD_SCOPE = (
        "Files this process holds open or mapped at each sample, named by the kernel: after the build "
        "and after each condition. Covers native code, symlink targets and descriptor-relative opens. "
        "Excludes scratch, code, the interpreter, shared libraries, system data and configuration. "
        "A file opened and closed between two samples escapes it."
    )
    _EVENTS = frozenset({"open", "os.listdir", "os.scandir", "sqlite3.connect"})
    _KERNEL = ("/proc/", "/sys/", "/dev/")
    #: What native code may hold outside scratch: shared libraries, locale and zone data, system configuration.
    _SYSTEM = ("/usr/lib/", "/usr/lib64/", "/lib/", "/lib64/", "/usr/share/", "/etc/")

    def __init__(self) -> None:
        self._allowed: tuple[str, ...] | None = None
        self._temp = ""
        self._walk: frozenset[str] = frozenset()
        self.outside: dict[str, str] = {}
        self.held: dict[str, str] = {}
        sys.addaudithook(self._hook)

    def confine(self, root: Path) -> None:
        paths = sysconfig.get_paths()
        # The checkout's own `pyproject.toml` names the release the shipped skill files carry; it is a build file.
        code = [
            sys.prefix,
            sys.base_prefix,
            sys.exec_prefix,
            str(SRC),
            str(Path(__file__).resolve().parent),
        ]
        code.append(str(ROOT / "pyproject.toml"))
        code += [paths[key] for key in ("stdlib", "platstdlib", "purelib", "platlib")]
        found = {
            path if path.endswith(".toml") else os.path.join(path, "")
            for item in (root, *code)
            for path in (str(item), os.path.realpath(item))
        }
        self._temp = tempfile.gettempdir()
        # A guarded writer lists each directory from "/" down to its file, so each ancestor of scratch.
        self._walk = frozenset(
            str(parent) for item in (root, os.path.realpath(root)) for parent in Path(item).parents
        )
        self.outside = {}
        self.held = {}
        self._allowed = (*sorted(found), *self._KERNEL)

    def release(self) -> None:
        self._allowed = None

    def _hook(self, event: str, args: tuple) -> None:
        allowed = self._allowed
        if allowed is None or event not in self._EVENTS:
            return
        target = args[0]
        if not isinstance(target, (str, bytes, os.PathLike)):
            return  # a descriptor, not a path
        path = os.fsdecode(target)
        if path.startswith((":memory:", "file::memory:")):
            return
        if path.startswith("file:"):  # SQLite's URI form
            uri = urllib.parse.urlsplit(path)
            authority = f"//{uri.netloc}" if uri.netloc and uri.netloc.lower() != "localhost" else ""
            path = urllib.request.url2pathname(authority + uri.path)
        # Python does not give the hook a directory descriptor for relative paths.
        path = os.path.normpath(os.path.join(os.getcwd(), path))
        if (
            path == self._temp
            or path in self._walk
            or path in allowed
            or (path + os.sep).startswith(allowed)
        ):
            return
        self.outside.setdefault(path, event)

    def sample_held(self) -> None:
        """Record the files this process holds now outside scratch, as the kernel resolves them."""
        allowed = self._allowed
        if allowed is None or not os.path.isdir("/proc/self/fd"):
            return
        held: dict[str, str] = {}
        for entry in os.listdir("/proc/self/fd"):
            if int(entry) <= 2:
                continue  # the standard streams the parent hands down
            try:
                target = os.readlink(f"/proc/self/fd/{entry}")
            except OSError:
                continue  # closed since the listing
            # Sockets, pipes and anonymous inodes have no path.
            if target.startswith(os.sep):
                held.setdefault(target.removesuffix(" (deleted)"), "descriptor")
        with open("/proc/self/maps", encoding="utf-8", errors="surrogateescape") as maps:
            for line in maps:
                fields = line.rstrip("\n").split(maxsplit=5)
                if len(fields) == 6 and fields[5].startswith(os.sep):
                    held.setdefault(fields[5].removesuffix(" (deleted)"), "mapping")
        for path, kind in held.items():
            if not (path + os.sep).startswith((*allowed, *self._SYSTEM)):
                self.held.setdefault(path, kind)

    def report(self) -> list[dict[str, str]]:
        return [{"path": path, "event": event} for path, event in sorted(self.outside.items())]

    def report_held(self) -> list[dict[str, str]] | None:
        if not os.path.isdir("/proc/self/fd"):
            return None  # no kernel view on this platform
        return [{"path": path, "kind": kind} for path, kind in sorted(self.held.items())]


def _peak_rss_mib() -> float | None:
    from evermatter.runtime_resources import peak_rss_bytes

    peak = peak_rss_bytes()
    return None if peak is None else round(peak / (1024 * 1024), 1)


@contextlib.contextmanager
def _settings(**values: str | None) -> Iterator[None]:
    def apply(settings: dict[str, str | None]) -> None:
        for name, value in settings.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value

    inherited = {name: os.environ.get(name) for name in values}
    try:
        apply(values)
        yield
    finally:
        apply(inherited)


@contextlib.contextmanager
def _environment(base: Path) -> Iterator[None]:
    """Point every place the run could write or read config, logs or state into `base`, then restore."""
    values = {
        "EVERMATTER_VAULT_PATH": str(base / "vault"),
        "HOME": str(base / "home"),
        # Temp files and the per-user lock directory are made under the temp directory.
        "TMPDIR": str(base / "tmp"),
        "XDG_CONFIG_HOME": str(base / "config"),
        "EVERMATTER_LOG_DIR": str(base / "log"),
        "EVERMATTER_WRITER_LEASE_STATE_DIR": str(base / "state" / "writer-lease"),
        "EVERMATTER_DISABLE_EMBEDDINGS": "1",
        "EVERMATTER_MEDIA_STORE_CONFIG": str(base / "config" / "media-store.json"),
    }
    for name in ("home", "config", "log", "tmp"):
        (base / name).mkdir(exist_ok=True)
    # The hard floor follows the host's free disk, so near it every upload of the upload condition
    # is refused. Each upload is about 30 KiB, so the scratch vault switches the floor off.
    vault = str((base / "vault").resolve())
    (base / "config" / "media-store.json").write_text(
        json.dumps({"vaults": {vault: {"small_save_floor_bytes": 0}}}), encoding="utf-8"
    )
    temp_directory, tempfile.tempdir = tempfile.tempdir, str(base / "tmp")
    # `mimetypes` reads the system's /etc/mime.types, which is a path outside the scratch root;
    # its built-in table names the types an upload needs.
    known_files, was_initialised = mimetypes.knownfiles, mimetypes.inited
    mimetypes.knownfiles = []
    mimetypes.init()
    try:
        with _settings(**values):
            yield
    finally:
        tempfile.tempdir = temp_directory
        mimetypes.knownfiles = known_files
        if not was_initialised:
            mimetypes.inited = False


class _Arm(NamedTuple):
    """One arm's built vault and its stage: a call that runs the lexical stage once, as the arm's caller."""

    vault: Path
    named: dict[str, list[str]]
    words: list[str]
    pages: int
    stage: Callable[[str, dict], tuple[list, str]]
    #: Brings the catalogue level with what uploads wrote, between passes and outside the timing.
    settle: Callable[[], None]
    setup: dict[str, float]
    clear_term_cache: Callable[[], None] | None = None


def _vocabulary(script: str) -> list[str]:
    return [(_kanji_word if script == "japanese" else _word)(index) for index in range(VOCABULARY)]


def _file_arm(
    base: Path, pages: int, seed: int, script: str, shared: int, stack: contextlib.ExitStack
) -> _Arm:
    """The owner on a file-mode vault: no policy, so ranking runs on the catalogue's statistics."""
    from evermatter import find as find_module
    from evermatter import freshness, lexstore, working_set_runtime
    from evermatter.vault import walk_vault_md

    vault = base / "vault"
    stack.callback(_stop_writer)
    started = time.perf_counter()
    paths, named = build_vault(vault, pages, seed, script=script, shared=shared)

    def seed_registry(root: Path) -> None:
        freshness.seed(
            root,
            "vault",
            ((str(path), freshness.stat_signature(path)) for path in walk_vault_md(root)),
        )
        freshness.seed(
            root,
            "kb",
            (
                (str(path), freshness.stat_signature(path))
                for path in find_module._walk_md(root / "Knowledge Base")
            ),
        )

    # The production shape: the watcher keeps the recall registry live and activation hands the
    # lexical stage the request's own recall checkpoint, so no stage re-derives it by walking the vault.
    seed_registry(vault)
    lexstore.ensure_fresh(vault)
    rows = [SimpleNamespace(path=path, title=Path(path).stem) for path in named]

    def stage(turn: str, selection: dict) -> tuple[list, str]:
        # Taken per call, as activation takes one per request: a checkpoint held across the uploads
        # of a contention arm would go stale, and the timing includes taking it.
        return working_set_runtime.lexical_evidence(
            vault,
            turn,
            rows,
            limit=8,
            recall_checkpoint=freshness.recall_checkpoint(vault, "kb"),
            selection=selection,
        )

    def settle() -> None:
        # No watcher runs here, so the registry learns of an upload only by being seeded again.
        seed_registry(vault)
        lexstore.ensure_fresh(vault)

    def clear_term_cache() -> None:
        lexstore.get_store(vault)._term_frequency_cache = None

    return _Arm(
        vault,
        named,
        _vocabulary(script),
        len(paths),
        stage,
        settle,
        {"build_s": time.perf_counter() - started},
        clear_term_cache,
    )


def _start_coordinator(base: Path, stack: contextlib.ExitStack) -> str:
    """The shipped lease coordinator on a loopback port, in this process; the store's writer lease needs one."""
    import uvicorn

    from evermatter.lease_coordinator import create_app

    # Match host/port listeners so asyncio enables TCP_NODELAY for this socket.
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP)
    listener.bind(("127.0.0.1", 0))
    app = create_app(
        database=base / "coordinator.sqlite", bearer_token="lease", operator_token=OPERATOR_SECRET
    )
    server = uvicorn.Server(
        uvicorn.Config(app, log_level="error", ws="none", lifespan="off", access_log=False)
    )
    thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        if not thread.is_alive() or time.monotonic() > deadline:
            raise RuntimeError("the coordinator did not start")
        time.sleep(0.01)

    def stop() -> None:
        server.should_exit = True
        thread.join(10)
        listener.close()

    stack.callback(stop)
    return f"http://127.0.0.1:{listener.getsockname()[1]}"


_FENCED_AT_STOP: list[str] = []


def _stop_writer() -> None:
    """Close this process's writer-lease manager, as an owner stops the service before an offline apply."""
    from evermatter import writer_lease
    from evermatter.cli_ops import OpError

    manager = writer_lease._MANAGERS.pop(writer_lease.LeaseConfig.from_env(), None)
    if manager is None:
        return
    try:
        manager.close()
    except OpError as error:
        # Before the harness started the renewer, the lease lapsed during read-only turns; a
        # lapsed lease has nothing left to release. Report it rather than discard the child's
        # finished measurement.
        if error.code != "WRITER_FENCED":
            raise
        _FENCED_AT_STOP.append(error.message)


@contextlib.contextmanager
def _scratch_custody() -> Iterator[None]:
    """Let the store migration and the served store take this run's own vault without the sync-client scan.

    The scan lists every directory above the vault for a sync client's journal, so it reads names
    outside the scratch root. This vault was made by this script a moment ago, under a directory it
    owns, so there is nothing for the scan to find; production keeps the scan.
    """
    from evermatter.collection_store import custody

    verify = custody.verify
    custody.verify = lambda _root: custody.Custody(True, "the harness's own scratch vault")
    try:
        yield
    finally:
        custody.verify = verify


def _store_arm(
    base: Path, pages: int, seed: int, script: str, shared: int, stack: contextlib.ExitStack
) -> _Arm:
    """An external caller on a store-mode vault whose policy withholds `SECRET_TAG`: ranking runs on admission.

    The vault goes through the real migration, as an operator runs it with the service stopped, and
    the store thread then serves it as the service does.
    """
    from evermatter import __main__ as cli
    from evermatter import (
        epistemic_graph,
        graph_sync,
        lexstore,
        lifecycle_statuses,
        memory_refs,
        records,
        working_set_runtime,
        writer_lease,
    )
    from evermatter.collection_store import capability
    from evermatter.collection_store import runtime as store_runtime
    from evermatter.governance import egress, policy
    from evermatter.governance.principal import RequestPrincipal, library_scope, request_scope
    from evermatter.init import init_vault
    from evermatter.kbdir import Layout
    from evermatter.vault_store import read as store_read

    vault = base / "vault"
    url = _start_coordinator(base, stack)
    # Held until the served store has stopped: it opens its own custody session when it starts.
    stack.enter_context(_scratch_custody())
    stack.enter_context(_settings(
        EVERMATTER_WRITER_LEASE_URL=url,
        EVERMATTER_WRITER_LEASE_TOPOLOGY="single-host",
        EVERMATTER_WRITER_LEASE_VAULT_ID="store-mode",
        EVERMATTER_WRITER_LEASE_REPLICA_ID="service",
        EVERMATTER_WRITER_LEASE_TOKEN="lease",
        EVERMATTER_WRITER_LEASE_STATE_DIR=str(base / "lease-service"),
        EVERMATTER_WRITER_LEASE_PREFERRED="1",
        EVERMATTER_WRITER_LEASE_TTL="10",
    ))
    # Keep the migration capabilities available until the store stops, including on failure.
    stack.callback(setattr, capability, "RELEASED", capability.RELEASED)
    capability.RELEASED = frozenset({capability.COLLECTIONS_MIGRATE_V1, capability.VAULT_STORE_V1})
    stack.callback(_stop_writer)
    started = time.perf_counter()
    with library_scope():
        # A new vault is `root` layout by default; the knowledge-base folders this corpus uses are `nested`.
        init_vault(vault, vault_layout=Layout.NESTED)
        # The corpus declares its one collection, so the plan list that a new vault starts with goes.
        shutil.rmtree(vault / "Knowledge Base" / "Planning", ignore_errors=True)
        paths, named = build_vault(vault, pages, seed, script=script, shared=shared)
        records.create_collection(
            vault, COLLECTION_PATH, COLLECTION_MANIFEST, why="harness collection"
        )
        _stop_writer()
        with _settings(**{OPERATOR_ENV: OPERATOR_SECRET}), contextlib.redirect_stdout(io.StringIO()):
            if cli._collections_main(["migrate", "--vault", str(vault), "--apply"]) != 0:
                raise RuntimeError("the collection store did not migrate")
        governance = policy.governance_root(vault)
        (governance / "scopes").mkdir(parents=True)
        (governance / "rules").mkdir()
        (governance / "scopes" / "secret.yaml").write_text(
            f'governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FAV\nname: Secret\ntags: ["{SECRET_TAG}"]\n'
        )
        (governance / "rules" / "secret-external.yaml").write_text(
            "governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FB0\n"
            'scope_ids: ["01ARZ3NDEKTSV4RRFFQ69G5FAV"]\naudience: external\nceiling: 0\n'
        )
        # The owners' cold lexical, graph and reference sidecars, as a service's first start leaves them.
        graph_sync.await_active_rebuild(vault)
        lexstore.search_bm25(vault, _word(0), 3, scope="kb", repair=True)
        epistemic_graph.EpistemicGraphIndex(vault).rebuild_all()
        memory_refs.ReferenceIndex(vault).rebuild_all()
        indexed = time.perf_counter()
        _stop_writer()
        with _settings(**{OPERATOR_ENV: OPERATOR_SECRET}), contextlib.redirect_stdout(io.StringIO()):
            if (
                cli._store_mode_main(
                    ["migrate", "--vault", str(vault), "--apply", "--why", "harness"]
                )
                != 0
            ):
                raise RuntimeError("the vault did not migrate to store mode")
        migrated = time.perf_counter()
    manager = writer_lease.get_manager()
    store_runtime.serve(vault, manager)
    # The service starts the renewer with its lifecycle; without it the lease lapses during read-only turns
    # and a turn reacquires the store, a cost the shipped service never pays.
    manager.start_renewer()
    rows = [SimpleNamespace(path=path, title=Path(path).stem) for path in named]
    external = RequestPrincipal(audience_id="external", surface="mcp")

    def stage(turn: str, selection: dict) -> tuple[list, str]:
        # What activation builds for a restricted caller: its release view, one admission over it,
        # and the request's read snapshot. The checkpoint is the catalogue's own.
        with request_scope(external), store_read.request_snapshot(vault, catch_up=True):
            view = egress.reader_view(vault, keep=egress.visible_page_filter(vault))
            admission = working_set_runtime.request_admission(
                vault, view, lifecycle_statuses.Basis(vault)
            )
            return working_set_runtime.lexical_evidence(
                vault,
                turn,
                rows,
                limit=8,
                recall_checkpoint=None,
                selection=selection,
                query_context=admission,
            )

    setup = {
        "build_s": migrated - started,
        "build_and_index_s": indexed - started,
        "store_migration_s": migrated - indexed,
    }
    def clear_term_cache() -> None:
        store = lexstore.get_store(vault)
        with store._term_frequency_cache_lock:
            store._admitted_statistics.clear()
            store._admitted_bases.clear()

    return _Arm(vault, named, _vocabulary(script), len(paths), stage, lambda: None, setup, clear_term_cache)


class _Load:
    """Hold busy workers across the timing or release one identical upload burst per query pass."""

    def __init__(self, arm: _Arm, busy: int, uploads: int, seed: int) -> None:
        self.arm, self.busy, self.uploads, self.seed = arm, busy, uploads, seed
        self.stop = threading.Event()
        self.threads: list[threading.Thread] = []
        self.completed = 0
        self.unknown = 0
        self.failed: dict[str, int] = {}
        self.contended_turns: list[list[int]] = []

    def __enter__(self) -> _Load:
        self.threads = [threading.Thread(target=self._spin, daemon=True) for _ in range(self.busy)]
        try:
            for thread in self.threads:
                thread.start()
            if self.threads:
                time.sleep(RAMP_SECONDS)
        except BaseException:
            self._stop()
            raise
        return self

    def __exit__(self, *_exc: object) -> None:
        self._stop()

    def _stop(self) -> None:
        self.stop.set()
        for thread in self.threads:
            if thread.ident is not None:
                thread.join()

    def _spin(self) -> None:
        # Pure Python, so it holds the GIL until the switch interval hands it on.
        value = 0
        while not self.stop.is_set():
            for _ in range(2000):
                value = (value * 31 + 7) % 1000003

    @contextlib.contextmanager
    def burst(self, attempt: int, turns: list[_Turn]) -> Iterator[None]:
        if not self.uploads:
            yield
            return
        ready = threading.Barrier(self.uploads + 1, timeout=120)
        with ThreadPoolExecutor(max_workers=self.uploads) as pool:
            sent = [
                pool.submit(self._upload, attempt * self.uploads + index, ready)
                for index in range(self.uploads)
            ]
            first = len(turns)
            ready.wait()
            yield
            results = [future.result() for future in sent]
            # Completing both uploads during one pass can still leave most turns idle.
            start = max(began for began, _, _ in results)
            end = min(finished for _, finished, _ in results)
            self.contended_turns.append([
                index for index, turn in enumerate(turns[first:])
                if max(turn.started, start) < min(turn.finished, end)
            ])
            for _, _, error in results:
                if error is None:
                    self.completed += 1
                elif error == "unknown":
                    self.unknown += 1
                else:
                    self.failed[error] = self.failed.get(error, 0) + 1
        self.arm.settle()

    def _upload(self, serial: int, ready: threading.Barrier) -> tuple[float, float, str | None]:
        from evermatter import preserve, server_transfer
        from evermatter.governance.principal import library_scope

        rng = random.Random(f"{self.seed}-{serial}")
        data = f"# Upload {serial}\n\n{' '.join(rng.choices(self.arm.words, k=UPLOAD_WORDS))}\n".encode()
        with library_scope():
            ready.wait()
            started = time.perf_counter()
            try:
                receipt = server_transfer._preserve_under_guard(
                    self.arm.vault,
                    preserve.preserve_stream,
                    scope="Harness",
                    category="Uploads",
                    filename=f"upload-{serial:06d}.md",
                    stream=io.BytesIO(data),
                    description=None,
                    max_bytes=len(data),
                    raw_protection=False,
                    media_pending=True,
                    diarize=None,
                )
            except Exception as error:  # noqa: BLE001 - all failed attempts disqualify the measurement
                return started, time.perf_counter(), str(getattr(error, "code", type(error).__name__))
            # The preservation receipt can be unknown even after a write commits.
            if receipt.get("state") not in {"stored", "already_stored"}:
                return started, time.perf_counter(), "unknown"
            return started, time.perf_counter(), None

    def report(self) -> dict[str, Any] | None:
        if not self.uploads:
            return None
        return {
            "uploads_completed": self.completed,
            "uploads_unknown": self.unknown,
            "uploads_failed": dict(self.failed),
            "turns_during_all_uploads_by_pass": self.contended_turns,
        }


class _Turn(NamedTuple):
    started: float
    finished: float
    wall_ms: float
    cpu_ms: float
    switches: int | None
    spans: dict[str, float]
    span_cpu: dict[str, float]


_TOKENS = itertools.count()


def _measure(
    stage: Callable[[str, dict], tuple[list, str]], turn: str, selection: dict
) -> tuple[list[tuple[str, float]], str, _Turn]:
    """Run the stage once and return its scored hits, its answer and what it cost: wall and thread CPU time,
    voluntary context switches of this thread, and the call's spans, read from the trace the service records."""
    from evermatter import working_set_runtime

    token = f"activation-lexical-latency-{next(_TOKENS)}"
    handle = call_spans.MCP_CALL_TOKEN.set(token)
    original = working_set_runtime._lexical_query
    scored = []

    def capture(*args, **kwargs):
        result = original(*args, **kwargs)
        if call_spans.MCP_CALL_TOKEN.get() == token:
            scored.extend(result.value or ())
        return result

    # Activation's Hit exposes rank only. Capture its input before it drops the scores.
    working_set_runtime._lexical_query = capture
    before = call_spans.thread_waits()
    cpu = time.thread_time()
    started = time.perf_counter()
    try:
        hits, state = stage(turn, selection)
    finally:
        finished = time.perf_counter()
        cpu = (time.thread_time() - cpu) * 1000.0
        working_set_runtime._lexical_query = original
        after = call_spans.thread_waits()
        switches = None if before is None or after is None else after - before
        call_spans.MCP_CALL_TOKEN.reset(handle)
    records = call_spans.pop_call_spans(token) or ()
    spans = {record["name"]: float(record["ms"]) for record in records}
    span_cpu = {
        record["name"]: record["fields"][call_spans.THREAD_CPU_US] / 1000
        for record in records if call_spans.THREAD_CPU_US in record.get("fields", {})
    }
    if QUERY_SPAN in spans:
        staged = sum(spans.get(stage_name, 0.0) for stage_name in LexicalStage)
        # Spans are rounded to 0.01 ms each, so their sum can pass the whole by a few hundredths.
        spans[OTHER_SPAN] = round(max(0.0, spans[QUERY_SPAN] - staged), 2)
    by_path = dict(scored)
    ranked = [(hit.path, by_path[hit.path]) for hit in hits]
    wall = (finished - started) * 1000.0
    return ranked, state, _Turn(started, finished, wall, cpu, switches, spans, span_cpu)


def _quantiles(values: list[float], digits: int) -> tuple[float | None, float | None]:
    if not values:
        return None, None
    return round(percentile(values, 0.50), digits), round(percentile(values, 0.95), digits)


def _time_shape(
    arm: _Arm, cases, repeat: int, *, bounded: bool, load: _Load | None = None,
) -> dict[str, Any]:
    from evermatter import working_set_runtime

    original = working_set_runtime.lexical_term_budget
    if not bounded:
        working_set_runtime.lexical_term_budget = lambda: None
    turns: list[_Turn] = []
    cold: list[_Turn] = []
    unavailable = cold_unavailable = 0
    first = 0
    kept: list[int] = []
    dropped: list[int] = []
    ranking = hashlib.sha256()
    cold_ranking = hashlib.sha256()
    try:
        # One extra pass for the bounded shape with ranking caches emptied before each turn.
        cold_pass = bounded and arm.clear_term_cache is not None and not (load and load.uploads)
        for attempt in range(repeat + int(cold_pass)):
            with load.burst(attempt, turns) if load else contextlib.nullcontext():
                for turn, target in cases:
                    selection: dict = {}
                    if attempt == repeat and arm.clear_term_cache is not None:
                        arm.clear_term_cache()
                    hits, state, measured = _measure(arm.stage, turn, selection)
                    is_cold = attempt == repeat
                    digest = cold_ranking if is_cold else ranking
                    digest.update(json.dumps([state, [(path, float(score).hex()) for path, score in hits]]).encode())
                    if is_cold:
                        cold_unavailable += state != "available"
                        cold.append(measured)
                        continue
                    turns.append(measured)
                    if state != "available":
                        unavailable += 1
                        continue
                    first += bool(hits) and hits[0][0] == target
                    if selection:
                        kept.append(selection["terms_kept"])
                        dropped.append(selection["terms_dropped"])
    finally:
        working_set_runtime.lexical_term_budget = original
    wall = [turn.wall_ms for turn in turns]
    summary: dict[str, Any] = {
        "samples": len(turns), "available": len(turns) - unavailable, "unavailable": unavailable,
        "cold_samples": len(cold), "cold_unavailable": cold_unavailable,
        "ranking_sha256": ranking.hexdigest(),
        "cold_ranking_sha256": cold_ranking.hexdigest() if cold else None,
    }
    summary["p50_ms"], summary["p95_ms"] = _quantiles(wall, 1)
    summary["max_ms"] = round(max(wall), 1) if wall else None
    summary["cold_p50_ms"], summary["cold_p95_ms"] = _quantiles([turn.wall_ms for turn in cold], 1)
    summary["cold_cpu_p50_ms"], summary["cold_cpu_p95_ms"] = _quantiles([turn.cpu_ms for turn in cold], 1)
    summary["named_page_first"] = (
        round(first / len(turns), 3) if turns and any(target for _turn, target in cases) else None
    )
    summary["mean_units_kept"] = round(statistics.mean(kept), 1) if kept else None
    summary["mean_units_dropped"] = round(statistics.mean(dropped), 1) if dropped else None
    summary["cpu_p50_ms"], summary["cpu_p95_ms"] = _quantiles([turn.cpu_ms for turn in turns], 1)
    summary["vcsw_p50"], summary["vcsw_p95"] = _quantiles(
        [float(turn.switches) for turn in turns if turn.switches is not None], 0
    )
    for name in SPAN_NAMES:
        recorded = [turn.spans[name] for turn in turns if name in turn.spans]
        summary[f"{name}.p50_ms"], summary[f"{name}.p95_ms"] = _quantiles(recorded, 2)
        # Turns that recorded the span: a stage this path never runs is absent, not zero.
        summary[f"{name}.recorded"] = len(recorded)
        cpu = [turn.span_cpu[name] for turn in turns if name in turn.span_cpu]
        summary[f"{name}.cpu_p50_ms"], summary[f"{name}.cpu_p95_ms"] = _quantiles(cpu, 2)
        cold_cpu = [turn.span_cpu[name] for turn in cold if name in turn.span_cpu]
        summary[f"cold.{name}.cpu_p50_ms"], summary[f"cold.{name}.cpu_p95_ms"] = _quantiles(cold_cpu, 2)
        summary[f"cold.{name}.cpu_recorded"] = len(cold_cpu)
    return summary


def _host_state() -> dict[str, Any]:
    """The time and the host's load now: UTC time, the 1-minute load average and the CPU count."""
    try:
        load = round(os.getloadavg()[0], 2)
    except (AttributeError, OSError):
        load = None
    return {
        "utc": datetime.datetime.now(datetime.UTC).isoformat(timespec="seconds"),
        "load_1m": load,
        "cpus": os.cpu_count(),
    }


def _spread(values: list[float | None]) -> dict[str, float] | None:
    """min, median and max over the pairs that know the value; None when none does."""
    known = [value for value in values if value is not None]
    if not known:
        return None
    return {
        "min": min(known),
        "median": statistics.median(known),
        "max": max(known),
        "pairs": len(known),
    }


def _compare(raw: list[dict], contention: str, repeat: int) -> dict[str, Any]:
    """Summarise every attempted turn. A failed or uncontended replay cannot select a winner."""
    busy, uploads = CONTENTIONS[contention]
    valid = True
    for record in raw:
        for shape in SHAPES:
            metrics = record[shape]
            load = record["load"][shape]
            if metrics["unavailable"] or metrics["cold_unavailable"]:
                valid = False
            if uploads and (
                load["uploads_failed"] or load["uploads_unknown"] or load["uploads_completed"] != uploads * repeat
                or len(load["turns_during_all_uploads_by_pass"]) != repeat
                or not all(load["turns_during_all_uploads_by_pass"])
            ):
                valid = False
    return {
        "busy_threads": busy,
        "upload_threads": uploads,
        "pairs": len(raw),
        "complete_replay": valid,
        "window": {
            "start": raw[0]["window"][raw[0]["order"][0]]["start"],
            "end": raw[-1]["window"][raw[-1]["order"][-1]]["end"],
        },
        **{
            shape: {
                metric: _spread([r[shape][metric] for r in raw])
                for metric in raw[0][shape] if not metric.endswith("_sha256")
            }
            for shape in SHAPES
        },
        "raw": raw,
    }


def run(
    pages: int, turns: int, repeat: int, turn_words: int, seed: int, *,
    contentions: tuple[str, ...] = ("none",), pairs: int = 1, **options: Any,
) -> dict:
    """Give each side of each pair a new interpreter, vault, catalogue and service."""
    from evermatter.env_compat import SETTING_PREFIXES

    if min(turns, repeat, pairs) < 1:
        raise ValueError("turns, repeat and pairs must be positive")
    # Ctrl-C can interrupt any join. An upload thread must never share a process with the caller's lease.
    env = {key: value for key, value in os.environ.items() if not key.startswith(SETTING_PREFIXES)}
    # The only mutating condition runs last, even if the command line lists it first or twice.
    ordered = sorted(dict.fromkeys(contentions), key=lambda name: CONTENTIONS[name][1])
    settings = dict(pages=pages, turns=turns, repeat=repeat, turn_words=turn_words, seed=seed,
                    contentions=ordered, **options)
    records: dict[str, list[dict]] = {name: [] for name in ordered}
    builds = []
    outside: list[dict] = []
    held: list[dict] | None = []
    for pair in range(pairs):
        order = SHAPES if pair % 2 == 0 else SHAPES[::-1]
        for rows in records.values():
            rows.append({"pair": pair + 1, "order": list(order), "load": {}, "window": {}})
        for shape in order:
            # A background rebuild can outlive the child's scratch context during interpreter shutdown.
            with tempfile.TemporaryDirectory(prefix="lexical-home-") as home:
                isolated = dict(
                    env, HOME=home, USERPROFILE=home, LOCALAPPDATA=home, APPDATA=home,
                    XDG_STATE_HOME=home, XDG_CONFIG_HOME=home, XDG_CACHE_HOME=home,
                )
                child = subprocess.run(
                    [sys.executable, "-I", "-B", str(Path(__file__).resolve()), "--measure-arm"],
                    input=json.dumps(dict(settings, shape=shape)).encode(),
                    env=isolated, stdout=subprocess.PIPE, check=True,
                )
            report = json.loads(child.stdout)
            outside.extend(report.pop("outside_reads"))
            child_held = report.pop("held_outside")
            held = None if held is None or child_held is None else held + child_held
            builds.append({"pair": pair + 1, "shape": shape, "setup_seconds": report.pop("setup_seconds"),
                           "rss_peak_mib": report.pop("rss_peak_mib"),
                           "writer_fenced_at_stop": report.pop("writer_fenced_at_stop")})
            for name, result in report.pop("conditions").items():
                row = records[name][-1]
                row[shape] = result["metrics"]
                row["load"][shape] = result["load"]
                row["window"][shape] = result["window"]
        print(f"  pair {pair + 1}/{pairs} done", file=sys.stderr, flush=True)

    conditions = {name: _compare(rows, name, repeat) for name, rows in records.items()}
    baseline = conditions.get("none") or next(iter(conditions.values()))
    setup = {key: statistics.median(b["setup_seconds"][key] for b in builds)
             for key in builds[0]["setup_seconds"]}
    return {
        **report,
        "pairs": pairs,
        "builds": builds,
        "build_seconds": setup["build_s"],
        "setup_seconds": setup,
        "rss_peak_mib": {
            key: max((b["rss_peak_mib"][key] for b in builds if b["rss_peak_mib"][key] is not None), default=None)
            for key in ("after_build", "end")
        },
        **{
            shape: {metric: None if value is None else value["median"] for metric, value in baseline[shape].items()}
            for shape in SHAPES
        },
        "conditions": conditions,
        "outside_reads": outside,
        "held_outside": held,
    }


SCRATCH_PREFIX = "exomem-activation-lexical-"


def _measure_arm(
    pages: int,
    turns: int,
    repeat: int,
    turn_words: int,
    seed: int,
    *,
    script: str = "latin",
    shared: int = 0,
    common: bool = False,
    arm: str = "file",
    contentions: tuple[str, ...] = ("none",),
    shape: str,
) -> dict:
    from evermatter import runtime_resources

    build = {"file": _file_arm, "store": _store_arm}[arm]
    with scratch_root.scratch_root(SCRATCH_PREFIX) as base:
        audit = ReadAudit()
        audit.confine(base)
        interval, home = sys.getswitchinterval(), os.getcwd()
        os.chdir(base)
        try:
            with _environment(base), contextlib.ExitStack() as stack:
                # The service's own switch interval, so contention meets the GIL as it does there.
                stack.callback(sys.setswitchinterval, interval)
                switch_ms = runtime_resources.configure_gil_switch_interval() * 1000.0
                built = build(base, pages, seed, script, shared, stack)
                after_build = _peak_rss_mib()
                audit.sample_held()
                cases = build_turns(
                    built.named, turns, turn_words, seed, script=script, common=common
                )
                conditions = {}
                for name in contentions:
                    # Use the same warm-up before both shapes. Only the last condition can change the vault.
                    _time_shape(built, cases[:1], 1, bounded=False)
                    _time_shape(built, cases[:1], 1, bounded=True)
                    start = _host_state()
                    with _Load(built, *CONTENTIONS[name], seed) as load:
                        metrics = _time_shape(built, cases, repeat, bounded=shape == "bounded", load=load)
                    conditions[name] = {
                        "metrics": metrics, "load": load.report(), "window": {"start": start, "end": _host_state()},
                    }
                    audit.sample_held()
                peak = _peak_rss_mib()
        finally:
            os.chdir(home)
            audit.release()
    return {
        "arm": arm,
        "pages": built.pages,
        "anchors": len(built.named),
        "turns": len(cases),
        "turn_words": turn_words,
        "script": script,
        "shared": shared,
        "common_turn": common,
        "switch_interval_ms": round(switch_ms, 3),
        "setup_seconds": {name: round(value, 1) for name, value in built.setup.items()},
        "rss_peak_mib": {"after_build": after_build, "end": peak},
        "conditions": conditions,
        "outside_reads": audit.report(),
        "outside_reads_scope": audit.SCOPE,
        "held_outside": audit.report_held(),
        "held_outside_scope": audit.HELD_SCOPE,
        "writer_fenced_at_stop": list(_FENCED_AT_STOP),
    }


def _cell(value: dict[str, float] | None, digits: int = 1) -> str:
    if value is None:
        return "-"
    return "/".join(f"{value[key]:.{digits}f}" for key in ("min", "median", "max"))


#: The rows a text report prints, as (label, metric, digits); every metric is in `--json`.
_TEXT_ROWS = (
    ("p50 ms", "p50_ms", 1),
    ("p95 ms", "p95_ms", 1),
    ("cold p95 ms", "cold_p95_ms", 1),
    ("cpu p50 ms", "cpu_p50_ms", 1),
    ("cold cpu p50 ms", "cold_cpu_p50_ms", 1),
    ("vcsw p50", "vcsw_p50", 0),
    ("named first", "named_page_first", 3),
    ("turns unanswered", "unavailable", 0),
    *((f"{name} p50", f"{name}.p50_ms", 2) for name in SPAN_NAMES),
    *((f"cold {name} CPU p50", f"cold.{name}.cpu_p50_ms", 2) for name in SPAN_NAMES),
)


def _print_report(report: dict) -> None:
    rss = report["rss_peak_mib"]["end"]
    peak = "unavailable" if rss is None else f"{rss} MiB"
    print(
        f"\n{report['arm']} arm: {report['pages']} pages, {report['anchors']} anchors, {report['turns']} turns "
        f"of ~{report['turn_words']} {report['script']} words, rare words on {report['shared']} other anchors"
        f"{', common words only' if report['common_turn'] else ''} (built in {report['build_seconds']}s, "
        f"switch interval {report['switch_interval_ms']} ms, peak RSS {peak})"
    )
    for name, condition in report["conditions"].items():
        window = condition["window"]
        print(
            f"\n  contention {name}: {condition['pairs']} A/B pairs, min/median/max; A unbounded, B bounded"
            f"\n  window {window['start']['utc']} to {window['end']['utc']}, host load (1 min) "
            f"{window['start']['load_1m']} then {window['end']['load_1m']} on {window['start']['cpus']} CPUs"
        )
        if not condition["complete_replay"]:
            print("  Incomplete replay. Check unanswered turns and upload overlap before comparing timings.")
        print(f"  {'':>22}  {'A':>26}  {'B':>26}")
        for label, metric, digits in _TEXT_ROWS:
            cells = [_cell(condition[shape][metric], digits) for shape in SHAPES]
            if any(cell != "-" for cell in cells):
                print(f"  {label:>22}  {cells[0]:>26}  {cells[1]:>26}")
        loads = [load for record in condition["raw"] for load in record["load"].values() if load]
        if loads:
            failed: dict[str, int] = {}
            for load in loads:
                for code, count in load["uploads_failed"].items():
                    failed[code] = failed.get(code, 0) + count
            print(
                f"  uploads completed {sum(load['uploads_completed'] for load in loads)}, "
                f"unknown {sum(load['uploads_unknown'] for load in loads)}, failed {failed or 0}"
            )
    reads = report["outside_reads"]
    print(
        f"\n  outside paths observed by the Python audit: {'not audited' if reads is None else len(reads)}"
    )
    if reads is not None:
        print(report["outside_reads_scope"])
    for read in (reads or [])[:20]:
        print(f"    {read['event']} {read['path']}")
    held = report["held_outside"]
    print(f"\n  files held outside scratch, as the kernel names them: {'not sampled' if held is None else len(held)}")
    if held is not None:
        print(report["held_outside_scope"])
    for item in (held or [])[:20]:
        print(f"    {item['kind']} {item['path']}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--pages", type=int, default=DEFAULT_PAGES)
    parser.add_argument("--turns", type=int, default=DEFAULT_TURNS)
    parser.add_argument("--repeat", type=int, default=DEFAULT_REPEAT)
    parser.add_argument("--turn-words", type=int, default=DEFAULT_TURN_WORDS)
    parser.add_argument("--seed", type=int, default=4)
    parser.add_argument("--script", choices=("latin", "japanese"), default="latin")
    parser.add_argument("--shared", type=int, default=0)
    parser.add_argument("--common-turn", action="store_true")
    parser.add_argument("--arm", choices=(*ARMS, "both"), default="both")
    parser.add_argument(
        "--contention", nargs="+", choices=tuple(CONTENTIONS), default=list(CONTENTIONS)
    )
    parser.add_argument("--pairs", type=int, default=DEFAULT_PAIRS)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    if args.pairs < 1:
        parser.error("--pairs must be at least one")
    reports = {
        arm: run(
            args.pages,
            args.turns,
            args.repeat,
            args.turn_words,
            args.seed,
            script=args.script,
            shared=args.shared,
            common=args.common_turn,
            arm=arm,
            contentions=tuple(args.contention),
            pairs=args.pairs,
        )
        for arm in (ARMS if args.arm == "both" else (args.arm,))
    }
    if args.json:
        print(json.dumps(reports, indent=2))
    else:
        for report in reports.values():
            _print_report(report)
    return 0


if __name__ == "__main__":
    if sys.argv[1:] == ["--measure-arm"]:
        from evermatter.env_compat import SETTING_PREFIXES

        # Apply the same isolation if the worker entry point is called directly.
        for name in tuple(os.environ):
            if name.startswith(SETTING_PREFIXES):
                del os.environ[name]
        # Scratch cleanup can print diagnostics. The parent reads one JSON document from stdout.
        with contextlib.redirect_stdout(sys.stderr):
            report = _measure_arm(**json.load(sys.stdin))
        print(json.dumps(report))
    else:
        raise SystemExit(main())

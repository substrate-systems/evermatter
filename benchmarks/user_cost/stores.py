"""One invented vault in two forms, files and store, with the same pages, collections and vectors in both.

`python -m user_cost.stores` builds it. The form in files is a cell's: `cell_init` makes it, `scripts/synth_vault.py`
fills it, and the public command for records makes the collections. The form in a store is a copy of that one,
which the product's own migration brings into store mode, and which a worker then serves until nothing is owed.

A run never works on the built vault: `lay_out` puts a fresh copy at a place of its own.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from contextlib import closing
from pathlib import Path
from typing import Any

from .box import REPOSITORY, WORK

LIVE = WORK / "live"
MODES = ("files", "store")
ROWS = 200
#: A sentence that an edit can replace: a line of prose without a link, of a length that stands only once.
LINE = re.compile(r"[A-Z][^\[\]\n]{11,}")
#: The Source that a page cites, in its header.
CITED = re.compile(r'^sources:\n  - "\[\[[^\n]*\]\]"\n', re.MULTILINE)
#: How long a store may take to come to rest, and for how long nothing may move then.
REST_SECONDS, STILL_SECONDS = 1800.0, 2.0
_QUEUES = ("store_derivation_queue", "store_projection_queue", "scope_set_queue", "sensitivity_owed")
#: Where the pages lie. `synth_vault.py` makes each one an insight, and the product takes a save only of an insight that lies
#: in a folder of notes. In its other folders each save would be refused, in every arm.
FOLDERS = ("Notes/Insights", "Notes/Patterns", "Notes/Failures")
#: The two collections: a register of what a workshop lends, and one of what lies in the beds of a garden.
COLLECTIONS = (
    {"name": "Tool loans", "key": "loan", "text": "tool", "number": "days", "prefix": "loan"},
    {"name": "Garden beds", "key": "bed", "text": "mark", "number": "height", "prefix": "bed"},
)


class Outside:
    """In place of a box, for a vault that is only built: nothing is measured then."""

    @staticmethod
    def popen(args: Sequence[Any], **kw: Any) -> subprocess.Popen:
        return subprocess.Popen([*map(str, args)], **kw)


# -- what a store still has to do -------------------------------------------------------------------------------------


def databases(root: Path) -> list[Path]:
    return sorted(path for path in (root / "state").rglob("*.sqlite") if path.is_file())


def state_directory(root: Path) -> Path:
    from evermatter import state_paths

    return root / "state" / state_paths.vault_state_key(root / "vault")


def _count(link: sqlite3.Connection, table: str, where: str = "") -> int:
    if link.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is None:
        return 0
    return link.execute(f'SELECT count(*) FROM "{table}"{where}').fetchone()[0]  # noqa: S608 - names of this module


def owed(root: Path) -> dict[str, int]:
    """The work that the databases of the vault name as still to be done. It reads, and takes no lock that a writer
    waits for."""
    found: dict[str, int] = {}
    for path in databases(root):
        with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)) as link:
            for table in _QUEUES:
                columns = {row[1] for row in link.execute(f'PRAGMA table_info("{table}")')}
                found[table] = found.get(table, 0) + _count(
                    link, table, " WHERE failed_code IS NULL" if "failed_code" in columns else "")
            found["vectors"] = found.get("vectors", 0) + _count(link, "store_page_vectors", " WHERE owed = 1")
    found["unstamped"] = _unstamped(root)
    return {name: count for name, count in found.items() if count}


def _unstamped(root: Path) -> int:
    """The pages of a store whose vectors nobody has compared with it yet. No queue names them: they only lack a line, and
    until the last of them has one a search says that it is still starting up."""
    from evermatter.vault_store import vectors as product

    paths: dict[str, set[str]] = {"store_pages": set(), "store_page_vectors": set()}
    for path in databases(root):
        with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)) as link:
            for table, column in (("store_pages", "path"), ("store_page_vectors", "file_path")):
                if _count(link, table):
                    paths[table] |= {name for (name,) in link.execute(f'SELECT {column} FROM "{table}"')}  # noqa: S608
    return sum(product.embeddable(name) for name in paths["store_pages"] - paths["store_page_vectors"])


def _signs(root: Path) -> dict[str, tuple[int, int]]:
    """The size and the time of each file of the vault and its state. The coordinator's lease is renewed all the time."""
    found = {}
    for part in ("vault", "state"):
        for folder, _, names in os.walk(root / part):
            for name in names:
                path = os.path.join(folder, name)
                try:
                    file = os.lstat(path)
                except OSError:
                    continue
                if not name.startswith("writer-leases") and not name.endswith("-shm"):
                    found[path] = (file.st_size, file.st_mtime_ns)
    return found


def rest(root: Path, seconds: float = REST_SECONDS, still: float = STILL_SECONDS,
         alive: Callable[[], object] = lambda: None) -> float:
    """Wait until the vault owes nothing and none of its files has moved for ``still`` seconds; how long that took."""
    begun = moved = time.monotonic()
    last: Any = None
    while True:
        alive()
        try:
            left = owed(root)
        except sqlite3.OperationalError as busy:
            left = {str(busy): 1}
        seen = _signs(root)
        clock = time.monotonic()
        if left or seen != last:
            moved = clock
        elif clock - moved >= still:
            return clock - begun
        if clock - begun > seconds:
            names = [name for name, sign in seen.items() if (last or {}).get(name) != sign]
            raise TimeoutError(f"after {seconds:.0f} s the vault owes {left} and these files move: {names[:5]}")
        last = seen
        time.sleep(0.25)


# -- copies ------------------------------------------------------------------------------------------------------------


def _copy(source: Path, target: Path) -> None:
    """Copy a root, and give its state directory the name that belongs to the new path."""
    target.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["cp", "-a", "--reflink=auto", source, target], check=True)
    old, new = state_directory(source).name, state_directory(target)
    if (target / "state" / old).is_dir() and old != new.name:
        (target / "state" / old).rename(new)
        # A state names the vault that it belongs to. The product's own restore of a cell binds it in the same way.
        manifest = new / ".state-migration.json"
        said = json.loads(manifest.read_text(encoding="utf-8"))
        manifest.write_text(json.dumps({**said, "vault_identity": new.name}, indent=1, sort_keys=True) + "\n",
                            encoding="utf-8")


def lay_out(folder: Path, mode: str, place: str) -> Path:
    """A fresh copy of the built vault ``<folder>/<mode>/root``, at the place of this name."""
    source, target = Path(folder) / mode / "root", LIVE / place
    if target.exists():
        # What an earlier run left at this place is a copy, made here; the built vault is elsewhere.
        if (target / "vault").is_dir():
            _require_idle(target)
        shutil.rmtree(target)
    rest(source, 120, 0.5)
    _copy(source, target)
    return target


def _require_idle(root: Path) -> None:
    """A place whose processes still run is somebody's run."""
    mark = f"{root}/".encode()
    for entry in Path("/proc").glob("[0-9]*"):
        try:
            if mark in (entry / "cmdline").read_bytes():
                raise RuntimeError(f"process {entry.name} still serves {root}")
        except OSError:
            continue


# -- building ----------------------------------------------------------------------------------------------------------


def words() -> tuple[str, ...]:
    """What pages and rows are about, and what a plan asks for."""
    from . import encoder

    return encoder.WORDS[-31:]


def sentences(notes: int, seed: int) -> list[str]:
    """One for each page, with six of the words: some words stand in many pages and some in few, as in any text."""
    chance = random.Random(f"{seed}:sentences")
    known = words()
    weights = [1 / (place + 3) for place in range(len(known))]
    found = []
    for number in range(notes):
        one, two, three, four, five, six = chance.choices(known, weights, k=6)
        found.append(f"Walk {number} went from the {one} to the {two}, past the {three} and the {four}, with a {five} and a {six}.")
    return found


def _write(root: Path, notes: int, seed: int) -> None:
    """In a process of its own: the scaffold of a cell, and its pages. Each gets a sentence of its own, because the pages
    of `synth_vault.py` are all of the same few words: a search would find nothing, or every page alike. Every second page
    cites no Source."""
    sys.path.insert(0, str(REPOSITORY / "scripts"))
    import synth_vault

    from evermatter import cell_init

    cell_init.run_cell_init(root / "vault", host_root=root / "home")
    synth_vault.FOLDERS = FOLDERS
    pages = synth_vault.gen_dense_vault(
        root / "vault", notes, seed=seed, ids=True, observations=True, sources=max(1, notes // 20))
    for number, (path, sentence) in enumerate(zip(pages, sentences(notes, seed), strict=True)):
        page = root / "vault" / path
        head, above, rest = page.read_text(encoding="utf-8").partition("\n## Related\n")
        if number % 2:
            head, cited = CITED.subn("", head, count=1)
            above = above if cited else ""
        if not above:
            raise RuntimeError(f"{path} has no place for its sentence, or cites no Source")
        page.write_text(f"{head}\n{sentence}\n{above}{rest}", encoding="utf-8")
    (root / "pages.json").write_text(json.dumps(pages))


def _embed(root: Path) -> None:
    """In a process of its own: the vectors of every page, as `maintain --rebuild-embeddings` makes them."""
    from evermatter import embeddings, layout

    layout.bind(root / "vault")
    if not embeddings.get_embedding_index(root / "vault").rebuild_all():
        raise RuntimeError("no page got a vector")


def _migrate(root: Path) -> None:
    """In a process of its own: the product's migration, as a new vault takes it. Without a backup, for this is a copy."""
    from evermatter import layout
    from evermatter.governance.principal import library_scope
    from evermatter.vault_store import default_migration, mode

    layout.bind(root / "vault")
    with library_scope():
        done = default_migration.migrate_new_vault(root / "vault", why="A copy to measure")
        if not mode.store_mode_active(root / "vault"):
            raise RuntimeError(f"the vault did not enter store mode: {done}")
    print(json.dumps(done, default=str))


def _run(step: str, python: Path, environment: dict[str, str], root: Path, *more: str) -> None:
    path = os.pathsep.join(str(REPOSITORY / part) for part in ("src", "benchmarks"))
    done = subprocess.run([python, "-m", "user_cost.stores", "--step", step, "--out", root, *more],
                          env={**environment, "PYTHONPATH": path}, capture_output=True, text=True, check=False)
    if done.returncode:
        raise RuntimeError(f"{step} failed\n{done.stdout[-2000:]}\n{done.stderr[-4000:]}")


def rows(collection: dict[str, Any]) -> list[dict[str, Any]]:
    """The number of a row lies between 1 and the count of rows, because a plan takes its bounds from there, and the text
    is one of the words that a plan asks for: so a filter finds some rows, not none and not all."""
    texts = words()
    return [{collection["key"]: f"{collection['prefix']}-{number:03d}", collection["text"]: texts[number % len(texts)],
             collection["number"]: number * 7 % ROWS + 1} for number in range(ROWS)]


def _collect(root: Path) -> None:
    """In a process of its own: the collections, by the product's public command, fifty rows to a call. A running cell
    offers its rows one at a time only, which in files is slow."""
    from evermatter import commands, layout
    from evermatter.governance.principal import library_scope

    vault = root / "vault"
    layout.bind(vault)
    source = min((vault / "Knowledge Base/Sources").glob("report-*.md")).relative_to(vault).as_posix()
    with library_scope():
        for collection in COLLECTIONS:
            name, items, why = collection["name"], rows(collection), "An invented register"
            commands.op_record_memory(vault, action="append", collection=name, item=items[0], why=why,
                                      new_collection={"natural_key": [collection["key"]]})
            for begin in range(1, ROWS, 50):
                guard = commands.op_record_memory(vault, action="query", collection=name, limit=1)["snapshot"]
                commands.op_record_memory(vault, action="bulk_upsert", collection=name, why=why, source=source,
                                          expected_container_hash=guard,
                                          rows=[{"item": item} for item in items[begin:begin + 50]])
            held = commands.op_record_memory(vault, action="query", collection=name, limit=1)["total_matched"]
            if held != ROWS:
                raise RuntimeError(f"{name} holds {held} rows instead of {ROWS}")


def _served(arm: Any, work: Callable[[Any], object]) -> None:
    """Serve a vault, do ``work`` through its tools, and let it come to rest before it stops. It rests before the work as
    well: what a fresh store still derives gives way to each question, so a store that is asked all the time is not ready."""
    arm.start(Outside())
    try:
        rest(arm.root, alive=arm.processes)
        work(arm)
        rest(arm.root, alive=arm.processes)
    except BaseException as error:
        error.add_note(arm.tail()[-6000:])
        raise
    finally:
        arm.stop()


def warm(arm: Any) -> None:
    """Ask one recall and one search until each is answered in full. A plan has neither of them. Nothing is measured yet, so
    each may take as long as a store may take to come to rest."""
    from .arms import answered

    answered(arm, {"tool": "recall_context", "arguments": {"turn": "Which lantern hangs at the bridge?"}}, REST_SECONDS)
    answered(arm, {"tool": "search_memory", "arguments": {"query": "lantern bridge"}}, REST_SECONDS)


def _clean(root: Path) -> None:
    """Take away what only the building needed, so that every arm begins with the same bytes."""
    for path in databases(root):
        with closing(sqlite3.connect(path)) as link:
            link.execute("PRAGMA wal_checkpoint(TRUNCATE)")  # a stopped worker leaves the log of some databases beside them
    for name in ("release", "logs", "ledger", "tmp", "auth-home", "arm.log", "service.log", "pages.json"):
        path = root / name
        shutil.rmtree(path) if path.is_dir() else path.unlink(missing_ok=True)


def vectors(root: Path) -> int:
    """How many vectors of pages the vault holds."""
    found = 0
    for path in databases(root):
        if path.name.startswith(".embeddings"):
            with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True)) as link:
                found += _count(link, "chunks")
    return found


def vector_bytes(root: Path) -> int:
    """What the vectors of pages take on disk, without the texts beside them."""
    found = 0
    for path in databases(root):
        if path.name.startswith(".embeddings"):
            with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True)) as link:
                if _count(link, "chunks"):
                    found += link.execute("SELECT sum(length(vector)) FROM chunks").fetchone()[0]
    return found


def sha256(root: Path) -> str:
    """Of a built vault: every file with its name. The logs beside a database are empty then, and come and go."""
    whole = hashlib.sha256()
    for path in sorted(path for path in root.rglob("*") if path.is_file() and not path.name.endswith(("-wal", "-shm"))):
        whole.update(str(path.relative_to(root)).encode() + b"\0" + hashlib.sha256(path.read_bytes()).digest())
    return whole.hexdigest()


def line_of(body: str) -> str:
    """The last line of prose that stands only once in a page: what an edit replaces."""
    for line in reversed(body.splitlines()):
        if LINE.fullmatch(line) and body.count(line) == 1:
            return line
    raise RuntimeError("a page has no line of prose that stands only once")


def pages(root: Path) -> list[dict[str, Any]]:
    """The notes, by the path that a tool takes and the title that they have, with the line that an edit replaces, and
    whether the page cites a Source."""
    import yaml

    found = []
    for path in json.loads((root / "pages.json").read_text()):
        _, head, body = (root / "vault" / path).read_text(encoding="utf-8").split("---\n", 2)
        about = yaml.safe_load(head)
        found.append({"path": path, "title": about["title"], "line": line_of(body), "cites": bool(about.get("sources"))})
    return found


def build(out: Path, *, notes: int, seed: int, model: Path | None = None, modes: Sequence[str] = MODES) -> Path:
    """Both forms of the vault below ``out``. A form that stands there already is an error. Without `files` among the
    ``modes`` no cell serves that form, which is then only what the other one is copied from."""
    from . import arms, encoder

    model = encoder.small() if model is None else model
    files, store = out / "files", out / "store"
    for folder in (files, store):
        if folder.exists():
            raise FileExistsError(17, "a vault was built here already", str(folder))
    root = files / "root"
    root.mkdir(parents=True)
    tool = arms.release(out / "tool", None, model, None)
    settings = arms.cell(root, model)
    (root / "tmp").mkdir()
    _run("write", tool, settings, root, "--notes", str(notes), "--seed", str(seed))
    _run("collect", tool, settings, root)
    _run("embed", tool, settings, root)
    listed = pages(root)
    if "files" in modes:
        _served(arms.make("cell", root, model=model), warm)
    _clean(root)
    said = {"notes": notes, "seed": seed, "mode": "files", "pages": listed, "words": list(words()),
            "collections": [{**{name: made[name] for name in ("name", "key", "text", "number")}, "rows": ROWS}
                            for made in COLLECTIONS],
            "vectors": vectors(root)}
    built = {"commit": arms.commit(), "encoder": encoder.label(model), "encoder_sha256": encoder.sha256(model)}
    _tell(files, said, built)
    if "store" in modes:
        root = store / "root"
        _copy(files / "root", root)
        coordinator = arms.Coordinator(root)
        try:
            (root / "tmp").mkdir()
            _run("migrate", tool, {**arms.personal(root, model, coordinator.url),
                                   arms.OPERATOR_SETTING: arms.OPERATOR}, root)
        finally:
            coordinator.close()
        _served(arms.make("worker", root, model=model), warm)
        _clean(root)
        _tell(store, {**said, "mode": "store", "vectors": vectors(root)}, built)
    shutil.rmtree(out / "tool")
    return out


def _tell(folder: Path, said: dict[str, Any], built: dict[str, Any]) -> None:
    (folder / "store.json").write_text(json.dumps(said) + "\n", encoding="utf-8")
    (folder / "built.json").write_text(json.dumps(built) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m user_cost.stores")
    parser.add_argument("--notes", type=int, default=3000)
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--encoder", type=Path, help="the folder of a served model; without it the small one is used")
    parser.add_argument("--step", choices=("write", "collect", "embed", "migrate"), help=argparse.SUPPRESS)
    given = parser.parse_args(argv)
    if given.step:
        {"write": lambda: _write(given.out, given.notes, given.seed), "embed": lambda: _embed(given.out),
         "collect": lambda: _collect(given.out), "migrate": lambda: _migrate(given.out)}[given.step]()
        return 0
    build(given.out.resolve(), notes=given.notes, seed=given.seed, model=given.encoder)
    return 0


if __name__ == "__main__":
    sys.exit(main())

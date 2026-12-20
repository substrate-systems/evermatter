"""One working copy of an arm's frozen inputs, put back to its prepared state before the arm's server starts.

The frozen inputs can be large, so an arm gets one working copy, prepared once. ``prepare`` keeps a second
copy of the prepared vault and state once the copy is warm and its Records store admitted: the vault with the
store's replica, the store, the semantic index, the lease coordinator's database and the derived state. Its
file signatures are the prepared baseline. ``restore`` puts back only what differs from that baseline, then
proves the copy matches it, or refuses; it never adopts a new baseline.

The Records store is served as the personal service serves it, under a writer-lease coordinator
(``incidents.store``): the arm's own, on loopback, which runs with the arm's server and stops before the next
restore. ``snapshot`` and ``case_changes`` let the runner check, after each case, that the session left the
served copy as it found it, apart from what the server writes by itself (``SERVER_OWN``). ``reset_turn_state``
puts back the per-turn state that a read writes and a later read answers from (``TURN_STATE``).
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Mapping
from contextlib import closing
from pathlib import Path

from evermatter import (
    brief_watermarks,
    context_catalogue,
    entity_evidence,
    original_fixity,
    review_state,
    served_context,
    working_set_heat,
    working_set_index,
)
from evermatter import vault as product_vault

from ..incidents.store import store_unit
from ..isolation import REPO_ROOT, child_env, server_alive
from ..workspace import RUN_DISK_GIB
from . import suite

SIDE_MODULE = "membench.outcome.vault.state_side"
BENCHMARKS = Path(__file__).resolve().parents[3]
#: The seeding copies the semantic index and the first warm-up builds the link graph of the whole vault.
SIDE_TIMEOUT_SECONDS = 3 * 60 * 60
SERVER_EXIT_SECONDS = 60
#: The interpreter's bytecode cache under the state root: rebuilt from source, so it carries nothing of a case.
UNTRACKED = ("pycache",)


class RestoreError(RuntimeError):
    """The working copy could not be put back to its prepared state; no later case may run on it."""


Tree = dict[str, tuple[int, int]]


def tree(directory: Path, skip: tuple[str, ...] = ()) -> Tree:
    """Every regular file under ``directory``: its relative path, size and modification time in ns.

    ``shutil.copy2`` keeps the time, so a file put back from its source matches the source here. A file
    removed between the listing and its read, such as a lock holder's note, is gone, so it is left out.
    """
    out: Tree = {}
    if not directory.exists():
        return out
    for path in directory.rglob("*"):
        relative = path.relative_to(directory)
        if relative.parts[0] in skip:
            continue
        try:
            info = path.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISREG(info.st_mode):
            out[relative.as_posix()] = (info.st_size, info.st_mtime_ns)
    return out


def _sync(target: Path, source: Path, want: Tree, keep: Callable[[str], bool]) -> int:
    """Make ``target`` hold exactly ``want`` (read from ``source``), leaving the paths ``keep`` names alone.

    Returns how many files it copied or removed.
    """
    have = tree(target)
    changed = 0
    for relative, signature in have.items():
        if keep(relative):
            continue
        if want.get(relative) != signature:
            (target / relative).unlink()
            changed += 1
    for path in sorted(target.rglob("*"), reverse=True):
        relative = path.relative_to(target).as_posix()
        if keep(relative):
            continue
        info = path.lstat()
        if stat.S_ISDIR(info.st_mode):
            if not any(path.iterdir()) and not (source / relative).is_dir():
                path.rmdir()
        elif not stat.S_ISREG(info.st_mode):
            # A socket, pipe or link a server left behind: nothing a case starts from holds one.
            path.unlink()
            changed += 1
    for relative in want:
        if not (target / relative).exists():
            (target / relative).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source / relative, target / relative)
            changed += 1
    return changed


Snapshot = dict[str, Tree]


def snapshot(work: Path) -> Snapshot:
    """The signatures of the working copy's vault and state, without the interpreter's bytecode cache."""
    return {
        "vault": tree(work / "vault"),
        "state": tree(work / "exomem-state", UNTRACKED),
    }


def as_snapshot(stored: dict) -> Snapshot:
    """A snapshot read back from JSON, whose signatures came back as lists."""
    return {
        side: {path: tuple(sig) for path, sig in files.items()} for side, files in stored.items()
    }


def differences(before: Snapshot, after: Snapshot) -> list[str]:
    """Each path, as ``vault/...`` or ``state/...``, that ``after`` adds, removes or changes against ``before``."""
    out = []
    for side in ("vault", "state"):
        old, new = before.get(side, {}), after.get(side, {})
        out += [f"{side}/{path}" for path in sorted(set(old) ^ set(new))]
        out += [f"{side}/{path}" for path in sorted(set(old) & set(new)) if old[path] != new[path]]
    return out


_JOURNALS = ("", "-wal", "-shm", "-journal")
#: The link graph's database, a derived file the server may keep rebuilding after search first answers.
GRAPH_SIDECAR = ".graph.sqlite"


def _family(*names: str) -> Callable[[str], bool]:
    """Whether a path's file is one of the SQLite databases ``names`` or one of their journal files."""
    files = {name + suffix for name in names for suffix in _JOURNALS}
    return lambda path: path.rpartition("/")[2] in files


#: What the arm's server writes by itself or records for each call, with the reason for each. No read tool
#: answers from these files, except ``read_instructions(section="activity")``, which reports the call ledger's
#: counts and times, never what a call asked or answered. Matched by the product's own state file names, a
#: closed set it fixes: a file the product renames shows up as a changed file, so the check fails closed.
SERVER_OWN: tuple[tuple[str, Callable[[str], bool]], ...] = (
    ("SQLite shared-memory index, holds no rows", lambda path: path.endswith("-shm")),
    (
        "lease coordinator and writer-lease bookkeeping",
        lambda path: path.startswith("state/leases/") or _family("lease-coordinator.sqlite")(path),
    ),
    ("server log", lambda path: path.startswith("state/logs/")),
    ("call ledger, one audit row per tool call", lambda path: path.startswith("state/ledger/")),
    (
        "disclosure receipt chain and its anchor, evidence of each released read",
        lambda path: "/_Governance/events/" in path or _family(".governance.sqlite")(path),
    ),
    (
        "served-context record, read only by an owner inspection tool the agent lacks",
        _family(served_context.SIDECAR_NAME),
    ),
    (
        "derived index the server converges from the vault and the Records store in the background; "
        "both stay compared",
        lambda path: (
            path.rpartition("/")[2].startswith((".graph-rebuild-", ".embeddings."))
            # A search index rebuild writes a temporary twin beside the index; the product's own name check.
            or product_vault.is_lexical_rebuild_runtime_file_name(path.rpartition("/")[2])
            or _family(
                GRAPH_SIDECAR,
                ".refs.sqlite",
                ".deferred-index.sqlite",
                ".lexical.sqlite",
                ".dataset-values.sqlite",
                "collections-derived.sqlite",
                working_set_index.SIDECAR_NAME,
                context_catalogue.SIDECAR_NAME,
            )(path)
        ),
    ),
    (
        "read-through cache of per-page entity evidence that a read refills; dropping it changes cost only, "
        "never an answer",
        _family(entity_evidence.STORE_NAME),
    ),
    (
        "mutation lock files and their holder notes: who holds a write lock now, never vault content",
        lambda path: "/mutation-locks/" in path,
    ),
    (
        "background workers' own records: the media job queue and the verification times of stored "
        "originals, which the next pass rebuilds",
        lambda path: (
            _family(".media-jobs.sqlite")(path) or f"/{original_fixity.STORE_DIRNAME}/" in path
        ),
    ),
)

#: Per-turn state that a read writes and a later read answers from: the heat ring (recent reads, each
#: session's thread, the learning step's misses) and the topic-brief watermarks. One case's rows would steer
#: the next case's recall, so ``reset_turn_state`` puts them back to the rows the server settled with.
TURN_STATE = (working_set_heat.SIDECAR_NAME, brief_watermarks.SIDECAR_NAME)
#: Per-turn state kept as a whole file: the review ledger, where listing the review queue stamps when each
#: item first surfaced, and a later listing reports that stamp. Put back by its bytes, or removed when the
#: server settled without it; the store reloads a file whose inode, size or time moved. The ownership
#: rotation's files are not here: putting its day file back makes the rotation due again, so the next case
#: reruns it; the server runs it once before the settled snapshot instead (``run.run_daily_work``).
TURN_FILES = (review_state.STATE_FILENAME,)

TurnRows = dict[str, dict[str, list[tuple]] | bytes]


def _rows(connection: sqlite3.Connection) -> dict[str, list[tuple]]:
    tables = [
        row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    ]
    return {
        table: sorted(connection.execute(f'SELECT * FROM "{table}"').fetchall(), key=repr)  # noqa: S608 - names from sqlite_master
        for table in tables
    }


def _turn_sidecars(work: Path, names: tuple[str, ...] = TURN_STATE) -> dict[str, Path]:
    found = (p for name in names for p in (work / "exomem-state").rglob(name))
    return {p.relative_to(work).as_posix(): p for p in sorted(found)}


def turn_rows(work: Path) -> TurnRows:
    """Every row of every table in the copy's per-turn sidecars, and the bytes of its per-turn files, keyed by
    their path in the copy."""
    out: TurnRows = {}
    for key, path in _turn_sidecars(work).items():
        with closing(
            sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=30)
        ) as connection:
            out[key] = _rows(connection)
    for key, path in _turn_sidecars(work, TURN_FILES).items():
        out[key] = path.read_bytes()
    return out


def _reset_turn_files(work: Path, settled: TurnRows) -> tuple[list[str], list[str]]:
    files = _turn_sidecars(work, TURN_FILES)
    wanted = {key: value for key, value in settled.items() if isinstance(value, bytes)}
    reset, differing = [], []
    for key in sorted(set(files) | set(wanted)):
        path = work / key
        have = path.read_bytes() if key in files else None
        if have == wanted.get(key):
            continue
        if key in wanted:
            spare = path.with_name(path.name + ".turn-reset")
            spare.write_bytes(wanted[key])
            os.replace(spare, path)
        else:
            path.unlink()
        reset.append(key)
        if (path.read_bytes() if path.exists() else None) != wanted.get(key):
            differing.append(key)
    return reset, differing


def reset_turn_state(work: Path, settled: TurnRows) -> tuple[list[str], list[str]]:
    """Put each per-turn sidecar's rows, and each per-turn file, back to ``settled``; returns those reset and
    those that still differ.

    A table the case created is emptied: the product creates its tables when they are absent, so an empty one
    reads the same. The heat ring's cache token is a row too, so the server reloads the restored rows.
    """
    sidecars = _turn_sidecars(work)
    tables = {key: value for key, value in settled.items() if not isinstance(value, bytes)}
    reset, differing = [], sorted(set(tables) - set(sidecars))
    for key, path in sidecars.items():
        want = tables.get(key, {})
        try:
            with closing(sqlite3.connect(path, timeout=30, isolation_level=None)) as connection:
                have = _rows(connection)
                # The AUTOINCREMENT counter last: putting rows back moves it, so it is set after them.
                stale = sorted(
                    (t for t in have if have[t] != want.get(t, [])),
                    key=lambda t: t == "sqlite_sequence",
                )
                if stale:
                    connection.execute("BEGIN IMMEDIATE")
                    for table in stale:
                        connection.execute(f'DELETE FROM "{table}"')  # noqa: S608 - names from sqlite_master
                        rows = want.get(table, [])
                        if rows:
                            marks = ", ".join("?" * len(rows[0]))
                            connection.executemany(f'INSERT INTO "{table}" VALUES ({marks})', rows)  # noqa: S608
                    connection.execute("COMMIT")
                    reset.append(key)
                have = _rows(connection)
        except sqlite3.Error:
            differing.append(key)
            continue
        if any(rows != want.get(table, []) for table, rows in have.items()) or set(want) - set(
            have
        ):
            differing.append(key)
    files_reset, files_differing = _reset_turn_files(work, settled)
    return reset + files_reset, differing + files_differing


def case_changes(settled: Snapshot, after: Snapshot) -> list[str]:
    """What a case changed that a later case could read: ``differences`` without the server's own writes
    (``SERVER_OWN``) and without the per-turn sidecars, which ``reset_turn_state`` checks by their rows."""
    turn = _family(*TURN_STATE, *TURN_FILES)
    return [
        path
        for path in differences(settled, after)
        if not turn(path) and not any(match(path) for _, match in SERVER_OWN)
    ]


def server_writes(settled: Snapshot, after: Snapshot) -> dict[str, int]:
    """How many files of each ``SERVER_OWN`` kind changed since the server settled: evidence, never a fault."""
    counts: dict[str, int] = {}
    for path in differences(settled, after):
        for reason, match in SERVER_OWN:
            if match(path):
                counts[reason] = counts.get(reason, 0) + 1
                break
    return counts


def graph_signature(snap: Snapshot) -> list[list]:
    """The link graph's database files in ``snap``, each as ``[path, size, modification time in ns]``.

    A rebuild changes a file's size or time, so two cases that saw the same graph have the same signature. The
    shared-memory file is left out: a read moves it and holds no rows.
    """
    graph = _family(GRAPH_SIDECAR)
    return [
        [path, *signature]
        for path, signature in sorted(snap["state"].items())
        if graph(path) and not path.endswith("-shm")
    ]


def restore(work: Path, golden: Path, baseline: Snapshot) -> dict:
    """Put ``work`` back to the prepared copy that ``golden`` holds, then prove it matches ``baseline``.

    ``baseline`` is the prepared copy's signatures as ``prepare`` recorded them. Every file whose signature
    differs from it comes back from ``golden``; a file the baseline lacks is removed. Refuses when the copy
    still differs, which also catches a ``golden`` file that changed after preparation. Returns how many
    files it put back on each side.
    """
    deadline = time.monotonic() + SERVER_EXIT_SECONDS
    while server_alive(work):
        if time.monotonic() > deadline:
            raise RestoreError(f"an Evermatter server still holds {work}; restore refused")
        time.sleep(1)
    changed = {
        "vault_files": _sync(work / "vault", golden / "vault", baseline["vault"], lambda _: False),
        "state_files": _sync(
            work / "exomem-state",
            golden / "exomem-state",
            baseline["state"],
            lambda relative: relative.split("/", 1)[0] in UNTRACKED,
        ),
    }
    if left := differences(baseline, snapshot(work)):
        raise RestoreError(
            f"{len(left)} files still differ from the prepared baseline, first {left[:3]}"
        )
    return changed


def side(
    root: Path,
    command: str,
    *args: str,
    arm_env: Mapping[str, str] | None,
    checkout: Path = REPO_ROOT,
) -> dict:
    """Run one ``state_side`` command as the arm's own product code under the working copy's pins."""
    env = child_env(root, checkout, arm_env)
    env["PYTHONPATH"] = os.pathsep.join([env["PYTHONPATH"], str(BENCHMARKS)])
    done = subprocess.run(  # noqa: S603 - fixed argv
        [sys.executable, "-m", SIDE_MODULE, command, *args],
        env=env,
        # The working copy holds no `.env`; the caller's directory may, and product code loads it over `env`.
        cwd=root,
        capture_output=True,
        text=True,
        timeout=SIDE_TIMEOUT_SECONDS,
    )
    if done.returncode != 0:
        raise RestoreError(f"state_side {command} failed: {done.stderr.strip()[-600:]}")
    return json.loads(done.stdout.strip().splitlines()[-1])


def prepare(
    root: Path,
    inputs: Mapping[str, str],
    arm_env: Mapping[str, str] | None,
    *,
    settle: Callable[[Path, object, Mapping[str, str] | None], dict] | None = None,
) -> dict:
    """Lay the arm's working copy under ``root/work`` and keep its prepared vault and state under ``root/golden``.

    The Records copy migrates to this checkout's schema, and preparation refuses a store still behind it
    (``reach.copy_records_store``). The warm-up builds the derived state once, so the arm's server starts
    warm from it. The owner's adopt-local then admits the Records copy at the arm's coordinator, which
    publishes the store's replica into the vault, and the owner's store-mode migration moves the copy into
    store mode, as the live service serves it. Returns the prepare record: what was seeded, what the
    warm-up built, the adopt-local rounds, the store-mode activation, the vault files the prepared copy
    adds to the frozen snapshot, and the prepared baseline that ``restore`` compares against.
    """
    work, golden = root / "work", root / "golden"
    if work.exists() or golden.exists():
        raise RestoreError(
            f"{root} already holds a working copy; prepare starts from an empty directory"
        )
    frozen_vault = Path(inputs["vault"])
    work.mkdir(parents=True)
    started = time.monotonic()
    shutil.copytree(frozen_vault, work / "vault", copy_function=shutil.copy2, symlinks=True)
    # Hash the actual copies. The source paths can change between preflight and seeding.
    with tempfile.TemporaryDirectory(dir=work) as staged:
        records = Path(staged) / "records.sqlite"
        seed = Path(staged) / "seed"
        shutil.copy2(inputs["records"], records, follow_symlinks=False)
        shutil.copytree(inputs["embedding_seed"], seed, symlinks=True)
        source = suite.frozen_identity(
            {
                "vault": str(work / "vault"),
                "snapshot_sha256": inputs["snapshot_sha256"],
                "records": str(records),
                "embedding_seed": str(seed),
            }
        )
        seeded_record = side(
            work, "seed", str(work / "vault"), str(records), str(seed), arm_env=arm_env
        )
    warm = side(work, "warm", str(work / "vault"), arm_env=arm_env)
    with store_unit(work, REPO_ROOT, arm_env) as unit:
        adopted = unit.adopt_local(work / "vault", arm_env)
        # The live service serves store mode, and the copy serves as it does: the owner's migration runs
        # once the store is admitted, under the unit's lease and operator credential, and before the
        # golden copy is kept, so the golden copy and every restore are in store mode.
        store_mode = unit.activate_store(work / "vault", arm_env)
        # A copied store and the frozen view files need the serving store's own reconciliation. Run it
        # before golden is kept: after this, the baseline is the state a server converges to, not the input mix.
        settled = settle(work / "vault", unit, arm_env) if settle is not None else None
    state = work / "exomem-state"
    shutil.copytree(work / "vault", golden / "vault", copy_function=shutil.copy2)
    prepared_vault, frozen_tree = tree(golden / "vault"), tree(frozen_vault)
    shutil.copytree(
        state,
        golden / "exomem-state",
        copy_function=shutil.copy2,
        ignore=lambda directory, names: [
            name
            for name in names
            if (Path(directory) / name).relative_to(state).parts[0] in UNTRACKED
        ],
    )
    return {
        "snapshot_sha256": source["snapshot_sha256"],
        "source": source,
        "seed": seeded_record,
        "warm": warm,
        "adopt_local": adopted,
        "store_mode": store_mode,
        "served_settle": settled,
        "vault_added": sorted(set(prepared_vault) - set(frozen_tree)),
        "vault_changed": sorted(
            k for k in set(prepared_vault) & set(frozen_tree) if prepared_vault[k] != frozen_tree[k]
        ),
        "baseline": snapshot(golden),
        "prepare_seconds": round(time.monotonic() - started, 1),
    }


def disk_bytes(directory: Path) -> int:
    """The bytes the files under ``directory`` hold."""
    return sum(size for size, _ in tree(directory).values())


def preparation_disk_gib(inputs: Mapping[str, str]) -> float:
    source_bytes = (
        disk_bytes(Path(inputs["vault"]))
        + disk_bytes(Path(inputs["embedding_seed"]))
        + Path(inputs["records"]).stat().st_size
    )
    # Preparation keeps work and golden. Reserve a third input-sized allocation for the store and indexes.
    return max(RUN_DISK_GIB, 3 * source_bytes / 2**30)

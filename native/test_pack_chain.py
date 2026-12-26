"""A pack that is switched off or on, one commit after the other: the engine's transaction leaves what Python's leaves.

Python's own commands `pack.disable` and `pack.enable` plan each commit of a switch and publish the record of the pack,
which is a file. In one twin of a vault Python commits, in the other one the engine's transaction does
(`write_conformance.planned`), and after each commit every row of the two stores is compared, and after each call every
file. The other processes break the chain after each of its commits and look at what stands, and prove why the record is
published before the commit.

Run it with ``PYTHONPATH=src:tests:benchmarks:native pytest -p conftest native/test_pack_chain.py``. It builds the engine
with cargo, or uses what ``EVERMATTER_SAVE_TEST_BINARY`` and ``EVERMATTER_READ_ENGINE_BINARY`` name. Run as a program, the
file is the process of one twin.
"""

from __future__ import annotations

import dataclasses
import fcntl
import hashlib
import json
import os
import pickle
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

#: The first test waits for the processes of all of them, which switch dozens of packs.
pytestmark = pytest.mark.timeout(1800)
ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / folder) for folder in ("src", "tests", "benchmarks", "native")]

import test_save_bin as bins  # noqa: E402
import test_save_move as moving  # noqa: E402

LAYOUTS = moving.LAYOUTS
OPERATION = "manage_packs"
OFF, ON = "disable", "enable"
#: Each skill of a pack, with the lines that its own file has for the status.
SKILLS = {"saw": "status: active\n", "adze": "", "plane": "status:\n"}


def files_of(case: str, *skills: str) -> dict[str, bytes]:
    """An invented pack of its own for ``case``."""
    text = ("---\nname: {name}\ndescription: Use when the user asks about the {name}, größer or not.\n{status}---\n\n"
            "# The {name}\n\n1. Look at the shelf.\n")
    named = {f"{skill}-{case}": SKILLS[skill] for skill in skills}
    parts = "".join(f"  - {{id: {name}, kind: skill, file: skills/{name}/SKILL.md, path: Skills/{name}}}\n" for name in named)
    return {
        "pack.yaml": (f"pack_format: 1\nid: shelf-{case}\nversion: 1.0.0\ntitle: Tool shelf\ndescription: Keep the tools.\n"
                      f"parts:\n{parts}").encode(),
        **{f"skills/{name}/SKILL.md": text.format(name=name, status=status).encode() for name, status in named.items()},
    }


ALL = tuple(SKILLS)
#: What happens to the pack of a shape, in both twins: a call, or something else in between. `pause` and `between` are a
#: call during which, after its commit of that number, the time ends or another writer changes a page.
SHAPES: dict[str, tuple[tuple[str, ...], tuple[tuple[Any, ...], ...]]] = {
    "one": (("saw",), ((OFF,), (OFF,), (ON,), (ON,), (OFF,))),
    "three": (ALL, ((OFF,), (ON,))),
    "none": (("saw",), (("map", "saw"), (OFF,), (ON,))),
    "hand-on": (ALL, (("status", "saw", "published"), (OFF,), (ON,))),
    "hand-off": (ALL, (("status", "saw", "draft"), (OFF,), (ON,))),
    "gone": (("saw", "adze"), (("gone", "adze"), (OFF,))),
    "moved": (("saw", "adze"), (("moved", "adze"), (OFF,), (ON,))),
    "taken": (("saw",), ((OFF,), ("taken", "saw"), (ON,), (OFF,))),
    "unfinished": (("saw",), (("installing",), (OFF,), (ON,))),
    **{f"pause-{number}": (ALL, ((OFF, "pause", number), (OFF,), (ON,))) for number in (1, 2, 3, 4)},
    "opposite": (ALL, ((OFF, "pause", 2), (ON,), (OFF,))),
    "opposite-on": (ALL, ((OFF,), (ON, "pause", 2), (OFF,), (ON,))),
    "between": (ALL, ((OFF, "between", 2, "saw"), (OFF,), (ON,))),
}
#: The commits of each call, and what its answer says. A code stands for a refusal of Python that names the way out.
EXPECTED: dict[str, list[tuple[int, str]]] = {
    "one": [(3, "Switched off"), (2, "already switched off"), (3, "Switched on"), (2, "already switched on"), (3, "Switched off")],
    "three": [(5, "Switched off"), (5, "Switched on")],
    "none": [(2, "you manage this mapped skill"), (2, "you manage this mapped skill")],
    "hand-on": [(4, "the skill stays on"), (4, "the skill stays on")],
    "hand-off": [(4, "the skill stays off"), (4, "the skill stays off")],
    "gone": [(3, "no longer has a live skill page")],
    "moved": [(4, "Switched off"), (4, "Switched on")],
    # The refusal comes after the record said that the pack goes on. No skill was, so nothing is left to switch off.
    "taken": [(3, "Switched off"), (1, "PACK_SKILL_CONFLICT"), (2, "already switched off")],
    "unfinished": [(3, "The unfinished install was dropped"), (0, "PACK_DROPPED")],
    "pause-1": [(1, "No skill is done yet."), (4, "Switched off"), (5, "Switched on")],
    "pause-2": [(2, "Skills that are done: adze-pause-2."), (3, "Switched off"), (5, "Switched on")],
    "pause-3": [(3, "Skills that are done: adze-pause-3, plane-pause-3."), (2, "Switched off"), (5, "Switched on")],
    # Every skill has its status, and only the record still says that the switch is under way.
    "pause-4": [(5, "Switched off"), (2, "already switched off"), (5, "Switched on")],
    "opposite": [(2, "is not finished"), (0, "PACK_NOT_SETTLED"), (3, "Switched off")],
    "opposite-on": [(5, "Switched off"), (2, "is not finished"), (3, "Switched off"), (5, "Switched on")],
    "between": [(3, "STALE_SEMANTIC_WRITE"), (2, "Switched off"), (5, "Switched on")],
}


# --- The process of one twin ---------------------------------------------------------------------------------------------


#: How long a busy machine may refuse a commit for the time of its turn. Such a refusal leaves nothing.
PATIENCE = 60


def engine(*arguments: Any, **options: Any) -> dict[str, Any]:
    """What the engine says, asked again for as long as a busy machine lets the time of its turn end."""
    ends = time.monotonic() + PATIENCE
    while (said := bins.engine(*arguments, **options)).get("refused") == "deadline" and time.monotonic() < ends:
        time.sleep(0.2)
    return said


class Shelf:
    """This process's hold on the vault, through the commands that switch a pack."""

    def __init__(self, bench: Any) -> None:
        from evermatter.collection_store import preview

        self.bench, self.vault, self.prefix = bench, bench.vault, bench.prefix
        #: What commits a step of a switch in place of Python, given the change.
        self.commits: Callable[[Any], Any] | None = None
        #: What looks at a step of a switch once it has ended, and what then happens before the next one, given the number
        #: of its commit in the call. Python derives the rows of a page after the commit, before its step ends.
        self.after: Callable[[int], None] = lambda _number: None
        self.between: Callable[[int], None] = lambda _number: None
        self.number = 0
        preview._BOUND.set((self.vault.resolve(), bench.writer, False))

    def install(self, case: str, *skills: str) -> None:
        """Install the pack of ``case``. The install reads each page that it creates from the disk again, where a page is
        only once the projector ran: a service's does on its own, and here nothing else would run it."""
        from evermatter.domain_packs import install, plan
        from evermatter.governance.principal import library_scope
        from evermatter.vault_store import projector, write

        source, python = self.bench.work / f"source-{case}", write.commit
        for name, data in files_of(case, *skills).items():
            (source / name).parent.mkdir(parents=True, exist_ok=True)
            (source / name).write_bytes(data)

        def commit(writer: Any, change: Any, **options: Any) -> Any:
            done = python(writer, change, **options)
            assert projector.drain(self.vault, writer) == {}
            return done

        write.commit = commit
        try:
            with library_scope():
                named = plan.preview(self.vault, {"path": str(source)}, None, surface="local")["plan_id"]
                assert not install.install(self.vault, {"path": str(source)}, None, named, surface="local")["held"]
        finally:
            write.commit = python
        self.bench.settle()

    def switch(self, case: str, action: str, seconds: float = 240) -> str:
        """What the call answers, or the code of the error that ends it."""
        from evermatter import request_budget, vault
        from evermatter.cli_ops import OpError
        from evermatter.domain_packs import disable, record
        from evermatter.domain_packs import switch as switching
        from evermatter.domain_packs.errors import PackError
        from evermatter.governance.principal import library_scope
        from evermatter.vault_store import write

        python, record_alone, with_page, self.number = write.commit, record.write, switching.set_frontmatter_field, 0

        def commit(writer: Any, change: Any, **options: Any) -> Any:
            if not change.binaries:  # another writer's
                return python(writer, change, **options)
            assert not options and [file.rel for file in change.binaries] == [self.record(case)], change
            # A command that no request started has no name in its change.
            change = dataclasses.replace(change, reason=f"governed write: {OPERATION}")
            done = python(writer, change) if self.commits is None else self.commits(change)
            self.number += 1
            return done

        def step(does: Callable[..., Any]) -> Callable[..., Any]:
            def ended(*arguments: Any, **options: Any) -> Any:
                done = does(*arguments, **options)
                self.after(self.number)
                self.between(self.number)
                return done

            return ended

        write.commit, record.write, switching.set_frontmatter_field = commit, step(record_alone), step(with_page)
        try:
            with library_scope(), request_budget.bound_to(seconds):
                return getattr(disable, action)(self.vault, f"shelf-{case}")["outcome"]
        except (PackError, OpError) as error:
            return error.code
        except vault.PathGuardError:
            return "PATH_GUARD"
        finally:
            write.commit, record.write, switching.set_frontmatter_field = python, record_alone, with_page

    def record(self, case: str) -> str:
        from evermatter.domain_packs import record

        return record.record_rel(f"shelf-{case}")

    def rewrite(self, case: str, change: Callable[[Any], None]) -> None:
        from evermatter.domain_packs import record
        from evermatter.governance.principal import library_scope

        with library_scope():
            held = record.read(self.vault, f"shelf-{case}")
            change(held.installed())
            record.write(self.vault, held)

    def page(self, case: str, skill: str) -> str:
        return f"{self.prefix}Skills/{skill}-{case}/SKILL.md"

    def edit(self, page: str, change: Callable[[str], str]) -> None:
        from evermatter.vault_store import write

        text = self.bench.body(page).decode()
        assert change(text) != text
        self.bench.commit("edit_memory", puts=(write.PagePut(page, change(text).encode()),))

    def listed(self, case: str) -> dict[str, Any]:
        """What `pack.list` says of the pack."""
        from evermatter.domain_packs import pack_list

        cursor = None
        while True:
            page = pack_list.page(self.vault, cursor)
            assert not page["warnings"]
            for pack in page["packs"]:
                if pack["id"] == f"shelf-{case}":
                    return pack
            cursor = page["next_cursor"]
            assert cursor

    def do(self, case: str, does: tuple[Any, ...]) -> str | None:
        from evermatter import request_budget
        from evermatter.domain_packs import record
        from evermatter.vault_store import write

        match does:
            case ("status", skill, status):
                self.edit(self.page(case, skill), lambda text: text.replace("status: active", f"status: {status}"))
            case ("map", skill):
                self.rewrite(case, lambda entry: setattr(entry.parts[f"{skill}-{case}"], "disposition", record.MAPPED))
            case ("installing",):
                self.rewrite(case, lambda entry: setattr(entry, "state", record.INSTALLING))
            case ("gone", skill):
                self.bench.commit("delete", deletes=(write.PageDelete(self.page(case, skill)),))
            case ("moved", skill):
                page = self.page(case, skill)
                self.bench.commit("move", puts=(write.PagePut(self.page(case, f"moved-{skill}"), self.bench.body(page)),),
                                  deletes=(write.PageDelete(page),))
            case ("taken", skill):
                text = f"---\nname: {skill}-{case}\ndescription: Another one.\n---\n\nUse it.\n"
                self.bench.commit("create_note", puts=(write.PagePut(f"{self.prefix}Skills/other-{case}/SKILL.md", text.encode()),))
            case (action, "pause", at):
                def ends(number: int) -> None:
                    if number == at:
                        request_budget.current().deadline = 0.0

                return self._during(case, action, ends)
            case (action, "between", at, skill):
                def writes(number: int) -> None:
                    if number == at:
                        self.edit(self.page(case, skill), lambda text: text.replace("1. Look", "0. Sharpen it.\n1. Look"))
                        # Its file, which the switch reads next.
                        self.bench.settle()

                return self._during(case, action, writes)
            case (action,):
                return self.switch(case, action)
        return None

    def _during(self, case: str, action: str, after: Callable[[int], None]) -> str:
        self.between = after
        try:
            return self.switch(case, action)
        finally:
            self.between = lambda _number: None


def installed(work: Path, layout: str, out: Path) -> None:
    """Install the packs of all shapes, for both twins to start from one vault."""
    from write_conformance.sources import Sources

    with Sources(first=1000) as sources, bins._opened(work, layout) as bench:
        for case, (skills, _) in SHAPES.items():
            sources.step(f"install {case}")
            Shelf(bench).install(case, *skills)
    out.write_text("installed", encoding="utf-8")


def twin(work: Path, layout: str, role: str, out: Path) -> None:
    """Run every shape and keep the rows after each commit, the files after each call, and the answers."""
    from write_conformance.sources import Sources

    # The clock goes on after that of the installs.
    with Sources(first=1000 + 2 * len(SHAPES)) as sources, bins._opened(work, layout) as bench:
        from write_conformance import planned

        shelf, core = Shelf(bench), planned.Transaction()
        steps: list[tuple[str, Any, dict[str, bytes]]] = []
        kinds: Counter[str] = Counter()
        said: dict[str, list[tuple[int, str]]] = {}

        def commits(change: Any) -> Any:
            plan = planned.plan(bench.vault, bench.writer.connection, change)
            kinds.update(["+".join(write["kind"] for write in plan["writes"])])
            for _ in range(200):
                try:
                    return core._commit(bench.vault, bench.writer, plan)
                except planned.Unplanned as reason:
                    if "deadline" not in str(reason):
                        raise
            raise AssertionError("the machine is too busy for a commit")

        steps.append(("the packs", bench.rows(), bench.files()))
        for case, (_, calls) in SHAPES.items():
            for at, does in enumerate(calls):
                name = f"{case} {at} {does[0]}"
                sources.step(name)
                shelf.commits = commits if role == "core" else None
                shelf.after = lambda number, name=name: steps.append((f"{name}, commit {number}", bench.rows(), {}))
                if (answer := shelf.do(case, does)) is not None:
                    said.setdefault(case, []).append((shelf.number, answer))
                bench.settle()
                steps.append((f"{name}, its files", bench.rows(), bench.files()))
        out.write_bytes(pickle.dumps((steps, said, kinds)))


# --- A chain that breaks -------------------------------------------------------------------------------------------------

#: The engine dies before its COMMIT, or after it with its answer unsent, and its worker with it, or the worker dies
#: between two steps. A step has its number in the call.
POINTS = ("whole", "committed", "between")
BREAKS = {f"{action}-{at}-{point}": (action, at, point)
          for action, count in ((OFF, 5), (ON, 3)) for at in range(1, count + 1) for point in POINTS}
WHOLE = {OFF: "off-whole", ON: "on-whole"}


def _skills(action: str) -> tuple[str, ...]:
    return ALL if action == OFF else ("saw",)


def alone(work: Path, layout: str, does: Callable[[Shelf], Any]) -> int:
    """Run ``does`` in a process of its own, with a hold of its own on the vault. Gives its exit code."""
    if child := os.fork():
        return os.waitstatus_to_exitcode(os.waitpid(child, 0)[1])
    code = 1
    try:
        with bins._opened(work, layout) as bench:
            does(Shelf(bench))
        code = 0
    except BaseException:
        import traceback

        traceback.print_exc()
    finally:
        sys.stderr.flush()
        os._exit(code)


def _plain(case: str, text: str) -> str:
    """``text`` without the values that each switch draws or takes from the clock, and without the name of the case."""
    for shape in (r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", r"[0-9a-f]{60,64}",
                  r"\d{4}-\d\d-\d\d([T ][\d:.]+Z?)?"):
        text = re.sub(shape, "#", text)
    return text.replace(f"-{case}", "")


def _seen(shelf: Shelf, case: str) -> dict[str, Any]:
    """Everything that the vault has of the pack: its record, its pages, their log and what the store knows of them."""
    conn, record = shelf.bench.writer.connection, shelf.record(case)
    held = (shelf.vault / record).read_bytes()
    parts = json.loads(held)["pack"]["parts"].values()
    pages = {part["target"]: shelf.bench.body(part["target"]).decode() for part in parts}
    log = shelf.bench.body(f"{shelf.prefix}log.md").decode()
    ((sha256, size),) = conn.execute("SELECT sha256, size FROM store_binaries WHERE path = ?", (record,))
    trail = conn.execute("SELECT operation, origin FROM store_audit WHERE path = ? ORDER BY seq", (record,)).fetchall()
    return {
        "valid": (sha256, size) == (hashlib.sha256(held).hexdigest(), len(held))
                 and all((shelf.vault / path).read_text(encoding="utf-8") == text for path, text in pages.items()),
        "listed": {name: value for name, value in shelf.listed(case).items() if name not in ("id", "kind")},
        "record": _plain(case, held.decode()),
        "pages": {_plain(case, path): _plain(case, text) for path, text in pages.items()},
        "log": [_plain(case, entry) for entry in log.split("\n## ") if f"shelf-{case} " in entry],
        "kept": {_plain(case, path): conn.execute(
            "SELECT count(*) FROM store_pages WHERE path LIKE '%/history/%' AND json_extract(CAST(body AS TEXT), '$.path') = ?",
            (path,)).fetchone()[0] for path in pages},
        # What a person would lose: a skill that is on although the record says that its status is written.
        "wrong": [path for part in parts for path in [part["target"]]
                  if part["switch_before_hash"] not in (None, hashlib.sha256(pages[path].encode()).hexdigest())
                  and (re.search(r"^status: (.+)$", pages[path], re.MULTILINE) or [None, None])[1] != part["written_status"]],
        "trail": trail,
    }


def ends(work: Path, layout: str, out: Path) -> None:
    """Let a process die at each commit of a switch, each with a pack of its own, then start afresh and ask again."""
    # Each child has them then.
    from evermatter.domain_packs import (  # noqa: F401
        disable,
        install,
        pack_list,
        plan,
    )
    from evermatter.vault_store import importer, projector, write  # noqa: F401

    found: dict[str, dict[str, Any]] = {"broken": {}, "again": {}, "said": {}}

    def first(shelf: Shelf) -> None:
        for case, action in [*((case, action) for case, (action, _, _) in BREAKS.items()), *((case, action) for action, case in WHOLE.items())]:
            shelf.install(case, *_skills(action))
            if action == ON:
                assert "Switched off" in shelf.switch(case, OFF)
                shelf.bench.settle()

    def dying(case: str, action: str, at: int, point: str) -> Callable[[Shelf], None]:
        def run(shelf: Shelf) -> None:
            def commits(change: Any) -> Any:
                dies = shelf.number + 1 == at and point != "between"
                private = bins._private(work, case, str(shelf.number))
                made = engine(shelf.bench, private, change, point=point if dies else "none")
                assert ("died" in made) == dies, made
                if dies:
                    os._exit(9)
                assert "revision" in made, made
                return write.CommitResult(made["revision"], (), ())

            def after(number: int) -> None:
                if number == at:
                    os._exit(9)

            shelf.commits, shelf.between = commits, after
            shelf.switch(case, action)

        return run

    def afresh(shelf: Shelf) -> None:
        import test_vault_store_lifecycle_kills as kills

        kills.settle(shelf.vault, shelf.bench.writer)
        shelf.bench.settle()
        for case in BREAKS:
            found["broken"][case] = _seen(shelf, case)
        for case, action in [*((case, action) for case, (action, _, _) in BREAKS.items()), *((case, action) for action, case in WHOLE.items())]:
            shelf.commits = lambda change, case=case: write.CommitResult(engine(
                shelf.bench, bins._private(work, case, "again"), change)["revision"], (), ())
            found["said"][case] = (shelf.switch(case, action), shelf.number)
            shelf.bench.settle()
            found["again"][case] = _seen(shelf, case)
        out.write_bytes(pickle.dumps(found))

    assert alone(work, layout, first) == 0
    for case, (action, at, point) in BREAKS.items():
        assert alone(work, layout, dying(case, action, at, point)) == 9, case
    assert alone(work, layout, afresh) == 0


def intent(work: Path, layout: str, out: Path) -> None:
    """Publish the record after the commit, as the side file of a page in the bin is, and die between the two.

    The intent that would end the rename is the one of a file that moves: from the temporary to the place of the record."""
    from evermatter.domain_packs import disable, install, plan  # noqa: F401
    from evermatter.vault_store import binaries, importer, projector, write  # noqa: F401

    case, found = "saw", {}

    def dying(shelf: Shelf) -> None:
        shelf.install(case, "saw")
        place, python, before = shelf.vault / shelf.record(case), write.commit, []
        temporary = place.with_name(".waiting-record.json")

        def commits(change: Any) -> Any:
            if shelf.number == 0:
                done = python(shelf.bench.writer, change)
                before.append(place.read_bytes())
                return done
            # Python has published the new record. Here it waits in the temporary, and the old one stands.
            temporary.write_bytes(place.read_bytes())
            place.write_bytes(before[0])
            tx_change = dataclasses.replace(change, binaries=(), binary_moves=(write.BinaryMove(
                temporary.relative_to(shelf.vault).as_posix(), shelf.record(case), change.binaries[0].sha256, change.binaries[0].size),))
            try:
                python(shelf.bench.writer, tx_change)
                refusal = "committed"
            except write.StoreConflict as error:
                refusal = error.reason
            python(shelf.bench.writer, change)
            with shelf.bench.writer.handle.transaction(collection_free=True) as tx:
                tx.execute(
                    "INSERT INTO store_projection_queue(path, revision, operation, from_path, queued_at) "
                    "SELECT ?, revision, 'move', ?, '2026-03-10T09:00:00Z' FROM store_mode",
                    (shelf.record(case), temporary.relative_to(shelf.vault).as_posix()))
            (work / "refusal").write_text(refusal, encoding="utf-8")
            (work / "old").write_bytes(before[0])
            os._exit(9)

        shelf.commits = commits
        shelf.switch(case, OFF)

    def afresh(shelf: Shelf) -> None:
        import test_vault_store_lifecycle_kills as kills

        def stored() -> str:
            ((sha256,),) = shelf.bench.writer.connection.execute(
                "SELECT sha256 FROM store_binaries WHERE path = ?", (shelf.record(case),)).fetchall()
            return sha256

        old, place, new = (work / "old").read_bytes(), shelf.vault / shelf.record(case), stored()
        found["commit refused"] = (work / "refusal").read_text(encoding="utf-8")
        found["the store has the new record"] = new != hashlib.sha256(old).hexdigest()
        kills.settle(shelf.vault, shelf.bench.writer)
        shelf.bench.settle()
        found["the file is the old record"] = place.read_bytes() == old
        found["the store took the old record back"] = stored() == hashlib.sha256(old).hexdigest()
        found["the page is switched"] = "status: active" not in shelf.bench.body(shelf.page(case, "saw")).decode()
        found["the next call"] = shelf.switch(case, OFF)
        shelf.bench.settle()
        found["and back"] = shelf.switch(case, ON)
        out.write_text(json.dumps(found), encoding="utf-8")

    assert alone(work, layout, dying) == 9
    assert alone(work, layout, afresh) == 0


#: What the engine refuses, by what is wrong with the plan of the second step or with the store, and what it says.
REFUSED = {
    "another record stands": "conflict",
    "the record alone beside nothing that keeps the page": "not_ported",
    "a second page": "not_ported",
    "a record that does not tell of the page": "bytes_unkept",
    "a record that tells of other bytes": "bytes_unkept",
    "an outside change of the record": "path_held",
    "a record that is still to be moved": "move_pending",
    "a record without its key": "page_unported",
    "a page beside the record": "page_unported",
    "a record that was made from another file": "page_unported",
    "a policy that came over the page": "governance",
}


def refusals(work: Path, layout: str, out: Path) -> None:
    with bins._opened(work, layout) as bench:
        shelf, found, case = Shelf(bench), {}, "saw"
        shelf.install(case, "saw")
        path, page = shelf.record(case), shelf.page(case, "saw")
        with bench.writer.handle.transaction(collection_free=True) as tx:
            tx.execute(bins._SETS)
        #: The table that a case changes, and how.
        rows: dict[str, tuple[str, tuple[str, tuple[Any, ...]]]] = {
            "an outside change of the record": ("store_held", (
                "INSERT INTO store_held(path, kind, detected_at) VALUES (?, 'edit', '2026-03-10T09:00:00Z')", (path,))),
            "a record that is still to be moved": ("store_projection_queue", (
                "INSERT INTO store_projection_queue(path, revision, operation, from_path, queued_at) "
                "VALUES (?, 1, 'move', 'elsewhere.json', '2026-03-10T09:00:00Z')", (path,))),
            "a record without its key": ("store_path_keys", ("DELETE FROM store_path_keys WHERE path = ?", (path,))),
            "a page beside the record": ("store_pages", (
                "INSERT INTO store_pages(path, body, sha256, size, frontmatter_json, mtime_ns, revision) SELECT ?, body, sha256, size, "
                "frontmatter_json, mtime_ns, revision FROM store_pages LIMIT 1", (f"{path}.md",))),
            "a record that was made from another file": ("store_canonicity", (
                "UPDATE store_canonicity SET derivation = 'derived', derived_from_sha256 = sha256, transform = 'copy' WHERE path = ?", (path,))),
            "a policy that came over the page": ("page_scope_set", (bins._RULED, (page,))),
        }

        def of(frame: dict[str, Any], kind: str) -> dict[str, Any]:
            return next(write for write in frame["save"]["writes"] if write["kind"] == kind)

        def told(frame: dict[str, Any], value: Any) -> None:
            held = json.loads(of(frame, "pack")["text"])
            held["pack"]["parts"][f"saw-{case}"]["switch_before_hash"] = value
            of(frame, "pack")["text"] = json.dumps(held)

        def without(frame: dict[str, Any]) -> None:
            frame["save"]["writes"] = [write for write in frame["save"]["writes"] if write["kind"] != "history"]

        edits: dict[str, Callable[[dict[str, Any]], Any]] = {
            "another record stands": lambda frame: of(frame, "pack").update(base=[1, "0" * 64]),
            "the record alone beside nothing that keeps the page": without,
            "a second page": lambda frame: frame["save"]["writes"].append(
                {"kind": "create", "page": f"{bench.prefix}Notes/Vice.md", "text": "# Vice\n"}),
            "a record that does not tell of the page": lambda frame: told(frame, None),
            "a record that tells of other bytes": lambda frame: told(frame, "0" * 64),
        }

        def commits(change: Any) -> Any:
            private = bins._private(work, "refusals", str(shelf.number))
            if shelf.number == 1:
                files = bench.files()
                for name in REFUSED:
                    table, does = rows.get(name, ("", ()))
                    # The row stands only while the engine is asked.
                    if table:
                        with bench.writer.handle.transaction(collection_free=True) as tx:
                            held = tx.execute(f"SELECT * FROM {table} WHERE path = ?", does[1][:1]).fetchall()  # noqa: S608
                            tx.execute(*does)
                    before = bench.rows()[0]
                    said = engine(bench, private, change, edit=edits.get(name))
                    found[name] = [said.get("refused", said), bench.rows()[0] == before, bench.files() == files]
                    if table:
                        with bench.writer.handle.transaction(collection_free=True) as tx:
                            tx.execute(f"DELETE FROM {table} WHERE path = ?", does[1][:1])  # noqa: S608
                            for row in held:
                                tx.execute(f"INSERT INTO {table} VALUES ({', '.join('?' * len(row))})", row)  # noqa: S608
            from evermatter.vault_store import write

            return write.CommitResult(engine(bench, private, change)["revision"], (), ())

        shelf.commits = commits
        found["then"] = shelf.switch(case, OFF)
        out.write_text(json.dumps(found), encoding="utf-8")


#: What the engine reads of each page that a skill may stand at, and of each name.
READ = {
    "as it was": "text", "edited, and its file is written": "text", "edited, and its file waits": "refused",
    "edited on the disk": "refused", "waiting for its rows": "refused", "held": "refused", "gone": "gone",
    "gone, and its file is left": "refused", "gone, and another page has its identity": "refused",
    "gone, and nobody looked at a page that waits": "refused", "beside the store": "refused", "no text": "refused",
}
NAMED = {"a skill": 1, "a skill that is off": 0, "two skills": 2, "nobody": 0}


def reader(work: Path, layout: str, out: Path) -> None:
    """Ask the engine for the pages and the names of a vault, and Python for the same."""
    from test_context_catalogue import _built

    with bins._opened(work, layout) as bench:
        from evermatter import context_catalogue, save_state_packs
        from evermatter.domain_packs import collisions
        from evermatter.domain_packs import switch as switching
        from evermatter.domain_packs.errors import PackError
        from evermatter.governance.principal import library_scope
        from evermatter.vault_store import write

        Shelf(bench)  # it gives the store to this process
        conn = bench.writer.connection
        found: dict[str, Any] = {"pages": {}, "names": {}}
        folder = work / "asked"
        folder.mkdir()

        def text(name: str, number: int, status: str = "") -> bytes:
            return (f"---\nname: {name}\ndescription: Use it for the {name}.\nevermatter_id: 00000000-0000-4000-8000-{number:012d}\n"
                    f"{status}---\n\nUse the {name}, größer or not.\n").encode()

        def at(name: str) -> str:
            return f"{bench.prefix}Skills/{name}/SKILL.md"

        def ask(pages: list[tuple[str, str]], names: list[str], *, catalogue: str = "") -> dict[str, Any]:
            asked = {"root": str(bench.vault), "store": str(bench.store), "state": save_state_packs.state(bench.vault), "pages": pages,
                     "names": names, "catalogue": catalogue or str(context_catalogue.sidecar_path(bench.vault))}
            (folder / "asked.json").write_text(json.dumps(asked), encoding="utf-8")
            subprocess.run([os.environ["EVERMATTER_SAVE_TEST_BINARY"], "--ignored", "--exact", "packs::proof::read_the_vault"], check=True,
                           timeout=120, env={**os.environ, "EVERMATTER_PACK_CALLS": str(folder)}, stdout=subprocess.DEVNULL)
            return json.loads((folder / "read.json").read_text(encoding="utf-8"))

        def python(page: str, identity: str) -> Any:
            part = type("Part", (), {"id": "part", "target": page, "skill_identity": identity})()
            try:
                held = switching.find_skill(bench.vault, part)
            except PackError as error:
                return {"refused": error.code}
            return False if held is None else held[1] if held[0] == page else {"moved": held[0]}

        for number, case in enumerate(READ):
            name, page, identity = f"tool-{number}", at(f"tool-{number}"), f"00000000-0000-4000-8000-{number:012d}"
            if case != "beside the store":
                bench.commit("create_note", puts=(write.PagePut(page, text(name, number)),))
                bench.settle()
            place, queue = bench.vault / page, "store_derivation_queue(path, revision, operation, queued_at, claim)"
            undo = ""
            if case.startswith("edited, "):
                bench.commit("edit_memory", puts=(write.PagePut(page, text(name, number, "status: active\n")),))
                bench.settle_classes() if case.endswith("waits") else bench.settle()
            elif case.startswith("gone"):
                bench.commit("delete", deletes=(write.PageDelete(page),))
                bench.settle()
            if case == "edited on the disk":
                place.write_bytes(text(name, number, "status: draft\n"))
            elif case == "beside the store" or case.endswith("its file is left"):
                place.parent.mkdir(parents=True, exist_ok=True)
                place.write_bytes(text(name, number))
            elif case.endswith("has its identity"):
                bench.commit("create_note", puts=(write.PagePut(at(f"{name}-moved"), text(name, number)),))
                bench.settle()
            elif case == "no text":
                place.unlink()
                place.mkdir()
            rows = {
                "waiting for its rows": (f"INSERT INTO {queue} VALUES (?, 1, 'derive', '2026-03-10T09:00:00Z', '')", page, queue),
                "gone, and nobody looked at a page that waits": (
                    f"INSERT INTO {queue} VALUES (?, 1, 'derive', '2026-03-10T09:00:00Z', NULL)", at("elsewhere"), queue),
                "held": ("INSERT INTO store_held(path, kind, detected_at) VALUES (?, 'edit', '2026-03-10T09:00:00Z')", page, "store_held"),
            }.get(case)
            if rows:
                with bench.writer.handle.transaction(collection_free=True) as tx:
                    tx.execute(rows[0], (rows[1],))
                undo = f"DELETE FROM {rows[2].partition('(')[0]} WHERE path = ?"
            with library_scope():
                found["pages"][case] = [ask([(page, identity)], [])["pages"][0], python(page, identity)]
            if undo:
                with bench.writer.handle.transaction(collection_free=True) as tx:
                    tx.execute(undo, (rows[1],))
            if case == "no text":
                place.rmdir()
                place.write_bytes(text(name, number))
            elif case.endswith("its file is left") or case == "beside the store":
                place.unlink()
            elif case == "edited on the disk":
                place.write_bytes(text(name, number))
            elif case.endswith("waits"):
                bench.settle()
        # The names, from a catalogue that has seen every page, from one that has not, and without one.
        named = {"a skill": "file", "a skill that is off": "rasp", "two skills": "awl", "nobody": "hoe"}
        bench.commit("create_note", puts=tuple(write.PagePut(at(folder), data) for folder, data in {
            "file": text("file", 101), "rasp": text("rasp", 102, f"status: {switching.off_status()}\n"),
            "awl": text("awl", 103), "awl-two": text("awl", 104)}.items()))
        bench.settle()
        with library_scope():
            before = ask([], list(named.values()), catalogue=str(folder / "none.sqlite"))["live"]
            _built(bench.vault).close()
            live = ask([], list(named.values()))["live"]
            told = collisions.live_skill_names(bench.vault, list(named.values()))
            with closing(sqlite3.connect(context_catalogue.sidecar_path(bench.vault))) as catalogue, catalogue:
                (columns,) = catalogue.execute("SELECT count(*) FROM pragma_table_info('pending')").fetchone()
                catalogue.execute(f"INSERT INTO pending VALUES ({', '.join(['?'] * columns)})", [at("file"), *["1"] * (columns - 1)])
            late = ask([], list(named.values()))["live"]
        found["names"] = {case: [ours, told.paths(name)] for (case, name), ours in zip(named.items(), live, strict=True)}
        found["whole"], found["unsure"] = told.checked, [before, late]
        assert conn.execute("SELECT count(*) FROM store_pages").fetchone()[0] > 0
        out.write_text(json.dumps(found), encoding="utf-8")


# --- What the tests look at ----------------------------------------------------------------------------------------------

#: The processes that take turns at the path of one built vault.
TURNS = (("python", "core"), ("ends",), ("intent", "refusals", "reader"))


def _turn(place: Path, layout: str, roles: tuple[str, ...]) -> None:
    """The product names a vault's state after its path, so each process works on a copy at the path of the build."""
    run = place / f"work-{roles[0]}" / "run"
    run.parent.mkdir()
    moving.ran(["-m", "write_conformance", "child", "--work", str(run), "--build", "open", "--layout", layout])
    if "python" in roles:
        moving.ran([__file__, str(run), layout, "installed", str(place / "installed")])
    run.rename(run.with_name("kept"))
    for role in roles:
        shutil.copytree(run.with_name("kept"), run, symlinks=True)
        moving.ran([__file__, str(run), layout, role, str(place / role)])
        run.rename(run.with_name(f"{role}-ran"))


@pytest.fixture(scope="session")
def made(tmp_path_factory: pytest.TempPathFactory, save_binary: str) -> Path:
    """One folder per layout, made once for all processes of a test run."""
    shared = tmp_path_factory.getbasetemp()
    if "PYTEST_XDIST_WORKER" in os.environ:
        shared = shared.parent
    place = shared / "chains"
    with (shared / "chains.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        # One failure is that of every test, and no reason to build all of it again for each.
        failed = shared / "chains.failed"
        assert not failed.exists(), failed.read_text(encoding="utf-8")
        if not place.exists():
            failed.write_text("the processes of the twins did not end well: see the first test", encoding="utf-8")
            with pytest.MonkeyPatch.context() as patch, ThreadPoolExecutor(max(2, (os.cpu_count() or 2) // 2)) as pool:
                patch.setenv("EVERMATTER_SAVE_TEST_BINARY", save_binary)
                parts = Path(tempfile.mkdtemp(prefix="chains-", dir=shared))
                for layout in LAYOUTS:
                    (parts / layout).mkdir()
                jobs = [pool.submit(_turn, parts / layout, layout, roles) for roles in TURNS for layout in LAYOUTS]
                for job in jobs:
                    job.result()
            parts.rename(place)
            failed.unlink()
    return place


@pytest.mark.parametrize("layout", LAYOUTS)
def test_each_commit_of_a_switch_leaves_the_rows_and_files_that_python_leaves(made: Path, layout: str) -> None:
    """A person would have a pack that says it is off while a skill of it is on, or a status that passes for their own."""
    (python, by_python, none), (core, by_core, kinds) = (
        pickle.loads((made / layout / role).read_bytes()) for role in ("python", "core"))
    names = [step for step, _, _ in python]
    assert names == [step for step, _, _ in core]
    assert by_core == by_python
    assert by_core.keys() == EXPECTED.keys() == SHAPES.keys()
    for case, expected in EXPECTED.items():
        assert [count for count, _ in by_core[case]] == [count for count, _ in expected], case
        for (_, answer), (_, words) in zip(by_core[case], expected, strict=True):
            assert words in answer, (case, answer)
    commits = sum(", commit " in name for name in names)
    assert not none and sum(kinds.values()) == commits == sum(count for calls in EXPECTED.values() for count, _ in calls) > 0
    assert kinds.keys() == {"pack", "shared+history+replace+pack"}, kinds
    was: tuple[Any, Any] = ({}, {})
    readers = moving.Reader(), moving.Reader()
    for (step, rows, files), (_, its_rows, its_files) in zip(python, core, strict=True):
        ours, theirs = (reader.read(step, each) for reader, each in zip(readers, (rows, its_rows), strict=True))
        found = list(moving._differences(ours, theirs, was))
        assert not found, f"{layout} {step}:\n" + "\n".join(found[:40])
        assert files == its_files, f"{layout} {step}"
        was = (ours[0], theirs[0])


@pytest.mark.parametrize("layout", LAYOUTS)
def test_a_chain_that_breaks_is_valid_says_so_and_ends_as_an_undisturbed_one(made: Path, layout: str) -> None:
    """A person would find a pack that nothing can finish, a skill that is on although its pack says it is off, or a
    switch that is made twice."""
    found = pickle.loads((made / layout / "ends").read_bytes())
    assert found["broken"].keys() == BREAKS.keys() and len(BREAKS) == 24
    for case, (action, at, point) in BREAKS.items():
        broken, again, whole = found["broken"][case], found["again"][case], found["again"][WHOLE[action]]
        steps = len(_skills(action)) + 2
        assert broken["valid"] and not broken["wrong"], case
        # The bytes of the record are at their place before the commit, so a death there may already show the new ones.
        is_ended = at == steps
        assert ("switch_pending" in broken["listed"]) != is_ended, (case, broken["listed"])
        answer, commits = found["said"][case]
        assert ("Switched" in answer) or is_ended, (case, answer)
        # A death at the first commit leaves a published record that already says the switch, so the next call goes on from it.
        left = 2 if is_ended else steps - at + (point == "whole" and 1 < at)
        assert commits == left, (case, commits)
        for part in ("valid", "wrong", "listed", "record", "pages", "log", "kept"):
            assert again[part] == whole[part], (case, part)
        # Each skill was switched once by the install and once by each switch, and no step landed twice.
        switches = ["install", OFF] if action == OFF else ["install", OFF, ON]
        for each in switches:
            assert sum(f": {each}" in entry for entry in again["log"]) == len(_skills(action)), (case, each)
        assert len(again["log"]) == len(switches) * len(_skills(action)), case
        assert set(again["kept"].values()) == {len(switches)}, case


@pytest.mark.parametrize("layout", LAYOUTS)
def test_an_intent_does_not_end_the_rename_over_a_record_that_stands(made: Path, layout: str) -> None:
    """The reason why the record is published before the commit. After it, a death leaves the old record beside a page that
    is switched. The intent of a move is dropped where a file stands, the store takes the old record back, and Python
    takes its own status for one that a person set. A pass of the projector that replaces the file would make this fail."""
    found = json.loads((made / layout / "intent").read_text(encoding="utf-8"))
    assert found.pop("commit refused") == "the store already holds it"
    assert "the status was set by hand and the skill stays off" in found.pop("the next call")
    assert "a skill stays off because its status was set by hand" in found.pop("and back")
    assert found == {"the store has the new record": True, "the file is the old record": True,
                     "the store took the old record back": True, "the page is switched": True}


@pytest.mark.parametrize("layout", LAYOUTS)
def test_a_record_that_does_not_fit_is_refused_and_leaves_nothing(made: Path, layout: str) -> None:
    """A person would lose the text of a page, or have a record that no longer says whose status a page has."""
    found = json.loads((made / layout / "refusals").read_text(encoding="utf-8"))
    assert "Switched off" in found.pop("then")
    assert found == {name: [reason, True, True] for name, reason in REFUSED.items()}


@pytest.mark.parametrize("layout", LAYOUTS)
def test_the_engine_reads_a_page_only_where_the_file_and_the_store_agree(made: Path, layout: str) -> None:
    """A person's own edit would be lost, or a skill that moved would be called gone and stay on."""
    found = json.loads((made / layout / "reader").read_text(encoding="utf-8"))
    kinds = {case: "gone" if ours is False else "text" if isinstance(ours, str) else "refused"
             for case, (ours, _) in found["pages"].items()}
    assert kinds == READ
    for case, (ours, python) in found["pages"].items():
        assert ours == python or kinds[case] == "refused", case
    assert found["whole"] is True
    for case, (ours, python) in found["names"].items():
        assert ours == python and len(ours) == NAMED[case], (case, ours, python)
    assert found["names"].keys() == NAMED.keys()
    # A catalogue that is not there, or that a page still waits for, cannot say that a name is free.
    assert found["unsure"] == [[{"refused": "page_unported"}] * len(NAMED)] * 2


if __name__ != "__main__":
    from test_save_commit import coordinator_url, save_binary, template  # noqa: F401
else:
    _work, _layout, _role, _out = Path(sys.argv[1]), *sys.argv[2:4], Path(sys.argv[4])
    if _role in ("python", "core"):
        twin(_work, _layout, _role, _out)
    else:
        {"installed": installed, "ends": ends, "intent": intent, "refusals": refusals, "reader": reader}[_role](_work, _layout, _out)

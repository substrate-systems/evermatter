"""A call that names several uploads: the engine keeps each file as a save of its own, and the call ends as Python ends it.

The first part runs both twins of `test_evidence_save_hunt.py` through the same calls. The second kills a service in the middle.

Run it with the engine that ``EVERMATTER_READ_ENGINE_BINARY`` names:
``PYTHONPATH=src:tests:benchmarks:native pytest -p conftest native/test_file_batches.py``.
"""

from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import json
import os
import sqlite3
import sys
from collections import Counter
from collections.abc import Callable, Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import closing
from pathlib import Path
from typing import Any, NamedTuple

import test_evidence_save_hunt as hunt  # its folder is on the path, or is that of this script

#: A step of this file: from here on the engine says nothing about the save at each of these places of a later call. The
#: engine made that save where the step says so, and else it never heard of it.
SILENT = "a silent engine"
REVISION = "store revision"
DUE_READY = {"tool": "load due state", "arguments": {}}


# --- the child: one twin ----------------------------------------------------------------------


def child(argv: list[str]) -> int:
    """`test_evidence_save_hunt.child`, where a save names its uploads by what they hold, and `SILENT` is a step too."""
    from read_conformance.serve import Outcome
    from write_conformance import candidate, cases_evidence_files

    product = candidate.Python.call

    async def call(self: Any, at: Any, step: Any, arguments: Mapping[str, Any]) -> Any:
        if step.tool == DUE_READY["tool"]:
            from evermatter import due_state

            # Start both projections before a mixed batch. The comparator waits for the stamp on each step.
            await asyncio.to_thread(due_state.reconcile, Path(os.environ["EVERMATTER_VAULT_PATH"]))
            return Outcome(False, {})
        if step.tool == REVISION:
            from evermatter.epistemic_graph import unit_links_generation_current

            with closing(sqlite3.connect(f"{self.store.as_uri()}?mode=ro", uri=True)) as conn:
                revision = conn.execute("SELECT revision FROM store_mode WHERE id = 1").fetchone()[0]
                links_current = unit_links_generation_current(conn)
            return Outcome(False, {"revision": revision - getattr(self, "revision_padding", 0), "links_current": links_current})
        if step.tool == SILENT:
            if hasattr(self, "core"):
                _say_nothing(self.core.client, arguments["places"], is_saved=arguments["saved"])
            return Outcome(False, {})
        if "held" in arguments:
            lane = step.tool.removeprefix("save_")
            cases_evidence_files._worker(True)
            if "previews" in arguments:
                cases_evidence_files._preview(arguments["previews"])
            files = [cases_evidence_files._held(
                file["name"], bytes.fromhex(file["hex"]) if "hex" in file else file["text"].encode(), file["mark"],
                file.get("type", "text/csv"), lane=file.get("lane", lane)) for file in arguments["held"]]
            arguments = dict(("files", files) if name == "held" else (name, value) for name, value in arguments.items()
                             if name != "previews")
        return await product(self, at, step, arguments)

    candidate.Python.call = call
    return hunt.child(argv)


def _say_nothing(client: Any, places: list[int], *, is_saved: bool) -> None:
    from evermatter import save_protocol

    save, seen = client.save, list[str]()

    def silent(command: str, *arguments: Any, token: str, **options: Any) -> Any:
        if token not in seen:
            seen.append(token)
        if seen.index(token) not in places:
            return save(command, *arguments, token=token, **options)
        if is_saved:
            reply = save(command, *arguments, token=token, **options)
            if reply.status != save_protocol.SAVED:  # it asks for the places of pages first
                return reply
        return save_protocol.SaveReply(save_protocol.UNSETTLED, "silent")

    client.save = silent


if __name__ == "__main__":
    raise SystemExit(child(sys.argv[1:]))

import pytest  # noqa: E402
from read_door_service import Service, result_of  # noqa: E402
from test_read_door_service import ON as READ_ON  # noqa: E402
from test_read_door_service import in_time, page_of, store_mode_service  # noqa: E402
from test_read_engine import built_engine  # noqa: E402, F401
from test_save_route import ON, _by_writer, open_every_command  # noqa: E402
from write_conformance import served  # noqa: E402
from write_conformance.cases_source_files import _JPEG, _JPEG_WITH_EXIF  # noqa: E402
from write_conformance.sources import START  # noqa: E402

from evermatter import file_watcher, save_rebuild, state_migration  # noqa: E402
from evermatter.auth_sessions import SessionTokenCodec  # noqa: E402
from evermatter.vault import slugify_title  # noqa: E402

pytestmark = [
    pytest.mark.timeout(900),
    pytest.mark.skipif(served.BINARY not in os.environ, reason=f"{served.BINARY} names no engine"),
]
#: The seconds until the service has given a row to a file that it found. Where the vault is busy, it asks again at its next look.
TAKEN_UP = file_watcher.RECONCILE_INTERVAL_SECONDS + 60
vault, layout, twins = hunt.vault, hunt.layout, hunt.twins
bytes_that_are_no_pickle = hunt.bytes_that_are_no_pickle  # used by each test: one random secret in 256 needs it


@pytest.fixture(autouse=True)
def own_child(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hunt, "__file__", __file__)


def _file(name: str, text: str = "", mark: str = "", **more: str) -> dict[str, str]:
    return {"name": name, "text": text or f"part,count\n{name},4\n", "mark": mark, **more}


def _save(command: str, *held: dict[str, str], **more: Any) -> dict[str, Any]:
    """A call whose fields are not in the order of the alphabet, as a client may send them."""
    fields = {"title": "Pier parts", "source_kind": "app-note"} if command == "save_source" else {
        "scope": "Harbor watch", "category": "Lamp logs"}
    return {"tool": command, "arguments": {**fields, "held": [*held], **more}}


TREE = {"tool": hunt.TREE, "arguments": {}}
COMMANDS = pytest.mark.parametrize("command", ["save_source", "save_evidence"])


def _by(found: Any) -> Counter[str]:
    """How many files the engine kept, and how many Python for each reason."""
    return Counter({name.rpartition(" ")[2]: count for name, count in found.engine["commits"].items()})


def _differences(found: Any) -> list[str]:
    return uncounted(found.differences())


def uncounted(lines: list[str]) -> list[str]:
    """All but the row `graph_meta` ``generation``, which counts the derivations: the engine derives with each file, and
    Python can derive the files of a call together. The row ``unit_links_generation`` is a copy of it where the links of the
    units are current, so it goes with the same two numbers, and stays with any other."""
    count, copy = (f": graph_meta.value:value {name}: " for name in ("generation", "unit_links_generation"))
    copies = {line.replace(count, copy) for line in lines if count in line}
    return [line for line in lines if count not in line and line not in copies]


_WRITES = "state.bytes.emission.writes:value .due-state.json"
#: What a call that both writers made counts otherwise. Python derives its pages once for the whole call, and the engine with
#: each file, for which the twins' revisions are aligned one too far. The count of the engine's write comes after the call.
_COUNTED_LATER = (_WRITES, "store_mode.revision:value")
_RECEIPT = ("state.bytes.receipt_hmac_sha256:value", "state.bytes.terminal_projection.result_sha256:value",
            "state.bytes.terminal_projection_sha256:value")


def _but_for(found: Any, *named: str) -> list[str]:
    """The differences without one of each ``named`` class, which has to be there."""
    left = _differences(found)
    for name in named:
        left.remove(next(line for line in left if name in line))
    return left


def _rows(found: Any, step: int) -> list[dict[str, Any]]:
    return found.engine["steps"][step]["reply"]["files"]


@COMMANDS
def test_each_file_of_a_call_is_the_engine_s_and_the_call_reads_as_python_s(twins: Any, layout: str, command: str) -> None:
    more = {"title": "Pier parts"} if command == "save_evidence" else {}
    found = twins(layout, [
        _save(command, _file("winch.csv"), _file("anchor.csv"), **more),
        _save(command, _file("rope.csv"), _file("bell.csv"), _file("lamp.csv"), **more), TREE])
    assert _differences(found) == []
    assert _by(found) == {"core": 5}


@COMMANDS
@pytest.mark.parametrize("previews", [True, False], ids=["previews", "no previews"])
def test_the_photos_of_a_call_are_the_engine_s_and_read_as_python_s(
    twins: Any, layout: str, command: str, previews: bool,
) -> None:
    """Catches a photo of a batch without its preview, its job, its warning about the camera or its place in the reply."""
    found = twins(layout, [
        _save(command, _file("winch.jpg", hex=_JPEG.hex(), type="image/jpeg"), _file("anchor.csv"),
              _file("oar.jpg", hex=_JPEG_WITH_EXIF.hex(), type="image/jpeg"), previews=previews), TREE])
    if command == "save_evidence":
        assert _differences(found) == []
        assert _by(found) == {"core": 3}
    else:  # the page of a photo waits to be derived again, and beside a page that waits the engine keeps no source
        assert _but_for(found, *_COUNTED_LATER) == []
        assert _by(found) == {"core": 1, "derivation_behind": 1, "claimed_before": 1}
    [python], [engine] = ([step["reply"]["files"] for step in twin["steps"] if step["tool"] == command]
                          for twin in (found.python, found.engine))
    assert [row["warnings"] for row in engine] == [row["warnings"] for row in python]
    if command == "save_evidence":  # without a decoder nobody can tell, and both writers stay silent
        has_decoder = importlib.util.find_spec("PIL") is not None
        assert ["camera metadata" in str(row["warnings"]) for row in engine] == [has_decoder, False, False]


@pytest.mark.parametrize("previews", [True, False], ids=["previews", "no previews"])
def test_a_photo_that_ends_a_call_of_sources_is_the_engine_s(twins: Any, previews: bool) -> None:
    found = twins("root", [
        _save("save_source", _file("anchor.csv"), _file("winch.jpg", hex=_JPEG.hex(), type="image/jpeg"), previews=previews), TREE])
    assert _differences(found) == []
    assert _by(found) == {"core": 2}


def test_no_write_goes_uncounted_after_a_call_that_both_writers_made(twins: Any) -> None:
    """Catches a count of writes that stays behind for good: the engine's own is made up for after its call."""
    found = twins("root", [
        _save("save_source", _file("winch.jpg", hex=_JPEG.hex(), type="image/jpeg"), _file("anchor.csv"), previews=True),
        TREE, _save("save_source", _file("bell.csv")), TREE])
    assert _by(found) == {"core": 2, "derivation_behind": 1}
    assert any(_WRITES in line for line in _differences(found) if line.startswith("step 0,"))
    assert not any(_WRITES in line for line in _differences(found) if not line.startswith("step 0,"))


@pytest.mark.parametrize(("command", "by"), [
    ("save_source", {"core": 2}),  # the second name gets a number
    ("save_evidence", {"core": 1, "page_unported": 1}),  # an original keeps its name, so Python answers for the second
])
def test_two_files_with_one_name_and_different_bytes_end_as_python_ends_them(
    twins: Any, command: str, by: dict[str, int],
) -> None:
    """Catches a second file that takes the first one's place, or a path that only one of the writers gives it."""
    found = twins("root", [
        DUE_READY, _save(command, _file("winch.csv", "part,count\nwinch,4\n"), _file("winch.csv", "part,count\nwinch,7\n")), TREE])
    # Python's receipt also has the digest of a mark that no reply shows: that the advice on the save is still to come.
    assert _but_for(found, *(_RECEIPT if command == "save_evidence" else ())) == []
    assert _rows(found, 1) == found.python["steps"][1]["reply"]["files"]
    assert _by(found) == by


@COMMANDS
def test_a_call_of_five_files_is_the_engine_s(twins: Any, command: str) -> None:
    """Catches what only a longer call shows: a row number, a list of the folder or an id that drifts file by file."""
    names = ("winch.csv", "anchor.csv", "rope.csv", "bell.csv", "lamp.csv")
    found = twins("nested", [_save(command, *map(_file, names)), TREE])
    assert _differences(found) == []
    assert _by(found) == {"core": len(names)}
    assert [row["outcome"] for row in _rows(found, 0)] == ["stored"] * len(names)


def test_the_engine_saves_a_file_in_one_revision_where_python_needs_two(twins: Any) -> None:
    """Python commits a file, and then its derived rows in a commit of their own (`planned.Transaction._commit`). The
    engine writes both in one. So two files are four revisions and two, and the comparator adds one for each file, or
    each later row would differ in its number alone. This compares the numbers as they are."""
    revision = {"tool": REVISION, "arguments": {}}
    found = twins("root", [revision, _save("save_source", _file("winch.csv"), _file("anchor.csv")), revision])
    assert _by(found) == {"core": 2}
    python, engine = (twin["steps"][2]["reply"]["revision"] - twin["steps"][0]["reply"]["revision"]
                      for twin in (found.python, found.engine))
    assert (python, engine) == (4, 2)
    assert found.python["steps"][2]["reply"]["links_current"] == found.engine["steps"][2]["reply"]["links_current"]


@COMMANDS
def test_a_call_with_a_file_that_the_engine_never_keeps_is_python_s_whole(twins: Any, command: str) -> None:
    """A kind that the engine is not asked for, an upload that this command cannot claim, and the same bytes twice: a file
    that is stored twice, left out, or named and titled in another way, because each writer kept a part of the call."""
    other_lane = "evidence" if command == "save_source" else "source"
    found = twins("root", [
        _save(command, _file("winch.csv"), _file("winch.html"), _file("anchor.csv")),
        _save(command, _file("mast.csv"), _file("lamp.csv", lane=other_lane), _file("buoy.csv")),
        _save(command, _file("wick.csv", lane=other_lane), _file("oil.csv")),
        _save(command, _file("rope.csv"), _file("rope again.csv", "part,count\nrope.csv,4\n")), TREE])
    assert _differences(found) == []
    assert _by(found) == {"args_unported": 4}
    assert [[row["outcome"] for row in _rows(found, step)] for step in range(4)] == [
        ["stored"] * 3, ["stored", "failed", "stored"], ["failed", "stored"], ["stored"] * 2]


def test_a_file_that_the_engine_gives_back_ends_its_part_of_the_call(twins: Any) -> None:
    """An original whose name differs from a stored one in its case alone: Python answers it, and keeps what follows it."""
    found = twins("root", [DUE_READY, _save("save_evidence", _file("anchor.csv")),
                           _save("save_evidence", _file("rope.csv"), _file("ANCHOR.csv"), _file("bell.csv")), TREE])
    assert _differences(found) == []
    assert _by(found) == {"core": 2, "case_twin": 1, "claimed_before": 1}
    assert [row["outcome"] for row in _rows(found, 2)] == ["stored", "failed", "stored"]


def test_sources_share_the_domain_folder_with_a_single_save(twins: Any) -> None:
    folder = "Knowledge Base/Sources/App notes/EQUIPMENT"
    found = twins("nested", [
        {"tool": hunt.DISK, "arguments": {"path": folder, "text": None}},
        _save("save_source", _file("winch.csv"), domain="equipment"),
        _save("save_source", _file("anchor.csv"), _file("bell.csv"), domain="equipment"),
    ])
    assert _differences(found) == []
    assert _by(found) == {"core": 3}
    assert all(row["page"].startswith(f"{folder}/") for step in (1, 2) for row in _rows(found, step))


@COMMANDS
@pytest.mark.parametrize("count", [1, 2])
def test_an_exact_readonly_binary_is_left_to_python(twins: Any, command: str, count: int) -> None:
    filename = "winch.csv"
    original = "Evidence/Harbor/Lamps/winch.csv"
    arguments = {"scope": "Harbor", "category": "Lamps"} if command == "save_evidence" else {}
    if command == "save_source":
        title = "Pier parts" if count == 1 else f"Pier parts — {filename}"
        original = f"Sources/App notes/{START.date()}-{slugify_title(title)}.csv"
    uploads = [_file(filename, f"part,count\nwinch,{number}\n") for number in range(count)]
    found = twins("root", [
        {"tool": hunt.DISK, "arguments": {"path": "_access.yaml", "text": f"readonly: [{original}]\n"}},
        _save(command, *uploads, **arguments),
    ])
    assert _differences(found) == []
    reply = found.engine["steps"][1]["reply"]
    assert reply == found.python["steps"][1]["reply"]
    if command == "save_source":
        # Source batch validation refuses the call at its first protected original.
        assert _by(found) == {"governance": 1}
        assert "WRITE_REFUSED" in str(reply)
    else:
        assert _by(found) == ({"governance": 1} if count == 1 else {"governance": 1, "claimed_before": 1})
        assert [row["code"] for row in reply["files"]] == ["READONLY_PROTECTED"] * count
    assert not any((address.table == "store_binaries" or address.sink == "vault") and str(address.key[0]).endswith(".csv")
                   for address in found.engine["steps"][1]["changed"])


def test_a_caption_that_would_title_the_page_of_one_file_leaves_a_call_of_several_to_python(twins: Any) -> None:
    """Catches pages that have a title from the engine, where Python gives the pages of several files none."""
    found = twins("root", [_save("save_evidence", _file("winch.csv"), _file("anchor.csv"),
                                 description="The winch was greased. It turns again."), TREE])
    assert _differences(found) == []
    assert _by(found) == {"args_unported": 1}


@COMMANDS
@pytest.mark.parametrize("saved", [True, False], ids=["it saved", "it never heard"])
def test_an_engine_that_goes_silent_in_the_middle_leaves_each_file_once(twins: Any, command: str, saved: bool) -> None:
    """A file that Python saves beside the engine's own, one that neither saves, and a call that ends with the file.

    A save of one file behaves so on its own. This guards that a part does too."""
    found = twins("root", [DUE_READY, {"tool": SILENT, "arguments": {"places": [1], "saved": saved}},
                           _save(command, _file("winch.csv"), _file("anchor.csv"), _file("rope.csv")), TREE])
    silent = [] if saved else [f"{hunt.CASE}#2: the engine made no save, for a reason of the run and not of the save: silent"]
    assert _differences(found) == silent
    assert _by(found) == ({"core": 3} if saved else {"core": 1, "silent": 1, "claimed_before": 1})


# --- a service that dies in the middle --------------------------------------------------------

#: What the worker does is in the file ``dies``, whose last word is the number of the trial. It waits after the first commit
#: (``engine waits``), or dies with its engine: once the first file has its name and no commit yet (``placed``), once its
#: commit stands (``kept``), or around Python's own commit of the second file, after the engine kept the first and gave the
#: second back (``mixed before`` and ``mixed after``). ``settle`` loses the reply to a commit, and its settlement fails.
#: While the file ``unswept`` is there, no sweep ends a dead claim: a service sweeps as it starts, before a caller comes back.
DEATHS = """
import os, signal, time
from pathlib import Path
from evermatter import save_place, save_protocol, save_settle, write_intake_sweep
from evermatter.vault_store import write

commit, place, save = write.commit, save_place.place, save_protocol.SaveClient.save
decide, settle, sweep = save_settle._decide, save_settle.settle, write_intake_sweep._sweep_claims
at = Path(os.environ["EVERMATTER_LOG_DIR"]).with_name("dies")
engines = []
pending = {}
callbacks = {}

def asked(*words):
    said = at.read_text().split() if at.exists() else []
    return said[:len(words)] == [*words]

def die():
    at.unlink(missing_ok=True)
    os.kill(engines[-1], signal.SIGKILL) if engines else None
    os.kill(os.getpid(), signal.SIGKILL)

def committed(writer):
    if asked(writer, "waits"):
        at.with_name("waiting").touch()
        while at.exists():
            time.sleep(0.05)
    if asked(writer, "kept"):
        die()

def is_mixed():
    return asked("mixed") and callbacks.get(at.read_text())

def committing(writer, change, *arguments, **options):
    if change.binaries and (asked("python", "placed") or asked("mixed", "before") and is_mixed()):
        die()
    done = commit(writer, change, *arguments, **options)
    if change.binaries:
        if asked("mixed", "after") and is_mixed():
            die()
        committed("python")
    return done

def placing(*arguments, **options):
    said = place(*arguments, **options)
    if asked("engine", "placed"):
        die()
    return said

def saving(self, *arguments, **options):
    engines.append(self._engine[0])
    token = options["token"]
    if asked("mixed") and callbacks.get(at.read_text(), {token}) != {token}:
        return save_protocol.SaveReply(save_protocol.REFUSED, "case_twin")
    reply = save(self, *arguments, **options)
    if reply.status == save_protocol.SAVED:
        if asked("mixed"):
            callbacks[at.read_text()] = {token}
        if asked("settle"):
            _, fault, position, _trial = at.read_text().split()
            tokens = callbacks.setdefault(at.read_text(), set())
            tokens.add(token)
            if len(tokens) == int(position):
                pending[token] = fault
                at.unlink()
                return save_protocol.SaveReply(save_protocol.UNSETTLED, "engine_exit")
        committed("engine")
    return reply

def deciding(root, token, made):
    if pending.pop(token, None) is not None:
        raise OSError("an invented settlement outage")
    return decide(root, token, made)

def settling(root, token, made=()):
    is_last = pending.get(token) == "die"
    try:
        return settle(root, token, made)
    except save_settle.Pending:
        if is_last:
            die()
        raise

def sweeping(*arguments):
    return 0 if at.with_name("unswept").exists() else sweep(*arguments)

write_intake_sweep._sweep_claims = sweeping
write.commit, save_place.place, save_protocol.SaveClient.save = committing, placing, saving
save_settle._decide, save_settle.settle = deciding, settling
"""

#: Ends the holds of a call, as their hour does.
AGED = """
import json, os
from pathlib import Path
from evermatter import held_uploads
store = held_uploads._store(Path(os.environ["EVERMATTER_VAULT_PATH"]))
for key in KEYS.values():
    record = json.loads((store / f"{key}.json").read_text())
    held_uploads._write_record(store, key, {**record, "expires": 1.0})
print("{}")
"""

HOLD = """
import io, json, os
from pathlib import Path
from evermatter import held_uploads
with held_uploads.job_binding(SESSION):
    print(json.dumps([held_uploads.hold(Path(os.environ["EVERMATTER_VAULT_PATH"]), io.BytesIO(f"part\\n{name}\\n".encode()),
        lane=LANE, filename=name, content_type="text/csv", max_bytes=1 << 20)["file"] for name in NAMES]))
"""

LEFT = """
import json, os
import hashlib
import sqlite3
from contextlib import closing
from pathlib import Path
from evermatter import held_uploads, vault as vault_module
from evermatter.collection_store import connection
from evermatter.writer_lease import LeaseConfig
vault = Path(os.environ["EVERMATTER_VAULT_PATH"])
store = connection.store_path(vault)
with closing(connection.open_reader(store, governed=False)) as conn:
    rows = dict(conn.execute("SELECT path, sha256 FROM store_binaries WHERE path LIKE '%.csv'"))
    pages = {}
    for path in rows:
        raw = conn.execute("SELECT CAST(body AS TEXT) FROM store_pages WHERE path = ?", (path + ".md",)).fetchone()
        if raw is not None:
            pages[path] = vault_module.parse_frontmatter(raw[0])[0]["binary_sha256"]
claimed = held_uploads._store(vault)
holds = {name: sorted(p.name.removeprefix(key) for p in claimed.glob(key + ".*"))
         for name, key in KEYS.items()}
files = {p.relative_to(vault).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
         for p in vault.rglob("*.csv")}
claims = []
for path in LeaseConfig.from_env().state_dir.glob("idempotency-*.sqlite"):
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as conn:
        claims.extend([core_token is None, None if parts is None else sum(map(bool, json.loads(parts)))]
                      for core_token, parts in conn.execute("SELECT core_token, core_parts FROM mutations WHERE state = 'executing'"))
print(json.dumps({"rows": rows, "files": files, "pages": pages, "holds": holds, "claims": claims}))
"""


@pytest.fixture(scope="module")
def service(tmp_path_factory: pytest.TempPathFactory, built_engine: Path) -> Iterator[Service]:  # noqa: F811
    with store_mode_service(tmp_path_factory.mktemp("batch"), built_engine) as found:
        open_every_command(found)
        # A new vault keeps its originals in a shared pool, which the engine leaves to Python. This one is an older vault.
        state_migration.clear_shared_originals_intent(found.root / "vault", authority_check=lambda: True)
        packages = next((found.root / "release").glob("lib/python*/site-packages"))
        (packages / "batch_deaths.py").write_text(DEATHS)
        (packages / "zz_batch_deaths.pth").write_text(
            "import os, sys; 'EVERMATTER_LOG_DIR' in os.environ and __import__('batch_deaths')\n")
        found.owner = found.token()
        yield found


def _running(service: Service, **settings: str) -> None:
    """Have the service run so. After a switch that went back, the engine saves only once what it derived is derived again."""
    service.running(**settings)

    def is_rebuilt() -> bool:
        [store] = (service.root / "state").glob("vault-*/collections.sqlite")
        with closing(sqlite3.connect(f"{store.as_uri()}?mode=ro", uri=True)) as conn:
            window = save_rebuild.interval(conn)
        return window is None or window.state != "rebuilding"

    if ON.items() <= settings.items():
        service.until(is_rebuilt, 120)


def _sender(service: Service, command: str, mark: str, *, count: int = 2,
            **arguments: Any) -> tuple[Callable[[], Any], dict[str, str]]:
    """What sends held uploads under one key."""
    lane = command.removeprefix("save_")
    session = SessionTokenCodec.parse(service.owner).session_id
    files = service.run(HOLD.replace("SESSION", repr(f"mcp-local:{session}")).replace("LANE", repr(lane))
                        .replace("NAMES", repr([f"{mark} winch.csv", f"{mark} anchor.csv"][:count])))
    fields = {"title": mark, "source_kind": "app-note"} if lane == "source" else {
        "scope": "Harbor watch", "category": "Lamp logs"}
    from evermatter.held_uploads import _key, _reference_secret

    def send() -> Any:
        return result_of(service.post_mcp(command, {**fields, "files": files, **arguments}, service.owner, key=mark))

    keys = {label: _key(_reference_secret(file["download_url"]))
            for label, file in zip(("winch", "anchor")[:count], files, strict=True)}
    return send, keys


def test_a_video_source_read_returns_to_python_after_either_save(service: Service) -> None:
    _running(service, **ON, **READ_ON)
    for count, title, video_id in ((1, "Winch on film", "t" * 11), (2, "Fittings on film", "p" * 11)):
        send, _keys = _sender(service, "save_source", title, count=count, url=f"https://www.youtube.com/watch?v={video_id}")
        files = send()["structuredContent"]["files"]
        assert [row["outcome"] for row in files] == ["stored"] * count
        for row in files:
            reply, way = in_time(service, lambda page=row["page"]: page_of(service, page))
            assert way == "page_unported"
            assert {"captions", "comments"} <= reply["parts"].keys()


def _left(service: Service, mark: str, keys: dict[str, str]) -> dict[str, Any]:
    """The files of a call that the vault has, and those that the store has a row for. ``claims`` has an item for each claim
    that is open: whether it names no single save, and how many files it names, or None where it is of Python's alone."""
    slug = mark.replace(" ", "-")
    found = service.run(LEFT.replace("KEYS", repr(keys)))
    holds = {name: [suffix.partition("-")[0] for suffix in files] for name, files in found.pop("holds").items()}
    claims = found.pop("claims")
    # By its bytes, because the last file of a call that is sent again can have the call's title alone.
    names = {hashlib.sha256(f"part\n{mark} {name}.csv\n".encode()).hexdigest(): name for name in ("winch", "anchor")}
    return {part: sorted(names[digest] for path, digest in rows.items() if mark in path or slug in path)
            for part, rows in found.items()} | {"holds": holds, "claims": claims}


def _said(answer: dict[str, Any]) -> dict[str, Any]:
    """What an answer says of the whole call, without what names it."""
    said = answer["structuredContent"]
    return {"files": [(row["outcome"], row.get("code")) for row in said.get("files", ())], "summary": said.get("summary"),
            "replayed": said.get("replayed"), "is_error": answer.get("isError")}


def _codes(answer: dict[str, Any]) -> set[str]:
    """The codes with which a call was refused, whole or for a file. The text around them speaks of other saves too."""
    said = _reply(answer)
    return {code for part in (said.get("error") or {}, *said.get("files", ())) if (code := part.get("code"))}


def _reply(answer: dict[str, Any]) -> dict[str, Any]:
    return answer.get("structuredContent") or json.loads(answer["content"][0]["text"])


def _sent_again(service: Service, command: str, writer: str) -> dict[str, Any]:
    """Send the call again while its first file is stored alone."""
    for number in ("one", "two", "three", "four", "five", "six"):  # Python saves while the engine is not ready or is busy
        mark = f"{command.removeprefix('save_')} waits {writer} {number}"
        send, keys = _sender(service, command, mark)
        if found := _stopped(service, send, mark, f"{writer} waits {number}", keys):
            return found
    raise AssertionError(f"no file was saved by the {writer}: {_by_writer(service, command)}\n{service.tail()}")


def _stopped(service: Service, send: Callable[[], Any], mark: str, where: str, keys: dict[str, str]) -> dict[str, Any] | None:
    dies, waiting = service.root / "dies", service.root / "waiting"
    waiting.unlink(missing_ok=True)
    dies.write_text(where)
    with ThreadPoolExecutor(2) as callers:
        first = callers.submit(send)
        try:
            service.until(lambda: first.done() or waiting.exists(), 120)
            if waiting.exists():
                second = callers.submit(send)
                wait([second], 10)
                is_early, before = second.done(), _left(service, mark, keys)
                dies.unlink()
                answers = [first.result(), second.result(), send()]
                return {"early": is_early, "before": before, "answers": [*map(_said, answers)], "after": _left(service, mark, keys)}
            return None  # The other writer saved.
        finally:
            dies.unlink(missing_ok=True)


@pytest.mark.parametrize("command", ["save_source", "save_evidence"])
def test_a_call_that_is_sent_again_in_the_middle_is_answered_as_a_whole(service: Service, command: str) -> None:
    """Catches a retry that is answered with the one file that the engine had stored, and a file that is stored twice.

    A call that Python saves alone behaves so. This guards that one of the engine's does too."""
    found: dict[str, dict[str, Any]] = {}
    for writer, settings in (("engine", ON), ("python", PYTHON_ONLY)):
        _running(service, **settings)
        found[writer] = _sent_again(service, command, writer)
    for waits in found.values():
        assert waits["early"] is False
        assert [waits["before"][kind] for kind in ("files", "rows", "pages")] == [["winch"]] * 3
        assert waits["after"] == _fully_saved()
        assert [said["files"] for said in waits["answers"]] == [[("stored", None)] * 2] * 3
    assert found["engine"]["answers"] == found["python"]["answers"]


def _fully_saved() -> dict[str, Any]:
    return {part: ["anchor", "winch"] for part in ("files", "rows", "pages")} | {
        "holds": {"anchor": [], "winch": []}, "claims": []}


class _Interrupted(NamedTuple):
    """A call whose service did what its file ``dies`` asked, before the call is sent again."""

    send: Callable[[], Any]
    mark: str
    keys: dict[str, str]
    answer: Any


def _interrupted(
    service: Service, command: str, how: str, settings: Mapping[str, str] = ON, *, is_swept: bool = False,
) -> _Interrupted:
    """Send calls until one goes the way ``how`` of `DEATHS`, for Python saves while the engine is not ready or is busy."""
    dies, unswept = service.root / "dies", service.root / "unswept"
    unswept.unlink(missing_ok=True) if is_swept else unswept.touch()
    is_death = "return" not in how
    service.owner = service.token()  # a session holds a bounded number of uploads, and a stop leaves some
    if is_death:
        service.stop()  # Each crash case gets a fresh supervisor restart window.
    _running(service, **settings)
    for trial in range(6):
        mark = f"{command[5:]} {how} try {trial}"
        send, keys = _sender(service, command, mark)
        worker = service.pid("worker")
        dies.write_text(f"{how} {trial}")
        with ThreadPoolExecutor(1) as callers:
            call = callers.submit(send)
            wait([call])
        is_hit = not dies.exists()
        dies.unlink(missing_ok=True)
        if is_hit:
            break
    else:
        pytest.fail(f"no call went the way {how!r}: {_by_writer(service, command)}")
    if is_death:
        service.until(lambda: service.pid("worker") not in (None, worker)
                      and service.get("/health/ready").status_code == 200, 120)
    if is_swept:
        service.until(lambda: not _left(service, mark, keys)["claims"], 120)
    return _Interrupted(send, mark, keys, None if is_death else call.result())


#: What the receipt says that the last sweep wrote: its state, its outcome, and whether it still holds the call.
RECEIPT = """
import json, os, sqlite3
from contextlib import closing
from pathlib import Path
from evermatter import write_intake
with closing(sqlite3.connect(write_intake.store_path(Path(os.environ["EVERMATTER_VAULT_PATH"])))) as conn:
    state, outcome, held = conn.execute("SELECT state, outcome, arguments IS NOT NULL FROM intake "
        "WHERE json_extract(outcome, '$.swept') ORDER BY seq DESC LIMIT 1").fetchone()
print(json.dumps([state, json.loads(outcome), bool(held)]))
"""

PYTHON_ONLY = {name: "600" for name in ON if name.startswith("EVERMATTER_BUSY")}
KINDS = ("files", "rows", "pages")


@COMMANDS
@pytest.mark.parametrize("position", [1, 2])
@pytest.mark.parametrize("fault", ["return", "die"])
def test_an_unsettled_part_is_recovered_before_the_batch_continues(service: Service, command: str, position: int, fault: str) -> None:
    call = _interrupted(service, command, f"settle {fault} {position}")
    if fault == "return":
        assert _codes(call.answer) == {"MUTATION_ACKNOWLEDGEMENT_PENDING"}, call.answer
    before = _left(service, call.mark, call.keys)
    assert [before[kind] for kind in KINDS] == [["winch"] if position == 1 else ["anchor", "winch"]] * 3
    assert all(sorted(files) == [".claimed", ".json"] for files in before["holds"].values())
    assert before["claims"] == [[True, position]]
    _answers_whole(service, call)


def _answers_whole(service: Service, call: _Interrupted) -> None:
    answer, cached = call.send(), call.send()
    first, replay = _said(answer), _said(cached)
    assert first["files"] == replay["files"] == [("stored", None)] * 2
    assert answer["structuredContent"]["files"] == cached["structuredContent"]["files"]
    assert first["summary"] == replay["summary"]
    assert (first["summary"]["stored"], first["summary"]["failed"]) == (2, 0)
    assert replay["replayed"] is True
    assert _left(service, call.mark, call.keys) == _fully_saved()


@COMMANDS
def test_a_service_that_stops_between_two_files_saves_the_second_on_a_retry(service: Service, command: str) -> None:
    call = _interrupted(service, command, "engine kept")
    before = _left(service, call.mark, call.keys)
    assert ([before[kind] for kind in KINDS], before["claims"]) == ([["winch"]] * 3, [[True, 1]])
    _answers_whole(service, call)


@COMMANDS
def test_a_lost_answer_is_given_after_the_uploads_have_ended(service: Service, command: str) -> None:
    """Catches a retry that asks for the uploads of files that are stored already, or stores a file again."""
    call = _interrupted(service, command, "settle die 2")
    service.run(AGED.replace("KEYS", repr(call.keys)))
    _answers_whole(service, call)


@COMMANDS
def test_a_call_that_stops_and_is_swept_ends_with_each_file_once(service: Service, command: str) -> None:
    """The engine kept the first file, and the process dies. Or it gave the second back too, and the process dies before
    Python's commit of it, or after it.

    Catches a retry that saves a file twice, and one that leaves out a file whose upload the sweep put back. Once Python has
    a file of the call no upload comes back, because nothing tells whether its save happened. The receipt is that of a call
    of Python's own which stops between two files.
    """
    own = _interrupted(service, command, "python kept", PYTHON_ONLY, is_swept=True)
    receipt = service.run(RECEIPT)
    assert receipt == ["failed", {"swept": True, "outcome_unknown": True}, True]
    assert _codes(own.send()) == {"HELD_UPLOAD_UNAVAILABLE"}
    one = _left(service, own.mark, own.keys)
    assert [one[kind] for kind in KINDS] == [["winch"]] * 3
    both, first = ["anchor", "winch"], ["winch"]
    for how, stopped, ended in (
        ("engine kept", [first, first, first], [both, both, both]),
        ("mixed before", [both, both, first], [both, both, first]),  # the start gave Python's file a row, and it has no page
        ("mixed after", [both, both, both], [both, both, both]),
    ):
        call = _interrupted(service, command, how, is_swept=True)
        assert service.run(RECEIPT) == receipt
        service.until(lambda call=call, rows=stopped[1]: _left(service, call.mark, call.keys)["rows"] == rows, TAKEN_UP)
        before = _left(service, call.mark, call.keys)
        assert ([before[kind] for kind in KINDS], before["claims"]) == (stopped, []), how
        answers = [call.send(), call.send()]
        after = _left(service, call.mark, call.keys)
        assert ([after[kind] for kind in KINDS], after["claims"]) == (ended, []), (how, answers)
        # The upload of a file that is stored is used up, so nothing can store it again.
        assert all(_codes(answer) == {"HELD_UPLOAD_UNAVAILABLE"} for answer in answers), (how, answers)
        stored = [sum("code" not in row for row in _reply(answer).get("files", ())) for answer in answers]
        # The answer names the file that this resend stored, and a further resend hears the same.
        assert stored == [len(ended[0]) - len(stopped[0])] * 2, (how, answers)


@COMMANDS
def test_a_call_that_landed_whole_and_is_swept_is_never_told_as_unknown(service: Service, command: str) -> None:
    """Catches a receipt that asks the person to look for files which are all in the store."""
    call = _interrupted(service, command, "settle die 2", is_swept=True)
    assert service.run(RECEIPT) == ["applied", {"swept": True, "committed": True}, False]
    answer = call.send()
    assert "MUTATION_OUTCOME_UNKNOWN" not in _codes(answer), answer
    after = _left(service, call.mark, call.keys)
    assert ([after[kind] for kind in KINDS], after["claims"]) == ([["anchor", "winch"]] * 3, [])


@COMMANDS
@pytest.mark.parametrize("writer", ["engine", "python"])
def test_a_file_that_has_its_name_and_no_commit_is_taken_up_at_the_start(service: Service, command: str, writer: str) -> None:
    """Catches a file that is in the vault twice: a service that stops between the two leaves a file without a row, its next
    start takes the file up as one that someone put there, and a retry stores it again. A retry before the sweep leaves
    the engine's claim to it, with the upload of the other file, and each one after it is not sent again."""
    call = _interrupted(service, command, f"{writer} placed", ON if writer == "engine" else PYTHON_ONLY, is_swept=writer == "python")
    service.until(lambda: _left(service, call.mark, call.keys)["rows"] == ["winch"], TAKEN_UP)
    before = _left(service, call.mark, call.keys)
    assert (before["files"], before["rows"], before["claims"]) == (["winch"], ["winch"], [[True, 1]] if writer == "engine" else [])
    if writer == "engine":
        for answer in (call.send(), call.send()):
            assert _codes(answer) == {"MUTATION_ACKNOWLEDGEMENT_PENDING"}, answer
            assert _left(service, call.mark, call.keys)["claims"] == [[True, 1]]
        (service.root / "unswept").unlink()
        service.until(lambda: not _left(service, call.mark, call.keys)["claims"], 120)
        assert _left(service, call.mark, call.keys)["holds"]["anchor"] == [".bin", ".json"]
    # The intake holds a resend of the engine's back until someone has looked. Python's has used its uploads up.
    said = "SAVE_HELD_READ_FIRST" if writer == "engine" else "HELD_UPLOAD_UNAVAILABLE"
    for answer in (call.send(), call.send()):
        assert _codes(answer) == {said}, answer
    after = _left(service, call.mark, call.keys)
    assert (after["files"], after["rows"]) == (["winch"], ["winch"])
    if writer == "python":  # as today: nobody makes the page of a file that was placed and not committed
        assert after["pages"] == []

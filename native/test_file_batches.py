"""A call that names several uploads: the engine keeps each file as a save of its own, and the call ends as Python ends it.

The first part runs both twins of `test_hunt_S3.py` through the same calls. The second kills a service in the middle.

Run it with the engine that ``EVERMATTER_READ_ENGINE_BINARY`` names:
``PYTHONPATH=src:tests:benchmarks:native pytest -p conftest native/test_file_batches.py``.
"""

from __future__ import annotations

import os
import sys
from collections import Counter
from collections.abc import Callable, Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor, wait
from pathlib import Path
from typing import Any

import test_hunt_S3 as hunt  # its folder is on the path, or is that of this script

#: A step of this file: from here on the engine says nothing about the save at each of these places of a later call. The
#: engine made that save where the step says so, and else it never heard of it.
SILENT = "a silent engine"
#: A step of this file: something that follows a stored file fails from here on.
BROKEN = "a broken step"


# --- the child: one twin ----------------------------------------------------------------------


def child(argv: list[str]) -> int:
    """`test_hunt_S3.child`, where a save names its uploads by what they hold, and `SILENT` and `BROKEN` are steps too."""
    from read_conformance.serve import Outcome
    from write_conformance import candidate, cases_evidence_files

    product = candidate.Python.call

    async def call(self: Any, at: Any, step: Any, arguments: Mapping[str, Any]) -> Any:
        if step.tool == SILENT:
            if hasattr(self, "core"):
                _say_nothing(self.core.client, arguments["places"], is_saved=arguments["saved"])
            return Outcome(False, {})
        if step.tool == BROKEN:
            _break(arguments["name"])
            return Outcome(False, {})
        if "held" in arguments:
            lane = step.tool.removeprefix("save_")
            cases_evidence_files._worker(True)
            files = [cases_evidence_files._held(file["name"], file["text"].encode(), file["mark"], "text/csv", lane=file.get("lane", lane))
                     for file in arguments["held"]]
            arguments = dict(("files", files) if name == "held" else (name, value) for name, value in arguments.items())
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


def _break(name: str) -> None:
    """Fail as a spent budget does, which is no `Exception`."""
    from evermatter import client_artifacts
    from evermatter.request_budget import ReadBudgetExhausted

    def failing(*_arguments: Any, **_options: Any) -> None:
        raise ReadBudgetExhausted("an invented fault")

    assert hasattr(client_artifacts, name)
    setattr(client_artifacts, name, failing)


if __name__ == "__main__":
    raise SystemExit(child(sys.argv[1:]))

import pytest  # noqa: E402
from read_door_service import Service, result_of  # noqa: E402
from test_read_door_service import ON as READ_ON  # noqa: E402
from test_read_door_service import in_time, page_of, store_mode_service  # noqa: E402
from test_read_engine import built_engine  # noqa: E402, F401
from test_record_review import LATE  # noqa: E402
from test_save_route import ON, _made, open_every_command  # noqa: E402
from write_conformance import served  # noqa: E402

from evermatter import state_migration  # noqa: E402
from evermatter.auth_sessions import SessionTokenCodec  # noqa: E402

pytestmark = [
    pytest.mark.timeout(900),
    pytest.mark.skipif(served.BINARY not in os.environ, reason=f"{served.BINARY} names no engine"),
]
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
    """Without the count of the pages that were derived, and the mark that a timer writes. The engine derives the shared index
    and log pages with each file, and Python derives them once, after the last one."""
    return [line for line in found.differences()
            if (": graph_meta.value:value " not in line or "generation: " not in line) and LATE not in line]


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
def test_a_file_that_the_engine_does_not_keep_is_python_s_and_the_others_are_kept(twins: Any, command: str) -> None:
    """A kind that the engine is not asked for, a name that it hands back, an upload that this command cannot claim, and a call
    of two of which one is left: a file that is stored twice, left out, or named and titled in another way."""
    is_source = command == "save_source"
    other_lane = "evidence" if is_source else "source"
    found = twins("root", [
        _save(command, _file("winch.csv"), _file("winch.html"), _file("anchor.csv")),
        _save(command, _file("rope.csv"), _file("ANCHOR.csv"), _file("bell.csv")),
        _save(command, _file("mast.csv"), _file("lamp.csv", lane=other_lane), _file("buoy.csv")),
        _save(command, _file("wick.csv", lane=other_lane), _file("oil.csv")), TREE])
    assert _differences(found) == []
    # Python derives the pages of a call at its end, so the engine waits for that once Python has kept a file.
    back = {"args_unported": 1, "derivation_behind": 1}
    assert _by(found) == ({"core": 7, **back} if is_source else {"core": 6, **back, "case_twin": 1})
    assert [[row["outcome"] for row in _rows(found, step)] for step in range(4)] == [
        ["stored"] * 3, ["stored", "stored" if is_source else "failed", "stored"], ["stored", "failed", "stored"], ["failed", "stored"]]


def test_the_same_bytes_twice_in_a_call_are_evidence_as_python_keeps_them(twins: Any) -> None:
    found = twins("root", [_save("save_evidence", _file("winch.csv"), _file("winch again.csv", "part,count\nwinch.csv,4\n")), TREE])
    assert _differences(found) == []
    assert _by(found) == {"core": 1, "args_unported": 1}


def test_a_source_batch_with_repeated_bytes_stays_with_python(twins: Any) -> None:
    found = twins("root", [_save("save_source", _file("winch.csv"), _file("winch again.csv", "part,count\nwinch.csv,4\n"),
                                 _file("anchor.csv")), TREE])
    assert _differences(found) == []
    assert [row.get("state", row["outcome"]) for row in _rows(found, 0)] == ["stored"] * 3
    assert _by(found) == {"args_unported": 1}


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


def test_a_caption_that_would_title_the_page_of_one_file_leaves_a_call_of_several_to_python(twins: Any) -> None:
    """Catches pages that have a title from the engine, where Python gives the pages of several files none."""
    found = twins("root", [_save("save_evidence", _file("winch.csv"), _file("anchor.csv"),
                                 description="The winch was greased. It turns again."), TREE])
    assert _differences(found) == []
    assert _by(found) == {"args_unported": 2}


@COMMANDS
@pytest.mark.parametrize("saved", [True, False], ids=["it saved", "it never heard"])
def test_an_engine_that_goes_silent_in_the_middle_leaves_each_file_once(twins: Any, command: str, saved: bool) -> None:
    """A file that Python saves beside the engine's own, one that neither saves, and a call that ends with the file."""
    found = twins("root", [{"tool": SILENT, "arguments": {"places": [1], "saved": saved}},
                           _save(command, _file("winch.csv"), _file("anchor.csv"), _file("rope.csv")), TREE])
    silent = [] if saved else [f"{hunt.CASE}#1: the engine made no save, for a reason of the run and not of the save: silent"]
    assert _differences(found) == silent
    assert _by(found) == ({"core": 3} if saved else {"core": 1, "silent": 1, "derivation_behind": 1})


@COMMANDS
@pytest.mark.parametrize("name", ["_schedule_media", "_name_tables"])
def test_a_step_that_fails_after_a_file_is_stored_costs_the_call_nothing(twins: Any, command: str, name: str) -> None:
    """A second copy by Python of a file that the engine stored, or a call that ends before its last file. Of one file too."""
    calls = [_save(command, _file("winch.csv"), _file("anchor.csv")), _save(command, _file("rope.csv"))]
    found = twins("root", [{"tool": BROKEN, "arguments": {"name": name}}, *calls])
    assert _by(found) == {"core": 3}
    assert [[row["outcome"] for row in _rows(found, step)] for step in (1, 2)] == [["stored", "stored"], ["stored"]]


# --- a service that dies in the middle --------------------------------------------------------

#: In the worker of the service, the file ``dies`` names a writer and where the worker stops with its engine: once the first
#: file that this writer saves has its name and no commit yet (``placed``), or once its commit stands (``kept``). With
#: ``waits`` it stops at the second point only until the file is gone.
DEATHS = """
import os, signal, time
from pathlib import Path
from evermatter import save_place, save_protocol
from evermatter.vault_store import write

commit, place, save = write.commit, save_place.place, save_protocol.SaveClient.save
at = Path(os.environ["EVERMATTER_LOG_DIR"]).with_name("dies")
engines = []

def reached(writer, point):
    asked = at.read_text() if at.exists() else ""
    if asked == f"{writer} waits" and point == "kept":
        at.with_name("waiting").touch()
        while at.exists():
            time.sleep(0.05)
    if asked == f"{writer} {point}":
        at.unlink()
        for engine in engines[-1:]:
            os.kill(engine, signal.SIGKILL)
        os.kill(os.getpid(), signal.SIGKILL)

def committing(writer, change, *arguments, **options):
    if change.binaries:
        reached("python", "placed")
    done = commit(writer, change, *arguments, **options)
    if change.binaries:
        reached("python", "kept")
    return done

def placing(*arguments, **options):
    said = place(*arguments, **options)
    reached("engine", "placed")
    return said

def saving(self, *arguments, **options):
    engines.append(self._engine[0])
    reply = save(self, *arguments, **options)
    if reply.status == save_protocol.SAVED:
        reached("engine", "kept")
    return reply

write.commit, save_place.place, save_protocol.SaveClient.save = committing, placing, saving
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
from contextlib import closing
from pathlib import Path
from evermatter.collection_store import connection
vault = Path(os.environ["EVERMATTER_VAULT_PATH"])
store = connection.store_path(vault)
with closing(connection.open_reader(store, governed=False)) as conn:
    rows = [row[0] for row in conn.execute("SELECT path FROM store_binaries")]
print(json.dumps({"rows": rows, "files": [path.relative_to(vault).as_posix() for path in vault.rglob("*.csv")]}))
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


def _sender(service: Service, command: str, mark: str, *, count: int = 2, **arguments: Any) -> Callable[[], Any]:
    """What sends held uploads under one key."""
    lane = command.removeprefix("save_")
    session = SessionTokenCodec.parse(service.owner).session_id
    files = service.run(HOLD.replace("SESSION", repr(f"mcp-local:{session}")).replace("LANE", repr(lane))
                        .replace("NAMES", repr([f"{mark} winch.csv", f"{mark} anchor.csv"][:count])))
    fields = {"title": mark, "source_kind": "app-note"} if lane == "source" else {
        "scope": "Harbor watch", "category": "Lamp logs"}
    return lambda: result_of(service.post_mcp(command, {**fields, "files": files, **arguments}, service.owner, key=mark))


def test_a_video_source_read_returns_to_python_after_either_save(service: Service) -> None:
    service.running(**ON, **READ_ON)
    for count, title, video_id in ((1, "Winch on film", "t" * 11), (2, "Fittings on film", "p" * 11)):
        send = _sender(service, "save_source", title, count=count, url=f"https://www.youtube.com/watch?v={video_id}")
        files = send()["structuredContent"]["files"]
        assert [row["outcome"] for row in files] == ["stored"] * count
        for row in files:
            reply, way = in_time(service, lambda page=row["page"]: page_of(service, page))
            assert way == "page_unported"
            assert {"captions", "comments"} <= reply["parts"].keys()


def _left(service: Service, mark: str) -> dict[str, Any]:
    """The files of a call that the vault has, and those that the store has a row for."""
    slug = mark.replace(" ", "-")
    return {part: sorted(name for path in found if mark in path or slug in path for name in ("winch", "anchor") if name in path)
            for part, found in service.run(LEFT).items()}


def _said(answer: dict[str, Any]) -> dict[str, Any]:
    """What an answer says of the whole call, without what names it."""
    said = answer["structuredContent"]
    return {"files": [(row["outcome"], row.get("code")) for row in said.get("files", ())], "summary": said.get("summary"),
            "replayed": said.get("replayed"), "is_error": answer.get("isError")}


def _sent_again(service: Service, command: str, point: str, writer: str) -> dict[str, Any]:
    """What a call leaves whose service stops at ``point`` of its first file, before it is sent again and after that, and
    what it says then. With ``waits`` nothing stops, and the call is sent again while its first file is stored alone."""
    for number in ("one", "two", "three", "four", "five", "six"):  # Python saves while the engine is not ready or is busy
        mark = f"{command.removeprefix('save_')} {point} {writer} {number}"
        if found := _stopped(service, _sender(service, command, mark), mark, f"{writer} {point}"):
            return found
    raise AssertionError(f"no file was saved by the {writer}: {dict(_made(service, command))}\n{service.tail()}")


def _stopped(service: Service, send: Callable[[], Any], mark: str, where: str) -> dict[str, Any] | None:
    dies, waiting, worker = service.root / "dies", service.root / "waiting", service.pid("worker")
    waiting.unlink(missing_ok=True)
    dies.write_text(where)
    with ThreadPoolExecutor(2) as callers:
        first = callers.submit(send)
        try:
            service.until(lambda: first.done() or waiting.exists(), 120)
            if waiting.exists():
                second = callers.submit(send)
                wait([second], 10)
                is_early, before = second.done(), _left(service, mark)
                dies.unlink()
                answers = [first.result(), second.result(), send()]
                return {"early": is_early, "before": before, "answers": [*map(_said, answers)], "after": _left(service, mark)}
            if dies.exists():  # the other writer saved
                return None
        finally:
            dies.unlink(missing_ok=True)
    service.until(lambda: service.pid("worker") not in (None, worker)
                  and service.get("/health/ready").status_code == 200, 120)
    before = _left(service, mark)
    answers = [send(), send()]
    return {"before": before, "answers": [*map(_said, answers)], "after": _left(service, mark)}


@pytest.mark.parametrize("command", ["save_source", "save_evidence"])
def test_a_call_that_is_sent_again_in_the_middle_is_answered_as_a_whole(service: Service, command: str) -> None:
    """Catches a retry that is answered with the one file that the engine had stored, and a file that is stored twice."""
    found: dict[str, dict[str, Any]] = {}
    for writer, settings in (("engine", ON), ("python", {name: "600" for name in ON if name.startswith("EVERMATTER_BUSY")})):
        service.running(**settings)
        found[writer] = {point: _sent_again(service, command, point, writer) for point in ("kept", "placed", "waits")}
    assert found["engine"] == found["python"]
    one, both = ({part: names for part in ("files", "rows")} for names in (["winch"], ["anchor", "winch"]))
    for point in ("kept", "placed"):  # the service's start takes up a file that has no row, whoever placed it
        assert (found["engine"][point]["before"], found["engine"][point]["after"]) == (one, one)
        assert [len(said["files"]) for said in found["engine"][point]["answers"]] == [2, 2]
    waits = found["engine"]["waits"]
    assert (waits["early"], waits["before"], waits["after"]) == (False, one, both)
    assert [said["files"] for said in waits["answers"]] == [[("stored", None)] * 2] * 3

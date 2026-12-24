"""The course of a run and what it leaves, with a stand-in for the arm, and two real arms."""

from __future__ import annotations

import hashlib
import http.server
import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from user_cost import arms, block, encoder, run, stores
from user_cost import box as boxes
from user_cost import lean as lean_module
from user_cost.test_stores import built  # noqa: F401 - a fixture

pytestmark = pytest.mark.timeout(400)
ENGINE = Path(os.environ.get("EVERMATTER_READ_ENGINE_BINARY") 
              or boxes.REPOSITORY / "native/read-engine/target/release/evermatter-read")


def why_no_box() -> str | None:
    try:
        with boxes.Box(f"probe-{os.getpid()}"):
            return None
    except boxes.NoBox as refused:
        return str(refused)


NO_BOX = why_no_box()
needs_box = pytest.mark.skipif(NO_BOX is not None, reason=f"this machine gives no control group: {NO_BOX}")


class Stand:
    """An arm whose one process holds some memory. A search is refused once with a wait, as by a cold store."""

    def __init__(self, name, root, **given):
        self.name, self.root, self.asked, self.lock = name, root, 0, threading.Lock()

    def start(self, box):
        code = "import time; held = bytearray(b'x') * (32 << 20); print('up', flush=True); time.sleep(600)"
        self.process = box.popen([sys.executable, "-c", code], stdout=subprocess.PIPE)
        assert self.process.stdout.readline() == b"up\n"

    def processes(self):
        return {"worker": self.process.pid}

    def facts(self):
        return {"settings": {}}

    def ask(self, request):
        with self.lock:
            self.asked += 1
            asked = self.asked
        if asked == 1:
            return {"status": "refused", "by": "python", "why": None,
                    "reply": {"error": {"code": "MUTATION_WARMING", "retry": {"after_s": 0.1}}}}
        if request["arguments"].get("query") == "kill":
            os.kill(self.process.pid, signal.SIGKILL)
        if request["arguments"].get("query") == "refuse":
            return {"status": "refused", "by": "python", "why": None, "reply": {"error": {"code": "NO"}}}
        return {"status": "ok", "by": "python", "why": None, "reply": {"echo": request["arguments"]}}

    def stop(self):
        self.process.kill()
        self.process.wait()


def for_the_ordinary_user(folder: Path) -> None:
    """A run that root starts goes on as the ordinary user, who has to get into what root made here."""
    if (who := boxes.account()) is not None:
        for path in (folder, *folder.rglob("*")):
            os.chown(path, who.pw_uid, who.pw_gid, follow_symlinks=False)
        for parent in folder.parents[:2]:
            parent.chmod(0o755)


def request(n, phase, at_ms=0, caller=0, query="kelp", kind="search"):
    return {"n": n, "phase": phase, "kind": kind, "tool": "search_memory", "arguments": {"query": query}, "at_ms": at_ms,
            "caller": caller}


PLAN = [request(0, "warm"), request(1, "hour"), request(2, "hour", 100, query="moss"), request(3, "burst"),
        request(4, "burst", caller=1), request(5, "saves")]


@pytest.fixture
def order(tmp_path, monkeypatch):
    """The arguments of a run over an invented vault of no size, with the stand-in for its arm."""
    for mode in stores.MODES:
        (tmp_path / "stores" / mode / "root/vault").mkdir(parents=True)
        (tmp_path / "stores" / mode / "root/state").mkdir()
        (tmp_path / "stores" / mode / "store.json").write_text(json.dumps({"notes": 0, "seed": 7, "mode": mode}))
    (tmp_path / "out").mkdir()
    monkeypatch.setattr(arms, "make", Stand)
    monkeypatch.setattr(stores, "STILL_SECONDS", 0.2)
    given = SimpleNamespace(
        arm="worker", store=tmp_path / "stores", plan=tmp_path / "plan.jsonl", out=tmp_path / "out", block=1,
        order=os.getpid(), engine=Path("none"), again=False, encoder=None, recording=None, engine_memory_mb=1, door_memory_mb=1,
        phase_seconds={"warm": 0.3, "hour": 0.4, "burst": 0.2, "saves": 0.2, "idle": 0.3})
    given.tell = lambda plan: given.plan.write_text("".join(json.dumps(line) + "\n" for line in plan))
    given.tell(PLAN)
    yield given
    shutil.rmtree(stores.LIVE / run.run_name("worker", 1, os.getpid(), False), ignore_errors=True)


def lines(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines()]


def measured(given) -> tuple[bool, Path, dict]:
    course = run.Run(given, lambda reader: {"bytes": None, "why": "a test"})
    valid = course.measure()
    return valid, course.out, json.loads((course.out / "run.json").read_text())


@needs_box
def test_a_run_leaves_everything_that_is_calculated_from(order):
    """Catches a request, a phase or a file that a run forgets to write down."""
    valid, out, told = measured(order)
    assert valid, told["why_not"]
    asked = lines(out / "requests.jsonl")
    assert {line["n"] for line in asked} == {line["n"] for line in PLAN}
    for line in asked:
        reply = (out / "replies" / f"{line['n']}.json").read_bytes()
        assert (hashlib.sha256(reply).hexdigest()[:run.REPLY_HASH], len(reply)) == (line["reply"], line["bytes"])
        assert not line["begin"] % 10_000 and not line["end"] % 10_000
    assert [phase["name"] for phase in told["phases"]] == list(run.PHASES)
    ends = [told["started"], *(phase["end"] for phase in told["phases"])]
    assert [phase["begin"] for phase in told["phases"]] == ends[:-1] and ends == sorted(ends)
    for line in asked:
        phase = next(phase for phase in told["phases"] if phase["name"] == line["phase"])
        assert phase["begin"] <= line["begin"] <= line["end"] <= phase["end"]
    assert told["started"] < told["ready"] < told["first_answer"] and told["cpu_to_first_answer"] > 0
    assert told["facts"]["asked_again"]["warm"] == {"MUTATION_WARMING": 1}
    assert told["served"]["burst"] == {"rust": 0, "python": 2}
    first, last = lines(order.out / "manifest.jsonl")
    assert (first["state"], first["valid"], last["state"], last["valid"]) == ("began", None, "ended", True)
    assert set(last["files"]) == {path.name for path in out.iterdir() if path.is_file()} >= {
        "run.json", "samples.jsonl", "stat.jsonl", "cpu.jsonl", "processes.jsonl", "requests.jsonl"}
    for name, digest in last["files"].items():
        assert hashlib.sha256((out / name).read_bytes()).hexdigest() == digest
    # Every look of the sampler is in the file, and the memory of the one process.
    samples = lines(out / "samples.jsonl")
    assert sum(1 + line["same"] for line in samples) == told["facts"]["sampled"]["looks"] > 10
    assert max(line["charge"] for line in samples) > 32 << 20
    assert {line["role"] for line in lines(out / "processes.jsonl")} == {"worker"}


@needs_box
def test_a_second_run_into_the_same_folder_is_refused(order):
    """Catches a run that is written over. The refusal leaves no line in the manifest."""
    folder = order.out / run.run_name("worker", 1, order.order, False)
    folder.mkdir()
    (folder / "samples.jsonl").write_text("kept")
    with pytest.raises(FileExistsError):
        measured(order)
    assert (folder / "samples.jsonl").read_text() == "kept" and not (order.out / "manifest.jsonl").exists()


@needs_box
def test_a_plan_that_is_cut_short_makes_the_run_invalid(order):
    """Catches a run that counts although it did less than the others."""
    order.tell([*PLAN, request(6, "saves", at_ms=5000)])
    valid, out, told = measured(order)
    assert not valid and told["why_not"] == ["the plan was not sent whole: 6 of 7 requests"]
    assert lines(order.out / "manifest.jsonl")[-1]["why_not"] == told["why_not"]


@pytest.mark.parametrize("phase", ["burst", "hour"])
def test_a_burst_ends_with_its_time_and_an_hour_with_its_requests(tmp_path, phase):
    """Catches a slow arm that stays longer under load than a fast one, and requests that vanish without a count."""
    slow = SimpleNamespace(ask=lambda request: time.sleep(0.05) or {"status": "ok", "by": "python", "why": None, "reply": {}})
    callers, seconds = run.Callers(slow, tmp_path, lambda: 1), 0.6
    requests = [request(n, phase, at_ms=n // 2, caller=n % 2) for n in range(80)]
    for thread in callers.begin(requests, seconds):
        thread.join()
    callers.close()
    asked = lines(tmp_path / "requests.jsonl")
    assert len(asked) == callers.sent == 80 - callers.unsent.total()
    if phase == "burst":
        # A caller cannot begin more than 12 of its 40 in the time. Both were cut, each at its own next request.
        assert all(0 < sum(line["n"] % 2 == caller for line in asked) <= 12 for caller in (0, 1))
    else:
        assert callers.sent == 80


@pytest.mark.parametrize(("arm", "statuses", "valid"), [
    ("worker", ("refused", "refused"), False), ("worker", ("refused", "ok"), True), ("engine", ("refused", "refused"), True),
    ("engine", ("refused", "failed"), False), ("engine", ("failed", "ok"), True)])
def test_the_engine_may_have_nothing_of_a_phase(order, tmp_path, monkeypatch, arm, statuses, valid):
    """Catches a replay that counts for nothing because Python alone served the saves, and one that counts although it
    broke."""
    monkeypatch.setattr(stores, "owed", lambda root: {})
    answers = iter(statuses)
    asked = SimpleNamespace(processes=dict, ask=lambda request: {
        "status": next(answers), "by": None, "why": "x", "reply": None})
    order.arm = arm
    order.store.joinpath("store").mkdir(exist_ok=True)
    course = run.Run(order, dict)
    course.plan = [request(1, "saves"), request(2, "saves", 1)]
    course.looks = SimpleNamespace(edge=lambda: {"t": run.now()})
    course.callers = run.Callers(asked, tmp_path, lambda: 1)
    course._phase(asked, "saves", 0.1, run.now())
    assert (course.why_not == []) == valid, course.why_not
    assert course.callers.sent == 2


@needs_box
def test_a_phase_without_an_answer_makes_the_run_invalid(order):
    order.tell([request(line["n"], line["phase"], query="refuse") if line["phase"] == "burst" else line for line in PLAN])
    valid, _, told = measured(order)
    assert not valid and told["why_not"] == ["no request of burst was answered"]


@needs_box
def test_a_process_that_ends_makes_the_run_invalid(order):
    """Catches a run that goes on without the process that it measures, or that is not written then."""
    order.tell([request(line["n"], line["phase"], query="kill") if line["n"] == 2 else line for line in PLAN])
    order.phase_seconds["idle"] = 60.0
    begun = time.monotonic()
    valid, out, told = measured(order)
    assert not valid and "the process worker ended" in told["why_not"]
    assert time.monotonic() - begun < 30, "the run waited for its last phase"
    assert lines(out / "samples.jsonl") and [phase["name"] for phase in told["phases"]] == ["warm", "hour"]


@needs_box
def test_what_the_box_says_makes_a_run_invalid(order):
    """Catches a rule that is not read from what the sampler gives."""
    course = run.Run(order, lambda reader: {})
    course.plan = []
    good = {"events": {"oom_kill": 0}, "swap": 0, "gap": run.MAX_GAP}
    for change, word in (({}, None), ({"events": {"oom_kill": 1}}, "want of memory"), ({"swap": 4096}, "swap"),
                         ({"gap": run.MAX_GAP + 1}, "apart")):
        course.end, course.why_not = {**good, **change}, []
        course._judge()
        assert len(course.why_not) == (word is not None) and all(word in line for line in course.why_not)


@needs_box
def test_a_killed_run_leaves_its_first_line_and_its_samples(order, tmp_path):
    """Catches samples that are written only at the end, and a box whose processes outlive the run."""
    order.phase_seconds["idle"] = 60
    code = f"""
import argparse
from pathlib import Path
from user_cost import arms, run, test_run, stores
arms.make, stores.STILL_SECONDS = test_run.Stand, 0.2
given = argparse.Namespace(arm="worker", store=Path({str(order.store)!r}), plan=Path({str(order.plan)!r}), block=1,
    out=Path({str(order.out)!r}), order={order.order}, engine=Path("none"), again=False, encoder=None, recording=None,
    engine_memory_mb=1, door_memory_mb=1, phase_seconds={order.phase_seconds!r})
run.Run(given, dict).measure()
"""
    folder = order.out / run.run_name("worker", 1, order.order, False)
    process = subprocess.Popen([sys.executable, "-c", code], env=boxes.environment())
    try:
        deadline = time.monotonic() + 60
        while not (folder / "requests.jsonl").exists() or len(lines(folder / "requests.jsonl")) < len(PLAN):
            assert process.poll() is None and time.monotonic() < deadline
            time.sleep(0.1)
        parent = boxes.layout().mounts["memory"] / boxes.PARENT / folder.name
        assert (parent / "cgroup.procs").read_text().strip()
    finally:
        process.kill()
        process.wait()
    (first,) = lines(order.out / "manifest.jsonl")
    assert first["state"] == "began" and first["run"] == folder.name
    assert sum(1 + line["same"] for line in lines(folder / "samples.jsonl")) > 5
    deadline = time.monotonic() + 10
    while parent.exists():
        assert time.monotonic() < deadline, "the box outlived its run"
        time.sleep(0.05)


def test_the_length_of_a_phase_is_read():
    assert run.phase_seconds("hour=20,idle=0") == {**run.PHASES, "hour": 20.0, "idle": 0.0}
    with pytest.raises(run.argparse.ArgumentTypeError, match="no phase"):
        run.phase_seconds("night=3")


def test_an_answer_that_names_what_it_lacks_is_not_whole():
    """Catches a warm phase that ends while the search still starts up."""
    whole = lambda reply, status="ok": arms.full({"status": status, "reply": reply})  # noqa: E731
    assert whole({"result": {"hits": []}}) and whole({"next_action": {"state": "search_miss"}})
    assert not whole({"result": {"hits": [], "notice": "Search is still starting up"}})
    assert not whole({"next_action": {"state": "index_warming"}})
    assert not whole({"hits": []}, "refused")
    assert whole("A page as the engine gives it to the door")


def test_no_secret_comes_into_the_raw_data():
    """Catches a credential, also an invented one, in what a session prints and somebody stores."""
    given = {"EVERMATTER_LEASE_TOKEN": "a-token", "EVERMATTER_REST_API_KEY": "a-key", "EVERMATTER_LOG_DIR": "/logs",
             "SESSION_NOTE": "not ours", "PATH": "/bin:/usr/bin"}
    # The child stays one program: while it becomes another one, its settings in /proc read as empty for a moment.
    with subprocess.Popen(["sh", "-c", "echo up; read line"], env=given, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE) as process:
        try:
            assert process.stdout.readline() == b"up\n"
            assert arms.environment_of(process.pid) == {
                "EVERMATTER_LEASE_TOKEN": "(kept back)", "EVERMATTER_LOG_DIR": "/logs", "EVERMATTER_REST_API_KEY": "(kept back)"}
        finally:
            process.kill()


def test_nobody_counts_calls_that_were_made_at_once():
    """Catches counters of four callers read as if they were one caller's."""
    arm = object.__new__(arms.Managed)
    arm.mixed, arm._lock, arm._inside, arm._crowded, arm._seen = True, threading.Lock(), 0, False, {}
    reads = []
    counters, both = {"served": 0, "passes": {}}, threading.Barrier(2)

    class Tools:
        meet = False

        def call(self, tool, arguments, client=None):
            if self.meet:
                both.wait(10)
            if arguments.get("give_back"):
                counters["passes"]["page_unported"] = counters["passes"].get("page_unported", 0) + 1
            else:
                counters["served"] += 1
            return "ok", {}

    arm.client = Tools()
    arm._door = lambda: reads.append(1) or json.loads(json.dumps(counters))
    call = lambda **given: arm.ask({"tool": "read_page", "arguments": given})  # noqa: E731
    assert (call()["by"], call()["why"]) == ("rust", None)
    assert (call(give_back=True)["by"], call(give_back=True)["why"]) == ("python", "page_unported")
    assert len(reads) == 5, "the counters are read once before the first call, and then once after each"
    arm.client.meet, found = True, []
    threads = [threading.Thread(target=lambda: found.append(call())) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert [answer["by"] for answer in found] == [None, None] and {answer["why"] for answer in found} == {"several_callers"}
    arm.client.meet = False
    counters["served"] += 5  # what the crowd did must not count for the next one
    answer = call(give_back=True)
    assert (answer["by"], answer["why"]) == ("python", "page_unported")
    # Who answered can be asked later, so that reading the counters is in no time that is measured.
    count, answer = len(reads), arm.ask({"tool": "read_page", "arguments": {}}, later=True)
    assert len(reads) == count and "by" not in answer and answer["who"]() == ("rust", None)
    ends = []
    arm._door = lambda: ends.append(boxes.now()) or json.loads(json.dumps(counters))
    assert call()["end"] <= ends[-1] + 10_000


def test_a_call_names_its_client_and_the_next_one_does_not():
    """Catches a recall that comes from nobody: the product then counts all of them as one client's."""
    heard = []

    class Listener(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_POST(self):
            self.rfile.read(int(self.headers["content-length"]))
            heard.append((self.headers["user-agent"], self.headers["authorization"]))
            said = json.dumps({"result": {"structuredContent": {}}}).encode()
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(said)))
            self.end_headers()
            self.wfile.write(said)

        def log_message(self, *said):
            pass

    with http.server.HTTPServer(("127.0.0.1", 0), Listener) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        client = arms.Client(server.server_port, {"authorization": "proof"})
        assert [client.call("recall_context", {}, name)[0] for name in ("client-3", None)] == ["ok", "ok"]
        client._mine.link.close()
        server.shutdown()
    assert heard == [("client-3", "proof"), (None, "proof")]


def test_a_lean_arm_gets_its_settings_on_top(monkeypatch, tmp_path):
    """Catches a lean arm that is only a second plain one: the comparison would show nothing."""
    monkeypatch.setattr(lean_module, "settings", lambda name: {"MALLOC_ARENA_MAX": name})
    given: dict[str, dict] = {}

    class Kept(Exception):
        pass

    class Box:
        def popen(self, args, *, env, **more):
            given[arm.name] = env
            raise Kept

    monkeypatch.setattr(arms, "release", lambda *parts: Path("python"))
    monkeypatch.setattr(arms.Worker, "headers", lambda self, environment: {})
    for name in ("cell", "cell-lean", "worker", "worker-lean"):
        arm = arms.make(name, tmp_path)
        with pytest.raises(Kept):
            arm.start(Box())
        arm.stop()
    assert given["cell"]["MALLOC_ARENA_MAX"] == given["worker"]["MALLOC_ARENA_MAX"] == "2"
    for plain in ("cell", "worker"):
        lean = given[f"{plain}-lean"]
        assert lean["MALLOC_ARENA_MAX"] == f"{plain}-lean" and set(lean) == set(given[plain])
    assert given["cell"]["EVERMATTER_CLOUD_RESOURCE_POLICY"] == "service-v1"


def test_two_cells_can_stand_on_one_machine(tmp_path):
    """Catches cells that share an id: the product binds a socket of that name, so only the first of them would start."""
    one, two = (arms.cell(tmp_path / name, encoder.small()) for name in ("one", "two"))
    assert one[arms.CELL_ID] != two[arms.CELL_ID] and one[arms.CELL_ID] == arms.cell(tmp_path / "one", encoder.small())[arms.CELL_ID]
    assert {len(one[arms.CELL_ID]), len(two[arms.CELL_ID])} == {len(arms.SAME_CELL)}


def test_the_replies_of_two_cells_differ_by_nothing_but_what_they_say(tmp_path):
    """Catches an invented id that makes every reply of a cell differ, and a reply of another vault that no longer does."""
    replies = []
    for name in ("cell", "cell-lean"):
        arm = arms.make(name, tmp_path / name)
        said = {"text": arms.cell_id(arm.root), "store": {"vault_id": arms.cell_id(arm.root)}}
        arm.client = SimpleNamespace(call=lambda tool, arguments, client, said=said: ("ok", said))
        replies.append(arm.ask({"tool": "read_page", "arguments": {}})["reply"])
    assert replies[0]["store"] == replies[1]["store"] == {"vault_id": arms.SAME_CELL}
    assert replies[0]["text"] != replies[1]["text"]
    arm.client = SimpleNamespace(call=lambda tool, arguments, client: ("ok", {"store": {"vault_id": "another"}}))
    assert arm.ask({"tool": "read_page", "arguments": {}})["reply"] == {"store": {"vault_id": "another"}}


def real_plan(vault: dict) -> list[dict]:
    """A few requests of each kind over a built vault."""
    page, collection = vault["pages"][0]["path"], vault["collections"][0]["name"]
    calls = {"recall": ("recall_context", {"turn": "Which lantern hangs at the bridge?"}),
             "search": ("search_memory", {"query": "bridge lantern"}), "page_read": ("read_page", {"page": page}),
             "records_query": ("query_records", {"collection": collection, "limit": 5}),
             "observation": ("add_observation", {"note": page, "category": "fact", "text": "The mallet lies on the bench."})}
    wanted = [("warm", "recall", 0, 0), ("warm", "search", 0, 0), ("hour", "page_read", 0, 0), ("hour", "search", 500, 0),
              ("hour", "records_query", 1000, 0), *(("burst", kind, 0, n) for n, kind in enumerate(("recall", "search") * 2)),
              ("saves", "observation", 0, 0)]
    return [{"n": n, "phase": phase, "kind": kind, "tool": calls[kind][0], "arguments": calls[kind][1], "at_ms": at_ms,
             "caller": caller} for n, (phase, kind, at_ms, caller) in enumerate(wanted)]


@needs_box
@pytest.mark.parametrize("arm", ["cell", "mix"])
def test_a_real_arm_serves_the_plan(built, tmp_path, arm):  # noqa: F811
    """Catches an arm that the product no longer starts, and processes that the box does not hold."""
    if arm == "mix" and not ENGINE.is_file():
        pytest.skip(f"the read engine is not built: {ENGINE}")
    vault = json.loads((built / arms.MODES[arm] / "store.json").read_text())
    plan = tmp_path / "plan.jsonl"
    plan.write_text("".join(json.dumps(line) + "\n" for line in real_plan(vault)))
    for folder in (tmp_path, built):
        for_the_ordinary_user(folder)
    order = os.getpid()
    done = subprocess.run(
        [sys.executable, "-m", "user_cost.run", "--arm", arm, "--store", built, "--plan", plan, "--out", tmp_path / "out",
         "--block", "1", "--order", str(order), "--engine", ENGINE, "--phase-seconds", "warm=1,hour=2,burst=1,saves=2,idle=1"],
        capture_output=True, text=True, check=False, env=boxes.environment())
    name = run.run_name(arm, 1, order, False)
    try:
        assert done.returncode == 0, done.stdout + done.stderr
        told = json.loads((tmp_path / "out" / name / "run.json").read_text())
        roles = {"cell": {"worker"}, "mix": {"launcher", "worker", "door", "engine"}}[arm]
        assert {process["role"] for process in told["processes"]} == roles
        asked = lines(tmp_path / "out" / name / "requests.jsonl")
        assert all(line["status"] == "ok" for line in asked)
        if arm == "mix":
            assert {line["by"] for line in asked if line["phase"] == "hour"} == {"rust"}
            assert {line["by"] for line in asked if line["phase"] == "burst"} == {None}
            # Which side answers a request of a burst is the product's to decide; each is counted once, and a reason given.
            burst = told["served"]["burst"]
            assert burst["rust"] + burst["python"] == 4, told["facts"]["given_back"]
            assert sum(told["facts"]["given_back"].get("burst", {}).values()) == burst["python"]
            assert told["vectors"]["held"] > 0
        (ended,) = [line for line in lines(tmp_path / "out/manifest.jsonl") if line["state"] == "ended"]
        assert set(ended["switches"]) == roles and ended["switches_same_at_end"] is True
    finally:
        shutil.rmtree(stores.LIVE / name, ignore_errors=True)


# -- a block ---------------------------------------------------------------------------------------------------------

#: Read by every Python that a block starts: the stand-in for all arms, also for the two modules that others write.
SITE = """
import sys, types
from user_cost import arms, stores, test_run


class Broken(test_run.Stand):
    def start(self, box):
        raise RuntimeError("this one does not start")


class Replay(test_run.Stand):
    def __init__(self, recording, engine):
        assert (recording.name, engine.name) == ("recording", "engine")
        super().__init__("engine", None)


arms.make = lambda name, root, **given: (Broken if name == "worker-lean" else test_run.Stand)(name, root, **given)
stores.STILL_SECONDS = 0.2
sys.modules["user_cost.replay"] = types.SimpleNamespace(ReplayArm=Replay)
"""


def test_every_arm_stands_at_every_place_over_the_blocks():
    """Catches an order that does not turn, and a second run that takes the folder of the first."""
    for name, places in block.SETS.items():
        turns = [block.turned(name, number) for number in range(1, len(places) + 1)]
        assert [arm for arm, _, _ in turns[0]] == list(places)
        for place in range(len(places)):
            assert sorted(turn[place][0] for turn in turns) == sorted(places)
        for turn in turns:
            assert [place for _, place, _ in turn] == list(range(1, len(places) + 1))
            assert sorted(arm for arm, _, again in turn if again) == sorted(
                arm for arm in set(places) if places.count(arm) == 2)
            assert next(again for arm, _, again in turn if arm == places[0]) is False


def test_a_block_whose_plan_does_not_fit_is_refused_before_it_starts(order, tmp_path, capsys, monkeypatch):
    """Catches a plan for a whole hour in a phase of five minutes: every arm would run to its end and be worth nothing."""
    monkeypatch.setattr(run, "beside", lambda orders: pytest.fail("a run began"))
    late = tmp_path / "late.jsonl"
    late.write_text("".join(json.dumps(line) + "\n" for line in [*PLAN, request(6, "hour", at_ms=301_000)]))
    call = ["--set", "files", "--block", "1", "--stores", str(order.store), "--plan", str(late), "--engine", "none",
            "--out", str(tmp_path / "blocks")]
    with pytest.raises(SystemExit):
        block.main([*call, "--phase-seconds", "hour=300"])
    assert "a request of hour is due after 301 s, and the phase has 300 s" in capsys.readouterr().err
    assert not (tmp_path / "blocks").exists()


@needs_box
def test_an_arm_of_a_block_that_fails_does_not_end_the_others(order, tmp_path):
    """Catches a block that stops with its first failure, and runs that end before all have their last sample."""
    (tmp_path / "site").mkdir()
    (tmp_path / "site/sitecustomize.py").write_text(SITE)
    for made in ("recording", "engine"):
        (tmp_path / made).write_text("a stand-in")
    for_the_ordinary_user(tmp_path)
    number = 1000 + os.getpid()
    names = {run.run_name(arm, number, place, again): arm for arm, place, again in block.turned("store", number)}
    done = subprocess.run(
        [sys.executable, "-m", "user_cost.block", "--set", "store", "--block", str(number), "--stores", order.store,
         "--recording", tmp_path / "recording", "--plan", order.plan, "--out", order.out, "--engine", tmp_path / "engine",
         "--minutes-apart", "0.005", "--phase-seconds", "warm=0.3,hour=0.3,burst=0.2,saves=0.2,idle=0.2"],
        capture_output=True, text=True, check=False,
        env={**boxes.environment(), "PYTHONPATH": f"{tmp_path / 'site'}:{boxes.environment()['PYTHONPATH']}"})
    try:
        assert done.returncode == 1, done.stdout + done.stderr
        told = lines(order.out / "manifest.jsonl")
        ended = {line["run"]: line for line in told if line["state"] == "ended"}
        assert set(ended) == set(names) and len(told) == 2 * len(names), done.stderr
        for name, line in ended.items():
            assert line["valid"] == (names[name] != "worker-lean"), line["why_not"]
        assert json.loads(done.stdout.splitlines()[-1])["runs"] == {name: int(not ended[name]["valid"]) for name in names}
        good = [json.loads((order.out / name / "run.json").read_text()) for name, line in ended.items() if line["valid"]]
        kernel = [found["facts"]["kernel_reclaimable"] for found in good]
        if os.geteuid() == 0 and boxes.layout().version == 1:
            # Another box on this machine, as another worker of this session may have, is a reason not to read it.
            assert all(found["why"].startswith("another box") if found["bytes"] is None
                       else found["before"] - found["after"] == found["bytes"] for found in kernel)
        else:
            assert all(found["bytes"] is None and found["why"] for found in kernel)
        assert not [path for path in (boxes.layout().mounts["memory"] / boxes.PARENT).glob(f"{number}-*")]
    finally:
        for name in names:
            shutil.rmtree(stores.LIVE / name, ignore_errors=True)

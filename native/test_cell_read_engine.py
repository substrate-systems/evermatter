"""Run the cell HTTP worker on an invented store with a gateway signing requests over loopback."""

from __future__ import annotations

import json
import os
import resource
import signal
import sqlite3
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from pathlib import Path

import httpx
import pytest
import record_fixtures
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from read_door_service import HEADERS, free_ports, make_release, result_of
from test_cloud_upload_bridge import CELL_ID, LOGIN_A, TOKEN, _mcp_origin
from test_read_engine import built_engine  # noqa: F401

from evermatter import cell_read_compare, cell_read_engine, cloud_cell, read_engine_client

pytestmark = pytest.mark.timeout(600, method="signal")
PAGE = "Tide sample"
COLLECTION = "Publications ledger"

# Only the disposable volume's preparation enables the migration. The serving worker runs the shipped release.
PREPARE = r"""
import json, os, sys, uuid
from pathlib import Path
from evermatter import cell_init, cell_store, writer_lease
from evermatter.collection_store import capability
from evermatter.governance.principal import library_scope
from evermatter.record_memory import record_memory
root, home = Path(os.environ["EVERMATTER_VAULT_PATH"]), Path.home()
with library_scope():
    cell_init.run_cell_init(root, host_root=home)
    collection, manifest, item = json.loads(sys.argv[2])
    record_memory(root, "create", manifest_path=collection, scaffold=True, manifest_text=manifest, why="Seed a ledger")
    record_memory(root, "append", collection=collection, item=item, why="Log a publication")
    for n in range(int(sys.argv[1])):
        title = f"Tide sample {n}" if n else "Tide sample"
        page = root / "Knowledge Base" / "Notes" / "Insights" / (title + ".md")
        page.parent.mkdir(parents=True, exist_ok=True)
        page.write_text(f"---\ntitle: {title}\ntype: insight\nstatus: active\nevermatter_id: {uuid.uuid4()}\n"
                        f"---\n# {title}\n\n## Observations\n\n- [fact] High water at station {n}. #tides\n")
    capability.RELEASED |= {capability.VAULT_STORE_CLOUD_V1}
    status = cell_store.run_in_cell(root, host_root=home, key="migrate:0123abcd")
    assert status["last_outcome"] == cell_store.MIGRATED, status
    writer_lease.stop_server_lifecycle()
"""


# A cell opens a command after this many comparisons of its own. Most tests here begin with an open one. A cell's container
# always has a limit of memory. The machine of a test may have none, and then the brakes would rest every comparison.
AS_IN_A_CELL = """
from evermatter import cell_read_compare, media_brakes
cell_read_compare.PROOF_READS = {floor}
media_brakes.read_cell = lambda **_: media_brakes.CellMemory(anon=0, max=4 << 30, high=None, pressure_avg10=0.0)
"""


class Cell:
    def __init__(self, root: Path, binary: Path, pages: int = 1, floor: int = 0):
        self.root = root
        self.python = make_release(root / "release", binary)
        self.binary = read_engine_client.engine_binary(self.python)
        self.key = Ed25519PrivateKey.generate()
        self.log = root / "output"
        self.env = {
            "PATH": os.environ["PATH"], "HOME": str(root / "host"),
            "EVERMATTER_VAULT_PATH": str(root / "vault"), "EVERMATTER_STATE_ROOT": str(root / "host/state"),
            "EVERMATTER_CLOUD_CELL": "1", "EVERMATTER_CLOUD_CELL_ID": CELL_ID,
            "EVERMATTER_CLOUD_CELL_TOKEN": TOKEN, "EVERMATTER_CLOUD_CELL_TOKEN_PREVIOUS": TOKEN[::-1],
            "EVERMATTER_CLOUD_PROOF_PUBLIC_KEY": self.key.public_key().public_bytes(
                serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode(),
            "EVERMATTER_CLOUD_RESOURCE_POLICY": "service-v1",
            "EVERMATTER_LOG_DIR": str(root / "logs"), "EVERMATTER_CALL_LEDGER_DIR": str(root / "ledger"),
            "EVERMATTER_DISABLE_EMBEDDINGS": "1", "EVERMATTER_DISABLE_CLIP": "1",
            "EVERMATTER_DISABLE_MEDIA_EXTRACTION": "1", "FASTMCP_CHECK_FOR_UPDATES": "off",
            "FASTMCP_SHOW_SERVER_BANNER": "false", "PYTHONDONTWRITEBYTECODE": "1", "MALLOC_ARENA_MAX": "2",
        }
        seed = [record_fixtures.LEDGER_COLLECTION_PATH, record_fixtures.LEDGER_MANIFEST_TEXT,
                record_fixtures.ledger_item()]
        subprocess.run([self.python, "-c", PREPARE, str(pages), json.dumps(seed)], env=self.env, check=True)
        self.meddled = root / "sitecustomize.py"
        self.meddled.write_text(AS_IN_A_CELL.format(floor=floor))
        self.env["PYTHONPATH"] = str(root)

    def meddle(self, code: str) -> None:
        """Run this in each worker as it starts."""
        self.meddled.write_text(self.meddled.read_text() + code)

    @contextmanager
    def serving(self, setting: str | None, *, pages="on", records="on", expect_child=True):
        port, health = free_ports()
        self.url = f"http://127.0.0.1:{port}"
        self.health = f"http://127.0.0.1:{health}/health/ready"
        env = {**self.env, cloud_cell.CLOUD_HEALTH_PORT_ENV: str(health)}
        if setting is not None:
            env[cloud_cell.READ_ENGINE_ENV] = setting
            env["EVERMATTER_READ_DOOR_READ_MEMORY"] = pages
            env["EVERMATTER_READ_DOOR_RECORD_MEMORY"] = records
        with self.log.open("a") as log, httpx.Client(timeout=30, trust_env=False) as self.http:
            self.worker = subprocess.Popen(
                [self.python, "-m", "evermatter", "--transport", "http", "--host", "127.0.0.1", "--port", str(port)],
                env=env, stdout=log, stderr=log)
            try:
                self.until(lambda: self.http.get(self.url + "/health").status_code == 200)
                self.until(lambda: self.http.get(self.health).status_code == 200)
                if setting == "on" and self.binary.exists() and expect_child:
                    self.until(lambda: self.engine_state() == "healthy", 30)
                    self.until(lambda: not any(
                        cell_read_compare.UNREAD in said["forbids_on"] for said in self.said()["comparison"].values()), 30)
                yield
            finally:
                child = self.child()
                if self.worker.poll() is None:
                    self.worker.terminate()
                try:
                    self.worker.wait(30)
                except subprocess.TimeoutExpired:
                    self.worker.kill()
                    self.worker.wait()
                    raise
                assert not child or not Path(f"/proc/{child}").exists()

    def tail(self):
        return "\n".join(p.read_text(errors="replace")[-1800:] for p in (self.log, *self.root.glob("logs/*.log")))

    def said(self):
        response = self.http.get(self.health)
        assert response.status_code == 200, response.text
        return response.json()["read_engine"]

    def engine_state(self):
        said = self.said()
        return "healthy" if said["attached"] else said["reason"]

    def until(self, condition, seconds=120):
        end = time.monotonic() + seconds
        while self.worker.poll() is None and time.monotonic() < end:
            try:
                if condition():
                    return
            except (OSError, httpx.HTTPError):
                pass
            time.sleep(0.04)
        try:
            said = self.said()
        except (KeyError, OSError, AssertionError, httpx.HTTPError) as error:
            said = repr(error)
        raise AssertionError(f"{said}\n{self.tail()}")

    def child(self):
        for children in Path(f"/proc/{self.worker.pid}/task").glob("*/children"):
            try:
                for pid in children.read_text().split():
                    if Path(f"/proc/{pid}/exe").samefile(self.binary):
                        return int(pid)
            except OSError:
                continue
        return None

    def request(self, name, arguments, *, token=TOKEN, login=LOGIN_A, key=None):
        headers = dict(HEADERS)
        if token:
            headers["authorization"] = f"Bearer {token}"
        if login:
            headers.update(_mcp_origin(key or self.key, login))
        return self.http.post(self.url + "/mcp", headers=headers, json={
            "jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments}})

    def call(self, name, arguments, **options):
        ledger = self.root / "ledger/ledger.jsonl"
        offset = ledger.stat().st_size if ledger.exists() else 0
        response = self.request(name, arguments, **options)
        assert response.status_code == 200, response.status_code
        result = result_of(response)
        assert not result.get("isError"), result
        # A queued observation can land just after the HTTP response.
        self.until(lambda: ledger.stat().st_size > offset and ledger.read_bytes().endswith(b"\n"), 10)
        return result["structuredContent"]

    def row(self):
        return json.loads((self.root / "ledger/ledger.jsonl").read_text().splitlines()[-1])

    def implementation(self):
        return self.row()["implementation"]

    def why(self):
        """How long the engine's part of the last call took, and why Python answered it after all."""
        return next((span for span in self.row()["spans"] if span["name"].startswith("cell.")), None)

    def by_engine(self, ask):
        """The engine's reply to this read. Python answers one during which the cell's own start writes, and a first one that
        takes a slow machine too long. So ask again."""
        reply = None

        def answered():
            nonlocal reply
            reply = ask()
            if self.implementation() == "core":
                return True
            assert self.why() and self.why()["name"].endswith(("_moved", ".budget")), (self.implementation(), self.why())
            return False

        self.until(answered, 30)
        return reply

    def read(self, **options):
        result = {}

        def loaded():
            nonlocal result
            result = self.call("read_page", {"page": PAGE}, **options)
            return result.get("error", {}).get("code") != "RETRIEVAL_INDEX_WARMING"

        self.until(loaded, 300)
        assert "High water" in result.get("body", ""), result
        return result["body"]

    def save(self, title):
        self.change("create_note", {
            "title": title, "type": "insight", "unlinked_reason": "standalone",
            "content": f"# {title}\n\n## Observations\n\n- [operating constraint] Measure at noon. #tides\n",
        })

    def change(self, name, arguments):
        # A cold store can keep the input. Retry only the same receipt that the service names.
        for _ in range(4):
            response = self.request(name, arguments)
            result = result_of(response)
            assert response.status_code == 200 and not result.get("isError"), result
            error = result["structuredContent"].get("error")
            if not error:
                return
            retry = error.get("diagnostics", {}).get("kept", {}).get("redeem")
            if error["code"] != "COLLECTION_STORE_BUSY" or not retry:
                raise AssertionError(json.dumps(error))
            time.sleep(1)
            name, arguments = retry["tool"], retry["arguments"]
        raise AssertionError(json.dumps(error))

    def saved(self, title):
        self.until(lambda: "Measure at noon" in self.call("read_page", {"page": title}).get("body", ""), 60)

    def compared(self, command="read_memory"):
        return self.said()["comparison"][command]

    def counts(self, condition, command="read_memory", seconds=60):
        """What the cell says of a command once ``condition`` holds. It reckons that every few seconds."""
        found = {}

        def holds():
            nonlocal found
            found = self.compared(command)
            return "compared" in found and condition(found)

        self.until(holds, seconds)
        return found

    def compares(self, ask, condition=lambda said: True, command="read_memory"):
        """`counts` of a command that was compared. A read while the store still moves, such as the first after a start,
        is not compared, so this asks again."""
        end = time.monotonic() + 120
        while True:
            ask()
            try:
                return self.counts(lambda said: said["compared"] >= 1 and condition(said), command, seconds=15)
            except AssertionError:
                if time.monotonic() > end:
                    raise

    def reckoned(self, command="read_memory"):
        """What the cell says of a command now. A question gets the last reckoning, and asks for one every five seconds."""
        time.sleep(6)
        self.said()
        time.sleep(2)
        return self.compared(command)

    def rows(self, what="*"):
        with closing(sqlite3.connect(self.stored()[0])) as store:
            return store.execute(f"SELECT {what} FROM reads ORDER BY id").fetchall()

    def stored(self):
        return sorted((self.root / "host").rglob(".read-door-shadow.sqlite*"))

    def words(self, *words):
        """Which of these stand in the files of the comparison or in any log of the cell. The log's records themselves are
        read in ``tests/test_cell_read_compare.py``, because a cell closes the writer of its log file as it starts."""
        said = b"".join(file.read_bytes() for file in (*self.stored(), self.log, *self.root.glob("logs/*.log")))
        return [word for word in words if word.encode() in said]

    def check_refusals(self):
        for options in ({"login": None, "token": "wrong"}, {"token": None, "key": Ed25519PrivateKey.generate()},
                        {"token": None, "login": {**LOGIN_A, "cell_id": "cellotherabc2345"}}):
            assert self.request("read_page", {"page": PAGE}, **options).status_code == 401

    def query(self):
        reply = self.call("query_records", {"collection": COLLECTION})
        assert "quarterly-note" in str(reply), reply
        return reply


def test_cell_preserves_login_reads_and_recovers(tmp_path, built_engine):  # noqa: F811
    cell = Cell(tmp_path, built_engine)
    with cell.serving(None):
        assert cell.child() is None
        cell.check_refusals()
        expected = cell.read()
        cell.query()
    with cell.serving("on"):
        assert resource.prlimit(cell.child(), resource.RLIMIT_DATA)[0] == cell_read_engine.DATA_BYTES
        cell.check_refusals()
        assert cell.read(token=TOKEN[::-1], login=None) == expected
        assert cell.implementation() == "python"
        for token in (TOKEN, TOKEN[::-1], None):
            assert cell.by_engine(lambda token=token: cell.read(token=token)) == expected
        cell.by_engine(cell.query)
        for fault in (signal.SIGKILL, signal.SIGSTOP):
            pid = cell.child()
            os.kill(pid, signal.SIGSTOP)
            with ThreadPoolExecutor(max_workers=1) as pool:
                pending = pool.submit(cell.read)
                if fault == signal.SIGKILL:
                    time.sleep(0.1)
                    assert not pending.done()
                    os.kill(pid, fault)
                assert pending.result() == expected
            assert cell.implementation() != "core"
            assert cell.why() is None or cell.why()["name"].startswith("cell.pass."), cell.why()
            cell.until(lambda: cell.engine_state() != "healthy", 10)
            cell.until(lambda pid=pid: cell.child() and cell.child() != pid and cell.engine_state() == "healthy")
            cell.until(lambda: cell.read() == expected and cell.implementation() == "core")
        said = cell.said()["engine"]
        assert said["restarts"] >= 2 and 0 < said["rss_bytes"] < said["memory_grant_bytes"] < said["data_limit_bytes"], said
        cell.save("After recovery")
        cell.saved("After recovery")


@pytest.mark.parametrize("crashes", [False, True])
def test_python_serves_reads_and_saves_without_a_working_engine(tmp_path, built_engine, crashes):  # noqa: F811
    cell = Cell(tmp_path, built_engine)
    cell.binary.unlink()
    if crashes:
        cell.binary.write_text('#!/bin/sh\necho start >> "$HOME/starts"\nexit 1\n')
        cell.binary.chmod(0o755)
    with cell.serving("on", expect_child=False):
        if crashes:
            cell.until(lambda: len((tmp_path / "host/starts").read_text().splitlines()) >= 2, 20)
            assert cell.engine_state() != "healthy"
        else:
            assert cell.engine_state() == "no_binary"
        cell.read()
        assert cell.implementation() == "python"
        cell.save("Fallback sample")
        cell.saved("Fallback sample")
        assert cell.engine_state() != "healthy"


def test_cell_can_withdraw_one_command(tmp_path, built_engine):  # noqa: F811
    cell = Cell(tmp_path, built_engine)
    with cell.serving("on", pages="off"):
        said = cell.said()
        assert (said["attached"], said["reason"], said["commands"]) == (
            True, None, {"read_memory": "off", "record_memory": "on"})
        cell.read()
        assert cell.implementation() == "python"
        cell.by_engine(cell.query)
    with cell.serving("on", records="off"):
        cell.by_engine(cell.read)
        cell.query()
        assert cell.implementation() == "python"
    # The two settings below do nothing without the first one, and the cell says so.
    with cell.serving("off"):
        assert cell.said()["reason"] == "switched_off"
        cell.read()
        assert cell.implementation() == "python"


# Pause this test worker after it writes a page, before the transaction can commit.
PAUSE_SAVE = """
import time
from pathlib import Path
from evermatter.vault_store import write
original = write._put_page
def hold(tx, put, *args, **kwargs):
    original(tx, put, *args, **kwargs)
    if b"Second sample" in put.body:
        Path.home().joinpath("saving").touch()
        deadline = time.monotonic() + 10
        while not Path.home().joinpath("continue").exists():
            if time.monotonic() >= deadline:
                raise TimeoutError("no termination signal during the save")
            time.sleep(0.01)
write._put_page = hold
"""


def test_the_cell_reads_the_place_in_a_real_panic(built_engine):  # noqa: F811
    """Catches a compiler that words a panic in a new way, so that the cell's log no longer says where it was."""
    with open("/dev/full", "wb") as full:
        said = subprocess.run([built_engine, "--version"], stdout=full, stderr=subprocess.PIPE, check=False).stderr
    assert any(cell_read_engine._PANIC.fullmatch(line) for line in said.splitlines(keepends=True)), said


def test_termination_finishes_the_save_and_reaps_the_child(tmp_path, built_engine):  # noqa: F811
    cell = Cell(tmp_path, built_engine)
    cell.meddle(PAUSE_SAVE)
    with cell.serving("on"), ThreadPoolExecutor(max_workers=1) as pool:
        pid = cell.child()
        assert pid
        cell.read()
        save = pool.submit(cell.save, "Second sample")
        saving = tmp_path / "host/saving"

        def in_transaction():
            if save.done():
                save.result()
            return saving.exists()

        cell.until(in_transaction, 30)
        cell.worker.terminate()
        (tmp_path / "host/continue").touch()
        cell.worker.wait(timeout=30)
        assert not Path(f"/proc/{pid}").exists()
        save.result()
    del cell.env["PYTHONPATH"]
    with cell.serving("off"):
        assert cell.child() is None
        cell.saved("Second sample")


# A test holds a comparison before it asks the engine while `hold` is there, and plants a wrong title while `wrong` is.
MEDDLE = """
import time
from pathlib import Path
from evermatter import cell_read_compare, read_door_serve
home, serve, ask = Path.home(), read_door_serve.serve_cell, cell_read_compare.Comparer._ask_engine
def meddled(attempt, *given):
    reply = serve(attempt, *given)
    wrong = attempt.command == "read_memory" and home.joinpath("wrong").exists()
    return {**reply, "title": "Another page"} if wrong else reply
def held(*given, **options):
    if home.joinpath("hold").exists():
        home.joinpath("held").touch()
        deadline = time.monotonic() + 30
        while home.joinpath("hold").exists() and time.monotonic() < deadline:
            time.sleep(0.01)
    return ask(*given, **options)
read_door_serve.serve_cell, cell_read_compare.Comparer._ask_engine = meddled, held
"""
#: What a request or a page of these tests says, and nothing else in the cell.
WORDS = ("Tide sample", "High water", "Publications ledger", "quarterly-note")


@pytest.fixture
def meddled(tmp_path, built_engine):  # noqa: F811
    cell = Cell(tmp_path, built_engine)
    cell.meddle(MEDDLE)
    return cell


def test_a_command_opens_by_this_cell_s_own_comparisons(tmp_path, built_engine):  # noqa: F811
    """Catches a cell where the setting alone lets the engine answer, and one that compares and never opens."""
    cell = Cell(tmp_path, built_engine, floor=2)
    with cell.serving("on", records="off"):
        cell.read()
        assert cell.implementation() == "python"
        assert cell.compared()["mode"] == "shadow" and cell.compared()["forbids_on"], cell.compared()
        cell.until(lambda: cell.read() and cell.implementation() == "core", 120)
        said = cell.compared()
        assert (said["mode"], said["forbids_on"]) == ("on", []) and said["compared"] >= 2, said
    with cell.serving("on", records="off"):  # The next worker of this release reads the same comparisons.
        cell.by_engine(cell.read)


def test_a_cell_compares_both_programs_on_the_owner_s_reads(tmp_path, built_engine):  # noqa: F811
    """Catches an engine whose reply differs from Python's for no reason, a read of anybody else that is compared, a word
    of a request or a page in the store or the log, and rows that outlive the comparison."""
    cell = Cell(tmp_path, built_engine)
    with cell.serving("on", pages="shadow", records="shadow"):
        cell.read(token=TOKEN[::-1], login=None)
        cell.check_refusals()
        for command in ("read_memory", "record_memory"):
            said = cell.reckoned(command)
            assert (said["compared"], said["not_compared"]) == (0, {}), said
        cell.read()
        assert cell.implementation() == "python"
        pages = cell.compares(cell.read)
        cell.query()
        assert cell.implementation() == "python"
        records = cell.compares(cell.query, command="record_memory")
        for said in (pages, records):
            assert said["mode"] == "shadow" and said["equal"] == said["compared"] and not said["different"], said
            assert said["warnings"] and not said["forbids_on"], said
            assert said["if_on_ms"] and said["undecided"] == 0, said
        assert {(text, length) for text, length in cell.rows("request, length(input)")} == {(None, 16)}
        assert cell.words(*WORDS) == []
    digests = [digest for (digest,) in cell.rows("input")]
    with cell.serving("on", pages="off", records="off"):
        cell.until(lambda: not cell.rows(), 30)
        assert cell.compared()["equal"] >= 1
        cell.read()
        assert cell.implementation() == "python" and not cell.rows()
    assert cell.words(*digests, *WORDS) == []


@pytest.mark.parametrize("change", ["a save", "a rule that closes the page"])
def test_a_change_between_the_two_reads_is_no_difference(meddled, change):
    """Catches a save or a closed page that counts against the engine, and one that the engine still shows."""
    cell, home = meddled, meddled.root / "host"
    with cell.serving("on", pages="shadow", records="off"):
        cell.compares(cell.read, lambda said: said["equal"] == said["compared"])
        before = len(cell.rows())
        home.joinpath("held").unlink(missing_ok=True)
        home.joinpath("hold").touch()
        assert "High water" in cell.read()
        cell.until(home.joinpath("held").exists, 30)
        if change == "a save":
            cell.change("edit_note", {
                "note": PAGE, "action": "replace_text", "old_text": "station 0", "new_text": "station zero",
                "why": "A new measurement", "unlinked_reason": "standalone"})
        else:
            governance = cell.root / "vault/Knowledge Base/_Governance"
            scope = "01ARZ3NDEKTSV4RRFFQ69G5FAW"
            for kind, text in (
                    ("scopes", f'id: {scope}\nname: Closed\npaths: ["Notes/Insights/**"]\n'),
                    ("rules", f'id: 01ARZ3NDEKTSV4RRFFQ69G5FB1\nscope_ids: ["{scope}"]\naudience: owner\nceiling: 0\n')):
                (governance / kind).mkdir(parents=True, exist_ok=True)
                (governance / kind / "closed.yaml").write_text("governance_version: 1\n" + text)
        home.joinpath("hold").unlink()
        # The engine hands back a read whose page was closed, so there is no second reply to ask about again.
        cell.until(lambda: any(retry is not None or change != "a save" for (retry,) in cell.rows("retry_of")[before:]), 60)
        said = cell.reckoned()
        if change != "a save":
            assert (None, "same", None) not in cell.rows("reason, verdict, retry_of")[before:], "the engine showed a closed page"
        assert said["different"] == said["undecided"] == 0 and not said["forbids_on"], (
            cell.rows("verdict, classes, first_verdict, moved, retry_of IS NULL"), said)
        closed = result_of(cell.request("read_page", {"page": PAGE}))["structuredContent"]
        assert ("High water" in str(closed)) == (change == "a save"), closed
        assert cell.words(*WORDS) == []


def test_a_served_reply_that_is_wrong_gives_the_command_back(meddled):
    """Catches a cell that goes on with an engine whose replies are wrong, also after its next start."""
    cell, home = meddled, meddled.root / "host"
    with cell.serving("on"):
        cell.by_engine(cell.read)
        cell.by_engine(cell.query)
        cell.compares(cell.read, lambda said: said["equal"] == said["compared"])
        home.joinpath("wrong").touch()
        # The pause after a sample is over sooner or later, and then the next reply is one.
        cell.until(lambda: cell.read() and cell.implementation() == "python", 120)
        said = cell.counts(lambda said: said["withdrawn"] and said["different"])
        assert said["mode"] == "off" and said["withdrawn"]["since"], said
        assert "$.reply.title:value" in said["withdrawn"]["classes"], said
        home.joinpath("wrong").unlink()
        assert result_of(cell.request("read_page", {"page": PAGE}))["structuredContent"]["title"] == PAGE
        cell.by_engine(cell.query)  # The other command goes on.
        assert cell.words(*WORDS, "Another page") == []
    with cell.serving("on"):
        cell.read()
        assert cell.implementation() == "python" and cell.compared()["withdrawn"]["classes"]
        cell.by_engine(cell.query)
        assert cell.words(*WORDS, "Another page") == []


def test_an_engine_that_dies_and_a_worker_that_stops_in_a_comparison_cost_nobody_anything(meddled):
    """Catches a comparison that ends with its engine, and a stop that waits for one or counts half of it."""
    cell, home = meddled, meddled.root / "host"
    with cell.serving("on", pages="shadow", records="off"):
        cell.compares(cell.read)
        home.joinpath("held").unlink(missing_ok=True)
        home.joinpath("hold").touch()
        cell.read()
        cell.until(home.joinpath("held").exists, 30)
        pid = cell.child()
        os.kill(pid, signal.SIGKILL)
        home.joinpath("hold").unlink()
        cell.read()
        assert cell.implementation() == "python"
        cell.until(lambda: cell.child() and cell.child() != pid and cell.engine_state() == "healthy")
        already = cell.compared()["compared"]
        cell.until(lambda: cell.read() and cell.compared()["compared"] > already, 60)
        assert cell.compared()["different"] == 0, cell.compared()

        home.joinpath("held").unlink(missing_ok=True)
        home.joinpath("hold").touch()
        cell.until(lambda: cell.read() and home.joinpath("held").exists(), 30)
        rows = len(cell.rows())
        cell.worker.terminate()
        time.sleep(0.5)
        home.joinpath("hold").unlink()
        cell.worker.wait(timeout=20)
    assert len(cell.rows()) == rows
    with cell.serving("on", pages="shadow", records="off"):
        assert cell.counts(lambda said: said["compared"])["not_compared"].get("stopped") == 1, cell.compared()

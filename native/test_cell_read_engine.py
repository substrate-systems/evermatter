"""Run the cell HTTP worker on an invented store with a gateway signing requests over loopback."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path

import httpx
import pytest
import record_fixtures
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from read_door_service import HEADERS, free_port, make_release, result_of
from test_cloud_upload_bridge import CELL_ID, LOGIN_A, TOKEN, _mcp_origin
from test_read_engine import built_engine  # noqa: F401

from evermatter import cloud_cell, read_engine_client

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

IMAGE = "sha256:" + "0" * 64
# What a night of equal comparisons leaves behind for this image.
QUALIFY = r"""
import sys
from evermatter import cell_read_comparison, state_paths
counters = cell_read_comparison.Counters(
    state_paths.vault_state_dir(sys.argv[1]) / cell_read_comparison.FILE_NAME, sys.argv[2])
assert all([counters.activate(command) for command in cell_read_comparison.COMMANDS])
"""
# The machine of a test run may swap, and may set this process no memory limit. A cell's container settles both.
ADMITS = """
from evermatter import cell_read_comparison
cell_read_comparison.Worker.admits = lambda worker: True
"""


class Cell:
    def __init__(self, root: Path, binary: Path, pages: int = 1):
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
        self.env["EVERMATTER_CELL_IMAGE_DIGEST"] = IMAGE

    def qualify(self):
        (self.root / "site").mkdir()
        (self.root / "site/sitecustomize.py").write_text(ADMITS)
        self.env["PYTHONPATH"] = os.pathsep.join(filter(None, (str(self.root / "site"), self.env.get("PYTHONPATH"))))
        subprocess.run([self.python, "-c", QUALIFY, self.env["EVERMATTER_VAULT_PATH"], IMAGE], env=self.env, check=True)

    @contextmanager
    def serving(self, setting: str | None, *, pages="on", records="on", expect_child=True):
        port, health = free_port(), free_port()
        while port == health:
            health = free_port()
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
        raise AssertionError(self.tail())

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
        name, arguments = "create_note", {
            "title": title, "type": "insight", "unlinked_reason": "standalone",
            "content": f"# {title}\n\n## Observations\n\n- [operating constraint] Measure at noon. #tides\n",
        }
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
        assert cell.said()["comparison"] == "running"
        assert cell.read() == expected
        assert cell.implementation() == "python", "the engine has earned nothing on this image"
    cell.qualify()
    with cell.serving("on"):
        assert cell.child()
        cell.check_refusals()
        assert cell.read(token=TOKEN[::-1], login=None) == expected
        assert cell.implementation() == "python"
        for token in (TOKEN, TOKEN[::-1], None):
            assert cell.read(token=token) == expected
            assert cell.implementation() == "core", cell.tail()
        cell.query()
        assert cell.implementation() == "core", cell.tail()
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
            cell.until(lambda: cell.child() and cell.child() != pid and cell.engine_state() == "healthy")
            cell.until(lambda: cell.read() == expected and cell.implementation() == "core")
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
    cell.qualify()
    with cell.serving("on", pages="off"):
        assert cell.said() == {
            "attached": True, "reason": None, "comparison": "running", "commands": {"read_memory": "off", "record_memory": "on"}}
        cell.read()
        assert cell.implementation() == "python"
        cell.query()
        assert cell.implementation() == "core"
    with cell.serving("on", records="off"):
        cell.read()
        assert cell.implementation() == "core"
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


def test_termination_finishes_the_save_and_reaps_the_child(tmp_path, built_engine):  # noqa: F811
    cell = Cell(tmp_path, built_engine)
    (tmp_path / "sitecustomize.py").write_text(PAUSE_SAVE)
    cell.env["PYTHONPATH"] = str(tmp_path)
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

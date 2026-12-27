"""A video link saved on a served store-mode vault: the captions, the comments job, a restart, and a busy or queued save.

A personal vault runs in store mode, where a page lives in the store and a write goes through the store thread. These
cases serve a migrated vault as a service does (`store_thread`) and call the real tool surface with the resolver child
faked (`media_text_fakes`), so each answer comes from the same code path a person's save takes. The file-mode cases of
the same behaviour are in `test_link_acquisition_media_text`.
"""

# ruff: noqa: F811 - fixtures imported from other modules are redefined as test arguments
from __future__ import annotations

import asyncio
import datetime as dt
import json
import threading
import time

import pytest
from media_text_fakes import FakeChild, failure, text_answer
from test_agent_upload_handoff import _reply, upload_env  # noqa: F401 - a fixture
from test_link_acquisition_media_text import ADDRESS, ANSWERS, TITLE, _until
from test_managed_collections_migration import coordinator_url  # noqa: F401 - a fixture
from test_vault_store_migration import vault  # noqa: F401 - a fixture
from test_vault_store_read_write import stored  # noqa: F401 - a fixture
from test_vault_store_served import store_thread, worker_writes
from test_vault_store_write_path import store_rows

from evermatter import (
    call_ledger,
    link_acquisition,
    link_comments,
    server,
    write_intake,
    writer_lease,
)
from evermatter.cli_ops import OpError
from evermatter.governance import principal, raw_protection
from evermatter.vault import parse_frontmatter, read_guarded_text
from evermatter.vault_store import mode as store_mode
from evermatter.vault_store import removal, removal_set

pytestmark = pytest.mark.timeout(300)


def _busy() -> OpError:
    """The store's own answer while its handoff is in progress: nothing was written, and the same call may be repeated."""
    return OpError("COLLECTION_STORE_BUSY", "collection store handoff is in progress", remediation="Retry shortly.",
                   details={"status": "retryable", "committed": False})



class Served:
    """The tool calls of a case on the served store vault. The caller is the fixture's owner session.

    One client stays open for the whole case, as a service stays up: a client that closed after each call would
    stop the store thread between a save and the comments job that follows it.
    """

    def __init__(self, env, monkeypatch, tmp_path, child: FakeChild) -> None:
        self.env, self.monkeypatch, self.tmp_path, self.child = env, monkeypatch, tmp_path, child
        self.vault = env[0]
        self._loop = asyncio.new_event_loop()
        self._ready, self._failure = threading.Event(), None
        self._thread = threading.Thread(target=self._run, name="served-mcp-client", daemon=True)

    def open(self) -> None:
        _, who, *_ = self.env
        self.monkeypatch.setattr(server, "load_dotenv", lambda *args, **kwargs: None)
        self.monkeypatch.setattr(principal, "resolve_mcp_principal", lambda: who)
        self.monkeypatch.setenv("EVERMATTER_CALL_LEDGER_DIR", str(self.tmp_path / "ledger"))
        self.monkeypatch.setenv("EVERMATTER_DISABLE_EMBEDDINGS", "1")
        call_ledger.reset_chain_cache()
        self._thread.start()
        assert self._ready.wait(60), "the client did not connect"
        if self._failure is not None:
            raise self._failure

    def close(self) -> None:
        self._loop.call_soon_threadsafe(self._closing.set)
        self._thread.join(60)

    def _run(self) -> None:
        asyncio.set_event_loop(self._loop)
        try:
            self._loop.run_until_complete(self._hold())
        except BaseException as error:  # noqa: BLE001 - handed to the case that opened the client
            self._failure = error
            self._ready.set()

    async def _hold(self) -> None:
        from fastmcp import Client

        self._closing = asyncio.Event()
        async with Client(server.build_server(require_auth=False)) as client:
            self._client = client
            self._ready.set()
            await self._closing.wait()

    def call(self, tool: str, arguments: dict) -> dict:
        reply = asyncio.run_coroutine_threadsafe(_reply(self._client, tool, arguments), self._loop).result(120)
        return reply if reply["is_error"] else {**json.loads(reply["text"]), "is_error": False}

    def save(self, url: str = ADDRESS, title: str = TITLE) -> dict:
        return self.call("save_source", {"title": title, "url": url})

    def read(self, page: str) -> dict:
        return self.call("read_page", {"page": page})

    def by_url(self, url: str = ADDRESS) -> dict:
        return self.call("inspect_memory", {"operation": "sources.by_url", "arguments": {"url": url}})

    def parts(self, url: str = ADDRESS) -> dict:
        return self.by_url(url)["parts"]

    def sources(self, url: str = ADDRESS) -> list[dict]:
        return self.by_url(url).get("sources", [])

    def wait_for_comments(self, state: str = "present", url: str = ADDRESS) -> dict:
        seen: list[dict] = []

        def reached():
            seen[:] = [self.parts(url)["comments"]]
            # The counts join the part when the job closes, a moment after the pointer that makes it present.
            return seen[0] if seen[0]["state"] == state and (state != "present" or "kept" in seen[0]) else None

        try:
            return _until(reached)
        except AssertionError as error:
            raise AssertionError(f"the comments never became {state}; the last part read was {seen}") from error

    def discussion_pages(self) -> list[str]:
        """The discussion pages in the store, read from its own tables."""
        return [path for (path,) in store_rows(
            self.vault, "SELECT path FROM store_pages WHERE path LIKE ?", "%-discussion.json.md")]

    def steps(self) -> list[str]:
        return [start["request"]["step"] for start in self.child.all_starts()]


@pytest.fixture
def served(stored, upload_env, monkeypatch, tmp_path):
    """The fake resolver, an acquirer that outlives each tool call as a serving runtime does, and the store thread."""
    worker_writes(monkeypatch)  # the arm a service runs on by default
    monkeypatch.setattr(link_acquisition, "stop", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(link_acquisition, "WAIT_SECONDS", 60.0)
    monkeypatch.setattr(link_comments, "POLL_SECONDS", 0.05)
    child = FakeChild(tmp_path / "child", monkeypatch)
    child.behave(answers=ANSWERS)
    with store_thread(stored):
        case = Served(upload_env, monkeypatch, tmp_path, child)
        case.open()
        try:
            yield case
        finally:
            link_acquisition.stop_all()  # before the store closes, so no job meets a closed store
            case.close()


def _discussion_of(source: dict) -> str:
    return source["frontmatter"]["discussion"]


def test_a_video_link_saves_its_captions_and_the_comments_follow_on_a_served_store_vault(served):
    assert store_mode.store_mode_for_reads(served.vault)

    reply = served.save()

    assert (reply["outcome"], reply["parts"]["captions"]["state"]) == ("saved_text_only", "present")
    source = served.read(reply["source"]["ref"])
    assert source["path"] == reply["source"]["path"] and source["frontmatter"]["document_form"] == "full-text"
    assert store_rows(served.vault, "SELECT COUNT(*) FROM store_pages WHERE path = ?", source["path"])[0][0] == 1
    # The fake child's track scrolls and carries a style header; each sentence is stored once, where it first showed.
    assert source["body"].count("The moon pulls the sea.") == 1 and "[0:07] Spring tides follow the new moon." in source["body"]

    comments = served.wait_for_comments()  # the job runs to its end: its page is filed and the Source points to it

    assert (comments["kept"], comments["stated"]) == (3, 12) and comments["page"].endswith("-discussion.json.md")
    done = served.read(reply["ref"])
    assert done["outcome"] == "saved_text_only" and done["parts"]["comments"]["page"] == comments["page"]
    by_url = served.by_url()
    assert by_url["count"] == 1 and by_url["parts"]["comments"]["page"] == comments["page"]
    assert comments["page"].removesuffix(".md") in _discussion_of(served.read(reply["source"]["ref"]))
    assert "comment 0" in served.read(comments["page"].removesuffix(".md"))["body"]
    assert served.discussion_pages() == [comments["page"]] and served.steps() == ["text", "comments"]


def test_discussion_restrictions_reach_the_evidence_guard_on_a_served_store_vault(served):
    reply = served.call("save_source", {"url": ADDRESS, "title": TITLE, "sensitivity": ["financial"]})
    assert reply["outcome"] == "saved_text_only"

    comments = served.wait_for_comments()
    text, _ = read_guarded_text(served.vault, served.vault / comments["page"])

    assert raw_protection.marked(comments["page"])
    assert "financial" in parse_frontmatter(text)[0]["sensitivity"]


def test_a_repeat_save_after_failed_comments_attaches_them_to_the_same_source_on_a_served_store_vault(served):
    served.child.behave(answers={"text": text_answer(), "comments": failure("extractor")})
    first = served.save()
    failed = served.wait_for_comments("failed")
    assert first["outcome"] == "saved_text_only" and failed["next_step"]

    served.child.behave(answers=ANSWERS)
    repeat = served.save()

    assert repeat["outcome"] == "already_saved"
    # The call reads the store as it was before its wait, so the reply must look again once the job has ended.
    assert repeat["parts"]["comments"]["state"] == "present"
    comments = served.wait_for_comments()
    assert "comment 0" in served.read(comments["page"].removesuffix(".md"))["body"]
    assert served.by_url()["count"] == 1 and len(served.discussion_pages()) == 1
    assert served.steps() == ["text", "comments", "comments"]
    assert comments["page"].removesuffix(".md") in _discussion_of(served.read(first["source"]["ref"]))


def _stop_as_the_phase_begins(monkeypatch, phase: str) -> list[str]:
    """Make the service stop as `phase` of the comments job begins, once."""
    real = getattr(link_comments._Job, phase)
    stopped: list[str] = []

    def stopping(job, *args):
        if not stopped:
            stopped.append(phase)
            job.acquirer.stop_event.set()
            raise link_comments._Stopping
        return real(job, *args)

    monkeypatch.setattr(link_comments._Job, phase, stopping)
    return stopped


@pytest.mark.parametrize("phase", ["_page", "_pointer"])
def test_a_restart_between_the_source_and_the_pointer_finishes_the_job_on_a_served_store_vault(served, monkeypatch, phase):
    stopped = _stop_as_the_phase_begins(monkeypatch, phase)
    reply = served.save()
    _until(lambda: stopped)
    link_acquisition.stop_all(timeout=30)
    assert link_acquisition._read(served.vault, link_comments.record_id(ADDRESS))["state"] == "open"

    link_acquisition.start(served.vault)

    comments = served.wait_for_comments()
    assert "comment 0" in served.read(comments["page"].removesuffix(".md"))["body"]
    assert comments["page"].removesuffix(".md") in _discussion_of(served.read(reply["source"]["ref"]))
    assert served.by_url()["count"] == 1 and served.discussion_pages() == [comments["page"]]
    assert served.steps().count("comments") == 1


@pytest.mark.parametrize("phase", ["_page", "_pointer"])
def test_a_comments_job_brings_nothing_back_after_its_source_was_removed(served, monkeypatch, phase):
    """Defect: the service stops during the comments job, the owner removes the Source, and the next start files the
    comments of it, or leaves the page that the job had filed and not linked."""
    stopped = _stop_as_the_phase_begins(monkeypatch, phase)
    reply = served.save()
    _until(lambda: stopped)
    link_acquisition.stop_all(timeout=30)
    filed = served.discussion_pages()
    assert len(filed) == (phase == "_pointer")

    with removal.reader(served.vault) as conn:
        named = removal_set.read(served.vault, conn, reply["source"]["path"])
    assert set(filed) <= set(named.confirmed.pages)
    removal.remove(served.vault, named.confirmed)
    link_acquisition.start(served.vault)
    _until(lambda: link_acquisition._read(served.vault, link_comments.record_id(ADDRESS))["state"] == "closed")

    assert served.discussion_pages() == [] and served.sources() == []


def test_the_next_comments_job_links_the_page_of_a_job_that_ended_long_ago(served, monkeypatch):
    """Defect: the retention deletes the record that alone names a filed page, and the next job files a second one."""
    stopped = _stop_as_the_phase_begins(monkeypatch, "_pointer")
    reply = served.save()
    _until(lambda: stopped)
    link_acquisition.stop_all(timeout=30)
    [filed] = served.discussion_pages()
    record = link_acquisition._read(served.vault, link_comments.record_id(ADDRESS))
    link_acquisition._write(served.vault, record | {
        "state": "closed", "result": link_comments.internal_failure(), "expires_at": "2020-01-01T00:00:00Z"})
    link_acquisition._sweep_records(served.vault)

    assert served.save()["outcome"] == "already_saved"

    assert served.wait_for_comments()["page"] == filed
    assert filed.removesuffix(".md") in _discussion_of(served.read(reply["source"]["ref"]))
    assert served.discussion_pages() == [filed] and served.steps().count("comments") == 1

    # Once a Source names the page, the record ends at its retention as any other.
    record = link_acquisition._read(served.vault, link_comments.record_id(ADDRESS))
    link_acquisition._write(served.vault, record | {"expires_at": "2020-01-01T00:00:00Z"})
    link_acquisition._sweep_records(served.vault)
    assert link_acquisition._read(served.vault, link_comments.record_id(ADDRESS)) is None


@pytest.mark.parametrize("hold", ["live", "expired"])
def test_a_restart_after_the_page_was_filed_and_before_it_was_noted_files_no_second_page_on_a_served_store_vault(
    served, monkeypatch, hold
):
    real = link_comments._Job._file
    stopped: list[str] = []

    def filed_then_stopped(job, *args):
        page = real(job, *args)
        if not stopped:
            stopped.append("page filed")
            job.acquirer.stop_event.set()  # the service stops before the record learns the page
            raise link_comments._Stopping
        return page

    monkeypatch.setattr(link_comments._Job, "_file", filed_then_stopped)
    served.save()
    _until(lambda: stopped)
    link_acquisition.stop_all(timeout=30)
    assert "page" not in link_acquisition._read(served.vault, link_comments.record_id(ADDRESS))
    assert len(served.discussion_pages()) == 1  # the store holds the page the record does not know yet
    if hold == "expired":  # the restart comes an hour later: the same page is found by what it records, never filed again
        record = link_acquisition._read(served.vault, link_comments.record_id(ADDRESS))
        past = (dt.datetime.now(dt.UTC) - dt.timedelta(hours=2)).isoformat().replace("+00:00", "Z")
        link_acquisition._write(served.vault, record | {"hold": record["hold"] | {"expires_at": past}})

    link_acquisition.start(served.vault)

    comments = served.wait_for_comments()
    assert served.discussion_pages() == [comments["page"]] and served.by_url()["count"] == 1
    assert served.steps().count("comments") == 1


@pytest.mark.parametrize("command", ["preserve_artifacts", "link_discussion_pointer"])
def test_a_store_that_answers_busy_to_the_comments_is_asked_again_and_nothing_is_lost_or_doubled(served, monkeypatch, command):
    # `preserve_artifacts` and the pointer write are not saves that the intake queues: a busy store reaches the job as a
    # refusal, which says that nothing was written and that the same call may be repeated.
    real = writer_lease.LeaseManager.invoke
    refused: list[str] = []

    def busy(manager, cmd, *args, **kwargs):
        if cmd.name == command and len(refused) < 2:
            refused.append(cmd.name)
            raise _busy()
        return real(manager, cmd, *args, **kwargs)

    monkeypatch.setattr(writer_lease.LeaseManager, "invoke", busy)

    reply = served.save()
    comments = served.wait_for_comments()

    assert refused == [command, command] and reply["outcome"] == "saved_text_only"
    assert "comment 0" in served.read(comments["page"].removesuffix(".md"))["body"]
    assert served.by_url()["count"] == 1 and served.discussion_pages() == [comments["page"]]
    assert served.steps() == ["text", "comments"]


def test_a_source_save_the_store_queues_is_followed_by_the_comments_job_and_lands_once(served, monkeypatch):
    real_invoke, real_read = write_intake.invoke_in_background, write_intake.read
    held: dict = {}
    applied = threading.Event()

    def queued(principal_, descriptor, command, *args, **kwargs):
        if command.name != "capture_source" or "outcome" in held:
            return real_invoke(principal_, descriptor, command, *args, **kwargs)
        # The save lands, but the answer the job gets is the queue's: its receipt lags behind the commit.
        held["outcome"] = real_invoke(principal_, descriptor, command, *args, **kwargs)
        return {"queued_write": {"ref": "wr-video", "status": "queued"}}

    def read(vault_root, *args, ref=None, **kwargs):
        if ref != "wr-video":
            return real_read(vault_root, *args, ref=ref, **kwargs)
        if not applied.is_set():
            return {"queued_write": {"ref": ref, "state": "queued"}}
        return {"queued_write": {"ref": ref, "state": "applied", "outcome": held["outcome"]}}

    monkeypatch.setattr(write_intake, "invoke_in_background", queued)
    monkeypatch.setattr(write_intake, "read", read)
    monkeypatch.setattr(link_acquisition, "WAIT_SECONDS", 0.5)

    first = served.save()
    time.sleep(1.0)  # the comments job polls the queued write: it must not read before the queue reports the save

    assert first["outcome"] == "still_working" and served.steps() == ["text"]
    applied.set()
    done = _until(lambda: (lambda r: r if r["outcome"] != "still_working" else None)(served.read(first["ref"])))
    comments = served.wait_for_comments()

    assert done["outcome"] == "saved_text_only"
    assert "comment 0" in served.read(comments["page"].removesuffix(".md"))["body"]
    assert served.by_url()["count"] == 1 and served.discussion_pages() == [comments["page"]]
    assert served.steps() == ["text", "comments"]

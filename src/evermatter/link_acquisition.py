"""link-acquisition: `save_source(title, url)` asks the service to fetch the link, and this module runs the fetch.

One call validates the address, checks that no Source already holds the content, and starts one job for the link's
canonical address. The call waits at most `WAIT_SECONDS` for the job and answers with one closed outcome, or with an
acquisition ref that `read_page` reads without waiting.

A job is a private record, `<state>/link-acquisition/<id>.json`, owned by the principal that made the call. A thread
fetches the link under the setting and the `link-providers` pack (`acquisition_policy`), keeps the original through a
held upload, and files it with the normal `capture_source` write path, as the owner who asked. Each vault has a small
lane and a large lane, each with one running job, and at most `MAX_OPEN_JOBS` open jobs.
"""

from __future__ import annotations

import contextlib
import contextvars
import datetime as dt
import hashlib
import json
import logging
import os
import secrets
import tempfile
import threading
import time
import uuid
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, TypeVar
from urllib.parse import urlsplit

from . import (
    acquisition_fetch,
    capabilities,
    context_refs,
    link_providers,
    media_text,
    page_pictures,
    private_state,
    request_budget,
)
from . import acquisition_policy as policy
from . import client_artifacts as artifacts
from .cli_ops import OpError
from .vocabulary.bootstrap import one_line

if os.name == "nt":  # pragma: no cover - exercised on Windows deployments
    import msvcrt
else:
    import fcntl

log = logging.getLogger(__name__)

RECORDS = "link-acquisition"
STAGING = "link-acquisition-staging"
RECORD_VERSION = 1
#: The namespace of an acquisition ref, `exomem://acquisition/<id>`, as `queued-write/` is for a queued save.
NAMESPACE = "acquisition/"
REF_PREFIX = f"{context_refs.SCHEME}://{NAMESPACE}"

# The closed outcomes of a fetch, as the spec names them. A reply carries exactly one.
SAVED, SAVED_LINK_ONLY, ALREADY_SAVED = "saved", "saved_link_only", "already_saved"  # nosemgrep: ep-word-set -- the closed outcomes the spec fixes.
SAVED_TEXT_ONLY = "saved_text_only"
STILL_WORKING, REFUSED, FAILED, UNCLASSIFIED = "still_working", "refused", "failed", "unclassified"  # nosemgrep: ep-word-set -- the closed outcomes the spec fixes.
# The closed text states of a `saved` reply.
_TEXT_TOO_LONG = "the page's main text is longer than one stored page holds"
TEXT_READY, TEXT_PENDING, TEXT_NONE = "ready", "pending", "none"  # nosemgrep: ep-word-set -- the closed text states the spec fixes.
# The steps of a job that parse a page or a feed in this process. A record names the one that began and did not end.
_UNREAD: Any = object()  # what a reading step leaves when it raised
_FEED_UNREAD = {"outcome": FAILED, "reason": "the feed could not be read",
                "fix": "call save_source again with the address of one episode"}
_FEED, _MARKERS, _MAIN_TEXT, _PICTURES = "feed", "markers", "main_text", "pictures"  # nosemgrep: ep-word-set -- the steps this module runs.
_OPEN, _CLOSED = "open", "closed"  # nosemgrep: ep-word-set -- the two states of a job record.
# The outcomes that name a Source of a video, so a reply says what its captions and comments are.
_STATES_A_VIDEO = frozenset({SAVED_TEXT_ONLY, SAVED_LINK_ONLY, ALREADY_SAVED})  # nosemgrep: ep-word-set -- the closed outcomes the spec fixes.
#: The `kind` of the record that one video's comments job keeps (`link_comments`). A fetch's record has no `kind`.
COMMENTS = "comments"

_T = TypeVar("_T")

#: How long one call waits for its job; a longer fetch is read later through the ref.
WAIT_SECONDS = 25.0
#: How long, from its start, a call that finds the video saved holds for its open comments job. The first save answers
#: with the captions at once; an agent that asks again is about to use the comments, and it has no other way to wait.
COMMENTS_WAIT_SECONDS = 40.0
#: The title in a reply is the site's own words, so the person's line quotes it and cuts it here.
_SUMMARY_TITLE_CHARS = 120
#: How long a record, and so its ref, is kept.
RETENTION_DAYS = 30
#: Open jobs one vault holds; a further call is told to ask again.
MAX_OPEN_JOBS = 5
#: The owning process rewrites each open record's lease this often — often enough that a dead owner shows within seconds.
LEASE_HEARTBEAT_SECONDS = 5.0
#: A lease older than this counts the owner as gone: a few heartbeats' slack for a loaded machine.
LEASE_STALE_SECONDS = 20.0
#: How long a repeat save waits for a job that has closed its record to leave the index: a few statements of that job.
_LEAVE_SECONDS = 5.0
#: The most characters a `url` may have. On Cloud the gateway signs a grant only for a URL up to this long, so the cell
#: refuses a longer one with its fix before it looks for a grant.
MAX_URL_CHARS = 2048
_BUSY_RETRY_MS = 30_000
#: Hold lifetime left that a resumed filing still trusts; a shorter one fetches again.
_HOLD_MARGIN_SECONDS = 120

_SAVE_TEXT = "save the text with content and keep url"
_LINK_ONLY_FIX = f"keep the item itself on your device: save its file with files, or {_SAVE_TEXT}"
_STILL_WORKING_STEP = "answer the person now; call read_page with `ref` once, when they next ask"
#: How many times a job asks for a landed save's reply until it names the Source, and the wait between two.
_CAPTURE_REPLIES = 3
_CAPTURE_REPLY_WAIT_SECONDS = 0.5
#: How often the call re-asks the earlier-save check while the index is unready, inside its answer window.
_EARLIER_SAVE_POLL_SECONDS = 0.25
#: How long a job waits for an unready check before it fetches: a cold index is a first-seconds
#: property, and a warm check — not byte dedup, which two fetches of one page rarely satisfy —
#: is what stops a second Source.
_JOB_CHECK_WAIT_SECONDS = 5.0


class _Stop(Exception):
    """The policy ends the fetch with a closed outcome. Raised from the fetch gate and caught by the job."""

    def __init__(self, outcome: str, reason: str, fix: str, *, retry_after_ms: int | None = None) -> None:
        super().__init__(reason)
        self.outcome, self.reason, self.fix, self.retry_after_ms = outcome, reason, fix, retry_after_ms


class _SaveUnconfirmed(Exception):
    """No answer of the write path said whether the save was stored."""


class _NotStored(RuntimeError):
    """The capture reply names the file as one it did not store."""


class _NeedsLargeLane(Exception):
    """The response is too big for the small lane; the job fetches again once it holds the large lane."""


def _now() -> str:
    return dt.datetime.now(dt.UTC).isoformat().replace("+00:00", "Z")


# --------------------------------------------------------------------------- the address


@dataclass(frozen=True, slots=True)
class Address:
    """A link as the call gave it, its canonical form for the link record and the duplicate check, and the form fetched."""

    given: str
    canonical: str
    fetch: str
    host: str
    #: The string the call carried, with any padding: on Cloud the gateway signs the digest of exactly this string.
    raw: str = ""


def validate_address(value: object) -> Address:
    """The link's address, or a ValueError that names the fix. Nothing is fetched or stored on a refusal."""
    from . import duplicates

    text = value.strip() if isinstance(value, str) else ""
    if len(text) > MAX_URL_CHARS:
        raise ValueError(
            "URL_TOO_LONG: shorten the address (remove tracking parameters) or save the text with content "
            f"(an address holds at most {MAX_URL_CHARS} characters)"
        )
    try:
        parts = urlsplit(text)
        parts.port  # noqa: B018 - a bad port raises ValueError
    except ValueError:
        parts = None
    if parts is None or not parts.scheme or not parts.hostname:
        raise ValueError(
            "INVALID_URL: this is not a web address. Give the item's web address; find it with your own web search first."
        )
    if parts.scheme.lower() == "http":
        raise ValueError("INVALID_URL: use the https address")
    if parts.scheme.lower() != "https":
        raise ValueError(
            "INVALID_URL: this is not a web address. Give the item's web address; find it with your own web search first."
        )
    if parts.username is not None or parts.password is not None:
        raise ValueError("INVALID_URL: remove the login from the address; Evermatter fetches public pages only")
    canonical = duplicates.canonical_url(text)
    if canonical is None:
        raise ValueError(
            "INVALID_URL: this is not a web address. Give the item's web address; find it with your own web search first."
        )
    # A fragment is never sent to an origin, and the hardened fetcher refuses one.
    fetch = parts._replace(fragment="").geturl()
    host = (parts.hostname or "").lower()
    # A host row that maps its links to one item files them all under the item's canonical address.
    if (item := policy.item_of(fetch)) is not None:
        canonical = item.address
    return Address(text, canonical, fetch, host, value if isinstance(value, str) else text)


# --------------------------------------------------------------------------- the records


def _store(vault_root: Path) -> Path:
    return private_state.store(vault_root, RECORDS)


def _record_path(vault_root: Path, job_id: str) -> Path:
    return _store(vault_root) / f"{job_id}.json"


def _lease_path(vault_root: Path, job_id: str) -> Path:
    """The owning process's heartbeat for one job: its mtime alone is the lease, so writes never race the record's."""
    return _store(vault_root) / f"{job_id}.lease"


def _touch_lease(vault_root: Path, job_id: str) -> None:
    try:
        path = _lease_path(vault_root, job_id)
        path.touch(exist_ok=True)
        os.utime(path, None)
    except OSError:
        pass


def _drop_lease(vault_root: Path, job_id: str) -> None:
    try:
        _lease_path(vault_root, job_id).unlink(missing_ok=True)
    except OSError:
        pass


def _lease_stale(vault_root: Path, job_id: str) -> bool:
    """Whether no owning process has rewritten the lease within a few heartbeats; a missing lease is a stale one."""
    try:
        return time.time() - _lease_path(vault_root, job_id).stat().st_mtime > LEASE_STALE_SECONDS
    except OSError:
        return True


def ref_for(job_id: str) -> str:
    return f"{REF_PREFIX}{job_id}"


def _read(vault_root: Path, job_id: str) -> dict[str, Any] | None:
    try:
        return read_record(vault_root, job_id)
    except OSError:
        return None


def read_record(vault_root: Path, job_id: str) -> dict[str, Any] | None:
    """The record, or None when there is none or it is damaged, because the next save then replaces it. A record that
    the system cannot read now raises: its content is unknown."""
    try:
        document = json.loads(_record_path(vault_root, job_id).read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return None
    ok = isinstance(document, dict) and document.get("id") == job_id and document.get("version") == RECORD_VERSION
    return document if ok else None


def _write(vault_root: Path, record: dict[str, Any]) -> None:
    store = _store(vault_root)
    private_state.write_record(store, record["id"], record, temp_suffix=".tmp", durable=True)
    private_state.sync_directory(store)


def _drop_mutex(vault_root: Path, job_id: str) -> None:
    try:
        (_store(vault_root) / f"{job_id}.write.lock").unlink(missing_ok=True)
    except OSError:
        pass


@contextlib.contextmanager
def _record_mutex(vault_root: Path, job_id: str) -> Iterator[None]:
    """Serialize one record's compare-and-write sections across processes; the OS releases a dead holder."""
    path = _store(vault_root) / f"{job_id}.write.lock"
    with path.open("a+b") as handle:
        if os.name == "nt":  # pragma: no cover - exercised on Windows deployments
            handle.seek(0)
            if not handle.read(1):
                handle.write(b"\0")
                handle.flush()
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
        else:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            if os.name == "nt":  # pragma: no cover - exercised on Windows deployments
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _write_while_open(
    vault_root: Path, job_id: str, changes: Mapping[str, Any] | Callable[[dict[str, Any]], Mapping[str, Any]], *,
    owner: str | None = None,
) -> dict[str, Any] | None:
    """Write `changes` only over a still-open record, under the record mutex; None means it is already closed or gone.

    `changes` can also be what computes them from the record, for a change that depends on what the record holds now.

    With `owner`, the write also needs the record to carry that owner token: a paused owner that wakes after
    another process adopted the job writes nothing, so it cannot overwrite the newer owner's record.
    """
    with _record_mutex(vault_root, job_id):
        latest = _read(vault_root, job_id)
        if latest is None or latest["state"] != _OPEN or (owner is not None and latest.get("owner") != owner):
            return None
        latest.update(changes(latest) if callable(changes) else changes, updated_at=_now())
        _write(vault_root, latest)
    if latest["state"] != _OPEN and latest.get("kind") != COMMENTS:
        # A closed record of a fetch is never written again, so its mutex file has nothing left to serialize; without
        # this a mutex file would stay beside every record kept for `RETENTION_DAYS`. A later save opens the record of a
        # video's comments again, so that mutex file stays until the sweep takes it with its record.
        _drop_mutex(vault_root, job_id)
    return latest


def _expiry() -> str:
    return (dt.datetime.now(dt.UTC) + dt.timedelta(days=RETENTION_DAYS)).isoformat().replace("+00:00", "Z")


def _address_key(record: Mapping[str, Any]) -> tuple[str, str]:
    """What joins two saves of one address. One comments job serves every app that saved the video."""
    canonical = record["request"]["canonical"]
    return (COMMENTS, canonical) if record.get("kind") == COMMENTS else (canonical, record["scopes"][0])


def _scopes(principal: Any) -> list[str] | None:
    """The stable identifiers of the principal that owns a job, or None for a caller whose job could not be replayed."""
    from . import write_intake, write_intake_access

    record = write_intake.principal_record(principal)
    return list(write_intake_access.scopes(record)) if record is not None else None


# --------------------------------------------------------------------------- the acquirer


class Acquirer:
    """One vault's jobs: the lanes, the open-job index and a thread for each running job."""

    def __init__(self, vault_root: Path) -> None:
        self.vault_root = vault_root
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._small = threading.Semaphore(1)
        self._large = threading.Semaphore(1)
        #: Comments jobs read one at a time and never hold a fetch's lane, so a page save never waits for them.
        self._comments_lane = threading.Semaphore(1)
        #: The ids of the open comments jobs. They share `_open` with the fetches but not its cap.
        self._comments: set[str] = set()
        #: In-flight broker calls, whatever their kind: the old lane bound, so one vault's burst
        #: cannot take the fleet's broker slots. The lanes themselves gate only the copies.
        self._broker_calls = threading.Semaphore(2)
        #: Open jobs by id, with the event that a closing job sets.
        self._open: dict[str, threading.Event] = {}
        #: The open job of each canonical address and owner, so a repeat call joins it.
        self._by_address: dict[tuple[str, str], str] = {}
        self._threads: dict[str, threading.Thread] = {}
        self._swept = 0.0
        #: The owner token of each open job this process runs; `_write_while_open` compares it with the record's.
        self._tokens: dict[str, str] = {}
        #: Whether the heartbeat adopts other processes' stale jobs. Only the serving runtime sets it (`start()`):
        #: a call-scoped acquirer lives as long as a client session, so a job adopted there would strand again.
        self.adopts = False
        heartbeat = threading.Thread(target=self._heartbeat, name="exomem-link-lease", daemon=True)
        heartbeat.start()

    def _heartbeat(self) -> None:
        """Rewrite owned leases and, in a runtime acquirer, adopt a job whose owner's lease has gone stale."""
        while not self._stop.wait(LEASE_HEARTBEAT_SECONDS):
            with self._lock:
                job_ids = list(self._open)
            for job_id in job_ids:
                _touch_lease(self.vault_root, job_id)
            if self.adopts:
                # Only open jobs hold a lease, so this lists at most `MAX_OPEN_JOBS` files, not the kept records.
                self._adopt([lease.stem for lease in _store(self.vault_root).glob("*.lease")
                             if _lease_stale(self.vault_root, lease.stem)])

    def _adopt(self, job_ids: list[str]) -> None:
        for job_id in job_ids:
            try:
                if self._claim(job_id) is not None:
                    self._run(job_id)
            except Exception:  # noqa: BLE001 - one job that cannot be taken over must not end the heartbeat of the others
                log.warning("link acquisition job %s could not be taken over", job_id, exc_info=True)

    def _claim(self, job_id: str) -> dict[str, Any] | None:
        """Take over one open job whose lease is stale, or None when it is closed, live or already ours.

        The check and the claim share one record mutex: the lease is touched and the owner token written
        before the mutex is released, so a second adopter sees a live lease and loses.
        """
        with _record_mutex(self.vault_root, job_id):
            record = _read(self.vault_root, job_id)
            if record is None or record["state"] != _OPEN:
                _drop_lease(self.vault_root, job_id)  # a lease beside a closed record is a crash's leftover
                return None
            if not _lease_stale(self.vault_root, job_id):
                return None
            with self._lock:
                if job_id in self._open:
                    return None
                self._index(record)
            self._write_indexed(record)
        return record

    # ----- lifecycle

    def resume(self) -> None:
        """Index the open jobs a restart left and run each again; delete the records past their retention.

        Only a record whose lease is stale is adopted: a live lease belongs to a running process,
        which finishes or fails its own job.
        """
        # Unlike the heartbeat, this reads every record: a clean stop dropped the leases, so a lease listing misses them.
        self._adopt([path.stem for path in sorted(_store(self.vault_root).glob("*.json"))
                     if (record := _read(self.vault_root, path.stem)) is not None and record["state"] == _OPEN])
        self._sweep()

    def stop(self, *, timeout: float) -> None:
        self._stop.set()
        with self._lock:
            threads = list(self._threads.values())
        for thread in threads:
            if thread is not threading.current_thread():
                thread.join(timeout)
        with self._lock:
            abandoned = list(self._open)
        for job_id in abandoned:
            # A clean stop releases the jobs it could not finish: the lease is dropped, so the next start
            # reads it as stale and adopts the job at once instead of waiting out the stale window.
            _drop_lease(self.vault_root, job_id)

    @property
    def stopped(self) -> bool:
        return self._stop.is_set()

    def _sweep(self) -> None:
        """Delete closed records past `RETENTION_DAYS`; at most once an hour."""
        now = time.time()
        if now - self._swept < 3600:
            return
        self._swept = now
        _sweep_records(self.vault_root)

    def token(self, job_id: str) -> str | None:
        """The owner token this process holds for one open job."""
        with self._lock:
            return self._tokens.get(job_id)

    def running(self, job_id: str) -> bool:
        """Whether this process holds the job's thread: the only state that makes `still_working` honest."""
        with self._lock:
            return job_id in self._open

    # ----- jobs

    def open_count(self) -> int:
        with self._lock:
            return len(self._open)

    def join_or_create(self, record: dict[str, Any]) -> tuple[str, bool] | None:
        """The open job for this address and owner and False, a new job and True, or None when the vault holds `MAX_OPEN_JOBS`."""
        key = _address_key(record)
        with self._lock:
            existing = self._by_address.get(key)
            if existing is not None and existing in self._open:
                return existing, False
            if len(self._open) - len(self._comments) >= MAX_OPEN_JOBS:
                return None
            self._index(record)
        self._write_indexed(record)
        self._run(record["id"])
        return record["id"], True

    def _index(self, record: dict[str, Any]) -> None:
        self._open[record["id"]] = threading.Event()
        self._tokens[record["id"]] = record["owner"] = uuid.uuid4().hex
        self._by_address[_address_key(record)] = record["id"]
        if record.get("kind") == COMMENTS:
            self._comments.add(record["id"])
        _touch_lease(self.vault_root, record["id"])  # this process owns the job from here on

    def _write_indexed(self, record: dict[str, Any]) -> None:
        try:
            _write(self.vault_root, record)
        except BaseException:
            self._abandon(record["id"])
            raise

    def _abandon(self, job_id: str) -> None:
        """Take a job that has no running thread out of the index, and leave its record for the next save or start.

        In the index, every later save of its address would join it and wait for nothing until a restart.
        """
        event, _token = self._leave_index(job_id)
        _drop_lease(self.vault_root, job_id)
        if event is not None:
            event.set()

    def _leave_index(self, job_id: str) -> tuple[threading.Event | None, str | None]:
        with self._lock:
            self._by_address = {key: held for key, held in self._by_address.items() if held != job_id}
            self._comments.discard(job_id)
            self._threads.pop(job_id, None)
            return self._open.pop(job_id, None), self._tokens.pop(job_id, None)

    def _run(self, job_id: str) -> None:
        thread = threading.Thread(target=self._work, args=(job_id,), name="exomem-link-acquirer", daemon=True)
        with self._lock:
            self._threads[job_id] = thread
        try:
            thread.start()
        except BaseException:
            self._abandon(job_id)
            raise

    def wait(self, job_id: str, seconds: float) -> None:
        with self._lock:
            event = self._open.get(job_id)
        if event is not None:
            event.wait(seconds)

    def _finish(self, record: dict[str, Any]) -> None:
        event, token = self._leave_index(record["id"])
        # Only a comments record opens again after it closed, so only its drop is compared under the mutex.
        comments = record.get("kind") == COMMENTS
        try:
            with _record_mutex(self.vault_root, record["id"]) if comments else contextlib.nullcontext():
                latest = (_read(self.vault_root, record["id"]) if comments else None) or record
                if latest.get("owner") in (None, token) or latest["state"] != _OPEN:
                    # The job settled, or this process still owns it: no owner needs the lease any more. A job that
                    # another process adopted, or that a repeat save opened again, keeps the lease of its new owner.
                    _drop_lease(self.vault_root, record["id"])
        finally:
            if event is not None:
                event.set()

    def _work(self, job_id: str) -> None:
        try:
            self._carry_out(job_id)
        except Exception:  # noqa: BLE001 - the thread ends here, and the record could not take the job's result
            log.warning("link acquisition job %s could not be settled", job_id, exc_info=True)
            self._abandon(job_id)

    def _carry_out(self, job_id: str) -> None:
        from . import (
            link_comments,  # imported here: `link_comments` builds on this module's record store
        )

        record = read_record(self.vault_root, job_id)
        if record is None:
            self._abandon(job_id)
            return
        token = self.token(job_id)
        comments = record.get("kind") == COMMENTS
        try:
            result = link_comments.run(self, record) if comments else _Job(self, record).run()
        except _SaveUnconfirmed:
            log.warning("link acquisition job %s could not confirm its save", job_id, exc_info=True)
            result = _unconfirmed()
        except Exception:  # noqa: BLE001 - a fault in one job must not stop the others, and the caller still gets an outcome
            log.warning("link acquisition job %s failed", job_id, exc_info=True)
            result = link_comments.internal_failure() if comments else {
                "outcome": UNCLASSIFIED, "reason": "the fetch failed for a reason the service cannot name",
                "fix": "try again later", "diagnostics": {"cause": "internal"}}
        if not comments and result is not None and record.get("save_asked") and result["outcome"] in (
                REFUSED, FAILED, UNCLASSIFIED):
            # An earlier run of this job sent the save and stopped before its answer, so the item can be stored and
            # nothing that this run was refused shows otherwise.
            result = _unconfirmed(last_reason=result["reason"])
        if self._stop.is_set() and result is None:
            return  # the service is stopping: stop() releases the job's lease, and the next start adopts it at once
        record = _read(self.vault_root, job_id) or record
        if result is not None:
            # The grant is a bearer credential that the job no longer needs. A reader may have closed the
            # record while this owner was paused; the compare-and-write keeps that first final answer.
            changes = {"state": _CLOSED, "result": result, "grant": None}
            if comments:
                changes["expires_at"] = _expiry()  # an address record is kept from its last change
            closed = _write_while_open(self.vault_root, job_id, changes, owner=token)
            if closed is None:
                log.info("link acquisition job %s was closed or taken over; keeping its record", job_id)
            else:
                record = closed
        self._finish(record)

    def open_comments(self, fresh: dict[str, Any]) -> bool:
        """Open the comments job of one address from `fresh`, or leave the one that is open as it is.

        False when a smaller read than `fresh` asks for has started: it goes on, and the caller can ask again after it.

        The address record outlives its job, so a closed record is opened again with what it already holds
        (`link_comments.reopened`). Past `link_comments.MAX_OPEN` jobs the record closes at once, naming that limit.
        """
        from . import link_comments

        job_id = fresh["id"]
        with self._lock:
            running = job_id in self._open
        if running:
            # The job keeps its own phase.
            latest = _write_while_open(self.vault_root, job_id, lambda existing: link_comments.facts(fresh, existing))
            if latest is not None:
                return link_comments.serves(latest, fresh)
            # The job has closed its record and leaves the index next. This save opens it again after that.
            self.wait(job_id, _LEAVE_SECONDS)
            if self.running(job_id):
                return link_comments.serves(_read(self.vault_root, job_id) or {}, fresh)
        with _record_mutex(self.vault_root, job_id):
            existing = read_record(self.vault_root, job_id)
            if existing is not None and existing["state"] == _OPEN and not _lease_stale(self.vault_root, job_id):
                # Another process of this service runs it; beside a closed record, a lease says nothing.
                if changes := link_comments.turned(fresh, existing):
                    existing |= changes
                    _write(self.vault_root, existing)
                return link_comments.serves(existing, fresh)
            with self._lock:
                # Another save can open and close the record while this one waits for the mutex.
                if job_id in self._open:
                    return link_comments.serves(existing or {}, fresh)
                record = link_comments.reopened(existing, fresh)
                if record["state"] == _OPEN and len(self._comments) >= link_comments.MAX_OPEN:
                    record.update(state=_CLOSED, result=link_comments.over_the_limit())
                if record["state"] == _OPEN:
                    self._index(record)
            if record["state"] == _OPEN:
                self._write_indexed(record)
                self._run(job_id)
            else:
                _write(self.vault_root, record)
        return link_comments.serves(record, fresh)

    def note_failed_read(self, fresh: dict[str, Any]) -> None:
        """Leave the address record the result of a `text` step that read nothing, and open no job (`link_comments.read_failed`)."""
        from . import link_comments

        with _record_mutex(self.vault_root, fresh["id"]):
            existing = read_record(self.vault_root, fresh["id"])
            if existing is not None and existing["state"] == _OPEN:
                return  # a comments job is open or waits to be adopted: it keeps its record open and its own facts
            _write(self.vault_root, link_comments.read_failed(existing, fresh))

    # ----- lanes

    @property
    def comments_gate(self) -> threading.Semaphore:
        """The lane of the comments jobs: one at a time, and never a fetch's lane."""
        return self._comments_lane

    @property
    def stop_event(self) -> threading.Event:
        return self._stop

    @contextlib.contextmanager
    def lane(self, name: str) -> Iterator[Lane]:
        held = Lane(self, name)
        self._gate(name).acquire()
        try:
            yield held
        finally:
            self._gate(held.name).release()

    def _gate(self, name: str) -> threading.Semaphore:
        return self._large if name == "large" else self._small


class Lane:
    """The lane one job holds, named for the body size the fetch expects."""

    def __init__(self, acquirer: Acquirer, name: str) -> None:
        self.acquirer = acquirer
        self.name = name


def _unread_captions(read: media_text.TextRead) -> dict[str, str]:
    """Why the captions of a read are missing: the site withheld the video, or it gave the video without any."""
    from . import link_comments

    return link_comments.WITHHELD if read.withheld else link_comments.NO_CAPTIONS


_ACQUIRERS: dict[Path, Acquirer] = {}  # nosemgrep: ep-word-dict -- one acquirer per vault, keyed by the vault path.
_ACQUIRERS_LOCK = threading.Lock()


def _acquirer(vault_root: Path) -> tuple[Acquirer, bool]:
    key = Path(vault_root).resolve()
    with _ACQUIRERS_LOCK:
        existing = _ACQUIRERS.get(key)
        if existing is not None and not existing.stopped:
            return existing, False
        acquirer = _ACQUIRERS[key] = Acquirer(key)
    return acquirer, True


def open_count(vault_root: Path) -> int:
    """How many link fetches are still open: admitted work that a read-only vault still lands."""
    return sum(1 for path in _store(vault_root).glob("*.json")
               if (record := _read(vault_root, path.stem)) is not None and record["state"] == _OPEN)


def start(vault_root: Path) -> Acquirer:
    """Start this process's acquirer for one vault and run its open jobs again: the serving runtime calls it once."""
    acquirer, created = _acquirer(vault_root)
    # A call can create the acquirer before the runtime starts it; the start that turns adoption on still
    # resumes, because a clean stop dropped its unfinished jobs' leases and the heartbeat sees only leases.
    adopting = created or not acquirer.adopts
    acquirer.adopts = True
    if adopting:
        acquirer.resume()
    return acquirer


def stop(vault_root: Path, *, timeout: float = 10.0) -> None:
    key = Path(vault_root).resolve()
    with _ACQUIRERS_LOCK:
        acquirer = _ACQUIRERS.pop(key, None)
    if acquirer is not None:
        acquirer.stop(timeout=timeout)


def stop_all(*, timeout: float = 10.0) -> None:
    """Stop every acquirer of this process; a test's cleanup, and the end of a process that served several vaults."""
    with _ACQUIRERS_LOCK:
        acquirers = list(_ACQUIRERS.values())
        _ACQUIRERS.clear()
    for acquirer in acquirers:
        acquirer.stop(timeout=timeout)


def acquirer_for(vault_root: Path) -> Acquirer:
    """The acquirer of a call. One that no runtime started runs only its own call's jobs, so two processes never share a record."""
    return _acquirer(vault_root)[0]


# --------------------------------------------------------------------------- the call


def acquire(
    vault_root: Path, *, title: str, url: str | None, source_kind: str | None = None, domain: str | None = None,
    projects: list[str] | None = None, tags: list[str] | None = None, why: str | None = None,
    sensitivity: list[str] | None = None, document_form: str | None = None, comments: str | None = None,
) -> dict[str, Any]:
    """The reply of one fetch call: an outcome, or `still_working` with the ref that `read_page` reads."""
    from . import link_comments, write_intake
    from .cloud_cell import cloud_mode_enabled
    from .governance.principal import effective_principal

    every = link_comments.asks_for_all(comments)
    address = validate_address(url)
    if every and cloud_mode_enabled():
        call = capabilities.active_call_text("capture_source", {"title": title, "url": address.given, "fetch_link": True})
        return _reply_for(None, {
            "outcome": REFUSED, "reason": "comments are not read on Evermatter Cloud",
            "fix": f"save the link without its comments: call {call}"}, title=title)
    principal = effective_principal()
    scopes = _scopes(principal)
    if scopes is None:
        return _reply_for(None, {
            "outcome": REFUSED, "reason": "this sign-in cannot start a fetch that runs after the call ends",
            "fix": f"sign in as the owner, or {_SAVE_TEXT}"}, title=title)
    _check_kind(vault_root, source_kind)
    _check_fields(vault_root, title=title, source_kind=source_kind, document_form=document_form,
                  sensitivity=sensitivity, domain=domain, projects=projects)
    try:
        grant = cloud_grant(address.raw)
    except _Stop as stop:
        return _reply_for(None, {"outcome": stop.outcome, "reason": stop.reason, "fix": stop.fix}, title=title)
    told = _why_not_all(vault_root, address, principal) if every else None
    every = every and told is None

    def reply(answer: dict[str, Any], *, smaller: bool = False) -> dict[str, Any]:
        answer = _with_parts(vault_root, address.canonical, answer)
        if smaller and "parts" in answer:
            answer["parts"]["more"] = link_comments.smaller_read_runs(title, address.canonical)
        return {**answer, "user_summary": f"{answer['user_summary']} {told}"} if told else answer

    # One clock for the whole call: the waits overlap, and neither outlives the time that the call may take.
    started = time.monotonic()
    comments_deadline = min(started + COMMENTS_WAIT_SECONDS, request_budget.delivery_deadline())
    deadline = min(started + WAIT_SECONDS, comments_deadline)
    holding, link_only, check_pending = _earlier_save_check(vault_root, address.given, deadline=deadline)
    if every and (earlier := holding or link_only) is not None:
        with _beside_the_filing("the time of the last read of all comments could not be read"):
            if (read_at := link_comments.all_read_at(vault_root, earlier["path"])) is not None:
                every = False
                told = f"All comments were read at {read_at:%H:%M} UTC, less than an hour ago, so they were not read again."

    def ask_again(source: Mapping[str, Any]) -> bool:
        return _ask_again(vault_root, address, title=title, principal=principal, scopes=scopes, source=source,
                          every=every, deadline=comments_deadline)

    smaller = False  # whether a plain read of the comments keeps this call from starting a read of all
    if holding is not None:
        found = {"outcome": ALREADY_SAVED, "source": {"ref": holding["ref"], "path": holding["path"]}}
        with _beside_the_filing("the missing comments of a saved video could not be asked for"):
            smaller = ask_again(found["source"])
        _wait_for_comments(vault_root, address, principal, deadline=comments_deadline)
        return reply(_reply_for(None, found, title=title), smaller=smaller)
    acquirer = acquirer_for(vault_root)
    found = None
    with _beside_the_filing("the wait for the comments of a saved video failed"):
        if every and acquirer.running(link_comments.record_id(address.canonical)):
            request = _comments_request(address, title=title, principal=principal, scopes=scopes, source=None, every=True)
            smaller = request is not None and not acquirer.open_comments(request)
        found = _after_open_comments(
            vault_root, address, principal, link_only, deadline=comments_deadline, every=every)
        if found is not None and smaller:
            smaller = ask_again(found["source"])
            _wait_for_comments(vault_root, address, principal, deadline=comments_deadline)
    if found is not None:
        return reply(_reply_for(None, found, title=title), smaller=smaller)
    job_id = uuid.uuid4().hex
    record: dict[str, Any] = {
        "version": RECORD_VERSION, "id": job_id, "state": _OPEN, "phase": "queued", "created_at": _now(),
        "updated_at": _now(), "expires_at": _expiry(),
        "principal": write_intake.principal_record(principal), "scopes": scopes, "surface": write_intake.surface_record(),
        "request": {
            "title": title, "given": address.given, "raw": address.raw, "canonical": address.canonical, "fetch": address.fetch,
            "source_kind": source_kind, "domain": domain, "projects": projects, "tags": tags, "why": why,
            "sensitivity": sensitivity, "document_form": document_form,
            "earlier_save_unknown": check_pending,
            "existing_link_only": {"ref": link_only["ref"], "path": link_only["path"]} if link_only else None,
        },
        "grant": grant,
        "result": None,
        link_comments.ALL_COMMENTS: every,
    }
    placed = acquirer.join_or_create(record)
    if placed is None:
        return _reply_for(None, _busy("this vault already has five links being fetched"), title=title)
    job_id, created = placed
    carried = created
    if every and not created:
        with _beside_the_filing("a fetch that runs could not be told to ask for all comments"):
            joined = _write_while_open(vault_root, job_id, lambda latest: (
                {} if latest.get("comments_asked") else {link_comments.ALL_COMMENTS: True}))
            carried = bool((joined or {}).get(link_comments.ALL_COMMENTS))
    acquirer.wait(job_id, max(0.0, deadline - time.monotonic()))
    record = _read(vault_root, job_id)
    result = (record or {}).get("result") or {}
    smaller = every and bool(result.get("smaller_read"))
    if every and result.get("source") and (smaller or not carried):
        with _beside_the_filing("all comments of a saved video could not be asked for"):
            smaller = ask_again(result["source"])
    if result.get("outcome") == ALREADY_SAVED:
        _wait_for_comments(vault_root, address, principal, deadline=comments_deadline)
    title = ((record or {}).get("request") or {}).get("title") or title
    return reply(_reply_for(record, None, title=title), smaller=smaller)


def _why_not_all(vault_root: Path, address: Address, principal: Any) -> str | None:
    """The sentence for a call that asks for all comments and saves the link as if it had not, or None."""
    from . import link_comments
    from .governance import egress

    if not link_comments.names_video(address.canonical):
        return "No comments are read for this link."
    if egress.caller_restricted(vault_root, principal=principal):
        return "Only the owner can ask for all comments."
    return None


def _wait_for_comments(vault_root: Path, address: Address, principal: Any, *, deadline: float) -> None:
    """Hold a repeat save until the open comments job of its video ends or `deadline` comes, so the reply can say that they are there.

    Only a caller that nothing could be withheld from waits: any other gets the same quick answer whether or not somebody
    saved the video.
    """
    from . import link_comments
    from .governance import egress

    if not egress.caller_restricted(vault_root, principal=principal):
        acquirer_for(vault_root).wait(
            link_comments.record_id(address.canonical), max(0.0, deadline - time.monotonic()))


def _after_open_comments(
    vault_root: Path, address: Address, principal: Any, link_only: Mapping[str, str] | None, *, deadline: float,
    every: bool = False,
) -> dict[str, Any] | None:
    """The result of a repeat save of a video without captions while its comments are read, or None when nothing reads them.

    The reply of the first save says that saving the link again waits for the comments. So this call waits for them, and
    it does not read the video from the site again: that read is minutes old at most. The job belongs to every caller, so a
    caller that something could be withheld from saves as if there were no such job. A call for all comments (`every`)
    waits for a job that reads beside a saved discussion too.
    """
    from . import link_comments
    from .governance import egress

    job_id = link_comments.record_id(address.canonical)
    acquirer = acquirer_for(vault_root)
    if egress.caller_restricted(vault_root, principal=principal) or not acquirer.running(job_id):
        return None
    if (_read(vault_root, job_id) or {}).get("state") != _OPEN:
        return None  # the job has its result and only leaves the index, so this save asks for the comments again
    if link_only is not None and not every:
        parts = link_comments.parts(vault_root, address.canonical, link_only["path"])
        if parts is None or parts["comments"]["state"] == link_comments.PRESENT:
            return None  # the job only checks what is there, so this save looks for captions that came later
    acquirer.wait(job_id, max(0.0, deadline - time.monotonic()))
    holding, later, _unready = _at_the_latest_revision(
        vault_root, lambda: _earlier_save_check(vault_root, address.given, deadline=time.monotonic()))
    if holding is not None:
        return {"outcome": ALREADY_SAVED, "source": {"ref": holding["ref"], "path": holding["path"]}}
    source = later or link_only
    record = _read(vault_root, job_id) or {}
    noted = record.get("captions") or {}
    if source is None or not noted.get("reason"):
        return None
    return {"outcome": SAVED_LINK_ONLY, "reason": noted["reason"], "fix": noted.get("next_step") or _LINK_ONLY_FIX,
            "source": {"ref": source["ref"], "path": source["path"]}, "earlier": True, "details": record.get("details")}


def _comments_request(
    address: Address, *, title: str, principal: Any, scopes: list[str], source: Mapping[str, Any] | None, every: bool,
) -> dict[str, Any] | None:
    """The record that asks for the comments of the video at `address`, or None when this service reads none for it."""
    from . import link_comments, write_intake

    row = policy.host_row(address.host)
    if row is None or not link_comments.reads_video(row, address.fetch):
        return None
    item = link_providers.canonical_address(row, address.fetch)
    if item is None or not link_comments.reads_video(row, item.address):
        return None
    return link_comments.fresh(
        write_intake.principal_record(principal), scopes, write_intake.surface_record(), title=title,
        canonical=address.canonical, row=row, item_id=item.item_id, source=source, queued_write=None, stated=None,
        captions=None, all_comments=every)


def _ask_again(
    vault_root: Path, address: Address, *, title: str, principal: Any, scopes: list[str], source: Mapping[str, Any],
    every: bool, deadline: float,
) -> bool:
    """A repeat save of a video that is stored asks for the comments that are missing, and no more (D8).

    With `every` it asks for all comments whatever is there. True when a smaller read that had started did not end
    before `deadline`, so nothing asked for all of them.
    """
    from . import link_comments

    request = _comments_request(
        address, title=title, principal=principal, scopes=scopes, source=source, every=every)
    if request is None:
        return False
    acquirer = acquirer_for(vault_root)
    if every:
        if acquirer.open_comments(request):
            return False
        acquirer.wait(request["id"], max(0.0, deadline - time.monotonic()))
        return not acquirer.open_comments(request)
    found = link_comments.parts(vault_root, address.canonical, source["path"])
    if found is not None and link_comments.wants_comments(found):
        acquirer.open_comments(request)
    return False


@contextlib.contextmanager
def _beside_the_filing(what_failed: str) -> Iterator[None]:
    """Keep a fault in the record of a video's parts out of the answer about the video: what the save filed, or why it filed nothing, stands."""
    try:
        yield
    except Exception:  # noqa: BLE001 - see above; the parts of the reply still show what the record holds
        log.warning(what_failed, exc_info=True)


def _with_parts(vault_root: Path, canonical: str, answer: dict[str, Any]) -> dict[str, Any]:
    """Add the state of the video's captions and comments to the answer of a save that stored, or found, its Source."""
    from . import link_comments, public_pages

    # No text of the page is there, and none is on its way: only the link was kept, the fetch failed, or a file has no text.
    without_text = answer["outcome"] in (SAVED_LINK_ONLY, FAILED, REFUSED, UNCLASSIFIED) or answer.get("text") == TEXT_NONE
    if without_text and (call := public_pages.call_for(canonical)):
        step = f"To read what the page says, call {call}. Finding is free."
        answer = {**answer, "next_step": f"{_sentence(answer['next_step'])} {step}" if answer.get("next_step") else step}
    if answer["outcome"] not in _STATES_A_VIDEO:
        return answer
    source = answer.get("source")
    # The index may not hold the Source of this very save yet, so the answer names it itself.
    source_path = source["path"] if source else None
    return link_comments.with_parts(
        answer, canonical, lambda: _at_the_latest_revision(
            vault_root, lambda: link_comments.parts(vault_root, canonical, source_path)))


def _at_the_latest_revision(vault_root: Path, read: Callable[[], _T]) -> _T:
    """What `read` gives at the store's latest revision, in a copied context that is thrown away.

    The call reads one revision, and it opened that one before it waited for the job. In it, what the job
    filed does not exist, so the reply would ask for comments that are there.
    """
    from .vault_store import read as store_read

    def now() -> _T:
        store_read.leave_request_scope()
        with store_read.request_snapshot(vault_root, catch_up=True, holder="save_source/parts"):
            return read()

    return contextvars.copy_context().run(now)


def _busy(why: str) -> dict[str, Any]:
    return {"outcome": FAILED, "reason": f"the service is busy; call again ({why})", "fix": "call save_source again shortly",
            "retry_after_ms": _BUSY_RETRY_MS}


def cloud_grant(raw_url: str) -> dict[str, Any] | None:
    """On Cloud, the acquire grant the gateway signed for this call; None on a personal server.

    A Cloud cell whose gateway signed no grant for this address refuses the call: it cannot fetch the link itself.
    The grant is kept in the job's record until the job closes, because the thread that uses it runs after the call.
    """
    from . import cloud_artifact_transport
    from .cloud_cell import cloud_mode_enabled

    if not cloud_mode_enabled():
        return None
    token = cloud_artifact_transport.acquire_grant(raw_url)
    if token is None:
        raise _Stop(REFUSED, "this service cannot fetch links yet", _SAVE_TEXT)
    claims = cloud_artifact_transport.jwt.decode(token, options={"verify_signature": False})
    return {"token": token, "presented": False, "expires": claims.get("exp")}


def _check_kind(vault_root: Path, supplied: str | None) -> None:
    """Refuse a kind that no capture takes, before anything is fetched: the same refusals the filing would give."""
    from . import add, source_taxonomy

    if supplied is None or not supplied.strip():
        return
    try:
        key = source_taxonomy.load_taxonomy(vault_root).resolve_kind_for_write(supplied).key
    except source_taxonomy.TaxonomyError as error:
        raise ValueError(f"INVALID_SOURCE: {error}") from error
    try:
        add.refuse_reserved_kind(key)
    except add.AddError as error:
        raise ValueError(f"{error.code}: {error.reason}") from error


def _check_fields(
    vault_root: Path, *, title: str | None, source_kind: str | None, document_form: object,
    sensitivity: object, domain: object, projects: list[str] | None,
) -> None:
    """The capture arguments a fetch call carries, checked before the job starts, with a `content` save's errors.

    `document_form` is not part of a url-only fetch — the row that keeps the link picks the
    record's form — so it is refused, not dropped. `sensitivity`, `domain` and `projects` take the
    same checks a `content` save gives; `tags` cannot refuse a value. `domain` is
    resolved under the caller's kind when one was supplied, as a `content` save does.
    """
    if not title or not title.strip():
        # The same refusal a `content` save gives, before anything is fetched.
        raise ValueError("INVALID_SOURCE: title is empty (missing: ['title'])")
    if document_form is not None:
        raise ValueError(
            "INVALID_DOCUMENT_FORM: drop document_form for a link fetch; the row that keeps the link picks the "
            "record's form")
    if sensitivity is not None:
        from . import sensitivity_classes

        sensitivity_classes.validated(vault_root, sensitivity)
    if domain is not None:
        from . import source_taxonomy, vocabulary_resolution

        try:
            if source_kind and source_kind.strip():
                vocabulary_resolution.resolve_source_domain(vault_root, kind=source_kind, domain=domain)
            else:
                source_taxonomy.load_taxonomy(vault_root).resolve_domain_for_write(domain)
        except source_taxonomy.TaxonomyError as error:
            raise ValueError(f"INVALID_SOURCE: {error}") from error
        except vocabulary_resolution.VocabularyResolutionError as error:
            raise ValueError(f"{error.code}: {vocabulary_resolution.capture_refusal_reason(vault_root, error)}") from error
    if projects:
        from . import add

        try:
            add.plan_projects(vault_root, projects)
        except add.AddError as error:
            raise ValueError(f"{error.code}: {error.reason}") from error


def _earlier_save_check(
    vault_root: Path, given: str, *, deadline: float, principal: Any | None = None,
) -> tuple[dict[str, str] | None, dict[str, str] | None, bool]:
    """The earlier-save check, re-asked until the index answers or `deadline` ends.

    Returns (holding, link_only, still_unready). The index is often unready only in the
    first seconds after a start, so the check re-asks inside the caller's window rather
    than failing. `principal` scopes the lookup when a job thread asks on the caller's behalf.
    """
    from . import sources_by_url
    from .governance import principal as principal_module

    scope = principal_module.request_scope(principal) if principal is not None else contextlib.nullcontext()
    with scope:
        found = sources_by_url.lookup(vault_root, given)
        while found["state"] == "unknown" and time.monotonic() < deadline:
            time.sleep(_EARLIER_SAVE_POLL_SECONDS)
            found = sources_by_url.lookup(vault_root, given)
    if found["state"] == "unknown":
        return None, None, True
    return (next((s for s in found["sources"] if s["holds_content"]), None),
            next((s for s in found["sources"] if not s["holds_content"]), None), False)


def _sweep_records(vault_root: Path) -> None:
    """Delete closed records past `RETENTION_DAYS`, and the lease files of records that are gone: the acquirer's sweep runs it."""
    for path in _store(vault_root).glob("*.json"):
        record = _read(vault_root, path.stem)
        if record is not None and record["state"] == _CLOSED and record["expires_at"] < _now():
            private_state.remove(path)
            _drop_lease(vault_root, path.stem)
    for lease in _store(vault_root).glob("*.lease"):
        if not _record_path(vault_root, lease.stem).exists():
            private_state.remove(lease)
    for mutex in _store(vault_root).glob("*.write.lock"):
        if not _record_path(vault_root, mutex.name[: -len(".write.lock")]).exists():
            private_state.remove(mutex)
    from . import link_comments, public_pages, video_research

    link_comments.sweep(vault_root)  # the reduced comments that no open or retained record asks for any more
    video_research.sweep(vault_root)  # the captions of a research call, at the start of the service too
    public_pages.sweep(vault_root)  # the replies of public pages that were read


def read_reply(vault_root: Path, ref: str, principal: Any) -> dict[str, Any]:
    """The current state of a job by its ref, without waiting. A ref that is not the caller's answers as one that is gone.

    A read is one primary-key read of its own record: the sweep stays on the acquirer's schedule.
    """
    job_id = context_refs.parse_ref(ref, NAMESPACE)
    record = _read(vault_root, job_id) if job_id else None
    mine = _scopes(principal)
    # A comments job has no ref of its own: its state is the `parts` of the save that asked for it.
    if record is None or record.get("kind") == COMMENTS or mine is None or not set(mine) & set(record["scopes"]):
        raise OpError("NOT_FOUND", "path does not exist")
    def reply(result: dict[str, Any] | None) -> dict[str, Any]:
        return _with_parts(vault_root, record["request"]["canonical"], _reply_for(record, result, title=record["request"]["title"]))

    with _ACQUIRERS_LOCK:
        acquirer = _ACQUIRERS.get(Path(vault_root).resolve())
    running = acquirer.running(job_id) if acquirer is not None else False
    if record["expires_at"] < _now():
        raise OpError("NOT_FOUND", "path does not exist")
    if record["state"] == _OPEN and not running and _lease_stale(vault_root, job_id):
        # A job whose owner stopped rewriting its lease has no runtime to finish it: the honest answer is to save
        # again, and it is final — the record closes, so a later resume never adopts it and a repeat read never
        # answers a different outcome for a ref the caller already saved again. An owner that went away after it
        # sent the save may have stored the item.
        outcome = _unconfirmed() if record.get("save_asked") else {
            "outcome": FAILED, "reason": "the save stopped when the app closed", "fix": "save the link again"}
        closed = False
        with _record_mutex(vault_root, job_id):
            latest = _read(vault_root, job_id)  # compare-and-set: close it only if it is still open and still orphaned
            if latest is not None and latest["state"] == _OPEN and _lease_stale(vault_root, job_id):
                latest.update(state=_CLOSED, result=outcome, updated_at=_now(), grant=None)
                _write(vault_root, latest)
                _drop_lease(vault_root, job_id)
                closed = True
        if closed:
            _drop_mutex(vault_root, job_id)
        return reply(outcome)
    result = record.get("result") or {}
    queued = result.get("queued_write") or {}
    if record["state"] == _CLOSED and isinstance(queued, Mapping) and queued.get("ref"):
        # The job closed behind a queued write: `read_page` follows it to its final state
        # rather than answering `still_working` forever.
        settled = _settled_write(vault_root, str(queued["ref"]), principal, result.get("pending") or {},
                                 unconfirmed=bool(result.get("unconfirmed")))
        if settled is not None:
            return reply(settled)
    return reply(None)


def _settled_write(
    vault_root: Path, write_ref: str, principal: Any, pending: Mapping[str, Any], *, unconfirmed: bool = False,
) -> dict[str, Any] | None:
    """The job's final result once its queued write settled, or None while the write is still open.

    `unconfirmed` says that an earlier call of the same save got no answer, so a refusal of this write does not
    settle the item.
    """
    from . import write_intake, write_intake_access, write_intake_kept

    try:
        view = write_intake.read(vault_root, ref=write_ref, principal=principal)["queued_write"]
    except OpError:
        return None  # a write the caller cannot read keeps the job's own answer
    state = view.get("state")
    if state == write_intake.APPLIED:
        result = dict(pending)
        result.pop("queued_write", None)
        try:
            result["source"] = _filed(vault_root, view.get("outcome") or {})["source"]
        except RuntimeError:
            pass
        return result
    # `kept` is terminal like `failed`; `queued`, `applying` and `redeeming` are still open.
    if state in (write_intake.FAILED, write_intake_kept.KEPT):
        error = view.get("error") or {}
        # The view states `committed: null` for a failed row whose commit nobody can prove, and leaves the key out of
        # a refusal that wrote nothing. A refusal that carries `committed: true` failed after its commit.
        if (unconfirmed or view.get("committed", False) is None
                or write_intake_access.failure_commit_status(error) is True):
            return _unconfirmed(queued_write=write_ref)
        return {"outcome": FAILED,
                "reason": error.get("message") or error.get("reason") or "the queued save was refused",
                "fix": "fix what the queued-write receipt names and send the link again",
                "diagnostics": {"queued_write": write_ref}}
    return None


# --------------------------------------------------------------------------- the reply


def _reply_for(record: dict[str, Any] | None, result: dict[str, Any] | None, *, title: str) -> dict[str, Any]:
    """The reply a caller reads: the outcome leads, with its reason and next step, and diagnostics apart."""
    if result is None:
        result = (record or {}).get("result") or {"outcome": STILL_WORKING}
    outcome = result["outcome"]
    reply: dict[str, Any] = {"outcome": outcome}
    if record is not None:
        reply["ref"] = ref_for(record["id"])
    source = result.get("source")
    if source:
        reply["source"] = source
    if outcome == SAVED:
        reply["text"] = result["text"]
    for key in ("reason", "fix", "retry_after_ms", "episodes", "queued_write", "details"):
        if result.get(key) is not None:
            reply[key if key != "fix" else "next_step"] = result[key]
    if outcome == STILL_WORKING:
        # `ref` follows the fetch and its queued save to the end; the `queued_write` ref never names the fetch's outcome.
        reply["next_step"] = _STILL_WORKING_STEP
    reply["user_summary"] = _summary(outcome, result, title)
    if result.get("diagnostics"):
        reply["diagnostics"] = result["diagnostics"]
    return reply


def _unconfirmed(**diagnostics: Any) -> dict[str, Any]:
    """The result of a save that may have landed: neither "saved" nor "not saved" would be true."""
    return {"outcome": UNCLASSIFIED, "unconfirmed": True, "reason": "the service could not tell whether this was stored",
            "fix": "save the link again shortly; if this save was stored, that call finds it",
            "diagnostics": {"cause": "save_unconfirmed", **diagnostics}}


def _summary(outcome: str, result: Mapping[str, Any], title: str) -> str:
    """The line the agent repeats to the person as it is: what the agent does next stays in `next_step`.

    A save whose text names pictures says so, and never that a page has none (`page_pictures`).
    """
    summary = _outcome_summary(outcome, result, title)
    if outcome in (SAVED, SAVED_LINK_ONLY) and result.get("pictures"):
        return f"{summary} {page_pictures.reply_sentence(result['pictures'])}"
    return summary


def _outcome_summary(outcome: str, result: Mapping[str, Any], title: str) -> str:
    title = '"' + one_line(title, _SUMMARY_TITLE_CHARS).replace('"', "'") + '"'
    if outcome == SAVED_TEXT_ONLY:
        return f"Saved the captions of {title} as a text document; the video file was not kept."
    if outcome == SAVED_LINK_ONLY and result.get("earlier"):
        # This call filed nothing: what the page holds, and its title, come from the save that filed it.
        return f"This link was saved earlier, and the item itself is still not stored: {_sentence(result.get('reason'))}"
    if outcome == SAVED_LINK_ONLY and result.get("details_filed"):
        return f"Saved the link and the details of {title}, and the video file was not kept: {_sentence(result.get('reason'))}"
    if outcome == SAVED:
        text = {TEXT_READY: "its text is ready to read", TEXT_PENDING: "its text is ready once extraction finishes",
                TEXT_NONE: "this service does not extract its text"}[result["text"]]
        if result["text"] == TEXT_NONE and (result.get("diagnostics") or {}).get("main_text") == _TEXT_TOO_LONG:
            text = "its text is longer than one stored page holds, so it cannot be searched"
        return f"Saved {title}. The original is stored; {text}."
    if outcome == SAVED_LINK_ONLY:
        return f"Only the link to {title} was kept — the item itself is not stored: {_sentence(result.get('reason'))}"
    if outcome == ALREADY_SAVED:
        return f"Already saved: {(result.get('source') or {}).get('path')} holds this link's content."
    if outcome == STILL_WORKING:
        if result.get("queued_write"):
            pending = result.get("pending") or {}
            if pending.get("outcome") == SAVED_LINK_ONLY:
                kept = "The link and the details of" if pending.get("details_filed") else "Only the link to"
                return (f"{kept} {title} will be kept, and the save is queued behind another write: "
                        f"{_sentence(pending.get('reason'))}")
            return f"The fetch of {title} finished and its save is queued behind another write."
        return f"Still fetching {title}; the fetch continues on its own."
    return f"{'Not confirmed' if result.get('unconfirmed') else 'Not saved'}: {_sentence(result.get('reason'))}"


def _sentence(reason: object) -> str:
    """A provider row's reason is full sentences and a job's is a clause; both end in one full stop."""
    return f"{str(reason).rstrip('.')}."


# --------------------------------------------------------------------------- the job


@dataclass(slots=True)
class _Fetched:
    staged: artifacts.StagedArtifact
    row: link_providers.ProviderRow
    headers: Mapping[str, str]
    reservation: policy.Reservation | None
    #: The address that served the file, after redirects.
    url: str = ""


class _RecordClosed(Exception):
    """The job's record already carries a final answer, so its owner files nothing more."""


class _Job:
    """One fetch, from its first policy check to its filing, run on its own thread."""

    def __init__(self, acquirer: Acquirer, record: dict[str, Any]) -> None:
        self.acquirer = acquirer
        self.vault_root = acquirer.vault_root
        self.record = record
        self.request = record["request"]
        try:
            self.setting = policy.load_setting()
            self.setting_error: str | None = None
        except policy.SettingError as error:
            self.setting = None
            self.setting_error = str(error)
        self.address = Address(self.request["given"], self.request["canonical"], self.request["fetch"],
                               (urlsplit(self.request["fetch"]).hostname or "").lower(), self.request["raw"])
        self.lane = record.get("lane", "small")
        self.held: Lane
        self._lane_sem: threading.Semaphore | None = None
        self.cap = 0
        self.reservation: policy.Reservation | None = None
        self.row: link_providers.ProviderRow | None = None
        #: What the read of a video gave that its comments job needs: the count the site stated, and the captions' state.
        self.comments_facts: dict[str, Any] | None = None
        self.check_unready = False
        #: Whether an earlier call of this job's save, in this run or before a restart, was left without an answer.
        self.unsettled = bool(record.get("save_asked"))

    # ----- bookkeeping

    def _note(self, **changes: Any) -> None:
        latest = _write_while_open(
            self.vault_root, self.record["id"], changes, owner=self.acquirer.token(self.record["id"]))
        if latest is None:
            raise _RecordClosed
        self.record = latest

    @contextlib.contextmanager
    def _reading(self, step: str, **changes: Any) -> Iterator[None]:
        """Record that `step` begins, before it runs, and that it ended. A job adopted in between does not run it again.

        A step that an earlier run began stays recorded until its page is filed, so a later adoption leaves it out too.
        A step that raises ends here: the caller finds its result still unset and files what an adopted job would file.
        """
        earlier = self.record.get("reading")
        self._note(reading=step, **changes)
        try:
            yield
        except Exception:  # noqa: BLE001 - see above; the page is there, and only this reading of it failed
            log.warning("link acquisition job %s could not finish the %s step", self.record["id"], step, exc_info=True)
        self._note(reading=earlier)

    # ----- the run

    def run(self) -> dict[str, Any] | None:
        """The job's result, or None when the service is stopping and the record stays open for the next start."""
        from . import held_uploads, write_intake

        with (
            write_intake.replay_scope(self.record["principal"]) as principal,
            held_uploads.job_binding(f"link-acquire:{self.record['id']}"),
        ):
            try:
                try:
                    result = self._pipeline(principal)
                except _Stop as stop:
                    result = self._stopped(principal, stop)  # files the link, so it ends as any other filing does
            except _RecordClosed:
                return None
            except artifacts.SafeFetchError as error:
                if self.acquirer.stopped:
                    return None
                failure = policy.classify(
                    error, cap=self.cap or policy.response_cap(
                        self.address.host, error.headers.get("content-type")))
                result = _failure_result(failure)
            except OpError as error:
                # The write path refused the save; its error names the fix, and it holds no page content.
                result = {"outcome": FAILED, "reason": f"the save was refused: {error.message}", "fix": error.remediation}
            if result is not None:
                with _beside_the_filing("the comments of a saved video could not be asked for"):
                    self._ask_comments(result)
            if result is not None and self.check_unready:
                result.setdefault("diagnostics", {})["earlier_save_check"] = "unknown"
            if result is not None and self.unsettled and result.get("queued_write") is not None:
                result["unconfirmed"] = True
            return result

    def _stopped(self, principal: Any, stop: _Stop) -> dict[str, Any]:
        if stop.outcome == SAVED_LINK_ONLY:
            return self._file_link_only(principal, stop.reason)
        result = {"outcome": stop.outcome, "reason": stop.reason, "fix": stop.fix}
        if stop.retry_after_ms is not None:
            result["retry_after_ms"] = stop.retry_after_ms
        return result

    def _pipeline(self, principal: Any) -> dict[str, Any] | None:
        if self.setting_error is not None:
            return {"outcome": FAILED, "reason": "this service's link-acquisition setting is malformed",
                    "fix": f"fix the setting: {self.setting_error}", "diagnostics": {"setting": self.setting_error}}
        # A job that already sent its save in an earlier run first looks for what that run stored.
        if self.request.get("earlier_save_unknown") or self.record.get("save_asked"):
            earlier = self._earlier_save(principal)
            if earlier is not None:
                return earlier
        verdict = self._precheck()
        if verdict is not None:
            raise verdict
        if self.record.get("phase") == "filing" and self.record.get("handle") is not None and _still_held(self.record["handle"]):
            return self._file_held(principal, self.record["handle"], self.record["filing"])
        # A step that the process ended in is not run again: `_page` leaves out the text, and these two end the job.
        if self.record.get("reading") == _MARKERS:
            return self._file_link_only(principal, policy.REASON_UNREAD)  # nothing says if the page is paid or reserved
        if self.record.get("reading") == _FEED:
            return dict(_FEED_UNREAD)
        row = policy.host_row(self.address.host)
        if row is not None and row.route == "media-text":
            return self._media_text(principal, row)  # decided from the address alone: no request goes to the site here
        with tempfile.TemporaryDirectory(dir=_staging(self.vault_root)) as scratch:
            fetched = self._fetch_in_lane(Path(scratch))
            if fetched is None or self.acquirer.stopped:
                return None  # the service is stopping: the open record fetches again at the next start
            return self._route(principal, fetched, Path(scratch))

    # ----- policy before the fetch

    def _earlier_save(self, principal: Any) -> dict[str, Any] | None:
        """The earlier-save check that the call could not finish, or that a resumed job needs, waited for before a fetch."""
        deadline = time.monotonic() + _JOB_CHECK_WAIT_SECONDS
        holding, link_only, unknown = _earlier_save_check(
            self.vault_root, self.request["given"], deadline=deadline, principal=principal)
        if unknown:
            self.check_unready = True
            return None  # unready at the budget's end: the job fetches, and the result's diagnostics say so
        if holding is not None:
            return {"outcome": ALREADY_SAVED, "source": {"ref": holding["ref"], "path": holding["path"]}}
        if link_only is not None:
            self.request["existing_link_only"] = {"ref": link_only["ref"], "path": link_only["path"]}
        return None

    def _precheck(self) -> _Stop | None:
        """Stop before any request when the setting leaves no row that could fetch this address."""
        if stop := self._host_precheck(self.address.host):
            return stop
        row = policy.host_row(self.address.host)
        if row is not None and row.id_from:
            item = link_providers.canonical_address(row, self.address.fetch)
            if item is None:
                # The row's reason describes the site, but this address does not identify a video.
                return _Stop(SAVED_LINK_ONLY, "This address is a channel, a list or another page, not one video. "
                             "Send one video's own address to have it read", "")
            if row.route == "media-text":
                return self._host_precheck(urlsplit(item.address).hostname or "")
        return None

    def _host_precheck(self, host: str) -> _Stop | None:
        if policy.any_route_on(self.setting, host):
            return None
        row = policy.host_row(host)
        rows = [row] if row is not None else [candidate for candidate in link_providers.rows() if candidate.mime]
        verdicts = [policy.verdict(candidate, host, self.setting) for candidate in rows]
        kept = next((v for v in verdicts if v.state == "link-only"), None)
        if kept is not None:
            return _Stop(SAVED_LINK_ONLY, kept.reason or "this service keeps only the link for this kind of address", "")
        reason = verdicts[0].reason if verdicts else "this kind of link is turned off"
        return _Stop(REFUSED, reason or "this kind of link is turned off",
                     f"{_SAVE_TEXT}, or ask the operator of this service to turn it on")

    # ----- fetching

    def _fetch_in_lane(self, scratch: Path) -> _Fetched | None:
        """Fetch once the job holds its lane. A response too big for the small lane fetches again in the large lane.

        The grant path holds no lane while the broker fetches: the broker-call cap in `_through_broker`
        bounds one vault's in-flight calls whatever their kind, and the small or large lane is taken
        only at the head, for the in-cluster copy — as on the personal path, a podcast download never
        blocks a page save in the same vault.
        """
        if self.record["grant"] is not None:
            try:
                return self._fetch(scratch)
            finally:
                self._release_lane()
        while True:
            with self.acquirer.lane(self.lane) as held:
                if self.acquirer.stopped:
                    return None
                self.held = held
                try:
                    return self._fetch(scratch)
                except _NeedsLargeLane:
                    self.lane = "large"
                    self._note(lane="large")

    def _take_lane(self, name: str) -> Lane | None:
        """Wait for the `name` lane in the job's thread until the grant's window ends; None when the acquirer stops.

        The wait answers `busy` only when the grant's own window ran out — a full lane never ends the job early.
        """
        semaphore = self.acquirer._gate(name)
        deadline = self._grant_deadline()
        while not semaphore.acquire(timeout=0.2):
            if self.acquirer.stopped:
                return None
            if deadline is not None and time.monotonic() >= deadline:
                raise artifacts.SafeFetchError(
                    "SAFE_FETCH_FAILED", "the grant's window ended while the job waited for a lane", cause="busy")
        # The new lane is acquired before the one this job held is released: an upgrade never frees
        # the old lane early enough for another job to outrank the wait.
        self._release_lane()
        self._lane_sem = semaphore
        return Lane(self.acquirer, name)

    def _grant_deadline(self) -> float | None:
        """The grant's expiry as a monotonic deadline, or None when the record names none."""
        expires = (self.record["grant"] or {}).get("expires")
        return None if expires is None else time.monotonic() + max(0.0, expires - time.time())

    def _release_lane(self) -> None:
        held, self._lane_sem = self._lane_sem, None
        if held is not None:
            held.release()

    def _fetch(self, scratch: Path) -> _Fetched:
        self._note(phase="fetching")
        chosen: dict[str, Any] = {}

        def gate(response: artifacts.FetchResponse) -> int | None:
            return self._gate(response, chosen, scratch)

        if self.record["grant"] is not None:
            staged = self._through_broker(scratch, gate)
        else:
            stop = self.acquirer._stop
            reservation = acquisition_fetch.site_policy(self.address.fetch, scratch, stop=stop)
            if reservation is not None:
                self._reserved(reservation)
            staged = acquisition_fetch.fetch_item(
                self.address.fetch, scratch, max_bytes=policy.request_cap(self.setting, self.address.host),
                stop=stop, gate=gate, hop_gate=self._hop)
        return _Fetched(staged, chosen["row"], chosen["headers"], self.reservation, chosen["url"])

    def _take_broker_call(self) -> bool:
        """Wait for one of the vault's two in-flight broker calls in the job's thread; False when the acquirer stops.

        The wait answers `busy` only when the grant's own window ran out — full lanes never end the job early.
        """
        deadline = self._grant_deadline()
        while not self.acquirer._broker_calls.acquire(timeout=0.2):
            if self.acquirer.stopped:
                return False
            if deadline is not None and time.monotonic() >= deadline:
                raise artifacts.SafeFetchError(
                    "SAFE_FETCH_FAILED", "the grant's window ended while the job waited for a broker call", cause="busy")
        return True

    def _through_broker(self, scratch: Path, gate: Callable[[artifacts.FetchResponse], int | None]) -> artifacts.StagedArtifact:
        """Present the job's grant once. The broker fetches under it: the site-policy reads and the narrow retries are its own."""
        from . import cloud_artifact_transport

        grant = self.record["grant"]
        if grant["presented"]:
            # A restart ended the grant's only use; presenting it again would be refused as a replay.
            raise artifacts.SafeFetchError("SAFE_FETCH_FAILED", "the grant was used before a restart", cause="restarted")
        if not self._take_broker_call():
            raise artifacts.SafeFetchError("SAFE_FETCH_FAILED", "download retrieval cancelled")
        self._note(grant={**grant, "presented": True})
        try:
            return cloud_artifact_transport.stage_cloud_acquisition(
                self.address.raw, grant=grant["token"], max_bytes=policy.request_cap(self.setting, self.address.host),
                scratch=scratch, gate=gate, stop=self.acquirer._stop,
                setting={"column": self.setting.column, "routes": dict(self.setting.routes),
                         "hosts": dict(self.setting.hosts)})
        except artifacts.SafeFetchError as error:
            if error.cause == "tdm_reserved":
                # The broker never fetches a page whose site reserves its pages, whatever the cell's column says.
                raise _Stop(SAVED_LINK_ONLY, policy.REASON_TDM, "") from error
            raise
        finally:
            self.acquirer._broker_calls.release()

    def _reserved(self, reservation: policy.Reservation) -> None:
        """What a reservation does is the deployment column's own pack data; the broker reads the same value."""
        if link_providers.reservation_action(self.setting.column) != "record":
            raise _Stop(SAVED_LINK_ONLY, policy.REASON_TDM, "")
        self.reservation = self.reservation or reservation

    def _hop(self, response: artifacts.FetchResponse) -> None:
        """End the fetch on a redirect target whose host's row or override this service does not fetch."""
        host = (urlsplit(response.url).hostname or "").lower()
        if policy.host_row(host) is None and policy.host_override(host, self.setting) is None:
            # The fallback row keeps only the link in every column, but it means "no row named this
            # content" — a host no row or override names keeps its verdict for the response's head.
            return
        self._verdict_for(policy.row_for(host, None), host)

    def _verdict_for(self, row: link_providers.ProviderRow, host: str) -> None:
        """Apply `host`'s row verdict: a row the service does not fetch ends the job with the row's outcome."""
        self.row = row
        verdict = policy.verdict(row, host, self.setting)
        if verdict.state == "link-only":
            raise _Stop(SAVED_LINK_ONLY, verdict.reason or row.reason or "this service keeps only the link for this kind of address", "")
        if verdict.state == "off":
            raise _Stop(REFUSED, verdict.reason or "this kind of link is turned off",
                        f"{_SAVE_TEXT}, or ask the operator of this service to turn it on")

    def _gate(self, response: artifacts.FetchResponse, state: dict[str, Any], scratch: Path) -> int | None:
        """Choose the row from the final response, apply the policy to it, and take the lane, before a body byte is read."""
        content_type = response.headers.get("content-type")
        host = (urlsplit(response.url).hostname or "").lower()
        row = policy.row_for(host, content_type)
        header = policy.tdm_header(response.headers)
        if header is not None:
            self._reserved(header)
        # The verdict runs before the site-policy read: a row the service does not fetch ends the
        # job here, so a kept-link final host costs no policy fetch and a bad robots.txt cannot
        # turn a link-only outcome into a failure.
        self._verdict_for(row, host)  # records self.row
        if self.record["grant"] is None:
            # The broker already read the final origin's robots.txt and tdmrep.json before it sent
            # the head; a cell has no public egress and never fetches them itself.
            reservation = acquisition_fetch.final_site_policy(
                self.address.fetch, response.url, scratch, stop=self.acquirer._stop)
            if reservation is not None:
                self._reserved(reservation)
        declared = response.headers.get("content-length", "")
        size = int(declared) if declared.isascii() and declared.isdigit() else None
        needs_large = (size or row.max_bytes) > policy.SMALL_LANE_BYTES
        if self.record["grant"] is not None:
            # A grant is single-use, so the response cannot be fetched again: the lane is taken in
            # place here at the head and covers only the in-cluster copy — the broker has already
            # fetched the body, so a podcast download never held a lane while it streamed.
            lane = "large" if needs_large else "small"
            held = self._take_lane(lane)  # releases a retry's earlier lane once the new one is held
            if held is None:
                raise artifacts.SafeFetchError("SAFE_FETCH_FAILED", "download retrieval cancelled")
            self.held = held
            self.lane = lane
            self._note(lane=lane)
        elif needs_large and self.lane != "large":
            raise _NeedsLargeLane
        state.update(row=row, headers=dict(response.headers), url=response.url)
        self.cap = row.max_bytes
        return row.max_bytes

    # ----- what each route keeps

    def _route(self, principal: Any, fetched: _Fetched, scratch: Path) -> dict[str, Any]:
        row, staged = fetched.row, fetched.staged
        if row.route == "feed-list":
            found = _UNREAD
            with self._reading(_FEED):
                found = policy.feed_episodes(staged.path.read_bytes())
            if found is _UNREAD:
                return dict(_FEED_UNREAD)
            if found is None:
                return _failure_result(policy.classify(artifacts.SafeFetchError("SAFE_FETCH_FAILED", "not a feed", cause="not_expected")))
            episodes, more = found
            rest = (f". The feed holds {more} more that are not listed here: for one of them, save the address of its "
                    "audio file, which the episode's own page gives" if more else "")
            return {"outcome": REFUSED, "reason": "this address is a feed, not an item; Evermatter files nothing from a feed",
                    "fix": f"call save_source again with the enclosure_url of the episode you want{rest}", "episodes": episodes}
        if row.route == "direct-http":
            signature = _signature(staged.path, row)
            if signature is None:
                failure = policy.classify(artifacts.SafeFetchError("SAFE_FETCH_FAILED", "content does not match", cause="not_expected"))
                return _failure_result(replace(failure, reason=policy.REASON_OTHER_BYTES))
            if signature.type is not None:
                staged = replace(staged, content_type=signature.type,
                                 filename=str(Path(staged.filename).with_suffix(f".{signature.ending}")))
                fetched = replace(fetched, staged=staged)
            return self._file_original(principal, fetched, supplied=None, text_state=self._text_state(staged))
        return self._page(principal, fetched)

    def _page(self, principal: Any, fetched: _Fetched) -> dict[str, Any]:
        from . import media_engines, media_types, page_text

        html = fetched.staged.path.read_bytes()
        paid = _UNREAD
        with self._reading(_MARKERS):
            markup = policy.read_markup(html)
            paid = policy.marked_paid(markup)
        if paid is _UNREAD:
            return self._file_link_only(principal, policy.REASON_UNREAD)
        if markup.tdm is not None:
            self._reserved(markup.tdm)
        if paid:
            return self._file_link_only(principal, policy.REASON_PAYWALL)
        if not page_text.is_text(html):
            result = self._file_original(principal, fetched, supplied=None, text_state=TEXT_NONE)
            result.setdefault("diagnostics", {})["main_text"] = "the page's body is not text"
            return result
        if self.record.get("reading") == _MAIN_TEXT:  # an earlier run ended in it, and the held original is gone
            return self._file_original(principal, fetched, supplied=None, text_state=self._text_state(fetched.staged))
        if len(html) > policy.MAX_EXTRACT_HTML_BYTES:
            # Extraction runs in the serving process; a page over the budget files its original
            # without a read that a near-cap page makes costly. `text` comes from the deployment's
            # stages, as for any unextracted original: pending where a stage can still extract it.
            result = self._file_original(principal, fetched, supplied=None, text_state=self._text_state(fetched.staged))
            result.setdefault("diagnostics", {})["main_text"] = "the page is over the extraction budget"
            return result
        # The original is held and its filing without text is planned before the text step, so a job that is adopted in
        # that step files it from here, with no second fetch.
        handle = self._hold(principal, fetched)
        planned = _filing(fetched, supplied=None, text_state=self._text_state(fetched.staged))
        text, installed = _UNREAD, True
        with self._reading(_MAIN_TEXT, phase="filing", handle=handle, filing=planned):
            try:
                text = policy.main_text(html)
            except ImportError:
                installed = False
        if not installed:
            # An install without the page-text extractor keeps the HTML original alone; its text is pending only
            # where a stage can actually extract it.
            media = media_types.media_type_for(fetched.staged.filename)
            state = TEXT_PENDING if media_engines.stage_available(media) else TEXT_NONE
            return self._file_original(principal, fetched, supplied=None, text_state=state, handle=handle)
        if text is _UNREAD:
            result = self._file_original(
                principal, fetched, supplied=None, text_state=self._text_state(fetched.staged), handle=handle)
            result.setdefault("diagnostics", {})["main_text"] = "the page's main text could not be read"
            return result
        if text is None:
            self._note(phase="fetching", handle=None, filing=None)  # only the link is filed; the hold expires unused
            return self._file_link_only(principal, policy.REASON_NO_TEXT, pictures=self._pictures(html, fetched))
        if not policy.text_fits(text):
            result = self._file_original(
                principal, fetched, supplied=None, text_state=self._text_state(fetched.staged), handle=handle)
            result.setdefault("diagnostics", {})["main_text"] = _TEXT_TOO_LONG
            return result
        # The filing with the text is planned first, so a job that is adopted in the next step files the text from here.
        planned = _filing(fetched, supplied=text, text_state=TEXT_READY)
        found = self._pictures(html, fetched, phase="filing", handle=handle, filing=planned)
        supplied, named = page_pictures.with_section(text, found, limit=policy.room_with(text))
        return self._file_original(
            principal, fetched, supplied=supplied, text_state=TEXT_READY, handle=handle, extra={"pictures": named})

    def _pictures(self, html: bytes, fetched: _Fetched, **changes: Any) -> page_pictures.Found:
        """The pictures that the page names, or nothing when they could not be read: the page is then saved without them."""
        found = page_pictures.NOTHING
        if self.record.get("reading") != _PICTURES:  # an earlier run ended in it
            with self._reading(_PICTURES, **changes):
                found = page_pictures.read(
                    html, pages=(fetched.url or self.address.fetch, self.address.fetch), can_be_saved=_can_be_saved)
        return found

    @staticmethod
    def _text_state(staged: artifacts.StagedArtifact) -> str:
        """`pending` when an engine of this deployment extracts the stored file's text later, else `none`."""
        from . import media_engines, media_types

        engine = media_engines.engine_for(media_types.media_type_for(staged.filename))
        return TEXT_PENDING if engine is not None and engine in media_engines.enabled_engines() else TEXT_NONE

    # ----- a video's text (the `media-text` route)

    def _media_text(self, principal: Any, row: link_providers.ProviderRow) -> dict[str, Any] | None:
        """Read the video's details and captions once, and file them (D4). The comments follow as a job of their own."""

        self.row = row
        with tempfile.TemporaryDirectory(dir=_staging(self.vault_root)) as scratch:
            try:
                with self.acquirer.lane(self.lane):
                    if self.acquirer.stopped:
                        return None
                    read = media_text.read_text(
                        row, self.address.canonical, scratch=Path(scratch), stop=self.acquirer.stop_event)
            except media_text.ReadFailed as failure:
                return self._not_read(principal, failure)
            # The job asks for the comments from here on: the read gave the video's details, whatever the filing says.
            self.comments_facts = {
                "stated": read.details.comment_count, "protected": not read.details.public,
                "captions": None if read.captions else _unread_captions(read),
                "details": None if read.captions else media_text.reply_details(read.details)}
            if read.details.public and read.details.title:
                # An agent that was given only a link has no title to send, so it invents one. The video's own name is
                # what the person searches for. A video that is not public keeps the caller's, as its record may be shared.
                self._note(request={**self.request, "title": read.details.title})
                self.request = self.record["request"]
            if read.captions is None:
                return self._without_captions(principal, read)
            return self._with_captions(principal, row, read, Path(scratch))

    def _not_read(self, principal: Any, failure: media_text.ReadFailed) -> dict[str, Any] | None:
        """The result of a read that gave nothing. Only the cause decides it; the reader's own message stays in diagnostics."""
        if failure.cause == "stopped":
            return None  # the service is stopping: the open record reads again at the next start
        diagnostics = {"cause": failure.cause, "message": failure.message[:300]}
        reason = media_text.reason_for(failure)
        if failure.cause == "not_installed":
            reason += "; ask the operator of this service to install the `link` extra of Evermatter, which brings yt-dlp"
        elif failure.cause == "extractor":
            reason += "; saving the link again tries once more"
        else:  # a limit, an outage or a broken answer: nothing is filed, and the next save reads the video again
            result = {"outcome": FAILED, "reason": reason, "fix": "save the link again later", "diagnostics": diagnostics}
            self._note_unread(result)
            return result
        result = self._file_link_only(principal, reason)
        result.setdefault("diagnostics", {}).update(diagnostics)
        self._note_unread(result)
        return result

    def _note_unread(self, result: Mapping[str, Any]) -> None:
        """Leave the failed read in the address record, so `parts` says why the captions are missing (D7).

        The reply's own reason and next call go in, and nothing opens a comments job. A Source that holds the content
        keeps its captions `present`, so a repeat save that found one writes nothing.
        """
        from . import link_comments

        done = result.get("pending") or result
        if done["outcome"] not in (FAILED, SAVED_LINK_ONLY):
            return
        assert self.row is not None
        item = link_providers.canonical_address(self.row, self.address.fetch)
        with _beside_the_filing("the failed read of a video could not be noted"):
            self.acquirer.note_failed_read(link_comments.fresh(
                self.record["principal"], self.record["scopes"], self.record.get("surface"), title=self.request["title"],
                canonical=self.address.canonical, row=self.row, item_id=item.item_id, source=None, queued_write=None,
                stated=None, captions={"state": link_comments.FAILED, "reason": done["reason"], "next_step": done["fix"]}))

    def _without_captions(self, principal: Any, read: media_text.TextRead) -> dict[str, Any]:
        """File the details of a video whose captions could not be read; a later save reads the video again."""
        details, unread = read.details, _unread_captions(read)
        # A citation record is not owner-only, so it holds nothing that the site does not show to everyone.
        content = media_text.details_document(
            self.address.canonical, details, dt.datetime.now(dt.UTC).date()) if details.public else None
        result = self._file_link_only(
            principal, unread["reason"], fix=unread["next_step"], content=content)
        # A repeat that still finds none returns the Source that is already here, so the reply carries what the site gave.
        result["details"] = media_text.reply_details(details)
        for answer in (result, result.get("pending")):  # a queued save gives its answer once the write lands
            if answer is not None:
                answer.update(details=result["details"], details_filed=content is not None)
        return result

    def _with_captions(
        self, principal: Any, row: link_providers.ProviderRow, read: media_text.TextRead, scratch: Path,
    ) -> dict[str, Any]:
        """File the captions as one text original with its text supplied, below the header that the service writes."""
        from . import document_forms

        assert read.captions is not None
        item_id = link_providers.canonical_address(row, self.address.fetch).item_id
        notes: list[str] = []
        record = media_text.link_record(row, item_id, self.address.canonical, read.details, notes)
        text = media_text.captions_document(
            self.address.canonical, read.captions, read.details, dt.datetime.now(dt.UTC).date())
        data = text.encode("utf-8")
        name = media_text.caption_filename(item_id)
        (scratch / name).write_bytes(data)
        staged = artifacts.StagedArtifact(
            file_id=uuid.uuid4().hex, path=scratch / name, size=len(data), sha256=hashlib.sha256(data).hexdigest(),
            content_type="text/plain", filename=name)
        # Text above the supplied-text limit is stored as the file alone, and the stored file's own extraction supplies it.
        supplied = text if policy.text_fits(text) else None
        extra = {"link": record, "document_form": document_forms.FULL_TEXT, "outcome": SAVED_TEXT_ONLY,
                 "raw_protection": not read.details.public}
        result = self._file_original(
            principal, _Fetched(staged, row, {}, None), supplied=supplied,
            text_state=TEXT_READY if supplied else TEXT_PENDING, extra=extra)
        for answer in (result, result.get("pending")):  # a queued save gives its answer once the write lands
            if answer is not None:
                answer["details"] = media_text.reply_details(read.details)
        if notes:
            result["diagnostics"] = {"left_out": notes}
        return result

    def _ask_comments(self, result: dict[str, Any]) -> None:
        """Open the video's comments job beside its Source (D5), or open it again when a repeat save finds it unfinished (D8)."""
        from . import link_comments
        from .governance import principal as principal_module

        row = policy.host_row(self.address.host)
        if row is None or row.route != "media-text":
            return
        outcome = (result.get("pending") or {}).get("outcome", result["outcome"])
        facts = self.comments_facts
        # A later call that joined this fetch can still have asked for all comments; one that comes after this note asks itself.
        latest = _write_while_open(
            self.vault_root, self.record["id"], {"comments_asked": True},
            owner=self.acquirer.token(self.record["id"])) or self.record
        every = bool(latest.get(link_comments.ALL_COMMENTS))
        if outcome == ALREADY_SAVED:
            with principal_module.request_scope(principal_module.owner_principal(surface="library")):
                found = link_comments.parts(self.vault_root, self.address.canonical, result["source"]["path"])
                every = every and link_comments.all_read_at(self.vault_root, result["source"]["path"]) is None
            if found is None or not (every or link_comments.wants_comments(found)):
                return
        elif outcome == SAVED_TEXT_ONLY:
            facts = facts or {}  # a filing resumed after a restart no longer holds what the site stated
        elif outcome != SAVED_LINK_ONLY or facts is None:
            return  # a refusal, a failed read, or a link kept by policy: no read of the video gave a Source to attach comments to
        item = link_providers.canonical_address(row, self.address.fetch)
        if not self.acquirer.open_comments(link_comments.fresh(
            self.record["principal"], self.record["scopes"], self.record.get("surface"),
            title=self.request["title"], canonical=self.address.canonical, row=row, item_id=item.item_id,
            source=result.get("source"), queued_write=result.get("queued_write"), stated=(facts or {}).get("stated"),
            captions=(facts or {}).get("captions"), protected=(facts or {}).get("protected"),
            details=(facts or {}).get("details"), all_comments=every)):
            result["smaller_read"] = True

    # ----- filing

    def _file_original(
        self, principal: Any, fetched: _Fetched, *, supplied: str | None, text_state: str,
        extra: Mapping[str, Any] | None = None, handle: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        handle = handle or self._hold(principal, fetched)
        filing = _filing(fetched, supplied=supplied, text_state=text_state, extra=extra)
        self._note(phase="filing", handle=handle, filing=filing, reading=None)
        return self._file_held(principal, handle, filing)

    def _hold(self, principal: Any, fetched: _Fetched) -> dict[str, Any]:
        from . import held_uploads
        from .governance import principal as principal_module

        staged = fetched.staged
        # The fetch hashed the staged file as it wrote it, and the job's scratch directory removes it after the
        # save without rewriting it, so the hold may link it instead of copying it a second time.
        with principal_module.request_scope(principal):
            return held_uploads.hold_verified_file(
                self.vault_root, staged.path, sha256=staged.sha256, lane="source", filename=staged.filename,
                content_type=staged.content_type, max_bytes=fetched.row.max_bytes,
                secret=secrets.token_urlsafe(32))

    def _file_held(self, principal: Any, handle: Mapping[str, Any], filing: Mapping[str, Any]) -> dict[str, Any]:
        file = handle["file"]
        arguments: dict[str, Any] = {
            "title": self.request["title"], "source_kind": self.request["source_kind"] or filing["kind"],
            "files": [file], "link": filing.get("link") or link_record_for(self.address, filing["row"]),
            **_carried(self.request, filing.get("reservation")),
        }
        if filing.get("supplied"):
            arguments["transcriptions"] = [{"file_id": file["file_id"], "text": filing["supplied"]}]
        if filing.get("document_form"):
            arguments["document_form"] = filing["document_form"]
        if filing.get("raw_protection"):
            arguments["raw_protection"] = True
        # A text document of a video carries the outcome and its notes in the filing; a fetched page and file do not.
        name = filing.get("outcome", SAVED)
        done = {"outcome": name, "text": filing["text"]} if name == SAVED else {"outcome": name}
        if filing.get("pictures"):
            done["pictures"] = filing["pictures"]
        outcome = self._capture(principal, arguments)
        if outcome.get("queued_write") is not None:
            return {"outcome": STILL_WORKING, "queued_write": outcome["queued_write"], "pending": done}
        return {**done, "source": outcome["source"]}

    def _file_link_only(
        self, principal: Any, reason: str, *, content: str | None = None, fix: str = _LINK_ONLY_FIX,
        pictures: page_pictures.Found = page_pictures.NOTHING,
    ) -> dict[str, Any]:
        """File the address as a record that holds no content. `content` is the record's body, the address and a note by default.

        The section that names the page's `pictures` stands after either.
        """
        from . import document_forms

        # The filing-time check, not the call-time one: a moved or deleted Source is not returned,
        # and content that landed while the job fetched answers `already_saved`.
        holding, existing, unknown = _earlier_save_check(
            self.vault_root, self.request["given"], deadline=time.monotonic(),
            principal=principal)
        if unknown:
            existing = self.request.get("existing_link_only")
        if holding is not None:
            return {"outcome": ALREADY_SAVED, "source": {"ref": holding["ref"], "path": holding["path"]}}
        if existing is not None:
            # A repeat that still gives a link-only result returns the Source that is already here.
            return {"outcome": SAVED_LINK_ONLY, "reason": reason, "fix": fix, "source": existing, "earlier": True}
        row = self.row or policy.host_row(self.address.host) or policy.fallback_row()
        note = (self.request.get("why") or "").strip()
        content, named = page_pictures.with_section(
            "", pictures, limit=policy.room_with(""), before=content or f"{self.address.canonical}\n\n{note}".strip())
        arguments: dict[str, Any] = {
            "title": self.request["title"], "source_kind": self.request["source_kind"] or row.source_kind,
            "content": content, "url": self.address.canonical,
            "document_form": document_forms.CITATION_RECORD, **_carried(self.request, None),
        }
        done: dict[str, Any] = {"outcome": SAVED_LINK_ONLY, "reason": reason, "fix": fix}
        if named:
            done["pictures"] = named
        outcome = self._capture(principal, arguments)
        if outcome.get("queued_write") is not None:
            return {"outcome": STILL_WORKING, "queued_write": outcome["queued_write"], "pending": done}
        return {**done, "source": outcome["source"]}

    def _capture(self, principal: Any, arguments: dict[str, Any]) -> dict[str, Any]:
        """File through the normal write path, as the owner who asked. The job's id is the identity, so a crash repeats it once."""
        from . import schema as schema_module
        from . import serving_vault, write_intake, write_intake_kept, writer_lease

        if not self.acquirer.running(self.record["id"]):
            raise _RecordClosed
        self._note(save_asked=True)  # from here the item can be stored, whatever becomes of this process
        command = write_intake.command_named("capture_source")
        injected: tuple[Any, ...] = (
            (self.vault_root, schema_module.load_source_schema(self.vault_root)) if command.needs_schema
            else (self.vault_root,))
        descriptor = write_intake.restore_surface(self.record.get("surface"), command.name)
        # The reply filter withholds a page that background work rewrites while it looks, and a reply can be lost after
        # or during its commit, so one answer can name no Source or leave the outcome open. The same identity replays
        # the stored result: asking again never saves twice. A repeat's refusal speaks for that repeat only, so it
        # takes back neither a landed save nor an open outcome.
        # A writable process admitted this fetch, so a read-only restart lands it, retries included, rather than
        # strand it (D12).
        landed, unknown = False, None
        with serving_vault.admitted_work():
            for attempt in range(_CAPTURE_REPLIES):
                if attempt:
                    time.sleep(_CAPTURE_REPLY_WAIT_SECONDS)
                try:
                    with writer_lease.as_background_work():
                        filed = _filed(self.vault_root, write_intake.invoke_in_background(
                            principal, descriptor, command, *injected, idempotency_key=f"link-acquire:{self.record['id']}",
                            idempotency_principal_scope=principal.audience_id, mutation_request_id=str(uuid.uuid4()),
                            **arguments))
                except Exception as error:  # noqa: BLE001 - what the fault proves about the save decides, not its type
                    answer = False if isinstance(error, _NotStored) else write_intake_kept.commit_answer(error)
                    if answer is False and not landed and unknown is None:
                        raise
                    landed = landed or answer is True
                    if answer is None:
                        unknown, self.unsettled = error, True
                    continue
                if filed.get("source") is not None or (filed.get("queued_write") is not None and not landed):
                    return filed
                landed = True
        if landed:
            return {"source": None}
        if self.acquirer.stopped:
            raise _RecordClosed from unknown  # the record stays open: the next start asks again with the same identity
        raise _SaveUnconfirmed from unknown


def _staging(vault_root: Path) -> Path:
    return private_state.store(vault_root, STAGING)


def _signature(path: Path, row: link_providers.ProviderRow) -> link_providers.Magic | None:
    """The row's signature that the file's first bytes carry, or None: the file is then not what the site says it is."""
    with path.open("rb") as stream:
        head = stream.read(max(m.offset + len(m.prefix) for m in row.magic))
    return next((m for m in row.magic if head[m.offset:m.offset + len(m.prefix)] == m.prefix), None)


def _can_be_saved(address: str) -> bool:
    """Whether a save takes `address` as a page's text keeps it: a capture takes card numbers and credentials out of its text."""
    from .governance import capture_redaction

    try:
        validate_address(address)
    except ValueError:
        return False
    return capture_redaction.redact(address).text == address


def _filing(
    fetched: _Fetched, *, supplied: str | None, text_state: str, extra: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """What `_file_held` needs beside the held original, as the record keeps it."""
    return {"supplied": supplied, "text": text_state, "row": fetched.row.key, "kind": fetched.row.source_kind,
            "reservation": _reservation_record(fetched.reservation), **(extra or {})}


def _still_held(handle: Mapping[str, Any]) -> bool:
    try:
        expires = dt.datetime.fromisoformat(str(handle["expires_at"]).replace("Z", "+00:00")).timestamp()
    except (KeyError, ValueError):
        return False
    return time.time() < expires - _HOLD_MARGIN_SECONDS


def _failure_result(failure: policy.Failure) -> dict[str, Any]:
    result: dict[str, Any] = {"outcome": failure.outcome, "reason": failure.reason, "fix": failure.fix}
    if failure.retry_after_ms is not None:
        result["retry_after_ms"] = failure.retry_after_ms
    if failure.diagnostics:
        result["diagnostics"] = dict(failure.diagnostics)
    return result


def link_record_for(address: Address, row_key: str) -> dict[str, str]:
    """The link record of a fetched page or file: the row that served it, a short id of the address, and the canonical address."""
    from . import link_record

    return link_record.validate({
        "provider": row_key, "provider_id": hashlib.sha256(address.canonical.encode("utf-8")).hexdigest()[:32],
        "url": address.canonical})


def _reservation_record(reservation: policy.Reservation | None) -> dict[str, str | None] | None:
    return None if reservation is None else {
        "found_in": reservation.found_in, "location": reservation.location, "policy": reservation.policy}


def _carried(request: Mapping[str, Any], reservation: Mapping[str, Any] | None) -> dict[str, Any]:
    """The caller's own fields for the capture, and the reservation a personal fetch records as provenance."""
    why = (request.get("why") or "").strip()
    if reservation is not None:
        where = reservation["found_in"] + (f" ({reservation['location']})" if reservation.get("location") else "")
        why = (why + "\n\n" if why else "") + f"This site reserves text and data mining, found in its {where}."
    values = {"why_captured": why or None, "domain": request.get("domain"), "projects": request.get("projects"),
              "tags": request.get("tags"), "sensitivity": request.get("sensitivity")}
    return {key: value for key, value in values.items() if value is not None}


def _filed(vault_root: Path, reply: Any) -> dict[str, Any]:
    """What a capture reply says: the queued-write ref of a save that waits, or the Source page it filed.

    `source` is None when the save landed and the reply names no page: the caller may not see it, or not yet.
    """
    from . import memory_refs, write_intake

    if reply is None:
        return {"source": None}  # the filter withholds the whole reply when it names a page the caller may not see
    if not isinstance(reply, Mapping):
        raise RuntimeError("the capture reply was not an object")
    queued = reply.get("queued_write")
    if isinstance(queued, Mapping) and queued.get("status") != write_intake.COMMITTED:
        return {"queued_write": {"ref": queued.get("ref"), "status": queued.get("status")}}
    files = reply.get("files")
    first = files[0] if isinstance(files, list) and files and isinstance(files[0], Mapping) else {}
    # A saved file's Source page is its `page`; the reply's own `path` names the stored original beside it.
    path = first.get("page") or reply.get("path")
    if not isinstance(path, str):
        if first.get("outcome") == "failed":
            raise _NotStored("the capture reply named a file it did not store")
        return {"source": None}
    ref = first.get("ref") or reply.get("ref")
    if not isinstance(ref, str):
        with contextlib.suppress(OSError):
            ref = memory_refs.ref_from_markdown((vault_root / path).read_text(encoding="utf-8"))
    return {"source": {"path": path, **({"ref": ref} if isinstance(ref, str) else {})}}

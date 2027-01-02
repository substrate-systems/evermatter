"""The comments job of one video, and the state of each part of a saved video (design D5, D7, D8).

A save of a `media-text` link files the video's details and captions and then asks for its comments here, as a job of
its own. One record per canonical address holds the job, whichever app saved the video, in the store that
`link_acquisition` keeps its records in; `kind: comments` tells the two apart. The job writes each phase to its record
before it starts the next, so a restart continues from the last finished step:

1. Source: wait until the video's Source exists, following a queued write to its end.
2. Read: take the comments lane, read the comments once, reduce them once and keep the bytes in a private folder.
3. Page: hold the bytes and file them as a discussion page, under one identity for as long as the hold lives.
4. Pointer: set `discussion` on each Source of the address that has none.

A call can ask for all comments of one video (`save_source` option `comments`). Such a job always reads the site, in both
of its orders, and puts its page before every link that `discussion` already holds.

Every value the site gives is hostile text. The discussion file holds it as data, and no step here reads it as an
instruction. The service files the page and the pointer as the owner who asked, as the save itself runs.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import os
import secrets
import tempfile
import time
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from functools import lru_cache
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from . import acquisition_policy as policy
from . import (
    capabilities,
    duplicates,
    held_fs,
    link_discussion,
    link_providers,
    link_record,
    link_resolver_child,
    media_text,
    private_state,
    query_data,
    sources_by_url,
    transcript_links,
)
from . import (
    link_acquisition as base,
)

log = logging.getLogger(__name__)

#: The folder, beside the records, that holds the reduced comments from their read until their page exists.
BYTES = "link-comments"
#: Comments jobs one vault holds open at a time; a save above it still succeeds and says why it asked for none.
MAX_OPEN = 20
#: How long one job waits for its Source, a queued write or a read of its own page before it ends as `failed`.
WAIT_SECONDS = 3600.0
#: The comments that one ready call reads, most liked first: what a client still takes as one tool result.
COMMENTS_READ_ROWS = 150
#: The one value of the save option `comments`, and the field that marks a record whose job reads all comments.
ALL = "all"
ALL_COMMENTS = "all_comments"
#: The most comments that a read of all comments keeps: the rows that one dataset query reads.
ALL_LIMIT = query_data.MAX_PARSED_ROWS
#: How long a read of all comments answers the same request again.
ALL_ANSWERS_SECONDS = 3600.0
#: How often the last phase looks again at pointers that somebody else changed while it wrote them.
_POINTER_ROUNDS = 3
#: How often a waiting job asks again.
POLL_SECONDS = 2.0
#: The Sources of one address that a lookup lists; more than this is a vault with a duplicated video.
_MAX_SOURCES = 50
#: The states of a part, as the spec names them.
PRESENT, PENDING, FAILED, UNAVAILABLE, NOT_FETCHED = "present", "pending", "failed", "unavailable", "not_fetched"  # nosemgrep: ep-word-set -- the closed part states the spec fixes.
_AGAIN = "save the link again to ask for it again"
_WHY = "The comments of this video, filed as their own page"
#: What a video that has no captions leaves in its address record, and the reason of its link-only reply.
NO_CAPTIONS = {"state": FAILED, "reason": "no captions could be read for this video",
               "next_step": "save the link again later: a video can gain captions"}
#: The same for a video that the site withheld in that read. It says nothing about the captions.
WITHHELD = {"state": FAILED, "reason": "this service could not get the video now", "next_step": "save the link again later"}


# --------------------------------------------------------------------------- the record


def record_id(canonical: str) -> str:
    """The id of the address record: derived from the address alone, so every app's save meets in one record."""
    return hashlib.sha256(f"comments:{canonical}".encode()).hexdigest()[:32]


def fresh(
    principal_record: Mapping[str, Any], scopes: list[str], surface: Any, *, title: str, canonical: str,
    row: link_providers.ProviderRow, item_id: str, source: Mapping[str, Any] | None,
    queued_write: Mapping[str, Any] | None, stated: int | None, captions: Mapping[str, Any] | None,
    protected: bool | None = None, details: Mapping[str, Any] | None = None, all_comments: bool = False,
) -> dict[str, Any]:
    """A new open record for the address, as the save that asks for the job knows it."""
    now = base._now()
    return {
        "version": base.RECORD_VERSION, "id": record_id(canonical), "kind": base.COMMENTS, "state": base._OPEN,
        "phase": "source", "created_at": now, "updated_at": now, "expires_at": base._expiry(),
        "principal": dict(principal_record), "scopes": scopes, "surface": surface,
        "request": {"title": title, "canonical": canonical, "given": canonical, "raw": canonical, "fetch": canonical,
                    "row": row.key, "item_id": item_id},
        "grant": None, "result": None, "source": dict(source) if source else None,
        "queued_write": dict(queued_write) if queued_write else None, "stated": stated,
        "captions": dict(captions) if captions else None,
        # Whether the read found a video that is not public. A Source without captions is never owner-only itself, so it cannot say.
        "protected": protected,
        # What the site gave of a video without captions: a repeat save that waits for this job gives it in its reply too.
        "details": dict(details) if details else None,
        ALL_COMMENTS: all_comments,
    }


def asks_for_all(value: object) -> bool:
    """Whether a save's `comments` option asks for all comments; a ValueError names the one value that counts."""
    if value is None or value is False:
        return False
    if value is not True and not (isinstance(value, str) and value.strip().lower() == ALL):
        raise ValueError(f'INVALID_COMMENTS: `comments` takes only "{ALL}"; send "{ALL}", or leave it out')
    return True


def serves(record: Mapping[str, Any], new: Mapping[str, Any]) -> bool:
    """Whether the job of `record` reads what the save of `new` asks for."""
    return bool(record.get(ALL_COMMENTS)) or not new.get(ALL_COMMENTS)


def turned(record: Mapping[str, Any], existing: Mapping[str, Any]) -> dict[str, Any]:
    """What makes an open job one for all comments: possible until its read starts, and nothing after that.

    The site's count goes with it, because it can come from an earlier day.
    """
    if serves(existing, record) or any(existing.get(key) for key in ("reading", "page", "sha256")):
        return {}
    return {ALL_COMMENTS: True, "stated": record.get("stated")}


def facts(record: Mapping[str, Any], existing: Mapping[str, Any]) -> dict[str, Any]:
    """What a new save adds to a job that is already open: where the Source is, and what the site stated.

    The job reads a queued write as the sign-in that opened it, so it keeps its own and never follows another app's.
    A video once found not public stays owner-only for this job.
    """
    wanted = {"source", "queued_write", "stated", "captions", "protected", "details"}
    if existing.get("source") or existing.get("queued_write"):
        wanted.remove("queued_write")
    if existing.get("protected"):
        wanted.remove("protected")
    return {key: record[key] for key in wanted if record.get(key) is not None} | turned(record, existing)


# What a closed record's job leaves behind that a later job reuses instead of reading or filing again.
_KEPT = ("page", "sha256", "size", "kept", "held", "hold", "page_asked", "comments_public", "read_at")


def reopened(existing: dict[str, Any] | None, new: dict[str, Any]) -> dict[str, Any]:
    """The record a save leaves for the address: the open one, updated, or a new open one that keeps the earlier work.

    A closed record opens again whatever it holds: a repeat save of a video whose comments are present finds its page
    in the Source phase and writes only the pointers that are missing, so it reads the site no second time.
    A save that asks for all comments reuses only the work of such a job from the last hour.
    """
    if existing is None:
        return new
    if existing["state"] == base._OPEN:
        stopped = existing | {"reading": False}  # no service runs this job, so its read starts from the beginning
        return stopped | facts(new, stopped) | {"updated_at": base._now()}
    again = not serves(existing, new) or (bool(new.get(ALL_COMMENTS)) and not _in_the_last_hour(existing.get("read_at")))
    carried = {} if again else {key: existing[key] for key in _KEPT if key in existing}
    stated = new["stated"] if new["stated"] is not None or again else existing.get("stated")
    protected = bool(new["protected"]) or bool(existing.get("protected"))
    said = {key: existing.get(key) for key in ("captions", "details") if new.get(ALL_COMMENTS) and not new.get(key)}
    return new | carried | said | {"stated": stated, "protected": protected}


def _in_the_last_hour(read_at: object) -> bool:
    """Whether a read that ended at `read_at`, in epoch seconds, still answers a request for all comments."""
    return isinstance(read_at, int | float) and 0 <= time.time() - read_at < ALL_ANSWERS_SECONDS


def read_failed(existing: dict[str, Any] | None, new: dict[str, Any]) -> dict[str, Any]:
    """The address record after a `text` step that read nothing: its `captions` say why, and no comments job opens.

    A closed record keeps everything its job left (the page, the counts, the result), so a failed read costs none of
    that. A new one closes at once, with comments that nobody asked for.
    """
    if existing is not None:
        return existing | {key: new[key] for key in ("captions", "updated_at", "expires_at")}
    return new | {"state": base._CLOSED, "result": {"comments": {
        "state": NOT_FETCHED, "reason": "the video could not be read, so nothing asked for its comments",
        "next_step": new["captions"]["next_step"]}}}


def over_the_limit() -> dict[str, Any]:
    return {"comments": {"state": NOT_FETCHED, "reason": f"{MAX_OPEN} comments jobs are already open in this vault",
                         "next_step": "save the link again later to ask for them"}}


def internal_failure() -> dict[str, Any]:
    return _failed("the comments job failed for a reason the service cannot name")


def _failed(reason: str, **diagnostics: Any) -> dict[str, Any]:
    result: dict[str, Any] = {"comments": {"state": FAILED, "reason": reason, "next_step": _AGAIN}}
    if diagnostics:
        result["diagnostics"] = diagnostics
    return result


def _bytes_path(vault_root: Path, job_id: str) -> Path:
    return private_state.store(vault_root, BYTES) / f"{job_id}.bytes"


def sweep(vault_root: Path) -> None:
    """Delete the kept bytes of a record that is gone or closed past its retention."""
    for path in private_state.store(vault_root, BYTES).glob("*.bytes"):
        record = base._read(vault_root, path.stem)
        if record is None or (record["state"] == base._CLOSED and record["expires_at"] < base._now()):
            private_state.remove(path)


# --------------------------------------------------------------------------- the job


class _Stopping(Exception):
    """The service is stopping: the record stays open and the next start continues it."""


class _End(Exception):
    """The job's final result, found at a point deep inside a phase."""

    def __init__(self, result: dict[str, Any]) -> None:
        super().__init__(next(iter(result["comments"].values())))
        self.result = result


def run(acquirer: base.Acquirer, record: dict[str, Any]) -> dict[str, Any] | None:
    """The job's result, or None when the service is stopping and the record stays open for the next start."""
    return _Job(acquirer, record).run()


class _Job:
    def __init__(self, acquirer: base.Acquirer, record: dict[str, Any]) -> None:
        self.acquirer = acquirer
        self.vault_root = acquirer.vault_root
        self.record = record
        self.canonical = record["request"]["canonical"]
        self.row = policy.host_row((urlsplit(self.canonical).hostname or "").lower())
        self.principal: Any = None

    def _note(self, **changes: Any) -> None:
        latest = base._write_while_open(
            self.vault_root, self.record["id"], changes, owner=self.acquirer.token(self.record["id"]))
        if latest is None:
            raise base._RecordClosed
        self.record = latest

    def _wait(self, deadline: float) -> None:
        """Sleep one poll. The service stopping ends the job's run; the bound passing ends the job as `failed`."""
        if self.acquirer.stop_event.wait(POLL_SECONDS):
            raise _Stopping
        if time.time() >= deadline:
            raise _End(_failed("the comments job waited an hour for the service and gave up", waited="1 hour"))

    def _deadline(self) -> float:
        """The end of the hour that a phase may wait. It counts from the start of this run's wait, so a restart counts anew."""
        return time.time() + WAIT_SECONDS

    def run(self) -> dict[str, Any] | None:
        from . import held_uploads, write_intake

        if self.row is None or not reads_video(self.row, self.canonical):
            return {"comments": {"state": NOT_FETCHED, "reason": "this service no longer reads comments for this address",
                                 "next_step": "ask the operator of this service to turn the video reader on"}}
        with (
            write_intake.replay_scope(self.record["principal"]) as principal,
            held_uploads.job_binding(f"link-comments:{self.record['id']}"),
        ):
            self.principal = principal
            try:
                sources = self._source()
                self._read(sources)
                page = self._page(sources)
                self._pointer(sources, page)
            except _End as end:
                return end.result
            except (_Stopping, base._RecordClosed):
                return None
            return {"comments": {"state": PRESENT, "page": page, "kept": self.record.get("kept"),
                                 "stated": self.record.get("stated")}}

    # ----- 1. Source

    def _owner(self) -> Any:
        from .governance import principal as principal_module

        return principal_module.request_scope(principal_module.owner_principal(surface="library"))

    def _lookup(self, *, require_complete: bool = False) -> dict[str, Mapping[str, Any]] | None:
        """The address's Sources as the owner sees them, or None while the index cannot answer."""
        with self._owner():
            found, available = duplicates.sources_by_url(
                self.vault_root, self.canonical, limit=_MAX_SOURCES, include_protected=True,
                require_complete=require_complete)
        if not available:
            return None
        return {hit.path: hit.payload.frontmatter for hit in found.sources} if found else {}

    def _source(self) -> dict[str, Mapping[str, Any]]:
        from . import write_intake, write_intake_kept

        self._note(phase="source")
        deadline = self._deadline()
        while True:
            queued = self.record.get("queued_write") or {}
            if queued.get("ref") and not self.record.get("source"):
                # The save of the Source waits behind another write; the job follows it to its end and holds no lane.
                try:
                    view = write_intake.read(self.vault_root, ref=queued["ref"], principal=self.principal)["queued_write"]
                except base.OpError:
                    self._wait(deadline)  # one unreadable answer says nothing of the write, so the job asks again
                    continue
                state = view.get("state")
                if state == write_intake.APPLIED:
                    filed = base._filed(self.vault_root, view.get("outcome") or {}).get("source")
                    if filed:
                        self._note(source=filed)
                elif state == write_intake.FAILED:
                    raise _End(_failed("the queued save of the video failed, so there is no Source to attach comments to"))
                elif state == write_intake_kept.KEPT:
                    raise _End(_failed("the service cannot tell whether the queued save of the video landed, so it cannot attach comments to a Source"))
            known = (self.record.get("source") or {}).get("path")
            if known or not queued.get("ref"):
                found = self._lookup()
                if found is not None:
                    if known and known not in found:
                        found[known] = _source_page(self.vault_root, known)[0]
                    if found:
                        return found
            self._wait(deadline)

    # ----- 2. Read

    def _read(self, sources: Mapping[str, Mapping[str, Any]]) -> None:
        self._note(phase="read", reading=False)
        page = self.record.get("page")
        if page and not _dataset_present(self.vault_root, page):
            self._note(**dict.fromkeys(_KEPT))
        elif page or self.record.get("sha256"):
            return  # the page, or the bytes that become it, are kept: a restart reads nothing again
        if not self.record.get(ALL_COMMENTS):
            found = next((page for frontmatter in sources.values() for page in _pages_of(frontmatter)
                          if _dataset_present(self.vault_root, page)), None)
            if found is not None:
                self._note(page=found)  # another save, or an earlier job, filed it
                if not self.record.get(ALL_COMMENTS):
                    return
                self._note(page=None)  # a call asked for all comments just before the page was noted
        if not self._lane():
            raise _Stopping
        try:
            self._note(reading=True)  # until here a call can turn this job into one for all comments
            self._read_in_lane(sources)
        finally:
            self.acquirer.comments_gate.release()

    def _lane(self) -> bool:
        gate = self.acquirer.comments_gate
        while not gate.acquire(timeout=0.2):
            if self.acquirer.stopped:
                return False
        return True

    def _scratch(self) -> tempfile.TemporaryDirectory:
        return tempfile.TemporaryDirectory(dir=base._staging(self.vault_root))

    def _read_in_lane(self, sources: Mapping[str, Mapping[str, Any]]) -> None:
        assert self.row is not None
        if not reads_video(self.row, self.canonical):
            raise _End({"comments": {"state": NOT_FETCHED, "reason": "this service no longer reads comments for this address"}})
        stated = self.record.get("stated")
        if stated is None:
            # A repeat save after the record expired carries no count, and the site's count is only in the text step.
            try:
                with self._scratch() as scratch:
                    text = media_text.read_text(self.row, self.canonical, scratch=Path(scratch), stop=self.acquirer.stop_event)
            except media_text.ReadFailed as failure:
                raise self._read_failure(failure) from failure
            stated = text.details.comment_count
            self._note(stated=stated, protected=bool(self.record.get("protected")) or not text.details.public)
        if stated == 0:
            raise _End({"comments": {"state": UNAVAILABLE, "reason": "the site states that the video has no comments"}})
        every = bool(self.record.get(ALL_COMMENTS))
        limit = ALL_LIMIT if every else sources_by_url.discussion_settings(media_text.DEFAULT_MAX_COMMENTS)["max_comments"]
        orders = link_resolver_child.COMMENT_ORDERS if every else (link_resolver_child.TOP,)
        try:
            with self._scratch() as scratch:
                read = media_text.read_comments(
                    self.row, self.canonical, scratch=Path(scratch), stop=self.acquirer.stop_event,
                    max_comments=limit, orders=orders)
        except media_text.ReadFailed as failure:
            raise self._read_failure(failure) from failure
        read_at = time.time()
        reduced = link_discussion.reduce(
            {"comments": read.comments, "comment_count": stated, "epoch": read_at},
            provider=self.row.resolver, provider_id=self.record["request"]["item_id"], page_url=self.canonical,
            max_comments=limit, now=dt.datetime.now(dt.UTC),
            max_bytes=min(self.row.max_bytes, query_data.MAX_FILE_BYTES), max_replies=media_text.MAX_REPLIES_PER_THREAD,
            all_comments=every)
        if not reduced.held:
            suffix = f" although the site states {stated}" if stated else ""
            raise _End(_failed(f"the read brought no comments{suffix}"))
        if not reduced.kept:
            raise _End(_failed("not one comment fits in a file that the service keeps"))
        if every:
            self._refuse_a_poor_read(sources, reduced)
        data = reduced.to_bytes()
        path = _bytes_path(self.vault_root, self.record["id"])
        staged = path.with_suffix(".bytes.tmp")
        staged.write_bytes(data)
        os.replace(staged, path)  # the bytes are whole or absent; the record names them only after this
        self._note(sha256=hashlib.sha256(data).hexdigest(), size=len(data), kept=reduced.kept, held=reduced.held,
                   stated=reduced.stated, comments_public=read.public, read_at=read_at)

    def _refuse_a_poor_read(self, sources: Mapping[str, Mapping[str, Any]], read: link_discussion.Discussion) -> None:
        """End the job when the site ended its lists early: the page that stands first then holds far more than `read`."""
        from . import reserved_paths

        for frontmatter in {**sources, **(self._lookup() or {})}.values():
            for page in _pages_of(frontmatter)[:1]:
                try:
                    saved = _dataset(self.vault_root, page)
                except (OSError, ValueError, reserved_paths.ReservedPathLeafError):
                    continue  # a page that cannot be read stays behind the new one
                if saved is not None and saved.far_more_than(read.numbers):
                    raise _End(_failed(
                        f"the site gave only {read.kept} comments this time, and the saved page holds {saved.kept}"))

    @staticmethod
    def _read_failure(failure: media_text.ReadFailed) -> BaseException:
        if failure.cause == "stopped":
            return _Stopping()
        return _End(_failed(media_text.reason_for(failure), cause=failure.cause, message=failure.message[:300]))

    # ----- 3. Page

    def _access(self, sources: Mapping[str, Mapping[str, Any]]) -> tuple[bool, list[str]]:
        """A separate Evidence page must preserve the restrictions on every Source it serves."""
        from . import sensitivity_classes
        from .governance import raw_protection

        latest = self._lookup(require_complete=True)
        current = sources if latest is None else {**sources, **latest}
        sensitivity = sorted({
            name for frontmatter in current.values() for name in sensitivity_classes.classes_of(frontmatter)
        })
        protected = (
            latest is None or not all(path in latest for path in sources)
            or self.record.get("comments_public") is not True
            or bool(self.record.get("protected"))
            or bool(sensitivity)
            or any(raw_protection.marked(path) for path in current)
        )
        return protected, sensitivity

    def _stem(self) -> str:
        assert self.row is not None
        return "-".join(
            "".join(c if c.isalnum() or c in "-_" else "-" for c in part.lower())[:80]
            for part in (self.row.resolver or self.row.key, self.record["request"]["item_id"]) if part) or "video"

    def _name(self) -> str:
        # The bytes are part of the name: a later read of the same video brings other comments, and Evidence never
        # overwrites, so an older file of the video would refuse them for good.
        return f"{self._stem()}-{self.record['sha256'][:12]}-discussion.json"

    def _page(self, sources: Mapping[str, Mapping[str, Any]]) -> str:
        self._note(phase="page")
        deadline = self._deadline()
        while not self.record.get("page"):
            hold = self.record.get("hold")
            if hold is None or not base._still_held(hold):
                if self.record.get("page_asked"):
                    # A call went out under the hold that expired: the page may exist, and only the vault says.
                    protected, _ = self._access(sources)
                    found = self._existing_page(protected)
                    if found is None:
                        self._wait(deadline)  # the page cannot be read yet; the job asks again and holds no lane
                        continue
                    if found:
                        self._note(page=found)
                        break
                    self._note(hold=None, page_asked=False)  # no call landed
                hold = self._hold()
                self._note(hold=hold, page_asked=False)
            self._note(page_asked=True)  # from here the page can exist, whatever becomes of this process
            page = self._file(hold, sources)
            if page:
                self._note(page=page)
                break
            self._wait(deadline)
        private_state.remove(_bytes_path(self.vault_root, self.record["id"]))
        return str(self.record["page"])

    def _existing_page(self, protected: bool) -> str | None:
        """The page of these bytes under the name this job files: its path, "" when none is there, None while it cannot be read.

        The duplicate index cannot answer this: it holds no payload hash for a dataset card (`duplicates.derive_page_payload`
        reads only `evidence_file` and a companion), so it never names the page of this job. The job reads the page at its
        own name instead, and takes it only when the page records these bytes, so a file of the same name with other
        bytes is never attached.
        """
        from . import preserve
        from .vault import parse_frontmatter, read_guarded_text

        settings = sources_by_url.discussion_settings()
        artifact, protected = preserve.evidence_artifact(
            self.vault_root, scope=settings["scope"], category=settings["category"], filename=self._name(),
            raw_protection=protected)
        page = preserve.sidecar_page(artifact, protected=protected)
        try:
            text, _guard = read_guarded_text(self.vault_root, page)
        except FileNotFoundError:
            return ""
        except (OSError, ValueError):
            return None
        if parse_frontmatter(text)[0].get("binary_sha256") != self.record["sha256"]:
            return ""
        return page.relative_to(self.vault_root).as_posix()

    def _hold(self) -> dict[str, Any]:
        from . import held_uploads
        from .governance import principal as principal_module

        assert self.row is not None
        path = _bytes_path(self.vault_root, self.record["id"])
        with principal_module.request_scope(self.principal):
            return held_uploads.hold_verified_file(
                self.vault_root, path, sha256=self.record["sha256"], lane="evidence", filename=self._name(),
                content_type="application/json", max_bytes=min(self.row.max_bytes, query_data.MAX_FILE_BYTES),
                secret=secrets.token_urlsafe(32))

    def _file(self, hold: Mapping[str, Any], sources: Mapping[str, Mapping[str, Any]]) -> str | None:
        """File the held bytes as an Evidence page; the page's path, or None when the answer names none yet."""
        from . import client_artifacts, serving_vault, write_intake, write_intake_kept, writer_lease

        command = write_intake.command_named("preserve_artifacts")
        descriptor = write_intake.restore_surface(self.record.get("surface"), command.name)
        settings = sources_by_url.discussion_settings()
        # The hold's file id names this identity, so a restart under the same hold repeats the same call and asking
        # again never files twice.
        identity = f"link-comments:{self.record['id']}:{hold['file']['file_id']}"
        protected = True

        def resolve_access() -> tuple[bool, list[str]]:
            nonlocal protected
            protected, sensitivity = self._access(sources)
            return protected, sensitivity

        try:
            with (serving_vault.admitted_work(), writer_lease.as_background_work(),
                  client_artifacts.evidence_source_access(resolve_access)):
                reply = write_intake.invoke_in_background(
                    self.principal, descriptor, command, self.vault_root, scope=settings["scope"],
                    category=settings["category"], files=[hold["file"]], description=f"The reduced comments of {self.canonical}",
                    idempotency_key=identity,
                    idempotency_principal_scope=self.principal.audience_id, mutation_request_id=str(uuid.uuid4()))
        except base.OpError as error:
            if error.code in write_intake.RETRY_REFUSALS:
                # A busy or warming store, or one that moved: this save never queues, so the job asks again under the
                # same identity, which files the page once. It is no refusal of the comments themselves.
                return None
            if write_intake_kept.commit_answer(error) is False:
                raise _End(_failed(f"the save of the comments was refused: {error.message}", code=error.code)) from error
            return None
        except Exception as error:  # noqa: BLE001 - a lost or unknown answer is asked again under the same identity
            log.warning("the comments page of %s was not confirmed", self.canonical, exc_info=True)
            if write_intake_kept.commit_answer(error) is False:
                raise _End(_failed("the save of the comments was refused")) from error
            return None
        return self._page_of_reply(reply, protected)

    def _page_of_reply(self, reply: Any, protected: bool) -> str | None:
        files = reply.get("files") if isinstance(reply, Mapping) else None
        stored = files[0] if isinstance(files, list) and files and isinstance(files[0], Mapping) else {}
        if stored.get("state") == "failed" and stored.get("code") == "ARTIFACT_EXISTS":
            # The name is taken. A call of this job whose answer was lost may have filed the page, so the job reads it.
            found = self._existing_page(protected)
            if found != "":
                return found
            # Forget these bytes, so the next save of the link reads the comments again and files them under a new name.
            self._note(sha256=None, size=None, hold=None, page_asked=False)
            raise _End(_failed("the name of the comments file is taken, and no page under it records these comments",
                               code="ARTIFACT_EXISTS"))
        if stored.get("state") == "failed":
            raise _End(_failed("the store did not keep the file of the comments", file=str(stored.get("error") or stored)[:300]))
        page = stored.get("page") or (stored.get("caption") or {}).get("page")
        return page if isinstance(page, str) and page.endswith(".md") else None

    # ----- 4. Pointer

    def _pointer(self, sources: Mapping[str, Mapping[str, Any]], page: str) -> None:
        self._note(phase="pointer")
        # Every Source of the address, as the owner sees it now: a Source that landed after the Source phase listed
        # its paths gets the pointer too.
        deadline = self._deadline()
        targets = sorted({**sources, **(self._lookup() or {})})
        for written in range(_POINTER_ROUNDS + 1):
            missing = []
            for path in targets:
                try:
                    held = _source_page(self.vault_root, path)[0].get(link_record.DISCUSSION_FIELD)
                except (OSError, ValueError):
                    missing.append(path)
                    continue
                if self._needs_pointer(held, page):
                    missing.append(path)
                    if written < _POINTER_ROUNDS:
                        self._set(path, page, held, deadline)
            if not missing:
                return
        raise _End(_failed("the discussion page was filed but a Source does not point to it yet", sources=len(missing)))

    def _needs_pointer(self, held: Any, page: str) -> bool:
        """Whether a Source whose `discussion` is `held` needs the link to `page`: a read of all comments always does,
        and any other job only repairs a pointer that leads to no discussion."""
        links = transcript_links.links_in(held)
        if any(page_of(link) == page for link in links):
            return False
        return bool(self.record.get(ALL_COMMENTS)) or all(self._broken(link) for link in links)

    def _broken(self, link: str) -> bool:
        """Whether a link names a page that a job of this video filed and whose comments cannot be read."""
        from .governance import raw_protection

        if (page := page_of(link)) is None:
            return False
        # A retry can repair a broken pointer from this job, but it leaves a custom discussion link as it is.
        name = Path(page).name.removeprefix(raw_protection.PREFIX)
        return (
            name.startswith(self._stem() + "-")
            and name.endswith("-discussion.json.md")
            and not _dataset_present(self.vault_root, page)
        )

    def _set(self, path: str, page: str, previous: Any, deadline: float) -> None:
        from . import serving_vault, write_intake, writer_lease
        from .command_surface import Command
        from .set_frontmatter_field import SetFrontmatterError

        command = Command(name="link_discussion_pointer", leaf=_write_pointer, params=(), surfaces=frozenset(),
                          cli_writes=True, response_detail="legacy")
        descriptor = write_intake.restore_surface(self.record.get("surface"), command.name)
        # The value that the call replaces is part of its identity: after another edit it is another call.
        over = hashlib.sha256(json.dumps(previous, sort_keys=True, default=str).encode("utf-8")).hexdigest()[:16]
        while True:
            try:
                with serving_vault.admitted_work(), writer_lease.as_background_work():
                    write_intake.invoke_in_background(
                        self.principal, descriptor, command, self.vault_root, path=path, value=page, previous=previous,
                        idempotency_key=f"link-comments-pointer:{path}:{page}:{over}",
                        idempotency_principal_scope=self.principal.audience_id, mutation_request_id=str(uuid.uuid4()))
                return
            except SetFrontmatterError as error:
                if error.code == "STALE_EDIT":
                    return  # the next round reads the owner's newer pointer
                raise _End(_failed(f"the pointer to the comments was refused: {error.reason}", code=error.code)) from error
            except base.OpError as error:
                if error.code not in write_intake.RETRY_REFUSALS:
                    raise _End(_failed(f"the pointer to the comments was refused: {error.message}", code=error.code)) from error
            self._wait(deadline)  # busy, warming or moved: the same call is asked again, and the pointer is set once


def _write_pointer(vault_root: Path, *, path: str, value: str, previous: Any) -> dict[str, Any]:
    """Put the page `value` before every link that `discussion` holds, while it still holds `previous`."""
    from . import set_frontmatter_field
    from .vault import parse_frontmatter, read_guarded_text

    text, guard = read_guarded_text(vault_root, vault_root / path)
    current = parse_frontmatter(text)[0].get(link_record.DISCUSSION_FIELD)
    links = transcript_links.links_in(current)
    if current != previous or (current and not links):
        return {"written": False}  # the next round decides on the newer value, and one that holds no link stays as it is

    link = link_record.discussion_link(vault_root, value)
    earlier = [item for item in (current if isinstance(current, list) else links)
               if not (isinstance(item, str) and page_of(item) == value)]
    # The same link that a save of a page with `discussion` writes, refused unless the caller may read the page in full.
    set_frontmatter_field.set_pointer_field(
        vault_root, path=path, field=link_record.DISCUSSION_FIELD, value=[link, *earlier] if earlier else link,
        why=_WHY, expected_hash=guard.expected_content_hash)
    return {"written": True}


def page_of(link: str) -> str | None:
    """The vault path of the page that a `[[...]]` link names, or None for a link of another form."""
    target = link.strip()
    if not (target.startswith("[[") and target.endswith("]]")):
        return None
    name = target[2:-2].split("|", 1)[0].split("#", 1)[0].strip()
    return f"{name}.md" if name else None


# --------------------------------------------------------------------------- the parts of a saved video


def _record(vault_root: Path, canonical: str) -> dict[str, Any] | None:
    record = base.read_record(vault_root, record_id(canonical))
    if record is None or (record["state"] == base._CLOSED and record["expires_at"] < base._now()):
        return None  # a part's record outlives its job, not its retention: what a Source holds stays `present`
    return record


#: The one answer for a part that the caller may not see, or that nobody saved: it never says which of the two it is.
_UNSEEN = {"state": NOT_FETCHED, "reason": "this sign-in can read none for this video"}


def _dataset_present(vault_root: Path, page: str) -> bool:
    return _dataset(vault_root, page) is not None


def _dataset(vault_root: Path, page: str) -> link_discussion.Numbers | None:
    """The numbers of a dataset that can be read at its current file version, without fetching or restoring it, or None."""
    from . import originals, reserved_paths

    relative = page.removesuffix(".md")
    binding = originals.original_state(vault_root, relative, strict_companion=True)
    if binding.state not in ("local", "cached") or not binding.binary_sha256:
        return None
    try:
        with reserved_paths.open_generic_binary(vault_root, relative) as source:
            numbers = _numbers(vault_root, relative, source.version, binding.binary_sha256)
            source.require_current()
            return numbers
    except reserved_paths.ReservedPathLeafError as error:
        if error.code == "MISSING":
            return None
        raise


@lru_cache(maxsize=128)
def _numbers(
    vault_root: Path, relative: str, version: held_fs.FileVersion, digest: str,
) -> link_discussion.Numbers | None:
    """Cache the numbers of one file version so part replies reread no unchanged JSON."""
    from . import reserved_paths

    if version.size > query_data.MAX_FILE_BYTES:
        return None
    with reserved_paths.open_generic_binary(vault_root, relative) as source:
        if source.version != version:
            raise OSError("the discussion changed while being checked")
        data = source.stream.read(query_data.MAX_FILE_BYTES + 1)
        source.require_current()
    if hashlib.sha256(data).hexdigest() != digest:
        return None
    parsed: list[Any] = []
    try:
        _, rows, _, _ = query_data.load_rows_bytes(data, Path(relative).suffix, "comments", document=parsed)
    except query_data.QueryDataError:
        return None
    return link_discussion.numbers_in(parsed[0] if parsed else None) if rows else None


def all_read_at(vault_root: Path, source_path: str) -> dt.datetime | None:
    """When the discussion that stands first on a Source was read, if that read of all comments ended in the last hour."""
    for page in _pages_of(_source_page(vault_root, source_path)[0]):
        if (numbers := _dataset(vault_root, page)) is not None:
            recent = numbers.all_comments and numbers.read_at is not None and _in_the_last_hour(numbers.read_at.timestamp())
            return numbers.read_at if recent else None
    return None


def _said(numbers: link_discussion.Numbers) -> dict[str, Any]:
    """What a reply gives of a discussion's numbers, with the time of the read that they come from."""
    if numbers.kept is None:
        return {"note": "the counts are in the discussion file"}
    read_at = {} if numbers.read_at is None else {"read_at": numbers.read_at.astimezone(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")}
    return {"kept": numbers.kept, "stated": numbers.stated, **read_at}


def _call_for_all(title: object, canonical: str) -> dict[str, Any]:
    """The whole call that asks for all comments of the video at `canonical`."""
    return capabilities.active_call_route("capture_source", {
        "title": str(title or "Video"), "url": canonical, "fetch_link": True, "comments": ALL})


def smaller_read_runs(title: object, canonical: str) -> dict[str, Any]:
    """The state of a request for all comments that met a plain read, which did not end while the call waited."""
    return {"state": NOT_FETCHED, "reason": "a smaller read of the comments is still running",
            "next_step": "send the call in `route` once more to ask for all comments", "route": _call_for_all(title, canonical)}


def _more(
    record: Mapping[str, Any] | None, page: str, numbers: link_discussion.Numbers, title: object, canonical: str,
) -> dict[str, Any] | None:
    """The state of a read of all comments beside a discussion that can be read, or the offer of one, or None."""
    route = _call_for_all(title, canonical)
    if record is not None and record.get(ALL_COMMENTS):
        if record["state"] == base._OPEN and record.get("page") != page:
            return {"state": PENDING, "next_step": "to use the new comments now, send the call in `route`: it waits for them",
                    "route": route}
        held = (record.get("result") or {}).get("comments") or {}
        if held.get("state") in (FAILED, UNAVAILABLE, NOT_FETCHED):
            return {"state": NOT_FETCHED if held["state"] == NOT_FETCHED else FAILED, "reason": held.get("reason"),
                    "next_step": "send the call in `route` later to ask again", "route": route}
    if not numbers.all_comments and numbers.kept is not None and (numbers.stated or 0) > numbers.kept:
        return {"state": NOT_FETCHED,
                "reason": f"the site stated {numbers.stated} comments at that read, and this page keeps {numbers.kept}",
                "next_step": "when the person or the question needs more of them, send the call in `route`", "route": route}
    return None


#: How an agent reads the comments of one subject, which the sorted first rows seldom hold.
_BY_WORD = '[{"column": "text", "op": "icontains", "value": "<word>"}]'
_A_CLAIM = "A fact that only a comment gives, such as a name or a list, is a viewer's claim: say so when you use it"


def _discussion_parts(
    vault_root: Path, canonical: str, record: Mapping[str, Any] | None, pages: Iterable[Mapping[str, Any]], *, owner: bool,
) -> dict[str, Any]:
    """The `comments` part, and for the owner alone `more` and `other_pages` beside it.

    The first page of a Source's list that can be read is the one that the part speaks of.
    """
    from . import reserved_paths
    from .governance import egress

    unseen = not owner
    for frontmatter in pages:
        readable: list[tuple[str, link_discussion.Numbers]] = []
        for page in _pages_of(frontmatter):
            if duplicates.withheld(vault_root, page) or egress.release_level_for_path_only(
                vault_root, page.removesuffix(".md")
            ) < egress.LEVEL_FULL:
                unseen = True
                continue
            try:
                numbers = _dataset(vault_root, page)
            except (OSError, ValueError, reserved_paths.ReservedPathLeafError):
                if not readable:
                    raise
                continue  # a broken earlier page does not hide the one that can be read
            if numbers is not None:
                readable.append((page, numbers))
                if not owner:
                    break
        if not readable:
            continue
        (page, numbers), *others = readable
        parts: dict[str, Any] = {"comments": _present(page, numbers, owner=owner)}
        if owner and (more := _more(record, page, numbers, frontmatter.get("title"), canonical)) is not None:
            parts["more"] = more
        if others:
            parts["other_pages"] = [{"page": other, **_said(held)} for other, held in others]
        return parts
    return {"comments": dict(_UNSEEN) if unseen else _absent(record, canonical)}


def _present(page: str, numbers: link_discussion.Numbers, *, owner: bool) -> dict[str, Any]:
    # The whole call, because nothing else leads an agent from this page to the tool that reads its rows.
    if numbers.all_comments:
        # Most comments that only such a read brings have few likes, so the sorted rows leave them out.
        step = (f"for each subject of the question, read the comments with `route` and the filters {_BY_WORD}; only for the "
                f"general mood use `route` as it is, and for more rows an offset. {_A_CLAIM}")
    else:
        step = f"read the comments with `route`; for one subject add filters {_BY_WORD}, and for more rows an offset. {_A_CLAIM}"
    return {
        "state": PRESENT, "page": page, **_said(numbers if owner else link_discussion.Numbers()), "next_step": step,
        "route": capabilities.active_call_route("query_dataset", {
            "path": page.removesuffix(".md"), "record_path": "comments",
            "columns": ["text", "like_count", "time_text"], "sort_by": "like_count", "descending": True, "limit": COMMENTS_READ_ROWS}),
    }


def _absent(record: Mapping[str, Any] | None, canonical: str) -> dict[str, Any]:
    """The `comments` part for the owner while no discussion can be read."""
    if record is None:
        return {"state": NOT_FETCHED, "reason": "the service holds no record that the comments of this video were asked for",
                "next_step": "save the link again to ask for them"}
    if record["state"] == base._OPEN:
        return {"state": PENDING, "next_step": "to use the comments now, save the link again: that call waits for them"}
    held = (record.get("result") or {}).get("comments") or {}
    if held.get("state") in (FAILED, UNAVAILABLE, NOT_FETCHED):
        part = {key: held[key] for key in ("state", "reason", "next_step") if held.get(key) is not None}
        if record.get(ALL_COMMENTS) and held["state"] != UNAVAILABLE:
            part |= {"next_step": "send the call in `route` later to ask again",
                     "route": _call_for_all(record["request"].get("title"), canonical)}
        return part
    return {"state": NOT_FETCHED, "reason": "the comments are not attached to a Source of this video",
            "next_step": "save the link again to ask for them"}


def _source_page(vault_root: Path, path: str) -> tuple[Mapping[str, Any], bool]:
    from .vault import parse_frontmatter, read_guarded_text

    text, _guard = read_guarded_text(vault_root, vault_root / path)
    return parse_frontmatter(text)[0], has_text(text)


def _pages_of(frontmatter: Mapping[str, Any]) -> list[str]:
    """The pages that a Source's `discussion` names, in its order: the newest read stands first."""
    links = transcript_links.links_in(frontmatter.get(link_record.DISCUSSION_FIELD))
    return list(dict.fromkeys(page for link in links if (page := page_of(link)) is not None))


def reads_video(row: link_providers.ProviderRow, address: str) -> bool:
    """Use the host the resolver actually opens when evaluating a host restriction."""
    try:
        host = urlsplit(address).hostname
        return row.route == "media-text" and host is not None and policy.verdict(row, host, policy.load_setting()).state == "on"
    except policy.SettingError:
        return False


def names_video(canonical: str) -> bool:
    """Whether a `media-text` row reads the video at `canonical`; no for a channel, a playlist or any other page."""
    if policy.item_of(canonical) is None:  # first, because it also answers for an address that does not parse
        return False
    row = policy.host_row((urlsplit(canonical).hostname or "").lower())
    return row is not None and reads_video(row, canonical)


def _captions_part(pages: Sequence[tuple[Mapping[str, Any], bool]], filename: str) -> dict[str, Any] | None:
    pending = False
    failed = False
    for frontmatter, has_text in pages:
        if frontmatter.get("original_filename") != filename:
            continue
        method = str(frontmatter.get("extracted_by") or "")
        if method == "pending":
            pending = True
        elif method.startswith("failed:"):
            failed = True
        elif has_text:
            return {"state": PRESENT}
    if pending:
        return {"state": PENDING}
    if failed:
        return {"state": FAILED, "reason": "the service could not extract the saved caption text",
                "next_step": "ask the operator to retry text extraction for this Source"}
    return None


def has_text(content: str) -> bool:
    """Whether a whole page, or its whole body, holds extracted text."""
    from . import preserve

    return bool(preserve.extracted_text(content).strip())


def parts_for(vault_root: Path, canonical: str, pages: Sequence[tuple[Mapping[str, Any], bool]]) -> dict[str, Any] | None:
    """Report the parts from Sources that the calling operation already read and authorised.

    Each page is its frontmatter and whether it holds extracted text (`has_text`). The caller says so, because a read of a
    long page releases one window of the text without the heading that marks it in the whole page.
    """
    from . import document_forms, originals
    from .governance import egress
    from .governance.principal import effective_principal

    item = policy.item_of(canonical)
    if item is None or not names_video(canonical):
        return None
    # The job record speaks of every Source, so a caller that anything could be withheld from does not get it, and
    # neither does a call that names no caller.
    owner = not egress.caller_restricted(vault_root, principal=effective_principal())
    record = _record(vault_root, canonical) if owner else None
    stored = _captions_part(pages, media_text.caption_filename(item.item_id))
    if stored is not None:
        captions = stored
    elif owner and any(originals.bound_path(fields) or document_forms.holds_work_text(fields.get("document_form"))
                       for fields, _ in pages):
        captions = {"state": NOT_FETCHED, "reason": "the saved video content has no captions that can be read here"}
    elif record is not None and record.get("captions"):
        checked = record["captions"]
        captions = dict(checked) if checked.get("state") != PRESENT else {
            "state": NOT_FETCHED, "reason": "the recorded caption text is no longer readable",
            "next_step": "open the saved Source to check its text"}
    elif not owner:
        captions = dict(_UNSEEN)
    else:
        captions = {"state": NOT_FETCHED, "reason": "no captions of this video were found here",
                    "next_step": "save the link to read them"}
    return {"captions": captions, **_discussion_parts(
        vault_root, canonical, record, (frontmatter for frontmatter, _ in pages), owner=owner)}


def parts(vault_root: Path, canonical: str, source_path: str | None = None) -> dict[str, Any] | None:
    """Read the released Source from this save. Do not look up every copy of its address."""
    pages = [_source_page(vault_root, source_path)] if source_path and not duplicates.withheld(vault_root, source_path) else []
    return parts_for(vault_root, canonical, pages)


PARTS_UNCHECKED = "the captions and comments of this video could not be checked just now; ask again for this reply to see them"


def with_parts(reply: dict[str, Any], address: str, read: Callable[[], dict[str, Any] | None]) -> dict[str, Any]:
    """`reply` with the `parts` that `read` finds for the video at `address`; unchanged when that is no video.

    The one way to add the parts to a save, a lookup or a page read. The reply stands without them, so a state that cannot
    be read shows as `parts_unchecked` and never fails a save that is stored or a page that is there.
    """
    if not names_video(address):
        return reply
    try:
        found = read()
    except Exception:  # noqa: BLE001 - see above
        log.warning("the parts of a saved video could not be read", exc_info=True)
        found = None
    return {**reply, "parts": found} if found is not None else {**reply, "parts_unchecked": PARTS_UNCHECKED}


def wants_comments(found: Mapping[str, Any]) -> bool:
    """Whether a save of a video that is already stored asks for its comments: they failed, were never fetched or wait.

    A job that waits is asked for too, because an open record does not show whether its job still runs.
    `Acquirer.open_comments` leaves a job that runs as it is, and starts one that stopped.
    """
    return found["comments"]["state"] in (FAILED, NOT_FETCHED, PENDING)

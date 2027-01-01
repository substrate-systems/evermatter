"""The `media-text` route's parent side: start the resolver child, bound it, and check what it returns.

The serving process never imports yt-dlp. For each read it starts `evermatter.link_resolver_child` in a process of its
own, writes the checked address, item id and limits to its input, and reads one JSON answer from a file in the job's scratch
folder. Everything in the answer came from a website, so each value is checked here for type, bound and form before
anything files it, and a value that fails its check is left out or the whole read fails as `malformed`.
"""

from __future__ import annotations

import datetime as dt
import importlib.util
import json
import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import link_providers, link_resolver_child, link_values, semantic_segments
from .link_record import description_block

TEXT_TIMEOUT_SECONDS = 60
COMMENTS_TIMEOUT_SECONDS = 600
#: The comments of one thread that a read keeps, most relevant first, and a reply count the file states.
MAX_REPLIES_PER_THREAD = 5
_ANSWER_FILE = "answer.json"
#: A listing holds short fields of at most `link_resolver_child.MAX_LISTED` entries.
_MAX_LISTING_BYTES = 1024**2
_POLL_SECONDS = 0.2
# The system and proxy settings an HTTPS request to the site needs. Nothing else of the service's environment reaches
# the child: no key, vault path or setting of the service. A proxy address may hold its own login, which the request needs.
# nosemgrep: ep-word-set -- the closed set of environment names the child may inherit, not vocabulary.
_INHERITED = (
    "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE", "SYSTEMROOT", "LANG", "LC_ALL",
    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "all_proxy", "no_proxy",
)
#: The comments that a read asks for when the owner set no limit: what one read brings well inside its time limit.
DEFAULT_MAX_COMMENTS = 1_000
_MAX_COMMENTS_READ = 100_000
#: A description over this is a site's hostile or broken value, not a video's: it is left out like any value that fails its check.
_MAX_DESCRIPTION_CHARS = 20_000
#: What a reply gives of a description; the Source holds the rest.
REPLY_DESCRIPTION_CHARS = 2_000


class ReadFailed(Exception):
    """A read that gave no answer. `cause` is one of `link_resolver_child.CAUSES`, `timeout` or `stopped`."""

    def __init__(self, cause: str, message: str = "") -> None:
        super().__init__(message or cause)
        self.cause = cause
        self.message = message or cause


@dataclass(frozen=True, slots=True)
class Details:
    """What the site states about the video. A value that failed its check is None."""

    title: str | None = None
    uploader: str | None = None
    published: str | None = None
    description: str | None = None
    duration: int | None = None
    availability: str | None = None
    chapters: tuple[tuple[int, str], ...] = ()
    comment_count: int | None = None

    @property
    def public(self) -> bool:
        """Whether the site shows the video to everyone. A site that states nothing counts as not public."""
        return self.availability == "public"


@dataclass(frozen=True, slots=True)
class Captions:
    """The caption track that the child chose, as timed lines."""

    kind: str
    language: str | None
    match: str
    text: str


@dataclass(frozen=True, slots=True)
class TextRead:
    details: Details
    captions: Captions | None = None
    #: The site refused to give the video in this read. The details are still what it stated.
    withheld: bool = False


@dataclass(frozen=True, slots=True)
class CommentsRead:
    """The bounded comments and whether every pass of the read explicitly reported that the item is public."""

    comments: list[dict[str, Any]] = field(default_factory=list)
    public: bool = False


def child_command() -> list[str]:
    """The argv that starts the child. A test replaces it with a script that speaks the same protocol."""
    return [sys.executable, "-I", "-m", "evermatter.link_resolver_child"]


def installed() -> bool:
    """True when the resolver is installed in this environment, found without importing it."""
    return importlib.util.find_spec("yt_dlp") is not None


def child_environment(scratch: Path) -> dict[str, str]:
    """The child's whole environment: the network settings it needs, and every folder it may use inside `scratch`."""
    home = str(scratch)
    environment = {name: os.environ[name] for name in _INHERITED if name in os.environ}
    environment.update(
        HOME=home, USERPROFILE=home, XDG_CONFIG_HOME=home, XDG_CACHE_HOME=home, XDG_DATA_HOME=home,
        XDG_STATE_HOME=home, TMPDIR=home, TEMP=home, TMP=home, YTDLP_NO_PLUGINS="1", PYTHONDONTWRITEBYTECODE="1",
    )
    return environment


def read_text(
    row: link_providers.ProviderRow, address: str, *, scratch: Path, stop: threading.Event, timeout: float | None = None,
) -> TextRead:
    """The video's details and chosen captions. Raises ReadFailed."""
    answer = _ask(row, address, "text", scratch, stop, TEXT_TIMEOUT_SECONDS if timeout is None else timeout, {})
    captions = answer.get("captions")
    return TextRead(
        _details(answer.get("details")), None if captions is None else _captions(captions), withheld=answer.get("withheld") is True)


def read_comments(
    row: link_providers.ProviderRow, address: str, *, scratch: Path, stop: threading.Event, max_comments: int,
    orders: Sequence[str] = (link_resolver_child.TOP,),
) -> CommentsRead:
    """The video's comments, one pass for each of `orders`, until `max_comments` are there. Raises ReadFailed.

    All passes share one time limit, and a pass that fails fails the read. A comment that two passes bring counts
    once, where it first came. Each pass asks for the whole limit, because what it repeats does not count.
    """
    deadline = time.monotonic() + COMMENTS_TIMEOUT_SECONDS
    comments: list[dict[str, Any]] = []
    seen: set[str] = set()
    public = True
    for order in orders:
        if len(comments) >= max_comments:
            break
        request = {"max_comments": max_comments, "max_replies": MAX_REPLIES_PER_THREAD, "comment_sort": order}
        answer = _ask(row, address, "comments", scratch, stop, max(0.0, deadline - time.monotonic()), request)
        listed = answer.get("comments")
        if not isinstance(listed, list) or any(not isinstance(comment, dict) for comment in listed):
            raise ReadFailed("malformed", "the comments are not a list of objects")
        public = public and answer.get("availability") == "public"
        for comment in listed[:_MAX_COMMENTS_READ]:
            name = comment.get("id")
            if isinstance(name, str):
                if name in seen:
                    continue
                seen.add(name)
            comments.append(comment)
    return CommentsRead(comments, public=public)


def _ask(
    row: link_providers.ProviderRow, address: str, step: str, scratch: Path, stop: threading.Event, timeout: float,
    limits: dict[str, Any],
) -> dict[str, Any]:
    if not installed():
        raise ReadFailed("not_installed", "yt-dlp is not installed in the service's environment")
    item = link_providers.canonical_address(row, address)
    if item is None or item.address != address:
        raise ReadFailed("malformed", "the resolver requires the item's checked canonical address")
    request = {"step": step, "address": item.address, "item_id": item.item_id, "extractor": row.resolver, "hosts": list(row.hosts),
               "max_bytes": row.max_bytes, **limits}
    return _run(request, scratch, stop, timeout)


def read_listing(
    row: link_providers.ProviderRow, kind: str, *, limit: int, scratch: Path, stop: threading.Event, timeout: float,
    query: str | None = None, channel: str | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """One listing of the row's site: what the page states about itself, and its entries, unchecked. Raises ReadFailed."""
    if not installed():
        raise ReadFailed("not_installed", "yt-dlp is not installed in the service's environment")
    assert row.search is not None
    page = row.search.page(kind)
    answer = _run(
        {"step": "search", "kind": kind, "address": page.address, "extractor": page.extractor, "hosts": list(row.hosts),
         "limit": min(limit, row.search.page_bound), "query": query, "channel": channel, "max_bytes": _MAX_LISTING_BYTES},
        scratch, stop, timeout)
    stated, entries = answer.get("page"), answer.get("entries")
    if not isinstance(stated, dict) or not isinstance(entries, list) or any(not isinstance(entry, dict) for entry in entries):
        raise ReadFailed("malformed", "the listing is not in the agreed shape")
    return stated, entries


def _run(request: dict[str, Any], scratch: Path, stop: threading.Event, timeout: float) -> dict[str, Any]:
    scratch.mkdir(parents=True, exist_ok=True)
    answer_path = scratch / _ANSWER_FILE
    answer_path.unlink(missing_ok=True)
    process = subprocess.Popen(  # noqa: S603 - argv is this package's own module; nothing of the link reaches it
        [*child_command(), str(answer_path)], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, cwd=scratch, env=child_environment(scratch), **_own_group(),
    )
    try:
        _send(process, request)
        _wait(process, stop, time.monotonic() + timeout)
    finally:
        _kill(process)
    return _answer(answer_path, request["max_bytes"])


def _own_group() -> dict[str, Any]:
    """Start the child as the leader of its own process group, so killing the group ends what it started."""
    return {} if os.name == "nt" else {"start_new_session": True}


def _send(process: subprocess.Popen, request: dict[str, Any]) -> None:
    stdin = process.stdin
    if stdin is None:  # pragma: no cover - the child is always started with a pipe
        return
    try:
        stdin.write(json.dumps(request).encode("utf-8"))
        stdin.close()
    except OSError:
        pass  # a child that already exited gives its reason through its answer, or through none


def _wait(process: subprocess.Popen, stop: threading.Event, deadline: float) -> None:
    while True:
        try:
            process.wait(timeout=_POLL_SECONDS)
            return
        except subprocess.TimeoutExpired:
            pass
        if stop.is_set():
            raise ReadFailed("stopped", "the service stopped during the read")
        if time.monotonic() >= deadline:
            raise ReadFailed("timeout", "the read did not finish in its time limit")


def _kill(process: subprocess.Popen) -> None:
    """End a child that still runs, and everything it started. A child that exited needs nothing: its group id may be reused."""
    if process.poll() is None:
        if os.name == "nt":  # pragma: no cover - the service's Windows install; the group kill below is POSIX
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(process.pid)], check=False, capture_output=True)
        else:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:  # pragma: no cover - a killed process that stays is a system fault
        pass


def _answer(path: Path, max_bytes: int) -> dict[str, Any]:
    try:
        size = path.stat().st_size
    except OSError:
        raise ReadFailed("malformed", "the resolver gave no answer") from None
    if size > max_bytes:
        raise ReadFailed("malformed", "the answer is over its size limit")
    try:
        answer = json.loads(path.read_bytes())
    except (OSError, ValueError, RecursionError):  # deep nesting ends in the last one
        raise ReadFailed("malformed", "the answer is not JSON") from None
    if not isinstance(answer, dict) or not isinstance(answer.get("ok"), bool):
        raise ReadFailed("malformed", "the answer has no outcome")
    if not answer["ok"]:
        cause = answer.get("cause")
        message = answer.get("message")
        raise ReadFailed(
            cause if cause in link_resolver_child.CAUSES else "malformed",
            link_resolver_child.scrub(message) if isinstance(message, str) else "",
        )
    return answer


# --- checks on what the site said -----------------------------------------------------------------------------------


def _whole(value: object, high: int) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= high else None


def _date(value: object) -> str | None:
    try:
        return value if isinstance(value, str) and dt.date.fromisoformat(value).isoformat() == value else None
    except ValueError:
        return None


def _details(raw: object) -> Details:
    if not isinstance(raw, dict):
        raise ReadFailed("malformed", "the answer holds no details")
    chapters = []
    for chapter in raw.get("chapters") if isinstance(raw.get("chapters"), list) else []:
        if isinstance(chapter, dict) and (start := link_values.seconds(chapter.get("start"))) is not None:
            if title := link_values.line(chapter.get("title"), link_values.MAX_CHAPTER_CHARS):
                chapters.append((start, title))
    description = raw.get("description")
    return Details(
        title=link_values.line(raw.get("title")), uploader=link_values.line(raw.get("uploader")), published=_date(raw.get("published")),
        description=description if isinstance(description, str) and description.strip()
        and len(description) <= _MAX_DESCRIPTION_CHARS else None,
        duration=link_values.seconds(raw.get("duration")), availability=link_values.line(raw.get("availability"), 32),
        chapters=tuple(chapters[:link_values.MAX_CHAPTERS]), comment_count=_whole(raw.get("comment_count"), 2**40),
    )


def _captions(raw: object) -> Captions:
    if not isinstance(raw, dict):
        raise ReadFailed("malformed", "the captions are not an object")
    language = raw.get("language")
    text = raw.get("text")
    valid = (
        raw.get("kind") in (link_resolver_child.UPLOADER, link_resolver_child.AUTOMATIC)
        and raw.get("match") in (
            link_resolver_child.VIDEO_LANGUAGE, link_resolver_child.OTHER_LANGUAGE, link_resolver_child.LANGUAGE_UNKNOWN)
        and (language is None or link_resolver_child.language_code(language) == language)
        and isinstance(text, str) and text.strip()
    )
    if not valid:
        raise ReadFailed("malformed", "the captions are not in the agreed shape")
    return Captions(raw["kind"], language, raw["match"], text)


# --- what the service files -----------------------------------------------------------------------------------------


# The reason that a reply gives for each cause, by the closed causes of `ReadFailed`. None says what the site did: a
# cause the service cannot tell apart from a bot check, a removed video or a private one is never named as one.
# nosemgrep: ep-word-dict -- the closed causes of a read, not a vocabulary.
_REASONS = {
    "rate_limited": "the video site is limiting requests now",
    "server_error": "the video site answered with a server error",
    "no_network": "this service could not reach the video site",
    "timeout": "the read did not finish in its time limit",
    "extractor": "this service could not get the video now",
    "not_installed": "the video reader is not installed on this service",
    "malformed": "the video reader gave an answer that the service could not use",
    "stopped": "the service was stopping",
}


def reason_for(failure: ReadFailed) -> str:
    """The sentence a reply gives for a failed read. The reader's own message goes to diagnostics only."""
    return _REASONS[failure.cause]


def clock(seconds: int) -> str:
    return semantic_segments.format_ts(seconds)


def caption_filename(item_id: str) -> str:
    """The service-owned original name for a caption document."""
    return f"captions-{item_id}.txt"


def captions_document(address: str, captions: Captions, details: Details, read_on: dt.date) -> str:
    """The text document of a video's captions: a header the service writes, then the timed lines.

    The same text is stored as the original and supplied as the Source's text, so what is indexed is what is kept.
    """
    whose = (
        "the uploader's own captions" if captions.kind == link_resolver_child.UPLOADER
        else "automatic captions made by the site, which may hold mistakes"
    )
    if captions.language is None:
        language = "not stated"
    elif captions.match == link_resolver_child.VIDEO_LANGUAGE:
        language = f"{captions.language} (the language of the video)"
    elif captions.match == link_resolver_child.OTHER_LANGUAGE:
        language = f"{captions.language} (not the language of the video)"
    else:
        language = f"{captions.language} (the language of the video is not stated)"
    lines = [address, f"Captions: {whose}.", f"Language: {language}.", f"Read on {read_on.isoformat()}."]
    if details.duration is not None:
        lines.append(f"Duration: {clock(details.duration)}.")
    if details.chapters:
        lines.append("Chapters:")
        lines += [f"{clock(start)} {title}" for start, title in details.chapters]
    return "\n".join(lines) + "\n\n" + captions.text.rstrip("\n") + "\n"


def details_document(address: str, details: Details, read_on: dt.date) -> str:
    """The body of a video without captions: what the site states, so a later reader still has the facts."""
    lines = [address, f"Read on {read_on.isoformat()}.", "No captions could be read for this video."]
    for label, value in (("Uploader", details.uploader), ("Published", details.published),
                         ("Duration", None if details.duration is None else clock(details.duration))):
        if value:
            lines.append(f"{label}: {value}.")
    if details.chapters:
        lines.append("Chapters:")
        lines += [f"{clock(start)} {title}" for start, title in details.chapters]
    if quoted := description_block({"description": details.description or ""}):
        lines += ["", quoted]
    return "\n".join(lines) + "\n"


def reply_details(details: Details) -> dict[str, Any]:
    """What a reply tells the agent of a video whose Source may keep only the address."""
    shown = {"title": details.title, "uploader": details.uploader, "published": details.published,
             "duration": None if details.duration is None else clock(details.duration)}
    reply: dict[str, Any] = {key: value for key, value in shown.items() if value}
    if details.description:
        reply["description"] = details.description
        if len(details.description) > REPLY_DESCRIPTION_CHARS:
            from .preserve import cut_between_words

            reply["description"] = cut_between_words(details.description, REPLY_DESCRIPTION_CHARS)
            reply["description_cut"] = True
    return reply


def link_record(
    row: link_providers.ProviderRow, item_id: str, address: str, details: Details, notes: list[str],
) -> dict[str, str]:
    """The link record of a video: its provenance, and each detail that the record accepts.

    The record refuses a value as a whole. A site's value is hostile text, so each one is tried alone and the one
    that fails is left out and named in `notes`, which keeps the other values and the save.
    """
    from . import link_record as record_module

    base = {"provider": row.resolver, "provider_id": item_id, "url": address}
    record = dict(base)
    for key, value in (("published", details.published), ("uploader", details.uploader),
                       ("title", details.title), ("description", details.description)):
        if not value:
            continue
        try:
            record_module.validate({**base, key: value})
        except ValueError:
            notes.append(f"the video's {key} was left out because the link record does not accept it")
        else:
            record[key] = value
    return record_module.validate(record)

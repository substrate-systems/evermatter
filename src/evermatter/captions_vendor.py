"""The artifact broker's captions-vendor route (`transcribe-youtube-links-on-cloud` D5): its own pool, its
enabled-cell list, its daily credit cap and the vendor adapter set.

A `captions-vendor` host row sends an admitted `acquire` request here instead of to the origin fetch. The
adapter asks the vendor for the item's existing captions only: every request carries `mode=native`, because
the API's default mode falls back to speech recognition, which downloads audio the route must never touch.
The vendor's key reaches no reply, log line, metric label or exception message.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import http.client
import json
import logging
import os
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlencode

from . import client_artifacts as artifacts

log = logging.getLogger(__name__)

VENDOR_ENV = "EVERMATTER_CAPTIONS_VENDOR"
VENDOR_KEY_ENV = "EVERMATTER_CAPTIONS_VENDOR_KEY"
VENDOR_URL_ENV = "EVERMATTER_CAPTIONS_VENDOR_URL"
CELLS_FILE_ENV = "EVERMATTER_CAPTIONS_CELLS_FILE"
SLOTS_ENV = "EVERMATTER_ARTIFACT_BROKER_CAPTIONS_SLOTS"
DAILY_CAP_ENV = "EVERMATTER_ARTIFACT_BROKER_CAPTIONS_DAILY_CAP"
REQUEST_CREDITS_ENV = "EVERMATTER_ARTIFACT_BROKER_CAPTIONS_REQUEST_CREDITS"

DEFAULT_SLOTS = 4
DEFAULT_DAILY_CAP = 100
DEFAULT_REQUEST_CREDITS = 1
#: The broker calls the vendor over HTTPS only; a test points the adapter at a local origin.
VENDOR_PORTS = frozenset({443})
#: The adapters the chart may pick. A new vendor is a new adapter plus a chart value, never a pack change.
# nosemgrep: ep-word-set -- the closed set of vendor adapters the code implements, not vocabulary.
ADAPTERS = frozenset({"supadata", "searchapi"})

#: The closed answers an adapter maps every vendor reply to; the broker maps each to a response.
# nosemgrep: ep-word-set -- closed adapter answer kinds, not vocabulary.
CAPTIONS, NO_CAPTIONS, GONE, RESTRICTED, UNAVAILABLE, TIMED_OUT, QUOTA_SPENT = (
    "captions", "no_captions", "gone", "restricted", "unavailable", "timed_out", "quota_spent")
ANSWERS = frozenset({CAPTIONS, NO_CAPTIONS, GONE, RESTRICTED, UNAVAILABLE, TIMED_OUT, QUOTA_SPENT})
#: Backoff between retries and polls, clipped to the grant window.
_RETRY_WAITS = (1.0, 4.0)
_POLL_START, _POLL_MAX = 1.0, 10.0


@dataclass(frozen=True, slots=True)
class VendorReply:
    """The vendor-neutral answer of one captions call: `answer` names the closed `ANSWERS` set."""

    answer: str
    #: For `captions`: {segments: [{text, offset, duration} in milliseconds], language, available_languages,
    #: retrieved_via}. The cell's provenance header and timed lines come from it.
    document: dict | None = None
    retry_after_seconds: int | None = None


class EnabledCells:
    """The mounted file of cell IDs the broker serves captions for, re-read when it changes.

    The file lists one cell id per line, with blanks and `#` comments. A missing file is an empty list: the
    shipped default serves no cell. Each request stats the file and re-reads it when its mtime moved, so a
    mounted ConfigMap update takes effect without a restart.
    """

    def __init__(self, path: str) -> None:
        self.path = path
        self._mtime: float | None = None
        self._cells: frozenset[str] = frozenset()
        self._load()

    def _load(self) -> None:
        try:
            text = Path(self.path).read_text(encoding="utf-8")
            self._mtime = os.stat(self.path).st_mtime
        except OSError:
            self._cells, self._mtime = frozenset(), None
            return
        self._cells = frozenset(
            line for line in (part.strip() for part in text.splitlines()) if line and not line.startswith("#"))

    def enabled(self, cell: str) -> bool:
        if not self.path:
            return False
        try:
            mtime = os.stat(self.path).st_mtime
        except OSError:
            mtime = None
        if mtime != self._mtime:
            self._load()
        return cell in self._cells


class DailyCap:
    """The day's vendor spend, counted per request at the worst-case cost, in memory, dated UTC.

    A restart resets the count, which errs on the safe side of the vendor's bill: the monthly quota, not this
    counter, is the hard bound.
    """

    def __init__(self, cap: int, cost: int, *, now: Callable[[], dt.datetime] | None = None) -> None:
        self.cap, self.cost = cap, cost
        self._now = now or (lambda: dt.datetime.now(dt.UTC))
        self._day = self._now().date()
        self.spent = 0
        self._lock = threading.Lock()

    def spend(self) -> bool:
        """Charge one vendor request at the worst-case cost; False when the day is already at the cap."""
        with self._lock:
            today = self._now().date()
            if today != self._day:
                self._day, self.spent = today, 0
            if self.spent + self.cost > self.cap:
                return False
            self.spent += self.cost
            return True

    def retry_seconds(self) -> int:
        """The wait the cap's retry hint names: to the next 00:00 UTC."""
        midnight = dt.datetime.combine(self._now().date() + dt.timedelta(days=1), dt.time(), tzinfo=dt.UTC)
        return max(1, int((midnight - self._now()).total_seconds()))


class _VendorTransport:
    """One vendor's pinned HTTPS GET and its bounded retry; an adapter adds its request and answer mapping."""

    name = ""
    BASE_URL = ""
    #: Attempts after the first on a 429, a 5xx or a dead connection; the design's bound is two.
    RETRIES = 2
    TIMEOUT = 20.0
    #: A vendor `Retry-After` longer than this is not honored; the bounded backoff is.
    MAX_RETRY_AFTER = 30

    def __init__(self, key: str, *, base_url: str | None = None, timeout: float | None = None) -> None:
        self.key = key
        self.base_url = (base_url or self.BASE_URL).rstrip("/")
        self.timeout = timeout or self.TIMEOUT

    def _call(
        self, path: str, *, deadline: float, spend: Callable[[], None], stop: threading.Event, max_bytes: int,
    ) -> tuple[int, Mapping[str, str], bytes]:
        """One request and its bounded retries on a 429, a 5xx or a dead connection. Status 0: no answer in time."""
        last: tuple[int, Mapping[str, str], bytes] = (0, {}, b"")
        retry_after: int | None = None
        for attempt in range(self.RETRIES + 1):
            if attempt:
                wait = retry_after if retry_after is not None and retry_after <= self.MAX_RETRY_AFTER \
                    else _RETRY_WAITS[attempt - 1]
                remaining = deadline - time.time()
                if remaining <= 0 or stop.wait(min(wait, remaining)):
                    return (0, {}, b"")
            spend()
            try:
                last = self._request(path, deadline=deadline, max_bytes=max_bytes)
            except artifacts.SafeFetchError:
                last = (0, {}, b"")
            status, headers = last[0], last[1]
            if (status != 0 and status != 429 and status < 500) or attempt == self.RETRIES:
                return last
            retry_after = _retry_after(headers)
        return last

    def _request(self, path: str, *, deadline: float, max_bytes: int) -> tuple[int, Mapping[str, str], bytes]:
        """One HTTPS GET to the vendor on a pinned address, its answer body bounded by `max_bytes`."""
        parts = artifacts.validate_download_url(self.base_url + path)
        port = parts.port or 443
        if port not in VENDOR_PORTS:
            raise artifacts.SafeFetchError("SAFE_FETCH_FAILED", "download destination is not public", cause="not_public")
        # `resolve_public_addresses` bounds its resolver on the monotonic clock; the window's deadline is epoch.
        monotonic_deadline = time.monotonic() + max(0.0, deadline - time.time())
        addresses = artifacts.resolve_public_addresses(parts.hostname, port, deadline=monotonic_deadline)  # noqa: SLF001
        timeout = max(1.0, min(self.timeout, deadline - time.time()))
        error: artifacts.SafeFetchError | None = None
        for address in addresses:
            connection: artifacts._PinnedHTTPSConnection | None = None  # noqa: SLF001
            try:
                connection = artifacts._PinnedHTTPSConnection(  # noqa: SLF001
                    address, port, server_hostname=parts.hostname, timeout=timeout)
                target = (parts.path or "/") + ("?" + parts.query if parts.query else "")
                connection.putrequest("GET", target, skip_host=True, skip_accept_encoding=True)
                connection.putheader("Host", parts.netloc)
                connection.putheader("Accept-Encoding", "identity")
                # The key goes in this header and nowhere else: no reply, log, metric or exception carries it.
                connection.putheader(*self._auth_header())
                connection.endheaders()
                response = connection.getresponse()
                headers = {key.lower(): value for key, value in response.getheaders()}
                body = response.read(max_bytes + 1)
                if len(body) > max_bytes:
                    return 0, headers, b""
                return response.status, headers, body
            except (OSError, http.client.HTTPException) as cause_error:
                cause = artifacts._cause_of(cause_error) or "reset"  # noqa: SLF001
                error = artifacts.SafeFetchError(
                    "SAFE_FETCH_FAILED", "the captions service could not be reached", cause=cause)
            finally:
                if connection is not None:
                    connection.close()
        raise error if error is not None else artifacts.SafeFetchError(
            "SAFE_FETCH_FAILED", "the captions service could not be reached", cause="dns")

    def _auth_header(self) -> tuple[str, str]:
        raise NotImplementedError


class Supadata(_VendorTransport):
    """The Supadata transcript API, asked for a video's own captions only (`mode=native` on every request)."""

    name = "Supadata"
    BASE_URL = "https://api.supadata.ai"

    def fetch(
        self, canonical_url: str, *, deadline: float, spend: Callable[[], None], stop: threading.Event,
        max_bytes: int,
    ) -> VendorReply:
        """The item's captions or the vendor's mapped answer, inside `deadline` (epoch seconds).

        `spend` charges one vendor request at the day's worst-case cost and raises when the cap is reached.
        """
        path = "/v1/transcript?" + urlencode({"url": canonical_url, "mode": "native"})
        status, headers, body = self._call(path, deadline=deadline, spend=spend, stop=stop, max_bytes=max_bytes)
        if status == 202:
            job = _json_object(body).get("jobId")
            return self._poll(job, deadline=deadline, spend=spend, stop=stop, max_bytes=max_bytes) \
                if isinstance(job, str) and job else VendorReply(UNAVAILABLE)
        return self._answer(status, headers, body)

    def _poll(
        self, job: str, *, deadline: float, spend: Callable[[], None], stop: threading.Event, max_bytes: int,
    ) -> VendorReply:
        """A vendor job polled with backoff inside the window; a job not done by then is `timed_out`."""
        path = f"/v1/transcript/{job}?" + urlencode({"mode": "native"})
        wait = _POLL_START
        while True:
            remaining = deadline - time.time()
            if remaining <= 0 or stop.wait(min(wait, remaining)):
                return VendorReply(TIMED_OUT)
            status, _headers, body = self._call(path, deadline=deadline, spend=spend, stop=stop, max_bytes=max_bytes)
            doc = _json_object(body)
            state = doc.get("status")
            if status != 0 and state != "queued" and state != "active":
                if state == "completed" or isinstance(doc.get("content"), list):
                    return self._completed(doc)
                if state == "failed":
                    return VendorReply(UNAVAILABLE)
                return self._answer(status, _headers, body)
            wait = min(wait * 2, _POLL_MAX)

    def _auth_header(self) -> tuple[str, str]:
        return "x-api-key", self.key

    def _answer(self, status: int, headers: Mapping[str, str], body: bytes) -> VendorReply:
        """The vendor's non-job answer mapped to the closed set."""
        if self._quota_spent(status, body):
            # Checked before the success path: a spent plan reports its error at any status.
            return VendorReply(QUOTA_SPENT)
        if status == 200:
            return self._completed(_json_object(body))
        if status == 206:
            return VendorReply(NO_CAPTIONS)
        if status == 404:
            return VendorReply(GONE)
        if status == 403:
            return VendorReply(RESTRICTED)
        return VendorReply(UNAVAILABLE, retry_after_seconds=_retry_after(headers))

    @staticmethod
    def _quota_spent(status: int, body: bytes) -> bool:
        # The documented spent-quota shape; the reliability check (task 0.2) confirms it against a live plan.
        doc = _json_object(body)
        return status == 402 or doc.get("code") == "limit-exceeded" or doc.get("error") == "limit-exceeded"

    def _completed(self, doc: Mapping[str, object]) -> VendorReply:
        """The vendor's transcript as the vendor-neutral document, or `no_captions` when it holds nothing timed."""
        result = doc.get("result") if isinstance(doc.get("result"), dict) else doc
        content = result.get("content") if isinstance(result, dict) else None
        if isinstance(result, dict) and result.get("source", "native") != "native":
            # `mode=native` still returns a speech-recognition transcript (`source: "ai"`) for some videos with no
            # captions; that text is not the video's own captions and never reaches the cell.
            return VendorReply(NO_CAPTIONS)
        if not isinstance(content, list):
            return VendorReply(UNAVAILABLE)
        segments = []
        for item in content:
            if not isinstance(item, dict):
                continue
            text, offset, duration = item.get("text"), item.get("offset"), item.get("duration")
            if isinstance(text, str) and isinstance(offset, int | float) and isinstance(duration, int | float):
                segments.append({"text": text, "offset": offset, "duration": duration})
        if not segments:
            return VendorReply(NO_CAPTIONS)
        language = result.get("lang") if isinstance(result.get("lang"), str) else ""
        available = result.get("availableLangs")
        return VendorReply(CAPTIONS, {
            "segments": segments,
            "language": language,
            "available_languages": [item for item in available if isinstance(item, str)]
            if isinstance(available, list) else [],
            "retrieved_via": self.name,
        })


class SearchApi(_VendorTransport):
    """SearchApi.io's `youtube_transcripts` engine: YouTube's own caption tracks, never a generated transcript.

    It answers every video without a track, a removed video and a live stream alike,
    with HTTP 200 and an `error` string, so all three map to `no_captions`.
    """

    name = "SearchApi"
    BASE_URL = "https://www.searchapi.io"

    def fetch(
        self, canonical_url: str, *, deadline: float, spend: Callable[[], None], stop: threading.Event,
        max_bytes: int,
    ) -> VendorReply:
        # `only_available` takes the video's first track; without it the engine refuses a video with no English one.
        path = "/api/v1/search?" + urlencode(
            {"engine": "youtube_transcripts", "video_id": canonical_url, "only_available": "true"})
        status, headers, body = self._call(path, deadline=deadline, spend=spend, stop=stop, max_bytes=max_bytes)
        if status != 200:
            return VendorReply(UNAVAILABLE, retry_after_seconds=_retry_after(headers))
        doc = _json_object(body)
        segments = []
        for item in doc.get("transcripts") or []:
            if not isinstance(item, dict):
                continue
            text, start, duration = item.get("text"), item.get("start"), item.get("duration")
            if isinstance(text, str) and isinstance(start, int | float) and isinstance(duration, int | float):
                # The engine reports seconds; the vendor-neutral document carries milliseconds.
                segments.append({"text": text, "offset": round(start * 1000), "duration": round(duration * 1000)})
        if not segments:
            return VendorReply(NO_CAPTIONS)
        params = doc.get("search_parameters") if isinstance(doc.get("search_parameters"), dict) else {}
        available = doc.get("available_languages") if isinstance(doc.get("available_languages"), list) else []
        return VendorReply(CAPTIONS, {
            "segments": segments,
            "language": params.get("lang") if isinstance(params.get("lang"), str) else "",
            "available_languages": [item["lang"] for item in available
                                    if isinstance(item, dict) and isinstance(item.get("lang"), str)],
            "retrieved_via": self.name,
        })

    def _auth_header(self) -> tuple[str, str]:
        return "Authorization", f"Bearer {self.key}"


def _setting(name: str, default: int) -> int:
    value = os.environ.get(name, "").strip()
    return int(value) if value.isascii() and value.isdigit() and int(value) > 0 else default


class Captions:
    """The captions route's own state: the enabled-cell list, the day's cap and the chosen adapter.

    Built from the environment at broker start. With no vendor key configured the adapter is absent: the
    shipped default serves no cell anyway, because the enabled list starts empty.
    """

    def __init__(
        self, *, cells_file: str, adapter: Supadata | SearchApi | None, daily_cap: int, request_credits: int,
        now: Callable[[], dt.datetime] | None = None,
    ) -> None:
        self.cells = EnabledCells(cells_file)
        self.adapter = adapter
        self.cap = DailyCap(daily_cap, request_credits, now=now)
        #: Set once a vendor answer says the plan's allowance is spent; the metrics gauge reports it.
        self.quota_spent = False

    @classmethod
    def from_env(cls) -> Captions:
        vendor = os.environ.get(VENDOR_ENV, "").strip() or "supadata"
        if vendor not in ADAPTERS:
            raise ValueError(f"{VENDOR_ENV} does not name a shipped adapter")
        key = os.environ.get(VENDOR_KEY_ENV, "").strip()
        base_url = os.environ.get(VENDOR_URL_ENV, "").strip() or None
        return cls(
            cells_file=os.environ.get(CELLS_FILE_ENV, "").strip(),
            adapter=(SearchApi if vendor == "searchapi" else Supadata)(key, base_url=base_url) if key else None,
            daily_cap=_setting(DAILY_CAP_ENV, DEFAULT_DAILY_CAP),
            request_credits=_setting(REQUEST_CREDITS_ENV, DEFAULT_REQUEST_CREDITS),
        )


def _json_object(body: bytes) -> dict:
    try:
        doc = json.loads(body.decode("utf-8", errors="replace"))
    except (ValueError, UnicodeError):
        return {}
    return doc if isinstance(doc, dict) else {}


def _retry_after(headers: Mapping[str, str]) -> int | None:
    value = headers.get("retry-after", "").strip()
    return int(value) if value.isascii() and value.isdigit() else None


def staged_document(document: dict, scratch: Path, *, filename: str) -> artifacts.StagedArtifact:
    """The vendor-neutral document staged as the response body the cell holds."""
    body = json.dumps(document, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    path = scratch / filename
    path.write_bytes(body)
    return artifacts.StagedArtifact(
        "captions", path, len(body), hashlib.sha256(body).hexdigest(), "application/json", filename)

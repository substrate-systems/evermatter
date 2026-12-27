"""The lock extender's B2 client (lock-cloud-backups-against-deletion D2).

It lists the backup bucket's current versions, reads the bucket's default retention and extends one
version's compliance-mode lock. It never reads, writes, hides or deletes a file's content, and its key
holds no capability that could. Errors carry a status at most, never a body, header, URL or name, because
the extender's log is content-private.

The client is thread-safe once authorized: the extender calls `extend` from several threads.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Generator
from concurrent.futures import Executor
from dataclasses import dataclass
from datetime import datetime
from email.utils import parsedate_to_datetime
from typing import Any

import httpx

from .b2 import API_VERSION, AUTHORIZE_URL
from .b2_prefix_listing import InvalidPartition, parallel_current_pages

# B2's documented retry statuses: a request timeout, too many requests and service unavailable.
RETRYABLE_STATUSES = frozenset({408, 429, 503})
# 401 and 403 hit every call alike (a revoked key, a missing capability, a quota), so they end the run. Any
# other 4xx names one version, for example one that is gone, and skips only that version.
SYSTEMIC_STATUSES = frozenset({401, 403})
MAX_ATTEMPTS = 5
BACKOFF_CAP_SECONDS = 30.0
# B2's documented retention period units: a protocol's closed set, not data. A year counts as its
# shortest length, so a bucket retention in years is never judged longer than it is.
_PERIOD_DAYS = {"days": 1, "years": 365}
# B2's documented file actions that carry no lock to judge: an unfinished large file, a hide marker and a
# folder placeholder. Only an `upload` has a lock.
_UNLOCKED_ACTIONS = frozenset({"start", "hide", "folder"})
# B2's two documented modes for a file with retention.
_LOCK_MODES = frozenset({"compliance", "governance"})


class ProviderError(Exception):
    """A call failed, or the provider's answer cannot be read. `status` is None for a transport failure."""

    def __init__(self, status: int | None) -> None:
        super().__init__(f"provider call failed (status {status})")
        self.status = status


class Refused(Exception):
    """The provider refused one version for good; the run goes on without it."""


class Malformed(Exception):
    """The provider answered, but not with what its documentation promises or what the key is meant to see."""


class Stopped(Exception):
    """The run stopped while a call waited to retry."""


@dataclass(frozen=True)
class CurrentVersion:
    """A listed current version and its lock. `mode` is None when it has none; `until_ms` is the lock's end."""

    name: str
    file_id: str
    mode: str | None
    until_ms: int | None


def _dig(value: Any, *names: str) -> Any:
    for name in names:
        value = value.get(name) if isinstance(value, dict) else None
    return value


def _http_date(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        moment = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    # A date with no zone cannot be placed on the clock.
    return moment if moment.tzinfo is not None else None


def _retry_after(response: httpx.Response) -> float:
    try:
        return max(0.0, float(response.headers.get("Retry-After", "0")))
    except ValueError:
        return 0.0


def _version(entry: Any) -> CurrentVersion | None:
    """One listed entry as a version, None for an entry that carries no lock. Raises Malformed otherwise."""
    if not (isinstance(entry, dict) and isinstance(entry.get("action"), str)):
        raise Malformed("file entry")
    if entry["action"] in _UNLOCKED_ACTIONS:
        return None
    name, file_id = entry.get("fileName"), entry.get("fileId")
    retention = entry.get("fileRetention")
    if entry["action"] != "upload" or not (isinstance(name, str) and isinstance(file_id, str) and file_id):
        raise Malformed("file entry")
    # B2 withholds the lock from a key that lacks readFileRetentions. A version whose lock cannot be read cannot
    # be judged due or not, so the listing is unusable.
    if _dig(retention, "isClientAuthorizedToRead") is not True:
        raise Malformed("lock withheld")
    value = retention.get("value")
    if not isinstance(value, dict) or "mode" not in value:
        raise Malformed("lock")
    # Backblaze's SDK simulator omits the deadline for an explicit null mode.
    mode, until = value["mode"], value.get("retainUntilTimestamp")
    if mode is None and until is None:
        return CurrentVersion(name, file_id, None, None)
    if isinstance(mode, str) and mode in _LOCK_MODES and type(until) is int and until >= 0:
        return CurrentVersion(name, file_id, mode, until)
    raise Malformed("lock")


class B2LockClient:
    def __init__(
        self,
        key_id: str,
        application_key: str,
        *,
        client: httpx.Client | None = None,
        wait: Callable[[float], bool] | None = None,
        backoff_seconds: float = 1.0,
    ) -> None:
        self._key_id = key_id
        self._application_key = application_key
        self._http = client or httpx.Client(timeout=30.0)
        # Waits between retries and returns True when the run stopped meanwhile, so a stop never sits out a backoff.
        self._wait = wait or threading.Event().wait
        self._backoff_seconds = backoff_seconds
        self._api_url = ""
        self._token = ""
        self._account_id = ""

    def _send(
        self, send: Callable[[], httpx.Response], *, stopped: Callable[[], bool] | None = None
    ) -> httpx.Response:
        """One call with bounded retries of a timeout, 429, 503 and 408. Every retried call is safe to repeat:
        a read, or an extension to the same date."""
        for attempt in range(MAX_ATTEMPTS):
            if stopped is not None and stopped():
                raise Stopped
            retry_after = 0.0
            try:
                response = send()
            except httpx.TimeoutException:
                status = None
            except httpx.HTTPError:
                raise ProviderError(None) from None
            else:
                status = response.status_code
                if status == 200:
                    return response
                if status not in RETRYABLE_STATUSES:
                    raise ProviderError(status)
                retry_after = _retry_after(response)
            if attempt + 1 == MAX_ATTEMPTS:
                raise ProviderError(status)
            if self._wait(min(max(retry_after, self._backoff_seconds * 2**attempt), BACKOFF_CAP_SECONDS)):
                raise Stopped
        raise AssertionError("unreachable")  # pragma: no cover

    def _post(
        self, endpoint: str, body: dict[str, Any], *, stopped: Callable[[], bool] | None = None
    ) -> dict[str, Any]:
        response = self._send(
            lambda: self._http.post(
                f"{self._api_url}/{API_VERSION}/{endpoint}", json=body, headers={"Authorization": self._token}
            ),
            stopped=stopped,
        )
        try:
            payload = response.json()
        except ValueError:
            raise ProviderError(response.status_code) from None
        if not isinstance(payload, dict):
            raise ProviderError(response.status_code)
        return payload

    def authorize(self) -> datetime | None:
        """Authorizes the key. Returns the provider's time from the response's Date header, or None when the
        header is missing or unreadable."""
        response = self._send(
            lambda: self._http.get(AUTHORIZE_URL, auth=(self._key_id, self._application_key))
        )
        try:
            payload = response.json()
        except ValueError:
            raise ProviderError(response.status_code) from None
        api_url = _dig(payload, "apiInfo", "storageApi", "apiUrl")
        token, account_id = _dig(payload, "authorizationToken"), _dig(payload, "accountId")
        if not (isinstance(api_url, str) and api_url.startswith("https://")
                and isinstance(token, str) and isinstance(account_id, str)):
            raise ProviderError(response.status_code)
        self._api_url, self._token, self._account_id = api_url.rstrip("/"), token, account_id
        return _http_date(response.headers.get("Date"))

    def default_retention_days(self, bucket_id: str) -> int | None:
        """The bucket's default retention in days, None when it has none. Raises Malformed when the provider
        withholds it or it does not parse: that is never "none"."""
        page = self._post("b2_list_buckets", {"accountId": self._account_id, "bucketId": bucket_id})
        buckets = page.get("buckets")
        entry = next((b for b in buckets if _dig(b, "bucketId") == bucket_id), None) if isinstance(buckets, list) else None
        lock = _dig(entry, "fileLockConfiguration")
        if _dig(lock, "isClientAuthorizedToRead") is not True:
            raise Malformed("retention withheld")
        retention = _dig(lock, "value", "defaultRetention")
        if retention == {"mode": None, "period": None}:
            return None
        duration, unit = _dig(retention, "period", "duration"), _dig(retention, "period", "unit")
        if type(duration) is not int or duration < 1 or unit not in _PERIOD_DAYS:
            raise Malformed("retention")
        return duration * _PERIOD_DAYS[unit]

    def _name_pages(
        self, bucket_id: str, page_size: int, prefix: str, delimiter: str | None,
        stopped: Callable[[], bool] | None,
    ) -> Generator[list[dict[str, Any]], None, None]:
        request: dict[str, Any] = {"bucketId": bucket_id, "maxFileCount": page_size}
        if prefix:
            request["prefix"] = prefix
        if delimiter is not None:
            request["delimiter"] = delimiter
        while True:
            payload = self._post("b2_list_file_names", request, stopped=stopped)
            entries = payload.get("files")
            if not isinstance(entries, list):
                raise Malformed("file page")
            if "nextFileName" not in payload:
                raise Malformed("file cursor")
            cursor = payload["nextFileName"]
            if cursor is not None and (not isinstance(cursor, str) or cursor <= request.get("startFileName", "")):
                raise Malformed("file cursor")
            yield entries
            if cursor is None:
                return
            request["startFileName"] = cursor

    def current_pages(
        self, bucket_id: str, page_size: int, *, stopped: Callable[[], bool] | None = None,
        pool: Executor, slots: int, order: Callable[[str], Any] | None = None,
    ) -> Generator[list[CurrentVersion], None, None]:
        """Current uploads over the whole bucket, one slot per prefix, in the caller's order of prefixes. A
        failed page leaves part of the bucket unchecked."""
        def list_names(prefix: str, delimiter: str | None) -> Generator[list[dict[str, Any]], None, None]:
            return self._name_pages(bucket_id, page_size, prefix, delimiter, stopped)

        pages = parallel_current_pages(list_names, pool, slots, order)
        try:
            for entries in pages:
                yield [version for version in map(_version, entries) if version is not None]
        except InvalidPartition as error:
            raise Malformed("file partition") from error
        finally:
            pages.close()

    def extend(
        self, name: str, file_id: str, until_ms: int, *, stopped: Callable[[], bool] | None = None
    ) -> None:
        """Sets the version's lock to compliance mode ending at `until_ms`. A retry sends the same body, so
        the provider sees the same date again. Raises Refused when it refuses this version for good,
        ProviderError for a failed call or a response that cannot confirm the update."""
        body = {
            "fileName": name,
            "fileId": file_id,
            "fileRetention": {"mode": "compliance", "retainUntilTimestamp": until_ms},
        }
        try:
            result = self._post("b2_update_file_retention", body, stopped=stopped)
        except ProviderError as error:
            if error.status is not None and 400 <= error.status < 500 and error.status not in (
                SYSTEMIC_STATUSES | RETRYABLE_STATUSES
            ):
                raise Refused from None
            raise
        retention = result.get("fileRetention")
        # Backblaze's SDK reads a flat value. The v4 documentation shows the authorized read envelope.
        if isinstance(retention, dict) and ("isClientAuthorizedToRead" in retention or "value" in retention):
            retention = retention.get("value") if retention.get("isClientAuthorizedToRead") is True else None
        if (result.get("fileName") != name or result.get("fileId") != file_id
                or _dig(retention, "mode") != "compliance"
                or type(until := _dig(retention, "retainUntilTimestamp")) is not int or until != until_ms):
            raise ProviderError(200)

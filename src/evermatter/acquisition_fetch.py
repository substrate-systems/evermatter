"""The fetch of one link from its origin, shared by the personal server's job and the Cloud artifact broker.

`link_acquisition` (the personal server) and `artifact_broker` (Cloud) both fetch a link through these functions, so the
`User-Agent`, the `robots.txt` and `tdmrep.json` reads, the redirect limits and the narrow retries cannot differ between
them. Every function raises `client_artifacts.SafeFetchError` with a closed `cause` (`acquisition_policy.classify` maps it).
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from . import acquisition_policy as policy
from . import client_artifacts as artifacts


def with_retries(call: Callable[[], Any], *, stop: threading.Event) -> Any:
    """Run `call`, repeating it after a reset or a short throttle, at most `MAX_RETRIES` times; any other failure ends it."""
    for attempt in range(policy.MAX_RETRIES + 1):
        try:
            return call()
        except artifacts.SafeFetchError as error:
            wait = policy.retryable(error)
            if wait is None or attempt == policy.MAX_RETRIES or stop.is_set():
                raise
            stop.wait(wait)
    raise AssertionError("unreachable")


def policy_file(
    url: str, scratch: Path, *, stop: threading.Event, allowed_ports: frozenset[int] | None = None
) -> tuple[int | None, bytes | None]:
    """A site-policy file's status and bytes. A 4xx or 5xx answer is a status; a failure to connect ends the fetch."""
    budget = artifacts.FetchBudget(max_file_bytes=policy.POLICY_FILE_BYTES, max_total_bytes=policy.POLICY_FILE_BYTES)
    try:
        staged = with_retries(lambda: artifacts.stage_direct_artifact(
            {"file_id": "policy", "download_url": url}, budget, directory=scratch, user_agent=policy.USER_AGENT,
            allowed_ports=allowed_ports, cancelled=stop, truncate=True), stop=stop)
    except artifacts.SafeFetchError as error:
        if error.cause == "status":
            return error.status, None
        if error.cause == "too_large":
            return None, None
        raise
    try:
        return 200, staged.path.read_bytes()
    finally:
        staged.path.unlink(missing_ok=True)


def site_policy(
    item_url: str, scratch: Path, *, stop: threading.Event, allowed_ports: frozenset[int] | None = None
) -> policy.Reservation | None:
    """Read the item's origin `robots.txt` and `tdmrep.json`, one request each, before the item itself.

    Raises `cause="robots"` when the site asks not to be fetched and `cause="robots_unavailable"` when its rules cannot be
    read; returns the reservation that `tdmrep.json` makes for the item's path, or None. What a reservation means is the
    caller's decision, because it depends on the deployment's column.
    """
    parts = urlsplit(item_url)
    origin = f"https://{parts.netloc}"
    status, body = policy_file(origin + "/robots.txt", scratch, stop=stop, allowed_ports=allowed_ports)
    verdict = policy.robots_allows(status, body, item_url)
    if verdict == "disallowed":
        raise artifacts.SafeFetchError("SAFE_FETCH_FAILED", policy.REASON_ROBOTS, cause="robots")
    if verdict == "unavailable":
        raise artifacts.SafeFetchError("SAFE_FETCH_FAILED", "robots.txt could not be read", cause="robots_unavailable")
    _status, tdm_body = policy_file(origin + "/.well-known/tdmrep.json", scratch, stop=stop, allowed_ports=allowed_ports)
    return policy.tdm_rule(tdm_body, parts.path or "/")


def final_site_policy(
    requested_url: str, final_url: str, scratch: Path, *, stop: threading.Event,
    allowed_ports: frozenset[int] | None = None,
) -> policy.Reservation | None:
    """The final origin's site policy, when a redirect moved the fetch to another origin.

    A fetch that stayed on its first origin already read that origin's `robots.txt` and `tdmrep.json` before the
    request; a cross-origin redirect reads the new origin's from the response gate, before a body byte is read.
    """
    if _origin(requested_url) == _origin(final_url):
        return None
    return site_policy(final_url, scratch, stop=stop, allowed_ports=allowed_ports)


def _origin(url: str) -> tuple[str, int | None]:
    parts = urlsplit(url)
    return (parts.hostname or "").lower(), parts.port


def fetch_item(
    url: str, scratch: Path, *, max_bytes: int, stop: threading.Event,
    gate: Callable[[artifacts.FetchResponse], int | None],
    hop_gate: Callable[[artifacts.FetchResponse], None] | None = None,
    allowed_ports: frozenset[int] | None = None,
) -> artifacts.StagedArtifact:
    """Fetch the item under the link rules. `gate` sees the final response before a body byte is read.

    `hop_gate` sees each redirect's target before it is requested, so a row's verdict can end the
    fetch on a hop's host, not only on the final one. Each attempt gets a fresh budget: the gate
    narrows it, and a repeat after a reset must not inherit the bytes read.
    """

    def attempt() -> artifacts.StagedArtifact:
        budget = artifacts.FetchBudget(
            max_file_bytes=max_bytes, max_total_bytes=1 << 40, min_bytes_per_second=artifacts.MIN_BYTES_PER_SECOND)
        return artifacts.stage_direct_artifact(
            {"file_id": "link", "download_url": url}, budget, directory=scratch, allowed_ports=allowed_ports,
            user_agent=policy.USER_AGENT, max_redirects=policy.AUDIO_REDIRECTS,
            final_redirect_limit=policy.redirect_limit, gate=gate, redirect_gate=hop_gate, cancelled=stop)

    return with_retries(attempt, stop=stop)

#!/usr/bin/env python3
"""Run content-free black-box checks without retaining URLs or response bodies."""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlsplit


class _Response(Protocol):
    status: int
    headers: Any

    def geturl(self) -> str: ...


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> None:
        return None


@dataclass(frozen=True)
class Observation:
    name: str
    ok: bool
    status_code: int | None
    duration_ms: int
    reason: str

    def as_dict(self) -> dict[str, str | int | bool | None]:
        return {
            "name": self.name,
            "ok": self.ok,
            "status_code": self.status_code,
            "duration_ms": self.duration_ms,
            "reason": self.reason,
        }


def _fetch(target: str, timeout_seconds: int) -> _Response:
    request = urllib.request.Request(
        target,
        method="GET",
        headers={"User-Agent": "exomem-hosted-blackbox/v1", "Accept": "application/json"},
    )
    opener = urllib.request.build_opener(_NoRedirect())
    return opener.open(request, timeout=timeout_seconds)  # noqa: S310


def _freshness_value(headers: Any, name: str) -> str | None:
    """The freshness header under either spelling; a conflicting pair reads empty."""
    # Mirrors src/evermatter/wire_headers.read for this one header family. The probe runs
    # from a bare checkout and must not depend on the package's layout, which the
    # package rename moves; delete this copy when writers flip and only x-evermatter-
    # names are read.
    legacy = name.lower()
    renamed = "x-evermatter-" + legacy[len("x-exomem-"):] if legacy.startswith("x-exomem-") else None
    values = {value for value in (headers.get(legacy), headers.get(renamed) if renamed else None) if value is not None}
    if not values:
        return None
    return values.pop() if len(values) == 1 else ""


def _exact_https_target(target: str) -> bool:
    parsed = urlsplit(target)
    return bool(
        parsed.scheme == "https"
        and parsed.hostname
        and parsed.username is None
        and parsed.password is None
        and not parsed.fragment
    )


def observe(
    *,
    name: str,
    target: str,
    fetch: Callable[[str, int], _Response] = _fetch,
    timeout_seconds: int,
    maximum_age_headers: Iterable[str] | None = None,
    maximum_age_seconds: int | None = None,
) -> Observation:
    started = time.monotonic()
    status: int | None = None
    reason = "transport-failed"
    ok = False
    try:
        if not _exact_https_target(target):
            raise ValueError("target is not exact HTTPS")
        response = fetch(target, timeout_seconds)
        status = int(response.status)
        if response.geturl() != target:
            reason = "redirected"
        else:
            ok = status == 200
            reason = "ok" if ok else "unexpected-status"
        if ok and maximum_age_headers:
            raw_age = next(
                (
                    reading
                    for header in maximum_age_headers
                    if (reading := _freshness_value(response.headers, header)) is not None
                ),
                None,
            )
            if raw_age is None:
                ok = False
                reason = "freshness-signal-invalid"
            else:
                try:
                    age = int(raw_age)
                except ValueError:
                    ok = False
                    reason = "freshness-signal-invalid"
                else:
                    if maximum_age_seconds is None or age < 0 or age > maximum_age_seconds:
                        ok = False
                        reason = "freshness-threshold-exceeded"
    except (OSError, TimeoutError, urllib.error.URLError, ValueError):
        # A failure after the status check must never leave the observation healthy.
        if ok:
            ok = False
            reason = "freshness-signal-invalid" if maximum_age_headers else "transport-failed"
    duration_ms = max(0, round((time.monotonic() - started) * 1000))
    return Observation(name=name, ok=ok, status_code=status, duration_ms=duration_ms, reason=reason)


def _contract_observations(contract: dict[str, Any]) -> list[Observation]:
    poll_interval = contract.get("poll_interval_seconds")
    if (
        contract.get("schema_version") != 1
        or not isinstance(poll_interval, int)
        or isinstance(poll_interval, bool)
        or poll_interval <= 0
        or not isinstance(contract.get("checks"), list)
    ):
        raise ValueError("black-box contract is invalid")
    observations: list[Observation] = []
    for check in contract["checks"]:
        if not isinstance(check, dict):
            raise ValueError("black-box contract is invalid")
        target_env = check.get("target_environment_variable")
        if not isinstance(target_env, str) or not os.environ.get(target_env):
            raise ValueError("black-box target is not configured")
        maximum_age = check.get("maximum_age_seconds")
        if maximum_age is not None and (
            not isinstance(maximum_age, int)
            or isinstance(maximum_age, bool)
            or maximum_age < poll_interval
        ):
            raise ValueError("black-box freshness threshold is shorter than its cadence")
        age_headers = check.get("maximum_age_header")
        if isinstance(age_headers, str):
            age_headers = [age_headers]
        if age_headers is not None and (
            not isinstance(age_headers, list)
            or not age_headers
            or not all(isinstance(header, str) for header in age_headers)
        ):
            raise ValueError("black-box freshness header list is malformed")
        observations.append(
            observe(
                name=check["name"],
                target=os.environ[target_env],
                timeout_seconds=check["timeout_seconds"],
                maximum_age_headers=age_headers,
                maximum_age_seconds=check.get("maximum_age_seconds"),
            )
        )
    return observations


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--contract", type=Path, required=True)
    args = parser.parse_args()
    try:
        contract = json.loads(args.contract.read_text(encoding="utf-8"))
        observations = _contract_observations(contract)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(json.dumps([item.as_dict() for item in observations], sort_keys=True))
    return 0 if all(item.ok for item in observations) else 2


if __name__ == "__main__":
    raise SystemExit(main())

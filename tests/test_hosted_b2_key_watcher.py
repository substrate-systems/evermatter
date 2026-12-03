"""The out-of-cluster B2 key watcher: what it alerts on, what it sends, what it prints.

HTTP is injected at the transport. `FakeTransport` stands in for urllib's opener and
answers B2 native API v4 and receiver requests with producer-shaped responses. It knows
no other API version, so a watcher that reverts to v3 fails every test that lists keys.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import http.client
import importlib.util
import io
import json
import re
import sys
import urllib.error
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 11, 2, 7, 23, tzinfo=UTC)

CAPABILITY = "fixture-capability-token"
ALERT_URL = f"https://alerts.example.test/hooks/{CAPABILITY}"
KEY_ID_ENV, KEY_ENV = "WATCHER_FIXTURE_KEY_ID", "WATCHER_FIXTURE_KEY"
WATCHER_KEY_ID, WATCHER_KEY = "0050000000000fixturewatcher", "K005fixturewatchersecret"
ACCOUNT_ID = "fixtureaccount01"
CUSTODIAN_KEY_ID = "0050000000000fixturecustod"
ROGUE_KEY_ID = "0050000000000fixturerogue1"
BACKUP_BUCKET_ID = "fixturebackupbucketid01"
STAGING_BUCKET_ID = "fixturestagingbucketid2"
CELL_PREFIX = "cells/abcdefghijklmnop/"
CELL_CAPABILITIES = ["listBuckets", "listFiles", "readFiles", "writeFiles", "deleteFiles"]
MEDIA_BUCKET_ID = "fixturemediabucketid003"
MEDIA_KEY_ID_ENV, MEDIA_KEY_ENV = "WATCHER_FIXTURE_MEDIA_KEY_ID", "WATCHER_FIXTURE_MEDIA_KEY"
MEDIA_KEY_ID, MEDIA_KEY = "0050000000000fixturemedia01", "K005fixturemediasecret"
NOW_MS = int(NOW.timestamp() * 1000)
HOUR_MS = 3_600_000


def _load_watcher() -> ModuleType:
    path = ROOT / "infra/scripts/b2_key_watcher.py"
    spec = importlib.util.spec_from_file_location("b2_key_watcher_under_test", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


watcher = _load_watcher()


class _Response:
    def __init__(self, body: bytes) -> None:
        self._body = body

    def __enter__(self) -> _Response:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def read(self) -> bytes:
        return self._body


class FakeTransport:
    """Answers by endpoint. An outcome is a JSON body, an HTTP status or an exception, or a
    function that maps the request to one of these.

    The outcomes of one endpoint are used in order; the last one repeats.
    """

    def __init__(self, outcomes: dict[str, list[Any]]) -> None:
        self._outcomes = {name: list(items) for name, items in outcomes.items()}
        self.sent: list[tuple[str, dict[str, str], bytes]] = []

    def open(self, request: Any, /, *, timeout: float) -> _Response:
        assert timeout == 10
        url = request.full_url
        if url.startswith("https://alerts.example.test/"):
            endpoint = "alert"
        elif url.startswith("https://deletions.example.test/"):
            endpoint = "deletions"
        elif url == "https://api.backblazeb2.com/b2api/v4/b2_authorize_account":
            endpoint = "authorize"
        elif url.startswith("https://api001.backblazeb2.com/b2api/v4/"):
            endpoint = url.rsplit("/", 1)[-1]
        else:
            raise urllib.error.HTTPError(url, 404, "not a v4 path", {}, None)  # type: ignore[arg-type]
        headers = {name.lower(): value for name, value in request.header_items()}
        self.sent.append((endpoint, headers, request.data or b""))
        queue = self._outcomes[endpoint]
        outcome = queue.pop(0) if len(queue) > 1 else queue[0]
        if callable(outcome):
            outcome = outcome(request)
        if isinstance(outcome, Exception):
            raise outcome
        if isinstance(outcome, int):
            raise urllib.error.HTTPError(url, outcome, "fixture", {}, None)  # type: ignore[arg-type]
        return _Response(json.dumps(outcome).encode())

    def alerts(self) -> dict[str, bool]:
        return {
            body["alert"]: body["active"]
            for endpoint, _, raw in self.sent
            if endpoint == "alert"
            for body in [json.loads(raw)]
        }

    def endpoints(self) -> list[str]:
        return [endpoint for endpoint, _, _ in self.sent]


def authorized() -> dict[str, Any]:
    return {
        "accountId": ACCOUNT_ID,
        "authorizationToken": "fixture-session-token",
        "apiInfo": {"storageApi": {"apiUrl": "https://api001.backblazeb2.com"}},
    }


def listed_key(
    key_id: str, *, capabilities: list[str], bucket_ids: list[str] | None, prefix: str | None
) -> dict[str, Any]:
    return {
        "accountId": ACCOUNT_ID,
        "applicationKeyId": key_id,
        "keyName": f"fixture-name-{key_id[-4:]}",
        "capabilities": capabilities,
        "bucketIds": bucket_ids,
        "namePrefix": prefix,
        "expirationTimestamp": None,
        "options": ["s3"],
    }


def custodian_key() -> dict[str, Any]:
    return listed_key(
        CUSTODIAN_KEY_ID,
        capabilities=["listKeys", "writeKeys", "deleteKeys"],
        bucket_ids=None,
        prefix=None,
    )


def cell_key(
    key_id: str = "0050000000000fixturecell01",
    *,
    prefix: str = CELL_PREFIX,
    bucket_ids: list[str] | None = None,
    capabilities: list[str] | None = None,
) -> dict[str, Any]:
    return listed_key(
        key_id,
        capabilities=capabilities or CELL_CAPABILITIES,
        bucket_ids=bucket_ids or [BACKUP_BUCKET_ID],
        prefix=prefix,
    )


def locked_settings() -> dict[str, Any]:
    return {
        "bucketType": "allPrivate",
        "fileLockEnabled": True,
        "defaultRetention": {"mode": "compliance", "period": {"duration": 30, "unit": "days"}},
        "lifecycleRules": [
            {
                "daysFromHidingToDeleting": 1,
                "daysFromStartingToCancelingUnfinishedLargeFiles": 2,
                "daysFromUploadingToHiding": None,
                "fileNamePrefix": "",
            }
        ],
        "defaultServerSideEncryption": {"algorithm": "AES256", "mode": "SSE-B2"},
        "replicationConfiguration": None,
        "corsRules": [],
    }


def unlocked_settings() -> dict[str, Any]:
    settings = locked_settings()
    settings.update(fileLockEnabled=False, defaultRetention=None)
    return settings


def listed_bucket(
    bucket_id: str, settings: dict[str, Any], *, readable: bool = True
) -> dict[str, Any]:
    """B2 v4 wire shape: three settings come wrapped, and withheld without the read capability."""
    retention = settings["defaultRetention"] or {"mode": None, "period": None}

    def wrap(value: Any) -> dict[str, Any]:
        return {"isClientAuthorizedToRead": readable, "value": value if readable else None}

    return {
        "accountId": ACCOUNT_ID,
        "bucketId": bucket_id,
        "bucketName": f"fixture-bucket-{bucket_id[-4:]}",
        "bucketType": settings["bucketType"],
        "bucketInfo": {},
        "corsRules": settings["corsRules"],
        "defaultServerSideEncryption": wrap(settings["defaultServerSideEncryption"]),
        "fileLockConfiguration": wrap(
            {"defaultRetention": retention, "isFileLockEnabled": settings["fileLockEnabled"]}
        ),
        "lifecycleRules": settings["lifecycleRules"],
        "options": ["s3"],
        "replicationConfiguration": wrap(settings["replicationConfiguration"]),
        "revision": 3,
    }


def account(
    *,
    per_cell: bool,
    pinned: list[str] | None = None,
    buckets: dict[str, Any] | None = None,
    label: str = "fixture",
    key_id_env: str = KEY_ID_ENV,
    key_env: str = KEY_ENV,
) -> dict[str, Any]:
    return {
        "label": label,
        "key_id_env": key_id_env,
        "key_env": key_env,
        "pinned_key_ids": pinned if pinned is not None else [CUSTODIAN_KEY_ID],
        "per_cell": (
            {"bucket_id": BACKUP_BUCKET_ID, "capabilities": CELL_CAPABILITIES} if per_cell else None
        ),
        "buckets": buckets if buckets is not None else {BACKUP_BUCKET_ID: locked_settings()},
    }


def environment(*accounts: dict[str, Any], alert_url: str = ALERT_URL) -> dict[str, str]:
    return {
        "KEY_WATCHER_PINNED_SET": json.dumps({"schema_version": 1, "accounts": list(accounts)}),
        "KEY_WATCHER_ALERT_URL": alert_url,
        KEY_ID_ENV: WATCHER_KEY_ID,
        KEY_ENV: WATCHER_KEY,
    }


def transport(
    *,
    keys: list[Any] | None = None,
    buckets: list[Any] | None = None,
    authorize: Any = None,
    key_outcomes: list[Any] | None = None,
    alert_outcomes: list[Any] | None = None,
    file_outcomes: list[Any] | None = None,
) -> FakeTransport:
    """Defaults to a clean account. An outcome list replaces one endpoint's answers."""
    listed = keys if keys is not None else [custodian_key()]
    return FakeTransport(
        {
            "authorize": [authorize if authorize is not None else authorized()],
            "b2_list_keys": key_outcomes or [{"keys": listed, "nextApplicationKeyId": None}],
            "b2_list_buckets": [
                {
                    "buckets": buckets
                    if buckets is not None
                    else [listed_bucket(BACKUP_BUCKET_ID, locked_settings())]
                }
            ],
            "alert": alert_outcomes or [{"ok": True}],
            "b2_list_file_versions": file_outcomes
            or [{"files": [], "nextFileName": None, "nextFileId": None}],
        }
    )


def run(env: dict[str, str], fake: FakeTransport, now: datetime = NOW) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    code = watcher.run(env, fake, now, out, err)
    return code, out.getvalue(), err.getvalue()


def expected_transition_id(alert: str, active: bool, stamp: str) -> str:
    """Computed here with hmac, independently of the watcher's own helper."""
    material = f"b2-key-watcher|{alert}|{'true' if active else 'false'}|{stamp}".encode()
    return hmac.new(CAPABILITY.encode(), material, hashlib.sha256).hexdigest()


def transition_ids(fake: FakeTransport) -> dict[str, str]:
    return {
        body["alert"]: body["transition_id"]
        for endpoint, _, raw in fake.sent
        if endpoint == "alert"
        for body in [json.loads(raw)]
    }


def active_alerts(fake: FakeTransport) -> set[str]:
    return {alert for alert, active in fake.alerts().items() if active}


def test_a_clean_run_sends_every_token_inactive_then_the_heartbeat() -> None:
    fake = transport(
        keys=[custodian_key(), cell_key()],
        buckets=[
            listed_bucket(BACKUP_BUCKET_ID, locked_settings()),
            listed_bucket(STAGING_BUCKET_ID, unlocked_settings()),
        ],
    )
    pinned_buckets = {BACKUP_BUCKET_ID: locked_settings(), STAGING_BUCKET_ID: unlocked_settings()}

    code, out, _ = run(environment(account(per_cell=True, buckets=pinned_buckets)), fake)

    assert code == 0, out
    assert active_alerts(fake) == set()
    assert {name.split(":")[-1] for name in fake.alerts()} == set(watcher.ALERT_TOKENS) | {
        "KEY_WATCHER_RUN"
    }
    assert json.loads(fake.sent[-1][2])["alert"] == "KEY_WATCHER_RUN"


def test_a_key_outside_the_pinned_set_alerts_unknown_key() -> None:
    rogue = listed_key(
        ROGUE_KEY_ID, capabilities=["listKeys", "writeKeys"], bucket_ids=None, prefix=None
    )
    fake = transport(keys=[custodian_key(), rogue])

    code, _, _ = run(environment(account(per_cell=False)), fake)

    assert code == 1
    assert active_alerts(fake) == {"fixture:UNKNOWN_KEY"}


def test_a_key_listed_on_a_later_page_is_still_checked() -> None:
    rogue = listed_key(ROGUE_KEY_ID, capabilities=["listKeys"], bucket_ids=None, prefix=None)
    fake = transport(
        key_outcomes=[
            {"keys": [custodian_key()], "nextApplicationKeyId": ROGUE_KEY_ID},
            {"keys": [rogue], "nextApplicationKeyId": None},
        ]
    )

    run(environment(account(per_cell=False)), fake)

    assert active_alerts(fake) == {"fixture:UNKNOWN_KEY"}
    second_page = [json.loads(raw) for name, _, raw in fake.sent if name == "b2_list_keys"][1]
    assert second_page["startApplicationKeyId"] == ROGUE_KEY_ID


@pytest.mark.parametrize(
    "key",
    [
        cell_key(capabilities=["listBuckets", "listFiles"]),
        cell_key(prefix=f"{CELL_PREFIX}sub/"),
    ],
    ids=["missing-capability", "deeper-prefix"],
)
def test_a_near_miss_of_the_per_cell_shape_alerts_shape_drift(key: dict[str, Any]) -> None:
    fake = transport(keys=[custodian_key(), key])

    code, _, _ = run(environment(account(per_cell=True)), fake)

    assert code == 1
    assert active_alerts(fake) == {"fixture:PER_CELL_KEY_SHAPE"}


@pytest.mark.parametrize(
    "key",
    [
        cell_key(bucket_ids=[STAGING_BUCKET_ID]),
        cell_key(bucket_ids=[BACKUP_BUCKET_ID, STAGING_BUCKET_ID]),
        cell_key(capabilities=[*CELL_CAPABILITIES, "bypassGovernance"]),
        cell_key(prefix="exports/"),
        cell_key(prefix="cells/"),
        cell_key(prefix="cells/ABCDEFGHIJKLMNOP/"),
    ],
    ids=[
        "other-bucket",
        "two-buckets",
        "extra-capability",
        "foreign-prefix",
        "no-cell-id",
        "bad-cell-id",
    ],
)
def test_a_key_that_is_not_a_near_miss_of_the_per_cell_shape_alerts_unknown_key(
    key: dict[str, Any],
) -> None:
    fake = transport(keys=[custodian_key(), key])

    code, _, _ = run(environment(account(per_cell=True)), fake)

    assert code == 1
    assert active_alerts(fake) == {"fixture:UNKNOWN_KEY"}


@pytest.mark.parametrize(
    "rogue",
    [
        listed_key(
            ROGUE_KEY_ID,
            capabilities=["listKeys", "writeKeys", "deleteKeys"],
            bucket_ids=None,
            prefix=None,
        ),
        cell_key("0050000000000fixturecell02", prefix="cells/"),
    ],
    ids=["account-wide-writekeys", "whole-cells-prefix"],
)
def test_a_rogue_key_is_unknown_even_while_a_near_miss_is_active(rogue: dict[str, Any]) -> None:
    near_miss = cell_key(capabilities=["listBuckets", "listFiles"])
    alone = transport(keys=[custodian_key(), rogue])
    beside_near_miss = transport(keys=[custodian_key(), near_miss, rogue])

    run(environment(account(per_cell=True)), alone)
    run(environment(account(per_cell=True)), beside_near_miss)

    assert active_alerts(alone) == {"fixture:UNKNOWN_KEY"}
    assert active_alerts(beside_near_miss) == {"fixture:UNKNOWN_KEY", "fixture:PER_CELL_KEY_SHAPE"}


def test_two_keys_for_one_prefix_alert_a_duplicate() -> None:
    fake = transport(
        keys=[
            custodian_key(),
            cell_key("0050000000000fixturecell01"),
            cell_key("0050000000000fixturecell02"),
        ]
    )

    run(environment(account(per_cell=True)), fake)

    assert active_alerts(fake) == {"fixture:DUPLICATE_PREFIX_KEY"}


def test_a_pinned_key_missing_from_the_listing_alerts() -> None:
    fake = transport(keys=[])

    run(environment(account(per_cell=False)), fake)

    assert active_alerts(fake) == {"fixture:PINNED_KEY_MISSING"}


def test_a_pinned_bucket_missing_from_the_listing_alerts() -> None:
    fake = transport(buckets=[listed_bucket(STAGING_BUCKET_ID, unlocked_settings())])

    run(environment(account(per_cell=False)), fake)

    assert active_alerts(fake) == {"fixture:BUCKET_MISSING"}


def test_a_removed_default_retention_alerts_setting_drift() -> None:
    drifted = locked_settings()
    drifted["defaultRetention"] = None
    fake = transport(buckets=[listed_bucket(BACKUP_BUCKET_ID, drifted)])

    run(environment(account(per_cell=False)), fake)

    assert active_alerts(fake) == {"fixture:BUCKET_SETTING_DRIFT"}


def test_a_setting_that_b2_withholds_alerts_because_it_cannot_be_verified() -> None:
    fake = transport(buckets=[listed_bucket(BACKUP_BUCKET_ID, locked_settings(), readable=False)])

    run(environment(account(per_cell=False)), fake)

    assert active_alerts(fake) == {"fixture:BUCKET_SETTING_DRIFT"}


def test_lifecycle_and_cors_ordering_that_carries_no_meaning_does_not_alert() -> None:
    pinned = locked_settings()
    pinned["lifecycleRules"] = [
        {
            "daysFromHidingToDeleting": 1,
            "daysFromStartingToCancelingUnfinishedLargeFiles": 2,
            "daysFromUploadingToHiding": None,
            "fileNamePrefix": "",
        },
        {
            "daysFromHidingToDeleting": 1,
            "daysFromStartingToCancelingUnfinishedLargeFiles": None,
            "daysFromUploadingToHiding": 7,
            "fileNamePrefix": "tmp/",
        },
    ]
    pinned["corsRules"] = [
        {
            "corsRuleName": "browser",
            "allowedOrigins": ["https://a.example.test", "https://b.example.test"],
            "allowedOperations": ["s3_put"],
            "allowedHeaders": ["*"],
            "exposeHeaders": ["ETag"],
            "maxAgeSeconds": 0,
        }
    ]
    observed = json.loads(json.dumps(pinned))
    observed["lifecycleRules"].reverse()
    observed["corsRules"][0]["allowedOrigins"].reverse()
    fake = transport(buckets=[listed_bucket(BACKUP_BUCKET_ID, observed)])

    run(environment(account(per_cell=False, buckets={BACKUP_BUCKET_ID: pinned})), fake)

    assert active_alerts(fake) == set()


def test_a_rejected_watcher_credential_alerts_and_clears_nothing_it_cannot_check() -> None:
    fake = transport(authorize=401)

    code, _, _ = run(environment(account(per_cell=False)), fake)

    assert code == 1
    assert fake.alerts()["fixture:AUTH_FAILURE"] is True
    # A blind check must not send "inactive" for a drift token that it could not evaluate.
    assert "fixture:UNKNOWN_KEY" not in fake.alerts()
    assert "KEY_WATCHER_RUN" in fake.alerts()


def test_a_failed_key_listing_alerts_without_clearing_the_key_tokens() -> None:
    fake = transport(key_outcomes=[503])

    code, _, _ = run(environment(account(per_cell=False)), fake)

    assert code == 1
    assert fake.alerts()["fixture:LISTING_FAILURE"] is True
    assert "fixture:UNKNOWN_KEY" not in fake.alerts()
    assert fake.alerts()["fixture:BUCKET_MISSING"] is False
    assert fake.endpoints().count("b2_list_keys") == 2  # one retry after the 5xx


@pytest.mark.parametrize(
    "failure",
    [ConnectionResetError("fixture reset"), http.client.IncompleteRead(b"")],
    ids=["connection-reset", "truncated-response"],
)
def test_a_transport_failure_in_one_account_does_not_stop_the_next_account(
    failure: Exception,
) -> None:
    first = account(per_cell=False, label="alpha")
    second = account(
        per_cell=False, label="beta", key_id_env="WATCHER_BETA_KEY_ID", key_env="WATCHER_BETA_KEY"
    )
    env = {
        **environment(first, second),
        "WATCHER_BETA_KEY_ID": WATCHER_KEY_ID,
        "WATCHER_BETA_KEY": WATCHER_KEY,
    }
    # The first account's listing fails on both attempts; the second account's listing works.
    fake = transport(
        key_outcomes=[failure, failure, {"keys": [custodian_key()], "nextApplicationKeyId": None}]
    )

    code, _, _ = run(env, fake)

    assert code == 1
    assert fake.alerts()["alpha:LISTING_FAILURE"] is True
    assert "alpha:UNKNOWN_KEY" not in fake.alerts()
    assert fake.alerts()["beta:LISTING_FAILURE"] is False
    assert fake.alerts()["beta:UNKNOWN_KEY"] is False
    assert "KEY_WATCHER_RUN" in fake.alerts()


def test_the_alert_body_and_transition_id_match_the_receiver_contract() -> None:
    rogue = listed_key(ROGUE_KEY_ID, capabilities=["listKeys"], bucket_ids=None, prefix=None)
    fake = transport(keys=[custodian_key(), rogue])

    run(environment(account(per_cell=False)), fake)

    alert_requests = [(headers, body) for name, headers, body in fake.sent if name == "alert"]
    expected = expected_transition_id("fixture:UNKNOWN_KEY", True, "2026-11-02T07")
    sent = {json.loads(body)["alert"]: (headers, body) for headers, body in alert_requests}
    headers, body = sent["fixture:UNKNOWN_KEY"]
    assert json.loads(body) == {
        "schema_version": 1,
        "transition_id": expected,
        "job": "b2-key-watcher",
        "alert": "fixture:UNKNOWN_KEY",
        "active": True,
    }
    assert list(json.loads(body)) == ["schema_version", "transition_id", "job", "alert", "active"]
    assert headers["x-exomem-alert-transition"] == expected
    assert re.fullmatch(r"[0-9a-f]{64}", expected)
    assert all(len(body) <= 4096 for _, body in alert_requests)

    inactive_headers, inactive = sent["fixture:AUTH_FAILURE"]
    day_id = expected_transition_id("fixture:AUTH_FAILURE", False, "2026-11-02")
    assert json.loads(inactive)["transition_id"] == day_id
    assert inactive_headers["x-exomem-alert-transition"] == day_id

    heartbeat_headers, heartbeat = sent["KEY_WATCHER_RUN"]
    hour_id = expected_transition_id("KEY_WATCHER_RUN", False, "2026-11-02T07")
    assert json.loads(heartbeat)["transition_id"] == hour_id
    assert json.loads(heartbeat)["active"] is False
    assert heartbeat_headers["x-exomem-alert-transition"] == hour_id
    assert (
        fake.endpoints()[-1] == "alert"
        and json.loads(fake.sent[-1][2])["alert"] == "KEY_WATCHER_RUN"
    )


def test_an_active_alert_is_stamped_by_the_hour_and_an_inactive_one_by_the_day() -> None:
    rogue = listed_key(ROGUE_KEY_ID, capabilities=["listKeys"], bucket_ids=None, prefix=None)
    env = environment(account(per_cell=False))

    def ids_at(now: datetime, *, drifted: bool) -> dict[str, str]:
        fake = transport(keys=[custodian_key(), rogue] if drifted else [custodian_key()])
        run(env, fake, now)
        return transition_ids(fake)

    morning = ids_at(datetime(2026, 11, 2, 7, 23, tzinfo=UTC), drifted=True)
    evening = ids_at(datetime(2026, 11, 2, 19, 23, tzinfo=UTC), drifted=True)
    same_hour = ids_at(datetime(2026, 11, 2, 7, 59, tzinfo=UTC), drifted=True)
    clear_morning = ids_at(datetime(2026, 11, 2, 7, 23, tzinfo=UTC), drifted=False)
    clear_evening = ids_at(datetime(2026, 11, 2, 19, 23, tzinfo=UTC), drifted=False)
    clear_next_day = ids_at(datetime(2026, 11, 3, 7, 23, tzinfo=UTC), drifted=False)

    # A drift that clears and returns within one day must not reuse the morning's ID.
    assert evening["fixture:UNKNOWN_KEY"] != morning["fixture:UNKNOWN_KEY"]
    assert same_hour["fixture:UNKNOWN_KEY"] == morning["fixture:UNKNOWN_KEY"]
    assert clear_evening["fixture:UNKNOWN_KEY"] == clear_morning["fixture:UNKNOWN_KEY"]
    assert clear_next_day["fixture:UNKNOWN_KEY"] != clear_morning["fixture:UNKNOWN_KEY"]
    assert evening["KEY_WATCHER_RUN"] != morning["KEY_WATCHER_RUN"]
    assert same_hour["KEY_WATCHER_RUN"] == morning["KEY_WATCHER_RUN"]


def test_a_receiver_5xx_is_retried_once_and_a_client_error_withholds_the_heartbeat() -> None:
    retried = transport(alert_outcomes=[503, {"ok": True}])
    code, _, _ = run(environment(account(per_cell=False)), retried)
    assert code == 0

    refused = transport(alert_outcomes=[{"ok": True}, 403])
    code, out, _ = run(environment(account(per_cell=False)), refused)
    assert code == 1
    assert re.search(r"deliveries: 1 of \d+ succeeded", out)
    assert refused.endpoints().count("alert") == len(refused.alerts())  # no retry on a 4xx
    # One check delivery failed, so the heartbeat must not vouch for a complete report.
    assert "KEY_WATCHER_RUN" not in refused.alerts()
    assert "heartbeat withheld" in out


@pytest.mark.parametrize(
    "mutate",
    [
        lambda document: document.update(unexpected=1),
        lambda document: document.update(schema_version=2),
        lambda document: document["accounts"][0].update(unexpected=1),
        lambda document: document["accounts"][0]["buckets"][BACKUP_BUCKET_ID].update(unexpected=1),
        lambda document: document["accounts"][0]["buckets"][BACKUP_BUCKET_ID].pop("corsRules"),
        lambda document: document["accounts"][0].update(label="Not A Label"),
        lambda document: document["accounts"][0].update(
            per_cell={"bucket_id": STAGING_BUCKET_ID, "capabilities": CELL_CAPABILITIES}
        ),
        lambda document: document["accounts"][0].update(
            media={"bucket_id": STAGING_BUCKET_ID, "key_id_env": MEDIA_KEY_ID_ENV,
                   "key_env": MEDIA_KEY_ENV, "hide_budget": 10, "window_hours": 2}
        ),
    ],
    ids=[
        "top-level-field",
        "schema-version",
        "account-field",
        "bucket-field",
        "missing-bucket-field",
        "label",
        "per-cell-bucket-not-pinned",
        "media-bucket-not-pinned",
    ],
)
def test_an_invalid_pinned_set_fails_loudly_and_sends_nothing(mutate: Any) -> None:
    env = environment(account(per_cell=False))
    document = json.loads(env["KEY_WATCHER_PINNED_SET"])
    mutate(document)
    env["KEY_WATCHER_PINNED_SET"] = json.dumps(document)
    fake = transport()

    code, out, err = run(env, fake)

    assert code == 2
    assert fake.sent == []
    assert BACKUP_BUCKET_ID not in out + err


@pytest.mark.parametrize(
    "overrides",
    [
        {"KEY_WATCHER_PINNED_SET": ""},
        {"KEY_WATCHER_ALERT_URL": ""},
        {"KEY_WATCHER_ALERT_URL": f"http://alerts.example.test/hooks/{CAPABILITY}"},
        {"KEY_WATCHER_ALERT_URL": "https://alerts.example.test/hooks/"},
    ],
    ids=["empty-pinned-set", "missing-alert-url", "plain-http-alert-url", "no-capability-segment"],
)
def test_missing_configuration_fails_loudly_and_sends_nothing(overrides: dict[str, str]) -> None:
    fake = transport()

    code, _, err = run({**environment(account(per_cell=False)), **overrides}, fake)

    assert code == 2
    assert fake.sent == []
    assert CAPABILITY not in err


def test_output_names_no_identifier_from_the_accounts_or_the_receiver() -> None:
    rogue = listed_key(ROGUE_KEY_ID, capabilities=["listKeys"], bucket_ids=None, prefix=CELL_PREFIX)
    drifted = locked_settings()
    drifted["defaultRetention"] = None
    fake = transport(
        keys=[custodian_key(), rogue], buckets=[listed_bucket(BACKUP_BUCKET_ID, drifted)]
    )

    code, out, err = run(environment(account(per_cell=False)), fake)

    assert code == 1
    assert "UNKNOWN_KEY" in out and "BUCKET_SETTING_DRIFT" in out
    forbidden = [
        WATCHER_KEY_ID,
        WATCHER_KEY,
        CUSTODIAN_KEY_ID,
        ROGUE_KEY_ID,
        BACKUP_BUCKET_ID,
        ACCOUNT_ID,
        CELL_PREFIX,
        "fixture-name-",
        "fixture-bucket-",
        "alerts.example.test",
        CAPABILITY,
        "fixture-session-token",
    ]
    assert [item for item in forbidden if item in out + err] == []


def test_an_unexpected_error_prints_only_its_class(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = FakeTransport({"authorize": [RuntimeError(f"details naming {BACKUP_BUCKET_ID}")]})
    for name, value in environment(account(per_cell=False)).items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(watcher.urllib.request, "build_opener", lambda *_handlers: fake)

    code = watcher.main()

    captured = capsys.readouterr()
    assert code == 3
    assert "RuntimeError" in captured.err
    assert BACKUP_BUCKET_ID not in captured.out + captured.err
    assert fake.endpoints() == ["authorize"]  # no heartbeat after a crash


# --- collect-released-media D4: the media watch ---------------------------------


def media_account(*, hide_budget: int, window_hours: int = 24) -> dict[str, Any]:
    """An account that pins the media bucket and a media watch over it."""
    return {
        **account(
            per_cell=False,
            pinned=[CUSTODIAN_KEY_ID, MEDIA_KEY_ID],
            buckets={BACKUP_BUCKET_ID: locked_settings(), MEDIA_BUCKET_ID: unlocked_settings()},
        ),
        "media": {
            "bucket_id": MEDIA_BUCKET_ID,
            "key_id_env": MEDIA_KEY_ID_ENV,
            "key_env": MEDIA_KEY_ENV,
            "hide_budget": hide_budget,
            "window_hours": window_hours,
        },
    }


def media_environment(watched: dict[str, Any]) -> dict[str, str]:
    return {**environment(watched), MEDIA_KEY_ID_ENV: MEDIA_KEY_ID, MEDIA_KEY_ENV: MEDIA_KEY}


def media_transport(*pages: list[dict[str, Any]]) -> FakeTransport:
    """A clean account whose media bucket lists these pages of file versions, in order."""
    outcomes = []
    for number, files in enumerate(pages, start=1):
        last = number == len(pages)
        outcomes.append({
            "files": files,
            "nextFileName": None if last else f"{CELL_PREFIX}page-{number}",
            "nextFileId": None if last else f"fixture-cursor-{number}",
        })
    return transport(
        keys=[custodian_key(), listed_key(MEDIA_KEY_ID, capabilities=["listBuckets", "listFiles"],
                                          bucket_ids=[MEDIA_BUCKET_ID], prefix=None)],
        buckets=[listed_bucket(BACKUP_BUCKET_ID, locked_settings()),
                 listed_bucket(MEDIA_BUCKET_ID, unlocked_settings())],
        file_outcomes=outcomes,
    )


def version(name: str, action: str, *, hours_ago: float) -> dict[str, Any]:
    """One file version in B2's v4 list shape."""
    return {
        "accountId": ACCOUNT_ID,
        "action": action,
        "bucketId": MEDIA_BUCKET_ID,
        "contentLength": 0 if action == "hide" else 512,
        "fileId": f"fixture-file-{name}-{action}",
        "fileName": f"{CELL_PREFIX}{name}",
        "uploadTimestamp": NOW_MS - int(hours_ago * HOUR_MS),
    }


def test_a_hide_burst_above_the_budget_alerts_with_a_count_and_a_token_and_no_name(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A compromised edge or Job that hides many names must page the operator inside the grace, and the
    public log must not name what it hid. The third hide sits on the second page, so a watcher that
    counted one page would stay at the budget and stay quiet."""
    fake = media_transport(
        [version("first", "upload", hours_ago=30), version("first", "hide", hours_ago=2),
         version("second", "hide", hours_ago=1)],
        [version("third", "upload", hours_ago=5), version("third", "hide", hours_ago=0.5)],
    )

    code, out, err = run(media_environment(media_account(hide_budget=2)), fake)
    # main() writes to the process streams, which the public CI log shows.
    printed = capsys.readouterr()

    assert code == 1
    assert active_alerts(fake) == {"fixture:MEDIA_HIDE_BURST"}
    assert "account fixture: 3 media hides in the window" in out
    assert "MEDIA_HIDE_BURST" in out
    assert [item for item in (CELL_PREFIX, MEDIA_BUCKET_ID, MEDIA_KEY_ID, MEDIA_KEY, "fixture-file-")
            if item in out + err + printed.out + printed.err] == []
    assert all(set(json.loads(raw)) == {"schema_version", "transition_id", "job", "alert", "active"}
               for endpoint, _, raw in fake.sent if endpoint == "alert")


def test_hides_at_the_budget_or_outside_the_window_raise_no_alert() -> None:
    """Every owner deletion ends in a hide, so the normal rate must stay quiet; the hide from before the
    window is a burst that an earlier run already counted."""
    fake = media_transport([
        version("old", "hide", hours_ago=25), version("first", "hide", hours_ago=3),
        version("second", "hide", hours_ago=1),
    ])

    code, out, _ = run(media_environment(media_account(hide_budget=2)), fake)

    assert code == 0, out
    assert fake.alerts()["fixture:MEDIA_HIDE_BURST"] is False
    assert "account fixture: 2 media hides in the window" in out


@pytest.mark.parametrize("blind", ["the media key is missing", "the file listing is refused"])
def test_a_blind_media_watch_alerts_and_clears_no_burst(blind: str) -> None:
    """A revoked or missing media key must not switch the burst alert off, nor clear one that is active."""
    fake = media_transport([version("first", "hide", hours_ago=1)])
    env = media_environment(media_account(hide_budget=0))
    if blind == "the media key is missing":
        del env[MEDIA_KEY_ENV]
    else:
        fake._outcomes["b2_list_file_versions"] = [401]

    code, out, _ = run(env, fake)

    assert code == 1
    assert fake.alerts()["fixture:MEDIA_LISTING_FAILURE"] is True
    assert "fixture:MEDIA_HIDE_BURST" not in fake.alerts()
    assert "account fixture: unknown media hides in the window" in out


# --- automate-cell-storage-deletion D4: the deletion watch ------------------------

DELETED = "abcdefghijklmnop"
LIVE = "qrstuvwxyz234567"
DELETIONS_URL = f"https://deletions.example.test/deletions/{CAPABILITY}"
BACKUP_LIST_KEY_ID_ENV, BACKUP_LIST_KEY_ENV = "WATCHER_FIXTURE_BACKUP_KEY_ID", "WATCHER_FIXTURE_BACKUP_KEY"
BACKUP_LIST_KEY_ID, BACKUP_LIST_KEY = "0050000000000fixturebackup1", "K005fixturebackupsecret"
PURGE_CAPABILITIES = ["listFiles", "writeFiles"]
IAT = datetime(2026, 10, 1, tzinfo=UTC)
STOPPED = IAT + timedelta(minutes=30)
PURGE_AFTER = IAT + timedelta(days=7)
# The pinned retention is 30 days and the media grace 14, so the version bound is purge_after plus
# one day, plus max(14, 30 + 1) days, plus two days.
BOUND = PURGE_AFTER + timedelta(days=34)


def _seconds(at: datetime | None) -> int | None:
    return None if at is None else int(at.timestamp())


class Platform:
    """One account that holds the per-cell keys, the backup bucket, the media bucket and its media
    watch, with the deletion watch pinned over it, and Substrate's deletion set holding DELETED."""

    def __init__(self) -> None:
        media_settings = unlocked_settings()
        media_settings["lifecycleRules"][0]["daysFromHidingToDeleting"] = 14
        self.buckets = {BACKUP_BUCKET_ID: locked_settings(), MEDIA_BUCKET_ID: media_settings}
        watched = account(per_cell=True, buckets=self.buckets)
        watched["media"] = {"bucket_id": MEDIA_BUCKET_ID, "key_id_env": MEDIA_KEY_ID_ENV,
                            "key_env": MEDIA_KEY_ENV, "hide_budget": 20, "window_hours": 24}
        self.pinned = {"schema_version": 1, "accounts": [watched], "deletions": {
            "account": "fixture", "media_account": "fixture",
            "backup_key_id_env": BACKUP_LIST_KEY_ID_ENV, "backup_key_env": BACKUP_LIST_KEY_ENV,
            "purge_capabilities": PURGE_CAPABILITIES, "skew_margin_minutes": 60,
        }}
        self.env = {
            "KEY_WATCHER_ALERT_URL": ALERT_URL, "KEY_WATCHER_DELETIONS_URL": DELETIONS_URL,
            KEY_ID_ENV: WATCHER_KEY_ID, KEY_ENV: WATCHER_KEY, MEDIA_KEY_ID_ENV: MEDIA_KEY_ID,
            MEDIA_KEY_ENV: MEDIA_KEY, BACKUP_LIST_KEY_ID_ENV: BACKUP_LIST_KEY_ID,
            BACKUP_LIST_KEY_ENV: BACKUP_LIST_KEY,
        }
        self.keys = [custodian_key()]
        self.key_listing: Any = None
        self.files: dict[str, list[dict[str, Any]]] = {BACKUP_BUCKET_ID: [], MEDIA_BUCKET_ID: []}
        self.listing: dict[str, Any] = {}
        self.name_listing: dict[str, Any] = {}
        self.name_page_size = 10_000
        self.refused_key_ids: set[str] = set()
        self.deletions: Any = [self.deletion(DELETED)]

    @staticmethod
    def deletion(cell: str, *, stopped: datetime | None = STOPPED) -> dict[str, Any]:
        return {"cell_id": cell, "iat": _seconds(IAT), "purge_after": _seconds(PURGE_AFTER),
                "stopped_at": _seconds(stopped)}

    def put(self, bucket: str, name: str, action: str, at: datetime, cell: str = DELETED) -> None:
        self.files[bucket].append({
            "accountId": ACCOUNT_ID, "action": action, "bucketId": bucket,
            "contentLength": 0 if action == "hide" else 512,
            "fileId": f"fixture-file-{len(self.files[bucket])}", "fileName": f"cells/{cell}/{name}",
            "uploadTimestamp": int(at.timestamp() * 1000),
        })

    def provider_deletes_versions(self) -> None:
        """The lifecycle rules delete every upload and start entry; the hide markers stay."""
        for bucket, files in self.files.items():
            self.files[bucket] = [entry for entry in files if entry["action"] == "hide"]

    def _authorize(self, request: Any) -> Any:
        basic = dict(request.header_items())["Authorization"].split(" ", 1)[1]
        return 401 if base64.b64decode(basic).decode().split(":")[0] in self.refused_key_ids else authorized()

    def _list_versions(self, request: Any) -> Any:
        body = json.loads(request.data)
        if body["bucketId"] in self.listing:
            return self.listing[body["bucketId"]]
        files = [entry for entry in self.files[body["bucketId"]]
                 if entry["fileName"].startswith(body.get("prefix", ""))]
        return {"files": files, "nextFileName": None, "nextFileId": None}

    def _list_names(self, request: Any) -> Any:
        """B2's b2_list_file_names: the newest version of each name, in name order, and only when that
        version is an upload. A hidden name and an unfinished large file are left out. The cursor is a name."""
        body = json.loads(request.data)
        if body["bucketId"] in self.name_listing:
            return self.name_listing[body["bucketId"]]
        newest: dict[str, dict[str, Any]] = {}
        for entry in self.files[body["bucketId"]]:
            seen = newest.get(entry["fileName"])
            if (entry["action"] != "start" and entry["fileName"].startswith(body.get("prefix", ""))
                    and (seen is None or entry["uploadTimestamp"] > seen["uploadTimestamp"])):
                newest[entry["fileName"]] = entry
        names = sorted(name for name, entry in newest.items()
                       if entry["action"] == "upload" and name >= body.get("startFileName", ""))
        page, rest = names[:self.name_page_size], names[self.name_page_size:]
        return {"files": [newest[name] for name in page], "nextFileName": rest[0] if rest else None}

    def run(self, now: datetime) -> tuple[FakeTransport, int, str]:
        fake = FakeTransport({
            "authorize": [self._authorize],
            "b2_list_keys": [self.key_listing or {"keys": self.keys, "nextApplicationKeyId": None}],
            "b2_list_buckets": [{"buckets": [listed_bucket(bucket, settings)
                                             for bucket, settings in self.buckets.items()]}],
            "b2_list_file_versions": [self._list_versions],
            "b2_list_file_names": [self._list_names],
            "deletions": [lambda _request: self.deletions if isinstance(self.deletions, int)
                          else {"schema_version": 1, "cells": self.deletions}],
            "alert": [{"ok": True}],
        })
        env = {**self.env, "KEY_WATCHER_PINNED_SET": json.dumps(self.pinned)}
        code, out, err = run(env, fake, now)
        return fake, code, out + err


def cell_alerts(fake: FakeTransport, cell: str = DELETED) -> dict[str, bool]:
    """The per-cell alerts sent for the cell, by token."""
    return {name.split(":")[0]: active for name, active in fake.alerts().items() if name.endswith(f":{cell}")}


def account_alerts(fake: FakeTransport) -> set[str]:
    return {name for name in active_alerts(fake) if not name.startswith("CELL_DELETION_")}


def test_a_deletion_runs_from_pending_through_hidden_to_confirmed() -> None:
    """Defect: the operator never sees a deletion advance, or its alerts never resolve, so a deletion
    that finished looks stalled."""
    platform = Platform()
    platform.put(BACKUP_BUCKET_ID, "restic/data/1", "upload", IAT - timedelta(days=3))
    platform.put(MEDIA_BUCKET_ID, "media/1", "upload", IAT - timedelta(days=2))

    fake, code, _ = platform.run(IAT + timedelta(days=1))
    assert (code, cell_alerts(fake)) == (0, {"CELL_DELETION_PENDING": True, "CELL_DELETION_HIDDEN": False,
                                             "CELL_DELETION_ANOMALY": False})

    platform.put(BACKUP_BUCKET_ID, "restic/data/1", "hide", PURGE_AFTER + timedelta(minutes=10))
    platform.put(MEDIA_BUCKET_ID, "media/1", "hide", PURGE_AFTER + timedelta(minutes=20))
    fake, code, _ = platform.run(PURGE_AFTER + timedelta(hours=2))
    assert (code, cell_alerts(fake)) == (0, {"CELL_DELETION_PENDING": False, "CELL_DELETION_HIDDEN": True,
                                             "CELL_DELETION_ANOMALY": False})

    platform.provider_deletes_versions()
    fake, code, _ = platform.run(PURGE_AFTER + timedelta(days=20))
    assert (code, cell_alerts(fake)) == (0, {"CELL_DELETION_PENDING": False, "CELL_DELETION_HIDDEN": False,
                                             "CELL_DELETION_ANOMALY": False})


def test_a_cell_that_stored_nothing_is_pending_through_its_grace() -> None:
    """Defect: the deletion of a cell with no file and no key reads as finished at once, so the operator
    gets no alert during the grace, when a hold could still stop a wrong deletion."""
    platform = Platform()

    fake, code, _ = platform.run(IAT + timedelta(hours=1))

    assert (code, cell_alerts(fake)) == (0, {"CELL_DELETION_PENDING": True, "CELL_DELETION_HIDDEN": False,
                                             "CELL_DELETION_ANOMALY": False})


def test_a_done_cell_with_no_key_and_no_current_file_is_hidden_and_raises_nothing_else() -> None:
    """Defect: the custodian deleted its purge key, and that absence, or another cell's key, reads as a
    key that remains for this cell, so a finished purge raises a pending or an anomaly alert."""
    platform = Platform()
    platform.keys.append(cell_key(prefix=f"cells/{LIVE}/"))
    platform.put(BACKUP_BUCKET_ID, "restic/data/1", "upload", IAT - timedelta(days=3))
    platform.put(BACKUP_BUCKET_ID, "restic/data/1", "hide", PURGE_AFTER + timedelta(minutes=10))

    fake, code, _ = platform.run(PURGE_AFTER + timedelta(days=3))

    assert (code, cell_alerts(fake)) == (0, {"CELL_DELETION_PENDING": False, "CELL_DELETION_HIDDEN": True,
                                             "CELL_DELETION_ANOMALY": False})


def _current_file(platform: Platform) -> None:
    platform.put(BACKUP_BUCKET_ID, "restic/data/1", "upload", IAT - timedelta(days=3))


def _cell_key(platform: Platform) -> None:
    platform.keys.append(cell_key(prefix=f"cells/{DELETED}/"))


def _hidden_upload(platform: Platform) -> None:
    platform.put(BACKUP_BUCKET_ID, "restic/data/1", "upload", IAT - timedelta(days=3))
    platform.put(BACKUP_BUCKET_ID, "restic/data/1", "hide", PURGE_AFTER + timedelta(minutes=10))


def _unfinished_large_file(platform: Platform) -> None:
    platform.put(MEDIA_BUCKET_ID, "media/large", "start", IAT - timedelta(hours=5))


def _early_hide(platform: Platform) -> None:
    platform.put(MEDIA_BUCKET_ID, "media/1", "upload", IAT - timedelta(days=2))
    platform.put(MEDIA_BUCKET_ID, "media/1", "hide", STOPPED + timedelta(hours=2))


def _no_stop_time(platform: Platform) -> None:
    platform.deletions = [Platform.deletion(DELETED, stopped=None)]


@pytest.mark.parametrize(("arrange", "now"), [
    (_current_file, PURGE_AFTER + timedelta(days=1, minutes=1)),
    (_cell_key, PURGE_AFTER + timedelta(days=1, minutes=1)),
    (_hidden_upload, BOUND + timedelta(minutes=1)),
    (_unfinished_large_file, BOUND + timedelta(minutes=1)),
    (_early_hide, IAT + timedelta(days=2)),
    (_no_stop_time, PURGE_AFTER),
], ids=["a current file a day after purge_after", "a key a day after purge_after",
        "an upload entry after the version bound", "a start entry after the version bound",
        "a hide inside the early-hide window", "no stop time at purge_after"])
def test_each_anomaly_condition_fires(arrange: Any, now: datetime) -> None:
    """Defect: an executor stalls, the provider never deletes a version, an executor hides before the
    grace ends, or cellctl withholds its report that the cell stopped, and the operator is not told."""
    platform = Platform()
    arrange(platform)

    fake, code, _ = platform.run(now)

    assert code == 1
    assert cell_alerts(fake)["CELL_DELETION_ANOMALY"] is True


@pytest.mark.parametrize("hidden_at", [STOPPED + timedelta(minutes=59), PURGE_AFTER - timedelta(minutes=30)],
                         ids=["before the stop time plus the margin", "within the margin before purge_after"])
def test_a_hide_by_the_live_cell_or_inside_the_skew_margin_raises_no_anomaly(hidden_at: datetime) -> None:
    """Defect: the live cell's own prune, or an executor whose clock runs a little fast, pages the
    operator about an early deletion that did not happen."""
    platform = Platform()
    platform.put(MEDIA_BUCKET_ID, "media/1", "upload", IAT - timedelta(days=2))
    platform.put(MEDIA_BUCKET_ID, "media/1", "hide", hidden_at)

    fake, code, _ = platform.run(PURGE_AFTER + timedelta(hours=2))

    assert (code, cell_alerts(fake)["CELL_DELETION_ANOMALY"]) == (0, False)


def _backup_listing_fails(platform: Platform) -> None:
    platform.listing[BACKUP_BUCKET_ID] = 503


def _media_listing_reaches_the_page_cap(platform: Platform) -> None:
    platform.listing[MEDIA_BUCKET_ID] = {"files": [], "nextFileName": "cells/x", "nextFileId": "fixture-cursor"}


def _backup_list_key_refused(platform: Platform) -> None:
    platform.refused_key_ids.add(BACKUP_LIST_KEY_ID)


def _key_listing_fails(platform: Platform) -> None:
    platform.key_listing = 503


@pytest.mark.parametrize("fail", [_backup_listing_fails, _media_listing_reaches_the_page_cap,
                                  _backup_list_key_refused, _key_listing_fails],
                         ids=["backup listing fails", "media listing reaches the page cap",
                              "backup list key refused", "key listing fails"])
def test_a_run_that_could_not_read_everything_changes_no_cell(fail: Any) -> None:
    """Defect: a partial read looks like an empty bucket or a missing key, and the watcher resolves the
    anomaly alert of a cell whose purge stalled."""
    platform = Platform()
    _current_file(platform)
    fail(platform)

    fake, code, _ = platform.run(PURGE_AFTER + timedelta(days=2))

    assert code == 1
    assert cell_alerts(fake) == {}
    assert fake.alerts()["DELETION_LISTING_FAILURE"] is True


def test_a_cell_past_its_window_gets_no_transition_so_its_anomaly_alert_stays() -> None:
    """Defect: the watcher keeps a stalled cell for ever and resolves its alert by mistake, or it sends
    a resolution when the cell leaves its window."""
    platform = Platform()
    _hidden_upload(platform)

    fake, code, _ = platform.run(BOUND + timedelta(days=1, minutes=1))

    assert (code, cell_alerts(fake)) == (0, {})


def test_a_purge_that_a_hold_delays_past_the_window_is_still_watched_to_its_end() -> None:
    """Defect: a hold or an edge outage outlasts the window from purge_after, and the purge that follows
    its release runs unwitnessed, or its fresh hides read as versions overdue for deletion."""
    platform = Platform()
    _current_file(platform)
    released = BOUND + timedelta(days=10)

    fake, _, _ = platform.run(released)
    assert cell_alerts(fake) == {"CELL_DELETION_PENDING": True, "CELL_DELETION_HIDDEN": False,
                                 "CELL_DELETION_ANOMALY": True}

    platform.put(BACKUP_BUCKET_ID, "restic/data/1", "hide", released + timedelta(minutes=5))
    fake, code, _ = platform.run(released + timedelta(hours=2))
    assert (code, cell_alerts(fake)) == (0, {"CELL_DELETION_PENDING": False, "CELL_DELETION_HIDDEN": True,
                                             "CELL_DELETION_ANOMALY": False})


def test_the_hide_budget_skips_a_deleted_cells_hides_and_still_counts_a_live_cells() -> None:
    """Defect: every purge pages the operator with a hide burst; or a burst on a live cell hides
    behind a deletion."""
    platform = Platform()
    for number in range(25):
        platform.put(MEDIA_BUCKET_ID, f"media/{number}", "hide", PURGE_AFTER + timedelta(minutes=number))
    for number in range(3):
        platform.put(MEDIA_BUCKET_ID, f"media/{number}", "hide", PURGE_AFTER, cell=LIVE)

    fake, _, out = platform.run(PURGE_AFTER + timedelta(hours=2))

    assert fake.alerts()["fixture:MEDIA_HIDE_BURST"] is False
    assert "account fixture: 3 media hides in the window" in out


@pytest.mark.parametrize(("cell", "expected"), [(DELETED, set()), (LIVE, {"fixture:PURGE_KEY_UNEXPECTED"})],
                         ids=["deleted cell", "live cell"])
def test_a_purge_key_is_accepted_only_for_a_cell_in_the_deletion_set(cell: str, expected: set[str]) -> None:
    """Defect: a key that can hide a live cell's backups passes unreported, or every purge pages the
    operator as key drift."""
    platform = Platform()
    platform.keys.append(cell_key(prefix=f"cells/{cell}/", capabilities=PURGE_CAPABILITIES))

    fake, _, _ = platform.run(PURGE_AFTER + timedelta(hours=2))

    assert account_alerts(fake) == expected


def _endpoint_fails(platform: Platform) -> None:
    platform.deletions = 503


def _entry_malformed(platform: Platform) -> None:
    platform.deletions = [{**Platform.deletion(DELETED), "purge_after": "soon"}]


def _url_missing(platform: Platform) -> None:
    del platform.env["KEY_WATCHER_DELETIONS_URL"]


@pytest.mark.parametrize("unreadable", [_endpoint_fails, _entry_malformed, _url_missing],
                         ids=["endpoint fails", "entry malformed", "URL secret missing"])
def test_an_unreadable_deletion_set_counts_every_hide_and_reports_every_purge_key(unreadable: Any) -> None:
    """Defect: without the set, the watcher trusts that a purge is a deletion, so a compromised executor
    could hide a live cell's files unseen; or it resolves a cell's alerts it cannot judge."""
    platform = Platform()
    platform.keys.append(cell_key(prefix=f"cells/{DELETED}/", capabilities=PURGE_CAPABILITIES))
    for number in range(25):
        platform.put(MEDIA_BUCKET_ID, f"media/{number}", "hide", PURGE_AFTER + timedelta(minutes=number))
    unreadable(platform)

    fake, code, _ = platform.run(PURGE_AFTER + timedelta(hours=2))

    assert code == 1
    assert account_alerts(fake) == {"DELETIONS_UNKNOWN", "fixture:MEDIA_HIDE_BURST", "fixture:PURGE_KEY_UNEXPECTED"}
    assert cell_alerts(fake) == {}


def test_the_public_log_shows_counts_and_no_cell_id() -> None:
    """Defect: the public CI log tells anyone which cells were deleted and when."""
    platform = Platform()
    platform.deletions = [Platform.deletion(DELETED), Platform.deletion(LIVE, stopped=None)]
    _current_file(platform)

    fake, _, out = platform.run(PURGE_AFTER + timedelta(days=2))

    assert "deletions: 2 in the set, 2 watched: 1 pending, 0 hidden, 1 confirmed, 2 anomalous" in out
    assert [cell for cell in (DELETED, LIVE) if cell in out] == []
    assert cell_alerts(fake, DELETED) and cell_alerts(fake, LIVE)


@pytest.mark.parametrize("mutate", [
    lambda pinned: pinned["accounts"][0].update(per_cell=None),
    lambda pinned: pinned["accounts"][0].pop("media"),
    lambda pinned: pinned["accounts"][0]["buckets"][MEDIA_BUCKET_ID].update(lifecycleRules=[]),
], ids=["account has no per-cell shape", "media account has no media watch",
        "media bucket deletes no hidden version"])
def test_a_deletion_watch_that_cannot_compute_its_window_fails_loudly(mutate: Any) -> None:
    """Defect: a pinned set that names no backup bucket or no media grace starts a watcher that
    computes every window wrongly, instead of failing the run."""
    platform = Platform()
    mutate(platform.pinned)

    fake, code, _ = platform.run(PURGE_AFTER)

    assert (code, fake.sent) == (2, [])


# --- lock-cloud-backups-against-deletion D2: the backup lock watch ------------------

LOCK_NOW = datetime(2026, 11, 20, 3, 0, tzinfo=UTC)
# The pinned bucket default retention is 30 days, so a lock is long when it ends more than 31 days ahead.
LOCK_TOKENS = {"BACKUP_LOCK_MISSING", "BACKUP_LOCK_SHORT", "BACKUP_LOCK_LONG", "BACKUP_LOCK_UNKNOWN"}
LOCK_CLEAR = dict.fromkeys(LOCK_TOKENS, False)


def backup_version(name: str, action: str, uploaded: datetime, *, retain_until: datetime | None = None,
                   readable: bool = True, mode: str = "compliance") -> dict[str, Any]:
    """One backup version in B2's v4 file shape, as both listings return it. Only an upload carries
    `fileRetention`: the key's `readFileRetentions` capability decides whether B2 shows its value."""
    stamp = int(uploaded.timestamp() * 1000)
    entry: dict[str, Any] = {
        "accountId": ACCOUNT_ID, "action": action, "bucketId": BACKUP_BUCKET_ID,
        "contentLength": 0 if action == "hide" else 512, "fileId": f"fixture-file-{name}-{action}-{stamp}",
        "fileName": f"cells/{DELETED}/{name}", "uploadTimestamp": stamp,
    }
    if action == "upload":
        until = None if retain_until is None else int(retain_until.timestamp() * 1000)
        value = {"mode": mode if until else None, "retainUntilTimestamp": until}
        entry["fileRetention"] = {"isClientAuthorizedToRead": readable, "value": value if readable else None}
    return entry


def lock_platform(*versions: dict[str, Any]) -> Platform:
    """The deletion watch with the backup lock watch pinned over it, an empty deletion set, so that
    the lock listing is the only listing of the backup bucket, and these versions in the bucket."""
    platform = Platform()
    platform.pinned["deletions"]["backup_lock"] = {"margin_days": 23}
    platform.deletions = []
    platform.files[BACKUP_BUCKET_ID] = list(versions)
    return platform


def locked_until(days: float) -> dict[str, Any]:
    """A current pack that was written a week ago and whose lock now ends `days` ahead."""
    return backup_version(f"data/{days}", "upload", LOCK_NOW - timedelta(days=7),
                          retain_until=LOCK_NOW + timedelta(days=days))


def lock_alerts(fake: FakeTransport) -> dict[str, bool | None]:
    return {name: fake.alerts().get(name) for name in LOCK_TOKENS}


@pytest.mark.parametrize("short", [
    locked_until(22.9),
    {**locked_until(5), "fileName": "outside-the-cell-prefixes"},
], ids=["a lock that ends inside the margin", "a short lock outside every cell prefix"])
def test_a_compliance_lock_that_ends_inside_the_margin_alerts_short(short: dict[str, Any]) -> None:
    """Defect: the lock extender skipped a version, or a run failed, and nobody learns that a mass
    deletion would now leave less than the margin to recover."""
    platform = lock_platform(locked_until(29), short)

    fake, code, out = platform.run(LOCK_NOW)

    assert lock_alerts(fake) == {**LOCK_CLEAR, "BACKUP_LOCK_SHORT": True}
    assert code == 1
    assert "backup lock: BACKUP_LOCK_SHORT\n" in out
    # The public log shows no count, and names no cell, file or time.
    assert [text for text in ("current", DELETED, "fixture-file-", "data/", "outside-") if text in out] == []


@pytest.mark.parametrize("missing", [
    backup_version("data/unlocked", "upload", LOCK_NOW - timedelta(days=7)),
    backup_version("data/governance", "upload", LOCK_NOW - timedelta(days=7),
                   retain_until=LOCK_NOW + timedelta(days=29), mode="governance"),
    backup_version("data/governance-long", "upload", LOCK_NOW - timedelta(days=7),
                   retain_until=LOCK_NOW + timedelta(days=40), mode="governance"),
], ids=["a version with no lock", "a governance lock, which a bypass key can lift",
        "a governance lock beyond the retention period, which is no irreversible runaway"])
def test_a_current_version_with_no_lock_or_a_governance_lock_alerts_missing_and_not_short_or_long(
    missing: dict[str, Any],
) -> None:
    """Defect: an upload without the bucket's default lock, or one the extender never converted, stays
    deletable, and nobody learns that a mass deletion would leave nothing to recover."""
    platform = lock_platform(locked_until(29), missing)

    fake, code, out = platform.run(LOCK_NOW)

    assert lock_alerts(fake) == {**LOCK_CLEAR, "BACKUP_LOCK_MISSING": True}
    assert code == 1
    assert "backup lock: BACKUP_LOCK_MISSING\n" in out


def test_a_missing_lock_and_a_short_lock_in_one_run_raise_both_alerts() -> None:
    """Defect: one short alert covers both states, so a missing lock that stays active hides the short locks
    of a later refused run, which the receiver would not email again."""
    unlocked = backup_version("data/unlocked", "upload", LOCK_NOW - timedelta(days=7))
    platform = lock_platform(unlocked, locked_until(5))

    fake, _, out = platform.run(LOCK_NOW)

    assert lock_alerts(fake) == {**LOCK_CLEAR, "BACKUP_LOCK_MISSING": True, "BACKUP_LOCK_SHORT": True}
    assert "backup lock: BACKUP_LOCK_MISSING, BACKUP_LOCK_SHORT\n" in out


def test_an_explicit_unlocked_mode_without_a_deadline_alerts_missing() -> None:
    unlocked = backup_version("data/unlocked", "upload", LOCK_NOW - timedelta(days=7))
    del unlocked["fileRetention"]["value"]["retainUntilTimestamp"]

    fake, _, _ = lock_platform(unlocked).run(LOCK_NOW)

    assert lock_alerts(fake) == {**LOCK_CLEAR, "BACKUP_LOCK_MISSING": True}


def test_a_current_version_locked_beyond_the_retention_period_alerts_long() -> None:
    """Defect: a runaway extension that cannot be undone goes unseen until the storage bill shows it."""
    platform = lock_platform(locked_until(30), locked_until(32))

    fake, code, out = platform.run(LOCK_NOW)

    assert lock_alerts(fake) == {**LOCK_CLEAR, "BACKUP_LOCK_LONG": True}
    assert code == 1
    assert "backup lock: BACKUP_LOCK_LONG\n" in out


def test_locks_from_the_margin_to_the_retention_period_plus_a_day_raise_no_lock_alert() -> None:
    """Defect: a version that the extender kept as designed pages the operator, so the alert means nothing."""
    platform = lock_platform(locked_until(23.1), locked_until(30), locked_until(30.9))

    fake, code, out = platform.run(LOCK_NOW)

    assert lock_alerts(fake) == LOCK_CLEAR
    assert code == 0
    assert "backup lock: clear\n" in out


def test_a_name_whose_newest_version_is_a_hide_marker_has_no_current_version() -> None:
    """Defect: a pack that restic deleted, and whose old upload is still locked for a few days, pages the
    operator, because the extender rightly skips it."""
    gone = backup_version("data/gone", "upload", LOCK_NOW - timedelta(days=20),
                          retain_until=LOCK_NOW + timedelta(days=5))
    hidden = backup_version("data/gone", "hide", LOCK_NOW - timedelta(days=2))
    platform = lock_platform(gone, hidden, locked_until(29))

    fake, code, out = platform.run(LOCK_NOW)

    assert lock_alerts(fake) == LOCK_CLEAR
    assert code == 0
    assert "backup lock: clear\n" in out


def test_a_lock_listing_of_several_pages_is_read_in_full() -> None:
    """Defect: the names listing pages by name alone, and a cursor that follows the versions listing
    stops after the first page, so the watch reads clear without having read the rest."""
    platform = lock_platform(locked_until(29), locked_until(5))
    platform.name_page_size = 1

    fake, _, _ = platform.run(LOCK_NOW)

    assert lock_alerts(fake) == {**LOCK_CLEAR, "BACKUP_LOCK_SHORT": True}
    pages = [json.loads(raw) for name, _, raw in fake.sent if name == "b2_list_file_names"]
    assert [sorted(page) for page in pages] == [["bucketId", "maxFileCount"],
                                                ["bucketId", "maxFileCount", "startFileName"]]


@pytest.mark.parametrize("bad_leaf", [False, True])
def test_parallel_lock_watch_preserves_observed_problems_and_needs_complete_coverage_to_clear(
    monkeypatch, bad_leaf: bool,
) -> None:
    monkeypatch.syspath_prepend(str(ROOT / "infra/key-custodian/src"))
    platform = lock_platform()
    platform.pinned["deletions"]["backup_lock"]["parallel_listing"] = True

    def list_names(request):
        body = json.loads(request.data)
        prefix, delimiter = body.get("prefix", ""), body.get("delimiter")
        if (prefix, delimiter) == ("", "/"):
            entries = [{"fileName": "cells/", "action": "folder"},
                       {**locked_until(5), "fileName": "outside-cells"}]
        elif (prefix, delimiter) == ("cells/", "/"):
            entries = [{"fileName": CELL_PREFIX, "action": "folder"}]
        else:
            assert (prefix, delimiter) == (CELL_PREFIX, None)
            if bad_leaf:
                return {"files": [{**locked_until(29), "fileName": "outside-prefix"}], "nextFileName": None}
            entries = [{**locked_until(29), "fileName": f"{CELL_PREFIX}pack"}]
        return {"files": entries, "nextFileName": None}

    monkeypatch.setattr(platform, "_list_names", list_names)
    fake, _, _ = platform.run(LOCK_NOW)

    assert lock_alerts(fake) == {
        "BACKUP_LOCK_UNKNOWN": bad_leaf, "BACKUP_LOCK_SHORT": True,
        "BACKUP_LOCK_MISSING": None if bad_leaf else False,
        "BACKUP_LOCK_LONG": None if bad_leaf else False,
    }


@pytest.mark.parametrize("malformed_root", [False, True])
def test_parallel_lock_watch_reports_a_lock_before_a_malformed_entry_on_the_same_page(
    monkeypatch, malformed_root: bool,
) -> None:
    monkeypatch.syspath_prepend(str(ROOT / "infra/key-custodian/src"))
    platform = lock_platform()
    platform.pinned["deletions"]["backup_lock"]["parallel_listing"] = True

    def list_names(request):
        prefix = json.loads(request.data).get("prefix", "")
        if prefix == "" and not malformed_root:
            entries = [{"fileName": "cells/", "action": "folder"}]
        elif prefix == "cells/":
            entries = [{"fileName": CELL_PREFIX, "action": "folder"}]
        else:
            entries = [{**locked_until(5), "fileName": f"{prefix}pack"},
                       {"fileName": "unexpected", "action": "folder"}]
        return {"files": entries, "nextFileName": None}

    monkeypatch.setattr(platform, "_list_names", list_names)
    fake, _, _ = platform.run(LOCK_NOW)

    assert lock_alerts(fake) == {"BACKUP_LOCK_UNKNOWN": True, "BACKUP_LOCK_SHORT": True,
                                 "BACKUP_LOCK_MISSING": None, "BACKUP_LOCK_LONG": None}


def test_parallel_lock_watch_reads_a_leaf_beyond_the_flat_page_limit(monkeypatch) -> None:
    monkeypatch.syspath_prepend(str(ROOT / "infra/key-custodian/src"))
    platform = lock_platform()
    platform.pinned["deletions"]["backup_lock"]["parallel_listing"] = True

    def list_names(request):
        body = json.loads(request.data)
        prefix = body.get("prefix", "")
        if prefix == "":
            return {"files": [{"fileName": "cells/", "action": "folder"}], "nextFileName": None}
        if prefix == "cells/":
            return {"files": [{"fileName": CELL_PREFIX, "action": "folder"}], "nextFileName": None}
        assert prefix == CELL_PREFIX
        name = body.get("startFileName", f"{CELL_PREFIX}000")
        page = int(name.removeprefix(CELL_PREFIX))
        lock = locked_until(5 if page == 250 else 29)
        return {"files": [{**lock, "fileName": name}],
                "nextFileName": f"{CELL_PREFIX}{page + 1:03d}" if page < 250 else None}

    monkeypatch.setattr(platform, "_list_names", list_names)
    fake, _, _ = platform.run(LOCK_NOW)

    assert lock_alerts(fake) == {**LOCK_CLEAR, "BACKUP_LOCK_SHORT": True}


@pytest.mark.parametrize("final_status", [200, 503], ids=["late-final-page", "retry-after-deadline"])
def test_parallel_lock_watch_withholds_clears_after_the_listing_deadline(monkeypatch, final_status: int) -> None:
    monkeypatch.syspath_prepend(str(ROOT / "infra/key-custodian/src"))
    platform = lock_platform()
    platform.pinned["deletions"]["backup_lock"]["parallel_listing"] = True
    clock = 0.0
    timeouts: list[float] = []
    original_open = FakeTransport.open

    def open_request(self, request, *, timeout):
        if request.full_url.endswith("/b2_list_file_names"):
            timeouts.append(timeout)
        return original_open(self, request, timeout=watcher.TIMEOUT_SECONDS)

    def list_names(request):
        nonlocal clock
        if "startFileName" not in json.loads(request.data):
            clock = watcher.LOCK_LISTING_SECONDS - 1
            return {"files": [{**locked_until(5), "fileName": "first"}], "nextFileName": "second"}
        clock = watcher.LOCK_LISTING_SECONDS + 1
        if len(timeouts) == 2 and final_status == 503:
            return 503
        return {"files": [], "nextFileName": None}

    monkeypatch.setattr(watcher, "time", SimpleNamespace(monotonic=lambda: clock))
    monkeypatch.setattr(FakeTransport, "open", open_request)
    monkeypatch.setattr(platform, "_list_names", list_names)
    fake, _, _ = platform.run(LOCK_NOW)

    assert lock_alerts(fake) == {"BACKUP_LOCK_UNKNOWN": True, "BACKUP_LOCK_SHORT": True,
                                 "BACKUP_LOCK_MISSING": None, "BACKUP_LOCK_LONG": None}
    assert timeouts == [watcher.TIMEOUT_SECONDS, 1]


def _lock_listing_fails(platform: Platform) -> None:
    platform.name_listing[BACKUP_BUCKET_ID] = 503


def _lock_listing_reaches_the_page_cap(platform: Platform) -> None:
    platform.name_listing[BACKUP_BUCKET_ID] = {"files": [], "nextFileName": "cells/x"}


@pytest.mark.parametrize("fail", [_lock_listing_fails, _lock_listing_reaches_the_page_cap, _backup_list_key_refused],
                         ids=["the listing fails", "the listing reaches the page cap", "the backup list key is refused"])
def test_a_lock_watch_that_found_no_readable_versions_reports_only_unknown(fail: Any) -> None:
    """A blind watch must not send a clear state for any lock alert."""
    platform = lock_platform(locked_until(5), locked_until(32))
    fail(platform)

    fake, code, out = platform.run(LOCK_NOW)

    assert lock_alerts(fake) == {"BACKUP_LOCK_MISSING": None, "BACKUP_LOCK_SHORT": None, "BACKUP_LOCK_LONG": None,
                                 "BACKUP_LOCK_UNKNOWN": True}
    assert code == 1
    assert "backup lock: BACKUP_LOCK_UNKNOWN\n" in out


@pytest.mark.parametrize("failure", ["unreadable retention", "missing cursor"])
def test_a_partial_watch_keeps_observed_failures_and_sends_no_clear_states(failure: str) -> None:
    missing = backup_version("data/unlocked", "upload", LOCK_NOW - timedelta(days=7))
    short = locked_until(5)
    platform = lock_platform(missing, short)
    if failure == "unreadable retention":
        unreadable = backup_version("data/0", "upload", LOCK_NOW - timedelta(days=7), readable=False)
        platform.files[BACKUP_BUCKET_ID].append(unreadable)
    else:
        platform.name_listing[BACKUP_BUCKET_ID] = {"files": [missing, short]}

    fake, code, _ = platform.run(LOCK_NOW)

    assert lock_alerts(fake) == {
        "BACKUP_LOCK_UNKNOWN": True, "BACKUP_LOCK_MISSING": True, "BACKUP_LOCK_SHORT": True, "BACKUP_LOCK_LONG": None,
    }
    assert code == 1


def test_a_pinned_set_without_a_backup_lock_lists_no_locks_and_sends_no_lock_token() -> None:
    """Defect: the check runs before the lock extender has run, and every pack older than 7 days is short."""
    platform = lock_platform(locked_until(5))
    del platform.pinned["deletions"]["backup_lock"]

    fake, code, out = platform.run(LOCK_NOW)

    assert "b2_list_file_names" not in fake.endpoints()
    assert LOCK_TOKENS & set(fake.alerts()) == set()
    assert (code, "backup lock" in out) == (0, False)


@pytest.mark.parametrize("backup_lock", [
    {},
    {"margin_days": 0},
    {"margin_days": 23.5},
    {"margin_days": True},
    {"margin_days": 23, "run_hours": 6},
    {"margin_days": 29},
], ids=["no margin_days", "a zero margin", "a fractional margin", "a boolean margin", "the run window, which the watcher no longer takes",
        "a margin within a day of the 30-day retention"])
def test_a_backup_lock_that_is_not_a_whole_margin_in_days_fails_loudly(backup_lock: dict[str, Any]) -> None:
    """Defect: a pinned set whose margin is missing or out of range starts a watcher that judges every
    version wrongly, instead of failing the run; or a run window that nothing reads gives false comfort."""
    platform = lock_platform()
    platform.pinned["deletions"]["backup_lock"] = backup_lock

    fake, code, _ = platform.run(LOCK_NOW)

    assert (code, fake.sent) == (2, [])


# --- make-cloud-cells-operator-resistant D2: the control-database backup watch -----------------

CONTROL_BUCKET_ID = "fixturecontrolbucketid1"
CONTROL_PREFIX = "fixture-repo/backup/main/20"
CONTROL_KEY_ID_ENV, CONTROL_KEY_ENV = "WATCHER_FIXTURE_CONTROL_KEY_ID", "WATCHER_FIXTURE_CONTROL_KEY"
CONTROL_KEY_ID, CONTROL_KEY = "0050000000000fixturecontrol1", "K005fixturecontrolsecret"
CONTROL_TOKENS = {"CONTROL_BACKUP_STALE", "CONTROL_BACKUP_LISTING_FAILURE", "CONTROL_BACKUP_RULES_DRIFT"}
CONTROL_RULES = [
    {"fileNamePrefix": f"{CONTROL_PREFIX}", "daysFromUploadingToHiding": 30, "daysFromHidingToDeleting": 1,
     "daysFromStartingToCancelingUnfinishedLargeFiles": 1},
    {"fileNamePrefix": "fixture-repo/backup/main/backup.", "daysFromUploadingToHiding": None,
     "daysFromHidingToDeleting": 1, "daysFromStartingToCancelingUnfinishedLargeFiles": 1},
]


def control_backup_environment(**pinned: Any) -> dict[str, str]:
    env = environment(account(per_cell=False))
    document = json.loads(env["KEY_WATCHER_PINNED_SET"])
    document["control_backup"] = {"bucket_id": CONTROL_BUCKET_ID, "prefix": CONTROL_PREFIX,
                                  "key_id_env": CONTROL_KEY_ID_ENV, "key_env": CONTROL_KEY_ENV,
                                  "max_age_hours": 36, "lifecycle_rules": CONTROL_RULES, **pinned}
    return {**env, "KEY_WATCHER_PINNED_SET": json.dumps(document), CONTROL_KEY_ID_ENV: CONTROL_KEY_ID,
            CONTROL_KEY_ENV: CONTROL_KEY}


def control_backup_transport(*pages: list[float], unfinished: list[float] = (),
                             rules: list[dict[str, Any]] | None = None) -> FakeTransport:
    """A clean account whose control-database backup prefix lists these pages of finished backups, each as its
    manifest's age in hours. `unfinished` adds, to the last page, a backup that stopped halfway: a data file
    and a manifest copy of each age, with no manifest. The control bucket answers only a listing that names it,
    with `rules` (default: the pinned rules)."""
    outcomes = []
    for number, ages in enumerate(pages, start=1):
        last = number == len(pages)
        names = [(f"{CONTROL_PREFIX}{number}{index}01-010000F/backup.manifest", age) for index, age in enumerate(ages)]
        if last:
            names += [(f"{CONTROL_PREFIX}99999-010000F/{leaf}", age) for age in unfinished
                      for leaf in ("pg_data/base/1/1259.gz", "backup.manifest.copy")]
        files = [{"accountId": ACCOUNT_ID, "action": "upload", "bucketId": CONTROL_BUCKET_ID, "contentLength": 512,
                  "fileId": f"fixture-file-{number}-{index}", "fileName": name,
                  "uploadTimestamp": NOW_MS - int(age * HOUR_MS)} for index, (name, age) in enumerate(names)]
        outcomes.append({"files": files, "nextFileName": None if last else f"{CONTROL_PREFIX}/page-{number}"})
    fake = transport()
    fake._outcomes["b2_list_file_names"] = outcomes or [{"files": [], "nextFileName": None}]
    account_buckets = fake._outcomes["b2_list_buckets"][0]
    control = {"bucketId": CONTROL_BUCKET_ID, "bucketName": "fixture-control-db",
               "lifecycleRules": CONTROL_RULES if rules is None else rules}

    def buckets(request: Any) -> dict[str, Any]:
        named = json.loads(request.data).get("bucketId") == CONTROL_BUCKET_ID
        return {"buckets": [control]} if named else account_buckets

    fake._outcomes["b2_list_buckets"] = [buckets]
    return fake


@pytest.mark.parametrize(("newest_hours", "stale"), [(35, False), (37, True)])
def test_a_control_backup_older_than_the_pinned_age_alerts_and_a_newer_one_stays_silent(
    newest_hours: float, stale: bool,
) -> None:
    """Defect: the nightly backup stops, and nobody hears until the bucket's age rule has hidden the last set.
    The newest file sits on the second page after an older one, so a watcher that read only the first page, or
    the first file, would judge the wrong age."""
    fake = control_backup_transport([80, 60], [newest_hours, 70])

    code, out, _ = run(control_backup_environment(), fake)

    assert fake.alerts()["CONTROL_BACKUP_STALE"] is stale
    assert fake.alerts()["CONTROL_BACKUP_LISTING_FAILURE"] is False
    assert fake.alerts()["CONTROL_BACKUP_RULES_DRIFT"] is False
    assert code == (1 if stale else 0)
    assert f"control backup: {'CONTROL_BACKUP_STALE' if stale else 'clear'}\n" in out
    listing = json.loads(next(raw for endpoint, _, raw in fake.sent if endpoint == "b2_list_file_names"))
    assert (listing["bucketId"], listing["prefix"]) == (CONTROL_BUCKET_ID, CONTROL_PREFIX)


@pytest.mark.parametrize(("change", "drift"), [
    ("the same rules in another order", False),
    ("an age rule raised to 3650 days", True),
    ("a rule removed", True),
])
def test_control_backup_rules_that_differ_from_the_pinned_rules_alert(change: str, drift: bool) -> None:
    """Defect: a rule change between two renders leaves cellctl recording dates that no rule enforces, with no
    alert. The key is restricted to the bucket, so its listing must name the bucket or the provider refuses it."""
    rules = {"the same rules in another order": list(reversed(CONTROL_RULES)),
             "an age rule raised to 3650 days": [{**CONTROL_RULES[0], "daysFromUploadingToHiding": 3650},
                                                 CONTROL_RULES[1]],
             "a rule removed": CONTROL_RULES[:1]}[change]
    fake = control_backup_transport([20], rules=rules)

    code, _, _ = run(control_backup_environment(), fake)

    assert fake.alerts()["CONTROL_BACKUP_RULES_DRIFT"] is drift, change
    assert code == (1 if drift else 0)
    assert any(endpoint == "b2_list_buckets" and json.loads(raw).get("bucketId") == CONTROL_BUCKET_ID
               for endpoint, _, raw in fake.sent)


def test_a_backup_that_stopped_halfway_does_not_read_as_fresh() -> None:
    """Defect: the nightly backup fails after it uploaded some files, every night, and the watcher reads those
    files as a fresh backup while the last finished one ages towards the bucket's age rule."""
    fake = control_backup_transport([40], unfinished=[1])

    code, _, _ = run(control_backup_environment(), fake)

    assert (code, fake.alerts()["CONTROL_BACKUP_STALE"]) == (1, True)


def test_a_backup_prefix_with_no_file_is_stale() -> None:
    """Defect: a prefix emptied by a wrong path, or by lost backups, reads as 'no newer file' and stays silent."""
    fake = control_backup_transport([])

    code, _, _ = run(control_backup_environment(), fake)

    assert (code, fake.alerts()["CONTROL_BACKUP_STALE"]) == (1, True)


@pytest.mark.parametrize("blind", ["the key is missing", "the listing is refused"])
def test_a_blind_control_backup_watch_alerts_and_clears_no_stale_state(blind: str) -> None:
    """Defect: a revoked list key switches the freshness alert off, or clears a live one, while the backup is
    stale."""
    fake = control_backup_transport([1])
    env = control_backup_environment()
    if blind == "the key is missing":
        del env[CONTROL_KEY_ENV]
    else:
        fake._outcomes["b2_list_file_names"] = [401]

    code, out, _ = run(env, fake)

    assert code == 1
    assert fake.alerts()["CONTROL_BACKUP_LISTING_FAILURE"] is True
    assert "CONTROL_BACKUP_STALE" not in fake.alerts()
    assert "CONTROL_BACKUP_RULES_DRIFT" not in fake.alerts()
    assert "control backup: CONTROL_BACKUP_LISTING_FAILURE\n" in out


def test_the_control_backup_output_names_no_bucket_prefix_or_key() -> None:
    """Defect: the public CI log names the control-database bucket, its repository path or its key."""
    fake = control_backup_transport([40])

    _, out, err = run(control_backup_environment(), fake)

    assert [item for item in (CONTROL_BUCKET_ID, CONTROL_PREFIX, CONTROL_KEY_ID, CONTROL_KEY, "fixture-file-")
            if item in out + err] == []


def test_a_pinned_set_without_a_control_backup_watch_lists_nothing_and_sends_no_control_token() -> None:
    """Defect: a pinned set written before the watch existed starts alerting, or fails to parse."""
    fake = transport()

    code, out, _ = run(environment(account(per_cell=False)), fake)

    assert (code, "b2_list_file_names" in fake.endpoints(), CONTROL_TOKENS & set(fake.alerts())) == (0, False, set())
    assert "control backup" not in out


@pytest.mark.parametrize("pinned", [{"max_age_hours": 0}, {"max_age_hours": 36.5}, {"max_age_hours": True},
                                    {"prefix": ""}, {"key_env": "not an env name"}, {"lifecycle_rules": []}])
def test_a_control_backup_watch_that_cannot_judge_age_fails_loudly(pinned: dict[str, Any]) -> None:
    """Defect: a zero or fractional age pins a watch that alerts on every run or never, instead of failing."""
    fake = transport()

    code, _, _ = run(control_backup_environment(**pinned), fake)

    assert (code, fake.sent) == (2, [])

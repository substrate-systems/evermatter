"""The key-retention render: what it writes for cellctl, and what makes it refuse.

HTTP is injected at the transport. `Provider` stands in for urllib's opener and answers the B2 native
API v4 calls that the render makes, with one account per list-only key.
"""

from __future__ import annotations

import base64
import importlib.util
import io
import json
import sys
import urllib.error
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType
from typing import Any

import jsonschema
import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "infra/scripts"
READBACK = datetime(2026, 12, 2, 9, 30, tzinfo=UTC)
DAY = 86_400

# The bucket names, key IDs and account IDs are fixtures; a public log must carry none of them.
DATASTORE_BUCKET = "fixture-datastore-bucket"
CONTROL_BUCKET = "fixture-control-bucket"
CELL_DATA_BUCKET = "fixture-cell-data-bucket"
KEY_IDS = {"durability": "fixturekeyid-durability", "cell-data": "fixturekeyid-celldata",
           "control-durability": "fixturekeyid-control"}
KEYS = {root: f"fixturekey-{root}" for root in KEY_IDS}
ACCOUNT_IDS = {root: f"fixtureaccount-{root}" for root in KEY_IDS}


def _load_render() -> ModuleType:
    if str(SCRIPTS) not in sys.path:
        sys.path.insert(0, str(SCRIPTS))
    path = SCRIPTS / "render_key_retention_sources.py"
    spec = importlib.util.spec_from_file_location("render_key_retention_sources_under_test", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


render = _load_render()


def environment() -> dict[str, str]:
    accounts = {"durability": render.DURABILITY, "cell-data": render.CELL_DATA,
                "control-durability": render.CONTROL_DURABILITY}
    return {name: value for root, account in accounts.items()
            for name, value in ((account.key_id_env, KEY_IDS[root]), (account.key_env, KEYS[root]))}


def rule(prefix: str, hide: int | None, delete: int | None, *, cancel: int | None = 1) -> dict[str, Any]:
    return {"fileNamePrefix": prefix, "daysFromUploadingToHiding": hide, "daysFromHidingToDeleting": delete,
            "daysFromStartingToCancelingUnfinishedLargeFiles": cancel}


def bucket(name: str, rules: list[dict[str, Any]], *, lock_days: int | None = None,
           lock_readable: bool = True, lock_unit: str = "days") -> dict[str, Any]:
    if lock_days is None:
        value = {"isFileLockEnabled": False, "defaultRetention": {"mode": None, "period": None}}
    else:
        value = {"isFileLockEnabled": True,
                 "defaultRetention": {"mode": "compliance", "period": {"duration": lock_days, "unit": lock_unit}}}
    return {"bucketId": f"id-{name}", "bucketName": name, "bucketType": "allPrivate", "lifecycleRules": rules,
            "fileLockConfiguration": {"isClientAuthorizedToRead": lock_readable, "value": value}}


def provider_buckets(**overrides: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    """The three accounts as Terraform applies them: 30 + 1 days and a one-day cancel on the datastore and the
    control database, a 14-day compliance lock, a delete-one-day-after-hide rule and a two-day cancel on the cell
    data bucket."""
    buckets = {
        "durability": bucket(DATASTORE_BUCKET, [rule("", 30, 1)]),
        "control-durability": bucket(CONTROL_BUCKET, [rule("db/backup/main/20", 30, 1),
                                                      rule("db/archive/main/1", 30, 1),
                                                      rule("db/backup/main/backup.", None, 1)]),
        "cell-data": bucket(CELL_DATA_BUCKET, [rule("", None, 1, cancel=2)], lock_days=14),
    }
    buckets.update(overrides)
    return {root: [found] for root, found in buckets.items()}


class _Response:
    def __init__(self, body: bytes) -> None:
        self._body = body

    def __enter__(self) -> _Response:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def read(self) -> bytes:
        return self._body


class Provider:
    """B2's v4 authorize and bucket-list calls, one account per list-only key."""

    def __init__(self, buckets: dict[str, list[dict[str, Any]]], *, refuse: str | None = None) -> None:
        self._buckets, self._refuse, self._sessions = buckets, refuse, {}

    def open(self, request: Any, /, *, timeout: float) -> _Response:
        url = request.full_url
        if url == "https://api.backblazeb2.com/b2api/v4/b2_authorize_account":
            key_id = base64.b64decode(request.get_header("Authorization").removeprefix("Basic ")).decode().split(":")[0]
            root = next(root for root, known in KEY_IDS.items() if known == key_id)
            if root == self._refuse:
                raise urllib.error.HTTPError(url, 401, "fixture", {}, None)  # type: ignore[arg-type]
            token = f"token-{root}"
            self._sessions[token] = root
            return _Response(json.dumps({"accountId": ACCOUNT_IDS[root], "authorizationToken": token,
                                         "apiInfo": {"storageApi": {"apiUrl": "https://api001.backblazeb2.com"}}}).encode())
        assert url == "https://api001.backblazeb2.com/b2api/v4/b2_list_buckets", url
        root = self._sessions[request.get_header("Authorization")]
        body = json.loads(request.data)
        assert body["accountId"] == ACCOUNT_IDS[root]
        # B2 refuses a key restricted to one bucket unless the listing names that bucket; the control-database
        # key is restricted so.
        if root == "control-durability" and "bucketName" not in body and "bucketId" not in body:
            raise urllib.error.HTTPError(url, 401, "fixture", {}, None)  # type: ignore[arg-type]
        named = [bucket for bucket in self._buckets[root] if body.get("bucketName") in (None, bucket["bucketName"])]
        return _Response(json.dumps({"buckets": named}).encode())


def write_outputs(directory: Path, *, retention: dict[str, Any] | None = None) -> dict[str, Path]:
    applied = {"schema_version": 1, "bucket_name": CONTROL_BUCKET, "backup_age_days": 30,
               "days_from_hiding_to_deleting": 1,
               "days_from_starting_to_canceling_unfinished_large_files": 1}
    documents = {
        "durability": {"etcd_snapshot_bucket_name": {"sensitive": False, "type": "string",
                                                     "value": DATASTORE_BUCKET}},
        "cell-data": {"cell_backup_bucket_name": {"sensitive": False, "type": "string", "value": CELL_DATA_BUCKET}},
        "control-durability": {"pgbackrest_retention": {"sensitive": False, "type": "object",
                                                        "value": retention or applied}},
    }
    paths = {}
    for root, document in documents.items():
        paths[root] = directory / f"{root}.json"
        paths[root].write_text(json.dumps(document))
    return paths


def run_render(directory: Path, provider: Provider, outputs: dict[str, Path], environ: dict[str, str] | None = None
               ) -> tuple[int, str, Path]:
    target = directory / "key-retention-sources.json"
    out, err = io.StringIO(), io.StringIO()
    arguments = [f"--{root}={path}" for root, path in outputs.items()] + [f"--output={target}"]
    code = render.run(arguments, environment() if environ is None else environ, provider,
                      lambda: READBACK, out, err)
    return code, out.getvalue() + err.getvalue(), target


def test_the_values_file_holds_each_window_with_the_provider_delay_and_the_readback_time(tmp_path: Path) -> None:
    """Defect: a window that omits the provider's delay, or counts a source from the wrong start, makes cellctl
    state a date earlier than the real expiry, and a later upgrade never corrects a date already recorded."""
    code, log, target = run_render(tmp_path, Provider(provider_buckets()), write_outputs(tmp_path))

    assert code == 0, log
    document = json.loads(target.read_text())
    assert list(document) == ["cellctl"] and list(document["cellctl"]) == ["keyRetentionSources"]
    observed = READBACK.isoformat()
    assert document["cellctl"]["keyRetentionSources"] == [
        {"kind": "cluster_datastore", "source": "datastore snapshot bucket", "starts": "last_live_key",
         "retention_seconds": 33 * DAY, "observed_at": observed},
        {"kind": "control_database", "source": "control database backup bucket", "starts": "last_live_key",
         "retention_seconds": 33 * DAY, "observed_at": observed},
        {"kind": "object_versions", "source": "locked cell data bucket", "starts": "observed_hide",
         "bucket": "cell_data", "retention_seconds": 17 * DAY, "observed_at": observed},
    ]


def test_the_chart_accepts_what_the_render_writes(tmp_path: Path) -> None:
    """Defect: the render and the chart's `keyRetentionSources` schema drift apart, and the upgrade then refuses
    the values file, or accepts one that cellctl reads as unknown."""
    _, _, target = run_render(tmp_path, Provider(provider_buckets()), write_outputs(tmp_path))
    schema = json.loads((ROOT / "infra/helm/platform/values.schema.json").read_text())
    sources_schema = schema["properties"]["cellctl"]["properties"]["keyRetentionSources"]

    jsonschema.validate(json.loads(target.read_text())["cellctl"]["keyRetentionSources"], sources_schema)


def test_the_run_prints_no_bucket_name_key_id_or_account_id(tmp_path: Path) -> None:
    """Defect: a log line names a bucket, a key or an account, and the public CI log keeps it."""
    _, success_log, _ = run_render(tmp_path, Provider(provider_buckets()), write_outputs(tmp_path))
    code, refusal_log, _ = run_render(
        tmp_path, Provider(provider_buckets(**{"control-durability": bucket(CONTROL_BUCKET, [rule("", 7, 1)])})),
        write_outputs(tmp_path))

    assert code == 1
    for log in (success_log, refusal_log):
        for value in (DATASTORE_BUCKET, CONTROL_BUCKET, CELL_DATA_BUCKET, *KEY_IDS.values(), *KEYS.values(),
                      *ACCOUNT_IDS.values()):
            assert value not in log


@pytest.mark.parametrize(("name", "buckets", "retention", "environ", "token"), [
    ("the readback differs from the days Terraform applied",
     {"control-durability": bucket(CONTROL_BUCKET, [rule("db/backup/main/20", 30, 1), rule("db/archive/main/1", 7, 1)])},
     None, None, "READBACK_DIFFERS_FROM_APPLIED"),
    ("an unfinished upload outlives the days Terraform applied",
     {"control-durability": bucket(CONTROL_BUCKET, [
         rule("db/backup/main/20", 30, 1),
         {**rule("db/archive/main/1", 30, 1), "daysFromStartingToCancelingUnfinishedLargeFiles": 60}])},
     None, None, "READBACK_DIFFERS_FROM_APPLIED"),
    ("the lock cannot be read by the key",
     {"cell-data": bucket(CELL_DATA_BUCKET, [rule("", None, 1)], lock_days=14, lock_readable=False)},
     None, None, "LOCK_UNREADABLE"),
    ("the lock period is in years",
     {"cell-data": bucket(CELL_DATA_BUCKET, [rule("", None, 1)], lock_days=1, lock_unit="years")},
     None, None, "LOCK_UNREADABLE"),
    ("the locked bucket hides current versions",
     {"cell-data": bucket(CELL_DATA_BUCKET, [rule("", 90, 1)], lock_days=14)}, None, None, "RULE_SHAPE"),
    ("the datastore bucket has no age rule",
     {"durability": bucket(DATASTORE_BUCKET, [rule("", None, 1)])}, None, None, "RULE_SHAPE"),
    ("the datastore bucket never cancels an unfinished upload",
     {"durability": bucket(DATASTORE_BUCKET, [rule("", 30, 1, cancel=None)])}, None, None,
     "UNFINISHED_UPLOADS_UNBOUNDED"),
    ("the locked bucket never cancels an unfinished upload",
     {"cell-data": bucket(CELL_DATA_BUCKET, [rule("", None, 1, cancel=None)], lock_days=14)}, None, None,
     "UNFINISHED_UPLOADS_UNBOUNDED"),
    ("the bucket is not in the account",
     {"durability": bucket("another-bucket", [rule("", 30, 1)])}, None, None, "BUCKET_NOT_FOUND"),
    ("the applied output has an unknown schema version", {}, {"schema_version": 2, "bucket_name": CONTROL_BUCKET,
                                                              "backup_age_days": 30,
                                                              "days_from_hiding_to_deleting": 1},
     None, "OUTPUT_MISSING"),
    ("a list-only key is not set", {}, None, {}, "CREDENTIAL_MISSING"),
])
def test_a_source_that_cannot_be_proven_is_refused_and_no_file_is_written(
        tmp_path: Path, name: str, buckets: dict, retention: dict | None, environ: dict | None, token: str) -> None:
    """Defect: a source that the render cannot prove is guessed or skipped, so cellctl records a date that no
    bucket enforces, or the old file is overwritten by one that lacks a source."""
    target = tmp_path / "key-retention-sources.json"
    target.write_text("previous render")

    code, log, _ = run_render(tmp_path, Provider(provider_buckets(**buckets)),
                              write_outputs(tmp_path, retention=retention), environ)

    assert code == 1, name
    assert f"({token})" in log
    assert target.read_text() == "previous render"


def test_an_unfinished_upload_that_outlives_the_age_rule_sets_the_window(tmp_path: Path) -> None:
    """Defect: B2 keeps the parts of an unfinished upload until the rule cancels it. A window that ends before
    then lets the parts of a snapshot taken before the last live key outlive the stated date."""
    buckets = provider_buckets(durability=bucket(DATASTORE_BUCKET, [rule("", 30, 1, cancel=40)]))

    code, log, target = run_render(tmp_path, Provider(buckets), write_outputs(tmp_path))

    assert code == 0, log
    datastore = json.loads(target.read_text())["cellctl"]["keyRetentionSources"][0]
    assert (datastore["kind"], datastore["retention_seconds"]) == ("cluster_datastore", 42 * DAY)


def test_a_rejected_key_is_refused_with_a_readback_token(tmp_path: Path) -> None:
    """Defect: a revoked list-only key ends the run with a traceback, which prints the request in a public log."""
    code, log, target = run_render(tmp_path, Provider(provider_buckets(), refuse="cell-data"), write_outputs(tmp_path))

    assert code == 1
    assert "source cell data bucket: refused (READBACK_FAILED)" in log
    assert not target.exists()


def test_an_unreadable_terraform_output_is_an_invalid_input(tmp_path: Path) -> None:
    """Defect: a missing or truncated `terraform output` file renders as an empty source set, and every deleted
    cell's date then stays unknown without anyone being told why."""
    outputs = write_outputs(tmp_path)
    outputs["durability"].write_text("{not json")

    code, log, target = run_render(tmp_path, Provider(provider_buckets()), outputs)

    assert code == 2
    assert "terraform output of durability: unreadable" in log
    assert not target.exists()

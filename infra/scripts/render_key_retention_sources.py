#!/usr/bin/env python3
"""Writes `cellctl.keyRetentionSources` from what the provider enforces on the backup buckets.

Implements the render of `make-cloud-cells-operator-resistant` D2 (task 1.5). cellctl forecasts
when the platform copies of a deleted cell's keys expire from these sources. The script takes the
bucket names from the `terraform output -json` files of the durability, cell-data and
control-durability roots. It reads each bucket's lifecycle rules, and for the locked bucket its
lock, back from the provider with the account's list-only key. It writes a values file that holds
only `cellctl.keyRetentionSources`; each entry's `observed_at` is the time of its readback. A
platform upgrade passes the file after the private values file.

The provider is the source of every window, so no window is older than the bucket's real rules.
The control-durability output also states the days that its Terraform applied. A readback that
differs means the apply is not done, and the render refuses.

Every window includes the provider's delay (`PROVIDER_DELAY_SECONDS` of the key watcher), so cellctl
adds nothing.

A refusal prints the source's label and a reason token, never a bucket name, key ID or account ID,
because CI logs are public. Exit status: 0 when the file is written; 1 when a source cannot be read
back or does not match, and no file is written; 2 when an input is invalid; 3 on an unexpected error.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TextIO

import b2_key_watcher as watcher

# The protocol of the chart's `keyRetentionSources` schema, which cellctl reads.
CONTROL_DATABASE = "control_database"
CLUSTER_DATASTORE = "cluster_datastore"
OBJECT_VERSIONS = "object_versions"
LAST_LIVE_KEY = "last_live_key"
OBSERVED_HIDE = "observed_hide"
CELL_DATA_BUCKET = "cell_data"
# The control-durability root's `pgbackrest_retention` output contract (the infrastructure repository).
RETENTION_SCHEMA_VERSION = 1


@dataclass(frozen=True)
class Account:
    """The list-only key of the account that holds a root's bucket. The names are this script's
    protocol with the operator's environment, as public as the key watcher's own secret names."""

    root: str
    key_id_env: str
    key_env: str


DURABILITY = Account("durability", "B2_WATCHER_FOUNDER_KEY_ID", "B2_WATCHER_FOUNDER_KEY")
CELL_DATA = Account("cell-data", "B2_WATCHER_CELL_DATA_KEY_ID", "B2_WATCHER_CELL_DATA_KEY")
CONTROL_DURABILITY = Account("control-durability", "B2_WATCHER_CONTROL_DB_KEY_ID", "B2_WATCHER_CONTROL_DB_KEY")
ACCOUNTS = (DURABILITY, CELL_DATA, CONTROL_DURABILITY)


class Refusal(Exception):
    """A source cannot be rendered. The message is a reason token and names no value."""


def _output(document: Any, name: str) -> Any:
    """One output's value from `terraform output -json`, which wraps each in {"value": ...}."""
    entry = document.get(name) if isinstance(document, dict) else None
    if not isinstance(entry, dict) or "value" not in entry:
        raise Refusal("OUTPUT_MISSING")
    return entry["value"]


def _bucket_name(value: Any) -> str:
    if not isinstance(value, str) or not value:
        raise Refusal("OUTPUT_MISSING")
    return value


def _whole_days(value: Any) -> int | None:
    return value if type(value) is int and value >= 1 else None


def _read_back(account: Account, bucket_name: str, environ: Mapping[str, str],
               opener: watcher.Opener) -> dict[str, Any]:
    key_id, key = environ.get(account.key_id_env, ""), environ.get(account.key_env, "")
    if not key_id or not key:
        raise Refusal("CREDENTIAL_MISSING")
    try:
        # The control-database key is restricted to its bucket, and such a key must name the bucket.
        buckets = watcher.list_buckets(opener, watcher.authorize(opener, key_id, key), bucket_name=bucket_name)
    except watcher.ApiError:
        raise Refusal("READBACK_FAILED") from None
    found = [bucket for bucket in buckets if bucket.get("bucketName") == bucket_name]
    if len(found) != 1:
        raise Refusal("BUCKET_NOT_FOUND")
    return found[0]


def _rules(bucket: Mapping[str, Any]) -> list[dict[str, Any]]:
    rules = bucket.get("lifecycleRules")
    if not isinstance(rules, list) or not all(isinstance(rule, dict) for rule in rules):
        raise Refusal("RULES_UNREADABLE")
    return rules


def _whole_bucket_rule(bucket: Mapping[str, Any]) -> dict[str, Any]:
    """B2 refuses rules with overlapping prefixes, so a rule for the empty prefix is the bucket's only rule."""
    rules = _rules(bucket)
    if len(rules) != 1 or rules[0].get("fileNamePrefix") != "":
        raise Refusal("RULE_SHAPE")
    return rules[0]


def _window(bound_days: int, cancel_days: int) -> int:
    """A bucket's window: its age bound, or its cancel days if longer, plus the provider delay. B2 keeps the parts
    of an unfinished large file until a rule cancels it, and the parts hold the bytes of a copy taken before the
    window starts."""
    return max(bound_days, cancel_days) * watcher.DAY_SECONDS + watcher.PROVIDER_DELAY_SECONDS


def _cancel_days(rule: Mapping[str, Any]) -> int:
    """The rule's cancel days. Without them B2 keeps an unfinished upload's parts with no limit."""
    cancel = _whole_days(rule.get("daysFromStartingToCancelingUnfinishedLargeFiles"))
    if cancel is None:
        raise Refusal("UNFINISHED_UPLOADS_UNBOUNDED")
    return cancel


def _datastore_window(bucket: Mapping[str, Any]) -> int:
    rule = _whole_bucket_rule(bucket)
    hide = _whole_days(rule.get("daysFromUploadingToHiding"))
    delete = _whole_days(rule.get("daysFromHidingToDeleting"))
    if hide is None or delete is None:
        raise Refusal("RULE_SHAPE")
    return _window(hide + delete, _cancel_days(rule))


def _control_database_window(bucket: Mapping[str, Any], retention: Any) -> int:
    """The age rule of the backup sets and the WAL archive. The info files have no age rule, so they never
    expire, and they hold no cell key. Every age rule must carry the days that Terraform applied, and every rule
    must cancel an unfinished upload after the applied days."""
    if not isinstance(retention, dict) or retention.get("schema_version") != RETENTION_SCHEMA_VERSION:
        raise Refusal("OUTPUT_MISSING")
    hide = _whole_days(retention.get("backup_age_days"))
    delete = _whole_days(retention.get("days_from_hiding_to_deleting"))
    cancel = _whole_days(retention.get("days_from_starting_to_canceling_unfinished_large_files"))
    if hide is None or delete is None or cancel is None:
        raise Refusal("OUTPUT_MISSING")
    if any(rule.get("daysFromStartingToCancelingUnfinishedLargeFiles") != cancel for rule in _rules(bucket)):
        raise Refusal("READBACK_DIFFERS_FROM_APPLIED")
    aged = [rule for rule in _rules(bucket) if rule.get("daysFromUploadingToHiding") is not None]
    if not aged:
        raise Refusal("RULE_SHAPE")
    if any((rule.get("daysFromUploadingToHiding"), rule.get("daysFromHidingToDeleting")) != (hide, delete)
           for rule in aged):
        raise Refusal("READBACK_DIFFERS_FROM_APPLIED")
    return _window(hide + delete, cancel)


def _locked_bucket_window(bucket: Mapping[str, Any]) -> int:
    """The lock period, then the delete-after-hide days of the bucket's only rule. That rule hides nothing:
    a current version never expires, so only the purge job starts the window."""
    rule = _whole_bucket_rule(bucket)
    delete = _whole_days(rule.get("daysFromHidingToDeleting"))
    if delete is None or rule.get("daysFromUploadingToHiding") is not None:
        raise Refusal("RULE_SHAPE")
    lock = bucket.get("fileLockConfiguration")
    value = lock.get("value") if isinstance(lock, dict) and lock.get("isClientAuthorizedToRead") is True else None
    enabled = isinstance(value, dict) and value.get("isFileLockEnabled") is True
    retention = value.get("defaultRetention") if enabled and isinstance(value, dict) else None
    period = retention.get("period") if isinstance(retention, dict) else None
    # B2's period units are days and years (its documented enum); only whole days add up to seconds.
    days = _whole_days(period.get("duration")) if isinstance(period, dict) and period.get("unit") == "days" else None
    if days is None:
        raise Refusal("LOCK_UNREADABLE")
    return _window(days + delete, _cancel_days(rule))


def _entry(clock: Callable[[], datetime], *, kind: str, source: str, starts: str, seconds: int,
           bucket: str | None = None) -> dict[str, Any]:
    entry: dict[str, Any] = {"kind": kind, "source": source, "starts": starts, "retention_seconds": seconds,
                             # The readback is the observation, so its time is taken after the provider answered.
                             "observed_at": clock().astimezone(UTC).isoformat()}
    if bucket is not None:
        entry["bucket"] = bucket
    return entry


def render(outputs: Mapping[str, Any], environ: Mapping[str, str], opener: watcher.Opener,
           clock: Callable[[], datetime], out: TextIO) -> list[dict[str, Any]] | None:
    """The sources, or None after printing a line for each source that cannot be rendered.

    `outputs` holds the parsed `terraform output -json` document of each root, by root name.
    """

    def datastore() -> dict[str, Any]:
        name = _bucket_name(_output(outputs[DURABILITY.root], "etcd_snapshot_bucket_name"))
        seconds = _datastore_window(_read_back(DURABILITY, name, environ, opener))
        return _entry(clock, kind=CLUSTER_DATASTORE, source="datastore snapshot bucket", starts=LAST_LIVE_KEY,
                      seconds=seconds)

    def control_database() -> dict[str, Any]:
        retention = _output(outputs[CONTROL_DURABILITY.root], "pgbackrest_retention")
        name = _bucket_name(retention.get("bucket_name") if isinstance(retention, dict) else None)
        seconds = _control_database_window(_read_back(CONTROL_DURABILITY, name, environ, opener), retention)
        return _entry(clock, kind=CONTROL_DATABASE, source="control database backup bucket", starts=LAST_LIVE_KEY,
                      seconds=seconds)

    def cell_data() -> dict[str, Any]:
        name = _bucket_name(_output(outputs[CELL_DATA.root], "cell_backup_bucket_name"))
        seconds = _locked_bucket_window(_read_back(CELL_DATA, name, environ, opener))
        return _entry(clock, kind=OBJECT_VERSIONS, source="locked cell data bucket", starts=OBSERVED_HIDE,
                      seconds=seconds, bucket=CELL_DATA_BUCKET)

    sources: list[dict[str, Any]] = []
    for label, build in (("datastore snapshots", datastore), ("control database backups", control_database),
                         ("cell data bucket", cell_data)):
        try:
            sources.append(build())
        except Refusal as refusal:
            print(f"source {label}: refused ({refusal})", file=out)
    return sources if len(sources) == 3 else None


def _read_outputs(paths: Mapping[str, Path], err: TextIO) -> dict[str, Any] | None:
    outputs: dict[str, Any] = {}
    for root, path in paths.items():
        try:
            outputs[root] = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            print(f"terraform output of {root}: unreadable", file=err)
            return None
    return outputs


def run(argv: list[str], environ: Mapping[str, str], opener: watcher.Opener, clock: Callable[[], datetime],
        out: TextIO, err: TextIO) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    for account in ACCOUNTS:
        parser.add_argument(f"--{account.root}", type=Path, required=True, metavar="FILE",
                            help=f"`terraform output -json` of the {account.root} root")
    parser.add_argument("--output", type=Path, required=True, metavar="FILE", help="the values file to write")
    arguments = parser.parse_args(argv)
    outputs = _read_outputs({account.root: getattr(arguments, account.root.replace("-", "_"))
                             for account in ACCOUNTS}, err)
    if outputs is None:
        return 2
    sources = render(outputs, environ, opener, clock, out)
    if sources is None:
        print("no values file written", file=out)
        return 1
    # JSON is YAML, and Helm reads it as a values file.
    temporary = arguments.output.with_name(arguments.output.name + ".tmp")
    temporary.write_text(json.dumps({"cellctl": {"keyRetentionSources": sources}}, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, arguments.output)
    print(f"wrote {len(sources)} key retention sources", file=out)
    return 0


def main() -> int:
    try:
        return run(sys.argv[1:], os.environ, watcher.default_opener(), lambda: datetime.now(UTC), sys.stdout,
                   sys.stderr)
    except Exception as exc:  # noqa: BLE001 - a traceback could print a key or bucket name into a public log
        print(f"unexpected error: {type(exc).__name__}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main())

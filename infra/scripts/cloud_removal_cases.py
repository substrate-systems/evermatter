#!/usr/bin/env python3
"""The record of the items that were removed from Cloud accounts for good, and the questions that a recovery and the end of
a case ask it. docs/runbooks/cloud-item-removal.md says when each command runs.

    export --recipient AGE --out FILE             write every case of the control database, encrypted to the operator
    dump --out FILE                               write the same without encryption, for `cloud_restore.sh restore`
    check --cell CELL_ID --copy-time TIME ...     may a copy of this time be opened: exit 0 is yes
    floor --cell CELL_ID ...                      the time from which on a copy of the cell may be opened
    expiry --versions FILE --uploads FILE ...     what is left of the older copies, and the day by which it ends

A case holds no title, path or word of the account. `export` and a `check` of the table reach the control database through
the environment that psql reads, as its owner.

`check` fails closed: a copy opens only when a complete source says that no removal is later than the copy.

There are two sources: the exported cases and the table. One source that is readable and was not brought back is enough to
say that there is no case. A case in either source counts, also in one that is no proof by itself.

"Brought back" means that the source itself was restored from an older copy after the time of the copy in question. It looks
complete then and lacks the later cases. Only the operator can know it, so each source needs their word.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import subprocess
import sys
from collections.abc import Iterable
from pathlib import Path

CELL_ID = re.compile(r"[a-z2-7]{16}")
#: A case in one of these states changed the account, so an older copy would bring the item back. In `accepted` the run has
#: not ended, and nobody can say yet.
REMOVED = frozenset({"retiring", "live_removed", "awaiting_expiry", "closed"})
PENDING = frozenset({"accepted"})
NEVER_MIND = frozenset({"rolled_back", "undone"})
#: The lock of a version can end this many days after it stopped being the current one: the provider's lock of 30 days and
#: one for the extender. Then the lifecycle rule needs a day, and the provider up to two.
LOCK, LIFECYCLE, PROVIDER = dt.timedelta(days=31), dt.timedelta(days=1), dt.timedelta(days=2)
CANCEL = dt.timedelta(days=2)  # an unfinished upload is cancelled after this time

_READ = """SELECT json_build_object(
  'number', (SELECT running_number FROM exomem_cloud_removal_case_counter WHERE id = 1),
  'rows', (SELECT count(*) FROM exomem_cloud_removal_cases),
  'cases', COALESCE((SELECT json_agg(to_json(c) ORDER BY c.accepted_at, c.case_id)
                     FROM exomem_cloud_removal_cases c), '[]'::json));"""


class Refused(Exception):
    """The answer is no. The message says what ends it, and names nothing of the account."""


#: What `floor` says for a cell that never removed an item. No backup is older.
NO_REMOVAL = "1970-01-01T00:00:00+00:00"


def sql(statement: str, **values: str) -> str:
    """One statement as the owner of the control database. Values are variables of psql, never part of the text."""
    result = subprocess.run(
        ["psql", "-X", "-At", "-v", "ON_ERROR_STOP=1", *(f"--set={name}={value}" for name, value in values.items())],
        input=statement, text=True, capture_output=True, check=False, timeout=60)
    if result.returncode:
        raise Refused("the control database refused a statement: " + (result.stderr.strip().splitlines() or [""])[-1])
    return result.stdout.strip()


def complete(raw: str) -> dict:
    """The cases of one source, or a refusal. An empty file, a wrong file and one with a row missing are no answer."""
    try:
        source = json.loads(raw)
        cases, number = source["cases"], source["number"]
        if type(number) is not int or number < 0 or len(cases) != source["rows"]:
            raise ValueError
        for case in cases:
            if not CELL_ID.fullmatch(case["cell_id"]) or case["state"] not in REMOVED | PENDING | NEVER_MIND:
                raise ValueError
            if case["state"] in REMOVED:
                moment(case["clean_snapshot_at"])
    except (ValueError, KeyError, TypeError, AttributeError):
        raise Refused("the record of the cases is not complete") from None
    return source


def read_table() -> dict:
    return complete(sql(_READ))


def moment(text: str) -> dt.datetime:
    """A time with a zone. Restic writes nanoseconds, which Python does not read."""
    time = dt.datetime.fromisoformat(re.sub(r"(\.\d{6})\d+", r"\1", text))
    if time.tzinfo is None:
        raise ValueError("a time without a zone")
    return time


def floor(cell: str, cases: Iterable[dict]) -> dict | None:
    """The newest removal of the cell. A copy from before it holds what was removed."""
    removals = []
    for case in cases:
        if case["cell_id"] != cell or case["state"] in NEVER_MIND:
            continue
        if case["state"] in PENDING:
            raise Refused(f"case {case['case_id']} has not ended; finish its run or go back first")
        removals.append(case)
    return max(removals, key=lambda case: moment(case["clean_snapshot_at"]), default=None)


def check(cell: str, copy_time: dt.datetime, cases: Iterable[dict]) -> None:
    """Refuse a copy of the cell that is older than a removal."""
    last = floor(cell, cases)
    if last is not None and copy_time < moment(last["clean_snapshot_at"]):
        raise Refused(f"the copy is older than the removal of case {last['case_id']}; "
                      f"use a copy from {last['clean_snapshot_at']} or later")


def export(recipient: str, out: Path) -> dict:
    """Write every case and the number, encrypted. The caller reads the file back from the operator's store."""
    raw = sql(_READ)
    source = complete(raw)
    part = out.with_name(out.name + ".part")
    result = subprocess.run(["age", "--encrypt", "--armor", "--recipient", recipient, "--output", str(part)],
                            input=raw, text=True, capture_output=True, check=False, timeout=60)
    if result.returncode:
        raise Refused("age could not encrypt the cases to this recipient")
    part.replace(out)
    return source


def expiry(versions: dict, uploads: dict, clean_at: dt.datetime) -> tuple[int, dt.date | None]:
    """How many versions and unfinished uploads from before the clean copy are left, and the day by which they end.

    The listings are the output of `aws s3api list-object-versions` and `list-multipart-uploads` for the prefix of the
    cell. A version that is still current belongs to the clean copy or to a later one. An older one ended when the next
    version or the delete marker of its key came."""
    if versions.get("IsTruncated") or uploads.get("IsTruncated"):
        raise Refused("the listing is not whole; list again without a limit")
    by_key: dict[str, list[dict]] = {}
    for entry in [*versions.get("Versions", []), *({**each, "marker": True} for each in versions.get("DeleteMarkers", []))]:
        by_key.setdefault(entry["Key"], []).append(entry)
    ends = []
    for entries in by_key.values():
        entries.sort(key=lambda each: (moment(each["LastModified"]), bool(each.get("IsLatest"))))
        for entry, following in zip(entries, [*entries[1:], None], strict=True):
            if entry.get("marker") or moment(entry["LastModified"]) > clean_at or entry["IsLatest"]:
                continue
            if following is None:
                raise Refused("the listing holds a version that nothing replaced and that is not current")
            ends.append(moment(following["LastModified"]) + LOCK + LIFECYCLE + PROVIDER)
    ends += [moment(each["Initiated"]) + CANCEL + PROVIDER for each in uploads.get("Uploads", [])
             if moment(each["Initiated"]) <= clean_at]
    if not ends:
        return 0, None
    last = max(ends).astimezone(dt.UTC)
    return len(ends), last.date() + dt.timedelta(days=last.time() != dt.time())


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    command = commands.add_parser("export")
    command.add_argument("--recipient", required=True)
    command.add_argument("--out", type=Path, required=True)
    command = commands.add_parser("dump")
    command.add_argument("--out", type=Path, required=True)
    for name in ("check", "floor"):
        command = commands.add_parser(name)
        command.add_argument("--cell", required=True)
        if name == "check":
            command.add_argument("--copy-time", type=moment, required=True, help="the time that the snapshot itself records")
        command.add_argument("--exported", type=Path, help="the last exported cases, decrypted")
        command.add_argument("--exported-not-brought-back", action="store_true",
                             help="the operator's store was not restored from an older copy since the time of the copy")
        command.add_argument("--table-not-brought-back", action="store_true",
                             help="the control database was not restored from a backup since the time of the copy")
    command = commands.add_parser("expiry")
    command.add_argument("--versions", type=Path, required=True)
    command.add_argument("--uploads", type=Path, required=True)
    command.add_argument("--clean-at", type=moment, required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "export":
            source = export(args.recipient, args.out)
            print(f"number={source['number']} cases={source['rows']} file={args.out}")
        elif args.command == "dump":
            raw = sql(_READ)
            complete(raw)
            args.out.touch(mode=0o600)
            args.out.write_text(raw, encoding="utf-8")
        elif args.command == "expiry":
            left, day = expiry(json.loads(args.versions.read_text()), json.loads(args.uploads.read_text()), args.clean_at)
            print(f"left={left} ends_by={day or '-'}")
        else:
            if not CELL_ID.fullmatch(args.cell):
                raise Refused("not a cell ID")
            found, proven = [], False
            for read, trusted in (
                (lambda: complete(args.exported.read_text(encoding="utf-8")) if args.exported else None,
                 args.exported_not_brought_back),
                (read_table, args.table_not_brought_back),
            ):
                try:
                    source = read()
                except (Refused, OSError, subprocess.TimeoutExpired):
                    source = None
                if source is not None:
                    found += source["cases"]
                    proven |= trusted
            if args.command == "check":
                check(args.cell, args.copy_time, found)
            last = floor(args.cell, found)
            if not proven:
                raise Refused("neither the exported cases nor the table is a proof that there is no case; "
                              "ask the account holder, as the runbook says")
            if args.command == "floor":
                print(last["clean_snapshot_at"] if last else NO_REMOVAL)
            else:
                print("no removal is later than this copy")
    except (Refused, OSError, ValueError, KeyError) as error:
        print(f"{args.command}: {error}; stop", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

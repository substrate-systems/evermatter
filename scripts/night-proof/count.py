"""Count whole comparisons for one published release and one prepared copy."""

import argparse
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "tool"))
from evidence import COMMANDS, DISTINCT, JUDGE, PRIMARY, entries, full, label, read, selected, totals, unjudged


def p95(values):
    values = sorted(value for value in values if isinstance(value, (int, float)))
    return f"{values[(len(values) * 95 + 99) // 100 - 1]:.0f} ms (n={len(values)})" if values else "unverified"


def report(paths, *, minimum=1000, distinct=DISTINCT, equal_only=False):
    cohorts = [read(path / "cohort.json") for path in paths]
    if any(not entry for entry in cohorts):
        print("UNVERIFIED missing prepared-copy identity")
        return False
    if len({(one["key"], one["release"], one["version"]) for one in cohorts}) != 1:
        print("UNVERIFIED pieces belong to different copies or releases")
        return False
    cohort = cohorts[0]
    attempts = {}
    for path in paths:
        for attempt, row in entries(path, cohort["key"]).items():
            if attempt not in attempts or row.get("finished"):
                attempts[attempt] = row
    rows = selected(attempts.values())
    print(f"Release {cohort['version']}, judge {JUDGE}, {len(attempts)} attempts in this prepared copy")
    primary_ok = True
    primary_blocked = False
    for command in COMMANDS:
        mine = [row for row in rows if row["command"] == command]
        if not mine and command not in PRIMARY:
            continue
        if not mine:
            print(f"{command} UNVERIFIED no attempts")
            primary_ok = False
            continue
        whole = [row for row in mine if full(row)]
        total, variety = totals(mine, command)
        good = sum(row["verdict"] == "same" for row in whole)
        partial = Counter(
            label(row.get("reason") or ("partial" if row.get("verdict") == "same" else row.get("verdict"))) or "Pending"
            for row in mine if not full(row)
        )
        blocks = [row for row in attempts.values() if row["command"] == command and row.get("blocks")]
        classes = Counter(cls for row in mine if row.get("verdict") == "differs" for cls in row.get("classes", ()))
        print(f"{command} {total} full, {variety} distinct, {good} equal, {total - good} differ, "
              f"{len(mine) - total} incomplete, {len(blocks)} blocking")
        if partial:
            print("  incomplete " + ", ".join(f"{name} {count}" for name, count in partial.most_common()))
        if classes:
            print("  difference classes " + ", ".join(f"{name} {count}" for name, count in classes.most_common()))
        if blocks:
            blocking = Counter(cls for row in blocks for cls in row.get("classes", ()))
            print("  classes on blocking rows " + ", ".join(f"{name} {count}" for name, count in blocking.most_common()))
        print(f"  full p95 Python {p95([row.get('worker_ms') for row in whole])}, door {p95([row.get('door_ms') for row in whole])}")
        if hidden := sum(map(unjudged, mine)):
            print(f"  UNJUDGED {hidden} replies differed while the store changed, also when asked again: look at them")
        if command in PRIMARY:
            primary_ok &= total >= minimum and variety >= distinct
            primary_blocked |= bool(blocks)
            if equal_only:
                primary_ok &= good == total and not blocks and not hidden
    print("PRIMARY_BLOCKED" if primary_blocked else "PRIMARY_TARGET_MET" if primary_ok else "PRIMARY_TARGET_PENDING")
    return primary_ok and not primary_blocked


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("work", nargs="+", type=Path)
    parser.add_argument("--rehearsal", action="store_true")
    options = parser.parse_args()
    measured = report(options.work, minimum=5 if options.rehearsal else 1000,
                      distinct=3 if options.rehearsal else DISTINCT, equal_only=options.rehearsal)
    return 0 if measured else 1


if __name__ == "__main__":
    sys.exit(main())

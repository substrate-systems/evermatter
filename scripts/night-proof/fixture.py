"""Make a disposable store and requests through the installed service for the runner proof."""

import contextlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path


def make(source: Path, release: Path, version: str, root: Path) -> None:
    sys.path[:0] = [str(source / "native"), str(source / "tests")]
    import read_door_service as native_service
    import record_fixtures
    import test_read_door_service as helper
    from evermatter.collection_store.replica import replica_path
    from evermatter.collection_store.schema import META_LAST_PUBLISHED_REPLICA_SHA256

    def installed(directory, _engine):
        code = """
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from replay_service import make_release
print(make_release(Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4]))
"""
        made = subprocess.check_output(
            [release / "bin/python", "-IB", "-c", code, Path(__file__).parent / "tool", directory, release, version],
            text=True,
        )
        python = Path(made.strip())
        # Fixture creation uses the release's ordinary write path.
        next(directory.glob("lib/python*/site-packages/z_replay_copy.pth")).unlink()
        return python

    def has_digest(store):
        with contextlib.closing(sqlite3.connect(f"{store.as_uri()}?mode=ro", uri=True)) as db:
            return db.execute("SELECT value FROM store_meta WHERE key = ?", (META_LAST_PUBLISHED_REPLICA_SHA256,)).fetchone()

    helper.make_release = installed
    native_service.READY_SECONDS = 180
    fixture = root / "intact"
    made = fixture / "made"
    made.mkdir(parents=True)
    size = int(os.environ.get("NIGHT_FIXTURE_SIZE", "56"))
    ledger = {"collection": "Publications ledger"}
    with helper.store_mode_service(made, None) as service:
        service.start()
        service.owner = service.token()
        pages = [helper.created(service, f"Workshop card {n}", f"Keep sample {n} in the blue bin")["path"]
                 for n in range(size)]
        print(f"FIXTURE {len(pages)} saved pages", flush=True)
        service.mcp("manage_memory", {"operation": "records.create", "arguments": {
            "manifest_path": record_fixtures.LEDGER_COLLECTION_PATH, "scaffold": True,
            "manifest_text": record_fixtures.LEDGER_MANIFEST_TEXT.replace("strategy: markdown-items", "strategy: sqlite"),
            "why": "Track invented entries"}}, service.owner)
        service.until(lambda: "error" not in service.mcp("query_records", ledger, service.owner), 180)
        for n in range(size):
            service.mcp("add_record", {**ledger, "why": "Log an invented entry", "item": record_fixtures.ledger_item(
                published_on="2026-01-01", slug=f"sample-{n:03}", word_count=n + 1)}, service.owner)

        def lookup(n):
            return {**ledger, "filters": [{"column": "slug", "op": "eq", "value": f"sample-{n:03}"}]}

        reply = {}

        def settled():
            # One reply holds at most 32 KiB, which is fewer rows than the collection has. The total counts all of them.
            reply.clear()
            reply.update(service.mcp("query_records", {**ledger, "limit": 1}, service.owner))
            return reply.get("total_matched") == size

        try:
            service.until(settled, 180)
        except AssertionError:
            print(f"FIXTURE records did not settle: {json.dumps(reply)[:2000]}", flush=True)
            raise
        print(f"FIXTURE {size} stored records", flush=True)
        state = service.state()
        replica = replica_path(made / "vault")
        # The writer publishes its replica a while after the last save.
        service.until(lambda: replica.is_file() and has_digest(state / "collections.sqlite"), 180)
        print("FIXTURE replica published", flush=True)
    requests = fixture / "requests.jsonl"
    with requests.open("w") as stream:
        for n, page in enumerate(pages):
            for tool, arguments in (("read_page", {"page": page}), ("query_records", lookup(n))):
                print(json.dumps({"tool": tool, "arguments": arguments, "kind": "drawn"}), file=stream)

    with contextlib.closing(sqlite3.connect(state / "collections.sqlite")) as db:
        assert db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0] == 0
    assert has_digest(state / "collections.sqlite") and replica.is_file(), "fixture publisher did not settle"
    missing = root / "missing"
    missing.mkdir()
    relative = replica.relative_to(made / "vault")
    replica.rename(root / "retained-fixture-replica.sqlite")
    try:
        shutil.copytree(made / "vault", missing / "vault")
        shutil.copytree(state, missing / "state")
    finally:
        (root / "retained-fixture-replica.sqlite").rename(replica)
    assert has_digest(missing / "state" / "collections.sqlite") and not (missing / "vault" / relative).exists()
    print("FIXTURE copied with published digest and missing replica", flush=True)


if __name__ == "__main__":
    began = time.monotonic()
    make(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3], Path(sys.argv[4]))
    print(f"FIXTURE completed in {time.monotonic() - began:.2f} s", flush=True)

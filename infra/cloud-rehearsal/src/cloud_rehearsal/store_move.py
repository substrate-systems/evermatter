"""The store-move mode: existing file cells move into the vault store through the real controller, and one comes back.

`store_measure.py` measures the same move on one container without cellctl, and `store_lifecycle.py` rehearses a cell
that is created in the store. This mode proves what an operator relies on for a cell that already holds pages. The
chart values name the cells, cellctl starts the holds, and every page, row and plan item is read back through the gateway.

Three cells start on a published release from before the store capability (`images.PUBLISHED_CELL`) and are updated to
this build. A is the canary. The cells keep the P3 storage domain, so each hold takes the stopped backup.

- B is named too early, on the baseline image: its attempt fails, it keeps its files and nothing tries again. After the
  update the operator permits a second attempt, which refuses halfway: its collections are in the store and its pages
  are not. It must serve and back up in that state. The third attempt is killed while it runs, and the same must hold.
  The fourth attempt moves it on the image it runs.
- A moves inside its own update.
- C is named while it waits for the update: it moves inside that update, with one stop and no failed attempt. Later it
  goes back to files with everything it saved in the store, and moves once more on the image it runs.

Every cell also holds what a used cell holds. Two pages have front matter that does not parse, one of them in the trash.
Each move and the way back must keep their bytes. The first move of A and of C and the fourth attempt of B also find a
word index that lacks a page, is older than the last change of another, and holds one row in the shape of an earlier
release. A running server repairs both, so the
harness writes them into the cell's volume after the hold stopped the server and before the attempt starts.

The proofs name one cell at a time, as an operator does: a named cell that failed or is not settled yet holds back the
others. A watch records every hold of every cell, so an attempt that nobody asked for fails the run. The harness sets the
chart values as cellctl's environment, because that is all they render, and holds the windows by hand.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import json
import secrets
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from cellctl.manifests import (
    PREVIOUS_IMAGE_ANNOTATION,
    STORE_MIGRATION_ANNOTATION,
    STORE_RESTORE_POINT_ANNOTATION,
    UPGRADE_TARGET_ANNOTATION,
    namespace_name,
)

from .platform import CLOUD_NAMESPACE
from .release_rollout import (
    annotations_of,
    require_admission_room,
    run_proofs,
    seconds_until_next_day,
    seconds_until_quiet_hour,
    set_windows,
    wait_until,
)
from .report import PASSED, StepFailure, StepRecord
from .scenarios import (
    RELEASE_V2,
    Tenant,
    TenantClient,
    _running_ready,
    activate_subscription,
    first_session,
    redeem_invite,
)
from .shell import run
from .store_measure import retried
from .substrate import seed_invite

if TYPE_CHECKING:
    from .mcp_client import MeasuredSession
    from .scenarios import Context

# Enough pages to compare one by one while the gateway admits 120 requests a minute from the harness's address.
PAGES_PER_CELL = 20
PAGE_PACE_SECONDS = 0.6
# A window that stays open this long after an attempt, on an idle cell, would show a second one.
NO_SECOND_ATTEMPT_SECONDS = 180
HOLD_TIMEOUT = 420
MOVE_TIMEOUT = 1500
# cellctl reads the vault mode of a serving cell every ten minutes, so the row's record can be that late.
RECORD_TIMEOUT = 780
# Every proof runs on one UTC day, because cellctl computes a cell's window again when the day changes.
MINUTES_NEEDED_IN_DAY = 190

ROWS, PLAN = "Store move rows", "Store move plan"
# The collection that a restart interrupts, and how long its create runs before the pod is told to end.
INTERRUPTED_ROWS, CREATE_HEAD_START_SECONDS = "Store move interrupted rows", 0.1
# How long a queued row may take to show in a query, and a call may be refused as busy after a start.
SETTLE_SECONDS = 90
PLAN_PATH = "Knowledge Base/Planning/Store move/_collection.md"
PLAN_MANIFEST = f"""---
type: collection
exomem_id: 3f0c9a52-6f0b-4a57-9a0e-5d3b0c1f7a21
title: {PLAN}
semantic_profile: planning
collection_version: 1
schema_version: 1
lifecycle: active
storage:
  strategy: markdown-items
  source: Items
  format_version: 1
item_schema:
  natural_key: [title]
  fields:
    title:
      type: string
      required: true
    status:
      type: string
---

Invented work for the rehearsal.
"""

# A second page whose name differs from a stored one only by case. The store refuses such a vault in the move's
# second step, after the collections went in.
MAKE_TWIN = """
from pathlib import Path
page = sorted(p for p in Path("/data/vault").rglob("*.md") if "before" in p.name.lower() and "move" in p.name.lower())[0]
twin = page.with_name(page.stem.upper() + ".md")
assert not twin.exists()
twin.write_text("# A second spelling" + chr(10))
print(twin)
"""
REMOVE_TWIN = "import pathlib, sys; pathlib.Path(sys.argv[1]).unlink()"

# Run by root on the runner, which sees every container's processes: a container cannot kill its own first process.
KILL_THE_MOVE = """
import glob, json, os, signal, sys, time
deadline = time.monotonic() + float(sys.argv[1])
while time.monotonic() < deadline:
    found = []
    for directory in glob.glob("/proc/[0-9]*"):
        try:
            with open(directory + "/cmdline", "rb") as command:
                if b"cell-init" not in command.read():
                    continue
            with open(directory + "/root/data/cell-init/store-record.json") as record:
                attempts = json.load(record)["attempts"]
            if attempts and attempts[-1]["outcome"] == "CELL_STORE_STARTED":
                found.append(int(directory[6:]))
        except (OSError, ValueError, KeyError):
            continue
    for pid in found:
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    if found:
        print(len(found))
        sys.exit(0)
    time.sleep(0.02)
sys.exit("nothing to kill before the deadline")
"""

# A lost line break ran a value into the next key. One such page is in a live folder and one is in the trash.
BROKEN_HEADER = """---
type: note
links:
- kind: x
  label: some text readytags: [a, b]
# comment
---
An invented page whose front matter does not parse.
"""
BROKEN_PAGES = ("Knowledge Base/Notes/Rehearsal broken header.md", "Knowledge Base/_trash/Rehearsal broken header in the trash.md")
WRITE_PAGES = """
import sys
from pathlib import Path
text, *names = sys.argv[1:]
for name in names:
    page = Path("/data/vault", name)
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_bytes(text.encode())
"""
# Where the cell keeps these pages now, and their bytes there. In store mode the files are not read.
READ_PAGES = """
import json, sqlite3, sys
from pathlib import Path
from evermatter.collection_store import connection
from evermatter.vault_store import mode
root, names = Path("/data/vault"), sys.argv[1:]
if mode.store_mode_active(root):
    kept_in = "store"
    store = sqlite3.connect(connection.store_path(root).as_uri() + "?mode=ro", uri=True)
    rows = {name: store.execute("SELECT body FROM store_pages WHERE path = ?", (name,)).fetchone() for name in names}
    found = {name: bytes(row[0]).hex() if row else None for name, row in rows.items()}
else:
    kept_in = "file"
    found = {name: (root / name).read_bytes().hex() if (root / name).is_file() else None for name in names}
print(json.dumps({"kept_in": kept_in, "pages": found}))
"""

FIND_INDEX = """
from pathlib import Path
from evermatter import lexstore
print(lexstore.lexical_path(Path("/data/vault")).resolve())
"""
# Run by root on the runner, on the volume of a cell whose server has stopped. The state is read back with a new
# connection. A failed attempt of this build can have marked the index as repaired; an index from before it has no mark.
LEAVE_THE_INDEX_BEHIND = """
import json, os, sqlite3, sys
from contextlib import closing
from pathlib import Path
asked = json.loads(sys.argv[1])
vault, index = Path(asked["volume"], "vault"), Path(asked["volume"], asked["index"])
assert index.is_file(), "the word index is not on this volume"
with closing(sqlite3.connect(index)) as db, db:
    ((old, shape),) = db.execute("SELECT path, structure_json FROM pages WHERE title = ?", (asked["old_title"],))
    shape = json.loads(shape)
    assert type(shape["source_body_start"]) is int
    shape["source_body_start"] = None
    db.execute("UPDATE pages SET structure_json = ? WHERE path = ?", (json.dumps(shape), old))
    marks = db.execute("DELETE FROM meta WHERE key = 'source_body_offset_repair_v1'").rowcount
late = (vault / old).with_name(asked["late_name"])
assert not late.exists()
late.write_bytes(asked["late_text"].encode())
owner = vault.stat()
os.chown(late, owner.st_uid, owner.st_gid)
with closing(sqlite3.connect(index)) as db:
    ((changed,),) = db.execute("SELECT path FROM pages WHERE title = ?", (asked["changed_title"],))
with (vault / changed).open("a") as page:
    page.write(asked["changed_text"])
with closing(sqlite3.connect(index)) as db:
    (rows,) = db.execute("SELECT count(*) FROM pages WHERE path = ?", (str(late.relative_to(vault)),)).fetchone()
    (shape,) = db.execute("SELECT structure_json FROM pages WHERE path = ?", (old,)).fetchone()
print(json.dumps({
    "missed_page_on_disk": late.is_file(), "missed_page_index_rows": rows,
    "changed_page_on_disk": asked["changed_text"] in (vault / changed).read_text(),
    "old_row_body_offset": json.loads(shape)["source_body_start"], "repair_marks_removed": marks,
    "broken_headers": {name: (vault / name).read_bytes().hex() for name in asked["broken"]},
}))
"""

READINESS_PROBE = """
import json, urllib.error, urllib.request
try:
    body = urllib.request.urlopen("http://127.0.0.1:8765/health/ready", timeout=20).read()
except urllib.error.HTTPError as error:
    body = error.read()
print(json.dumps(json.loads(body).get("vault_store")))
"""


def host_path(mounts: list[dict[str, Any]], path: str) -> str:
    """Where a path of a container is on the host, from the mounts that `docker inspect` lists."""

    holders = [mount for mount in mounts if path.startswith(mount["Destination"].rstrip("/") + "/")]
    if not holders:
        raise StepFailure("a cell's volume is on no mount of the K3s container")
    mount = max(holders, key=lambda mount: len(mount["Destination"]))
    return mount["Source"].rstrip("/") + path[len(mount["Destination"].rstrip("/")):]


def left_behind(state: dict[str, Any]) -> dict[str, Any]:
    """The evidence that a stopped cell's volume holds every prepared case, or a failure that names the missing ones."""

    seen = {key: value for key, value in state.items() if key != "broken_headers"}
    unchanged = [name for name in BROKEN_PAGES if state["broken_headers"].get(name) == BROKEN_HEADER.encode().hex()]
    seen["broken_headers_as_written"] = len(unchanged)
    wanted = {"missed_page_on_disk": True, "missed_page_index_rows": 0, "changed_page_on_disk": True,
              "old_row_body_offset": None, "broken_headers_as_written": len(BROKEN_PAGES)}
    wrong = [key for key, value in wanted.items() if seen[key] != value]
    if wrong:
        raise StepFailure(f"the stopped cell does not hold the prepared state: {', '.join(wrong)}")
    return seen


@dataclass
class Hold:
    """One hold of one cell, as the watch saw it. The image and store fields come from the StatefulSet."""

    cell: str
    kind: str
    started_at: str
    target: str | None = None
    previous: str | None = None
    store_action: str | None = None
    restore_point: bool = False

    def summary(self) -> dict[str, Any]:
        return {"cell": self.cell, "kind": self.kind, "started_at": self.started_at,
                "keeps_image": None if self.target is None else self.target == self.previous,
                "store_action": self.store_action, "restore_point": self.restore_point}


@dataclass
class HoldWatch:
    """Samples the three rows, and the StatefulSet of a cell in a hold, so that no attempt passes unseen."""

    ctx: Context
    holds: list[Hold] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    _stop: asyncio.Event = field(default_factory=asyncio.Event)
    _task: asyncio.Task[None] | None = None

    def start(self) -> None:
        self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        self._stop.set()
        if self._task is not None:
            await self._task

    def of(self, tenant: Tenant, kind: str = "upgrade") -> list[Hold]:
        return [hold for hold in self.holds if hold.cell == tenant.label and hold.kind == kind]

    def note(self, label: str, row: dict[str, Any]) -> Hold | None:
        """The hold this row is in, added when it is a new one."""

        if not row.get("hold_kind") or row.get("hold_started_at") is None:
            return None
        started = row["hold_started_at"].isoformat()
        for hold in self.holds:
            if (hold.cell, hold.kind, hold.started_at) == (label, row["hold_kind"], started):
                return hold
        self.holds.append(Hold(label, row["hold_kind"], started))
        return self.holds[-1]

    @staticmethod
    def read(hold: Hold, annotations: dict[str, str]) -> None:
        """Keep the first value seen: an ending hold clears its annotations."""

        hold.target = hold.target or annotations.get(UPGRADE_TARGET_ANNOTATION)
        hold.previous = hold.previous or annotations.get(PREVIOUS_IMAGE_ANNOTATION)
        hold.store_action = hold.store_action or annotations.get(STORE_MIGRATION_ANNOTATION)
        hold.restore_point = hold.restore_point or STORE_RESTORE_POINT_ANNOTATION in annotations

    async def _run(self) -> None:
        while not self._stop.is_set():
            for tenant in self.ctx.tenants:
                try:
                    hold = self.note(tenant.label, await self.ctx.cell(tenant.cell_id))
                    if hold is not None:
                        self.read(hold, await annotations_of(self.ctx, tenant.cell_id))
                except Exception as error:  # noqa: BLE001 - one missed sample is recorded, and the next one follows
                    self.errors.append(f"{type(error).__name__}: {error}"[:200])
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._stop.wait(), 1.0)


def store_settings(*, named: list[str], back: list[str], retry: dict[str, str]) -> list[str]:
    """The environment that the chart renders from the `cellctl.storeMigration*` values an operator edits."""

    return [
        f"CELLCTL_STORE_MIGRATION_CELL_IDS={json.dumps(named)}",
        f"CELLCTL_STORE_MIGRATION_ROLLBACK_CELL_IDS={json.dumps(back)}",
        f"CELLCTL_STORE_MIGRATION_RETRY_AFTER={json.dumps(retry)}",
    ]


@dataclass
class StoreMove:
    ctx: Context
    watch: HoldWatch
    outcome: dict[int, str] = field(default_factory=dict)
    # Every page each cell acknowledged: title to the marker its text holds.
    pages: dict[str, dict[str, str]] = field(default_factory=lambda: {"A": {}, "B": {}, "C": {}})
    # The marker of every record and plan item each cell acknowledged.
    items: dict[str, list[str]] = field(default_factory=lambda: {"A": [], "B": [], "C": []})
    late_reads: list[dict[str, Any]] = field(default_factory=list)
    interrupted: list[str] = field(default_factory=list)
    closed_hour: int = 0
    retry_after: str = ""

    # --- what a proof does to the cells -------------------------------------------------------

    async def name_cells(self, *, named: tuple[Tenant, ...] = (), back: tuple[Tenant, ...] = (),
                         retry: dict[str, str] | None = None) -> None:
        settings = store_settings(named=[t.cell_id for t in named], back=[t.cell_id for t in back], retry=retry or {})
        await asyncio.to_thread(self.ctx.kubectl, "set", "env", "deployment/cellctl", "--namespace", CLOUD_NAMESPACE, *settings)
        await asyncio.to_thread(self.ctx.kubectl, "rollout", "status", "deployment/cellctl", "--namespace",
                                CLOUD_NAMESPACE, "--timeout=180s")

    async def open_window(self, tenant: Tenant, record: StepRecord) -> None:
        """Open this cell's window in an hour with room for the attempt. The other windows stay closed."""

        wait = seconds_until_quiet_hour(dt.datetime.now(dt.UTC), 25)
        record.evidence.setdefault("waited_for_hour_seconds", []).append(round(wait))
        if wait:
            await asyncio.sleep(wait)
        await self.touch(tenant)
        await set_windows(self.ctx, [tenant], dt.datetime.now(dt.UTC).hour)

    async def close_windows(self) -> None:
        await set_windows(self.ctx, list(self.ctx.tenants), self.closed_hour)

    async def touch(self, tenant: Tenant) -> None:
        """One request, so that the cell's idle clock runs: a cell with none since its start never counts as idle."""

        async with self.session(tenant) as session:
            await session.call("search_memory", {"query": "store move"})

    @staticmethod
    def session(tenant: Tenant) -> contextlib.AbstractAsyncContextManager[MeasuredSession]:
        assert tenant.client is not None
        return tenant.client.mcp()

    async def save(self, tenant: Tenant, stage: str, count: int = 1) -> None:
        async with self.session(tenant) as session:
            for index in range(count):
                title, marker = f"Store move {tenant.label} {stage} {index + 1}", secrets.token_hex(12)
                result = await session.governed_write({
                    "title": title, "content": f"# {title}\n\n## Observations\n\n- [rehearsal] {marker} #rehearsal\n"})
                if result.is_error or result.error_code:
                    raise StepFailure(f"cell {tenant.label} refused a save ({stage}): {result.error_code or 'tool error'}")
                self.pages[tenant.label][title] = marker
                await asyncio.sleep(PAGE_PACE_SECONDS)
            item = f"{stage} {secrets.token_hex(6)}"
            await self.settled(tenant, session, "add_record", {
                "collection": ROWS, "item": {"marker": item}, "new_collection": {"natural_key": ["marker"]},
                "why": "A rehearsal row."})
            if not self.items[tenant.label]:
                await self.settled(tenant, session, "manage_memory", {"operation": "plans.create", "arguments": {
                    "manifest_path": PLAN_PATH, "manifest_text": PLAN_MANIFEST, "why": "A rehearsal plan.", "scaffold": True}})
            await self.settled(tenant, session, "add_plan_item", {
                "collection": PLAN, "item": {"title": item}, "why": "A rehearsal plan item."})
            self.items[tenant.label].append(item)

    @staticmethod
    async def settled(tenant: Tenant, session: MeasuredSession, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        result = await retried(lambda: session.call(tool, arguments), seconds=SETTLE_SECONDS)
        if result.is_error or result.error_code:
            raise StepFailure(f"cell {tenant.label} refused {tool}: {result.error_code or 'tool error'}")
        return result.structured

    async def create_collection(self, tenant: Tenant, marker: str) -> bool:
        """Whether the cell acknowledged the row. A lost connection counts as not acknowledged."""

        try:
            async with self.session(tenant) as session:
                result = await session.call("add_record", {
                    "collection": INTERRUPTED_ROWS, "item": {"marker": marker},
                    "new_collection": {"natural_key": ["marker"]}, "why": "A row whose create a restart interrupts."})
        except Exception as error:  # noqa: BLE001 - the pod ends under this call on purpose
            self.interrupted.append(type(error).__name__)
            return False
        if result.is_error or result.error_code:
            self.interrupted.append(result.error_code or "tool error")
        return not (result.is_error or result.error_code)

    async def interrupted_rows(self, tenant: Tenant) -> list[str]:
        """The rows of that collection; none when the cell has no such collection. A row can appear after the cell is ready."""

        deadline = time.monotonic() + SETTLE_SECONDS
        while True:
            async with self.session(tenant) as session:
                result = await session.call("query_records", {"collection": INTERRUPTED_ROWS, "limit": 100})
            rows = [] if result.is_error or result.error_code else (result.structured or {}).get("rows") or []
            if rows or time.monotonic() > deadline:
                return [row.get("marker") for row in rows]
            await asyncio.sleep(3)

    async def back_up(self, tenant: Tenant) -> str:
        """The nightly rule skips a cell that has a backup from this window, and a move's restore point is one."""

        await self.ctx.execute("UPDATE exomem_cloud_cells SET last_backup_at = now() - interval '1 day' "
                               "WHERE cell_id = $1 AND hold_kind IS NULL", tenant.cell_id)
        return await self.ctx.backup(tenant.cell_id)

    async def read_all(self, tenant: Tenant) -> int:
        """Read back every page the cell ever acknowledged, by title and marker, and every record and plan item."""

        lost = {}
        async with self.session(tenant) as session:
            for title, marker in self.pages[tenant.label].items():
                # Just after a start a look-up by title can be refused while the page is there. Only a page that stays
                # away is lost; a late one is kept in the report.
                began = time.monotonic()
                while True:
                    reply = await session.call("read_page", {"page": title})
                    code = reply.error_code or ("tool error" if reply.is_error else "")
                    found = not code and marker in json.dumps(reply.structured)
                    waited = time.monotonic() - began
                    if found or waited > SETTLE_SECONDS:
                        break
                    self.late_reads.append({"cell": tenant.label, "page": title, "answer": code or "other text", "after_seconds": round(waited, 1)})
                    await asyncio.sleep(3)
                if not found:
                    lost[title] = code or "other text"
                await asyncio.sleep(PAGE_PACE_SECONDS)
            for tool, collection, column in (("query_records", ROWS, "marker"), ("query_plan_items", PLAN, "title")):
                # A row can be accepted before a query shows it.
                deadline = time.monotonic() + SETTLE_SECONDS
                while True:
                    rows = (await self.settled(tenant, session, tool, {"collection": collection, "limit": 100})).get("rows") or []
                    missing = set(self.items[tenant.label]) - {row.get(column) for row in rows}
                    if not missing or time.monotonic() > deadline:
                        break
                    await asyncio.sleep(3)
                if missing:
                    raise StepFailure(f"cell {tenant.label}: {tool} lacks {len(missing)} of {len(self.items[tenant.label])} item(s)")
        if lost:
            raise StepFailure(f"cell {tenant.label} lost {len(lost)} of {len(self.pages[tenant.label])} page(s): {dict(list(lost.items())[:3])}")
        return len(self.pages[tenant.label])

    async def run_in(self, tenant: Tenant, script: str, *arguments: str) -> str:
        """Run a short script in the cell's serving pod."""

        pod = await asyncio.to_thread(self.ctx.runtime_pod, tenant.cell_id)
        if pod is None:
            raise StepFailure(f"cell {tenant.label} has no pod to read")
        ran = await asyncio.to_thread(self.ctx.exec_in, namespace_name(tenant.cell_id), pod["metadata"]["name"],
                                      "python3", "-c", script, *arguments)
        return ran.stdout

    async def index_place(self, tenant: Tenant) -> dict[str, str]:
        """The cell's volume on the runner, and its word index on that volume. Only a serving pod can tell the second."""

        index = (await self.run_in(tenant, FIND_INDEX)).strip()

        def volume() -> str:
            claim = self.ctx.kube_json("get", "pvc", "cell-data", "--namespace", namespace_name(tenant.cell_id))
            spec = self.ctx.kube_json("get", "pv", claim["spec"]["volumeName"])["spec"]
            mounts = run(["docker", "inspect", "--format", "{{json .Mounts}}", self.ctx.stack.k3s.container]).stdout
            return host_path(json.loads(mounts), (spec.get("hostPath") or spec["local"])["path"])

        return {"volume": await asyncio.to_thread(volume), "index": index.removeprefix("/data/")}

    async def leave_the_index_behind(self, record: StepRecord, tenant: Tenant, place: dict[str, str]) -> None:
        """In a hold, once the server is gone: a page that the word index missed and a change that it missed, as a
        save right before the stop leaves them, and a row without its body offset, as earlier releases wrote it."""

        async def stopped() -> bool:
            # `runtime_pod` leaves out a pod that is still ending, and its server could still repair the index.
            pods = await asyncio.to_thread(self.ctx.kube_json, "get", "pods", "--namespace",
                                           namespace_name(tenant.cell_id), "--selector=!exomem.io/cell-job")
            return not pods["items"]

        title, marker, later = f"Rehearsal late page {tenant.label}", secrets.token_hex(12), secrets.token_hex(12)
        changed = f"Store move {tenant.label} before 2"
        asked = {**place, "old_title": f"Store move {tenant.label} before 1", "late_name": f"{title}.md",
                 "late_text": f"---\ntype: note\ntitle: {title}\n---\n# {title}\n\n{marker}\n", "broken": BROKEN_PAGES,
                 "changed_title": changed, "changed_text": f"\n{later}\n"}
        await wait_until(f"cell {tenant.label}'s server to stop", HOLD_TIMEOUT, stopped, interval=0.5)
        ran = await asyncio.to_thread(run, ["sudo", "python3", "-I", "-c", LEAVE_THE_INDEX_BEHIND, json.dumps(asked)], check=False)
        if ran.returncode:
            raise StepFailure(f"the stopped cell {tenant.label} could not be prepared: {ran.stderr.strip()[-200:]}")
        record.evidence[f"{tenant.label}_before_the_attempt"] = left_behind(json.loads(ran.stdout))
        # The attempt runs in the cell's next pod. With none yet, it starts from the state that was just read.
        if not await stopped():
            raise StepFailure(f"cell {tenant.label} started again before its volume was prepared")
        self.pages[tenant.label].update({title: marker, changed: later})

    async def broken_headers_whole(self, record: StepRecord, tenant: Tenant, kept_in: str) -> None:
        found = json.loads(await self.run_in(tenant, READ_PAGES, *BROKEN_PAGES))
        changed = [name for name in BROKEN_PAGES if found["pages"][name] != BROKEN_HEADER.encode().hex()]
        if changed or found["kept_in"] != kept_in:
            raise StepFailure(f"cell {tenant.label} keeps its pages in {found['kept_in']} mode, not {kept_in}, or changed "
                              f"the bytes of {len(changed)} page(s) whose front matter does not parse")
        record.evidence[f"{tenant.label}_broken_headers"] = {"kept_in": kept_in, "same_bytes": len(BROKEN_PAGES)}

    async def vault_store(self, tenant: Tenant) -> dict[str, Any]:
        return json.loads(await self.run_in(tenant, READINESS_PROBE)) or {}

    async def expect(self, record: StepRecord, tenant: Tenant, *, mode: str, outcome: str | None, stage: str) -> dict[str, Any]:
        """The cell's mode and last outcome, then every page, then one more save that is read back too."""

        state = await self.vault_store(tenant)
        record.evidence[f"{tenant.label}_vault_store"] = {key: state.get(key) for key in ("mode", "last_outcome")}
        if (state.get("mode"), state.get("last_outcome")) != (mode, outcome):
            raise StepFailure(f"cell {tenant.label} reports {record.evidence[f'{tenant.label}_vault_store']}, "
                              f"not mode {mode} with outcome {outcome}")
        await self.broken_headers_whole(record, tenant, mode)
        await self.read_all(tenant)
        await self.save(tenant, stage)
        record.evidence[f"{tenant.label}_pages_read"] = await self.read_all(tenant)
        return state

    async def one_hold(self, record: StepRecord, tenant: Tenant, before: int, *, image: str, keeps_image: bool,
                       action: str | None, behind: dict[str, str] | None = None) -> None:
        """Wait for exactly one new upgrade hold of this cell to start and end, and check what it was for. `behind` is
        the `index_place` of a cell whose word index the attempt must find behind the files."""

        async def begun() -> bool:
            return len(self.watch.of(tenant)) > before

        await wait_until(f"cell {tenant.label}'s hold to start", HOLD_TIMEOUT, begun)
        started = time.monotonic()
        if behind is not None:
            await self.leave_the_index_behind(record, tenant, behind)
        await self.ctx.wait_cell(tenant.cell_id, _running_ready(image), timeout=MOVE_TIMEOUT, interval=2.0,
                                 description=f"cell {tenant.label} to serve again")
        record.evidence[f"{tenant.label}_hold_seconds"] = round(time.monotonic() - started, 1)
        new = self.watch.of(tenant)[before:]
        record.evidence[f"{tenant.label}_holds"] = [hold.summary() for hold in new]
        if len(new) != 1:
            raise StepFailure(f"cell {tenant.label} went through {len(new)} holds, not one")
        hold, problems = new[0], []
        if hold.target != image or (hold.target == hold.previous) != keeps_image:
            problems.append(f"it went to another image than expected (keeps its image: {hold.target == hold.previous})")
        if (hold.store_action or "").split(":")[0] != (action or ""):
            problems.append(f"its store action was {hold.store_action!r}, not {action!r}")
        if action and not hold.restore_point:
            problems.append("no restore point was recorded before the store action")
        if self.watch.of(tenant, "restore"):
            problems.append("the cell was restored")
        if problems:
            raise StepFailure(f"cell {tenant.label}'s hold: {'; '.join(problems)}")

    async def rollout_runs(self) -> None:
        rollout = await self.ctx.rollout()
        if rollout.get("paused"):
            raise StepFailure(f"the rollout is paused: {rollout.get('error_code')}")

    # --- the proofs ---------------------------------------------------------------------------

    # 13
    async def three_file_cells_hold_pages(self, record: StepRecord) -> None:
        ctx = self.ctx
        if not (ctx.a.client and ctx.a.cell_id):
            raise StepFailure("the canary's connector is missing: steps 2 and 3 did not complete")
        await require_admission_room(ctx, record, "B and C", room=2)
        for tenant in (ctx.b, ctx.c):
            tenant.paid = True
            await redeem_invite(ctx, tenant, await seed_invite(ctx.substrate, tenant.email, paid=True))
            await activate_subscription(ctx, tenant)
            await ctx.wait_cell(tenant.cell_id, _running_ready(ctx.images.cell_v1), timeout=600,
                                description=f"cell {tenant.label} to run the baseline image and be ready")
            tenant.client = TenantClient(ctx.resolver, ctx.browser, tenant.session, ctx.substrate.redirect_uri)
            await first_session(tenant.client, StepRecord(0, f"first_session_{tenant.label}"))
        wait = seconds_until_next_day(dt.datetime.now(dt.UTC), MINUTES_NEEDED_IN_DAY)
        record.evidence["waited_for_the_next_utc_day_seconds"] = round(wait)
        if wait:
            await asyncio.sleep(wait)
        self.closed_hour = (dt.datetime.now(dt.UTC).hour + 12) % 24
        await self.close_windows()
        self.watch.start()
        for tenant in ctx.tenants:
            await self.run_in(tenant, WRITE_PAGES, BROKEN_HEADER, *BROKEN_PAGES)
            await self.save(tenant, "before", PAGES_PER_CELL)
            await self.expect(record, tenant, mode="file", outcome=None, stage="baseline")

    # 14
    async def a_move_on_an_older_image_fails_once(self, record: StepRecord) -> None:
        ctx, b = self.ctx, self.ctx.b
        await self.name_cells(named=(b,))
        await self.open_window(b, record)
        await self.one_hold(record, b, 0, image=ctx.images.cell_v1, keeps_image=True, action="migrate")
        await self.expect(record, b, mode="file", outcome="CELL_STORE_NOT_RELEASED", stage="after the failure")
        # The window is still open and the cell turns idle, so only the failure itself keeps a second attempt away.
        await asyncio.sleep(NO_SECOND_ATTEMPT_SECONDS)
        record.evidence["open_window_after_the_failure_seconds"] = NO_SECOND_ATTEMPT_SECONDS
        if len(self.watch.of(b)) != 1:
            raise StepFailure("the failed move was tried again without the operator")
        await self.close_windows()
        await self.rollout_runs()

    # 15
    async def the_canary_moves_inside_its_update(self, record: StepRecord) -> None:
        ctx = self.ctx
        place = await self.index_place(ctx.a)
        await self.name_cells(named=(ctx.a,))
        await ctx.deploy_release(ctx.images.cell_v2, RELEASE_V2)
        await self.one_hold(record, ctx.a, 0, image=ctx.images.cell_v2, keeps_image=False, action="migrate", behind=place)
        await self.expect(record, ctx.a, mode="store", outcome="CELL_STORE_MIGRATED", stage="after the move")
        await self.rollout_runs()

    # 16
    async def a_named_cell_that_waits_for_the_update_moves_inside_it(self, record: StepRecord) -> None:
        """C is named, its window opens, and it still runs the image without the capability: the move must wait for the
        update. A hold on the old image would fail and would need the operator."""

        ctx, c = self.ctx, self.ctx.c
        place = await self.index_place(c)
        await self.name_cells(named=(c,))
        await self.open_window(c, record)
        await self.one_hold(record, c, 0, image=ctx.images.cell_v2, keeps_image=False, action="migrate", behind=place)
        await self.expect(record, c, mode="store", outcome="CELL_STORE_MIGRATED", stage="after the move")
        await self.close_windows()
        await self.rollout_runs()

    # 17
    async def an_update_alone_does_not_repeat_a_failed_move(self, record: StepRecord) -> None:
        """The published release reports no reference for another attempt. The updated cell must give one for the
        attempt that failed there."""

        ctx, b = self.ctx, self.ctx.b
        await self.name_cells(named=(b,))
        await self.open_window(b, record)
        await self.one_hold(record, b, 1, image=ctx.images.cell_v2, keeps_image=False, action=None)
        state = await self.expect(record, b, mode="file", outcome="CELL_STORE_NOT_RELEASED", stage="after the update")
        self.retry_after = state.get("retry_after") or ""
        if not self.retry_after:
            raise StepFailure("the failed attempt gives the operator no reference for another one")
        await self.close_windows()

    # 18
    async def a_move_that_stops_halfway_leaves_a_whole_cell(self, record: StepRecord) -> None:
        ctx, b = self.ctx, self.ctx.b
        twin = (await self.run_in(b, MAKE_TWIN)).strip()
        try:
            await self.name_cells(named=(b,), retry={b.cell_id: self.retry_after})
            await self.open_window(b, record)
            await self.one_hold(record, b, 2, image=ctx.images.cell_v2, keeps_image=True, action="migrate")
            await self.unmoved_and_whole(record, b, "after half a move")
        finally:
            await self.run_in(b, REMOVE_TWIN, twin)

    async def unmoved_and_whole(self, record: StepRecord, tenant: Tenant, stage: str) -> str:
        """The attempt failed: the cell keeps its files and everything in them, saves, backs up, and gives the operator
        a new reference. The one named before is used up, so naming it still permits nothing more."""

        await self.close_windows()
        state = await self.vault_store(tenant)
        seen = record.evidence[f"{tenant.label}_{stage.replace(' ', '_')}"] = {key: state.get(key) for key in ("mode", "last_outcome")}
        if seen["mode"] != "file" or seen["last_outcome"] in (None, "CELL_STORE_MIGRATED", "CELL_STORE_NOT_RELEASED"):
            raise StepFailure(f"the move did not stop as arranged: {seen}")
        if state.get("retry_after") in (None, self.retry_after):
            raise StepFailure("this failure gives the operator no new reference")
        self.retry_after = state["retry_after"]
        await self.broken_headers_whole(record, tenant, "file")
        await self.read_all(tenant)
        await self.save(tenant, stage)
        await self.read_all(tenant)
        record.evidence["nightly_backup_taken"] = bool(await self.back_up(tenant))
        await self.close_windows()
        await self.read_all(tenant)
        return seen["last_outcome"]

    # 19
    async def a_killed_move_leaves_a_whole_cell(self, record: StepRecord) -> None:
        """The node kills cell-init while it moves the cell, as it does when memory runs out. The unit tests place the
        kill at each step of the install; here the container restarts and the controller sees what is left."""

        ctx, b = self.ctx, self.ctx.b
        await self.name_cells(named=(b,), retry={b.cell_id: self.retry_after})
        # The window can wait for the next hour, longer than the search for the process lasts.
        await self.open_window(b, record)
        killer = asyncio.create_task(asyncio.to_thread(
            run, ["sudo", "python3", "-I", "-c", KILL_THE_MOVE, str(HOLD_TIMEOUT)], check=False, timeout=HOLD_TIMEOUT + 30))
        try:
            await self.one_hold(record, b, 3, image=ctx.images.cell_v2, keeps_image=True, action="migrate")
        finally:
            killed = await killer
        record.evidence["killed_processes"] = killed.stdout.strip()
        if killed.returncode:
            raise StepFailure(f"no running move was found to kill: {killed.stderr.strip()[-200:]}")
        outcome = await self.unmoved_and_whole(record, b, "after a killed move")
        if outcome != "CELL_STORE_INTERRUPTED":
            raise StepFailure(f"the killed move is reported as {outcome}")

    # 20
    async def the_operator_permits_another_attempt(self, record: StepRecord) -> None:
        ctx, b = self.ctx, self.ctx.b
        place = await self.index_place(b)
        await self.name_cells(named=(b,), retry={b.cell_id: self.retry_after})
        await self.open_window(b, record)
        await self.one_hold(record, b, 4, image=ctx.images.cell_v2, keeps_image=True, action="migrate", behind=place)
        await self.expect(record, b, mode="store", outcome="CELL_STORE_MIGRATED", stage="after the move")
        await self.close_windows()

    # 21
    async def a_moved_cell_survives_a_restart_and_backs_up(self, record: StepRecord) -> None:
        ctx, c = self.ctx, self.ctx.c
        pod = await asyncio.to_thread(ctx.runtime_pod, c.cell_id)
        assert pod is not None
        # The process ends while it creates a collection: the start must finish that create or leave none of it.
        marker = secrets.token_hex(6)
        create = asyncio.create_task(self.create_collection(c, marker))
        await asyncio.sleep(CREATE_HEAD_START_SECONDS)
        await asyncio.to_thread(ctx.kubectl, "delete", "pod", pod["metadata"]["name"], "--namespace",
                                namespace_name(c.cell_id), "--grace-period=1", "--wait=true")
        acknowledged = await create
        record.evidence["create_acknowledged_before_the_restart"] = acknowledged

        async def replaced() -> bool:
            new = await asyncio.to_thread(ctx.runtime_pod, c.cell_id)
            return new is not None and new["metadata"]["uid"] != pod["metadata"]["uid"] and ctx.pod_ready(c.cell_id)

        await wait_until("the moved cell's new pod to be Ready", 600, replaced)
        await self.expect(record, c, mode="store", outcome="CELL_STORE_MIGRATED", stage="after a restart")
        # An acknowledged row must be there. Without an acknowledgement the start may have finished the create or not,
        # and then the same create must work again.
        kept = await self.interrupted_rows(c)
        record.evidence["rows_after_the_restart"] = len(kept)
        if not kept and not acknowledged:
            if not await self.create_collection(c, marker):
                raise StepFailure(f"cell C refuses the collection whose create a restart interrupted: {self.interrupted}")
            kept = await self.interrupted_rows(c)
        record.evidence["interrupted_create_answers"] = self.interrupted
        if kept != [marker]:
            raise StepFailure(f"cell C holds {len(kept)} row(s) after the interrupted create, not its one row")
        record.evidence["nightly_backup_taken"] = bool(await self.back_up(c))
        await self.close_windows()
        await self.expect(record, c, mode="store", outcome="CELL_STORE_MIGRATED", stage="after a backup")

    # 22
    async def the_way_back_keeps_every_later_save(self, record: StepRecord) -> None:
        ctx, c = self.ctx, self.ctx.c
        await self.name_cells(back=(c,))
        await self.open_window(c, record)
        await self.one_hold(record, c, 1, image=ctx.images.cell_v2, keeps_image=True, action="rollback")
        await self.expect(record, c, mode="file", outcome="CELL_STORE_ROLLED_BACK", stage="after the way back")
        await self.close_windows()

    # 23
    async def the_same_cell_moves_again(self, record: StepRecord) -> None:
        ctx, c = self.ctx, self.ctx.c
        await self.name_cells(named=(c,))
        await self.open_window(c, record)
        await self.one_hold(record, c, 2, image=ctx.images.cell_v2, keeps_image=True, action="migrate")
        await self.expect(record, c, mode="store", outcome="CELL_STORE_MIGRATED", stage="after the second move")

    # 24
    async def the_rows_say_moved_and_nothing_else_ran(self, record: StepRecord) -> None:
        ctx = self.ctx
        # Every window is open and every cell is named: a cell that is in the store must start nothing.
        for tenant in ctx.tenants:
            await self.touch(tenant)
        await self.name_cells(named=ctx.tenants)
        await set_windows(ctx, list(ctx.tenants), dt.datetime.now(dt.UTC).hour)

        async def records() -> dict[str, str] | None:
            found = {}
            for tenant in ctx.tenants:
                custody = (await ctx.cell(tenant.cell_id)).get("custody_observation") or "{}"
                custody = json.loads(custody) if isinstance(custody, str) else custody
                found[tenant.label] = (custody.get("store_move") or {}).get("state")
            record.evidence["store_move"] = found
            return found if set(found.values()) == {"moved"} else None

        await wait_until("each row to say that its cell moved", RECORD_TIMEOUT, records, interval=10)
        await asyncio.sleep(NO_SECOND_ATTEMPT_SECONDS)
        await self.rollout_runs()
        counts = {tenant.label: len(self.watch.of(tenant)) for tenant in ctx.tenants}
        record.evidence["upgrade_holds"] = counts
        if counts != {"A": 1, "B": 5, "C": 3}:
            raise StepFailure(f"the cells went through {counts} upgrade holds, not A 1, B 5 and C 3")


# (number, the proof, the proofs it needs). A step record takes its name from the method.
PROOFS: list[tuple[int, Callable[[StoreMove, StepRecord], Awaitable[None]], tuple[int, ...]]] = [
    (13, StoreMove.three_file_cells_hold_pages, ()),
    (14, StoreMove.a_move_on_an_older_image_fails_once, (13,)),
    (15, StoreMove.the_canary_moves_inside_its_update, (14,)),
    (16, StoreMove.a_named_cell_that_waits_for_the_update_moves_inside_it, (15,)),
    (17, StoreMove.an_update_alone_does_not_repeat_a_failed_move, (15,)),
    (18, StoreMove.a_move_that_stops_halfway_leaves_a_whole_cell, (17,)),
    (19, StoreMove.a_killed_move_leaves_a_whole_cell, (18,)),
    (20, StoreMove.the_operator_permits_another_attempt, (19,)),
    (21, StoreMove.a_moved_cell_survives_a_restart_and_backs_up, (16,)),
    (22, StoreMove.the_way_back_keeps_every_later_save, (21,)),
    (23, StoreMove.the_same_cell_moves_again, (22,)),
    (24, StoreMove.the_rows_say_moved_and_nothing_else_ran, (20, 23)),
]


async def run_store_move(ctx: Context) -> None:
    out = ctx.report.stages["store_move"] = {"status": "running", "cells": {"canary": "A", "named_too_early": "B", "there_and_back": "C"}}
    watch = HoldWatch(ctx)
    subject = StoreMove(ctx, watch)
    try:
        await run_proofs(ctx, subject, PROOFS, subject.outcome)
    finally:
        await watch.stop()
        out["holds"] = [hold.summary() for hold in watch.holds]
        out["late_reads"] = {"count": len(subject.late_reads), "samples": subject.late_reads[:10]}
        out["watch_errors"] = {"count": len(watch.errors), "samples": watch.errors[:5]}
        done = len(subject.outcome) == len(PROOFS) and all(status == PASSED for status in subject.outcome.values())
        out["status"] = "passed" if done else "failed"

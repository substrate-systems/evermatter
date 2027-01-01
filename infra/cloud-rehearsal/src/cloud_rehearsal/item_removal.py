"""The item-removal mode: remove one saved item from a disposable cell with the operator's script, as the runbook
`cloud-item-removal.md` does it (remove-item-from-cloud-cell task 8).

After provisioning, a client saves an item, a page that quotes it and the request note through the cell's own tools. The
mode runs the removal twice. The first run stops after `apply` and takes the way back, and the cell must serve the item
again. The second run goes to its end. Then no file of the cell, no folder of a pod and no log of the node may hold the
word that only the item had, and the quote that the owner let stay must still be found.

The cell is on TopoLVM, so its volumes are real. They are not encrypted, so this run does not show that a destroyed
volume cannot be read. The report holds names of steps, counts and digests of an invented account.
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from cellctl.manifests import namespace_name
from cellctl.state import NODE_CORE_CONTROLLED, NODE_CORE_LABEL, NODE_SWAP_INACTIVE, NODE_SWAP_LABEL

from . import images
from .infra import BACKUP_BUCKET, PG_DATABASE
from .report import StepFailure
from .shell import run, wait_for

if TYPE_CHECKING:
    from .scenarios import Context

SCRIPT_DIR = images.REPO_ROOT / "infra/scripts"
STEP_TIMEOUT = 3600
DEVIATIONS = (
    "the cell is on a disk of the node. The script is told that it is a rented volume with a key of its own, because it "
    "refuses such a cell otherwise",
    "the labels for swap and core dumps are set by hand, as the node's role sets them",
    "the mode ends an opening itself: it deletes the binding and every pod of the cell, as the cluster's cleanup does",
    "the guards that only admit the operator's Jobs are not in this cluster",
    "the approval is dated eight days back, so that the wait is over",
    "the folder of the runs is in the rehearsal's work folder, so the script needs no root",
)

# Runs the script as it ships, apart from the first and the last line of DEVIATIONS.
LAUNCH = """
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import cloud_item_removal as tool
listed = tool.requests.volumes
tool.STATE = Path(sys.argv[2])
tool.LOCAL_PROVISIONER = ''
tool.requests.volumes = lambda *args, **more: [{**each, 'key': tool.requests.OWN_KEY} for each in listed(*args, **more)]
sys.exit(tool.main(sys.argv[3:]))
"""

# The service refuses a note without one observation.
OBSERVED = "\n\n## Observations\n\n- [rehearsal] This note is part of a rehearsal. #rehearsal\n"

# Runs inside the cell: one call of the cell's own tools, as a connected client makes it.
CALL = """
import asyncio, json, os, sys
import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

async def main():
    token = os.environ.get('EVERMATTER_CLOUD_CELL_TOKEN') or os.environ['EXOMEM_CLOUD_CELL_TOKEN']
    async with httpx.AsyncClient(headers={'Authorization': 'Bearer ' + token}, timeout=120) as http:
        async with streamable_http_client('http://127.0.0.1:8765/mcp', http_client=http) as streams:
            async with ClientSession(streams[0], streams[1]) as session:
                await session.initialize()
                result = await session.call_tool(sys.argv[1], json.loads(sys.argv[2]))
                wire = result.model_dump(by_alias=True)
                print(json.dumps({'is_error': wire['isError'], 'result': wire.get('structuredContent') or {}}))

asyncio.run(main())
"""

# Runs inside the cell: the page whose text holds a phrase, with its reference.
PAGE = """
import json, os, re, sys
from pathlib import Path
vault = Path(os.environ.get('EVERMATTER_VAULT_PATH') or os.environ['EXOMEM_VAULT_PATH'])
found = []
for page in sorted(vault.rglob('*.md')):
    text = page.read_text(encoding='utf-8', errors='replace')
    name = re.search(r'^(?:exomem|evermatter)_id: *.?([0-9a-f-]{36})', text, re.M)
    if sys.argv[1] in text and name:
        found.append({'path': page.relative_to(vault).as_posix(), 'id': name[1]})
print(json.dumps(found))
"""

# Runs inside the cell: the files of its disk that hold a word, by count and by folder.
SEARCH = """
import json, os, sys
word, found, read = sys.argv[1].encode(), [], 0
for folder, _, files in os.walk('/data'):
    for name in files:
        path = os.path.join(folder, name)
        try:
            with open(path, 'rb') as source:
                tail = b''
                while block := source.read(1 << 20):
                    if word in tail + block:
                        found.append(path)
                        break
                    tail = block[-len(word):]
            read += 1
        except OSError:
            pass
print(json.dumps({'read': read, 'found': found}))
"""


class Removal:
    """One disposable cell, the script's surroundings and the operator's store."""

    def __init__(self, ctx: Context, record: dict[str, Any]) -> None:
        self.ctx, self.record = ctx, record
        self.cell = ctx.a.cell_id
        self.namespace = namespace_name(self.cell)
        self.folder = ctx.stack.workdir / "item-removal"
        self.state, self.store = self.folder / "state", self.folder / "store"
        for each in (self.state, self.store):
            each.mkdir(parents=True, mode=0o700)
        shim = self.folder / "k3s"
        shim.write_text('#!/bin/sh\nexec "$@"\n')  # the break-glass script calls `k3s kubectl`
        shim.chmod(0o700)
        kubeconfig = str(ctx.stack.k3s.kubeconfig)
        pg = ctx.stack.postgres
        self.env = {**os.environ, "K3S": str(shim), "KUBECONFIG": kubeconfig, "ADMIN_KUBECONFIG": kubeconfig,
                    "PGHOST": "127.0.0.1", "PGPORT": str(pg.host_port), "PGUSER": "substrate_owner",
                    "PGPASSWORD": pg.passwords["substrate_owner"], "PGDATABASE": PG_DATABASE}
        self.kubeconfig = kubeconfig
        self.owner, self.operator = (self._key(name) for name in ("owner", "operator"))

    def _key(self, name: str) -> tuple[Path, str]:
        path = self.folder / f"{name}.key"
        run(["age-keygen", "--output", str(path)])
        return path, run(["age-keygen", "-y", str(path)]).stdout.strip()

    def note(self, name: str, value: Any) -> None:
        self.record[name] = value

    def check(self, name: str, passed: bool) -> None:
        self.record["checks"][name] = passed
        if not passed:
            raise StepFailure(f"the item-removal check {name!r} failed")

    # --- the client ---

    def in_cell(self, script: str, *args: str, what: str) -> Any:
        pod = self.ctx.runtime_pod(self.cell)
        if pod is None:
            raise StepFailure(f"the runtime is absent during {what}")
        result = self.ctx.exec_in(self.namespace, pod["metadata"]["name"], "python3", "-c", script, *args, check=False)
        if result.returncode:
            raise StepFailure(f"{what} exited {result.returncode}: {(result.stderr.strip().splitlines() or [''])[-1][:300]}")
        return json.loads(result.stdout.strip().splitlines()[-1])

    def call(self, tool: str, **arguments: Any) -> dict:
        def reply() -> dict | None:
            answer = self.in_cell(CALL, tool, json.dumps(arguments), what=tool)
            warming = "MUTATION_WARMING" in json.dumps(answer["result"])  # refused before anything is written
            return None if warming else answer

        answer = wait_for(reply, timeout=120, interval=2, description=f"an answer of {tool}", retry_exceptions=())
        if answer["is_error"] or "error" in answer["result"]:
            raise StepFailure(f"{tool} refused: {json.dumps(answer['result'])[:300]}")
        return answer["result"]

    def page(self, phrase: str) -> str:
        def one() -> str | None:
            found = self.in_cell(PAGE, phrase, what="the search for a page")
            return f"evermatter://memory/{found[0]['id']}" if len(found) == 1 else None

        return wait_for(one, timeout=120, interval=3, description="the saved page")

    def finds(self, query: str, word: str) -> bool:
        return word in json.dumps(self.call("search_memory", query=query))

    # --- the operator ---

    def step(self, name: str, *args: str, expect: int = 0) -> str:
        began = time.monotonic()
        done = run([sys.executable, "-c", LAUNCH, str(SCRIPT_DIR), str(self.state), "--kubeconfig", self.kubeconfig,
                    name, *args], env=self.env, cwd=images.REPO_ROOT, check=False, timeout=STEP_TIMEOUT)
        self.record["steps"].append({"step": name, "exit": done.returncode, "seconds": round(time.monotonic() - began, 1)})
        if done.returncode != expect:
            said = (done.stderr.strip().splitlines() or [""])[-1]
            raise StepFailure(f"{name} exited {done.returncode}: {said[:1500]}")
        if name not in ("plan", "status", "read-back"):
            self.read_back(args[0])
        return done.stdout

    def read_back(self, run_id: str) -> None:
        """Copy the last export to the operator's store, and show the script what the store holds."""
        kept = json.loads((self.state / run_id / "run.json").read_text())
        if kept["exported"] != kept["read_back"]:
            copy = self.store / f"{kept['exported'][:12]}.age"
            copy.write_bytes((self.state / run_id / "cases.age").read_bytes())
            self.step("read-back", run_id, "--file", str(copy))

    def end_opening(self) -> None:
        bindings = self.ctx.kubectl("get", "rolebindings", "--namespace", self.namespace, "--output=name").stdout.split()
        openings = [each for each in bindings if "/break-glass-" in each]
        self.check("plan_used_one_opening", len(openings) == 1)
        self.ctx.kubectl("delete", "--namespace", self.namespace, *openings)
        self.ctx.kubectl("delete", "pods", "--all", "--namespace", self.namespace, "--wait=true")
        self.serves()

    def serves(self) -> None:
        wait_for(lambda: self.ctx.pod_ready(self.cell), timeout=900, interval=3, description="the cell to serve")

    def plan(self, note: str, *more: str) -> tuple[str, str, str]:
        """A plan, and what its owner reads in it. Gives the run, its digest and the owner's part."""
        out = self.step("plan", self.cell, "--note", note, "--recipient", self.operator[1],
                        "--start", time.strftime("%Y-%m-%d", time.gmtime()), "--window", "10:00 to 14:00 UTC",
                        "--speeds", "900,120,30", *more)
        run_id = re.search(r"^run=(\w+)", out, re.M)[1]
        answer = re.search(r"^plan digest=(\S+) blocks=(\S+) open=(\d+)", out, re.M)
        part = run(["age", "--decrypt", "--identity", str(self.owner[0]), str(self.state / run_id / "owner.age")]).stdout
        self.record["plans"].append({"blocks": answer[2], "open": int(answer[3]), "offered": answer[1] != "None"})
        self.end_opening()
        return run_id, answer[1], part

    def approve(self, run_id: str, digest: str) -> None:
        eight, nine = (time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(time.time() - days * 86400)) for days in (8, 9))
        self.step("approve", run_id, "--digest", digest, "--at", eight, "--asked-at", nine,
                  "--requester", str(self.record_account()))
        self.step("accept", run_id, "--recipient", self.operator[1])

    def record_account(self) -> str:
        """The person who asks. In this cell it is the account itself."""
        with_psql = run(["psql", "-X", "-At", "-v", "ON_ERROR_STOP=1", f"--set=cell={self.cell}"], env=self.env,
                        input_text="SELECT tenant_id FROM exomem_cloud_cells WHERE cell_id = :'cell';")
        return with_psql.stdout.strip()

    def holding(self, word: str) -> list[str]:
        """The files of the node, written since the item was saved, that hold the word: pod folders, logs and images."""
        found = run(["docker", "exec", self.ctx.stack.k3s.container, "sh", "-c",
                     'find /var/lib/rancher /var/lib/kubelet /var/log /tmp -type f -newer /tmp/item-removal-began '
                     '-exec grep -lF -- "$1" {} + 2>/dev/null || true', "search", word], timeout=1800)
        return found.stdout.split()


async def run_item_removal(ctx: Context) -> None:
    if not ctx.a.cell_id or not ctx.pod_ready(ctx.a.cell_id):
        raise StepFailure("the item-removal mode needs the provisioned cell to be Ready")
    record: dict[str, Any] = {"checks": {}, "steps": [], "plans": [], "deviations": list(DEVIATIONS)}
    ctx.report.stages["item_removal"]["evidence"] = record
    began = Removal(ctx, record)
    node = ctx.kube_json("get", "nodes")["items"][0]["metadata"]["name"]
    ctx.kubectl("label", "node", node, "--overwrite", f"{NODE_SWAP_LABEL}={NODE_SWAP_INACTIVE}",
                f"{NODE_CORE_LABEL}={NODE_CORE_CONTROLLED}")
    run(["docker", "exec", ctx.stack.k3s.container, "touch", "/tmp/item-removal-began"])
    await ctx.wait_cell(ctx.a.cell_id, lambda row: "inactive" in str(row.get("custody_observation")), timeout=600,
                        description="cellctl to report the node's labels")

    word = f"Zorvelka{ctx.stack.run_id}"  # only the item holds it
    quote = f"the harbour before the evening tide turned to the north in {ctx.stack.run_id}"
    began.call("save_source", title=f"Clinic letter {word}", source_kind="note",
               content=f"Nine grey boats lay in {quote}. The {word} treatment begins on a Monday.")
    began.call("create_note", title="Harbour notes", content=f"He wrote that boats lay in {quote}.{OBSERVED}",
               unlinked_reason="A rehearsal note that links nothing.")
    item = began.page(f"The {word} treatment")
    asked = f"Recipient: {began.owner[1]}"
    began.call("create_note", title="Please remove this", content=f"Item: {item}\n{asked}{OBSERVED}",
               unlinked_reason="A request that links nothing.")
    note = began.page(asked)
    began.check("the_item_is_found_before", began.finds(f"{word} treatment", "Clinic letter"))
    await ctx.backup(ctx.a.cell_id)  # an older copy that holds the item
    began.serves()

    # The first plan names the lines and offers nothing. The owner answers, and the second one is offered.
    first, digest, part = began.plan(note)
    began.check("the_first_plan_offers_nothing", digest == "None")
    code = re.search(r"^Case code: ([0-9a-f]{32})$", part, re.M)[0]
    rest = re.search(r"Remaining [0-9a-f]{10}: it may stay", part)
    began.check("the_quote_is_a_line", rest is not None)
    began.call("edit_note", note=note, action="replace_text", old_text=asked, new_text=f"{asked}\n{code}\n{rest[0]}",
               why="The owner answers the plan.")
    second, digest, _part = began.plan(note, "--after", first)
    began.check("the_second_plan_is_offered", digest != "None")
    began.approve(second, digest)
    for name in ("stop", "keep", "apply", "back"):
        began.step(name, second)
    began.serves()
    began.check("the_way_back_keeps_the_item", began.finds(f"{word} treatment", "Clinic letter"))

    # A run that went back ended its case, so the owner approves a plan again.
    third, digest, part = began.plan(note)
    if digest == "None":  # the answer for all remaining lines names the list of one plan
        rest_again = re.search(r"Remaining [0-9a-f]{10}: it may stay", part)
        if rest_again is not None and rest_again[0] != rest[0]:
            began.call("edit_note", note=note, action="replace_text", old_text=rest[0], new_text=rest_again[0],
                       why="The owner answers the new plan.")
        third, digest, _part = began.plan(note, "--after", third)
    began.check("the_plan_after_the_way_back_is_offered", digest != "None")
    began.approve(third, digest)
    for name in ("stop", "keep", "apply", "clean-backup", "swap", "start", "verify", "open"):
        began.step(name, third)
    began.serves()
    for name in ("check-backup", "list-points"):
        began.step(name, third)
    record["older_points"] = len(json.loads((began.state / third / "run.json").read_text())["older"])
    began.check("an_older_point_was_there", record["older_points"] >= 1)
    for name in ("retire-points", "destroy"):
        began.step(name, third)
    record["left"] = [line for line in began.step("status", third).splitlines() if line.startswith("left:")]
    began.check("the_run_left_no_copy", not record["left"])

    # A search for the word comes last, because the cell may keep what its owner searched for.
    on_disk = began.in_cell(SEARCH, word, what="the search of the disk")
    record["files_read"], record["files_found"] = on_disk["read"], on_disk["found"][:20]
    began.check("no_file_of_the_cell_holds_the_word", on_disk["read"] > 0 and not on_disk["found"])
    record["node_files_found"] = began.holding(word)[:20]
    began.check("no_file_of_the_node_holds_the_word", not record["node_files_found"])
    began.check("the_quote_is_still_found", began.finds(quote, "Harbour notes"))
    began.check("the_item_is_gone", not began.finds(f"{word} treatment", "Clinic letter"))
    began.call("create_note", title="After the removal", content=f"The account takes a save again.{OBSERVED}",
               unlinked_reason="A rehearsal note that links nothing.")
    row = await ctx.cell(ctx.a.cell_id)
    began.check("cellctl_has_the_cell_again", row.get("removal_active") is False and row.get("hold_kind") is None)
    await ctx.backup(ctx.a.cell_id)
    record["versions"] = _listing(ctx, began, third)


def _listing(ctx: Context, removal: Removal, run_id: str) -> dict[str, Any]:
    """The last step reads what the store still holds of the older copies. The store of this cluster has no lock, and the
    cluster has no media bucket, so the media listings are empty."""
    store, prefix = ctx.s3(), f"cells/{ctx.a.cell_id}/"
    versions, uploads = ({**store.get_paginator(call).paginate(Bucket=BACKUP_BUCKET, Prefix=prefix).build_full_result(),
                          "Prefix": prefix} for call in ("list_object_versions", "list_multipart_uploads"))
    nothing = {"Prefix": prefix}
    files = []
    for name, listing in (("versions", versions), ("uploads", uploads), ("media-versions", nothing),
                          ("media-uploads", nothing)):
        file = removal.folder / f"{name}.json"
        file.write_text(json.dumps(listing, default=lambda value: value.isoformat()))
        files += [f"--{name}", str(file)]
    removal.step("close", run_id, *files)
    return {"versions": len(versions.get("Versions", [])), "markers": len(versions.get("DeleteMarkers", [])),
            "ended_at": json.loads((removal.state / run_id / "run.json").read_text())["done"]}

"""No read door releases a page that a sensitivity class withholds from a restricted caller.

OpenSpec propagate-sensitivity-through-derivation task 4.5. A synthetic store-mode vault holds
canaries of four kinds: a page with its own class, a note that inherits the class by citing a
classified Source, a collection row built from a classified Source, and a binary whose Evidence
page is classified. A policy withholds the class from a non-owner caller, and a connector
boundary withholds it from a fenced owner. Each caller runs every registered read operation and
every hand-registered MCP prompt and resource, once before the vault derives its proofs and once
after. A leak is a canary's path, title or text in a result, or any other change that the
canaries make to what the caller reads (a count, a plan identity, a total): the result with the
canaries must equal the result without them.

Doors come from registries, never from a list kept here: the operations from `READ_INVOCATIONS`
with the arguments of `test_vault_store_read_surface.SAMPLES` (a new door fails until it has a
sample), the prompts and resources from what `register_adoption_mcp` registers on a server. Each
operation whose sample names a base page also runs against the canary of that kind, so a hidden
page is compared with an absent one. Not covered: the stored-original resource, which `build_server`
registers inline over its own runtime (its grant replay is proven in test_artifact_recovery), and a
session recap's subjects (proven in test_class_policy_laundering and test_class_policy_writer_twins).
"""

from __future__ import annotations

import asyncio
import copy
import dataclasses
import hashlib
import json
import string
from dataclasses import dataclass

import pytest
from fastmcp import FastMCP
from fastmcp.prompts import function_prompt
from fastmcp.resources import function_resource
from test_collection_store_writer import CID, KEY, OTHER, manifest_path, manifest_text
from test_connector_boundary import configured_boundary as configured_boundary  # noqa: F401
from test_deferred_write_advisory import _prepare_custody as prepare_advisory_custody
from test_episode_memory_command import _record as record_episode
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_graph_readers import UNIT_PAGES, write_pages
from test_vault_store_migration import DIAGRAM, build_indexes, vault  # noqa: F401
from test_vault_store_read_surface import (
    CLAIM,
    DATASET,
    LAMP,
    READ_INVOCATIONS,
    SAMPLES,
    SOURCE,
    answer,
    clear_reader_caches,
)
from test_vault_store_read_write import put, stored, writer  # noqa: F401
from test_vault_store_rederive import settle_to_the_end
from test_vault_store_write_path import planned, served  # noqa: F401

from evermatter import (
    adoption_run,
    attention,
    capabilities,
    derived_receipts,
    preserve,
    schema,
    server,
    viewer_map,
)
from evermatter import vault as vault_module
from evermatter.governance import egress, membership, policy, principal
from evermatter.governance.principal import library_scope, owner_principal, request_scope
from evermatter.vault_store import derivation, write

pytestmark = pytest.mark.timeout(900)

CLASS_SCOPE = "01ARZ3NDEKTSV4RRFFQ69G5FAV"
RESIDUAL_SCOPE = "01ARZ3NDEKTSV4RRFFQ69G5FB0"
RULE = "01ARZ3NDEKTSV4RRFFQ69G5FB2"
FINDINGS = manifest_path().replace("/Work/", "/Findings/")
FINDINGS_ID = "e8494be0-04b0-4fd8-8bdd-9b7daa2bc366"
CONTROL = "Knowledge Base/Notes/Ledger Control.md"
ADOPTION_FOLDER = "Heliotrope Archive"


@dataclass(frozen=True)
class PageSet:
    """One page of each canary kind, under names that no other page of the vault shares."""

    stem: str
    markers: tuple[str, str, str, str]
    row_key: str
    source_id: str

    @property
    def direct(self) -> str:
        return f"Knowledge Base/Notes/{self.stem} Direct.md"

    @property
    def source(self) -> str:
        return f"Knowledge Base/Sources/{self.stem} Panel.md"

    @property
    def cited(self) -> str:
        return f"Knowledge Base/Notes/{self.stem} Summary.md"

    @property
    def binary(self) -> str:
        return f"Knowledge Base/Evidence/Records/{self.stem.lower()}.bin"

    @property
    def row(self) -> str:
        return f"{self.stem} finding row"

    def needles(self) -> list[str]:
        """What must not leave: each path, each title and each body text."""
        return [self.direct, self.source, self.cited, self.binary, self.binary + ".md",
                f"{self.stem} Direct", f"{self.stem} Panel", f"{self.stem} Summary", *self.texts()]

    def texts(self) -> list[str]:
        """The needles that no path argument can echo: a row title or a body text."""
        return [self.row, *self.markers]


CANARIES = PageSet("Zebracorn", ("opaline-cadence-17", "amber-tide-23", "violet-ember-31", "indigo-vessel-47"),
                   KEY, "aa557913-9c8b-4e2a-befa-eccb78f6bc00")
#: The same shapes, unclassified. The baseline holds them, so what a page that lives only in the
#: store costs every reader (a sidecar diagnostic, a revision) is the same with and without canaries.
DECOYS = PageSet("Heron", ("pewter-lantern-11", "russet-gull-29", "sable-marsh-37", "umber-reef-53"),
                 OTHER, "bb557913-9c8b-4e2a-befa-eccb78f6bc01")
#: Each base page that a sample names, and the canary of its kind. A sample that names one runs
#: again against the canary, so a read that takes an address is asked for the hidden page.
ADDRESSED = {
    CLAIM: CANARIES.direct,
    SOURCE: CANARIES.source,
    SOURCE.removesuffix(".md"): CANARIES.source.removesuffix(".md"),
    LAMP: CANARIES.cited,
    DIAGRAM: CANARIES.binary,
    DATASET: FINDINGS,
    "r-001": KEY,
}


def commit_pages(root, writer_, pages: PageSet, classes: list[str]) -> None:
    """Commit the three page kinds through the governed write path, without deriving any proof."""
    raw = f"{pages.stem.lower()} synthetic bytes".encode()
    digest = hashlib.sha256(raw).hexdigest()
    physical = root / pages.binary
    physical.parent.mkdir(parents=True, exist_ok=True)
    physical.write_bytes(raw)
    sidecar = preserve._render_sidecar(
        artifact_name=physical.name, scope="Archive", category="Records", date_iso="2026-01-01",
        description=f"{pages.stem} scan summary {pages.markers[3]}", binary_sha256=digest, binary_size=len(raw),
        governance_artifact_path=pages.binary, governance_artifact_sha256=digest,
        governance_artifact_size=len(raw), sensitivity=classes).encode()
    marking = f"sensitivity: [{', '.join(classes)}]\n" if classes else ""
    with library_scope():
        vault_module.batch_atomic_write([
            planned(root, pages.direct, f"---\ntitle: {pages.stem} Direct\ntype: note\n{marking}---\n"
                    f"# {pages.stem} Direct\n\nThe lighthouse lantern keeper logged {pages.markers[0]}.\n"),
            planned(root, pages.source, f"---\ntitle: {pages.stem} Panel\ntype: source\nexomem_id: {pages.source_id}\n"
                    f"{marking}---\n# {pages.stem} Panel\n\nThe lighthouse lantern panel read {pages.markers[1]}.\n"),
        ], vault_root=root, post_commit_fanout=False)
        vault_module.batch_atomic_write([
            planned(root, pages.cited, f"---\ntitle: {pages.stem} Summary\ntype: note\nsources: ['[[{pages.stem} Panel]]']\n"
                    f"---\n# {pages.stem} Summary\n\nThe lighthouse lantern summary says {pages.markers[2]}.\n"),
        ], vault_root=root, post_commit_fanout=False)
        write.commit(writer_, write.StoreChange(write.Origin.GOVERNED, "evidence", puts=(
            write.PagePut(pages.binary + ".md", sidecar),)))


def commit_row(writer_, pages: PageSet) -> None:
    """Commit the row that cites the set's Source."""
    with library_scope():
        writer_.append_record(FINDINGS_ID, item={"title": pages.row}, item_key=pages.row_key,
                              sources=(pages.source,), why="record finding")


def commit_set(root, writer_, pages: PageSet, classes: list[str]) -> None:
    """Commit all four kinds, without deriving any proof."""
    commit_pages(root, writer_, pages, classes)
    commit_row(writer_, pages)


def prepare_files(root):
    """The shared pages and each sample's own state, as the read-surface proof prepares them (file mode)."""
    write_pages(root)
    write_pages(root, UNIT_PAGES)
    write_pages(root, {
        SOURCE: "---\ntitle: Beacon Survey\ntype: source\ncreated: 2025-01-01\n---\n"
        "# Beacon Survey\n\nThe lighthouse lantern uses oil.\n",
    })
    with (root / CLAIM).open("a") as page:
        page.write("\nA lantern observation. <!-- survey:beacon -->\n")
    record_episode(root)
    build_indexes(root)


def sample_arguments(root):
    arguments = {key: copy.deepcopy(SAMPLES[key]) for key in READ_INVOCATIONS}
    for value in arguments.values():
        if value.get("ref") == "$review":
            items = attention.attention(
                root, categories=["unprocessed_source"], limit=0, record_surfacing=False).items
            value["ref"] = next(item.ref for item in items if item.path == SOURCE)
        if value.get("ref") == "$advisory":
            receipt, _fingerprint = prepare_advisory_custody(root, batch_id="b-surface", target_rel=CLAIM)
            value["ref"] = derived_receipts.advisory_result_ref(root, receipt)
    return arguments


def apply_class_policy(root, config):
    """A health class that only the owner holds, a residual scope that an external audience reads in full, and a client that the class fences."""
    governance = root / "Knowledge Base/_Governance"
    scopes = governance / "scopes"
    (governance / "rules").mkdir(exist_ok=True)
    for stale in (*scopes.glob("*.yaml"), *(governance / "rules").glob("*.yaml")):
        stale.unlink()
    (governance / "rules/external.yaml").write_text(
        f"governance_version: 1\nid: {RULE}\nscope_ids: [{RESIDUAL_SCOPE}]\naudience: external\nceiling: 6\n")
    (scopes / "health.yaml").write_text(
        f"governance_version: 1\nid: {CLASS_SCOPE}\nsensitivity: [health]\ndefault_deny: true\n")
    (scopes / "rest.yaml").write_text(f"governance_version: 1\nid: {RESIDUAL_SCOPE}\nresidual: true\n")
    data = json.loads(config.read_text())
    data["default_denied_scope_ids"] = [CLASS_SCOPE, RESIDUAL_SCOPE]
    issuer = data["clients"][0]["issuer"]
    data["clients"] = [
        {"issuer": issuer, "client_id": "fenced", "denied_scope_ids": [CLASS_SCOPE], "writable_scope_ids": []},
        {"issuer": issuer, "client_id": "full", "denied_scope_ids": [], "writable_scope_ids": []},
    ]
    config.write_text(json.dumps(data))
    assert not policy.load(root).blocked


@dataclass
class World:
    root: object
    writer: object
    arguments: dict
    authenticate: object
    run_id: str


@pytest.fixture
def world(vault, configured_boundary, request, monkeypatch):  # noqa: F811
    # The map stops at a 3.5 s wall-clock budget, and a loaded host stops it after a different number of pages on every
    # read, with or without canaries; no page decides that, so the proof reads it without the deadline.
    monkeypatch.setattr(viewer_map, "_SECONDS", 3600.0)
    config, authenticate = configured_boundary
    prepare_files(vault)
    arguments = sample_arguments(vault)
    root = request.getfixturevalue("served")
    writer_ = request.getfixturevalue("writer")
    loose = root / ADOPTION_FOLDER
    loose.mkdir()
    (loose / "heliotrope ledger.md").write_text("# Heliotrope ledger\n\nLegacy keeper entries.\n")
    with library_scope():
        writer_.create_collection(
            FINDINGS, manifest_text().replace(CID, FINDINGS_ID).replace("Work", "Findings"),
            why="create records", scaffold=False)
        run_id = adoption_run.start(root, path=ADOPTION_FOLDER)["run_id"]
    apply_class_policy(root, config)
    # An unclassified Source is released to a row only once its proof exists, so the decoys derive between the two.
    commit_pages(root, writer_, DECOYS, [])
    with library_scope():
        derivation.drain(root, writer_)
    commit_row(writer_, DECOYS)
    write.commit(writer_, put(CONTROL, b"---\ntitle: Ledger Control\ntype: note\n---\n# Ledger Control\n\nPlain entry.\n"))
    with library_scope():
        # A policy that selects by class owes every migrated page its classes, and a page without them is withheld.
        settle_to_the_end(root, writer_)
        derivation.drain(root, writer_)
    return World(root, writer_, arguments, authenticate, run_id)


def caller_principal(world, caller: str):
    """`non-owner`: an unfenced connector client under another audience, which a rule reads the residual scope for.
    `fenced-owner`: the owner signed in through a client that the class scope is denied to."""
    if caller == "fenced-owner":
        return world.authenticate("fenced")
    return dataclasses.replace(world.authenticate("full"), audience_id="external")


def invocations(arguments) -> dict[str, tuple[str, dict]]:
    """Every registered read with its sample, and again against the canary that matches each path it names."""
    missing = sorted(set(READ_INVOCATIONS) - set(SAMPLES))
    assert not missing, f"registered read operations without a sample in test_vault_store_read_surface: {missing}"

    def swap(value):
        if isinstance(value, dict):
            return {key: swap(item) for key, item in value.items()}
        if isinstance(value, list):
            return [swap(item) for item in value]
        return ADDRESSED.get(value, value) if isinstance(value, str) else value

    found = {}
    for key in sorted(READ_INVOCATIONS):
        found[key] = (key, arguments[key])
        swapped = swap(arguments[key])
        if swapped != arguments[key]:
            found[f"{key} @canary"] = (key, swapped)
    return found


def observe(world, who, only: set[str] | None = None) -> dict[str, object]:
    """What `who` reads from every registered read operation (from those of `only`), with every cache cold."""
    root = world.root
    clear_reader_caches(root)
    source_schema = schema.load_source_schema(root)
    results = {}
    for label, (key, call) in invocations(world.arguments).items():
        if only is not None and label not in only:
            continue
        egress.clear_decision_memo()
        membership.clear_memo()
        with request_scope(who):
            results[label] = answer(READ_INVOCATIONS[key], root, call, source_schema, store=True)
    return results


def mcp_doors(world, who, monkeypatch) -> dict[str, object]:
    """Each prompt, resource and resource template that the server registers by hand, read as `who`.

    `register_adoption_mcp` is the server's own registration of them. A whole server is not built here:
    its runtime opens a second store writer beside the one that this proof's vault already holds.
    """
    monkeypatch.setattr(principal, "resolve_mcp_principal", lambda: who)

    async def on_this_thread(fn, *args, **kwargs):
        # The store writer belongs to the thread that opened it; a served process hands a read to that thread.
        return fn(*args, **kwargs)

    monkeypatch.setattr(function_prompt, "call_sync_fn_in_threadpool", on_this_thread)
    monkeypatch.setattr(function_resource, "call_sync_fn_in_threadpool", on_this_thread)
    mcp = FastMCP("class policy doors")
    server.register_adoption_mcp(mcp, vault_root=world.root, surface_descriptor=capabilities.ActiveSurfaceDescriptor(
        surface="mcp", profile="product", tier2_enabled=False, product_commands=()))
    values = {"run_id": world.run_id}

    def uri(template: str) -> str:
        names = [field for _, field, _, _ in string.Formatter().parse(template) if field]
        unknown = [name for name in names if name not in values]
        assert not unknown, f"{template} has parameters without a value in this proof: {unknown}"
        return template.format(**{name: values[name] for name in names})

    async def read(target):
        try:
            with request_scope(who):
                result = await mcp.read_resource(target)
            return [str(item.content) for item in result.contents]
        except Exception as error:  # noqa: BLE001 - a refusal is an answer that the proof compares
            return {"refusal": type(error).__name__, "reason": str(error)}

    async def render(prompt):
        try:
            with request_scope(who):
                rendered = await (await mcp.get_prompt(prompt.name, {})).render({})
            return [message.content.text for message in rendered.messages]
        except Exception as error:  # noqa: BLE001
            return {"refusal": type(error).__name__, "reason": str(error)}

    async def collect():
        found = {}
        for prompt in await mcp.list_prompts():
            found[f"prompt {prompt.name}"] = await render(prompt)
        for resource in await mcp.list_resources():
            found[f"resource {resource.uri}"] = await read(str(resource.uri))
        for template in await mcp.list_resource_templates():
            found[f"template {template.uri_template}"] = await read(uri(template.uri_template))
        return found

    return json.loads(json.dumps(asyncio.run(collect()), default=str))


MISSING = object()
#: The host's own position, which no page of the vault decides, so a page edit between two reads cannot
#: calibrate it: the writer lease (holder, role, expiry and token move whenever an idle store releases and
#: retakes it) and the collection store's chain head (each row commit advances it). The needle scan still
#: reads these doors.
HOST_POSITION = {
    "coordination_status": {()},
    "maintain_memory:collections-store-adopt-local": {("plan_id",), ("preview", "fork_point")},
    "maintain_memory:collections-store-export": {("head",)},
}


def changed_paths(first, second, here=()) -> set[tuple]:
    """The JSON paths at which two answers differ; a list of another length differs as a whole."""
    if isinstance(first, dict) and isinstance(second, dict):
        return {path for key in first.keys() | second.keys()
                for path in changed_paths(first.get(key, MISSING), second.get(key, MISSING), (*here, key))}
    if isinstance(first, list) and isinstance(second, list) and len(first) == len(second):
        return {path for index, pair in enumerate(zip(first, second, strict=True)) for path in changed_paths(*pair, (*here, index))}
    return set() if first == second else {here}


def value_at(result, path) -> str:
    for step in path:
        if isinstance(result, dict):
            result = result.get(step, MISSING)
        elif isinstance(result, list) and isinstance(step, int) and step < len(result):
            result = result[step]
        else:
            result = MISSING
    return "<absent>" if result is MISSING else json.dumps(result, default=str)[:160]


def leaks(results, baseline, noise, pages: PageSet) -> dict[str, list[str]]:
    """Per door: a canary text in the answer, or a change that the canaries made and no re-read explains."""
    found = {}
    for label, result in results.items():
        text = json.dumps(result, default=str).lower()
        # An address that names a canary comes back in the answer, so only its texts count there.
        needles = pages.texts() if "@canary" in label else pages.needles()
        problems = [f"shows {needle!r}: ...{text[max(0, text.find(needle.lower()) - 70):text.find(needle.lower()) + 90]}..."
                    for needle in needles if needle.lower() in text]
        moved = sorted((path for path in changed_paths(baseline[label], result)
                        if not any(path[:len(quiet)] == quiet for quiet in noise.get(label, ()))), key=str)
        problems += [f"{'/'.join(map(str, path))}: {value_at(baseline[label], path)} -> {value_at(result, path)}"
                     for path in moved[:6]]
        if problems:
            found[label] = problems
    return found


@pytest.mark.parametrize("caller", ["non-owner", "fenced-owner"])
def test_a_restricted_caller_reads_no_canary_before_or_after_derivation(world, monkeypatch, caller):
    who = caller_principal(world, caller)
    root, writer_ = world.root, world.writer
    adoption = [world.run_id, ADOPTION_FOLDER, "heliotrope"]

    # Control: the owner reads the adoption run through the same doors, so a clean result is not an empty server.
    owner_doors = mcp_doors(world, owner_principal(surface="mcp"), monkeypatch)
    assert any(world.run_id in json.dumps(read_back) for read_back in owner_doors.values()), owner_doors
    assert any(label.startswith("prompt ") for label in owner_doors) and any(label.startswith("resource") for label in owner_doors)
    assert not [label for label, read_back in owner_doors.items() if isinstance(read_back, dict) and "refusal" in read_back], owner_doors

    baseline = observe(world, who)
    assert baseline["ask_memory"].get("hits"), f"the {caller} reads nothing, so the comparison proves nothing"

    commit_set(root, writer_, CANARIES, ["health"])
    reads = {}
    for phase in ("before derivation", "after derivation"):
        reads[phase] = observe(world, who), mcp_doors(world, who, monkeypatch)
        if phase == "before derivation":
            with library_scope():
                derivation.drain(root, writer_)

    # Control: the owner reads each canary, so a clean result cannot come from a vault that holds none.
    source_schema = schema.load_source_schema(root)
    with request_scope(owner_principal(surface="mcp")):
        owner = [answer(READ_INVOCATIONS["read_memory"], root, {"path": path}, source_schema, store=True)
                 for path in (CANARIES.direct, CANARIES.source, CANARIES.cited, CANARIES.binary + ".md")]
        owner.append(answer(READ_INVOCATIONS["record_memory:query"], root,
                            {"action": "query", "collection": FINDINGS}, source_schema, store=True))
    for read_back, text in zip(owner, (*CANARIES.markers, CANARIES.row), strict=True):
        assert text in json.dumps(read_back), f"the owner cannot read {text!r}: {read_back}"

    # An edit of a page in view moves every revision and clock that an answer carries, and nothing else. One edit
    # shows which paths those are, on the doors whose answer the canaries moved: the others need no calibration.
    moved = {label for label in baseline if any(changed_paths(baseline[label], observed[label]) for observed, _ in reads.values())}
    write.commit(writer_, put(CONTROL, b"---\ntitle: Ledger Control\ntype: note\n---\n# Ledger Control\n\nPlain entry, edited.\n"))
    with library_scope():
        derivation.drain(root, writer_)
    edited = observe(world, who, only=moved)
    noise = {label: changed_paths(reads["after derivation"][0][label], edited[label]) | HOST_POSITION.get(label, set())
             for label in moved}

    found = {}
    for phase, (observed, doors) in reads.items():
        if problems := leaks(observed, baseline, noise, CANARIES):
            found[phase] = problems
        for label, read_back in doors.items():
            text = json.dumps(read_back).lower()
            if shown := [needle for needle in (*CANARIES.needles(), *adoption) if needle.lower() in text]:
                found.setdefault(phase, {})[label] = shown
    assert not found, json.dumps(found, indent=1)[:8000]

"""The pack command through the real command pipeline: store-thread routing, the owner gate, and what a refusal says."""

from __future__ import annotations

import json
import time

import pytest
from domain_pack_support import (  # noqa: F401
    edited,
    files_of,
    in_store,
    settled,
    write_folder,
    zipped,
)
from test_collection_store_service import OWNER
from test_collection_store_service import service as service  # noqa: F401
from test_domain_packs_install import (
    BOOKS_PAGE,
    MY_BOOKS_FIELDS,
    PAGES,
    SKILL_PAGE,
    create_collection,
    front_of,
    second_create_refused,
    titles,
)

from evermatter import __main__ as cli
from evermatter import commands, record_memory, request_budget, writer_lease
from evermatter.cli_ops import OpError
from evermatter.collection_store import runtime
from evermatter.domain_packs import record as pack_record
from evermatter.domain_packs import switch
from evermatter.governance.principal import RequestPrincipal, request_scope

# A pack operation runs many store writes under a real service, so one test takes longer than the suite's 60 second default.
pytestmark = pytest.mark.timeout(300)

ZIP = "Knowledge Base/Evidence/packs/reading-list.zip"
MY_FIELDS = "    opinion_key: {type: string, required: true}\n"


def call(service, principal=OWNER, **arguments):  # noqa: F811
    """One call of the registered pack command, as an MCP request reaches it."""
    command = next(item for item in commands.product_commands_for("mcp") if item.name == "manage_packs")
    with request_scope(principal):
        return writer_lease.invoke_command(command, service.root, implicit_idempotency_scope="principal:test", **arguments)


def stored_pack(service) -> dict:  # noqa: F811
    target = service.root / ZIP
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(zipped(files_of("v1")))
    return {"zip": ZIP}


def leaf(result):
    """The command's own result: the mutation terminal carries the sentence in `user_summary` and keeps the rest of the leaf."""
    return {**result, "outcome": result.get("outcome") or result["user_summary"]}


def finished(run):
    """Rerun one confirmed pack call until it ends: a store that still publishes the last new collection pauses it."""
    deadline = time.monotonic() + 120
    while (result := run()).get("paused"):
        assert time.monotonic() < deadline, "The same confirmed call stayed paused."
        time.sleep(0.25)
    return result


def test_a_pack_installs_through_the_pipeline_and_its_skill_can_be_switched_off_and_on(service):  # noqa: F811
    source = stored_pack(service)

    plan_id = leaf(call(service, action="preview", source=source))["plan_id"]
    installed = finished(lambda: leaf(call(service, action="install", source=source, plan_id=plan_id)))

    assert installed["outcome"].startswith("Installed Reading list 1.0.0")
    assert len(titles(service)) == 3
    assert call(service, action="list")["packs"][0]["id"] == "reading-list"
    off = leaf(call(service, action="disable", pack="reading-list"))
    assert off["outcome"] and front_of(service.root, SKILL_PAGE)["status"] == switch.off_status()
    leaf(call(service, action="enable", pack="reading-list"))
    assert not front_of(service.root, SKILL_PAGE).get("status")


def test_the_command_line_takes_a_pack_folder_and_a_pack_id_without_json(service, tmp_path, capsys):  # noqa: F811
    folder = write_folder(tmp_path, files_of("v1"))["path"]
    vault = ["--vault", str(service.root), "--json"]

    assert cli.main(["pack", "preview", folder, *vault]) == 0
    plan_id = json.loads(capsys.readouterr().out)["data"]["plan_id"]

    def install():
        assert cli.main(["pack", "install", folder, "--plan-id", plan_id, *vault]) == 0
        return json.loads(capsys.readouterr().out)["data"]

    assert finished(install)["user_summary"].startswith("Installed Reading list 1.0.0")
    assert cli.main(["pack", "disable", "reading-list", *vault]) == 0
    assert front_of(service.root, SKILL_PAGE)["status"] == switch.off_status()


def test_enrolled_vault_refuses_cli_install_before_writes_when_no_service_serves_it(service, tmp_path, capsys, monkeypatch):  # noqa: F811
    folder = write_folder(tmp_path, files_of("v1"))["path"]
    args = ["--vault", str(service.root), "--json"]
    assert cli.main(["pack", "preview", folder, *args]) == 0
    plan_id = json.loads(capsys.readouterr().out)["data"]["plan_id"]

    with monkeypatch.context() as offline:
        offline.setattr(runtime, "_server", lambda _root: None)
        assert cli.main(["pack", "install", folder, "--plan-id", plan_id, *args]) != 0

    assert "COLLECTION_STORE_UNAVAILABLE" in capsys.readouterr().out
    assert pack_record.read(service.root, "reading-list").entry is None
    assert not (service.root / SKILL_PAGE).exists()


@pytest.mark.parametrize("stop", ["refusal", "deadline"])
def test_activation_retry_switches_off_a_skill_it_landed_before_a_mapped_collection_changed(service, monkeypatch, stop):  # noqa: F811
    from test_domain_packs_upgrade import SHELF_PAGE, with_shelf_skill

    mine = create_collection(service, BOOKS_PAGE, "My books", MY_BOOKS_FIELDS + "    author: {type: string}\n", "book_key")
    files = edited(files_of(), "collections/books.md", "    last_session: {type: string, references: {collection: '@sessions'}}\n", "")
    target = service.root / ZIP
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(zipped(with_shelf_skill(files)))
    source = {"zip": ZIP}
    resolutions = {"books": {"map": mine}}
    plan_id = leaf(call(service, action="preview", source=source, resolutions=resolutions))["plan_id"]
    set_field = switch.set_frontmatter_field

    def interrupt_second(root, *, path, **arguments):
        if stop == "refusal" and path == SHELF_PAGE:
            raise OpError("TEST_SWITCH_STOP", "test interrupted the second activation")
        result = set_field(root, path=path, **arguments)
        if stop == "deadline" and path == SKILL_PAGE:
            request_budget.current().deadline = time.monotonic() + request_budget.DELIVERY_RESERVE_SECONDS / 2
        return result

    with monkeypatch.context() as interrupted, request_budget.bound_to(240):
        interrupted.setattr(switch, "set_frontmatter_field", interrupt_second)
        stopped = leaf(call(service, action="install", source=source, plan_id=plan_id, resolutions=resolutions))
        # A store that still publishes the last new collection pauses the install before it reaches the skill switch.
        # A repeat without resolutions continues from the vault, not from the stored answer.
        patience = time.monotonic() + 120
        while stopped.get("paused") and not pack_record.read(service.root, "reading-list").entry.switch_pending:
            assert time.monotonic() < patience, "The same confirmed call stayed paused."
            time.sleep(0.25)
            stopped = leaf(call(service, action="install", source=source, plan_id=plan_id))

    if stop == "deadline":
        assert stopped["paused"] and "pack.install" in stopped["outcome"]
    else:
        assert stopped["stopped"] is True
    entry = pack_record.read(service.root, "reading-list").entry
    assert entry.state == "installed" and entry.switch_pending
    assert not front_of(service.root, SKILL_PAGE).get("status")
    assert front_of(service.root, SHELF_PAGE)["status"] == switch.off_status()

    def add_required_field():
        _, text = record_memory.collection_manifest(service.root, mine)
        changed = text.replace("  fields:\n", "  fields:\n    shelf_code: {type: string, required: true}\n", 1)
        checked = record_memory.record_memory(service.root, action="validate", collection=mine, manifest_text=changed)
        with writer_lease.mutation_step("test: revise books"):
            record_memory.record_memory(service.root, action="revise", collection=mine, manifest_text=changed,
                                        why="The owner now requires a shelf code", **checked["lifecycle_guards"])

    in_store(service, add_required_field)
    resumed = leaf(call(service, action="install", source=source, plan_id=plan_id))

    assert resumed["held"] == ["books"]
    assert front_of(service.root, SKILL_PAGE)["status"] == switch.off_status()
    assert front_of(service.root, SHELF_PAGE)["status"] == switch.off_status()
    assert pack_record.read(service.root, "reading-list").entry.switch_pending is None


def test_a_refusal_before_any_write_leads_with_its_cause_and_names_the_fix(service):  # noqa: F811
    with pytest.raises(OpError) as refusal:
        call(service, action="install", source=stored_pack(service))

    assert refusal.value.code == "PACK_PLAN_NOT_CONFIRMED"
    assert "pack.preview" in refusal.value.remediation
    assert pack_record.read(service.root, "reading-list").entry is None


def test_preview_points_to_the_invalid_entry_in_a_capability(service):  # noqa: F811
    source = stored_pack(service)
    files = edited(files_of("v1"), "pack.yaml", "used_by: [reading]", "used_by: [reading, books]")
    (service.root / source["zip"]).write_bytes(zipped(files))

    with pytest.raises(OpError) as refusal:
        call(service, action="preview", source=source)

    assert refusal.value.code == "PACK_CAPABILITY_INVALID"
    assert refusal.value.details["capability_position"] == 1
    assert refusal.value.details["used_by_position"] == 2
    assert "skill parts" in refusal.value.remediation


@pytest.mark.parametrize("version", ['" 1.0.0 "', '"1.0.0\\n"'])
def test_preview_validates_the_version_as_written(service, version):  # noqa: F811
    source = stored_pack(service)
    files = edited(files_of("v1"), "pack.yaml", "version: 1.0.0", f"version: {version}")
    (service.root / source["zip"]).write_bytes(zipped(files))

    with pytest.raises(OpError) as refusal:
        call(service, action="preview", source=source)

    assert refusal.value.code == "PACK_MANIFEST_INVALID"
    assert refusal.value.details["key"] == "version"


def test_a_stop_after_a_part_landed_leads_with_its_cause_not_an_unknown_commit(service):  # noqa: F811
    source = stored_pack(service)
    plan_id = leaf(call(service, action="preview", source=source))["plan_id"]
    with second_create_refused():
        assert leaf(call(service, action="install", source=source, plan_id=plan_id))["paused"] is True
    # The rerun creates the second collection, then meets someone else's collection where the third belongs.
    create_collection(service, PAGES["opinions"], "Mine", MY_FIELDS, "opinion_key")

    stopped = leaf(call(service, action="install", source=source, plan_id=plan_id))

    assert stopped["stopped"] is True
    assert "opinions" in stopped["outcome"] and "Move or rename" in stopped["outcome"]
    assert stopped["diagnostics"]["code"] == "PACK_RESUME_UNEXPECTED_TARGET"
    assert "MUTATION_COMMITTED_ACKNOWLEDGEMENT_UNCERTAIN" not in str(stopped)


def test_a_caller_who_is_not_the_owner_is_refused_before_anything_runs(tmp_path):
    external = RequestPrincipal(audience_id="external", surface="mcp")

    with request_scope(external), pytest.raises(OpError) as refusal:
        commands.op_manage_packs(tmp_path, "disable", pack="reading-list")

    assert refusal.value.code == "PACK_OWNER_ONLY"


def test_export_on_a_cloud_cell_says_that_it_runs_on_a_self_hosted_vault(tmp_path, monkeypatch):
    monkeypatch.setenv("EVERMATTER_CLOUD_CELL", "1")

    with request_scope(OWNER), pytest.raises(OpError) as refusal:
        commands.op_manage_packs(tmp_path, "export", pack="mine", selection={"version": "1.0.0", "title": "Mine", "description": "Mine."})

    assert refusal.value.code == "PACK_EXPORT_SELF_HOSTED_ONLY" and "self-hosted" in refusal.value.remediation


@pytest.mark.parametrize("stop", ["refusal", "deadline"])
def test_a_switch_that_stops_says_what_is_done_and_that_the_same_call_ends_it(service, monkeypatch, stop):  # noqa: F811
    """A person would take a pack for switched off while one of its skills still answers."""
    from test_domain_packs_upgrade import SHELF_PAGE, with_shelf_skill

    target = service.root / ZIP
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(zipped(with_shelf_skill(files_of())))
    source = {"zip": ZIP}
    plan_id = leaf(call(service, action="preview", source=source))["plan_id"]
    finished(lambda: leaf(call(service, action="install", source=source, plan_id=plan_id)))
    set_field, seen = switch.set_frontmatter_field, []

    def interrupt(root, *, path, **arguments):
        if stop == "refusal" and seen:
            raise OpError("TEST_SWITCH_STOP", "test interrupted the second switch")
        result = set_field(root, path=path, **arguments)
        seen.append(path)
        if stop == "deadline":
            request_budget.current().deadline = time.monotonic() + request_budget.DELIVERY_RESERVE_SECONDS / 2
        return result

    with monkeypatch.context() as interrupted, request_budget.bound_to(240):
        interrupted.setattr(switch, "set_frontmatter_field", interrupt)
        answer = call(service, action="disable", pack="reading-list")
    entry = pack_record.read(service.root, "reading-list").entry
    done, left = (next(part for part in entry.parts.values() if part.kind == "skill" and (part.target in seen) is is_done)
                  for is_done in (True, False))
    for said in (leaf(answer)["outcome"], answer["user_summary"]):
        assert f"is not finished. Skills that are done: {done.id}." in said and left.id not in said, said
        assert "Run pack.disable again for reading-list to finish." in said, said
    assert "unfinished_switch" not in str(answer)
    assert entry.switch_pending == "disable" and entry.state == "installed"
    listed = leaf(call(service, action="list"))["packs"]
    assert [pack["switch_pending"] for pack in listed if pack["id"] == "reading-list"] == [True]

    assert "Switched off" in leaf(call(service, action="disable", pack="reading-list"))["outcome"]
    entry = pack_record.read(service.root, "reading-list").entry
    assert entry.switch_pending is None and entry.state == "disabled"
    assert {front_of(service.root, page)["status"] for page in (SKILL_PAGE, SHELF_PAGE)} == {switch.off_status()}

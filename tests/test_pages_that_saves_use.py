"""The pages that saves use stay in place, and a save that finds one missing builds it again and goes on."""

from __future__ import annotations

import json
import shutil
import threading
from pathlib import Path

import pytest
from _public_call import public_call
from conftest import initialize_vault_state_offline
from record_fixtures import LEDGER_COLLECTION_PATH, ledger_item, setup_ledger_collection
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_write_no_loss import _mcp, _mcp_call

from evermatter import (
    add,
    init,
    needed_pages,
    project_keys,
    schema,
    semantic_language_registry,
    server_runtime,
    source_taxonomy,
    vault,
)
from evermatter.vocabulary import registry

KB = "Knowledge Base/"
NOTE = KB + "Notes/Insights/Tide tables.md"
PLAN = KB + "Planning/Work/_collection.md"
RECORDS = Path(LEDGER_COLLECTION_PATH).parent.as_posix()
KEYS = KB + "_Schema/project-keys.yaml"

#: One page of each kind that a save, a read or a start uses.
PAGES = (
    KB + "index.md", KB + "log.md", KB + "Sources/index.md", KB + "Notes/index.md", KB + "Entities/index.md",
    KEYS, KB + "_Schema/relation-registry.yaml", LEDGER_COLLECTION_PATH, PLAN,
    ".exomem/schema/SKILL.md", ".exomem/schema/references/page-types.md",
)
#: What a delete of each folder that holds such a page answers. The first two had a rule of their own before.
FOLDERS = {
    KB + "Sources": "APPEND_ONLY", KB + "_Schema": "WRITE_REFUSED",
    ".exomem/schema": "NEEDED_PAGE", ".exomem": "NEEDED_PAGE",
}


def _fill(root: Path) -> Path:
    from lifecycle_fixtures import planning_manifest

    init.init_vault(root, vault_layout="nested")
    log = root / KB / "log.md"
    text = log.read_text(encoding="utf-8")
    setup_ledger_collection(root)
    log.write_text(text, encoding="utf-8")
    note = root / NOTE
    note.parent.mkdir(parents=True, exist_ok=True)
    note.write_text(
        "---\nexomem_id: 7d9d1e2f-8f0a-4b6c-9d21-6f0f4a2b7c31\ntitle: Tide tables\ntype: insight\nstatus: active\n"
        "created: 2026-01-01\nupdated: 2026-01-01\ntags: [tide]\n---\n# Tide tables\n\nThe tide tables of the harbour.\n\n"
        "## Observations\n\n- [fact] The harbour has two tides a day #tide\n",
        encoding="utf-8",
    )
    plan = root / PLAN
    (plan.parent / "Items").mkdir(parents=True, exist_ok=True)
    plan.write_text(planning_manifest(), encoding="utf-8")
    return root


@pytest.fixture
def new_vault(tmp_path, monkeypatch):
    root = tmp_path / "vault"
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(root))
    return _fill(root)


@pytest.fixture
def store_vault(tmp_path, monkeypatch, coordinator_url, capsys):  # noqa: F811
    from test_vault_store_migration import (
        OPERATOR,
        OPERATOR_SECRET,
        build_indexes,
        migrate_apply,
        patch_store_mode,
    )

    from evermatter import __main__ as cli
    from evermatter.governance.principal import library_scope

    patch_store_mode(tmp_path, monkeypatch, coordinator_url)
    with library_scope():
        root = _fill(tmp_path / "vault")
        initialize_vault_state_offline(root, source="pages that saves use")
        with pytest.MonkeyPatch.context() as shell:
            shell.setenv(OPERATOR, OPERATOR_SECRET)
            assert cli._collections_main(["migrate", "--vault", str(root), "--apply"]) == 0
        build_indexes(root)
        assert migrate_apply(root) == 0, capsys.readouterr()
    monkeypatch.delenv("EVERMATTER_DISABLE_CORPUS_CACHE", raising=False)
    return root


def _files(mcp, operation, **arguments):
    return _mcp_call(mcp, "manage_memory", {"operation": f"files.{operation}", "arguments": arguments, "detail": "full"})


def _code(reply):
    return reply["error"]["code"] if "error" in reply else "done"


def _removals(mcp):
    """What a delete, a delete with every flag and a move of each page answer."""
    every_flag = {"force_orphan": True, "allow_curated": True, "force_superseded": True}
    return {
        page: (
            _code(_files(mcp, "delete", path=page, confirm=True)),
            _code(_files(mcp, "delete", path=page, confirm=True, **every_flag)),
            _code(_files(mcp, "move", old_path=page, new_path=KB + "Notes/Moved " + Path(page).name)),
        )
        for page in PAGES
    }


def _save_source(mcp, title, text="The harbour text."):
    return _mcp_call(mcp, "save_source", {
        "title": title, "source_kind": "article", "url": "https://example.org/a", "content": text})


def _call_of(name, tag):
    """The tool arguments of one ordinary save of the kind `name`."""
    return {
        "create_note": {
            "title": f"Buoy {tag}", "type": "insight", "unlinked_reason": "a first note",
            "content": f"# Buoy {tag}\n\nBuoys mark the channel.\n\n## Observations\n\n- [fact] Buoys are red #buoy\n"},
        "edit_note": {
            "note": "Tide tables", "why": "add a line", "action": "replace_text", "unlinked_reason": "plain",
            "old_text": "of the harbour.", "new_text": f"of the harbour. {tag}"},
        "add_record": {"collection": LEDGER_COLLECTION_PATH, "why": "log", "item": ledger_item(slug=f"entry-{tag.lower()}")},
        "add_plan_item": {"collection": PLAN, "why": "plan", "item": {
            "title": f"Ship {tag}", "kind": "outcome", "status": "active", "commitment": "committed", "horizon": "week"}},
        "save_evidence": {"scope": "Harbour", "category": "notes", "name": f"ev-{tag}.txt", "text": f"{tag} text"},
        "save_episode": {"summary": f"{tag}: talked about tides.", "subject": "Tides", "worked_on": ["the tide tables"]},
    }[name]


SAVES = ("create_note", "edit_note", "add_record", "add_plan_item", "save_evidence", "save_episode")


def _every_save(mcp, tag):
    """What one call of each kind of save answers, by tool."""
    codes = {"save_source": _code(_save_source(mcp, f"Harbour {tag}"))}
    return codes | {name: _code(_mcp_call(mcp, name, _call_of(name, tag))) for name in SAVES}


def _in_the_trash(root, path, text):
    trashed = root / KB / "_trash/2026-01-02" / Path(path).name
    trashed.parent.mkdir(parents=True)
    trashed.write_text(text, encoding="utf-8")
    trashed.with_name(trashed.name + ".meta.json").write_text(json.dumps({
        "original_path": path, "trashed_at": "2026-01-02T10:00:00Z", "kind": "file"}), encoding="utf-8")


def _warned(reply, words):
    return words in json.dumps(reply)


def _the_reply_leads_to_the_text(mcp, refused, *, called, text):
    """One sentence tells the person where the text is, and the call for the agent returns all of it."""
    assert refused["error"]["user_summary"] == (
        f'"{called}" is not saved, but its whole text is kept under that name in Evermatter\'s list of failed saves.')
    ref = refused["error"]["kept"]["ref"]
    step = refused["error"]["message"].partition("To read its whole text, call ")[2]
    name, listing = public_call("review_memory", {"mode": "queued-write"})
    listed = _mcp_call(mcp, name, listing)
    assert [(item["ref"], item["title"]) for item in listed["items"]] == [(ref, called)]
    name, reading = public_call("review_memory", {"mode": "queued-write", "ref": ref})
    assert step.startswith(f"{name}(") and ref in step.partition(")")[0], refused["error"]["message"]
    assert json.dumps(text) in json.dumps(_mcp_call(mcp, name, reading))


# --- the pages stay in place -------------------------------------------------------------------------------------


def test_file_storage_keeps_each_page_that_a_save_uses(new_vault, monkeypatch):
    before = {page: (new_vault / page).read_bytes() for page in PAGES}

    assert _removals(_mcp(monkeypatch)) == dict.fromkeys(PAGES, ("NEEDED_PAGE",) * 3)

    assert {page: (new_vault / page).read_bytes() for page in PAGES} == before


def test_file_storage_keeps_each_folder_that_holds_such_a_page(new_vault, monkeypatch):
    mcp = _mcp(monkeypatch)

    codes = {folder: _code(_files(mcp, "delete", path=folder, confirm=True, recursive=True, allow_curated=True,
                                  force_orphan=True, force_superseded=True)) for folder in FOLDERS}

    assert codes == FOLDERS
    assert all((new_vault / folder).is_dir() for folder in FOLDERS)


def test_the_single_store_keeps_each_page_that_a_save_uses(store_vault, monkeypatch):
    from test_vault_store_served import store_thread, worker_writes

    worker_writes(monkeypatch)
    with store_thread(store_vault):
        mcp = _mcp(monkeypatch)
        removals = _removals(mcp)
        folders = {folder: _code(_files(mcp, "delete", path=folder, confirm=True, recursive=True, allow_curated=True))
                   for folder in FOLDERS}
        saves = _every_save(mcp, "After")

    assert {page: codes for page, codes in removals.items() if "done" in codes} == {}
    # The store holds no shipped file, and has its own refusal for a collection's page.
    assert {page: removals[page] for page in PAGES[:7]} == dict.fromkeys(PAGES[:7], ("NEEDED_PAGE",) * 3)
    assert {removals[page][:2] for page in PAGES[-2:]} == {("NEEDED_PAGE",) * 2}
    assert folders == FOLDERS
    assert set(saves.values()) == {"done"}, saves


@pytest.mark.parametrize("storage", ["new_vault", "store_vault"])
def test_a_cloud_cell_keeps_each_page_that_a_save_uses(request, storage, monkeypatch):
    """A cell's own configuration, called over its signed door."""
    from test_cloud_upload_bridge import LOGIN_A, TOKEN, _configure_cell, _mcp_origin, _run

    from evermatter import server

    root = request.getfixturevalue(storage)
    monkeypatch.setenv("EVERMATTER_DISABLE_FILE_WATCHER", "1")
    key = _configure_cell(monkeypatch)
    mcp = server.build_server(require_auth=True)
    app = mcp.http_app(stateless_http=True, json_response=True, middleware=server.http_middleware(mcp))
    deleted, saved = {}, []

    async def scenario(client):
        async def call(number, tool, arguments):
            name, wire = public_call(tool, arguments)
            response = await client.post("/mcp", headers={
                "accept": "application/json, text/event-stream", "content-type": "application/json",
                "mcp-protocol-version": "2025-11-25", "authorization": f"Bearer {TOKEN}", **_mcp_origin(key, LOGIN_A),
            }, json={"jsonrpc": "2.0", "id": number, "method": "tools/call", "params": {"name": name, "arguments": wire}})
            result = response.json()["result"]
            return _code(result.get("structuredContent") or json.loads(result["content"][0]["text"]))

        for number, page in enumerate(PAGES, start=1):
            deleted[page] = await call(number, "manage_memory", {
                "operation": "files.delete", "arguments": {"path": page, "confirm": True, "force_orphan": True}})
        saved.append(await call(100, "save_source", {
            "title": "Harbour cell", "source_kind": "article", "url": "https://example.org/a", "content": "Text."}))

    try:
        _run(app, scenario)
    finally:
        mcp._evermatter_local_runtime_activation._shutdown.set()

    assert "done" not in deleted.values(), deleted
    assert {deleted[page] for page in PAGES[:7]} == {"NEEDED_PAGE"}
    assert saved == ["done"]
    assert all((root / page).is_file() for page in PAGES[:7])


def test_a_page_that_is_removed_by_hand_from_a_store_vault_stops_no_save(store_vault, monkeypatch):
    from test_vault_store_served import store_thread, worker_writes

    from evermatter.vault_store import projector, read

    worker_writes(monkeypatch)
    listings = [KB + "index.md", KB + "log.md", KB + "Sources/index.md"]
    with store_thread(store_vault):
        mcp = _mcp(monkeypatch)
        for page in listings:
            (store_vault / page).unlink()
        saves = _every_save(mcp, "After")
        projector.Projector(store_vault).run_pass()

        assert set(saves.values()) == {"done"}, saves
        assert all(read.page_exists(store_vault, page) for page in listings)


def test_a_preview_answers_as_the_call_does(new_vault):
    from evermatter import delete_file, move_file

    with pytest.raises(delete_file.DeleteFileError, match="NEEDED_PAGE"):
        delete_file.delete_file(new_vault, path=KB + "log.md", confirm=True, validate_only=True)
    with pytest.raises(move_file.MoveFileError, match="NEEDED_PAGE"):
        move_file.move_file(new_vault, old_path=KB + "index.md", new_path=KB + "Notes/Home.md", validate_only=True)


def test_other_pages_and_folders_still_go_and_a_kept_page_still_takes_edits(new_vault, monkeypatch):
    conflict = new_vault / KB / "index.sync-conflict-20260102-030405-ABCDEFG.md"
    conflict.write_text("# Copy\n", encoding="utf-8")
    mcp = _mcp(monkeypatch)
    edited = _files(mcp, "create", path=KEYS, content="schema_version: 1\n", overwrite=True)
    gone = {
        path: _code(_files(mcp, "delete", path=path, confirm=True, **flags))
        for path, flags in (
            (conflict.relative_to(new_vault).as_posix(), {}),
            (NOTE, {"force_orphan": True}),
            (RECORDS, {"recursive": True, "force_orphan": True}),
            (KB + "Notes/Insights", {"recursive": True, "force_orphan": True}),
            (KB + "Entities", {"recursive": True, "force_orphan": True, "allow_curated": True}),
        )
    }

    assert _code(edited) == "done"
    assert set(gone.values()) == {"done"}, gone
    assert (new_vault / KEYS).read_text(encoding="utf-8") == "schema_version: 1\n"
    assert _code(_save_source(mcp, "Afterwards")) == "done"


def test_the_one_line_that_the_refusal_names_gives_the_shipped_settings():
    line = "schema_version: 1\n"
    specs = (source_taxonomy.KIND_SPEC, source_taxonomy.DOMAIN_SPEC, semantic_language_registry.CATEGORY_SPEC)

    assert f"`{line.strip()}`" in needed_pages._SETTINGS
    for spec in specs:
        assert registry._build(spec, line).effective_digest == registry._build(spec, None).effective_digest


# --- a missing page is built again -------------------------------------------------------------------------------


@pytest.mark.parametrize("page", ["index.md", "log.md", "Sources/index.md"])
def test_a_save_builds_a_missing_page_again_and_says_so(new_vault, monkeypatch, page):
    mcp = _mcp(monkeypatch)
    (new_vault / KB / page).unlink()

    first = _save_source(mcp, "Harbour first")

    assert _code(first) == "done"
    assert _warned(first, f"The page {KB}{page} was missing, so Evermatter built it again.")
    assert "harbour-first" in (new_vault / KB / page).read_text(encoding="utf-8")
    second = _save_source(mcp, "Harbour second")
    assert _code(second) == "done"
    assert not _warned(second, "was missing")


@pytest.mark.parametrize("page", ["index.md", "log.md", "Sources/index.md"])
def test_each_other_kind_of_save_goes_on_without_the_page(new_vault, monkeypatch, page):
    """Each save meets the gap itself: the page is removed again before the next one."""
    mcp = _mcp(monkeypatch)
    codes = {}
    for name in SAVES:
        (new_vault / KB / page).unlink(missing_ok=True)
        codes[name] = _code(_mcp_call(mcp, name, _call_of(name, "Gap")))

    assert set(codes.values()) == {"done"}, codes


def test_a_missing_page_starts_from_its_copy_in_the_trash(new_vault, monkeypatch):
    """The copy comes back with the owner's text, so nothing has to be recovered."""
    page = new_vault / KB / "index.md"
    _in_the_trash(new_vault, KB + "index.md", page.read_text(encoding="utf-8") + "\nMy own line.\n")
    page.unlink()

    saved = _save_source(_mcp(monkeypatch), "Harbour first")

    assert _code(saved) == "done"
    assert _warned(saved, "put back its copy from the trash of 2026-01-02.")
    assert "My own line." in page.read_text(encoding="utf-8")


def test_two_saves_that_find_the_same_page_missing_build_one_page_and_both_are_kept(new_vault, monkeypatch):
    mcp = _mcp(monkeypatch)
    for page in ("index.md", "log.md", "Sources/index.md"):
        (new_vault / KB / page).unlink()
    start, replies = threading.Barrier(2), {}

    def save(title):
        start.wait()
        replies[title] = _save_source(mcp, title, text=f"{title} text.")

    threads = [threading.Thread(target=save, args=(title,)) for title in ("Harbour east", "Harbour west")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(120)

    assert {title: _code(reply) for title, reply in replies.items()} == {"Harbour east": "done", "Harbour west": "done"}
    log = (new_vault / KB / "log.md").read_text(encoding="utf-8")
    assert all(title in log for title in replies)
    assert log.count("\n# ") + log.startswith("# ") <= 1
    assert len(list((new_vault / KB / "Sources").rglob("*harbour-*.md"))) == 2


def test_a_page_that_cannot_be_built_again_keeps_the_text_of_the_save(new_vault, monkeypatch):
    page = new_vault / KB / "index.md"
    page.unlink()
    page.mkdir()
    mcp = _mcp(monkeypatch)

    refused = _save_source(mcp, "Harbour first")

    assert _code(refused) != "done"
    _the_reply_leads_to_the_text(mcp, refused, called="Harbour first", text="The harbour text.")
    assert str(new_vault) not in json.dumps(refused)
    page.rmdir()
    redeemed = _mcp_call(mcp, "manage_memory", {
        "operation": "review.redeem_save", "arguments": {"ref": refused["error"]["kept"]["ref"]}})
    assert _code(redeemed) == "done"
    assert list((new_vault / KB / "Sources").rglob("*harbour-first.md"))


def test_a_missing_collection_page_is_refused_with_the_way_back(new_vault, monkeypatch):
    (new_vault / LEDGER_COLLECTION_PATH).unlink()

    refused = _mcp_call(_mcp(monkeypatch), "add_record", _call_of("add_record", "Gap"))

    assert _code(refused) == "COLLECTION_NOT_FOUND"
    assert _warned(refused, "files.recover")


# --- the list of projects ----------------------------------------------------------------------------------------

OWN_KEYS = """schema_version: 1
projects:
  tide:
    folder: Tide Works
"""


def test_a_missing_project_list_comes_back_from_the_trash(new_vault):
    keys = new_vault / KEYS
    plan = project_keys.plan_project_keys(new_vault, ["tide"], folders={"tide": "Tide Works"})
    own = plan.writes[0].content
    _in_the_trash(new_vault, KEYS, own)
    keys.unlink()

    plan = project_keys.plan_project_keys(new_vault, ["tide"])

    assert plan.registry.folder_for("tide") == "Tide Works"
    assert plan.introductions == ()
    assert [write.content for write in plan.writes] == [own]
    assert "Check the folder names" in project_keys.missing_list_warnings(plan.writes)[0]


def test_a_save_that_starts_a_new_project_list_says_so(new_vault, monkeypatch):
    (new_vault / KEYS).unlink()
    mcp = _mcp(monkeypatch)
    call = {**_call_of("create_note", "Gap"), "projects": ["tide-works"]}

    first = _mcp_call(mcp, "create_note", call)
    second = _mcp_call(mcp, "create_note", {**_call_of("create_note", "Later"), "projects": ["tide-works"]})

    assert (_code(first), _code(second)) == ("done", "done")
    assert _warned(first, "list of projects was missing")
    assert not _warned(second, "list of projects was missing")


# --- starts and set-up -------------------------------------------------------------------------------------------


@pytest.mark.parametrize("gone", ["SKILL.md", "references/page-types.md", ""])
def test_a_start_puts_missing_shipped_files_back_in_a_vault_that_this_machine_knows(new_vault, gone, caplog):
    shipped = vault.shipped_schema_target(new_vault)
    kept = shipped / "references/frontmatter.md"
    if gone:
        kept.write_text(kept.read_text(encoding="utf-8") + "\nMy own line.\n", encoding="utf-8")
        (shipped / gone).unlink()
    else:
        shutil.rmtree(shipped)

    server_runtime._restore_shipped_schema()

    assert vault.resolve_vault() == new_vault.resolve()
    assert schema.load_source_schema(new_vault).source_types
    assert "missing shipped instruction files" in caplog.text
    assert not gone or "My own line." in kept.read_text(encoding="utf-8")


def test_a_start_writes_nothing_in_a_folder_that_no_record_proves_a_vault(tmp_path, monkeypatch):
    folder = tmp_path / "other"
    (folder / "Knowledge Base").mkdir(parents=True)
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(folder))

    server_runtime._restore_shipped_schema()

    assert [path.name for path in folder.rglob("*")] == ["Knowledge Base"]
    with pytest.raises(RuntimeError, match="does not look like a vault"):
        vault.resolve_vault()


@pytest.mark.parametrize("storage", ["new_vault", "store_vault"])
def test_a_forced_init_keeps_the_owner_settings_and_adds_a_missing_file(request, storage, monkeypatch):
    root = request.getfixturevalue(storage)
    if storage == "store_vault":
        from test_vault_store_migration import OPERATOR, OPERATOR_SECRET
        from test_vault_store_served import store_thread, worker_writes

        from evermatter.governance.principal import library_scope
        from evermatter.vault_store import read

        worker_writes(monkeypatch)
        with store_thread(root):
            assert _code(_files(_mcp(monkeypatch), "create", path=KEYS, content=OWN_KEYS, overwrite=True)) == "done"
        with pytest.MonkeyPatch.context() as shell:
            shell.setenv(OPERATOR, OPERATOR_SECRET)
            with library_scope():
                init.init_vault(root, force=True)
        with read.snapshot(root) as view:
            assert view.bodies([KEYS])[KEYS].decode() == OWN_KEYS
        return
    (root / KEYS).write_text(OWN_KEYS, encoding="utf-8")
    missing = root / KB / "_Schema/context-roles.yaml"
    missing.unlink()

    init.init_vault(root, force=True)

    assert (root / KEYS).read_text(encoding="utf-8") == OWN_KEYS
    assert missing.is_file()


# --- an unexpected error -----------------------------------------------------------------------------------------


@pytest.mark.parametrize("tool", ["save_source", "save_episode"])
def test_an_unexpected_error_before_the_commit_keeps_the_text(new_vault, monkeypatch, tool):
    from evermatter import episode_memory

    mcp = _mcp(monkeypatch)
    whole = " ".join(f"Tide {number} came in at the harbour." for number in range(400))
    arguments = {"title": "Harbour first", "source_kind": "article", "url": "https://example.org/a",
                 "content": whole} if tool == "save_source" else _call_of("save_episode", "First")

    def broken(*_args, **_kwargs):
        raise RuntimeError(f"no such thing: {new_vault}/x")

    with monkeypatch.context() as failing:
        for module in (add, episode_memory):
            failing.setattr(module, "batch_atomic_write", broken)
        refused = _mcp_call(mcp, tool, arguments)

    assert _code(refused) == "SAVE_FAILED"
    if tool == "save_source":
        _the_reply_leads_to_the_text(mcp, refused, called="Harbour first", text=whole)
    else:
        _the_reply_leads_to_the_text(mcp, refused, called="Tides", text=arguments["summary"])
    redeemed = _mcp_call(mcp, "manage_memory", {
        "operation": "review.redeem_save", "arguments": {"ref": refused["error"]["kept"]["ref"]}})
    assert _code(redeemed) == "done"

"""The list of a day after real saves, against what a read of the same memory gives.

A log entry that a test writes by hand holds what its author expects. A real save of a file writes the file and its page
and logs the file alone, so each kind of save that the log knows is made here by its ordinary command.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
import time
from collections import Counter
from collections.abc import Callable
from pathlib import Path

import pytest
from test_collection_store_migration import CID, PLANNING, legacy_vault
from test_managed_collections_migration import (
    coordinator_url as coordinator_url,  # noqa: F401 - the fixture, by name
)
from test_saves_of_days import write_rule
from test_vault_store_migration import ALPHA
from test_vault_store_migration import vault as vault  # noqa: F401 - the fixture, by name
from test_vault_store_read_write import stored as stored  # noqa: F401 - the fixture, by name
from test_vault_store_served import call, commit, store_thread

from evermatter import (
    add,
    client_artifacts,
    memory_refs,
    saves_of_days,
    schema,
    time_zone_setting,
    vocabulary_gate,
)
from evermatter import vault as vault_module
from evermatter.collection_store import import_time
from evermatter.governance import policy
from evermatter.governance.principal import library_scope, owner_principal, request_scope
from evermatter.vault_store import mode, write

NOTES = "Knowledge Base/Notes/Insights"
PIXEL = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000d49444154789c6360000002000154a24f5f"
    "0000000049454e44ae426082")

#: What the list should say of one saved thing: what was done, its kind, and the path of its page or else its own words.
Expected = tuple[str, str, str | None]
KEPT, CHANGED, REMOVED = "kept", "changed", "since removed"


class Saves:
    """One memory and its ordinary commands, asked as the owner."""

    def __init__(self, root: Path, monkeypatch: pytest.MonkeyPatch, uploads: Path) -> None:
        self.root = root
        self._monkeypatch = monkeypatch
        self._uploads = uploads
        self._older = 0

    def __call__(self, tool: str, **arguments) -> dict:
        return call(self.root, tool, **arguments)

    def older(self, title: str, body: str = "Words of the older page.", *, folder: str = "Notes/Insights",
              front: str = "type: insight\nstatus: draft") -> str:
        """A page that stood in the memory before the day, so no entry of the log names it."""
        self._older += 1
        path = f"Knowledge Base/{folder}/{title}.md"
        text = (f"---\ntitle: {title}\nexomem_id: 00000000-0000-4000-8000-{self._older:012d}\n{front}\n---\n\n"
                f"# {title}\n\nSee [[Knowledge Base/Notes/Alpha]].\n\n{body}\n")
        if mode.store_mode_for_reads(self.root):
            commit(self.root, puts=(write.PagePut(path, text.encode()),))
        else:
            (self.root / path).parent.mkdir(parents=True, exist_ok=True)
            (self.root / path).write_text(text, encoding="utf-8", newline="\n")
        return path

    def upload(self, name: str, data: bytes, mime: str) -> list[dict]:
        """The file as an app hands it over, already fetched."""
        def fetched(file, _budget, **_options):
            path = self._uploads / hashlib.sha256(name.encode()).hexdigest() / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            return client_artifacts.StagedArtifact(file["file_id"], path, len(data), hashlib.sha256(data).hexdigest(), mime, name)

        self._monkeypatch.setattr(client_artifacts, "stage_artifact", fetched)
        return [{"download_url": "https://files.example/1", "file_id": f"file-{name}"}]

    def note(self, title: str) -> str:
        return self("remember", title=title, content=f"## Observations\n\n- [finding] {title} dries slowly near [[Knowledge Base/Notes/Alpha]]. ^dry\n",
                    status="draft", summary=f"On {title}.")["path"]

    def picture(self, title: str) -> str:
        """A kept picture, by the path of its page."""
        self("preserve_artifacts", scope="kiln", category="photos", title=title,
             files=self.upload(f"{title.lower().replace(' ', '-')}.png", PIXEL + title.encode(), "image/png"))
        return self.path(title)

    def path(self, title: str) -> str:
        """The path of the page with this title."""
        return self("read_memory", path=title)["path"]

    def title(self, path: str) -> str:
        """The name of a page as its reader finds it: the title in its properties, or else its first heading."""
        page = self("read_memory", path=path)
        return page["frontmatter"].get("title") or re.search(r"^# (.+)$", page["body"], re.MULTILINE)[1]

    def logged(self) -> Counter:
        """How often each operation stands in the log."""
        with library_scope():
            return Counter(entry["op"] for entry in vault_module.read_operation_log(self.root)["entries"])

    def logged_entries(self) -> list[dict]:
        """The entries of the live log, the last one written first."""
        with library_scope():
            return next(iter(vault_module.operation_log_files(self.root)))

    def day(self) -> dict:
        return self("inspect_saved_days")


@pytest.fixture(params=["file", "store"])
def saves(request, monkeypatch, tmp_path):
    """A memory whose pages and rows are all files, or all in the store."""
    if request.param == "store":
        root = request.getfixturevalue("stored")
        with store_thread(root):
            yield Saves(root, monkeypatch, tmp_path / "uploads")
        return
    with library_scope():
        root = legacy_vault(tmp_path / "vault")
        (root / ALPHA).write_text("---\ntitle: Alpha\ntype: note\n---\n# Alpha\n\nWords.\n", encoding="utf-8", newline="\n")
    yield Saves(root, monkeypatch, tmp_path / "uploads")


# One case for each operation of the log that is a save, or that moves one, takes it away or brings it back.


def _note(saves: Saves) -> list[Expected]:
    return [(KEPT, "note", saves.note("Clay"))]


def _source(saves: Saves) -> list[Expected]:
    saves("capture_source", title="A talk", content="We talked about clay.\n", source_type="session")
    saves("capture_source", title="A plan", source_type="research-report", files=saves.upload("plan.bin", b"plan", "application/octet-stream"))
    return [(KEPT, "note", saves.path("A talk")), (KEPT, "file", saves.path("A plan"))]


def _kept_files(saves: Saves) -> list[Expected]:
    for name, title, content in (("visit.txt", "Kiln visit", "The kiln was checked.\n"), ("talk.md", "Kiln talk", "# Another name\n\nWords.\n")):
        saves("preserve_evidence", scope="kiln", category="receipts", filename=name, title=title, content=content)
    return [(KEPT, "file", path) for path in (saves.path("Kiln visit"), saves.path("Kiln talk"), saves.picture("Kiln photo"))]


def _entity(saves: Saves) -> list[Expected]:
    saves("connect_memory", operation="create-entity", entity_type="person", name="Example Person", summary="A potter.",
          why_in_kb="Fires the kiln.")
    return [(KEPT, "note", saves.path("Example Person"))]


def _created(saves: Saves, name: str = "Glaze", folder: str = NOTES) -> str:
    path = f"{folder}/{name}.md"
    saves("manage_memory_file", operation="create", path=path, content=f"# {name}\n\nAbout {name}.\n",
          frontmatter={"type": "insight", "status": "draft"})
    return path


def _created_file(saves: Saves) -> list[Expected]:
    return [(KEPT, "note", _created(saves))]


def _import(saves: Saves) -> list[Expected]:
    names = ("Loose/One.md", "Loose/Two.md")
    (saves.root / "Loose").mkdir()
    for name in names:
        (saves.root / name).write_text(f"# {Path(name).stem}\n\nLoose words.\n", encoding="utf-8", newline="\n")
    saves("adopt_vault", mode="copy-as-sources", selected_paths=list(names))
    return [(KEPT, "import", "2 of files that an import copied")]


def _edit(operation: dict) -> Callable[[Saves], list[Expected]]:
    def edited(saves: Saves) -> list[Expected]:
        path = saves.older(f"Edited by {operation['kind'].replace('_', ' ')}")
        saves("edit_memory", path=path, why="Say more.", operation=operation)
        return [(CHANGED, "page", path)]
    return edited


def _replaced(saves: Saves) -> list[Expected]:
    old = saves.older("Old rule", front="type: insight\nstatus: active")
    saves("replace_memory", old_path=old, title="New rule", reason="The rule changed.", status="active",
                content="## Observations\n\n- [rule] Fire it slowly, as [[Knowledge Base/Notes/Alpha]] says. ^slow\n")
    return [(CHANGED, "page", saves.path("New rule"))]


def _file_change(operation: str, **options) -> Callable[[Saves], list[Expected]]:
    def changed(saves: Saves) -> list[Expected]:
        path = saves.older(f"Changed by {operation}", folder="Drafts", front="topic: clay")
        saves("manage_memory_file", operation=operation, path=path, content="# Said again\n\nMore words.\n", **options)
        return [(CHANGED, "page", path)]
    return changed


def _fold(saves: Saves, *, undo: bool = False) -> list[Expected]:
    def curate(action: str, **fields) -> dict:
        return saves("maintain_memory", mode="curation", curation_action=action, **fields)

    def carry_out(action: str, planned: dict) -> str:
        return curate(action, run_id=run, plan_id=planned["plan_id"], expected_plan_fingerprint=planned["plan_fingerprint"],
                      why="The two hold one capture.")["phase"]

    pages = [saves.older(name, "## Capture\n\nOne capture.", folder="Sources/Sessions", front=(
        "type: source\nsource_type: session\ncaptured: 2026-01-01\ningested_into: []\ntags: []"))
        for name in (("Undone merge", "Undone copy") if undo else ("Merge", "Copy"))]
    kept, copy = ({"path": path, "expected_hash": saves("read_memory", path=path)["content_hash"]} for path in pages)
    planned = curate("propose", plan={"version": 1, "title": "One capture", "steps": [{
        "step_id": "same", "kind": "fold-duplicate", "args": {"canonical": kept, "copy": copy, "why": "The two hold one capture."}}]})
    run = planned["run_id"]
    assert carry_out("apply", planned) == "completed"
    if undo:
        assert carry_out("apply-compensation", curate("propose-compensation", run_id=run)) == "compensated"
    return [(CHANGED, "page", pages[0])]


def _unfold(saves: Saves) -> list[Expected]:
    return _fold(saves, undo=True)


def _facts(saves: Saves) -> list[Expected]:
    page = saves.older("Kiln", "- [rule] Load it full. ^old\n- [rule] Vent it. ^judged\n- [rule] Stack it wide. ^wide")

    def fact(operation: str, named: str | None = None, **fields) -> None:
        if named is not None:
            units = saves("read_memory", path=page, units=True)["units"]
            fields["unit"] = next(unit["id"] for unit in units if unit["unit_ref"].endswith(f"#{named}"))
        saves("observe_memory", path=page, operation=operation, **fields)

    for name, words in (("slow", "Fire it slowly."), ("cold", "Open it cold.")):
        fact("add", category="rule", content=words, id=name)
    fact("insert" if mode.store_mode_for_reads(saves.root) else "add", category="rule", content="Sieve the ash.", id="ash")
    fact("update", "slow", category="rule", content="Fire it overnight.", reason="It cracked.")
    fact("update", "old", category="rule", content="Load it half.", reason="It cracked.")
    fact("supersede", "wide", category="rule", content="Stack it loosely.", reason="It cracked.")
    fact("remove", "cold", reason="It was wrong.")
    fact("assess", "judged", kind="claim", relations=[{"kind": "supports", "target": "#old"}])
    return [(KEPT, "fact", "Fire it overnight."), (KEPT, "fact", "Sieve the ash."), (CHANGED, "fact", "Load it half."),
            (CHANGED, "fact", "Stack it loosely."), (REMOVED, "fact", None)]


def _record(saves: Saves) -> list[Expected]:
    saves("record_memory", action="append", collection=CID, item={"title": "Bisque firing"}, why="Log it.")
    return [(KEPT, "row", "Bisque firing")]


def _plan(saves: Saves) -> list[Expected]:
    saves("plan_memory", action="add", collection=PLANNING, why="Plan it.", item={
        "title": "Build a kiln", "kind": "outcome", "status": "planned", "commitment": "committed", "horizon": "quarter"})
    return [(KEPT, "row", "Build a kiln")]


def _move(saves: Saves) -> list[Expected]:
    note, picture = saves.note("Slip"), saves.picture("Moved photo")
    moved = [(path, f"{Path(path).parent.as_posix()}/Moved/{Path(path).name}") for path in (note, picture)]
    for old, new in moved:
        saves("manage_memory_file", operation="move", old_path=old, new_path=new, reason="It belongs there.")
    return [(KEPT, kind, new) for kind, (_old, new) in zip(("note", "file"), moved, strict=True)]


def _trash(saves: Saves, path: str, **options) -> str:
    reply = saves("manage_memory_file", operation="delete", path=path, confirm=True, force_orphan=True, response_detail="full", **options)
    return reply["diagnostics"].get("leaf_result", reply["diagnostics"])["trash_path"]


def _deleted(saves: Saves) -> list[Expected]:
    _trash(saves, saves.note("Thrown"))  # No command deletes a kept file.
    return [(REMOVED, "page", None)]


def _deleted_folder(saves: Saves) -> list[Expected]:
    for name in ("One", "Two"):
        _created(saves, name, f"{NOTES}/Aside")
    _trash(saves, f"{NOTES}/Aside", kind="directory", recursive=True)
    return [(REMOVED, "page", None)] * 2


def _recovered(saves: Saves) -> list[Expected]:
    note = saves.note("Brought back")
    saves("manage_memory_file", operation="recover", trash_path=_trash(saves, note))
    return [(KEPT, "note", note)]


CASES: dict[str, Callable[[Saves], list[Expected]]] = {
    "note": _note, "add": _source, "preserve": _kept_files, "link": _entity, "create_file": _created_file, "adopt-copy": _import,
    "edit": _edit({"kind": "replace_string", "old_string": "older page", "new_string": "old page"}),
    "multi_edit": _edit({"kind": "batch_replace", "edits": [{"old_string": "older page", "new_string": "old page"}]}),
    "set_frontmatter_field": _edit({"kind": "patch_frontmatter", "field": "summary", "value": "Shorter."}),
    "replace": _replaced, "append_to_file": _file_change("append"),
    "create_file (overwrite)": _file_change("create", overwrite=True),
    "fold-duplicate": _fold, "unfold-duplicate": _unfold,
    "observe": _facts, "record_memory": _record, "plan_memory": _plan,
    "move_file": _move, "delete_file (trash)": _deleted, "delete_directory (trash)": _deleted_folder, "recover_from_trash": _recovered,
}
GROUPS = {
    "kept": (saves_of_days.KEPT,), "changed": (saves_of_days.CHANGED,), "facts and rows": (saves_of_days.FACT, saves_of_days.ROW),
    "moved or gone": (saves_of_days.MOVED, saves_of_days.TRASHED, saves_of_days.RESTORED),
}


def test_every_operation_of_the_log_that_is_a_save_has_a_case() -> None:
    hows = {how for group in GROUPS.values() for how in group}
    assert set(CASES) == {op for op, how in saves_of_days.LOG_OPERATIONS.items() if how in hows}
    assert set(saves_of_days.LOG_OPERATIONS.values()) == hows | {saves_of_days.NEITHER}


def _shown(item: dict) -> tuple:
    """An item as `Expected` says it, and last whatever makes it less than certain."""
    name = item.get("name") if "count" not in item else f"{item['count']} of {item['name']}"
    return item["did"], item["kind"], name, item.get("note")


@pytest.mark.parametrize("group", GROUPS)
def test_the_list_says_what_a_read_of_the_memory_gives(saves: Saves, group: str) -> None:
    before = Counter(map(_shown, saves.day()["items"]))
    expected: Counter = Counter()
    for op, how in saves_of_days.LOG_OPERATIONS.items():
        if how not in GROUPS[group]:
            continue
        logged = saves.logged()[op]
        made = CASES[op](saves)
        # A stored row stands in the store's own transactions.
        assert saves.logged()[op] > logged or how == saves_of_days.ROW and mode.store_mode_for_reads(saves.root), op
        expected.update((did, kind, saves.title(said) if said and said.endswith(".md") else said, None) for did, kind, said in made)

    said = saves.day()

    assert Counter(map(_shown, said["items"])) - before == expected, json.dumps(said["items"], indent=1)
    # The sentence counts each thing once. An import counts as its files.
    counted = sum(map(int, re.findall(r"\b(\d+) (?:other )?[a-z]", said["outcome"])))
    assert counted == sum(item.get("count", 1) for item in said["items"]), said["outcome"]

    # A rule about somebody else, which has to read a page before it can decide it, takes nothing away from the owner.
    write_rule(saves.root, "tags: [secret]", audience="external")
    with library_scope():
        assert [rule.audience for rule in policy.load(saves.root).rules] == ["external"]
    again = saves.day()
    assert (again["outcome"], again["items"]) == (said["outcome"], said["items"])


# An entry can carry an earlier time than the entries written before it. The log is read in the order of its writing.


def _thrown_and_moved(saves: Saves) -> list[Expected]:
    """Two notes of a later second than whatever was prepared before: one is deleted, the other moved."""
    time.sleep(1.1)  # The stamps of the log hold whole seconds.
    thrown, slip = saves.note("Thrown"), saves.note("Slip")
    _trash(saves, thrown)
    moved = f"{Path(slip).parent.as_posix()}/Moved/{Path(slip).name}"
    saves("manage_memory_file", operation="move", old_path=slip, new_path=moved, reason="It belongs there.")
    return [(REMOVED, "page", None), (KEPT, "note", moved)]


def _said(saves: Saves, made: list[Expected]) -> Counter:
    return Counter((did, kind, saves.title(said) if said else said, None) for did, kind, said in made)


def test_a_draft_that_is_committed_after_later_saves_leaves_them_as_they_are(saves: Saves) -> None:
    before = Counter(map(_shown, saves.day()["items"]))
    words = {"title": "Drafted", "status": "draft", "summary": "On a draft.",
             "content": "## Observations\n\n- [finding] A draft waits near [[Knowledge Base/Notes/Alpha]]. ^waits\n"}
    draft = saves("remember", validate_only=True, **words)
    made = _thrown_and_moved(saves)
    assert Counter(map(_shown, saves.day()["items"])) - before == _said(saves, made)

    # The entry of the draft stands on top of the log with the time of its validation.
    kept = saves("remember", **words, draft_id=draft["draft_id"], draft_hash=draft["draft_hash"],
                 draft_token=draft["draft_token"], relation_disposition="reviewed_none",
                 relation_review_hash=draft["draft_hash"], relation_review_reason="It stands alone.")["path"]

    said = saves.day()
    assert Counter(map(_shown, said["items"])) - before == _said(saves, [*made, (KEPT, "note", kept)]), said["outcome"]


def test_a_capture_that_commits_with_its_earlier_allocation_time_leaves_later_saves_as_they_are(tmp_path, monkeypatch) -> None:
    class Prepared(Exception):
        pass

    def stop(value: dict) -> None:
        raise Prepared(value)

    with library_scope():
        root = legacy_vault(tmp_path / "vault")
        (root / ALPHA).write_text("---\ntitle: Alpha\ntype: note\n---\n# Alpha\n\nWords.\n", encoding="utf-8", newline="\n")
    saves = Saves(root, monkeypatch, tmp_path / "uploads")
    before = Counter(map(_shown, saves.day()["items"]))
    capture = {"content": "A preserved account.", "title": "An earlier talk", "source_type": "session"}
    with request_scope(owner_principal(surface="mcp")):
        source_schema = schema.load_source_schema(root)
        with memory_refs._allocated_ids() as identities, vocabulary_gate.preparation_context(root):
            with pytest.raises(Prepared) as stopped:
                add.add(root, source_schema, **capture, _prepare=stop)
    sealed, = stopped.value.args
    made = _thrown_and_moved(saves)

    with request_scope(owner_principal(surface="mcp")), memory_refs._allocated_ids(identities):
        talk = add.add(root, source_schema, **capture, _allocation=sealed["allocation"]).path

    newest = saves.logged_entries()[0]
    assert (newest["op"], newest["date"]) == ("add", sealed["allocation"]["captured"])
    said = saves.day()
    assert Counter(map(_shown, said["items"])) - before == _said(saves, [*made, (KEPT, "note", talk)]), said["outcome"]


def test_an_import_stands_under_the_owners_day_and_not_under_that_of_the_machine(saves) -> None:
    def day(zone: str) -> str:
        return dt.datetime.now(import_time.zone(zone)).date().isoformat()

    # These two zones are 26 hours apart, so the machine's day is not the day in at least one of them.
    zone = next(zone for zone in ("Etc/GMT+12", "Pacific/Kiritimati") if day(zone) != dt.date.today().isoformat())
    with request_scope(owner_principal(surface="mcp")):
        time_zone_setting.set_zone(saves.root, zone)
    today = day(zone)
    before = Counter(map(_shown, saves.day()["items"]))

    (did, kind, name), = _import(saves)

    copied, = (entry for entry in saves.logged_entries() if entry["op"] == "adopt-copy")
    assert copied["date"] == today
    said = saves.day()
    assert (said["time_zone"], said["from"]) == (zone, today)
    assert Counter(map(_shown, said["items"])) - before == Counter([(did, kind, name, None)]), said["outcome"]

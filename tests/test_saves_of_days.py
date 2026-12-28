"""What the memory kept and changed on some days, read from the log and the row transactions of a made-up memory.

Every case runs in a memory whose pages are files and in one whose pages stand in the store.
"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import pytest
from _vault_backend import backend_writer, prepare_vault
from _vault_backend import coordinator_url as coordinator_url
from _vault_backend import vault_backend as vault_backend

from evermatter import (
    add,
    commands,
    freshness,
    page_ids,
    saves_of_days,
    saves_of_days_reply,
    semantic_index,
    source_corrections,
    time_zone_setting,
)
from evermatter import vault as vault_module
from evermatter.cli_ops import OpError
from evermatter.governance import egress, policy
from evermatter.governance.principal import library_scope, owner_principal, request_scope
from evermatter.vault_store import read as store_read

KB = "Knowledge Base"
NOW = dt.datetime(2026, 12, 26, 12, 0, tzinfo=dt.UTC)
FIRINGS = "00000000-0000-4000-8000-0000000000f1"
FIRINGS_PATH = f"{KB}/Records/Firings/_collection.md"


def write_rule(root: Path, selector: str, ceiling: int = 0, audience: str = "owner") -> None:
    """A rule of the owner about one audience: pages that `selector` names are released to it up to `ceiling`."""
    governance = policy.governance_root(root)
    for folder, text in (("scopes", f"id: 01ARZ3NDEKTSV4RRFFQ69G5FAV\nname: Private\n{selector}\n"),
                         ("rules", "id: 01ARZ3NDEKTSV4RRFFQ69G5FB0\nscope_ids: [01ARZ3NDEKTSV4RRFFQ69G5FAV]\n"
                                   f"audience: {audience}\nceiling: {ceiling}\n")):
        (governance / folder).mkdir(parents=True, exist_ok=True)
        (governance / folder / "private.yaml").write_text(f"governance_version: 1\n{text}", encoding="utf-8")


class Memory:
    """A made-up memory: its pages and the entries of its log, written oldest first."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.pages = 0
        self.log = "# Log\n\n---\n"

    def page(self, key: str, body: str = "About it.\n", title: str | None = None, extra: str = "", type_: str = "insight") -> None:
        self.pages += 1
        path = self.root / KB / f"{key}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            f"---\ntype: {type_}\nstatus: active\nexomem_id: 00000000-0000-4000-8000-{self.pages:012d}\n{extra}---\n\n"
            f"# {title or path.stem}\n\n{body}", encoding="utf-8", newline="\n")

    def heads(self, key: str) -> list[str]:
        units = semantic_index.current_parent_index_state(self.root, f"{KB}/{key}.md").document.units
        return [page_ids.part_head(unit.unit_ref) for unit in units]

    def entry(self, date: str, op: str, key: str, body: str = "Saved.", *, archive: str | None = None,
              machine: bool = False, provenance: dict | None = None) -> None:
        text = self.log if archive is None else "# Log\n\n---\n"
        path_key = key[2:] if key.startswith("./") else f"{KB}/{key}"
        text = vault_module.prepend_log_entry(
            text, date_iso=date, op=op, rel_path_no_ext=path_key, body=body, machine_generated=machine, provenance=provenance)
        if archive is None:
            self.log = text
        else:
            path = self.root / KB / "_archive" / "logs" / archive
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8", newline="\n")

    def fact(self, date: str, key: str, head: str | None, operation: str = "add") -> None:
        body = f"Structured semantic-unit {operation} via observe_memory."
        self.entry(date, "observe", key, body if head is None else f"{body} Unit {head}.")

    def row(self, date: str, row_key: str, *, before: str | None = None, after: str | None = "a" * 64,
            path: str = FIRINGS_PATH, collection: str = FIRINGS) -> None:
        event = {"collection_id": collection, "item_key": row_key, "manifest_path": path,
                 "before_item_hash": before, "after_item_hash": after}
        self.entry(date, "record_memory", "Records/Firings/_collection", f"Records {json.dumps(event)}", machine=True)

    def serve(self, *, after_real_saves: bool = False) -> None:
        """Write the log and the store's rows. After real saves the catalogue refuses a file that was written past it."""
        path = self.root / KB / "log.md"
        if after_real_saves:
            vault_module.batch_atomic_write([vault_module.PlannedWrite(path, self.log)], vault_root=self.root)
        else:
            path.write_text(self.log, encoding="utf-8", newline="\n")
        prepare_vault(self.root)

    def unknown(self, date: str, key: str) -> None:
        """An entry of an operation that no version of today writes."""
        self.log = self.log.replace("---\n", f"---\n\n## [{date}] polish | {key}\n\n> x\n", 1)

    def rule(self, selector: str, ceiling: int = 0, audience: str = "owner") -> None:
        write_rule(self.root, selector, ceiling, audience)

    def refuses(self, key: str) -> bool:
        """Whether the owner's own read of a page is refused."""
        with request_scope(owner_principal(surface="mcp")), backend_writer(self.root):
            try:
                answer = commands.op_get(self.root, f"{KB}/{key}.md")
            except (OpError, ValueError, OSError):
                return True
        return "content" not in answer and "body" not in answer

    def ask(self, first: str | None = "2026-12-24", last: str | None = None, now: dt.datetime = NOW) -> dict:
        with library_scope():
            return saves_of_days_reply.reply(self.root, first, last, now=now)


@pytest.fixture
def memory(vault: Path) -> Memory:
    return Memory(vault)


def _moved(verb: str, old: str, new: str, extra: str = "") -> str:
    return f"{verb} {old!r} → {new!r} via the file tool.{extra}"


def _shown(item: dict) -> tuple:
    return item["did"], item["kind"], item.get("name"), item.get("page") or item.get("collection")


def _read(memory: Memory, first: str = "2026-12-24", last: str | None = None, zone: dt.tzinfo = dt.UTC):
    days = saves_of_days.Days(dt.date.fromisoformat(first), dt.date.fromisoformat(last or first), zone)
    with library_scope():
        return saves_of_days.read_log(memory.root, days)


# The log


def test_a_day_counts_each_thing_once_and_lists_it_newest_first(memory: Memory) -> None:
    memory.page("Notes/Insights/Kiln", "- [rule] Fire the [[Glazes|glazes]] slowly. ^fire-slowly\n")
    memory.page("Notes/Insights/Glazes")
    memory.page("Notes/Insights/Clay")
    memory.page("Evidence/Pottery/invoice", title="Clay invoice", extra="evidence_file: invoice.pdf\n")
    memory.entry("2026-12-23T10:00:00Z", "note", "Notes/Insights/Glazes")
    memory.entry("2026-12-24T08:00:00Z", "note", "Notes/Insights/Clay")
    memory.entry("2026-12-24T08:30:00Z", "preserve", "Evidence/Pottery/invoice")
    memory.fact("2026-12-24T09:00:00Z", "Notes/Insights/Kiln", memory.heads("Notes/Insights/Kiln")[0])
    for minute in range(5):
        memory.entry(f"2026-12-24T10:0{minute}:00Z", "edit", "Notes/Insights/Glazes")
    memory.entry("2026-12-24T11:00:00Z", "edit", "Notes/Insights/Clay")
    memory.entry("2026-12-25T00:00:00Z", "note", "Notes/Insights/Next day")
    memory.serve()

    said = memory.ask()

    assert said["outcome"] == "On 24 December: 1 note, 1 fact and 1 file kept, 1 page changed."
    assert [(item["time"], *_shown(item)) for item in said["items"]] == [
        ("10:04", "changed", "page", "Glazes", None),
        ("09:00", "kept", "fact", "Fire the glazes slowly.", "Kiln"),
        ("08:30", "kept", "file", "Clay invoice", None),
        ("08:00", "kept", "note", "Clay", None),
    ]
    assert (said["from"], said["to"], said["time_zone"]) == ("2026-12-24", "2026-12-24", "UTC")
    assert "next_call" not in said and "not_listed" not in said


def test_a_new_person_is_kept_and_not_changed(memory: Memory) -> None:
    memory.page("Entities/People/Example Person")
    memory.entry("2026-12-24T08:00:00Z", "link", "Entities/People/Example Person")
    memory.serve()

    said = memory.ask()

    assert said["outcome"] == "On 24 December: 1 note kept."
    assert [_shown(item) for item in said["items"]] == [("kept", "note", "Example Person", None)]


def test_a_source_is_a_file_when_it_holds_one_and_its_revision_a_changed_page(memory: Memory) -> None:
    memory.page("Sources/Sessions/talk", title="A talk")
    memory.page("Sources/Documents/plan", title="The plan", extra="evidence_file: plan.pdf\n")
    memory.page("Sources/Sessions/older", title="An older talk")
    memory.entry("2026-12-20T08:00:00Z", "add", "Sources/Sessions/older")
    for key in ("Sources/Sessions/talk", "Sources/Documents/plan", "Sources/Sessions/older"):
        memory.entry("2026-12-24T08:00:00Z", "add", key)
    memory.serve()

    said = memory.ask()

    assert said["outcome"] == "On 24 December: 1 note and 1 file kept, 1 page changed."
    assert {_shown(item)[:3] for item in said["items"]} == {
        ("kept", "note", "A talk"), ("kept", "file", "The plan"), ("changed", "page", "An older talk")}


def test_a_replaced_source_is_one_saved_thing_under_the_name_of_its_successor(memory: Memory, source_schema) -> None:
    """Catches the title of a Source that was replaced to leave something out, and a thing that counts twice."""
    def save(title: str, **fields) -> str:
        return add.add(memory.root, source_schema, source_type="session", title=title, content=f"{title}.\n", **fields).path

    def replace(old: str, title: str) -> str:
        text = (memory.root / old).read_text(encoding="utf-8")
        return save(title, correction={
            "supersedes": old, "expected_hash": vault_module.content_hash(text), "reason": "Part of it is left out."})

    first = save("Sparrows join the choir")
    second = replace(first, "Sparrows sing")
    last = replace(second, "Sparrows and dinner")
    alone = save("A plain talk")
    for date, path in (("24", first), ("24", second), ("25", last), ("24", alone)):
        memory.entry(f"2026-12-{date}T08:00:00Z", "add", saves_of_days.key_of(path))
    memory.serve(after_real_saves=True)

    for days in (("2026-12-24", None), ("2026-12-24", "2026-12-25")):
        said = memory.ask(*days)
        assert "2 notes" in said["outcome"]
        assert sorted(item["name"] for item in said["items"]) == ["A plain talk", "Sparrows and dinner"]
        assert "Sparrows join" not in json.dumps(said) and "Sparrows sing" not in json.dumps(said)


def test_a_moved_page_is_shown_under_its_present_title(memory: Memory) -> None:
    memory.page("Notes/Insights/Stoneware", title="Stoneware clay")
    memory.entry("2026-12-24T08:00:00Z", "note", "Notes/Insights/Clay")
    memory.entry("2026-12-25T08:00:00Z", "move_file", "Notes/Insights/Stoneware", _moved(
        "Moved", f"{KB}/Notes/Insights/Clay.md", f"{KB}/Notes/Insights/Stoneware.md"))
    memory.serve()

    assert [_shown(item) for item in memory.ask()["items"]] == [("kept", "note", "Stoneware clay", None)]
    assert memory.ask("2026-12-25")["outcome"] == "No saves are recorded for that day."


@pytest.mark.parametrize("folder", [False, True], ids=["page", "folder"])
def test_a_deleted_page_is_counted_as_removed_and_never_named(memory: Memory, folder: bool) -> None:
    trash = f"{KB}/_Trash/2026-12-25"
    memory.page("Notes/Insights/Kept", title="Still here")
    memory.entry("2026-12-24T08:00:00Z", "note", "Notes/Insights/Kiln/Clay")
    memory.fact("2026-12-24T08:10:00Z", "Notes/Insights/Kiln/Clay", "abcdefg")
    memory.entry("2026-12-24T08:20:00Z", "note", "Notes/Insights/Kept")
    if folder:
        memory.entry("2026-12-25T08:00:00Z", "delete_directory (trash)", "Notes/Insights/Kiln", _moved(
            "Trashed directory", f"{KB}/Notes/Insights/Kiln", f"{trash}/Kiln"))
    else:
        memory.entry("2026-12-25T08:00:00Z", "delete_file (trash)", "Notes/Insights/Kiln/Clay", _moved(
            "Trashed", f"{KB}/Notes/Insights/Kiln/Clay.md", f"{trash}/Clay.md"))
    memory.serve()

    said = memory.ask()

    assert said["outcome"] == "On 24 December: 1 note kept, 2 things since removed."
    assert [_shown(item) for item in said["items"]] == [
        ("kept", "note", "Still here", None), ("since removed", "fact", None, None), ("since removed", "page", None, None)]
    assert "Clay" not in json.dumps(said)


def test_a_page_brought_back_from_the_trash_counts_as_kept(memory: Memory) -> None:
    memory.page("Notes/Insights/Clay")
    trashed = f"{KB}/_Trash/2026-12-25/Clay.md"
    memory.entry("2026-12-24T08:00:00Z", "note", "Notes/Insights/Clay")
    memory.entry("2026-12-25T08:00:00Z", "delete_file (trash)", "Notes/Insights/Clay",
                 _moved("Trashed", f"{KB}/Notes/Insights/Clay.md", trashed))
    memory.entry("2026-12-25T09:00:00Z", "recover_from_trash", "Notes/Insights/Clay",
                 _moved("Restored", trashed, f"{KB}/Notes/Insights/Clay.md", " kind=file"))
    memory.serve()

    assert memory.ask()["outcome"] == "On 24 December: 1 note kept."


def test_a_page_that_is_gone_without_an_entry_is_not_called_removed(memory: Memory) -> None:
    memory.entry("2026-12-24T08:00:00Z", "note", "Notes/Insights/Clay")
    memory.serve()

    said = memory.ask()

    assert said["outcome"] == "On 24 December: 1 note kept."
    assert [_shown(item) for item in said["items"]] == [("kept", "page", "a page that can no longer be found", None)]
    assert "Clay" not in json.dumps(said)


def test_a_fact_shows_its_present_words_or_says_that_it_moved(memory: Memory) -> None:
    memory.page("Notes/Insights/Kiln", "- [rule] Fire it overnight. ^fire\n- [rule] Open it cold. ^open\n")
    reworded, last = memory.heads("Notes/Insights/Kiln")
    memory.fact("2026-12-24T08:00:00Z", "Notes/Insights/Kiln", reworded)
    memory.fact("2026-12-24T09:00:00Z", "Notes/Insights/Kiln", "abcdefg")
    memory.fact("2026-12-24T10:00:00Z", "Notes/Insights/Kiln", None)
    memory.fact("2026-12-24T11:00:00Z", "Notes/Insights/Kiln", last, "assess")
    memory.fact("2026-12-25T08:00:00Z", "Notes/Insights/Kiln", reworded, "update")
    memory.serve()

    said = memory.ask()

    assert said["outcome"] == "On 24 December: 3 facts kept."
    assert [_shown(item) for item in said["items"]] == [
        ("kept", "fact", "a fact", "Kiln"),
        ("kept", "fact", "a fact, no longer found under Kiln", None),
        ("kept", "fact", "Fire it overnight.", "Kiln"),
    ]
    assert memory.ask("2026-12-25")["outcome"] == "On 25 December: 1 fact changed."


@pytest.mark.parametrize(
    ("content", "shown"),
    [
        ("Two lines\nof a longer fact.", "Two lines of a longer fact."),
        ("See [[Notes/Insights/Kiln]] and [[Kiln#Glaze|the glaze]].", "See Kiln and the glaze."),
        ("word " * 80, ("word " * 32).strip()[:159].rpartition(" ")[0] + "…"),
        ("x" * 400, "x" * 159 + "…"),
    ],
)
def test_the_words_of_a_fact_read_as_plain_text_and_stay_short(content: str, shown: str) -> None:
    assert saves_of_days_reply._fact_words(content) == shown


def test_a_fact_that_was_added_and_removed_shows_none_of_its_words(memory: Memory) -> None:
    memory.page("Notes/Insights/Kiln", "- [rule] Open it cold. ^open\n")
    (present,) = memory.heads("Notes/Insights/Kiln")
    for head in ("abcdefg", present):
        memory.fact("2026-12-24T08:00:00Z", "Notes/Insights/Kiln", head)
        if head != present:
            memory.log = memory.log.replace(f"observe | ./{KB}/", "observe | ", 1)
        memory.fact("2026-12-24T09:00:00Z", "Notes/Insights/Kiln", head, "remove")
    memory.serve()

    said = memory.ask()

    assert said["outcome"] == "On 24 December: 1 fact kept, 1 thing since removed."
    assert sorted(_shown(item) for item in said["items"]) == [  # The fact that stands on the page again is kept.
        ("kept", "fact", "Open it cold.", "Kiln"), ("since removed", "fact", None, None)]


def test_an_import_is_one_item_with_the_sum_of_its_files(memory: Memory) -> None:
    for name in ("Clay", "Glaze", "Hidden"):
        memory.page(f"Imports/{name}")
    for chunk, hour, names in (("one", "08", ("Clay",)), ("one", "08", ("Clay",)),
                               ("two", "09", ("Glaze",)), ("three", "10", ("Hidden",))):
        memory.entry(f"2026-12-24T{hour}:00:00Z", "adopt-copy", "Imports/Old drive",
                     provenance={"version": 1, "import_chunk": chunk,
                                 "paths": [f"{KB}/Imports/{name}.md" for name in names]})
    memory.entry("2026-12-24T09:00:00Z", "adopt-copy", "Imports/Older", "Copied 4 selected file(s) into Imports/Older.")
    (memory.root / KB / "_access.yaml").write_text(f"excluded:\n  - {KB}/Imports/Hidden.md\n", encoding="utf-8")
    memory.serve()

    said = memory.ask()

    assert said["outcome"] == "On 24 December: 2 files kept."
    (item,) = said["items"]
    assert (item["kind"], item["count"], item["time"]) == ("import", 2, "09:00")
    assert "older imports without file paths" in said["not_covered"]
    assert "Old" not in json.dumps(said)


def test_removals_moves_upkeep_and_unknown_operations_are_no_saves(memory: Memory) -> None:
    for op in ("schema", "maintain_memory", "adopt", "create_directory"):
        memory.entry("2026-12-24T08:00:00Z", op, "Notes/Insights/Clay")
    memory.log = memory.log.replace("---\n", "---\n\n## [2026-12-24T09:00:00Z] polish | Notes/Insights/Clay\n\n> x\n", 1)
    memory.serve()

    said = memory.ask()

    assert said["outcome"] == "On 24 December: 1 other change."
    assert said["items"] == []


def test_a_bare_date_counts_for_that_date_and_an_unreadable_one_for_none(memory: Memory) -> None:
    memory.page("Notes/Insights/Clay")
    memory.entry("2026-12-24", "note", "Notes/Insights/Clay")
    memory.log = memory.log.replace("---\n", "---\n\n## [2026-13-99] note | Notes/Insights/Glazes\n\n> x\n", 1)
    memory.serve()

    said = memory.ask()

    assert said["outcome"] == "On 24 December: 1 note kept."
    assert said["items"][0]["time"] == "time not recorded"
    assert "unreadable entry" in said["not_covered"]


def test_a_day_that_stands_in_an_archive_is_read_and_its_later_removal_in_the_live_log_too(memory: Memory) -> None:
    memory.page("Notes/Insights/Clay")
    memory.page("Notes/Insights/Glazes")
    memory.entry("2026-12-24T08:00:00Z", "note", "Notes/Insights/Clay", archive="log-2.md")
    memory.entry("2026-12-24T07:00:00Z", "add", "Notes/Insights/Glazes", archive="log-9.md")
    memory.entry("2026-12-25T08:00:00Z", "delete_file (trash)", "Notes/Insights/Clay", _moved(
        "Trashed", f"{KB}/Notes/Insights/Clay.md", f"{KB}/_Trash/2026-12-25/Clay.md"))
    memory.serve()

    assert _read(memory).whole
    assert memory.ask()["outcome"] == "On 24 December: 1 note kept, 1 thing since removed."


def test_the_days_are_those_of_the_owners_time_zone(memory: Memory, monkeypatch: pytest.MonkeyPatch) -> None:
    memory.page("Notes/Insights/Clay")
    memory.entry("2026-12-24T23:30:00Z", "note", "Notes/Insights/Clay")
    memory.serve()
    assert any("UTC" in limit for limit in memory.ask()["limits"])
    monkeypatch.setattr(time_zone_setting, "current", lambda root: time_zone_setting.Zone("Asia/Tokyo", None))

    assert memory.ask()["outcome"] == "No saves are recorded for that day."
    said = memory.ask("2026-12-25")
    assert said["outcome"] == "On 25 December: 1 note kept."
    assert (said["items"][0]["day"], said["items"][0]["time"], said["time_zone"]) == ("2026-12-25", "08:30", "Asia/Tokyo")
    assert not any("UTC" in limit for limit in said["limits"])


def test_a_range_lists_the_newest_fifty_and_says_how_many_are_left_out(memory: Memory) -> None:
    for number in range(53):
        memory.page(f"Notes/Insights/Glaze {number:02d}")
        memory.entry(f"2026-12-{24 + number // 30}T08:{number % 30:02d}:00Z", "note", f"Notes/Insights/Glaze {number:02d}")
    memory.serve()

    said = memory.ask("2026-12-24", "2026-12-25")

    assert said["outcome"] == "From 24 to 25 December: 53 notes kept."
    assert (len(said["items"]), said["not_listed"], said["items"][0]["name"]) == (50, 3, "Glaze 52")
    with library_scope():
        rest = saves_of_days_reply.reply(memory.root, continuation=said["continuation"], now=NOW)
    assert [item["name"] for item in rest["items"]] == ["Glaze 02", "Glaze 01", "Glaze 00"]
    assert not rest.get("continuation")
    page = memory.root / KB / "Notes/Insights/Glaze 52.md"
    with library_scope(), backend_writer(memory.root):
        body = f"# {'Grains' * 100}\n\nAbout it.\n"
        vault_module.batch_atomic_write([vault_module.PlannedWrite(page, body)], vault_root=memory.root)
    assert len(memory.ask("2026-12-24", "2026-12-25")["items"][0]["name"]) <= 160
    # A new name is no other list. A page that is gone since makes one.
    with library_scope():
        assert saves_of_days_reply.reply(memory.root, continuation=said["continuation"], now=NOW)["items"] == rest["items"]
    memory.entry("2026-12-26T08:00:00Z", "delete_file (trash)", "Notes/Insights/Glaze 00", _moved(
        "Trashed", f"{KB}/Notes/Insights/Glaze 00.md", f"{KB}/_Trash/2026-12-26/Glaze 00.md"))
    with library_scope(), backend_writer(memory.root):
        vault_module.batch_atomic_write(
            [vault_module.PlannedWrite(memory.root / KB / "log.md", memory.log)], vault_root=memory.root)
    with library_scope(), pytest.raises(saves_of_days_reply.OpError, match="changed"):
        saves_of_days_reply.reply(memory.root, continuation=said["continuation"], now=NOW)


#: What the reply asks about a page: whether it stands, its words, its facts, and whether the caller may read it.
PAGE_QUESTIONS = (
    (store_read, "holds_file"), (vault_module, "read_guarded_text"), (semantic_index, "selected_parent_index_state"),
    (source_corrections, "speaking_path"), (egress, "admitted"), (egress, "release_among"),
    (egress, "release_level_for_mention"),
)


def _asked(monkeypatch: pytest.MonkeyPatch, questions=PAGE_QUESTIONS) -> list[str]:
    """Every path that a page question names from now on, once for each time that it is named."""
    asked: list[str] = []

    def paths(value):
        if isinstance(value, Path):
            yield value.as_posix()
        elif isinstance(value, str):
            yield value
        elif isinstance(value, (list, tuple, set, frozenset)):
            for one in value:
                yield from paths(one)

    def record(module, name: str) -> None:
        real = getattr(module, name)

        def recorded(*arguments, **options):
            asked.extend(path for argument in arguments for path in paths(argument))
            return real(*arguments, **options)

        monkeypatch.setattr(module, name, recorded)

    for module, name in questions:
        record(module, name)
    return asked


def test_a_day_asks_nothing_about_the_sources_of_other_days(memory: Memory, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every Source ever saved stands in the log. A reply that read each of them would slow down with the memory's age."""
    for number in range(30):
        key = f"Sources/Sessions/old talk {number:02d}"
        memory.page(key if number else "Sources/Later/old talk 00", title=f"Old talk {number:02d}")
        memory.entry(f"2026-11-{number + 1:02d}T08:00:00Z", "add", key)
    memory.entry("2026-12-01T08:00:00Z", "move_file", "Sources/Later/old talk 00", _moved(
        "Moved", f"{KB}/Sources/Sessions/old talk 00.md", f"{KB}/Sources/Later/old talk 00.md"))
    memory.page("Notes/Insights/Clay")
    memory.entry("2026-12-25T08:00:00Z", "note", "Notes/Insights/Clay")
    memory.entry("2026-12-26T08:00:00Z", "add", "Sources/Later/old talk 00")
    memory.serve()
    asked = _asked(monkeypatch)

    def named(word: str) -> int:
        return sum(word in path for path in asked)

    assert memory.ask()["outcome"] == "No saves are recorded for that day."
    assert (named("old talk"), named("Clay")) == (0, 0)

    assert memory.ask("2026-12-25")["outcome"] == "On 25 December: 1 note kept."
    assert named("old talk") == 0 and named("Clay")

    # The Source that was saved again is a changed page, also after its move. Only that one is asked about.
    said = memory.ask("2026-12-26")
    assert (said["outcome"], _shown(said["items"][0])[:3]) == ("On 26 December: 1 page changed.", ("changed", "page", "Old talk 00"))
    assert named("old talk") == named("old talk 00") > 0


def test_a_reply_reads_the_facts_of_its_own_lines_only(memory: Memory, monkeypatch: pytest.MonkeyPatch) -> None:
    for number in range(53):
        memory.page(f"Notes/Insights/Glaze {number:02d}")
        memory.fact(f"2026-12-24T08:{number:02d}:00Z", f"Notes/Insights/Glaze {number:02d}", "abcdefg")
    memory.serve()
    read = _asked(monkeypatch, [(semantic_index, "selected_parent_index_state")])

    said = memory.ask()

    assert (said["outcome"], len(said["items"]), said["not_listed"]) == ("On 24 December: 53 facts kept.", 50, 3)
    assert len({path for path in read if "Glaze" in path}) == 50
    del read[:]
    with library_scope():
        rest = saves_of_days_reply.reply(memory.root, continuation=said["continuation"], now=NOW)
    assert len(rest["items"]) == 3
    assert len({path for path in read if "Glaze" in path}) == 3


def test_fall_back_hour_orders_by_instant(memory: Memory, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(time_zone_setting, "current", lambda root: time_zone_setting.Zone("Europe/London", None))
    for when, name in (("00:50", "Earlier"), ("01:10", "Later")):
        memory.page(f"Notes/Insights/{name}")
        memory.entry(f"2026-10-25T{when}:00Z", "note", f"Notes/Insights/{name}")
    memory.serve()
    assert [(item["name"], item["time"]) for item in memory.ask("2026-10-25")["items"]] == [
        ("Later", "01:10"), ("Earlier", "01:50")]


def test_a_merge_is_a_change_and_untracked_saves_are_named(memory: Memory) -> None:
    memory.page("Notes/Insights/Glaze")
    memory.entry("2026-12-24T08:00:00Z", "fold-duplicate", "Notes/Insights/Glaze")
    memory.serve()
    said = memory.ask()
    assert [_shown(item) for item in said["items"]] == [("changed", "page", "Glaze", None)]
    assert "waiting uploads" in said["not_covered"]


def test_log_heading_distinguishes_two_paths_and_leaves_old_ones_uncertain(memory: Memory) -> None:
    memory.page("Shared", title="Inner")
    (memory.root / "Shared.md").write_text("# Outer\n", encoding="utf-8")
    memory.entry("2026-12-24T07:00:00Z", "note", "./Shared")
    memory.entry("2026-12-24T08:00:00Z", "note", "Shared")
    memory.log += "\n## [2026-12-24T09:00:00Z] edit | Shared\n\n> Old.\n"
    memory.serve()
    said = memory.ask()
    assert {item["name"] for item in said["items"]} == {"Inner", "Outer", "Shared"}
    assert next(item for item in said["items"] if item["name"] == "Shared")["note"] == "The page is not certain."


def test_store_log_snapshot_failure_is_unknown(memory: Memory, monkeypatch: pytest.MonkeyPatch) -> None:
    from evermatter.collection_store.connection import CollectionStoreUnavailable

    memory.serve()

    def unavailable(root):
        raise CollectionStoreUnavailable("The store could not be read.", "Try again.")

    monkeypatch.setattr(vault_module, "operation_log_files", unavailable)
    said = memory.ask()
    assert "not known" in said["outcome"]
    assert said["items"] == []


# Access and records that cannot be read


def test_a_closed_folder_is_neither_named_nor_counted(memory: Memory) -> None:
    trashed = f"{KB}/_Trash/2026-12-25/Old.md"
    memory.page("Notes/Private/Letter")
    memory.page("Notes/Insights/Clay")
    memory.entry("2026-12-24T08:00:00Z", "note", "Notes/Private/Letter")
    memory.fact("2026-12-24T08:10:00Z", "Notes/Private/Letter", None)
    memory.entry("2026-12-24T08:20:00Z", "note", "Notes/Private/Old")
    memory.entry("2026-12-24T08:30:00Z", "note", "Notes/Private/Lost")
    memory.entry("2026-12-24T09:00:00Z", "note", "Notes/Insights/Clay")
    memory.entry("2026-12-25T08:20:00Z", "delete_file (trash)", "Notes/Private/Old",
                 _moved("Trashed", f"{KB}/Notes/Private/Old.md", trashed))
    memory.log = memory.log.replace("---\n", "---\n\n## [2026-12-24T09:30:00Z] polish | Notes/Private/Letter\n\n> x\n", 1)
    (memory.root / KB / "_access.yaml").write_text(f"excluded:\n  - {KB}/Notes/Private\n", encoding="utf-8")
    memory.serve()

    said = memory.ask()

    assert said["outcome"] == "On 24 December: 1 note kept."
    assert [_shown(item) for item in said["items"]] == [("kept", "note", "Clay", None)]


SILENT = "No saves are recorded for that day."


def _everything_private(memory: Memory) -> None:
    """All that the log can say of private pages: kept, merged, moved, deleted, gone, imported and unknown. One page is open."""
    secret, trashed = "tags: [secret]\n", f"{KB}/_Trash/2026-12-25/Thrown.md"
    memory.page("Notes/Insights/Clay")
    memory.page("Notes/Private/Letter", "- [rule] Tell nobody. ^nobody\n", extra=secret)
    for key in ("Merged", "Moved", "Imported"):
        memory.page(f"Notes/Private/{key}", extra=secret)
    memory.page("_Trash/2026-12-25/Thrown", extra=secret)
    memory.entry("2026-12-24T07:00:00Z", "note", "Notes/Insights/Clay")
    memory.entry("2026-12-24T08:00:00Z", "note", "Notes/Private/Letter")
    memory.fact("2026-12-24T08:10:00Z", "Notes/Private/Letter", memory.heads("Notes/Private/Letter")[0])
    memory.entry("2026-12-24T08:20:00Z", "fold-duplicate", "Notes/Private/Merged")
    memory.entry("2026-12-24T08:30:00Z", "note", "Notes/Insights/Before")
    memory.entry("2026-12-24T08:40:00Z", "note", "Notes/Private/Thrown")
    memory.entry("2026-12-24T08:50:00Z", "note", "Notes/Private/Lost")
    memory.entry("2026-12-24T09:00:00Z", "adopt-copy", "Notes/Private", provenance={
        "version": 1, "import_chunk": "one", "paths": [f"{KB}/Notes/Private/Imported.md"]})
    memory.unknown("2026-12-24T09:10:00Z", f"./{KB}/Notes/Private/Letter")
    memory.entry("2026-12-25T08:00:00Z", "move_file", "Notes/Private/Moved", _moved(
        "Moved", f"{KB}/Notes/Insights/Before.md", f"{KB}/Notes/Private/Moved.md"))
    memory.entry("2026-12-25T08:10:00Z", "delete_file (trash)", "Notes/Private/Thrown", _moved(
        "Trashed", f"{KB}/Notes/Private/Thrown.md", trashed))


@pytest.mark.parametrize("selector", ['paths: ["Notes/Private/**"]', "tags: [secret]"], ids=["path", "tag"])
def test_a_page_that_a_rule_withholds_from_the_owner_is_neither_named_nor_counted(memory: Memory, selector: str) -> None:
    """Catches a list that names what `read_memory` says does not exist."""
    _everything_private(memory)
    memory.serve()
    assert "note" in memory.ask()["outcome"] and len(memory.ask()["items"]) > 5
    memory.rule(selector)
    assert memory.refuses("Notes/Private/Letter") and not memory.refuses("Notes/Insights/Clay")

    said = memory.ask()

    assert said["outcome"] == "On 24 December: 1 note kept."
    assert [_shown(item) for item in said["items"]] == [("kept", "note", "Clay", None)]


def test_a_damaged_policy_leaves_nothing_to_say(memory: Memory) -> None:
    _everything_private(memory)
    memory.serve()
    memory.rule('paths: ["Notes/Private/**"]', ceiling=9)
    assert memory.refuses("Notes/Insights/Clay")

    said = memory.ask()

    assert (said["outcome"], said["items"]) == (SILENT, [])


def test_a_page_that_a_rule_releases_in_part_keeps_its_facts_to_itself(memory: Memory) -> None:
    memory.page("Notes/Private/Letter", "- [rule] Tell nobody. ^nobody\n")
    memory.entry("2026-12-24T08:00:00Z", "note", "Notes/Private/Letter")
    memory.fact("2026-12-24T08:10:00Z", "Notes/Private/Letter", memory.heads("Notes/Private/Letter")[0])
    memory.serve()
    memory.rule('paths: ["Notes/Private/**"]', ceiling=5)

    said = memory.ask()

    assert said["outcome"] == "On 24 December: 1 note kept."
    assert [_shown(item) for item in said["items"]] == [("kept", "note", "Letter", None)]


@pytest.mark.parametrize("withheld", ["replaced", "successor"])
def test_a_replaced_source_is_silent_when_either_page_is_withheld(memory: Memory, source_schema, withheld: str) -> None:
    def save(title: str, **fields) -> str:
        return add.add(memory.root, source_schema, source_type="session", title=title, content=f"{title}.\n", **fields).path

    first = save("Sparrows join the choir")
    text = (memory.root / first).read_text(encoding="utf-8")
    last = save("Sparrows and dinner", correction={
        "supersedes": first, "expected_hash": vault_module.content_hash(text), "reason": "Part of it is left out."})
    memory.entry("2026-12-24T08:00:00Z", "add", saves_of_days.key_of(first))
    memory.serve(after_real_saves=True)
    assert memory.ask()["outcome"] == "On 24 December: 1 note kept."
    path = {"replaced": first, "successor": last}[withheld]
    memory.rule(f"paths: [{json.dumps(path.removeprefix(f'{KB}/'))}]")

    said = memory.ask()

    assert (said["outcome"], said["items"]) == (SILENT, [])


@pytest.mark.parametrize("deleted", ["trash", "gone"])
def test_a_replaced_source_without_a_certain_successor_is_silent_and_named_as_not_covered(
        memory: Memory, source_schema, deleted: str) -> None:
    """Nobody can say what stands for it now, and its own title may be what its owner took back."""
    def save(title: str, **fields) -> str:
        return add.add(memory.root, source_schema, source_type="session", title=title, content=f"{title}.\n", **fields).path

    first = save("Sparrows join the choir")
    text = (memory.root / first).read_text(encoding="utf-8")
    last = save("Sparrows and dinner", correction={
        "supersedes": first, "expected_hash": vault_module.content_hash(text), "reason": "Part of it is left out."})
    memory.entry("2026-12-24T08:00:00Z", "add", saves_of_days.key_of(first))
    trashed = memory.root / KB / "_Trash" / "2026-12-25" / Path(last).name
    trashed.parent.mkdir(parents=True)
    (memory.root / last).rename(trashed)
    if deleted == "trash":
        memory.entry("2026-12-25T08:00:00Z", "delete_file (trash)", saves_of_days.key_of(last), _moved(
            "Trashed", last, trashed.relative_to(memory.root).as_posix()))
    else:
        trashed.unlink()
    freshness.clear()  # The page went by hand, so the store has to read the folders again.
    memory.serve(after_real_saves=True)

    said = memory.ask()

    assert (said["outcome"], said["items"]) == (SILENT, [])
    assert "Sparrows" not in json.dumps(said)
    assert "a replaced Source whose present version is not certain" in said["not_covered"]


#: A kept file, the page beside it, and what that page says of the file. An older page says nothing.
KEPT_FILES = {
    "picture": ("scan.png", "scan.png.md", "evidence_file: scan.png\n"),
    "older picture": ("scan.png", "scan.png.md", ""),
    "words": ("talk.md", "talk-notes.md", "evidence_file: talk.md\n"),
    "older words": ("talk.md", "talk-notes.md", ""),
}


def _keep_file(memory: Memory, file: str, page: str, extra: str) -> None:
    """The two files that a save of evidence writes, and the entry of the one that it logs."""
    folder = "Evidence/Pottery"
    memory.page(f"{folder}/{page.removesuffix('.md')}", title="Kiln check", extra=extra, type_="source")
    (memory.root / KB / folder / file).write_bytes(b"\x89PNG" if file.endswith(".png") else b"# Another name\n\nWords.\n")
    memory.entry("2026-12-24T08:00:00Z", "preserve", f"{folder}/{file}")


@pytest.mark.parametrize("kind", KEPT_FILES)
def test_a_kept_file_and_its_page_are_one_save_under_the_name_of_the_page(memory: Memory, kind: str) -> None:
    file, page, extra = KEPT_FILES[kind]
    _keep_file(memory, file, page, extra)
    memory.entry("2026-12-24T09:00:00Z", "edit", f"Evidence/Pottery/{page.removesuffix('.md')}")
    memory.serve()

    said = memory.ask()

    assert said["outcome"] == "On 24 December: 1 file kept."
    assert [(*_shown(item), item.get("note")) for item in said["items"]] == [("kept", "file", "Kiln check", None, None)]


@pytest.mark.parametrize("withheld", ["file", "page"])
@pytest.mark.parametrize("by", ["rule", "closed"])
@pytest.mark.parametrize("kind", ["picture", "older words"])
def test_a_kept_file_is_silent_when_the_file_or_its_page_is_withheld(memory: Memory, kind: str, by: str, withheld: str) -> None:
    file, page, extra = KEPT_FILES[kind]
    _keep_file(memory, file, page, extra)
    memory.serve()
    assert memory.ask()["outcome"] == "On 24 December: 1 file kept."
    path = f"Evidence/Pottery/{file if withheld == 'file' else page}"
    if by == "rule":
        memory.rule(f"paths: [{path}]")
    else:
        (memory.root / KB / "_access.yaml").write_text(f"excluded:\n  - {path}\n", encoding="utf-8")

    said = memory.ask()

    assert (said["outcome"], said["items"]) == (SILENT, [])


def _gone_and_present(memory: Memory) -> None:
    """A page that stands, one in the trash, one that is gone without a word, and a kept file."""
    trashed = "_Trash/2026-12-25/Clay"
    memory.page("Notes/Insights/Glaze")
    memory.page(trashed, extra="tags: [plain]\n")
    for key in ("Notes/Insights/Glaze", "Notes/Insights/Clay", "Notes/Insights/Lost"):
        memory.entry("2026-12-24T07:00:00Z", "note", key)
    memory.entry("2026-12-25T08:00:00Z", "delete_file (trash)", "Notes/Insights/Clay", _moved(
        "Trashed", f"{KB}/Notes/Insights/Clay.md", f"{KB}/{trashed}.md"))
    _keep_file(memory, *KEPT_FILES["picture"])


def test_a_rule_about_somebody_else_takes_nothing_out_of_the_owners_list(memory: Memory) -> None:
    """The rule has to read a page before it can decide it, and two of these pages have no bytes left."""
    _gone_and_present(memory)
    memory.serve()
    before = memory.ask()
    assert before["outcome"] == "On 24 December: 2 notes and 1 file kept, 1 thing since removed."
    assert ("kept", "page", "a page that can no longer be found", None) in map(_shown, before["items"])

    memory.rule("tags: [secret]", audience="external")

    after = memory.ask()
    assert (after["outcome"], after["items"]) == (before["outcome"], before["items"])


def test_a_rule_about_the_owner_withholds_a_page_whose_bytes_are_gone(memory: Memory) -> None:
    """Nobody can tell whether the page held the tag, and nothing says whether the file has it."""
    _gone_and_present(memory)
    memory.serve()

    memory.rule("tags: [secret]")

    said = memory.ask()
    assert said["outcome"] == "On 24 December: 1 note kept."
    assert "a page that is gone or a kept file without labels if a rule for you could apply to it" in said["not_covered"]


@pytest.mark.parametrize("audience", ["external", "owner"])
def test_only_the_owner_learns_of_a_page_whose_bytes_are_gone_and_only_under_a_rule_about_others(memory: Memory, audience: str) -> None:
    from evermatter.governance import egress
    from evermatter.governance.principal import RequestPrincipal

    memory.page("Notes/Insights/Glaze")
    memory.serve()
    memory.rule("tags: [secret]", audience=audience)
    gone = f"{KB}/Notes/Insights/Lost.md"

    def levels(principal) -> tuple[int, int]:
        with request_scope(principal), backend_writer(memory.root):
            return egress.release_level_for_mention(memory.root, gone), egress.release_level_for_path_only(memory.root, gone)

    lost, plain = levels(RequestPrincipal("external", surface="mcp"))
    assert lost == plain < egress.RELEASE_FLOOR
    lost, plain = levels(owner_principal(surface="mcp"))
    assert plain < egress.RELEASE_FLOOR
    assert (lost >= egress.RELEASE_FLOOR) is (audience == "external")


@pytest.mark.parametrize("folder", [False, True], ids=["page", "folder"])
def test_an_unknown_operation_is_not_counted_once_its_page_moved_into_a_closed_folder(memory: Memory, folder: bool) -> None:
    old, new = f"{KB}/Notes/Kiln", f"{KB}/Notes/Private/Kiln"
    memory.page("Notes/Private/Kiln/Clay")
    memory.unknown("2026-12-24T08:00:00Z", f"./{old}/Clay")
    if folder:
        memory.unknown("2026-12-24T08:10:00Z", f"./{old}")
        memory.entry("2026-12-25T08:00:00Z", "move_file", "Notes/Private/Kiln", _moved("Moved", old, new, " kind=directory"))
    else:
        memory.entry("2026-12-25T08:00:00Z", "move_file", "Notes/Private/Kiln/Clay", _moved(
            "Moved", f"{old}/Clay.md", f"{new}/Clay.md"))
    memory.serve()
    assert memory.ask()["outcome"] == f"On 24 December: {'2 other changes' if folder else '1 other change'}."
    (memory.root / KB / "_access.yaml").write_text(f"excluded:\n  - {KB}/Notes/Private\n", encoding="utf-8")

    assert memory.ask()["outcome"] == SILENT


def test_a_file_of_the_log_that_cannot_be_read_gives_no_numbers(memory: Memory, monkeypatch: pytest.MonkeyPatch) -> None:
    memory.page("Notes/Insights/Clay")
    memory.entry("2026-12-24T08:00:00Z", "note", "Notes/Insights/Clay")
    memory.serve()
    read = vault_module.operation_log_files
    monkeypatch.setattr(vault_module, "operation_log_files", lambda root: [*read(root), None])

    said = memory.ask()

    assert said["outcome"] == (
        "On 24 December: the number of saves is not known, because a file of the log of saves could not be read.")
    assert any("the list can lack items" in limit for limit in said["limits"])


def test_a_day_without_a_record_says_that_none_is_recorded(memory: Memory) -> None:
    memory.serve()
    assert memory.ask()["outcome"] == "No saves are recorded for that day."
    assert memory.ask("2026-12-24", "2026-12-25")["outcome"] == "No saves are recorded for those days."
    assert memory.ask(None)["from"] == "2026-12-26"


@pytest.mark.parametrize(("first", "last", "fix"), [
    (None, "2026-12-24", "Give the first day in `from`"),
    ("yesterday", None, "2026-12-24"),
    ("2026-12-24", "2026-12-23", "`from`"),
    ("2026-11-01", "2026-12-24", "shorter range"),
    # The edges of the calendar: the day after the last one and the day before the first one have no date.
    ("9999-12-31", None, "9998"),
    ("9999-12-01", "9999-12-31", "9998"),
    ("0001-01-01", None, "year 2"),
])
def test_days_that_cannot_be_asked_are_refused_with_the_fix(memory: Memory, first, last, fix) -> None:
    from evermatter.cli_ops import OpError

    with pytest.raises(OpError) as refused:
        memory.ask(first, last)
    assert refused.value.code == "INVALID_DAYS"
    assert fix in refused.value.remediation


def test_a_move_that_somebody_edited_by_hand_is_left_out_and_the_reply_says_so(memory: Memory) -> None:
    memory.page("Notes/Insights/Glaze")
    memory.page("Notes/Insights/Later/Clay")
    memory.entry("2026-12-24T08:00:00Z", "note", "Notes/Insights/Glaze")
    memory.entry("2026-12-24T09:00:00Z", "note", "Notes/Insights/Clay")
    # A place with a broken escape, which no writer makes.
    memory.entry("2026-12-25T08:00:00Z", "move_file", "Notes/Insights/Later/Clay",
                 "Moved 'Knowledge Base/Notes/Insights/Clay\\x.md' → 'Knowledge Base/Notes/Insights/Later/Clay.md' via the file tool.")
    memory.serve()

    said = memory.ask()

    assert ("kept", "note", "Glaze") in {_shown(item)[:3] for item in said["items"]}
    assert "A file of the log of saves could not be read, so the list can lack items." in said["limits"]


def test_the_operations_of_a_fact_are_the_ones_that_the_command_writes() -> None:
    """A name that `observe_memory` gains must get its line here, or its entries count as nothing."""
    from typing import get_args

    from evermatter import observe_memory

    # A preview writes nothing, and a fact that is embedded or moved goes through another writer.
    written = set(get_args(observe_memory.ObserveOperation)) - observe_memory._RELOCATION_OPERATIONS - {"validate"}
    assert set(saves_of_days.FACT_OPERATIONS) == written


# Rows


@pytest.fixture
def firings(memory: Memory) -> Memory:
    """The memory with a collection in files that holds two rows."""
    from evermatter import record_formats
    from evermatter import structured_collections as collections

    root = memory.root
    path = root / FIRINGS_PATH
    path.parent.mkdir(parents=True)
    path.write_text(
        f"---\ntype: collection\nexomem_id: {FIRINGS}\ntitle: Firings\nsemantic_profile: records\ncollection_version: 1\n"
        "schema_version: 1\nlifecycle: active\nstorage:\n  strategy: markdown-items\n  source: Items\n"
        "  format_version: 1\nitem_schema:\n  natural_key: [title]\n  fields:\n"
        "    title: {type: string, required: true}\n---\n", encoding="utf-8", newline="\n")
    manifest = collections.load_manifest(root, path)
    (path.parent / "Items").mkdir()
    for number, title in enumerate(("Bisque firing", "Glaze firing"), 1):
        (path.parent / "Items" / f"{number}.md").write_text(
            record_formats.render_markdown_item(manifest, {"title": title}, _key(number), ""),
            encoding="utf-8", newline="\n")
    return memory


def _key(number: int) -> str:
    return f"{number:08d}-0000-4000-8000-000000000000"


def test_the_rows_of_a_collection_in_files_come_from_the_log(firings: Memory) -> None:
    firings.row("2026-12-24", _key(1))
    firings.row("2026-12-24", _key(2), before="b" * 64)
    firings.row("2026-12-24", _key(3))
    firings.serve()

    said = firings.ask()

    assert said["outcome"] == "On 24 December: 2 rows kept, 1 row changed."
    assert sorted((item["time"], *_shown(item)) for item in said["items"]) == [
        ("time not recorded", "changed", "row", "Glaze firing", "Firings"),
        ("time not recorded", "kept", "row", "Bisque firing", "Firings"),
        ("time not recorded", "kept", "row", "a row not found now", None),
    ]


def test_a_collection_in_files_that_is_closed_moved_or_unreadable(firings: Memory) -> None:
    firings.row("2026-12-24", _key(1), path=f"{KB}/Records/Earlier/_collection.md")
    firings.serve()
    assert firings.ask()["outcome"] == "On 24 December: 1 row kept."

    (firings.root / FIRINGS_PATH).write_bytes(b"---\ntype: collection\n---\n")
    said = firings.ask()
    assert said["outcome"] == "The rows of 1 collection are not counted, because it could not be read."
    assert said["items"] == []


GLAZES = "00000000-0000-4000-8000-0000000000f2"


@pytest.mark.parametrize("closed", ["open", "access", "rule"])
def test_a_deleted_collection_in_files_leaves_the_count_of_the_others(firings: Memory, closed: str) -> None:
    """The remark about it goes to a caller who may open the place where it stood, and it never names the collection."""
    firings.page("Notes/Insights/Clay")
    firings.entry("2026-12-24T08:00:00Z", "note", "Notes/Insights/Clay")
    firings.row("2026-12-24T09:00:00Z", _key(1))
    firings.row("2026-12-24T10:00:00Z", _key(7), path=f"{KB}/Records/Glazes/_collection.md", collection=GLAZES)
    if closed == "access":
        (firings.root / KB / "_access.yaml").write_text(f"excluded:\n  - {KB}/Records/Glazes\n", encoding="utf-8")
    firings.serve()
    if closed == "rule":
        firings.rule('paths: ["Records/Glazes/**"]')

    said = firings.ask()

    remark = " The rows of 1 collection are not counted, because it could not be read." if closed == "open" else ""
    assert said["outcome"] == f"On 24 December: 1 note and 1 row kept.{remark}"
    assert [_shown(item) for item in said["items"]] == [
        ("kept", "row", "Bisque firing", "Firings"), ("kept", "note", "Clay", None)]
    assert any("could not be read" in limit for limit in said["limits"]) == (closed == "open")
    assert "Glazes" not in json.dumps(said)


def test_a_closed_file_row_leaves_no_name_time_or_count(firings: Memory) -> None:
    firings.row("2026-12-24T08:00:00Z", _key(1))
    firings.row("2026-12-24T09:00:00Z", _key(2))
    (firings.root / KB / "_access.yaml").write_text(
        f"excluded:\n  - {KB}/Records/Firings/Items/2.md\n", encoding="utf-8")
    firings.serve()
    said = firings.ask()
    assert said["outcome"] == "On 24 December: 1 row kept."
    assert [(item["name"], item["time"]) for item in said["items"]] == [("Bisque firing", "08:00")]


def test_the_rows_of_a_closed_collection_are_neither_named_nor_counted(firings: Memory) -> None:
    firings.row("2026-12-24", _key(1))
    (firings.root / KB / "_access.yaml").write_text(f"excluded:\n  - {KB}/Records/Firings\n", encoding="utf-8")
    firings.serve()
    assert firings.ask()["outcome"] == "No saves are recorded for that day."


@pytest.fixture
def stored(memory: Memory, request: pytest.FixtureRequest):
    """The memory with a collection whose rows stand in the store, and the writer of it."""
    from test_collection_store_writer import manifest_path, manifest_text

    from evermatter.collection_store import connection, preview
    from evermatter.collection_store.writer import CollectionWriter

    text = manifest_text("records")
    if getattr(request, "param", "summary") == "summary":
        text = text.replace("storage:\n", "view_mode: summary\nstorage:\n", 1)
    memory.page("Evidence/import", type_="evidence")
    memory.serve()
    with library_scope(), backend_writer(memory.root):
        writer = preview.bound_writer(memory.root)
        if writer is not None:
            writer.create_collection(manifest_path("records"), text, why="firings", scaffold=False)
            yield memory, writer
            return
    with connection.open_writer(connection.store_path(memory.root), lease_check=lambda: True) as handle, library_scope():
        writer = CollectionWriter(memory.root, handle)
        writer.create_collection(manifest_path("records"), text, why="firings", scaffold=False)
        yield memory, writer


def _guards(writer, key: str) -> dict[str, str | None]:
    from test_collection_store_writer import CID

    container, version = writer.current_guards(CID, key)
    return {"expected_container_hash": container, "expected_item_version": version}


def test_the_rows_of_a_stored_collection_come_from_its_transactions(stored) -> None:
    from test_collection_store_writer import CID

    memory, writer = stored
    today = dt.datetime.now(dt.UTC)
    for number, title in enumerate(("Bisque firing", "Glaze firing", "Salt firing"), 1):
        writer.append_record(CID, item={"title": title}, item_key=_key(number), why="log")
    writer.retract_record(CID, item_key=_key(3), why="A test firing", **_guards(writer, _key(3)))
    writer.update_record(CID, item_key=_key(1), changes={"count": 2}, why="count", **_guards(writer, _key(1)))

    said = memory.ask(None, now=today)
    assert said["outcome"].endswith(": 2 rows kept, 1 thing since removed.")
    assert {_shown(item) for item in said["items"]} == {
        ("kept", "row", "Bisque firing", "Work"), ("kept", "row", "Glaze firing", "Work"),
        ("since removed", "row", None, None)}
    assert memory.ask("2026-01-02")["outcome"] == "No saves are recorded for that day."


def test_many_rows_of_one_collection_are_one_item(stored) -> None:
    from test_collection_store_writer import CID

    memory, writer = stored
    for number in range(1, 14):
        writer.append_record(CID, item={"title": f"Firing {number}"}, item_key=_key(number), why="log")

    said = memory.ask(None, now=dt.datetime.now(dt.UTC))
    (item,) = said["items"]
    assert (item["kind"], item["count"], item["collection"]) == ("rows", 13, "Work")


@pytest.mark.parametrize("stored", ["items"], indirect=True)
def test_stored_rows_use_the_same_admission_as_query(stored) -> None:
    from test_collection_store_writer import CID

    from evermatter import commands
    from evermatter.collection_store import preview

    memory, writer = stored
    for number, title in enumerate(("Open glaze", "Closed glaze"), 1):
        writer.append_record(CID, item={"title": title}, item_key=_key(number), why="log")
    path = writer.connection.execute("SELECT view_path FROM items WHERE collection_id=? AND item_key=?",
                                     (CID, _key(2))).fetchone()[0]
    (memory.root / KB / "_access.yaml").write_text(f"excluded:\n  - {path}\n", encoding="utf-8")
    with preview.preview_store(memory.root, writer.handle):
        queried = commands.op_record_memory(memory.root, "query", collection=CID)
    assert [row["title"] for row in queried["rows"]] == ["Open glaze"]
    said = memory.ask(None, now=dt.datetime.now(dt.UTC))
    assert said["outcome"].endswith(": 1 row kept.")
    assert [item["name"] for item in said["items"]] == ["Open glaze"]


@pytest.mark.parametrize("stored", ["items"], indirect=True)
def test_an_unknown_operation_of_the_store_counts_only_when_each_of_its_rows_is_open(stored, monkeypatch: pytest.MonkeyPatch) -> None:
    from test_collection_store_writer import CID

    from evermatter import saves_of_days_rows

    memory, writer = stored
    monkeypatch.delitem(saves_of_days_rows.ROW_OPERATIONS, "bulk_upsert")
    for titles in (("Open glaze", "Open clay"), ("Another glaze", "Closed glaze")):
        written = writer.bulk_upsert_records(
            CID, rows=[{"item": {"title": title}} for title in titles], why="log", source=f"{KB}/Evidence/import.md",
            expected_container_hash=writer.current_guards(CID)[0])
        assert written["counts"]["inserted"] == 2
    now = dt.datetime.now(dt.UTC)
    assert memory.ask(None, now=now)["outcome"].endswith(": 2 other changes.")
    path = writer.connection.execute("SELECT view_path FROM items WHERE collection_id=? ORDER BY row_id DESC", (CID,)).fetchone()[0]
    (memory.root / KB / "_access.yaml").write_text(f"excluded:\n  - {path}\n", encoding="utf-8")

    said = memory.ask(None, now=now)

    assert said["outcome"].endswith(": 1 other change.") and said["items"] == []

"""What stays after the removal of a Source is one list, which the plan, the page and every reply read (OpenSpec
remove-saved-source, D7).

The vault, the service and the confirmation page come from the suite of `sources.remove`. The copies in media stores
have their tests in the suite of the replicas, and the vault's backups have one more in the suite of `sources.remove`.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import time
from contextlib import closing
from pathlib import Path, PurePosixPath
from types import SimpleNamespace

import pytest
from test_import_filing import _stage
from test_maintenance_jobs import _as_caller
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_recurring_outcomes import INCIDENTS_PATH, incident_manifest
from test_source_removal import (  # noqa: F401
    COMMENTS,
    CORRECTED,
    FILM,
    FILM_ID,
    IDS,
    ORIGINAL,
    PART,
    REVIEW,
    SOURCES,
    VTT,
    WITH_IT,
    ask,
    confirmed,
    finish,
    opened,
    page,
    pages,
    plant,
    service,
    signing_key,
)
from test_vault_backup import configured  # noqa: F401
from test_vault_store_migration import build_indexes, migrate_apply, vault  # noqa: F401
from test_vault_store_removal import sha
from test_vault_store_served import call
from test_write_intake_confirmation import browser  # noqa: F401

from evermatter import access, state_paths, vault_backup
from evermatter.cli_ops import OpError
from evermatter.collection_store import capability, connection
from evermatter.governance import principal, raw_protection
from evermatter.vault_store import (
    importer,
    projector,
    removal,
    removal_set,
    removal_stays,
    removal_work,
    state_registry,
)

#: Another Source that files the same bytes as the film, in a folder of its own.
TWIN = f"{SOURCES}/Kept/twin-film.md"
TWIN_FILE = f"{SOURCES}/Kept/twin-film.vtt"
WITH_TWIN = {
    TWIN: page("Twin film", f"evidence_file: {TWIN_FILE}", f"binary_sha256: {sha(VTT)}", f"binary_size: {len(VTT)}",
               identity="00000000-0000-4000-8000-000000000097"),
    TWIN_FILE: VTT,
}
#: A Source as an import writes it, whose text is not the bytes of its file.
GULL_FILE = b"# Gull\r\n\r\nThe zqwgull calls.\r\n"
ALSO_KEEPS = f"which {TWIN} also keeps"
ROWS = "the Records collection “Incidents”"
REMOVED = "The Source is removed."


@pytest.fixture
def extra(request):
    return getattr(request, "param", {})


@pytest.fixture
def stored(vault, browser, extra, monkeypatch):  # noqa: F811
    # The rows of a test cite the Source from a collection that the store holds alone, as a released server allows.
    monkeypatch.setattr(capability, "RELEASED", capability.RELEASED | {capability.RECORDS_SUMMARY_V1})
    plant(vault, {**pages(), ORIGINAL: VTT, **extra})
    build_indexes(vault)
    assert migrate_apply(vault) == 0
    return vault


def places(reply):
    return [place["place"] for place in reply["left"]]


def close(root, *folders):
    listed = "".join(f"  - {folder}\n" for folder in folders)
    (root / "Knowledge Base/_access.yaml").write_text(f"excluded:\n{listed}" if folders else "excluded: []\n", encoding="utf-8")


def stays(browser, root, label):  # noqa: F811
    """Remove the film, with ``label`` in the plan, on the page, in the reply at the commit and in the one at the end."""
    plan = ask(root)
    assert [entry for entry in plan["what_stays"]["first"] if label in entry], plan
    text, _ = opened(browser, plan)
    assert label in text
    confirmed(browser, root)
    at_the_commit = ask(root)
    assert [place for place in places(at_the_commit) if label in place], at_the_commit
    assert REMOVED not in at_the_commit["user_summary"]
    finish(root)
    assert still(root, label)["state"] == "copies_remain"


def still(root, label):
    reply = ask(root)
    assert [place for place in places(reply) if label in place], reply
    assert label in reply["user_summary"] and REMOVED not in reply["user_summary"]
    return reply


def nothing_stays(root):
    reply = ask(root)
    assert (reply["left"], reply["state"]) == ([], "removed")
    assert reply["user_summary"].startswith(REMOVED)


def rows_that_cite(root, *sources, summary="the film was shown"):
    """A Records collection with one row for each of ``sources``, which the row names as its source."""
    call(root, "record_memory", action="create", why="log incidents", manifest_path=INCIDENTS_PATH,
         manifest_text=incident_manifest(bound=False).replace("strategy: markdown-items", "strategy: sqlite"))
    for day, source in enumerate(sources, start=1):
        guards = call(root, "record_memory", action="inspect", collection=INCIDENTS_PATH)["lifecycle_guards"]
        call(root, "record_memory", action="bulk_upsert", collection=INCIDENTS_PATH, why="log one", source=source,
             expected_container_hash=guards["expected_container_hash"],
             rows=[{"item": {"occurred_on": f"2026-01-0{day}", "summary": f"{summary} {day}", "status": "open"}}])


# --------------------------------------------------------------------------------------------- one test for each kind


@pytest.mark.parametrize("extra", [WITH_TWIN], indirect=True)
def test_an_original_that_another_source_keeps_is_on_the_list_until_that_source_goes(service, browser):  # noqa: F811
    """Defect: the bytes of the removed Source stay with another one, and the reply says that the Source is removed."""
    stays(browser, service, ALSO_KEEPS)
    assert (service / TWIN_FILE).read_bytes() == VTT and not (service / ORIGINAL).exists()

    confirmed(browser, service, TWIN)
    finish(service)

    assert not (service / TWIN_FILE).exists()
    nothing_stays(service)


@pytest.mark.parametrize("payload", [VTT, pages()[PART]], ids=["original", "text part"])
def test_a_staged_copy_of_an_open_import_is_on_the_list_until_it_is_gone(service, browser, payload):  # noqa: F811
    """Defect: the reply omits a staged file, including the bytes of a text part held only on disk."""
    folder = f"_Imports/{_stage(service, files={'staged.txt': payload}, filing=None)}"
    stays(browser, service, f"the import folder {folder}")
    assert (service / folder / "staged.txt").read_bytes() == payload

    (service / folder / "staged.txt").unlink()

    nothing_stays(service)


def test_a_finished_import_is_removable_after_backfilling_its_reference(service, browser):  # noqa: F811
    """Defect: asking to remove any imported text implies it already has a memory reference."""
    files = {"gull.md": GULL_FILE, "tern.md": b"# Tern\n\nThe tern is quiet.\n"}
    folder = f"_Imports/{_stage(service, files=files, filing=None)}"
    call(service, "adoption_studio", action="start", path=folder, consume=False)
    for _ in range(40):
        if (reply := call(service, "adoption_studio", action="file", path=folder))["filing"] != "working":
            break
    assert reply["filing"] == "done", reply
    copy = service / folder / "gull.md"
    assert copy.read_bytes() == GULL_FILE
    with removal.reader(service) as conn:
        [(gull,)] = conn.execute(
            "SELECT path FROM store_pages WHERE frontmatter_json->>'$.original_sha256' = ?", (sha(GULL_FILE),)
        )
    with pytest.raises(OpError, match="no memory reference yet"):
        ask(service, gull)
    owner = principal.owner_principal(surface="cli")
    _as_caller(owner, "cli", vault=service, mode="backfill-ids", dry_run=False)
    projector.Projector(service).run_pass()

    plan = ask(service, gull)
    assert f"{folder}/gull.md" in plan["files_that_go"]["first"]
    assert f"{folder}/gull.md" in opened(browser, plan)[0]
    confirmed(browser, service, gull)
    finish(service)

    assert not copy.exists() and (service / folder / "tern.md").read_bytes() == files["tern.md"]
    assert ask(service, gull)["state"] == "removed"


def test_a_loose_staged_copy_belongs_to_the_owner(service, browser):  # noqa: F811
    """Defect: a loose staged copy is described as waiting for an import that does not exist."""
    relative = "_Imports/Check later"
    plant(service, {f"{relative}/film.vtt": VTT})
    stays(browser, service, f"the import folder {relative}")
    [copy] = [place for place in ask(service)["left"] if relative in place["place"]]
    assert "belongs to you" in copy["reason"]
    assert (service / relative / "film.vtt").read_bytes() == VTT


@pytest.mark.parametrize("extra", [WITH_TWIN], indirect=True)
def test_a_finished_import_keeps_a_staged_copy_for_its_other_source(service, browser, monkeypatch):  # noqa: F811
    """Defect: a finished import's shared copy is described as awaiting filing."""
    folder = f"_Imports/{_stage(service, files={'film.vtt': VTT}, filing=None)}"
    monkeypatch.setattr(removal_stays, "_import_status", lambda root, path: (True, path == folder))
    plan = ask(service)
    [copy] = [entry for entry in plan["what_stays"]["first"] if folder in entry]
    assert TWIN in copy and "another Source" in copy
    assert TWIN in opened(browser, plan)[0]
    confirmed(browser, service)
    finish(service)
    [copy] = [place for place in still(service, folder)["left"] if folder in place["place"]]
    assert TWIN in copy["reason"]
    assert (service / folder / "film.vtt").read_bytes() == VTT


def test_the_records_rows_that_cite_the_source_are_on_the_list(service, browser):  # noqa: F811
    """Defect: a row made from the Source keeps its words, and the reply says that the Source is removed."""
    rows_that_cite(service, FILM, FILM)
    stays(browser, service, ROWS)
    [entry] = [place for place in still(service, ROWS)["left"] if place["place"] == ROWS]
    assert entry["reason"].startswith("2 rows cite the Source.")

    # A retracted row keeps what it said in its history.
    shown = call(service, "record_memory", action="query", collection=INCIDENTS_PATH, columns=["summary"])
    call(service, "record_memory", action="retract", collection=INCIDENTS_PATH, item_id=shown["rows"][0]["id"],
         why="entered in error")
    assert still(service, ROWS)["left"] == [entry]

    # The product deletes no row. Here a collection is gone, and comes back, so that the store closes as it was.
    with closing(sqlite3.connect(connection.store_path(service), isolation_level=None)) as conn:
        ((guard,),) = conn.execute("SELECT sql FROM sqlite_master WHERE name = 'items_never_deleted'")
        rows = conn.execute("SELECT * FROM item_rows").fetchall()
        conn.execute("DROP TRIGGER items_never_deleted")
        conn.execute("DELETE FROM item_rows")
        try:
            nothing_stays(service)
        finally:
            conn.executemany(f"INSERT INTO item_rows VALUES ({', '.join('?' * len(rows[0]))})", rows)
            conn.execute(guard)


def test_records_count_source_attribution_and_current_reference_links(service, browser):  # noqa: F811
    """Defect: a path, title or link in a superseded row version counts as a current Source link."""
    rows_that_cite(service, FILM)

    def guards():
        return call(service, "record_memory", action="inspect", collection=INCIDENTS_PATH)["lifecycle_guards"]

    def append(label, link):
        return call(service, "record_memory", action="append", collection=INCIDENTS_PATH, why="log observation",
                    expected_container_hash=guards()["expected_container_hash"],
                    item={"occurred_on": "2026-01-02", "summary": label, "status": "open", "related_notes": [link]})

    reference = f"evermatter://memory/{FILM_ID}"
    append("current reference", reference)
    held = append("earlier reference", reference)
    append("path with a heading", f"[[{FILM[:-3]}#Dawn film]]")
    append("title with a heading", "[[Dawn film#Dawn film]]")
    call(service, "record_memory", action="update", collection=INCIDENTS_PATH, item_key=held["item_key"],
         expected_item_version=held["after_item_hash"], expected_container_hash=guards()["expected_container_hash"],
         changes={"related_notes": []}, why="take out the link")

    plan = ask(service)
    assert any("2 rows cite the Source" in entry for entry in plan["what_stays"]["first"])
    assert "2 rows cite the Source" in opened(browser, plan)[0]
    confirmed(browser, service)
    for reply in replies(service):
        [entry] = [place for place in reply["left"] if place["place"] == ROWS]
        assert entry["reason"].startswith("2 rows cite the Source.")


@pytest.mark.parametrize("known", ["a configuration", "an earlier backup"])
def test_the_backups_never_leave_the_list_by_a_date(
    service, browser, configured, tmp_path, monkeypatch, known,  # noqa: F811
):
    """Defect: the keep rules are a calculation, and nothing here sees whether a backup ran. So a date that passes, or a
    configuration that goes, tells nothing about the copies."""
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "restic").write_text("#!/bin/sh\n")
    (tmp_path / "bin" / "restic").chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}")
    backups = "the backups of this vault"
    if known == "a configuration":
        configured()
    else:
        vault_backup._write_record(service.resolve(), {"backup": {"state": vault_backup.COMPLETE}})
    stays(browser, service, backups)

    def ends():
        [entry] = [place for place in still(service, backups)["left"] if place["place"] == backups]
        assert entry["state"] == "unknown"
        return entry["ends"]

    if known == "a configuration":
        assert re.fullmatch(r"not checked; if backups run, the keep rules drop it by \d{4}-\d\d-\d\d", ends())
        with monkeypatch.context() as later:
            at = time.time() + 9000 * 86400
            later.setattr(removal_stays, "time", SimpleNamespace(time=lambda: at))
            assert re.fullmatch(
                r"not checked; if backups run, the keep rules would have dropped it by \d{4}-\d\d-\d\d", ends())
        monkeypatch.delenv(vault_backup.CONFIG_ENV)
    assert ends() == "not checked"


def test_a_copy_that_removal_leaves_alone_is_on_the_list_until_it_is_deleted(service, browser):  # noqa: F811
    """Defect: a whole earlier store lies in the state folder with the Source in it, and the plan does not say so."""
    copy = state_paths.vault_state_dir(service) / "collections.sqlite.exported-20260101T000000Z"
    copy.write_bytes(b"the store before a return to file mode")
    stays(browser, service, state_registry.STATE["collections.sqlite.exported-*"].label)
    assert copy.exists()

    copy.unlink()

    nothing_stays(service)


@pytest.mark.parametrize("name", ["superseded-20260101T000000Z", "before-the-new-layout"])
def test_the_day_for_backups_counts_an_earlier_store_only_when_a_backup_takes_it_along(
    service, browser, configured, tmp_path, monkeypatch, name,  # noqa: F811
):
    """Defect: each new backup takes the earlier store along, and the reply still names a day by which no backup holds
    the text. The step that stages a backup says here what it takes."""
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "restic").write_text("#!/bin/sh\n")
    (tmp_path / "bin" / "restic").chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}")
    configured()
    copy = state_paths.vault_state_dir(service) / f"collections.sqlite.{name}"
    copy.write_bytes(b"the store before a change of its layout")
    backups = "the backups of this vault"
    stays(browser, service, backups)

    def of_backups():
        [entry] = [place for place in still(service, backups)["left"] if place["place"] == backups]
        return entry

    vault_backup.stage_state(service, tmp_path / "stage")
    taken_along = any(copy.name in str(path) for path in (tmp_path / "stage").rglob("*"))
    a_day = re.search(r"drop it by \d{4}-\d\d-\d\d", of_backups()["ends"])

    assert any((tmp_path / "stage").rglob("*")), "the step must stage something for this check to mean anything"
    assert bool(a_day) is not taken_along


@pytest.mark.parametrize("extra", [WITH_TWIN], indirect=True)
def test_a_new_backup_stage_is_outside_the_finished_removal(service, browser):  # noqa: F811
    """Defect: a backup stage made from the cleaned vault replaces an old retained copy in the reply."""
    stage = state_paths.vault_state_dir(service) / "vault-backup" / "exomem-state-stage"
    stage.mkdir(parents=True)
    sample = stage / "snapshot"
    sample.write_bytes(VTT)
    stays(browser, service, "the staged state of a backup")

    sample.write_bytes(b"a snapshot of the cleaned vault")
    cleaned = time.time() + 1
    os.utime(stage, (cleaned, cleaned))
    # The other Source still keeps the file, so that place alone is left.
    [place] = places(ask(service))
    assert ALSO_KEEPS in place


def test_each_file_that_still_holds_the_source_is_named(service, browser):  # noqa: F811
    """Defect: a place keeps the bytes or the text, and it is on no list, so no reply can name it."""
    _stage(service, files={"film.vtt": VTT, "film.md": pages()[FILM]}, filing=None)
    state = state_paths.vault_state_dir(service)
    (state / "collections.sqlite.exported-20260101T000000Z").write_bytes(VTT + pages()[FILM])
    confirmed(browser, service)
    finish(service)

    reply = ask(service)
    said = " ".join(places(reply))
    holding = [path for folder in (Path(service), Path(state)) for path in sorted(folder.rglob("*"))
               if path.is_file() and any(text in path.read_bytes() for text in (VTT, b"zqwumbat"))]

    # The two staged files and the earlier store, so that the loop below never runs over nothing.
    assert len(holding) >= 3
    for path in holding:
        if path.is_relative_to(state):
            name = state_registry.STATE[state_registry.entry_of(path.relative_to(state).as_posix())].label
        else:
            rel = path.relative_to(service).as_posix()
            name = removal_stays.stage_of(rel) if rel.startswith("_Imports/") else PurePosixPath(rel).stem
        assert name in said, path


# ----------------------------------------------------------------------------------- what a closed folder holds is absent


def replies(root):
    """The reply at the commit and after each step of the work, to the end."""
    worker = removal_work.Worker(root)
    named = f"evermatter://memory/{FILM_ID}"
    yield ask(root, named)
    for _ in range(6):
        left = worker.run_pass(retry_now=True)
        yield ask(root, named)
        projector.Projector(root).run_pass()
        yield ask(root, named)
        if not left:
            return
        time.sleep(0.2)
    raise AssertionError("the work did not end")


@pytest.mark.parametrize("extra, case, folder, token", [
    (WITH_TWIN, None, "Sources/Kept", "also keeps"),
    ({}, "a staged copy", "Sources/Threads", "_Imports"),
    ({}, "a cited page", "Sources/Threads", "Records collection"),
    ({}, "a collection", "Records", "Records collection"),
], indirect=["extra"], ids=["the other Source", "a staged copy", "a cited page", "a collection"])
def test_an_entry_of_a_closed_folder_is_shown_only_to_the_person(service, browser, case, folder, token):  # noqa: F811
    """Defect: the list names a Source, an import, or a collection that a closed folder holds. Or the page of the
    signed-in owner leaves it out, or it is off the list for good when the folder is open again."""
    if case == "a staged copy":
        _stage(service, files={"comments.md": (service / COMMENTS).read_bytes()}, filing=None)
    elif case is not None:
        rows_that_cite(service, COMMENTS if case == "a cited page" else FILM)
    shown = [entry for entry in ask(service)["what_stays"]["first"] if token in entry]
    assert len(shown) == 1

    close(service, folder)
    plan = ask(service)
    assert token not in json.dumps(plan, ensure_ascii=False)
    assert token in opened(browser, plan)[0]
    confirmed(browser, service)
    for reply in replies(service):
        assert token not in json.dumps({**reply, "name_stays": None}, ensure_ascii=False)
        assert REMOVED not in reply["user_summary"]
    assert reply["state"] == "removed_outside_closed_folders"
    assert reply["user_summary"].startswith("Outside the folders that the access file closes, the Source is removed.")

    close(service)
    still(service, token)


def test_the_count_of_rows_leaves_out_what_cites_a_closed_page(service, browser):  # noqa: F811
    """Defect: the count of the rows tells how many cite a page that a closed folder holds."""
    rows_that_cite(service, FILM, COMMENTS)
    close(service, "Sources/Threads")
    confirmed(browser, service)
    finish(service)

    def reason():
        [entry] = [place for place in ask(service)["left"] if place["place"] == ROWS]
        return entry["reason"]

    assert reason().startswith("1 row cites the Source.")
    close(service)
    assert reason().startswith("2 rows cite the Source.")


def test_the_first_sentence_stays_scoped_when_backups_can_hold_a_copy(service, browser, configured):  # noqa: F811
    """Defect: a configured backup switched the first sentence to a whole-vault claim with a closed folder."""
    configured()
    close(service, "Sources/Threads")
    confirmed(browser, service)
    for reply in replies(service):
        assert reply["user_summary"].startswith("Outside the folders that the access file closes, the Source ")
        assert "the backups of this vault" in reply["user_summary"]


@pytest.mark.parametrize("extra", [{REVIEW: page(
    "Dawn review", identity=IDS[REVIEW], kind="note", text=f"It cites [[{COMMENTS[:-3]}]].",
)}], indirect=True)
def test_a_citation_with_only_closed_targets_is_absent_from_every_reply(service, browser):  # noqa: F811
    """Defect: an open page that cites only closed comments discloses that those comments belong to the Source."""
    close(service, "Sources/Threads")
    plan = ask(service)
    assert REVIEW not in plan["cited_by"]["first"]
    assert REVIEW in opened(browser, plan)[0]
    confirmed(browser, service)
    for reply in replies(service):
        assert REVIEW not in reply["name_stays"]["cited_by"]["first"]
    close(service)
    assert REVIEW in ask(service)["name_stays"]["cited_by"]["first"]


def test_no_reason_counts_the_files_of_a_closed_folder(service, browser):  # noqa: F811
    """Defect: a place waits for so many files, and one of them lies in a closed folder."""
    close(service, "Sources/Threads", "Notes")
    confirmed(browser, service)
    every = [place["reason"] for reply in replies(service) for place in reply["left"]]
    assert "files wait to be written or deleted" in every
    assert [reason for reason in every if re.search(r"\d", reason)] == []


def test_the_old_name_of_a_closed_page_leads_to_no_removal(service, browser):  # noqa: F811
    """Defect: a page that a closed folder held is asked for by its old name, and the answer says that it was there."""
    confirmed(browser, service)
    names = {COMMENTS: f"{SOURCES}/Threads/never-there.md",
             f"evermatter://memory/{IDS[COMMENTS]}": "evermatter://memory/00000000-0000-4000-8000-000000000096"}

    def answers(name):
        for tool, argument in (("read_memory", "path"), ("remove_source", "source")):
            try:
                yield call(service, tool, **{argument: name})["state"]
            except (OpError, ValueError) as refused:
                yield str(refused).split(":")[0]

    for name in names:
        assert list(answers(name)) == [removal.CODE_REMOVED, "cleaning"]
    close(service, "Sources/Threads")
    for name, never in names.items():
        assert list(answers(name)) == list(answers(never)), name
    # The other names of the same removal still lead to it.
    assert ask(service, CORRECTED)["state"] == "cleaning"


@pytest.mark.parametrize("extra", [{f"{WITH_IT['the copy in the Trash']}.meta.json": json.dumps(
    {"original_path": FILM}).encode()}], indirect=True)
def test_a_link_that_would_name_a_closed_page_is_not_given(service, browser):  # noqa: F811
    """Defect: the choice about a returned file comes with a link, and the link holds the reference of a closed page."""
    confirmed(browser, service)
    finish(service)
    plant(service, {CORRECTED: pages()[CORRECTED]})
    importer.Importer(service).sweep()
    assert "confirm" in ask(service, CORRECTED)

    close(service, "Sources/Videos/dawn-film.md")

    reply = ask(service, CORRECTED)
    assert [place for place in places(reply) if CORRECTED in place]
    assert "confirm" not in reply and "for_the_person" not in reply


@pytest.mark.parametrize("extra", [{COMMENTS: page(
    "Comments", f"evidence_file: {SOURCES}/Threads/late.vtt", f"binary_sha256: {sha(b'late')}", "binary_size: 4",
    identity=IDS[COMMENTS])}], indirect=True)
def test_a_refusal_for_a_file_that_the_store_misses_names_no_file(service):  # noqa: F811
    """Defect: a file of a closed folder that the store has not recorded is named in the refusal of the plan."""
    plant(service, {f"{SOURCES}/Threads/late.vtt": b"late"})
    close(service, "Sources/Threads")
    with pytest.raises(OpError) as refused:
        ask(service)
    assert refused.value.code == "REMOVAL_NOT_READY"
    assert "Threads" not in json.dumps(refused.value.as_public_dict())


@pytest.mark.parametrize("closed", [False, True])
def test_a_refusal_for_a_part_names_its_source_only_when_that_is_open(closed):
    """Defect: the hint for one part of a long text gives the path of a Source that a closed folder holds."""
    from evermatter import extraction_parts

    owner = f"{SOURCES}/Videos/{raw_protection.PREFIX}film.md"
    part = extraction_parts.part_path(Path(owner), 2).as_posix()
    read = SimpleNamespace(by_id={}, pages={part: SimpleNamespace(path=part, trashed=False)}, raw=set())
    with pytest.raises(removal_set.NotASource) as refused:
        removal_set._target(read, part, lambda path: not (closed and path == owner))
    assert (owner in str(refused.value.as_public_dict())) == (not closed)


def test_a_refusal_for_a_page_without_a_reference_names_the_step_that_gives_it_one():
    """Defect: the hint told the owner to ask again later, and nothing gives the page a reference by itself."""
    path = f"{SOURCES}/Videos/{raw_protection.PREFIX}film.md"
    read = SimpleNamespace(by_id={}, pages={path: SimpleNamespace(path=path, trashed=False, identity=None)}, raw={path})
    with pytest.raises(removal_set.NotASource) as refused:
        removal_set._target(read, path, None)
    assert "backfill-ids" in str(refused.value.as_public_dict())


@pytest.mark.parametrize("excluded", [
    ["Sources/Threads"], ["/Sources/Threads/"], ["Sources"], ["Sources/Videos/dawn-film.md"], ["Sources/Vid"],
    ["_trash"], ["Notes", "Sources/Videos"], [],
])
def test_the_folders_kept_as_digests_answer_as_the_access_file_does(tmp_path, excluded):
    """Defect: the reply tells of a removed page that the access file closes, because the removal's own record of the
    folders reads an entry in another way than every other read does."""
    copy = "Knowledge Base/_trash/2026-01-03/dawn-comments.md"
    plant(tmp_path, {copy: b"x", f"{copy}.meta.json": json.dumps(
        {"original_path": COMMENTS}).encode()})
    close(tmp_path, *excluded)
    closed = access.closed_places(tmp_path)
    for rel in (FILM, COMMENTS, REVIEW, ORIGINAL, copy, "Knowledge Base/log.md"):
        assert access.places_above(tmp_path, rel).isdisjoint(closed) == access.is_indexable(tmp_path, rel), rel


def test_an_unreadable_access_file_closes_everything(tmp_path):
    """Defect: the access file cannot be opened, and the reply still tells what the closed folders held."""
    (tmp_path / "Knowledge Base").mkdir()
    (tmp_path / "Knowledge Base/_access.yaml").symlink_to(tmp_path / "gone.yaml")
    assert not access.is_indexable(tmp_path, FILM)
    closed = removal_stays.closed_now(tmp_path)
    assert closed is None and not removal_stays.seen({"folders": [[]], "of": {"a": [0]}}, ["a"], closed)

"""What waits outside the store with a removed Source in hand goes too (OpenSpec remove-saved-source, D4).

The vault and the words that no other page holds come from the suite of the removal's own steps.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import sqlite3
import time
from contextlib import closing

from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_read_write import writer  # noqa: F401
from test_vault_store_removal_work import (  # noqa: F401
    BODY,
    PDF,
    SOURCE,
    holding,
    remove,
    settle,
    stored,
    work,
)
from test_vault_store_write_path import served  # noqa: F401

from evermatter import (
    held_uploads,
    link_acquisition,
    link_comments,
    state_paths,
    upload_handoff,
    upload_sessions,
    write_intake,
    write_intake_access,
    write_intake_kept,
)
from evermatter.governance.principal import local_owner_principal
from evermatter.vault_store import removal

URL = "https://example.org/zqwaddress"
SHA = hashlib.sha256(PDF).hexdigest()
OTHER = hashlib.sha256(b"another file").hexdigest()


def kept(root, command, arguments, *, state=write_intake.FAILED, title=None, code="A_CODE"):
    principal = write_intake.principal_record(local_owner_principal(surface="mcp"))
    row = write_intake_kept.keep(root, write_intake_kept.Attempt(
        command=command, arguments=arguments, form="leaf", principal=principal, surface=None,
        scope=write_intake_access.recorded_scope(principal), error_code=code,
        error={"code": code, "message": "it did not land"}, state=state, title=title, ending=True, target=()))
    return row.intake_id


def rows(root):
    with closing(sqlite3.connect(write_intake.store_path(root))) as conn:
        conn.row_factory = sqlite3.Row
        return {row["id"]: dict(row) for row in conn.execute("SELECT * FROM intake")}


def put(root, store, name, document, content=None):
    folder = state_paths.vault_state_dir(root) / store
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    (folder / f"{name}.json").write_text(json.dumps(document))
    if content is not None:
        (folder / f"{name}.bin").write_bytes(content)
    return folder / f"{name}.json"


def removed(root, writer):  # noqa: F811
    settle(root, writer)
    remove(root)
    return work(root, writer)


def test_a_save_that_brings_the_source_again_ends_without_its_text(stored, served, writer):  # noqa: F811
    """Defect: a save that failed before the removal keeps the text, and a retry of it saves the Source again."""
    add = {"title": "Harbour notes", "source_type": "article"}
    carrying = [
        kept(stored, "capture_source", add | {"content": "Another zqwumbat text.", "url": URL.replace("example", "EXAMPLE") + "#part"}, title="zqwtag again"),
        kept(stored, "capture_source", add | {"content": BODY}, state=write_intake_kept.KEPT),
        kept(stored, "edit_memory", {"path": SOURCE.removesuffix(".md"), "why": "zqwreason", "operation": "append",
                                     "content": "zqwdahlia"}),
    ]
    citing = kept(stored, "capture_source", add | {"content": f"My own words about [[{SOURCE}]].", "title": "Mine"})

    assert removed(stored, writer).state == removal.REMOVED

    now = rows(stored)
    for row in carrying:
        assert (now[row]["state"], now[row]["error_code"], now[row]["arguments"]) == (
            write_intake.FAILED, removal.CODE_REMOVED, None), row
        assert not any("zqw" in str(value) for value in now[row].values())
    assert "My own words" in now[citing]["arguments"]
    assert now[citing]["error_code"] == "A_CODE"
    left = holding(stored)
    assert [name for name in left if "intake" in name] == []


def test_a_save_after_the_removal_stays(stored, served, writer):  # noqa: F811
    """Defect: the owner saves the link again later, and the worker of the earlier removal takes that save away."""
    settle(stored, writer)
    remove(stored)
    later = kept(stored, "capture_source", {"content": BODY, "title": "Harbour notes", "source_type": "article", "url": URL})
    work(stored, writer)
    assert rows(stored)[later]["error_code"] == "A_CODE"
    assert "zqwumbat" in rows(stored)[later]["arguments"]


def test_a_save_that_the_removal_refused_is_kept_without_its_text(stored):  # noqa: F811
    """Defect: a save under way at the removal is refused, and its row, newer than the removal, keeps the text."""
    row = kept(stored, "capture_source", {"content": BODY, "title": "Harbour notes", "source_type": "article"},
               code=removal.CODE_REMOVED)
    assert rows(stored)[row]["arguments"] is None


def test_an_applied_save_keeps_its_retry_key_and_loses_an_outcome_that_names_the_source(
    stored, served, writer,  # noqa: F811
):
    """Defect: the outcome of the save that filed the Source still says its title and path."""
    row = kept(stored, "capture_source", {"content": BODY, "title": "Harbour notes", "source_type": "article", "url": URL})
    with closing(sqlite3.connect(write_intake.store_path(stored))) as conn, conn:
        write_intake._add_replay_key(conn)
        conn.execute("UPDATE intake SET state = ?, arguments = NULL, error = NULL, outcome = ?, replay_key = 'a-key' WHERE id = ?",
                     (write_intake.APPLIED, json.dumps({"path": SOURCE, "title": "zqwtag"}), row))
    assert removed(stored, writer).state == removal.REMOVED
    now = rows(stored)[row]
    assert (now["state"], now["replay_key"], now["outcome"]) == (write_intake.APPLIED, "a-key", None)


def test_a_save_that_is_being_applied_keeps_the_removal_open(stored, served, writer):  # noqa: F811
    """Defect: the removal says that nothing is left while a save still holds the text."""
    row = kept(stored, "capture_source", {"content": BODY, "title": "Harbour notes", "source_type": "article"})
    with closing(sqlite3.connect(write_intake.store_path(stored))) as conn, conn:
        conn.execute("UPDATE intake SET state = ? WHERE id = ?", (write_intake.APPLYING, row))
    marker = removed(stored, writer)
    assert marker.state != removal.REMOVED
    assert "being applied" in json.dumps(marker.work)

    with closing(sqlite3.connect(write_intake.store_path(stored))) as conn, conn:
        conn.execute("UPDATE intake SET state = ? WHERE id = ?", (write_intake.QUEUED, row))
    assert work(stored, writer).state == removal.REMOVED
    assert rows(stored)[row]["arguments"] is None


def test_uploads_of_the_removed_file_go_and_others_stay(stored, served, writer):  # noqa: F811
    """Defect: the file was sent once more and waits under its upload, where no index names it."""
    soon = time.time() + held_uploads.HOLD_TTL_SECONDS - 5
    mine = [
        put(stored, held_uploads.STORE_DIRNAME, "a" * 32, {"sha256": SHA, "filename": "zqwtag.pdf", "expires": soon}, PDF),
        put(stored, upload_handoff.STORE_DIRNAME, "b" * 32, {"expected_sha256": f"sha256:{SHA}"}),
        put(stored, upload_handoff._SOURCE_TICKET_STORE, "c" * 32, {"save": {"arguments": {"url": URL}}}),
        put(stored, upload_handoff.STATUS_STORE_DIRNAME, "d" * 32, {"result": {"path": SOURCE}}),
        *(put(stored, store, "e" * 32, {
            "version": 1, "id": "e" * 32, "sha256": SHA, "target": {}, "created": time.time() - 5, "state": "receiving",
        }) for store in (upload_sessions.STORE_DIRNAME, upload_sessions.SOURCE_STORE_DIRNAME)),
    ]
    left = mine[0].with_name("0" * 32 + ".claimed-1")
    left.write_bytes(PDF)
    theirs = [
        put(stored, held_uploads.STORE_DIRNAME, "f" * 32, {"sha256": OTHER, "filename": "x", "expires": soon}, b"another file"),
        put(stored, upload_handoff.STORE_DIRNAME, "1" * 32, {"expected_sha256": OTHER}),
    ]
    marker = removed(stored, writer)
    assert marker.state == removal.REMOVED, marker.work
    assert [path for path in (*mine, mine[0].with_suffix(".bin"), left) if path.exists()] == []
    assert [path for path in theirs if not path.exists()] == []


def test_an_upload_that_is_being_saved_keeps_the_removal_open(stored, served, writer):  # noqa: F811
    """Defect: the step deletes the bytes under a commit that reads them, or says that they are gone."""
    record = {"version": 1, "id": "e" * 32, "sha256": SHA, "target": {}, "created": time.time() - 5}
    path = put(stored, upload_sessions.STORE_DIRNAME, "e" * 32, record | {"state": upload_sessions.COMMITTING})
    marker = removed(stored, writer)
    assert marker.state != removal.REMOVED and path.exists()
    path.write_text(json.dumps(record | {"state": "receiving"}))
    assert work(stored, writer).state == removal.REMOVED
    assert not path.exists()


def job(root, canonical, *, job_id="a" * 32, kind=None, at=None, **more):
    began = dt.datetime.fromtimestamp(at or time.time() - 5, dt.UTC).isoformat().replace("+00:00", "Z")
    record = {"version": link_acquisition.RECORD_VERSION, "id": job_id, "state": link_acquisition._OPEN,
              "created_at": began, "updated_at": began, "expires_at": "2099-01-01T00:00:00Z", "owner": "x",
              "scopes": ["s"], "request": {"canonical": canonical, "title": "zqwtag"}, **more}
    if kind:
        record["kind"] = kind
    link_acquisition._write(root, record)
    return record


def test_a_fetch_of_its_link_goes_once_its_thread_has_ended(stored, served, writer):  # noqa: F811
    """Defect: the fetched page waits in the job's folder, or the job writes there after the removal called it empty."""
    job(stored, URL)
    other = job(stored, "https://example.org/other", job_id="b" * 32)
    link_acquisition._touch_lease(stored, "a" * 32)
    scratch = link_acquisition._scratch(stored, "a" * 32)
    (link_acquisition._staging(stored) / os.path.basename(scratch.name) / "page").write_text("zqwumbat")

    marker = removed(stored, writer)
    folder = link_acquisition._store(stored)
    assert marker.state != removal.REMOVED
    assert not (folder / f"{'a' * 32}.json").exists()

    link_acquisition._drop_lease(stored, "a" * 32)
    assert work(stored, writer).state == removal.REMOVED
    assert not os.path.exists(scratch.name)
    assert [path.name for path in folder.iterdir() if path.name.startswith("a" * 32)] == []
    assert link_acquisition.read_record(stored, "b" * 32) == other
    scratch._finalizer.detach()


def test_a_fetch_that_began_after_the_removal_stays(stored, served, writer):  # noqa: F811
    """Defect: the owner asks for the link again, and the earlier removal deletes the new job."""
    settle(stored, writer)
    remove(stored)
    later = job(stored, URL, at=time.time() + 1)
    work(stored, writer)
    assert link_acquisition.read_record(stored, "a" * 32) == later


def test_a_comments_page_that_no_source_links_yet_goes_with_the_source(
    stored, served, writer, monkeypatch,  # noqa: F811
):
    """Defect: the service stopped between the filing of the comments and their link. Nothing on the Source names them."""
    from test_vault_store_removal import save

    from evermatter.vault_store import removal_set

    page = "Knowledge Base/Evidence/web/discussions/a-video-discussion.json.md"
    save(writer, (page, b"---\ntitle: A video\ntype: evidence\n---\n# A video\n\nzqwumbat comments\n"))
    record = job(stored, URL, job_id=link_comments.record_id(URL), kind=link_acquisition.COMMENTS, page=page)
    with removal.reader(stored) as conn:
        named = removal_set.read(stored, conn, SOURCE)
        assert page in named.confirmed.pages

    # The page stays named after the job's own retention, until a Source links it.
    record |= {"state": link_acquisition._CLOSED, "expires_at": "2020-01-01T00:00:00Z"}
    link_acquisition._write(stored, record)
    link_acquisition._sweep_records(stored)
    assert link_acquisition.read_record(stored, record["id"]) is not None
    monkeypatch.setattr(link_comments, "unlinked_page", lambda *_: False)
    link_acquisition._sweep_records(stored)
    assert link_acquisition.read_record(stored, record["id"]) is None

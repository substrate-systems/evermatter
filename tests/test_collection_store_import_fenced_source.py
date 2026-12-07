"""An import reads the original that an adopted Source page fences (OpenSpec keep-fields-an-import-does-not-name).

Adoption files a JSON, CSV or TSV file as a Markdown Source page that holds the original between two fence lines.
Each case adopts an invented club export through the real adoption, then imports it through `record_memory` as an
agent does, on a real collection store.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
from pathlib import Path

import pytest
from test_collection_store_writer import store as store
from test_governance_egress import write_rule, write_scope

from evermatter import adopt, vault
from evermatter.cli_ops import OpError
from evermatter.collection_store import connection, typed_storage
from evermatter.collection_store.preview import preview_store
from evermatter.governance.egress import LEVEL_FULL, LEVEL_NONE
from evermatter.governance.principal import owner_principal, request_scope
from evermatter.record_memory import record_memory

CID = "5d2a9e14-8c3b-4f7a-a1e6-3b9c0d4e7f28"
OWNER = owner_principal(surface="mcp")
READER = "principal:person-1"  # a connector login that a host grant lets write Records
MAPPING = {"rows": "fixtures[]", "fields": {"fixture_id": "id", "opponent": "opponent", "notes": "notes"}}
# The original holds its own code fence and non-ASCII text, and ends without a line break.
FIXTURES = [
    {"id": 1, "opponent": "Žalgiris Juniors", "notes": "Kit list:\n```\nboots, shin pads\n```"},
    {"id": 2, "opponent": "Café Rovers", "notes": "Meet at 09:30 — bring ````four```` cones"},
    {"id": 3, "opponent": "Øresund Athletic", "notes": "Away"},
]
ORIGINAL = json.dumps({"club": "Riverside", "fixtures": FIXTURES}, ensure_ascii=False, indent=1)


def adopted_export(store):
    """Adopt the export from outside the Knowledge Base, as a person's download folder holds it."""
    original = Path(store.root) / "Downloads/club/fixtures.json"
    original.parent.mkdir(parents=True)
    original.write_bytes(ORIGINAL.encode("utf-8"))
    report = adopt.adopt(store.root, mode="copy-as-sources", selected_paths=["Downloads/club/fixtures.json"],
                         today=dt.date(2026, 11, 2))
    [copied] = report["copy"]["copied_sources"]
    page = Path(store.root) / copied["source_path"]
    assert adopt.text_source_body(page.read_text(encoding="utf-8")) == ORIGINAL
    return copied["source_path"]


def create_fixtures(store):
    store.create_collection(
        "Knowledge Base/Records/Fixtures/_collection.md",
        f"---\ntype: collection\nexomem_id: {CID}\ntitle: Fixtures\nsemantic_profile: records\n"
        "collection_version: 1\nschema_version: 1\nlifecycle: active\nview_mode: summary\nstorage:\n"
        "  strategy: markdown-items\n  source: Items\n  format_version: 1\n"
        "item_schema:\n  natural_key: [fixture_id]\n  fields:\n    fixture_id: {type: integer, required: true}\n"
        "    opponent: {type: string}\n    notes: {type: string}\n---\n",
        why="fixture", scaffold=False,
    )
    for _ in range(16):
        if store.migrate_typed_encoding(CID) == "ready":
            return
    raise AssertionError("typed-v1 cutover did not finish")


def agent(store, handle=None, who=OWNER, **request):
    with request_scope(who), preview_store(store.root, handle or store.handle):
        return record_memory(store.root, action="import", collection=CID, import_request=request)


def run_batches(store, count=None, handle=None):
    from evermatter.collection_store import importer

    with preview_store(store.root, handle or store.handle):
        importer.run_jobs(store.root, **({} if count is None else {"max_batches": count}))


def cite(store, source_path, note):
    """A note that cites the Source adds a back-reference to the page's front matter, which changes its bytes."""
    page = Path(store.root) / source_path
    page.write_text(vault.append_frontmatter_list_item(page.read_text(encoding="utf-8"), "ingested_into",
                                                       f"[[Knowledge Base/Notes/{note}]]"), encoding="utf-8")


def stored(store):
    return sorted((values["fixture_id"], values["opponent"], values["notes"])
                  for _, values in typed_storage.collection_values(store.connection, CID))


def bound_source(store):
    [binding] = store.connection.execute("SELECT binding_json FROM import_jobs WHERE collection_id=?", (CID,))
    return json.loads(binding[0])["source"]


def test_an_adopted_export_imports_from_its_source_page_even_after_a_note_cites_it(store):
    """Before this change the importer parsed the Markdown page as JSON; a job bound to the page also paused at the
    first back-reference, because the page's bytes changed."""
    create_fixtures(store)
    source = adopted_export(store)

    preview = agent(store, mode="preview", source_ref=source, format="json-document", mapping=MAPPING)
    assert preview["mapping"]["findings"] == [] and preview["rows"]["sampled"] == 3
    cite(store, source, "season-plan")
    job = agent(store, mode="start", source_ref=source, format="json-document", mapping=MAPPING)
    run_batches(store)
    done = agent(store, mode="status", continuation=job["continuation"])

    assert (done["state"], done["rows"]["imported"]) == ("complete", 3)
    assert stored(store) == sorted((row["id"], row["opponent"], row["notes"]) for row in FIXTURES)
    original = ORIGINAL.encode("utf-8")
    assert (bound_source(store)["sha256"], bound_source(store)["bytes"]) == (
        hashlib.sha256(original).hexdigest(), len(original))


def test_a_back_reference_and_a_restart_between_batches_do_not_pause_the_job(store, monkeypatch):
    """A job bound to the page's own bytes lost its source when a note cited the page mid-import: a restarted host
    proves the bound digest afresh, and a policy with scopes releases a page by the digest of its current bytes."""
    from evermatter.collection_store import importer

    monkeypatch.setattr(importer, "MAX_BATCH_ROWS", 1)
    write_scope(store.root, paths="Sources/**")
    create_fixtures(store)
    source = adopted_export(store)
    job = agent(store, mode="start", source_ref=source, format="json-document", mapping=MAPPING)
    run_batches(store, 1)
    cite(store, source, "away-days")
    path = store.handle.path
    store.handle.close()
    with connection.open_writer(path, lease_check=lambda: True) as restarted:
        run_batches(store, handle=restarted)
        done = agent(store, restarted, mode="status", continuation=job["continuation"])

    assert (done["state"], done["rows"]["imported"]) == ("complete", 3)


def test_an_edited_original_pauses_the_job_before_it_writes_the_edit(store, monkeypatch):
    """A job that read the page's fence without checking it against the bound digest would import an edit."""
    from evermatter.collection_store import importer

    monkeypatch.setattr(importer, "MAX_BATCH_ROWS", 1)
    create_fixtures(store)
    source = adopted_export(store)
    job = agent(store, mode="start", source_ref=source, format="json-document", mapping=MAPPING)
    run_batches(store, 1)
    page = Path(store.root) / source
    page.write_text(page.read_text(encoding="utf-8").replace("Café Rovers", "Cafe Rovers"), encoding="utf-8")
    run_batches(store)

    done = agent(store, mode="status", continuation=job["continuation"])
    assert (done["state"], done["reason"], done["rows"]["imported"]) == ("partial", "authority_lost", 1)
    assert [row[1] for row in stored(store)] == ["Žalgiris Juniors"]



def test_a_login_that_may_read_the_page_runs_the_job_and_loses_it_when_the_page_stops_being_shared(
        store, tmp_path, monkeypatch):
    """A job that proved release with the original's digest lost every check under a policy with scopes, which
    releases a Markdown page only by the digest of its current bytes: start answered source-not-found, and status,
    continue and cancel job-not-found, to a login that may read the page. Each check proves the page as it is now,
    so the same login is refused while the page is not shared with it, and the job pauses between two batches."""
    from test_collection_store_importer import _granted_import_client

    from evermatter.collection_store import importer

    monkeypatch.setattr(importer, "MAX_BATCH_ROWS", 1)
    create_fixtures(store)
    write_scope(store.root, paths="Sources/**")
    write_rule(store.root, ceiling=LEVEL_FULL, audience=READER)
    login = _granted_import_client(store, tmp_path, monkeypatch, audience=READER)[0]
    source = adopted_export(store)

    def refused(**request):
        with pytest.raises(OpError) as error:
            agent(store, who=login, **request)
        return error.value.code

    # A login other than the owner's declares how it classifies each source path it imports.
    covered = {**MAPPING, "coverage": {path: {"classification": None} for path in ("id", "opponent", "notes")}}
    begin = {"mode": "start", "source_ref": source, "format": "json-document", "mapping": covered}
    job = agent(store, who=login, **begin)
    run_batches(store, 1)
    cite(store, source, "away-days")
    assert agent(store, who=login, mode="status", continuation=job["continuation"])["state"] == "running"

    write_rule(store.root, ceiling=LEVEL_NONE, audience=READER)
    run_batches(store, 1)
    assert refused(**begin) == "IMPORT_SOURCE_NOT_FOUND"
    assert {mode: refused(mode=mode, continuation=job["continuation"]) for mode in ("status", "start", "cancel")} == (
        dict.fromkeys(("status", "start", "cancel"), "IMPORT_JOB_NOT_FOUND"))
    write_rule(store.root, ceiling=LEVEL_FULL, audience=READER)
    paused = agent(store, who=login, mode="status", continuation=job["continuation"])
    assert (paused["state"], paused["reason"], paused["rows"]["imported"]) == ("partial", "authority_lost", 1)
    assert agent(store, who=login, mode="start", continuation=job["continuation"])["state"] == "running"
    run_batches(store, 1)
    cancelled = agent(store, who=login, mode="cancel", continuation=job["continuation"])

    assert (cancelled["state"], cancelled["reason"], cancelled["rows"]["imported"]) == ("partial", "cancelled", 2)
    assert [row[1] for row in stored(store)] == ["Žalgiris Juniors", "Café Rovers"]

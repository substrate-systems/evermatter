"""A generated page is proved, edited and recognised under either name of its view stamp (design D8, release one).

`renamed` leaves the store as a later release does: the page and its recorded digest carry the new name, and
everything else in them is the same. Each case then asks for what a page under today's name gets.
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys

import pytest
from test_collection_store_edit_back import HELD, SETTLED, appended, holds, passes, txns
from test_collection_store_edit_back import views_released as views_released
from test_collection_store_governance import _external
from test_collection_store_summary import summary_text
from test_collection_store_writer import CID, KEY, create, manifest_path, manifest_text
from test_collection_store_writer import store as store

from evermatter import record_formats
from evermatter import structured_collections as collections
from evermatter.collection_store import views
from evermatter.domain_packs import format as pack_format
from evermatter.governance.principal import request_scope

OLD, NEW = "exomem_view", "evermatter_view"
NAMES = pytest.mark.parametrize("name", [OLD, NEW])
SAVED_VIEW = "views:\n  recent:\n    query:\n      columns: [title]\nlifecycle: active\n"


def renamed(store, path, name):
    """The page at `path` as the release that writes `name` left it."""
    store.reconcile_views()  # confirms the installed page, so that one digest is recorded for it
    file = store.root / path
    before = file.read_bytes()
    raw = before.replace(f"\n{OLD}:".encode(), f"\n{name}:".encode(), 1)
    assert name == OLD or raw != before
    file.write_bytes(raw)
    digests = [hashlib.sha256(text).hexdigest() for text in (before, raw)]
    changed = store.connection.execute(
        "UPDATE projection_state SET published_sha256=?2,install_json=replace(install_json,?1,?2) "
        "WHERE path=?3 AND state IN ('current','held') AND published_sha256=?1", (*digests, path))
    assert changed.rowcount == 1
    return file, raw


def level(store, path, content):
    """The release level that a recipient gets for these bytes of the page."""
    with request_scope(_external()), store.read_snapshot():
        return store._operation.projection_decision(
            path, content=content, manifest_for=lambda cid: store._projection_manifest(cid)).level


def published(store, kind):
    """The path of a published page of `kind`."""
    if kind in {"summary", "saved view"}:
        text = summary_text(manifest_text().replace("lifecycle: active\n", SAVED_VIEW))
        store.create_collection(manifest_path(), text, why="create", scaffold=False)
        store.append_record(CID, item={"title": "One"}, item_key=KEY, why="observe")
        store.reconcile_views()
        store.reconcile_views()
        pages = [path for (path,) in store.connection.execute(
            "SELECT path FROM projection_state WHERE kind='summary' ORDER BY path")]
        return next(path for path in pages if path.endswith("_summary.md") == (kind == "summary"))
    receipt, file = appended(store, count=1)
    if kind == "manifest":
        return manifest_path()
    if kind == "item":
        return receipt["affected_paths"][0]
    file.write_bytes(file.read_bytes().replace(b"count: 1", b"count: broken"))
    passes(store, 0.0, SETTLED, HELD + SETTLED)
    store.reconcile_views()
    [(path,)] = store.connection.execute("SELECT view_path FROM held_candidates").fetchall()
    return path


@NAMES
@pytest.mark.parametrize("kind", ["item", "manifest", "summary", "saved view", "held"])
def test_a_current_page_is_proved_and_a_changed_one_is_not(store, kind, name):
    path = published(store, kind)
    before = (store.root / path).read_bytes()
    today = level(store, path, before)
    _, raw = renamed(store, path, name)

    assert proved(store, path, raw)
    assert level(store, path, raw) == today
    for changed in (raw + b"x", re.sub(rb"\bv: (\d+)", rb"v: 9\1", raw, count=1)):
        assert changed != raw
        assert not proved(store, path, changed) and level(store, path, changed) == 0


def proved(store, path, content):
    cursor = store.connection.execute("SELECT * FROM projection_state WHERE path=?", (path,))
    projection = dict(zip((column[0] for column in cursor.description), cursor.fetchone(), strict=True))
    with store.read_snapshot():
        return store._operation._bytes_are_current_render(
            projection, store._projection_manifest(CID), content, hashlib.sha256(content).digest())


def test_a_page_with_both_names_is_not_the_current_render(store):
    path = published(store, "item")
    raw = (store.root / path).read_bytes()
    [line] = [part for part in raw.split(b"\n") if part.startswith(OLD.encode())]

    assert proved(store, path, raw)
    assert not proved(store, path, raw.replace(line, line + b"\n" + line.replace(OLD.encode(), NEW.encode())))


@NAMES
def test_a_page_of_an_earlier_store_instance_stays_proved(store, name):
    path = published(store, "item")
    _, raw = renamed(store, path, name)

    lineage = json.loads(store.connection.execute("SELECT value FROM store_meta WHERE key='lineage'").fetchone()[0])
    later = "00000000-0000-4000-8000-000000000002"
    store.connection.execute("UPDATE store_meta SET value=? WHERE key='lineage'",
                             (json.dumps([*lineage, {**lineage[-1], "instance_id": later}]),))
    store.connection.execute("UPDATE store_meta SET value=? WHERE key='instance_id'", (later,))

    assert views.store_identity(store.connection)["instance_id"] == later
    assert proved(store, path, raw)


@NAMES
def test_a_hand_edit_is_applied_and_the_stamp_never_becomes_a_value(store, name):
    path = published(store, "item")
    file, raw = renamed(store, path, name)
    file.write_bytes(raw.replace(b"title: One", b"title: Edited"))

    passes(store, 0.0, SETTLED)

    assert len(txns(store, "view_edit")) == 1 and holds(store) == []
    assert store.connection.execute("SELECT row_version,values_json FROM items").fetchone() == (
        2, '{"count":1,"title":"Edited"}')


@NAMES
def test_a_hand_edit_of_a_manifest_is_applied_without_the_stamp(store, name):
    path = published(store, "manifest")
    file, raw = renamed(store, path, name)
    file.write_bytes(raw.replace(b"title: Work", b"title: Revised work"))

    passes(store, 0.0, SETTLED)

    [(version, text)] = store.connection.execute(
        "SELECT manifest_version,manifest_text FROM collection_manifests ORDER BY manifest_version DESC LIMIT 1").fetchall()
    assert version == 2 and "title: Revised work" in text and OLD not in text and NEW not in text


@NAMES
def test_an_edit_of_an_older_version_is_held_as_a_conflict(store, name):
    path = published(store, "item")
    file, raw = renamed(store, path, name)
    container, _ = store.current_guards(CID)
    row = store._item(CID, KEY)
    store.update_record(CID, item_key=KEY, changes={"count": 2}, why="correct",
                        expected_container_hash=container, expected_item_version=store._version(row))
    store.reconcile_views()
    edited = raw.replace(b"title: One", b"title: Late")
    file.write_bytes(edited)

    passes(store, 0.0, SETTLED, HELD + SETTLED)

    assert [(code, held) for _, code, held in holds(store)] == [("VIEW_CONFLICT", edited)]


@NAMES
def test_a_renamed_file_is_a_move_and_not_a_correction(store, name):
    path = published(store, "item")
    file, raw = renamed(store, path, name)
    destination = file.with_name("Manual.md")
    file.rename(destination)

    passes(store, 0.0, SETTLED)

    assert destination.read_bytes() == raw and holds(store) == []
    assert store.connection.execute("SELECT view_path,row_version FROM items").fetchone() == (
        destination.relative_to(store.root).as_posix(), 1)


@NAMES
def test_an_update_replaces_the_page_and_keeps_its_governance(store, name):
    """The update proves the recorded digest again, to carry the policy that the page was released under."""
    path = published(store, "item")
    file, _ = renamed(store, path, name)
    store.connection.execute("UPDATE projection_state SET install_json=NULL WHERE path=?", (path,))

    with store._mutation():
        previous = store._publication.capture_previous(path)
    assert [context["sha256"] for context in previous["source_contexts"]] == [hashlib.sha256(file.read_bytes()).hexdigest()]


@NAMES
def test_a_current_page_found_during_an_adoption_is_not_held(store, name):
    """An adopted file whose first render is not confirmed holds every other input as a conflict."""
    path = published(store, "item")
    _, raw = renamed(store, path, name)
    store.connection.execute("UPDATE projection_state SET install_json=? WHERE path=?", (
        json.dumps({"token": "a" * 32, "source_pairs": [], "unresolved_target_provenance": True}), path))

    with store._mutation():
        store._register_view_input(store._publication.previous(path), raw, "a" * 32, "offline")

    assert holds(store) == []


@NAMES
def test_a_presentation_that_is_current_is_not_refreshed(store, name):
    text = manifest_text().removesuffix("---\n") + (
        "item_presentation:\n  version: 1\n  title: title\n  summary: [count]\n---\n")
    store.create_collection(manifest_path(), text, why="create", scaffold=False)
    first = store.append_record(CID, item={"title": "One"}, item_key=KEY, why="capture")
    store.reconcile_views()
    store.reconcile_views()
    renamed(store, first["affected_paths"][0], name)

    with pytest.raises(collections.CollectionError) as refused:
        store.update_record(CID, item_key=KEY, changes={}, refresh_presentation=True, why="refresh",
                            expected_container_hash=first["after_container_hash"],
                            expected_item_version=first["after_item_hash"])
    assert refused.value.code == "NOOP_RECORD_PRESENTATION"


@NAMES
def test_both_names_are_reserved(store, name):
    create(store)
    with pytest.raises(collections.CollectionError, match="RESERVED_RECORD_FIELD"):
        store.append_record(CID, item={"title": "One", name: "authored"}, item_key=KEY, why="capture")
    assert name in pack_format.SYSTEM_KEYS


@NAMES
def test_a_copied_page_is_recognised_as_record_text(name):
    assert record_formats.record_text({name: {"v": 1}}, b"").stamped
    assert name.encode() in record_formats.RECORD_TEXT_SIGNS


@NAMES
def test_a_manifest_that_was_sent_back_with_its_stamp_renders_one_stamp(name):
    """An agent reads a manifest page and sends the whole text back with one change."""
    stamp = {"s": "s", "i": "i", "v": 2, "h": "h"}
    sent = manifest_text().replace("lifecycle: active\n", f"lifecycle: active\n{OLD}: old\n{NEW}: old\n")

    view = views.manifest_view(sent, stamp, name)

    assert view.count("_view:") == 1 and f"\n{name}:" in view


@pytest.mark.parametrize(
    "module",
    ["evermatter.collection_store.summary", "evermatter.collection_store.aliases",
     "evermatter.collection_store.views", "evermatter.record_formats"],
)
def test_the_module_imports_when_it_is_the_first_one(module):
    # These modules reach each other through audit, so a name read at import time breaks one start order.
    result = subprocess.run([sys.executable, "-c", f"import {module}"], capture_output=True, text=True)

    assert result.returncode == 0, result.stderr[-2000:]

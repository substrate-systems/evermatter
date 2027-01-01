"""Differential replay through the offline CLI and public tool dispatcher.

Run this module with scripts/test_change.py. Set EVERMATTER_VAULT_PARITY_SEEDS
to expand the deterministic seed range beyond the default CI sample.
"""

import csv
import json
import os
import random
import re
import shutil
import sqlite3
import unicodedata
import zipfile
from contextlib import closing, contextmanager

import pytest
from conftest import initialize_vault_state_offline
from test_collection_store_export import preview_id, run_export
from test_collection_store_migration import OPERATOR, start_service, stop_writer
from test_collection_store_s1_gate import _until
from test_collection_store_wire import _query_parity_projection
from test_collection_store_writer import KEY, OTHER, manifest_path, manifest_text
from test_context_catalogue import _built as build_catalogue
from test_managed_collections_migration import OPERATOR_SECRET, loopback_coordinator
from test_vault_store_default_migration import _lease_environment, _recording_backup
from test_vault_store_drained_export import context as export_context
from test_vault_store_migration import build_indexes, rollback_apply
from test_vault_store_read_surface import answer, comparable

from evermatter import __main__ as cli
from evermatter import (
    commands,
    find,
    freshness,
    graph_sync,
    lexstore,
    record_formats,
    row_name_index,
    vault,
    vault_portability,
)
from evermatter import structured_collections as collections
from evermatter.collection_store import authority, connection
from evermatter.governance.principal import library_scope
from evermatter.init import init_vault
from evermatter.vault_store import importer, mode

NOTES = "Knowledge Base/Notes/Parity"
ANCHOR = f"{NOTES}/Anchor.md"
PEER = f"{NOTES}/nested/Peer.md"
NEW = f"{NOTES}/Draft.md"
MOVED = f"{NOTES}/nested/Edited.md"
COLLECTION = manifest_path()
ITEM = COLLECTION.replace("_collection.md", "Items/Seed.md")
TOOLS = {command.name: command for command in (*commands.COMMANDS, *commands.PRODUCT_COMMANDS)}


def generate(seed):
    rng = random.Random(seed)
    word = rng.choice(("ceramic", "basalt", "granite", "quartz"))
    accent = "Café"
    nested_accent = unicodedata.normalize("NFD", accent) if seed % 2 else accent
    pages = {
        ANCHOR: (
            '---\ntype: note\ntitle: Shared\nextra: ["2024-01-02", "007"]\n---\n'
            f"# Anchor\n\n{word} [[Peer#Section]] [[Peer#^sample]] [[Missing]]\n\n"
            "## Relations\n\n- supports [[Peer]]\n"
        ),
        PEER: f"---\ntype: note\ntitle: Shared\n---\n# Peer\n\n## Section\n\n{word} ^sample\n\n"
              "## Relations\n\n- contradicts [[Anchor]]\n",
        f"{NOTES}/{accent}.md": f"# Composed\n\n{word}\n",
        f"{NOTES}/nested/{nested_accent}.md": f"# Nested\n\n{word}",
        f"{NOTES}/Case.md": "# Upper\n",
        f"{NOTES}/nested/case.md": "# Lower\n",
        f"{NOTES}/{'long-' * rng.randint(36, 45)}.md": "# Long\n",
        f"{NOTES}/Moon 🌙.md": "# Moon\n",
        f"{NOTES}/Empty.md": "",
    }
    names = list(pages)
    rng.shuffle(names)
    crlf = rng.choice((ANCHOR, PEER))
    bodies = {name: pages[name].replace("\n", "\r\n" if name == crlf else "\n").encode() for name in names}
    return word, {**bodies, f"{NOTES}/nested/sample.bin": b"\x00\xff\n"}


def write_files(root, files):
    for name, body in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)


def seed_collection(root):
    path = root / COLLECTION
    path.parent.mkdir(parents=True)
    path.write_text(manifest_text().replace(
        "    count: {type: integer}\n",
        "    count: {type: integer}\n    related: {type: link, link_kind: memory}\n",
    ), encoding="utf-8")
    manifest = collections.load_manifest(root, path)
    values = {"title": "Seed"}
    if (root / ANCHOR).is_file():
        values["related"] = "[[Anchor]]"
    write_files(root, {ITEM: record_formats.render_markdown_item(manifest, values, KEY, "\n").encode()})


@pytest.fixture
def pair(tmp_path, monkeypatch, capsys):
    with loopback_coordinator(tmp_path) as url, library_scope():
        for key, value in _lease_environment(tmp_path, url).items():
            monkeypatch.setenv(key, value)
        monkeypatch.setenv(OPERATOR, OPERATOR_SECRET)
        backups = []
        _recording_backup(monkeypatch, backups)  # The untouched original is the fixture's safety copy.
        monkeypatch.setattr("evermatter.records._capture_sweep_carrier", lambda *a, **kw: None)
        monkeypatch.setattr("evermatter.records._due_state_carrier", lambda *a, **kw: None)

        def prepare(files, *, collection=True, collision=False):
            original = tmp_path / "original"
            init_vault(original)
            write_files(original, files)
            if collection:
                seed_collection(original)
            roots = (tmp_path / "files", tmp_path / "vault")
            for root in roots:
                shutil.copytree(original, root)
                initialize_vault_state_offline(root, source="parity setup")
                if not collision:
                    build_indexes(root)
            capsys.readouterr()
            code = cli.main(["maintain", "--vault", str(roots[1]), "--migrate-state",
                             "--offline", "--migrate-store-default", "--json"])
            report = capsys.readouterr()
            assert backups == [("backup", roots[1])]
            if collision:
                assert code == 1 and "CASE_COLLISION:" in json.loads(report.out)["error"]["message"], report
                assert all(mode.state(root) == mode.FILE_MODE for root in roots)
                return original, roots
            assert code == 0, report
            assert mode.state(roots[0]) == mode.FILE_MODE
            assert mode.state(roots[1]) == mode.STORE_MODE
            assert json.loads(report.out)["data"]["vault_store"]["collection_store"][
                "collections_migrated"
            ] == 1 + int(collection) + sum(name.endswith("/_collection.md") for name in files), report  # and its first list
            return original, roots

        try:
            yield prepare
        finally:
            stop_writer()


def call(root, name, **kwargs):
    return answer(TOOLS[name], root, kwargs, None)


def exported(root, output):
    try:
        result = vault_portability.export_quiesced_vault(root, output, context=export_context())
    except vault_portability.PortabilityError as error:
        return {"refusal": error.code, "reason": str(error)}
    with zipfile.ZipFile(result.archive_path) as archive:
        return {name: archive.read(name) for name in archive.namelist()
                if name.startswith(NOTES + "/")}


def warm_files(root):
    # Give the bounded file-mode link and path-mention readers the same readiness
    # a service has after its scan, rather than comparing a cold walk to SQL.
    for scope, paths in (("vault", vault.walk_vault_md(root)), ("kb", find._walk_md(vault.kb_root(root)))):
        freshness.seed(root, scope, ((str(path), freshness.stat_signature(path)) for path in paths))
    assert lexstore.ensure_fresh(root)
    assert vault.prime_inbound_index(root, eager=True)


def recall(root, word):
    """A recall after the pass that the service's background thread makes over the row names of a store. This test runs
    no service, and without that pass a reply from the store says that it did not check every name."""
    if mode.store_mode_active(root):
        row_name_index.run_pass(root)
    return call(root, "activate_context", turn=word)


def settle_views(root, moved=None):
    """Wait until the store has written its row pages, then read the folder as the service's file watcher does. The page
    of a ``moved`` row is queued a moment after the service starts, so the queue alone does not show it."""
    def written():
        if moved is not None:
            try:
                if "exomem_view:" not in (root / moved).read_text(encoding="utf-8"):
                    return False
            except FileNotFoundError:  # between the two renames that put a new page in place
                return False
        with closing(sqlite3.connect(f"file:{connection.store_path(root)}?mode=ro", uri=True)) as store:
            return store.execute("SELECT 1 FROM projection_state WHERE state='pending' LIMIT 1").fetchone() is None

    _until(written, seconds=60)
    importer.Importer(root).sweep()


@contextmanager
def serve(root, monkeypatch):
    with monkeypatch.context() as environment:
        environment.setenv("EVERMATTER_VAULT_PATH", str(root))
        stored = mode.store_mode_active(root)
        service = start_service(root) if stored else None
        if not stored:
            for key in os.environ.copy():
                if key.startswith("EVERMATTER_WRITER_LEASE_"):
                    environment.delenv(key)
            warm_files(root)
        try:
            yield stored
        finally:
            graph_sync.await_active_rebuild(root)
            if service is None:
                stop_writer()
            else:
                service.stop()


def query(root, collection=COLLECTION):
    return call(root, "record_memory", action="query", collection=collection, sort_by="title")


def history(root):
    return call(root, "record_memory", action="history", collection=COLLECTION, item_key=KEY)


def update(root, collection=COLLECTION):
    reply = query(root, collection)
    assert "rows" in reply, reply
    row = next(row for row in reply["rows"] if row["record_id"] == KEY)
    result = call(root, "record_memory", action="update", collection=collection, item_key=KEY,
                  changes={"count": 7}, expected_item_version=row["item_version"],
                  expected_container_hash=reply["snapshot"], why="Complete row")
    assert result.get("outcome") == "committed", result
    return result


def observe(root, word, files):
    responses = {f"get {path}": call(root, "get", path=path, include_raw=True, include_history=path == MOVED)
                 for path in files if path.endswith(".md")}
    responses.update(
        title=call(root, "read_memory", path="Shared"),
        search=call(root, "search", query=word),
        recall=recall(root, word),
        folder=call(root, "list_directory", path=NOTES, recursive=True),
        records=query(root),
        csv=call(root, "record_memory", action="query", collection=COLLECTION, sort_by="title",
                 columns=["title", "count", "related"], output_format="csv"),
        history=history(root),
        links=call(root, "get", path=ANCHOR, links=True),
        inbound=call(root, "list_inbound_links", target=ANCHOR),
    )
    for reply in (responses["links"]["links"], responses["inbound"]):
        reply["inbound"] = lines_checked(root, reply["inbound"])
    return responses


def lines_checked(root, links):
    """Check the row page's line numbers against the page itself: the store adds a version line to a page it writes."""
    for link in links or ():
        if link["path"] == ITEM:
            line = link.pop("line_number")
            assert (root / ITEM).read_text(encoding="utf-8").splitlines()[line - 1] == link["context"]
    return links


def mutations(root, *, stored):
    results = {}
    results["create"] = call(root, "create_file", path=NEW, content="# Draft\n\nceramic\n")
    results["edit"] = call(root, "edit", path=NEW, old_string="ceramic", new_string="quartz", why="Revise draft")
    if not stored:
        warm_files(root)
    results["rename"] = call(root, "move_file", old_path=NEW, new_path=MOVED)
    results["delete"] = call(root, "delete", path=MOVED, confirm=True)
    trash = call(root, "list_trash")
    assert trash["entries"], (root.name, results, trash)
    [entry] = [entry for entry in trash["entries"] if entry["original_path"] == MOVED]
    results["restore"] = call(root, "recover_from_trash", trash_path=entry["trash_path"])
    results["append"] = call(root, "record_memory", action="append", collection=COLLECTION,
                             item_key=OTHER, item={"title": "Added"}, why="Add row")
    results["update"] = update(root)
    assert all("refusal" not in reply for reply in results.values()), results
    assert {results[action]["outcome"] for action in ("append", "update")} == {"committed"}
    return results


def csv_cells(rendered):
    return csv.DictReader(line for line in rendered.splitlines() if not line.startswith("# "))


def normalized(name, reply):
    if name in {"records", "csv"}:
        # Reuse the wire oracle, but compare the source names and rendered
        # values too. Versions are opaque guards; timestamps date the query.
        result = _query_parity_projection(reply)
        result["sources"] = [source["path"] for source in reply["source_versions"]]
        if name == "csv":
            cells = csv_cells(reply["rendered"])
            columns = [field for field in cells.fieldnames if field not in {"item_version", "id"}]
            result["rendered"] = (columns, [[row[field] for field in columns] for row in cells])
        else:
            rendered = json.loads(reply["rendered"])
            result["rendered"] = _query_parity_projection(rendered)
            result["rendered"]["sources"] = sorted(rendered["source_hashes"])
        return result

    result = comparable(reply, inbound_links=name in {"links", "inbound"})
    if name == "recall":
        # Map generations and identity bind the continuity token to this cut.
        for block, keys in (
            ("continuity", ("identity", "map_generation")),
            ("generation", ("map_generation",)),
            ("map", ("generation",)),
            ("task_context", ("generation",)),
        ):
            for key in keys:
                result.get(block, {}).pop(key, None)
        # The agenda is intentionally store-only. Its prose counts towards
        # the budget, so compare the bound and the remaining packet.
        assert result["budget"]["used_chars"] <= result["budget"]["limit_chars"]
        del result["budget"]["used_chars"]
        if result.pop("agenda", None):
            result["user_summary"] = re.sub(
                r" Agenda for .*?(?= \(personal Evermatter\)$)", "", result["user_summary"],
            )
    if name == f"get {MOVED}":
        result.pop("mtime", None)  # independently written page
        for event in result.get("history", ()):
            event["summary"] = re.sub(r"(/_trash/\d{4}-\d{2}-\d{2}/)\d{6}-", r"\1<time>-", event["summary"])
    if name == "history":
        for revision in result["revisions"]:
            # Replay time, generated version/audit ids and backend-specific
            # guards. Keep previous values, body and business keys.
            for field in ("version", "at", "transition_id", "before_item_hash", "after_item_hash",
                          "effective_at", "effective_basis", "placements", "past_values", "corrects", "replaced_by"):
                revision.pop(field, None)
    if name in {"append", "update"}:
        for field in ("id", "after_item_hash", "after_container_hash", "timeline"):
            result.pop(field, None)
        if name == "append":
            # "A files-only vault reports that no lookup ran".
            warnings = result.get("warnings", [])
            if len(warnings) == 1 and warnings[0].startswith("RELATED_PAGES_UNAVAILABLE:"):
                del result["warnings"]
    return result


def compare(name, files, store):
    left, right = (normalized(name, reply) for reply in (files, store))
    if name == "history":
        # By design the store does not record the surface: see the focused test below.
        for before, after in zip(left["revisions"], right["revisions"]):
            if (before["actor"], after["actor"]) == ({"audience": "owner", "surface": "library"}, {"audience": "owner"}):
                before["actor"] = after["actor"]
    # The strict focused tests below own these two differences.
    if name == "recall":
        for item in left["map"]["items"]:
            if item.get("path") == COLLECTION and item.get("state", {}).get("statement") in {"title: Seed", "title: Added"}:
                peer = next(entry for entry in right["map"]["items"] if entry.get("path") == COLLECTION)
                if "state" not in peer:
                    del item["state"]
    if name == "update" and (left["paths"], right["paths"]) == ([ITEM], []):
        left["paths"] = []
    assert left == right, name


SEED_COUNT = int(os.environ.get("EVERMATTER_VAULT_PARITY_SEEDS", "3"))
if SEED_COUNT < 1:
    raise ValueError("Set EVERMATTER_VAULT_PARITY_SEEDS to a positive integer.")


@pytest.mark.timeout(240)  # Two whole vaults, a move, a rollback and an export.
@pytest.mark.parametrize("seed", range(SEED_COUNT))
def test_generated_vault_has_the_same_answers(seed, pair, tmp_path, capsys, monkeypatch):
    word, files = generate(seed)
    original, roots = pair(files)
    before, changed, after = [], [], []
    for root in roots:
        export = exported(root, tmp_path / f"before-{root.name}")
        with serve(root, monkeypatch) as stored:
            if stored:
                settle_views(root, moved=ITEM)
            before.append(observe(root, word, files))
            changed.append(mutations(root, stored=stored))
            if stored:
                settle_views(root)
            else:
                build_indexes(root)
                warm_files(root)
            after.append(observe(root, word, (*files, MOVED)))
        before[-1]["export"] = export
        after[-1]["export"] = exported(root, tmp_path / f"after-{root.name}")
    code = rollback_apply(roots[1], tmp_path / "rollback")
    report = capsys.readouterr()
    assert code == 0, report
    assert mode.state(roots[1]) == mode.FILE_MODE
    assert {path: (roots[1] / path).read_bytes() for path in files} == {
        path: (original / path).read_bytes() for path in files
    }
    plan = preview_id(roots[1], capsys)
    code = run_export(roots[1], "--plan-id", plan, "--why", "Return records to files", operator=False)
    report = capsys.readouterr()
    assert code == 0 and json.loads(report.out)["status"] == "exported", report
    assert authority.read_marker(roots[1]) is None
    compare("records", after[0]["records"], query(roots[1]))
    for phase in (before, changed, after):
        files_answer, store_answer = phase
        assert files_answer.keys() == store_answer.keys()
        for name in files_answer:
            compare(name, files_answer[name], store_answer[name])
    for phase in (before, after):
        for reply in phase:
            assert len(reply["records"]["rows"]) == (1 if phase is before else 2)
            [seed_row] = [row for row in csv_cells(reply["csv"]["rendered"]) if row["title"] == "Seed"]
            assert seed_row["count"] == ("" if phase is before else "7")
            assert seed_row["related"] == "[[Anchor]]"
            assert all("refusal" not in value for name, value in reply.items() if name not in {"title", "export"})
            assert len(reply["search"]["results"]) >= 2
            assert "AMBIGUOUS_REFERENCE" in reply["title"]["reason"]
            archive = reply["export"]
            if seed % 2:  # These vaults hold one name whose accent is stored decomposed.
                assert archive["refusal"] == "UNSAFE_SOURCE_PATH", archive
            else:
                assert {name: archive[name] for name in files} == files
    assert (roots[1] / MOVED).read_bytes() == (roots[0] / MOVED).read_bytes()


class KnownParityGap(AssertionError):
    """Only the witnessed pair of answers counts as this expected failure."""


@pytest.mark.parametrize("names", [
    pytest.param(("Case", "case"), id="case"),
    pytest.param(("Café", unicodedata.normalize("NFD", "Café")), id="nfc"),
])
def test_portable_sibling_collision_stays_in_files(names, pair, tmp_path):
    files = {f"{NOTES}/{name}.md": b"# Sample\n" for name in names}
    _, roots = pair(files, collection=False, collision=True)
    replies = [exported(root, tmp_path / f"export-{root.name}") for root in roots]
    for root, reply in zip(roots, replies):
        assert not any(path in reply["reason"] for path in files)
        assert {path: (root / path).read_bytes() for path in files} == files
    assert [reply["refusal"] for reply in replies] == ["CASE_COLLISION"] * 2


def test_a_decomposed_name_stops_neither_the_move_nor_the_way_back(pair, tmp_path, capsys, monkeypatch):
    """An export refuses a name whose accent is stored decomposed. The move and the way back keep each spelling,
    also of a page and a row that the store wrote again meanwhile."""
    def names(root):
        return {path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_file()}

    name = unicodedata.normalize("NFD", "Café")
    page, binary = f"{NOTES}/{name}/{name}.md", f"{NOTES}/{name}/{name}.bin"
    source, item = (f"Knowledge Base/Records/{name}/{file}" for file in ("_collection.md", f"Items/{name}.md"))
    manifest = collections.parse_manifest_bytes(tmp_path, source, manifest_text().encode())
    files = {
        page: b"# Sample\n\nceramic\n", binary: b"\x00\xff\n", source: manifest_text().encode(),
        item: record_formats.render_markdown_item(manifest, {"title": "Seed"}, KEY, "\n").encode(),
    }
    original, (_, root) = pair(files, collection=False)
    assert files.keys() <= names(original)
    with serve(root, monkeypatch) as stored:
        assert stored
        edited = call(root, "edit", path=page, old_string="ceramic", new_string="quartz", why="Revise page")
        assert "refusal" not in edited, edited
        update(root, source)
        settle_views(root)

    code = rollback_apply(root, tmp_path / "rollback")
    report = capsys.readouterr()
    assert code == 0, report
    code = run_export(root, "--plan-id", preview_id(root, capsys), "--why", "Return records to files", operator=False)
    report = capsys.readouterr()
    assert code == 0 and json.loads(report.out)["status"] == "exported", report

    assert mode.state(root) == mode.FILE_MODE and authority.read_marker(root) is None
    assert files.keys() <= names(root)
    assert vault_portability.case_twins(names(root)) == [], "a name was written again in another spelling"
    assert b"quartz" in (root / page).read_bytes() and (root / binary).read_bytes() == files[binary]
    [row] = query(root, source)["rows"]
    assert (row["record_id"], row["title"], row["count"]) == (KEY, "Seed", 7)


def minimal_answers(pair, monkeypatch, probe, files=None):
    _, roots = pair(files or {})
    answers = []
    for root in roots:
        with serve(root, monkeypatch) as stored:
            answers.append(probe(root, stored))
    return answers


def require_parity(answers, files, store):
    if answers == [files, store]:
        raise KnownParityGap(answers)
    assert answers[0] == answers[1]


def test_migration_preserves_history_status(pair, monkeypatch):
    def probe(root, _):
        before = history(root)["status"]
        update(root)
        return before, history(root)["status"]

    assert minimal_answers(pair, monkeypatch, probe) == [("unverified", "complete")] * 2


@pytest.mark.xfail(strict=True, raises=KnownParityGap,
                   reason="Recall loses the collection's current-state statement")
def test_migration_preserves_recall_collection_state(pair, monkeypatch):
    def probe(root, _):
        build_catalogue(root).close()
        reply = call(root, "activate_context", turn="")
        [item] = [item for item in reply["map"]["items"] if item.get("path") == COLLECTION]
        return item.get("state")

    answers = minimal_answers(pair, monkeypatch, probe)
    require_parity(answers, {"statement": "title: Seed", "as_of": "", "source": "records", "path": COLLECTION}, None)


@pytest.mark.xfail(strict=True, raises=KnownParityGap,
                   reason="The committed correction loses its affected path")
def test_record_edit_reports_affected_path(pair, monkeypatch):
    answers = minimal_answers(pair, monkeypatch, lambda root, _: update(root)["paths"])
    require_parity(answers, [ITEM], [])


def test_only_a_vault_in_files_names_the_surface_of_a_correction(pair, monkeypatch):
    """A designed difference: `txns.actor` holds "audience/principal of the caller" and no surface.

    The design is "Provenance per row" and the `txns` table in
    openspec/changes/move-structured-collections-to-sqlite/design.md.
    """
    def probe(root, _):
        update(root)
        return history(root)["revisions"][0]["actor"]

    assert minimal_answers(pair, monkeypatch, probe) == [
        {"audience": "owner", "surface": "library"}, {"audience": "owner"}]


def test_record_edit_keeps_backlink(pair, monkeypatch):
    """The store writes a row's page after its reply, so the link is compared once that page is written and read."""
    def inbound(root):
        return lines_checked(root, call(root, "list_inbound_links", target=ANCHOR)["inbound"])

    def probe(root, stored):
        before = inbound(root)
        update(root)
        if stored:
            settle_views(root)
        else:
            warm_files(root)
        return before, inbound(root)

    link = {"path": ITEM, "context": 'related: "[[Anchor]]"', "raw_target": "Anchor", "origin": "wikilink"}
    assert minimal_answers(pair, monkeypatch, probe, {ANCHOR: b"# Anchor\n"}) == [([link], [link])] * 2

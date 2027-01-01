"""Every place that can hold a Source's content has a removal entry (OpenSpec remove-saved-source, D6).

Every pull request runs this module (`pr_guard_modules.txt`). A change anywhere that adds a table or a state file breaks
it until the new place says what the removal of a Source does with it.
"""

from __future__ import annotations

import re
import sqlite3
import time
from contextlib import closing
from fnmatch import fnmatchcase
from pathlib import Path

import pytest
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_read_write import writer  # noqa: F401
from test_vault_store_removal_work import remove, settle, stored, work  # noqa: F401
from test_vault_store_write_path import served  # noqa: F401

from evermatter import (
    artifact_role_state,
    brief_watermarks,
    capture_attempts,
    claims,
    clip_index,
    dataset_values,
    deferred_index,
    dreamer_store,
    entity_evidence,
    face_store,
    generated_fragment_store,
    lease_coordinator,
    maintenance_jobs,
    media_capacity,
    media_jobs,
    original_fixity,
    read_door_shadow,
    record_word_index,
    reserved_paths,
    row_name_index,
    sensed_model,
    sensing_ledger,
    served_context,
    source_eraser,
    state_paths,
    vocabulary_authority,
    voice_prints,
    working_set_heat,
    write_intake,
    write_intake_inputs,
    writer_lease,
)
from evermatter.collection_store import derived_rows
from evermatter.governance import store as governance_store
from evermatter.vault_store import (
    places,
    removal,
    removal_stays,
    removal_work,
    state_registry,
    store_guard,
)


def unclassified(conn, entry: places.Database) -> list[str]:
    patterns = [key for key in entry.tables if "*" in key]
    return [name for name in store_guard.unclassified(conn, entry.tables)
            if not any(fnmatchcase(name, pattern) for pattern in patterns)]


def test_every_file_and_table_of_a_used_vault_has_an_entry_and_a_new_one_fails_the_walk(
    stored, served, writer,  # noqa: F811
):
    """Defect: a file or a table joins the state folder, and a removal neither clears it nor says that it is left."""
    settle(stored, writer)
    remove(stored)
    assert work(stored, writer).state == removal.REMOVED
    folder = state_paths.vault_state_dir(stored)

    assert state_registry.unnamed(folder) == []
    databases = 0
    for relative, path in state_registry.walk(folder):
        entry = state_registry.STATE.get(state_registry.entry_of(relative) or "")
        if isinstance(entry, places.Database) and relative == state_registry.database_name(relative):
            with closing(sqlite3.connect(path)) as conn:
                assert unclassified(conn, entry) == [], relative
            databases += 1
    assert databases >= 7

    (folder / "a-file-with-no-entry.json").write_text("{}")
    assert "a-file-with-no-entry.json" in state_registry.unnamed(folder)
    with removal.reader(stored) as conn:
        [marker] = removal.markers(conn)
        found = removal_work.places_of(stored, conn, marker)
    assert [place.state for place in found if place.label == "a-file-with-no-entry.json"] == [removal_work.UNKNOWN]


def test_a_place_that_a_removal_leaves_alone_comes_on_the_list_of_what_stays(tmp_path, monkeypatch):
    """Defect: a registry says that a place stays, and nothing puts the place on a removal's list. No step empties it
    and no reply names it, so the reply calls the Source removed while the place keeps its text."""
    root, scratch = tmp_path / "vault", tmp_path / "temporary"
    scratch.mkdir()
    monkeypatch.setattr(removal_stays.tempfile, "gettempdir", lambda: str(scratch))
    folder = state_paths.ensure_vault_state_dir(root)
    kept, kinds = {}, set()
    for registry in (state_registry.STATE, state_registry.TEMPORARY, state_registry.SERVICE, state_registry.LOGS):
        for key, entry in registry.items():
            hows = entry.tables.values() if isinstance(entry, places.Database) else (entry.removal,)
            kinds.update(how.kind for how in hows if isinstance(how, places.Stays))
            if any(isinstance(how, places.Kept) for how in hows):
                kept[key] = scratch if registry is state_registry.TEMPORARY else folder
    assert places.RECORDS in kinds and kinds <= removal_stays._CHECKS.keys()
    assert len(kept) >= 7
    for key, where in kept.items():
        path = where / key.replace("*", "0")
        if key.endswith("/"):
            path.mkdir(parents=True)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("the Source")

    copies = removal_stays._copies(root, time.time() + 60, None)
    assert kept.keys() - copies.keys() == set()
    assert all(copy.state == removal_work.REMAINING and copy.kept and copy.delete for copy in copies.values())


def test_every_file_of_the_service_folder_has_an_entry(stored, served, writer):  # noqa: F811
    """Defect: the folder that the service keeps for all its vaults holds a copy that no removal looks for."""
    settle(stored, writer)
    folder = writer_lease.get_manager().config.state_dir
    own = state_paths.vault_state_dir(stored)
    left = [path.relative_to(folder).as_posix() for path in folder.rglob("*")
            if path.is_file() and not path.is_relative_to(own)]
    assert left
    assert [name for name in left if not any(
        fnmatchcase(state_registry.database_name(name), key) or fnmatchcase(name, key + "*")
        for key in state_registry.SERVICE)] == []


#: A name of each family that only a pattern describes.
PATTERN_NAMES = (
    f".embeddings.{'0' * 16}.sqlite", "..review-state.json.abcdefgh.tmp", "..due-state-emission.json.abcdefgh.tmp",
    "..ownership-rotation.json.abcdefgh.tmp", "..access-rules.json.abcdefgh.tmp", "..app-update-notices.json.abcdefgh.tmp",
    f".lexical.sqlite.rebuild-{'0' * 32}.tmp", f".lexical-staged-{'0' * 16}.sqlite",
    f".lexical.sqlite-wal.quarantine-{'0' * 32}", f".graph-rebuild-{'0' * 64}-{'0' * 24}.sqlite",
    f".graph-reset-{'0' * 24}/", "collections.sqlite.exported-20260102t030405z",
    "collections-derived.sqlite.exported-20260102t030405z",
)


def test_every_reserved_state_family_has_an_entry():
    """Defect: a new state family that no test vault happens to create is on no list of a removal."""
    missing = set()
    for descriptor in (*reserved_paths.external_state_descriptors(), *reserved_paths.external_canonical_descriptors()):
        names = [*descriptor.exact, *(f"{tree}/" for tree in descriptor.trees)]
        for pattern in (*descriptor.patterns, *descriptor.tree_patterns):
            names += (fits := [name for name in PATTERN_NAMES if pattern.match(name.rstrip("/"))])
            assert fits, f"{descriptor.id}: add a name that fits {pattern.pattern}"
        missing |= {name for name in names if state_registry.entry_of(name) is None}
    assert missing == set()


#: How the code names a place below a vault's state folder: a text or a constant, after one of the two calls.
_ARGUMENTS = r"(?:[^()]|\((?:[^()]|\([^()]*\))*\))*?"
_NAME = r'(f?"[^"\n]+"|[A-Za-z_][\w.]*)'
_PLACE = re.compile(
    rf"vault_state_dir\({_ARGUMENTS}\)\s*/\s*{_NAME}|private_state\.store\({_ARGUMENTS},\s*{_NAME}\s*,?\s*\)")
_CONSTANT = re.compile(rf"^(\w+)(?:\s*:[^=\n]+)?\s*=\s*{_NAME}", re.MULTILINE)


def names_in_the_code() -> dict[str, str]:
    """Each name that the package joins to a vault's state folder, with the module that does it.

    A name that a function gets as a parameter is not followed. Its caller holds the constant.
    """
    modules = {path.stem: path.read_text(encoding="utf-8") for path in Path(state_paths.__file__).parent.rglob("*.py")}
    constants = {stem: dict(_CONSTANT.findall(text)) for stem, text in modules.items()}

    def read(token: str, stem: str) -> str | None:
        if token.endswith('"'):
            return re.sub(r"\{([^{}]+)\}", lambda part: read(part[1], stem) or "0", token[token.index('"') + 1:-1])
        owner, _, name = token.rpartition(".")
        value = constants.get(stem := owner.rpartition(".")[2] or stem, {}).get(name)
        return None if value is None else read(value, stem)

    found = {}
    for stem, text in modules.items():
        for call in _PLACE.finditer(text):
            token = call[1] or call[2]
            name = read(token, stem)
            assert name is not None or token.islower(), f"{stem}: {token}"
            if name is not None:
                found[name] = stem
    return found


def test_every_name_that_the_code_joins_to_the_state_folder_has_an_entry():
    """Defect: a store that no test vault makes, and that no reserved family names, is on no list of a removal."""
    found = names_in_the_code()
    assert {"collections.sqlite", "held-uploads", "faces/index.sqlite", ".media-previews"} <= found.keys()
    assert {name: stem for name, stem in found.items() if state_registry.entry_of(name) is None and state_registry.entry_of(name + "/") is None
            and not any(key.startswith(name + "/") for key in state_registry.STATE)} == {}


def derived(root):
    conn = sqlite3.connect(state_paths.vault_state_dir(root) / derived_rows.FILENAME)
    for statement in derived_rows._DDL:
        conn.execute(statement)
    return conn


def authority(root):
    path = state_paths.vault_state_dir(root) / "a-cell.vocabulary-authority.sqlite"
    conn = sqlite3.connect(path)
    vocabulary_authority.VocabularyAuthority(root)._ensure_schema(conn, create=True, marker={
        "generation": 1, "binding": "0" * 64})
    return conn


def leases(root):
    path = state_paths.vault_state_dir(root) / "writer-leases.sqlite"
    lease_coordinator.SQLiteLeaseStore(path)
    lease_coordinator.SQLiteStateStore(path)
    return sqlite3.connect(path)


def answers(root):
    store = writer_lease.IdempotencyStore(state_paths.vault_state_dir(root) / "idempotency-a.sqlite")
    store.run("a-key", "digest", dict)
    capture_attempts.CaptureAttemptLedger(store)
    source_eraser._Ledger(store).bind("operation", "evermatter://memory/3f6f4e0a-3a39-4f5e-9f3e-5b2f3f0f9c11", "0" * 64, {})
    return store._connect()


def roles(root):
    """The owner opens its own connection and keeps it to itself, so this takes that connection on its way."""
    opened, connect = [], sqlite3.connect
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(sqlite3, "connect", lambda *args, **more: opened.append(connect(*args, **more)) or opened[-1])
        persist_roles(root)
    return opened[-1]


def persist_roles(root):
    artifact_role_state.persist(root, {"pages": {}, "origins": {}, "dependencies": {}, "reverse": {}, "aliases": {},
                                      "support_epoch": 1})



def waiting_saves(root):
    conn = write_intake.connect(root, mode="create")
    write_intake_inputs.install_capacity(conn)
    return conn


#: Each SQLite file that a plain store-mode vault does not have yet, opened by the module that owns it.
OWNERS = {
    "collections-derived.sqlite": derived,
    ".record-words.sqlite": record_word_index._open,
    ".dataset-values.sqlite": dataset_values._connect,
    ".claims.sqlite": lambda root: claims.ClaimIndex(root)._connect(),
    ".entity-evidence.sqlite": lambda root: entity_evidence._connect(root, {}),
    ".artifact-role-state.sqlite": roles,
    "dreamer.sqlite": lambda root: dreamer_store.DreamerStore(root).connect(),
    "sensing/projection.sqlite": lambda root: sensed_model.ProjectionStore(root).connect(),
    "sensing/readings.sqlite": lambda root: sensing_ledger.Ledger(root).connect(),
    ".maintenance-jobs.sqlite": lambda root: maintenance_jobs._store(root, create=True),
    ".deferred-index.sqlite": lambda root: deferred_index._connect(root, create=True),
    ".clip.sqlite": lambda root: clip_index.ClipIndex(root)._connect(),
    "faces/index.sqlite": face_store.connect_index,
    ".row-names.sqlite": row_name_index._writer,
    "voice-prints/prints.sqlite": lambda root: voice_prints._connect(root, create=True),
    "faces/people.sqlite": face_store.connect_people,
    ".media-jobs.sqlite": lambda root: media_jobs.MediaJobStore(root)._connect(),
    "original-fixity/fixity.sqlite": original_fixity._connect,
    ".governance.sqlite": governance_store.open_connection,
    ".generated-fragments.sqlite": lambda root: generated_fragment_store.GeneratedFragmentStore(root)._connect(),
    ".served-context.sqlite": served_context._connect,
    ".read-door-shadow.sqlite": lambda root: read_door_shadow.Shadow(root)._connection,
    ".brief-watermarks.sqlite": brief_watermarks._connect,
    ".working-set-heat.sqlite": working_set_heat._connect,
    "*.vocabulary-authority.sqlite": authority,
    "writer-leases.sqlite": leases,
    "upload-commit-credit.sqlite": lambda root: media_capacity._open_credits(
        state_paths.vault_state_dir(root) / "upload-commit-credit.sqlite", create=True),
    "idempotency-*.sqlite": answers,
    ".write-intake.sqlite": waiting_saves,
}

#: The files that the used vault above has, with the tables of their own registries.
OF_A_USED_VAULT = {
    "collections.sqlite", ".embeddings.sqlite", ".embeddings.*.sqlite", ".working-set.sqlite",
    ".context-catalogue.sqlite", ".lexical.sqlite", ".graph.sqlite", ".refs.sqlite",
}


@pytest.mark.parametrize("key", [
    key for registry in (state_registry.STATE, state_registry.SERVICE) for key, entry in registry.items()
    if isinstance(entry, places.Database) and key not in OF_A_USED_VAULT
])
def test_the_entry_of_a_state_database_fits_the_schema_that_its_owner_makes(tmp_path, key):
    """Defect: an owner adds a table or renames a column. The removal passes the table by, or its condition fails on a
    live service only. Or the owner deletes a row and leaves its text in a free page."""
    root = tmp_path / "vault"
    (root / "Knowledge Base").mkdir(parents=True)
    state_paths.ensure_vault_state_dir(root)
    entry = {**state_registry.STATE, **state_registry.SERVICE}[key]
    opened = OWNERS[key](root)
    if isinstance(opened, sqlite3.Connection):
        opened = closing(opened)
    with opened as conn:
        assert unclassified(conn, entry) == []
        present = removal_work.table_kinds(conn)
        assert len(present) > 1
        # `images_new` is the next table of pictures while a release change fills it.
        assert {table for table, how in entry.tables.items() if isinstance(how, places.Rows)} - {"images_new"} <= present.keys()
        if any(isinstance(how, places.Rows | places.Step) for how in entry.tables.values()):
            assert conn.execute("PRAGMA secure_delete").fetchone()[0] == 1
        # Each condition runs against the real columns.
        removal_work.check(conn, entry, dict.fromkeys(("free", "touched", "kept", "names", "ids"), '["a removed page"]'))

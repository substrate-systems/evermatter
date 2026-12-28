"""Durable built-in registry population; all state is temporary."""

import hashlib
import json
import sqlite3
from contextlib import closing

import pytest
import yaml
from test_collection_store_writer import manifest_path, manifest_text

from evermatter.collection_store import connection, types
from evermatter.collection_store.writer import CollectionWriter
from evermatter.governance.principal import library_scope

EARLIER_PLANNING = "a4298fac6d637f67a3e6ae55a7ec9b77ce25ce42c397727d90c0e807c21e86e9"


def test_register_builtins_is_durable_idempotent_and_exact(tmp_path):
    path = tmp_path / "collections.sqlite"
    with connection.open_writer(path, lease_check=lambda: True) as writer:
        with writer.transaction() as conn:
            types.register_builtins(conn, txn_id=1)
        with writer.transaction() as conn:
            types.register_builtins(conn, txn_id=2)
    with closing(connection.open_reader(path)) as conn:
        assert conn.execute(
            "SELECT name, current_version, builtin FROM collection_types ORDER BY name"
        ).fetchall() == [("planning", 1, 1), ("records", 1, 1)]
        rows = conn.execute(
            "SELECT name, version, declaration_json, declaration_hash, change_class, txn_id "
            "FROM collection_type_versions ORDER BY name"
        ).fetchall()
        assert len(rows) == 2
        for name, version, declaration, digest, change, txn in rows:
            assert version == 1 and txn == 1 and change == "compatible"
            assert json.loads(declaration)["name"] == name
            assert json.loads(declaration)["wire"]
            assert digest == hashlib.sha256(types.declaration_text(name).encode()).hexdigest()


@pytest.mark.parametrize("current", [(2, 1), (1, 0), (1, 1)])
def test_registry_never_silently_adopts_a_different_shipped_version(tmp_path, current):
    with connection.open_writer(tmp_path / "collections.sqlite", lease_check=lambda: True) as writer:
        with writer.transaction() as conn:
            conn.execute("INSERT INTO collection_types VALUES (?, ?, ?)", ("records", *current))
            if current == (1, 1):
                conn.execute(
                    "INSERT INTO collection_type_versions VALUES (?, 1, ?, ?, 'compatible', 1)",
                    ("records", '{"name":"records"}', "a" * 64),
                )
        with pytest.raises(types.CollectionTypeError, match="COLLECTION_TYPE_VERSION_MISMATCH"):
            with writer.transaction() as conn:
                types.register_builtins(conn, txn_id=2)
        assert conn.execute("SELECT COUNT(*) FROM collection_types").fetchone()[0] == 1


def earlier_planning():
    """The Planning declaration as releases before 0.263.0 shipped it, byte for byte."""
    text = types.declaration_text("planning")
    comment = text[text.index("# The scaffold writes these"):text.index("views:\n")]
    earlier = text.replace(comment, "").replace(
        "      - {column: status, op: nin, value: [completed, cancelled]}\n", "")
    assert hashlib.sha256(earlier.encode()).hexdigest() == EARLIER_PLANNING
    return earlier


def register_earlier(conn, **planning):
    """Register the built-in types as a release before 0.263.0 did, with these keys of Planning changed."""
    for name, text in (("planning", earlier_planning()), ("records", types.declaration_text("records"))):
        declared = yaml.safe_load(text) | (planning if name == "planning" else {})
        declaration = json.dumps(declared, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        conn.execute("INSERT INTO collection_types VALUES (?, 1, 1)", (name,))
        conn.execute("INSERT INTO collection_type_versions VALUES (?, 1, ?, ?, 'compatible', 1)",
                     (name, declaration, hashlib.sha256(text.encode()).hexdigest()))


def stored_types(conn):
    return [tuple(row) for row in conn.execute("SELECT * FROM collection_type_versions ORDER BY name")]


def test_a_store_of_an_earlier_release_keeps_its_types_as_they_are(tmp_path):
    """Stored grants name the hash of the stored declaration, so registering again must not change the row."""
    with connection.open_writer(tmp_path / "collections.sqlite", lease_check=lambda: True) as writer:
        with writer.transaction() as conn:
            register_earlier(conn)
        before = stored_types(writer.connection)
        with writer.transaction() as conn:
            types.register_builtins(conn, txn_id=2)
        assert stored_types(writer.connection) == before


@pytest.mark.parametrize("profile", ["planning", "records"])
def test_a_store_of_an_earlier_release_takes_a_new_collection(tmp_path, profile):
    """Each new collection was refused once a release had changed the shipped Planning views."""
    root = tmp_path / "vault"
    (root / "Knowledge Base").mkdir(parents=True)
    with connection.open_writer(tmp_path / "collections.sqlite", lease_check=lambda: True) as handle, library_scope():
        with handle.transaction() as conn:
            register_earlier(conn)
        CollectionWriter(root, handle).create_collection(
            manifest_path(profile), manifest_text(profile), why="capture", scaffold=False)
        assert handle.connection.execute("SELECT type_name FROM collections").fetchall() == [(profile,)]


@pytest.mark.parametrize(("key", "value"), [("default_audience", "owner"), ("extensible", False), ("validators", [])])
def test_a_stored_type_with_another_contract_is_refused(tmp_path, key, value):
    with connection.open_writer(tmp_path / "collections.sqlite", lease_check=lambda: True) as writer:
        with writer.transaction() as conn:
            register_earlier(conn, **{key: value})
        with pytest.raises(types.CollectionTypeError, match="COLLECTION_TYPE_VERSION_MISMATCH"):
            with writer.transaction() as conn:
                types.register_builtins(conn, txn_id=2)


def test_a_shipped_type_keeps_the_contract_that_existing_stores_hold():
    """Every existing store holds these contracts. A release that ships another one refuses each new collection there.

    Change a value here only together with a step that brings the types of existing stores to the new contract, and
    with a test that runs the step on a store of an earlier release. Texts, views and comments are not in it.
    """
    assert {name: hashlib.sha256(json.dumps(
        types.stored_contract(yaml.safe_load(types.declaration_text(name))), ensure_ascii=False, sort_keys=True,
        separators=(",", ":")).encode()).hexdigest() for name in types.BUILTIN_TYPE_NAMES} == {
        "planning": "484116407345690641ccacff027761736eea63c5442701987e6ad7a203a38575",
        "records": "b8425463f07ed43e3a5457c049b21a8f3fa4d9c8bf8b58836c909657b7d5e958",
    }


def test_registration_rolls_back_with_the_enclosing_mutation(tmp_path):
    with connection.open_writer(tmp_path / "collections.sqlite", lease_check=lambda: True) as writer:
        with pytest.raises(RuntimeError, match="mutation refused"):
            with writer.transaction() as conn:
                types.register_builtins(conn, txn_id=1)
                raise RuntimeError("mutation refused")
        assert conn.execute("SELECT COUNT(*) FROM collection_types").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM collection_type_versions").fetchone()[0] == 0


def test_registration_requires_a_transaction(tmp_path):
    with connection.open_writer(tmp_path / "collections.sqlite", lease_check=lambda: True) as writer:
        with pytest.raises(RuntimeError, match="requires a transaction"):
            types.register_builtins(writer.connection, txn_id=1)
        assert writer.connection.execute("SELECT COUNT(*) FROM collection_types").fetchone()[0] == 0


def test_registration_accepts_named_rows(tmp_path):
    with connection.open_writer(tmp_path / "collections.sqlite", lease_check=lambda: True) as writer:
        writer.connection.row_factory = sqlite3.Row
        with writer.transaction() as conn:
            types.register_builtins(conn, txn_id=1)
        with writer.transaction() as conn:
            types.register_builtins(conn, txn_id=2)
        assert conn.execute("SELECT COUNT(*) FROM collection_type_versions").fetchone()[0] == 2

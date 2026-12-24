"""Which text of a found place a reply shows, and which it only names: keys, closed folders and other memories."""

from __future__ import annotations

import base64
import json
import pickle
import re
import shutil
import sqlite3
from contextlib import closing

import pytest
from forget_world import KB, NOTES, database, every_byte, page, state, write
from test_collection_store_typed_storage import migrate
from test_collection_store_writer import CID, manifest_text
from test_forget_find import find, found, home, parts  # noqa: F401 - home is a fixture

from evermatter import (
    access,
    commands,
    compiled_history,
    context_catalogue,
    memory_refs,
    server,
    state_paths,
    writer_lease,
)
from evermatter.collection_store import connection, index_migrations
from evermatter.collection_store.writer import CollectionWriter
from evermatter.governance.principal import library_scope, owner_principal, request_scope
from evermatter.init import init_vault

IDENTITY = "0a1b2c3d-0000-4000-8000-00000000abcd"
KEY = "zq81Nv7TfKe20Lx"


def entries(root, wording, path, **arguments):
    return [entry for reply in parts(root, wording, **arguments) for entry in reply["found"] if entry["path"].endswith(path)]


def save(root, title, body):
    """An ordinary save over the program's own way in, which keeps its reply for a repeated call."""
    remember = next(command for command in commands.PRODUCT_COMMANDS if command.name == "remember")
    with request_scope(owner_principal(surface="mcp")):
        return writer_lease.invoke_command(
            remember, root, title=title, content=f"## Decision\n\n{body}", note_type="insight", relation_disposition="reviewed_none",
            relation_review_reason="It stands alone.", idempotency_key=f"key of {title}")


# The text that holds the words.


def test_the_shown_text_of_a_stored_reply_is_the_one_with_the_words(home):  # noqa: F811
    """Defect: only the first text under a label is kept, and it lacks the words."""
    kept = {"result": {f"field {number}": f"a text {number}" for number in range(180)} | {"last": "Mira swims there"}}
    path = connection.store_path(home).with_name("collections.sqlite")
    path.parent.mkdir(parents=True, exist_ok=True)
    database(path, "nothing", blob=pickle.dumps(kept))

    [entry] = entries(home, "Mira swims", "collections.sqlite")

    assert "Mira swims there" in entry["text"] and "a text 0" not in entry["text"]
    assert any("last" in where for where in entry["where"])


def test_every_shown_text_of_every_place_holds_the_words(home):  # noqa: F811
    write(home, f"{NOTES}/pool.md", page("Pool", "Mira swims.", IDENTITY))
    write(home, f"{KB}/exports/a.json", json.dumps([{"text": "one", "id": 1}, {"text": "Mira swims", "id": 2}] + [{"text": "x" * 90}] * 90))
    write(home, f"{KB}/exports/b.txt", "text " + base64.b64encode(b"a line\nMira swims here\nanother line").decode())
    save(home, "Swimming", "Mira swims on Monday.")
    many = {"result": {f"field {number}": f"a text {number}" for number in range(180)} | {"last": "Mira swims there"}}
    database(connection.store_path(home).with_name("collections.sqlite.exported-20260101t000000z"), "nothing", blob=pickle.dumps(many))

    shown = [entry for reply in parts(home, "Mira swims") for entry in reply["found"] if not entry.get("not_shown")]

    assert len(shown) >= 4
    for entry in shown:
        assert "mira swims" in " ".join(entry["text"].split()).lower(), entry


# Numbers, dates and choices, and the program's own keys.

FIELDS = """    amount: {type: number}
    count: {type: integer}
    day: {type: date}
    at: {type: datetime}
    page: {type: link}
    state: {type: enum, enum: [Diabetes, Asthma]}
    flag: {type: boolean}
    tags: {type: array, items: {type: string}}
    meta: {type: object}
"""


@pytest.fixture
def records(home):  # noqa: F811
    with request_scope(owner_principal()), connection.open_writer(
            connection.store_path(home), lease_check=lambda: True) as handle, library_scope():
        writer = CollectionWriter(home, handle)
        text = manifest_text().replace("    count: {type: integer}\n", FIELDS)
        writer.create_collection(f"{KB}/Records/Work/_collection.md", text, why="work", scaffold=False)
        yield writer


def natively(store):
    return store.migrate_typed_encoding(CID)


@pytest.mark.parametrize("form", [None, migrate, natively], ids=["json", "typed", "native"])
def test_a_number_a_date_and_a_choice_are_found_in_every_form_of_a_row(home, records, form):  # noqa: F811
    """Defect: a typed row keeps them as numbers of its own, so the wording is missed or shown under a column's name."""
    if form is not None:
        assert form(records) == "ready"
    records.append_record(CID, why="add", item={
        "title": "Entry", "amount": 734219.5, "count": 48213, "day": "2026-03-14", "at": "2026-04-17T09:41:00+02:00",
        "page": "[[Notes/Harvest]]", "state": "Diabetes",
        "flag": True, "tags": ["harbour"], "meta": {"room": "attic", "size": 99173}})

    for wording, name in (("734219.5", "amount"), ("48213", "count"), ("2026-03-14", "day"), ("2026-04-17T09:41:00+02:00", "at"),
                          ("Notes/Harvest", "page"), ("Diabetes", "state"),
                          ("harbour", "tags"), ("99173", "meta"), ("attic", "meta")):
        listed = entries(home, wording, "collections.sqlite")
        rows = [entry for entry in listed if any(name in where for where in entry["where"])]
        assert rows and all(wording in entry["text"] for entry in rows), (wording, listed)


def test_every_earlier_version_of_a_typed_row_is_found(home, records):  # noqa: F811
    assert natively(records) == "ready"
    first = records.append_record(CID, why="add", item={"title": "Entry", "amount": 734219})
    records.update_record(CID, item_key=first["item_key"], changes={"amount": 5}, why="correct",
                          expected_container_hash=first["after_container_hash"], expected_item_version=first["after_item_hash"])

    replies = parts(home, "734219")
    tables = [place["table"] for reply in replies for place in reply["diagnostics"]["places"] if "table" in place]

    assert any(table.startswith("tv_") for table in tables)
    assert index_migrations.ready_plan(records.connection, CID).table_name not in tables


def test_the_keys_of_a_store_do_not_make_it_unread(home, records):  # noqa: F811
    """Defect: one ordinary save leaves a row with a key of sixteen bytes, and the whole store counts as not checked."""
    assert natively(records) == "ready"
    records.append_record(CID, why="add", item={"title": "Entry", "amount": 1})
    save(home, "Swimming", "Nothing about it.")

    assert "collection store" not in find(home, "Mira swims")["not_checked"]["by_kind"]
    assert "stored reply" not in find(home, "Mira swims")["not_checked"]["by_kind"]


# Escapes.


@pytest.mark.parametrize("title", [r'"M\xEDra swims"', r'"M\u00edra swims"', r'"M\U000000edra swims"', '"M\\xEDra\\\n  \\ swims"'])
def test_an_accent_that_a_yaml_writer_escapes_is_found(home, title):  # noqa: F811
    path = write(home, f"{NOTES}/someone.md", f"---\ntype: insight\ntitle: {title}\nupdated: 2026-02-01\n---\n\nNothing.\n")

    assert found(find(home, "Míra swims")) == {path}


@pytest.mark.parametrize("encoding", ["utf-16-le", "utf-16-be"])
def test_a_text_in_two_bytes_without_a_mark_is_not_checked(home, encoding):  # noqa: F811
    write(home, f"{KB}/exports/old.txt", "")
    (home / KB / "exports/old.txt").write_bytes("Notes of last week, and nothing else.\n".encode(encoding) * 10)

    assert find(home, "Mira swims")["not_checked"]["files"] == 1


# Keys and tokens.


def plant_secrets(root, tmp_path, key=KEY):
    """One invented secret in each store that keeps one, beside the word `created`."""
    base = state_paths.state_store_root()
    planted = {
        write(base, "cli-sign-in/0f/tokens.json", json.dumps({"access": f"created {key}"})),
        write(base, "cloud-export-keys/end-1.age-key", f"# created 2026\nAGE-SECRET-KEY-{key}\n"),
    }
    helpers = tmp_path / "helpers"
    from evermatter._hooks import evermatter_continuation_checkpoint as checkpoint

    token = checkpoint.client_state_root(helpers, "claude") / ".activation" / "session-1.token"
    write(token.parent, token.name, f"created {key}")
    planted.add(".activation/session-1.token")
    folder = root / ".git"
    write(folder, "config", f'[remote "created"]\n url = https://me:{key}@example.org/x.git\n')
    write(root, ".env", f"created={key}\n")
    write(root, ".obsidian/plugins/sync/data.json", json.dumps({"created": key}))
    return planted | {".git/config", ".env", ".obsidian/plugins/sync/data.json"}


def test_a_secret_is_named_and_never_shown_also_when_the_call_names_its_file(home, tmp_path):  # noqa: F811
    """Defect: a word such as `created` prints the sign-in, the private key and the token beside it."""
    planted = plant_secrets(home, tmp_path)

    for known in (None, sorted(planted), [IDENTITY]):
        replies = parts(home, "created", **({"known": known} if known else {}))
        listed = {entry["path"]: entry for reply in replies for entry in reply["found"]}
        assert planted <= set(listed)
        assert all(listed[path]["not_shown"] and not listed[path]["text"] for path in planted)
        assert KEY not in json.dumps(replies)


def test_a_whole_key_finds_the_place_and_is_not_shown_and_a_part_of_it_finds_nothing(home, tmp_path):  # noqa: F811
    planted = plant_secrets(home, tmp_path)

    replies = parts(home, KEY)

    assert planted <= set().union(*map(found, replies))
    assert KEY not in json.dumps(replies)
    for part in (KEY[:8], KEY[:-1], KEY[1:], KEY[4:9]):
        assert not set().union(*map(found, parts(home, part)))


def test_the_secret_of_the_catalogue_is_compared_and_hidden(home):  # noqa: F811
    catalogue = context_catalogue.ContextCatalogue(home)
    secret = catalogue.secret().decode()
    assert secret

    replies = parts(home, secret)

    assert ".context-catalogue.sqlite" in set().union(*map(found, replies)) and secret not in json.dumps(replies)
    assert ".context-catalogue.sqlite" not in set().union(*map(found, parts(home, within_a_word(secret))))


def within_a_word(secret):
    """The longest run of letters and digits in a key, without its last sign, so that it is no whole word."""
    return max(re.findall(r"[^\W_]+", secret), key=len)[:-1]


def test_the_token_of_a_stored_reply_stays_hidden_beside_its_result(home):  # noqa: F811
    """Defect: the reply of an ordinary save is shown whole, its commit token with it."""
    save(home, "Swimming", "Mira swims on Monday.")
    [store] = writer_lease.get_manager().config.state_dir.glob("idempotency-*.sqlite")
    secrets = set(tokens_in(store))
    assert secrets

    shown = entries(home, "Swimming", store.name)
    replies = parts(home, "Swimming")

    assert any("Swimming" in entry["text"] or "swimming" in entry["text"] for entry in shown)
    for secret in secrets:
        assert secret not in json.dumps(replies)
        hidden = parts(home, secret)
        assert store.name in set().union(*map(found, hidden)) and secret not in json.dumps(hidden)
        assert store.name not in set().union(*map(found, parts(home, within_a_word(secret))))


def tokens_in(store):
    """The values of the token fields that a store of replies holds, read as the program itself reads them."""
    from evermatter.stored_words import LEASES, declaration

    secrets = declaration(None, LEASES, store.name).secrets

    def walk(value):
        if isinstance(value, dict):
            for name, inner in value.items():
                if name in secrets and isinstance(inner, str):
                    yield inner
                yield from walk(inner)
        elif isinstance(value, (list, tuple)):
            for inner in value:
                yield from walk(inner)

    with closing(sqlite3.connect(store)) as conn:
        conn.row_factory = sqlite3.Row
        for (table,) in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall():
            for row in conn.execute(f'SELECT * FROM "{table}"'):
                for name in row.keys():
                    value = row[name]
                    if name in secrets and isinstance(value, str):
                        yield value
                    if isinstance(value, bytes) and value.startswith(b"\x80"):
                        yield from walk(pickle.loads(value))  # noqa: S301 - written by this test's own save


def test_a_store_that_nobody_declared_is_named_without_a_text(home):  # noqa: F811
    state(home).mkdir(parents=True, exist_ok=True)
    database(state(home) / "new-store.sqlite", *(f"Mira swims, {KEY}" for _ in range(5)))

    [entry] = entries(home, "Mira swims", "new-store.sqlite")

    assert entry["not_shown"] and KEY not in json.dumps(parts(home, "Mira swims"))


def test_a_page_in_a_dot_folder_and_a_log_under_one_are_shown(home, monkeypatch, tmp_path):  # noqa: F811
    logs = tmp_path / ".cache" / "logs"
    write(logs, "queries.jsonl", json.dumps({"query": "Mira swims"}) + "\n")
    monkeypatch.setenv("EVERMATTER_LOG_DIR", str(logs))
    kept = write(home, ".notes/pool.md", page("Pool", "Mira swims."))

    listed = {entry["path"]: entry for entry in find(home, "Mira swims")["found"]}

    assert "Mira swims" in listed["queries.jsonl"]["text"] and "Mira swims" in listed[kept]["text"]


def version_of(root, path, text):
    return write(root, f"{compiled_history.history_dir(memory_refs.memory_ref(IDENTITY))}/20260130T000000Z-pool.json", json.dumps({
        "version": 1, "parent_ref": memory_refs.memory_ref(IDENTITY), "path": path, "operation": "edit", "before_hash": "0" * 64,
        "reason": None, "prior": {"source": text}}))


def test_a_version_is_shown_unless_the_owner_closed_the_folder_of_its_page(home):  # noqa: F811
    path = write(home, f"{KB}/Notes/Private/pool.md", page("Pool", "Mira swims.", IDENTITY))
    version = version_of(home, path, page("Pool", "Mira swims, it was said.", IDENTITY))
    open_ = {entry["path"]: entry for entry in find(home, "Mira swims")["found"]}
    assert "it was said" in open_[version]["text"]

    config = home / KB / "_access.yaml"
    config.write_text("excluded:\n  - Notes/Private\n", encoding="utf-8")
    assert access.refuse_if_excluded(home, path)
    closed = {entry["kind"]: entry for entry in find(home, "Mira swims")["found"]}

    assert closed["page"]["not_shown"] and "path" not in closed["page"] and not closed["page"]["text"]
    assert closed[open_[version]["kind"]]["not_shown"] and "it was said" not in json.dumps(closed)


# Several memories on one computer.


def test_a_stored_reply_of_the_only_memory_is_shown(home):  # noqa: F811
    save(home, "Swimming", "Mira swims on Monday.")

    [entry, *_rest] = entries(home, "Swimming", ".sqlite")

    assert "swimming" in entry["text"].lower() and "not_shown" not in entry


@pytest.mark.parametrize("roots", ["one", "two"])
def test_a_title_of_another_memory_is_not_in_the_reply(home, tmp_path, monkeypatch, roots):  # noqa: F811
    """Defect: the store of replies and the logs are shared, and a search in memory A shows a title of memory B."""
    save(home, "Weather", "Rain.")
    other = tmp_path / "second"
    init_vault(other)
    with monkeypatch.context() as service:
        if roots == "two":
            service.setenv("EVERMATTER_STATE_ROOT", str(tmp_path / "second state"))
        save(other, "Quiet Harbour Plans", "Nobody else knows of the harbour.")
        state(other).mkdir(parents=True, exist_ok=True)

    reply = json.dumps(replies := parts(home, "Harbour"))
    shared = [entry for one in replies for entry in one["found"] if entry["path"].startswith("idempotency-")]

    assert shared and all(entry["not_shown"] for entry in shared)
    assert "quiet harbour" not in reply.lower() and "quiet-harbour" not in reply.lower()
    assert str(other) not in reply


def test_the_log_line_that_names_this_memory_is_shown_when_there_are_two(home, tmp_path):  # noqa: F811
    from evermatter import query_log

    other = tmp_path / "second"
    init_vault(other)
    state(other).mkdir(parents=True, exist_ok=True)
    state(home).mkdir(parents=True, exist_ok=True)
    lines = [{"query": "Mira swims, one", "vault_hash": query_log._vault_hash(home)},
             {"query": "Mira swims, two", "vault_hash": query_log._vault_hash(other)}, {"query": "Mira swims, three"}]
    for number, line in enumerate(lines):
        write(tmp_path / "logs elsewhere", f"{number}.jsonl", json.dumps(line) + "\n")

    own, others, nobodys = entries(home, "Mira swims", ".jsonl")

    assert "one" in own["text"] and not others["text"] and not nobodys["text"]
    assert "another memory" in others["not_shown"] and "several memories" in nobodys["not_shown"]


def test_the_state_folder_of_a_moved_memory_is_counted_and_not_named(home, tmp_path):  # noqa: F811
    """Defect: the folder is skipped and nothing says so."""
    save(home, "Swimming", "Mira swims on Monday.")
    state(home).mkdir(parents=True, exist_ok=True)
    before = state(home).name
    moved = tmp_path / "moved vault"
    shutil.move(home, moved)
    state(moved).mkdir(parents=True, exist_ok=True)
    assert state(moved).name != before

    reply = find(moved, "Mira swims")

    assert any(text.startswith("1 state folder ") for text in reply["not_checked"]["not_searched"])
    assert before not in json.dumps(reply)


# The door that a script uses.


def test_the_rest_door_gives_the_owner_the_lists_and_everyone_else_the_refusal(home, tmp_path, monkeypatch):  # noqa: F811
    from starlette.testclient import TestClient

    monkeypatch.setattr(server, "load_dotenv", lambda *args, **kwargs: None)
    monkeypatch.setenv("EVERMATTER_REST_API_KEY", "door-key")
    monkeypatch.delenv("EVERMATTER_CF_ACCESS_TEAM_DOMAIN", raising=False)
    monkeypatch.delenv("EVERMATTER_CF_ACCESS_AUD", raising=False)
    path = write(home, f"{NOTES}/pool.md", page("Pool", "Mira swims."))
    for number in range(60):
        write(home, f"{NOTES}/letter-{number:02d}.md", page(f"Letter {number}", "She was wet. [[pool]]"))
    plant_secrets(home, tmp_path)
    client = TestClient(server.build_server(require_auth=False).http_app())
    before = every_byte(home)

    def ask(key, **body):
        return client.post("/api/find_statement", json=body, headers={"Authorization": f"Bearer {key}"})

    first = ask("door-key", wordings=["Mira swims"])
    assert first.status_code == 200, first.text
    data = first.json()["data"]
    assert [entry["path"] for entry in data["found"]] == [path] and data["to_read"]["not_read"] == 10
    second = ask("door-key", wordings=["Mira swims"], next=data["to_read"]["next"]).json()["data"]
    assert len(second["to_read"]["texts"]) == 10 and "next" not in second["to_read"]
    assert KEY not in ask("door-key", wordings=["created"]).text
    refused = ask("wrong", wordings=["Mira swims"])
    assert refused.status_code == 401 and "pool" not in refused.text and "Mira" not in refused.text
    assert every_byte(home) == before


def test_no_shown_text_and_no_wording_is_kept_after_a_call(home, tmp_path):  # noqa: F811
    write(home, f"{NOTES}/pool.md", page("Pool", "Quillon juggles. " + "He is good at it. " * 5000))
    before = every_byte(tmp_path)

    assert len(parts(home, "Quillon juggles")) > 1

    after = every_byte(tmp_path)
    assert not any(b"quillon" in data.lower() for path, data in after.items() if before.get(path) != data)

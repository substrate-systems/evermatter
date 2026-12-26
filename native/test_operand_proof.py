"""Prove that the read engine's operand functions are Python's, before any engine reader uses a Python index.

Python's functions are the oracle. ``evermatter-read prove-operands`` checks every expression index of a store
that Python wrote, and it compares Python's own answers over edge cases and over every code point.

``PYTHONPATH=tests pytest -p conftest native/test_operand_proof.py``
"""

from __future__ import annotations

import itertools
import random
import sqlite3
import subprocess
import unicodedata
from contextlib import closing
from decimal import Decimal
from pathlib import Path

import pytest
from test_collection_store_writer import store as store
from test_read_engine import built_engine  # noqa: F401
from test_records_title_lookup import build_folded, derive_title_folds

from evermatter.collection_store import connection, native_metadata, native_operands, title_fold
from evermatter.collection_store.native_layout import Codec
from evermatter.collection_store.native_numbers import encode as number_cell
from evermatter.collection_store.native_operands import FileRole, register_native_operands
from evermatter.collection_store.typed_storage import canonical_json

pytestmark = pytest.mark.timeout(400)

CID = "00000000-0000-4000-8000-000000000001"
ESCAPE = b"\xff\x01"

MANIFEST = f"""---
type: collection
exomem_id: {CID}
title: Harbor works
semantic_profile: records
collection_version: 1
schema_version: 1
lifecycle: active
storage:
  strategy: sqlite
  source: Items
  format_version: 1
indexes:
  by_title:
    keys: [{{field: work_name}}]
  by_when:
    keys: [{{field: moored}}, {{field: tons}}]
title_lookup:
  field: work_name
  details: [edition]
item_schema:
  natural_key: [edition]
  fields:
    work_name: {{type: string, required: true}}
    edition: {{type: string, required: true}}
    built: {{type: date, sortable: true}}
    moored: {{type: datetime, sortable: true}}
    tons: {{type: number, sortable: true}}
    crew: {{type: integer, filterable: true}}
    afloat: {{type: boolean, filterable: true}}
    rig: {{type: enum, enum: [sloop, 2, 2.5, true], filterable: true}}
---
"""

ROWS = [
    {"work_name": "The  Glass\u00a0Harbor", "built": "2024-02-29", "moored": "2026-01-02T03:04:05Z", "tons": 1.5,
     "crew": 3, "afloat": True, "rig": "sloop"},
    {"work_name": "THE GLASS HARBOR", "built": "0001-01-01", "moored": "2026-01-02t03:04:05,1200+01:00", "tons": 2,
     "crew": 0, "afloat": False, "rig": 2},
    {"work_name": "\u0391\u03a3 \u03a3\u0391\u03a3", "built": "9999-12-31", "moored": "0001-01-01T00:00:00Z",
     "tons": 2**63 - 1, "crew": -(2**63), "rig": 2.5},
    {"work_name": "\u0130le E\u0301tude", "moored": "9999-12-31T23:59:59.999999Z", "tons": 2.0**63, "crew": 2**70,
     "rig": True},
    {"work_name": "Lamp", "built": None, "tons": -(2.0**64), "crew": -(2**63) - 1},
    {"work_name": "Rope", "tons": -0.0},
]


def prove(binary: Path, file: Path) -> subprocess.CompletedProcess:
    return subprocess.run([binary, "prove-operands", file], capture_output=True, text=True, timeout=300)


def test_every_index_that_python_wrote_reads_back_through_the_engines_functions(
        store, built_engine, tmp_path, monkeypatch):  # noqa: F811
    """Defect: a Rust key differs from the stored one, so an index lookup misses rows or an order moves."""
    derive_title_folds(monkeypatch)
    store.create_collection("Knowledge Base/Records/Harbor works/_collection.md", MANIFEST, why="Start", scaffold=False)
    for edition, values in enumerate(ROWS):
        store.append_record(CID, item={"edition": str(edition), **values}, why="Catalogue a work")
    build_folded(store, CID)
    copy = tmp_path / "copy.sqlite"
    with closing(sqlite3.connect(copy)) as target:
        store.connection.backup(target)
    found = prove(built_engine, copy)
    assert found.returncode == 0, found.stdout + found.stderr
    with closing(sqlite3.connect(copy)) as stored:
        indexes = [sql for (sql,) in stored.execute(
            "SELECT sql FROM sqlite_master WHERE type='index' AND sql LIKE '%exomem\\_%v1(%' ESCAPE '\\'")]
    assert f"indexes {len(indexes)}, rows {len(ROWS)}," in found.stdout, found.stdout
    # An index over each type's cells, and the folded title index, or the proof says nothing about that type.
    codecs = set(Codec) - {Codec.JSON}
    assert not [codec for codec in codecs if not any(f"'{codec.value}'" in sql for sql in indexes)], indexes
    assert any(title_fold.FUNCTION in sql for sql in indexes)

    # The same proof must see a key that Python's function did not write: here the folded index is casefolded.
    with closing(sqlite3.connect(copy)) as damaged:
        register_native_operands(damaged, databases={FileRole.STORE: "main"})
        damaged.create_function(title_fold.FUNCTION, 10, lambda *arguments: str(arguments[7]).casefold(),
                                deterministic=True)
        damaged.execute("REINDEX")
        damaged.commit()
    broken = prove(built_engine, copy)
    assert broken.returncode == 1 and "missing from index" in broken.stdout, broken.stdout


def frame(delta: int, format_id: int, version: int = 1) -> bytes:
    return bytes((version,)) + delta.to_bytes(8, "big", signed=True) + format_id.to_bytes(8, "big", signed=True)


FORMATS = (
    {"separator": "T", "fraction_separator": "", "fraction_digits": 0, "offset": "Z"},
    {"separator": " ", "fraction_separator": ",", "fraction_digits": 3, "offset": "-23:59"},
    {"separator": "t", "fraction_separator": ".", "fraction_digits": 9, "offset": "+05:30"},
    {"separator": "T", "fraction_separator": "", "fraction_digits": 2, "offset": "Z"},
    {"separator": "T", "fraction_separator": "", "fraction_digits": 0, "offset": "+24:00"},
    {"separator": "T", "fraction_separator": "", "fraction_digits": 0},
    "sloop", "\u00e9", 7, 2**70, 2.5, -0.0, 1e300, True, None, [1],
)
#: Each field ordinal's epoch: a low one, one in the middle, and one near the calendar's end.
EPOCHS = {0: 0, 1: 63_902_908_800_000_000, 2: 3652059, 3: 730_000}
DAY = 86400 * 10**6

NUMBERS = [
    0, 1, -1, 2**53 + 1, 2**63 - 1, 2**63, 2**64, -(2**63), -(2**63) - 1, 2**100 + 1, 10**30, 0.0, -0.0, 1.5, -2.5e-300,
    2.0**63, -(2.0**63), 2.0**63 - 1024, -(2.0**63) - 2048, 1.7976931348623157e308, 5e-324,
]
TEXTS = [
    "", "sloop", "\u00e9\x00x", "1", "2024-02-29", "2023-02-29", "0001-01-01", "0000-01-01", "9999-12-31",
    "10000-01-01", "20240229", "2024-W09-4", "2024W094", "2024-W09", "2024W09", "2024-W53-1", "2020-W53-7",
    "2024-W00-1", "2024-W01-8", "2024-060", "2024-2-9", " 2024-02-29", "2024-02-29T01:02:03Z",
    "2024-02-29t01:02:03.1234560Z", "2024-02-29 01:02:03,5+23:59", "2024-02-29T01:02:03.1234567Z",
    "2024-02-29T01:02:03", "2024-02-29T01:02Z", "2024-02-29T01:02:60Z", "2024-02-29T01:02:03+24:00",
    "2024-02-29T01:02:03+0100", "2024-02-29T01:02:03z", "0001-01-01T00:00:00+00:01", "0001-01-01T00:00:00-00:01",
    "9999-12-31T23:59:59.999999Z", "9999-12-31T23:59:59-00:01", "2024-02-29T01:02:03.Z",
]
CONTAINERS = [
    None, True, False, [], {}, [1, [2.5, {"k": "\u00e9"}], None], {"a": {"b": 2**63}, "b": [0, -0.0, 2.0**70]},
    {"a": "2024-02-29", "b": None}, {"0": 5, "a": [], "b": "2024-02-29T01:02:03Z"},
]
RAW = [
    b"", b"\xff", ESCAPE, ESCAPE + b"1 ", ESCAPE + b"-0", ESCAPE + b"NaN", ESCAPE + b"1e999",
    ESCAPE + b'{"b":1,"a":2}', ESCAPE + b'{"a":1,"a":2}', ESCAPE + b'"\\u00e9"', ESCAPE + b"\xff",
    ESCAPE + b'{"a":1}}', b"\x00\x02" + b"\x80" + b"\0" * 9, b"\x02" + number_cell(2**64)[1:],
    b"\x01" + number_cell(2**64 + 1)[1:], b"\x00" + number_cell(2.0**64)[1:], number_cell(2**64)[:-1],
    number_cell(2**64) + b"\0", number_cell(-(2**64))[:-1] + b"\0",
    *(frame(delta, number) for delta in (0, 1000, -1, 10**6) for number in range(-1, 8)),
    frame(0, 2, version=2), frame(2**63 - 1, 2), frame(-(2**63), 3), frame(0, 99), frame(0, 2) + b"\0",
]
PATHS = ["[]", '["a"]', '["a","b"]', '["b",1]', '["b",2]', "[0]", "[1,1]", '[1,1,"k"]', '["0"]', "[7]"]
FAMILIES = ("integer", "number", "boolean", "string", "link", "date", "datetime", "enum")


def cells() -> list:
    """Every representation that a cell of any codec can have, the damaged ones included."""
    numbers = [number_cell(value) for value in NUMBERS]
    escaped = [ESCAPE + canonical_json(value).encode() for value in (*NUMBERS, *TEXTS, *CONTAINERS)]
    documents = [canonical_json(value) for value in (*NUMBERS, *TEXTS[:8], *CONTAINERS)]
    deltas = [2, 3, 6, 16, 59, 3652058, 3652059, 1000, 10**6, 10**6 + 1, DAY - 10**6, 2**62, float("inf")]
    return [None, *numbers, *TEXTS, *documents, *escaped, *deltas, *RAW]


def undecided(codec: Codec, family: str, path: str, cell: object) -> bool:
    """Whether the engine leaves this call to Python: a plain instant text under another family, in a spelling
    that ``datetime.fromisoformat`` reads by its Python version's own rules. The engine refuses those."""
    return codec is Codec.DATETIME and family != "datetime" and path == "[]" and type(cell) is str


def answer(conn: sqlite3.Connection, unicode: str | None, function: str, calls) -> None:
    """Keep Python's answer to each call, or that it refuses, for ``prove-operands`` to compare."""
    conn.execute("""CREATE TABLE IF NOT EXISTS operand_answers(
      id INTEGER PRIMARY KEY, codec ANY, cid ANY, generation ANY, ordinal ANY, family ANY, path ANY, role ANY,
      cell ANY, extent ANY, component ANY, unicode TEXT, refused INTEGER NOT NULL, answer ANY) STRICT""")
    rows = []
    for call in calls:
        try:
            refused, value = 0, conn.execute(f"SELECT {function}(?,?,?,?,?,?,?,?,?,?)", call).fetchone()[0]
        except sqlite3.OperationalError:
            refused, value = 1, None
        rows.append((*call, unicode, refused, value))
    # The store's connection commits each statement by itself, so the answers take one transaction of their own.
    conn.execute("BEGIN")
    conn.executemany(f"INSERT INTO operand_answers VALUES(NULL,{','.join('?' * 13)})", rows)
    conn.execute("COMMIT")


@pytest.fixture
def answered(tmp_path):
    with closing(connection._connect(str(tmp_path / "answers.sqlite"))) as conn:
        native_metadata.install(conn, canonical=False)
        for ordinal, epoch in EPOCHS.items():
            conn.execute("INSERT INTO typed_field_epochs VALUES(?,7,?,?)", (CID, ordinal, epoch))
            conn.executemany("INSERT INTO typed_value_formats VALUES(?,7,?,?,?)",
                             [(CID, ordinal, number, canonical_json(value)) for number, value in enumerate(FORMATS, 1)])
        yield conn, tmp_path / "answers.sqlite"


def test_the_operand_function_answers_and_refuses_exactly_as_python_does(answered, built_engine):  # noqa: F811
    """Defect: a rare cell (an overflow frame, a calendar limit, a damaged escape) gets another key or no error."""
    conn, file = answered
    calls = [
        (codec.value, CID, 7, ordinal, family, path, "store", cell, 512, "key")
        for codec, family, path, cell in itertools.product(Codec, FAMILIES, PATHS, cells())
        if not undecided(codec, family, path, cell)
        for ordinal in (EPOCHS if codec in (Codec.DATE, Codec.DATETIME) and path == "[]" else (0,))
    ]
    # The other components, small byte budgets, and arguments that Python refuses.
    own = ((Codec.TEXT, "string"), (Codec.NUMBER, "number"), (Codec.DATE, "date"), (Codec.JSON, "enum"),
           (Codec.DATETIME, "datetime"), (Codec.ENUM, "enum"))
    calls += [
        (codec.value, CID, 7, 0, family, "[]", "store", cell, extent, component)
        for (codec, family), cell in itertools.product(own, cells())
        for extent in (-1, 1, 2, 9, 10, 20, 24, 400) for component in ("tag", "band", "key", "rank")
    ]
    calls += [(Codec.ENUM.value, CID, 7, 4, "enum", "[]", "store", 1, 512, "key"),
              (Codec.DATE.value, CID, 8, 0, "date", "[]", "store", 1, 512, "key"),
              ("text-v2", CID, 7, 0, "string", "[]", "store", "a", 512, "key")]
    answer(conn, None, native_operands.FUNCTION, calls)
    found = prove(built_engine, file)
    assert found.returncode == 0, found.stdout + found.stderr
    refused, given = conn.execute("SELECT sum(refused), count(*) - sum(refused) FROM operand_answers").fetchone()
    assert refused > 5000 and given > 5000, "both answers and refusals are compared"


def halfway(number: float) -> bool:
    """Whether a double lies exactly between its shortest text and the next text of that length."""
    text = Decimal(repr(number))
    return 2 * abs(Decimal(number) - text) == Decimal(1).scaleb(text.as_tuple().exponent)


def test_a_stored_number_is_spelled_as_python_spells_it(answered, built_engine):  # noqa: F811
    """Defect: the engine gives a double another shortest text than Python's ``repr``, so it takes a row that Python
    stored for damaged, and its hash over a row is not Python's. A stored text must be the engine's own to be read."""
    conn, file = answered
    draw = random.Random(1024)
    numbers = []
    for _ in range(50_000):
        # Seventeen digits, where a double can lie halfway between two texts of sixteen, and then any k/2^n.
        digits = draw.randint(2, 23)
        numbers += [draw.randint(4 * 10**16 // 5**digits, 2 * 10**17 // 5**digits) / 2**digits,
                    draw.choice((-1, 1)) * draw.getrandbits(draw.randint(1, 53)) / 2 ** draw.randint(0, 1023)]
    between = [number for number in numbers if halfway(number)]
    assert len(between) > 5000 and sum("e-" in repr(number) for number in between) > 500
    answer(conn, None, native_operands.FUNCTION, [
        (Codec.JSON.value, CID, 7, 0, "number", "[]", "store", ESCAPE + canonical_json(number).encode(), 512, "key")
        for number in numbers])
    assert conn.execute("SELECT sum(refused) FROM operand_answers").fetchone() == (0,)
    found = prove(built_engine, file)
    assert found.returncode == 0, found.stdout + found.stderr


def test_the_title_fold_agrees_on_every_code_point_and_its_contexts(answered, built_engine):  # noqa: F811
    """Defect: one character folds by another Unicode version, so a title written with it is never found."""
    conn, file = answered
    contexts = (
        lambda c: c,
        lambda c: f"a{c}\u03a3",
        lambda c: f"a\u03a3{c}b",
        lambda c: f"{c}\u03a3 {c}",
        lambda c: f"U{c}\u0323\u0301{c}",
        lambda c: unicodedata.normalize("NFD", c) + c,
    )
    # Whether these two are letters changed between Unicode versions, which decides how a capital sigma beside
    # them folds. The engine refuses a title that holds both, so these stand alone below.
    reclassed = {"\u0295", "\U0001171e"}
    characters = [c for c in map(chr, range(0x110000)) if not 0xD800 <= ord(c) < 0xE000 and c not in reclassed]
    calls = [
        (Codec.TEXT.value, CID, 7, 0, "string", "[]", "store", "|".join(map(context, characters[at:at + 512])), 1 << 20,
         "key")
        for context in contexts for at in range(0, len(characters), 512)
    ]
    calls += [
        (Codec.TEXT.value, CID, 7, 0, family, "[]", "store", text, 512, component)
        for family in ("string", "link") for component in ("tag", "band", "key")
        for text in (*reclassed, "", " \u2028\x1c A\u0301 \x85B\u200b ", "\u0130\u0131I", "\u1e9e\u00df", "\ufb01 \u01c5")
    ]
    calls += [(Codec.NUMBER.value, CID, 7, 0, "number", "[]", "store", 5, 512, "key")]
    answer(conn, title_fold.unicode_version(), title_fold.FUNCTION, calls)
    found = prove(built_engine, file)
    assert found.returncode == 0, found.stdout + found.stderr

    # A version that the engine cannot reproduce is refused, never folded by a near one.
    conn.execute("UPDATE operand_answers SET unicode='13.0.0' WHERE id = 1")
    assert prove(built_engine, file).returncode != 0

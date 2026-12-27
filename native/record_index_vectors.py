"""The sort keys that Python makes for generated values, which the engine's own unit test must make too.

`test_record_documents.py` compares the file with what this module writes. After a change of `scalar_key`, write it again
with ``PYTHONPATH=src python native/record_index_vectors.py``.
"""

from __future__ import annotations

import datetime as dt
import json
import math
import random
import struct
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from evermatter.query_engine import scalars

FILE = Path(__file__).parent / "read-engine/src/record/index_vectors.txt"

_WHOLE = [0, 1, -1, 7, 10, 100, -100, 2**53 + 1, -(2**53) - 1, 2**63 - 1, -(2**63), 2**63, -(2**63) - 1, 10**19, -(10**30), 2**200]
_FLOATS = [0.0, -0.0, 0.1, -0.1, 0.5, 2.0, 1e15, 1e16, 1e22, -1e22, 1.5e300, 1.7976931348623157e308, 5e-324, -5e-324, 1e-7, 123456.789]
_TEXTS = ["", " ", "a", "A", "Étude", "e\u0301", "a\0b", "\0", "\U00010348", "\ue000", "\uffff", "\"\\\n", "[[Quay|the quay]]", "2026-01-02"]
_DAYS = [
    "2026-01-02", "0001-01-01", "9999-12-31", "2024-02-29", "20260102", "2026-W01-2", "2026W012", "2026-W01", "2026W01", "2020-W53-7",
    # Python refuses each of these.
    "", "2026-02-29", "2026-13-01", "0000-01-01", "2026-1-2", "2026-01-02T00:00:00Z", "2026-W54-1", "2026-W01-8", " 2026-01-02",
    "\u0662\u0660\u0662\u0666-\u0660\u0661-\u0660\u0662", "soon",
]
#: Hour 24 is left out: some Pythons take it. The engine refuses it, and Python then saves the row.
_INSTANTS = [
    "2026-01-02T03:04:05Z", "2026-01-02t03:04:05Z", "2026-01-02 03:04:05Z", "2026-01-02T03:04:05+02:00", "2026-01-02T03:04:05-00:00",
    "2026-01-02T03:04:05.5Z", "2026-01-02T03:04:05,120+02:00", "2026-01-02T03:04:05.123456Z", "2026-01-02T03:04:05.123456000-23:59",
    "0001-01-01T00:00:00Z", "9999-12-31T23:59:59.999999Z", "0001-01-01T00:00:00-14:00", "9999-12-31T23:59:59+14:00",
    # Python refuses each of these, though a field takes some of them.
    "2026-01-02T03:04:05", "2026-01-02T03:04", "2026-01-02T03:04Z", "2026-01-02", "20260102T030405Z", "2026-01-02T03:04:05.1234567Z",
    "2026-01-02T03:04:05+02", "2026-01-02T03:04:05+0200", "2026-01-02T03:04:05+02:00:15", "2026-01-02T03:04:05+24:00",
    "2026-01-02T03:04:05.Z", "2026-01-02T03:04:05z", "2026-01-02T03:04:60Z", "2026-02-29T03:04:05Z",
    "0001-01-01T00:00:00+14:00", "9999-12-31T23:59:59-14:00", "2026-01-02_03:04:05Z", "2026-W01-2T03:04:05Z", "",
]
#: One value of each type that JSON has, so that each kind also meets the values that are not its own.
_STRANGE = [True, False, 3, 2.5, "x", [], ["x"], {}, {"x": 1}]


def _drawn() -> dict[str, list[Any]]:
    draw = random.Random(1)

    def number() -> float:
        while not math.isfinite(value := struct.unpack("<d", draw.randbytes(8))[0]):
            pass
        return value

    def instant() -> str:
        moment = dt.datetime(1, 1, 2) + dt.timedelta(seconds=draw.randrange(315_000_000_000))
        fraction = draw.choice(["", *(mark + "".join(draw.choices("0123456789", k=draw.randint(1, 6))) for mark in ".,")])
        offset = draw.choice(["Z", f"{draw.choice('+-')}{draw.randrange(24):02d}:{draw.randrange(60):02d}"])
        return f"{moment:%m-%dT%H:%M:%S}".join((f"{moment.year:04d}-", f"{fraction}{offset}"))

    letters = "aZ0 -\0\x7f\u00e9\u0301\u4e00\ud7ff\ue000\uffff\U00010000\U0010ffff"
    whole = [*_WHOLE, *(draw.choice((1, -1)) * draw.getrandbits(draw.choice((8, 40, 63, 64, 120))) for _ in range(30))]
    floats = [*_FLOATS, *(number() for _ in range(30)), *(round(draw.uniform(-1e6, 1e6), draw.randint(0, 3)) for _ in range(20))]
    texts = [*_TEXTS, *("".join(draw.choices(letters, k=draw.randint(1, 12))) for _ in range(20))]
    return {
        "boolean": [], "integer": whole, "number": [*whole, *floats], "string": texts, "link": texts,
        "enum": [*whole[:20], *floats[:20], *texts[:20]],
        "date": [*_DAYS, *(dt.date.fromordinal(draw.randint(1, dt.date.max.toordinal())).isoformat() for _ in range(20))],
        "datetime": [*_INSTANTS, *(instant() for _ in range(40))],
    }


def lines() -> Iterator[str]:
    """Each value with its type and its key, which is null where Python refuses the value."""
    drawn = _drawn()
    assert drawn.keys() == scalars.SCALAR_TYPES
    for kind, values in drawn.items():
        for value in (scalars.MISSING, None, *values, *_STRANGE):
            try:
                key = [*scalars.scalar_key(value, kind)]
            except scalars.ScalarValueError:
                key = None
            given = {} if value is scalars.MISSING else {"value": value}
            yield json.dumps({"type": kind, **given, "key": key}, ensure_ascii=False, separators=(",", ":"))


if __name__ == "__main__":
    FILE.write_text("".join(f"{line}\n" for line in lines()), encoding="utf-8")

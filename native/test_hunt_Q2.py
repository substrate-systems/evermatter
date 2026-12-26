"""Hunt for datasets that the read engine answers otherwise than Python does.

Python is the oracle. For the same store and the same call the engine gives the same bytes, or it refuses by name and
Python does the work. Each test but the last holds one difference that the engine once had, and its docstring says what
a person saw. The last test writes files and calls from a fixed seed and compares both sides.

``PYTHONPATH=src:tests:benchmarks:native pytest -p conftest native/test_hunt_Q2.py`` runs them.
``EVERMATTER_HUNT_SECONDS`` and ``EVERMATTER_HUNT_SEED`` give the generator another run in each layout.
"""

from __future__ import annotations

import asyncio
import collections
import json
import os
import random
import struct
import subprocess
import threading
import time
from pathlib import Path

import pytest
from test_dataset_parity import LAYOUTS, coordinator_url, datasets  # noqa: F401
from test_hunt_Q1 import mounted
from test_read_engine import built_engine, engine, release, runtime_dir  # noqa: F401
from test_read_page_parity import derived, save
from test_search_parity import serving

from evermatter import commands, query_compat, query_data
from evermatter.governance import lifecycle, policy

SECONDS = float(os.environ.get("EVERMATTER_HUNT_SECONDS", "20"))
SEED = os.environ.get("EVERMATTER_HUNT_SEED", "harbour ledger")

pytestmark = pytest.mark.timeout(400 + 3 * SECONDS)


def said(reply) -> tuple:
    return reply.status, reply.reason, reply.reply


@LAYOUTS
def test_a_file_that_its_page_binds_to_a_container_stays_withheld(datasets):  # noqa: F811
    """A person asks for the rows of a table whose own page claims a container that does not vouch for it. Evermatter
    says that the path does not exist, whoever asks. The engine showed every row. A page without a claim changes nothing."""
    bound = {"path": datasets.write("oak planks.csv", "plank,width\nlong oak,12\n")}
    free = {"path": datasets.write("ash planks.csv", "plank,width\nlong ash,9\n")}
    datasets.same(bound, "a table without a page")

    async def ask():
        # The engine reads the store only while the service runs.
        async with serving():
            await asyncio.to_thread(save, datasets.root, f"{free['path']}.md", "---\ntype: source\n---\n\n# Ash planks\n")
            await derived(datasets.root, f"{free['path']}.md")
            page = f"{bound['path']}.md"
            text = "---\ntype: source\ncontainer_member: moved here\n---\n\n# Oak planks\n"
            await asyncio.to_thread(save, datasets.root, page, text)
            await derived(datasets.root, page)
            datasets.same(free, "a table whose page makes no claim")
            return datasets.engine(bound)

    reply = asyncio.run(ask())
    with pytest.raises(ValueError, match="NOT_FOUND"):
        commands.op_query_dataset(datasets.root, **bound)
    assert not reply.served, f"the engine shows a withheld file: {said(reply)}"


@LAYOUTS
def test_a_table_on_another_mount_is_left_to_python(datasets, request):  # noqa: F811
    """A folder of tables is mounted at its place once more. Evermatter opens no file across a mount, since a private
    folder can be mounted at an open place. The engine compared only the device, which such a mount shares."""
    if not mounted(request):
        return
    args = {"path": datasets.write("oak planks.csv", "plank,width\nlong oak,12\n")}
    datasets.same(args, "a table on the vault's own mount")
    folder = datasets.root / datasets.folder
    subprocess.run(["mount", "--bind", folder, folder], check=True)
    try:
        datasets.refused(args, "vault_layout", "a table on another mount")
    finally:
        subprocess.run(["umount", "-l", folder], check=True)


@LAYOUTS
def test_a_file_withheld_during_the_call_is_not_shown(datasets, monkeypatch):  # noqa: F811
    """A deletion marker lands while a long profile runs. Evermatter looks again before it answers, and says that the
    path does not exist. The engine looked once, before it read, and showed the profile after the marker landed."""
    header = ",".join(f"shelf {at}" for at in range(100))
    path = datasets.write("long shelves.csv", f"{header}\n" + (",".join(["x1"] * 100) + "\n") * 9_990)
    args = {"path": path, "aggregate": "profile"}
    # A marker that cannot be verified withholds every path: `lifecycle.FAIL_CLOSED_TOMBSTONE`.
    aside = datasets.root.parent / "marker aside"
    aside.mkdir()
    (aside / "unverified marker.json").write_text("{}")
    folder = policy.governance_root(datasets.root) / lifecycle.TOMBSTONE_DIR
    folder.parent.mkdir(exist_ok=True)
    assert not folder.exists()

    evaluate = query_data.evaluate_rows

    def lands_first(*given, **named):
        aside.rename(folder)
        return evaluate(*given, **named)

    with monkeypatch.context() as patch:
        patch.setattr(query_data, "evaluate_rows", lands_first)
        with pytest.raises(ValueError, match="NOT_FOUND"):
            commands.op_query_dataset(datasets.root, **args)
    folder.rename(aside)

    started = time.monotonic()
    assert datasets.quick(args).served
    took = time.monotonic() - started
    answers = []

    def ask() -> None:
        reply = datasets.quick(args)
        answers.append((reply, time.monotonic()))

    asking = threading.Thread(target=ask)
    asking.start()
    time.sleep(took / 2)
    aside.rename(folder)
    landed = time.monotonic()
    asking.join()
    [(reply, answered)] = answers
    assert landed < answered, "the marker landed after the answer: nothing was tested"
    assert not reply.served, f"the engine answered {answered - landed:.2f} s after the file was withheld"


@pytest.mark.skipif(not Path("/proc/self/status").exists(), reason="reads the peak memory from /proc")
@LAYOUTS
def test_a_long_column_name_is_not_kept_once_for_each_row(datasets, engine):  # noqa: F811
    """A person asks how many rows a small table has, whose only column name is very long. The answer was right, but the
    engine kept the name once for each row, so its memory grew with the rows times the length of the name."""

    def peak() -> int:
        status = Path(f"/proc/{engine[0].pid}/status").read_text()
        return int(status.split("VmHWM:")[1].split()[0]) // 1024

    path = datasets.write("long name.csv", "n" * 60_000 + "\n" + "1\n" * 9_990)
    before = peak()
    datasets.same({"path": path, "aggregate": "count"}, "a long column name")
    assert peak() - before < 100, f"the engine's peak memory went from {before} MB to {peak()} MB"


@LAYOUTS
def test_a_text_filter_beside_a_number_past_the_largest_float(datasets):  # noqa: F811
    """A row holds a whole number of 310 digits, and a filter compares its column with a word. Python ends with
    "int too large to convert to float". The engine said that no row matches."""
    path = datasets.write("star counts.json", json.dumps([{"count": 10**309}]))
    args = {"path": path, "filters": [{"column": "count", "op": "eq", "value": "many stars"}]}
    with pytest.raises(OverflowError):
        commands.op_query_dataset(datasets.root, **args)
    reply = datasets.engine(args)
    assert not reply.served, f"Python has no answer, the engine gives one: {said(reply)}"


@LAYOUTS
def test_an_operator_given_as_an_object(datasets):  # noqa: F811
    """A client sends a filter's operator as `{"eq": null}`. Python ends with a type error. The engine took it for
    `eq` and answered, so a malformed call looked like a good one."""
    path = datasets.write("garden tools.json", json.dumps([{"tool": "hand rake"}]))
    args = {"path": path, "filters": [{"column": "tool", "op": {"eq": None}, "value": "hand rake"}]}
    with pytest.raises(TypeError):
        commands.op_query_dataset(datasets.root, **args)
    reply = datasets.engine(args)
    assert not reply.served, f"Python has no answer, the engine gives one: {said(reply)}"


PIECES = (
    "", " ", "a", "A", "date", "é", "e\u0301", "É", "İ", "ı", "Σ", "ς", "ß", "ẞ", "ſ", "\u212a", "ǅ", "Ꭰ", "ꭰ", "ა", "Я",
    "港", "عمق", "\u200d", "\u200b", "\ufeff", "\u00a0", "\u2028", "\x85", "\x1c", "\x00", "\x7f", "\u3000", "\ue000", "😀",
    "\u0378", "\n", "\r", "\r\n", "\t", "\x0b", "'", '"', "\\", "/", "-", ".", ",", ":", "**", "None", "True", "null", "nan",
    "inf", "1e5", "0x1", "[", "}",
)
NUMBERS = (
    "0", "1", "12", "2024", "007", "+3", "-4", "-0", "0,4", "1.234,5", "1,234.5", "3.", ".5", "1.5", "٥", "²", "½", "५",
    "9" * 25, "9" * 320, "0.1", "9007199254740993", "9223372036854775808",
)
DATES = (
    "2024-01-01", "2023-12", "2024", "2024-01-01T00:00:00Z", "2023-12-31T23:59:59.999999-12:00", "1/2/2024", "12-3",
    "2024/1/1", "٢٠٢٤-٠١", "2024-01-1",
)
BEFORE = ("", "", "<", ">", "≤", "~", "< ", ">=  ", "<\u00a0", "\x1c")
AFTER = ("", "", " m²", "kg", " %", "-7", "/2", ",", ".", "٥", ",5", "e5", "_0")
NAMES = (
    "date", "a", "b", "a.b", "", "value", "Date", "due DATE", "0", "-1", "null", "None", "rows", "items", "e\u0301", "é",
    "x\ny", "**x**", "k\0", "İdate", "1_0", " a ", "Σ", "result",
)
FLOATS = (
    692861481143426.25, 2.0**-25, 65537 / 131072, 5e-324, 1.7976931348623157e308, 1e16, 1e22, 1e23, 0.1, 0.3, 1e-5, 1e-4,
    -0.0, 2.675, 4503599627370.625,
)
WHOLE = (0, 1, -1, 2, 7, 10, 2024, 2**53 + 1, 2**63 - 1, -(2**63), 2**63, 2**64, 10**30, 10**300)
RECORD_PATHS = ("a.b", "x.1", "x.-1", "x. 1", "x.+1", "x.٠", "x.0", "a", "x", "x.0_1")


class Hunt(random.Random):
    """Files with awkward names and values, and calls that ask for those names and values."""

    def text(self) -> str:
        kind = self.random()
        if kind < 0.4:
            return self.choice(BEFORE) + self.choice(NUMBERS) + self.choice(AFTER)
        if kind < 0.5:
            return self.choice(DATES)
        if kind < 0.53:
            return self.choice(PIECES) * self.choice((40, 700, 3000))
        return "".join(self.choice(PIECES) for _ in range(self.randint(1, 4)))

    def number(self) -> float:
        kind = self.random()
        if kind < 0.5:
            return self.choice(WHOLE)
        if kind < 0.65:
            return self.choice(FLOATS)
        if kind < 0.8:
            return round(self.uniform(-1000, 1000), self.randrange(4))
        if kind < 0.9:
            return self.getrandbits(53) / 2 ** self.randrange(1, 60)
        [value] = struct.unpack("<d", self.randbytes(8))
        return value if abs(value) <= FLOATS[4] else 1.5

    def value(self, depth: int = 0):
        kind = self.random()
        if depth < 3 and kind < 0.15:
            return [self.value(depth + 1) for _ in range(self.randrange(4))]
        if depth < 3 and kind < 0.28:
            return {self.choice(NAMES): self.value(depth + 1) for _ in range(self.randrange(4))}
        if kind < 0.4:
            return self.choice((None, True, False, ""))
        return self.text() if kind < 0.72 else self.number()

    def again(self):
        """Mostly a value that the file holds: only equal values reach the ties and the groups."""
        value = self.choice(self.values) if self.random() < 0.7 else self.value()
        return str(value)[:4000] if self.random() < 0.08 else value

    def written(self, value) -> str:
        """JSON with keys twice, spaces and other spellings."""
        def gap() -> str:
            return self.choice(("", "", "", " ", "\n", "\r\n"))

        if isinstance(value, dict):
            items = list(value.items())
            if items and self.random() < 0.1:
                items.insert(self.randrange(len(items) + 1), (self.choice(items)[0], self.value(3)))
            return "{" + ",".join(f"{gap()}{self.written(key)}{gap()}:{self.written(held)}" for key, held in items) + "}"
        if isinstance(value, list):
            return "[" + ",".join(gap() + self.written(held) + gap() for held in value) + "]"
        if isinstance(value, float) and self.random() < 0.3:
            return repr(value).upper().replace("E+", self.choice(("E", "e+", "E+0")))
        return json.dumps(value, ensure_ascii=isinstance(value, str) and self.random() < 0.3)

    def table(self) -> list[list]:
        self.values = [self.value() for _ in range(self.choice((3, 8, 30)))]
        self.names = [self.choice(NAMES) for _ in range(self.choice((1, 2, 3, 5)))]
        self.record_path = None
        return [[self.again() for _ in self.names] for _ in range(self.choice((0, 1, 2, 5, 12, 40, 200)))]

    def json_file(self) -> str:
        rows = [{name: value for name, value in zip(self.names, row, strict=True) if self.random() < 0.9}
                for row in self.table()]
        for _ in range(self.choice((0, 0, 0, 1, 2))):
            rows.insert(self.randrange(len(rows) + 1), self.again())
        kind, whole = self.random(), rows
        if kind < 0.15:
            whole = {self.choice(NAMES): self.again(), self.choice(("rows", "items", "data", "result", "entries")): rows}
        elif kind < 0.25:
            whole, self.record_path = {"a": {"b": rows}, "x": [1, rows]}, self.choice(RECORD_PATHS)
        text = self.written(whole)
        if self.random() < 0.04:
            text = self.choice(("\ufeff" + text, text + " x", text[:-1], text + "\n\n", "[" * 101 + "1" + "]" * 101))
        return text

    def csv_file(self, delimiter: str) -> str:
        rows = self.table()
        if self.random() < 0.25:
            marks = ('"', '"', delimiter, delimiter, "\r", "\n", "\r\n", "a", "1", " ", "é", "\0", '""', "\x85")
            return "".join(self.choice(marks) for _ in range(self.randrange(60)))

        def cell(value) -> str:
            text, kind = "" if value is None else str(value)[:5000], self.random()
            if kind > 0.1 and (kind < 0.3 or any(mark in text for mark in '"\r\n' + delimiter)):
                return '"' + text.replace('"', '""') + '"'
            return text

        lines = []
        for row in [self.names, *rows]:
            cells = [*row, *(self.again() for _ in range(self.choice((0, 0, 0, 0, 1, 3))))]
            if self.random() < 0.1:
                cells = cells[:self.randrange(len(cells) + 1)]
            lines.append(delimiter.join(map(cell, cells)) + self.choice(("\n", "\n", "\n", "\r\n", "\r", "\n\n")))
        text = self.choice(("", "", "", "", "\ufeff")) + "".join(lines)
        return text if self.random() < 0.9 else text[:self.randrange(len(text) + 1)]

    def column(self) -> str:
        kind = self.random()
        if kind < 0.85:
            return self.choice(self.names) + ("" if kind < 0.7 else "." + self.choice(NAMES))
        return self.choice(NAMES)

    def filter(self) -> dict:
        operator, value = self.choice(sorted(query_compat.OPS)), self.again()
        if operator in ("in", "nin") and self.random() < 0.7:
            value = [self.again() for _ in range(self.randrange(5))]
        elif isinstance(value, str) and self.random() < 0.3:
            part = value[:self.randint(0, len(value))]
            value = self.choice((part, part.upper(), part.lower()))
        given = {"column": self.column(), "op": operator, "value": value}
        if self.random() < 0.08:
            del given[self.choice(("op", "value"))]
        return given

    def call(self) -> dict:
        args = {}
        if self.record_path is not None:
            args["record_path"] = self.record_path
        if self.random() < 0.6:
            args["filters"] = [self.filter() for _ in range(self.choice((1, 1, 1, 2, 3)))]
        for name in ("date_from", "date_to"):
            if self.random() < 0.2:
                args[name] = self.choice(DATES + NUMBERS)
        if self.random() < 0.15:
            args["date_column"] = self.column()
        if self.random() < 0.45:
            kind = self.choice(("count", "profile", "min", "max", "sum", "avg", "latest", "distinct", "group"))
            return {**args, "aggregate": kind if kind in ("count", "profile") else f"{kind}:{self.column()}"}
        if self.random() < 0.6:
            args["sort_by"] = self.column()
        if self.random() < 0.5:
            args["descending"] = True
        if self.random() < 0.4:
            args["columns"] = [self.column() for _ in range(self.randint(0, 4))]
        if self.random() < 0.4:
            args["limit"] = self.choice((0, -1, 1, 3, None, 1000, 5000, 2**40))
        if self.random() < 0.3:
            args["offset"] = self.choice((-5, 0, 1, 2, 30, 2**40))
        return args


@LAYOUTS
def test_generated_files_and_calls(datasets, layout):  # noqa: F811
    """What the engine answers is what Python answers, and it answers most of what Python does."""
    hunt = Hunt(f"{SEED} {layout.value}")
    tally: collections.Counter[str] = collections.Counter()
    end = time.monotonic() + SECONDS
    while time.monotonic() < end:
        suffix = hunt.choice(("json", "json", "csv", "tsv"))
        text = hunt.json_file() if suffix == "json" else hunt.csv_file("," if suffix == "csv" else "\t")
        path = datasets.write(f"harbour ledger.{suffix}", text)
        for _ in range(12):
            args = {"path": path, **hunt.call()}
            started = time.monotonic()
            reply = datasets.quick(args)
            took = time.monotonic() - started
            try:
                # The whole command only decides access besides, and takes most of the time: one call in ten goes there.
                whole = hunt.random() < 0.1
                answer = (commands.op_query_dataset(datasets.root, **args) if whole
                          else query_data.query_data(datasets.root, **args).as_dict())
                oracle = json.dumps(answer, ensure_ascii=False)
            except Exception as error:  # noqa: BLE001 - each error of Python is one that the engine must not answer
                oracle = repr(error)
            case = f"{SEED!r}, {layout.value}: {text!r}\n{args!r}\n"
            assert reply.status in ("served", "not_served"), f"{case}{reply.status} {reply.reason}"
            assert took < 1, f"{case}{took:.1f} s"
            if reply.served:
                assert json.dumps(reply.reply, ensure_ascii=False) == oracle, case
                tally["compared"] += 1
                tally[f"compared {suffix}"] += 1
                tally[args.get("aggregate", "rows").split(":")[0]] += 1
            else:
                assert reply.reason in ("args_unported", "page_unported"), f"{case}{reply.reason}"
                tally[reply.reason] += 1
    print(dict(tally))
    kinds = ("rows", "count", "profile", "min", "max", "sum", "avg", "latest", "distinct", "group")
    for shape in ("compared json", "compared csv", "compared tsv", *kinds):
        assert tally[shape], f"{shape}: nothing was compared: {dict(tally)}"
    assert tally["compared"] > tally["args_unported"] + tally["page_unported"], dict(tally)

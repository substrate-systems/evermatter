"""Query datasets through Python and through the built read engine, and compare the replies.

Python is the oracle: a query that the engine serves gives the reply of `commands.op_query_dataset` byte for byte, as the
worker's MCP library hands it out, and each other query is refused with its named reason. The last test compares generated files and calls with a fixed seed.

``PYTHONPATH=src:tests:benchmarks:native pytest -p conftest native/test_dataset_parity.py``
"""

from __future__ import annotations

import collections
import csv
import io
import json
import os
import random
from pathlib import Path

import pytest
from pydantic_core import to_jsonable_python
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_read_engine import PATIENT, built_engine, engine, release, runtime_dir  # noqa: F401
from test_read_page_parity import engine_read, owner_frame, same_reply, store_vault

from evermatter import (
    access,
    commands,
    init,
    kbdir,
    originals,
    query_compat,
    query_data,
    read_engine_client,
    read_engine_dataset_state,
    read_gate,
)
from evermatter.governance import lifecycle, policy

pytestmark = pytest.mark.timeout(400)

LAYOUTS = pytest.mark.parametrize("layout", [kbdir.Layout.NESTED, kbdir.Layout.ROOT], ids=["nested", "root"])

LEVELS = (
    "date,measure,value,unit,ref_range\n"
    "2015-02,silt,310,cm,100 - 500\n"
    "2024-07,silt,84,cm,80 - 400\n"
    '2024-07,salt,"<0,4",kg,<5\n'
    "2025-05,salt,0.43,kg,<5\n"
    "2019-08,swell,160,mm,120 - 180\n"
)


class Datasets:
    """A vault's datasets, asked of both readers."""

    def __init__(self, root: Path, client: read_engine_client.ReadEngineClient):
        self.root, self.client = root, client
        self.folder = kbdir.managed_join("Evidence/Harbour")
        (root / self.folder).mkdir(parents=True, exist_ok=True)
        store = owner_frame(root)["store"]
        read_gate.publish(root, (store["store_id"], store["instance_id"], 1))
        self.served = 0
        self.kept = None

    def write(self, name: str, content: str | bytes) -> str:
        rel = f"{self.folder}/{name}"
        (self.root / rel).write_bytes(content if isinstance(content, bytes) else content.encode("utf-8"))
        return rel

    def engine(self, args: dict, **frame) -> read_engine_client.EngineReply:
        def state(read: dict) -> dict:
            return {**read, "dataset": read_engine_dataset_state.dataset_frame_state(self.root)}

        given = frame.pop("state", lambda whole: whole)
        return engine_read(self.client, self.root, args, op="dataset", state=lambda read: given(state(read)), **frame)

    def quick(self, args: dict) -> read_engine_client.EngineReply:
        """The same with one frame for many calls: nothing that it states changes between them."""
        if self.kept is None:
            self.kept = owner_frame(self.root)
            self.kept["state"]["dataset"] = read_engine_dataset_state.dataset_frame_state(self.root)
        return self.client.request("dataset", args, **self.kept)

    def same(self, args: dict, shape: str, reply: read_engine_client.EngineReply | None = None,
             oracle: dict | None = None) -> dict:
        """Python's reply, once the engine has given the same one."""
        oracle = oracle or commands.op_query_dataset(self.root, **args)
        reply = reply or self.engine(args)
        # The library names the key `None` of a row that is longer than its header, and `json.dumps` would name it otherwise.
        sent = to_jsonable_python(oracle)
        same_reply(sent, reply, shape)
        assert json.dumps(reply.reply, ensure_ascii=False) == json.dumps(sent, ensure_ascii=False), shape
        assert [(record["path"], record["unit"], record["whole"]) for record in reply.records] == [
            (args["path"], args["path"], True)], shape
        self.served += 1
        return oracle

    def refused(self, args: dict, reason: str, shape: str, **frame) -> None:
        reply = self.engine(args, **frame)
        assert (reply.status, reply.reason, reply.reply) == ("not_served", reason, None), shape


@pytest.fixture
def datasets(tmp_path, monkeypatch, coordinator_url, engine, layout):  # noqa: F811
    monkeypatch.setattr(init, "NEW_VAULT_LAYOUT", layout)
    client = read_engine_client.ReadEngineClient(engine[1], **PATIENT)
    client.reopen_store(1)
    with store_vault(tmp_path, monkeypatch, coordinator_url) as root:
        assert kbdir.bound().layout is layout
        yield Datasets(root, client)


@LAYOUTS
def test_json_rows_are_the_ones_python_gives(datasets):
    levels = [
        {"date": "2024-07-15", "measure": "silt", "value": 84, "by": {"name": "Kai", "at": [1, "x"]}},
        {"date": "2025-05-10", "measure": "wind", "value": "310,5 kg", "extra": None},
        {"measure": "swell", "value": 1.0, "by": {"name": "Ann's"}},
    ]
    rel = datasets.write("levels.json", json.dumps(levels))
    calls = {
        "whole": {},
        "equal": {"filters": [{"column": "measure", "value": "silt"}]},
        "nested column": {"filters": [{"column": "by.name", "op": "eq", "value": "Kai"}], "columns": ["by.name", "by.at.-1"]},
        "list as text": {"filters": [{"column": "by.at", "op": "eq", "value": "[1, 'x']"}]},
        "list in a list": {"filters": [{"column": "by.at", "op": "in", "value": [[1, "x"]]}]},
        "object as text": {"filters": [{"column": "by", "op": "contains", "value": '"Ann\'s"'}]},
        "object in a filter": {"filters": [{"column": "by", "op": "eq", "value": {"name": "Ann's"}}]},
        "order": {"sort_by": "value"},
        "order reversed": {"sort_by": "value", "descending": True},
        "order by an object": {"sort_by": "by"},
        "page": {"limit": 1, "offset": 1},
        "limit 0": {"limit": 0}, "limit none": {"limit": None}, "limit below 0": {"limit": -3},
        "offset below 0": {"offset": -3}, "offset past the end": {"offset": 2**62},
        "date range": {"date_from": "2024", "date_to": "2024-12"},
        "date range of a column": {"date_from": "B", "date_column": "measure"},
        "one column twice": {"columns": ["value", "value", "nothing"]},
        "no columns": {"columns": [], "filters": [], "sort_by": "", "record_path": "", "date_from": ""},
    }
    for shape, args in calls.items():
        datasets.same({"path": rel, **args}, shape)
    rows = {
        "duplicate keys": '[{"a": 1, "b": 2, "a": 3}, {"b": 1, "b": 2}]',
        "numbers": '[{"n": 1.0}, {"n": 1}, {"n": -0}, {"n": -0.0}, {"n": 1e16}, {"n": 1E-5}, {"n": 9223372036854775807}]',
        "scalars": '["skip", 1, null, [2], {"value": "root"}]',
        "root object": '{"value": "root", "rows": 5}',
        "record keys": '{"items": [1], "result": {"a": 1}, "data": [{"a": 1}, {"a": 2}]}',
        "empty": "[]", "empty object": "{}",
        "pairs of surrogates": r'[{"a": "\ud83d\ude00", "b": "\u0000\u007f\u2028"}]',
        "a line per value": "[\r\n\t1 ,\n2 ]\n",
        "late column": json.dumps([{"a": 1}] * query_data.INFERENCE_ROWS + [{"late": 1}]),
        "early column": json.dumps([{"a": 1}] * (query_data.INFERENCE_ROWS - 1) + [{"late": 1}]),
    }
    for shape, text in rows.items():
        args = {"path": datasets.write("rows.json", text), "limit": 1000}
        datasets.same(args, shape)
        datasets.same({**args, "sort_by": "n", "date_from": "2020"}, shape)
    deep = datasets.write("deep.json", json.dumps({"sections": {"log": [{"by": {"name": "Kai"}}]}, "lists": [[1], [2]]}))
    datasets.same({"path": deep, "record_path": "sections.log", "columns": ["by.name"]}, "record path")
    datasets.same({"path": deep, "record_path": "lists.-1"}, "record path through a list")
    assert datasets.served == len(calls) + 2 * len(rows) + 2


@LAYOUTS
def test_a_reply_near_its_cap_is_cut_where_python_cuts_it(datasets):
    cap = query_data.MAX_RESPONSE_BYTES
    many = datasets.write("many.json", json.dumps([{"value": "é" * 25, "n": at} for at in range(1000)]))
    whole = datasets.same({"path": many, "limit": 1000}, "many rows")
    assert whole["truncated"] and 0 < whole["returned"] < 1000
    for room in (*range(190, 240), 100_000):
        rel = datasets.write("edge.json", json.dumps([{"value": "x" * max(1, cap - room)}, 1]))
        datasets.same({"path": rel}, f"one row with {room} to spare")
    key = "x" * cap
    for length in (cap, cap - 180, cap - 160, cap - 140):
        rel = datasets.write("long-key.json", json.dumps({key[:length]: [1]}))
        datasets.same({"path": rel, "record_path": key[:length]}, "a long record path")


@LAYOUTS
def test_csv_rows_are_the_ones_python_gives(datasets):
    for suffix, delimiter in (("csv", ","), ("TSV", "\t")):
        def text(source: str, delimiter: str = delimiter) -> str:
            return source.replace("|", delimiter)

        levels = datasets.write(f"levels.{suffix}", LEVELS.replace(",", delimiter) if delimiter == "\t" else LEVELS)
        calls = {
            "whole": {},
            "equal": {"filters": [{"column": "measure", "op": "eq", "value": "silt"}]},
            "below": {"filters": [{"column": "measure", "value": "salt"}, {"column": "value", "op": "lt", "value": 0.41}]},
            "range": {"date_from": "2024-01", "date_to": "2024-12"},
            "columns": {"columns": ["date", "value"], "limit": 2},
            "order": {"sort_by": "value", "descending": True, "offset": 1},
            "record path": {"record_path": "ignored"},
        }
        for shape, args in calls.items():
            datasets.same({"path": levels, **args}, shape)
        files = {
            "short and long rows": "a|b\n1\n1|2|3|4\n",
            "blank lines": "a|b\n\n\r\n\r1|2\n\n",
            "a blank header": "\n1|2\n3\n",
            "no byte": "", "one line end": "\n", "a header alone": "a|b",
            "equal names": "a|b|a\n1|2|3\n1|2\n1\n",
            "a dot in a name": "a.b|a\n1|2\n",
            "quotes": 'a|"b ""c"""\n"1\r\n2"|x"y"\n"z"w|"" \n',
            "open quotes": 'a|b\n1|"2\n3',
            "a mark": "\ufeffa|b\n1|2\n",
            "line ends": "a|b\r1|2\r\n3|4\n5|6",
            "an empty field alone": 'a\n""\n \n',
            "a null byte": "a|b\n1\0|2\n",
            "separators that end no line": "a|b\n1\u2028|\x0b\x1e2\x85\n",
        }
        for shape, source in files.items():
            rel = datasets.write(f"rows.{suffix}", text(source))
            for args in ({}, {"columns": ["a", "a.b", "null", "None"]}, {"sort_by": "a", "descending": True, "date_from": "2"}):
                datasets.same({"path": rel, **args}, f"{suffix}: {shape} {args}")
    limit = csv.field_size_limit()
    datasets.same({"path": datasets.write("wide.csv", f"a\n{'é' * limit}\n")}, "the longest field")
    past = {"path": datasets.write("wide.csv", f"a\n{'é' * (limit + 1)}\n")}
    with pytest.raises(csv.Error):
        commands.op_query_dataset(datasets.root, **past)
    datasets.refused(past, "args_unported", "a longer field")
    full = datasets.write("full.csv", "n\n" + "1\n" * query_data.MAX_PARSED_ROWS)
    datasets.same({"path": full, "limit": 5000}, "as many rows as Python parses")
    datasets.refused({"path": datasets.write("full.csv", "n\n" + "1\n" * (query_data.MAX_PARSED_ROWS + 1))}, "args_unported",
                     "one row more")
    datasets.refused({"path": datasets.write("rest.csv", "None\n1,2\n")}, "page_unported", "two keys that go out alike")
    datasets.same({"path": datasets.write("rest.csv", "null\n1,2\n")}, "a column called null beside the rest of its row")


@LAYOUTS
def test_aggregates_and_profiles_are_the_ones_python_gives(datasets):
    def aggregated(args: dict, shape: str) -> None:
        datasets.same(args, shape, datasets.quick(args))

    mixed = [
        {"n": "1,5 kg", "d": "2024-07", "o": {"b": 1, "a": [2.0, None]}, "t": "x"},
        {"n": 0.1, "d": "2025-01", "o": {"a": [2.0, None], "b": 1}, "t": ""},
        {"n": 0.2, "d": None, "o": '{"a": 1}', "t": True, "empty": None},
        {"n": 1e16, "d": "2025-01", "o": [], "t": "True"}, {"n": -1e16, "t": 1}, {"n": True, "t": 1.0}, {"n": "2024-01", "t": "1"},
    ]
    files = [
        datasets.write("levels.csv", LEVELS),
        datasets.write("mixed.json", json.dumps(mixed)),
        datasets.write("many.csv", "category,amount,due date\n" + "".join(f"c{at % 57},{at / 7},{at}\n" for at in range(400))),
        datasets.write("names.csv", "a\"b,it's,\u00e9t\u00e9\u00a0\n1,2,3\n"),
        datasets.write("empty.csv", ""), datasets.write("bare.csv", "a,date\n"), datasets.write("twice.csv", "a,a\n1,2\n"),
        datasets.write("root.json", '{"value": "root"}'), datasets.write("zero.json", '[{"n": -0.0}, {"n": 0.0}]'),
    ]
    columns = ["value", "measure", "date", "n", "d", "o", "o.a", "t", "category", "amount", "", "it's", 'a"b', "\u00e9t\u00e9\u00a0"]
    for rel in files:
        for asked in ("count", " count ", "profile", "\tprofile\n"):
            datasets.same({"path": rel, "aggregate": asked}, asked)
        for function in ("min", "max", "sum", "avg", "latest", "distinct", "group"):
            for column in columns:
                aggregated({"path": rel, "aggregate": f" {function} : {column}"}, f"{function} of {column}")
        aggregated({"path": rel, "aggregate": "latest:n", "date_column": "t", "date_from": "0"}, "latest by a date column")
        aggregated({"path": rel, "aggregate": "profile", "filters": [{"column": "a", "op": "missing"}]}, "a part's profile")

    cap = query_data.MAX_RESPONSE_BYTES
    for room in (*range(185, 260, 3), 100):
        rel = datasets.write("edge.json", json.dumps([{"value": "x" * (cap - room)}]))
        datasets.same({"path": rel, "aggregate": "latest:value"}, f"an aggregate with {room} to spare")
    key = "x" * cap
    for length in (cap, *range(cap - 260, cap - 120, 7)):
        rel = datasets.write("long-key.json", json.dumps({key[:length]: [1]}))
        for asked in ("count", "latest:value", "profile"):
            datasets.same({"path": rel, "record_path": key[:length], "aggregate": asked}, f"{asked} beside a long record path")

    header = {"path": datasets.write("blank.csv", "\n1,2\n"), "aggregate": "profile"}
    with pytest.raises(TypeError):
        commands.op_query_dataset(datasets.root, **header)
    datasets.refused(header, "args_unported", "the card of a column without a name")
    large = datasets.write("large.csv", f"n\n{'9' * 400}\n1\n")
    datasets.same({"path": large, "sort_by": "n"}, "text past the largest float, in order")
    datasets.refused({"path": large, "aggregate": "max:n"}, "page_unported", "a result that JSON has no text for")
    # Python writes 692861481143426.2 and Rust 692861481143426.3, which are as near.
    halves = datasets.write("halves.csv", "n\n692861481143426.25\n")
    datasets.same({"path": halves, "aggregate": "avg:n"}, "a number with two nearest texts, as a number")
    datasets.refused({"path": halves, "aggregate": "profile"}, "page_unported", "the same in the text of a card")


#: What the generated files hold. The odd ones have no exact place in the engine once a reply shows or compares them.
WORDS = ["", "oak", "Oak", "ОАК", "straße", "ΣΑΣ", "écluse", "港", "عمق", "İ", "x,y", 'say "a"', "it's", "two\nlines", "cr\r", " pad ", "null",
         "None", "True", "[1, 2]", "\x0b", "tab\t", "a.b", "😀", "\u00ad", "\\"]
NUMBERS = [0, 1, -1, 7, 10, 2024, 2**53 + 1, 2**63 - 1, -(2**63), 0.1, 0.2, 0.3, -0.0, 1.0, 2.5, 1e-05, 1.5e-07, 1e16, 1e22, 123456.789, 1e300, 5e-324]
TEXT_NUMBERS = ["1", "1.0", "01", "1,5", "<0,4", ">= 75 mg", "~ 3", "-2", "+4.", "1e5", "-0", "≤5", "5 m²", "12-3", "1/2", "2024-07-01", "2024-07",
                "2023-12-31", "123456789012345678901234567890", "00000000-0000-0000-0000-0000000003e8"]
ODD = [10**19, -(10**25), "٥", "5²", [10**20], "\u0378"]
FUNCTIONS = ("count", "profile", "min", "max", "sum", "avg", "latest", "distinct", "group")
NAMES = ["date", "a", "b", "a.b", "Größe", "due Date", "n", ""]


class Draw(random.Random):
    """Files and calls from one seed."""

    def value(self, odd: bool, depth: int = 0) -> object:
        kind = self.random()
        if odd and kind < 0.08:
            return self.choice(ODD)
        if depth < 2 and kind < 0.2:
            return self.choice([
                [self.value(odd, depth + 1) for _ in range(self.randrange(3))],
                {self.choice(NAMES): self.value(odd, depth + 1) for _ in range(self.randrange(3))},
            ])
        return self.choice([self.choice(WORDS), self.choice(NUMBERS), self.choice(TEXT_NUMBERS), self.choice([None, True, False])])

    def json(self, odd: bool) -> str:
        names = self.sample(NAMES, self.randint(2, 6))
        rows: list = [{name: self.value(odd) for name in names if self.random() < 0.85} for _ in range(self.randrange(40))]
        if self.random() < 0.2:
            rows.insert(0, self.value(odd))
        text = json.dumps(rows, ensure_ascii=self.random() < 0.5, indent=self.choice([None, 1]))
        if self.random() < 0.3:
            return f'{{"note": 1, "{self.choice(["rows", "items", "data"])}": {text}, "a": {{"b": {text}}}}}'
        return text

    def csv(self, odd: bool, delimiter: str) -> str:
        names = self.sample(NAMES, self.randint(1, 6)) + self.choices(NAMES, k=self.random() < 0.2)
        out = io.StringIO()
        writer = csv.writer(out, delimiter=delimiter, lineterminator=self.choice(["\n", "\r\n", "\r"]),
                            quoting=self.choice([csv.QUOTE_MINIMAL, csv.QUOTE_ALL]))
        writer.writerow(names)
        for _ in range(self.randrange(40)):
            width = len(names) + self.choice([0, 0, 0, 0, -1, 1])
            cells = [self.choice([self.choice(WORDS), str(self.choice(NUMBERS)), self.choice(TEXT_NUMBERS)]) for _ in range(width)]
            if odd and cells and self.random() < 0.1:
                cells[0] = self.choice(["٥", "5²", "\u0378-1"])
            writer.writerow(cells)
        text = out.getvalue()
        # Quotes where no writer puts them, and an end in the middle of a record.
        for _ in range(self.randrange(3)):
            at = self.randrange(len(text) + 1)
            text = text[:at] + self.choice(['"', delimiter, "\n", "\r"]) + text[at:]
        return text[: self.randrange(len(text))] if text and self.random() < 0.1 else text

    def column(self) -> str:
        return self.choice([*NAMES, *NAMES, "a.0", "a.b.0", "b.a", "value", "n.-1", "nothing"])

    def call(self, odd: bool) -> dict:
        args: dict = {}
        if self.random() < 0.7:
            args["filters"] = []
            for _ in range(self.choice([1, 1, 2, 3])):
                op = self.choice(sorted(query_compat.OPS))
                value = self.value(odd)
                if op in ("in", "nin") and self.random() < 0.7:
                    value = [self.value(odd) for _ in range(self.randrange(8))]
                args["filters"].append({"column": self.column(), "op": op, "value": value})
                if self.random() < 0.1:
                    del args["filters"][-1][self.choice(["op", "value"])]
        if self.random() < 0.3:
            args[self.choice(["date_from", "date_to"])] = self.choice(["2024", "2024-07", "a", "5"])
        if self.random() < 0.15:
            args["date_column"] = self.column()
        if self.random() < 0.35:
            function = self.choice(FUNCTIONS)
            args["aggregate"] = function if function in ("count", "profile") else f"{function}:{self.column()}"
        else:
            args |= {"sort_by": self.column()} if self.random() < 0.6 else {}
            args |= {"descending": True} if self.random() < 0.5 else {}
            args |= {"columns": [self.column() for _ in range(self.randint(1, 4))]} if self.random() < 0.4 else {}
            args |= {"limit": self.choice([0, -1, 1, 5, None, 2000])} if self.random() < 0.4 else {}
            args |= {"offset": self.choice([-1, 0, 1, 7, 100])} if self.random() < 0.4 else {}
        if self.random() < 0.05:
            args["record_path"] = self.choice(["rows", "a.b", "a"])
        return args


def unframed(value: object) -> bool:
    """Whether the frame loses a part of the value: the order of an object's keys, or how a number past i64 was written."""
    if isinstance(value, dict):
        return len(value) > 1 or any(map(unframed, value.values()))
    if isinstance(value, list):
        return any(map(unframed, value))
    return isinstance(value, float) and abs(value) >= 2**63


@LAYOUTS
@pytest.mark.parametrize("part", range(int(os.environ.get("EVERMATTER_DATASET_PARTS", 4))))
def test_generated_files_and_calls(datasets, part):
    """Without an odd value, whatever Python answers the engine answers too, but for a filter value that the frame does not keep."""
    draw, tally = Draw(f"{kbdir.bound().layout} {part}"), collections.Counter()
    for number in range(4):
        odd = number % 4 == 3
        kind = ("json", "csv", "tsv")[(number + part) % 3]
        text = draw.json(odd) if kind == "json" else draw.csv(odd, "\t" if kind == "tsv" else ",")
        rel = datasets.write(f"drawn {number}.{kind}", text)
        for _ in range(200):
            args = {"path": rel, **draw.call(odd)}
            shape = f"{text[:3000]!r} {args!r}"
            reply = datasets.quick(args)
            try:
                oracle = commands.op_query_dataset(datasets.root, **args)
            except (ValueError, TypeError, OverflowError):
                assert reply.reason in {"args_unported", "page_unported"}, shape
                tally["errors"] += 1
                continue
            if any(unframed(given.get("value")) for given in args.get("filters", [])):
                assert reply.reason in {"args_unported", "page_unported"}, shape
                tally["unframed"] += 1
            elif odd and not reply.served:
                assert reply.reason in {"args_unported", "page_unported"}, shape
                tally["odd"] += 1
            else:
                datasets.same(args, shape, reply, oracle)
                tally.update(given.get("op", "eq") for given in args.get("filters", []) if oracle["total_matched"])
                tally[args.get("aggregate", "rows").partition(":")[0]] += 1
    assert datasets.served > 400, tally
    assert all(tally[name] for name in (*query_compat.OPS, *FUNCTIONS, "rows")), tally


@LAYOUTS
def test_what_the_engine_does_not_decide_is_refused_by_name(datasets, monkeypatch):
    rel = datasets.write("levels.json", '[{"a": 1, "b": 12345678901234567890123}, {"a": 2}]')
    first = {"path": rel, "limit": 1, "columns": ["a"]}
    datasets.same(first, "a long integer that the reply does not show")
    texts = {
        "NaN": "[NaN]", "infinite": "[-Infinity]", "past the largest float": "[1e999]", "lone surrogate": '["\\ud800"]',
        "deeper than the port reads": "[" * 150 + "]" * 150, "no JSON": "[1,]", "marked": "\ufeff[]",
    }
    for shape, text in texts.items():
        datasets.refused({"path": datasets.write("odd.json", text)}, "page_unported", shape)
    halves = datasets.write("halves.json", "[692861481143426.25]")
    datasets.refused({"path": halves}, "page_unported", "a number with two nearest texts")
    datasets.refused({"path": rel}, "page_unported", "a long integer in the reply")
    datasets.refused({"path": rel, "sort_by": "b"}, "page_unported", "a long integer as a number")
    digits = datasets.write("digits.json", '[{"a": "\u0665"}]')
    datasets.same({"path": digits}, "digits of another script, shown")
    datasets.refused({"path": digits, "sort_by": "a"}, "page_unported", "digits of another script, compared")

    text = datasets.write("notes.txt", "x")
    rows = datasets.write("too-many.json", json.dumps([1] * (query_data.MAX_PARSED_ROWS + 1)))
    errors = {
        "missing": {"path": f"{datasets.folder}/none.csv"}, "folder": {"path": datasets.folder}, "suffix": {"path": text},
        "not UTF-8": {"path": datasets.write("latin.json", b'["\xe9"]')}, "too many rows": {"path": rows},
        "scalar root": {"path": datasets.write("scalar.json", "5")}, "record path": {"path": rel, "record_path": "a.b"},
        "operator": {"path": rel, "filters": [{"column": "a", "op": "between", "value": 1}]},
        "no operator": {"path": rel, "filters": [{"column": "a", "op": None}]},
        "no column": {"path": rel, "filters": [{"value": 1}]}, "aggregate": {"path": rel, "aggregate": "median:a"},
        "aggregate without a column": {"path": rel, "aggregate": "sum"}, "blank aggregate": {"path": rel, "aggregate": " "},
        "no offset": {"path": rel, "offset": None},
    }
    for shape, args in errors.items():
        with pytest.raises((ValueError, TypeError)):
            commands.op_query_dataset(datasets.root, **args)
        datasets.refused(args, "args_unported", shape)
    unported = {
        "two keys in a value": {"path": rel, "filters": [{"column": "a", "op": "ne", "value": {"b": 1, "a": 2}}]},
        "a long integer in a filter": {"path": rel, "filters": [{"column": "a", "op": "in", "value": [10**30]}]},
        "a float past the integers of the frame": {"path": rel, "filters": [{"column": "a", "op": "in", "value": 1e22}]},
        "a number with two nearest texts": {"path": rel, "filters": [{"column": "a", "op": "in", "value": 692861481143426.25}]},
        "space after the suffix": {"path": f"{rel} "},
        "a number as a column": {"path": rel, "filters": [{"column": 5}]},
    }
    for shape, args in unported.items():
        commands.op_query_dataset(datasets.root, **args)
        datasets.refused(args, "args_unported", shape)
    datasets.refused({"path": rel, "detail": 1}, "args_unported", "an argument that Python does not take")

    spelled = {
        "leading slash": f"/{rel}", "two slashes": rel.replace("/", "//", 1), "a dot": f"./{rel}", "space": f" {rel}",
        "dots": datasets.write("levels.2024.json", "[]"),
    }
    for shape, path in spelled.items():
        datasets.refused({"path": path}, "name_unresolved", shape)
    (datasets.root / datasets.folder / "linked.json").symlink_to(datasets.root / rel)
    datasets.refused({"path": f"{datasets.folder}/linked.json"}, "vault_layout", "a link")
    twin = datasets.write("twin.json", "[]")
    os.link(datasets.root / twin, datasets.root / datasets.folder / "twin-2.json")
    datasets.refused({"path": twin}, "args_unported", "a second name of one file")

    frames = {
        "not the owner": ({"principal": lambda who: {**who, "is_owner": False}}, "not_owner"),
        "a restricted owner": ({"principal": lambda who: {**who, "unrestricted": False}}, "connector_boundary"),
        "no time": ({"budget_ms": lambda _budget: 1}, "deadline"),
        "another pattern": ({"state": lambda state: {**state, "dataset": {**state["dataset"], "patterns": {
            **state["dataset"]["patterns"], "date_like": "x"}}}}, "registry_skew"),
    }
    for shape, (frame, reason) in frames.items():
        datasets.refused(first, reason, shape, **frame)
    with monkeypatch.context() as bound:
        bound.setattr(originals, "binding_for", lambda _vault: originals.StoreBinding("b2"))
        datasets.refused(first, "vault_layout", "a store of originals")

    tombstones = policy.governance_root(datasets.root) / lifecycle.TOMBSTONE_DIR
    tombstones.mkdir(parents=True)
    datasets.refused(first, "governance", "tombstones")
    tombstones.rmdir()
    rules = kbdir.managed_root(datasets.root) / access.ACCESS_FILENAME
    rules.write_text("excluded: [Archive]\n", encoding="utf-8")
    datasets.refused(first, "governance", "an access rule that hides a folder")
    rules.unlink()
    datasets.same(first, "with both gone")
    outside = "Data"
    (datasets.root / outside).mkdir()
    (datasets.root / outside / "plain.json").write_text("[1]", encoding="utf-8")
    datasets.same({"path": f"{outside}/plain.json"}, "a folder of the owner's own")

"""The constants of Python's that the read engine writes again have Python's values.

The engine repeats some limits, character sets and word lists instead of asking the worker for them. A comparison of the
two needs a built engine, and a change of the Python side alone builds none. This module reads the Rust text instead.

A Rust constant whose doc comment starts with `module.NAME`, in backticks, is that constant of Python's. To hold another
constant equal, start its doc comment so. A module inside a package stands with it: `package.module.NAME`.
"""

from __future__ import annotations

import ast
import functools
import importlib
import json
import re
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any, NamedTuple

from evermatter import read_engine_recall_state
from evermatter.vocabulary import registry

REPOSITORY = Path(__file__).resolve().parents[1]
RUST = REPOSITORY / "native/read-engine/src"
PYTHON = REPOSITORY / "src/evermatter"

_TEXT = r'''"(?:\\.|[^"\\])*"|'(?:\\(?:u\{\w+\}|.)|[^'\\])' '''.strip()
_CONSTANT = re.compile(
    r"(?P<doc>(?:^[ \t]*///[^\n]*\n)*)(?:^[ \t]*#\[[^\n]*\n)*"
    r"^[ \t]*(?:pub(?:\([^)\n]*\))? )?(?:const|static) (?P<name>\w+): [^=]+?\s=\s*(?P<value>.*?);\n",
    re.MULTILINE | re.DOTALL,
)
_NAME = re.compile(r"`(\w+(?:\.\w+)*?)\.(_?[A-Z][A-Z0-9_]*)((?:\.\w+)*)`")
_NAMED = re.compile(rf"{_NAME.pattern}(?: and {_NAME.pattern})*")
_TOKEN = re.compile(
    rf'r(?P<hash>#*)"(?P<raw>.*?)"(?P=hash)|(?P<text>{_TEXT})'
    r"|(?P<number>0x[0-9A-Fa-f_]+|\d[\d_]*(?:\.\d+)?(?:e-?\d+)?)|(?P<mark>[\[\](),*])|(?P<skipped>&|\s+|//[^\n]*)",
    re.DOTALL,
)
_COMMENT = re.compile(rf"(?P<kept>{_TEXT})|//[^\n]*")
#: Takes each text whole, also one that stands alone, so that no match begins at the end of a text.
_ALTERNATIVES = re.compile(rf"(?:{_TEXT})(?:\s*\|\s*(?:{_TEXT}))*")


class Constant(NamedTuple):
    place: str
    name: str
    doc: str
    value: str


def _constants(path: Path) -> Iterator[Constant]:
    text = path.read_text(encoding="utf-8")
    for found in _CONSTANT.finditer(text):
        doc = " ".join(line.strip().removeprefix("///").strip() for line in found["doc"].splitlines())
        yield Constant(_place(path, text, found.start("name")), found["name"], doc, found["value"])


def _place(path: Path, text: str, at: int) -> str:
    return f"{path.relative_to(REPOSITORY)}:{text.count(chr(10), 0, at) + 1}"


def _text(literal: str) -> str:
    """A text or a character of Rust's. Python spells an escape as Rust does, but for the one of a code point."""
    return ast.literal_eval(re.sub(
        r"\\(?:u\{(\w+)\}|.)", lambda found: f"\\U{int(found[1], 16):08x}" if found[1] else found[0], literal,
        flags=re.DOTALL))


def _literal(constant: Constant) -> Any:
    """The value of a Rust constant that is written out: a number, a text, and a list or a row of them."""
    parts, at = [], 0
    while at < len(constant.value):
        token = _TOKEN.match(constant.value, at)
        assert token, f"{constant.place} {constant.name} is not written out, so its doc comment must not start with a name"
        at = token.end()
        if token["raw"] is not None:
            parts.append(repr(token["raw"]))
        elif token["text"]:
            parts.append(repr(_text(token["text"])))
        else:
            parts.append(token["number"] or token["mark"] or " ")

    def value(node: ast.expr) -> Any:
        if isinstance(node, ast.List | ast.Tuple):
            return tuple(map(value, node.elts))
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mult):
            return value(node.left) * value(node.right)
        return ast.literal_eval(node)

    return value(ast.parse("".join(parts).strip(), mode="eval").body)


@functools.cache
def _modules() -> dict[str, list[Path]]:
    found: dict[str, list[Path]] = {}
    for path in sorted(PYTHON.rglob("*.py")):
        found.setdefault(path.stem, []).append(path)
    return found


@functools.cache
def _source(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _assigned(path: Path, name: str) -> list[re.Match[str]]:
    """Each assignment of a name in a module's own scope, up to the next line that begins a statement."""
    return [*re.finditer(rf"^{name}\b[^=\n]*=(?P<value>.*(?:\n(?:[ \t)\]}}].*)?)*)", _source(path), re.MULTILINE)]


class _Names(dict[str, Any]):
    """The names that the text of a constant may use: other constants of its module, and what makes a set or a pattern."""

    def __init__(self, path: Path):
        super().__init__(re=re, frozenset=frozenset, set=set)
        self.path = path

    def __missing__(self, name: str) -> Any:
        if len(found := _assigned(self.path, name)) != 1:
            raise KeyError(name)
        return _value(self.path, name, found[0]["value"])


def _value(path: Path, name: str, written: str) -> Any:
    """The value of a constant of Python's. Its text gives most, which saves the import of the largest modules."""
    try:
        return eval(written.strip(), {"__builtins__": {}}, _Names(path))
    except (NameError, SyntaxError, TypeError, ValueError, AttributeError):
        module = ".".join(path.relative_to(PYTHON.parent).with_suffix("").parts)
        return getattr(importlib.import_module(module), name)


def _pythons(module: str, name: str, attributes: str = "") -> tuple[str, Any]:
    """Where Python assigns a constant, and its value."""
    package, _, stem = module.rpartition(".")
    paths = [
        path for path in _modules().get(stem, ())
        if not package or path.relative_to(PYTHON).with_suffix("").parts == (*package.split("."), stem)
    ]
    found = [(path, one) for path in paths for one in _assigned(path, name)]
    places = [_place(path, _source(path), one.start()) for path, one in found]
    assert len(found) == 1, f"{module}.{name} is assigned at {places or 'no place'}"
    [(path, one)] = found
    value = _value(path, name, one["value"])
    for attribute in attributes.split(".")[1:]:
        value = getattr(value, attribute)
    return f"{places[0]} {name}{attributes}", value


@functools.cache
def _every_character() -> str:
    return "".join(map(chr, range(sys.maxunicode + 1)))


@functools.cache
def _characters(pattern: re.Pattern[str]) -> frozenset[str]:
    """The characters that a pattern of one class matches."""
    return frozenset("".join(pattern.findall(_every_character())))


def _same(engine: Any, python: Any) -> bool:
    if isinstance(python, re.Pattern):
        # The engine writes the pattern itself, or the characters of its class.
        return engine == python.pattern or isinstance(engine, str) and {*engine} == _characters(python)
    if isinstance(python, set | frozenset):
        return isinstance(engine, tuple) and len(engine) == len(python) and {*engine} == python
    if isinstance(engine, tuple) and engine and all(isinstance(row, tuple) for row in engine):
        # The engine may hold the rows in another order, and leaves out a column that it does not need.
        kinds = sorted({type(cell) for row in engine for cell in row}, key=repr)

        def cells(row: Any) -> list[list[Any]]:
            return [[cell for cell in row if type(cell) is kind] for kind in kinds]

        return sorted(map(cells, engine)) == sorted(map(cells, python))
    return engine == (tuple(python) if isinstance(python, list) else python)


def test_a_constant_of_the_engine_has_the_value_of_pythons() -> None:
    compared, wrong = set(), []
    for path in sorted(RUST.rglob("*.rs")):
        for constant in _constants(path):
            if not (named := _NAMED.match(constant.doc)):
                continue
            engine = _literal(constant)
            for name in _NAME.findall(named[0]):
                place, python = _pythons(*name)
                compared.add(place)
                if not _same(engine, python):
                    wrong.append(f"{constant.place} {constant.name} = {engine!r}\n    {place} = {python!r}")
    assert not wrong, "the engine and Python differ:\n" + "\n".join(wrong)
    assert len(compared) > 40, "this module no longer finds the constants that it compares"


def test_a_doc_comment_that_starts_with_a_constant_of_a_package_names_it() -> None:
    """Catches a name that looks compared and is passed over, because its module stands in a package."""
    doc = "`vault_store.read.AUDIT_ROWS_PER_READ`: the most changes that are followed one by one."
    named = _NAMED.match(doc)
    assert named and _NAME.findall(named[0]) == [("vault_store.read", "AUDIT_ROWS_PER_READ", "")]
    assert _NAME.findall("`ranking_config.DEFAULT_RANKING.rrf_k`") == [("ranking_config", "DEFAULT_RANKING", ".rrf_k")]
    # Two packages have a module of this name.
    place, value = _pythons("query_engine.runtime", "_MAX_DECODE_BYTES")
    assert place.startswith("src/evermatter/query_engine/runtime.py:") and value == 256 * 1024


def test_the_engine_knows_the_letters_of_each_script_or_refuses_them() -> None:
    """The engine has the stemmers of the Latin scripts alone. It leaves a word of the others, and each rare plane, to
    Python."""
    path = RUST / "search/words.rs"
    places = {constant.name: constant for constant in _constants(path)}

    def points(ranges: Any) -> set[int]:
        return {point for low, high in ranges for point in range(low, high + 1)}

    latin, foreign, special = (points(_literal(places[name])) for name in ("LATIN", "FOREIGN", "SPECIAL"))
    blocks = dict(_pythons("text_scripts", "LETTER_SCRIPT_BLOCKS")[1])
    own = points(blocks.pop("Latn"))
    others = {point for ranges in blocks.values() for point in points(ranges)}
    for name, engine, python in (("LATIN", latin, own), ("FOREIGN", foreign, others)):
        differ = sorted(map(hex, (engine - python) | (python - engine - special)))
        assert not differ, (places[name].place, name, "text_scripts.LETTER_SCRIPT_BLOCKS", differ[:20])


class Words(NamedTuple):
    place: str
    words: frozenset[str]


def _alternatives(path: Path, text: str) -> tuple[list[Words], list[Words]]:
    """The lists of texts, and those of single characters, that patterns such as ``"a" | "b"`` hold outside the tests."""
    text = _COMMENT.sub(lambda found: found["kept"] or "", text).partition("#[cfg(test)]")[0]
    texts, characters = [], []
    for found in _ALTERNATIVES.finditer(text):
        words = frozenset(map(_text, re.findall(_TEXT, found[0])))
        if len(words) > 1:
            (texts if found[0].startswith('"') else characters).append(Words(_place(path, text, found.start()), words))
    return texts, characters


def _columns(node: ast.expr) -> list[frozenset[str]]:
    """The words of a list of constants, or those of each column of a list of rows, where there are several."""
    try:
        rows = [cell if isinstance(cell, tuple) else (cell,) for cell in ast.literal_eval(node)]
        columns = [frozenset(column) for column in zip(*rows, strict=False)]
    except (TypeError, ValueError):
        return []
    return [words for words in columns if len(words) > 1 and all(isinstance(word, str) for word in words)]


def _inline(path: Path) -> tuple[list[Words], set[frozenset[str]]]:
    """The word sets that the functions of a module write in place, and the words of their other lists. A comparison of a
    role is none: the engine has a type for it."""
    sets, lists = [], set()
    functions = [
        node for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))) if isinstance(node, ast.FunctionDef)
    ]
    for function in functions:
        roles = {
            id(inner) for node in ast.walk(function)
            if isinstance(node, ast.Compare) and ast.unparse(node.left).endswith("role")
            for inner in ast.walk(node)
        }
        for node in ast.walk(function):
            if isinstance(node, ast.Set) and id(node) not in roles:
                sets += [Words(f"{path.relative_to(REPOSITORY)}:{node.lineno}", words) for words in _columns(node)]
            elif isinstance(node, ast.Tuple | ast.List):
                lists.update(_columns(node))
    return sets, lists


def test_a_bar_or_a_quote_inside_a_text_joins_no_words() -> None:
    text = """const MARKS: [&str; 4] = ["/", "|", "'", "//"]; // "x" | "y"
    matches!(word, "it" | "not") || matches!(c, '"' | '\\'' | '\\u{2018}')"""
    texts, characters = _alternatives(RUST / "recall/anaphora.rs", text)
    assert [one.words for one in texts] == [{"it", "not"}]
    assert [one.words for one in characters] == [{'"', "'", "\u2018"}]


def _fields(path: Path, name: str) -> dict[str, str]:
    """What a struct of the engine's reads of the worker's words, each field with its type."""
    text = _COMMENT.sub(lambda found: found["kept"] or "", path.read_text(encoding="utf-8"))
    [body] = re.findall(rf"^(?:pub )?struct {name} \{{\n(.*?)^\}}", text, re.MULTILINE | re.DOTALL)
    read = re.sub(r"#\[serde\(skip\)\]\s*\w+: [^\n]*\n", "", body)
    return dict(re.findall(r"^\s*(?:pub )?(\w+): (.+),$", read, re.MULTILINE))


def test_a_recall_sends_each_word_class_that_the_engine_reads(tmp_path: Path) -> None:
    """Catches a class or a cue that changes in Python alone: the engine then refuses every recall, or does not learn of
    the new class."""
    sent = json.loads(read_engine_recall_state._language(tmp_path))
    grammar, fields = sent["grammar"], _fields(RUST / "recall/anaphora.rs", "Grammar")
    assert sent.keys() == _fields(RUST / "recall/turn.rs", "Sent").keys()
    assert grammar.keys() == fields.keys()
    pack = json.loads(registry.pack_text("recall-grammar.json"))
    unsent = [name for name, words in pack.items() if sorted(words) != sorted(grammar.get(name, ()))]
    assert pack and not unsent, "the pack has words that no recall sends"
    pairs = [name for name, kind in fields.items() if kind == "Vec<[String; 2]>"]
    assert pairs and all(len(words) == 2 for name in pairs for words in grammar[name]), pairs
    # A cue with other flags is sent as none.
    assert sent["deadline"] == _pythons("working_set_currency", "_DEADLINE_CUE")[1].pattern


def test_an_edit_of_the_recall_grammar_is_a_visible_decision() -> None:
    """Each recall is read by these words, also with the engine off. A change of one of them changes what a turn means,
    so it is made here too, on purpose."""
    words = {
        "relative_markers": "that which who whom whose",
        "coordinators": "and or but",
        "clause_restarts": "it not",
        "historical_prepositions": "on about from for with",
        "articles": "the a an",
        "speech_participants": "me us you",
        "negations": "not no",
        "inverted_starts": "the there",
        "perfect_auxiliaries": "have has had",
        "irregular_participles": "been done seen heard known chosen made got gotten bought found brought",
        "presentation_starts": "here there",
        "manner_heads": "way manner",
        "non_request_openers": "a an another both either neither each every",
        "place_complements": "here there above below",
        "alternative_coordinators": "and or",
        "dummy_auxiliaries": "not will would still has have had",
        "fronted_adjunct_heads": "to outside there here",
    }
    expected = {name: sorted(listed.split()) for name, listed in words.items()} | {
        "elliptical_clauses": [["how", "about"], ["what", "about"]],
        "alternative_separators": sorted(["/", "|", "or", "and", ",", "\n", "\r"]),
        "fronted_time_clauses": [["what", "date"], ["what", "day"], ["what", "time"]],
    }
    pack = json.loads(registry.pack_text("recall-grammar.json"))
    assert {name: sorted(listed) for name, listed in pack.items()} == expected


def test_the_reading_of_a_turns_references_has_pythons_words() -> None:
    """The module sends its word classes in each request. The inline punctuation and inflection rules agree."""
    python, lists = _inline(PYTHON / "working_set_anaphora.py")
    path = RUST / "recall/anaphora.rs"
    texts, characters = _alternatives(path, path.read_text(encoding="utf-8"))
    engine = [*texts, *characters]
    assert python and texts, "this module no longer finds the words that it compares"

    def beside(one: Words, others: list[Words]) -> str:
        """A list that the other side lacks, with the list there that is nearest to it."""
        near = max(others, key=lambda other: (len(other.words & one.words), -len(other.words ^ one.words)))
        return f"{one.place} {sorted(one.words)}\n    {near.place} {sorted(near.words)}"

    known, held = {one.words for one in python} | lists, {one.words for one in engine}
    wrong = [beside(one, engine) for one in python if one.words not in held]
    wrong += [beside(one, python) for one in texts if one.words not in known]
    assert not wrong, "one side lacks a list of words that the other has:\n" + "\n".join(dict.fromkeys(wrong))

"""Only `bounded_yaml` builds a YAML tree, so that every reader has the same limits."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

SOURCE = Path(__file__).resolve().parents[1] / "src" / "evermatter"
_BUILDERS = frozenset({
    "load", "load_all", "safe_load", "safe_load_all", "full_load", "full_load_all", "unsafe_load", "unsafe_load_all",
    "compose", "compose_all",
})
#: The methods that only a loader object has, and those whose name another object can also have.
_LOADER_METHODS = frozenset({"get_single_data", "get_single_node"})
_SHARED_METHODS = frozenset({"get_data", "get_node", "check_data", "check_node"})

# This one call goes through `bounded_yaml` later: remove the entry, and its use below, when it does.
_WAITING = ("relayout/repoint.py", "after, before = (vault.yaml.safe_load(text) for text in (edit.old, edit.new))")


def _named(node: ast.AST) -> str:
    """The last name of `a.b.c`, of `C` in `C(text)`, or nothing."""
    if isinstance(node, ast.Call):
        node = node.func
    return node.attr if isinstance(node, ast.Attribute) else node.id if isinstance(node, ast.Name) else ""


def _builds_yaml(source: str) -> list[int]:
    """The lines that name a function or a method which builds a YAML tree, called or not."""
    nodes = list(ast.walk(ast.parse(source)))
    modules = {"yaml"} | {
        name.asname for node in nodes if isinstance(node, (ast.Import, ast.ImportFrom))
        for name in node.names if name.asname and name.name.split(".")[0] == "yaml"
    }
    lines = []
    for node in nodes:
        if isinstance(node, ast.ImportFrom) and node.module == "yaml" and not node.level:
            lines += [node.lineno for name in node.names if name.name in _BUILDERS or name.name == "*"]
        elif isinstance(node, ast.Attribute):
            owner = _named(node.value)
            if (
                (node.attr in _BUILDERS and owner in modules)
                or (node.attr in _LOADER_METHODS and owner != "super")
                or (node.attr in _SHARED_METHODS and "loader" in owner.lower())
            ):
                lines.append(node.lineno)
        elif isinstance(node, ast.Call) and _named(node) == "getattr" and len(node.args) > 1:
            name = node.args[1]
            if isinstance(name, ast.Constant) and (
                name.value in _LOADER_METHODS or (name.value in _BUILDERS and _named(node.args[0]) in modules)
            ):
                lines.append(node.lineno)
    return lines


def test_only_the_bounded_module_builds_a_yaml_tree():
    """`access` reads its own file with its own loader: a fault in that file must not hide the entries beside it."""
    found = {}
    waiting = 1
    for path in sorted(SOURCE.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        if "yaml" not in text and "get_single_" not in text:
            continue
        rel, written = path.relative_to(SOURCE).as_posix(), text.split("\n")
        for line in _builds_yaml(text):
            if waiting and (rel, written[line - 1].strip()) == _WAITING:
                waiting -= 1
            else:
                found[rel] = found.get(rel, 0) + 1

    assert found == {"access.py": 2, "bounded_yaml.py": 2}


@pytest.mark.parametrize("source", [
    "yaml.safe_load(text)", "vault.yaml.compose(text)", "import yaml as y\ny.load(text, L)", "from yaml import *",
    "from yaml import safe_load as read", "from . import yaml as y\ny.safe_load(text)", "f = yaml.safe_load",
    "partial(yaml.load, Loader=L)", "getattr(yaml, 'load')(text, L)", "loader.get_single_node()",
    "Reader(text).get_single_data()", "self.reader.get_single_node()", "read = Reader(text).get_single_data",
    "vault.HotLoader(text).get_data()",
])
def test_the_search_finds_each_spelling(source):
    assert len(_builds_yaml(source)) == 1


def test_the_search_passes_what_builds_no_tree():
    assert _builds_yaml(
        "import yaml\nbounded_yaml.safe_load(text)\nyaml.parse(text)\nyaml.safe_dump(value)\nitem.get_data()\n"
        "json.load(file)\nsuper().get_single_node()\nfrom yaml.constructor import ConstructorError"
    ) == []

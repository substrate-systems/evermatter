"""Front matter that is nested too deeply is refused, by every reader and with one limit.

The deepest texts run in a child process. The cases on a whole vault use a depth that each parser can follow, so they
show the limit and not the parser.
"""

from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import test_vault_store_read_write as read_write
import yaml
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import vault as store_vault  # noqa: F401

from evermatter import (
    access,
    audit,
    bounded_yaml,
    create_file,
    edit,
    file_watcher,
    lexstore,
    semantic_contract,
)
from evermatter import vault as vault_module
from evermatter.vault_store import importer
from evermatter.vault_store import read as store_read

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "src" / "evermatter"
KB = "Knowledge Base"
LIMIT = bounded_yaml.MAX_NESTING
NESTED_REL = f"{KB}/Notes/nested.md"
NESTED = "---\ntitle: Nested\nvalue: " + "{a: " * 300 + "1" + "}" * 300 + "\n---\n\n# Nested\n\nProse.\n"
FINE_REL = f"{KB}/Notes/fine.md"
FINE = "---\ntitle: Fine\n---\n\n# Fine\n\nProse.\n"

_DEEP_PROBE = r'''
import json, threading
import yaml
from evermatter import access, bounded_yaml, memory_schema, vault, workflow_contracts

threading.stack_size(256 * 1024)
LEVELS = 200_000

def answer(read, text):
    try:
        return read(text)
    except (vault.FrontmatterError, yaml.YAMLError) as error:
        return getattr(error, "code", type(error).__name__)

def page(text):
    return "\n".join(("---", text, "---", "Body", ""))

READERS = {
    "lenient": lambda text: vault.parse_frontmatter(page(text))[0],
    "strict": lambda text: vault.parse_frontmatter(page(text), strict=True),
    "custody": lambda text: vault.parse_frontmatter(page(text), custody=True),
    "skill": lambda text: vault.parse_frontmatter(page(text), strict=True, skill_header=True),
    "admission": lambda text: vault.parse_frontmatter(page(text), reject_invalid_values=True),
    "hot": vault.yaml_safe_load,
    "scalar": lambda text: vault.yaml_scalar(text)[0],
    "tabbed scalar": lambda text: vault.yaml_scalar(text + "\t")[0],
    "overlay": bounded_yaml.safe_load,
    "overlay bytes": lambda text: bounded_yaml.safe_load(text.encode()),
    "compose": bounded_yaml.compose,
    "compose fast": lambda text: bounded_yaml.compose(text, vault._YAML_SAFE_LOADER),
    "schema": memory_schema._load_contract_yaml,
    "workflow": workflow_contracts._safe_load_mapping,
    "access": lambda text: access.read_config(text.encode()).fault,
}
ALIASES = "a0: &a0 [1]\n" + "\n".join(f"a{n}: &a{n} [*a{n - 1}]" for n in range(1, 3000))
MERGES = "a0: &a0 {k: 1}\n" + "\n".join(f"a{n}: &a{n} {{<<: *a{n - 1}}}" for n in range(1, 3000))
TEXTS = {kind: kind * LEVELS for kind in ("[", "{a: ", "- ", "? ", "- ? ", "[a: ")}
TEXTS.update(aliases=ALIASES, merges=MERGES)
TEXTS["closed"] = "[" * LEVELS + "]" * LEVELS
answers = {}

def run():
    for kind, text in TEXTS.items():
        for name, read in READERS.items():
            answers[f"{name} | {kind}"] = answer(read, text)

thread = threading.Thread(target=run)
thread.start()
thread.join()
print(json.dumps(answers))
'''

_EXPECTED = {
    "lenient": {}, "strict": "FRONTMATTER_WORK_LIMIT", "custody": "FRONTMATTER_WORK_LIMIT",
    "skill": "FRONTMATTER_WORK_LIMIT", "admission": "FRONTMATTER_WORK_LIMIT", "scalar": '"', "tabbed scalar": '"',
    "access": "it holds lists too far inside each other",
}


def test_every_reader_refuses_a_text_that_is_nested_too_deeply():
    child = subprocess.run(
        [sys.executable, "-c", _DEEP_PROBE], capture_output=True, text=True, encoding="utf-8", timeout=100, check=False,
        env={**os.environ, "PYTHONPATH": str(ROOT / "src"), "EVERMATTER_DISABLE_EMBEDDINGS": "1"},
    )

    assert child.returncode == 0, child.stderr[-2000:]
    answers = json.loads(child.stdout)
    assert len(answers) == 15 * 9
    wrong = {case: given for case, given in answers.items()
             if given != _EXPECTED.get(case.split(" | ")[0], "YamlWorkLimit")}
    assert wrong == {}


def _nested(kind: str, depth: int) -> str:
    return {
        "flow lists": "[" * depth + "]" * depth,
        "flow mappings": "{a: " * depth + "1" + "}" * depth,
        "pairs in flow lists": "[a: " * (depth // 2) + "1" + "]" * (depth // 2),
        "one line of dashes": "- " * depth + "x",
        "one line of keys": "? " * depth + "x",
        "one line of both": "- ? " * (depth // 2) + "x",
        "indented mappings": "\n".join(" " * level + "a:" for level in range(depth)) + " 1",
        "lists at their key's column": "\n".join(
            f"{'  ' * level}{'- ' if level else ''}a:" for level in range(depth // 2)) + f"\n{'  ' * (depth // 2 - 1)}- x",
    }[kind]


@pytest.mark.parametrize("loader", [yaml.SafeLoader, vault_module._YAML_SAFE_LOADER], ids=["python", "fast"])
@pytest.mark.parametrize("kind", [
    "flow lists", "flow mappings", "pairs in flow lists", "one line of dashes", "one line of keys",
    "one line of both", "indented mappings", "lists at their key's column",
])
def test_the_limit_is_exact_for_each_way_to_nest(kind, loader):
    text = _nested(kind, LIMIT)
    bounded_yaml.require_shallow(text, loader)
    assert bounded_yaml.compose(text, loader) is not None  # The text is one that the parser reads, at the limit itself.
    with pytest.raises(bounded_yaml.YamlWorkLimit):
        bounded_yaml.require_shallow(_nested(kind, LIMIT + 2), loader)


def test_an_alias_counts_as_deep_as_what_it_names():
    def chain(links: int) -> str:
        return "a0: &a0 [1]\n" + "\n".join(f"a{n}: &a{n} [*a{n - 1}]" for n in range(1, links))

    # The mapping around the chain is one level more.
    assert len(bounded_yaml.safe_load(chain(LIMIT - 1))) == LIMIT - 1
    with pytest.raises(bounded_yaml.YamlWorkLimit):
        bounded_yaml.safe_load(chain(LIMIT))


@pytest.mark.parametrize("header", [
    "links: [" + ", ".join(f"[a{n}, {{k: {n}}}]" for n in range(3000)) + "]",
    "links:\n" + "\n".join(f'  - "[[Page {n}]]"' for n in range(3000)),
    'text: "' + "[{- ? : " * 3000 + '"',
    "text: '" + "[[" * 3000 + "'",
    "text: |\n" + "\n".join("  " + "[" * 40 + "- - ? " for _ in range(200)),
    "text: plain " + "[" * 5000,
    "# " + "[" * 5000 + "\ntitle: x",
    "\n".join(f"key-{n}: 2026-12-0{n % 9 + 1}T10:00:00" for n in range(1000)),
], ids=["lists", "wiki links", "double quoted", "single quoted", "block scalar", "plain", "comment", "keys"])
def test_a_wide_header_that_is_not_deep_still_reads(header):
    expected = yaml.load(header, Loader=yaml.SafeLoader)

    fields, body, _raw = vault_module.parse_frontmatter(f"---\n{header}\n---\nBody\n", custody=True)

    assert fields == expected and body == "Body\n"
    assert bounded_yaml.safe_load(header.encode()) == expected


def test_an_unreadable_text_keeps_the_answer_of_its_parser():
    with pytest.raises(yaml.YAMLError) as raised:
        bounded_yaml.safe_load("a: " + "[x, " * 30 + "- " * 50 + "\nb: }")
    assert not isinstance(raised.value, bounded_yaml.YamlWorkLimit)


def test_the_access_file_closes_every_folder_when_it_is_nested_too_deeply():
    reading = access.read_config(("excluded: " + "[" * 300 + "]" * 300).encode())

    assert not reading.whole and not reading.parsed


def _write(root: Path, rel: str, text: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode())
    return path


@pytest.mark.parametrize("validate_only", [True, False], ids=["validation", "commit"])
def test_a_governed_save_of_a_page_that_is_nested_too_deeply_is_refused(vault, validate_only):
    with pytest.raises(create_file.CreateFileError) as raised:
        create_file.create_file(vault, path=NESTED_REL, content=NESTED, validate_only=validate_only)

    assert raised.value.code == "INVALID_FRONTMATTER"
    assert not (vault / NESTED_REL).exists()


def test_a_page_on_disk_that_is_nested_too_deeply_is_named_and_stops_nothing(vault):
    nested = _write(vault, NESTED_REL, NESTED)
    _write(vault, FINE_REL, FINE)
    watcher = file_watcher.FileWatcher(vault)

    assert watcher._reconcile_once(seed=True) is not None
    watcher._record(nested, deleted=False)
    watcher._flush()
    assert lexstore.get_store(vault).rebuild_atomic()
    census = {entry.path: entry.page_identity for entry in semantic_contract.build_stable_identity_census(vault).entries}
    created = create_file.create_file(vault, path=f"{KB}/Notes/new.md", content="# New\n\nHello.\n")
    found = [finding for finding in audit.audit(vault, categories=["frontmatter_compliance"]).findings
             if finding.path == NESTED_REL and finding.severity == "error"]

    assert census[NESTED_REL] is None and FINE_REL in census
    assert created.path == f"{KB}/Notes/new.md"
    assert len(found) == 1 and "nested deeper than 64 levels" in found[0].detail
    with pytest.raises(edit.EditError, match=f"{NESTED_REL}.*nested deeper"):
        edit.edit(vault, path=NESTED_REL, why="tag it", tags=["dog"])
    assert nested.read_bytes() == NESTED.encode()


@pytest.fixture
def stored(store_vault):  # noqa: F811
    assert read_write.migrate_apply(store_vault) == 0
    return store_vault


writer = read_write.writer


def test_the_import_sweep_goes_on_past_a_page_that_is_nested_too_deeply(stored, writer):
    nested = _write(stored, NESTED_REL, NESTED)
    _write(stored, FINE_REL, FINE)

    importer.Importer(stored, run=lambda work: work(writer)).sweep()

    with store_read.request_snapshot(stored), store_read.snapshot(stored) as view:
        assert view.bodies([FINE_REL])[FINE_REL] == FINE.encode()
        assert view.bodies([NESTED_REL])[NESTED_REL] == NESTED.encode()
    assert nested.read_bytes() == NESTED.encode()


_BUILDERS = {
    "load", "load_all", "safe_load", "safe_load_all", "full_load", "full_load_all", "unsafe_load", "unsafe_load_all",
    "compose", "compose_all", "get_data", "get_node", "get_single_data", "get_single_node", "check_data", "check_node",
}


def _builds_yaml(tree: ast.AST) -> list[int]:
    """Lines that build a YAML tree: a call through a `yaml` module, or a call of a loader object's own method."""
    lines = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "yaml":
            lines += [node.lineno for name in node.names if name.name in _BUILDERS]
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in _BUILDERS):
            continue
        owner = node.func.value
        through_yaml = (isinstance(owner, ast.Name) and owner.id == "yaml") or (
            isinstance(owner, ast.Attribute) and owner.attr == "yaml")
        if through_yaml or (isinstance(owner, ast.Name) and "loader" in owner.id.lower()):
            lines.append(node.lineno)
    return lines


def test_only_the_bounded_module_builds_a_yaml_tree():
    """A direct call would read a text with no limit on its depth. `access` drives its own loader, behind the check."""
    found = {}
    for path in sorted(SOURCE.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        if "yaml" in text and (lines := _builds_yaml(ast.parse(text))):
            found[path.relative_to(SOURCE).as_posix()] = len(lines)

    assert found == {"bounded_yaml.py": 2, "access.py": 1}


@pytest.mark.parametrize("line", [
    "yaml.safe_load(text)", "vault.yaml.compose(text)", "from yaml import safe_load", "loader.get_single_node()",
])
def test_the_search_finds_each_spelling_of_a_direct_call(line):
    assert _builds_yaml(ast.parse(line)) == [1]
    assert _builds_yaml(ast.parse("bounded_yaml.safe_load(text)\nyaml.parse(text)\nsession.get_data()")) == []

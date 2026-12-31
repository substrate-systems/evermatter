"""Front matter that is nested too deeply, or that repeats or holds too much, is refused by every reader alike."""

from __future__ import annotations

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
    audit,
    bounded_yaml,
    create_file,
    edit,
    file_watcher,
    find,
    lexstore,
    privacy_log,
    semantic_contract,
)
from evermatter import vault as vault_module
from evermatter.vault_store import importer, write
from evermatter.vault_store import read as store_read

ROOT = Path(__file__).resolve().parents[1]
KB = "Knowledge Base"
LIMIT = bounded_yaml.MAX_NESTING
NESTED_REL = f"{KB}/Notes/nested.md"
NESTED = "---\ntitle: Nested\nvalue: " + "{a: " * 100 + "1" + "}" * 100 + "\n---\n\n# Nested\n\nProse.\n"
FINE_REL = f"{KB}/Notes/fine.md"
FINE = "---\ntitle: Fine\n---\n\n# Fine\n\nProse.\n"

# 2**20 values when written out, in a few hundred characters.
REPEATED = "a0: &a0 [x, x]\n" + "\n".join(f"a{n}: &a{n} [*a{n - 1}, *a{n - 1}]" for n in range(1, 20))
MERGED = "a0: &a0 {k: 1}\n" + "\n".join(f"a{n}: &a{n} {{<<: [*a{n - 1}, *a{n - 1}]}}" for n in range(1, 20))
REFUSED = {
    "nested": ("a: " + "[" * 100 + "]" * 100, "flatten its lists"),
    "nested and open": ("a: " + "{a: " * 100, "flatten its lists"),
    "aliases": (REPEATED, "write out the few values"),
    "merges": (MERGED, "write out the few values"),
    "a mapping merged into itself": ("a: &a\n  k: 1\n" + "  <<: *a\n" * 40, "write out the values"),
    "a list inside itself": ("a: &a [" + "x, " * 40 + "*a]", "write out the values"),
    "long hexadecimal number": ("a: 0x" + "f" * 5000, "put it in quotes"),
    "long number with colons": ("a: 1" + ":1" * 1000, "put it in quotes"),
    "long tagged number": ('a: !!int "0x' + "f\\\n  f" * 1000 + '"', "put it in quotes"),
    "long number in a tagged mapping": ('a: !!int {=: "0x' + "f" * 5000 + '"}', "write the number itself"),
    "long number with the bare tag": ('a: ! "0x' + "f" * 5000 + '"', "put it in quotes"),
}


def _page(header: str) -> str:
    return f"---\n{header}\n---\n\n# Page\n\nProse.\n"


@pytest.mark.parametrize(("header", "change"), REFUSED.values(), ids=REFUSED)
def test_every_reader_refuses_front_matter_past_a_limit_and_says_what_to_change(header, change):
    for reader in ({"strict": True}, {"custody": True}, {"strict": True, "skill_header": True}, {"reject_invalid_values": True}):
        with pytest.raises(vault_module.FrontmatterError, match=f"^FRONTMATTER_WORK_LIMIT: .*{change}"):
            vault_module.parse_frontmatter(_page(header), **reader)
    for read in (
        vault_module.yaml_safe_load, bounded_yaml.safe_load, bounded_yaml.compose,
        lambda text: bounded_yaml.safe_load(text.encode()),
        lambda text: bounded_yaml.compose(text, vault_module._YAML_SAFE_LOADER),
    ):
        with pytest.raises(bounded_yaml.YamlWorkLimit, match=change):
            read(header)
    assert vault_module.parse_frontmatter(_page(header))[0] == {}
    assert vault_module.yaml_scalar(header) == json.dumps(header, ensure_ascii=False)


def test_a_reader_answers_soon_when_aliases_repeat_a_value_many_times():
    """The refusal comes before the value is walked, so the child process ends long before its time limit."""
    child = subprocess.run([sys.executable, "-c", """
import json, yaml
from evermatter import bounded_yaml
for first, item in (("[x, x]", "[*a{0}, *a{0}]"), ("{k: 1}", "{{<<: [*a{0}, *a{0}]}}")):
    text = f"a0: &a0 {first}\\n" + "\\n".join(f"a{n}: &a{n} " + item.format(n - 1) for n in range(1, 60))
    try:
        json.dumps(bounded_yaml.safe_load(text))
    except bounded_yaml.YamlWorkLimit:
        print("refused")
"""], capture_output=True, text=True, encoding="utf-8", timeout=60, check=False,
        env={**os.environ, "PYTHONPATH": str(ROOT / "src")})

    assert child.stdout.split() == ["refused", "refused"], child.stderr[-2000:]


@pytest.mark.parametrize("header", [
    "defaults: &d {mode: normal, tags: [a, b]}\n" + "\n".join(f"s{n}: {{<<: *d, n: {n}}}" for n in range(1000)),
    "hash: 0x" + "f" * 64,
    "count: " + "7" * 1000,
    "text: 2026 " + "was a long year " * 500,
    "text: 1" + "a" * 5000,
    'text: "' + "7" * 5000 + '"',
    "text: |\n  " + "7" * 5000,
    "items:\n" + "\n".join(f"  - &i{n} {'word ' * 40}\n  - *i{n}" for n in range(500)),
], ids=["shared defaults", "hash", "number", "prose", "word", "quoted", "block", "one alias each"])
def test_a_long_text_within_the_limits_still_reads(header):
    expected = yaml.load(header, Loader=yaml.SafeLoader)

    assert bounded_yaml.safe_load(header) == expected
    assert vault_module.parse_frontmatter(_page(header), custody=True)[0] == expected


def test_each_parser_answers_for_its_own_reading_of_a_byte_order_mark():
    """The two parsers read a mark at the start of a line differently: one sees a comment, the other a mapping."""
    text = "title: x\n\ufeff# : " + "[" * 100 + "]" * 100

    with pytest.raises(bounded_yaml.YamlWorkLimit):
        bounded_yaml.safe_load(text)
    assert vault_module.yaml_safe_load(text) == {"title": "x"}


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
    bounded_yaml.require_bounded(text, loader)
    assert bounded_yaml.compose(text, loader) is not None  # The text is one that the parser reads, at the limit itself.
    with pytest.raises(bounded_yaml.YamlWorkLimit):
        bounded_yaml.require_bounded(_nested(kind, LIMIT + 2), loader)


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


def test_a_stored_copy_that_is_longer_than_its_page_still_reads(vault):
    header = f"title: Fine\nserial: 0x{'f' * 1000}\nparts: [{'&a 0xff, ' + ', '.join(['*a'] * 40)}]"
    fields = vault_module.parse_frontmatter(_page(header), strict=True)[0]
    copy = yaml.safe_dump(fields)

    assert len(str(fields["serial"])) > bounded_yaml.MAX_NUMBER
    assert vault_module.yaml_safe_load(copy, own=True) == fields
    _write(vault, FINE_REL, _page(header))
    assert lexstore.get_store(vault).rebuild_atomic()
    assert FINE_REL in [hit.path for hit in find.find(vault, query="prose", mode="keyword", graph=False)]


@pytest.mark.parametrize("value", [
    "!!timestamp {=: a}", "!!timestamp soon", "!!bool maybe", '!!int ""', "2026-02-30",
])
def test_a_value_that_its_type_cannot_hold_is_one_kind_of_error_for_every_reader(vault, value):
    with pytest.raises(yaml.YAMLError) as refused:
        bounded_yaml.safe_load(f"when: {value}")
    assert isinstance(refused.value, bounded_yaml.YamlValueError) and refused.value.__context__ is None
    with pytest.raises(vault_module.FrontmatterError, match="its YAML type cannot hold"):
        vault_module.parse_frontmatter(_page(f"when: {value}"), strict=True)

    _write(vault, NESTED_REL, _page(f"when: {value}"))
    _write(vault, FINE_REL, FINE)
    assert lexstore.get_store(vault).rebuild_atomic()
    assert FINE_REL in [hit.path for hit in find.find(vault, query="prose", mode="keyword", graph=False)]
    assert create_file.create_file(vault, path=f"{KB}/Notes/new.md", content="# New\n\nHello.\n").path
    found = audit.audit(vault, categories=["frontmatter_compliance"]).findings
    assert NESTED_REL in [finding.path for finding in found if finding.severity == "error"]


def test_a_character_that_no_text_can_hold_is_one_kind_of_error_for_every_reader():
    text = 'a: "' + "\\" + 'UFFFFFFFF"'

    for read in (
        bounded_yaml.safe_load, bounded_yaml.compose, vault_module.yaml_safe_load,
        lambda text: bounded_yaml.load(text, vault_module._YAML_SAFE_LOADER),
        lambda text: bounded_yaml.compose(text, vault_module._YAML_SAFE_LOADER),
    ):
        for header in (text, text + "\nb: " + "[" * 30 + "]" * 30):  # the second one takes the exact pass too
            with pytest.raises(yaml.YAMLError):
                read(header)
    assert vault_module.parse_frontmatter(_page(text))[0] == {}
    with pytest.raises(vault_module.FrontmatterError, match="^INVALID_FRONTMATTER"):
        vault_module.parse_frontmatter(_page(text), strict=True)


@pytest.mark.parametrize("private", [False, True], ids=["own computer", "hosted"])
def test_the_import_sweep_names_a_page_whose_commit_refuses_a_value_and_goes_on(
    stored, writer, monkeypatch, caplog, private
):
    if private:
        monkeypatch.setenv("EVERMATTER_HOSTED_CELL", "1")
    # The sweep itself must leave the name out. An earlier test can have installed the log filter, which hides the line.
    monkeypatch.setattr(privacy_log, "_redact_for_hosted_cell", lambda record: record)
    odd = _write(stored, NESTED_REL, FINE)
    later = f"{KB}/Notes/zz-later.md"
    _write(stored, later, FINE)
    derive = write.frontmatter_json

    def refuse_one(body):
        if body == odd.read_bytes() and not refused:
            refused.append(True)
            raise ValueError("no JSON form")
        return derive(body)

    refused = []
    monkeypatch.setattr(write, "frontmatter_json", refuse_one)
    report = importer.Importer(stored, run=lambda work: work(writer)).sweep()

    assert refused and report.unjudged == {NESTED_REL: importer.UNSTORABLE}
    assert later in report.imported and NESTED_REL not in report.imported
    assert odd.read_bytes() == FINE.encode()
    (line,) = [record.getMessage() for record in caplog.records if "the vault importer left" in record.getMessage()]
    # A hosted log never names a page.
    assert line == f"the vault importer left {'a page' if private else NESTED_REL}: its commit raised ValueError"

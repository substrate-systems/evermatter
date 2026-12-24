"""A link in a page's header keeps the header readable, whatever marks the names hold.

The header is YAML, so a name with an apostrophe or a quote mark stands escaped inside a quoted value. A move
writes the new name by the quoting of its value, and finds an old name that stands escaped.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import test_move_follows_links_in_other_letter_case as cases
import yaml
from test_move_follows_links_in_other_letter_case import (  # noqa: F401  (the two vault modes)
    BUTTER,
    NOTES,
    OLD,
    _lease_environment,
    coordinator_url,
    root,
    served,
    stored,
    vault,
    writer,
)

from evermatter import (
    duplicate_fold,
    header_links,
    move_file,
    pointer_write,
    repoint_links,
    semantic_writes,
    structured_files,
)
from evermatter import vault as vault_module

KB = "Knowledge Base"
LINK = f"[[{OLD[:-3]}]]"
#: Each way in which a header can hold the link, with the value it reads as for a link text.
VALUES = {
    "single": (f"'{LINK}'", lambda link: link),
    "double": (f'"{LINK}"', lambda link: link),
    "list": (f"\n- '{LINK}'\n- other", lambda link: [link, "other"]),
    "flow list": (f"['{LINK}', \"{LINK}\"]", lambda link: [link, link]),
    "label": (f"'{LINK[:-2]}#It''s|it''s one]] and more'", lambda link: f"{link[:-2]}#It's|it's one]] and more"),
    "plain": (f"See {LINK} today  # why {LINK}", lambda link: f"See {link} today"),
    "folded plain": (f"See {LINK}\n  and rest", lambda link: f"See {link} and rest"),
    "block": (f"|-\n  {LINK}", lambda link: link),
}
NAMES = ["Anna's butter", 'A "b" c', "'Tis", '"Q" b', "A, B", "{A}", "- x", "& a", "true", "2024-01-02"]
#: One linking page of each kind.
KINDS = {
    "note": f"{NOTES}/Shopping.md",
    "insight": f"{NOTES}/Insights/Shopping insight.md",
    "entity": f"{KB}/Entities/Concepts/Shopping entity.md",
    "source": f"{KB}/Sources/Articles/Shopping source.md",
    "evidence": f"{KB}/Evidence/Trial/Shopping evidence.md",
    "plan": f"{KB}/Planning/Shopping plan.md",
    "record": f"{KB}/Records/Trips/Shopping record.md",
    "top": f"{KB}/Shopping top.md",
    "daily": "Daily/Shopping daily.md",
}


def _page(value: str, kind: str = "note", body: str = "x") -> str:
    return f"---\ntitle: Shopping {kind}\ntype: {kind}\nrelated: {value}\n---\n# Shopping {kind}\n\n{body}\n"


def _related(text: str) -> object:
    match = vault_module._FM_PATTERN.match(text)
    assert match is not None
    return yaml.safe_load(match.group(1))["related"]


def _renamed(name: str) -> str:
    return f"{NOTES}/Food/{name}.md"


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("shape", VALUES)
def test_the_header_reads_as_before_with_the_new_link(shape: str, name: str) -> None:
    value, read = VALUES[shape]
    text = _page(value, body=f"In the body {LINK}.")

    rewritten, count = semantic_writes.rewrite_wikilinks_for_move(text, OLD, _renamed(name))

    assert _related(rewritten) == read(f"[[{NOTES}/Food/{name}]]")
    assert f"In the body [[{NOTES}/Food/{name}]]." in rewritten
    # The way back finds the escaped name, in the header too.
    back, returned = semantic_writes.rewrite_wikilinks_for_move(rewritten, _renamed(name), OLD)
    assert _related(back) == _related(text)
    # A comment holds no value: its link is text, as a body link is.
    assert returned == count == len(vault_module._scan_wikilinks(text))


@pytest.mark.parametrize("name", NAMES)
def test_an_unquoted_link_is_quoted_only_when_its_name_needs_it(name: str) -> None:
    for written, new in (("[[Butter]]", name), (LINK, f"{NOTES}/Food/{name}")):
        rewritten, _count = semantic_writes.rewrite_wikilinks_for_move(_page(written), OLD, _renamed(name))
        assert _related(rewritten) in ([[new]], f"[[{new}]]")
        if new.isidentifier() and new != "true" or new.endswith("Anna's butter"):
            assert f"related: [[{new}]]\n" in rewritten


def test_a_value_that_no_escape_touches_keeps_every_other_byte() -> None:
    text = _page(f"'It''s {LINK}'\nplain: [[Other]] # it's\nquoted: \"a \\\"b\\\" [[Other's]]\"")

    rewritten, count = semantic_writes.rewrite_wikilinks_for_move(text, OLD, _renamed("Bread"))

    assert count == 1
    assert rewritten == text.replace(LINK, f"[[{NOTES}/Food/Bread]]")


def test_a_header_that_no_reader_parses_is_rewritten_as_its_bytes() -> None:
    broken = _page(f"'[[{NOTES}/Food/Anna's butter]]'")

    rewritten, count = semantic_writes.rewrite_wikilinks_for_move(broken, _renamed("Anna's butter"), OLD)

    assert (rewritten, count) == (_page(f"'{LINK}'"), 1)


@pytest.mark.parametrize("mark", ["'", '"'])
def test_a_move_writes_a_readable_header_on_every_kind_of_page(root: Path, mark: str) -> None:  # noqa: F811
    name = "Anna's butter" if mark == "'" else 'The "best" butter'
    pages = {rel: _page(f"{mark}{LINK}{mark}", kind) for kind, rel in KINDS.items() if kind != "insight"}
    cases._save(root, {OLD: BUTTER, **pages})

    _preview, result = cases._move(root, OLD, _renamed(name), record_repoints=True)

    for rel in pages:
        assert _related(cases._bytes(root, rel)) == f"[[{NOTES}/Food/{name}]]", rel
    assert result["wikilinks_updated"] == len(pages)

    # The escaped name is found again: the index, the next move and the undo of the append-only pages.
    assert {path for path, _raw in cases._links(root, _renamed(name))} == set(pages)
    assert {raw for _path, raw in cases._links(root, _renamed(name))} == {f"{NOTES}/Food/{name}"}
    move_file.move_file(root, old_path=_renamed(name), new_path=OLD, undo_lineage=True)
    assert {rel: cases._bytes(root, rel) for rel in pages} == pages


def test_a_compiled_page_follows_the_new_name(root: Path) -> None:  # noqa: F811
    unit = "- [decision] Buy it. ^buy\n"
    text = _page(f"'{LINK}'", "insight", unit)
    cases._save(root, {OLD: BUTTER, KINDS["insight"]: text})

    cases._move(root, OLD, _renamed("Anna's butter"))

    assert _related(cases._bytes(root, KINDS["insight"])) == f"[[{NOTES}/Food/Anna's butter]]"


@pytest.mark.parametrize("name", ["'Tis", "A, B"])
def test_an_append_only_page_may_quote_a_value_that_the_new_name_forces_into_quotes(
    root: Path, name: str,  # noqa: F811
) -> None:
    source = KINDS["source"]
    text = _page("[[Butter]]\nnote: See [[Butter]] now", "source")
    cases._save(root, {OLD: BUTTER, source: text})

    cases._move(root, OLD, _renamed(name), record_repoints=True)

    assert _related(cases._bytes(root, source)) == f"[[{name}]]"
    move_file.move_file(root, old_path=_renamed(name), new_path=OLD, undo_lineage=True)
    assert cases._bytes(root, source) == text


@pytest.mark.parametrize(("before", "after"), [
    ("[[Butter]]", "'[[Butter]]'"),
    ("See [[Butter]] now", "'See [[It''s]] then'"),
    ("'[[Butter]] now'", "'[[It''s]] then'"),
    ("'[[Butter]]'", "'[[Another''s]]'"),
])
def test_the_pointer_proof_admits_no_other_byte(tmp_path: Path, before: str, after: str) -> None:
    def same(old: str, new: str) -> bool:
        return (old, new) == ("Butter", "It's")

    declared = pointer_write.Declared(moves={OLD: _renamed("It's")})
    spans = pointer_write.prove(
        tmp_path, KINDS["source"], _page("'[[Butter]]'"), _page("'[[It''s]]'"), declared, same_page=same
    )
    assert [(span.key, span.before, span.after) for span in spans] == [("Butter", "Butter", "It''s")]
    with pytest.raises(pointer_write.PointerWriteError, match="APPEND_ONLY"):
        pointer_write.prove(tmp_path, KINDS["source"], _page(before), _page(after), declared, same_page=same)


def test_a_link_in_another_letter_case_is_found_escaped(root: Path) -> None:  # noqa: F811
    old = _renamed("Anna's Butter")
    linker = KINDS["note"]
    cases._save(root, {old: BUTTER.replace("Butter", "Anna's Butter"), linker: _page("'[[Notes/food/anna''s butter]]'")})

    cases._move(root, old, _renamed("Bob's bread"))

    assert _related(cases._bytes(root, linker)) == "[[Notes/Food/Bob's bread]]"


def test_repoint_links_and_a_duplicate_fold_follow_an_escaped_name(root: Path) -> None:  # noqa: F811
    old, new, linker = _renamed("Anna's butter"), _renamed("Bob's bread"), KINDS["note"]
    cases._save(root, {new: BUTTER, linker: _page("'[[Notes/Food/Anna''s butter]]'")})

    rewritten, *_counts = repoint_links._rewrite(
        cases._bytes(root, linker), [(old, new)], (), {}, body_immutable=False
    )

    folded = duplicate_fold._repoint(root, cases._bytes(root, linker), [(old, new)], None)
    assert rewritten == folded == _page("'[[Notes/Food/Bob''s bread]]'")


def test_a_record_filename_migration_escapes_the_new_name() -> None:
    old, new = f"{KB}/Records/Trips/items/1.md", f"{KB}/Records/Trips/items/Anna's trip.md"
    text = _page(f"'[[{old[:-3]}]]'")

    rewritten, count, ambiguous = structured_files._rewrite_links(text, old, new, allow_bare=True)

    assert (_related(rewritten), count, ambiguous) == (f"[[{new[:-3]}]]", 1, False)
    assert structured_files._rewrite_links(rewritten, new, old, allow_bare=True)[0] == text


def test_a_row_of_an_earlier_release_answers_under_the_name_it_reads_as(
    served: Path, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
) -> None:
    name, linker = _renamed("Anna's butter"), KINDS["note"]
    with monkeypatch.context() as earlier:
        earlier.setattr(header_links.LinkQuoting, "read", lambda _self, _at, raw: raw)
        cases._save(served, {name: BUTTER, linker: _page("'[[Notes/Food/Anna''s butter#Salted]]'")})

    assert cases._links(served, name) == [(linker, "Notes/Food/Anna's butter#Salted")]

    cases._move(served, name, _renamed("Bob's bread"))
    assert _related(cases._bytes(served, linker)) == "[[Notes/Food/Bob's bread#Salted]]"


def test_a_page_without_a_header_link_costs_no_parse(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(self) -> list:
        raise AssertionError("the header was parsed")

    monkeypatch.setattr(header_links.LinkQuoting, "_scan", refuse)
    text = _page("'[[Other]]'", body=f"{LINK} and [[Anna''s \\ page]]")
    vault_module._scan_wikilinks(text)
    assert semantic_writes.rewrite_wikilinks_for_move(text, OLD, _renamed("Anna's"))[1] == 1

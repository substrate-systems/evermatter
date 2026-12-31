"""Quote control characters in front matter values, so that every saved page reads back."""

from __future__ import annotations

import datetime as dt
import itertools
from pathlib import Path

import pytest

from evermatter import add as add_module
from evermatter import preserve as preserve_module
from evermatter import vault as vault_module

TODAY = dt.date(2026, 8, 17)
CODE_POINTS = (*range(0x7F, 0xA0), 0x2028, 0x2029, 0xFEFF, 0xFFFE, 0xFFFF)
PLACES = {
    "start": "{}Harbour tide table", "middle": "Harbour{}tide table", "end": "Harbour tide table{}",
    "start and colon": "{}Harbour: tide table", "middle and colon": "Harbour: tide{}table",
    "end and colon": "Harbour: tide table{}",
}
#: Every code point once, at each place in turn: a save costs far more than a rendered value, which is tested at all.
SAVED = tuple(zip(CODE_POINTS, itertools.cycle(PLACES.values()), strict=False))


def _fields(vault: Path, relative: str) -> dict:
    text = (vault / relative).read_bytes().decode("utf-8")
    return vault_module.parse_frontmatter(text)[0]


def _saved_files(vault: Path) -> set[str]:
    return {path.relative_to(vault).as_posix() for path in vault.rglob("*") if path.is_file()}


@pytest.mark.parametrize("text", PLACES.values(), ids=PLACES)
def test_every_writer_of_a_header_value_reads_back(text: str) -> None:
    for code in (*range(0x20), *CODE_POINTS, 0xE9, 0x1F600, 0x1FFFE, 0x10FFFF):
        value = text.format(chr(code))
        lines = [f"title: {vault_module.yaml_scalar(value)}", f"file: {vault_module.yaml_text(value)}"]
        lines += [f"names: {vault_module.yaml_json([{'name': value}])}",
                  f"ascii: {vault_module.yaml_json(value, ascii_only=True)}", "class: private"]
        fields = vault_module.parse_frontmatter("---\n" + "\n".join(lines) + "\n---\nText.\n", strict=True)[0]
        assert fields == {
            "title": value, "file": value, "names": [{"name": value}], "ascii": value, "class": "private",
        }, hex(code)


def test_a_source_reads_back_whatever_character_its_title_holds(vault: Path, source_schema) -> None:
    lost = []
    for code, text in SAVED:
        title = text.format(chr(code))
        saved = add_module.add(
            vault, source_schema, title=title, content=f"Text {code}.", source_type="article",
            url="https://example.org/tides",
            sensitivity=["health"], today=TODAY,
        )
        fields = _fields(vault, saved.path)
        read = (fields.get("type"), bool(fields.get("evermatter_id")), fields.get("sensitivity"), fields.get("title"))
        # A title loses the space at its ends, and some of these characters count as space.
        if read != ("source", True, ["health"], title.strip()):
            lost.append((hex(code), read))
    assert not lost, f"{len(lost)} of {len(CODE_POINTS)}: {lost}"


def test_a_file_reads_back_whatever_character_its_name_holds(vault: Path) -> None:
    lost = []
    for code, text in SAVED:
        saved = preserve_module.preserve(
            vault, scope="Harbour", category="tables", filename=f"{text.format(chr(code))} {code:x}.txt",
            content=f"Text {code}.", sensitivity=["health"], today=TODAY,
        )
        fields = _fields(vault, saved.sidecar_path)
        read = (fields.get("type"), bool(fields.get("evermatter_id")), fields.get("sensitivity"), fields.get("title"))
        if read != ("source", True, ["health"], f"Evidence: {Path(saved.path).name}"):
            lost.append((hex(code), read))
    assert not lost, f"{len(lost)} of {len(CODE_POINTS)}: {lost}"


def test_a_page_that_would_not_read_back_is_refused_and_nothing_is_stored(vault: Path, source_schema, monkeypatch) -> None:
    before = _saved_files(vault)
    for module in (add_module, preserve_module):
        monkeypatch.setattr(module, "yaml_scalar", lambda value: f'"{value}')

    with pytest.raises(add_module.AddError) as source:
        add_module.add(
            vault, source_schema, title="Harbour", content="Text.", source_type="article",
            url="https://example.org/tides", today=TODAY,
        )
    with pytest.raises(preserve_module.PreserveError) as evidence:
        preserve_module.preserve(
            vault, scope="Harbour", category="tables", filename="tides.txt", content="Text.", today=TODAY,
        )

    for refused in (source, evidence):
        assert refused.value.code == "INVALID_FRONTMATTER"
        assert refused.value.reason.startswith("draft frontmatter is invalid")
    assert _saved_files(vault) == before


def test_a_character_that_no_file_can_hold_is_refused(vault: Path, source_schema) -> None:
    before = _saved_files(vault)
    with pytest.raises(add_module.AddError) as source:
        add_module.add(
            vault, source_schema, title="Harbour\ud800tide", content="Text.", source_type="article",
            url="https://example.org/tides", today=TODAY,
        )
    with pytest.raises(preserve_module.PreserveError) as evidence:
        preserve_module.preserve(
            vault, scope="Harbour", category="tables", filename="tide\ud800.txt", content="Text.", today=TODAY,
        )
    assert (source.value.code, evidence.value.code) == ("INVALID_FRONTMATTER",) * 2
    assert _saved_files(vault) == before


@pytest.mark.parametrize(("value", "written"), [
    ("Harbour tide table", "Harbour tide table"),
    ("Marée à l'île", "Marée à l'île"),
    ("Tides \U0001f30a", "Tides \U0001f30a"),
    ("Harbour: tides", '"Harbour: tides"'),
    ("[Harbour], #2", '"[Harbour], #2"'),
    ('Harbour: "low" tide', '"Harbour: \\"low\\" tide"'),
    ("2026-08-17", '"2026-08-17"'),
    ("true", '"true"'),
    ("Harbour\u00a0tides", "Harbour\u00a0tides"),
])
def test_an_ordinary_title_keeps_its_exact_bytes(value: str, written: str) -> None:
    assert vault_module.yaml_scalar(value) == written


def test_a_path_stays_plain_when_it_reads_back() -> None:
    assert vault_module.yaml_text("Evidence/Harbour/a, b.pdf") == "Evidence/Harbour/a, b.pdf"
    assert vault_module.yaml_text("Evidence/Harbour/a #2.pdf") == '"Evidence/Harbour/a #2.pdf"'


@pytest.mark.parametrize("item", ["?tide", "?", "what?now", "Which tide?"])
def test_a_question_mark_in_a_list_reads_back(item: str) -> None:
    fields = {"names": [item, "plain"], "class": "private"}
    text = f"---\n{vault_module.serialize_frontmatter(fields)}\n---\nText.\n"
    assert vault_module.parse_frontmatter(text, strict=True)[0] == fields


def test_half_a_character_is_never_written_as_an_escape() -> None:
    for write in (vault_module.yaml_scalar, vault_module.yaml_text, vault_module.yaml_json):
        with pytest.raises(UnicodeEncodeError):
            write("tide \ud800 table").encode("utf-8")

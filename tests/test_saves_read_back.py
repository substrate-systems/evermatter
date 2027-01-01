"""What a save writes reads back, whatever text a person gives it.

Hypothesis draws the values: the same ones on every CI run, new ones on each local run. It prints a value that
fails. Add that value as an `@example` beside the repair.
"""

from __future__ import annotations

import datetime as dt
import itertools
from pathlib import Path

from hypothesis import HealthCheck, Phase, given, settings
from hypothesis import strategies as st

from evermatter import add as add_module
from evermatter import note as note_module
from evermatter import preserve as preserve_module
from evermatter import set_frontmatter_field as set_module
from evermatter import vault as vault_module

TODAY = dt.date(2026, 8, 17)
#: Every character that a file can hold, and more often those that YAML or a file name gives a meaning.
ANY_TEXT = st.text(
    st.characters(exclude_categories=["Cs"]) | st.sampled_from("ab1 -:#?&*!|>'\"%@`~,[]{}\\/.=+_\t\n\x7f\x85\x92\u2028\ufeff"),
    max_size=12,
)
#: A title needs a letter, and a save drops the space around it.
TITLES = ANY_TEXT.map(lambda text: f"Tide{text}table".strip())
TAGS = st.lists(st.from_regex(r"[a-z][a-z0-9-]{0,8}", fullmatch=True), max_size=3, unique=True)
CLASSES = st.sampled_from([["health"], ["financial"], []])

#: A save costs far more than a value, so it gets fewer examples and no search for the smallest one that fails, which can
#: outlast the time limit of a test. The examples share one vault, each with its own text.
VALUE = settings(max_examples=5000, deadline=None)
SAVE = settings(
    max_examples=25, deadline=None, report_multiple_bugs=False, phases=[Phase.explicit, Phase.reuse, Phase.generate],
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
_serial = itertools.count()


def _header(vault: Path, relative: str) -> dict:
    return vault_module.parse_frontmatter((vault / relative).read_bytes().decode("utf-8"), strict=True)[0]


def _typed(value: object) -> object:
    """A value with the type of each item, for `True == 1 == 1.0` in Python."""
    return [_typed(item) for item in value] if isinstance(value, list) else (type(value), value)


SCALAR = ANY_TEXT | st.integers() | st.floats(allow_nan=False) | st.booleans() | st.none()


@VALUE
@given(value=SCALAR | st.lists(SCALAR, max_size=4))
def test_a_header_value_reads_back(value: object) -> None:
    page = f"---\n{vault_module.serialize_frontmatter({'before': 'x', 'field': value, 'after': 'y'})}\n---\nText.\n"
    read = vault_module.parse_frontmatter(page, strict=True)[0]
    assert read == {"before": "x", "field": value, "after": "y"}
    assert _typed(read["field"]) == _typed(value)


@SAVE
@given(title=TITLES, tags=TAGS, classes=CLASSES)
def test_a_saved_source_keeps_its_header(vault: Path, source_schema, title: str, tags: list[str], classes: list[str]) -> None:
    saved = add_module.add(
        vault, source_schema, title=title, content=f"Text {next(_serial)}.", source_type="article",
        url="https://example.org/tides", tags=tags, sensitivity=classes, today=TODAY,
    )
    header = _header(vault, saved.path)
    assert (header["type"], header["title"], header.get("tags") or []) == ("source", title, tags)
    assert (header.get("sensitivity") or []) == classes and header["evermatter_id"]


@SAVE
@given(name=ANY_TEXT, classes=CLASSES)
def test_a_saved_file_keeps_its_header(vault: Path, name: str, classes: list[str]) -> None:
    serial = next(_serial)
    saved = preserve_module.preserve(
        vault, scope="Harbour", category="tables", filename=f"tide{name}{serial}.txt", content=f"Text {serial}.",
        sensitivity=classes, today=TODAY,
    )
    header = _header(vault, saved.sidecar_path)
    assert (header["type"], header["title"]) == ("source", f"Evidence: {Path(saved.path).name}")
    assert (header.get("sensitivity") or []) == classes and header["evermatter_id"]


@SAVE
@given(title=TITLES, tags=TAGS)
def test_a_new_note_keeps_its_header(vault: Path, title: str, tags: list[str]) -> None:
    serial = next(_serial)
    saved = note_module.note(
        vault, content=f"# Tides\n\nText {serial}.\n", note_type="insight", title=title, slug=f"tides-{serial}",
        status="draft", tags=tags, today=TODAY,
    )
    header = _header(vault, saved.path)
    assert (header["type"], header["title"], header.get("tags") or []) == ("insight", title, tags)
    assert header["evermatter_id"]


@SAVE
@given(value=ANY_TEXT.filter(str.strip) | st.lists(ANY_TEXT.filter(str.strip), min_size=1, max_size=3))
def test_a_changed_field_reads_back_and_the_rest_stays(vault: Path, value: object) -> None:
    saved = note_module.note(
        vault, content="# Tides\n\nText.\n", note_type="insight", title="Tides", slug=f"changed-{next(_serial)}",
        status="draft", today=TODAY,
    )
    before = _header(vault, saved.path)
    set_module.set_frontmatter_field(vault, path=saved.path, field="harbour", value=value, why="a test", today=TODAY)
    after = _header(vault, saved.path)
    assert after.pop("harbour") == value
    assert {**after, "updated": None} == {**before, "updated": None}

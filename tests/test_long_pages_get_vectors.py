"""A long page is charged what its preparation takes, so it gets vectors instead of being parked."""

from __future__ import annotations

import gc
import sqlite3
import sys
import tracemalloc
from pathlib import Path

import numpy as np
import pytest

from evermatter import (
    adopt,
    embedding_index,
    embeddings,
    find_corpus,
    find_types,
    markdown_regions,
    media_readings,
    preserve,
    provenance,
    runtime_resources,
    semantic_blocks,
    semantic_index,
)
from evermatter.vault_store import vectors

HEAD = "---\ntype: insight\ntitle: Long page\n---\n\n"
REL = "Knowledge Base/Notes/Insights/long.md"
WIDTH = 1024
#: One line or block of each kind that a page repeats.
KINDS = {
    "empty lines": "\n",
    "one-letter paragraphs": "a\n\n",
    "long lines": "word " * 60 + "\n",
    "timed lines": "[00:01] Ann: we meet on Monday\n",
    "headings": "## Decision\n\nx\n",
    "short statements": "- [decision] a\n",
    "headed statements": "## Decision\n- status: active\n",
    "nested lists": "- a\n  - b\n",
    "links": "[[A]] [[B]] [[C]]\n",
    "links between emoji": "😀 [[a]] " * 50 + "\n",
    "table rows": "| a | b |\n",
    "wide text": "- [decision] " + "ü" * 200 + " #tag\n",
    "quoted lists": "> - a\n",
    "one line of emoji words": "😀 " * 60,
    # A character outside Latin-1 is an object of its own wherever a reader makes a list of a text's characters.
    "Russian prose with a link": "слово " * 60 + "[[a]]\n",
    "Chinese prose with a link": "我们今天开会" * 20 + "[[a]]\n",
    "Russian prose with a link and code": "слово " * 60 + "[[a]] `x`\n",
    "Russian lines in code": "```\nслово слово\n```\n[[a]]\n",
    "timed lines with code": "[00:01] Ann: we `meet` on\tMonday ~5\n",
    "quoted paragraphs": "> > a\n\n",
    "nested headings": "".join("#" * n + " Part\n\n" + "😀 " + "word " * 80 + "\n\n" for n in range(1, 5)),
    "nested headings with curly quotes": "".join("#" * n + " Part\n\n" + "it’s " * 80 + "\n\n" for n in range(1, 7)),
    "one line with an emoji here and there": "word " * 400 + "😀 ",
    "long statements with an emoji": "- [decision] " + "word " * 400 + "😀\n",
    "one line of single letters": "я " * 60,
    "one line of number signs": "## " * 60,
    "one line of short sentences": "1." * 100,
    "relations with many targets": "## Decision\n- relations: " + "a: [[b]], " * 200 + "\n",
    "relations with short targets": "## Decision\n- relations: " + "a," * 400 + "\n",
    "a long Russian relation": "## Decision\n- relations: " + "слово" * 400 + "\n",
    "a Russian list with links": "- [decision] " + "слово " * 60 + "[[a]]\n",
    **{f"statements ended by {end!a}": "- [decision] a" + end for end in ("\r", "\r\n", "\v", "\x85", "\u2028")},
}


def cut(root: Path, source: str):
    page = find_corpus.parse_page(root / REL, 1.0, root, content=source.encode(), resolved_relative=REL)
    chunks = embeddings._chunks_for_page(root, page, allow_encode=False)
    return page, chunks, semantic_index.current_parent_index_state(root, REL, source=source)


def charge(root: Path, source: str, *, width: int) -> int:
    """What the preparation reserves for the page, cut included, and releases again."""
    page, chunks, state = cut(root, source)
    with runtime_resources.parser_preparation(len(source.encode())) as preparation:
        preparation.reserve_source(len(source.encode()))
        preparation.hold(source.encode(), vectors=True)
        preparation.check_page(page, vector_dim=0)
        preparation.check_projections(chunks, state.occurrences, vector_dim=width)
        return preparation.reserved


@pytest.mark.parametrize("kind", KINDS)
def test_the_charge_covers_the_measured_peak_of_every_kind_of_line(tmp_path: Path, kind: str) -> None:
    cut(tmp_path, HEAD + "warm\n")
    source = HEAD + KINDS[kind] * min(1_500, 600_000 // len(KINDS[kind].encode()))
    gc.collect()
    tracemalloc.start()
    try:
        cut(tmp_path, source)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()

    # Nobody writes a page of single emoji or of number signs: the first only has to stay under the charge, and the
    # second gets a smaller margin, because Python 3.11 needs more memory for its many short words than later versions.
    margin = {"one line of emoji words": 1, "one line of number signs": 1.2}.get(kind, 1.3)
    assert runtime_resources._vector_page_bytes(source) >= margin * peak


@pytest.mark.parametrize(
    "source",
    [
        pytest.param("".join(f"[{n // 60:02}:{n % 60:02}] Ann: a\n" for n in range(12_500)), id="session transcript"),
        pytest.param("a line of a scanned document\n" * 20_000, id="scanned document"),
        pytest.param(("word " * 120 + "\n\n") * 1_000, id="long article"),
    ],
)
def test_a_long_page_fits_the_preparation_limit(tmp_path: Path, source: str) -> None:
    assert charge(tmp_path, HEAD + source, width=WIDTH) <= (
        runtime_resources.SEMANTIC_PREPARATION_BYTES - runtime_resources.SEMANTIC_SMALL_RESERVE_BYTES
    )


@pytest.mark.parametrize(
    ("said", "count"),
    [
        ("a", 5_000), ("[Ann]: we meet on Monday", 4_500), ("\N{GRINNING FACE} " + "word " * 12, 4_000),
        ("слово " * 12, 4_000), ("word " * 200, 1_500),
    ],
    ids=["letters", "speakers", "emoji", "Russian", "long lines"],
)
def test_a_timed_transcript_is_cut_in_batches_inside_its_reservation(
    tmp_path: Path, monkeypatch, said: str, count: int,
) -> None:
    monkeypatch.setenv("EVERMATTER_SEMANTIC_SEGMENTS", "1")
    monkeypatch.setattr(embeddings, "embed_texts", lambda texts, is_query=False: np.stack([
        np.random.default_rng(len(text) + 7 * n).standard_normal(WIDTH, dtype=np.float32) for n, text in enumerate(texts)
    ]))
    lines = "".join(f"[{n // 3600}:{n // 60 % 60:02}:{n % 60:02}] {said} {n}\n" for n in range(0, 5 * count, 5))
    source = HEAD.replace("type: insight", "type: insight\nmedia_type: audio") + "## Extracted text\n\n" + lines

    def segments() -> tuple[list[str], int | None, int]:
        with runtime_resources.parser_preparation(len(source.encode())) as preparation:
            preparation.hold(source.encode(), vectors=True)
            page = find_corpus.parse_page(tmp_path / REL, 1.0, tmp_path, content=source.encode(), resolved_relative=REL)
            batch = preparation.reserve_topics(page, vector_dim=WIDTH)
            return embeddings._chunks_for_page(tmp_path, page, topic_batch=batch), batch, preparation.reserved

    segments()
    gc.collect()
    tracemalloc.start()
    try:
        chunks, batch, reserved = segments()
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()

    assert batch is not None and sum(chunk.count("[") for chunk in chunks) >= count
    assert peak <= reserved


def test_a_page_that_cannot_fit_is_still_refused(tmp_path: Path) -> None:
    with pytest.raises(runtime_resources.PreparationBudgetExceeded):
        charge(tmp_path, HEAD + "- [decision] a\n" * 20_000, width=WIDTH)
    assert runtime_resources.semantic_preparation_status()["reserved_bytes"] == 0


#: Pages for which the bound on vectors alone is the larger one.
DEAR = {
    "a frontmatter list of links": HEAD.replace("---\n\n", "sources:\n" + "- '[[Some page]]'\n" * 1_500 + "---\n\n") + "text\n",
    "a list of long items in a two-byte script": HEAD + ("- " + "\u0430" * 1_000 + "\n") * 300,
    "long items with links in a two-byte script": HEAD + ("- " + "\u0430" * 400 + " [[a]] [[b]] [[c]]\n") * 300,
}


def general_charge(source: str, page, chunks: list[str], units, *, timed: int = 0) -> tuple[int, int, int]:
    """What every reader of the page is charged to parse, cut and publish it."""
    lines = 1 + sum(source.count(end) for end in "\n\v\f\x1c\x1d\x1e\x85\u2028\u2029")
    frontmatter = find_corpus.FRONTMATTER_PATTERN.match(source).group(1)
    parse = 8 * len(source.encode()) + 4096 * lines + 512 * len(frontmatter.encode())
    parse += 2 * runtime_resources._yaml_expanded_cost(frontmatter, maximum=1 << 40)
    count = page.body.count("\n") + (len(page.body) + 249) // 250 + 1
    text = len(page.body.encode()) + count * len(page.title.encode())
    reuse = (4 if len(source.encode()) > 1024 else 1) * 1024 * 1024
    cut_page = parse + 4 * text + (count + lines) * (4096 + 32 * max(1, timed)) + reuse
    text = sum(len(chunk.encode()) for chunk in chunks) + sum(len(unit.content.encode()) for unit in units)
    return parse, cut_page, parse + 4 * text + (len(chunks) + len(units)) * (4096 + 32 * WIDTH) + reuse


def charges(monkeypatch, source: str, page, chunks: list[str], units, *, timed: int = 0) -> tuple[int, int, int]:
    """What a page prepared for its vectors is charged at each of the three stages."""
    asked: list[int] = []
    monkeypatch.setattr(runtime_resources.SemanticPreparation, "reserve", lambda _self, amount: asked.append(amount))
    with runtime_resources.parser_preparation(len(source.encode())) as preparation:
        preparation.limit = 1 << 40
        preparation.hold(source.encode(), vectors=True)
        parsed = asked[-1]
        preparation.check_page(page, vector_dim=timed)
        preparation.check_projections(chunks, units, vector_dim=WIDTH)
    return parsed, asked[-2], asked[-1]


@pytest.mark.parametrize("timed", [0, WIDTH])
@pytest.mark.parametrize("kind", [*KINDS, *DEAR])
def test_no_page_is_charged_more_than_every_other_reader_of_it(tmp_path: Path, monkeypatch, kind: str, timed: int) -> None:
    source = DEAR.get(kind) or HEAD + KINDS[kind] * 40
    page, chunks, state = cut(tmp_path, source)

    held = charges(monkeypatch, source, page, chunks, state.occurrences, timed=timed)
    general = general_charge(source, page, chunks, state.occurrences, timed=timed)

    assert all(ours <= theirs for ours, theirs in zip(held, general, strict=True))


#: Pages whose Markdown a reader parses while they are prepared for their vectors.
PARSED = {
    "an origin comment": "<!-- exomem-origin:v2 -->\n" + "[00:01] Ann: we meet `x` on Monday\n" * 50,
    "an origin comment in capitals": "<!-- EXOMEM-ORIGIN:v2 -->\n" + "[00:01] Ann: we meet on Monday\n" * 50,
    "a named section with code": "## Talk\n- id: talk-1\n" + "[00:01] Ann: we meet `x` on Monday ^b\n" * 50,
    "a named section with quotes": "## Talk\n- id: talk-1\n\n^b\n\n" + "> > a\n\n" * 50,
}


@pytest.mark.parametrize("kind", PARSED)
def test_a_page_whose_markdown_is_parsed_keeps_the_general_charge_at_every_stage(
    tmp_path: Path, monkeypatch, kind: str,
) -> None:
    source = HEAD + PARSED[kind]
    page, chunks, state = cut(tmp_path, source)

    held = charges(monkeypatch, source, page, chunks, state.occurrences)

    assert held == general_charge(source, page, chunks, state.occurrences)


def test_lone_carriage_returns_count_only_in_the_lower_page_charge(tmp_path: Path, monkeypatch) -> None:
    source = HEAD + "<!-- exomem-origin:v2 -->\n" + "- a\r" * 1_000 + "last\n"
    page, chunks, state = cut(tmp_path, source)

    assert charges(monkeypatch, source, page, chunks, state.occurrences) == general_charge(
        source, page, chunks, state.occurrences,
    )
    assert runtime_resources._vector_page_bytes(source) == runtime_resources._vector_page_bytes(source.replace("\r", "\n"))


@pytest.mark.parametrize("line_end", ["\n", "\r\n", "\r"], ids=ascii)
def test_a_decoded_reading_can_trigger_the_origin_scan(tmp_path: Path, monkeypatch, line_end: str) -> None:
    digest = "a" * 64
    unit = media_readings.Unit("c1", (0.0, 0.0, 0.5, 0.5), "exomem-origin:v2", None)
    batch = media_readings.Batch(digest, 1, "nembi", media_readings.CLIENT, None, units=(unit,))
    block = media_readings.render([batch]).replace("exomem-origin", r"\u0065xomem-origin").replace("\n", line_end)
    head = HEAD.replace("title: Long page", f"title: Long page\nmedia_type: image\nbinary_sha256: {digest}\nreading_units: 1")
    # Search replaces the block with its current reading, completing the opener.
    source = head + "<!--\n" + block + "-->\n\n## Extracted text\n\n" + "A line of `text`.\n" * 50
    assert not provenance.may_have_origin(source)
    page, chunks, state = cut(tmp_path, source)
    assert provenance.has_reserved_opener(find_types.searched_media_body(page.body, page.frontmatter))
    assert "exomem-origin" not in page.search_body

    assert charges(monkeypatch, source, page, chunks, state.occurrences) == general_charge(
        source, page, chunks, state.occurrences,
    )


def test_a_crlf_readings_opener_still_needs_a_blank_line() -> None:
    assert not media_readings.may_have_block("## Readings\r\n```json\r\n")


@pytest.mark.parametrize("line_end", ["\n", "\r\n", "\r", "\x85", "\u2028"], ids=ascii)
@pytest.mark.parametrize("row", ["- id: a", "* ID : a", "+ _id_: a", "  -   - id: a", "-\t__Id -: a", "-\u00a0id:a", "- _-_ id: a"])
def test_every_section_whose_block_names_are_read_is_known_beforehand(monkeypatch, row: str, line_end: str) -> None:
    read: list[str] = []
    names = markdown_regions.obsidian_blocks
    monkeypatch.setattr(markdown_regions, "obsidian_blocks", lambda body: read.append(body) or names(body))
    source = line_end.join(["## Talk", row, "", "text ^b", ""])

    semantic_blocks.scan_semantic_blocks(source)

    assert read and semantic_blocks.may_read_block_names(source)


@pytest.mark.parametrize("text", ["Your ID: 5 ^", "id: a ^", "- your id: a ^", "- a\nid: b ^", "- idea: a ^", "-id: a ^"])
def test_a_word_id_in_running_text_is_no_named_section(text: str) -> None:
    assert not semantic_blocks.may_read_block_names("## Talk\n" + text + "\n")


def scan_page(text: str) -> str:
    return preserve._render_sidecar(
        artifact_name="scan.pdf", scope="Personal", category="documents", date_iso="2026-01-02", text=text,
        media_type="document", evidence_file="Knowledge Base/Evidence/scan.pdf", extracted_by="ocr",
        governance_artifact_path="Knowledge Base/Evidence/scan.pdf", governance_artifact_sha256="0" * 64,
        governance_artifact_size=1,
    )


def imported_page(text: str) -> str:
    planned = {"title": "Talk", "original_path": "talk.txt", "original_sha256": "0" * 64, "original_bytes": 1}
    return adopt.render_text_source(planned, text, date_iso="2026-01-02", collection=None)


def scan_with_readings(text: str) -> str:
    unit = media_readings.Unit("c1", (0.0, 0.0, 0.5, 0.5), "A line read by hand", None)
    batch = media_readings.Batch("0" * 64, 1, "nembi", media_readings.CLIENT, None, units=(unit,))
    return media_readings.with_block(scan_page(text), [batch])


@pytest.mark.parametrize("render", [scan_page, scan_with_readings, imported_page])
def test_a_long_scan_or_import_fits_the_preparation_limit(tmp_path: Path, render) -> None:
    source = render("a line of a scanned document\n" * 12_000)

    assert "`" in source
    assert charge(tmp_path, source, width=WIDTH) <= (
        runtime_resources.SEMANTIC_PREPARATION_BYTES - runtime_resources.SEMANTIC_SMALL_RESERVE_BYTES
    )


@pytest.mark.parametrize("line", ["a line\n", "12 " * 400, "\u0430" * 1_000 + "\n"])
def test_the_claim_reader_keeps_the_general_charge_at_every_stage(tmp_path: Path, monkeypatch, line: str) -> None:
    monkeypatch.setenv("EVERMATTER_CLAIM_LEVEL", "1")
    source = HEAD + line * 50
    page, chunks, state = cut(tmp_path, source)

    held = charges(monkeypatch, source, page, chunks, state.occurrences)

    assert held == general_charge(source, page, chunks, state.occurrences)


def test_a_waiting_page_is_charged_for_the_text_it_keeps(tmp_path: Path) -> None:
    source = HEAD + "word " * 1_000 + "\N{GRINNING FACE}\n"
    _page, _chunks, state = cut(tmp_path, source)
    none = np.zeros((0, WIDTH), dtype=np.float32)
    rows = embeddings.ParentRows(replacement=None, unit=(state, none, 1.0), producer=None)

    assert vectors._rows_bytes(rows) >= 4 * len(state.body)


def test_a_waiting_page_is_charged_for_the_sections_its_headings_keep(tmp_path: Path) -> None:
    source = HEAD + "# A\n\n## B\n\n### C\n\n" + "word " * 1_000 + "\N{GRINNING FACE}\n"
    _page, _chunks, state = cut(tmp_path, source)
    none = np.zeros((0, WIDTH), dtype=np.float32)
    rows = embeddings.ParentRows(replacement=None, unit=(state, none, 1.0), producer=None)

    assert vectors._rows_bytes(rows) >= 4 * 6 * len("word " * 1_000)


def test_waiting_chunks_are_charged_for_a_wide_character_in_the_title(tmp_path: Path) -> None:
    source = HEAD.replace("Long page", "\N{BOOKS}") + ("statement " * 350 + "\n\n") * 20
    _page, chunks, state = cut(tmp_path, source)
    none = np.zeros((0, WIDTH), dtype=np.float32)
    rows = embeddings.ParentRows(replacement=(REL, chunks, none, 1.0), unit=(state, none, 1.0), producer=None)
    kept = sum(map(sys.getsizeof, chunks)) + sys.getsizeof(state.body)

    assert len(chunks) > 10
    assert vectors._rows_bytes(rows) >= kept


@pytest.mark.parametrize(
    "body",
    [
        pytest.param("- supports [[a]]\n" * 2_000, id="note relations"),
        pytest.param(
            "## Decision\n- relations: " + ", ".join(["supports: [[a]]"] * 2_000) + "\n\nWhat we chose.\n",
            id="statement relations",
        ),
        pytest.param("## Decision\n" * 5_000, id="headings without a text"),
        pytest.param("- [decision!] a\n" * 5_000, id="malformed labels"),
        pytest.param("## Decision\n- relations: " + ", ".join(["zzz: [[a]]"] * 2_000) + "\n\nWhat we chose.\n", id="unknown relations"),
    ],
)
def test_a_waiting_page_is_charged_for_the_records_it_keeps(tmp_path: Path, body: str) -> None:
    source = HEAD + body
    none = np.zeros((0, WIDTH), dtype=np.float32)
    semantic_index.current_parent_index_state(tmp_path, REL, source=HEAD + "Warm.\n")
    gc.collect()
    tracemalloc.start()
    try:
        state = semantic_index.current_parent_index_state(tmp_path, REL, source=source)
        rows = embeddings.ParentRows(replacement=None, unit=(state, none, 1.0), producer=None)
        retained = tracemalloc.get_traced_memory()[0]
    finally:
        tracemalloc.stop()

    assert vectors._rows_bytes(rows) >= 1.15 * retained


def test_a_file_in_slices_holds_one_array_and_keeps_the_order(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EVERMATTER_LIVE_EMBED_MAX_CHUNKS", "4")
    monkeypatch.setattr(
        embeddings, "embed_texts",
        lambda texts, is_query=False: np.array([[float(text), 1.0] for text in texts], dtype=np.float32),
    )

    vectors = embeddings._embed_live_chunks([str(n) for n in range(11)])

    assert vectors[:, 0].tolist() == [float(n) for n in range(11)]


@pytest.mark.parametrize("short", ["0", "4"])
def test_an_encoder_that_returns_too_few_vectors_is_refused(monkeypatch: pytest.MonkeyPatch, short: str) -> None:
    monkeypatch.setenv("EVERMATTER_LIVE_EMBED_MAX_CHUNKS", "4")
    monkeypatch.setattr(
        embeddings, "embed_texts",
        lambda texts, is_query=False: np.zeros((1 if texts[0] == short else len(texts), 2), dtype=np.float32),
    )

    with pytest.raises(ValueError, match="returned 1 vectors for 4 texts"):
        embeddings._embed_live_chunks([str(n) for n in range(11)])


def test_a_page_parked_under_the_older_bound_is_tried_again_and_a_newly_parked_one_is_not(tmp_path: Path) -> None:
    index = embedding_index.EmbeddingIndex(tmp_path)
    stamp = embedding_index.StoreStamp("a" * 64, 1, owed=True, parked=True)
    index.record_store_stamps({"old.md": stamp, "new.md": stamp})
    with sqlite3.connect(index.path) as conn:
        conn.execute("UPDATE store_page_vectors SET attempts = ? WHERE file_path = 'old.md'", (1 << 30,))

    assert index.store_owed_paths(5) == ["old.md"]


@pytest.mark.parametrize("count", range(1 << 30, embedding_index.PARKED_ATTEMPTS))
def test_pages_that_keep_failing_do_not_hold_up_another_page_parked_under_an_older_bound(
    tmp_path: Path, count: int,
) -> None:
    index = embedding_index.EmbeddingIndex(tmp_path)
    failing = [f"a{n}.md" for n in range(4)]
    parked = embedding_index.StoreStamp("a" * 64, 1, owed=True, parked=True)
    index.record_store_stamps(dict.fromkeys([*failing, "z.md"], parked))
    with sqlite3.connect(index.path) as conn:
        conn.execute("UPDATE store_page_vectors SET attempts = ?", (count,))

    first = index.store_owed_paths(4)
    index.record_store_stamps(dict.fromkeys(first, parked._replace(parked=False)))

    assert first == failing
    assert index.store_owed_paths(4)[0] == "z.md"

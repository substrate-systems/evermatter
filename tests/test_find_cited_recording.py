"""A note's cited recording shows after the note, with whole timed lines and the matched line's time.

The vault holds an English note that lists a recorded meeting in `sources`, the meeting's timed
transcript in another language, English pages about rain barrels that the lexical lanes rank, and
background pages that calibrate chance. The fixtures plant the vectors, as a real encoder places a
paraphrase near the moment it describes; the vector index and its masks are real.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import numpy as np
import pytest
from test_activation_related_pages import AXIS, _random_unit, _toward_turn

from evermatter import commands, embeddings, freshness, lexstore, request_budget
from evermatter import find as find_module
from evermatter.find_parts import passage_in
from evermatter.retrieval_explain import RetrievalTrace

NOTE = "Knowledge Base/Notes/Insights/how-the-hill-growers-get-through-the-dry-months.md"
RECORDING = "Knowledge Base/Evidence/Talks/audio/hill-growers-evening.wav.md"
RECORDING_TITLE = "Evidence: hill-growers-evening.wav"
DISTRACTORS = [
    "Knowledge Base/Notes/Insights/rain-barrel-sizing-for-a-small-roof.md",
    "Knowledge Base/Notes/Insights/catching-rain-from-a-shed-gutter.md",
    "Knowledge Base/Notes/Insights/mosquito-nets-for-water-barrels.md",
    "Knowledge Base/Notes/Insights/a-planting-calendar-for-dry-months.md",
]
QUERY = "what did the growers say about catching rain in barrels for the dry months"
#: Pages unrelated to the query: their rows calibrate what a chance match scores.
BACKGROUND = [f"Knowledge Base/Products/Zorvath {number:02d}.md" for number in range(60)]

TRANSCRIPT_LINES = [
    "[0:05] [Speaker A]: Boa noite a todos, obrigada por virem à reunião da horta.",
    "[0:40] [Speaker A]: Primeiro, as contas do mês e a lista das ferramentas partilhadas.",
    "[1:30] [Speaker B]: As enxadas novas chegaram na terça e ficam no galpão de cima.",
    "[2:15] [Speaker C]: Quem leva uma ferramenta escreve o nome no caderno da porta.",
    "[3:05] [Speaker A]: Agora a água, porque o verão vem seco outra vez.",
    "[4:10] [Speaker B]: A mangueira comum só abre de manhã cedo e ao fim da tarde.",
    "[5:20] [Speaker C]: Cada canteiro rega no seu dia, conforme a tabela afixada.",
    "[6:30] [Speaker A]: Alguém tem outra ideia para poupar água?",
    "[8:05] [Speaker B]: Eu ponho dois barris debaixo da calha do galpão e apanho a chuva toda de outubro.",
    "[8:50] [Speaker B]: Com a tampa fechada e uma rede fina, a água aguenta até julho sem mosquitos.",
    "[9:30] [Speaker C]: Podíamos comprar mais barris com o dinheiro da feira.",
    "[10:15] [Speaker A]: Fica combinado: três barris novos antes das primeiras chuvas.",
    "[11:40] [Speaker A]: Obrigada a todos, até à próxima reunião.",
]
#: The semantic segment the stand-in index matches: the barrel moment, which the note leaves out.
SEGMENT = "\n".join(TRANSCRIPT_LINES[8:10])
MATCHED_LINE = TRANSCRIPT_LINES[8]


def _write(root: Path, rel: str, text: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _note(*, listed: bool) -> str:
    sources = 'sources:\n  - "[[Evidence/Talks/audio/hill-growers-evening.wav]]"\n' if listed else ""
    body_link = "" if listed else "\nRecorded at [[Evidence/Talks/audio/hill-growers-evening.wav]].\n"
    return (
        "---\ntype: insight\ntitle: How the hill growers get through the dry months\nstatus: active\n"
        f"updated: 2026-07-16\n{sources}---\n\n"
        "# How the hill growers get through the dry months\n\n"
        "The hill growers keep a shared tool book at the shed door. Each bed waters on its own day from the "
        "common hose, early in the morning or late in the afternoon, because the dry months come every summer.\n"
        f"{body_link}"
    )


def _recording() -> str:
    return (
        f"---\ntype: source\ntitle: \"{RECORDING_TITLE}\"\nsource_type: unclassified\nmedia_type: audio\n"
        "evidence_file: Knowledge Base/Evidence/Talks/audio/hill-growers-evening.wav\n"
        "extracted_by: faster-whisper:large-v3+timed+diarized\nspeakers: [Speaker A, Speaker B, Speaker C]\n"
        "---\n\n"
        f"# {RECORDING_TITLE}\n\n## Extracted text\n\n" + "\n".join(TRANSCRIPT_LINES) + "\n"
    )


def _distractor(rel: str) -> str:
    title = Path(rel).stem.replace("-", " ").capitalize()
    return (
        f"---\ntype: insight\ntitle: {title}\nstatus: active\nupdated: 2026-07-15\n---\n\n# {title}\n\n"
        "Rain barrels under a gutter fill in an autumn storm. A lid and a fine net keep the water clean "
        "through the dry months, and a tap at the base makes it easy to fill a watering can.\n"
    )


def _growers_vault(
    root: Path, *, listed: bool = True, distractors: bool = True, extra: dict[str, str] | None = None,
) -> None:
    pages = [_write(root, NOTE, _note(listed=listed)), _write(root, RECORDING, _recording())]
    pages += [_write(root, rel, text) for rel, text in (extra or {}).items()]
    if distractors:
        pages += [_write(root, rel, _distractor(rel)) for rel in DISTRACTORS]
    pages += [
        _write(root, rel, f"---\ntype: note\nstatus: active\n---\n# {Path(rel).stem}\n\nPlanted background item.\n")
        for rel in BACKGROUND
    ]
    entries = [(str(path), freshness.stat_signature(path)) for path in pages]
    freshness.seed(root, "kb", entries)
    freshness.seed(root, "vault", entries)
    lexstore.ensure_fresh(root)


def _vector_lane(
    monkeypatch: pytest.MonkeyPatch, root: Path, ranked: list[str], *, recording: float | None = None, on_search=None,
) -> None:
    """Plant the query on one axis and each page of `ranked` closer to it the earlier it comes.

    The recording's one row holds the barrel moment; `recording` overrides its cosine with the query.
    """
    monkeypatch.delenv("EVERMATTER_DISABLE_EMBEDDINGS", raising=False)
    monkeypatch.setenv("EVERMATTER_DISABLE_CLIP", "1")
    monkeypatch.setattr(embeddings, "embed_texts", lambda texts, *, is_query: np.vstack([AXIS for _ in texts]))
    index = embeddings.get_embedding_index(root)
    for rel in BACKGROUND:
        index.upsert_file(rel, [Path(rel).stem], _random_unit(rel)[None, :], 1.0)
    for rank, rel in enumerate(ranked):
        cosine = recording if rel == RECORDING and recording is not None else 0.9 - rank * 0.05
        text = f"{RECORDING_TITLE}\n\n{SEGMENT}" if rel == RECORDING else Path(rel).stem
        index.upsert_file(rel, [text], _toward_turn(cosine)[None, :], 1.0)
    index.all_vectors()
    if on_search is not None:
        select = type(index).select_chunks

        def select_after(self, *args, **kwargs):
            on_search()
            return select(self, *args, **kwargs)

        monkeypatch.setattr(type(index), "select_chunks", select_after)


def _ask(root: Path, **overrides) -> dict:
    request = {
        "query": QUERY, "mode": "hybrid", "graph": False, "rerank": False, "scope": "kb-only",
        "detail": "compact", "limit": 5, "explain": True,
    }
    return commands.op_ask_memory(root, **{**request, **overrides})


def _outcome(reply: dict) -> str | None:
    return reply["retrieval_profile"]["final_ordering"].get("cited_recording", {}).get("outcome")


def test_a_default_search_shows_the_cited_recording_after_its_note_with_whole_timed_lines(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches the recording that holds the answer staying out of the reply.

    Only the vector lane ranks the recording, so the English pages outrank it once the Source
    penalty applies. The note lists it, so search places it right after the note, with a passage
    that opens on a timed line, keeps the matched line whole, and reports that line's time.
    """
    _growers_vault(tmp_path)
    _vector_lane(monkeypatch, tmp_path, [NOTE, RECORDING, *DISTRACTORS])

    reply = _ask(tmp_path)

    paths = [hit["path"] for hit in reply["hits"]]
    after = paths.index(NOTE) + 1
    assert paths[after : after + 1] == [RECORDING], f"the hit after the note is not the recording: {paths}"
    after_note = reply["hits"][after]
    passage = after_note["passage"]["text"]
    assert passage.startswith("["), passage
    assert set(passage.split("\n")) <= set(TRANSCRIPT_LINES), passage
    assert MATCHED_LINE in passage.split("\n")
    assert after_note["transcript_match_at"] == "8:05"
    opened = commands.op_read_memory(tmp_path, path=RECORDING, offset=after_note["passage"]["offset"])
    assert opened["body"].startswith(passage)
    assert _outcome(reply) == "inserted"
    ordering = after_note["ranking_explanation"]["ordering_path"]
    assert any(step.get("stage") == "cited_recording" and step.get("after") == NOTE for step in ordering)


def test_a_recording_far_below_the_call_limit_in_the_vector_lane_still_follows_its_note(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches the step dropping the recording that its note vouches for because of the recording's global rank.

    A transcript in another language than the query ranks below every English page in the vector
    lane, so a gate on that rank never fires for a person's own recording. The note lists it, so the
    step scores it directly and places it after the note at its best-matching line.
    """
    _growers_vault(tmp_path)
    _vector_lane(monkeypatch, tmp_path, [NOTE, *DISTRACTORS, RECORDING])

    reply = _ask(tmp_path, limit=3)

    paths = [hit["path"] for hit in reply["hits"]]
    assert paths[paths.index(NOTE) + 1] == RECORDING, paths
    after_note = reply["hits"][paths.index(RECORDING)]
    assert MATCHED_LINE in after_note["passage"]["text"].split("\n")
    assert after_note["transcript_match_at"] == "8:05"
    assert _outcome(reply) == "inserted"
    step = next(s for s in after_note["ranking_explanation"]["ordering_path"] if s.get("stage") == "cited_recording")
    assert step["after"] == NOTE and isinstance(step["similarity"], float)


def test_missing_text_of_a_citation_still_marks_the_search_incomplete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The note takes the last slot, but the missing segment still reduces coverage."""
    _growers_vault(tmp_path, distractors=False)
    _vector_lane(monkeypatch, tmp_path, [NOTE, RECORDING])
    index = embeddings.get_embedding_index(tmp_path)
    read = index._texts_for

    def change_recording(pairs, **kwargs):
        index.upsert_file(RECORDING, ["new transcript"], _toward_turn(0.8)[None, :], 2.0)
        return read(pairs, **kwargs)

    monkeypatch.setattr(index, "_texts_for", change_recording)
    degraded = []
    hits = find_module.find(
        tmp_path, query=QUERY, limit=1, scope="kb-only", mode="hybrid", graph=False, rerank=False,
        prefer_source_passages=True, degraded_out=degraded,
    )

    assert [hit.path for hit in hits] == [NOTE]
    assert "recall_projection" in degraded


def test_a_listed_recording_whose_best_line_scores_at_chance_is_not_placed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches a weak match landing by its note: the note vouches for the recording, not for every query."""
    _growers_vault(tmp_path)
    _vector_lane(monkeypatch, tmp_path, [NOTE, *DISTRACTORS, RECORDING], recording=0.02)

    reply = _ask(tmp_path)

    assert RECORDING not in [hit["path"] for hit in reply["hits"]]
    assert _outcome(reply) == "cited_not_retrieved"


def test_a_long_recording_that_another_note_lists_does_not_raise_this_notes_level(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches the level of one note's recording rising with the rows of recordings that other notes list.

    Chance reaches higher the more rows a best line is picked from, so pooling a second note's long recording into
    the first note's test would keep the first note's moment out.
    """
    other_note = "Knowledge Base/Notes/Insights/the-orchard-pruning-day.md"
    other_recording = "Knowledge Base/Evidence/Talks/audio/orchard-pruning-day.wav.md"
    _growers_vault(tmp_path, distractors=False, extra={
        other_note: "---\ntype: insight\ntitle: The orchard pruning day\nstatus: active\nsources:\n"
                    '  - "[[Evidence/Talks/audio/orchard-pruning-day.wav]]"\n---\n\n# The orchard pruning day\n\n'
                    "Rain barrels and the dry months came up at the pruning day.\n",
        other_recording: _recording().replace("hill-growers-evening", "orchard-pruning-day"),
    })
    _vector_lane(monkeypatch, tmp_path, [NOTE, other_note, RECORDING], recording=0.10)
    index = embeddings.get_embedding_index(tmp_path)
    rows = np.vstack([_random_unit(f"pruning {n}") for n in range(400)])
    index.upsert_file(other_recording, [f"[{n}:00] [Speaker A]: poda {n}" for n in range(400)], rows, 1.0)
    index.all_vectors()

    reply = _ask(tmp_path, limit=3)

    paths = [hit["path"] for hit in reply["hits"]]
    assert paths[paths.index(NOTE) + 1] == RECORDING, paths
    assert _outcome(reply) == "inserted"


def test_a_recording_the_caller_may_not_read_is_not_placed_and_none_of_its_text_shows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches a step that follows the note's `sources` link to a page the caller's admission withholds."""
    _growers_vault(tmp_path)
    _vector_lane(monkeypatch, tmp_path, [NOTE, RECORDING, *DISTRACTORS])
    monkeypatch.setattr(find_module, "caller_admission", lambda _root: lambda path: path != RECORDING)

    reply = _ask(tmp_path)

    served = json.dumps(reply["hits"], ensure_ascii=False)
    assert "hill-growers-evening" not in served
    assert "barris" not in served
    assert _outcome(reply) == "cited_not_retrieved"


@pytest.mark.parametrize(
    "request_overrides",
    [{"prefer_compiled": True}, {"mode": "vector"}],
    ids=["explicit-prefer-compiled", "vector-mode"],
)
def test_a_caller_that_chooses_the_ranking_keeps_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request_overrides: dict
) -> None:
    """Catches the step reordering a search whose caller set the ranking or the mode."""
    _growers_vault(tmp_path)
    _vector_lane(monkeypatch, tmp_path, [NOTE, RECORDING, *DISTRACTORS])

    reply = _ask(tmp_path, **request_overrides)

    assert _outcome(reply) is None
    for hit in reply["hits"]:
        assert all(step.get("stage") != "cited_recording" for step in hit["ranking_explanation"]["ordering_path"])


def test_a_recording_linked_only_from_the_note_body_is_none_listed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches the step counting body links as citations: only the note's `sources` field lists pages."""
    _growers_vault(tmp_path, listed=False)
    _vector_lane(monkeypatch, tmp_path, [NOTE, RECORDING, *DISTRACTORS])

    reply = _ask(tmp_path)

    assert RECORDING not in [hit["path"] for hit in reply["hits"]]
    assert _outcome(reply) == "none_listed"


def test_a_recording_that_already_follows_its_note_stays_where_it_is(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches the step moving, or reporting as placed, a recording the ranking already shows after its note."""
    _growers_vault(tmp_path, distractors=False)
    _vector_lane(monkeypatch, tmp_path, [NOTE, RECORDING])

    reply = _ask(tmp_path)

    assert [hit["path"] for hit in reply["hits"]][:2] == [NOTE, RECORDING]
    assert _outcome(reply) == "already_shown"
    assert {"stage": "cited_recording", "after": NOTE} not in reply["hits"][1]["ranking_explanation"]["ordering_path"]


def test_a_spent_deadline_skips_the_step_and_names_it_on_the_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches the step reading recordings after the client stopped waiting, or skipping without saying so."""
    _growers_vault(tmp_path)
    budget = request_budget.RequestBudget(seconds=60)

    def spend_the_deadline() -> None:
        budget.deadline = time.monotonic() - 1  # the vector lane outlasts the request

    _vector_lane(monkeypatch, tmp_path, [NOTE, RECORDING, *DISTRACTORS], on_search=spend_the_deadline)
    trace = RetrievalTrace(
        requested_mode="hybrid", requested_result_level="page", rerank_requested=False, auto_rerank=False,
    )
    token = request_budget.set_current(budget)
    try:
        hits = find_module.find(
            tmp_path, query=QUERY, limit=5, scope="kb-only", mode="hybrid", graph=False, rerank=False,
            prefer_source_passages=True, retrieval_trace=trace,
        )
    finally:
        request_budget.reset_current(token)

    assert RECORDING not in [hit.path for hit in hits]
    assert trace.profile()["final_ordering"]["cited_recording"] == {"outcome": "skipped_deadline"}
    assert "cited_recording" in budget.skipped


def test_the_disk_scoring_profile_still_places_a_recording_that_the_vector_lane_ranks_within_the_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches a Cloud cell, which scores from disk and so cannot calibrate chance, losing the placement it shipped with."""
    _growers_vault(tmp_path)
    _vector_lane(monkeypatch, tmp_path, [NOTE, RECORDING, *DISTRACTORS])
    monkeypatch.setattr(embeddings.EmbeddingIndex, "chunk_scoring_mode", property(lambda self: "disk"))

    reply = _ask(tmp_path)

    paths = [hit["path"] for hit in reply["hits"]]
    assert paths[paths.index(NOTE) + 1] == RECORDING, paths
    assert _outcome(reply) in {"inserted", "already_shown"}
    # The shipped rule chose by rank, so the explanation reports a rank and no similarity.
    stages = [step for step in reply["hits"][paths.index(RECORDING)]["ranking_explanation"]["ordering_path"]
              if step.get("stage") == "cited_recording"]
    assert all("similarity" not in step for step in stages), stages
    # The lane ranks the recording second, after its note; the step reports that same rank.
    if _outcome(reply) == "inserted":
        assert {step.get("vector_rank") for step in stages} == {2}, stages


def test_a_matrix_without_durable_row_proofs_keeps_the_shipped_placement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches a scanned matrix that cannot cite its rows (a generation-zero cache) dropping the shipped placement."""
    _growers_vault(tmp_path)
    _vector_lane(monkeypatch, tmp_path, [NOTE, RECORDING, *DISTRACTORS])
    monkeypatch.setattr(embeddings.EmbeddingIndex, "best_chunks", lambda self, *args, **kwargs: None)

    reply = _ask(tmp_path)

    paths = [hit["path"] for hit in reply["hits"]]
    assert paths[paths.index(NOTE) + 1] == RECORDING, paths


def test_a_catalogue_that_cannot_be_read_is_named_as_a_failure_not_as_no_match(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches a warming catalogue reported as `cited_not_retrieved`, which tells the reader no recording matched."""
    _growers_vault(tmp_path)
    # The vector lane ranks the recording below the limit, so the shipped rank rule cannot place it either.
    _vector_lane(monkeypatch, tmp_path, [NOTE, *DISTRACTORS, RECORDING], recording=0.10)

    def warming(*_args, **_kwargs):
        raise RuntimeError("the catalogue is warming")

    monkeypatch.setattr(find_module, "_speech_pages", warming)

    reply = _ask(tmp_path, limit=3)

    assert _outcome(reply) == "read_failed"
    assert RECORDING not in [hit["path"] for hit in reply["hits"]]


def test_the_python_lexical_backend_keeps_the_shipped_placement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches the lexical kill switch, under which the catalogue cannot be read, dropping the shipped placement."""
    monkeypatch.setenv("EVERMATTER_LEXICAL_BACKEND", "python")
    _growers_vault(tmp_path)
    _vector_lane(monkeypatch, tmp_path, [NOTE, RECORDING, *DISTRACTORS])

    reply = _ask(tmp_path)

    paths = [hit["path"] for hit in reply["hits"]]
    assert paths[paths.index(NOTE) + 1] == RECORDING, paths
    assert _outcome(reply) in {"inserted", "already_shown"}


def test_a_passage_without_whole_lines_keeps_its_mid_line_cut() -> None:
    """Catches the whole-line trim reaching the projected path, whose passages call `passage_in` without it."""
    lines = [f"[{minute}:00] [Speaker A]: " + " ".join(f"palavra{minute}x{n}" for n in range(12)) for minute in range(30)]
    text = "\n".join(lines)
    chunk = "Talk\n\n" + "\n".join(lines[15:17])

    result = passage_in(text, number=1, base=0, chunk=chunk, title="Talk", query_norm="")

    # The cut projected search shows: one context window around the chunk, opening mid-line at a word.
    assert text[1776:].startswith("palavra11x4 ")
    assert result == {
        "matched_part": 1,
        "passage": {"text": text[1776:3302], "part": 1, "offset": 1776, "length": 1526},
    }


def test_a_whole_line_passage_holds_the_matched_line_past_the_window() -> None:
    """Catches a whole-line passage that ends at the window's last line end and cuts the matched line short."""
    long_line = "[2:00] [Speaker B]: " + " ".join(f"palavra{n}" for n in range(300))
    text = "\n".join(["[0:30] [Speaker A]: abertura curta", long_line, "[4:10] [Speaker A]: fecho curto"])
    chunk = "Talk\n\n" + " ".join(long_line.split()[:20])

    result = passage_in(text, number=1, base=0, chunk=chunk, title="Talk", query_norm="", whole_lines=True)

    assert result["passage"]["text"].split("\n") == ["[0:30] [Speaker A]: abertura curta", long_line]
    assert result["transcript_ts"] == 120.0


def test_a_note_below_the_first_three_still_shows_its_recording() -> None:
    """Only the first three notes were checked, so the recording of the fourth stayed away in silence."""
    def found(path: str) -> find_module.Hit:
        return find_module.Hit(path=path, type=None, scope=None, title=path, updated="", excerpt="")

    hits = [found(path) for path in (*DISTRACTORS, NOTE, *BACKGROUND[:2])]
    recording = found(RECORDING)

    placed, outcome, placement = find_module._place_cited_recording(  # noqa: SLF001
        hits, [RECORDING], lambda path: recording, limit=10, listed=lambda hit: [RECORDING] if hit.path == NOTE else [],
    )

    assert (outcome, placement) == ("inserted", (NOTE, RECORDING))
    assert [hit.path for hit in placed][4:6] == [NOTE, RECORDING]

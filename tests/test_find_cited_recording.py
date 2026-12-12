"""A note's cited recording shows after the note, with whole timed lines and the matched line's time.

The vault holds an English note that lists a recorded meeting in `sources`, the meeting's timed
transcript in another language, and English pages about rain barrels that the lexical lanes rank. A
stand-in vector index ranks what each test states; the real index is not needed to decide placement.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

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


def _growers_vault(root: Path, *, listed: bool = True, distractors: bool = True) -> None:
    pages = [_write(root, NOTE, _note(listed=listed)), _write(root, RECORDING, _recording())]
    if distractors:
        pages += [_write(root, rel, _distractor(rel)) for rel in DISTRACTORS]
    entries = [(str(path), freshness.stat_signature(path)) for path in pages]
    freshness.seed(root, "kb", entries)
    freshness.seed(root, "vault", entries)
    lexstore.ensure_fresh(root)


class _VectorIndex:
    """Returns `ranked` in order, restricted to the paths the caller may read, as the index does."""

    def __init__(self, ranked: list[str], *, on_search=None) -> None:
        self.ranked = ranked
        self.on_search = on_search

    def search(self, _query_vector, *, k: int, allowed_paths=None):
        if self.on_search is not None:
            self.on_search()
        rows = []
        for rank, path in enumerate(self.ranked):
            if allowed_paths is not None and path not in allowed_paths:
                continue
            chunk = f"{RECORDING_TITLE}\n\n{SEGMENT}" if path == RECORDING else Path(path).stem
            rows.append((path, 0, chunk, 0.9 - rank * 0.05))
        return rows[:k]


def _vector_lane(monkeypatch: pytest.MonkeyPatch, index: _VectorIndex) -> None:
    monkeypatch.delenv("EVERMATTER_DISABLE_EMBEDDINGS", raising=False)
    monkeypatch.setenv("EVERMATTER_DISABLE_CLIP", "1")
    monkeypatch.setattr(embeddings, "get_embedding_index", lambda _root: index)
    monkeypatch.setattr(embeddings, "embed_texts", lambda texts, *, is_query: [[0.1, 0.2] for _ in texts])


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
    _vector_lane(monkeypatch, _VectorIndex([NOTE, RECORDING, *DISTRACTORS]))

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
    assert {"stage": "cited_recording", "after": NOTE} in ordering


def test_a_recording_outside_the_call_limit_in_the_vector_lane_is_not_placed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches a step that reads and places recordings a vector-mode search with this limit would not return."""
    _growers_vault(tmp_path)
    _vector_lane(monkeypatch, _VectorIndex([NOTE, *DISTRACTORS, RECORDING]))

    reply = _ask(tmp_path)

    assert RECORDING not in [hit["path"] for hit in reply["hits"]]
    assert _outcome(reply) == "cited_not_retrieved"


def test_a_recording_the_caller_may_not_read_is_not_placed_and_none_of_its_text_shows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches a step that follows the note's `sources` link to a page the caller's admission withholds."""
    _growers_vault(tmp_path)
    _vector_lane(monkeypatch, _VectorIndex([NOTE, RECORDING, *DISTRACTORS]))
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
    _vector_lane(monkeypatch, _VectorIndex([NOTE, RECORDING, *DISTRACTORS]))

    reply = _ask(tmp_path, **request_overrides)

    assert _outcome(reply) is None
    for hit in reply["hits"]:
        assert all(step.get("stage") != "cited_recording" for step in hit["ranking_explanation"]["ordering_path"])


def test_a_recording_linked_only_from_the_note_body_is_none_listed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches the step counting body links as citations: only the note's `sources` field lists pages."""
    _growers_vault(tmp_path, listed=False)
    _vector_lane(monkeypatch, _VectorIndex([NOTE, RECORDING, *DISTRACTORS]))

    reply = _ask(tmp_path)

    assert RECORDING not in [hit["path"] for hit in reply["hits"]]
    assert _outcome(reply) == "none_listed"


def test_a_recording_that_already_follows_its_note_stays_where_it_is(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches the step moving, or reporting as placed, a recording the ranking already shows after its note."""
    _growers_vault(tmp_path, distractors=False)
    _vector_lane(monkeypatch, _VectorIndex([NOTE, RECORDING]))

    reply = _ask(tmp_path)

    assert [hit["path"] for hit in reply["hits"]] == [NOTE, RECORDING]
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

    _vector_lane(monkeypatch, _VectorIndex([NOTE, RECORDING, *DISTRACTORS], on_search=spend_the_deadline))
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

"""Recap journals and past searches lose the words, and their owners go on as before."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from statement_scan import holds, is_done
from test_episode_store import _advance, _prepared, _store

from evermatter import episode_model as model
from evermatter import query_log
from evermatter.governance.principal import owner_principal, request_scope
from evermatter.statement_removal import kept_places, past_searches, recap_journals
from evermatter.statement_removal.progress import Progress
from evermatter.statement_removal.report import KEPT_LETTERS
from evermatter.statement_removal.wordings import Wordings

WORDS = "Mira swims"
SLUG = "mira-swims"


def _clean(vault: Path, *words: str) -> list:
    return recap_journals.clean(vault, Wordings(words or (WORDS,)), Progress())


def _proposal(revision: int, title: str, **fields) -> dict:
    return {
        "route": "focused_note", "title": title, "evidence": "complete", "reason": f"{WORDS}, so it lasts.",
        "alternatives": [{"target": f"Notes/{SLUG}.md", "scope": "page", "version": "1"},
                         {"target": "Notes/keel.md", "scope": "page", "version": "1"}],
        "leaves": [{"leaf_key": f"{SLUG}-save", "effect_revision": revision, "kind": "create-note", "args": {
            "title": title, "slug": "keel", "content": f"## Observations\n\n- [finding] {WORDS} at {revision}. ^one\n",
            "relation_disposition": "reviewed_none", "relation_review_reason": f"{WORDS} alone.",
        }}], **fields,
    }


def _recap(store) -> tuple[dict, str]:
    """A journal with the words in every field that holds a text, and two revisions of one proposal."""
    current = store.create("harbour", {"excerpt": f"She said: {WORDS} on Monday.", "about": [f"Notes/{SLUG}.md"]})
    current = _advance(store, current, "append_input_revision", input_evidence={
        "excerpt": f"Then \"{WORDS}\" again.\nThe keel holds.", "reference": f"Knowledge Base/Notes/{SLUG}.md",
    })
    current = _advance(store, current, "declare_candidate", key=f"{SLUG}-fact")
    candidate = current["state"]["candidates"][0]["candidate_id"]
    first, second = (sorted(_proposal(number, f"{WORDS} {number}")["alternatives"], key=model._json) for number in (1, 2))
    current = _advance(store, current, "revise_proposal", candidate=candidate,
                       proposal=_proposal(1, f"{WORDS} 1", alternatives=first))
    current = _advance(store, current, "revise_proposal", candidate=candidate,
                       proposal=_proposal(2, f"{WORDS} 2", alternatives=second))
    current = _advance(store, current, "set_disposition", candidate=candidate, disposition="deferred",
                       reason=f"Ask whether {WORDS} still.")
    return current, candidate


@pytest.mark.parametrize("owner", [None, "person-one"])
def test_a_journal_loses_the_words_everywhere_and_its_owner_replays_it(vault: Path, owner):
    from evermatter.episode_store import EpisodeStore

    store = EpisodeStore(vault, owner_audience_id=owner)
    before, candidate = _recap(store)
    identity = before["state"]["episode_id"]
    assert holds(store.path(identity).read_bytes(), [WORDS])

    assert is_done(_clean(vault))

    assert not holds(store.path(identity).read_bytes(), [WORDS])
    after = store.read(identity)
    assert after["revision"] == before["revision"] and after["journal_digest"] != before["journal_digest"]
    first, second = (revision["evidence"] for revision in after["state"]["input_revisions"])
    assert first["excerpt"] == "She said: removed on request on Monday."
    assert second["excerpt"] == "Then \"removed on request\" again.\nThe keel holds."
    (kept,) = after["state"]["candidates"]
    assert kept["disposition"]["value"] == "deferred" and kept["proposal_revision"] == 2
    assert kept["candidate_id"] == after["state"]["pending_leaf_ids"][0] != candidate
    assert len(kept["leaves"][0]["effect_history"]) == 1


def test_a_recap_in_progress_is_refused_until_it_reads_the_journal_again(vault: Path):
    store = _store(vault)
    current = store.create("harbour", {"excerpt": f"{WORDS} on Monday."})
    _clean(vault)

    with pytest.raises(model.EpisodeError) as refused:
        _advance(store, current, "declare_candidate", key="keel")

    assert refused.value.code == "EPISODE_REVISION_CONFLICT"
    again = _store(vault).read(current["state"]["episode_id"])
    assert _advance(store, again, "declare_candidate", key="keel")["revision"] == 2


def test_a_journal_with_similar_names_and_one_with_a_plan_keep_every_byte(vault: Path):
    store = _store(vault)
    similar = store.create("lake", {"excerpt": "John Smithson likes the lake; Miranda swims."})
    planned, *_rest = _prepared(store, input_evidence={"excerpt": f"{WORDS} on Monday."})
    paths = [store.path(found["state"]["episode_id"]) for found in (similar, planned)]
    before = [path.read_bytes() for path in paths]

    _clean(vault, WORDS, "John Smith")

    assert [path.read_bytes() for path in paths] == before
    needs = _named(vault, WORDS, "John Smith")
    assert needs[paths[0].name] == KEPT_LETTERS and "plan of a clean-up run" in needs[paths[1].name]


def _named(vault: Path, *words: str) -> dict[str, str]:
    with request_scope(owner_principal(surface="mcp")):
        found = kept_places.named_places(vault, Wordings(words), progress=Progress())
    named = [(outcome.place.rsplit("/", 1)[-1], outcome.need) for outcome in found if "/episodes/" in outcome.place]
    assert len(dict(named)) == len(named)
    return dict(named)


def test_a_journal_whose_key_holds_the_words_keeps_the_key_and_is_named(vault: Path):
    store = _store(vault)
    current = store.create(f"{SLUG}-recap", {"excerpt": f"{WORDS} on Monday."})
    path = store.path(current["state"]["episode_id"])

    _clean(vault)

    journal = json.loads(path.read_text("utf-8"))
    assert journal["episode_key"] == f"{SLUG}-recap" and not holds(repr(journal["input_evidence"]).encode(), [WORDS])
    assert _named(vault, WORDS) == {path.name: recap_journals.KEPT_KEY}


def test_a_journal_that_would_break_without_the_words_stays_whole_and_is_named(vault: Path):
    """Two recaps that differ by the words alone are one and the same without them, which the journal forbids."""
    store = _store(vault)
    current = store.create("harbour", {"excerpt": "Recap."})
    for name in (WORDS, "Mira runs"):
        current = _advance(store, current, "append_input_revision", input_evidence={"excerpt": f"{name} on Monday."})
    path = store.path(current["state"]["episode_id"])
    before = path.read_bytes()

    _clean(vault, WORDS, "Mira runs")

    assert path.read_bytes() == before
    assert _named(vault, WORDS, "Mira runs") == {path.name: recap_journals.KEPT_RULES}


def test_a_replaced_text_that_grows_over_its_limit_goes_whole(vault: Path):
    store = _store(vault)
    current = store.create("harbour", {"excerpt": (f"{WORDS}! " * 1000)[:8190]})
    identity = current["state"]["episode_id"]

    _clean(vault)

    assert store.read(identity)["state"]["input_revisions"][0]["evidence"]["excerpt"] == "removed on request"


def test_a_stop_between_two_journals_ends_the_same(vault: Path, monkeypatch):
    from evermatter.episode_store import EpisodeStore

    store = _store(vault)
    made = [store.create(key, {"excerpt": f"{WORDS} in {key}."}) for key in ("one", "two")]
    paths = [store.path(found["state"]["episode_id"]) for found in made]
    before, write, done = [path.read_bytes() for path in paths], EpisodeStore._write, []

    class Stop(BaseException):
        pass

    def stopping(self, *args, **options):
        write(self, *args, **options)
        done.append(1)
        raise Stop

    with monkeypatch.context() as steps:
        steps.setattr(EpisodeStore, "_write", stopping)
        with pytest.raises(Stop):
            _clean(vault)
    assert sum(path.read_bytes() == old for path, old in zip(paths, before, strict=True)) == 1

    _clean(vault)

    assert [store.read(found["state"]["episode_id"])["revision"] for found in made] == [1, 1]
    assert not any(holds(path.read_bytes(), [WORDS]) for path in paths)


# Past searches.


@pytest.fixture
def searches(tmp_path, monkeypatch) -> Path:
    monkeypatch.delenv("EVERMATTER_DISABLE_QUERY_LOG", raising=False)
    monkeypatch.setenv("EVERMATTER_LOG_DIR", str(tmp_path / "logs"))
    return tmp_path / "logs" / "queries.jsonl"


class _Hit:
    def __init__(self, path: str) -> None:
        self.path = path

    def as_dict(self) -> dict:
        return {"path": self.path, "type": "insight", "signals": {"bm25_rank": 1}}


def _search(query: str, *found: str) -> None:
    query_log.log_find_call(
        query=query, mode="hybrid", scope="kb", types=None, projects=None, tags=None, limit=10, rerank=False,
        prefer_compiled=True, graph=True, hits=[_Hit(path) for path in found],
    )


def test_a_line_that_holds_the_words_goes_whole_and_every_other_line_stays(searches, vault):
    _search("keel")
    _search(f"when {WORDS}")
    _search("Miranda swims", "Knowledge Base/Notes/John Smithson.md")
    _search("harbour", f"Knowledge Base/Notes/{SLUG}.md")
    _search("Zoë läuft")
    escaped = json.dumps({"query": "Zoë läuft"}) + "\n"
    older = searches.with_name("queries.jsonl.1")
    older.write_text(f'{{"query": "{WORDS}"}}\nnot json: {WORDS}\n{escaped}{{"query": "mast"}}\n', "utf-8")
    lines = searches.read_text("utf-8").splitlines(keepends=True)

    assert is_done(past_searches.clean(vault, Wordings([WORDS, "John Smith", "Zoë läuft"]), Progress()))

    assert searches.read_text("utf-8").splitlines(keepends=True) == [lines[0], lines[2]]
    assert older.read_text("utf-8") == '{"query": "mast"}\n'
    assert not any(holds(path.read_bytes(), [WORDS]) for path in searches.parent.iterdir())
    _search("mast")
    assert len(searches.read_text("utf-8").splitlines()) == 3


def test_a_search_added_while_the_list_is_cleaned_is_kept(searches, vault, monkeypatch):
    _search(WORDS)
    writing, late = query_log._writing, ["sails"]

    def slow(path):
        if late:
            _added(path, late.pop())
        return writing(path)

    monkeypatch.setattr(query_log, "_writing", slow)

    past_searches.clean(vault, Wordings([WORDS]), Progress())

    assert [json.loads(line)["query"] for line in searches.read_text("utf-8").splitlines()] == ["sails"]


def _added(path: Path, query: str) -> None:
    with path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps({"query": query}) + "\n")


def test_a_list_that_is_put_away_while_it_is_read_loses_the_words_too(searches, vault, monkeypatch):
    _search(WORDS)
    writing, late = query_log._writing, [True]

    def rotated(path):
        if late:
            late.pop()
            searches.replace(searches.with_name("queries.jsonl.1"))
            _added(searches, "sails")
        return writing(path)

    monkeypatch.setattr(query_log, "_writing", rotated)

    assert is_done(past_searches.clean(vault, Wordings([WORDS]), Progress()))

    assert [json.loads(line)["query"] for line in searches.read_text("utf-8").splitlines()] == ["sails"]
    assert searches.with_name("queries.jsonl.1").read_text("utf-8") == ""


def test_a_writer_waits_while_the_list_is_replaced(searches, vault, monkeypatch):
    """Without a common lock a line written between the last read and the rename would go with the old file."""
    from concurrent.futures import ThreadPoolExecutor

    _search(WORDS)
    replace, waiting = query_log.os.replace, []

    def replaced(source, target):
        if str(target) == str(searches) and not waiting:
            waiting.append(pool.submit(_search, "sails"))
            with pytest.raises(TimeoutError):
                waiting[0].result(timeout=0.3)
        replace(source, target)

    with ThreadPoolExecutor(1) as pool:
        monkeypatch.setattr(query_log.os, "replace", replaced)
        past_searches.clean(vault, Wordings([WORDS]), Progress())
        waiting[0].result(timeout=20)

    assert [json.loads(line)["query"] for line in searches.read_text("utf-8").splitlines()] == ["sails"]


def test_a_stop_before_the_list_is_replaced_leaves_the_old_one(searches, vault, monkeypatch):
    _search(WORDS)
    before = searches.read_bytes()

    class Stop(BaseException):
        pass

    def die(*_args):
        raise Stop

    with monkeypatch.context() as steps:
        steps.setattr(query_log.os, "replace", die)
        with pytest.raises(Stop):
            past_searches.clean(vault, Wordings([WORDS]), Progress())
    assert searches.read_bytes() == before

    past_searches.clean(vault, Wordings([WORDS]), Progress())

    assert searches.read_bytes() == b""

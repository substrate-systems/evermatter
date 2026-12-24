"""Search data and every other derived store after a removal (OpenSpec forget-a-statement-everywhere, tasks 3.8)."""

from __future__ import annotations

import io
import json
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

import dreamer_fixture as fx
import pytest
import sensing_fixture as sf
from statement_scan import is_done, places
from test_dataset_value_search import _find
from test_vault_store_embeddings import install_encoder

from evermatter import (
    audit,
    claims,
    commands,
    context_catalogue,
    dataset_values,
    derived_cleaners,
    dreamer,
    dreamer_delta,
    dreamer_store,
    due_state,
    entity_evidence,
    find,
    graph_drain,
    index_sync,
    lexstore,
    preserve,
    sensed_model,
    state_paths,
    working_set_heat,
    working_set_index,
)
from evermatter.governance.principal import owner_principal, request_scope
from evermatter.statement_removal import built_data, compaction, report
from evermatter.statement_removal.progress import Progress
from evermatter.statement_removal.wordings import Wordings
from evermatter.writer_lease import active_manager

KB = "Knowledge Base"
POOL = f"{KB}/Notes/Insights/pool-days.md"
LAKE = f"{KB}/Notes/Insights/lake-days.md"
MIRA = f"{KB}/Entities/People/mira.md"
GONE = f"{KB}/Notes/Insights/mira-swims.md"
LATE = f"{KB}/Notes/Insights/mira-swims-later.md"
SENTENCE = "Mira swims every Monday before work."


WORDS = Wordings(["Mira swims"])
NEEDLES = ["mira swims", "mira-swims"]
#: The table values are kept as word stems and as one run of letters.
VALUES = ["mira swim", "miraswims"]


@contextmanager
def boundary(vault: Path):
    with request_scope(owner_principal(surface="mcp")), active_manager().mutation_guard(vault):
        yield


PERSON = ("---\ntype: entity\nentity_type: person\ntitle: Mira\nstatus: active\naliases: [\"Mira swims\"]\n---\n"
          "# Mira\n\nMira swims.\n")


def dated(title: str) -> str:
    """A page whose prediction the due list holds by its path."""
    return sf.note(title, "2026-04-03", SENTENCE, extra="\n## Prediction\n\n- id: p1\n- check_by: 2026-08-01\n\nIt holds.\n")


def fill(vault: Path, monkeypatch) -> dict[str, str]:
    """A memory in which every derived store holds the sentence."""
    install_encoder(monkeypatch)
    monkeypatch.setenv("EVERMATTER_CLAIM_LEVEL", "1")
    sf.enable(monkeypatch)
    pages = {
        POOL: sf.note("Pool days", "2026-04-01", SENTENCE, extra="\nAda walks to the pier.\n"),
        LAKE: sf.note("Lake days", "2026-05-01", "The lake is cold.",
                      links="See [[Notes/Insights/pool-days|Mira swims]]."),
        MIRA: PERSON,
        GONE: dated("Mira swims"),
    }
    for rel, text in pages.items():
        fx.write(vault, rel, text)
    kept = preserve.preserve_stream(
        vault, scope="Test", category="exports", filename="days.json",
        stream=io.BytesIO(json.dumps({"who": "Mira swims"}).encode()),
    )
    lexstore.get_store(vault).rebuild_atomic()
    fx.seed(vault)
    index_sync.upsert_after_write(vault, [*(vault / rel for rel in pages), vault / kept.sidecar_path])
    build(vault)
    return pages


def build(vault: Path) -> None:
    """Let every store that follows the vault on a read or a tick catch up."""
    fx.publish_graph(vault)
    for _ in range(100):
        try:
            commands.op_find(vault, query="Mira swims", mode="keyword", graph=False, limit=5)
            break
        except find.RetrievalIndexWarming:
            time.sleep(0.1)
    working_set_index.WorkingSetIndex(vault).rebuild()
    context_catalogue.ContextCatalogue(vault).rebuild()
    due_state.reconcile(vault)
    audit.audit(vault, categories=["entity_recurrence"])
    sf.settle(vault)


def state(vault: Path) -> list[Path]:
    return [state_paths.vault_state_dir(vault)]


def cut(vault: Path) -> list[str]:
    """What the page cleaner did: the sentence went from one page, the link text from another, and two pages went whole."""
    pool, lake = vault / POOL, vault / LAKE
    pool.write_text(pool.read_text("utf-8").replace(SENTENCE, "").replace("Mira swims", "removed on request"), "utf-8")
    lake.write_text(lake.read_text("utf-8").replace("Mira swims", "removed on request"), "utf-8")
    (vault / MIRA).unlink()
    (vault / GONE).unlink()
    return [POOL, LAKE, MIRA, GONE]


def clean_until_done(
    vault: Path, paths: list[str], words: Wordings = WORDS, progress: Progress | None = None,
) -> list[report.Outcome]:
    progress = progress or Progress()
    for _ in range(100):
        with boundary(vault):
            outcomes = built_data.clean(vault, paths, words, progress=progress)
        if is_done(outcomes):
            return outcomes
        graph_drain._work_once(vault)
    raise AssertionError([item for item in outcomes if item.state != "done"])


def test_no_derived_store_holds_the_words_once_every_cleaner_has_reported(vault, monkeypatch):
    fill(vault, monkeypatch)
    before = places(state(vault), NEEDLES)
    for store in (".lexical", ".embeddings", ".graph", ".claims", ".working-set", ".context-catalogue", "projection",
                  ".entity-evidence", "dreamer", ".artifact-role-state", ".due-state"):
        assert any(store in found for found in before), store

    outcomes = clean_until_done(vault, cut(vault))

    assert places(state(vault), NEEDLES) == []
    assert {item.place for item in outcomes} >= {"sensed_model", "search_index", "links_map", "due_list"}
    assert "Ada walks to the pier" in (vault / POOL).read_text("utf-8")
    assert places(state(vault), ["ada walks to the pier"]), "the rest of the page is indexed again"


def _sensed(vault):
    seen = {rel: dreamer_store.encode_sig(dreamer_delta.live_signature(vault, rel)) for rel in (LATE, MIRA)}
    sensed_model.run_tick(vault, seen=seen, halt=lambda: None)


def _dreamer(vault):
    assert dreamer.run_once(vault, budget=sf.BIG).stop_reason == "retired"


def _claims(vault):
    claims.upsert_claims_after_write(vault, [vault / LATE])


def _context_lists(vault):
    working_set_index.WorkingSetIndex(vault).update()
    context_catalogue.ContextCatalogue(vault).update()


#: Each builder: the call in which it has read the pages, which call of a run that is, and how to start it.
BUILDERS = {
    "claims": (claims.ClaimIndex, "upsert_many", 1, _claims),
    "sensed_model": (sensed_model, "page_facts", 2, _sensed),
    "dreamer": (dreamer, "_process", 2, _dreamer),
    "entity_evidence": (entity_evidence, "_persist", 1,
                        lambda vault: audit.audit(vault, categories=["entity_recurrence"])),
    "working_set": (working_set_index.WorkingSetIndex, "_collect", 1,
                    lambda vault: working_set_index.WorkingSetIndex(vault).update()),
    "context_lists": (context_catalogue._Fold, "decide", 1, _context_lists),
    "due_list": (due_state, "save", 1, due_state.reconcile),
}
#: Builders whose call is the read itself; for the others it is the write that follows.
READS = ("sensed_model", "working_set", "context_lists")
FILES = {"claims": ".claims", "sensed_model": "projection", "dreamer": "dreamer", "entity_evidence": ".entity-evidence",
         "working_set": ".working-set", "context_lists": ".context-catalogue", "due_list": ".due-state"}


@pytest.mark.parametrize("store", BUILDERS)
def test_a_builder_that_read_before_the_cut_publishes_nothing_afterwards(vault, monkeypatch, store):
    owner, name, turn, run = BUILDERS[store]
    fill(vault, monkeypatch)
    clean_until_done(vault, cut(vault))
    # Pages that no store holds, so nothing but the builder's own check tells what it read from what is current.
    fx.write(vault, LATE, dated("Mira swims"))
    fx.write(vault, MIRA, PERSON)
    fx.write(vault, f"{KB}/Notes/Insights/other.md", sf.note("Other", "2026-04-04", "Mira swims."))
    fx.seed(vault)
    fx.publish_graph(vault)  # The dreamer waits for a current links map before it reads a page.
    publish, calls = getattr(owner, name), []

    def cut_first(*args, **kwargs):
        calls.append(name)
        read = publish(*args, **kwargs) if store in READS else None
        if len(calls) == turn:
            gone = [LATE, MIRA, f"{KB}/Notes/Insights/other.md"]
            for page in gone:
                (vault / page).unlink()
            with boundary(vault):
                built_data.clean(vault, gone, WORDS, progress=Progress())
            assert rows(vault, store) == []
        return read if store in READS else publish(*args, **kwargs)

    monkeypatch.setattr(owner, name, cut_first)
    run(vault)

    assert len(calls) >= turn, "the builder had read the pages and came to its write"
    assert rows(vault, store) == []


def rows(vault: Path, store: str) -> list[str]:
    """The stored values, not the free pages of a file that the builder still holds open."""
    return [found for found in places(state(vault), NEEDLES) if FILES[store] in found and (":" in found or "due" in store)]


def test_table_values_read_before_the_cut_are_not_published(vault, monkeypatch):
    kept = preserve.preserve_stream(vault, scope="Test", category="exports", filename="days.json",
                                    stream=io.BytesIO(json.dumps({"who": {"name": "Mira swims"}}).encode()))
    stored, calls = dataset_values._store, []

    def remove_first(*args, **kwargs):
        if not calls:
            (vault / kept.path).unlink()
            (vault / kept.sidecar_path).unlink()
            with boundary(vault):
                built_data.clean(vault, [kept.path, kept.sidecar_path], WORDS, progress=Progress())
        calls.append(args)
        return stored(*args, **kwargs)

    monkeypatch.setattr(dataset_values, "_store", remove_first)
    _find(vault, "Mira swims")
    assert calls, "the search read the export and came to its write"
    assert [found for found in places(state(vault), VALUES) if ".dataset-values" in found and ":" in found] == []


def test_the_values_of_a_removed_export_go(vault):
    kept = preserve.preserve_stream(vault, scope="Test", category="exports", filename="days.json",
                                    stream=io.BytesIO(json.dumps({"who": {"name": "Mira swims"}}).encode()))
    _find(vault, "Mira swims")
    assert any(".dataset-values" in found for found in places(state(vault), VALUES))
    (vault / kept.path).unlink()
    (vault / kept.sidecar_path).unlink()
    clean_until_done(vault, [kept.path, kept.sidecar_path])
    assert places(state(vault), VALUES) == []


def test_a_stop_at_each_step_ends_in_the_state_of_a_run_that_was_never_cut_off(vault, monkeypatch):
    class Stop(BaseException):
        pass

    fill(vault, monkeypatch)
    paths = cut(vault)
    armed, steps = [None, "before"], []

    def stopping(name, step):
        def run(*args):
            steps.append(name)
            if armed == [name, "before"]:
                raise Stop
            result = step(*args)
            if armed == [name, "after"]:
                raise Stop
            return result
        return run

    monkeypatch.setattr(derived_cleaners, "STORES", tuple(
        (name, stopping(name, step)) for name, step in derived_cleaners.STORES))
    monkeypatch.setattr(derived_cleaners, "index_rows", stopping("index", derived_cleaners.index_rows))
    monkeypatch.setattr(compaction, "compact", stopping("compact", compaction.compact))
    monkeypatch.setattr(built_data, "_change_logs", stopping("logs", built_data._change_logs))
    progress = Progress()
    order = ["index", *(name for name, _ in derived_cleaners.STORES), "logs", "compact"]
    for name in order:
        for when in ("before", "after"):
            armed[:] = [name, when]
            if when == "after" and name in steps[:-1] and name in progress.get("built_data_done", ()):
                continue
            with boundary(vault), pytest.raises(Stop):
                built_data.clean(vault, paths, WORDS, progress=progress)
            assert not WORDS.holds(progress.state)
    armed[:] = [None, None]
    clean_until_done(vault, paths, progress=progress)
    assert places(state(vault), NEEDLES) == []
    stopped = indexed(vault)
    clean_until_done(vault, paths)
    assert indexed(vault) == stopped, "a whole run from the start leaves the same rows"


def indexed(vault: Path) -> dict[str, list]:
    """The rows by which searches answer, without the times and counters of the runs."""
    result = {}
    for file, query in ((".lexical.sqlite", "SELECT path, content_hash FROM pages"),
                        (".embeddings.sqlite", "SELECT file_path, chunk_text FROM chunks"),
                        (".claims.sqlite", "SELECT claim_text FROM claims"),
                        (".working-set.sqlite", "SELECT * FROM anchor_aliases"),
                        (".entity-evidence.sqlite", "SELECT path FROM pages")):
        with sqlite3.connect(state(vault)[0] / file) as conn:
            result[file] = sorted(map(repr, conn.execute(query)))
    return result


def test_a_store_that_is_busy_is_named_as_open_and_the_removal_is_not_done(vault, monkeypatch):
    fill(vault, monkeypatch)
    paths, progress = cut(vault), Progress()
    monkeypatch.setattr(derived_cleaners, "STORES", tuple(
        (name, (lambda removal: (_ for _ in ()).throw(sqlite3.OperationalError("Mira swims is locked")))
         if name == "sensed_model" else step) for name, step in derived_cleaners.STORES))
    with boundary(vault):
        outcomes = built_data.clean(vault, paths, WORDS, progress=progress)
    assert "sensed_model" in {item.place for item in outcomes if item.state == "open"}
    assert not is_done(outcomes)
    assert "sensed_model" not in progress.get("built_data_done")


def test_no_log_line_progress_or_report_holds_the_words(vault, monkeypatch, caplog):
    fill(vault, monkeypatch)
    caplog.clear()
    caplog.set_level("DEBUG")
    progress = Progress()
    outcomes = clean_until_done(vault, cut(vault), progress=progress)
    assert [(record.name, record.lineno) for record in caplog.records if WORDS.holds(record.getMessage())] == []
    assert not WORDS.holds(progress.state)
    assert not WORDS.holds([repr(item) for item in outcomes] + [repr(WORDS)])


def test_a_memory_without_meaning_search_claims_or_sensing_is_cleaned_too(vault):
    fx.write(vault, POOL, sf.note("Pool days", "2026-04-01", SENTENCE))
    lexstore.get_store(vault).rebuild_atomic()
    index_sync.upsert_after_write(vault, [vault / POOL])
    assert places(state(vault), NEEDLES)
    pool = vault / POOL
    pool.write_text(pool.read_text("utf-8").replace(SENTENCE, "").replace("Mira swims", ""), "utf-8")
    clean_until_done(vault, [POOL])
    assert places(state(vault), NEEDLES) == []
    assert not (state(vault)[0] / ".embeddings.sqlite").exists(), "a cleaner creates no store"


def test_a_page_about_somebody_else_keeps_its_rows(vault, monkeypatch):
    fill(vault, monkeypatch)
    other = f"{KB}/Notes/Insights/miranda.md"
    fx.write(vault, other, sf.note("Miranda", "2026-04-02", "Mira swimsuit sizes run small."))
    index_sync.upsert_after_write(vault, [vault / other])
    clean_until_done(vault, cut(vault))
    with sqlite3.connect(state(vault)[0] / ".lexical.sqlite") as conn:
        assert conn.execute("SELECT 1 FROM pages WHERE path = ?", (other,)).fetchone()


def test_heat_of_a_deleted_page_goes(vault, monkeypatch):
    fill(vault, monkeypatch)
    heat = working_set_heat.sidecar_path(vault)
    clean_until_done(vault, cut(vault))
    assert not heat.exists() or places([heat], ["mira.md"]) == []

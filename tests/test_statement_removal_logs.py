"""The activity log, its archives and the index files lose the words, and everything that reads them works as before."""
# ruff: noqa: F811 - a test names the imported fixture that it asks for

from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from pathlib import Path

import pytest
from record_fixtures import LEDGER_COLLECTION_PATH, ledger_item, setup_ledger_collection
from statement_removal_memory import (  # noqa: F401 - pytest finds fixtures by name
    INSIGHTS,
    SENTENCE,
    STORE_FILES,
    WORDS,
    coordinator_url,
    memory,
    served,
    stored,
    vault,
    writer,
)
from statement_scan import holds, is_done

from evermatter import audit, indexes, log_parts, records
from evermatter import vault as vault_module
from evermatter.governance.principal import owner_principal, request_scope
from evermatter.statement_removal import activity_log, index_lists, journal, kept_places, pages
from evermatter.statement_removal import memory as stored_memory
from evermatter.statement_removal.report import KEPT_LETTERS

LOG, INDEX, SOURCES = "Knowledge Base/log.md", "Knowledge Base/index.md", "Knowledge Base/Sources/index.md"
ARCHIVE = "Knowledge Base/_archive/logs/log-2026-07.md"
PLAIN = "## [2026-07-02] edit | Notes/Insights/keel\n\n> John Smithson and Mira swims daily-ish? No: the keel.\n"
CUT = "removed on request"


def _head(title: str = "Log") -> str:
    return f"# {title}\n\nEvery write adds an entry.\n\n---\n"


def _entry(title: str, body: str, *, op: str = "edit", provenance: dict | None = None, day: str = "2026-07-03") -> str:
    """One entry exactly as the log's own writer makes it."""
    text = vault_module.prepend_log_entry(
        _head(), date_iso=day, op=op, rel_path_no_ext=title, body=body, provenance=provenance,
    )
    return text.removeprefix(_head()).strip("\n") + "\n"


def _log(memory, *entries: str, rel: str = LOG) -> str:
    text = _head() + "\n" + "\n".join(entries)
    memory.put(rel, text)
    return text


def _clean(memory, words=(WORDS,), progress=None):
    wordings, progress = pages.Wordings(words), progress or pages.Progress()
    outcomes = [
        *activity_log.clean(memory.root, wordings, progress), *index_lists.clean(memory.root, wordings, progress),
    ]
    assert not wordings.holds([repr(outcome) for outcome in outcomes])
    memory.settle()
    return outcomes


def test_a_removed_page_leaves_no_word_in_the_logs_and_lists_its_writers_made(memory):
    """The real writers make every line here, for a page that is renamed and one that goes."""
    stays = memory.note(f"{WORDS} plan", f"The keel holds. {SENTENCE}")
    goes = memory.note(f"{WORDS} race", SENTENCE)
    other = memory.note("Keel", "The keel holds.")
    memory.edit(stays, "keel holds", "keel is firm", why=f"{WORDS}, so the keel matters",
                relation_disposition="reviewed_none", relation_review_reason="Nothing fits yet")
    history = vault_module.read_log_entries(memory.root, other.removesuffix(".md"))
    operation = vault_module.latest_operation_id(memory.root, stays)
    progress = pages.Progress()
    memory.remove(*memory.cuts(stays), memory.whole(goes), progress=progress)
    dates = [(entry["date"], entry["op"]) for entry in vault_module.read_operation_log(memory.root)["entries"]]
    assert holds(memory.text(LOG).encode(), [WORDS]) and holds(memory.text(INDEX).encode(), [WORDS])

    assert is_done(_clean(memory, progress=progress))
    assert is_done(journal.clean(memory.root, pages.Wordings([WORDS]), progress))

    assert memory.holding(WORDS, others=STORE_FILES) == []
    entries = vault_module.read_operation_log(memory.root)["entries"]
    assert [(entry["date"], entry["op"]) for entry in entries] == dates
    assert not any(entry.get("provenance_invalid") for entry in entries)
    assert vault_module.read_log_entries(memory.root, other.removesuffix(".md")) == history
    new = f"{INSIGHTS}/plan.md"
    found = vault_module.read_log_entries(memory.root, new.removesuffix(".md"))
    assert len(found) == 2 and any(CUT in repr(entry) for entry in found)
    assert operation is not None and vault_module.latest_operation_id(memory.root, new) == operation
    assert f'- 2026-07-14 — `Notes/Insights/plan` (insight, mobile via evermatter) — "{CUT}"\n' in memory.text(INDEX)
    audit.audit(memory.root)


FORMS = {
    "a quoted reason": (_entry("Notes/keel", f"{WORDS}, so the keel matters"), f"> {CUT}\n"),
    "a reason of two paragraphs": (_entry("Notes/keel", f"The keel.\n\n{WORDS} too."), f"> {CUT}\n"),
    "a link in a reason": (_entry("Notes/keel", f"See [[{WORDS}]]."), f"> {CUT}\n"),
    "a title a program wrote": (
        f'## [2026-07-03] add | Sources/Sessions/talk\n\nMobile capture via evermatter. source_type=session. "{WORDS}". '
        "tags: [keel]. Why captured: kept\n", f"\n\n{CUT}\n"),
    "a path in a reason": (
        _entry("Notes/keel", "Supersedes `Notes/Insights/mira-swims-daily.md` via evermatter. A new keel."),
        f"> Supersedes `Notes/Insights/{CUT.replace(' ', '-')}.md` via evermatter. A new keel.\n"),
    "the path of the entry": (_entry("Notes/Insights/mira-swims-daily", "A keel."), f"| Notes/Insights/{CUT.replace(' ', '-')}\n"),
    "JSON escapes": (_entry("Notes/keel", '{"why": "\\u004dira swims daily"}'), f"> {CUT}\n"),
    "a row that left a list": (
        "## [2026-07-03] note | Notes/keel\n\nA keel.\n\n(bottom entry drops off at cap-50; trimmed 1 this write — bottom "
        f'was: - 2026-01-01 — `Notes/{WORDS}.md` (type, insight) — "{WORDS}"…)\n',
        f'A keel.\n\n(bottom entry drops off at cap-50; trimmed 1 this write — bottom was: - 2026-01-01 — '
        f'`Notes/{CUT.replace(" ", "-")}.md` (type, insight) — "{CUT}"…)\n'),
    "a file of an import": (
        f"## [2026-07-03] adopt | Sources/import\n\n- old/{WORDS}.md -> Sources/keel.md sha256={'a' * 64}\n",
        f"- old/{CUT.replace(' ', '-')}.md -> Sources/keel.md sha256={'a' * 64}\n"),
    "a kind with a space": (
        _entry(f"Notes/{WORDS}", "Moved to the bin.", op="delete_file (trash)"),
        f"## [2026-07-03] delete_file (trash) | Notes/{CUT.replace(' ', '-')}\n"),
}


@pytest.mark.parametrize("rel", [LOG, ARCHIVE])
@pytest.mark.parametrize("ending", ["\n", "\r\n"])
def test_every_form_of_an_entry_loses_the_words_and_its_neighbours_keep_every_byte(memory, rel, ending):
    text = (_head() + "\n" + "\n".join([PLAIN, *(before for before, _after in FORMS.values()), PLAIN])).replace("\n", ending)
    if rel == ARCHIVE:
        memory.put(LOG, _head())
    memory.put(rel, text)

    assert is_done(_clean(memory, words=[WORDS, "John Smith"]))

    after = memory.text(rel)
    assert after.count(ending) == after.count("\n")
    after = after.replace(ending, "\n")
    for name, (before, wanted) in FORMS.items():
        assert before not in after and wanted in after, name
    assert after.count(PLAIN.split("\n", 1)[0]) == 2
    # The plain entry names John Smithson, a longer name; it also says the words, so only its reason goes.
    assert f"{PLAIN.splitlines()[0]}\n\n> {CUT}\n" in after
    assert not holds(after.encode(), [WORDS])
    before_dates = [part.text.split("]")[0] for entry in log_parts.entries(text.replace(ending, "\n"))[1:]
                    for part in log_parts.parts(entry)[:1]]
    assert before_dates == [part.text.split("]")[0] for entry in log_parts.entries(after)[1:]
                            for part in log_parts.parts(entry)[:1]]


def test_a_lookalike_and_an_untouched_entry_stay_byte_for_byte(memory):
    lookalikes = [
        _entry("Notes/People/John Smithson", "John Smithson likes the lake; Miranda swims daily."),
        _entry("Notes/keel", "Odd `spacing`  stays,\n\n\n  and so do blank lines."),
    ]
    marked = _entry("Notes/keel", "John Smith likes the lake.")
    text = _log(memory, lookalikes[0], marked, lookalikes[1])

    _clean(memory, words=["John Smith", "Mira swims"])

    assert memory.text(LOG) == text.replace("John Smith likes the lake.", CUT)


def test_the_record_of_an_operation_is_read_as_before_and_keeps_its_numbers(memory):
    old, gone = f"{INSIGHTS}/Mira swims daily plan.md", f"{INSIGHTS}/mira-swims-daily.md"
    record = {
        "version": 1, "operation_id": "op-1", "server_at": "2026-07-03T10:00:00+00:00", "path": old,
        "after_hash": "b" * 64, "import_chunk": {"import_id": "one", "index": 2},
        "added_edges": [{"target": gone, "note": f"`{WORDS}`"}],
    }
    _log(memory, _entry("Notes/Insights/Mira swims daily plan", "A keel.", provenance=record))
    memory.put(old, f"# {WORDS} plan\n\nThe keel holds. {SENTENCE}\n")
    progress = pages.Progress()
    memory.remove(*memory.cuts(old), progress=progress)

    _clean(memory, progress=progress)

    (entry,) = vault_module.read_operation_log(memory.root)["entries"]
    new = f"{INSIGHTS}/plan.md"
    assert entry["provenance"] == {
        **record, "path": new, "added_edges": [{"target": f"{INSIGHTS}/{CUT.replace(' ', '-')}.md", "note": CUT}],
    }
    assert vault_module.latest_operation_id(memory.root, new) == "op-1"


def test_a_path_whose_page_keeps_its_name_stays_and_the_log_is_named_once(memory):
    """A page that may not lose its name is still found by it, so its entries and rows keep it."""
    rel = "Knowledge Base/Sources/Sessions/mira-swims-daily.md"
    memory.put(rel, "# Harbour talk\n\nThe keel holds.\n")
    _log(memory, _entry(rel.removesuffix(".md"), f"{WORDS}, so it counts", op="add"))
    memory.put(SOURCES, f"# Sources\n\n## Recent captures\n\n- 2026-07-03 — [[{rel.removesuffix('.md')}]]\n")

    _clean(memory)

    assert "add | Sources/Sessions/mira-swims-daily\n" in memory.text(LOG) and f"> {CUT}\n" in memory.text(LOG)
    assert f"[[{rel.removesuffix('.md')}]]" in memory.text(SOURCES)
    named = kept_places.named_places(memory.root, pages.Wordings([WORDS]), progress=pages.Progress())
    assert [(found.need, found.letters_only) for found in named if found.place == LOG] == [(activity_log.KEPT, False)]
    assert [found.need for found in named if found.place == SOURCES] == [index_lists.KEPT]


def test_a_log_with_only_the_letters_left_is_named_as_that(memory):
    _log(memory, _entry("Notes/keel", "John Smithson likes the lake."))

    _clean(memory, words=["John Smith"])

    named = kept_places.named_places(memory.root, pages.Wordings(["John Smith"]), progress=pages.Progress())
    assert [(found.need, found.letters_only) for found in named if found.place == LOG] == [(KEPT_LETTERS, True)]


def test_the_rows_of_both_index_files_keep_date_kind_and_place(memory):
    old = f"{INSIGHTS}/{WORDS} plan.md"
    memory.put(old, f"# {WORDS} plan\n\nThe keel holds. {SENTENCE}\n")
    plain = '- 2026-07-01 — `Notes/Insights/keel.md` (type, insight) — "Miranda swims daily"; tags: [keel]\n'
    index = (
        f"# Index\n\n{indexes.INDEX_RECENT_HEADER}\n\n"
        f'- 2026-07-03 — `Notes/Insights/{WORDS} plan.md` (type, insight) — "{WORDS} plan"; tags: [keel]\n'
        f'{plain}- 2026-07-01 — `Notes/Insights/mira-swims-daily.md` (type, insight) — "Race"; tags: [mira-swims-daily]\n'
        "\n## Counts\n\n| Kind | Pages |\n"
    )
    memory.put(INDEX, index)
    memory.put(SOURCES, "# Sources\n\n## Recent captures\n\n- 2026-07-03 — [[Knowledge Base/Sources/Sessions/keel]]\n"
                        f"- 2026-07-02 — [[Knowledge Base/Sources/Sessions/mira-swims-daily|{WORDS}]]\n")
    progress = pages.Progress()
    memory.remove(*memory.cuts(old), progress=progress)
    memory.put(INDEX, index)

    _clean(memory, progress=progress)

    gone = CUT.replace(" ", "-")
    assert memory.text(INDEX) == (
        f"# Index\n\n{indexes.INDEX_RECENT_HEADER}\n\n"
        f'- 2026-07-03 — `Notes/Insights/plan.md` (type, insight) — "{CUT}"; tags: [keel]\n'
        f'{plain}- 2026-07-01 — `Notes/Insights/{gone}.md` (type, insight) — "Race"; tags: [{CUT}]\n'
        "\n## Counts\n\n| Kind | Pages |\n"
    )
    assert memory.text(SOURCES).endswith(
        "- 2026-07-03 — [[Knowledge Base/Sources/Sessions/keel]]\n"
        f"- 2026-07-02 — [[Knowledge Base/Sources/Sessions/{gone}|{CUT}]]\n"
    )
    memory.note("Mast", "The mast is spruce.")
    assert "Notes/Insights/plan.md" in memory.text(INDEX) and "Mast" in memory.text(INDEX)


def test_an_entry_added_while_the_log_is_cleaned_is_kept(memory, monkeypatch):
    _log(memory, _entry("Notes/keel", f"{WORDS}."))
    added = _entry("Notes/mast", "A line of another process.", day="2026-07-09")
    commit, late = stored_memory.commit, [added]

    def slow(root, writes, **options):
        if late and any(write.path.name == "log.md" for write in writes):
            text = memory.text(LOG)
            memory.put(LOG, text.replace("\n---\n", f"\n---\n\n{late.pop()}", 1))
        commit(root, writes, **options)

    monkeypatch.setattr(stored_memory, "commit", slow)

    assert is_done(_clean(memory))

    assert not late and added in memory.text(LOG) and f"> {CUT}\n" in memory.text(LOG)
    assert not holds(memory.text(LOG).encode(), [WORDS])


def test_a_log_that_never_rests_waits_and_keeps_its_bytes(memory, monkeypatch):
    text = _log(memory, _entry("Notes/keel", f"{WORDS}."))
    monkeypatch.setattr(stored_memory, "commit", _refuse)

    outcomes = _clean(memory)

    assert [(found.place, found.state) for found in outcomes if found.state != "done"] == [(LOG, "open")]
    assert memory.text(LOG) == text


def _refuse(_root, _writes, **_options):
    raise vault_module.PathGuardError("PATH_GUARD_CHANGED", "changed")


class Stop(BaseException):
    """The process dies here."""


def test_a_stop_after_each_file_leaves_it_old_or_new_and_a_second_run_ends_the_same(memory, monkeypatch):
    before = {
        LOG: _log(memory, _entry("Notes/keel", f"{WORDS}.")),
        ARCHIVE: _log(memory, _entry("Notes/mast", f"{WORDS}."), rel=ARCHIVE),
        INDEX: f'# Index\n\n{indexes.INDEX_RECENT_HEADER}\n\n- 2026-07-01 — `Notes/keel.md` (type, insight) — "{WORDS}"\n',
    }
    memory.put(INDEX, before[INDEX])
    _clean(memory)
    after = {rel: memory.text(rel) for rel in before}
    commit = stored_memory.commit
    for wanted in range(1, len(before) + 1):
        for rel, text in before.items():
            memory.put(rel, text)
        written = []

        def stopping(root, writes, written=written, wanted=wanted, **options):
            commit(root, writes, **options)
            written.append(writes)
            if len(written) == wanted:
                raise Stop

        with monkeypatch.context() as steps:
            steps.setattr(stored_memory, "commit", stopping)
            with pytest.raises(Stop):
                _clean(memory)
        now = {rel: memory.text(rel) for rel in before}
        assert sum(now[rel] == after[rel] for rel in before) == wanted
        assert all(now[rel] in (before[rel], after[rel]) for rel in before)
        _clean(memory)
        assert {rel: memory.text(rel) for rel in before} == after


def test_the_summary_of_a_replaced_page_is_read_without_the_words(memory):
    body = f"Supersedes `Notes/Insights/old.md` via evermatter. {WORDS}, so it changed."
    _log(memory, _entry("Notes/Insights/keel", body, op="replace"))

    _clean(memory)

    (entry,) = vault_module.read_log_entries(memory.root, "Knowledge Base/Notes/Insights/keel")
    assert CUT in repr(entry) and "Notes/Insights/old.md" in repr(entry)


# What collections prove by the log.


@pytest.fixture
def ledger(tmp_path) -> Iterator[Path]:
    """A memory of files with one collection that keeps its rows as files."""
    root = tmp_path / "memory"
    setup_ledger_collection(root)
    (root / LOG).write_text(_head(), encoding="utf-8")
    with request_scope(owner_principal(surface="mcp")):
        yield root


def test_a_collection_that_keeps_rows_as_files_keeps_its_entries_and_its_proof(ledger):
    """Its description, its rows and its history stay as they are, so the entries that prove them do as well."""
    records.append_record(ledger, LEDGER_COLLECTION_PATH, item=ledger_item(slug="one"), why=f"{WORDS}, so one entry")
    records.append_record(ledger, LEDGER_COLLECTION_PATH, item=ledger_item(slug="two"), why="a second entry")
    before = records.agent_audit_history(ledger, LEDGER_COLLECTION_PATH)
    text = (ledger / LOG).read_text(encoding="utf-8")
    plain = _entry("Notes/keel", f"{WORDS}, so the keel matters")
    (ledger / LOG).write_text(text.replace("\n---\n", f"\n---\n\n{plain}", 1), encoding="utf-8")
    assert before["status"] == "ok" and holds(text.encode(), [WORDS])

    activity_log.clean(ledger, pages.Wordings([WORDS]), pages.Progress())

    assert (ledger / LOG).read_text(encoding="utf-8") == text.replace(
        "\n---\n", f"\n---\n\n{plain.replace(f'{WORDS}, so the keel matters', CUT)}", 1)
    assert records.agent_audit_history(ledger, LEDGER_COLLECTION_PATH) == before
    named = kept_places.named_places(ledger, pages.Wordings([WORDS]), progress=pages.Progress())
    assert [found.need for found in named if found.place == LOG] == [activity_log.KEPT]


def test_an_entry_about_a_row_of_no_file_collection_loses_only_its_reason(ledger):
    """A collection that moved into the record store, or that is gone, proves nothing by the log."""
    records.append_record(ledger, LEDGER_COLLECTION_PATH, item=ledger_item(slug="one"), why=f"{WORDS}, so one entry")
    text = (ledger / LOG).read_text(encoding="utf-8")
    manifest = ledger / LEDGER_COLLECTION_PATH
    manifest.rename(manifest.with_name("former.txt"))

    activity_log.clean(ledger, pages.Wordings([WORDS]), pages.Progress())

    after = (ledger / LOG).read_text(encoding="utf-8")
    assert after == text.replace(f"{WORDS}, so one entry", CUT)
    (line,) = [line for line in after.splitlines() if line.startswith("Records audit-v1 ")]
    assert json.loads(line.removeprefix("Records audit-v1 "))["rationale"] == CUT


def test_the_record_of_a_change_of_files_and_a_torn_line(ledger):
    """The change of a whole collection says its reason beside the rows. A torn line tells nobody whose it is."""
    prefix = "Applied structured-file migration "
    change = {"collection_id": "gone", "plan_id": "p", "moves": 1, "inverse": {"why": WORDS, "to": f"Notes/{WORDS}.md"},
              "rationale": f"{WORDS}, so it moved"}
    line = prefix + json.dumps(change, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    torn = f"## [2026-07-03] record_memory | Records/keel\n\nRecords audit-v1 {{\"rationale\": \"{WORDS}\n"
    text = f"{_head()}\n## [2026-07-03] maintain_memory | Records/keel\n\n{line}\n\n{torn}"
    (ledger / LOG).write_text(text, encoding="utf-8")

    activity_log.clean(ledger, pages.Wordings([WORDS]), pages.Progress())

    after = (ledger / LOG).read_text(encoding="utf-8")
    (now,) = [json.loads(row.removeprefix(prefix)) for row in after.splitlines() if row.startswith(prefix)]
    assert now == {**change, "rationale": CUT, "inverse": {"why": CUT, "to": f"Notes/{CUT.replace(' ', '-')}.md"}}
    assert after.endswith(torn) and after.startswith(text[: text.index(prefix)])


def test_the_entries_of_a_collection_with_an_unreadable_description_stay(ledger):
    records.append_record(ledger, LEDGER_COLLECTION_PATH, item=ledger_item(slug="one"), why=f"{WORDS}, so one entry")
    before = (ledger / LOG).read_bytes()
    manifest = ledger / LEDGER_COLLECTION_PATH
    manifest.write_text(manifest.read_text("utf-8").replace("item_schema:", "item_schema: broken\nother:"), "utf-8")

    activity_log.clean(ledger, pages.Wordings([WORDS]), pages.Progress())

    assert (ledger / LOG).read_bytes() == before


def test_what_a_writer_logs_while_a_file_is_cleaned_holds_no_wording(memory, caplog, monkeypatch):
    _log(memory, _entry(f"Notes/{WORDS}", f"{WORDS}."))
    commit = stored_memory.commit

    def telling(root, writes, **options):
        logging.getLogger("evermatter.vault").warning("wrote over %s", memory.text(LOG))
        commit(root, writes, **options)

    monkeypatch.setattr(stored_memory, "commit", telling)
    with caplog.at_level("DEBUG"):
        _clean(memory)

    assert not holds(memory.text(LOG).encode(), [WORDS])
    assert not holds(caplog.text.encode(), [WORDS])

"""Cut marked words out of pages and their history, in a memory of files and in a single store."""
# ruff: noqa: F811 - a test names the imported fixture that it asks for

from __future__ import annotations

import json
import logging

import pytest
from statement_removal_memory import (  # noqa: F401 - pytest finds fixtures by name
    INSIGHTS,
    SENTENCE,
    WORDS,
    coordinator_url,
    memory,
    served,
    stored,
    vault,
    writer,
)

from evermatter import audit, edit, extraction_parts, move_file, relation_review
from evermatter.governance import lifecycle
from evermatter.statement_removal import journal, pages
from evermatter.statement_removal import memory as stored_memory
from evermatter.statement_removal.report import KEPT_LETTERS


def test_only_the_marked_sentence_goes_from_the_page_and_each_version(memory):
    rel = memory.note("Keel plan", f"The keel holds. {SENTENCE} The mast is spruce.")
    before = memory.text(rel)
    memory.edit(rel, "The keel holds.", "The keel is firm.", relation_disposition="reviewed_none",
                relation_review_reason="Nothing fits yet")
    after = memory.text(rel)
    assert memory.holding(WORDS)

    report = memory.remove(*memory.cuts(rel))

    assert memory.text(rel) == after.replace(f"{SENTENCE} ", "")
    (version,) = memory.history(rel)
    assert version["status"] == "available"
    assert version["prior"]["source"] == before.replace(f"{SENTENCE} ", "")
    assert report.counts == {"pages cut": 1, "versions cut": 1}
    assert memory.holding(WORDS) == []
    assert memory.reviewed(rel)
    memory.edit(rel, "spruce", "ash")


def test_a_renamed_page_is_found_by_its_links_and_its_next_edit_asks_nothing(memory):
    rel = memory.note(f"{WORDS} plan", f"The keel holds. {SENTENCE}")
    linker = f"{INSIGHTS}/Harbour.md"
    memory.put(linker, f"# Harbour\n\nSee [[{rel.removesuffix('.md')}|the plan]], [[{WORDS} plan#Observations]] and "
                       f"[[Notes/Insights/{WORDS} plan|{WORDS}]]. The file is {rel}.\n")
    memory.edit(rel, "The keel holds.", "The keel is firm.", relation_disposition="reviewed_none",
                relation_review_reason="Nothing fits yet")

    report = memory.remove(*memory.cuts(rel))

    new = f"{INSIGHTS}/plan.md"
    assert not memory.there(rel)
    assert memory.text(new).count("# plan\n") == 1
    assert memory.text(linker) == (
        f"# Harbour\n\nSee [[{INSIGHTS}/plan|the plan]], [[plan#Observations]] and [[Notes/Insights/plan]]. "
        f"The file is {new}.\n"
    )
    assert [version["path"] for version in memory.history(new)] == [new]
    assert "moved_from" not in memory.text(new)
    assert report.named(report.lost, "links from outside to the old name") == [new]
    assert memory.reviewed(new)
    memory.edit(new, "firm", "sound")
    assert [found for found in memory.holding(WORDS) if not found.startswith("journal:")] == []


def test_a_page_that_goes_whole_leaves_no_history_no_bin_entry_and_plain_words(memory):
    rel = memory.note("Winter swim", SENTENCE)
    memory.edit(rel, "before work", "before noon", relation_disposition="reviewed_none",
                relation_review_reason="Nothing fits yet")
    linker = memory.note("Harbour", f"See [[{rel.removesuffix('.md')}]].", relation_disposition=None)
    assert memory.holding(WORDS)

    report = memory.remove(memory.whole(rel))

    assert not memory.there(rel)
    assert "See Winter swim." in memory.text(linker)
    assert report.waiting == []
    assert memory.holding(WORDS) == []
    assert not [path for path in (memory.root / "Knowledge Base/_trash").rglob("*") if path.is_file()]


REVIEWED = {"relation_disposition": "reviewed_none", "relation_review_reason": "Nothing fits yet"}
CLEAN = "The keel holds. The mast is spruce."


class Stop(BaseException):
    """The process ends here."""


def _page(memory, title: str) -> str:
    """A page with the sentence and one kept version, on which a review decision stands since its edit."""
    quay = f"{INSIGHTS}/Quay.md"
    if not memory.there(quay):
        memory.note("Quay", "The quay is stone.")
    link = f"see [[{quay.removesuffix('.md')}]]"
    rel = memory.note(title, f"The keel holds. {SENTENCE} The mast is pine, {link}.", relation_disposition=None)
    memory.edit(rel, f"pine, {link}", "spruce", **REVIEWED)
    return rel


def test_a_page_that_loses_its_only_link_stays_and_its_next_edit_asks_a_review(memory):
    gone = memory.note("Winter swim", SENTENCE)
    left = memory.note("Harbour", f"See [[{gone.removesuffix('.md')}]].", relation_disposition=None)
    other = memory.note("Slipway", f"See [[{gone.removesuffix('.md')}]] and [[{left.removesuffix('.md')}]].",
                        relation_disposition=None)

    memory.remove(memory.whole(gone))

    assert "See Winter swim." in memory.text(left)
    with pytest.raises(edit.EditError) as refused:
        memory.edit(left, "See", "Read")
    assert refused.value.code == "SEMANTIC_CONTRACT_BLOCKED"
    memory.edit(left, "See", "Read", **REVIEWED)
    memory.edit(other, "See", "Read")


def test_an_older_decision_does_not_stand_in_for_a_link_that_a_cut_takes(memory):
    """The page was reviewed while its link led nowhere; the linked page came later and connected it."""
    linked = f"Mira rests at [[{INSIGHTS}/Slipway]]."
    rel = memory.note("Keel plan", f"The mast is pine, see [[{memory.note('Quay', 'Stone.').removesuffix('.md')}]].",
                      relation_disposition=None)
    memory.edit(rel, f"pine, see [[{INSIGHTS}/Quay]].", f"spruce. {linked}", **REVIEWED)
    memory.note("Slipway", "The slipway is steep.")

    memory.remove(*memory.cuts(rel, linked), words=("Mira rests",))

    assert "The mast is spruce." in memory.text(rel) and "[[" not in memory.text(rel)
    with pytest.raises(edit.EditError) as refused:
        memory.edit(rel, "spruce", "ash")
    assert refused.value.code == "SEMANTIC_CONTRACT_BLOCKED"
    memory.edit(rel, "spruce", "ash", **REVIEWED)


def test_a_decision_from_the_pages_creation_does_not_stand_in_for_its_only_link(memory):
    quay = memory.note("Quay", "The quay is stone.")
    linked = f"Mira rests at [[{quay.removesuffix('.md')}]]."
    rel = memory.note("Harbour", "The mast is pine.")
    memory.edit(rel, "pine.", f"pine. {linked}")
    receipt = relation_review.load_creation_receipt(memory.root, memory.identity(rel))
    assert receipt.kind == "reviewed_none"

    memory.remove(*memory.cuts(rel, linked), words=("Mira rests",))

    assert "The mast is pine." in memory.text(rel) and "[[" not in memory.text(rel)
    found = audit.audit(memory.root, categories=["semantic_relation_disposition"])
    assert [entry.path for entry in found.findings if "RELATION_DISPOSITION_MISSING" in str(entry)] == [rel]
    with pytest.raises(edit.EditError) as refused:
        memory.edit(rel, "pine", "ash")
    assert refused.value.code == "SEMANTIC_CONTRACT_BLOCKED"
    memory.edit(rel, "pine", "ash", **REVIEWED)


def test_a_cut_that_takes_the_last_semantic_unit_is_not_refused(memory):
    rel = memory.note("Keel plan", CLEAN)
    unit = "- [operating constraint] Keep retries bounded #reliability"

    memory.remove(*memory.cuts(rel, unit), words=("Keep retries bounded",))

    assert memory.text(rel).endswith("## Observations\n\n")
    assert memory.holding("Keep retries bounded") == [
        found for found in memory.holding("Keep retries bounded") if rel not in found
    ]


@pytest.mark.parametrize("rule", ["Notes/Insights/**", "Notes/Insights/Mira*"])
def test_no_step_shows_an_outside_reader_a_page_that_it_could_not_see(memory, monkeypatch, rule):
    """A page that stays and one that goes, under a rule on the folder and one on the file name."""
    stays, goes = _page(memory, f"{WORDS} plan"), memory.note(f"{WORDS} race", SENTENCE)
    memory.govern(rule)
    seen = memory.seen_outside()
    assert not seen & {stays, goes}

    looked: list[str] = []

    def look(step, _torn=None) -> None:
        looked.append(str(step))
        assert memory.seen_outside() <= seen

    with monkeypatch.context() as steps:
        _at_every_step(steps, look)
        report = memory.remove(*memory.cuts(stays), memory.whole(goes), progress=pages.Progress(save=look))
    assert len(looked) > 12

    look(None)
    on_folder = rule.endswith("**")
    assert memory.there(f"{INSIGHTS}/plan.md") is on_folder
    assert memory.there(stays) is not on_folder
    assert not memory.there(goes)
    kept = report.named(report.kept, "no name without the words is as protected as this one")
    assert len(kept) == (0 if on_folder else 2)
    assert WORDS not in json.dumps(report.as_dict())


def test_a_page_in_a_withheld_folder_with_the_words_is_deleted_under_its_old_path(memory, monkeypatch):
    rel = f"{INSIGHTS}/{WORDS}/race.md"
    memory.put(rel, f"# Race\n\n{SENTENCE}\n")
    memory.govern(f"Notes/Insights/{WORDS}/**")
    seen = memory.seen_outside()
    assert rel not in seen

    def look(_step, _torn=None) -> None:
        assert memory.seen_outside() <= seen

    with monkeypatch.context() as steps:
        _at_every_step(steps, look)
        report = memory.remove(memory.whole(rel), progress=pages.Progress(save=look))

    assert report.counts == {"pages deleted": 1}
    assert not memory.there(rel) and memory.seen_outside() <= seen
    assert len(report.named(report.kept, "no name without the words is as protected as this one")) == 1


def test_a_page_that_never_held_the_words_keeps_its_bytes_and_numbers(memory):
    rel = _page(memory, "Keel plan")
    other = memory.note("Tide", f"The tide turns at [[{INSIGHTS}/Quay]].", relation_disposition=None)
    memory.edit(other, "turns", "rests")
    held = memory.text(other), memory.entries(stored_memory.reference_of(memory.text(other)))

    memory.remove(*memory.cuts(rel))

    assert (memory.text(other), memory.entries(stored_memory.reference_of(memory.text(other)))) == held
    assert held[1]


def test_a_rule_that_covers_the_page_by_a_marked_value_keeps_the_page(memory):
    rel = f"{INSIGHTS}/tide.md"
    text = f"---\ntype: note\ntags: [harbour, {WORDS}]\n---\n# Tide\n\nThe tide turns.\n"
    memory.put(rel, text)
    memory.govern("Notes/Insights/none.md")
    scope = memory.root / "Knowledge Base/_Governance/scopes/held.yaml"
    scope.write_text(scope.read_text().replace('paths: ["Notes/Insights/none.md"]', f'tags: ["{WORDS}"]'))
    memory.settle()

    report = memory.remove(*memory.cuts(rel, f", {WORDS}"))

    assert memory.text(rel) == text
    assert report.named(report.kept, "without the marked words an access rule would no longer cover this page") == [rel]


def _at_every_step(monkeypatch, reached) -> None:
    """Call ``reached(name)`` before each batch, and after each batch, rename and part of a deletion."""

    def follow(module, name: str, *, before: bool = False) -> None:
        real = getattr(module, name)

        def step(*args, **keywords):
            if before:
                reached(f"before {name} {[str(write.path) for write in args[1]]}", lambda: real(args[0], args[1][:1]))
            made = real(*args, **keywords)
            reached(f"after {name}" + (f" {[str(write.path) for write in args[1]]}" if before else f" {args[1]}"))
            return made

        monkeypatch.setattr(module, name, step)

    follow(stored_memory, "commit", before=True)
    follow(stored_memory, "delete_versions")
    follow(pages.rename, "move")
    for name in ("to_bin", "recorded", "empty_bin_entry"):
        follow(pages.deletion, name)


@pytest.mark.parametrize("goes", [False, True], ids=["stays", "goes"])
def test_a_removal_that_stops_at_every_step_ends_in_the_same_state(memory, monkeypatch, goes):
    """Each run ends at the first step that no run ended at before; the next one continues from what was saved."""
    rel = _page(memory, f"{WORDS} plan")
    linker = memory.note("Harbour", f"See [[{rel.removesuffix('.md')}]].", relation_disposition=None)
    marks = [memory.whole(rel)] if goes else memory.cuts(rel)
    reference = stored_memory.reference_of(memory.text(rel))
    stopped: list[str] = []
    saved: dict = {}

    def reached(step: str, torn=None) -> None:
        if step not in stopped:
            stopped.append(step)
            if torn is not None and not memory.stored:
                # A batch of files has no single commit point: a stop can leave only its first file changed.
                torn()
            raise Stop

    def save(state: dict) -> None:
        text = json.dumps(state, sort_keys=True)
        reached(f"save {text}")
        saved.clear()
        saved.update(json.loads(text))

    with monkeypatch.context() as steps:
        _at_every_step(steps, reached)
        for _run in range(100):
            try:
                report = pages.remove(
                    memory.root, marks, pages.Wordings([WORDS]),
                    progress=pages.Progress(json.loads(json.dumps(saved)), save),
                )
                break
            except Stop:
                continue
    memory.settle()

    assert len(stopped) > 12 and report.waiting == []
    assert not memory.there(rel)
    assert [found for found in memory.holding(WORDS) if not found.startswith("journal:")] == []
    if goes:
        assert "See removed on request." in memory.text(linker)
        assert memory.entries(reference) == []
        assert report.counts == {
            "pages deleted": 1, "versions deleted": 1, "pages renamed": 1, "pages with repaired links": 1,
        }
        return
    new = f"{INSIGHTS}/plan.md"
    assert CLEAN in memory.text(new) and f"See [[{new.removesuffix('.md')}]]." in memory.text(linker)
    (version,) = memory.entries(reference)
    earlier = version["prior"]["source"]
    assert version["path"] == new and "The keel holds. The mast is pine, see [[" in earlier
    assert version["before_hash"] == pages.vault.content_hash(earlier)
    assert version["after_hash"] == pages.vault.content_hash(memory.text(new))
    assert memory.reviewed(new)
    assert report.counts == {
        "pages cut": 1, "versions cut": 1, "pages renamed": 1, "pages with repaired links": 1,
    }
    memory.edit(new, "spruce", "ash")


def test_progress_report_and_log_never_hold_the_words(memory, caplog):
    rel, goes = _page(memory, f"{WORDS} plan"), memory.note(f"{WORDS} race", SENTENCE)
    caplog.clear()
    caplog.set_level(logging.INFO)
    states: list[str] = []
    marks = [*memory.cuts(rel), memory.whole(goes)]

    report = memory.remove(*marks, progress=pages.Progress(save=lambda state: states.append(json.dumps(state))))

    told = "".join((*states, json.dumps(report.as_dict()), repr(report), repr(marks), report.outcome, caplog.text))
    assert states and WORDS not in told and "Mira-swims" not in told


def test_a_second_run_of_a_finished_removal_changes_nothing(memory):
    rel, goes = _page(memory, "Keel plan"), memory.note("Winter swim", SENTENCE)
    marks = [*memory.cuts(rel), memory.whole(goes)]
    progress = pages.Progress()
    first = memory.remove(*marks, progress=progress).as_dict()
    held = {page: memory.text(page) for page in stored_memory.pages(memory.root)}
    history = memory.entries(stored_memory.reference_of(memory.text(rel)))

    assert memory.remove(*marks, progress=progress).as_dict() == first
    assert {page: memory.text(page) for page in stored_memory.pages(memory.root)} == held
    assert history and memory.entries(stored_memory.reference_of(memory.text(rel))) == history


def test_a_page_that_changed_since_it_was_marked_is_refused_without_a_write(memory):
    rel, other = _page(memory, "Keel plan"), _page(memory, "Mast plan")
    marks = [*memory.cuts(other), *memory.cuts(rel)]
    whole = memory.whole(rel)
    memory.edit(rel, SENTENCE, f"Now {SENTENCE}", **REVIEWED)
    memory.edit(rel, f"Now {SENTENCE} The", "Now the", **REVIEWED)
    held = memory.text(other), memory.text(rel)

    for refused in (marks, [whole]):
        with pytest.raises(pages.RemovalRefused) as error:
            memory.remove(*refused)
        assert error.value.code == "REMOVAL_PAGE_CHANGED"
        assert WORDS not in str(error.value)
    assert (memory.text(other), memory.text(rel)) == held


def test_a_page_that_was_shown_by_a_passage_only_is_not_deleted(memory):
    rel, other = memory.note("Winter swim", SENTENCE), memory.note("Keel plan", f"The keel holds. {SENTENCE}")
    held = memory.text(rel), memory.text(other)

    with pytest.raises(pages.RemovalRefused) as error:
        memory.remove(*memory.cuts(other), memory.whole(rel, shown=False))

    assert error.value.code == "REMOVAL_NOT_SHOWN"
    assert (memory.text(rel), memory.text(other)) == held


def test_a_longer_word_in_a_link_and_a_title_stays_and_the_page_is_named(memory):
    rel = memory.note("Winter swim", "Miranda and Mira were there.")
    linker = f"{INSIGHTS}/Miranda plan.md"
    memory.put(linker, f"# Miranda plan\n\nMira met Miranda. See [[{rel.removesuffix('.md')}|Miranda]].\n")

    report = memory.remove(*memory.cuts(linker, "Mira met"), pages.Named(linker), memory.whole(rel), words=("Mira",))

    assert memory.text(linker) == "# Miranda plan\n\nMiranda. See Miranda.\n"
    assert report.done
    [kept] = [entry for entry in report.as_dict()["kept"] if entry["what"] == KEPT_LETTERS]
    assert kept["holds"] == "the letters only" and kept["place"].startswith("path:")


@pytest.mark.parametrize(("rel", "word"), [
    ("miral-diabeet.md", "Mira"), ("Miral/tide.md", "Mira"), ("nowadays.md", "now"), ("田中さん.md", "田中"),
], ids=["an ending", "a folder", "letters of the top folder", "a script without spaces"])
def test_a_page_that_goes_loses_the_letters_in_a_longer_word_of_its_path(memory, rel, word):
    goes, stays = f"{INSIGHTS}/{rel}", f"{INSIGHTS}/tide-table.md"
    memory.put(goes, "# Tide\n\nThe tide turns.\n")
    memory.put(stays, "# Table\n\nThe table stands.\n")

    progress = pages.Progress()
    report = memory.remove(memory.whole(goes), words=(word,), progress=progress)
    journal.clean(memory.root, pages.Wordings([word]), progress)
    memory.settle()

    assert report.done and report.counts["pages deleted"] == 1
    assert not memory.there(goes) and memory.there(stays)
    assert report.kept == [] and report.staying == []
    assert memory.holding(rel.removesuffix(".md")) == []


def test_a_page_that_goes_keeps_a_name_without_the_letters(memory):
    rel = f"{INSIGHTS}/tide.md"
    memory.put(rel, "# Tide\n\nThe tide turns.\n")

    report = memory.remove(memory.whole(rel), words=("now",))  # The name of the top folder holds these letters.

    assert report.done and "pages renamed" not in report.counts
    assert report.kept == [] and report.staying == []


def test_a_page_that_stays_keeps_a_longer_word_in_its_name_and_is_named(memory):
    rel = f"{INSIGHTS}/miral-diabeet.md"
    memory.put(rel, f"# Tide\n\nThe tide turns. {SENTENCE}\n")

    report = memory.remove(*memory.cuts(rel), pages.Named(rel), words=("Mira",))

    assert memory.there(rel) and report.done
    [kept] = [entry for entry in report.as_dict()["kept"] if entry["what"] == KEPT_LETTERS]
    assert kept["holds"] == "the letters only" and "given as a wording" in kept["what"]


def test_continuing_without_the_words_asks_for_them(memory):
    rel = _page(memory, "Keel plan")
    held = memory.text(rel)
    with pytest.raises(pages.RemovalRefused) as error:
        memory.remove(*memory.cuts(rel), words=())
    assert error.value.code == "REMOVAL_WORDINGS_REQUIRED"
    assert memory.text(rel) == held


def test_an_older_path_with_the_words_leaves_the_lineage_and_its_links_follow(memory):
    old = _page(memory, f"{WORDS} plan")
    rel, home = f"{INSIGHTS}/keel plan.md", f"{INSIGHTS}/home/keel plan.md"
    move_file.move_file(memory.root, old_path=old, new_path=rel, update_wikilinks=False)
    memory.settle()
    move_file.move_file(memory.root, old_path=rel, new_path=home, update_wikilinks=False)
    memory.settle()
    linker = f"{INSIGHTS}/Harbour.md"
    memory.put(linker, f"# Harbour\n\nSee [[{old.removesuffix('.md')}]] and [[{rel.removesuffix('.md')}]].\n")
    assert old in memory.text(home)

    memory.remove(*memory.cuts(home), pages.Named(home))

    assert memory.text(home).count("moved_from") == 1
    assert rel in memory.text(home) and old not in memory.text(home)
    assert memory.text(linker) == (
        f"# Harbour\n\nSee [[{home.removesuffix('.md')}]] and [[{rel.removesuffix('.md')}]].\n"
    )


def test_a_new_name_avoids_a_path_that_a_deletion_proof_holds(memory):
    held = f"{INSIGHTS}/plan.md"
    memory.note("plan", "The keel holds.")
    memory.govern("Notes/Insights/**", ceiling=4)
    memory.remove(memory.whole(held))
    assert lifecycle.is_tombstoned_in(lifecycle.tombstoned_paths(memory.root), held)
    rel = _page(memory, f"{WORDS} plan")

    memory.remove(*memory.cuts(rel))

    assert not memory.there(held)
    assert memory.there(f"{INSIGHTS}/plan-2.md")


def test_a_deletion_that_is_not_recorded_as_finished_keeps_its_bin_entry(memory, monkeypatch):
    rel = memory.note(f"{WORDS} race", SENTENCE)
    memory.govern("Notes/Insights/**", ceiling=4)
    mark = memory.whole(rel)
    progress = pages.Progress()
    with monkeypatch.context() as unfinished:
        unfinished.setattr(lifecycle, "finish_deletion", lambda *_args, **_keywords: False)
        unfinished.setattr(lifecycle, "_commit_pending_deletion", lambda *_args, **_keywords: None)
        report = memory.remove(mark, progress=progress)
    assert [found["what"] for found in report.waiting] == ["its deletion is not recorded as finished"]
    assert memory.holding(WORDS)

    report = memory.remove(mark, progress=progress)

    assert report.waiting == [] and report.counts["pages deleted"] == 1
    assert [found for found in memory.holding(WORDS) if not found.startswith("journal:")] == []


def test_a_folder_with_the_words_keeps_a_page_that_stays_and_not_one_that_goes(memory):
    folder = f"{INSIGHTS}/{WORDS}"
    stays, goes = f"{folder}/tide.md", f"{folder}/race.md"
    memory.put(stays, f"# Tide\n\nThe tide turns. {SENTENCE}\n")
    memory.put(goes, f"# Race\n\n{SENTENCE}\n")

    report = memory.remove(*memory.cuts(stays), memory.whole(goes))

    assert memory.text(stays) == "# Tide\n\nThe tide turns.\n"
    assert not memory.there(goes) and not memory.there(f"{INSIGHTS}/race.md")
    assert len(report.named(report.kept, "its folder holds the words")) == 1
    assert not any("holds" in place for place in report.as_dict()["kept"])  # Whole words, not only their letters.
    assert report.counts["pages deleted"] == 1


def test_a_page_with_part_pages_goes_with_them_and_its_name_changes_with_them(memory):
    goes, stays = f"{INSIGHTS}/{WORDS} race.md", f"{INSIGHTS}/{WORDS} log.md"
    for rel in (goes, stays):
        memory.put(rel, f"# Log\n\n{SENTENCE} The tide turns.\n")
        part = memory.root / extraction_parts.part_path(memory.root / rel, 2).relative_to(memory.root)
        part.parent.mkdir(parents=True)
        part.write_text("---\ntype: source\n---\n\nThe harbour is calm.\n")

    memory.remove(*memory.cuts(stays), memory.whole(goes))

    folder = extraction_parts.folder_for(memory.root / f"{INSIGHTS}/log.md")
    assert [path.read_text() for path in folder.iterdir()] == ["---\ntype: source\n---\n\nThe harbour is calm.\n"]
    left = [path for path in memory.root.rglob("*harbour*")]
    assert left == [] and [found for found in memory.holding(WORDS) if not found.startswith("journal:")] == []
    assert not [path for path in (memory.root / "Knowledge Base/_trash").rglob("*") if path.is_file()]


def test_the_creation_receipt_and_both_sides_of_the_slot_take_the_new_path(memory):
    rel = _page(memory, f"{WORDS} plan")
    identity = memory.identity(rel)
    before = relation_review.load_creation_receipt(memory.root, identity)

    memory.remove(*memory.cuts(rel))

    new = f"{INSIGHTS}/plan.md"
    after = relation_review.load_creation_receipt(memory.root, identity)
    assert after.page_path_at_review == new
    assert {**after.as_dict(), "page_path_at_review": rel} == before.as_dict()
    slot = relation_review.load_lifecycle_prepared(memory.root, identity)
    assert (slot.before_path, slot.after_path) == (new, new)


def test_a_list_item_and_a_heading_that_a_cut_empties_go_with_it(memory):
    rel = f"{INSIGHTS}/tide.md"
    memory.put(rel, f"# Tide\n\n- The tide turns.\n- {SENTENCE}\n- The moon pulls.\n\n## {SENTENCE}\n\nCalm.\n")
    text = memory.text(rel)
    item, heading = text.index(SENTENCE), text.rindex(SENTENCE)
    end = len(SENTENCE)

    memory.remove(
        pages.Cut(rel, SENTENCE, text[item - 6 : item], text[item + end : item + end + 5]),
        pages.Cut(rel, SENTENCE, text[heading - 4 : heading], text[heading + end : heading + end + 3]),
    )

    assert memory.text(rel) == "# Tide\n\n- The tide turns.\n- The moon pulls.\n\nCalm.\n"

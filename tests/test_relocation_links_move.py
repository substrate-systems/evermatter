"""A relocation's page and the links to it change in one step (D9 of relocate-pages-in-one-curation-call).

Each `move` step of a derived relocation calls the move leaf with its own link rewrite, checks the
pages it writes when it runs, and never a hash that it did not read itself. A save by another
session is read and kept, a step whose own check fails is `refused-kept` while the run goes on, and
a stop or a crash at any point of a step leaves every live link to a moved page resolving. The undo
is a move back. Pages are invented; each test names the failure it catches.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable
from pathlib import Path

import pytest
import test_curation_relocation as rehome
from granted_writer import grant_writer
from test_curation_relocate import (
    ARTICLES,
    INSIGHTS,
    REGISTRY,
    RESEARCH,
    _all_moves,
    _link,
    _maintain,
    _observed_note,
    _write,
    propose_relocation,
)

from evermatter import curation, move_file, relocation_step
from evermatter.cli_ops import OpError
from evermatter.governance.principal import owner_principal, request_scope
from evermatter.vault import parse_frontmatter


class _ProcessCut(BaseException):  # noqa: N818 - a process cut is not an error: nothing in the step may catch it
    """The process ends here: nothing after this point of the step runs."""


class _Barriers:
    """The curation fault barriers, with an action at the n-th time a named barrier is reached."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.actions: dict[tuple[str, int], Callable[[], None]] = {}
        self.counts: dict[str, int] = {}
        monkeypatch.setattr(curation, "_fault_barrier", self)

    def at(self, name: str, action: Callable[[], None], *, occurrence: int = 1) -> None:
        self.actions[(name, occurrence)] = action

    def cut(self, name: str, *, occurrence: int = 1) -> None:
        def stop() -> None:
            raise _ProcessCut(name)

        self.at(name, stop, occurrence=occurrence)

    def clear(self) -> None:
        self.actions.clear()

    def __call__(self, name: str) -> None:
        self.counts[name] = self.counts.get(name, 0) + 1
        action = self.actions.pop((name, self.counts[name]), None)
        if action is not None:
            action()


def _source(vault: Path, number: int, citers: list[str]) -> str:
    backrefs = "".join(f'\n  - "{_link(rel)}"' for rel in citers)
    return _write(
        vault,
        f"{ARTICLES}/2026-04-{number:02d}-buoy-log-{number:02d}.md",
        f"---\ntype: source\nsource_type: article\ncaptured: 2026-04-01\nproject: harbor\n"
        f"ingested_into:{backrefs}\n---\n\n# Source: Buoy log {number}\n\n"
        f"Readings logged on buoy day {number}.\n",
    )


def _note(vault: Path, number: int, sources: list[str] = ()) -> str:
    cited = "".join(f'\n  - "{_link(source)}"' for source in sources)
    return _write(
        vault,
        f"{RESEARCH}/Harbor/buoy-note-{number:02d}.md",
        f"---\nexomem_id: {uuid.uuid4()}\ntype: research-note\nstatus: active\nproject: harbor\n"
        f"created: 2026-04-02\nsources:{cited or ' []'}\n---\n\n# Buoy reading {number}\n\n"
        f"What buoy reading {number} found.\n",
    )


def _overview(vault: Path, pages: list[str], name: str = "Buoy overview") -> str:
    links = "\n".join(f"- {_link(rel)}" for rel in pages)
    return _write(
        vault,
        f"{INSIGHTS}/{name}.md",
        f"---\nexomem_id: {uuid.uuid4()}\ntype: insight\nstatus: active\ncreated: 2026-04-03\n"
        f"sources: []\n---\n\n# {name}\n\n{links}\n",
    )


def _buoy_vault(vault: Path, notes: int = 3) -> dict[str, object]:
    """`notes` research notes named apart from their titles, one Source that the first two cite
    and links to both, one Source for each other note, and an overview that links every note."""
    _write(
        vault,
        REGISTRY,
        "projects:\n  harbor:\n    folder: Harbor\n    category: product\n"
        "  lantern:\n    folder: Lantern\n    category: product\n",
    )
    pages = [f"{RESEARCH}/Harbor/buoy-note-{number:02d}.md" for number in range(1, notes + 1)]
    shared = _source(vault, 1, pages[:2])
    own = [_source(vault, number, [pages[number - 1]]) for number in range(3, notes + 1)]
    _note(vault, 1, [shared])
    _note(vault, 2, [shared])
    for number in range(3, notes + 1):
        _note(vault, number, [own[number - 3]])
    overview = _overview(vault, pages)
    return {"pages": pages, "shared": shared, "overview": overview}


def _broken(vault: Path, olds: list[str]) -> set[tuple[str, str]]:
    """Each (page, old path) where a page links a path that the run moved and that holds no page."""
    gone = [rel for rel in olds if not (vault / rel).exists()]
    stems = [rel.removeprefix("Knowledge Base/").removesuffix(".md") for rel in gone]
    found = set()
    for path in (vault / "Knowledge Base").rglob("*.md"):
        text = path.read_text(encoding="utf-8")
        for stem in stems:
            if any(f"[[{stem}{end}" in text for end in ("]]", "|", "#")):
                found.add((path.relative_to(vault).as_posix(), stem))
    return found


def _apply(vault: Path, proposed: dict[str, object]) -> dict[str, object]:
    return _maintain(
        vault,
        "apply",
        run_id=proposed["run_id"],
        plan_id=proposed["plan_id"],
        expected_plan_fingerprint=proposed["plan_fingerprint"],
        why="Approved relocation.",
    )


def _resume_to_the_end(vault: Path, proposed: dict[str, object], result: dict[str, object] | None = None) -> dict[str, object]:
    result = result or _maintain(vault, "resume", run_id=proposed["run_id"], plan_id=proposed["plan_id"])
    while result["phase"] == "executing":
        result = _maintain(vault, "resume", run_id=proposed["run_id"], plan_id=proposed["plan_id"])
    return result


def _undo_to_the_end(vault: Path, run_id: str) -> dict[str, object]:
    undo = _maintain(vault, "propose-compensation", run_id=run_id)
    undone = _maintain(
        vault,
        "apply-compensation",
        run_id=run_id,
        plan_id=undo["plan_id"],
        expected_plan_fingerprint=undo["plan_fingerprint"],
        why="Undo the relocation.",
    )
    while undone["phase"] not in {"compensated", "failed", "blocked", "partial", "compensation-partial"}:
        undone = _maintain(vault, "resume", run_id=run_id, plan_id=undo["plan_id"])
    return undone


def _append(vault: Path, rel: str, line: str) -> None:
    path = vault / rel
    path.write_text(path.read_text(encoding="utf-8") + f"\n{line}\n", encoding="utf-8")


def _landed(vault: Path, run_id: str) -> dict[str, str]:
    return {row["from"]: row["to"] for row in _all_moves(vault, run_id)}


def test_a_save_in_the_middle_of_a_batch_is_kept_and_every_link_resolves(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another session saves a linking page and a page that a later step moves, between two steps
    and inside a step, between its read and its commit.

    It catches the run-wide check that stopped the next step on a save to any page that a later
    step binds, a retry that writes over the save, and a stop that leaves a link broken.
    """
    built = _buoy_vault(vault)
    pages: list[str] = built["pages"]  # type: ignore[assignment]
    overview: str = built["overview"]  # type: ignore[assignment]
    proposed = propose_relocation(vault, pages=pages, to_project="lantern")
    barriers = _Barriers(monkeypatch)

    def between_steps() -> None:
        _append(vault, overview, "Saved between two steps.")
        _append(vault, pages[2], "Saved before its own move.")

    barriers.at("after-leaf-witness", between_steps)
    # The second move has read the overview and written its intent record; the save lands before
    # its commit, so its guard fails and the step reads that page again.
    barriers.at("move-after-intent", lambda: _append(vault, overview, "Saved inside a step."), occurrence=2)

    result = _resume_to_the_end(vault, proposed, _apply(vault, proposed))

    assert result["phase"] == "completed", result
    assert "refused_steps" not in result
    assert result["user_summary"].startswith("3 of 3 pages moved")
    landed = _landed(vault, proposed["run_id"])
    text = (vault / overview).read_text(encoding="utf-8")
    assert "Saved between two steps." in text and "Saved inside a step." in text
    assert all(_link(new) in text for new in landed.values())
    assert "Saved before its own move." in (vault / landed[pages[2]]).read_text(encoding="utf-8")
    assert _broken(vault, pages) == set()


@pytest.mark.parametrize("first_refused", [False, True])
def test_a_source_that_links_two_moved_pages_takes_each_moves_rewrite(
    vault: Path, first_refused: bool
) -> None:
    """One append-only Source links two pages that one relocation renames.

    It catches two moves that refuse each other through the Source's sealed bytes, and a refused
    first move whose link the second move's rewrite breaks or rewrites.
    """
    built = _buoy_vault(vault, notes=2)
    pages: list[str] = built["pages"]  # type: ignore[assignment]
    shared: str = built["shared"]  # type: ignore[assignment]
    proposed = propose_relocation(vault, pages=pages)
    landed = _landed(vault, proposed["run_id"])
    if first_refused:
        # Another session took the first page's new name after the approval.
        _write(vault, landed[pages[0]], "---\ntype: note\n---\n# Taken\n")

    result = _resume_to_the_end(vault, proposed, _apply(vault, proposed))

    assert result["phase"] == "completed", result
    links = parse_frontmatter((vault / shared).read_text(encoding="utf-8"))[0]["ingested_into"]
    if first_refused:
        assert result["user_summary"].startswith("1 of 2 pages moved, 1 refused")
        [row] = result["refused_steps"]["shown"]
        assert (row["path"], row["code"]) == (pages[0], "RELOCATE_DEST_EXISTS")
        assert (vault / pages[0]).exists()
        assert links == [_link(pages[0]), _link(landed[pages[1]])]
    else:
        assert result["user_summary"].startswith("2 of 2 pages moved")
        assert links == [_link(landed[pages[0]]), _link(landed[pages[1]])]
    assert _broken(vault, pages) == set()


def test_a_page_that_starts_linking_during_a_step_is_rewritten_with_it(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A page saved with a link to the moved page after the step read the inbound set.

    It catches a step that commits without the new linking page, which leaves its link dangling.
    """
    built = _buoy_vault(vault, notes=2)
    pages: list[str] = built["pages"]  # type: ignore[assignment]
    proposed = propose_relocation(vault, pages=pages[:1])
    barriers = _Barriers(monkeypatch)
    late: list[str] = []
    barriers.at(
        "move-after-intent",
        lambda: late.append(_overview(vault, pages[:1], name="Late overview")),
    )

    result = _resume_to_the_end(vault, proposed, _apply(vault, proposed))

    assert result["phase"] == "completed", result
    landed = _landed(vault, proposed["run_id"])
    assert _link(landed[pages[0]]) in (vault / late[0]).read_text(encoding="utf-8")
    assert _broken(vault, pages) == set()


def test_a_busy_vault_holds_a_step_pending_and_never_refuses_it(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A burst of busy stops at a step's commit, more than the guard's retries.

    It catches a busy vault counted against the step, which refused a move only because other
    writers were saving, and a pending step that the run passes by.
    """
    built = _buoy_vault(vault, notes=2)
    pages: list[str] = built["pages"]  # type: ignore[assignment]
    proposed = propose_relocation(vault, pages=pages[:1])
    busy = relocation_step.GUARD_RETRIES + 3
    real = move_file.move_file

    def held_elsewhere(*arguments: object, **keywords: object) -> object:
        nonlocal busy
        if not keywords.get("validate_only") and busy > 0:
            busy -= 1
            raise OpError("MUTATION_BUSY", "another writer holds the vault; retry this call")
        return real(*arguments, **keywords)

    monkeypatch.setattr(move_file, "move_file", held_elsewhere)

    stops = 0
    call: Callable[[], dict[str, object]] = lambda: _apply(vault, proposed)  # noqa: E731
    while True:
        try:
            result = call()
        except OpError as error:
            # A busy vault answers retryable, and the same run goes on with `resume`.
            assert error.code == "MUTATION_BUSY"
            result = {"phase": "executing"}
        if result["phase"] != "executing":
            break
        stops += 1
        assert stops < 20
        call = lambda: _maintain(vault, "resume", run_id=proposed["run_id"], plan_id=proposed["plan_id"])  # noqa: E731

    assert stops >= relocation_step.GUARD_RETRIES + 3
    assert result["phase"] == "completed", result
    assert "refused_steps" not in result
    assert result["user_summary"].startswith("1 of 1 pages moved")
    assert _broken(vault, pages) == set()


def test_a_cause_that_still_holds_after_the_pending_limit_refuses_the_step_and_the_run_goes_on(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A move whose commit meets a disk fault that does not clear.

    It catches a timing or I/O shortfall recorded as a refusal at once, and a run that loops on a
    cause that never clears instead of refusing that step and moving the other pages.
    """
    built = _buoy_vault(vault, notes=2)
    pages: list[str] = built["pages"]  # type: ignore[assignment]
    proposed = propose_relocation(vault, pages=pages)
    real = move_file.move_file

    def faulty_disk(*arguments: object, **keywords: object) -> object:
        if not keywords.get("validate_only") and keywords.get("old_path") == pages[0]:
            raise OSError("the disk did not answer")
        return real(*arguments, **keywords)

    monkeypatch.setattr(move_file, "move_file", faulty_disk)

    held = _apply(vault, proposed)
    assert held["phase"] == "executing", held
    assert held["retry_after"] > 0
    assert "refused_steps" not in held
    held = _maintain(vault, "resume", run_id=proposed["run_id"], plan_id=proposed["plan_id"])
    assert held["phase"] == "executing" and "refused_steps" not in held, held
    assert (vault / pages[0]).exists()

    # The clock moves on: the same cause still holds the step 15 minutes after it first stopped.
    since = curation._pending_since
    monkeypatch.setattr(
        curation,
        "_pending_since",
        lambda state, step_id: None
        if (found := since(state, step_id)) is None
        else (found[0] + relocation_step.PENDING_LIMIT_SECONDS, found[1]),
    )
    result = _resume_to_the_end(vault, proposed)

    assert result["phase"] == "completed", result
    assert result["user_summary"].startswith("1 of 2 pages moved, 1 refused")
    [row] = result["refused_steps"]["shown"]
    assert row["path"] == pages[0]
    assert "15 minutes" in row["reason"]
    assert (vault / pages[0]).exists()
    assert not (vault / pages[1]).exists()
    assert _broken(vault, pages) == set()


def test_a_page_saved_at_every_read_refuses_its_move_after_the_retries_and_keeps_each_save(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another session saves a linking page between every read of a move step and its commit.

    It catches a step that rereads without bound, and one that ends by writing over a save it did
    not read.
    """
    built = _buoy_vault(vault, notes=2)
    pages: list[str] = built["pages"]  # type: ignore[assignment]
    overview: str = built["overview"]  # type: ignore[assignment]
    proposed = propose_relocation(vault, pages=pages)
    barriers = _Barriers(monkeypatch)
    reads = relocation_step.GUARD_RETRIES + 1
    for attempt in range(1, reads + 1):
        barriers.at(
            "move-after-intent",
            lambda attempt=attempt: _append(vault, overview, f"Save {attempt} inside the step."),
            occurrence=attempt,
        )

    result = _resume_to_the_end(vault, proposed, _apply(vault, proposed))

    assert result["phase"] == "completed", result
    assert result["user_summary"].startswith("1 of 2 pages moved, 1 refused")
    [row] = result["refused_steps"]["shown"]
    assert (row["path"], row["code"]) == (pages[0], "RELOCATE_GUARD_FAILED")
    text = (vault / overview).read_text(encoding="utf-8")
    assert all(f"Save {attempt} inside the step." in text for attempt in range(1, reads + 1))
    assert (vault / pages[0]).exists() and _link(pages[0]) in text
    assert _link(_landed(vault, proposed["run_id"])[pages[1]]) in text
    assert _broken(vault, pages) == set()


def test_a_link_to_an_old_path_saved_after_its_move_is_reported_when_the_run_ends(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An outside editor saves a page that links a moved page by its old path, after that move.

    No step of the run writes that page, so its link stays broken. It catches a run that answers
    as complete with no word of it.
    """
    built = _buoy_vault(vault, notes=2)
    pages: list[str] = built["pages"]  # type: ignore[assignment]
    proposed = propose_relocation(vault, pages=pages)
    barriers = _Barriers(monkeypatch)
    stale: list[str] = []
    barriers.at(
        "after-terminal-receipt",
        lambda: stale.append(_overview(vault, pages[:1], name="Stale digest")),
    )

    result = _resume_to_the_end(vault, proposed, _apply(vault, proposed))

    assert result["phase"] == "completed", result
    assert result["user_summary"].startswith(
        "2 of 2 pages moved. 1 page still links an old path; see residual_links"
    )
    assert result["residual_links"]["shown"] == [{"path": stale[0], "links": pages[0]}]


def _cut_batch_after_one_page(monkeypatch: pytest.MonkeyPatch, page: str) -> None:
    """The leaf's link batch lands `page` and the process ends before the rest of the batch."""

    def half_a_batch(writes, **_keywords):  # noqa: ANN001, ANN202 - the leaf's own batch signature
        for write in writes:
            if write.path.as_posix().endswith(page):
                write.path.write_text(write.content, encoding="utf-8")
                raise _ProcessCut("mid-batch")
        raise AssertionError(f"the batch did not write {page}")

    monkeypatch.setattr(move_file, "batch_atomic_write", half_a_batch)


@pytest.mark.parametrize("cut", ["move-after-intent", "move-after-rename", "mid-batch"])
def test_a_kill_inside_a_move_step_resumes_to_no_broken_link(
    vault: Path, monkeypatch: pytest.MonkeyPatch, cut: str
) -> None:
    """A file-mode process that ends between the intent record and the commit, after the rename,
    or after one page of the link batch.

    It catches a crash after the rename that leaves links dangling until an undo, a resume that
    rewrites a link twice or not at all, and a step that stays blocked as unprovable.
    """
    built = _buoy_vault(vault, notes=2)
    pages: list[str] = built["pages"]  # type: ignore[assignment]
    overview: str = built["overview"]  # type: ignore[assignment]
    shared: str = built["shared"]  # type: ignore[assignment]
    proposed = propose_relocation(vault, pages=pages[:1])
    landed = _landed(vault, proposed["run_id"])
    barriers = _Barriers(monkeypatch)
    with monkeypatch.context() as cutting:
        if cut == "mid-batch":
            _cut_batch_after_one_page(cutting, overview)
        else:
            barriers.cut(cut)
        with pytest.raises(_ProcessCut):
            _apply(vault, proposed)
    barriers.clear()

    result = _resume_to_the_end(vault, proposed)

    assert result["phase"] == "completed", result
    assert result["user_summary"].startswith("1 of 1 pages moved")
    assert not (vault / pages[0]).exists()
    moved = (vault / landed[pages[0]]).read_text(encoding="utf-8")
    assert [entry["path"] for entry in parse_frontmatter(moved)[0]["moved_from"]] == [pages[0]]
    assert (vault / overview).read_text(encoding="utf-8").count(_link(landed[pages[0]])) == 1
    sources = parse_frontmatter((vault / shared).read_text(encoding="utf-8"))[0]["ingested_into"]
    assert sources == [_link(landed[pages[0]]), _link(pages[1])]
    assert _broken(vault, pages) == set()


def test_a_file_mode_resume_after_the_rename_keeps_a_save_and_a_page_a_viewer_created(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """After a crash past the rename, another session saves a linking page and a viewer creates a
    page at the old path from the dangling link, before the run resumes.

    It catches a resume that writes the linking page's planned bytes over the save, one that takes
    the viewer's page for the unmoved page and voids the step, and one that rewrites that page.
    """
    built = _buoy_vault(vault, notes=2)
    pages: list[str] = built["pages"]  # type: ignore[assignment]
    overview: str = built["overview"]  # type: ignore[assignment]
    proposed = propose_relocation(vault, pages=pages[:1])
    landed = _landed(vault, proposed["run_id"])
    barriers = _Barriers(monkeypatch)
    barriers.cut("move-after-rename")
    with pytest.raises(_ProcessCut):
        _apply(vault, proposed)
    barriers.clear()
    _append(vault, overview, "Saved while the step was cut.")
    viewer = "---\ntype: note\n---\n# Buoy note 01\n\nCreated from a link.\n"
    _write(vault, pages[0], viewer)

    result = _resume_to_the_end(vault, proposed)

    assert result["phase"] == "completed", result
    text = (vault / overview).read_text(encoding="utf-8")
    assert "Saved while the step was cut." in text
    assert _link(landed[pages[0]]) in text and _link(pages[0]) not in text
    assert (vault / pages[0]).read_text(encoding="utf-8") == viewer
    moved = parse_frontmatter((vault / landed[pages[0]]).read_text(encoding="utf-8"))[0]
    assert [entry["path"] for entry in moved["moved_from"]] == [pages[0]]


def test_a_resume_after_a_crash_before_the_commit_refuses_a_taken_destination_and_writes_no_link(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A crash between the intent record and the commit, then another session creates a page at the
    move's new path.

    It catches a resume that reads the page at the new path as the landed move and rewrites every
    link to it, and one that stops the run instead of refusing that move alone.
    """
    built = _buoy_vault(vault, notes=2)
    pages: list[str] = built["pages"]  # type: ignore[assignment]
    overview: str = built["overview"]  # type: ignore[assignment]
    proposed = propose_relocation(vault, pages=pages[:1])
    landed = _landed(vault, proposed["run_id"])
    before = (vault / overview).read_bytes()
    barriers = _Barriers(monkeypatch)
    barriers.cut("move-after-intent")
    with pytest.raises(_ProcessCut):
        _apply(vault, proposed)
    barriers.clear()
    taken = "---\ntype: note\n---\n# Taken\n\nAnother session's page.\n"
    _write(vault, landed[pages[0]], taken)

    result = _resume_to_the_end(vault, proposed)

    assert result["phase"] == "completed", result
    assert result["user_summary"].startswith("0 of 1 pages moved, 1 refused")
    [row] = result["refused_steps"]["shown"]
    assert row["code"] == "RELOCATE_DEST_EXISTS"
    assert (vault / overview).read_bytes() == before
    assert (vault / landed[pages[0]]).read_text(encoding="utf-8") == taken
    assert (vault / pages[0]).exists()


@pytest.mark.parametrize("barrier", ["after-leaf-witness", "after-terminal-receipt"])
def test_a_stop_after_every_step_kind_leaves_every_link_resolving(
    vault: Path, monkeypatch: pytest.MonkeyPatch, barrier: str
) -> None:
    """A project relocation of notes and an entity, cut after every step, whether its witness or its
    receipt is the last thing it wrote: moves, an in-place correction and Source edits.

    It catches a stop that leaves a link to a moved page broken until the run ends, which the
    closing link-rewrite steps did, and a step that cannot go on from its own stop.
    """
    built = _buoy_vault(vault, notes=2)
    pages: list[str] = built["pages"]  # type: ignore[assignment]
    entity = _write(
        vault,
        "Knowledge Base/Entities/Concepts/Buoy Chain.md",
        f"---\nexomem_id: {uuid.uuid4()}\ntype: entity\nentity_type: concept\nstatus: active\n"
        "project: harbor\ncreated: 2026-04-02\nsources: []\n---\n\n# Buoy Chain\n\nSee "
        f"{_link(pages[0])}.\n",
    )
    proposed = propose_relocation(vault, pages=[*pages, entity], to_project="lantern")
    plan = curation.CurationStore(vault).load_plan(proposed["run_id"])
    prefixes = [str(step["step_id"]).split("-")[0] for step in plan["steps"]]
    assert {"move", "edit", "source"} <= set(prefixes), prefixes
    barriers = _Barriers(monkeypatch)
    call: Callable[[], dict[str, object]] = lambda: _apply(vault, proposed)  # noqa: E731
    cuts = 0
    while True:
        barriers.clear()
        barriers.cut(barrier, occurrence=barriers.counts.get(barrier, 0) + 1)
        try:
            result = call()
        except _ProcessCut:
            cuts += 1
            assert cuts <= len(plan["steps"])
            assert _broken(vault, pages) == set(), f"the stop after step {cuts} broke a link"
            call = lambda: _maintain(vault, "resume", run_id=proposed["run_id"], plan_id=proposed["plan_id"])  # noqa: E731
            continue
        if result["phase"] != "executing":
            break
    barriers.clear()

    assert cuts == len(plan["steps"])
    assert result["phase"] == "completed", result
    assert result["user_summary"].startswith("2 of 2 pages moved.")
    entity_fields = parse_frontmatter((vault / entity).read_text(encoding="utf-8"))[0]
    assert entity_fields["project"] == "lantern"
    assert _broken(vault, pages) == set()


def test_the_undo_moves_each_page_back_beside_later_saves(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """After a relocation: an edit to a moved page, a new page that links the new path, a line
    inserted above a rewritten link, a Source that gained a key, and a save while the undo runs.

    It catches an undo that refuses on any save after the move (it bound live hashes), one that
    replays line deltas and leaves the new page's link dangling, one that writes over a save, and
    a field correction undone over a field that someone changed.
    """
    built = _buoy_vault(vault, notes=2)
    pages: list[str] = built["pages"]  # type: ignore[assignment]
    overview: str = built["overview"]  # type: ignore[assignment]
    shared: str = built["shared"]  # type: ignore[assignment]
    proposed = propose_relocation(vault, pages=pages, to_project="lantern")
    assert _resume_to_the_end(vault, proposed, _apply(vault, proposed))["phase"] == "completed"
    landed = _landed(vault, proposed["run_id"])

    _append(vault, landed[pages[0]], "Edited after its move.")
    later = _overview(vault, [landed[pages[1]]], name="Later overview")
    path = vault / overview
    path.write_text(
        path.read_text(encoding="utf-8").replace("\n- ", "\n- An inserted line.\n- ", 1), encoding="utf-8"
    )
    source = vault / shared
    source.write_text(
        source.read_text(encoding="utf-8").replace("---\n\n# Source", "tags: [buoy]\n---\n\n# Source", 1),
        encoding="utf-8",
    )
    barriers = _Barriers(monkeypatch)
    barriers.at("move-after-intent", lambda: _append(vault, overview, "Saved during the undo."), occurrence=2)

    undone = _undo_to_the_end(vault, proposed["run_id"])

    assert undone["phase"] == "compensated", undone
    assert undone["user_summary"].startswith("2 of 2 pages moved back.")
    assert "refused_steps" not in undone
    assert _broken(vault, list(landed.values())) == set()
    moved_back = (vault / pages[0]).read_text(encoding="utf-8")
    fields = parse_frontmatter(moved_back)[0]
    assert "Edited after its move." in moved_back
    assert "moved_from" not in fields and fields["project"] == "harbor"
    assert _link(pages[1]) in (vault / later).read_text(encoding="utf-8")
    text = path.read_text(encoding="utf-8")
    assert "An inserted line." in text and "Saved during the undo." in text
    assert all(_link(rel) in text for rel in pages)
    held = source.read_text(encoding="utf-8")
    source_fields = parse_frontmatter(held)[0]
    assert source_fields["tags"] == ["buoy"] and source_fields["project"] == "harbor"
    assert source_fields["ingested_into"] == [_link(pages[0]), _link(pages[1])]


def test_an_undo_refuses_only_the_move_whose_append_only_page_started_linking_its_new_path(
    vault: Path,
) -> None:
    """A Source written after the move links one moved page by its new path.

    It catches an undo that rewrites an append-only page that its approval never covered, and an
    undo that stops at that move instead of moving the other pages back.
    """
    built = _buoy_vault(vault, notes=2)
    pages: list[str] = built["pages"]  # type: ignore[assignment]
    proposed = propose_relocation(vault, pages=pages)
    assert _resume_to_the_end(vault, proposed, _apply(vault, proposed))["phase"] == "completed"
    landed = _landed(vault, proposed["run_id"])
    late = _source(vault, 9, [landed[pages[0]]])
    before = (vault / late).read_bytes()

    undone = _undo_to_the_end(vault, proposed["run_id"])

    assert undone["phase"] == "compensated", undone
    assert undone["user_summary"].startswith("1 of 2 pages moved back, 1 refused")
    [row] = undone["refused_steps"]["shown"]
    assert row["path"] == landed[pages[0]] and late in row["reason"]
    assert (vault / late).read_bytes() == before
    assert (vault / landed[pages[0]]).exists() and (vault / pages[1]).exists()
    assert _broken(vault, [*pages, *landed.values()]) == set()


def test_an_undo_of_a_field_someone_changed_is_refused_and_the_rest_is_undone(vault: Path) -> None:
    """A Source's project field changed after the relocation corrected it.

    It catches an undo that writes the field's old value over the other session's value.
    """
    built = _buoy_vault(vault, notes=2)
    pages: list[str] = built["pages"]  # type: ignore[assignment]
    shared: str = built["shared"]  # type: ignore[assignment]
    proposed = propose_relocation(vault, pages=pages, to_project="lantern")
    assert _resume_to_the_end(vault, proposed, _apply(vault, proposed))["phase"] == "completed"
    source = vault / shared
    assert parse_frontmatter(source.read_text(encoding="utf-8"))[0]["project"] == "lantern"
    source.write_text(
        source.read_text(encoding="utf-8").replace("project: lantern", "project: lantern-two", 1),
        encoding="utf-8",
    )

    undone = _undo_to_the_end(vault, proposed["run_id"])

    assert undone["phase"] == "compensated", undone
    assert "1 field correction refused" in undone["user_summary"]
    [row] = undone["refused_steps"]["shown"]
    assert row["path"] == shared
    assert parse_frontmatter(source.read_text(encoding="utf-8"))[0]["project"] == "lantern-two"
    assert all((vault / rel).exists() for rel in pages)


def _earlier_shape_run(vault: Path) -> tuple[dict[str, object], tuple[str, ...]]:
    """A relocation sealed in the shape before its moves rewrote their own links: two moves and the
    closing link-rewrite step, with a note and a Source that link the moved pages."""
    for rel in rehome.NOTES[:2]:
        rehome._with_identity(vault, rel)
    rehome._append(vault, rehome.NOTES[2], f"Fused with {rehome._link(rehome.NOTES[0])}.")
    rehome._append(vault, rehome.SOURCE, f"See {rehome._link(rehome.NOTES[1])} for tuning.")
    plan = {
        "version": 1,
        "title": "Rehome",
        "steps": [rehome._move_step(rehome.NOTES[0]), rehome._move_step(rehome.NOTES[1]), rehome.REPOINT],
    }
    sealed = curation.seal_proposal(vault, curation.prepare_proposal(vault, plan, derived_by="relocate"))
    return sealed, (*rehome.NOTES, rehome.SOURCE)


def _approve(vault: Path, proposed: dict[str, object]) -> dict[str, object]:
    return curation.apply(
        vault,
        run_id=proposed["run_id"],
        plan_id=proposed["plan_id"],
        expected_plan_fingerprint=proposed["plan_fingerprint"],
        why="Approved relocation.",
    )


def test_a_relocation_plan_of_the_earlier_shape_is_refused_at_apply_and_writes_nothing(vault: Path) -> None:
    """A relocation plan sealed before moves rewrote their own links, applied after the upgrade.

    It catches an apply that starts a plan whose links wait for its closing step, which a stop
    between two steps leaves broken.
    """
    proposed, pages = _earlier_shape_run(vault)
    before = {rel: rehome._hash(vault, rel) for rel in pages}

    with pytest.raises(curation.CurationError) as refused:
        _approve(vault, proposed)

    assert refused.value.code == "CURATION_PLAN_SHAPE_RETIRED"
    assert "propose the relocation again" in refused.value.reason
    assert {rel: rehome._hash(vault, rel) for rel in pages} == before


def test_a_run_applied_before_the_new_shape_resumes_and_is_undone_under_its_old_rules(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A relocation of the earlier shape that was applied, and stopped after its first move, before
    the upgrade.

    It catches an upgrade that strands an applied run: a resume or an undo refused for its shape.
    """
    proposed, pages = _earlier_shape_run(vault)
    before = {rel: rehome._hash(vault, rel) for rel in pages}
    with monkeypatch.context() as before_the_upgrade:
        before_the_upgrade.setattr(curation, "_require_current_shape", lambda plan: None)
        _Barriers(before_the_upgrade).cut("after-terminal-receipt")
        with pytest.raises(_ProcessCut):
            _approve(vault, proposed)
    assert (vault / rehome._moved(rehome.NOTES[0])).exists() and (vault / rehome.NOTES[1]).exists()

    assert rehome._run_resume(vault, proposed)["phase"] == "completed"
    assert rehome._link(rehome._moved(rehome.NOTES[1])) in (vault / rehome.SOURCE).read_text(encoding="utf-8")
    assert rehome._link(rehome._moved(rehome.NOTES[0])) in (vault / rehome.NOTES[2]).read_text(encoding="utf-8")

    assert rehome._compensate(vault, proposed["run_id"])["phase"] == "compensated"
    assert {rel: rehome._hash(vault, rel) for rel in pages} == before


def test_a_caller_under_another_connector_ceiling_can_neither_apply_nor_resume_the_relocation(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A relocation proposed by the owner, applied and resumed by a client whose connector withholds
    a page.

    Each step checks at step time what its caller may write, so the caller must see what the
    proposer saw. It catches a run that a narrower caller goes on with: its steps would check a
    different set of pages than the plan was approved for.
    """
    built = _buoy_vault(vault, notes=2)
    pages: list[str] = built["pages"]  # type: ignore[assignment]
    withheld_scope = "01ARZ3NDEKTSV4RRFFQ69G5GW7"
    _write(
        vault,
        "Knowledge Base/_Governance/scopes/withheld.yaml",
        f"governance_version: 1\nid: {withheld_scope}\nname: Withheld\n"
        'paths: ["Notes/Insights/**"]\n',
    )
    client = grant_writer(
        vault,
        tmp_path,
        monkeypatch,
        writable_paths=["Notes/Research/**", "Sources/**"],
        capture_paths=[f"{RESEARCH}/Harbor/Inbox"],
        protected=[withheld_scope],
    )("owner")
    owner = owner_principal(surface="mcp")
    with request_scope(owner):
        proposed = propose_relocation(vault, pages=pages, to_project="lantern")
    before = {rel: (vault / rel).read_bytes() for rel in (*pages, built["shared"], built["overview"])}

    with request_scope(client), pytest.raises(curation.CurationError) as refused:
        _approve(vault, proposed)
    assert refused.value.code == "CURATION_CEILING_CHANGED"
    assert "propose it again here" in refused.value.reason
    assert {rel: (vault / rel).read_bytes() for rel in before} == before

    barriers = _Barriers(monkeypatch)
    barriers.cut("after-terminal-receipt")
    with request_scope(owner), pytest.raises(_ProcessCut):
        _approve(vault, proposed)
    barriers.clear()
    with request_scope(client), pytest.raises(curation.CurationError) as held:
        curation.resume(vault, run_id=proposed["run_id"], plan_id=proposed["plan_id"])
    assert held.value.code == "CURATION_CEILING_CHANGED"

    with request_scope(owner):
        assert _resume_to_the_end(vault, proposed)["phase"] == "completed"
    assert _broken(vault, pages) == set()


@pytest.mark.parametrize("damage", ["not-text", "link"])
def test_a_page_elsewhere_that_the_census_cannot_read_pauses_the_run_until_it_is_repaired(
    vault: Path, monkeypatch: pytest.MonkeyPatch, damage: str
) -> None:
    """A page that no step touches becomes bytes that are not UTF-8 text, or a filesystem link,
    in the middle of a run.

    The move leaf reads every page of the vault before it writes, so it refuses every move while
    that page stays as it is. It catches a run that refuses its moves for a page they never touch,
    one that counts the pause toward the limit that refuses a held step, and a resume after the
    repair that still answers the step as refused instead of moving the page.
    """
    built = _buoy_vault(vault, notes=2)
    pages: list[str] = built["pages"]  # type: ignore[assignment]
    proposed = propose_relocation(vault, pages=pages)
    elsewhere = f"{INSIGHTS}/Tide chart.md"
    _write(
        vault,
        elsewhere,
        f"---\nexomem_id: {uuid.uuid4()}\ntype: insight\nstatus: active\ncreated: 2026-04-03\n"
        "sources: []\n---\n\n# Tide chart\n\nHigh water at noon.\n",
    )
    repaired = (vault / elsewhere).read_bytes()
    if damage == "not-text":
        (vault / elsewhere).write_bytes(repaired.replace(b"High water", b"High \xff\xfe water"))
        cause = "it is not UTF-8 text."
    else:
        (vault / "tide-chart-elsewhere.md").write_bytes(repaired)
        (vault / elsewhere).unlink()
        (vault / elsewhere).symlink_to(vault / "tide-chart-elsewhere.md")
        cause = "it is a filesystem link, not a plain file or folder."

    paused = _apply(vault, proposed)

    assert paused["phase"] == "executing" and paused["next_action"] == "resume", paused
    assert "refused_steps" not in paused
    summary = str(paused["user_summary"])
    assert summary.startswith(f"Repair {elsewhere}: {cause}"), summary
    assert "resume goes on after the repair; 0 of 2 pages moved so far" in summary
    assert (vault / pages[0]).exists() and (vault / pages[1]).exists()

    # A pause waits for the repair: it never turns into a refusal, however long it lasts.
    since = curation._pending_since
    monkeypatch.setattr(
        curation,
        "_pending_since",
        lambda state, step_id: None
        if (found := since(state, step_id)) is None
        else (found[0] + relocation_step.PENDING_LIMIT_SECONDS, found[1]),
    )
    still = _maintain(vault, "resume", run_id=proposed["run_id"], plan_id=proposed["plan_id"])
    assert still["phase"] == "executing" and "refused_steps" not in still, still
    assert str(still["user_summary"]).startswith(f"Repair {elsewhere}: {cause}")

    (vault / elsewhere).unlink()
    (vault / elsewhere).write_bytes(repaired)
    result = _resume_to_the_end(vault, proposed)

    assert result["phase"] == "completed", result
    assert result["user_summary"].startswith("2 of 2 pages moved.")
    assert "refused_steps" not in result
    assert not (vault / pages[0]).exists() and not (vault / pages[1]).exists()
    assert _broken(vault, pages) == set()


def test_an_unreadable_page_that_links_a_moved_page_refuses_that_move_and_the_next_waits(
    vault: Path,
) -> None:
    """A page that links the first moved page is saved as bytes that are not UTF-8 text.

    The first move would write that page, so the move is refused and nothing of it is written.
    The next move never touches that page, yet the vault refuses every write while it stays as it
    is, so the run waits for its repair. It catches a move that commits beside a linking page it
    could not rewrite, and a run that refuses the second move for a page it never touches.
    """
    built = _buoy_vault(vault, notes=2)
    pages: list[str] = built["pages"]  # type: ignore[assignment]
    linking = _overview(vault, pages[:1], name="Buoy digest")
    proposed = propose_relocation(vault, pages=pages)
    repaired = (vault / linking).read_bytes()
    (vault / linking).write_bytes(repaired.replace(b"# Buoy digest", b"# Buoy \xff digest"))

    paused = _apply(vault, proposed)

    assert paused["phase"] == "executing", paused
    [row] = paused["refused_steps"]["shown"]
    assert (row["path"], row["code"]) == (pages[0], "RELOCATE_LINKER_UNREADABLE")
    assert linking in row["reason"] and "not UTF-8 text" in row["reason"]
    assert str(paused["user_summary"]).startswith(f"Repair {linking}: it is not UTF-8 text.")
    assert (vault / pages[0]).exists() and (vault / pages[1]).exists()

    (vault / linking).write_bytes(repaired)
    result = _resume_to_the_end(vault, proposed)

    assert result["phase"] == "completed", result
    assert result["user_summary"].startswith("1 of 2 pages moved, 1 refused.")
    assert (vault / pages[0]).exists() and not (vault / pages[1]).exists()
    assert _broken(vault, pages) == set()


@pytest.mark.parametrize(
    ("written", "stop"),
    [
        ('project: "harbor"\n', None),
        ("project:\n  - harbor\n", None),
        ("project:\n  - harbor\n", "after-leaf-witness"),
    ],
    ids=["quoted", "block-list", "block-list-stopped-before-its-receipt"],
)
def test_the_undo_of_a_field_correction_puts_back_the_fields_own_text(
    vault: Path, monkeypatch: pytest.MonkeyPatch, written: str, stop: str | None
) -> None:
    """A Source whose project field is written in a style of its own: quoted, or a block list.
    In one case the process stops after the correction commits and before its receipt.

    It catches an undo that writes the field's old value back in the writer's own style, which
    changes the page's bytes although no one changed the field, and a receipt that a resume
    writes without the field's text.
    """
    built = _buoy_vault(vault, notes=2)
    pages: list[str] = built["pages"]  # type: ignore[assignment]
    shared: str = built["shared"]  # type: ignore[assignment]
    source = vault / shared
    source.write_text(
        source.read_text(encoding="utf-8").replace("project: harbor\n", written, 1), encoding="utf-8"
    )
    before = source.read_bytes()
    proposed = propose_relocation(vault, pages=pages, to_project="lantern")
    if stop is None:
        applied = _resume_to_the_end(vault, proposed, _apply(vault, proposed))
    else:
        # The two moves, then the Source's correction: the third step's witness.
        barriers = _Barriers(monkeypatch)
        barriers.cut(stop, occurrence=3)
        with pytest.raises(_ProcessCut):
            _approve(vault, proposed)
        barriers.clear()
        applied = _resume_to_the_end(vault, proposed)
    assert applied["phase"] == "completed", applied
    assert written not in source.read_text(encoding="utf-8")
    receipts = curation.CurationStore(vault).reconstruct(str(proposed["run_id"]))["receipts"]
    [kept] = [
        receipt["effect"]["field"]["before"]
        for receipt in receipts
        if receipt.get("outcome") in curation.COMMITTED_OUTCOMES
        and receipt["effect"].get("path") == shared
    ]
    assert kept["text"] == written.removesuffix("\n")

    undone = _undo_to_the_end(vault, proposed["run_id"])

    assert undone["phase"] == "compensated", undone
    assert source.read_bytes() == before


def test_a_pause_for_a_page_the_caller_cannot_see_never_names_it(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A client whose connector withholds one insight relocates a note, and the withheld page
    becomes bytes that are not UTF-8 text before it applies.

    It catches a pause whose reply, diagnostics included, names a page the caller cannot see.
    """
    inbox = f"{RESEARCH}/Harbor/Inbox"
    page = _write(vault, f"{inbox}/harbor-plan.md", _observed_note("Harbor Plan", "The plan."))
    hidden = f"{INSIGHTS}/Tide chart.md"
    _write(
        vault,
        hidden,
        f"---\nexomem_id: {uuid.uuid4()}\ntype: insight\nstatus: active\ncreated: 2026-04-03\n"
        "sources: []\n---\n\n# Tide chart\n\nHigh water at noon.\n",
    )
    withheld_scope = "01ARZ3NDEKTSV4RRFFQ69G5GW8"
    _write(
        vault,
        "Knowledge Base/_Governance/scopes/withheld.yaml",
        f"governance_version: 1\nid: {withheld_scope}\nname: Withheld\n"
        'paths: ["Notes/Insights/Tide chart.md"]\n',
    )
    client = grant_writer(
        vault,
        tmp_path,
        monkeypatch,
        writable_paths=["Notes/Research/Harbor/**"],
        capture_paths=[inbox],
        protected=[withheld_scope],
    )("owner")
    with request_scope(client):
        proposed = propose_relocation(vault, pages=[page])
    assert proposed["sealed"] is True, proposed
    repaired = (vault / hidden).read_bytes()
    (vault / hidden).write_bytes(repaired.replace(b"High water", b"High \xff water"))

    with request_scope(client):
        paused = _approve(vault, proposed)

    assert paused["phase"] == "executing", paused
    assert str(paused["user_summary"]).startswith("Repair a page that this connection cannot see")
    assert "Tide chart" not in json.dumps(paused, default=str)
    assert (vault / page).exists()

    (vault / hidden).write_bytes(repaired)
    with request_scope(client):
        result = curation.resume(vault, run_id=proposed["run_id"], plan_id=proposed["plan_id"])
        while result["phase"] == "executing":
            result = curation.resume(vault, run_id=proposed["run_id"], plan_id=proposed["plan_id"])
    assert result["phase"] == "completed", result
    assert not (vault / page).exists()

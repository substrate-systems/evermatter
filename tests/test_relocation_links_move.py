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
from collections.abc import Callable, Iterator
from contextlib import contextmanager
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


def _undo_plans(vault: Path, run_id: str) -> list[str]:
    """The sealed text of every undo plan proposed for a run."""
    base = curation.CurationStore(vault).compensation_root(run_id)
    plans = [
        curation.CompensationStore(vault, run_id, entry.name).plan_path(run_id)
        for entry in sorted(base.iterdir())
        if entry.is_dir()
    ]
    assert plans, "no undo plan was sealed"
    return [plan.read_text(encoding="utf-8") for plan in plans]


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
    or after one page of the link batch; `status` is read before the run resumes.

    It catches a crash after the rename that leaves links dangling until an undo, a resume that
    rewrites a link twice or not at all, a step that stays blocked as unprovable, and a `status`
    that reports as blocked a step that `resume` finishes.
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

    status = _maintain(vault, "status", run_id=proposed["run_id"])
    assert status["phase"] != "blocked" and status["next_action"] == "resume", status
    assert status.get("error_code") is None, status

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
    assert refused.value.code == "CURATION_RUN_OTHER_VIEW"
    assert "propose the relocation again from this connection" in refused.value.reason
    assert {rel: (vault / rel).read_bytes() for rel in before} == before

    barriers = _Barriers(monkeypatch)
    barriers.cut("after-terminal-receipt")
    with request_scope(owner), pytest.raises(_ProcessCut):
        _approve(vault, proposed)
    barriers.clear()
    with request_scope(client), pytest.raises(curation.CurationError) as held:
        curation.resume(vault, run_id=proposed["run_id"], plan_id=proposed["plan_id"])
    assert held.value.code == "CURATION_RUN_OTHER_VIEW"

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


def test_an_unreadable_page_that_links_a_moved_page_pauses_the_run_until_it_is_repaired(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A page that links the first moved page is saved as bytes that are not UTF-8 text.

    The first move would write that page, so it writes nothing yet; the vault refuses every write
    while that page stays as it is, so refusing the move would buy nothing, and the run pauses
    for the repair instead. It catches a move that commits beside a linking page it could not
    rewrite, a move refused for a page that a repair makes readable again, and a pause counted
    toward the limit that refuses a held step.
    """
    built = _buoy_vault(vault, notes=2)
    pages: list[str] = built["pages"]  # type: ignore[assignment]
    linking = _overview(vault, pages[:1], name="Buoy digest")
    proposed = propose_relocation(vault, pages=pages)
    repaired = (vault / linking).read_bytes()
    (vault / linking).write_bytes(repaired.replace(b"# Buoy digest", b"# Buoy \xff digest"))

    paused = _apply(vault, proposed)

    assert paused["phase"] == "executing", paused
    assert "refused_steps" not in paused
    summary = str(paused["user_summary"])
    assert summary.startswith(f"Repair {linking}: it is not UTF-8 text."), summary
    assert "resume goes on after the repair; 0 of 2 pages moved so far" in summary
    assert (vault / pages[0]).exists() and (vault / pages[1]).exists()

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

    (vault / linking).write_bytes(repaired)
    result = _resume_to_the_end(vault, proposed)

    assert result["phase"] == "completed", result
    assert result["user_summary"].startswith("2 of 2 pages moved."), result["user_summary"]
    assert "refused_steps" not in result
    assert not (vault / pages[0]).exists() and not (vault / pages[1]).exists()
    assert _broken(vault, pages) == set()


@pytest.mark.parametrize("damage", ["not-text", "link"])
def test_a_moved_page_that_cannot_be_read_pauses_the_run_until_it_is_repaired(
    vault: Path, monkeypatch: pytest.MonkeyPatch, damage: str
) -> None:
    """The first page the plan moves becomes bytes that are not UTF-8 text, or a filesystem link,
    after the plan is sealed.

    It catches a step that fails or refuses its move for a page that a repair makes readable,
    which leaves that page at its old path for good, and a pause counted toward the limit that
    refuses a held step.
    """
    built = _buoy_vault(vault, notes=2)
    pages: list[str] = built["pages"]  # type: ignore[assignment]
    proposed = propose_relocation(vault, pages=pages)
    moved = vault / pages[0]
    repaired = moved.read_bytes()
    if damage == "not-text":
        moved.write_bytes(repaired.replace(b"What buoy", b"What \xff buoy"))
        cause = "it is not UTF-8 text."
    else:
        (vault / "buoy-note-elsewhere.md").write_bytes(repaired)
        moved.unlink()
        moved.symlink_to(vault / "buoy-note-elsewhere.md")
        cause = "it fails its path guard, for example as a filesystem link."

    paused = _apply(vault, proposed)

    assert paused["phase"] == "executing" and paused["next_action"] == "resume", paused
    assert "refused_steps" not in paused
    summary = str(paused["user_summary"])
    assert summary.startswith(f"Repair {pages[0]}: {cause}"), summary
    assert "resume goes on after the repair; 0 of 2 pages moved so far" in summary
    assert (vault / pages[1]).exists()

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
    assert str(still["user_summary"]).startswith(f"Repair {pages[0]}: {cause}")

    moved.unlink()
    moved.write_bytes(repaired)
    result = _resume_to_the_end(vault, proposed)

    assert result["phase"] == "completed", result
    assert result["user_summary"].startswith("2 of 2 pages moved."), result["user_summary"]
    assert "refused_steps" not in result
    assert not (vault / pages[0]).exists() and not (vault / pages[1]).exists()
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
    changes the page's bytes although no one changed the field, and a receipt or an undo plan
    that carries the field's text, which the undo reads from the edit's record when it runs.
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
    assert set(kept) == {"present", "value"}

    undone = _undo_to_the_end(vault, proposed["run_id"])

    assert undone["phase"] == "compensated", undone
    assert source.read_bytes() == before
    assert all(written.strip() not in plan for plan in _undo_plans(vault, str(proposed["run_id"])))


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
    assert str(paused["user_summary"]).startswith(
        "A page this connection cannot see needs repair by the vault owner. "
        "The run waits"
    )
    assert "Tide chart" not in json.dumps(paused, default=str)
    assert (vault / page).exists()

    (vault / hidden).write_bytes(repaired)
    with request_scope(client):
        result = curation.resume(vault, run_id=proposed["run_id"], plan_id=proposed["plan_id"])
        while result["phase"] == "executing":
            result = curation.resume(vault, run_id=proposed["run_id"], plan_id=proposed["plan_id"])
    assert result["phase"] == "completed", result
    assert not (vault / page).exists()


def _withheld_linker(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[object, dict[str, str], dict[str, object], bytes]:
    """A client whose connector withholds one insight relocates an inbox note that the withheld
    insight and one note it can see both link; it can also see a note elsewhere in the project."""
    inbox = f"{RESEARCH}/Harbor/Inbox"
    page = _write(vault, f"{inbox}/harbor-plan.md", _observed_note("Harbor Plan", "The plan."))
    hidden = _write(
        vault,
        f"{INSIGHTS}/Tide chart.md",
        f"---\nexomem_id: {uuid.uuid4()}\ntype: insight\nstatus: active\ncreated: 2026-04-03\n"
        f"sources: []\n---\n\n# Tide chart\n\nSee {_link(page)}.\n",
    )
    seen = _write(
        vault, f"{RESEARCH}/Harbor/seen-linker.md", _observed_note("Seen linker", f"See {_link(page)}.")
    )
    elsewhere = _write(vault, f"{RESEARCH}/Harbor/other.md", _observed_note("Other", "High water."))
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
    paths = {"page": page, "hidden": hidden, "seen": seen, "elsewhere": elsewhere}
    return client, paths, proposed, (vault / hidden).read_bytes()


def _nothing_withheld(vault: Path, run_id: object, *replies: object) -> None:
    """No reply, diagnostics included, and no receipt names the withheld page, and no step counts
    it among the pages it wrote or left."""
    receipts = curation.CurationStore(vault).reconstruct(str(run_id))["receipts"]
    for shown in (*replies, receipts):
        assert "Tide chart" not in json.dumps(shown, default=str), shown
    assert not [receipt for receipt in receipts if receipt.get("outcome") == "refused-kept"], receipts


def test_a_census_pause_beside_a_withheld_linker_never_names_counts_or_refuses_it(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A note elsewhere in the project becomes bytes that are not UTF-8 text after the plan is
    sealed, and a withheld page links the moved note. The client's view cannot tell whether a page
    it cannot read is withheld, so the pause names no page.

    It catches a step that diffs every page linking the moved note, the withheld one included,
    against the pages its caller sees, takes the withheld page for a save by another session, and
    after its retries refuses the move in a reply that names that page.
    """
    client, paths, proposed, hidden_bytes = _withheld_linker(vault, tmp_path, monkeypatch)
    raw = (vault / paths["elsewhere"]).read_bytes()
    (vault / paths["elsewhere"]).write_bytes(raw.replace(b"High water", b"High \xff water"))

    with request_scope(client):
        paused = _approve(vault, proposed)

    assert paused["phase"] == "executing", paused
    assert "refused_steps" not in paused
    summary = str(paused["user_summary"])
    assert summary.startswith(
        "A page this connection cannot see needs repair by the vault owner. "
        "The run waits until then, and resume goes on after the repair; 0 of 1 pages moved so far"
    ), summary
    assert (vault / paths["page"]).exists()

    (vault / paths["elsewhere"]).write_bytes(raw)
    with request_scope(client):
        replies = [curation.resume(vault, run_id=proposed["run_id"], plan_id=proposed["plan_id"])]
        while replies[-1]["phase"] == "executing":
            replies.append(
                curation.resume(vault, run_id=proposed["run_id"], plan_id=proposed["plan_id"])
            )
    result = replies[-1]

    assert result["phase"] == "completed", result
    assert str(result["user_summary"]).startswith("1 of 1 pages moved."), result["user_summary"]
    _nothing_withheld(vault, proposed["run_id"], paused, *replies)
    [moved_to] = _landed(vault, str(proposed["run_id"])).values()
    assert f"[[{moved_to.removeprefix('Knowledge Base/').removesuffix('.md')}" in (
        vault / paths["seen"]
    ).read_text(encoding="utf-8")
    assert (vault / paths["hidden"]).read_bytes() == hidden_bytes
    [effect] = [
        receipt["effect"]
        for receipt in curation.CurationStore(vault).reconstruct(str(proposed["run_id"]))["receipts"]
        if receipt.get("outcome") in curation.COMMITTED_OUTCOMES
    ]
    assert [row["path"] for row in effect["pages"]] == [paths["seen"]], effect


def test_a_busy_vault_beside_a_withheld_linker_never_names_counts_or_refuses_it(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Other writers hold the vault just before the move commits, more times than the guard's
    retries, and a withheld page links the moved note.

    It catches a busy vault taken for a save by another session because the withheld page links
    the note, which refuses the move after the retries and names that page.
    """
    client, paths, proposed, hidden_bytes = _withheld_linker(vault, tmp_path, monkeypatch)
    barriers = _Barriers(monkeypatch)
    busy = relocation_step.GUARD_RETRIES + 2

    def held_elsewhere() -> None:
        raise OpError(
            "MUTATION_BUSY",
            "another writer holds the vault; retry this call",
            details={"status": "retryable", "committed": False},
        )

    for occurrence in range(1, busy + 1):
        barriers.at("move-before-intent", held_elsewhere, occurrence=occurrence)

    replies: list[object] = []
    call: Callable[[], dict[str, object]] = lambda: _approve(vault, proposed)  # noqa: E731
    while True:
        try:
            with request_scope(client):
                result = call()
        except OpError as error:
            # A busy vault answers retryable, and the same run goes on with `resume`.
            assert error.code == "MUTATION_BUSY", error
            replies.append(error.as_public_dict())
            result = {"phase": "executing"}
        else:
            replies.append(result)
        if result["phase"] != "executing":
            break
        assert len(replies) < 20, replies
        call = lambda: curation.resume(  # noqa: E731
            vault, run_id=proposed["run_id"], plan_id=proposed["plan_id"]
        )

    assert barriers.counts["move-before-intent"] == busy + 1
    assert result["phase"] == "completed", result
    assert "refused_steps" not in result
    assert str(result["user_summary"]).startswith("1 of 1 pages moved."), result["user_summary"]
    _nothing_withheld(vault, proposed["run_id"], *replies)
    assert (vault / paths["hidden"]).read_bytes() == hidden_bytes
    assert not (vault / paths["page"]).exists()


def _limit_passed(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every step held `pending` was first held as long ago as the pending limit."""
    since = curation._pending_since
    monkeypatch.setattr(
        curation,
        "_pending_since",
        lambda state, step_id: None
        if (found := since(state, step_id)) is None
        else (found[0] + relocation_step.PENDING_LIMIT_SECONDS, found[1]),
    )


def test_a_commit_that_keeps_refusing_for_a_page_the_caller_cannot_see_holds_the_step_then_refuses_it(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The move's commit refuses as changed at every read of a call, naming no page the client
    sees, while a withheld page links the moved note; the cause still holds when the step is tried
    again 15 minutes after it first held the step.

    It catches a step refused for good at once on a change it cannot show its caller, one held as
    busy without end, which a client retries forever, one refused after the limit without being
    tried again, and a reply or receipt that names the withheld page.
    """
    client, paths, proposed, hidden_bytes = _withheld_linker(vault, tmp_path, monkeypatch)
    barriers = _Barriers(monkeypatch)

    def changed() -> None:
        raise move_file.MoveFileError(
            "SOURCE_CHANGED", "the source changed before publication; read it again and retry."
        )

    reads = relocation_step.GUARD_RETRIES + 1
    # The first call's reads, then the reads of the resume after the limit: the cause still holds.
    for occurrence in range(1, 2 * reads + 1):
        barriers.at("move-before-intent", changed, occurrence=occurrence)

    with request_scope(client):
        held = _approve(vault, proposed)

    assert barriers.counts["move-before-intent"] == reads
    assert held["phase"] == "executing" and held["next_action"] == "resume", held
    assert int(held["retry_after"]) >= 1 and "refused_steps" not in held
    assert held["stopped"] == {
        "code": "RELOCATE_VAULT_CHANGED",
        "reason": "the vault changed under this step; resume goes on",
        "step": "move-0001",
        "committed": False,
    }, held["stopped"]
    receipts = curation.CurationStore(vault).reconstruct(str(proposed["run_id"]))["receipts"]
    [pending] = receipts
    assert pending["outcome"] == relocation_step.PENDING and "repair" not in pending, pending

    _limit_passed(monkeypatch)
    with request_scope(client):
        refused = curation.resume(vault, run_id=proposed["run_id"], plan_id=proposed["plan_id"])

    assert barriers.counts["move-before-intent"] == 2 * reads
    assert refused["phase"] == "completed", refused
    assert str(refused["user_summary"]).startswith("0 of 1 pages moved, 1 refused"), refused["user_summary"]
    [row] = refused["refused_steps"]["shown"]
    assert row["code"] == "RELOCATE_VAULT_CHANGED" and "15 minutes" in row["reason"], row
    receipts = curation.CurationStore(vault).reconstruct(str(proposed["run_id"]))["receipts"]
    for shown in (held, refused, receipts):
        assert "Tide chart" not in json.dumps(shown, default=str), shown
    assert (vault / paths["page"]).exists()
    assert (vault / paths["hidden"]).read_bytes() == hidden_bytes


def _twins(vault: Path, body: str) -> str:
    """A page that links the first buoy note, and may link the name it moves to, as `body` says."""
    return _write(
        vault,
        f"{INSIGHTS}/Buoy twins.md",
        f"---\nexomem_id: {uuid.uuid4()}\ntype: insight\nstatus: active\ncreated: 2026-04-03\n"
        f"sources: []\n---\n\n# Buoy twins\n\n{body}",
    )


def _intent_rows(vault: Path, run_id: str) -> dict[str, dict[str, object]]:
    """Each linking page's row in the intent records of a run's moves."""
    rows: dict[str, dict[str, object]] = {}
    for path in sorted(curation.CurationStore(vault).prepared_dir(run_id).glob("*.json")):
        record = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(record, dict) and record.get("version") == 2 and "old_path" in record:
            rows.update({row["path"]: row for row in record.get("pages") or ()})
    return rows


def _undo_receipts(vault: Path, run_id: str) -> list[dict[str, object]]:
    base = curation.CurationStore(vault).compensation_root(run_id)
    return [
        receipt
        for entry in sorted(base.iterdir())
        if entry.is_dir()
        for receipt in curation.CompensationStore(vault, run_id, entry.name).reconstruct(run_id)["receipts"]
    ]


def _unrestored(vault: Path, run_id: str) -> set[str]:
    """The pages that the undo's receipts name as not restored to their link forms."""
    return {
        page
        for receipt in _undo_receipts(vault, run_id)
        if receipt.get("outcome") in curation.COMMITTED_OUTCOMES
        for page in (receipt.get("effect") or {}).get("unrestored") or ()
    }


def _no_page_bytes(vault: Path, run_id: str, *texts: str) -> None:
    """No receipt or undo plan of the run holds a page's text or a region of it."""
    receipts = curation.CurationStore(vault).reconstruct(run_id)["receipts"] + _undo_receipts(vault, run_id)
    sealed = json.dumps(receipts) + "".join(_undo_plans(vault, run_id))
    assert "before_text" not in sealed and '"regions"' not in sealed
    assert all(text not in sealed for text in texts)


def test_an_undo_rebuilds_a_page_that_holds_what_the_move_wrote_by_position(vault: Path) -> None:
    """A page already links the name that the first buoy note moves to, on the line above its
    link to the note, with the same text around both; after the move it holds the same link
    text twice.

    It catches an undo that finds the link it puts back by content, which takes the line that
    linked the new name before the move, and a receipt or undo plan that carries the page's text.
    """
    built = _buoy_vault(vault, notes=2)
    pages: list[str] = built["pages"]  # type: ignore[assignment]
    landing = f"{RESEARCH}/Harbor/Buoy reading 1.md"
    linking = _twins(vault, f"- {_link(landing)}\n- {_link(pages[0])}\n")
    before = (vault / linking).read_bytes()
    proposed = propose_relocation(vault, pages=pages[:1])
    run_id = str(proposed["run_id"])
    assert _landed(vault, run_id) == {pages[0]: landing}

    applied = _resume_to_the_end(vault, proposed, _apply(vault, proposed))

    assert applied["phase"] == "completed", applied
    assert (vault / linking).read_text(encoding="utf-8").count(_link(landing)) == 2
    assert _intent_rows(vault, run_id)[linking]["exact"] is True

    undone = _undo_to_the_end(vault, run_id)

    assert undone["phase"] == "compensated", undone
    assert (vault / linking).read_bytes() == before
    assert linking not in _unrestored(vault, run_id)
    _no_page_bytes(vault, run_id, "# Buoy twins")


def test_an_undo_of_a_page_whose_regions_do_not_rebuild_it_takes_the_changed_page_path(vault: Path) -> None:
    """A page links the first buoy note on the line above a link to the name the note moves to,
    so its rewrite's regions do not rebuild the page by position. Nothing changes it after the
    move, so it still holds what the move wrote.

    It catches a record that keeps the page's full previous bytes for its undo, and an undo that
    rebuilds a page by position under regions that do not rebuild it, while it holds its after
    hash; the page takes the backward rewrite and its receipt names it as not restored.
    """
    built = _buoy_vault(vault, notes=2)
    pages: list[str] = built["pages"]  # type: ignore[assignment]
    landing = f"{RESEARCH}/Harbor/Buoy reading 1.md"
    linking = _twins(vault, f"- {_link(pages[0])}\n- {_link(landing)}\n")
    proposed = propose_relocation(vault, pages=pages[:1])
    run_id = str(proposed["run_id"])
    assert _resume_to_the_end(vault, proposed, _apply(vault, proposed))["phase"] == "completed"
    row = _intent_rows(vault, run_id)[linking]
    assert row["exact"] is False and "before_text" not in row

    undone = _undo_to_the_end(vault, run_id)

    assert undone["phase"] == "compensated", undone
    assert (vault / pages[0]).exists() and not (vault / landing).exists()
    assert _unrestored(vault, run_id) == {linking}
    text = (vault / linking).read_text(encoding="utf-8")
    assert text.count(_link(pages[0])) == 2 and _link(landing) not in text
    _no_page_bytes(vault, run_id, "# Buoy twins")


def test_an_undo_of_a_changed_page_puts_back_each_link_form_it_finds_once(vault: Path) -> None:
    """A page links the first buoy note in a form of its own, by its full path with the file
    extension, and another session saves the page after the move.

    It catches an undo that leaves a changed page to the backward rewrite alone, which writes the
    link back in the leaf's form, and one that names the page as not restored although every
    form it put back was found once.
    """
    built = _buoy_vault(vault, notes=2)
    pages: list[str] = built["pages"]  # type: ignore[assignment]
    own_form = f"- [[{pages[0]}]]\n"
    linking = _twins(vault, own_form)
    proposed = propose_relocation(vault, pages=pages[:1])
    run_id = str(proposed["run_id"])
    assert _resume_to_the_end(vault, proposed, _apply(vault, proposed))["phase"] == "completed"
    assert own_form not in (vault / linking).read_text(encoding="utf-8")
    _append(vault, linking, "A tide note saved after the move.")

    undone = _undo_to_the_end(vault, run_id)

    assert undone["phase"] == "compensated", undone
    text = (vault / linking).read_text(encoding="utf-8")
    assert own_form in text and "A tide note saved after the move." in text
    assert linking not in _unrestored(vault, run_id)


def test_an_undo_of_a_changed_page_whose_link_text_occurs_twice_names_it_as_not_restored(vault: Path) -> None:
    """A page links the name the first buoy note moves to, on the line above its link to the
    note, with the same text around both; another session saves the page after the move.

    It catches an undo that puts the old link back on the first line it finds, the one that
    linked the new name before the move, and one that keeps that page out of its receipt.
    """
    built = _buoy_vault(vault, notes=2)
    pages: list[str] = built["pages"]  # type: ignore[assignment]
    landing = f"{RESEARCH}/Harbor/Buoy reading 1.md"
    linking = _twins(vault, f"- {_link(landing)}\n- {_link(pages[0])}\n")
    proposed = propose_relocation(vault, pages=pages[:1])
    run_id = str(proposed["run_id"])
    assert _resume_to_the_end(vault, proposed, _apply(vault, proposed))["phase"] == "completed"
    _append(vault, linking, "A tide note saved after the move.")

    undone = _undo_to_the_end(vault, run_id)

    assert undone["phase"] == "compensated", undone
    assert _unrestored(vault, run_id) == {linking}
    text = (vault / linking).read_text(encoding="utf-8")
    assert "A tide note saved after the move." in text
    assert _link(landing) not in text and text.count(_link(pages[0])) == 2
    assert _broken(vault, [landing]) == set()


@pytest.mark.parametrize("change", ["reworded", "repeated"])
def test_an_undo_of_a_move_whose_append_only_page_changed_its_link_is_refused_and_the_rest_is_undone(
    vault: Path, change: str
) -> None:
    """After the move, another session rewords a Source's link to the moved page, or repeats it
    in the Source's text, so the link the move wrote is no longer found exactly once.

    It catches an undo that rewrites an append-only page beyond what its approval covered, or
    puts the old link back on a line that the move never wrote, and an undo that stops at that
    move instead of moving the other page back.
    """
    built = _buoy_vault(vault, notes=2)
    pages: list[str] = built["pages"]  # type: ignore[assignment]
    shared: str = built["shared"]  # type: ignore[assignment]
    proposed = propose_relocation(vault, pages=pages)
    run_id = str(proposed["run_id"])
    assert _resume_to_the_end(vault, proposed, _apply(vault, proposed))["phase"] == "completed"
    landed = _landed(vault, run_id)
    source = vault / shared
    text = source.read_text(encoding="utf-8")
    written = f'  - "{_link(landed[pages[0]])}"\n'
    assert written in text
    if change == "reworded":
        text = text.replace(written, f'  - "{_link(landed[pages[0]])[:-2]}|the first reading]]"\n', 1)
    else:
        text = f"{text}\n{written}"
    source.write_text(text, encoding="utf-8")
    before = source.read_bytes()

    undone = _undo_to_the_end(vault, run_id)

    assert undone["phase"] == "compensated", undone
    assert undone["user_summary"].startswith("1 of 2 pages moved back, 1 refused"), undone["user_summary"]
    [row] = undone["refused_steps"]["shown"]
    assert row["path"] == landed[pages[0]] and row["code"] == "RELOCATE_SPAN_CHANGED", row
    # The other page's undo puts its own link in the Source back; the changed link stays.
    second = (f'"{_link(landed[pages[1]])}"', f'"{_link(pages[1])}"')
    assert source.read_text(encoding="utf-8") == before.decode("utf-8").replace(*second)
    assert (vault / landed[pages[0]]).exists() and (vault / pages[1]).exists()
    assert _broken(vault, [*pages, *landed.values()]) == set()


def test_a_crash_finish_on_a_changed_page_rewrites_only_its_live_link(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A page quotes its link line to the moved note in a fenced block above the live link line.
    The process ends after the rename and before the link batch, and another session saves the
    page before the run resumes.

    It catches a resume that finds the recorded link by content and rewrites the quoted line,
    which no move rewrites, and one that leaves the live link dangling.
    """
    built = _buoy_vault(vault, notes=2)
    pages: list[str] = built["pages"]  # type: ignore[assignment]
    line = f"- {_link(pages[0])}\n"
    linking = _twins(vault, f"```\n{line}```\n\n{line}")
    proposed = propose_relocation(vault, pages=pages[:1])
    landed = _landed(vault, str(proposed["run_id"]))
    barriers = _Barriers(monkeypatch)
    barriers.cut("move-after-rename")
    with pytest.raises(_ProcessCut):
        _apply(vault, proposed)
    barriers.clear()
    assert (vault / landed[pages[0]]).exists() and not (vault / pages[0]).exists()
    _append(vault, linking, "Saved while the step was cut.")
    saved = (vault / linking).read_text(encoding="utf-8")

    result = _resume_to_the_end(vault, proposed)

    assert result["phase"] == "completed", result
    text = (vault / linking).read_text(encoding="utf-8")
    assert text == saved.replace(f"\n\n{line}", f"\n\n- {_link(landed[pages[0]])}\n", 1)
    assert text.startswith(saved[: saved.index(f"```\n{line}```\n") + len(f"```\n{line}```\n")])
    assert "Saved while the step was cut." in text


def test_a_resume_that_finds_the_moved_page_unreadable_at_its_new_path_pauses_until_it_is_repaired(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The process ends after the rename, and the page at its new path then holds bytes that are
    not UTF-8 text.

    It catches a resume that cannot tell whether its move landed and blocks the run as uncertain,
    and one that refuses the move, where a repair lets it finish the move's links.
    """
    built = _buoy_vault(vault, notes=2)
    pages: list[str] = built["pages"]  # type: ignore[assignment]
    overview: str = built["overview"]  # type: ignore[assignment]
    proposed = propose_relocation(vault, pages=pages[:1])
    landed = _landed(vault, str(proposed["run_id"]))
    barriers = _Barriers(monkeypatch)
    barriers.cut("move-after-rename")
    with pytest.raises(_ProcessCut):
        _apply(vault, proposed)
    barriers.clear()
    moved = vault / landed[pages[0]]
    repaired = moved.read_bytes()
    moved.write_bytes(repaired.replace(b"What buoy", b"What \xff buoy"))

    paused = _maintain(vault, "resume", run_id=proposed["run_id"], plan_id=proposed["plan_id"])

    assert paused["phase"] == "executing" and paused["next_action"] == "resume", paused
    assert "refused_steps" not in paused
    assert str(paused["user_summary"]).startswith(f"Repair {landed[pages[0]]}: it is not UTF-8 text."), paused

    moved.write_bytes(repaired)
    result = _resume_to_the_end(vault, proposed)

    assert result["phase"] == "completed", result
    assert result["user_summary"].startswith("1 of 1 pages moved"), result["user_summary"]
    assert _link(landed[pages[0]]) in (vault / overview).read_text(encoding="utf-8")
    assert _broken(vault, pages) == set()


def test_a_run_stopped_after_its_first_move_resumes_past_an_observation_saved_on_a_linking_page(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The case as written: a sealed plan moves A and B, which page R links, and C, which page S
    links. The call stops after its first step, another session saves an observation that edits
    S, and the run is resumed.

    It catches a resume that ends on the save to S, by a stale binding or a refusal, and one that
    leaves a link to an old path or loses the observation.
    """
    _write(vault, REGISTRY, "projects:\n  harbor:\n    folder: Harbor\n    category: product\n")
    a, b, c = (_note(vault, number) for number in (1, 2, 3))
    r = _overview(vault, [a, b], name="Buoy pair")
    s = _overview(vault, [c], name="Buoy single")
    proposed = propose_relocation(vault, pages=[a, b, c])
    barriers = _Barriers(monkeypatch)
    barriers.cut("after-terminal-receipt", occurrence=1)
    with pytest.raises(_ProcessCut):
        _apply(vault, proposed)
    barriers.clear()
    moved = _landed(vault, str(proposed["run_id"]))
    assert not (vault / a).exists() and (vault / b).exists() and (vault / c).exists()
    assert _link(moved[a]) in (vault / r).read_text(encoding="utf-8")
    observation = "- [finding] The single buoy drifted north overnight. #harbor"
    _append(vault, s, observation)

    result = _resume_to_the_end(vault, proposed)

    assert result["phase"] == "completed", result
    assert str(result["user_summary"]).startswith("3 of 3 pages moved."), result["user_summary"]
    assert "refused_steps" not in result
    assert _broken(vault, [a, b, c]) == set()
    text = (vault / s).read_text(encoding="utf-8")
    assert observation in text and _link(moved[c]) in text
    assert all(_link(moved[page]) in (vault / r).read_text(encoding="utf-8") for page in (a, b))


@contextmanager
def _waiting_caller() -> Iterator[None]:
    """An MCP request: its connector binds a budget and stops listening when the budget runs out,
    so the curation call answers by its deadline. A direct call receives its answer however late."""
    from evermatter import request_budget

    token = request_budget.set_current(request_budget.RequestBudget(seconds=120))
    try:
        yield
    finally:
        request_budget.reset_current(token)


def _deadline_passed(monkeypatch: pytest.MonkeyPatch) -> None:
    """The store's acknowledgement deadline of every call from now on lies in the past."""
    import time

    from evermatter import writer_lease

    monkeypatch.setattr(
        writer_lease, "acknowledgement_budget_deadline", lambda *_args, **_kwargs: time.monotonic() - 1.0
    )


def test_a_call_whose_store_deadline_passed_starts_no_further_step(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A call answers by the deadline its caller waits on (the store's acknowledgement deadline).
    Once it has passed, the call starts no step; once the time left would not cover its slowest
    step, it starts no further one. Either way it answers with its progress and `retry_after`.

    It catches a call that runs its steps on after its caller stopped waiting, and one whose
    stop reads as an error or ends the run.
    """
    built = _buoy_vault(vault, notes=2)
    pages: list[str] = built["pages"]  # type: ignore[assignment]
    proposed = propose_relocation(vault, pages=pages)
    run_id = str(proposed["run_id"])
    with monkeypatch.context() as passed, _waiting_caller():
        _deadline_passed(passed)

        applied = _apply(vault, proposed)
        resumed = _maintain(vault, "resume", run_id=run_id, plan_id=proposed["plan_id"])

    for answer in (applied, resumed):
        assert answer["next_action"] == "resume", answer
        assert answer["retry_after"] == 0
        assert answer["progress"] == {"steps": 2, "committed": 0, "this_call": 0}
        assert str(answer["user_summary"]).startswith("0 of 2 pages moved so far; resume to go on")
    assert curation.CurationStore(vault).reconstruct(run_id)["receipts"] == []
    assert all((vault / page).exists() for page in pages)

    measured = curation._phase_seconds  # noqa: SLF001 - the step time the call paces itself by

    def slow(name: str, started: float, **fields: object) -> float:
        # The first step reads as one that takes an hour, so no second one fits before the deadline.
        seconds = measured(name, started, **fields)
        return 3600.0 if name == "curation_step" else seconds

    with monkeypatch.context() as paced, _waiting_caller():
        paced.setattr(curation, "_phase_seconds", slow)
        one = _maintain(vault, "resume", run_id=run_id, plan_id=proposed["plan_id"])

    assert one["phase"] == "executing" and one["next_action"] == "resume", one
    assert one["retry_after"] == 0
    assert one["progress"] == {"steps": 2, "committed": 1, "this_call": 1}
    assert str(one["user_summary"]).startswith("1 of 2 pages moved so far; resume to go on")
    finished = _resume_to_the_end(vault, proposed)
    assert finished["phase"] == "completed", finished
    assert _broken(vault, pages) == set()


def test_a_step_whose_wait_for_the_vault_runs_to_the_deadline_answers_with_retry_after(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another writer holds the vault past the call's deadline. The step's wait for the vault
    ends at that deadline, and the call answers as paused, with `retry_after`, not as a refusal.

    It catches a wait that outlasts the caller, and a first step's busy wait that raises where it
    should answer.
    """
    import threading
    import time

    from evermatter import writer_lease

    built = _buoy_vault(vault, notes=2)
    pages: list[str] = built["pages"]  # type: ignore[assignment]
    proposed = propose_relocation(vault, pages=pages)
    run_id = str(proposed["run_id"])
    with monkeypatch.context() as passed, _waiting_caller():
        _deadline_passed(passed)
        _apply(vault, proposed)
    held, release = threading.Event(), threading.Event()

    def other_writer() -> None:
        with writer_lease.active_manager().mutation_guard(vault, operation="test_other_writer"):
            held.set()
            release.wait(30)

    holder = threading.Thread(target=other_writer)
    holder.start()
    try:
        assert held.wait(10)
        monkeypatch.setattr(
            writer_lease,
            "acknowledgement_budget_deadline",
            lambda *_args, **_kwargs: time.monotonic() + 0.5,
        )
        started = time.monotonic()
        with _waiting_caller():
            paused = _maintain(vault, "resume", run_id=run_id, plan_id=proposed["plan_id"])
        waited = time.monotonic() - started
    finally:
        release.set()
        holder.join(30)
    monkeypatch.undo()

    assert paused["next_action"] == "resume", paused
    assert int(paused["retry_after"]) >= 1
    assert paused["progress"]["committed"] == 0
    assert paused["stopped"]["code"] == "MUTATION_BUSY"
    assert waited < 10, waited
    assert all((vault / page).exists() for page in pages)
    finished = _resume_to_the_end(vault, proposed)
    assert finished["phase"] == "completed", finished


def test_a_step_whose_own_wait_for_the_vault_runs_to_the_deadline_answers_with_retry_after(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another writer takes the vault after the step has started and before its move takes it,
    and holds it past the call's deadline. The move's own wait for the vault ends at that
    deadline, and the call answers as paused, with `retry_after`.

    It catches a step whose move waits for the vault on past the deadline its caller waits on,
    and a stop that commits part of the move.
    """
    import threading
    import time

    from evermatter import writer_lease

    built = _buoy_vault(vault, notes=2)
    pages: list[str] = built["pages"]  # type: ignore[assignment]
    proposed = propose_relocation(vault, pages=pages)
    run_id = str(proposed["run_id"])
    held, release = threading.Event(), threading.Event()
    hold_seconds = 30.0

    def other_writer() -> None:
        with writer_lease.active_manager().mutation_guard(vault, operation="test_other_writer"):
            held.set()
            release.wait(hold_seconds)

    holder = threading.Thread(target=other_writer)

    def take_the_vault() -> None:
        holder.start()
        assert held.wait(10)

    barriers = _Barriers(monkeypatch)
    barriers.at("after-prepared-state", take_the_vault)
    # The vault's own bound on a wait outlasts the other writer's hold, so only the deadline ends it.
    monkeypatch.setattr(writer_lease.active_manager(), "_mutation_timeout_seconds", 4 * hold_seconds)
    deadline = time.monotonic() + 8.0
    monkeypatch.setattr(writer_lease, "acknowledgement_budget_deadline", lambda *_args, **_kwargs: deadline)
    try:
        with _waiting_caller():
            paused = _apply(vault, proposed)
        stopped_at = time.monotonic()
    finally:
        release.set()
        if holder.ident is not None:
            holder.join(hold_seconds)
    monkeypatch.undo()

    assert barriers.counts.get("after-prepared-state") == 1
    assert paused["next_action"] == "resume", paused
    assert int(paused["retry_after"]) >= 1
    assert paused["progress"]["committed"] == 0
    assert paused["stopped"]["code"] == "MUTATION_BUSY", paused["stopped"]
    assert stopped_at - deadline < hold_seconds / 2, stopped_at - deadline
    assert all((vault / page).exists() for page in pages)
    assert not [
        receipt
        for receipt in curation.CurationStore(vault).reconstruct(run_id)["receipts"]
        if receipt.get("outcome") in curation.COMMITTED_OUTCOMES
    ]
    finished = _resume_to_the_end(vault, proposed)
    assert finished["phase"] == "completed", finished
    assert _broken(vault, pages) == set()


def test_a_step_that_committed_waits_past_the_deadline_to_record_its_receipt(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A step's move commits, and another writer takes the vault before the step records its
    receipt and holds it until after the call's deadline.

    It catches a deadline that also ends the waits after a step's commit, which answers a
    committed move as not done and leaves its receipt to a later call.
    """
    import threading
    import time

    from evermatter import writer_lease

    built = _buoy_vault(vault, notes=2)
    pages: list[str] = built["pages"]  # type: ignore[assignment]
    proposed = propose_relocation(vault, pages=pages)
    held, release = threading.Event(), threading.Event()
    deadline = time.monotonic() + 8.0
    waits: list[float] = []

    def other_writer() -> None:
        with writer_lease.active_manager().mutation_guard(vault, operation="test_other_writer"):
            held.set()
            release.wait(max(0.0, deadline - time.monotonic()) + 2.0)

    holder = threading.Thread(target=other_writer)
    boundary = curation._step_boundary

    @contextmanager
    def settle_behind_the_other_writer(root: Path, operation: str) -> Iterator[None]:
        if operation == "curation_step_settle" and holder.ident is None:
            holder.start()
            assert held.wait(10)
            started = time.monotonic()
            with boundary(root, operation):
                waits.append(time.monotonic() - started)
                yield
            return
        with boundary(root, operation):
            yield

    monkeypatch.setattr(curation, "_step_boundary", settle_behind_the_other_writer)
    monkeypatch.setattr(writer_lease.active_manager(), "_mutation_timeout_seconds", 60.0)
    monkeypatch.setattr(writer_lease, "acknowledgement_budget_deadline", lambda *_args, **_kwargs: deadline)
    try:
        with _waiting_caller():
            answered = _apply(vault, proposed)
        answered_at = time.monotonic()
    finally:
        release.set()
        if holder.ident is not None:
            holder.join(30)
    monkeypatch.undo()

    assert holder.ident is not None and waits, waits
    assert answered_at > deadline, (answered_at, deadline)
    assert answered["progress"]["committed"] >= 1, answered
    run_id = str(proposed["run_id"])
    assert [
        receipt["outcome"]
        for receipt in curation.CurationStore(vault).reconstruct(run_id)["receipts"]
        if receipt["step_id"] == "move-0001"
    ] == ["committed"]
    finished = _resume_to_the_end(vault, proposed)
    assert finished["phase"] == "completed", finished
    assert _broken(vault, pages) == set()


def test_an_undo_proposal_stopped_by_its_deadline_goes_on_from_what_it_worked_out(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Proposing the undo stops at its caller's deadline like the steps do, and keeps what it
    worked out, so the same call made again goes on from there and seals.

    It catches an undo proposal that runs on after its caller stopped waiting, one that starts
    over on every call and so never seals, and a repeat that the writer lease answers with the
    last reply.
    """
    import time

    from evermatter import request_budget

    built = _buoy_vault(vault, notes=2)
    pages: list[str] = built["pages"]  # type: ignore[assignment]
    proposed = propose_relocation(vault, pages=pages)
    run_id = str(proposed["run_id"])
    assert _resume_to_the_end(vault, proposed, _apply(vault, proposed))["phase"] == "completed"
    # An MCP request: its connector stops listening at its budget's end.
    token = request_budget.set_current(request_budget.RequestBudget(seconds=120))
    try:
        with monkeypatch.context() as passed:
            _deadline_passed(passed)
            nothing = _maintain(vault, "propose-compensation", run_id=run_id)
        derive = curation._derived_inverse  # noqa: SLF001 - one forward step's undo
        worked_out: list[float] = []

        def slow(*args: object, **kwargs: object) -> object:
            worked_out.append(time.monotonic())
            time.sleep(0.6)
            return derive(*args, **kwargs)

        from evermatter import writer_lease

        with monkeypatch.context() as paced:
            paced.setattr(curation, "_derived_inverse", slow)
            paced.setattr(
                writer_lease,
                "acknowledgement_budget_deadline",
                lambda *_args, **_kwargs: time.monotonic() + 0.3,
            )
            partway = _maintain(vault, "propose-compensation", run_id=run_id)
        with monkeypatch.context() as counted:
            counted.setattr(curation, "_derived_inverse", slow)
            sealed = _maintain(vault, "propose-compensation", run_id=run_id)
    finally:
        request_budget.reset_current(token)

    for answer in (nothing, partway):
        assert answer["next_action"] == "propose-compensation", answer
        assert answer["retry_after"] == 0
        assert "plan_id" not in answer
        assert str(answer["user_summary"]).startswith("The undo is still being prepared: ")
    assert nothing["progress"]["worked_out"] == 0
    assert partway["progress"]["worked_out"] == 1
    assert str(partway["user_summary"]).startswith(
        "The undo is still being prepared: the undo of 1 of 2 committed steps is worked out so far."
    )
    # The repeat worked out only the step that was left.
    assert len(worked_out) == 2
    assert sealed["phase"] == "proposed" and isinstance(sealed.get("plan_id"), str), sealed
    assert (vault.resolve().as_posix(), run_id) not in {
        (Path(root).as_posix(), run) for root, run, _who in curation._KEPT_UNDO  # noqa: SLF001
    }
    undone = _maintain(
        vault,
        "apply-compensation",
        run_id=run_id,
        plan_id=sealed["plan_id"],
        expected_plan_fingerprint=sealed["plan_fingerprint"],
        why="Undo the relocation.",
    )
    while undone["phase"] == "compensating":
        undone = _maintain(vault, "resume", run_id=run_id, plan_id=sealed["plan_id"])
    assert undone["phase"] == "compensated", undone
    assert all((vault / page).exists() for page in pages)


def test_an_undo_proposal_goes_on_only_for_the_caller_who_kept_it(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What an undo proposal kept at its deadline goes on only for a caller with the same view, and
    a caller whose view cannot be keyed keeps nothing and works out the whole undo in one call.

    It catches a kept undo, prepared under one caller's view, that another caller's call seals, as
    a kept relocation preparation must not be, and a caller that cannot be keyed stopping at its
    deadline with nothing kept, so that it never seals. The caller that cannot be keyed proposes
    the undo of a second run, because a run whose undo is sealed hands that plan back (B3).
    """
    import time

    from evermatter import relocate, request_budget, writer_lease

    built = _buoy_vault(vault, notes=4)
    pages: list[str] = built["pages"]  # type: ignore[assignment]
    runs: list[str] = []
    for part in (pages[:2], pages[2:]):
        proposed = propose_relocation(vault, pages=part)
        assert _resume_to_the_end(vault, proposed, _apply(vault, proposed))["phase"] == "completed"
        runs.append(str(proposed["run_id"]))
    run_id, other_run = runs
    derive = curation._derived_inverse  # noqa: SLF001 - one forward step's undo
    worked_out: list[str] = []
    who = ["first"]

    def slow(*args: object, **kwargs: object) -> object:
        worked_out.append(who[0])
        time.sleep(0.6)
        return derive(*args, **kwargs)

    monkeypatch.setattr(curation, "_derived_inverse", slow)
    monkeypatch.setattr(relocate, "reader_key", lambda _root: who[0])
    monkeypatch.setattr(curation, "_KEPT_UNDO", {})
    token = request_budget.set_current(request_budget.RequestBudget(seconds=120))
    try:
        with monkeypatch.context() as paced:
            paced.setattr(
                writer_lease,
                "acknowledgement_budget_deadline",
                lambda *_args, **_kwargs: time.monotonic() + 0.3,
            )
            partway = _maintain(vault, "propose-compensation", run_id=run_id)
        who[0] = "second"
        sealed = _maintain(vault, "propose-compensation", run_id=run_id)
        who[0] = None  # type: ignore[call-overload]
        with monkeypatch.context() as passed:
            _deadline_passed(passed)
            unkeyed = _maintain(vault, "propose-compensation", run_id=other_run)
            again = _maintain(vault, "propose-compensation", run_id=run_id)
    finally:
        request_budget.reset_current(token)

    assert partway["next_action"] == "propose-compensation", partway
    assert partway["progress"]["worked_out"] == 1
    # The second caller worked out the whole undo itself, and the first caller's kept part stays.
    assert worked_out[:3] == ["first", "second", "second"], worked_out
    assert sealed["phase"] == "proposed" and isinstance(sealed.get("plan_id"), str), sealed
    assert any(key[1] == run_id and key[2] == "first" for key in curation._KEPT_UNDO)  # noqa: SLF001
    # A caller that cannot be keyed ran past its deadline to a seal, working out the whole undo.
    assert worked_out[3:] == [None, None], worked_out
    assert unkeyed["phase"] == "proposed" and isinstance(unkeyed.get("plan_id"), str), unkeyed
    # The run whose undo the second caller sealed hands that plan back and works out nothing.
    assert again["plan_id"] == sealed["plan_id"], again


def test_a_save_to_the_moved_page_between_its_intent_and_its_rename_is_kept_and_the_move_goes_on(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another session saves the moved page after its step wrote the intent record and before the
    rename.

    It catches a step that answers uncertain for a page that is still at its old path, which
    wedges the run for good, and a move that drops the save.
    """
    built = _buoy_vault(vault, notes=2)
    pages: list[str] = built["pages"]  # type: ignore[assignment]
    overview: str = built["overview"]  # type: ignore[assignment]
    proposed = propose_relocation(vault, pages=pages[:1])
    landed = _landed(vault, str(proposed["run_id"]))
    barriers = _Barriers(monkeypatch)
    barriers.at("move-after-intent", lambda: _append(vault, pages[0], "Saved inside the commit window."))

    result = _resume_to_the_end(vault, proposed, _apply(vault, proposed))

    assert barriers.counts["move-after-intent"] >= 1
    assert result["phase"] == "completed", result
    assert result["user_summary"].startswith("1 of 1 pages moved."), result["user_summary"]
    assert not (vault / pages[0]).exists()
    moved = (vault / landed[pages[0]]).read_text(encoding="utf-8")
    assert "Saved inside the commit window." in moved
    assert [entry["path"] for entry in parse_frontmatter(moved)[0]["moved_from"]] == [pages[0]]
    assert _link(landed[pages[0]]) in (vault / overview).read_text(encoding="utf-8")
    assert _broken(vault, pages) == set()


def test_a_save_at_the_new_path_after_a_crash_past_the_rename_keeps_the_lineage_and_the_field(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The process ends after the rename, and an editor that had the page open saves it at its
    new path before the run resumes; the relocation also moves the page to another project.

    It catches a resume that commits the step without the page's lineage entry or its project
    change, so a page that a caller cannot see, still linking the old path, resolves to nothing,
    and one that drops the save.
    """
    built = _buoy_vault(vault, notes=2)
    pages: list[str] = built["pages"]  # type: ignore[assignment]
    overview: str = built["overview"]  # type: ignore[assignment]
    proposed = propose_relocation(vault, pages=pages[:1], to_project="lantern")
    landed = _landed(vault, str(proposed["run_id"]))
    barriers = _Barriers(monkeypatch)
    barriers.cut("move-after-rename")
    with pytest.raises(_ProcessCut):
        _apply(vault, proposed)
    barriers.clear()
    _append(vault, landed[pages[0]], "Saved at the new path.")

    status = _maintain(vault, "status", run_id=proposed["run_id"])
    result = _resume_to_the_end(vault, proposed)

    assert status["phase"] != "blocked" and status["next_action"] == "resume", status
    assert result["phase"] == "completed", result
    moved = (vault / landed[pages[0]]).read_text(encoding="utf-8")
    front = parse_frontmatter(moved)[0]
    assert [entry["path"] for entry in front["moved_from"]] == [pages[0]], front
    assert front["project"] == "lantern", front
    assert "Saved at the new path." in moved
    assert _link(landed[pages[0]]) in (vault / overview).read_text(encoding="utf-8")
    assert _broken(vault, pages) == set()


def test_a_field_edit_whose_page_is_saved_before_its_receipt_can_still_be_undone(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The relocation's project correction of a Source commits, the process ends before its
    receipt, and another session saves the Source before the run resumes.

    It catches an undo that takes the field's after value from bytes read again at recovery, which
    a save since makes unreadable as the edit's own, so the whole relocation can never be undone.
    """
    built = _buoy_vault(vault, notes=2)
    pages: list[str] = built["pages"]  # type: ignore[assignment]
    shared: str = built["shared"]  # type: ignore[assignment]
    proposed = propose_relocation(vault, pages=pages, to_project="lantern")
    run_id = str(proposed["run_id"])
    plan = curation.CurationStore(vault).load_plan(run_id)
    [ordinal] = [
        ordinal
        for ordinal, binding in enumerate(plan["binding_manifest"])
        if isinstance(binding.get("prepared", {}).get("field_bound"), dict)
    ]
    assert plan["binding_manifest"][ordinal]["path"] == shared
    barriers = _Barriers(monkeypatch)
    barriers.cut("after-leaf-witness", occurrence=ordinal + 1)
    with pytest.raises(_ProcessCut):
        _resume_to_the_end(vault, proposed, _apply(vault, proposed))
    barriers.clear()
    _append(vault, shared, "Saved by another session.")
    done = _resume_to_the_end(vault, proposed)
    assert done["phase"] == "completed", done
    assert parse_frontmatter((vault / shared).read_text(encoding="utf-8"))[0]["project"] == "lantern"

    undone = _undo_to_the_end(vault, run_id)

    assert undone["phase"] == "compensated", undone
    assert "refused_steps" not in undone, undone["refused_steps"]
    text = (vault / shared).read_text(encoding="utf-8")
    assert parse_frontmatter(text)[0]["project"] == "harbor", text
    assert "Saved by another session." in text
    assert (vault / pages[0]).exists() and (vault / pages[1]).exists()


@pytest.mark.parametrize("surfaces", [("mcp", "cli"), ("mcp", "mcp")])
def test_a_second_undo_proposal_of_the_owner_returns_the_first_and_the_run_stays_readable(
    vault: Path, surfaces: tuple[str, str]
) -> None:
    """The owner proposes the undo of a finished relocation, then proposes it again, on another
    surface or the same one.

    It catches a second undo plan sealed for one run, which leaves `status` blocked as uncertain
    for good.
    """
    built = _buoy_vault(vault, notes=2)
    pages: list[str] = built["pages"]  # type: ignore[assignment]
    with request_scope(owner_principal(surface=surfaces[0])):
        proposed = propose_relocation(vault, pages=pages[:1])
        assert _resume_to_the_end(vault, proposed, _apply(vault, proposed))["phase"] == "completed"
    run_id = str(proposed["run_id"])
    with request_scope(owner_principal(surface=surfaces[0])):
        first = curation.propose_compensation(vault, run_id=run_id)
    with request_scope(owner_principal(surface=surfaces[1])):
        second = curation.propose_compensation(vault, run_id=run_id)
        status = curation.status(vault, run_id=run_id)

    assert second["plan_id"] == first["plan_id"], (first, second)
    assert second["plan_fingerprint"] == first["plan_fingerprint"]
    assert len(_undo_plans(vault, run_id)) == 1
    assert status["phase"] == "proposed" and status.get("error_code") is None, status
    with request_scope(owner_principal(surface=surfaces[1])):
        undone = curation.apply_compensation(
            vault, run_id=run_id, plan_id=second["plan_id"],
            expected_plan_fingerprint=second["plan_fingerprint"], why="Undo the relocation.",
        )
        while undone["phase"] == "executing":
            undone = curation.resume(vault, run_id=run_id, plan_id=second["plan_id"])
    assert undone["phase"] == "compensated", undone
    assert (vault / pages[0]).exists()


@pytest.mark.parametrize("first_by", ["client", "owner"])
def test_a_second_undo_proposal_under_another_view_is_refused_and_names_the_proposer_only_to_the_owner(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, first_by: str
) -> None:
    """A client relocates a note; the client proposes the undo and then the owner does, or the
    owner first and then the client.

    It catches a second undo plan sealed for one run under another view, which leaves `status`
    blocked as uncertain for good, a refusal that does not say where the undo stands, and one that
    names the proposer to a connector.
    """
    client, paths, proposed, _hidden = _withheld_linker(vault, tmp_path, monkeypatch)
    run_id = str(proposed["run_id"])
    owner = owner_principal(surface="mcp")
    with request_scope(client):
        assert _resume_to_the_end(vault, proposed, _approve(vault, proposed))["phase"] == "completed"
    first_caller, second_caller = (client, owner) if first_by == "client" else (owner, client)
    with request_scope(first_caller):
        first = curation.propose_compensation(vault, run_id=run_id)
    with request_scope(second_caller), pytest.raises(curation.CurationError) as refused:
        curation.propose_compensation(vault, run_id=run_id)
    with request_scope(owner):
        status = curation.status(vault, run_id=run_id)
    with request_scope(first_caller):
        again = curation.propose_compensation(vault, run_id=run_id)

    assert refused.value.code == "CURATION_RUN_OTHER_VIEW", refused.value
    assert "an undo of this run is already proposed under another view" in refused.value.reason
    if first_by == "client":
        assert "the connector 'writer'" in refused.value.reason, refused.value.reason
    else:
        assert "connector" not in refused.value.reason and "surface" not in refused.value.reason
    assert len(_undo_plans(vault, run_id)) == 1
    assert status["phase"] == "proposed" and status.get("error_code") is None, status
    assert again["plan_id"] == first["plan_id"]
    assert not (vault / paths["page"]).exists()


def test_the_end_of_a_run_reads_the_links_to_every_moved_page_in_one_inbound_read(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A run that moves four pages reports the links still on their old paths when it ends.

    It catches one inbound read per moved page, each a store query or a freshness walk of the
    vault, for a run that may move many pages.
    """
    from evermatter import vault as vault_module

    built = _buoy_vault(vault, notes=4)
    pages: list[str] = built["pages"]  # type: ignore[assignment]
    proposed = propose_relocation(vault, pages=pages)
    plan = curation.CurationStore(vault).load_plan(str(proposed["run_id"]))
    assert _resume_to_the_end(vault, proposed, _apply(vault, proposed))["phase"] == "completed"
    _append(vault, built["overview"], f"- {_link(pages[2])}")  # type: ignore[arg-type]
    real = vault_module.find_inbound_wikilinks_many
    reads: list[list[str]] = []

    def counted(root, targets, **keywords):  # noqa: ANN001, ANN003, ANN202 - the index's own signature
        reads.append(list(targets))
        return real(root, targets, **keywords)

    monkeypatch.setattr(vault_module, "find_inbound_wikilinks_many", counted)
    moved = [step for step in plan["steps"] if step["kind"] == "move"]

    rows = curation._residual_links(vault, plan, moved)  # noqa: SLF001 - the run's last read

    assert len(moved) == 4
    assert len(reads) == 1 and sorted(reads[0]) == sorted(pages), reads
    assert rows == [{"path": built["overview"], "links": pages[2]}], rows


def test_a_link_batch_that_raised_after_its_witness_with_a_page_rolled_back_finishes_the_links(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The leaf's link batch commits the step's witness, then raises with a linking page rolled
    back to its old bytes.

    It catches a step recorded committed from a witness that a raise left, with a link still on
    the moved page's old path.
    """
    from evermatter.vault import BatchTargetSummary, BatchWriteError

    built = _buoy_vault(vault, notes=2)
    pages: list[str] = built["pages"]  # type: ignore[assignment]
    overview: str = built["overview"]  # type: ignore[assignment]
    proposed = propose_relocation(vault, pages=pages[:1])
    landed = _landed(vault, str(proposed["run_id"]))
    before = (vault / overview).read_bytes()
    real = move_file.batch_atomic_write

    def rolled_back_in_part(writes, **keywords):  # noqa: ANN001, ANN003, ANN202 - the leaf's own batch signature
        result = real(writes, **keywords)
        if any(write.path.as_posix().endswith(overview) for write in writes):
            (vault / overview).write_bytes(before)
            raise BatchWriteError("BATCH_ROLLBACK_INCOMPLETE", BatchTargetSummary(1, (overview,), 0), False)
        return result

    with monkeypatch.context() as failing:
        failing.setattr(move_file, "batch_atomic_write", rolled_back_in_part)
        first = _apply(vault, proposed)
    result = _resume_to_the_end(vault, proposed, first)

    assert result["phase"] == "completed", result
    assert result["user_summary"].startswith("1 of 1 pages moved."), result["user_summary"]
    assert _link(landed[pages[0]]) in (vault / overview).read_text(encoding="utf-8")
    assert _broken(vault, pages) == set()


def test_an_undo_whose_forward_record_cannot_be_read_refuses_only_that_move_back(vault: Path) -> None:
    """The intent record of one of two moves is damaged after the run, before its undo.

    It catches an undo that cannot be proposed at all for one unreadable record, so no page of
    the run can be moved back, and one that moves that page back without the record's links.
    """
    built = _buoy_vault(vault, notes=2)
    pages: list[str] = built["pages"]  # type: ignore[assignment]
    proposed = propose_relocation(vault, pages=pages)
    run_id = str(proposed["run_id"])
    assert _resume_to_the_end(vault, proposed, _apply(vault, proposed))["phase"] == "completed"
    landed = _landed(vault, run_id)
    store = curation.CurationStore(vault)
    plan = store.load_plan(run_id)
    [first] = [
        curation.operation_id(str(proposed["plan_id"]), ordinal, step["step_id"])
        for ordinal, step in enumerate(plan["steps"])
        if step["kind"] == "move" and step["args"]["old_path"] == pages[0]
    ]
    record = store.rename_intent_path(run_id, first)
    record.write_text("{not a record", encoding="utf-8")

    undone = _undo_to_the_end(vault, run_id)

    assert undone["phase"] == "compensated", undone
    assert undone["user_summary"].startswith("1 of 2 pages moved back, 1 refused"), undone["user_summary"]
    [row] = undone["refused_steps"]["shown"]
    assert row["code"] == "RELOCATE_RECORD_UNREADABLE" and row["path"] == landed[pages[0]], row
    assert (vault / landed[pages[0]]).exists() and (vault / pages[1]).exists()
    assert _broken(vault, [*pages, *landed.values()]) == set()


def test_a_cause_that_cleared_before_a_resume_after_the_pending_limit_moves_the_page(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A move's leaf fails once on a disk fault, which then clears; the run resumes after the
    pending limit.

    It catches a step refused for good on a cause that cleared, without being tried again.
    """
    built = _buoy_vault(vault, notes=2)
    pages: list[str] = built["pages"]  # type: ignore[assignment]
    proposed = propose_relocation(vault, pages=pages)
    real = move_file.move_file
    faults = {"left": 1}

    def faulty_once(*arguments, **keywords):  # noqa: ANN002, ANN003, ANN202 - the leaf's own signature
        if not keywords.get("validate_only") and keywords.get("old_path") == pages[0] and faults["left"]:
            faults["left"] -= 1
            raise OSError("the disk did not answer once")
        return real(*arguments, **keywords)

    monkeypatch.setattr(move_file, "move_file", faulty_once)
    held = _apply(vault, proposed)
    assert held["phase"] == "executing" and faults["left"] == 0, held
    _limit_passed(monkeypatch)

    result = _resume_to_the_end(vault, proposed)

    assert result["phase"] == "completed", result
    assert "refused_steps" not in result, result["refused_steps"]
    assert result["user_summary"].startswith("2 of 2 pages moved."), result["user_summary"]
    assert not (vault / pages[0]).exists() and not (vault / pages[1]).exists()
    assert _broken(vault, pages) == set()


def test_a_cause_that_follows_another_after_the_pending_limit_starts_its_own_clock(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A move's leaf fails on one disk fault past the pending limit, and the next attempt stops
    for another cause.

    It catches a clock that counts from the first stop of any cause, which refuses a step at once
    for a cause that has just begun.
    """
    built = _buoy_vault(vault, notes=2)
    pages: list[str] = built["pages"]  # type: ignore[assignment]
    proposed = propose_relocation(vault, pages=pages[:1])
    real = move_file.move_file
    faults = ["disk"]

    def faulty(*arguments, **keywords):  # noqa: ANN002, ANN003, ANN202 - the leaf's own signature
        if not keywords.get("validate_only") and faults:
            if faults.pop(0) == "disk":
                raise OSError("the disk did not answer once")
            raise OpError("INDEX_WARMING", "the index is still warming up", details={"status": "retryable"})
        return real(*arguments, **keywords)

    monkeypatch.setattr(move_file, "move_file", faulty)
    held = _apply(vault, proposed)
    assert held["phase"] == "executing", held
    assert held["stopped"]["code"] == "CURATION_RETRYABLE_FAILURE", held["stopped"]
    _limit_passed(monkeypatch)
    faults.append("warming")

    again = _maintain(vault, "resume", run_id=proposed["run_id"], plan_id=proposed["plan_id"])

    assert again["phase"] == "executing" and "refused_steps" not in again, again
    assert again["stopped"]["code"] == "INDEX_WARMING", again["stopped"]
    result = _resume_to_the_end(vault, proposed, again)
    assert result["phase"] == "completed" and "refused_steps" not in result, result
    assert not (vault / pages[0]).exists()


def test_a_crash_finish_rewrites_a_changed_generated_source_index_as_the_move_does(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The generated index of the Sources links the moved note. The process ends after the rename,
    and a capture adds a line to the index before the run resumes.

    It catches a resume that takes the generated index for captured content and leaves its link on
    the old path, where the move itself rewrites it.
    """
    built = _buoy_vault(vault, notes=2)
    pages: list[str] = built["pages"]  # type: ignore[assignment]
    index = _write(vault, "Knowledge Base/Sources/index.md", f"# Sources\n\n- {_link(pages[0])}\n")
    proposed = propose_relocation(vault, pages=pages[:1])
    landed = _landed(vault, str(proposed["run_id"]))
    barriers = _Barriers(monkeypatch)
    barriers.cut("move-after-rename")
    with pytest.raises(_ProcessCut):
        _apply(vault, proposed)
    barriers.clear()
    _append(vault, index, "- a capture added meanwhile")

    result = _resume_to_the_end(vault, proposed)

    assert result["phase"] == "completed", result
    text = (vault / index).read_text(encoding="utf-8")
    assert _link(landed[pages[0]]) in text and _link(pages[0]) not in text, text
    assert "- a capture added meanwhile" in text
    assert _broken(vault, pages) == set()


def test_a_crash_finish_rewrites_a_source_that_changed_since_as_the_move_does(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A Source that cites the moved note gets a new line in its text after the rename, before
    the run resumes.

    It catches a resume that leaves the Source's link on the old path though its approved rewrite
    still applies, or that rewrites the captured text beyond the link.
    """
    built = _buoy_vault(vault, notes=2)
    pages: list[str] = built["pages"]  # type: ignore[assignment]
    shared: str = built["shared"]  # type: ignore[assignment]
    proposed = propose_relocation(vault, pages=pages[:1])
    landed = _landed(vault, str(proposed["run_id"]))
    barriers = _Barriers(monkeypatch)
    barriers.cut("move-after-rename")
    with pytest.raises(_ProcessCut):
        _apply(vault, proposed)
    barriers.clear()
    _append(vault, shared, "A reading added later.")
    saved = (vault / shared).read_text(encoding="utf-8")

    result = _resume_to_the_end(vault, proposed)

    assert result["phase"] == "completed", result
    text = (vault / shared).read_text(encoding="utf-8")
    assert text == saved.replace(f'"{_link(pages[0])}"', f'"{_link(landed[pages[0]])}"', 1), text
    assert _broken(vault, pages) == set()


def test_a_crash_finish_leaves_a_new_linker_the_caller_cannot_write_or_see(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A client's move stops after the rename. Before it resumes, a page the client sees but may
    not write starts linking the old path, and the page its connector withholds adds a link too.

    It catches a resume that writes a page outside the client's write scope, or reads, writes,
    counts or names the withheld page, where the move at step time leaves both alone; each keeps a
    link that resolves through the moved page's lineage.
    """
    client, paths, proposed, _hidden = _withheld_linker(vault, tmp_path, monkeypatch)
    landed = _landed(vault, str(proposed["run_id"]))
    barriers = _Barriers(monkeypatch)
    barriers.cut("move-after-rename")
    with request_scope(client), pytest.raises(_ProcessCut):
        _approve(vault, proposed)
    barriers.clear()
    unwritable = _write(
        vault,
        f"{INSIGHTS}/Anchor log.md",
        f"---\nexomem_id: {uuid.uuid4()}\ntype: insight\nstatus: active\ncreated: 2026-04-03\n"
        f"sources: []\n---\n\n# Anchor log\n\nSee {_link(paths['page'])}.\n",
    )
    _append(vault, paths["hidden"], f"Also {_link(paths['page'])}.")
    kept = {rel: (vault / rel).read_bytes() for rel in (unwritable, paths["hidden"])}

    with request_scope(client):
        replies = [curation.resume(vault, run_id=proposed["run_id"], plan_id=proposed["plan_id"])]
        while replies[-1]["phase"] == "executing":
            replies.append(curation.resume(vault, run_id=proposed["run_id"], plan_id=proposed["plan_id"]))

    assert replies[-1]["phase"] == "completed", replies[-1]
    assert {rel: (vault / rel).read_bytes() for rel in kept} == kept
    assert _link(landed[paths["page"]]) in (vault / paths["seen"]).read_text(encoding="utf-8")
    moved = parse_frontmatter((vault / landed[paths["page"]]).read_text(encoding="utf-8"))[0]
    assert [entry["path"] for entry in moved["moved_from"]] == [paths["page"]]
    receipts = curation.CurationStore(vault).reconstruct(str(proposed["run_id"]))["receipts"]
    for shown in (*replies, receipts):
        assert "Tide chart" not in json.dumps(shown, default=str), shown

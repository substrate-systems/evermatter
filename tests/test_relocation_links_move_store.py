"""A relocation's move step in a store-mode vault: one store transaction lands the page and its links (D9).

The vault is the migration suite's generated vault in store mode with the store thread's writer
bound, as the lifecycle-writer suite runs it: a page that a commit stores has no file, so every
answer comes from the store. A kill is a `BaseException` that nothing in the step may catch. Pages
are invented; each test names the failure it catches.
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path

import pytest
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_read_write import stored, writer  # noqa: F401
from test_vault_store_write_path import served  # noqa: F401

from evermatter import curation, move_file, relocate, relocation_step
from evermatter.cli_ops import OpError
from evermatter.governance import principal
from evermatter.vault import parse_frontmatter
from evermatter.vault_store import read, write
from evermatter.vocabulary import instances

AREA = "Knowledge Base/Notes/Research/Harbor"


class _ProcessCut(BaseException):  # noqa: N818 - a process cut is not an error: nothing in the step may catch it
    """The process ends here: nothing after this point of the step runs."""


def _link(rel: str) -> str:
    return f"[[{rel.removeprefix('Knowledge Base/').removesuffix('.md')}]]"


def _put(writer, pages: dict[str, str]) -> None:  # noqa: F811
    write.commit(
        writer,
        write.StoreChange(
            write.Origin.GOVERNED,
            "Record the buoy pages.",
            puts=tuple(write.PagePut(path, text.encode("utf-8")) for path, text in pages.items()),
        ),
    )


def _text(root: Path, rel: str) -> str | None:
    """The page as the store holds it, or None when the store holds none at `rel`."""
    try:
        body = read.owned_bytes(root, rel)
    except FileNotFoundError:
        return None
    return None if body is None else body.decode("utf-8")


def _buoy_pages(writer) -> dict[str, str]:  # noqa: F811
    """A research note named apart from its title and a page that links it, both held by the store."""
    note = f"{AREA}/buoy-note-01.md"
    overview = "Knowledge Base/Notes/Insights/Buoy overview.md"
    _put(
        writer,
        {
            note: (
                f"---\nexomem_id: {uuid.uuid4()}\ntype: research-note\nstatus: active\n"
                "created: 2026-04-02\nsources: []\n---\n\n# Buoy reading 1\n\nWhat buoy reading 1 found.\n"
            ),
            overview: (
                f"---\nexomem_id: {uuid.uuid4()}\ntype: insight\nstatus: active\ncreated: 2026-04-03\n"
                f"sources: []\n---\n\n# Buoy overview\n\n- {_link(note)}\n"
            ),
        },
    )
    return {"note": note, "overview": overview}


def _propose(root: Path, pages: list[str]) -> dict[str, object]:
    proposed = relocate.propose(root, pages=pages)
    while proposed.get("next_action") == "relocate":
        proposed = relocate.propose(root, pages=pages)
    assert proposed.get("sealed"), proposed
    return proposed


def _to_the_end(root: Path, proposed: dict[str, object], first) -> dict[str, object]:  # noqa: ANN001
    result = first()
    while result["phase"] == "executing":
        result = curation.resume(root, run_id=proposed["run_id"], plan_id=proposed["plan_id"])
    return result


def _apply(root: Path, proposed: dict[str, object]) -> dict[str, object]:
    return curation.apply(
        root,
        run_id=proposed["run_id"],
        plan_id=proposed["plan_id"],
        expected_plan_fingerprint=proposed["plan_fingerprint"],
        why="Approved relocation.",
    )


def _landed(root: Path, run_id: str) -> str:
    plan = curation.CurationStore(root).load_plan(run_id)
    [move] = [step for step in plan["steps"] if step["kind"] == "move"]
    return str(move["args"]["new_path"])


def test_a_store_mode_move_lands_its_links_in_one_transaction(served, writer) -> None:  # noqa: F811
    """The plain run in a store-mode vault.

    It catches a move step that commits the page without its links, which leaves a link dangling
    until a later step.
    """
    with principal.library_scope():
        pages = _buoy_pages(writer)
        proposed = _propose(served, [pages["note"]])
        landed = _landed(served, proposed["run_id"])
        result = _to_the_end(served, proposed, lambda: _apply(served, proposed))

    assert result["phase"] == "completed", result
    assert _text(served, pages["note"]) is None
    moved = parse_frontmatter(_text(served, landed))[0]
    assert [entry["path"] for entry in moved["moved_from"]] == [pages["note"]]
    assert _link(landed) in _text(served, pages["overview"])
    assert _link(pages["note"]) not in _text(served, pages["overview"])


def _cut_inside_the_transaction(monkeypatch: pytest.MonkeyPatch) -> None:
    """The process ends inside the store transaction, after it wrote the move and the link rewrites."""
    real = write._move_page

    def then_cut(*arguments, **keywords):  # noqa: ANN002, ANN003, ANN202 - the store's own signature
        real(*arguments, **keywords)
        raise _ProcessCut("inside the store transaction")

    monkeypatch.setattr(write, "_move_page", then_cut)


def _cut_after_the_commit(monkeypatch: pytest.MonkeyPatch) -> None:
    """The process ends as soon as the store transaction has committed, before the witness."""
    real = move_file._commit_in_store

    def then_cut(*arguments, **keywords):  # noqa: ANN002, ANN003, ANN202 - the leaf's own signature
        real(*arguments, **keywords)
        raise _ProcessCut("after the store commit")

    monkeypatch.setattr(move_file, "_commit_in_store", then_cut)


def _cut_after_the_intent(monkeypatch: pytest.MonkeyPatch) -> None:
    def barrier(name: str) -> None:
        if name == "move-after-intent":
            raise _ProcessCut(name)

    monkeypatch.setattr(curation, "_fault_barrier", barrier)


@pytest.mark.parametrize(
    "cut",
    [_cut_after_the_intent, _cut_inside_the_transaction, _cut_after_the_commit],
    ids=["between-intent-and-commit", "inside-the-transaction", "after-the-commit"],
)
def test_a_kill_inside_a_store_mode_move_resumes_to_no_broken_link(
    served, writer, monkeypatch: pytest.MonkeyPatch, cut  # noqa: F811, ANN001
) -> None:
    """A store-mode process that ends between the intent record and the commit, inside the store
    transaction that lands the page and its links, or right after it committed; `status` is read
    before the run resumes. The store commits the rename and the links together, so these stand for
    the file-mode leaf's `after-rename` and mid-batch stages.

    It catches a store-mode kill that blocks as unprovable because the move wrote no intent record,
    a resume that commits the move twice, one that leaves the linking page on the old path, and a
    `status` that reports as blocked a step that `resume` finishes.
    """
    with principal.library_scope():
        pages = _buoy_pages(writer)
        proposed = _propose(served, [pages["note"]])
        landed = _landed(served, proposed["run_id"])
        with monkeypatch.context() as cutting:
            cut(cutting)
            with pytest.raises(_ProcessCut):
                _apply(served, proposed)
        status = curation.status(served, run_id=proposed["run_id"])
        assert status["phase"] != "blocked" and status["next_action"] == "resume", status
        assert status.get("error_code") is None, status
        result = _to_the_end(
            served,
            proposed,
            lambda: curation.resume(served, run_id=proposed["run_id"], plan_id=proposed["plan_id"]),
        )

    assert result["phase"] == "completed", result
    assert result["user_summary"].startswith("1 of 1 pages moved")
    assert _text(served, pages["note"]) is None
    moved = parse_frontmatter(_text(served, landed))[0]
    assert [entry["path"] for entry in moved["moved_from"]] == [pages["note"]]
    overview = _text(served, pages["overview"])
    assert overview.count(_link(landed)) == 1 and _link(pages["note"]) not in overview


def test_a_store_mode_resume_after_a_crash_before_the_commit_refuses_a_taken_destination(
    served, writer, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    """A crash between the intent record and the commit, then another session stores a page at the
    move's new path.

    It catches a resume that reads that page as the landed move and rewrites the links to it.
    """
    with principal.library_scope():
        pages = _buoy_pages(writer)
        proposed = _propose(served, [pages["note"]])
        landed = _landed(served, proposed["run_id"])
        before = _text(served, pages["overview"])
        with monkeypatch.context() as cutting:
            _cut_after_the_intent(cutting)
            with pytest.raises(_ProcessCut):
                _apply(served, proposed)
        taken = "---\ntype: note\n---\n# Taken\n\nAnother session's page.\n"
        _put(writer, {landed: taken})
        result = _to_the_end(
            served,
            proposed,
            lambda: curation.resume(served, run_id=proposed["run_id"], plan_id=proposed["plan_id"]),
        )

    assert result["phase"] == "completed", result
    assert result["user_summary"].startswith("0 of 1 pages moved, 1 refused")
    [row] = result["refused_steps"]["shown"]
    assert row["code"] == "RELOCATE_DEST_EXISTS"
    assert _text(served, pages["overview"]) == before
    assert _text(served, landed) == taken
    assert _text(served, pages["note"]) is not None


def _observed(title: str, finding: str) -> str:
    return (
        f"---\ntitle: {title}\ntype: research-note\nproject: harbor\nstatus: active\n"
        f"exomem_id: {uuid.uuid4()}\n---\n\n## Observations\n\n- [finding] {finding} #harbor\n"
    )


def _withheld_linker(
    served: Path,  # noqa: F811
    writer,  # noqa: ANN001, F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    withheld: str = "Notes/Insights/Tide chart.md",
) -> tuple[object, dict[str, str], dict[str, object]]:
    """A client whose connector withholds one insight (`withheld`, a scope's path pattern)
    relocates an inbox note that the withheld insight and one note it can see both link, in a
    store-mode vault; it can also see a note elsewhere in the project."""
    from granted_writer import grant_writer

    inbox = f"{AREA}/Inbox"
    paths = {
        "page": f"{inbox}/harbor-plan.md",
        "hidden": "Knowledge Base/Notes/Insights/Tide chart.md",
        "seen": f"{AREA}/seen-linker.md",
        "elsewhere": f"{AREA}/other.md",
    }
    _put(
        writer,
        {
            paths["page"]: _observed("Harbor Plan", "The plan."),
            paths["hidden"]: (
                f"---\nexomem_id: {uuid.uuid4()}\ntype: insight\nstatus: active\n"
                f"created: 2026-04-03\nsources: []\n---\n\n# Tide chart\n\nSee {_link(paths['page'])}.\n"
            ),
            paths["seen"]: _observed("Seen linker", f"See {_link(paths['page'])}."),
            paths["elsewhere"]: _observed("Other", "High water."),
        },
    )
    withheld_scope = "01ARZ3NDEKTSV4RRFFQ69G5GW8"
    scopes = served / "Knowledge Base/_Governance/scopes"
    scopes.mkdir(parents=True, exist_ok=True)
    (scopes / "withheld.yaml").write_text(
        f'governance_version: 1\nid: {withheld_scope}\nname: Withheld\npaths: ["{withheld}"]\n',
        encoding="utf-8",
    )
    client = grant_writer(
        served,
        tmp_path,
        monkeypatch,
        writable_paths=["Notes/Research/Harbor/**"],
        capture_paths=[inbox],
        protected=[withheld_scope],
        config_dir=tmp_path.parent,
    )("owner")
    # The grant arms a boundary that assigns no registry instance; the shipped registries stand in.
    monkeypatch.setattr(instances, "configuration", lambda _root: None)
    with principal.request_scope(client):
        proposed = _propose(served, [paths["page"]])
    return client, paths, proposed


def _nothing_withheld(root: Path, run_id: object, *replies: object) -> None:
    """No reply, diagnostics included, and no receipt names the withheld page, no step counts it
    among the pages it wrote or left, and no step is refused."""
    receipts = curation.CurationStore(root).reconstruct(str(run_id))["receipts"]
    for shown in (*replies, receipts):
        assert "Tide chart" not in json.dumps(shown, default=str), shown
    assert not [receipt for receipt in receipts if receipt.get("outcome") == "refused-kept"], receipts
    [effect] = [
        receipt["effect"] for receipt in receipts if receipt.get("outcome") in curation.COMMITTED_OUTCOMES
    ]
    assert [row["path"] for row in effect["pages"]] == [f"{AREA}/seen-linker.md"], effect


def _resumed(root: Path, client: object, proposed: dict[str, object]) -> list[dict[str, object]]:
    with principal.request_scope(client):
        replies = [curation.resume(root, run_id=proposed["run_id"], plan_id=proposed["plan_id"])]
        while replies[-1]["phase"] == "executing":
            replies.append(curation.resume(root, run_id=proposed["run_id"], plan_id=proposed["plan_id"]))
    return replies


def test_a_store_mode_census_pause_beside_a_withheld_linker_never_names_counts_or_refuses_it(
    served, writer, tmp_path: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    """A store-mode vault stores a note elsewhere in the project as bytes that are not UTF-8 text
    after the plan is sealed, and a withheld page links the moved note. The client's view cannot
    tell whether a page it cannot read is withheld, so the pause names no page.

    It catches a step that diffs every page linking the moved note, the withheld one included,
    against the pages its caller sees, takes the withheld page for a save by another session, and
    after its retries refuses the move in a reply that names that page.
    """
    client, paths, proposed = _withheld_linker(served, writer, tmp_path, monkeypatch)
    hidden = _text(served, paths["hidden"])
    repaired = _text(served, paths["elsewhere"]).encode("utf-8")
    damaged = repaired.replace(b"High water", b"High \xff water")
    write.commit(
        writer,
        write.StoreChange(
            write.Origin.GOVERNED, "Damage a page.", puts=(write.PagePut(paths["elsewhere"], damaged),)
        ),
    )

    with principal.request_scope(client):
        paused = _apply(served, proposed)

    assert paused["phase"] == "executing", paused
    assert "refused_steps" not in paused
    assert str(paused["user_summary"]).startswith(
        "A page this connection cannot see needs repair by the vault owner. "
        "The run waits until then, and resume goes on after the repair; 0 of 1 pages moved so far"
    ), paused["user_summary"]
    assert _text(served, paths["page"]) is not None

    _put(writer, {paths["elsewhere"]: repaired.decode("utf-8")})
    replies = _resumed(served, client, proposed)

    assert replies[-1]["phase"] == "completed", replies[-1]
    assert str(replies[-1]["user_summary"]).startswith("1 of 1 pages moved."), replies[-1]
    _nothing_withheld(served, proposed["run_id"], paused, *replies)
    landed = _landed(served, proposed["run_id"])
    assert _link(landed) in _text(served, paths["seen"])
    assert _text(served, paths["hidden"]) == hidden
    assert _text(served, paths["page"]) is None


def test_a_store_mode_busy_vault_beside_a_withheld_linker_never_names_counts_or_refuses_it(
    served, writer, tmp_path: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    """Other writers hold a store-mode vault just before the move commits, more times than the
    guard's retries, and a withheld page links the moved note.

    It catches a busy vault taken for a save by another session because the withheld page links
    the note, which refuses the move after the retries and names that page.
    """
    client, paths, proposed = _withheld_linker(served, writer, tmp_path, monkeypatch)
    hidden = _text(served, paths["hidden"])
    busy = relocation_step.GUARD_RETRIES + 2
    reached: list[str] = []

    def barrier(name: str) -> None:
        if name == "move-before-intent":
            reached.append(name)
            if len(reached) <= busy:
                raise OpError(
                    "MUTATION_BUSY",
                    "another writer holds the vault; retry this call",
                    details={"status": "retryable", "committed": False},
                )

    monkeypatch.setattr(curation, "_fault_barrier", barrier)
    replies: list[object] = []
    call = lambda: _apply(served, proposed)  # noqa: E731
    while True:
        try:
            with principal.request_scope(client):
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
            served, run_id=proposed["run_id"], plan_id=proposed["plan_id"]
        )

    assert len(reached) == busy + 1
    assert result["phase"] == "completed", result
    assert "refused_steps" not in result
    assert str(result["user_summary"]).startswith("1 of 1 pages moved."), result["user_summary"]
    _nothing_withheld(served, proposed["run_id"], *replies)
    assert _link(_landed(served, proposed["run_id"])) in _text(served, paths["seen"])
    assert _text(served, paths["hidden"]) == hidden


def test_a_store_mode_commit_refused_at_every_read_by_pages_the_caller_cannot_see_holds_then_refuses(
    served, writer, tmp_path: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    """Right before each commit of a call, another session stores a new withheld page that links
    the moved note, so the store refuses the commit, which binds the pages that link the note;
    the cause still holds when the step is tried again 15 minutes after it first held the step.

    It catches a step refused for good at once on a change it cannot show its caller, one held as
    busy without end, which a client retries forever, one refused after the limit without being
    tried again, and a reply or receipt that names a withheld page.
    """
    client, paths, proposed = _withheld_linker(
        served, writer, tmp_path, monkeypatch, withheld="Notes/Insights/Tide chart*.md"
    )
    real = move_file._commit_in_store
    added: list[str] = []

    def linked_meanwhile(*arguments, **keywords):  # noqa: ANN002, ANN003, ANN202 - the leaf's own signature
        added.append(f"Knowledge Base/Notes/Insights/Tide chart {len(added) + 2}.md")
        _put(
            writer,
            {
                added[-1]: (
                    f"---\nexomem_id: {uuid.uuid4()}\ntype: insight\nstatus: active\n"
                    f"created: 2026-04-03\nsources: []\n---\n\n# Tide chart\n\nSee {_link(paths['page'])}.\n"
                )
            },
        )
        return real(*arguments, **keywords)

    monkeypatch.setattr(move_file, "_commit_in_store", linked_meanwhile)
    with principal.request_scope(client):
        held = _apply(served, proposed)

    assert len(added) == relocation_step.GUARD_RETRIES + 1
    assert held["phase"] == "executing" and held["next_action"] == "resume", held
    assert "refused_steps" not in held
    assert held["stopped"]["code"] == "RELOCATE_VAULT_CHANGED", held["stopped"]
    assert held["stopped"]["reason"] == "the vault changed under this step; resume goes on"

    since = curation._pending_since
    monkeypatch.setattr(
        curation,
        "_pending_since",
        lambda state, step_id: None
        if (found := since(state, step_id)) is None
        else (found[0] + relocation_step.PENDING_LIMIT_SECONDS, found[1]),
    )
    # The cause still holds when the resume tries the step again after the limit.
    with principal.request_scope(client):
        refused = curation.resume(served, run_id=proposed["run_id"], plan_id=proposed["plan_id"])
    monkeypatch.setattr(move_file, "_commit_in_store", real)

    assert len(added) == 2 * (relocation_step.GUARD_RETRIES + 1)
    assert refused["phase"] == "completed", refused
    assert str(refused["user_summary"]).startswith("0 of 1 pages moved, 1 refused"), refused["user_summary"]
    [row] = refused["refused_steps"]["shown"]
    assert row["code"] == "RELOCATE_VAULT_CHANGED", row
    receipts = curation.CurationStore(served).reconstruct(str(proposed["run_id"]))["receipts"]
    for shown in (held, refused, receipts):
        assert "Tide chart" not in json.dumps(shown, default=str), shown
    assert _text(served, paths["page"]) is not None


def _damage(writer, rel: str, body: bytes) -> None:  # noqa: ANN001, F811
    """Another session stores bytes at `rel` that are not UTF-8 text."""
    write.commit(
        writer,
        write.StoreChange(
            write.Origin.GOVERNED,
            "Damage a page.",
            puts=(write.PagePut(rel, body.replace(b"What buoy", b"What \xff buoy")),),
        ),
    )


def test_a_store_mode_moved_page_that_is_not_text_pauses_the_run_until_it_is_repaired(
    served, writer  # noqa: F811
) -> None:
    """A store-mode vault stores the page that the plan moves as bytes that are not UTF-8 text
    after the plan is sealed.

    It catches a step that fails or refuses its move for a page that a repair makes readable,
    which leaves that page at its old path for good.
    """
    with principal.library_scope():
        pages = _buoy_pages(writer)
        proposed = _propose(served, [pages["note"]])
        landed = _landed(served, proposed["run_id"])
        repaired = _text(served, pages["note"])
        _damage(writer, pages["note"], repaired.encode("utf-8"))
        paused = _apply(served, proposed)
        _put(writer, {pages["note"]: repaired})
        result = _to_the_end(
            served,
            proposed,
            lambda: curation.resume(served, run_id=proposed["run_id"], plan_id=proposed["plan_id"]),
        )

    assert paused["phase"] == "executing" and paused["next_action"] == "resume", paused
    assert "refused_steps" not in paused
    summary = str(paused["user_summary"])
    assert summary.startswith(f"Repair {pages['note']}: it is not UTF-8 text."), summary
    assert result["phase"] == "completed", result
    assert str(result["user_summary"]).startswith("1 of 1 pages moved."), result["user_summary"]
    assert _text(served, pages["note"]) is None
    assert _link(landed) in _text(served, pages["overview"])


def test_a_store_mode_undo_of_a_page_whose_regions_do_not_rebuild_it_takes_the_changed_page_path(
    served, writer  # noqa: F811
) -> None:
    """In a store-mode vault, a page links the moved note on the line above a link to the name the
    note moves to, so its rewrite's regions do not rebuild it by position; nothing changes it
    after the move.

    It catches a record that keeps the page's full previous bytes for its undo, and an undo that
    rebuilds it by position under regions that do not rebuild it.
    """
    with principal.library_scope():
        pages = _buoy_pages(writer)
        landing = f"{AREA}/Buoy reading 1.md"
        twins = "Knowledge Base/Notes/Insights/Buoy twins.md"
        _put(
            writer,
            {
                twins: (
                    f"---\nexomem_id: {uuid.uuid4()}\ntype: insight\nstatus: active\n"
                    f"created: 2026-04-03\nsources: []\n---\n\n# Buoy twins\n\n"
                    f"- {_link(pages['note'])}\n- {_link(landing)}\n"
                )
            },
        )
        proposed = _propose(served, [pages["note"]])
        run_id = str(proposed["run_id"])
        assert _landed(served, run_id) == landing
        applied = _to_the_end(served, proposed, lambda: _apply(served, proposed))
        undo = curation.propose_compensation(served, run_id=run_id)
        assert undo.get("sealed") is not False, undo
        undone = curation.apply_compensation(
            served,
            run_id=run_id,
            plan_id=undo["plan_id"],
            expected_plan_fingerprint=undo["plan_fingerprint"],
            why="Undo the relocation.",
        )
        while undone["phase"] == "executing":
            undone = curation.resume(served, run_id=run_id, plan_id=undo["plan_id"])

    assert applied["phase"] == "completed", applied
    assert undone["phase"] == "compensated", undone
    base = curation.CurationStore(served).compensation_root(run_id)
    receipts = [
        receipt
        for entry in sorted(base.iterdir())
        if entry.is_dir()
        for receipt in curation.CompensationStore(served, run_id, entry.name).reconstruct(run_id)["receipts"]
    ]
    unrestored = {
        page
        for receipt in receipts
        if receipt.get("outcome") in curation.COMMITTED_OUTCOMES
        for page in (receipt.get("effect") or {}).get("unrestored") or ()
    }
    assert unrestored == {twins}, receipts
    assert "before_text" not in json.dumps(receipts) and "# Buoy twins" not in json.dumps(receipts)
    text = _text(served, twins)
    assert text.count(_link(pages["note"])) == 2 and _link(landing) not in text
    assert _text(served, pages["note"]) is not None


def test_a_store_mode_call_whose_store_deadline_passed_starts_no_further_step(
    served, writer, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    """A connector request in a store-mode vault answers by the store's acknowledgement deadline:
    once it has passed, the call starts no step and answers with its progress and `retry_after`.

    It catches a call that the store thread runs on after its caller stopped waiting.
    """
    import time

    from evermatter import request_budget, writer_lease

    with principal.library_scope():
        pages = _buoy_pages(writer)
        proposed = _propose(served, [pages["note"]])
        # A connector request, whose connector stops listening at its budget's end. The store
        # thread's own trigger is proved in `test_relocate_store_calls`.
        token = request_budget.set_current(request_budget.RequestBudget(seconds=120))
        try:
            with monkeypatch.context() as passed:
                passed.setattr(
                    writer_lease,
                    "acknowledgement_budget_deadline",
                    lambda *_args, **_kwargs: time.monotonic() - 1.0,
                )
                applied = _apply(served, proposed)
        finally:
            request_budget.reset_current(token)
        receipts = curation.CurationStore(served).reconstruct(proposed["run_id"])["receipts"]
        still = _text(served, pages["note"])
        result = _to_the_end(
            served,
            proposed,
            lambda: curation.resume(served, run_id=proposed["run_id"], plan_id=proposed["plan_id"]),
        )

    assert applied["next_action"] == "resume" and applied["retry_after"] == 0, applied
    assert applied["progress"] == {"steps": 1, "committed": 0, "this_call": 0}
    assert receipts == [] and still is not None
    assert result["phase"] == "completed", result
    assert _text(served, pages["note"]) is None


def test_a_store_mode_save_to_the_moved_page_between_its_intent_and_its_commit_is_kept(
    served, writer, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    """Another session stores the moved page after its step wrote the intent record and before
    the store commit.

    It catches a step that answers uncertain for a page that is still at its old path, which
    wedges the run for good, and a move that drops the save.
    """
    saved: list[str] = []
    with principal.library_scope():
        pages = _buoy_pages(writer)
        proposed = _propose(served, [pages["note"]])
        landed = _landed(served, proposed["run_id"])

        def save_once(name: str) -> None:
            if name == "move-after-intent" and not saved:
                saved.append(_text(served, pages["note"]) + "\nSaved inside the commit window.\n")
                _put(writer, {pages["note"]: saved[-1]})

        monkeypatch.setattr(curation, "_fault_barrier", save_once)
        result = _to_the_end(served, proposed, lambda: _apply(served, proposed))

    assert saved, "the barrier never ran"
    assert result["phase"] == "completed", result
    assert result["user_summary"].startswith("1 of 1 pages moved."), result["user_summary"]
    assert _text(served, pages["note"]) is None
    moved = _text(served, landed)
    assert "Saved inside the commit window." in moved
    assert [entry["path"] for entry in parse_frontmatter(moved)[0]["moved_from"]] == [pages["note"]]
    assert _link(landed) in _text(served, pages["overview"])


def test_a_store_mode_cause_that_cleared_before_a_resume_after_the_pending_limit_moves_the_page(
    served, writer, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    """A move's leaf fails once on a disk fault, which then clears; the run resumes after the
    pending limit.

    It catches a step refused for good on a cause that cleared, without being tried again.
    """
    real = move_file.move_file
    faults = {"left": 1}

    def faulty_once(*arguments, **keywords):  # noqa: ANN002, ANN003, ANN202 - the leaf's own signature
        if not keywords.get("validate_only") and faults["left"]:
            faults["left"] -= 1
            raise OSError("the disk did not answer once")
        return real(*arguments, **keywords)

    with principal.library_scope():
        pages = _buoy_pages(writer)
        proposed = _propose(served, [pages["note"]])
        landed = _landed(served, proposed["run_id"])
        monkeypatch.setattr(move_file, "move_file", faulty_once)
        held = _apply(served, proposed)
        assert held["phase"] == "executing" and faults["left"] == 0, held
        since = curation._pending_since
        monkeypatch.setattr(
            curation,
            "_pending_since",
            lambda state, step_id: None
            if (found := since(state, step_id)) is None
            else (found[0] + relocation_step.PENDING_LIMIT_SECONDS, found[1]),
        )
        result = _to_the_end(
            served,
            proposed,
            lambda: curation.resume(served, run_id=proposed["run_id"], plan_id=proposed["plan_id"]),
        )

    assert result["phase"] == "completed", result
    assert "refused_steps" not in result, result["refused_steps"]
    assert result["user_summary"].startswith("1 of 1 pages moved."), result["user_summary"]
    assert _text(served, pages["note"]) is None
    assert _link(landed) in _text(served, pages["overview"])


def test_a_store_mode_field_edit_whose_page_is_saved_before_its_receipt_can_still_be_undone(
    served, writer, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    """The relocation's project correction of a Source commits, the process ends before its
    receipt, and another session stores the Source before the run resumes.

    It catches an undo that takes the field's after value from bytes read again at recovery, which
    a save since makes unreadable as the edit's own, so the whole relocation can never be undone.
    """
    registry = served / "Knowledge Base/_Schema/project-keys.yaml"
    registry.parent.mkdir(parents=True, exist_ok=True)
    registry.write_text(
        "projects:\n  harbor:\n    folder: Harbor\n    category: product\n"
        "  lantern:\n    folder: Lantern\n    category: product\n",
        encoding="utf-8",
    )
    note = f"{AREA}/buoy-note-01.md"
    source = "Knowledge Base/Sources/Articles/2026-04-01-buoy-log-01.md"
    cut = {"at": None, "seen": 0}

    def barrier(name: str) -> None:
        if name == "after-leaf-witness":
            cut["seen"] += 1
            if cut["seen"] == cut["at"]:
                raise _ProcessCut(name)

    with principal.library_scope():
        _put(
            writer,
            {
                source: (
                    "---\ntype: source\nsource_type: article\ncaptured: 2026-04-01\nproject: harbor\n"
                    f'ingested_into:\n  - "{_link(note)}"\n---\n\n# Source: Buoy log 1\n\nReadings logged.\n'
                ),
                note: (
                    f"---\nexomem_id: {uuid.uuid4()}\ntype: research-note\nstatus: active\nproject: harbor\n"
                    f'created: 2026-04-02\nsources:\n  - "{_link(source)}"\n---\n\n# Buoy reading 1\n\n'
                    "What buoy reading 1 found.\n"
                ),
            },
        )
        proposed = relocate.propose(served, pages=[note], to_project="lantern")
        while proposed.get("next_action") == "relocate":
            proposed = relocate.propose(served, pages=[note], to_project="lantern")
        assert proposed.get("sealed"), proposed
        run_id = str(proposed["run_id"])
        plan = curation.CurationStore(served).load_plan(run_id)
        [ordinal] = [
            ordinal
            for ordinal, binding in enumerate(plan["binding_manifest"])
            if isinstance(binding.get("prepared", {}).get("field_bound"), dict)
        ]
        assert plan["binding_manifest"][ordinal]["path"] == source
        cut["at"] = ordinal + 1
        monkeypatch.setattr(curation, "_fault_barrier", barrier)
        with pytest.raises(_ProcessCut):
            _to_the_end(served, proposed, lambda: _apply(served, proposed))
        cut["at"] = None
        _put(writer, {source: _text(served, source) + "\nSaved by another session.\n"})
        done = _to_the_end(
            served, proposed, lambda: curation.resume(served, run_id=run_id, plan_id=proposed["plan_id"])
        )
        assert done["phase"] == "completed", done

        undo = curation.propose_compensation(served, run_id=run_id)
        undone = curation.apply_compensation(
            served, run_id=run_id, plan_id=undo["plan_id"],
            expected_plan_fingerprint=undo["plan_fingerprint"], why="Undo the relocation.",
        )
        while undone["phase"] == "executing":
            undone = curation.resume(served, run_id=run_id, plan_id=undo["plan_id"])

    assert undone["phase"] == "compensated", undone
    assert "refused_steps" not in undone, undone["refused_steps"]
    text = _text(served, source)
    assert parse_frontmatter(text)[0]["project"] == "harbor", text
    assert "Saved by another session." in text
    assert _text(served, note) is not None

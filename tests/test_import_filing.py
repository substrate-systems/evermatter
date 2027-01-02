"""The cell files a registered import stage by itself and carries on exactly once.

OpenSpec file-imports-on-the-cell, groups 3.1 and 3.2. The vault is a temporary one with a real stage, and the
filer calls `adoption_studio file` through the real dispatcher. Each test names the failure it catches.
"""
from __future__ import annotations

import json
import shutil
import threading
import time
from pathlib import Path

import pytest
import test_adoption_consume as consume
from test_adoption_series import _window

from evermatter import (
    adoption_plan,
    adoption_run,
    auth_sessions,
    cli_ops,
    cloud_import_job,
    commands,
    import_filing,
    import_stage,
    write_intake,
    writer_lease,
)
from evermatter.governance import principal as principal_module

CELL = "abcdefghijklmnop"
FILES = {"a.md": b"# A\n", "b.md": b"# B\n", "paper.pdf": consume.PDF}


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    return consume._vault(tmp_path)


@pytest.fixture(autouse=True)
def _private_journal_folder(tmp_path, monkeypatch):
    monkeypatch.setattr("evermatter.machine_paths.journal_home", lambda name: tmp_path / "user-state")
    yield
    writer_lease.reset_managers_for_tests()


@pytest.fixture
def cloud_cell(monkeypatch):
    monkeypatch.setenv("EVERMATTER_CLOUD_CELL", "1")
    monkeypatch.setenv("EVERMATTER_CLOUD_CELL_ID", CELL)
    monkeypatch.setenv("EVERMATTER_CLOUD_CELL_TOKEN", "t" * 64)  # the serving cell holds its bearer; only it may file as the owner


def _stage(vault: Path, *, filing: str | None = "cell", files: dict[str, bytes] = FILES) -> str:
    import_id = _window(vault, files, series=list(files))
    if filing is not None:
        (vault / "_Imports" / import_id / import_stage.SERIES_FILE).write_text(json.dumps(
            {"label": "Field Notes", "paths": list(files), "filing": filing, "origin": {"browser_family": "cli"}}))
    return import_id


def _owner() -> dict:
    return write_intake.principal_record(principal_module.owner_principal(surface="library"))


def _wait_for(vault: Path, import_id: str, state: str, seconds: float = 120.0) -> dict:
    deadline = time.monotonic() + seconds
    view = import_filing.read_view(vault, import_id)
    while view["state"] != state and time.monotonic() < deadline:
        time.sleep(0.2)
        view = import_filing.read_view(vault, import_id)
    return view


def _sources(vault: Path) -> list[Path]:
    return sorted(path for path in (vault / "Knowledge Base" / "Sources").rglob("*.md") if path.name != "index.md")


def test_a_registered_stage_is_filed_with_no_client_call(vault: Path) -> None:
    import_id = _stage(vault)
    filer = import_filing.start(vault)
    try:
        assert filer.register(import_id, principal=_owner(), surface=None)
        view = _wait_for(vault, import_id, "done")
    finally:
        import_filing.stop(vault)

    assert view["state"] == "done"
    assert view["progress"]["filed"] == len(FILES)
    assert len(_sources(vault)) == len(FILES)


def _drive(filer: import_filing.Filer, import_id: str, *, calls: int = 40) -> None:
    """Make the filer's calls on one stage in turn, as its thread does, until the stage leaves the list."""
    for _ in range(calls):
        if filer.run_once(import_id) is None:
            return
    raise AssertionError("the stage was still on the list after the calls")


def _file_call(vault: Path, import_id: str, **arguments) -> dict:
    """An agent's own `file` call, through the dispatcher, as the local owner."""
    command = write_intake.command_named("adoption_studio")
    with principal_module.request_scope(principal_module.local_owner_principal(surface="mcp")):
        return writer_lease.invoke_command(
            command, vault, action="file", path=f"_Imports/{import_id}", **arguments)


@pytest.fixture
def one_step_calls(monkeypatch):
    """A call budget so short that each `file` call runs one lifecycle step, so a stage takes many calls."""
    monkeypatch.setenv("EVERMATTER_MCP_REQUEST_BUDGET_SECONDS", "1")


def test_a_cloud_stage_that_asks_the_cell_to_file_is_found_at_start_and_filed(vault: Path, cloud_cell) -> None:
    """The Cloud import ends with the cell starting: the series file alone must be enough, with no agent present."""
    import_id = _stage(vault, filing="cell")
    _stage(vault, filing=None)  # a stage that did not ask stays for the assistant

    filer = import_filing.start(vault)
    try:
        view = _wait_for(vault, import_id, "done")
    finally:
        import_filing.stop(vault)

    assert view["state"] == "done" and view["progress"]["filed"] == len(FILES)
    assert len(_sources(vault)) == len(FILES)  # the stage that did not ask is not filed
    assert filer.running is False


def test_a_series_file_is_not_registered_outside_the_cell_it_was_imported_for(vault: Path) -> None:
    """Without the Cloud cell's own binding the stage has no owner to file as: it stays staged, not filed as someone."""
    import_id = _stage(vault, filing="cell")

    filer = import_filing.Filer(vault)
    filer.scan()

    view = import_filing.read_view(vault, import_id)
    assert view["state"] == "unknown" and view["progress"] is None and view["needs"] == []


def test_a_crash_after_the_cell_committed_a_call_repeats_it_under_its_identity_and_files_each_file_once(
    vault: Path, cloud_cell, one_step_calls, monkeypatch,
) -> None:
    """The filer dies after a call committed and before it recorded the reply: a new identity would file twice."""
    import_id = _stage(vault)
    seen: list[str] = []
    real = writer_lease.invoke_command

    class Died(BaseException):
        """The process ends: nothing after the call runs."""

    def dies_after_the_second_call(*args, **kwargs):
        seen.append(kwargs["idempotency_key"])
        result = real(*args, **kwargs)
        if len(seen) == 2:
            raise Died
        return result

    monkeypatch.setattr(writer_lease, "invoke_command", dies_after_the_second_call)
    first = import_filing.Filer(vault)
    first.register(import_id, principal=_owner(), surface=None)
    with pytest.raises(Died):
        _drive(first, import_id)
    stored = import_filing.read_record(vault, import_id)
    assert stored["call"]["seq"] == 2 and stored["state"] == "working"

    second = import_filing.Filer(vault)  # the restart
    second.scan()
    _drive(second, import_id)

    assert seen[:3] == [f"import-file:{import_id}:{n}" for n in (1, 2, 2)]
    pages = [path.read_text(encoding="utf-8") for path in _sources(vault)]
    assert len(pages) == len(FILES)
    assert len({line for page in pages for line in page.splitlines() if line.startswith("original_sha256:")}) == len(FILES)
    assert import_filing.read_view(vault, import_id)["state"] == "done"
    assert len(adoption_run.AdoptionRunStore(vault).runs_at(f"_Imports/{import_id}")) == 1


def test_an_agents_file_call_registers_the_stage_and_the_cell_finishes_it(
    vault: Path, one_step_calls, monkeypatch
) -> None:
    """The agent calls `file` once and goes away: with no registration the stage waits for a call that never comes."""
    monkeypatch.setattr(import_filing, "AGENT_QUIET_SECONDS", 1.0)  # the agent never calls again, so the quiet window is the wait
    import_id = _stage(vault, filing=None)
    filer = import_filing.start(vault)
    try:
        first = _file_call(vault, import_id)
        view = _wait_for(vault, import_id, "done")
    finally:
        import_filing.stop(vault)

    assert first["filing"] == "working"
    assert view["state"] == "done" and len(_sources(vault)) == len(FILES)
    assert filer.running is False


def test_a_foreground_file_call_and_the_filer_share_one_run_and_file_each_file_once(vault: Path, one_step_calls) -> None:
    """The agent keeps calling while the filer works: a second run, or a file filed in both, would show here."""
    import_id = _stage(vault, filing=None)
    import_filing.start(vault)
    try:
        reply = _file_call(vault, import_id)
        while reply["filing"] == "working":
            reply = _file_call(vault, import_id)
        view = _wait_for(vault, import_id, "done")
    finally:
        import_filing.stop(vault)

    assert reply["filing"] == "done" and view["state"] == "done"
    assert len(_sources(vault)) == len(FILES)
    assert len(adoption_run.AdoptionRunStore(vault).runs_at(f"_Imports/{import_id}")) == 1


def test_the_filer_stands_aside_while_an_agent_files_the_stage_and_files_it_once_the_agent_stops(
    vault: Path, one_step_calls, monkeypatch
) -> None:
    """Catches a filer that takes the boundary between an agent's calls: each of its calls ends after one turn for the
    agent that waits, and pays the fixed cost of a call again, so the two together file slower than the agent alone.
    It also catches a view that parks the stage for it, or stamps the record again for each wake of the filer."""
    monkeypatch.setattr(import_filing, "AGENT_QUIET_SECONDS", 1.5)
    import_id = _stage(vault, filing=None)
    import_filing.start(vault)
    try:
        replies = [_file_call(vault, import_id), _file_call(vault, import_id)]
        time.sleep(0.5)  # the filer was woken by each call, and would have taken the boundary by now
        record = import_filing.read_record(vault, import_id)
        view = import_filing.read_view(vault, import_id)
        time.sleep(0.5)
        later = import_filing.read_record(vault, import_id)
        done = _wait_for(vault, import_id, "done", seconds=60)  # the agent stops calling; the quiet window passes
        after = import_filing.read_record(vault, import_id)
        finished = import_filing.read_view(vault, import_id)
    finally:
        import_filing.stop(vault)

    assert [reply["filing"] for reply in replies] == ["working", "working"]
    assert record["seq"] == 0  # the filer made no call while the agent filed
    assert later["as_of"] == record["as_of"]  # and stamped no record for the wait
    assert view["state"] == "working" and view["stop"] is None and view["needs"] == []
    assert view["note"] == import_filing.AGENT_FILING_NOTE
    # The agent's own counts are the view's: its reply, no staler than a filer call's would be.
    expected = {key: replies[-1]["progress"][key] for key in ("filed", "skipped_duplicates", "failed")}
    assert record["progress"] == expected
    assert view["progress"]["filed"] == expected["filed"]
    assert done["state"] == "done" and after["seq"] > 0  # then the cell carried the stage to its end
    assert "note" not in finished  # and the view no longer says an agent files it
    assert len(_sources(vault)) == len(FILES)
    assert len(adoption_run.AdoptionRunStore(vault).runs_at(f"_Imports/{import_id}")) == 1


def test_an_agents_hand_off_with_wait_false_is_filed_at_once_and_not_after_the_quiet_window(
    vault: Path, one_step_calls, monkeypatch
) -> None:
    """Catches a hand-off that lands inside the window its earlier calls left: the filer would wait it out for nothing."""
    monkeypatch.setattr(import_filing, "AGENT_QUIET_SECONDS", 600.0)
    import_id = _stage(vault, filing=None)
    import_filing.start(vault)
    try:
        _file_call(vault, import_id)
        waiting = import_filing.read_view(vault, import_id)
        _file_call(vault, import_id, wait=False)
        done = _wait_for(vault, import_id, "done", seconds=30)
    finally:
        import_filing.stop(vault)

    assert waiting["note"] == import_filing.AGENT_FILING_NOTE  # the stage was the agent's, for ten minutes
    assert done["state"] == "done" and len(_sources(vault)) == len(FILES)


def test_an_agent_that_repeats_an_earlier_call_does_not_take_the_views_counts_back_to_that_reply(vault: Path) -> None:
    """Catches a repeat of an earlier `file` call, answered with its stored reply, that writes the older counts with a new `as_of`."""
    import_id = _stage(vault, filing=None)
    filer = import_filing.Filer(vault)
    filer.register(import_id, principal=_owner(), surface=None)
    older = {"filed": 2, "skipped_duplicates": 0, "failed": 0}
    newer = {"filed": 5, "skipped_duplicates": 1, "failed": 0}
    for counts in (older, newer):
        filer.agent_began(import_id)
        filer.agent_ended(import_id, working=True, counts=counts)
    kept = import_filing.read_record(vault, import_id)

    filer.agent_began(import_id)
    filer.agent_ended(import_id, working=True, counts=older)  # the stored reply of the first call, answered again

    repeated = import_filing.read_record(vault, import_id)
    assert kept["progress"] == newer and repeated["progress"] == newer
    assert repeated["as_of"] == kept["as_of"] and repeated["calls"] == kept["calls"]


def test_the_filers_own_file_call_does_not_list_its_stage_with_itself_again(vault: Path) -> None:
    """Catches a filer whose own `file` call listed the stage again: that reset its due time, so no back-off held."""
    import_id = _stage(vault, filing=None)
    path = f"_Imports/{import_id}"
    principal = write_intake.restore_principal(_owner())
    import_filing.start(vault)
    try:
        with principal_module.request_scope(principal), writer_lease.as_background_work():
            with import_filing.agent_filing(vault, path):
                pass
        from_the_filer = import_filing.read_record(vault, import_id)
        with principal_module.request_scope(principal):
            with import_filing.agent_filing(vault, path):
                pass
        from_an_agent = import_filing.read_record(vault, import_id)
    finally:
        import_filing.stop(vault)

    assert from_the_filer is None
    assert from_an_agent is not None  # the same call from an agent lists the stage: the check above is not vacuous


def test_a_free_space_stop_parks_the_stage_and_a_later_call_resumes_it(vault: Path, monkeypatch) -> None:
    """A stage that stops for space must say so and carry on once there is room, without filing around the stop."""
    import_id = _stage(vault)
    filer = import_filing.Filer(vault)
    filer.register(import_id, principal=_owner(), surface=None)
    monkeypatch.setenv("EVERMATTER_IMPORT_RESERVE_BYTES", str(1 << 50))  # more than any volume holds

    delays = [filer.run_once(import_id) for _ in range(6)]
    parked = import_filing.read_view(vault, import_id)

    assert import_filing.SPACE_CHECK_SECONDS in delays
    assert parked["state"] == "parked" and parked["stop"]["code"] == "INSUFFICIENT_SPACE"
    assert [need["need"] for need in parked["person"]] == ["free_space"]
    (need,) = parked["needs"]
    assert need["need"] == "free_space" and need["bytes"] >= 1 << 50  # the chunk plus the reserve that the volume must hold
    assert _sources(vault) == []

    monkeypatch.delenv("EVERMATTER_IMPORT_RESERVE_BYTES")
    _drive(filer, import_id)  # the hourly check, or a file call, finds room

    assert import_filing.read_view(vault, import_id)["state"] == "done"
    assert len(_sources(vault)) == len(FILES)


@pytest.mark.parametrize("setting", ["EVERMATTER_VAULT_READ_ONLY", "EVERMATTER_CLOUD_READ_ONLY"])
def test_a_read_only_vault_parks_the_stage_for_a_later_check_and_files_it_when_the_mode_ends(
    vault: Path, monkeypatch, setting: str
) -> None:
    """A vault that serves read-only for a while must not leave the stage stopped until a person calls or a restart.

    The parked stage must also show in the read-only `held` count, or a migration would export a vault
    whose import never filed.
    """
    import_id = _stage(vault)
    filer = import_filing.Filer(vault)
    filer.register(import_id, principal=_owner(), surface=None)
    monkeypatch.setenv(setting, "1")

    delay = filer.run_once(import_id)
    parked = import_filing.read_view(vault, import_id)

    assert delay == import_filing.READ_ONLY_CHECK_SECONDS
    assert parked["state"] == "parked" and parked["stop"]["code"] == "VAULT_READ_ONLY"
    assert parked["needs"] == [{"need": "read_only"}]
    assert _sources(vault) == []
    assert import_filing.unfinished_count(vault) == 1

    monkeypatch.delenv(setting)
    _drive(filer, import_id)  # the next scheduled check finds the vault writable

    done = import_filing.read_view(vault, import_id)
    assert done["state"] == "done" and done["stop"] is None and done["needs"] == []
    assert len(_sources(vault)) == len(FILES)
    assert import_filing.unfinished_count(vault) == 0


def test_a_refusal_under_the_older_read_only_code_parks_the_stage_the_same_way(vault: Path, monkeypatch) -> None:
    """An older cell image refuses with the older code; reading it as a fault would retry for ever or fail the stage."""
    from evermatter.cli_ops import OpError

    def refused(*_args, **_kwargs):
        raise OpError("CLOUD_CELL_READ_ONLY", "this Evermatter Cloud cell is serving read-only")

    monkeypatch.setattr(adoption_run, "file", refused)
    import_id = _stage(vault)
    filer = import_filing.Filer(vault)
    filer.register(import_id, principal=_owner(), surface=None)

    delay = filer.run_once(import_id)
    parked = import_filing.read_view(vault, import_id)

    assert delay == import_filing.READ_ONLY_CHECK_SECONDS
    assert parked["state"] == "parked" and parked["needs"] == [{"need": "read_only"}]


def test_a_stage_whose_calls_move_nothing_waits_longer_and_tries_again_without_asking_for_support(
    vault: Path, monkeypatch
) -> None:
    """Catches a filer that calls again at once for ever on a stage that cannot move, or one that gives up on it for good."""
    stuck, plans = [True], []
    real_plan = adoption_run.plan

    def plan(root, **options):
        plans.append(1)
        return None if stuck[0] else real_plan(root, **options)  # a stuck plan makes no progress

    monkeypatch.setattr(adoption_run, "plan", plan)
    import_id = _stage(vault)
    filer = import_filing.Filer(vault)
    filer.register(import_id, principal=_owner(), surface=None)

    waits = []
    while len(waits) < 12:
        delay = filer.run_once(import_id)
        assert delay is not None, "a stall must not take the stage off the list"
        if delay > 0:
            waits.append(delay)
    shown = import_filing.read_view(vault, import_id)

    assert len(plans) == adoption_run.FILING_STALL_CALLS + 1 + len(waits) - 1, plans  # one call after each wait
    assert waits[:4] == [60.0, 120.0, 240.0, 480.0] and set(waits[4:]) == {import_filing.STALL_MAX_BACKOFF_SECONDS}
    assert shown["state"] == "parked" and shown["stop"]["code"] == import_filing.STOP_STALLED
    assert shown["stop"]["reason"] == f"filing made no progress in {adoption_run.FILING_STALL_CALLS + len(waits) - 1} calls; it will try again"
    assert shown["needs"] == []  # a stall is not a fault the person can mend

    stuck[0] = False  # the step moves on at a retry, and nothing needed waking
    while filer.run_once(import_id) is not None:
        pass
    done = import_filing.read_view(vault, import_id)

    assert done["state"] == "done" and done["stop"] is None and done["needs"] == []
    assert len(_sources(vault)) == len(FILES)


def _every_call_ends_for_a_waiting_writer(monkeypatch) -> None:
    """Make each step end at its first item boundary, as a writer that waits does, and the turn last no time."""
    monkeypatch.setattr(adoption_run, "_writer_waits", lambda root: True)
    monkeypatch.setattr(adoption_run, "TURN_SECONDS", 0.0)


def _file_to_done_without_a_stall(vault: Path, import_id: str, *, calls: int = 120) -> int:
    """Call the filer until the stage leaves the list; return the most calls in a row that moved nothing."""
    filer = import_filing.Filer(vault)
    filer.register(import_id, principal=_owner(), surface=None)
    unmoved = 0
    for _ in range(calls):
        if filer.run_once(import_id) is None:
            break
        unmoved = max(unmoved, import_filing.read_record(vault, import_id)["unmoved"])
    assert import_filing.read_view(vault, import_id)["state"] == "done"
    return unmoved


def test_a_read_of_many_unread_sources_under_a_waiting_writer_is_not_a_stall(vault: Path, monkeypatch) -> None:
    """Catches a filer that parks a plan whose cold read of the Sources takes more calls than the stall limit.

    The read moves no count and no planned file until it ends, so only the pages it has read show that it goes on.
    """
    sources = vault / "Knowledge Base" / "Sources"
    for number in range(adoption_run.FILING_STALL_CALLS + 4):
        page = sources / f"earlier-{number}.md"
        page.write_text(
            f"---\nimported_from: Elsewhere/earlier-{number}.md\noriginal_sha256: {number:064x}\ncaptured: 2026-10-27\n---\n# E\n",
            encoding="utf-8")
    # A page whose change time is within the racy window is read again at every pass, and `os.utime` cannot move the
    # change time, so the window is closed for the test: each page read is a page the process remembers.
    monkeypatch.setattr(adoption_plan, "_RACY_NS", 0)
    adoption_plan._SOURCE_PAGES.clear()  # a process that has read no Source yet
    monkeypatch.setattr(adoption_plan, "INDEX_READ_FLOOR", 1)
    _every_call_ends_for_a_waiting_writer(monkeypatch)

    unmoved = _file_to_done_without_a_stall(vault, _stage(vault))

    assert unmoved < adoption_run.FILING_STALL_CALLS, unmoved
    assert len(_sources(vault)) == len(FILES) + adoption_run.FILING_STALL_CALLS + 4


def test_a_finish_that_removes_its_staged_copies_over_many_calls_is_not_a_stall(vault: Path, monkeypatch) -> None:
    """Catches a filer that parks a `finish` whose removals take more calls than the stall limit.

    A removed copy changes no count and not the page's phase, so only the copies settled show that `finish` goes on.
    """
    files = {f"note-{number}.md": f"# Note {number}\n".encode() for number in range(adoption_run.FILING_STALL_CALLS + 3)}
    _every_call_ends_for_a_waiting_writer(monkeypatch)

    unmoved = _file_to_done_without_a_stall(vault, _stage(vault, files=files))

    assert unmoved < adoption_run.FILING_STALL_CALLS, unmoved
    assert len(_sources(vault)) == len(files)


def test_a_vault_with_no_knowledge_base_is_created_by_the_filer_and_the_stage_is_filed_once(vault: Path) -> None:
    """A first Home import on a new cell has no Knowledge Base: `file` refuses it, and no one is there to start."""
    shutil.rmtree(vault / "Knowledge Base")
    import_id = _stage(vault)
    filer = import_filing.Filer(vault)
    filer.register(import_id, principal=_owner(), surface=None)

    _drive(filer, import_id)

    assert import_filing.read_view(vault, import_id)["state"] == "done"
    assert len(_sources(vault)) == len(FILES)
    assert len(adoption_run.AdoptionRunStore(vault).runs_at(f"_Imports/{import_id}")) == 1


def test_a_stage_that_was_discarded_ends_discarded(vault: Path, cloud_cell) -> None:
    """A stage the person discarded must leave the list, not be refiled from its record at every start."""
    import_id = _stage(vault)
    filer = import_filing.Filer(vault)
    filer.register(import_id, principal=_owner(), surface=None)
    cloud_import_job.discard(vault, import_id)

    import_filing.Filer(vault).scan()

    assert import_filing.read_view(vault, import_id)["state"] == "discarded"
    assert filer.run_once(import_id) is None


def test_the_filing_view_of_a_stage_with_no_record_is_unknown_and_reports_no_counts(vault: Path) -> None:
    import_id = _stage(vault, filing=None)

    reply = adoption_run.status(vault, path=f"_Imports/{import_id}", view="filing")

    assert reply["state"] == "unknown"
    assert reply["progress"] is None and "left_out" not in reply and "rate" not in reply
    assert reply["path"] == f"_Imports/{import_id}"


def test_the_filing_view_reads_the_record_alone_and_reports_the_measured_rate_once_filed_work_is_covered(
    vault: Path, one_step_calls, monkeypatch,
) -> None:
    """A client polls this view for a stage of tens of thousands of files: it may open no run, inventory or outcome."""
    import_id = _stage(vault)
    filer = import_filing.Filer(vault)
    filer.register(import_id, principal=_owner(), surface=None)
    filer.run_once(import_id)
    assert "rate" not in adoption_run.status(vault, path=f"_Imports/{import_id}", view="filing")  # one sample is no window
    while "rate" not in import_filing.read_view(vault, import_id):
        assert filer.run_once(import_id) is not None
    opened: list[str] = []
    real_open = Path.read_text
    monkeypatch.setattr(Path, "read_text", lambda self, *a, **k: opened.append(self.name) or real_open(self, *a, **k))

    reply = adoption_run.status(vault, path=f"_Imports/{import_id}", view="filing")

    assert opened == [f"{import_id}.json"]
    assert reply["state"] in ("working", "done") and reply["rate"]["files_per_minute"] > 0
    assert set(reply["progress"]) == {"total", "filed", "skipped_duplicates", "failed", "left_out", "remaining"}


def test_a_stage_filed_in_one_call_after_its_registration_shows_a_rate_and_never_0_0(vault: Path) -> None:
    """The first call's files count: with only the calls as samples, a stage that one call filed showed 0.0 files a minute."""
    import_id = _stage(vault)
    filer = import_filing.Filer(vault)
    filer.register(import_id, principal=_owner(), surface=None, fresh_stage=True)

    _drive(filer, import_id)

    view = import_filing.read_view(vault, import_id)
    assert view["state"] == "done" and view["progress"]["filed"] == len(FILES)
    assert view["rate"]["files_per_minute"] > 0


def test_a_stage_that_lists_no_manifest_reports_no_total_and_no_remaining_but_its_counts(vault: Path) -> None:
    """With no receipt the total is unknown: a total of 0 would read as nothing to file, and `remaining` as 0 would say done."""
    import_id = _stage(vault)
    (import_stage.receipt_path(vault, import_id)).unlink()
    filer = import_filing.Filer(vault)
    filer.register(import_id, principal=_owner(), surface=None)

    filer.run_once(import_id)

    progress = import_filing.read_view(vault, import_id)["progress"]
    assert progress["total"] is None and progress["remaining"] is None
    assert isinstance(progress["filed"], int)


def test_a_done_stage_lists_what_it_left_out_by_reason_and_counts_the_rest_as_remaining_none(vault: Path) -> None:
    """The person must see which files were not filed and why: `done` with no list says everything went in."""
    import_id = _stage(vault, files={**FILES, ".draft.md": b"# draft\n", "Archive/.old.md": b"# old\n"})
    filer = import_filing.Filer(vault)
    filer.register(import_id, principal=_owner(), surface=None)

    _drive(filer, import_id)

    view = import_filing.read_view(vault, import_id)
    assert view["state"] == "done" and view["needs"] == []
    assert view["left_out"] == {
        "by_reason": {"outside_run": 2},
        "items": [{"path": ".draft.md", "code": "outside_run"}, {"path": "Archive/.old.md", "code": "outside_run"}],
        "truncated": False, "files": 2,
    }
    assert view["progress"] == {
        "total": 5, "filed": len(FILES), "skipped_duplicates": 0, "failed": 0, "left_out": 2, "remaining": 0}


def test_a_done_stage_lists_at_most_100_left_out_files_and_counts_them_all(vault: Path) -> None:
    """A stage of thousands of hidden files must not put thousands of paths in a view that a client polls."""
    hidden = {f".h{n:03}.md": b"# h\n" for n in range(import_filing.LEFT_OUT_ITEMS + 1)}
    import_id = _stage(vault, files={**FILES, **hidden})
    filer = import_filing.Filer(vault)
    filer.register(import_id, principal=_owner(), surface=None)

    _drive(filer, import_id)

    left_out = import_filing.read_view(vault, import_id)["left_out"]
    assert sum(left_out["by_reason"].values()) == len(hidden)
    assert len(left_out["items"]) == import_filing.LEFT_OUT_ITEMS and left_out["truncated"] is True
    assert [item["path"] for item in left_out["items"]] == sorted(item["path"] for item in left_out["items"])


def test_the_list_of_left_out_files_can_be_read_to_its_end_also_from_an_older_record(vault: Path) -> None:
    """A count of files that nobody can name hides them: each reply leads to the next ones with the same call."""
    hidden = {f".h{n:03}.md": b"# h\n" for n in range(2 * import_filing.LEFT_OUT_ITEMS + 1)}
    import_id = _stage(vault, files={**FILES, **hidden})
    filer = import_filing.Filer(vault)
    filer.register(import_id, principal=_owner(), surface=None)
    _drive(filer, import_id)
    call = {"action": "status", "path": f"{import_stage.STAGE_DIR}/{import_id}", "view": "filing"}

    def pages() -> list[dict]:
        replies = [commands.op_adoption_studio(vault, **call)["left_out"]]
        while "next_after" in replies[-1]:
            assert repr(replies[-1]["next_after"]) in replies[-1]["note"] and replies[-1]["truncated"] is True
            replies.append(commands.op_adoption_studio(vault, **call, after=replies[-1]["next_after"])["left_out"])
        return replies

    replies = pages()
    assert [item["path"] for reply in replies for item in reply["items"]] == sorted(hidden) and len(replies) == 3
    assert replies[-1]["truncated"] is False and replies[-1]["by_reason"] == replies[0]["by_reason"]

    record = import_filing.read_record(vault, import_id)
    del record["left_out"]["next_after"]  # as an earlier release wrote it
    import_filing._write_record(vault, record)  # noqa: SLF001
    assert {item["path"] for reply in pages() for item in reply["items"]} == set(hidden)

    # Defect: after a discard the second page was empty and said that nothing followed.
    cloud_import_job.discard(vault, import_id)
    assert {item["path"] for reply in pages() for item in reply["items"]} == set(hidden)


def test_members_that_share_one_path_stay_on_one_page_of_the_left_out_list() -> None:
    """The page after a path starts past all of its members, so a page that ended among them would hide the others."""
    members = [{"path": f"a{n:03}", "code": "x"} for n in range(import_filing.LEFT_OUT_ITEMS - 1)]
    members += [{"path": "b", "code": "x"}] * 3 + [{"path": "c", "code": "x"}]

    first = import_filing._left_out_page(members)  # noqa: SLF001
    rest = import_filing._left_out_page(members, first["next_after"])  # noqa: SLF001

    assert first["items"] + rest["items"] == members and "next_after" not in rest


@pytest.mark.parametrize("proof_only", [False, True], ids=["bearer", "proof-only"])
def test_a_wake_call_after_the_login_ended_registers_the_stage_under_the_new_login_and_files_nothing_itself(
    vault: Path, cloud_cell, monkeypatch, proof_only: bool,
) -> None:
    """Home wakes a stage whose Cloud login ended: the call must resume it for the new caller and answer without filing."""
    import_id = _stage(vault)
    filer = import_filing.Filer(vault)
    cloud_owner = write_intake.principal_record(principal_module.cloud_owner_principal(CELL, surface="cloud-import"))
    filer.register(import_id, principal=cloud_owner, surface=None)
    monkeypatch.delenv("EVERMATTER_CLOUD_CELL_TOKEN")  # the cell no longer holds the login that registered the stage
    filer.run_once(import_id)
    ended = import_filing.read_view(vault, import_id)
    assert ended["state"] == "parked" and ended["stop"]["code"] == "IMPORT_FILING_LOGIN_ENDED"
    assert ended["needs"] == [{"need": "login"}]

    if proof_only:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

        from evermatter.cloud_origin import PROOF_PUBLIC_KEY_ENV

        proof_key = Ed25519PrivateKey.generate().public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        )
        monkeypatch.setenv(PROOF_PUBLIC_KEY_ENV, proof_key.decode("ascii"))
    else:
        monkeypatch.setenv("EVERMATTER_CLOUD_CELL_TOKEN", "t" * 64)
    resumed_login = principal_module.cloud_owner_principal(CELL, surface="mcp")
    callers: list[tuple[str, str | None]] = []
    real_file = adoption_run.file

    def observe_file(*args, **kwargs):
        callers.append((threading.current_thread().name, principal_module.effective_principal().issuer_family))
        return real_file(*args, **kwargs)

    monkeypatch.setattr(adoption_run, "file", observe_file)
    command = write_intake.command_named("adoption_studio")
    import_filing.start(vault)
    try:
        started = time.monotonic()
        with principal_module.request_scope(resumed_login):
            reply = writer_lease.invoke_command(
                command, vault, action="file", path=f"_Imports/{import_id}", wait=False)
        answered_in = time.monotonic() - started
        view = _wait_for(vault, import_id, "done")
    finally:
        import_filing.stop(vault)

    assert reply["state"] == "working" and reply["needs"] == [] and reply["mutated"] is False
    assert answered_in < 5
    assert set(callers) == {("exomem-import-filer", cloud_owner["issuer_family"])}
    assert view["state"] == "done" and len(_sources(vault)) == len(FILES)


def test_a_wake_call_from_a_login_the_cell_cannot_replay_refuses_and_registers_nothing(vault: Path) -> None:
    """A delegated session may be narrowed after the call: filing as it later would exceed what the owner still grants."""
    import_id = _stage(vault, filing=None)
    command = write_intake.command_named("adoption_studio")
    delegated = principal_module.local_owner_principal(surface="mcp").with_authorization_session("session-1")
    import_filing.start(vault)
    try:
        with principal_module.request_scope(delegated):
            with pytest.raises(ValueError, match="IMPORT_FILING_LOGIN_NOT_REPLAYABLE"):
                writer_lease.invoke_command(command, vault, action="file", path=f"_Imports/{import_id}", wait=False)
    finally:
        import_filing.stop(vault)

    assert import_filing.read_view(vault, import_id)["state"] == "unknown"


def test_the_filing_view_refuses_a_run_id_and_a_path_that_is_not_a_staged_folder(vault: Path) -> None:
    import_id = _stage(vault, filing=None)

    for kwargs in ({"path": "Notes"}, {"path": f"_Imports/{import_id}", "run_id": "run-1"}, {}):
        with pytest.raises(adoption_run.AdoptionRunError) as refused:
            adoption_run.status(vault, view="filing", **kwargs)
        assert refused.value.code == "IMPORT_REQUEST_INVALID"


def _ended_with_texts_left_out(vault: Path, monkeypatch, files: dict[str, bytes]) -> str:
    """A stage that ended before the repair of finished imports: its texts are saved and its record lists them as `source_differs`."""
    import_id = _stage(vault, files=files)
    filer = import_filing.Filer(vault)
    with monkeypatch.context() as earlier:
        earlier.setattr(adoption_run, "_text_source_holds", lambda *_: False)
        filer.register(import_id, principal=_owner(), surface=None)
        _drive(filer, import_id)
    import_filing._update(vault, import_id, lambda record: record.pop("compared", None) and None)
    store = adoption_run.AdoptionRunStore(vault)
    for listed in store.runs_at(f"_Imports/{import_id}"):
        run = store.load_for_update(listed["run_id"])
        for outcome in run["outcomes"].values():
            outcome.pop("compared", None)
        store.save(run)
    assert import_filing.read_view(vault, import_id)["left_out"]["by_reason"] == {"source_differs": len(files)}
    return import_id


def test_a_finished_import_compares_its_copies_over_many_calls_without_a_stall(vault: Path, monkeypatch) -> None:
    """Catches a filer that waits, or that parks an import with nothing left to file, because a comparison changes no count."""
    files = {f"note-{number}.md": f"# Note {number}\n".encode() for number in range(adoption_run.FILING_STALL_CALLS + 3)}
    import_id = _ended_with_texts_left_out(vault, monkeypatch, files)
    _every_call_ends_for_a_waiting_writer(monkeypatch)
    filer = import_filing.Filer(vault)
    filer.scan()

    unmoved, delays = 0, []
    while (delay := filer.run_once(import_id)) is not None and len(delays) < 60:
        delays.append(delay)
        unmoved = max(unmoved, import_filing.read_record(vault, import_id)["unmoved"])

    view = import_filing.read_view(vault, import_id)
    assert view["state"] == "done" and view["left_out"]["by_reason"] == {} and set(delays) == {0.0}
    assert unmoved < adoption_run.FILING_STALL_CALLS and "rate" not in view, view
    assert not any((vault / "_Imports" / import_id / name).exists() for name in files) and len(_sources(vault)) == len(files)


@pytest.mark.parametrize("answer", ("login", "refused", "warming", "stopped"))
def test_a_finished_import_keeps_its_record_when_its_copies_cannot_be_compared_now(vault: Path, monkeypatch, answer: str) -> None:
    """Catches an import with every file filed that asks the person for a login or for support, because the server could not compare."""
    import_id = _ended_with_texts_left_out(vault, monkeypatch, {"a.md": b"# A\n"})
    before = import_filing.read_view(vault, import_id)

    def invoke(*_arguments: object) -> dict:
        if answer == "stopped":
            return {"filing": "stopped", "stop": {"code": "RUN_NOT_FOUND", "reason": "gone"}, "progress": None, "person": []}
        raise cli_ops.OpError("MUTATION_WARMING" if answer == "warming" else "RUN_NOT_FOUND", "not now")

    filer = import_filing.Filer(vault)
    with monkeypatch.context() as faulty:
        if answer == "login":
            faulty.setattr(auth_sessions, "background_login_state", lambda _principal: auth_sessions.OriginLogin.NOT_VALID)
        else:
            faulty.setattr(filer, "_invoke", invoke)
        assert filer.run_once(import_id) == (import_filing._FAULT_BACKOFF_SECONDS if answer == "warming" else None)
    after = import_filing.read_view(vault, import_id)
    if answer == "login":
        assert after == before  # no call began
    assert (after["state"], after["stop"], after["needs"], after["left_out"]) == ("done", None, [], before["left_out"])

    filer.scan()
    _drive(filer, import_id)
    assert import_filing.read_view(vault, import_id)["left_out"]["by_reason"] == {}


@pytest.mark.parametrize("answer", ("login", "refused"))
def test_a_finished_import_asks_nothing_when_its_comparison_is_cut_off_after_the_first_call(vault: Path, monkeypatch, answer: str) -> None:
    """Catches a record that stops being `done` at the first call of a comparison, so that the next one asks for a login or for support."""
    import_id = _two_pages_left_out(vault, monkeypatch)
    before = import_filing.read_view(vault, import_id)

    def refused(*_arguments: object) -> dict:
        raise cli_ops.OpError("RUN_NOT_FOUND", "not now")

    filer = import_filing.Filer(vault)
    filer.scan()
    assert filer.run_once(import_id) == 0.0, "one call compared both pages, so nothing was cut off"
    with monkeypatch.context() as faulty:
        if answer == "login":
            faulty.setattr(auth_sessions, "background_login_state", lambda _principal: auth_sessions.OriginLogin.NOT_VALID)
        else:
            faulty.setattr(filer, "_invoke", refused)
        assert filer.run_once(import_id) is None
    after = import_filing.read_view(vault, import_id)
    assert (after["state"], after["stop"], after["needs"]) == ("done", None, []), after
    assert (after["person"], after["left_out"], after["progress"]) == (before["person"], before["left_out"], before["progress"])

    started = import_filing.Filer(vault)
    started.scan()
    _drive(started, import_id)
    ended = import_filing.read_view(vault, import_id)
    assert (ended["state"], ended["left_out"]["by_reason"], ended["person"]) == ("done", {}, [])


def _two_pages_left_out(vault: Path, monkeypatch) -> str:
    """An import of two pages of one text each: its comparison takes two calls."""
    monkeypatch.setattr(adoption_run, "MAX_CANDIDATES_DEFAULT", 1)
    return _ended_with_texts_left_out(vault, monkeypatch, {"a.md": b"# A\n", "b.md": b"# B\n"})


def test_a_file_call_on_a_finished_import_reopens_its_record_only_for_new_files(vault: Path, monkeypatch) -> None:
    """Catches an agent's `file` call that makes a finished import ask for a login again, and one whose new file nobody files."""
    import_id = _two_pages_left_out(vault, monkeypatch)
    before = import_filing.read_view(vault, import_id)
    filer = import_filing.Filer(vault)

    filer.register(import_id, principal=_owner(), surface=None)
    assert import_filing.read_view(vault, import_id) | {"as_of": before["as_of"]} == before

    (vault / "_Imports" / import_id / "c.md").write_bytes(b"# C\n")
    filer.register(import_id, principal=_owner(), surface=None)
    assert import_filing.read_view(vault, import_id)["state"] == "working"
    _drive(filer, import_id)
    assert import_filing.read_view(vault, import_id)["state"] == "done" and len(_sources(vault)) == 3


def test_every_page_of_a_finished_import_reports_what_the_comparison_settled(vault: Path, monkeypatch) -> None:
    """Catches a last page that still counts the texts of the earlier pages as left out, and offers to discard them."""
    monkeypatch.setattr(adoption_run, "MAX_CANDIDATES_DEFAULT", 2)
    files = {f"note-{number}.md": f"# Note {number}\n".encode() for number in range(6)}
    import_id = _ended_with_texts_left_out(vault, monkeypatch, files)
    filer = import_filing.Filer(vault)
    filer.scan()
    _drive(filer, import_id)

    pages = [adoption_run.status(vault, run_id=page["run_id"]) for page in adoption_run.AdoptionRunStore(vault).runs_at(f"_Imports/{import_id}")]
    assert len(pages) == 3
    for page in pages:
        assert (page["finish"]["consumed"], page["finish"]["residual"]["files"]) == (2, 0), page["finish"]
        assert not {"review-residual", "discard"} & {action["action"] for action in page["next_actions"]}


def test_the_filer_lists_a_finished_import_only_when_its_stage_still_holds_texts_to_compare(vault: Path, monkeypatch) -> None:
    """Catches a start that calls `file` on every import that ever ended."""
    listed = _ended_with_texts_left_out(vault, monkeypatch, {"a.md": b"# A\n"})
    discarded = _ended_with_texts_left_out(vault, monkeypatch, {"b.md": b"# B\n"})
    other = _stage(vault, files={"c.md": b"# C\n", ".draft.md": b"# draft\n"})
    filer = import_filing.Filer(vault)
    filer.register(other, principal=_owner(), surface=None)
    _drive(filer, other)
    shutil.rmtree(vault / "_Imports" / discarded)
    kept = import_filing.read_record(vault, discarded)

    started = import_filing.Filer(vault)
    started.scan()

    assert set(started._due) == {listed}
    assert started.run_once(discarded) is None and import_filing.read_record(vault, discarded) == kept

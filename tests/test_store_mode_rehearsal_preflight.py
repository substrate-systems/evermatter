"""The rehearsal driver must be unable to reach the installation that runs beside it.

The realistic failure is a driver that falls back to the live state root, vault or coordinator,
because one setting arrived from the environment or the interpreter. Each refusal and each
isolation setting that stops that is proved here; nothing here starts a service.
"""

from __future__ import annotations

import importlib.util
import os
import socket
import stat
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "store_mode_rehearsal.py"


def _load():
    spec = importlib.util.spec_from_file_location("store_mode_rehearsal", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    # A dataclass resolves its own module through sys.modules while the class body runs (3.11).
    sys.modules["store_mode_rehearsal"] = module
    spec.loader.exec_module(module)
    return module


rehearsal = _load()


@pytest.fixture
def layout(tmp_path):
    vault = tmp_path / "copy"
    vault.mkdir()
    (vault / "page.md").write_text("A page.\n", encoding="utf-8")
    return rehearsal.Layout(vault=vault, scratch=tmp_path / "scratch", out=tmp_path / "out")


@pytest.fixture
def settings():
    return rehearsal.Settings(rehearsal.free_port(), "writer-token", "operator-token")


@pytest.fixture
def linux_only():
    """A test that starts a child through the driver needs Linux, as the driver does."""
    if sys.platform != "linux":
        pytest.skip("the driver runs on Linux only: it reads /proc")


@pytest.fixture
def live(tmp_path):
    """A stand-in for the live vault and its state root: a path the run must never touch."""
    path = tmp_path / "live"
    path.mkdir()
    return path


# --- Paths ------------------------------------------------------------------------------------


@pytest.mark.parametrize("where", ["equal", "inside", "above"])
def test_a_path_that_meets_a_never_path_is_refused(tmp_path, live, where):
    chosen = {"equal": live, "inside": live / "deeper", "above": tmp_path}[where]
    with pytest.raises(rehearsal.Refusal, match="--never"):
        rehearsal.refuse_overlaps({"vault": chosen}, [live])


def test_a_never_path_in_another_case_is_refused_on_a_volume_that_folds_case(
    tmp_path, live, monkeypatch
):
    other_case = Path(str(live).upper())
    # Only a volume that reads two spellings as one makes the second a way into the live path.
    monkeypatch.setattr(rehearsal, "folds_case", lambda path: True)
    with pytest.raises(rehearsal.Refusal, match="--never"):
        rehearsal.refuse_overlaps({"vault": other_case}, [live])


def test_a_symlink_into_a_never_path_is_refused(tmp_path, live):
    link = tmp_path / "innocent-looking"
    link.symlink_to(live)
    with pytest.raises(rehearsal.Refusal, match="--never"):
        rehearsal.refuse_overlaps({"scratch root": link / "run"}, [live])


def test_a_run_needs_at_least_one_never_path(layout, settings):
    with pytest.raises(rehearsal.Refusal, match="--never"):
        rehearsal.preflight(layout, [], settings)


def test_a_scratch_root_with_leftovers_is_refused(layout, settings, live):
    layout.scratch.mkdir()
    (layout.scratch / "state-from-an-earlier-run").write_text("x", encoding="utf-8")
    with pytest.raises(rehearsal.Refusal, match="not empty"):
        rehearsal.preflight(layout, [live], settings)


def test_a_scratch_root_inside_the_vault_copy_is_refused(layout, settings, live):
    inside = rehearsal.Layout(layout.vault, layout.vault / "scratch", layout.out)
    with pytest.raises(rehearsal.Refusal, match="must not contain each other"):
        rehearsal.preflight(inside, [live], settings)


def test_a_vault_copy_made_with_hard_links_is_refused(layout, settings, live, tmp_path):
    original = tmp_path / "original.md"
    original.write_text("shared\n", encoding="utf-8")
    os.link(original, layout.vault / "linked.md")
    with pytest.raises(rehearsal.Refusal, match="hard link"):
        rehearsal.preflight(layout, [live], settings)


# --- Ports ------------------------------------------------------------------------------------


@pytest.mark.parametrize("port", rehearsal.LIVE_PORTS)
def test_the_ports_of_a_live_installation_are_refused(layout, live, port):
    settings = rehearsal.Settings(port, "writer-token", "operator-token")
    with pytest.raises(rehearsal.Refusal, match="live installation"):
        rehearsal.preflight(layout, [live], settings)


def test_a_port_that_already_listens_is_refused(layout, live):
    with socket.socket() as occupied:
        occupied.bind(("127.0.0.1", 0))
        occupied.listen()
        settings = rehearsal.Settings(occupied.getsockname()[1], "writer-token", "operator-token")
        with pytest.raises(rehearsal.Refusal, match="already has a listener"):
            rehearsal.preflight(layout, [live], settings)


# --- The children's environment ---------------------------------------------------------------


def test_inherited_exomem_settings_never_reach_a_child(layout, settings, monkeypatch):
    for name in ("EVERMATTER_STATE_ROOT", "EVERMATTER_VAULT_PATH", "EVERMATTER_LOG_DIR", "XDG_STATE_HOME"):
        monkeypatch.setenv(name, "/the/live/installation")
    monkeypatch.setenv("EVERMATTER_SOMETHING_NEW", "inherited")
    env = rehearsal.child_env(layout, settings)
    assert "EVERMATTER_SOMETHING_NEW" not in env
    scratch = layout.scratch.resolve()
    for name in (
        "EVERMATTER_STATE_ROOT",
        "EVERMATTER_LOG_DIR",
        "EVERMATTER_CONFIG_PATH",
        "EVERMATTER_WRITER_LEASE_STATE_DIR",
        "HOME",
        "TMPDIR",
        "XDG_STATE_HOME",
        "XDG_CACHE_HOME",
        "XDG_CONFIG_HOME",
        "XDG_DATA_HOME",
    ):
        assert Path(env[name]).resolve().is_relative_to(scratch), name
    assert env["EVERMATTER_VAULT_PATH"] == str(layout.vault)
    assert env["EVERMATTER_WRITER_LEASE_URL"] == settings.coordinator_url


def test_a_child_neither_asks_pypi_for_a_release_nor_writes_bytecode(layout, settings):
    env = rehearsal.child_env(layout, settings)
    assert env["FASTMCP_CHECK_FOR_UPDATES"] == "off"
    assert env["PYTHONDONTWRITEBYTECODE"] == "1"


def test_an_isolated_layout_passes_with_the_real_interpreter(linux_only, layout, settings, live):
    proved = rehearsal.preflight(layout, [live], settings)
    assert proved["never_paths"] == 1
    assert (
        Path(proved["interpreter"]["state_root"]).resolve().is_relative_to(layout.scratch.resolve())
    )


def test_an_interpreter_that_sets_a_setting_after_the_run_passed_is_refused(
    linux_only, layout, settings, live, tmp_path
):
    """A `.pth` file or `sitecustomize` runs before the driver's code, and sets what it likes.

    A launcher that exports a live state root before it starts the real interpreter arrives at
    the same place: a setting the run did not pass.
    """
    launcher = tmp_path / "python-with-a-hidden-setting"
    launcher.write_text(
        f'#!/bin/sh\nEVERMATTER_STATE_ROOT="{live}/state" exec "{sys.executable}" "$@"\n',
        encoding="utf-8",
    )
    launcher.chmod(launcher.stat().st_mode | stat.S_IXUSR)
    with pytest.raises(rehearsal.Refusal, match="EVERMATTER_STATE_ROOT"):
        rehearsal.preflight(layout, [live], settings, python=str(launcher))


# --- The filler text of a write ---------------------------------------------------------------


def test_the_filler_text_is_the_first_paragraph_after_the_front_matter_and_the_lists():
    page = (
        "---\ntitle: A\nnote: a line that starts like prose\n---\n\n# Heading\n\n"
        "- a list item\n- another\n\n> a quote\n\nThe first paragraph\ncontinues here.\n\n"
        "A second paragraph.\n"
    )
    assert rehearsal.first_paragraph(page) == "The first paragraph continues here."


# --- The command line -------------------------------------------------------------------------


def test_the_driver_refuses_at_once_on_a_platform_without_proc(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    with pytest.raises(rehearsal.Refusal, match="Linux only"):
        rehearsal.require_linux()


@pytest.mark.parametrize(
    "argv",
    [
        ["run", "--kills", "0"],
        ["synth", "--pages", str(rehearsal.MIN_PAGES - 1)],
    ],
)
def test_a_count_that_leaves_nothing_to_judge_is_refused_as_an_argument_error(argv):
    """`--kills 0` would give a clean verdict with no kill; few pages crashed `synth`."""
    required = [
        "--vault", "v", "--scratch", "s", "--out", "o", "--never", "n",
        *(["--canary-cases", "c", "--query-cases", "q"] if argv[0] == "run" else []),
    ]  # fmt: skip
    with pytest.raises(SystemExit) as stopped:
        rehearsal.build_parser().parse_args([*argv, *required])
    assert stopped.value.code == 2


def test_a_stderr_line_ahead_of_a_refusal_does_not_hide_its_code(layout, settings, monkeypatch):
    """The release step tells "nothing held" from a failure by the refusal's code, and a log line
    that reaches stderr first, as the last-resort logging handler writes one, must not hide it."""
    rig = rehearsal.Rig(layout, settings)
    refusal = subprocess.CompletedProcess(
        [],
        1,
        stdout="",
        stderr="a log warning: not a refusal\n"
        "VAULT_STORE_RELEASE_NOTHING_HELD: this vault holds no store claim\n",
    )
    monkeypatch.setattr(rig, "cli", lambda *arguments, **options: refusal)

    answer = rig.store_json("release", "--dry-run")

    assert answer["code"] == "VAULT_STORE_RELEASE_NOTHING_HELD"
    assert answer["_exit"] == 1


# --- Comparing answers ------------------------------------------------------------------------


def test_the_backup_stage_cannot_contain_the_working_copy(layout, live, tmp_path):
    from argparse import Namespace

    stage = tmp_path / "stage"
    stage.mkdir()
    args = Namespace(
        vault=layout.vault, scratch=stage / "scratch", out=layout.out, never=[live],
        state_from=stage, model_cache=None, embeddings=False,
    )
    with pytest.raises(rehearsal.Refusal, match="scratch root"):
        rehearsal.accept_command(args)
    assert not list(stage.iterdir())


def test_a_report_cannot_overwrite_a_protected_file_through_an_old_link(layout, live, linux_only):
    layout.out.mkdir()
    protected = live / "original.md"
    protected.write_text("unchanged")
    report = layout.out / "summary.md"
    report.symlink_to(protected)
    rehearsal.write_output(report, "result")
    assert report.read_text() == "result" and protected.read_text() == "unchanged"


def test_a_fast_search_that_missed_the_page_cannot_pass_parity():
    page = {"path": "target.md"}
    assert not rehearsal.search_finds({"hits": [{"path": "another.md"}]}, page)
    assert not rehearsal.search_finds({"hits": [page], "warming": {"components": ["lexical"]}}, page)
    assert not rehearsal.search_finds({"hits": [page], "degraded": ["semantic"]}, page)
    assert not rehearsal.search_finds({"hits": [page], "budget": {"cut": True}}, page)
    assert not rehearsal.search_finds({"hits": [page], "notice": "Some pages are pending."}, page)
    assert not rehearsal.search_finds({"hits": [page], "lag": {"derived_pending": 1}}, page)
    assert rehearsal.search_finds({"hits": [page]}, page)


def test_read_parity_and_recovery_cannot_spend_polling_uncertainty_as_slack():
    from types import SimpleNamespace

    def cells(ms):
        return {name: rehearsal.spread([ms, ms]) for name in rehearsal.READ_CELLS}

    compared = rehearsal.compare_reads(cells(109), cells(100))
    assert all(not cell["no_slower"] for cell in compared.values())
    controls = [
        {"vector_interval": rehearsal.elapsed_bounds((start, start + 0.1), start + 0.9, start + 1)}
        for start in (0, 5, 80)
    ]
    store = {
        "governed": True, "matched_fixture": True, "ordinary_saves": controls, "commit_interval": [0.0, 0.1],
        "vector_interval": (0.1, 0.3), "unavailable_for": 5.9, "served_interval": (5.9, 6.9),
    }
    run = SimpleNamespace(steps=[], report={
        "reads_store": {"unusable": 0}, "reads_file": {"unusable": 0},
        "reads_compared": rehearsal.compare_reads(cells(100), cells(100)),
        "recovery_store": store, "recovery_file": {"governed": True, "served_after_seconds": 2.0},
    })
    assert rehearsal.Acceptance.conclude(run)["verdict"]["7.6"] == "fail"
    store.update(unavailable_for=0.5, served_interval=(0.5, 0.9))
    assert rehearsal.Acceptance.conclude(run)["verdict"]["7.6"] == "incomplete"
    store["served_interval"] = (0.5, 0.55)
    assert rehearsal.Acceptance.conclude(run)["verdict"]["7.6"] == "pass"
    for control in controls:
        control["vector_interval"] = (0, 0.6)
    assert rehearsal.Acceptance.conclude(run)["verdict"]["7.6"] == "incomplete"


def test_a_recovery_hidden_past_the_controls_fails_even_if_its_vectors_never_arrive():
    """Defect: a proven overrun read as incomplete because the restored page never got its own vectors."""
    controls = [{"vector_interval": (0.1, 1.0)} for _ in range(rehearsal.CONTROL_SAVES)]
    store = {"matched_fixture": True, "ordinary_saves": controls, "commit_interval": [0.0, 0.1], "unavailable_for": 4.0}
    assert rehearsal.recovery_comparison(store) is False
    # Absence seen without a valid commit bracket proves nothing either way.
    del store["commit_interval"]
    assert rehearsal.recovery_comparison(store) is None
    store.update(commit_interval=[0.0, 0.1], observation_error="missing target commit or concurrent store changes")
    assert rehearsal.recovery_comparison(store) is None


def test_task_7_6_cannot_pass_when_file_mode_never_serves_the_recovered_page():
    from types import SimpleNamespace

    cells = {name: rehearsal.spread([100, 100]) for name in rehearsal.READ_CELLS}
    controls = [{"vector_interval": (0.1, 1.0)} for _ in range(rehearsal.CONTROL_SAVES)]
    files = {"governed": True, "served_after_seconds": None, "after_reconcile": {"read": False, "search": False}}
    run = SimpleNamespace(steps=[], report={
        "reads_store": {"unusable": 0}, "reads_file": {"unusable": 0},
        "reads_compared": rehearsal.compare_reads(cells, cells),
        "recovery_store": {
            "governed": True, "matched_fixture": True, "ordinary_saves": controls, "commit_interval": [0.0, 0.1],
            "vector_interval": (0.0, 0.05), "unavailable_for": 0.0, "served_interval": (0.0, 0.05),
        },
        "recovery_file": files,
    })
    assert rehearsal.Acceptance.conclude(run)["verdict"]["7.6"] == "fail"
    files["after_reconcile"] = {"read": True, "search": True}
    assert rehearsal.Acceptance.conclude(run)["verdict"]["7.6"] == "pass"


def test_task_5_7_cannot_pass_after_losing_retired_relationships():
    """Defect: the comparison read only live rows, so deleting every retired row still survived."""
    side = {
        "relationships": [[1, "u1", "cites", None, "b.md", "ref-b"]],
        "retired": [7, 8],
        "units": [["u1", "a.md", "ref-a", "anchor"]],
        "orphans": [["a.md", None, "ref-b"]],
    }
    assert rehearsal.compare_relationships(side, side)["survived"]
    # Re-migration restores live rows only; the rollback's history export keeps the retired ones.
    remigrated = {**side, "retired": []}
    assert rehearsal.compare_relationships(side, remigrated, exported={7, 8})["survived"]
    lost = rehearsal.compare_relationships(side, remigrated, exported={7})
    assert not lost["survived"] and lost["retired_lost"] == [8]
    assert not rehearsal.compare_relationships(side, remigrated)["survived"]
    revived = rehearsal.compare_relationships(side, {**side, "retired": [7, 8, 9]})
    assert not revived["survived"] and revived["retired_new"] == [9]


def test_the_exported_relationship_history_names_its_relationship_ids(tmp_path):
    history = tmp_path / "relationship-history.jsonl"
    assert rehearsal.exported_relationship_ids(history) is None
    history.write_text('{"relationship_id": 7, "action": "retire"}\n{"relationship_id": 8, "action": "add"}\n')
    assert rehearsal.exported_relationship_ids(history) == {7, 8}


@pytest.mark.parametrize("where", ["scratch", "inside scratch", "out"])
def test_the_state_stage_cannot_overlap_the_runs_own_paths(layout, live, tmp_path, where):
    """Staging empties its destination, so a stage on the scratch root erases the source it then reads."""
    from argparse import Namespace

    stage = {"scratch": layout.scratch, "inside scratch": layout.scratch / "stage", "out": layout.out}[where]
    args = Namespace(
        vault=layout.vault, scratch=layout.scratch, out=layout.out, never=[live], stage_to=stage, python=None,
    )
    with pytest.raises(rehearsal.Refusal, match="--stage-to"):
        rehearsal.prepare_command(args)


def test_recovery_probes_wait_for_both_guard_and_staging_marker(vault):
    from evermatter.governance import lifecycle

    root = rehearsal.markers(vault)
    folder = root / lifecycle.RECOVERY_DIR
    folder.mkdir(parents=True, exist_ok=True)
    guard = root / "guard.json"
    guard.write_text("{}")
    marker = {"event_id": "guard", "source_root": "example.md"}
    assert rehearsal.guard_present(vault, marker)
    pending = folder / "pending.json"
    pending.write_text('{"source_root":"example.md"}')
    guard.unlink()
    assert rehearsal.guard_present(vault, marker)
    pending.unlink()
    assert not rehearsal.guard_present(vault, marker)


def test_a_partial_search_can_disprove_absence_but_cannot_prove_it():
    page = {"path": "target.md"}
    partial = {"notice": "Results still loading", "hits": [page]}
    assert rehearsal.has_hit(partial, page)
    assert not rehearsal.search_ready(partial)
    assert not rehearsal.search_ready({"hits": [], "lag": {"derived_pending": 1}})
    assert rehearsal.search_ready({"hits": []})


def test_a_fast_refusal_cannot_count_as_the_first_read_after_warmup():
    """The only first request was refused. A fast error must not beat a successful search."""
    calls = [
        {"tool": "search_memory", "repeat": 0, "ms": 1, "code": "unavailable", "usable": False},
        {"tool": "read_page", "repeat": 0, "ms": 25, "code": None, "usable": True},
    ]
    cells = rehearsal.timing_cells([{"calls": calls}])
    assert cells["first_request"]["n"] == 0
    assert cells["first_search"]["median"] is None
    assert cells["first_read"]["median"] == 25


def test_a_canary_difference_counts_every_field_and_leads_with_the_notice():
    """Defect: one inserted hit shifted every later hit, and the six-field cap hid the notice that said why."""
    hit = {"id": "a", "path": "a.md", "ref": "r", "title": "A", "type": "note", "updated": "1"}
    other = {"id": None, "path": "b.json", "ref": None, "title": "B", "type": "dataset", "updated": "2"}
    first = {"hits": [hit, hit, hit], "notice": "results may be incomplete"}
    second = {"hits": [hit, other, hit]}
    row = {"case": "c", "outcome": "ok", "ms": 1}
    [found] = rehearsal.compare_canary([{**row, "answer": first}], [{**row, "answer": second}])
    assert found["differing_fields"] == len(found["fields"]) == 7
    assert found["fields"][0]["field"] == "notice"


def test_a_phase_whose_search_lane_stays_warming_is_reported_as_still_warming(vault, monkeypatch):
    """Defect: the warm-up sent a flag the served search refuses, so every phase read as warm at once."""
    import asyncio
    from types import SimpleNamespace

    from fastmcp import Client

    from evermatter import commands, server

    def warming(*args, **kwargs):
        return {"hits": [], "warming": {"components": ["dataset_values"]}}

    monkeypatch.setattr(commands, "op_find", warming)
    monkeypatch.setattr(server, "load_dotenv", lambda *args, **kwargs: False)  # a checkout's .env must not reroute the vault
    case = SimpleNamespace(id="c", tool="search_memory",
                           arguments={"query": "anything", "options": {"mode": "keyword"}})

    async def warm_up():
        async with Client(server.build_server(require_auth=False)) as client:
            return await rehearsal.await_lanes_warm(client, [case], bound=0.0)

    found = asyncio.run(warm_up())
    assert found["still_warming"] == [{"case": "c", "lanes": ["dataset_values"]}]

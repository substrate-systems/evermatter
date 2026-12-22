"""The rehearsal driver must be unable to reach the installation that runs beside it.

The realistic failure is a driver that falls back to the live state root, vault or coordinator,
because one setting arrived from the environment or the interpreter. Each refusal and each
isolation setting that stops that is proved here; nothing here starts a service.
"""

from __future__ import annotations

import importlib.util
import json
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
    from importlib import metadata

    proved = rehearsal.preflight(layout, [live], settings)
    assert proved["never_paths"] == 1
    assert (
        Path(proved["interpreter"]["state_root"]).resolve().is_relative_to(layout.scratch.resolve())
    )
    # The build row judges what the children's interpreter itself reported.
    assert proved["interpreter"]["build"]["version"] == metadata.version("evermatter")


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


# --- Verdicts (design D19): one rule per criterion, one judge ------------------------------------


def _cells(ms):
    return {name: rehearsal.spread([ms, ms]) for name in rehearsal.READ_CELLS}


def _window(**changes):
    """A store-mode recovery window that meets D7b's bound: served before any ordinary save's vectors."""
    window = {
        "matched_fixture": True, "measured_from_commit": True,
        "ordinary_saves": [{"vector_interval": (0.1, 1.0)} for _ in range(rehearsal.CONTROL_SAVES)],
        "commit_interval": [0.0, 0.1], "unavailable_for": 0.0, "vector_interval": (0.0, 0.05),
        "served_interval": (0.0, 0.05), "recover": {"code": None}, "governed": True,
    }
    window.update(changes)
    return {key: value for key, value in window.items() if value is not ...}


_SIDE = {
    "relationships": [["r1", "u1", "cites", None, "b.md", "ref-b"]],
    "retired": ["r7", "r8"],
    "units": [["u1", "a.md", "ref-a", "anchor"]],
    "orphans": [["a.md", None, "ref-b"]],
}


def _passing_report():
    return {
        "isolation": {"interpreter": {"build": {
            "distribution": "evermatter", "version": "1.2.3", "listed": True, "editable": False,
        }}},
        "options": {"release_candidate": "1.2.3", "table_diff": True, "embeddings": True},
        "reads_compared": rehearsal.compare_reads(_cells(100), _cells(100)),
        "reads_store": {"unusable": 0},
        "reads_file": {"unusable": 0},
        "recovery_store": _window(),
        "rollback": {"files_differing": [], "stored_pages": 3},
        "after_migrate": {
            "differences": [], "block_page_bodies_differ": [], "integrity": "ok",
            "explained": {"block_pages": 4, "stored_relationship_edges": 2}, "scope_rows_queued": ["a.md"],
        },
        "scope_queue_after_serving": {"left": [], "unresolved": []},
        "relationships_before": _SIDE,
        "relationships_after": _SIDE,
        "relationship_retirements_exported": None,
        "steps": [],
    }


def _site(root, version="1.2.3", *, editable=False):
    """An installed distribution as a wheel leaves it; an editable one lists only its path hook."""
    info = root / f"evermatter-{version}.dist-info"
    info.mkdir(parents=True)
    (info / "METADATA").write_text(f"Metadata-Version: 2.1\nName: evermatter\nVersion: {version}\n")
    if editable:
        listed = "__editable__.evermatter.pth"
        (info / "direct_url.json").write_text(json.dumps({"url": "file:///src", "dir_info": {"editable": True}}))
    else:
        listed = "evermatter/__init__.py"
        _checkout(root)
    (info / "RECORD").write_text(f"{listed},,\n{info.name}/RECORD,,\n")
    return root


def _checkout(root):
    (root / "evermatter").mkdir(parents=True)
    (root / "evermatter" / "__init__.py").write_text("")
    return root


@pytest.mark.parametrize(
    ("layout_of", "candidate", "verdict", "reason"),
    [
        ("installed", "1.2.3", "pass", "release candidate 1.2.3"),
        ("installed", "1.2.4", "incomplete", "1.2.3 is not the release candidate 1.2.4"),
        ("installed", None, "incomplete", "names no release candidate"),
        ("editable", "1.2.3", "incomplete", "editable install"),
        ("shadowed", "1.2.3", "incomplete", "shadowed install"),
        ("checkout", "1.2.3", "incomplete", "source checkout"),
    ],
)
def test_the_build_row_passes_only_the_installed_release_candidate(tmp_path, layout_of, candidate, verdict, reason):
    """Defect: a run that imported the product from a checkout or another build judged that build.

    The build probe runs in a bare interpreter (`-S`) over invented installs; the full interpreter
    probe needs the real product, and `test_an_isolated_layout_passes_with_the_real_interpreter`
    proves that it carries this record.
    """
    path = {
        "installed": lambda: [_site(tmp_path / "site")],
        "editable": lambda: [_checkout(tmp_path / "src"), _site(tmp_path / "site", editable=True)],
        "shadowed": lambda: [_checkout(tmp_path / "src"), _site(tmp_path / "site")],
        "checkout": lambda: [_checkout(tmp_path / "src")],
    }[layout_of]()
    done = subprocess.run(
        [sys.executable, "-S", "-c", rehearsal._BUILD_PROBE + "\nprint(json.dumps(build_origin()))"],
        env={"PYTHONPATH": os.pathsep.join(map(str, path))},
        cwd=tmp_path, capture_output=True, text=True, check=True,
    )
    report = {
        "isolation": {"interpreter": {"build": json.loads(done.stdout)}},
        "options": {"release_candidate": candidate},
    }
    found = rehearsal.build_verdict(report)
    assert found[0] == verdict and reason in found[1], found


@pytest.mark.parametrize(
    ("store_ms", "unusable", "verdict", "reason"),
    [
        (100, (0, 0), "pass", "no slower"),
        (109, (0, 0), "fail", "slower in first_request"),  # polling noise is no slack
        (109, (2, 0), "fail", "slower"),  # a slower measured cell fails even beside unusable reads
        (None, (0, 0), "incomplete", "unmeasured read cells: later_read"),
        (100, (0, 1), "incomplete", "1 in file mode"),
        (100, (None, 0), "incomplete", "unknown number in store mode"),
    ],
)
def test_the_reads_row(store_ms, unusable, verdict, reason):
    store = _cells(100 if store_ms is None else store_ms)
    if store_ms is None:
        store["later_read"] = rehearsal.spread([])
    report = {
        "reads_compared": rehearsal.compare_reads(store, _cells(100)),
        "reads_store": {"unusable": unusable[0]},
        "reads_file": {"unusable": unusable[1]},
    }
    found = rehearsal.reads_verdict(report)
    assert found[0] == verdict and reason in found[1], found


@pytest.mark.parametrize(
    ("window", "verdict", "reason"),
    [
        pytest.param(_window(), "pass", "within", id="served-before-the-saves-median-lower-bound"),
        pytest.param(_window(recover={"code": "LIFECYCLE_TRANSITION_MISMATCH"}), "fail", "refused",
                     id="refused-recovery"),
        pytest.param(_window(recover={"code": rehearsal.RETRY_CHANGED_ARGUMENTS}), "incomplete", "changed arguments",
                     id="refusal-of-the-runs-own-changed-retry"),
        pytest.param(_window(governed=False), "fail", "ungoverned", id="receipt-proof-shows-ungoverned"),
        pytest.param(_window(governed=...), "incomplete", "no receipt proof", id="bound-met-without-receipt-proof"),
        pytest.param(_window(unavailable_for=4.0, vector_interval=..., served_interval=...), "fail", "stayed hidden",
                     id="hidden-past-the-upper-bound-without-own-vectors"),
        pytest.param(_window(unavailable_for=4.0, commit_interval=..., vector_interval=..., served_interval=...),
                     "incomplete", "own vectors", id="absence-without-a-commit-bracket"),
        pytest.param(_window(unavailable_for=4.0, observation_error="concurrent store changes",
                             vector_interval=..., served_interval=...),
                     "incomplete", "observation error", id="absence-beside-an-observation-error"),
        pytest.param(_window(served_interval=(0.5, 0.9)), "incomplete", "overlap", id="bounds-overlap"),
        pytest.param(_window(ordinary_saves=[{"vector_interval": (0.1, 1.0)}, {"code": "X"}]), "incomplete",
                     "1 of 3 ordinary saves", id="a-save-without-its-vectors"),
        pytest.param(_window(matched_fixture=False), "incomplete", "--plant-policy", id="unmatched-fixture"),
        pytest.param({"not_opened": "the trash left no committed deletion marker"}, "incomplete",
                     "no committed deletion marker", id="window-never-opened"),
    ],
)
def test_the_store_recovery_row(window, verdict, reason):
    found = rehearsal.store_recovery_verdict({"recovery_store": window})
    assert found[0] == verdict and reason in found[1], found


@pytest.mark.parametrize(
    ("rollback", "verdict", "reason"),
    [
        ({"files_differing": [], "stored_pages": 3}, "pass", "all 3 files"),
        ({"files_differing": ["a.md"], "stored_pages": 3}, "fail", "1 files differ"),
        (None, "incomplete", "no rollback ran"),
        ({"files_differing": [], "stored_pages": 0}, "incomplete", "no page to compare"),
    ],
)
def test_the_rollback_row(rollback, verdict, reason):
    found = rehearsal.rollback_verdict({"rollback": rollback})
    assert found[0] == verdict and reason in found[1], found


@pytest.mark.parametrize(
    ("changes", "verdict", "reason"),
    [
        ({}, "pass", "6 rows excused"),
        ({"differences": [{"table": "graph_edges", "keys": ["k1", "k2"]}]}, "fail", "2 unexplained rows in 1 tables"),
        ({"block_page_bodies_differ": ["a.md"]}, "fail", "other than their file without the managed block"),
        ({"integrity": "row 3 missing from index"}, "fail", "integrity check failed"),
        (None, "incomplete", "skipped"),
        ({"integrity": ...}, "incomplete", "lacks integrity"),
    ],
)
def test_the_remigrated_store_row_shows_the_excused_rows_on_every_verdict(changes, verdict, reason):
    report = _passing_report()
    if changes is None:
        del report["after_migrate"]
        report["options"]["table_diff"] = False
    else:
        report["after_migrate"].update(changes)
        report["after_migrate"] = {k: v for k, v in report["after_migrate"].items() if v is not ...}
    found = rehearsal.remigrated_store_verdict(report)
    assert found[0] == verdict and reason in found[1], found
    if verdict == "fail":
        assert "6 rows excused" in found[1]


@pytest.mark.parametrize(
    ("settled", "verdict", "reason"),
    [
        ({"left": [], "unresolved": []}, "pass", "1 queued scope rows settled"),
        ({"left": ["a.md"], "unresolved": []}, "fail", "1 pages still wait"),
        ({"left": [], "unresolved": ["a.md"]}, "incomplete", "1 queued pages left the queue without a resolved"),
        (None, "incomplete", "not checked after serving"),
    ],
)
def test_the_scope_rows_that_a_migration_queues_are_judged_after_serving(settled, verdict, reason):
    report = _passing_report()
    report["scope_queue_after_serving"] = settled
    found = rehearsal.remigrated_store_verdict(report)
    assert found[0] == verdict and reason in found[1], found


@pytest.mark.parametrize(
    ("after", "history", "verdict", "reason"),
    [
        pytest.param({}, None, "pass", "1 live and 2 retired", id="unchanged"),
        pytest.param({"retired": []}, [("r7", "retire"), ("r8", "supersede")], "pass", "survived",
                     id="retired-kept-by-the-export"),
        pytest.param({"retired": []}, [("r7", "retire"), ("r8", "add")], "fail", "1 retired lost",
                     id="an-add-row-keeps-no-retired-id"),
        pytest.param({"retired": []}, None, "incomplete", "no readable relationship-history.jsonl", id="no-history-export"),
        pytest.param({"relationships": [*_SIDE["relationships"], ["r7", "u1", "cites", None, "c.md", "ref-c"]],
                      "retired": ["r8"]}, None, "fail", "relationships revived", id="revived"),
        pytest.param({"relationships": [["r1", "u1", "cites", None, "c.md", "ref-c"]]}, None, "fail",
                     "relationships changed", id="endpoint-changed"),
        pytest.param({"units": [*_SIDE["units"], ["u2", "a.md", "ref-a", "second"]]}, None, "fail",
                     "unit ids new", id="unit-id-added"),
        pytest.param({"orphans": []}, None, "fail", "unresolved lost", id="unresolved-target-lost"),
        pytest.param({"retired": ...}, None, "incomplete", "lacks retired", id="snapshot-lacks-a-field"),
    ],
)
def test_the_relationships_row(tmp_path, after, history, verdict, reason):
    exported = tmp_path / "relationship-history.jsonl"
    if history is not None:
        exported.write_text("".join(json.dumps({"relationship_id": i, "action": a}) + "\n" for i, a in history))
    side = {key: value for key, value in {**_SIDE, **after}.items() if value is not ...}
    report = {
        "relationships_before": _SIDE,
        "relationships_after": side,
        "relationship_retirements_exported": rehearsal.exported_relationship_ids(exported),
    }
    found = rehearsal.relationships_verdict(report)
    assert found[0] == verdict and reason in found[1], found


def test_the_relationships_row_cannot_pass_without_an_unresolved_target():
    side = {**_SIDE, "orphans": []}
    found = rehearsal.relationships_verdict({"relationships_before": side, "relationships_after": side})
    assert found == ("incomplete", "the copy holds no unresolved target")


def test_conclude_ranks_fail_over_incomplete_and_shows_each_reason_that_is_not_a_pass():
    """Defect: a judgement made in a step and another in conclude contradicted each other; file mode,
    which D19 only reports, failed task 7.6 when its own recovery needed a reconcile."""
    from types import SimpleNamespace

    report = _passing_report()
    report["recovery_file"] = {"governed": True, "served_after_seconds": None,
                               "after_reconcile": {"read": False, "search": False}}
    run = SimpleNamespace(steps=[{"step": "a step", "ok": False, "seconds": 1.0, "error": "E"}], report=report)
    totals = rehearsal.Acceptance.conclude(run)
    assert totals["verdict"] == {"7.6": "pass", "5.7": "pass"}
    assert totals["file_recovery_served"] is False

    report["reads_compared"] = rehearsal.compare_reads(_cells(109), _cells(100))
    report["options"]["release_candidate"] = None
    totals = rehearsal.Acceptance.conclude(run)
    assert totals["verdict"] == {"7.6": "fail", "5.7": "incomplete"}
    summary = rehearsal.accept_summary_markdown(report, totals)
    assert "  - reads — fail: store mode is slower in first_request" in summary
    assert "  - build — incomplete: the run names no release candidate" in summary
    assert "  - rollback — pass\n" in summary
    assert "Rows excused by the explained-difference rule — 6" in summary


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

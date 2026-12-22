"""The rehearsal driver must be unable to reach the installation that runs beside it.

The realistic failure is a driver that falls back to the live state root, vault or coordinator,
because one setting arrived from the environment or the interpreter. Each refusal and each
isolation setting that stops that is proved here; nothing here starts a service.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import socket
import stat
import subprocess
import sys
from argparse import Namespace
from pathlib import Path
from types import SimpleNamespace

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


#: Eight invented pages, as the run samples them.
PAGES = [{"path": f"page-{n}.md", "query": f"page {n}", "bytes": 300, "id": None} for n in range(1, 9)]


def _start(number, mode, pages, repeats, ms):
    """One cold start's answers, all usable, timed by ``ms(mode, pair, tool, repeat, position)``."""
    calls = [
        {
            "repeat": repeat, "tool": tool, "path": page["path"], "code": None, "usable": True,
            "found": True if tool == "search_memory" else None,
            "ms": ms(mode, number, tool, repeat, position),
        }
        for repeat in range(repeats + 1)
        for position, page in enumerate(pages)
        for tool in ("search_memory", "read_page")
    ]
    warm = {"recall_seconds": 0.0, "lanes_seconds": 0.0}
    return {"load_average": [0.5, 0.5, 0.5], "start_seconds": 1.0, "warm": warm, "calls": calls, "stop": {}}


def _even(mode, pair, tool, repeat, position):
    return 1000.0


def _slower(by, tool, *, later=False):
    """Store mode takes ``by`` ms longer on one tool, on its first or on its later requests."""

    def ms(mode, pair, asked, repeat, position):
        return 1000.0 + (by if mode == "store" and asked == tool and (repeat > 0) == later else 0.0)

    return ms


def _first(extra):
    """Store mode's first calls differ from file mode's by ``extra(pair, tool)`` ms."""

    def ms(mode, pair, tool, repeat, position):
        return 1000.0 + (extra(pair, tool) if mode == "store" and repeat == 0 else 0.0)

    return ms


def _swing(pair, by=300.0):
    """``by`` ms one way, then the other: a mean of zero with a wide interval."""
    return by if pair % 2 else -by


def _open_reads(extra=lambda pair, tool: 0.0):
    """The first reads swing up to pair 24, which leaves only that cell open at the first look.

    ``extra`` adds to the store-mode first calls of either tool.
    """
    return _first(lambda pair, tool: (_swing(pair) if tool == "read_page" and pair <= 24 else 0.0) + extra(pair, tool))


def _one_search(extra):
    """Only the first search of each start differs, so the median of the first searches does not."""

    def ms(mode, pair, tool, repeat, position):
        first = mode == "store" and tool == "search_memory" and repeat == 0 and position == 0
        return 1000.0 + (extra(pair) if first else 0.0)

    return ms


def _run_pairs(ms=_even, *, trial=None, record=None, log=None, stop_at=None):
    record = {"trial_pairs": trial, "pairs": [], "unfinished": []} if record is None else record

    async def serve(mode, number, pages, repeats):
        if stop_at == (number, mode):
            raise TimeoutError("the run stopped here")
        if log is not None:
            log.append((number, mode, [page["path"] for page in pages], repeats))
        return _start(number, mode, pages, repeats, ms)

    asyncio.run(rehearsal.run_pairs(record, PAGES, serve, lambda: None))
    return record


def _judged(record):
    return rehearsal.reads_verdict({"reads_paired": record})


def _rule(pairs, trial=None):
    return rehearsal.compare_reads(rehearsal.pair_values(pairs), trial)


def _verdicts(cells):
    return {cell: found["verdict"] for cell, found in cells.items()}


def _accept_args(**changes):
    found = {
        "embeddings": True, "cpu_threads": None, "embed_model": None, "pages": 8, "trial_pairs": None,
        "release_candidate": None, "recovery_bound": 1.0, "embed_bound": 1.0, "plant_policy": False,
        "plant_relationships": False, "no_table_diff": False, "seed": 7, "no_file_watcher": False,
        "long_step_seconds": 60, "warm_bound": 1.0,
    }
    return Namespace(**{**found, **changes})


def _acceptance(layout, args, earlier=None):
    interpreter = {"build": {"version": "1.2.3"}, "vault_state_dir": str(layout.scratch / "state" / "v")}
    return rehearsal.Acceptance(args, SimpleNamespace(layout=layout), {"interpreter": interpreter}, earlier)


# --- The read pairs and the read rule ---------------------------------------------------------


def test_pairs_alternate_the_first_mode_and_both_starts_read_the_same_rotated_pages():
    log = []
    record = _run_pairs(log=log)

    assert [pair["pair"] for pair in record["pairs"]] == list(range(1, 25))
    names = [page["path"] for page in PAGES]
    for number in range(1, 25):
        first, second = log[2 * number - 2 : 2 * number]
        assert (first[0], second[0]) == (number, number)
        assert (first[1], second[1]) == (("store", "file") if number % 2 else ("file", "store"))
        shift = (number - 1) % 8
        assert first[2] == second[2] == names[shift:] + names[:shift]
        assert first[3] == second[3] == 1  # one later round of every page in each start
    cells = _rule(record["pairs"])["cells"]
    for cell in ("later_search", "later_read"):
        assert cells[cell]["store_samples"] == cells[cell]["file_samples"] == 24 * 8


@pytest.mark.parametrize(
    ("ms", "pairs", "verdict", "reason"),
    [
        pytest.param(_even, 24, "pass", "meets the read rule", id="equal"),
        pytest.param(_slower(1, "search_memory", later=True), 24, "fail", "slower in later_search",
                     id="later-median-has-no-slack"),
        pytest.param(_slower(25, "read_page"), 24, "pass", "meets", id="interval-at-the-margin-passes"),
        pytest.param(_slower(26, "read_page"), 24, "fail", "slower in first_read", id="interval-above-the-margin"),
        pytest.param(_slower(26, "search_memory"), 24, "pass", "meets", id="first-search-margin-is-wider"),
        pytest.param(_slower(101, "search_memory"), 24, "fail", "slower in first_request, first_search",
                     id="search-interval-above-its-margin"),
        # A mean above the margin is no fail while the interval still reaches it.
        pytest.param(_first(lambda pair, tool: (40 + _swing(pair, 100) if pair <= 24 else 80) if tool == "read_page"
                            else 0.0), 48, "fail", "slower in first_read", id="open-then-wholly-above"),
        # At 95 % the first 24 pairs would decide this: at 97.5 % they leave it open.
        pytest.param(_first(lambda pair, tool: _swing(pair, 215) if tool == "search_memory" else 0.0), 48,
                     "pass", "meets", id="both-looks-at-the-higher-confidence"),
        pytest.param(_open_reads(), 48, "incomplete", "first_read after 48 pairs", id="still-open-at-48"),
        # The first request is judged like any other cell: a passing search decides nothing for it.
        pytest.param(_one_search(_swing), 48, "incomplete",
                     "rule on: first_request after 48 pairs", id="open-first-request-takes-no-verdict"),
    ],
)
def test_each_branch_of_the_read_rule(ms, pairs, verdict, reason):
    record = _run_pairs(ms)
    found = _judged(record)
    assert len(record["pairs"]) == pairs
    assert found[0] == verdict and reason in found[1], found


def test_a_mean_above_the_margin_is_open_while_the_interval_reaches_the_margin():
    record = _run_pairs(_first(lambda pair, tool: 40 + _swing(pair, 100) if tool == "read_page" else 0.0))

    look = _rule(record["pairs"])["first_look"]["first_read"]
    assert look["verdict"] == "open" and look["mean_ms"] == 40 > look["margin_ms"]
    assert look["interval_ms"][0] < look["margin_ms"] < look["interval_ms"][1]


def test_only_an_open_cell_is_judged_again_and_every_interval_is_reported():
    # Read pairs 1 to 24 leave only the first read open. Pairs 25 to 48 then slow every first search.
    record = _run_pairs(_open_reads(lambda pair, tool: 500.0 if tool == "search_memory" and pair > 24 else 0.0))
    judged = _rule(record["pairs"])

    assert len(record["pairs"]) == 48
    cells = judged["cells"]
    assert (cells["first_read"]["pairs"], judged["first_look"]["first_read"]["verdict"]) == (48, "open")
    assert [(cells[c]["pairs"], cells[c]["verdict"]) for c in ("first_request", "first_search")] == [(24, "pass")] * 2
    record["first_look"] = judged["first_look"]
    summary = rehearsal.reads_summary({"reads_compared": cells, "reads_paired": record})
    row = next(line for line in summary if line.startswith("| first_read |"))
    first, final = judged["first_look"]["first_read"], cells["first_read"]
    for found in (first, final):
        assert " to ".join(f"{end:.1f}" for end in found["interval_ms"]) in row
    # Until the extension is in, the open cell stays open and the decided cells stand.
    early = _rule(record["pairs"][:30])["cells"]
    assert (early["first_read"]["verdict"], early["first_read"]["pairs"]) == ("open", 24)
    assert early["first_search"]["verdict"] == "pass"


def test_a_cell_that_failed_at_the_first_look_stays_failed_through_the_extension():
    record = _run_pairs(_open_reads(lambda pair, tool: 150.0 if tool == "search_memory" and pair <= 24 else 0.0))

    cell = _rule(record["pairs"])["cells"]["first_search"]
    assert len(record["pairs"]) == 48 and (cell["verdict"], cell["pairs"], cell["mean_ms"]) == ("fail", 24, 150)


def test_the_later_cells_come_from_the_first_24_pairs():
    record = _run_pairs(_open_reads())
    for pair in record["pairs"][24:]:
        for call in next(s for s in pair["starts"] if s["mode"] == "store")["calls"]:
            call["ms"] += 500 if call["repeat"] else 0

    cells = _rule(record["pairs"])["cells"]
    for cell in ("later_search", "later_read"):
        assert (cells[cell]["verdict"], cells[cell]["store_samples"]) == ("pass", 24 * 8)
    assert set(_verdicts(_rule(record["pairs"][:23])["cells"]).values()) == {"unmeasured"}


def test_unusable_reads_never_pass_and_no_pair_is_dropped():
    record = _run_pairs()
    store = next(s for s in record["pairs"][0]["starts"] if s["mode"] == "store")
    store["calls"][1]["usable"] = False
    assert _judged(record) == ("incomplete", "unusable reads: 1 in store mode, 0 in file mode")

    for call in store["calls"]:
        call["usable"] = call["usable"] and not (call["tool"] == "read_page" and call["repeat"] == 0)
    cell = _rule(record["pairs"])["cells"]["first_read"]
    assert cell["verdict"] == "unmeasured" and cell["differences_ms"].count(None) == 1 and cell["pairs"] == 24


def test_a_slower_measured_cell_fails_beside_unusable_reads():
    record = _run_pairs(_slower(30, "read_page"))
    record["pairs"][0]["starts"][0]["calls"][0]["usable"] = False
    assert _judged(record)[0] == "fail"


def test_the_reads_row_needs_finished_pairs():
    assert rehearsal.reads_verdict({}) == ("incomplete", "the read comparison did not run")


def test_a_search_that_finds_no_page_stops_the_pairs_after_the_pair_is_recorded():
    record = {"trial_pairs": None, "pairs": [], "unfinished": []}

    async def serve(mode, number, pages, repeats):
        start = _start(number, mode, pages, repeats, _even)
        if mode == "file":
            for call in start["calls"]:
                call["found"] = call["usable"] = False
        return start

    with pytest.raises(RuntimeError, match="no search found its page in file mode"):
        asyncio.run(rehearsal.run_pairs(record, PAGES, serve, lambda: None))
    assert [pair["pair"] for pair in record["pairs"]] == [1]


def test_a_trial_runs_fewer_pairs_and_never_passes():
    log = []
    record = _run_pairs(trial=8, log=log)
    assert len(record["pairs"]) == 8 and len(log) == 16
    assert _judged(record) == ("incomplete", "a trial of 8 pairs never passes")
    assert set(_verdicts(_rule(record["pairs"], 8)["cells"]).values()) == {"unmeasured"}
    slow = _run_pairs(_slower(900, "read_page"), trial=8)
    assert _judged(slow)[0] == "incomplete" and len(slow["pairs"]) == 8

    # A report that says it is a trial never passes, however many pairs it holds.
    full = {**_run_pairs(), "trial_pairs": 23}
    assert _judged(full) == ("incomplete", "a trial of 23 pairs never passes")


def test_a_resumed_run_continues_the_sequence_without_dropping_or_repeating_a_pair():
    record = {"trial_pairs": None, "pairs": [], "unfinished": []}
    with pytest.raises(TimeoutError):
        _run_pairs(record=record, stop_at=(6, "store"))  # pair 6 starts in file mode, so one start is done
    assert len(record["pairs"]) == 5 and len(record["open"]["starts"]) == 1

    resumed, log = json.loads(json.dumps(record)), []  # what the report holds
    _run_pairs(record=resumed, log=log)

    assert [entry[:2] for entry in log[:3]] == [(6, "file"), (6, "store"), (7, "store")]
    assert [pair["pair"] for pair in resumed["pairs"]] == list(range(1, 25))
    assert resumed["pairs"][:5] == record["pairs"]
    assert [len(half["starts"]) for half in resumed["unfinished"]] == [1] and "open" not in resumed
    assert _rule(resumed["pairs"])["cells"]["later_read"]["file_samples"] == 24 * 8


def test_the_report_keeps_finished_pairs_and_a_resume_refuses_another_measurement(layout):
    layout.out.mkdir()
    first = _acceptance(layout, _accept_args())
    first.read_cases = PAGES
    first.same_sequence()
    first.report["reads_paired"]["pairs"] = _run_pairs()["pairs"][:5]
    first.save_reads()

    report = layout.out / "report.json"
    again = _acceptance(layout, _accept_args(), rehearsal.earlier_reads(report))
    assert again.report["reads_paired"]["pairs"] == first.report["reads_paired"]["pairs"]
    assert again.report["reads_compared"] == first.report["reads_compared"]
    again.read_cases = PAGES
    again.same_sequence()

    other = _acceptance(layout, _accept_args(seed=8, trial_pairs=9), rehearsal.earlier_reads(report))
    other.read_cases = PAGES
    with pytest.raises(RuntimeError, match="seed, trial_pairs"):
        other.same_sequence()


@pytest.mark.parametrize("numbers", [[2], [1, 1], [1, 3]])
def test_a_resume_refuses_pairs_out_of_sequence(tmp_path, numbers):
    report = tmp_path / "report.json"
    report.write_text(json.dumps({"reads_paired": {"pairs": [{"pair": n} for n in numbers]}}))
    with pytest.raises(rehearsal.Refusal, match="out of sequence"):
        rehearsal.earlier_reads(report)


@pytest.mark.parametrize(
    ("changes", "refusal"),
    [
        ({}, "1 finished read pairs, which this run would overwrite"),
        ({"trial_pairs": 24}, "fewer than 24"),
        ({"pages": 7}, "--pages 7 can never pass the read rule: pass at least 8"),
        # A trial never passes, so it may read fewer pages: the next refusal is the one that stops it.
        ({"pages": 7, "trial_pairs": 4}, "1 finished read pairs"),
    ],
)
def test_accept_refuses_what_would_break_the_read_pairs(layout, live, tmp_path, changes, refusal):
    stage = tmp_path / "stage"
    stage.mkdir()
    layout.out.mkdir()
    report = layout.out / "report.json"
    kept = json.dumps({"reads_paired": {"pairs": [{"pair": 1}]}})
    report.write_text(kept)
    args = Namespace(**{
        "vault": layout.vault, "scratch": layout.scratch, "out": layout.out, "never": [live],
        "state_from": stage, "model_cache": None, "embeddings": False, "pages": 8, "trial_pairs": None,
        "resume_from": None, **changes,
    })
    with pytest.raises(rehearsal.Refusal, match=refusal):
        rehearsal.accept_command(args)
    assert report.read_text() == kept and not layout.scratch.exists()


_CAUGHT_UP = {"caught_up": True, "parked": 0}
_INDEXED = {"scanned": 8, "files_to_embed": 0, "unit_parents_to_embed": 0}
_HELD = {"chunks": {"a.md": [1, 1.0]}, "units": {"a.md": [1, 1.0]}}
_SERVING = ".embeddings.sqlite"


def _paired(layout, store, files, *, held=None, **changes):
    """An acceptance run whose copies answer as given, and the labels of the starts it makes."""
    run = _acceptance(layout, _accept_args(**changes))
    run.read_cases = PAGES
    served, closed = [], []
    second = rehearsal.Layout(
        vault=layout.scratch / "second" / "vault", scratch=layout.scratch / "second" / "run",
        out=layout.scratch / "second" / "out",
    )
    rig = SimpleNamespace(layout=second, cli_json=lambda *a, **k: files, close=lambda: closed.append(True))

    async def catch_up(label):
        return {"caught_up": True}

    async def file_copy():
        interpreter = {"vault_state_dir": str(second.scratch / "state" / "v")}
        report = {"prepared": {}, "isolation": {"interpreter": interpreter}}
        return SimpleNamespace(rig=rig, layout=second, report=report)

    async def read_start(used, label, pages, repeats):
        served.append(label)
        number = int(label.split("-")[1]) if label.startswith("pair-") else 0
        return _start(number, label.rsplit("-", 1)[1], pages, repeats, _even)

    run.catch_up_vectors, run.file_copy, run.read_start = catch_up, file_copy, read_start
    run.vectors_now = lambda: store
    held = held or {"store": _HELD, "file": _HELD}
    run.vector_paths = lambda used: held["store" if used is run.rig else "file"]
    return run, served, closed


@pytest.mark.parametrize(
    ("store", "files", "why"),
    [
        ({"caught_up": False}, _INDEXED, "has not caught up"),
        ({**_CAUGHT_UP, "parked": 2}, _INDEXED, "2 pages of the store-mode copy are parked"),
        (_CAUGHT_UP, {**_INDEXED, "files_to_embed": 3}, "still has to embed"),
        (_CAUGHT_UP, {**_INDEXED, "unit_parents_to_embed": 1}, "still has to embed"),
        (_CAUGHT_UP, {**_INDEXED, "scanned": 0}, "walked no page"),
        (_CAUGHT_UP, {}, "still has to embed"),
    ],
)
def test_no_pair_starts_unless_both_copies_hold_complete_vectors(layout, store, files, why):
    run, served, closed = _paired(layout, store, files)
    with pytest.raises(RuntimeError, match=why):
        asyncio.run(run.paired_reads())
    assert served == ["settle-store", "settle-file"] and run.report["reads_paired"]["pairs"] == [] and closed


def test_no_pair_starts_while_the_drain_is_behind(layout):
    run, served, _ = _paired(layout, _CAUGHT_UP, _INDEXED)

    async def behind(label):
        return {"caught_up": False}

    run.catch_up_vectors = behind
    with pytest.raises(RuntimeError, match="the vector drain did not catch up"):
        asyncio.run(run.paired_reads())
    assert served == []


def test_complete_copies_run_their_pairs_and_the_report_holds_them(layout):
    layout.out.mkdir()
    run, served, closed = _paired(layout, _CAUGHT_UP, _INDEXED)
    run.report["store_job"] = {
        "job": {"ended": "current", "status": {"chunks_encoded": 5}}, "files_encoded": 2,
        "sidecars_before": [_SERVING], "sidecars_after": [_SERVING],
    }
    asyncio.run(run.paired_reads())

    assert served[:4] == ["settle-store", "settle-file", "pair-01-store", "pair-01-file"]
    assert len(served) == 50 and closed
    written = json.loads((layout.out / "report.json").read_text())
    assert len(written["reads_paired"]["pairs"]) == 24 and written["reads_compared"]["later_read"]["verdict"] == "pass"
    summary = "\n".join(rehearsal.reads_summary(written))
    assert "ended current, encoded 2 files outside the store (5 chunks in all)" in summary
    assert "served again" not in summary
    written["reads_paired"]["unfinished"] = [{"pair": 3, "starts": []}]
    assert "cut short and served again whole — [3]" in "\n".join(rehearsal.reads_summary(written))
    assert "'store': {'chunks': 1, 'units': 1}, 'file': {'chunks': 1, 'units': 1}" in summary


def test_a_path_with_vectors_in_one_copy_alone_stops_the_pairs_and_the_counts_are_reported(layout):
    extra = {f"n{number}.md": [1, 1.0] for number in range(7)}
    held = {"store": _HELD, "file": {"chunks": {**_HELD["chunks"], **extra}, "units": {}}}
    run, _, _ = _paired(layout, _CAUGHT_UP, _INDEXED, held=held)

    with pytest.raises(RuntimeError) as stopped:
        asyncio.run(run.paired_reads())

    message = str(stopped.value)
    assert "7 paths hold chunks in the file-mode copy alone, such as n0.md, n1.md, n2.md, n3.md, n4.md" in message
    assert "n5.md" not in message
    assert "1 paths hold unit vectors in the store-mode copy alone, such as a.md" in message
    record = run.report["reads_paired"]
    assert record["preparation"]["vectors"]["paths_with_vectors"] == {
        "store": {"chunks": 1, "units": 1}, "file": {"chunks": 8, "units": 0},
    }
    assert record["pairs"] == []


def _job_start(
    layout, monkeypatch, *, ends, caught_up=(False, True), alive=True, stale=None, embed_bound=30.0,
    sidecars=([_SERVING], [_SERVING]),
):
    """`embed_outside_store` against a served start that answers ``ends`` a moment after its warm-up."""
    run = _acceptance(layout, _accept_args(embed_bound=embed_bound))
    run.rig.env = {"HOME": "h", rehearsal.REEMBED_ENV: "off"}
    layout.work.mkdir(parents=True)
    answer = layout.work / "start-job.json"
    if stale:
        answer.write_text(json.dumps({"ended": stale}))
    seen = SimpleNamespace(starts=[], stopped=0, drains=0)

    class Start:
        def __init__(self, rig, label, *, env, program):
            seen.starts.append((env, tuple(program)))
            self.client = None

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return None

        def alive(self):
            return alive

        async def stop(self):
            seen.stopped += 1
            return {"clean_exit": True}

    async def warm(client):
        if ends:
            asyncio.get_running_loop().call_later(0.05, answer.write_text, json.dumps({"ended": ends}))

    def vectors_now():
        seen.drains += 1
        return {"caught_up": caught_up[min(seen.drains, len(caught_up)) - 1]}

    old = {"chunks": {"old.md": [1, 1.0]}, "units": {}, "outside": ["old.md"]}
    new = {
        "chunks": {**old["chunks"], "Records/_collection.md": [1, 2.0], "owned.md": [1, 2.0]},
        "units": {".d/note.md": [2, 2.0]},
        "outside": [".d/note.md", "Records/_collection.md", "old.md"],
    }
    readings = iter(zip(sidecars, (old, new), strict=True))

    def vector_paths(rig):
        names, held = next(readings)
        return {"serving": _SERVING, "sidecars": names, **held}

    run.vector_paths = vector_paths
    run.warm, run.vectors_now = warm, vectors_now
    monkeypatch.setattr(rehearsal, "Served", Start)
    monkeypatch.setattr(rehearsal, "JOB_POLL_SECONDS", 0.01)
    return run, seen, answer


def test_one_start_runs_the_recall_job_until_it_is_current_and_the_drain_has_caught_up(layout, monkeypatch):
    run, seen, answer = _job_start(layout, monkeypatch, ends="current")

    found = asyncio.run(run.embed_outside_store("start"))

    (env, program), = seen.starts
    assert env == {"HOME": "h"}, "the job is on in this start"
    assert run.rig.env[rehearsal.REEMBED_ENV] == "off", "and stays off in every other"
    assert program == ("-c", rehearsal._SERVE_KEEPING_THE_JOB, str(answer))
    assert seen.drains == 2 and seen.stopped == 1
    assert found["job"] == {"ended": "current"} and found["files_encoded"] == 2
    assert found["sidecars_before"] == found["sidecars_after"] == [_SERVING]


@pytest.mark.parametrize(
    ("start", "why"),
    [
        ({"ends": "failed"}, "the recall job ended failed, not current"),
        ({"ends": "disabled"}, "the recall job ended disabled, not current"),
        # The answer of an earlier start is not this one's.
        ({"ends": None, "stale": "current", "embed_bound": 0.05}, "the recall job did not end within"),
        ({"ends": "current", "caught_up": (False,), "embed_bound": 0.2}, "the vector drain did not catch up within"),
        ({"ends": None, "alive": False}, "left before the recall job was done"),
    ],
)
def test_the_job_start_refuses_to_go_on_without_a_current_job_and_a_drained_store(layout, monkeypatch, start, why):
    run, _, _ = _job_start(layout, monkeypatch, **start)
    with pytest.raises(RuntimeError, match=why):
        asyncio.run(run.embed_outside_store("start"))


def test_a_second_sidecar_from_the_job_start_stops_the_run(layout, monkeypatch):
    second = ".embeddings.0123456789abcdef.sqlite"
    run, _, _ = _job_start(layout, monkeypatch, ends="current", sidecars=([_SERVING], [second, _SERVING]))
    with pytest.raises(RuntimeError, match=f"built a second vector sidecar: {second}$"):
        asyncio.run(run.embed_outside_store("start"))


def test_the_serving_sidecar_of_a_copy_that_had_no_file_yet_is_not_a_second_one(layout, monkeypatch):
    run, _, _ = _job_start(layout, monkeypatch, ends="current", sidecars=([], [_SERVING]))
    assert asyncio.run(run.embed_outside_store("start"))["sidecars_after"] == [_SERVING]


def test_the_job_start_comes_before_every_served_session_but_the_drains(layout):
    """A door reconcile embeds the same files, and the job's count would then say nothing."""
    run = _acceptance(layout, _accept_args(embeddings=True, plant_relationships=True))
    layout.out.mkdir()
    layout.vault.mkdir(parents=True, exist_ok=True)

    async def adopt():
        return {}

    async def catch_up(label):
        return {"caught_up": True}

    async def job(label):
        return {"files_encoded": 2}

    def child(program, *args, **kwargs):
        if program == rehearsal._RELATIONSHIPS_CHILD:
            raise RuntimeError("the run is stopped here")
        if program == rehearsal._SAMPLE_CHILD:
            return {"chosen": [{}] * 9, "pages": 9, "eligible": 9}
        return {"after": []}

    run.rig.start_coordinator = lambda: None
    run.rig.store_json = lambda name: {"mode": "store", "registry": "current"}
    run.rig.child = child
    run.install_stage, run.adopt_store = dict, adopt
    run.same_sequence, run.vectors_now = lambda: None, lambda: {"embeddable_pages": 9}
    run.catch_up_vectors, run.embed_outside_store = catch_up, job

    with pytest.raises(rehearsal.Abort):
        asyncio.run(run.run())

    assert [step["step"] for step in run.steps][-3:] == [
        "store mode: the vector drain catches up",
        "store mode: the recall job embeds the files outside the store",
        "stored relationships before the rollback",
    ]
    assert run.report["store_job"] == {"files_encoded": 2}


@pytest.mark.parametrize("ends", ["current", "failed"])
def test_the_served_start_keeps_the_recall_jobs_own_answer(tmp_path, monkeypatch, ends):
    from evermatter import __main__ as entry
    from evermatter import recall_migration

    def job(root, stop):
        if ends == "failed":
            raise OSError("the job stopped")
        return ends

    def serve():
        assert sys.argv == ["-c", "--transport", "stdio"], "the server reads its own arguments alone"
        assert recall_migration.run(tmp_path, None) == ends
        return 0

    answer = tmp_path / "job.json"
    monkeypatch.setattr(recall_migration, "run", job)
    monkeypatch.setattr(recall_migration, "status", lambda root: {"paths_done": 3})
    monkeypatch.setattr(entry, "main", serve)
    monkeypatch.setattr(sys, "argv", ["-c", str(answer), "--transport", "stdio"])

    with pytest.raises(OSError if ends == "failed" else SystemExit):
        exec(rehearsal._SERVE_KEEPING_THE_JOB, {})

    assert json.loads(answer.read_text()) == {"ended": ends, "status": {"paths_done": 3}}


def test_the_read_pairs_refuse_a_run_without_vectors(layout):
    run, served, _ = _paired(layout, _CAUGHT_UP, _INDEXED, embeddings=False)
    with pytest.raises(RuntimeError, match="add --embeddings"):
        asyncio.run(run.paired_reads())
    assert not served


def test_a_copied_vault_may_not_link_out_of_itself(tmp_path):
    vault = tmp_path / "copy"
    vault.mkdir()
    (vault / "page.md").write_text("A page.\n")
    (vault / "inside.md").symlink_to("page.md")
    rehearsal.refuse_outward_links(vault)
    (tmp_path / "other.md").write_text("Another tree.\n")
    (vault / "outside.md").symlink_to(tmp_path / "other.md")
    with pytest.raises(rehearsal.Refusal, match="outside.md"):
        rehearsal.refuse_outward_links(vault)


@pytest.mark.parametrize(
    ("confidence", "df", "published"),
    [
        (0.95, 1, 12.706), (0.95, 2, 4.303), (0.95, 5, 2.571), (0.95, 23, 2.069), (0.95, 47, 2.012),
        (0.975, 20, 2.423), (0.975, 30, 2.360), (0.975, 40, 2.329), (0.975, 60, 2.299),
        (0.975, 23, 2.398), (0.975, 47, 2.315),  # the degrees of freedom the rule uses
    ],
)
def test_the_critical_values_are_the_published_ones(confidence, df, published):
    assert rehearsal.t_critical(confidence, df) == pytest.approx(published, abs=5e-4)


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
    record = _run_pairs()
    return {
        "isolation": {"interpreter": {"build": {
            "distribution": "evermatter", "version": "1.2.3", "listed": True, "editable": False,
        }}},
        "options": {"release_candidate": "1.2.3", "table_diff": True, "embeddings": True},
        "reads_compared": _rule(record["pairs"])["cells"],
        "reads_store": {"unusable": 0},
        "reads_file": {"unusable": 0},
        "reads_paired": record,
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

    slow = _run_pairs(_slower(150, "search_memory"))
    judged = _rule(slow["pairs"])
    report["reads_paired"], report["reads_compared"] = {**slow, "first_look": judged["first_look"]}, judged["cells"]
    report["options"]["release_candidate"] = None
    totals = rehearsal.Acceptance.conclude(run)
    assert totals["verdict"] == {"7.6": "fail", "5.7": "incomplete"}
    summary = rehearsal.accept_summary_markdown(report, totals)
    assert "  - reads — fail: store mode is slower in first_request, first_search" in summary
    assert "| first_search | 24 | 150.0 | 150.0 to 150.0 | 150.0 to 150.0 | 100.0 | fail |" in summary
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


def test_a_run_over_fewer_pages_than_the_read_rule_needs_never_passes():
    record = _run_pairs()
    assert _judged(record)[0] == "pass"
    for pair in record["pairs"]:
        for start in pair["starts"]:
            start["calls"] = [call for call in start["calls"] if call["path"] != PAGES[0]["path"]]
    verdict, reason = _judged(record)
    assert verdict == "incomplete" and "later_search" in reason


def test_a_served_start_takes_the_environment_and_program_it_is_given(layout, monkeypatch):
    """The job start differs from every other start in these two alone."""
    import fastmcp
    from fastmcp.client import transports

    seen = {}

    class Transport:
        def __init__(self, **kwargs):
            seen.update(kwargs)

    class Client:
        def __init__(self, transport, **kwargs):
            pass

        async def __aenter__(self):
            return self

    monkeypatch.setattr(transports, "StdioTransport", Transport)
    monkeypatch.setattr(fastmcp, "Client", Client)
    # No process is started, so the start stops at its own count of served processes.
    monkeypatch.setattr(rehearsal, "descendants", lambda pid: [])
    rig = SimpleNamespace(env={"A": "1"}, serves=0, python="python", layout=layout)

    def started(**how):
        with pytest.raises(RuntimeError, match="found 0"):
            asyncio.run(rehearsal.Served(rig, "start", **how).__aenter__())
        return seen["args"], seen["env"]

    assert started() == (["-m", "evermatter", "--transport", "stdio"], {"A": "1"})
    assert started(env={"B": "2"}, program=("-c", "code", "answer")) == (
        ["-c", "code", "answer", "--transport", "stdio"], {"B": "2"},
    )

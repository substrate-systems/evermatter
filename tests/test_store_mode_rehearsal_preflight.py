"""The rehearsal driver must be unable to reach the installation that runs beside it.

The realistic failure is a driver that falls back to the live state root, vault or coordinator,
because one setting arrived from the environment or the interpreter. Each refusal and each
isolation setting that stops that is proved here; nothing here starts a service.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import importlib.util
import json
import os
import socket
import sqlite3
import stat
import subprocess
import sys
import time
from argparse import Namespace
from datetime import datetime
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


#: Nine invented pages, as the run samples them.
PAGES = [{"path": f"page-{n}.md", "query": f"page {n}", "bytes": 300, "id": None} for n in range(1, 10)]
#: One invented call time, well under the slow-page line.
BASE = 500.0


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
    warm = {"recall_seconds": 0.0, "lanes_seconds": 0.0, "warm_up_seconds": 0.0}
    return {"load_average": [0.5, 0.5, 0.5], "start_seconds": 1.0, "warm": warm, "calls": calls, "stop": {}}


def _even(mode, pair, tool, repeat, position):
    return BASE


def _slower(by, tool, *, later=False):
    """Store mode takes ``by`` ms longer on one tool, on its first or on its later requests."""

    def ms(mode, pair, asked, repeat, position):
        return BASE + (by if mode == "store" and asked == tool and (repeat > 0) == later else 0.0)

    return ms


def _first(extra):
    """Store mode's first calls differ from file mode's by ``extra(pair, tool)`` ms."""

    def ms(mode, pair, tool, repeat, position):
        return BASE + (extra(pair, tool) if mode == "store" and repeat == 0 else 0.0)

    return ms


def _noisy(by):
    """Every store-mode call takes ``by`` ms longer, half a millisecond more or less from pair to pair."""

    def ms(mode, pair, tool, repeat, position):
        return BASE + (by + _swing(pair, 0.5) if mode == "store" else 0.0)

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
        return BASE + (extra(pair) if first else 0.0)

    return ms


def _run_pairs(ms=_even, *, trial=None, record=None, log=None, stop_at=None, stop_with=TimeoutError, pages=PAGES):
    record = {"trial_pairs": trial, "pairs": [], "unfinished": []} if record is None else record

    async def serve(mode, number, ordered, repeats):
        if stop_at == (number, mode):
            raise stop_with("the run stopped here")
        if log is not None:
            log.append((number, mode, [page["path"] for page in ordered], repeats))
        return _start(number, mode, ordered, repeats, ms)

    asyncio.run(rehearsal.run_pairs(record, pages, serve, lambda: None))
    return record


def _judged(record):
    return rehearsal.reads_verdict({"reads_paired": record})


def _rule(pairs, trial=None):
    return rehearsal.compare_reads(rehearsal.pair_values(pairs), trial)


def _verdicts(cells):
    return {cell: found["verdict"] for cell, found in cells.items()}


def _set_ms(record, mode, pages, ms, tool="read_page"):
    """Give ``mode``'s calls of ``tool`` on ``pages`` the time ``ms``, in every pair."""
    for pair in record["pairs"]:
        for call in next(start for start in pair["starts"] if start["mode"] == mode)["calls"]:
            if call["tool"] == tool and call["path"] in pages:
                call["ms"] = ms
    return record


def _stall(record, mode, numbers, tool="read_page", ms=10_000.0):
    """In each of the pairs ``numbers``, give one later call of ``mode`` the time ``ms``, on another page each."""
    for number in numbers:
        start = next(start for start in record["pairs"][number - 1]["starts"] if start["mode"] == mode)
        later = [call for call in start["calls"] if call["tool"] == tool and call["repeat"] > 0]
        later[number % len(later)]["ms"] = ms
    return record


def _accept_args(**changes):
    found = {
        "embeddings": True, "cpu_threads": None, "embed_model": None, "pages": 9, "trial_pairs": None,
        "release_candidate": None, "recovery_bound": 1.0, "embed_bound": 1.0, "plant_policy": False,
        "plant_relationships": False, "no_table_diff": False, "seed": 7, "no_file_watcher": False,
        "long_step_seconds": 60, "warm_bound": 1.0, "noise_only": False,
    }
    return Namespace(**{**found, **changes})


def _acceptance(layout, args, earlier=None, *, files="f1"):
    build = {"version": "1.2.3", "files_sha256": files}
    interpreter = {"build": build, "vault_state_dir": str(layout.scratch / "state" / "v")}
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
        shift = (number - 1) % 9
        assert first[2] == second[2] == names[shift:] + names[:shift]
        assert first[3] == second[3] == 1  # one later round of every page in each start
    # With an odd number of pages every page is the first one in pairs of either mode order.
    assert {(pair["pages"][0], pair["order"][0]) for pair in record["pairs"]} == {
        (name, mode) for name in names for mode in ("store", "file")
    }


@pytest.mark.parametrize(
    ("ms", "pairs", "verdict", "reason"),
    [
        pytest.param(_even, 24, "pass", "meets the read rule and nothing is proven slower",
                     id="equal"),
        pytest.param(_noisy(3), 24, "incomplete",
                     "first_search is slower after 24 pairs, interval 2.8 to 3.2 ms with a margin of 100 ms",
                     id="small-proven-slowdown-is-no-pass"),
        pytest.param(_slower(25, "read_page"), 24, "incomplete",
                     "first_read is slower after 24 pairs, interval 25.0 to 25.0 ms with a margin of 25 ms; "
                     "9 pages are proven slower in store mode, in first_read; the owner decides",
                     id="exactly-at-the-read-margin"),
        pytest.param(_slower(100, "search_memory", later=True), 24, "incomplete",
                     "later_search is slower after 24 pairs", id="exactly-at-the-search-margin"),
        pytest.param(_slower(26, "read_page"), 24, "fail", "beyond the margin in first_read", id="above-first-read"),
        pytest.param(_slower(26, "read_page", later=True), 24, "fail", "beyond the margin in later_read",
                     id="above-later-read"),
        pytest.param(_slower(26, "search_memory", later=True), 24, "incomplete", "later_search is slower",
                     id="search-margin-is-wider"),
        pytest.param(_slower(101, "search_memory"), 24, "fail", "in first_request, first_search",
                     id="above-first-search"),
        # A mean above the margin is no fail while the interval still reaches it.
        pytest.param(_first(lambda pair, tool: (40 + _swing(pair, 100) if pair <= 24 else 80) if tool == "read_page"
                            else 0.0), 48, "fail", "beyond the margin in first_read", id="open-then-wholly-above"),
        # At 48 pairs a proven slowdown is decided, though the interval still passes the margin.
        pytest.param(_first(lambda pair, tool: (40 + _swing(pair, 100) if pair <= 24 else 10) if tool == "read_page"
                            else 0.0), 48, "incomplete", "first_read is slower after 48 pairs",
                     id="open-then-slower"),
        # At 95 % the first 24 pairs would decide this: at 97.5 % they leave it open.
        pytest.param(_first(lambda pair, tool: _swing(pair, 215) if tool == "search_memory" else 0.0), 48,
                     "pass", "meets", id="both-looks-at-the-higher-confidence"),
        pytest.param(_first(lambda pair, tool: _swing(pair) if tool == "read_page" else 0.0), 48, "incomplete",
                     "first_read is open after 48 pairs", id="still-open-at-48"),
        # The first request is judged like any other cell: a passing search decides nothing for it.
        pytest.param(_one_search(_swing), 48, "incomplete", "first_request is open after 48 pairs",
                     id="open-first-request-takes-no-verdict"),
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


def test_a_run_that_owes_48_pairs_judges_every_cell_on_all_of_them_and_reports_both_intervals():
    # Read pairs 1 to 24 leave only the first read open. Pairs 25 to 48 then slow every first search.
    record = _run_pairs(_open_reads(lambda pair, tool: 500.0 if tool == "search_memory" and pair > 24 else 0.0))
    judged = _rule(record["pairs"])

    assert len(record["pairs"]) == 48
    cells, look = judged["cells"], judged["first_look"]
    assert {cell: found["pairs"] for cell, found in cells.items()} == dict.fromkeys(rehearsal.READ_CELLS, 48)
    assert look["first_read"]["verdict"] == "open"
    assert (look["first_search"]["verdict"], cells["first_search"]["verdict"]) == ("pass", "fail")
    record["first_look"] = look
    summary = rehearsal.reads_summary({"reads_compared": cells, "reads_paired": record})
    for cell in rehearsal.READ_CELLS:
        row = next(line for line in summary if line.startswith(f"| {cell} | 48 |"))
        for found in (look[cell], cells[cell]):
            assert " to ".join(f"{end:.1f}" for end in found["interval_ms"]) in row
    # Until the extension is in, the cells stay as the first pairs judged them.
    early = _rule(record["pairs"][:30])
    assert (early["cells"]["first_read"]["verdict"], early["cells"]["first_read"]["pairs"]) == ("open", 24)
    assert early["cells"]["first_search"] == early["first_look"]["first_search"]
    assert "30 of the 48 pairs that the run owes are finished" in early["row"][1]
    assert set(_verdicts(_rule(record["pairs"][:23])["cells"]).values()) == {"unmeasured"}


def test_a_cell_that_failed_at_the_first_look_is_judged_on_all_48_pairs_too():
    record = _run_pairs(_open_reads(lambda pair, tool: 150.0 if tool == "search_memory" and pair <= 24 else 0.0))

    judged = _rule(record["pairs"])
    cell = judged["cells"]["first_search"]
    assert len(record["pairs"]) == 48 and judged["first_look"]["first_search"]["verdict"] == "fail"
    assert (cell["verdict"], cell["pairs"], cell["mean_ms"]) == ("slower", 48, 75)
    assert "first_search is slower after 48 pairs" in judged["row"][1]


# --- One page, calls that stall, and the mean of a start ----------------------------------------


def _one_call_slower(by, tool="read_page"):
    """In store mode one later ``tool`` call of each start takes ``by`` ms longer, on a page that moves."""

    def ms(mode, pair, asked, repeat, position):
        slow = mode == "store" and asked == tool and repeat > 0 and position == pair % len(PAGES)
        return BASE + (by if slow else 0.0)

    return ms


def test_slow_calls_that_no_median_shows_are_slower_on_average():
    record = _run_pairs(_one_call_slower(400.0))  # under the stall line

    judged = _rule(record["pairs"])
    assert set(_verdicts(judged["cells"]).values()) == {"pass"}
    assert judged["slower_pages"] == judged["stalls"] == []
    # Above the margin of 25 ms too: the mean never fails.
    assert judged["row"] == (
        "incomplete",
        "later_read is slower on average after 24 pairs, interval 44.4 to 44.4 ms; the owner decides",
    )
    summary = rehearsal.reads_summary({
        "reads_compared": judged["cells"], "reads_slower_means": judged["slower_means"], "reads_paired": record,
    })
    assert "| later_read | 24 | 44.4 | 44.4 to 44.4 | slower on average |" in summary


def test_stalls_of_a_few_pairs_are_slower_on_average():
    record = _run_pairs()
    for number in range(1, 7):  # four stalls in each of six pairs: too few pairs for the sign test
        start = next(start for start in record["pairs"][number - 1]["starts"] if start["mode"] == "store")
        for call in [call for call in start["calls"] if call["tool"] == "search_memory" and call["repeat"] > 0][:4]:
            call["ms"] = 10_000.0

    judged = _rule(record["pairs"])
    assert judged["stalls"] == [] and judged["slower_pages"] == []
    assert [found["cell"] for found in judged["slower_means"]] == ["later_search"]
    assert judged["row"][0] == "incomplete"


@pytest.mark.parametrize(
    ("record", "named_by"),
    [
        pytest.param(lambda: _run_pairs(_slower(20, "read_page", later=True)), "cells", id="the-median"),
        pytest.param(lambda: _set_ms(_run_pairs(), "store", {PAGES[0]["path"]}, 900.0), "slower_pages", id="a-page"),
        pytest.param(lambda: _stall(_run_pairs(), "store", range(1, 15)), "stalls", id="stalls"),
    ],
)
def test_a_cell_that_another_finding_names_is_not_named_again_for_its_mean(record, named_by):
    judged = _rule(record()["pairs"])

    if named_by == "cells":
        assert judged["cells"]["later_read"]["verdict"] == "slower"
    else:
        assert "later_read" in {found["cell"] for found in judged[named_by]}
    assert "later_read" not in {found["cell"] for found in judged["slower_means"]}
    assert "later_read is slower on average" not in judged["row"][1]


def test_an_open_cell_can_be_slower_on_average_and_still_gets_24_more_pairs():
    # Five of nine calls swing far one way or the other, so the median is open; the mean is higher in every pair.
    def ms(mode, pair, tool, repeat, position):
        if mode != "store" or tool != "search_memory" or repeat == 0:
            return BASE
        most = position < 5
        if pair % 2:
            return BASE + (400.0 if most else -300.0)
        return BASE + (-300.0 if most else 500.0)

    record = _run_pairs(ms)

    judged = _rule(record["pairs"])
    assert len(record["pairs"]) == 48 and judged["first_look"]["later_search"]["verdict"] == "open"
    assert judged["cells"]["later_search"]["verdict"] == "open"
    assert [(found["cell"], found["pairs"]) for found in judged["slower_means"]] == [("later_search", 48)]
    assert "later_search is slower on average after 48 pairs" in judged["row"][1]


def test_the_summary_gives_both_modes_start_and_warm_up_times_side_by_side():
    record = _run_pairs()
    for pair in record["pairs"]:
        store = next(start for start in pair["starts"] if start["mode"] == "store")
        store["start_seconds"] = 3.0
        store["warm"] = {"recall_seconds": 2.0, "lanes_seconds": 0.5, "warm_up_seconds": 4.0}

    summary = rehearsal.reads_summary({"reads_paired": record})

    header = summary.index("| median of the starts, not judged | store | file |")
    assert summary[header + 2 : header + 5] == [
        "| start seconds | 3.0 | 1.0 |", "| warm-up seconds | 6.5 | 0.0 |",
        "| of these, until the log named the warm-up's end | 4.0 | 0.0 |",
    ]


@pytest.mark.parametrize(
    ("store", "file", "verdict"),
    [
        (10_000.0, 10_000.0, None),  # no slower than file mode
        (10_000.0, 11_000.0, None),
        (600.0, 500.0, "slower"),
        (1_000.0, 500.0, "slower"),  # the line itself is not over it
        (1_001.0, 500.0, "fail"),
    ],
)
def test_a_page_proven_slower_fails_over_the_line_and_is_slower_under_it(store, file, verdict):
    slow = {PAGES[0]["path"]}
    record = _set_ms(_set_ms(_run_pairs(), "store", slow, store), "file", slow, file)

    found = {(page["cell"], page["path"]): page["verdict"] for page in _rule(record["pairs"])["slower_pages"]}
    expected = {} if verdict is None else {(cell, PAGES[0]["path"]): verdict for cell in ("first_read", "later_read")}
    assert found == expected


@pytest.mark.parametrize(("mean", "named"), [(60.0, False), (80.0, True)])
def test_the_pages_share_the_97_5_percent_level(mean, named):
    # Differences of one page, `mean` plus or minus 100 ms: over 24 pairs the 97.5 % interval alone is above
    # zero from a mean of 50 ms, and corrected for nine pages from about 70 ms.
    record = _run_pairs()
    for pair in record["pairs"]:
        store = next(start for start in pair["starts"] if start["mode"] == "store")
        for call in store["calls"]:
            if call["path"] == PAGES[0]["path"] and call["tool"] == "read_page" and call["repeat"] > 0:
                call["ms"] = BASE + mean + _swing(pair["pair"], 100.0)

    found = _rule(record["pairs"])["slower_pages"]
    assert [(page["cell"], page["pairs"]) for page in found] == ([("later_read", 24)] if named else [])


def test_one_slow_page_reaches_the_owner_in_the_row_and_the_summary():
    record = _set_ms(_run_pairs(), "store", {PAGES[2]["path"]}, 900.0)

    judged = _rule(record["pairs"])
    assert set(_verdicts(judged["cells"]).values()) == {"pass"}
    assert judged["row"] == (
        "incomplete", "1 pages are proven slower in store mode, in first_read, later_read; the owner decides"
    )
    summary = rehearsal.reads_summary({
        "reads_compared": judged["cells"], "reads_slower_pages": judged["slower_pages"], "reads_paired": record,
    })
    for cell in ("first_read", "later_read"):
        assert f"| page-3.md | {cell} | 24 | 900.0 | 500.0 | 400.0 to 400.0 | slower |" in summary


def test_pages_that_take_seconds_in_store_mode_fail_though_no_median_of_a_start_moves():
    slow = {page["path"] for page in PAGES[:3]}
    record = _set_ms(_run_pairs(), "store", slow, 10_000.0)

    judged = _rule(record["pairs"])
    assert set(_verdicts(judged["cells"]).values()) == {"pass"}
    verdict, reason = judged["row"]
    assert verdict == "fail" and reason.startswith(
        "3 pages are proven slower in store mode and take over 1,000 ms there, in first_read, later_read; "
    )
    assert "later_read has 72 calls over 1,000 ms in store mode and 0 in file mode" in reason


@pytest.mark.parametrize(
    ("store", "file", "proven", "on_average"),
    [
        (range(1, 7), (), False, True),  # six pairs that differ cannot reach the sign test's level
        (range(1, 8), (), True, False),
        (range(1, 9), (9,), False, True),  # eight of nine pairs do not reach it either
        (range(1, 15), (15,), True, False),
        (range(1, 13), range(13, 25), False, False),
    ],
)
def test_calls_over_a_second_in_proven_more_pairs_are_slower(store, file, proven, on_average):
    record = _stall(_stall(_run_pairs(), "store", store), "file", file)

    judged = _rule(record["pairs"])
    assert set(_verdicts(judged["cells"]).values()) == {"pass"} and judged["slower_pages"] == []
    assert [found["cell"] for found in judged["stalls"]] == (["later_read"] if proven else [])
    assert [found["cell"] for found in judged["slower_means"]] == (["later_read"] if on_average else [])
    assert judged["row"][0] == ("incomplete" if proven or on_average else "pass"), judged["row"]


def test_a_stall_is_named_with_both_counts_in_the_row_and_the_summary_also_beside_a_fail():
    record = _stall(_stall(_run_pairs(), "store", range(1, 15)), "file", (15,))
    reason = ("later_read has 14 calls over 1,000 ms in store mode and 1 in file mode, more in store mode in "
              "14 of the 15 pairs that differ")
    judged = _rule(record["pairs"])
    assert judged["row"] == ("incomplete", f"{reason}; the owner decides")
    summary = rehearsal.reads_summary({
        "reads_compared": judged["cells"], "reads_stalls": judged["stalls"], "reads_calls": judged["calls"],
        "reads_paired": record,
    })
    assert "| later_read | 14 | 1 | 14 | 15 | 0.0005 | slower |" in summary
    assert "| store | later_read | 10000.0 | 14 |" in summary

    # A cell that fails does not hide it.
    for pair in record["pairs"]:
        for start in pair["starts"]:
            for call in start["calls"]:
                if start["mode"] == "store" and call["tool"] == "search_memory" and call["repeat"] == 0:
                    call["ms"] = BASE + 300.0
    verdict, found = _rule(record["pairs"])["row"]
    assert verdict == "fail" and found.startswith("store mode is slower beyond the margin in ") and reason in found


def test_the_summary_gives_the_slowest_call_and_the_calls_over_a_second_also_on_a_pass():
    record = _run_pairs()
    record["pairs"][0]["starts"][0]["calls"][3]["ms"] = 4_000.0  # one read, in store mode
    judged = _rule(record["pairs"])
    assert judged["row"][0] == "pass"

    summary = rehearsal.reads_summary({
        "reads_compared": judged["cells"], "reads_calls": judged["calls"], "reads_paired": record,
    })
    for cell in rehearsal.READ_CELLS:
        assert any(line.startswith(f"| {cell} | 24 |") and line.endswith("| pass |") for line in summary), cell
    assert "| store | first_read | 4000.0 | 1 |" in summary
    assert "| file | first_read | 500.0 | 0 |" in summary


def test_unusable_reads_never_pass_and_no_pair_is_dropped():
    record = _run_pairs()
    store = next(s for s in record["pairs"][0]["starts"] if s["mode"] == "store")
    store["calls"][1]["usable"] = False
    assert _judged(record) == ("incomplete", "unusable reads: 1 in store mode, 0 in file mode")

    for call in store["calls"]:
        call["usable"] = call["usable"] and not (call["tool"] == "read_page" and call["repeat"] == 0)
    cell = _rule(record["pairs"])["cells"]["first_read"]
    assert cell["verdict"] == "unmeasured" and cell["differences_ms"].count(None) == 1 and cell["pairs"] == 24


def test_unusable_reads_of_a_pair_that_was_cut_short_count(layout):
    record = {"trial_pairs": None, "pairs": [], "unfinished": []}
    with pytest.raises(asyncio.CancelledError):  # pair 6 starts in file mode, so that start is done
        _run_pairs(record=record, stop_at=(6, "store"), stop_with=asyncio.CancelledError)
    record["open"]["starts"][0]["calls"][0]["usable"] = False
    acceptance = _acceptance(layout, _accept_args())
    acceptance.report["reads_paired"] = record

    def counted():
        acceptance.judge_reads()
        assert "unusable reads: 0 in store mode, 1 in file mode" in _judged(record)[1]
        return {mode: acceptance.report[f"reads_{mode}"]["unusable"] for mode in rehearsal.MODES}

    assert counted() == {"store": 0, "file": 1}  # the report of a stopped run
    _run_pairs(record=record)  # pair 6 is served again, and its first start stays in the report
    assert len(record["pairs"]) == 24 and len(record["unfinished"]) == 1
    assert counted() == {"store": 0, "file": 1}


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
    # A trial judges no cell and no page.
    slow = _run_pairs(_slower(900, "read_page"), trial=8)
    assert _judged(slow)[0] == "incomplete" and len(slow["pairs"]) == 8

    # A report that says it is a trial never passes, however many pairs it holds.
    full = {**_run_pairs(), "trial_pairs": 23}
    assert _judged(full) == ("incomplete", "a trial of 23 pairs never passes")


def test_a_resumed_run_continues_the_sequence_without_dropping_or_repeating_a_pair():
    record = {"trial_pairs": None, "pairs": [], "unfinished": []}
    with pytest.raises(asyncio.CancelledError):  # pair 6 starts in file mode, so one start is done
        _run_pairs(record=record, stop_at=(6, "store"), stop_with=asyncio.CancelledError)
    assert len(record["pairs"]) == 5 and len(record["open"]["starts"]) == 1

    resumed, log = json.loads(json.dumps(record)), []  # what the report holds
    _run_pairs(record=resumed, log=log)

    assert [entry[:2] for entry in log[:3]] == [(6, "file"), (6, "store"), (7, "store")]
    assert [pair["pair"] for pair in resumed["pairs"]] == list(range(1, 25))
    assert resumed["pairs"][:5] == record["pairs"]
    assert [len(half["starts"]) for half in resumed["unfinished"]] == [1] and "open" not in resumed
    assert _judged(resumed)[0] == "pass"  # an interrupt is no failed start


def test_a_failed_start_is_recorded_and_keeps_the_reads_from_passing_after_a_resume():
    record = {"trial_pairs": None, "pairs": [], "unfinished": []}
    with pytest.raises(TimeoutError):
        _run_pairs(record=record, stop_at=(6, "store"))
    assert record["failed_starts"] == [
        {"pair": 6, "mode": "store", "error": "TimeoutError", "reason": "the run stopped here"}
    ]

    resumed = json.loads(json.dumps(record))
    _run_pairs(record=resumed)

    assert len(resumed["pairs"]) == 24
    assert _judged(resumed) == ("incomplete", "failed starts: pair 6 in store mode (TimeoutError)")
    summary = rehearsal.reads_summary({"reads_paired": resumed})
    assert "- Failed start — pair 6 in store mode (TimeoutError): the run stopped here" in summary


def test_a_failed_settle_start_is_written_to_the_report_before_the_error_leaves(layout):
    layout.out.mkdir()
    run, _, _ = _paired(layout, _CAUGHT_UP, _INDEXED)
    answered = run.read_start

    async def never_warms(rig, label, pages, repeats):
        if label == "settle-file":
            raise TimeoutError("Search lanes did not finish warming before the measurement")
        return await answered(rig, label, pages, repeats)

    run.read_start = never_warms
    with pytest.raises(TimeoutError):
        asyncio.run(run.paired_reads())

    written = json.loads((layout.out / "report.json").read_text())
    assert rehearsal.reads_verdict(written) == (
        "incomplete",
        "the read comparison did not run; failed starts: the settle start in file mode (TimeoutError)",
    )


_NOISE_LABELS = [f"noise-{number:02d}-file" for number in range(1, 7)]
#: Added to the six starts of the noise check: their standard deviation, 37.4 ms, is over the 25 ms margin
#: of the two read cells and under the 100 ms margin of the other three.
_SCATTER = (-50.0, -30.0, -10.0, 10.0, 30.0, 50.0)


def _scattered(run):
    """Make the starts of the noise check differ by `_SCATTER`; every other start answers as before."""
    answered = run.read_start

    async def read_start(rig, label, pages, repeats):
        found = await answered(rig, label, pages, repeats)
        if label.startswith("noise-"):
            for call in found["calls"]:
                call["ms"] += _SCATTER[int(label.split("-")[1]) - 1]
        return found

    run.read_start = read_start


def _noise_starts(ms):
    return [_start(number, "file", PAGES, 1, ms) for number in range(1, 7)]


def test_the_start_noise_of_each_cell_is_measured_against_its_own_margin():
    even = rehearsal.start_noise(_noise_starts(_even))
    assert even["above"] == [] and {cell["sd_ms"] for cell in even["cells"].values()} == {0.0}

    found = rehearsal.start_noise(_noise_starts(
        lambda mode, number, tool, repeat, position: BASE + _SCATTER[number - 1]
    ))

    assert found["above"] == ["first_read", "later_read"]
    assert {cell: round(value["sd_ms"], 1) for cell, value in found["cells"].items()} == {
        cell: 37.4 for cell in rehearsal.READ_CELLS
    }
    assert {cell: value["limit_ms"] for cell, value in found["cells"].items()} == rehearsal.MARGINS_MS


def test_a_cell_that_a_start_gave_no_value_is_above_its_limit():
    starts = _noise_starts(_even)
    for call in starts[2]["calls"]:
        call["usable"] = call["tool"] != "read_page"

    found = rehearsal.start_noise(starts)

    assert found["above"] == ["first_read", "later_read"]
    assert found["cells"]["first_read"]["sd_ms"] is None
    assert "first_read unmeasured of 25 ms" in rehearsal.noise_text(found)


def test_no_pair_starts_above_the_noise_limit_and_a_repeat_adds_its_attempt(layout):
    layout.out.mkdir()
    run, served, closed = _paired(layout, _CAUGHT_UP, _INDEXED)
    _scattered(run)

    with pytest.raises(RuntimeError, match="No pair started; find the load and start again") as stopped:
        asyncio.run(run.paired_reads())

    assert "first_read 37.4 of 25 ms" in str(stopped.value) and "first_search 37.4 of 100 ms" in str(stopped.value)
    assert served == ["settle-store", "settle-file", *_NOISE_LABELS] and closed
    written = json.loads((layout.out / "report.json").read_text())
    record = written["reads_paired"]
    assert record["pairs"] == [] and not record.get("failed_starts")
    assert [attempt["above"] for attempt in record["noise_attempts"]] == [["first_read", "later_read"]]
    assert rehearsal.reads_verdict(written) == ("incomplete", "the read comparison did not run")
    summary = "\n".join(rehearsal.reads_summary(written))
    assert "- Start noise, check 1 — above the limit in first_read, later_read" in summary

    again, served, _ = _paired(layout, _CAUGHT_UP, _INDEXED)
    again.report["reads_paired"] = rehearsal.earlier_reads(layout.out / "report.json")
    asyncio.run(again.paired_reads())

    record = again.report["reads_paired"]
    assert [bool(attempt["above"]) for attempt in record["noise_attempts"]] == [True, False]
    assert len(record["pairs"]) == 24 and served[2:8] == _NOISE_LABELS


def test_a_resume_with_pairs_does_not_repeat_the_noise_check(layout):
    layout.out.mkdir()
    run, served, _ = _paired(layout, _CAUGHT_UP, _INDEXED)
    run.report["reads_paired"]["pairs"] = _run_pairs()["pairs"][:23]
    _scattered(run)

    asyncio.run(run.paired_reads())

    assert served == ["settle-store", "settle-file", "pair-24-file", "pair-24-store"]
    assert "noise_attempts" not in run.report["reads_paired"]


@pytest.mark.parametrize("finished", [0, 24], ids=["before-the-pairs", "beside-finished-pairs"])
def test_the_noise_check_alone_serves_no_pair_and_judges_nothing(layout, finished):
    layout.out.mkdir()
    run, served, closed = _paired(layout, _CAUGHT_UP, _INDEXED, noise_only=True)
    pairs = _run_pairs()["pairs"][:finished]
    run.report["reads_paired"]["pairs"] = list(pairs)

    asyncio.run(run.paired_reads())

    assert served == ["settle-store", "settle-file", *_NOISE_LABELS] and closed
    assert run.noise_attempt["above"] == [] and run.report["reads_paired"]["pairs"] == pairs


def test_a_noise_start_that_fails_is_kept_as_an_attempt_and_is_no_failed_start(layout):
    layout.out.mkdir()
    run, _, _ = _paired(layout, _CAUGHT_UP, _INDEXED)
    answered = run.read_start

    async def stops_answering(rig, label, pages, repeats):
        if label == "noise-03-file":
            raise TimeoutError("no answer")
        return await answered(rig, label, pages, repeats)

    run.read_start = stops_answering
    with pytest.raises(TimeoutError):
        asyncio.run(run.paired_reads())

    record = json.loads((layout.out / "report.json").read_text())["reads_paired"]
    assert record["noise_attempts"] == [{"failed": "start 3 (TimeoutError): no answer"}]
    assert record["pairs"] == [] and not record.get("failed_starts")


def test_the_noise_check_alone_does_not_overwrite_a_report_with_pairs(layout, live, tmp_path):
    stage, cache = tmp_path / "stage", tmp_path / "cache"
    stage.mkdir()
    cache.mkdir()
    layout.out.mkdir()
    report = layout.out / "report.json"
    kept = json.dumps({"reads_paired": {"pairs": [{"pair": 1}]}})
    report.write_text(kept)
    args = Namespace(
        vault=layout.vault, scratch=layout.scratch, out=layout.out, never=[live], state_from=stage,
        model_cache=cache, embeddings=True, pages=9, trial_pairs=None, resume_from=report, noise_only=True,
    )

    with pytest.raises(rehearsal.Refusal, match="which --noise-only would overwrite"):
        rehearsal.accept_command(args)

    assert report.read_text() == kept and not layout.scratch.exists()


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

    # The same version, built from other files.
    rebuilt = _acceptance(layout, _accept_args(), rehearsal.earlier_reads(report), files="f2")
    rebuilt.read_cases = PAGES
    with pytest.raises(RuntimeError, match="these differ: build_files"):
        rebuilt.same_sequence()

    # The starts of a run from before the timing rule had a version.
    written = json.loads(report.read_text())
    del written["reads_paired"]["identity"]["timing_rule"]
    report.write_text(json.dumps(written))
    retimed = _acceptance(layout, _accept_args(), rehearsal.earlier_reads(report))
    retimed.read_cases = PAGES
    with pytest.raises(RuntimeError, match="these differ: timing_rule$"):
        retimed.same_sequence()


@pytest.mark.parametrize("numbers", [[2], [1, 1], [1, 3]])
def test_a_resume_refuses_pairs_out_of_sequence(tmp_path, numbers):
    report = tmp_path / "report.json"
    report.write_text(json.dumps({"reads_paired": {"pairs": [{"pair": n} for n in numbers]}}))
    with pytest.raises(rehearsal.Refusal, match="out of sequence"):
        rehearsal.earlier_reads(report)


@pytest.mark.parametrize(
    ("changes", "refusal"),
    [
        ({}, "1 finished read pairs and 0 failed starts, which this run would overwrite"),
        ({"trial_pairs": 24}, "fewer than 24"),
        ({"pages": 7}, "--pages 7 can never pass the read rule: pass an odd number, at least 9"),
        ({"pages": 10}, "--pages 10 can never pass the read rule"),
        # A trial never passes, so it may read fewer pages: the next refusal is the one that stops it.
        ({"pages": 7, "trial_pairs": 4}, "1 finished read pairs"),
        ({"noise_only": True}, "--noise-only measures the file side of the read pairs"),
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
        "state_from": stage, "model_cache": None, "embeddings": False, "pages": 9, "trial_pairs": None,
        "resume_from": None, "noise_only": False, **changes,
    })
    with pytest.raises(rehearsal.Refusal, match=refusal):
        rehearsal.accept_command(args)
    assert report.read_text() == kept and not layout.scratch.exists()


def test_accept_keeps_a_report_that_holds_only_a_failed_start(layout, live, tmp_path):
    stage = tmp_path / "stage"
    stage.mkdir()
    layout.out.mkdir()
    report = layout.out / "report.json"
    report.write_text(json.dumps({"reads_paired": {"pairs": [], "failed_starts": [{"pair": 1}]}}))
    args = Namespace(
        vault=layout.vault, scratch=layout.scratch, out=layout.out, never=[live], state_from=stage,
        model_cache=None, embeddings=False, pages=9, trial_pairs=None, resume_from=None, noise_only=False,
    )
    with pytest.raises(rehearsal.Refusal, match="0 finished read pairs and 1 failed starts"):
        rehearsal.accept_command(args)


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

    before_the_pairs = ["settle-store", "settle-file", *_NOISE_LABELS]
    assert served[:10] == [*before_the_pairs, "pair-01-store", "pair-01-file"]
    assert len(served) == 56 and closed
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
            return {"chosen": [{}] * 10, "pages": 10, "eligible": 10}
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


def _saves(*intervals, **recorded):
    """Ordinary saves with invented served intervals, each committed half a second after its request."""
    return [
        {"served_interval": interval, "vector_interval": (0.1, 0.4), "commit_interval": [0.5, 0.5], **recorded}
        for interval in intervals
    ]


def _waited(low, high, unanswered=1, to_the_bound=False):
    """What one wait of the recovery window records, beside the answer that ended it."""
    return {"unanswered_interval": (low, high), "not_complete": unanswered, "to_the_bound": to_the_bound}


def _window(**changes):
    """A store-mode recovery window that meets D7b's rule: served before any ordinary save."""
    window = {
        "before": _waited(0.0, 0.0, 0), "after_trash": _waited(0.0, 0.0, 0),
        "matched_fixture": True, "measured_from_commit": True,
        "ordinary_saves": _saves(*[(1.0, 2.0)] * rehearsal.CONTROL_SAVES),
        "commit_interval": [0.5, 0.5], "unavailable_for": 0.2, "vector_interval": (0.0, 0.05),
        "served_interval": (0.2, 0.8), "recover": {"code": None}, "governed": True,
    }
    window.update(changes)
    return {key: value for key, value in window.items() if value is not ...}


def _never_served(unavailable, **changes):
    return _window(unavailable_for=unavailable, served_interval=..., vector_interval=..., **changes)


_SIDE = {
    "relationships": [["r1", "u1", "cites", None, "b.md", "ref-b"]],
    "retired": ["r7", "r8"],
    "units": [["u1", "a.md", "ref-a", "anchor"]],
    "orphans": [["a.md", None, "ref-b"]],
}


_CLASSES = {
    "state": "settled", "compared": 3, "behind": 0, "changes_waiting": 0, "missing_count": 0, "missing": [],
    "extra_count": 0, "extra": [],
}
_SETTLED = {
    "left": [], "differs": [], "unchecked": [], "unresolved": [], "withheld_by_label": [], "parent_missing": [],
    "queued_by_later_saves": 0, "classes": _CLASSES,
}
_LINEAGE = {
    "state": "settled", "waiting": 0, "behind": 0, "compared": 3, "lost": {}, "wrong": {}, "pending": {},
    "excused": {},
}
_ALIAS = ["exomem://memory/00000000-0000-4000-8000-000000000001#old", "unit-1"]
_KEPT = {
    "sensitivity_retired": [["gone.md", "health", 0, ""]], "sensitivity_removals": [],
    "sensitivity_retired_unknown": [], "sensitivity_assessments": [], "store_unit_aliases": [_ALIAS],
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
            "scope_rows_expected": ["a.md"], "class_policy": False,
            "scope_rows_held": {"page_scope_set": 3, "scope_set": 1},
            "compared_tables": list(rehearsal.DERIVED_TABLES), "file_tables_wrong": {},
        },
        "scope_queue_after_serving": _SETTLED,
        "lineage_after_serving": _LINEAGE,
        "kept_rows_before": _KEPT,
        "kept_rows_after": _KEPT,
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


def test_the_build_probe_hashes_the_installed_files_and_not_what_the_installer_writes(tmp_path):
    wheel = {"evermatter/__init__.py": "", "evermatter/server.py": "serve = 1\n"}

    def hashed(name, installer, files=wheel):
        root = _site(tmp_path / name)
        for listed, body in files.items():
            (root / listed).write_text(body)
        # The hashes stay as the wheel wrote them, whatever happens to the files afterwards.
        rows = [f"{listed},sha256=of-the-wheel," for listed in files] + [f"{row},sha256={name}," for row in installer]
        (root / "evermatter-1.2.3.dist-info" / "RECORD").write_text("\n".join(rows) + "\n")
        done = subprocess.run(
            [sys.executable, "-S", "-c", rehearsal._BUILD_PROBE + "\nprint(json.dumps(build_origin()))"],
            env={"PYTHONPATH": str(root)}, cwd=tmp_path, capture_output=True, text=True, check=True,
        )
        return json.loads(done.stdout)["files_sha256"]

    first = hashed("one", ["../../bin/evermatter", "evermatter-1.2.3.dist-info/INSTALLER"])
    second = hashed("two", ["../../bin/evermatter", "evermatter-1.2.3.dist-info/direct_url.json"])
    edited = hashed("three", [], {**wheel, "evermatter/server.py": "serve = 2\n"})

    assert first is not None and first == second != edited


@pytest.mark.parametrize(
    ("window", "verdict", "reason"),
    [
        pytest.param(_window(), "pass", "recovery served 0.20 to 0.80 s after its commit and 0.70 to 1.30 s after its "
                     "request, ordinary saves (median) 1.00 to 2.00 s after its commit and 1.50 to 2.50 s after its "
                     "request: not later", id="earlier"),
        pytest.param(_window(served_interval=(0.5, 1.0)), "pass", "not later", id="ends-where-the-saves-begin"),
        pytest.param(_window(served_interval=(1.5, 2.5)), "incomplete", "the owner decides", id="overlapping"),
        pytest.param(_window(served_interval=(3.0, 3.5)), "incomplete", "3.00 to 3.50 s", id="later-by-1-s"),
        pytest.param(_window(served_interval=(4.0, 4.5)), "incomplete", "the owner decides", id="exactly-2-s-later"),
        pytest.param(_window(served_interval=(4.5, 5.0)), "fail", "more than 2.0 s after the ordinary saves",
                     id="later-by-more-than-2-s"),
        pytest.param(_window(served_interval=(3.5, 4.8)), "incomplete", "the owner decides", id="straddling-2-s"),
        # A recovery that recall gives at once after its commit, and that commits later than an ordinary save.
        pytest.param(_window(commit_interval=[1.0, 1.0]), "incomplete", "1.20 to 1.80 s after its request",
                     id="commits-later-the-owner-decides"),
        pytest.param(_window(commit_interval=[4.5, 4.5]), "fail", "recovery 4.70 to 5.30 s after its request",
                     id="commits-more-than-2-s-later"),
        pytest.param(_never_served(0.0, commit_interval=[4.6, 4.7]), "fail",
                     "not served at 4.60 s after its request", id="never-served-and-commits-more-than-2-s-later"),
        # One slow save among three moves neither median.
        pytest.param(_window(ordinary_saves=_saves((1.0, 2.0), (1.0, 2.0), (30.0, 31.0)),
                             served_interval=(4.5, 5.0)), "fail", "more than 2.0 s", id="one-slow-save"),
        # A retry that an ordinary save also needs, then one that takes longer than any of the saves.
        pytest.param(_window(after_trash=_waited(0.4, 1.0)), "pass", "not later", id="retry-within-a-save"),
        pytest.param(_window(after_trash=_waited(3.0, 4.1)), "incomplete",
                     "no complete answer for 3.00 to 4.10 s after the trash", id="retry-the-owner-decides"),
        pytest.param(_window(after_trash=_waited(4.1, 5.2)), "fail", "4.10 to 5.20 s after the trash",
                     id="retry-more-than-2-s-longer"),
        pytest.param(_window(before=_waited(900.0, 901.0)), "fail", "900.00 to 901.00 s before the trash",
                     id="long-retry-before-the-trash"),
        pytest.param(_window(after_trash={"read_code": "NOT_FOUND"}), "incomplete",
                     "did not measure how long recall gave no complete answer after the trash", id="wait-not-recorded"),
        # A wait that no answer ended leaves no window to judge, and fails whatever that window says.
        pytest.param({"not_opened": "the search after the trash was incomplete",
                      "after_trash": _waited(9.0, 9.0, 40, to_the_bound=True)}, "fail",
                     "no complete answer after the trash within --warm-bound", id="wait-to-the-bound"),
        # Such an answer in a save raises the medians, so the recovery meets them only by the owner's ruling.
        pytest.param(_window(ordinary_saves=[*_saves((1.0, 2.0), (1.0, 2.0)), *_saves((1.0, 2.0), not_complete=1)]),
                     "incomplete", "1 of 3 ordinary saves waited for a complete answer: the owner decides",
                     id="one-save-waited"),
        pytest.param(_window(ordinary_saves=_saves(*[(1.0, 2.0)] * 3, not_complete=9), served_interval=(4.5, 5.0)),
                     "fail", "more than 2.0 s", id="every-save-waited-and-the-recovery-is-late"),
        # A page never given after such an answer fails for a save too, whatever else ended the measurement.
        pytest.param(_never_served(1.0, not_complete=40, to_the_bound=True, observation_error="changes"), "fail",
                     "40 answers that were not complete and did not give the page of the recovery", id="to-the-bound"),
        pytest.param(_window(ordinary_saves=[*_saves((1.0, 2.0)), {"not_complete": 40, "to_the_bound": True}]),
                     "fail", "the page of ordinary save 2 within --recovery-bound", id="to-the-bound-of-a-save"),
        pytest.param(_window(recover={"code": "LIFECYCLE_TRANSITION_MISMATCH"}), "fail", "refused",
                     id="refused-recovery"),
        pytest.param(_window(recover={"code": rehearsal.RETRY_CHANGED_ARGUMENTS}), "incomplete", "changed arguments",
                     id="refusal-of-the-runs-own-changed-retry"),
        pytest.param(_window(governed=False), "fail", "ungoverned", id="receipt-proof-shows-ungoverned"),
        pytest.param(_window(governed=...), "incomplete", "no receipt proof", id="rule-met-without-receipt-proof"),
        pytest.param(_window(vector_interval=...), "incomplete", "own vectors", id="without-own-vectors"),
        pytest.param(_never_served(4.5), "fail", "not served at 4.50 s", id="never-served-and-past-2-s"),
        pytest.param(_never_served(3.0), "incomplete", "own vectors", id="never-served-within-2-s"),
        pytest.param(_window(served_interval=..., unavailable_for=3.0), "incomplete", "--recovery-bound",
                     id="not-served-with-own-vectors"),
        pytest.param(_never_served(4.5, commit_interval=...), "incomplete", "own vectors",
                     id="absence-without-a-commit-bracket"),
        pytest.param(_never_served(4.5, observation_error="concurrent store changes"), "incomplete",
                     "observation error", id="absence-beside-an-observation-error"),
        pytest.param(_window(ordinary_saves=[*_saves((1.0, 2.0)), {"vector_interval": (0.1, 0.4)}]), "incomplete",
                     "1 of 3 ordinary saves gave a served interval", id="a-save-never-served"),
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
        ({"differences": [{"table": "page_scope_set", "keys": ["a.md"]}]}, "fail", "1 unexplained rows in 1 tables"),
        (None, "incomplete", "skipped"),
        ({"integrity": ...}, "incomplete", "lacks integrity"),
        ({"file_tables_wrong": {"store_binaries": ["a.bin"]}}, "fail", "1 rows of store_binaries differ"),
        ({"compared_tables": ["pages"]}, "incomplete", "did not compare"),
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
    ("queued", "expected", "settled", "verdict", "reason"),
    [
        (["a.md"], ["a.md"], _SETTLED, "pass", "1 queued scope rows settled in service"),
        (["a.md", "b.md"], ["a.md"], _SETTLED, "fail", "1 pages are queued that the rebuilt tables do not call for"),
        (["a.md"], ["a.md", "b.md"], _SETTLED, "fail", "1 pages that need a new scope row are not queued"),
        (["a.md"], ["a.md"], {**_SETTLED, "left": ["a.md"]}, "fail", "1 pages still wait"),
        (["a.md"], ["a.md"], {**_SETTLED, "differs": ["a.md"]}, "fail",
         "1 queued pages hold a scope set other than a fresh resolution"),
        (["a.md"], ["a.md"], {**_SETTLED, "unchecked": ["a.md"]}, "incomplete",
         "1 queued pages could not be resolved again"),
        (["a.md"], ["a.md"], None, "incomplete", "not checked after serving"),
        (["a.md"], ["a.md"], {**_SETTLED, "parent_missing": ["a.md"]}, "pass",
         "1 of them withheld because their parent page is missing"),
        # With no class scope too: a class comparison that did not cover every item is never silent.
        (["a.md"], ["a.md"], {**_SETTLED, "classes": {**_CLASSES, "behind": 1}}, "incomplete", "not all compared"),
        (["a.md"], ["a.md"], {**_SETTLED, "classes": {**_CLASSES, "extra_count": 1, "changes_waiting": 1}},
         "incomplete", "not all compared"),
        (["a.md"], ["a.md"], {**_SETTLED, "classes": {"state": "absent"}}, "incomplete", "not all compared"),
    ],
)
def test_the_queue_of_a_remigration_is_judged_against_the_tables_and_a_fresh_resolution(
    queued, expected, settled, verdict, reason
):
    report = _passing_report()
    report["after_migrate"].update(scope_rows_queued=queued, scope_rows_expected=expected)
    report["scope_queue_after_serving"] = settled

    found = rehearsal.remigrated_store_verdict(report)

    assert found[0] == verdict and reason in found[1], found
    assert ".md" not in found[1]  # the reason names counts; the pages stay in the private part


_UNDERIVED = [{"table": "page_scope_set", "keys": ["a.md", "b.md"]}, {"table": "scope_set", "keys": ["s1"]}]
_SWEPT = {**_SETTLED, "compared": 3}
_FINISHED = {"finished": True}


@pytest.mark.parametrize(
    ("changes", "ran", "settled", "verdict", "reason"),
    [
        ({}, _FINISHED, _SWEPT, "pass", "all 3 pages hold the scope set of a fresh resolution"),
        ({"early": {"compared": 2, "open": [], "unchecked": []}}, _FINISHED, _SWEPT, "pass",
         "2 pages held a scope row before serving, none of them too open"),
        ({"early": {"compared": 2, "open": ["b.md"], "unchecked": []}}, _FINISHED, _SWEPT, "fail",
         "1 scope rows place a page where a fresh resolution does not"),
        ({"early": {"compared": 2, "open": [], "unchecked": ["b.md"]}}, _FINISHED, _SWEPT, "incomplete",
         "before serving were not all checked"),
        ({"early": None}, _FINISHED, _SWEPT, "incomplete", "before serving were not all checked"),
        ({"differences": [*_UNDERIVED, {"table": "graph_edges", "keys": ["k"]}]}, _FINISHED, _SWEPT, "fail",
         "1 unexplained rows in 1 tables"),
        ({}, {"finished": False}, _SWEPT, "fail", "the scope pass did not finish"),
        ({}, _FINISHED, {**_SWEPT, "differs": ["b.md"]}, "fail", "1 pages hold a scope set other than"),
        ({}, _FINISHED, {**_SWEPT, "classes": {**_CLASSES, "missing_count": 2}}, "fail", "2 items lack a sensitivity"),
        ({}, _FINISHED, {**_SWEPT, "classes": {**_CLASSES, "extra_count": 1}}, "fail", "1 items hold a sensitivity"),
        ({}, _FINISHED, {**_SWEPT, "classes": {**_CLASSES, "extra_count": 1, "changes_waiting": 1}}, "incomplete",
         "not all compared"),
        ({}, _FINISHED, {**_SWEPT, "classes": {**_CLASSES, "behind": 1}}, "incomplete", "not all compared"),
        ({}, _FINISHED, {**_SWEPT, "classes": {"state": "absent"}}, "incomplete", "not all compared"),
        ({}, _FINISHED, {**_SWEPT, "unresolved": ["b.md"]}, "incomplete", "1 pages stay withheld"),
        ({}, _FINISHED, {**_SWEPT, "withheld_by_label": ["b.md"]}, "pass", "1 of them withheld for a label"),
        ({}, _FINISHED, {**_SWEPT, "queued_by_later_saves": 4}, "incomplete", "4 pages were queued again"),
        ({}, None, _SWEPT, "incomplete", "not checked after serving"),
        ({}, _FINISHED, None, "incomplete", "not checked after serving"),
        ({"class_policy": ...}, _FINISHED, _SWEPT, "incomplete", "lacks class_policy"),
    ],
)
def test_under_a_class_policy_no_scope_row_is_too_open_before_serving_and_each_is_fresh_after(
    changes, ran, settled, verdict, reason
):
    report, changes = _passing_report(), dict(changes)
    report["scope_rows_before_serving"] = changes.pop("early", {"compared": 0, "open": [], "unchecked": []})
    checked = {**report["after_migrate"], "class_policy": True, "differences": _UNDERIVED, **changes}
    report["after_migrate"] = {k: v for k, v in checked.items() if v is not ...}
    report["scope_pass_after_serving"] = ran
    report["scope_queue_after_serving"] = settled

    found = rehearsal.remigrated_store_verdict(report)

    assert found[0] == verdict and reason in found[1], found
    assert ".md" not in found[1]


def test_the_wait_for_the_scope_pass_ends_when_it_finishes_or_at_its_bound(monkeypatch):
    monkeypatch.setattr(rehearsal, "SCOPE_PASS_POLL_SECONDS", 0.0)
    answers = [{"finished": False, "queued": 2}, {"finished": True, "queued": 0}]
    run = SimpleNamespace(rig=SimpleNamespace(child=lambda *_: answers.pop(0)))

    assert rehearsal.Acceptance.wait_scope_pass(run, 60.0)["finished"] is True
    assert answers == []
    run.rig.child = lambda *_: {"finished": False, "queued": 2}
    assert rehearsal.Acceptance.wait_scope_pass(run, 0.0)["finished"] is False
    # With no class scope no scope pass of the epoch is waited for, only that nothing is owed.
    run.rig.child = lambda *_: {"finished": False, "settled": True}
    assert rehearsal.Acceptance.wait_scope_pass(run, 60.0, "settled")["settled"] is True


def test_every_table_of_the_store_is_compared_in_one_way_or_left_out_for_a_reason():
    from collections import Counter

    from evermatter.vault_store.store_guard import REGISTRY

    lists = (
        rehearsal.DERIVED_TABLES, rehearsal.FILE_TABLES, rehearsal.LINEAGE_TABLES, rehearsal.SNAPSHOT_TABLES,
        rehearsal.UNCOMPARED_TABLES,
    )
    placed = Counter(table for names in lists for table in names)

    assert {table: placed[table] for table in REGISTRY if placed[table] != 1} == {}
    assert sorted(set(placed) - set(REGISTRY)) == []

    report = _passing_report()
    run = SimpleNamespace(steps=[], report=report)
    summary = rehearsal.accept_summary_markdown(report, rehearsal.Acceptance.conclude(run))
    verdicts = summary.split("## Measurements")[0]
    assert all(table in verdicts for table in rehearsal.UNCOMPARED_TABLES)


@pytest.mark.parametrize(
    ("changes", "verdict", "reason"),
    [
        ({}, "pass", "3 lineage items and their rows equal a fresh derivation"),
        ({"excused": {"removed pages": 2}}, "pass", "2 excused for removed pages"),
        ({"lost": {"sensitivity_claims": {"count": 1, "rows": [["a.md"]]}}}, "fail", "1 lineage rows are lost"),
        ({"wrong": {"sensitivity_items": {"count": 2, "rows": [["a.md"]]}}}, "fail",
         "2 are wrong, in sensitivity_items"),
        ({"pending": {"sensitivity_names": {"count": 1, "rows": []}}, "waiting": 1}, "incomplete",
         "1 rows for a recheck"),
        ({"behind": 1, "waiting": 1}, "incomplete", "1 items wait for a derivation"),
        ({"state": "unsettled"}, "incomplete", "not all compared"),
        ({"state": "absent"}, "fail", "holds no lineage tables"),
        (None, "incomplete", "not compared after serving"),
    ],
)
def test_the_lineage_tables_are_judged_against_a_fresh_derivation(changes, verdict, reason):
    report = _passing_report()
    report["lineage_after_serving"] = None if changes is None else {**_LINEAGE, **changes}

    found = rehearsal.remigrated_store_verdict(report)

    assert found[0] == verdict and reason in found[1], found
    assert ".md" not in found[1]


@pytest.mark.parametrize(
    ("after", "verdict", "reason"),
    [
        (_KEPT, "pass", "1 rows kept of removed pages are unchanged"),
        ({**_KEPT, "sensitivity_retired": []}, "fail",
         "sensitivity_retired: 1 rows lost or changed, 0 added or changed"),
        ({**_KEPT, "sensitivity_retired": [["gone.md", "public", 0, ""]]}, "fail",
         "1 rows lost or changed, 1 added or changed"),
        ({**_KEPT, "sensitivity_assessments": [[1, "n", "[]", "[]", "owner", "t"]]}, "fail",
         "sensitivity_assessments: 0 rows lost or changed, 1 added"),
        (None, "incomplete", "not read both before the rollback and after"),
    ],
)
def test_the_rows_kept_of_removed_pages_are_the_same_after_the_remigration(after, verdict, reason):
    report = _passing_report()
    report["kept_rows_after"] = after

    found = rehearsal.remigrated_store_verdict(report)

    assert found[0] == verdict and reason in found[1], found
    assert ".md" not in found[1]


_RESTORED = "1 unit aliases are restored from the rollback's export"


@pytest.mark.parametrize(
    ("before", "after", "verdict", "reason"),
    [
        ([_ALIAS], [_ALIAS], "pass", _RESTORED),
        ([_ALIAS], [_ALIAS, ["other#new", "unit-2"]], "pass", _RESTORED),
        ([_ALIAS], [], "fail", "1 unit aliases are lost or changed"),
        ([_ALIAS], [[_ALIAS[0], "unit-2"]], "fail", "1 unit aliases are lost or changed"),
        ([_ALIAS], None, "fail", "1 unit aliases are lost or changed"),
        ([], [], "pass", "no unit alias to restore"),
        (None, [], "pass", "no unit alias to restore"),
    ],
    ids=["restored", "one-more", "lost", "rebound", "table-gone", "none", "no-table"],
)
def test_the_unit_aliases_return_from_the_rollbacks_export(before, after, verdict, reason):
    report = _passing_report()
    report["kept_rows_before"] = {**_KEPT, "store_unit_aliases": before}
    report["kept_rows_after"] = {**_KEPT, "store_unit_aliases": after}

    found = rehearsal.remigrated_store_verdict(report)

    assert found[0] == verdict and reason in found[1], found
    assert "exomem://" not in found[1]


def test_a_snapshot_without_the_unit_aliases_leaves_the_row_incomplete():
    report = _passing_report()
    report["kept_rows_after"] = {table: rows for table, rows in _KEPT.items() if table != "store_unit_aliases"}

    verdict, reason = rehearsal.remigrated_store_verdict(report)

    assert verdict == "incomplete" and "the unit aliases were not read" in reason, reason


@pytest.mark.parametrize("exported", [True, False], ids=["export", "no-export"])
def test_the_remigration_names_the_rollbacks_own_alias_export(layout, exported):
    run = _acceptance(layout, _accept_args())
    asked = []

    def store_json(name, *arguments, **options):
        asked.append((name, *arguments))
        return {"_exit": 0, "status": "migrated"}

    run.rig.store_json = store_json
    export = layout.export / "unit-aliases.jsonl"
    if exported:
        export.parent.mkdir(parents=True)
        export.write_text("")

    run.migrate()

    applied = asked[-1]
    assert applied[:2] == ("migrate", "--apply")
    assert ("--aliases-from" in applied) is exported
    if exported:
        assert applied[applied.index("--aliases-from") + 1] == str(export)


def test_the_summary_counts_the_queued_pages_and_names_three_of_a_mismatch_in_the_private_part():
    report = _passing_report()
    report["after_migrate"]["scope_rows_queued"] = ["a.md", "w.md", "x.md", "y.md", "z.md"]
    run = SimpleNamespace(steps=[], report=report)

    summary = rehearsal.accept_summary_markdown(report, rehearsal.Acceptance.conclude(run))

    verdicts, measurements = summary.split("## Measurements")
    assert "- Pages that the re-migration queued for a scope row — 5" in verdicts and "w.md" not in verdicts
    assert "- Re-migration queue, queued and not called for — 4, such as ['w.md', 'x.md', 'y.md']" in measurements
    assert "z.md" not in summary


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
    assert "  - reads — fail: store mode is slower beyond the margin in first_request, first_search" in summary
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


_NOT_GIVEN = {"read": False, "read_code": None, "search": False, "search_code": None, "hit": False, "search_ready": True}
_GIVEN = {**_NOT_GIVEN, "read": True, "search": True, "hit": True}
_READ_ASKS_AGAIN = {**_NOT_GIVEN, "read_code": "RETRIEVAL_INDEX_WARMING"}
_SEARCH_IS_PARTIAL = {**_GIVEN, "search": False, "search_ready": False}
_SEARCH_ASKS_AGAIN = {**_NOT_GIVEN, "read": True, "search_code": "RETRIEVAL_INDEX_WARMING", "search_ready": False}


@pytest.fixture
def measured(layout, monkeypatch):
    """Run `measured_write` over a write that commits at once and the given answers; the last one repeats."""
    from evermatter.vault_store import vectors

    store, side = layout.scratch.parent / "store.sqlite", layout.scratch.parent / "side.sqlite"
    with contextlib.closing(sqlite3.connect(store)) as conn:
        conn.execute("CREATE TABLE store_pages (path TEXT)")
        conn.commit()
    sqlite3.connect(side).close()

    class Probe:
        def __init__(self, store, side, page, head, absent, prepared=None):
            self.page, self.head, self.absent, self.commit, self.seq = page, head, absent, None, None

        def audit_head(self):
            return 0 if self.seq is None else self.seq

        def poll(self, sample):
            if self.commit is None:
                self.commit, self.seq = (self.absent, time.monotonic()), 1
            sample.setdefault("vector_interval", rehearsal.elapsed_bounds(self.commit, self.commit[1], time.monotonic()))
            return True

    monkeypatch.setattr(rehearsal, "DrainProbe", Probe)
    monkeypatch.setattr(rehearsal, "SERVED_POLL_SECONDS", 0.025)
    monkeypatch.setattr(rehearsal, "OBSERVATION_SECONDS", 0.001)
    monkeypatch.setattr(rehearsal, "guard_present", lambda vault, marker: False)
    monkeypatch.setattr(vectors, "current_cursor", lambda record: (0, 0))

    def write(answers, marker=None, bound=30.0):
        replied, left, sample = [], list(answers), {}

        async def door(client, key, operation, arguments):
            await asyncio.sleep(0.03)
            replied.append(True)
            return {}

        async def serves(client, page):
            assert replied, "recall was asked before the write's reply"
            return left.pop(0) if len(left) > 1 else left[0]

        run = SimpleNamespace(
            rig=SimpleNamespace(child=lambda program, payload=None, *args: ([str(store), str(side)], None)),
            args=SimpleNamespace(recovery_bound=bound), layout=layout, door=door, serves=serves,
        )
        asyncio.run(rehearsal.Acceptance.measured_write(
            run, None, {"path": "page.md"}, "key", "files.create", {}, sample, marker
        ))
        assert len(left) == 1, "an answer was not asked for"
        return sample

    return write


@pytest.mark.parametrize("marker", [None, {"event_id": "guard"}], ids=["ordinary-save", "recovery"])
@pytest.mark.parametrize(
    ("answer", "not_complete"),
    [
        pytest.param(_NOT_GIVEN, 0, id="the-page-is-absent"),
        # The vectors are stamped at once; recall gives the page only when its complete search names it.
        pytest.param(_SEARCH_IS_PARTIAL, 5, id="the-search-is-partial"),
        pytest.param(_READ_ASKS_AGAIN, 5, id="the-read-asks-for-a-retry"),
        pytest.param(_SEARCH_ASKS_AGAIN, 5, id="the-search-asks-for-a-retry"),
    ],
)
def test_every_wait_for_the_written_page_counts_in_its_served_interval(measured, marker, answer, not_complete):
    sample = measured([*[answer] * 5, _GIVEN], marker)

    assert "observation_error" not in sample
    lower, upper = sample["served_interval"]
    # Five answers without the page, a pause after each: the page was not given before the fifth.
    assert 0.08 <= lower <= upper < 2.0  # the pause of this loop, not POLL_SECONDS
    assert sample["vector_interval"][0] == 0.0
    assert (sample["not_complete"], sample["to_the_bound"]) == (not_complete, False)
    # The write commits at once and its reply takes longer, so the time from the request holds the reply.
    assert rehearsal.served_bounds(sample)["request"][0] >= 0.03 + 0.08


@pytest.mark.parametrize(
    ("answers", "not_complete", "to_the_bound", "error"),
    [
        pytest.param([_READ_ASKS_AGAIN], ..., True, None, id="a-retry-until-the-bound"),
        pytest.param([_SEARCH_IS_PARTIAL], ..., True, None, id="a-partial-search-until-the-bound"),
        pytest.param([_NOT_GIVEN], 0, False, None, id="absent-until-the-bound"),
        pytest.param([_READ_ASKS_AGAIN, {**_READ_ASKS_AGAIN, "search_code": "REFUSED"}], 2, None, "refused",
                     id="another-refusal-beside-the-retry"),
        pytest.param([_READ_ASKS_AGAIN, {**_NOT_GIVEN, "read_code": "REFUSED"}], 1, None, "refused",
                     id="another-refusal-after-the-retry"),
    ],
)
def test_a_written_page_that_recall_never_gives_has_no_served_interval(
    measured, answers, not_complete, to_the_bound, error
):
    sample = measured(answers, bound=0.2 if error is None else 30.0)

    assert "served_interval" not in sample
    assert sample.get("to_the_bound") is to_the_bound
    assert sample["not_complete"] == not_complete if not_complete is not ... else sample["not_complete"] > 0
    assert error in sample["observation_error"] if error else "observation_error" not in sample


@pytest.mark.parametrize("given", [True, False], ids=["given", "never-given"])
def test_file_mode_counts_the_answers_that_are_not_complete_in_its_recovery_time(layout, monkeypatch, given):
    answers = [_READ_ASKS_AGAIN, _SEARCH_IS_PARTIAL, *([_GIVEN] if given else [])]
    deleted = {**_NOT_GIVEN, "read_code": "NOT_FOUND"}

    class Served:
        def __init__(self, rig, label):
            self.client, self.start_seconds, self.started_at = None, 1.0, 30.0

        async def __aenter__(self):
            return self

        async def __aexit__(self, *failed):
            pass

        async def stop(self):
            return {}

    async def answered(*args, **kwargs):
        return {"trash_path": "trash/page.md"}

    async def baseline(client, page, *, trashed):
        return dict(deleted if trashed else _GIVEN)

    async def serves(client, page):
        return answers.pop(0) if len(answers) > 1 else answers[0]

    async def warmed(client, service):
        return {}

    for name, stand_in in (
        ("Served", Served), ("POLL_SECONDS", 0.02),
        ("tombstone_states", lambda vault, path: {}), ("guard_present", lambda vault, marker: False),
        ("deletion_marker", lambda vault, path, trash_path: {"event_id": "guard"}),
    ):
        monkeypatch.setattr(rehearsal, name, stand_in)
    run = SimpleNamespace(
        args=SimpleNamespace(warm_bound=9.0, recovery_bound=30.0 if given else 0.2, embeddings=True,
                             long_step_seconds=60.0),
        layout=layout, rig=SimpleNamespace(layout=layout, child=lambda *args: True), warm=warmed, door=answered,
        door_reconcile=answered, serves=serves, recovery_baseline=baseline, report={"restriction": {}},
        recovery_page={"path": "page.md", "bytes": 1},
    )

    found = asyncio.run(rehearsal.Acceptance.recovery_window(run, "window", False))

    assert found["to_the_bound"] is not given
    if given:
        assert found["not_complete"] == 2 and found["served_after_seconds"] >= 0.04
    else:
        assert found["not_complete"] > 0 and found["served_after_seconds"] is None


def test_the_summary_gives_the_served_and_vector_intervals_and_the_waits_for_an_answer():
    report = _passing_report()
    report["recovery_store"] = _window(after_trash=_waited(0.4, 1.0), not_complete=2)
    report["recovery_store"]["ordinary_saves"][1]["not_complete"] = 3
    report["recovery_file"] = {"not_complete": 40, "to_the_bound": True}
    run = SimpleNamespace(steps=[], report=report)

    summary = rehearsal.accept_summary_markdown(report, rehearsal.Acceptance.conclude(run))

    for line in (
        "- Ordinary save served intervals from commit (s) — [(1.0, 2.0), (1.0, 2.0), (1.0, 2.0)]",
        "- Ordinary save served intervals from request (s) — [(1.5, 2.5), (1.5, 2.5), (1.5, 2.5)]",
        "- Ordinary save answers that were not complete — [None, 3, None]",
        "- Store mode recovery answers that were not complete — 2\n",
        "- File mode recovery answers that were not complete — 40, and the page was not given within --recovery-bound",
        "- Ordinary save vector intervals from commit (s) — [(0.1, 0.4), (0.1, 0.4), (0.1, 0.4)]",
        "- Recovery vector interval from commit (s) — (0.0, 0.05)",
        "- Recovery served interval from commit (s) — (0.2, 0.8)",
        "- Recovery served interval from request (s) — (0.7, 1.3)",
        "- Store mode without a complete answer before the trash (s) — (0.0, 0.0); answers that were not complete — 0",
        "- Store mode without a complete answer after the trash (s) — (0.4, 1.0); answers that were not complete — 1",
        "- File mode without a complete answer after the trash (s) — unmeasured; answers that were not complete — unmeasured",
    ):
        assert line in summary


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


@pytest.mark.parametrize("product", ["exomem", "evermatter"])
def test_a_start_is_timed_only_after_its_own_warm_up_ended(tmp_path, product):
    """Defect: the timed calls began in the last seconds of a warm-up, whose collection stopped them."""
    import asyncio

    def ended(at):
        return json.dumps({"message": "warm complete: {'method_units': 1.0}", "ts": f"2026-01-01T00:00:{at:02d}+00:00"}) + "\n"

    since = datetime.fromisoformat("2026-01-01T00:00:30+00:00").timestamp()

    def wait():
        return asyncio.run(rehearsal.await_warm_up_end(tmp_path, since, bound=0.0))

    log = tmp_path / f"{product}.log"
    with pytest.raises(TimeoutError):
        wait()
    log.write_text(ended(20) + json.dumps({"message": "other", "ts": "2026-01-01T00:00:40+00:00"}) + "\n", encoding="utf-8")
    with pytest.raises(TimeoutError):  # The end of an earlier start's warm-up.
        wait()
    (tmp_path / f"{product}.log.1").write_text(ended(45), encoding="utf-8")  # The log rolled over after it.
    assert wait() == 0.0


@pytest.mark.parametrize("phase", ["a cold start", "the recovery window"])
def test_a_measured_phase_asks_nothing_before_its_warm_up_ended_within_one_bound(layout, monkeypatch, phase):
    events, bounds = [], []

    class Served:
        def __init__(self, rig, label):
            self.client, self.start_seconds, self.started_at = None, 1.0, 30.0

        async def __aenter__(self):
            return self

        async def __aexit__(self, *failed):
            pass

        async def stop(self):
            return {}

    async def recalled(client, bound):
        bounds.append(bound)
        await asyncio.sleep(0.05)
        return 1.0

    async def lanes_warmed(client, cases, bound):
        bounds.append(bound)
        await asyncio.sleep(0.05)
        return {"seconds": 0.5, "still_warming": []}

    async def ended(logs, since, bound):
        bounds.append(bound)
        events.append(("warm-up ended", logs, since))
        return 4.0

    async def asked(client, *request, **kwargs):
        events.append("asked")
        return {"error": {"code": "REFUSED"}}

    monkeypatch.setattr(rehearsal, "Served", Served)
    monkeypatch.setattr(rehearsal, "await_warm", recalled)
    monkeypatch.setattr(rehearsal, "await_lanes_warm", lanes_warmed)
    monkeypatch.setattr(rehearsal, "await_warm_up_end", ended)
    monkeypatch.setattr(rehearsal, "call", asked)
    run = SimpleNamespace(
        args=SimpleNamespace(warm_bound=9.0), layout=layout, rig=SimpleNamespace(layout=layout),
        door=asked, recovery_baseline=asked, recovery_page={"path": "page.md", "bytes": 1},
    )
    run.warm = functools.partial(rehearsal.Acceptance.warm, run)
    if phase == "a cold start":
        found = asyncio.run(rehearsal.Acceptance.read_start(run, run.rig, "start", PAGES[:1], 0))
    else:
        found = asyncio.run(rehearsal.Acceptance.recovery_window(run, "window", True))

    assert events == [("warm-up ended", layout.logs, 30.0), "asked", "asked"]
    assert rehearsal.warm_seconds(found) == 1.0 + 0.5 + 4.0
    # What one wait took is gone from the bound of the next.
    assert bounds[0] <= 9.0 and bounds[1] <= 8.96 and bounds[2] <= 8.92


_COMPLETE = {"read": False, "read_code": "NOT_FOUND", "search": False, "search_code": None, "hit": False,
             "search_ready": True}


@pytest.mark.parametrize(
    "unanswered",
    [
        pytest.param([], id="answered-at-once"),
        pytest.param([{"read_code": "RETRIEVAL_INDEX_WARMING"}] * 2, id="the-read-asks-for-a-retry"),
        pytest.param([{"search_code": "RETRIEVAL_INDEX_WARMING", "search_ready": False}] * 2,
                     id="the-search-asks-for-a-retry"),
        pytest.param([{"search_ready": False}] * 2, id="the-search-is-partial"),
    ],
)
def test_the_recovery_window_waits_for_a_complete_answer_and_records_the_wait(monkeypatch, unanswered):
    """Defect: the wait was in no record, so a store that asked for a retry for an hour looked like one that did not."""
    answers = [*({**_COMPLETE, **changed} for changed in unanswered), _COMPLETE]

    async def serves(client, page):
        return answers.pop(0)

    monkeypatch.setattr(rehearsal, "POLL_SECONDS", 0.02)
    run = SimpleNamespace(args=SimpleNamespace(warm_bound=30.0), serves=serves)

    found = asyncio.run(rehearsal.Acceptance.recovery_baseline(run, None, {}, trashed=True))

    low, high = found["unanswered_interval"]
    assert found["read_code"] == "NOT_FOUND" and not answers
    assert (found["not_complete"], found["to_the_bound"]) == (len(unanswered), False)
    assert 0.02 <= low < high if unanswered else (low, high) == (0.0, 0.0)


@pytest.mark.parametrize("step", rehearsal.RECOVERY_WAITS)
def test_a_wait_of_the_recovery_window_ends_at_the_warm_bound_and_fails_the_row(monkeypatch, step):
    """A store that never gives a complete answer must neither hold the run for ever nor leave the row open."""
    async def serves(client, page):
        return {**_COMPLETE, "search_ready": False}

    monkeypatch.setattr(rehearsal, "POLL_SECONDS", 0.01)
    run = SimpleNamespace(args=SimpleNamespace(warm_bound=0.05), serves=serves)

    found = asyncio.run(asyncio.wait_for(
        rehearsal.Acceptance.recovery_baseline(run, None, {}, trashed=step == "after_trash"), 30
    ))

    assert found["unanswered_interval"][0] >= 0.05 and found["to_the_bound"]
    verdict, _reason = rehearsal.store_recovery_verdict({"recovery_store": {step: found, "not_opened": "no window"}})
    assert verdict == "fail"


@pytest.mark.parametrize("count", [7, 8])
def test_a_run_over_too_few_or_an_even_number_of_pages_never_passes(count):
    record = _run_pairs(pages=PAGES[:count])

    assert _judged(record) == (
        "incomplete", f"pairs read [{count}] pages; the rule needs an odd number, at least 9"
    )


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

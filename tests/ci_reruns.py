"""Records the tests that pytest-rerunfailures reran, for CI's fresh-process check.

tests/conftest.py adds the option and registers the recorder. CI passes
--reran-tests-file only together with --reruns; scripts/ci_rerun_check.py then runs
each recorded test again in a new process.
"""

from __future__ import annotations

import socket
from pathlib import Path

import pytest


class RerunRecorder:
    def __init__(self, path: Path, *, controller: bool) -> None:
        self.path = path
        self.controller = controller

    def pytest_sessionstart(self, session: pytest.Session) -> None:
        # The plugin's xdist status socket sends a message that gets no reply and then a
        # request; Nagle's algorithm holds the request for a delayed ACK on every test.
        sock = getattr(getattr(session.config, "failures_db", None), "sock", None)
        if sock is not None:
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        # The xdist controller receives every worker's reports; only it writes the file. The
        # environment cannot tell: a pytest run nested inside a worker inherits PYTEST_XDIST_WORKER.
        if report.outcome == "rerun" and self.controller:
            # CI points it into test-results/, which the junit writer creates only at session end.
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as reran:
                reran.write(report.nodeid + "\n")


def add_option(parser: pytest.Parser) -> None:
    parser.addoption(
        "--reran-tests-file",
        default="",
        help="Append the node id of each test that pytest-rerunfailures reran to this file (CI).",
    )


def register(config: pytest.Config) -> None:
    if path := config.getoption("reran_tests_file", ""):
        recorder = RerunRecorder(Path(path), controller=not hasattr(config, "workerinput"))
        config.pluginmanager.register(recorder, "reran-tests-recorder")

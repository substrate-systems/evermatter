"""Each process role gets its own JSONL log file under the resolved log dir
so Windows never contends for a RotatingFileHandler across processes."""

from __future__ import annotations

import json
import logging
import subprocess
import sys
import threading
from pathlib import Path
from textwrap import dedent

import pytest

from evermatter import logging_config


@pytest.fixture(autouse=True)
def _restore_root_handlers():
    root = logging.getLogger()
    before = list(root.handlers)
    before_level = root.level
    yield
    for handler in list(root.handlers):
        if handler not in before:
            root.removeHandler(handler)
            handler.close()
    root.setLevel(before_level)


def test_server_process_writes_exomem_log(tmp_path: Path) -> None:
    logging_config.configure_logging(tmp_path, process="server")
    logging.getLogger("exomem.test").info("hello")
    assert (tmp_path / "exomem.log").exists()


def test_cli_process_writes_separate_file(tmp_path: Path) -> None:
    logging_config.configure_logging(tmp_path, process="cli")
    logging.getLogger("exomem.test").info("hello")
    assert (tmp_path / "exomem-cli.log").exists()
    assert not (tmp_path / "exomem.log").exists()


def test_media_process_writes_separate_file(tmp_path: Path) -> None:
    logging_config.configure_logging(tmp_path, process="media")
    logging.getLogger("exomem.test").info("hello")
    assert (tmp_path / "exomem-media.log").exists()


def test_reconfiguring_for_a_new_process_drops_the_old_handler(tmp_path: Path) -> None:
    logging_config.configure_logging(tmp_path, process="cli")
    logging_config.configure_logging(tmp_path, process="server")
    logging.getLogger("exomem.test").info("after reconfigure")
    assert (tmp_path / "exomem.log").exists()
    root = logging.getLogger()
    from logging.handlers import RotatingFileHandler

    rotating = [h for h in root.handlers if isinstance(h, RotatingFileHandler)]
    assert len(rotating) == 1


@pytest.mark.parametrize(("flag", "kept"), [("EVERMATTER_CLOUD_CELL", False), ("EVERMATTER_HOSTED_CELL", False), (None, True)])
def test_every_role_of_a_cell_keeps_content_out_of_its_log_file(tmp_path: Path, monkeypatch, flag, kept) -> None:
    """Each role is a process of its own, and the redaction is installed once for a whole process."""
    for name in ("EVERMATTER_CLOUD_CELL", "EVERMATTER_HOSTED_CELL"):
        monkeypatch.delenv(name, raising=False)
    if flag:
        monkeypatch.setenv(flag, "true")
    code = dedent("""
        import logging, sys
        from pathlib import Path
        from evermatter import logging_config
        logging_config.configure_logging(Path(sys.argv[1]), process=sys.argv[2])
        logging.getLogger("evermatter.media").warning("could not read %s", "Harbour notes.pdf")
    """)
    for role in logging_config._LOG_FILENAMES:
        folder = tmp_path / role
        subprocess.run([sys.executable, "-c", code, str(folder), role], check=True, timeout=120)
        written = "".join(path.read_text(encoding="utf-8") for path in folder.iterdir())
        assert written and ("Harbour notes.pdf" in written) is kept, role


@pytest.mark.parametrize(
    ("command", "flag", "kept"),
    [("cell-backup", "1", False), ("cell-backup", None, False), ("cell-import", "1", False), ("cell-import", None, True)],
)
def test_a_cell_job_keeps_content_out_of_what_it_prints(monkeypatch, command, flag, kept) -> None:
    """A Job opens no log file: its warnings go to stderr, and the pod's log keeps them. The backup Jobs run without
    the cell flag; an import also runs on a personal install, where its text stays."""
    for name in ("EVERMATTER_CLOUD_CELL", "EVERMATTER_HOSTED_CELL"):
        monkeypatch.delenv(name, raising=False)
    if flag:
        monkeypatch.setenv("EVERMATTER_CLOUD_CELL", flag)
    code = dedent("""
        import logging, sys
        from evermatter import __main__, runtime_resources
        def work(*args, **kwargs):
            logging.getLogger("evermatter.job").warning("could not read %s", "Harbour notes.pdf")
            return 0
        __main__._run_command = __main__._run_cli = work
        runtime_resources.bootstrap = lambda *args, **kwargs: None
        sys.exit(__main__.main([sys.argv[1]]))
    """)
    done = subprocess.run([sys.executable, "-c", code, command], capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr
    assert ("Harbour notes.pdf" in done.stderr) is kept


def test_configured_log_file_is_jsonl(tmp_path: Path) -> None:
    logging_config.configure_logging(tmp_path, process="server")
    logging.getLogger("exomem.test").info("a plain message")
    log_path = tmp_path / "exomem.log"
    line = log_path.read_text(encoding="utf-8").splitlines()[-1]
    payload = json.loads(line)
    assert payload["message"] == "a plain message"
    assert payload["level"] == "INFO"


def test_http_log_queue_reports_dropped_records_when_the_file_recovers(tmp_path, monkeypatch):
    monkeypatch.setattr(logging_config, "_HTTP_LOG_QUEUE_SIZE", 2)
    entered, release = threading.Event(), threading.Event()
    emit = logging_config._ReopeningRotatingFileHandler.emit

    def stall(handler, record):
        if record.msg == "first":
            entered.set()
            release.wait(5)
        emit(handler, record)

    monkeypatch.setattr(logging_config._ReopeningRotatingFileHandler, "emit", stall)
    handler = logging_config.configure_logging(tmp_path, queued=True)
    log = logging.getLogger("exomem.test")
    try:
        log.info("first")
        assert entered.wait(3)
        for message in ("kept one", "kept two", "dropped one", "dropped two"):
            log.info(message)
    finally:
        release.set()
        handler.close()

    rows = [json.loads(line) for line in (tmp_path / "exomem.log").read_text().splitlines()]
    assert [row["message"] for row in rows if row["event"] is None] == ["first", "kept one", "kept two"]
    assert [row["fields"] for row in rows if row["event"] == "log_write_error"] == [{"dropped_records": 2}]


def test_http_log_queue_reports_a_record_lost_to_a_file_error_after_recovery(tmp_path, monkeypatch):
    should_roll = logging_config._ReopeningRotatingFileHandler.shouldRollover

    def unavailable(handler, record):
        if record.msg == "lost":
            raise OSError("log storage is unavailable")
        return should_roll(handler, record)

    monkeypatch.setattr(logging_config._ReopeningRotatingFileHandler, "shouldRollover", unavailable)
    handler = logging_config.configure_logging(tmp_path, queued=True)
    log = logging.getLogger("exomem.test")
    try:
        log.info("lost")
        log.info("recovered")
    finally:
        handler.close()

    rows = [json.loads(line) for line in (tmp_path / "exomem.log").read_text().splitlines()]
    assert [row["message"] for row in rows if row["event"] is None] == ["recovered"]
    assert [row["fields"] for row in rows if row["event"] == "log_write_error"] == [{"dropped_records": 1}]


def test_interpreter_shutdown_does_not_wait_for_a_stalled_http_file_sink(tmp_path):
    code = dedent("""
        import logging
        import sys
        import threading
        from pathlib import Path
        from evermatter.logging_config import configure_logging

        handler = configure_logging(Path(sys.argv[1]), queued=True)
        entered = threading.Event()

        def stall(_record):
            entered.set()
            threading.Event().wait()

        handler.emit = stall
        logging.getLogger("exomem.test").info("pending log")
        assert entered.wait(3)
    """)
    subprocess.run([sys.executable, "-c", code, str(tmp_path)], check=True, timeout=6)


def test_log_max_mb_and_backups_env_configure_the_rotating_handler(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from logging.handlers import RotatingFileHandler

    monkeypatch.setenv("EVERMATTER_LOG_MAX_MB", "2")
    monkeypatch.setenv("EVERMATTER_LOG_BACKUPS", "3")
    logging_config.configure_logging(tmp_path, process="server")
    handler = next(h for h in logging.getLogger().handlers if isinstance(h, RotatingFileHandler))
    assert handler.maxBytes == 2 * 1024 * 1024
    assert handler.backupCount == 3


def test_log_max_mb_env_invalid_falls_back_to_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from logging.handlers import RotatingFileHandler

    monkeypatch.setenv("EVERMATTER_LOG_MAX_MB", "not-a-number")
    logging_config.configure_logging(tmp_path, process="server")
    handler = next(h for h in logging.getLogger().handlers if isinstance(h, RotatingFileHandler))
    assert handler.maxBytes == 5 * 1024 * 1024


def test_exomem_log_level_env_takes_precedence_over_fastmcp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("EVERMATTER_LOG_LEVEL", "WARNING")
    monkeypatch.setenv("FASTMCP_LOG_LEVEL", "DEBUG")
    logging_config.configure_logging(tmp_path, process="server", level=logging.INFO)
    assert logging.getLogger().level == logging.WARNING


# --- __main__._is_cli_only_invocation --------------------------------------


def test_doctor_is_a_cli_only_invocation() -> None:
    from evermatter.__main__ import _is_cli_only_invocation

    assert _is_cli_only_invocation(["doctor"]) is True


def test_a_core_op_is_a_cli_only_invocation() -> None:
    from evermatter.__main__ import _is_cli_only_invocation

    assert _is_cli_only_invocation(["ask_memory", "hi"]) is True


def test_bare_serve_is_not_a_cli_only_invocation() -> None:
    from evermatter.__main__ import _is_cli_only_invocation

    assert _is_cli_only_invocation([]) is False
    assert _is_cli_only_invocation(["--transport", "stdio"]) is False


def test_main_configures_cli_logging_for_doctor_but_not_for_serve(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import evermatter.__main__ as main_module

    monkeypatch.setenv("EVERMATTER_LOG_DIR", str(tmp_path))
    monkeypatch.setattr(main_module, "_dispatch_main", lambda raw: 0)

    assert main_module.main(["doctor"]) == 0
    assert (tmp_path / "exomem-cli.log").exists()

    for handler in list(logging.getLogger().handlers):
        logging.getLogger().removeHandler(handler)
        handler.close()

    monkeypatch.setenv("EVERMATTER_LOG_DIR", str(tmp_path / "unused-by-serve"))
    assert main_module.main([]) == 0
    assert not (tmp_path / "unused-by-serve").exists()


def test_main_dispatches_trace_and_logs_end_to_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    import evermatter.__main__ as main_module

    monkeypatch.setenv("EVERMATTER_LOG_DIR", str(tmp_path))
    assert main_module.main(["trace", "no-such-request-id"]) == 0
    assert "No records found" in capsys.readouterr().out

    (tmp_path / "exomem.log").write_text("hello-from-server-log\n", encoding="utf-8")
    assert main_module.main(["logs", "tail", "--file", "server", "-n", "5"]) == 0
    assert "hello-from-server-log" in capsys.readouterr().out

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _run_import_probe(code: str) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT / "src")
    env["EVERMATTER_DISABLE_EMBEDDINGS"] = "1"
    env["EVERMATTER_DISABLE_MEDIA_EXTRACTION"] = "1"
    env["EVERMATTER_DISABLE_RELEVANCE_CHECK"] = "1"
    return subprocess.run(
        [sys.executable, "-c", code],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )


def test_commands_import_does_not_load_media_numpy_stack() -> None:
    result = _run_import_probe(
        """
import sys
from evermatter import commands
assert "numpy" not in sys.modules
assert "evermatter.preserve" not in sys.modules
assert "evermatter.extract" not in sys.modules
assert "evermatter.video_frames" not in sys.modules
"""
    )
    assert result.returncode == 0, result.stderr


def test_commands_import_does_not_load_store_libraries() -> None:
    # Every CLI call imports commands without opening a collection store;
    # SQLAlchemy and Alembic cost each such cold start about 120 ms.
    result = _run_import_probe(
        """
import sys
from evermatter import commands
assert "sqlalchemy" not in sys.modules
assert "alembic" not in sys.modules
"""
    )
    assert result.returncode == 0, result.stderr


def test_server_import_does_not_load_media_numpy_stack() -> None:
    result = _run_import_probe(
        """
import sys
import evermatter.server
assert "numpy" not in sys.modules
assert "evermatter.preserve" not in sys.modules
assert "evermatter.extract" not in sys.modules
assert "evermatter.video_frames" not in sys.modules
"""
    )
    assert result.returncode == 0, result.stderr


def test_cli_entry_import_does_not_load_numpy() -> None:
    # The CLI entry is the other process root a module-level numpy edge could
    # ship through; pin it alongside commands and server so the next eager
    # import is caught before CI.
    result = _run_import_probe(
        """
import importlib
import sys
importlib.import_module("evermatter.__main__")
assert "numpy" not in sys.modules
assert "evermatter.embeddings" not in sys.modules
"""
    )
    assert result.returncode == 0, result.stderr


def test_extract_import_and_media_type_check_do_not_load_numpy() -> None:
    result = _run_import_probe(
        """
import sys
from evermatter import extract
assert extract.media_type_for("demo.pdf") == "pdf"
assert "numpy" not in sys.modules
assert "evermatter.semantic_segments" not in sys.modules
"""
    )
    assert result.returncode == 0, result.stderr


def test_governance_tool_import_does_not_load_membership_only_modules() -> None:
    result = _run_import_probe(
        """
import sys
from evermatter.governance import tool
assert "evermatter.claims" not in sys.modules
assert "evermatter.voice_profiles" not in sys.modules
"""
    )
    assert result.returncode == 0, result.stderr

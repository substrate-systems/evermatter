"""The service's route brings an append and a new page to the engine.

`native/test_served_saves.py` compares the cases of `write_conformance.cases_append` with Python, and the unit tests of
`note/append.rs` name each argument that gives a call back.

Run it with ``PYTHONPATH=src:tests:benchmarks:native pytest native/test_note_append.py``. It needs no engine.
"""

from __future__ import annotations

import functools
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

COMMAND = "manage_memory_file"


@pytest.mark.parametrize(("arguments", "asks"), [
    ({"operation": "append", "path": "Quay.md", "content": "Oar"}, True),
    ({"operation": "create", "path": "Quay.md", "content": "Oar"}, True),
    ({"operation": "delete", "path": "Quay.md", "confirm": True}, False),
])
def test_the_route_hands_a_ported_file_operation_to_the_engine_and_no_other(
    arguments: dict[str, Any], asks: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Catches a file operation that the switch cannot bring to the engine, and one that the engine does not have."""
    from evermatter import commands, save_route

    asked: list[tuple[str, str]] = []

    def save(_manager: Any, _root: Path, public: str, wire: Any, *_arguments: Any, **_keys: Any) -> dict[str, Any]:
        asked.append((public, wire["operation"]))
        return {"leaf_result": {}}

    monkeypatch.setattr(save_route, "is_on", lambda _command: True)
    monkeypatch.setattr(save_route, "_save", save)
    leaf = next(command.leaf for command in commands.PRODUCT_COMMANDS if command.name == COMMAND)
    command = SimpleNamespace(name=COMMAND, leaf=functools.wraps(leaf)(lambda *_injected, **_arguments: {}))
    save_route.run(None, command, (tmp_path,), arguments, key=None, public_key=None)  # type: ignore[arg-type]
    assert asked == ([(COMMAND, f"files.{arguments['operation']}")] if asks else [])

"""A kept file's record is looked up by its own id and by nothing a caller can shape into a path."""

from __future__ import annotations

from pathlib import Path

from evermatter import write_intake_pins


def test_an_id_that_is_not_a_pin_id_never_reaches_the_file_system(vault: Path) -> None:
    """Defect: the id went into a path as given, so `../name` asked about a file outside the kept store."""
    store = write_intake_pins._store(vault)  # noqa: SLF001 - where the records live
    store.mkdir(parents=True, exist_ok=True)
    (store.parent / "outside.json").write_text("{}", encoding="utf-8")
    pin_id = "0123456789abcdef0123456789abcdef"
    (store / f"{pin_id}.json").write_text("{}", encoding="utf-8")

    assert write_intake_pins.keeps(vault, pin_id) is True
    assert write_intake_pins.keeps(vault, f"../{store.parent.name}/outside") is False
    assert write_intake_pins.keeps(vault, "../outside") is False

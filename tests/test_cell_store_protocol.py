"""cellctl cannot import the product, so each side keeps the outcomes that end a store attempt with a success."""

from __future__ import annotations

from pathlib import Path

import pytest

from evermatter import cell_store
from evermatter.vault_store import mode

CODES = sorted({value for value in vars(cell_store).values()
                if isinstance(value, str) and value.startswith("CELL_STORE_")})


@pytest.mark.parametrize("code", CODES)
def test_the_cell_and_cellctl_agree_on_what_needs_the_operators_word(tmp_path, monkeypatch, code):
    """Defect: a code on one list alone blocks a cell for ever, or lets a failed cell try again by itself."""
    for part in ("cellctl", "key-custodian"):
        monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "infra" / part / "src"))
    from cellctl import cell_readiness

    vault = tmp_path / "root/vault"
    vault.mkdir(parents=True)
    cell_store._write_record(vault, {"v": cell_store.RECORD_VERSION, "consumed": ["a" * 64], "last": code,
                                     "attempts": [{"id": "a" * 64, "action": "migrate", "outcome": code}]})
    in_store = code in (cell_store.MIGRATED, cell_store.ALREADY_STORE)
    monkeypatch.setattr(mode, "store_mode_active", lambda _vault: in_store)
    asks = "retry_after" in cell_store.readiness_block(vault)
    assert asks == (code not in cell_readiness.STORE_SUCCESS)


def test_cellctl_names_no_success_that_the_cell_does_not_report(monkeypatch):
    for part in ("cellctl", "key-custodian"):
        monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "infra" / part / "src"))
    from cellctl import cell_readiness

    assert set(cell_readiness.STORE_SUCCESS) <= set(CODES)

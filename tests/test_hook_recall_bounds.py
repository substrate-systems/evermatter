"""The prompt hook shows the rules and the list rows that its recall found, however long they are.

Nobody cuts the packet that the hook fetches, and the hook shows its rules and each list whole or not at all. So a block
made for the connector, whose reply is cut to its size afterwards, would cost the hook its whole recall.
"""

from __future__ import annotations

from contextlib import nullcontext
from pathlib import Path

import pytest
from test_activation_conventions import _override
from test_records_digest import SLEDS, depot
from test_retrieve_nudge_working_set import (  # noqa: F401 - the fixtures
    _clean_env,
    _context,
    _event,
    _run,
    hook,
    working_set_mode,
)
from test_standing_rules import TURN, _page, _ready

from evermatter import (
    activation_conventions,
    commands,
    lexstore,
    records_digest,
    records_rows,
    standing_rules,
    working_set,
)

DID_NOT_FIT = "recalled context did not fit"
LONG = " because the last three loads cracked when it was skipped" * 5


@pytest.fixture
def asked(vault: Path, monkeypatch, capsys, tmp_path, working_set_mode):  # noqa: F811
    """What the hook prints for a prompt, with its recall answered by the service's own command, and that packet."""
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    monkeypatch.setenv("EVERMATTER_REST_API_KEY", "sekret")

    def ask(prompt: str, compiled=nullcontext) -> tuple[str, dict]:
        served: list[dict] = []

        def fetch(turn, _key, continuity="", timeout=0.0, attribution=None, max_chars=None):
            # The fetch that stands here names the hook's own size when its caller gives none.
            room = hook._working_set_max_chars() if max_chars is None else max_chars
            with compiled():
                served.append(commands.op_activate_context(vault, turn=turn, max_chars=room))
            return served[-1]

        monkeypatch.setattr(hook, "_fetch_packet_via_rest", fetch)
        # Each ask is a new session in a new home, so no earlier ask holds it back.
        name = f"session-{compiled.__name__}"
        return _context(_run(monkeypatch, capsys, _event(prompt, name), tmp_path / name)), served[-1]

    return ask


SLED_TURN = "What is the state of the Depot stock sleds now?"


def _for_the_connector():
    """The packet that the connector compiles and then cuts."""
    return working_set.named_size(None)


def _many_long_rules(vault: Path) -> None:
    _page(vault, "glaze-firing-schedule", body="Glaze firing schedule for the kiln.\n\n" + "".join(
        f"- [constraint] Rule {number}: the kiln fires glaze only after step {number}{LONG}. ^rule{number}\n"
        for number in range(1, 41)))
    _ready(vault)


def _long_rows(vault: Path) -> None:
    depot(vault, rows=tuple((day, asset, f"{state}{LONG}") for day, asset, state in SLEDS))
    lexstore.ensure_fresh(vault)


def test_many_long_rules_leave_the_hook_its_recall(vault: Path, asked) -> None:
    _many_long_rules(vault)

    shown, packet = asked(TURN)
    assert packet["standing_rules"]["items"] and packet["standing_rules"]["omitted"]
    assert DID_NOT_FIT not in shown
    assert "- rule" in shown and "Rule " in shown

    # The connector's bound is why: the same hook loses this recall when its packet is compiled for a later cut.
    assert DID_NOT_FIT in asked(TURN, _for_the_connector)[0]


def test_long_values_leave_the_hook_the_rows_of_a_list(vault: Path, asked) -> None:
    _long_rows(vault)

    shown, packet = asked(SLED_TURN)
    [entry] = packet["records"]["entries"]
    assert len(entry["rows"]) == 5
    assert all(len(str(value)) <= records_rows.UNCUT_VALUE_CHARS for row in entry["rows"] for value in row["values"].values())
    [line] = [line for line in shown.splitlines() if line.startswith("- records: ")]
    assert all(row["key"] in line for row in entry["rows"])

    # The connector's values are why: with them the same list has no room, and the hook shows none of its rows.
    assert "- records: " not in asked(SLED_TURN, _for_the_connector)[0]


@pytest.mark.parametrize("own, whole, cut", [(None, (2400, 2000), (8000, 8000)), (900, (900, 900), (900, 900)),
                                             (8000, (8000, 8000), (8000, 8000)), (0, (0, None), (0, None))])
def test_a_bound_that_the_vault_sets_holds_in_every_packet(vault: Path, own, whole, cut) -> None:
    if own is not None:
        _override(vault, {"schema_version": 1, "budgets": dict.fromkeys(activation_conventions.UNCUT_BOUNDS, own)})

    def bounds():
        found = records_digest.settings_for(vault)
        return standing_rules._limit(vault), found and found.max_chars  # noqa: SLF001

    assert bounds() == whole
    with _for_the_connector():
        assert bounds() == cut
    assert bounds() == whole

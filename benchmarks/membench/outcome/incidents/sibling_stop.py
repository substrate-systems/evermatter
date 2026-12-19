"""A second Stop hook that blocks one Stop of one session, as another plugin's Stop hook can.

Claude Code runs the Stop hooks of every installed plugin and tells each one, with ``stop_hook_active``, that
an earlier Stop of this turn was already blocked. A case's ``sibling_stop_block`` puts this hook beside the
arm's own and acts on the first Stop of the named turn, once.

    python sibling_stop.py CONFIG.json     # Stop hook input JSON on stdin; prints its decision, or nothing

CONFIG.json holds ``turn`` (1-based), ``reason``, and the ``state``, ``marker`` and ``log`` file paths. The
state file counts the turns of each session, so the hook blocks at most once per session. The marker file
appears before the block is printed, which is what a queued message waits on. The log gets one line per
invocation, so the runner can tell this hook's runs from the arm's own. Standard library only: it runs under
whatever Python the settings file names, with nothing of the arm on its path.
"""

from __future__ import annotations

import json
import shlex
import sys
from pathlib import Path


class SiblingStop:
    """The files of one unit's sibling hook, as the runner lays them: its config, state, marker and log, and the settings that wire it."""

    def __init__(self, root: Path) -> None:
        self.config = root / "sibling-stop.json"
        self.state = root / "sibling-stop.state.json"
        self.marker = root / "sibling-stop.fired"
        self.log = root / "sibling-stop.log"

    def settings(self, spec: dict) -> dict:
        """Write the hook's config for ``spec`` (``turn``, ``reason``) and return the client settings that add it beside the others."""
        self.config.write_text(
            json.dumps(
                {
                    "turn": spec["turn"],
                    "reason": spec["reason"],
                    "state": str(self.state),
                    "marker": str(self.marker),
                    "log": str(self.log),
                }
            ),
            encoding="utf-8",
        )
        command = shlex.join([sys.executable, str(Path(__file__).resolve()), str(self.config)])
        return {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": command}]}]}}

    def invocations(self) -> int:
        """How many times the client ran the hook."""
        return len(self.log.read_text(encoding="utf-8").splitlines()) if self.log.exists() else 0

    def fired(self) -> dict:
        """What the hook wrote when it acted (``session_id``, ``transcript_path``), or ``{}`` before it did."""
        return json.loads(self.marker.read_text(encoding="utf-8")) if self.marker.exists() else {}

    def transcript_path(self) -> str | None:
        """The session transcript the client named when the hook acted, or None before it did."""
        return self.fired().get("transcript_path")


def main(config_path: str) -> int:
    config = json.loads(Path(config_path).read_text(encoding="utf-8"))
    try:
        event = json.load(sys.stdin)
    except ValueError:
        event = {}
    if not isinstance(event, dict):
        event = {}
    session = str(event.get("session_id") or event.get("sessionId") or "")
    active = bool(event.get("stop_hook_active") or event.get("stopHookActive"))

    state_path = Path(config["state"])
    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state = {}
    mine = state.get(session) or {"turns": 0, "fired": False}
    # A Stop that is not a continuation is the first Stop of a new turn.
    if not active:
        mine["turns"] += 1
    block = not active and not mine["fired"] and mine["turns"] == config["turn"]
    if block:
        mine["fired"] = True
    state[session] = mine
    state_path.write_text(json.dumps(state), encoding="utf-8")

    with Path(config["log"]).open("a", encoding="utf-8") as log:
        log.write(json.dumps({"session_id": session, "turn": mine["turns"], "active": active, "blocked": block}) + "\n")
    if block:
        # The marker comes before the decision: whoever waits on it must not see a Stop already blocked.
        Path(config["marker"]).write_text(
            json.dumps({"session_id": session, "transcript_path": event.get("transcript_path")}),
            encoding="utf-8",
        )
        print(json.dumps({"decision": "block", "reason": config["reason"]}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1]))

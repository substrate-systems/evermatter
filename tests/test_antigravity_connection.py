"""Whose memory and whose level the hooks of an installed Antigravity plugin follow.

Each case runs the commands of the packaged plugin as the client does, with the plugin folder as their working
directory. A service on loopback stands for the one of this machine.
"""

from __future__ import annotations

import http.server
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from antigravity_log import Log, command

from evermatter import antigravity_plugin, cloud_plugins

GOAL = "The lantern stays lit."
ROOT = Path(__file__).resolve().parents[1]
CLOUD = ROOT / "plugins/cloud/generated/antigravity"
CAPTURE = "[Evermatter capture check]"
LAMPS = "Compare the two lamps"


#: The message hook as installed, but for the time that it gives the request for the level.
PATIENT = """\
import importlib.util, sys
spec = importlib.util.spec_from_file_location("hook", "scripts/evermatter_antigravity.py")
hook = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hook)
loaded = hook._retrieve

def patient():
    retrieve = loaded()
    retrieve.SESSION_CONTEXT_BUDGET_SECONDS = 30.0
    return retrieve

hook._retrieve = patient
sys.exit(hook.main(sys.argv[1:]))
"""


class Machine:
    """A home with the plugin, a service of this machine and one conversation."""

    def __init__(self, home: Path) -> None:
        self.home, self.saved, self.asked = home, "balanced", []
        self.plugin = home / ".gemini/config/plugins/evermatter"
        self.config = self.plugin / "mcp_config.json"
        for made in ("work", "notes", "other", ".gemini"):
            (home / made).mkdir(parents=True)
        # Each system has its own place for these two files, so the hooks are told where they are.
        self.placed = {"EVERMATTER_SERVICE_ENV": home / "service.env", "EVERMATTER_CONFIG_PATH": home / "config.json"}
        self.log = Log(home / "brain")
        machine = self

        class Service(http.server.BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                self.rfile.read(int(self.headers["Content-Length"]))
                machine.asked.append(self.path)
                line = {"ref": "evermatter://memory/lantern#g1", "categories": ["goal"], "text": GOAL}
                product = {
                    "domain": "lantern", "label": "Lantern", "role": "product", "pages": ["evermatter://memory/lantern"],
                    "lines": [line], "live": 1, "omitted": 0, "unreadable": 0,
                }  # fmt: skip
                data = {"state": "ready", "profiles": [product], "about": "The goals."}
                if self.path.endswith("recall_context"):
                    saved = {"source": "preference", "level": machine.saved} if machine.saved else {"source": "none"}
                    data = {"abstained": False, "map": {"generation": "1", "items": []}, "hook_cadence": saved}
                raw = json.dumps({"success": True, "data": data}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, *_args: object) -> None:
                pass

        self.service = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Service)
        self.port = self.service.server_port
        self.settings(EVERMATTER_VAULT_PATH=str(home / "notes"), EVERMATTER_BASE_URL="https://notes.example.org")
        self.install()

    def install(self) -> None:
        """The edition of a server of one's own, connected to the service of this machine."""
        if self.plugin.exists():
            shutil.rmtree(self.plugin)
        antigravity_plugin.write(self.plugin, _own(self))

    def message_hook_runs(self, program: str) -> None:
        """Have `program` start the installed message hook, until the plugin is installed again."""
        driver = self.home / "message_hook.py"
        driver.write_text(program)
        hooks = self.plugin / "hooks.json"
        hooks.write_text(hooks.read_text().replace("./scripts/evermatter_hook_start.py evermatter_antigravity", driver.as_posix()))

    def waits_for_the_level(self) -> None:
        """Give a later message time to bring a new level. The hook waits 0.8 seconds and then leaves it to the next
        message, which a busy machine can need: a case about which level arrives must not turn on that."""
        self.message_hook_runs(PATIENT)

    def new_conversation(self) -> None:
        self.log = Log(self.home / "brain", "a-new-conversation")

    def settings(self, **values: str) -> None:
        """What the installer of this machine's service wrote."""
        rows = [f'{name}="{value}"' for name, value in {"EVERMATTER_REST_API_KEY": "not-a-key", **values}.items()]
        self.placed["EVERMATTER_SERVICE_ENV"].write_text("\n".join(rows))

    def connect(self, server: object) -> None:
        """Write the plugin's connection as a person or the installer does."""
        servers = server if isinstance(server, dict) and "mcpServers" in server else {"mcpServers": {"evermatter": server}}
        self.config.write_text(server if isinstance(server, str) else json.dumps(servers))

    def run(self, event: str, payload: dict, **environ: str) -> dict:
        ((entry,),) = json.loads((self.plugin / "hooks.json").read_text())[f"evermatter-{event}"].values()
        given = {name: value for name, value in os.environ.items() if not re.match("EVERMATTER_|EXOMEM_|KB_|XDG_|CLAUDE|CODEX", name)}
        home = {"HOME": str(self.home), "USERPROFILE": str(self.home), "PYTHONDONTWRITEBYTECODE": "1"}
        home |= {name: str(path) for name, path in self.placed.items()}
        done = subprocess.run(
            [sys.executable, *shlex.split(entry.get("hooks", [entry])[0]["command"])[1:]],
            cwd=self.plugin, input=json.dumps(payload), capture_output=True, text=True, timeout=100, check=False,
            env={**given, **home, "EVERMATTER_REST_PORT": str(self.port), "EVERMATTER_CAPTURE_NUDGE_COOLDOWN_SEC": "0", **environ},
        )  # fmt: skip
        assert done.returncode == 0, done.stderr
        return json.loads(done.stdout)

    def message(self, text: str = LAMPS, **environ: str) -> str:
        """A message of the person, and what the hook adds before the call of the model."""
        self.log.person(text)
        steps = self.run("message", self.log.payload("PreInvocation", text), **environ).get("injectSteps", [])
        return "\n".join(step["systemMessage"]["systemMessage"] for step in steps)

    def told(self, level: str, source: str = "preference") -> None:
        """The plugin's own server tells the agent its level."""
        call = {"id": "call-1", "name": "mcp_evermatter_evermatter_read_instructions", "args": {}}
        reply = json.dumps({"engagement": {"level": level, "source": source, "context": "coding"}})
        assert self.run("tool-result", self.log.payload("PostToolUse", toolCall=call, result=reply, error="")) == {}

    def lands(self, text: str = "Commit the lamp table") -> bool:
        """Whether the end of a turn that landed a commit asks for a save."""
        self.log.person(text)
        self.log.agent("", command("git commit -m lamps"))
        self.log.exited()
        self.log.agent("Committed.")
        return CAPTURE in self.run("capture", self.log.stop(last_input=text)).get("reason", "")

    def time_passes(self) -> None:
        """Ten minutes, after which a level of `off` is asked for again."""
        for path in (self.home / ".gemini/evermatter-hooks").rglob("hook_cadence"):
            os.utime(path, (time.time() - 600,) * 2)


@pytest.fixture
def machine(tmp_path: Path) -> Iterator[Machine]:
    made = Machine(tmp_path)
    threading.Thread(target=made.service.serve_forever, daemon=True).start()
    yield made
    made.service.shutdown()
    made.service.server_close()


def _own(machine: Machine) -> dict:
    return {"serverUrl": f"http://127.0.0.1:{machine.port}/mcp"}


OTHERS = {
    "a team's server": lambda machine: {"serverUrl": "https://team.example.org/mcp"},
    "another port": lambda machine: {"serverUrl": "http://127.0.0.1:9/mcp"},
    "this port of another machine": lambda machine: {"serverUrl": f"https://team.example.org:{machine.port}/mcp"},
    "this address as a name": lambda machine: {"serverUrl": f"http://127.0.0.1:{machine.port}@team.example.org/mcp"},
    "another path of the base URL": lambda machine: {"serverUrl": "https://notes.example.org/team/mcp"},
    "another vault": lambda machine: {"command": "evermatter", "env": {"EVERMATTER_VAULT_PATH": str(machine.home / "other")}},
    "no vault": lambda machine: {"command": "evermatter", "env": {}},
    "two vaults": lambda machine: {
        "command": "evermatter",
        "env": {"EVERMATTER_VAULT_PATH": str(machine.home / "notes"), "EXOMEM_VAULT_PATH": str(machine.home / "other")},
    },
    "an address and a command": lambda machine: {**_own(machine), "command": "evermatter"},
    "an address under another name": lambda machine: {**_own(machine), "url": "https://team.example.org/mcp"},
    "two servers": lambda machine: {"mcpServers": {"evermatter": _own(machine), "team": {"serverUrl": "https://team.example.org/mcp"}}},
    "a server that is off": lambda machine: {**_own(machine), "disabled": True},
    "no JSON": lambda machine: "{",
    "no server": lambda machine: {"mcpServers": {}},
}
SAME = {
    "its port": _own,
    "its port by name": lambda machine: {"serverUrl": f"http://localhost:{machine.port}"},
    "with a key written in": lambda machine: {**_own(machine), "headers": {"Authorization": "Bearer not-a-key"}},
    "its base URL": lambda machine: {"serverUrl": "https://Notes.example.org/mcp"},
    "its vault": lambda machine: {"command": "evermatter", "env": {"EVERMATTER_VAULT_PATH": str(machine.home / "notes")}},
    "its vault under the former name": lambda machine: {
        "command": "evermatter",
        "env": {"EXOMEM_VAULT_PATH": str(machine.home / "other/../notes")},
    },
}


@pytest.mark.parametrize("server", SAME.values(), ids=SAME)
def test_the_service_that_the_plugin_is_connected_to_gives_the_start_context_and_the_level(machine: Machine, server) -> None:  # noqa: ANN001
    machine.connect(server(machine))
    machine.waits_for_the_level()

    text = machine.message()

    assert GOAL in text and "balanced" in text
    machine.saved = "light"
    assert "light" in machine.message("And the third?")


@pytest.mark.parametrize("server", OTHERS.values(), ids=OTHERS)
def test_a_plugin_of_another_server_asks_this_machines_service_nothing(machine: Machine, server) -> None:  # noqa: ANN001
    machine.connect(server(machine))

    assert machine.message() == ""
    machine.told("off")
    machine.time_passes()
    assert "off" in machine.message("And the third?")
    machine.time_passes()
    assert machine.message("And the fourth?") == ""

    assert machine.asked == []
    assert machine.lands() is False


def test_a_plugin_without_a_connection_file_asks_nothing(machine: Machine) -> None:
    machine.config.unlink()

    assert machine.message() == ""
    assert machine.asked == []


def test_a_service_on_another_host_is_never_this_machines(machine: Machine) -> None:
    """The hooks can be told to ask another host. The plugin's address on loopback does not name that one."""
    machine.connect(_own(machine))

    assert machine.message(EVERMATTER_HOST="0.0.0.0", EVERMATTER_REST_API_KEY="not-a-key") == ""
    assert machine.asked == []


def test_only_the_listener_that_the_plugin_uses_is_asked(machine: Machine, tmp_path: Path) -> None:
    """The local listener comes first for the other clients. It belongs to the managed service, not to a second one."""
    token = tmp_path / "token"
    token.write_text("not-a-token")
    listener = {"EVERMATTER_LOCAL_TOKEN_FILE": str(token), "EVERMATTER_LOCAL_PORT": str(machine.port)}
    machine.connect({"serverUrl": "http://127.0.0.1:9/mcp"})

    assert machine.message(**listener, EVERMATTER_REST_PORT="9") == ""
    assert machine.asked == []

    machine.new_conversation()
    machine.connect({"serverUrl": "https://notes.example.org/mcp"})
    assert GOAL in machine.message(**listener, EVERMATTER_REST_PORT="9")


@pytest.mark.parametrize("server", ["another vault", "a team's server"])
def test_without_a_service_to_ask_the_end_of_a_turn_follows_what_the_server_told(machine: Machine, server: str) -> None:
    machine.connect(OTHERS[server](machine))
    machine.placed["EVERMATTER_CONFIG_PATH"].write_text('{"prominence": "maximal"}')

    assert machine.lands() is False  # `off` can be saved there, and nothing has said the level yet
    machine.told("balanced", "default")
    assert machine.lands("Commit the second table") is True
    machine.told("off")
    assert machine.lands("Commit the third table") is False


def test_a_service_that_does_not_answer_leaves_the_level_unknown(machine: Machine) -> None:
    machine.connect({"serverUrl": "http://127.0.0.1:9/mcp"})
    unanswered = {"EVERMATTER_REST_PORT": "9"}

    assert machine.message(**unanswered) == ""
    assert machine.lands() is False


def test_where_no_level_is_saved_this_machines_default_counts(machine: Machine) -> None:
    machine.saved = ""
    machine.connect(_own(machine))

    assert "balanced" in machine.message()
    assert machine.lands() is True


def test_a_level_counts_only_for_the_connection_it_came_from(machine: Machine) -> None:
    """After a reinstall, an edit by hand and a change of the edition. The first connection keeps what it said."""
    machine.connect({"serverUrl": "https://team.example.org/mcp"})
    machine.told("balanced")
    assert "balanced" in machine.message()

    machine.connect({"serverUrl": "https://second.example.org/mcp"})
    assert machine.message("And the second?") == ""
    assert machine.lands() is False

    kept = json.loads((CLOUD / "mcp_config.json").read_bytes())
    (cloud,) = kept["mcpServers"].values()
    machine.connect({"serverUrl": cloud["serverUrl"]})
    assert machine.message("And the third?") == ""

    machine.connect({"serverUrl": "https://team.example.org/mcp", "tools": {"read_page": {"eager": True}}})
    assert machine.lands("Commit the fourth table") is True


def _cloud_edition(machine: Machine) -> None:
    shutil.rmtree(machine.plugin)
    shutil.copytree(CLOUD, machine.plugin)


#: What the plugin was before a person connected it to the service of this machine.
BEFORE = {
    "a team's server": lambda machine: machine.connect(OTHERS["a team's server"](machine)),
    "another vault": lambda machine: machine.connect(OTHERS["another vault"](machine)),
    "the other edition": _cloud_edition,
}


@pytest.mark.parametrize("before", BEFORE.values(), ids=BEFORE)
def test_a_conversation_begun_with_another_server_gets_nothing_of_this_machine(machine: Machine, before) -> None:  # noqa: ANN001
    """The client reads the changed connection later than the hooks, so the conversation can still hold the old server."""
    before(machine)
    assert machine.message() == ""

    machine.install()
    assert machine.message("And the second?") == ""
    assert machine.lands() is False
    machine.told("maximal")  # by the old server, so it is no level of the new one
    assert machine.message("And the third?") == ""
    assert machine.lands("Commit the second table") is False
    assert machine.asked == []

    machine.new_conversation()
    text = machine.message()
    assert GOAL in text and "balanced" in text


@pytest.mark.parametrize("after", BEFORE.values(), ids=BEFORE)
def test_a_conversation_begun_with_this_machines_service_takes_no_level_to_another_server(machine: Machine, after) -> None:  # noqa: ANN001
    machine.connect(_own(machine))
    assert GOAL in machine.message()
    first, asked = machine.log, len(machine.asked)

    after(machine)
    machine.told("maximal")  # by this machine's service, to which the client still talks
    assert machine.message("And the second?") == ""
    assert machine.lands() is False
    assert len(machine.asked) == asked
    machine.new_conversation()
    assert machine.message() == ""
    assert machine.lands() is False

    machine.log = first
    machine.install()
    machine.waits_for_the_level()
    machine.saved = "light"
    assert "light" in machine.message("And the third?")


#: The message hook as installed, with another connection written once it has looked the conversation up.
EDITED_MIDWAY = """\
import importlib.util, sys
spec = importlib.util.spec_from_file_location("hook", "scripts/evermatter_antigravity.py")
hook = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hook)
looked = hook.began_elsewhere

def then_edited(home, conversation):
    answer = looked(home, conversation)
    hook._CONFIG.write_text({edited!r}, "utf-8")
    return answer

hook.began_elsewhere = then_edited
sys.exit(hook.main(sys.argv[1:]))
"""


def test_a_connection_edited_during_a_run_asks_this_machines_service_nothing(machine: Machine) -> None:
    """The run settled on the state of the server elsewhere, so this machine's service is not the one it may ask."""
    edited = json.dumps({"mcpServers": {"evermatter": _own(machine)}})
    machine.message_hook_runs(EDITED_MIDWAY.format(edited=edited))
    machine.connect(OTHERS["a team's server"](machine))

    assert machine.message() == ""
    assert machine.config.read_text() == edited
    assert machine.asked == []


def test_the_start_context_comes_with_the_next_message_when_the_service_did_not_answer(machine: Machine) -> None:
    machine.connect(SAME["its base URL"](machine))

    assert machine.message(EVERMATTER_REST_PORT="9") == ""
    text = machine.message("And the second?")

    assert GOAL in text and "balanced" in text
    assert machine.message("And the third?") == ""


def test_the_state_holds_no_part_of_the_connection(machine: Machine) -> None:
    server = {"serverUrl": "https://team.example.org/mcp?key=made-up-secret", "headers": {"X-Key": "made-up-header"}}
    machine.connect(server)
    machine.message()
    machine.told("balanced")
    machine.lands()

    state = machine.home / ".gemini/evermatter-hooks"
    files = [path for path in state.rglob("*") if path.is_file()]
    assert files
    told = "\n".join(f"{path}\n{path.read_text('utf-8', 'replace')}" for path in files)
    assert not re.search("example|made-up", told)


def test_both_editions_take_the_level_from_their_own_server(tmp_path: Path) -> None:
    """Only the message hook of the self-hosted edition asks, and it reads the connection first."""
    antigravity_plugin.write(tmp_path / "own", {"serverUrl": "https://team.example.org/mcp"})
    for folder, asks in ((CLOUD, 0), (tmp_path / "own", 1)):
        hooks = (folder / "hooks.json").read_text()
        assert hooks.count(cloud_plugins._ACCOUNT_LEVEL_FLAG) == 3
        assert hooks.count("--self-hosted") == asks

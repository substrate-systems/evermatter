"""The Antigravity plugin on the real client: `agy` in a throw-away home, a stand-in for the model and the server.

CI has no `agy`, so these tests are skipped there. Each run of the client gets a network of its own that holds only
the stand-in (`antigravity_stand_in.py`), and no sign-in. Everything is judged by what the model was sent.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from statistics import median

import pytest

from evermatter._hooks import evermatter_retrieve_nudge as retrieve

ROOT = Path(__file__).resolve().parents[1]
CLIENT, PORT = shutil.which("agy"), 18791
pytestmark = pytest.mark.skipif(
    not CLIENT or not shutil.which("unshare"), reason="needs the Antigravity CLI and a private network namespace"
)

CAPTURE, EPISODE, FILES = "[Evermatter capture check]", "[Evermatter episode check]", "[Evermatter file check]"
SAVED = {"success": True, "data": {"saved_to_vault": True}}
#: The folder of the test inside the client's own namespace. There the hooks refuse a state folder below `/tmp`, whose
#: owner that namespace does not know.
INSIDE = Path("/mnt")
HOME = INSIDE / "home"
NOTES = HOME / "notes"
#: Shows the folder at that place, starts the stand-in and waits until it answers.
RUN = """ip link set lo up
mount --bind "$0" /mnt
cd "/mnt/home"/work
"$1" -I "$2" "$3" /mnt/stand-in & server=$!
until (exec 3<>/dev/tcp/127.0.0.1/"$3") 2>/dev/null; do sleep 0.05; done
shift 3
"$@"; code=$?
kill $server; exit $code"""


TIMED = """#!/bin/bash
from=${EPOCHREALTIME/./}
PYTHON "$@"; code=$?
echo "$2 $((${EPOCHREALTIME/./} - from))" >> /mnt/stand-in/hooks.txt
exit $code
"""


def says(text: str, **more: object) -> dict:
    return {"text": text, **more}


def runs(line: str, wait: int = 20000) -> dict:
    return {"call": "run_command", "args": {"CommandLine": line, "WaitMsBeforeAsync": wait, "toolSummary": "Run"}}


def writes(path: str) -> dict:
    return {"call": "write_file", "args": {"Path": path, "Content": "# Findings\n"}}


def reports(name: str) -> dict:
    """A document for the person, in the folder of the conversation that writes it."""
    about = {"Summary": "What was found", "UserFacing": True, "RequestFeedback": False}
    made = writes(f"{{ARTIFACTS}}/{name}")
    return {**made, "args": {**made["args"], "ArtifactMetadata": about}}


def helps(script: str) -> dict:
    return {"call": "invoke_subagent", "args": {"TypeName": "self", "Role": "Helper", "Prompt": f"[[S:{script}]] go"}}


def tool(name: str, **arguments: object) -> dict:
    return {"call": f"mcp_evermatter_evermatter_{name}", "args": {**arguments, "toolSummary": "Memory"}}


LEVEL, DONE = tool("read_instructions"), [says("Nothing to keep.")]
LAZY_SAVE = {
    "call": "call_mcp_tool",
    "args": {"ServerName": "evermatter_evermatter", "ToolName": "save_episode", "Arguments": {}},
}
COMMIT = "git -c user.name=A -c user.email=a@example.org commit -q --allow-empty -m Change"


class Client:
    """One home of the client with the plugin in it."""

    def __init__(self, folder: Path) -> None:
        self.folder, self.home, self.stand_in = folder, folder / "home", folder / "stand-in"
        settings = self.home / ".gemini/antigravity-cli/settings.json"
        for made in (self.home / "work", self.stand_in, settings.parent, folder / "bin"):
            made.mkdir(parents=True)
        settings.write_text('{"modelProvider": "gemini"}')
        subprocess.run(["git", "init", "-q", str(self.home / "work")], check=True)
        # The client starts the hooks with this `python3`, which notes how long each one took.
        python = folder / "bin/python3"
        python.write_text(TIMED.replace("PYTHON", str(shutil.which("python3"))))
        python.chmod(0o755)
        self.replies = {"save_episode": SAVED}
        self.level("balanced")
        self.environment = {
            "PATH": f"{INSIDE}/bin:{os.environ['PATH']}",
            "HOME": str(HOME),
            "GEMINI_API_KEY": "not-a-key",
            "GOOGLE_GEMINI_BASE_URL": f"http://127.0.0.1:{PORT}",
            "BROWSER": "true",
        }

    def level(self, level: str) -> None:
        self.replies["read_instructions"] = {"engagement": {"level": level, "source": "preference", "context": "coding"}}

    def run(self, *arguments: str, program: str | None = CLIENT, timeout: float = 100) -> str:
        (self.stand_in / "replies.json").write_text(json.dumps(self.replies))
        network = ["unshare", "-rnm", "bash", "-c", RUN, str(self.folder), sys.executable]
        server = [str(ROOT / "tests/antigravity_stand_in.py"), str(PORT)]
        done = subprocess.run(
            [*network, *server, program, *arguments],
            env=self.environment, capture_output=True, text=True, timeout=timeout, check=False,
        )
        assert done.returncode == 0, done.stdout + done.stderr
        return done.stdout

    def install(self, plugin: Path) -> None:
        self.run("plugin", "install", str(plugin))

    def say(self, name: str, conversation: str = "", **scripts: list[list[dict]]) -> str:
        """Send one message that starts the script `name`, and return the conversation."""
        (self.stand_in / "script.json").write_text(json.dumps(scripts))
        resume = ["--conversation", conversation] if conversation else []
        reply = self.run(
            "--no-server", "--dangerously-skip-permissions", "--output-format", "json", *resume, "-p", f"[[S:{name}]] please"
        )
        return json.loads(reply)["conversation_id"]

    def sent(self, script: str) -> list[str]:
        """What the model was sent for each turn of a script, as one text a request."""
        rows = [json.loads(line) for line in (self.stand_in / "requests.jsonl").read_text().splitlines()]
        return [
            "\n".join(json.dumps(part, ensure_ascii=False) for content in row["body"]["contents"] for part in content["parts"])
            for row in rows
            if row["script"] == script
        ]


@pytest.fixture(scope="session")
def cloud(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The built Cloud plugin with the stand-in as its server, because the real one needs a sign-in and a network."""
    plugin = tmp_path_factory.mktemp("cloud") / "evermatter"
    shutil.copytree(ROOT / "plugins/cloud/generated/antigravity", plugin)
    config = json.loads((plugin / "mcp_config.json").read_text())
    config["mcpServers"]["evermatter"]["serverUrl"] = f"http://127.0.0.1:{PORT}/mcp"
    (plugin / "mcp_config.json").write_text(json.dumps(config))
    return plugin


@pytest.fixture
def client(tmp_path: Path, cloud: Path) -> Client:
    made = Client(tmp_path)
    made.install(cloud)
    return made


def install_hook(client: Client, *arguments: str) -> str:
    """The command that a person with a server of their own runs."""
    client.environment["PYTHONPATH"] = str(ROOT / "src")
    return client.run("-m", "evermatter", "install-hook", "--client", "antigravity", *arguments, program=sys.executable)


@pytest.fixture
def own(tmp_path: Path) -> Client:
    """The plugin of a server of one's own, installed by the command. The service answers both start requests."""
    made = Client(tmp_path)
    made.environment |= {"EVERMATTER_REST_PORT": str(PORT), "EVERMATTER_REST_API_KEY": "not-a-key"}
    line = {"ref": "evermatter://memory/lantern#g1", "categories": ["goal"], "text": "The lantern stays lit."}
    product = {
        "domain": "lantern", "label": "Lantern", "role": "product", "pages": ["evermatter://memory/lantern"],
        "lines": [line], "live": 1, "omitted": 0, "unreadable": 0,
    }  # fmt: skip
    profile = {"state": "ready", "profiles": [product], "about": "The goals."}
    (made.stand_in / "session_profile.json").write_text(json.dumps({"success": True, "data": profile}))
    stance = {"generation": "1", "items": [{"ref": "stance.md#lamps", "text": "Prefers brass lamps."}]}
    packet = {"abstained": False, "stance": {"state": "ready", **stance}, "map": {"generation": "1", "items": []}}
    (made.stand_in / "recall_context.json").write_text(json.dumps({"success": True, "data": packet}))
    install_hook(made, "--mcp-url", f"http://127.0.0.1:{PORT}")
    return made


def starts_server(client: Client, vault: Path) -> None:
    """The plugin of a vault, whose server the client starts itself. The stand-in is that server."""
    install_hook(client, "--vault", str(vault))
    config = client.home / ".gemini/config/plugins/evermatter/mcp_config.json"
    servers = json.loads(config.read_text())
    server = servers["mcpServers"]["evermatter"]
    server.update(command=sys.executable, args=["-I", str(ROOT / "tests/antigravity_stand_in.py"), "stdio", f"{INSIDE}/stand-in"])
    config.write_text(json.dumps(servers))


def asked(client: Client) -> int:
    """How often the hooks asked the service of this machine."""
    calls = client.stand_in / "server.jsonl"
    return calls.read_text().count('"route"') if calls.exists() else 0


def level_line(level: str) -> str:
    return retrieve.LEVEL_LINE.format(level=f"`{level}`")


def stated(text: str) -> list[str]:
    """The levels that the hooks stated, in their order."""
    before, after = level_line("|").split("|")
    return [part.split(after)[0] for part in text.split(before)[1:]]


def saves(client: Client, level: str) -> None:
    """The person sets the level at the service, from any client."""
    route = client.stand_in / "recall_context.json"
    reply = json.loads(route.read_text())
    reply["data"]["hook_cadence"] = {"level": level, "source": "preference"}
    route.write_text(json.dumps(reply))


def passes(client: Client, days: int) -> None:
    """The level that the hooks keep gets that much older."""
    [path] = client.home.glob(".gemini/evermatter-hooks/*/.cache/evermatter-nudge/hook_cadence")
    kept = json.loads(path.read_text())
    path.write_text(json.dumps({**kept, "received_at": kept["received_at"] - days * 86400}))
    os.utime(path, (time.time() - max(days, 0.5) * 86400,) * 2)


def test_the_level_comes_once_in_a_turn_with_a_call_and_a_helper(client: Client) -> None:
    client.say(
        "root",
        root=[[LEVEL], [runs("echo one")], [helps("helper")], [says("Waiting.")], [says("Done.")]],
        helper=[[runs("echo two")], [says("I am done.")]],
    )
    root, helper = client.sent("root"), client.sent("helper")
    assert len(root) >= 4 and len(helper) == 2
    assert [text.count(level_line("balanced")) for text in root] == [0, *[1] * (len(root) - 1)]
    assert not any("PreInvocation hook" in text for text in helper)


def test_a_conversation_that_the_client_shortened_gets_the_level_again(client: Client) -> None:
    turns = [[LEVEL], [runs("echo one"), {"tokens": 990000}], [runs("echo two")], [runs("echo three")], [says("Done.")]]
    client.say("root", root=turns)
    sent = client.sent("root")
    shortened = [("<CONTEXT_SUMMARY>" in text, text.count(level_line("balanced"))) for text in sent]
    # No hook runs between the shortening and the first call after it.
    assert shortened == [(False, 0), (False, 1), (True, 0), (True, 1), (True, 1)]


@pytest.mark.parametrize(
    ("calls", "ask"),
    [
        pytest.param([runs(COMMIT)], True, id="a commit"),
        pytest.param([runs("sleep 15", 500), runs(COMMIT)], True, id="a commit beside a command in the background"),
        pytest.param([runs("git push nowhere main"), runs("echo 1 passed")], False, id="a failed push beside a passing test"),
        pytest.param([runs(COMMIT), tool("save_episode")], False, id="a commit and a save"),
        pytest.param([runs(COMMIT), LAZY_SAVE], False, id="a commit and a lazy save"),
    ],
)
def test_the_end_of_a_turn_asks_after_work_that_landed(client: Client, calls: list[dict], ask: bool) -> None:
    turns = [[LEVEL], *([call] for call in calls), [says("Landed.")], DONE, DONE]
    client.say("root", root=turns)
    assert client.sent("root")[-1].count(CAPTURE) == int(ask)


def test_the_hook_before_a_model_call_takes_less_than_a_tenth_of_a_second(client: Client) -> None:
    client.say("root", root=[[LEVEL], *[[runs(f"echo {i}")] for i in range(12)], [says("Done.")]])
    taken = [line.split()[-1] for line in (client.stand_in / "hooks.txt").read_text().splitlines() if "antigravity" in line]
    assert len(taken) == 14 and median(map(int, taken)) < 100_000


def test_at_off_only_the_level_is_added(client: Client) -> None:
    client.level("off")
    conversation = client.say("root", root=[[LEVEL], [runs(COMMIT)], [says("Landed.")]])
    client.say("next", conversation, next=[[says("Yes.")]])
    last = client.sent("next")[-1]
    assert last.count(level_line("off")) == 1
    assert last.count("PreInvocation hook") == 1 and "Stop hook" not in last


def test_one_landing_gets_one_reminder_however_often_the_turn_ends(client: Client) -> None:
    client.environment["EVERMATTER_CAPTURE_NUDGE_COOLDOWN_SEC"] = "0"
    turns = [[LEVEL], [runs("sleep 3", 500), runs("sleep 6", 500), runs(COMMIT)], [says("Two are running.")], *[DONE] * 4]
    client.say("root", root=turns)
    sent = client.sent("root")
    assert sent[-1].count("finished with result") == 2
    assert sent[-1].count("Stop hook") == 1


def test_one_message_is_one_typed_turn_however_often_the_turn_ends(client: Client) -> None:
    """The recap is due at the second typed turn. Each long reply is reminded of on its own at this level."""
    client.environment |= {
        "EVERMATTER_CAPTURE_NUDGE_COOLDOWN_SEC": "0",
        "EVERMATTER_EPISODE_ASK_TURNS": "2",
        "EVERMATTER_EPISODE_ASK_COOLDOWN_SEC": "0",
    }
    client.level("maximal")
    long = [says("We compared the two lamps and settled the finish. " * 4)]
    turns = [[LEVEL], [runs("sleep 3", 500), runs("sleep 6", 500)], *[long, DONE] * 3]
    conversation = client.say("root", root=turns)
    first = client.sent("root")[-1]
    assert (first.count("Stop hook"), first.count(EPISODE)) == (3, 0)
    client.say("next", conversation, next=[long, DONE])
    assert client.sent("next")[-1].count(EPISODE) == 1


def test_a_helper_that_was_stopped_does_not_silence_the_file_check(client: Client) -> None:
    client.say(
        "root",
        root=[
            [LEVEL],
            [runs("sleep 12", 500), helps("stuck"), helps("writer")],
            [says("Both have started.")],
            [{"call": "manage_subagents", "args": {"Action": "kill", "ConversationIds": ["{RUNS:stuck}"]}}],
            [says("One was stopped.")],
            DONE,
        ],
        stuck=[[runs("sleep 60")]],
        writer=[[runs("sleep 3"), writes(f"{NOTES}/tides.md")], [says(f"I wrote `{NOTES}/tides.md`")]],
    )
    # The command still runs when the check comes.
    asked = next(text for text in client.sent("root") if FILES in text)
    assert "tides.md" in asked.partition(FILES)[2] and "finished with result" not in asked


def test_a_report_in_the_helpers_own_folder_is_named_until_it_is_kept(client: Client) -> None:
    kept = """printf '{"stored_path":"x","outcome":"stored","hash_algorithm":"sha256","hash":"%s"}' "$(sha256sum FILE | cut -c1-64)\""""
    kept = kept.replace("FILE", f"{HOME}/.gemini/antigravity-cli/brain/{{RUNS:helper}}/tides.md")
    conversation = client.say(
        "root",
        root=[[LEVEL], [helps("helper")], [says("A helper is on it.")], [says("It is ready.")], [runs(kept)], [says("Kept.")]],
        helper=[[reports("tides.md")], [says("See [the report](file://{ARTIFACTS}/tides.md).")]],
    )
    asked = client.sent("root")[-1].partition(FILES)[2]
    # The client asks the person before the agent reads anything in the hooks' folder, so the text must not send it there.
    assert "tides.md" in asked and "evermatter-hooks" not in asked
    client.say("next", conversation, next=[[says("Yes.")]] * 2)
    assert client.sent("next")[-1].count(FILES) == 1


def test_an_old_plugin_is_named_at_the_next_message(client: Client) -> None:
    client.replies["read_instructions"]["server"] = {"version": "999.0.0"}
    conversation = client.say("root", root=[[LEVEL], [says("Done.")]])
    client.say("next", conversation, next=[[says("Yes.")]])
    last = client.sent("next")[-1]
    assert last.count("out of date") == 1 and "evermatter/tree/v999.0.0/plugins/cloud/generated/antigravity" in last


def test_a_hook_that_crashes_leaves_the_conversation_alone(client: Client) -> None:
    for script in client.home.glob(".gemini/config/plugins/evermatter/scripts/*.py"):
        script.write_text("raise RuntimeError('broken')\n")
    client.say("root", root=[[LEVEL], [runs(COMMIT)], [says("Landed.")]])
    assert len(client.sent("root")) == 3
    assert "hook" not in client.sent("root")[-1]


def test_the_command_replaces_the_cloud_plugin_and_starts_a_server_of_its_own(client: Client) -> None:
    said = install_hook(client, "--vault", f"{HOME}/work")
    assert f"{HOME}/work" in said
    assert install_hook(client, "--check").startswith("[ok]")
    assert client.run("plugin", "list").count("evermatter (") == 1
    starts_server(client, HOME / "work")
    client.say("root", root=[[LEVEL], [says("Done.")]])
    assert client.sent("root")[-1].count(level_line("balanced")) == 1


def test_the_steps_by_hand_connect_to_a_server_that_wants_a_key(client: Client) -> None:
    (client.stand_in / "key").write_text("not-a-key")
    with pytest.raises(AssertionError, match="has the steps by hand"):
        install_hook(client, "--mcp-url", f"http://127.0.0.1:{PORT}")
    install_hook(client, "--vault", f"{HOME}/work")
    config = client.home / ".gemini/config/plugins/evermatter/mcp_config.json"
    servers = json.loads(config.read_text())
    entry = {"serverUrl": f"http://127.0.0.1:{PORT}/mcp", "headers": {"Authorization": "Bearer not-a-key"}}
    servers["mcpServers"]["evermatter"] = {**entry, "tools": servers["mcpServers"]["evermatter"]["tools"]}
    config.write_text(json.dumps(servers))
    said = install_hook(client, "--check")
    assert said.startswith("[ok]") and "not-a-key" not in said
    client.say("root", root=[[LEVEL], [says("Done.")]])
    assert client.sent("root")[-1].count(level_line("balanced")) == 1


def test_a_server_of_ones_own_gives_the_start_context_at_the_start_and_after_a_shortening(own: Client) -> None:
    turns = [[LEVEL], [runs("echo one"), {"tokens": 990000}], [runs("echo two")], [runs("echo three")], [says("Done.")]]
    own.say("root", root=turns)
    texts = [(text.count("The lantern stays lit."), text.count("Prefers brass lamps.")) for text in own.sent("root")]
    assert texts == [(1, 1), (1, 1), (0, 0), (1, 1), (1, 1)]


@pytest.mark.parametrize("level", ["light", "off"])
def test_a_conversation_that_goes_on_after_days_keeps_the_saved_level(own: Client, level: str) -> None:
    saves(own, level)
    conversation = own.say("one", one=[[says("Hello.")]])
    passes(own, days=2)
    own.say("later", conversation, later=[[runs(COMMIT)], [says("Landed.")], DONE, DONE])
    last = own.sent("later")[-1]
    assert stated(last) == [level]
    assert last.count("The lantern stays lit.") == int(level != "off")
    assert level != "off" or "Stop hook" not in last


def test_off_that_another_client_saved_holds_from_the_next_message(own: Client) -> None:
    saves(own, "balanced")
    conversation = own.say("one", one=[[says("Hello.")]])
    saves(own, "off")
    calls = own.stand_in / "server.jsonl"
    before = calls.read_text().count("recall_context")
    own.say("later", conversation, later=[[runs(COMMIT)], [runs("echo two")], [says("Landed.")], DONE])
    last = own.sent("later")[-1]
    assert stated(last) == ["balanced", "off"] and "Stop hook" not in last
    assert calls.read_text().count("recall_context") == before + 1  # one question for three calls of the model


def test_the_start_text_comes_when_the_level_is_no_longer_off(own: Client) -> None:
    saves(own, "off")
    conversation = own.say("one", one=[[says("Hello.")]])
    saves(own, "balanced")
    passes(own, days=0)
    own.say("later", conversation, later=[[says("Good morning.")]])
    assert stated(own.sent("later")[-1]) == ["off", "balanced"]
    assert [text.count("Prefers brass lamps.") for text in (own.sent("one")[-1], own.sent("later")[-1])] == [0, 1]


def test_without_a_service_on_this_machine_no_level_is_stated_before_the_server_tells_it(client: Client) -> None:
    install_hook(client, "--mcp-url", f"http://127.0.0.1:{PORT}")
    client.level("light")
    client.say("root", root=[[runs("echo one")], [LEVEL], [says("Done.")]])
    assert [stated(text) for text in client.sent("root")] == [[], [], ["light"]]


def test_nothing_of_this_machine_reaches_the_plugin_of_a_server_elsewhere(own: Client) -> None:
    saves(own, "balanced")
    install_hook(own, "--mcp-url", "https://team.example.org/mcp")
    own.say("root", root=[[runs(COMMIT)], [says("Landed.")], DONE, DONE])
    sent = own.sent("root")
    assert len(sent) == 2 and " hook" not in sent[-1] and "lantern" not in sent[-1]
    assert asked(own) == 0


def test_the_plugin_of_another_vault_follows_only_what_its_own_server_tells(own: Client) -> None:
    saves(own, "maximal")  # at the service of this machine
    starts_server(own, HOME / "work")
    own.level("balanced")
    conversation = own.say("one", one=[[runs(COMMIT)], [says("Landed.")], DONE, DONE])
    assert len(own.sent("one")) == 2 and " hook" not in own.sent("one")[-1]
    own.say("two", conversation, two=[[LEVEL], [runs(COMMIT)], [says("Landed.")], DONE, DONE])
    assert stated(own.sent("two")[-1]) == ["balanced"] and own.sent("two")[-1].count(CAPTURE) == 1
    own.level("off")
    own.say("three", conversation, three=[[LEVEL], [runs(COMMIT)], [says("Landed.")], DONE, DONE])
    last = own.sent("three")[-1]
    assert stated(last) == ["balanced", "off"] and last.count(CAPTURE) == 1 and "lantern" not in last
    assert asked(own) == 0


def test_the_plugin_of_this_machines_vault_asks_the_service_of_it(own: Client) -> None:
    saves(own, "balanced")
    settings = own.home / ".config/evermatter/service.env"
    settings.parent.mkdir(parents=True)
    settings.write_text(f'EVERMATTER_VAULT_PATH="{HOME}/work"\n')
    starts_server(own, HOME / "work")
    own.say("root", root=[[runs(COMMIT)], [says("Landed.")], DONE, DONE])
    last = own.sent("root")[-1]
    assert stated(last) == ["balanced"] and last.count(CAPTURE) == 1 and last.count("The lantern stays lit.") == 1


def test_a_server_of_ones_own_gets_the_reminder_after_a_landing(own: Client) -> None:
    own.say("root", root=[[LEVEL], [runs(COMMIT)], [says("Landed.")], DONE, DONE])
    assert own.sent("root")[-1].count(CAPTURE) == 1

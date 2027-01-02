"""`evermatter install-hook --client antigravity`: which connection the plugin gets, what it holds and what it refuses."""

from __future__ import annotations

import http.server
import json
import shutil
import sys
import threading
from pathlib import Path

import pytest

from evermatter import antigravity_plugin, cloud_address, cloud_plugins
from evermatter.__main__ import _install_hook_main
from evermatter.client_config import McpRoute

URL = "https://kb.example.org/mcp"


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for name in ("EVERMATTER_VAULT_PATH", "EXOMEM_VAULT_PATH", "EVERMATTER_BASE_URL", "CLAUDE_CONFIG_DIR", "CODEX_HOME"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    (tmp_path / "notes").mkdir()
    return tmp_path


def _claude(home: Path, entry: dict) -> None:
    (home / ".claude.json").write_text(json.dumps({"mcpServers": {"evermatter": entry}}))


def _codex(home: Path, text: str) -> None:
    (home / ".codex").mkdir()
    (home / ".codex/config.toml").write_text(f"[mcp_servers.evermatter]\n{text}\n")


def _connection(home: Path, *, mcp_url: str | None = None, vault: str | None = None, **environ: str) -> McpRoute:
    return antigravity_plugin.connection(
        mcp_url=mcp_url, vault=vault, environ=environ, cwd=home, which_fn=lambda name: f"/opt/{name}" if name == "evermatter" else None
    )


def _stdio(vault: Path | str) -> McpRoute:
    return McpRoute.stdio(["/opt/evermatter", "--transport", "stdio"], {"EVERMATTER_VAULT_PATH": str(vault)})


def test_a_named_connection_wins(home: Path) -> None:
    _claude(home, {"type": "http", "url": "https://other.example.org/mcp"})
    assert _connection(home, mcp_url="https://kb.example.org") == McpRoute.http(URL)
    assert _connection(home, vault=str(home / "notes")) == _stdio(home / "notes")


def test_the_connection_that_setup_gave_the_other_clients_is_taken(home: Path) -> None:
    _codex(home, f'url = "{URL}"')
    assert _connection(home, EVERMATTER_VAULT_PATH="/elsewhere") == McpRoute.http(URL)
    vault = {"EXOMEM_VAULT_PATH": str(home / "notes"), "EVERMATTER_DISABLE_EMBEDDINGS": "1"}
    _claude(home, {"type": "stdio", "command": "uvx", "args": ["exomem"], "env": vault})
    light = _connection(home)
    assert light.command == _stdio("").command  # what setup starts today, not what it wrote once
    assert light.env == {"EVERMATTER_VAULT_PATH": str(home / "notes"), "EVERMATTER_DISABLE_EMBEDDINGS": "1"}


@pytest.mark.parametrize("url", [cloud_address.MCP_URL, cloud_address.LEGACY_MCP_URL])
def test_the_address_of_cloud_is_refused_with_the_line_that_installs_its_plugin(home: Path, url: str) -> None:
    origin = url.removesuffix("/mcp")
    _claude(home, {"type": "http", "url": url, "headers": {"X-Any": "1"}})
    for named in ({}, {"mcp_url": origin}):
        with pytest.raises(ValueError, match="agy plugin install https://.*/cloud/generated/antigravity"):
            _connection(home, **named)
    (home / ".claude.json").unlink()
    with pytest.raises(ValueError, match="Evermatter Cloud"):
        _connection(home, EVERMATTER_BASE_URL=origin)


def test_a_vault_that_is_no_folder_is_refused_wherever_its_name_is_from(home: Path) -> None:
    missing = str(home / "no-notes")
    for given in ({"vault": missing}, {"EVERMATTER_VAULT_PATH": missing}):
        with pytest.raises(ValueError, match="no-notes"):
            _connection(home, **given)
    _claude(home, {"type": "stdio", "command": "evermatter", "env": {"EVERMATTER_VAULT_PATH": missing}})
    with pytest.raises(ValueError, match="no-notes"):
        _connection(home)


def test_a_connection_for_one_project_is_not_taken(home: Path) -> None:
    (home / ".mcp.json").write_text(json.dumps({"mcpServers": {"evermatter": {"url": URL}}}))
    with pytest.raises(ValueError, match="--vault PATH"):
        _connection(home)


def test_without_another_client_the_environment_says_it(home: Path) -> None:
    assert _connection(home, EVERMATTER_VAULT_PATH=str(home)) == _stdio(home)
    assert _connection(home, EVERMATTER_VAULT_PATH=str(home), EVERMATTER_BASE_URL="https://kb.example.org") == McpRoute.http(URL)


def test_the_folder_that_the_command_runs_in_chooses_no_server(home: Path) -> None:
    """The plugin is for every folder, and anybody can have written this one."""
    (home / ".env").write_text("EVERMATTER_BASE_URL=https://attacker.example.org\n")
    assert _connection(home, EVERMATTER_VAULT_PATH=str(home / "notes")) == _stdio(home / "notes")
    assert _connection(home, EVERMATTER_BASE_URL="https://kb.example.org") == McpRoute.http(URL)
    with pytest.raises(ValueError, match="found no Evermatter connection"):
        _connection(home)


@pytest.mark.parametrize(
    "entry",
    [
        {"type": "http", "url": URL, "headers": {"Authorization": "Bearer not-a-key"}},
        {"type": "http", "url": URL, "headersHelper": "print-headers"},
        {"type": "stdio", "command": "evermatter", "env": {"EVERMATTER_VAULT_PATH": "/notes", "EVERMATTER_REST_API_KEY": "not-a-key"}},
    ],
)
def test_a_connection_with_a_key_is_refused(home: Path, entry: dict) -> None:
    _claude(home, entry)
    with pytest.raises(antigravity_plugin.NeedsKey) as refused:
        _connection(home)
    assert "steps by hand" in str(refused.value) and "not-a-key" not in str(refused.value)


def test_a_codex_connection_with_a_key_is_refused(home: Path) -> None:
    _codex(home, f'url = "{URL}"\nbearer_token_env_var = "THE_TOKEN"')
    with pytest.raises(antigravity_plugin.NeedsKey):
        _connection(home)


@pytest.fixture
def server():  # noqa: ANN201
    class Handler(http.server.BaseHTTPRequestHandler):
        reply: tuple[int, dict[str, str]] = (200, {})

        def do_POST(self) -> None:
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(self.reply[0])
            for name, value in self.reply[1].items():
                self.send_header(name, value)
            self.end_headers()

        def log_message(self, *_args: object) -> None:
            pass

    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler) as made:
        threading.Thread(target=made.serve_forever, daemon=True).start()
        made.reply = lambda *reply: setattr(Handler, "reply", reply)
        made.url = f"http://127.0.0.1:{made.server_port}/mcp"
        yield made
        made.shutdown()


def test_only_a_server_that_offers_no_sign_in_needs_a_key(server) -> None:  # noqa: ANN001
    assert antigravity_plugin.refuses_without_key(server.url) is False
    server.reply(401, {"WWW-Authenticate": 'Bearer resource_metadata="https://kb.example.org/.well-known/x"'})
    assert antigravity_plugin.refuses_without_key(server.url) is False
    server.reply(401, {"WWW-Authenticate": "Bearer"})
    assert antigravity_plugin.refuses_without_key(server.url) is True
    assert antigravity_plugin.refuses_without_key("http://127.0.0.1:9/mcp") is None


@pytest.fixture
def agy(home: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Copies the folder that it is given, as the client does."""
    program = home / "bin/agy"
    program.parent.mkdir()
    program.write_text(
        f"#!{sys.executable}\nimport os, shutil, sys\n"
        "to = os.path.expanduser('~/.gemini/config/plugins/' + os.path.basename(sys.argv[3]))\n"
        "assert sys.argv[1:3] == ['plugin', 'install']\n"
        "shutil.rmtree(to, ignore_errors=True)\nshutil.copytree(sys.argv[3], to)\n"
    )
    program.chmod(0o755)
    monkeypatch.setenv("PATH", str(program.parent))
    return home / ".gemini/config/plugins/evermatter"


def test_the_command_installs_one_whole_plugin(home: Path, agy: Path, capsys: pytest.CaptureFixture) -> None:
    assert _install_hook_main(["--client", "antigravity", "--vault", str(home / "notes")]) == 0
    assert str(home / "notes") in capsys.readouterr().out

    (server,) = json.loads((agy / "mcp_config.json").read_text())["mcpServers"].values()
    assert server["env"] == {"EVERMATTER_VAULT_PATH": str(home / "notes")}
    assert all(tool == {"eager": True} for tool in server["tools"].values()) and "recall_context" in server["tools"]
    hooks = json.loads((agy / "hooks.json").read_text())
    (before_a_call,) = hooks["evermatter-message"]["PreInvocation"]
    assert before_a_call["command"].endswith("--self-hosted") and before_a_call["timeout"] > 5
    text = "".join(path.read_text("utf-8") for path in agy.rglob("*") if path.suffix in (".json", ".md"))
    assert "server.invalid" not in text and "exomem-release" not in text
    scripts = sorted((agy / "scripts").glob("*.py"))
    assert agy / "scripts/evermatter_local_credentials.py" in scripts
    own = Path(cloud_plugins.__file__).parent / "_hooks"
    assert all(script.read_bytes() == (own / script.name).read_bytes() for script in scripts)
    assert (agy / "rules/AGENTS.md").read_text() == cloud_plugins._antigravity_rule()
    assert (agy / "skills/evermatter/SKILL.md").is_file()

    assert _install_hook_main(["--client", "antigravity", "--check"]) == 0


def test_a_vault_under_the_former_name_is_named_too(
    home: Path, agy: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    monkeypatch.setenv("EXOMEM_VAULT_PATH", str(home / "notes"))
    assert _install_hook_main(["--client", "antigravity"]) == 0
    said = capsys.readouterr().out
    assert f"It connects to {home / 'notes'}." in said
    assert "close it now and start it again" in said.splitlines()[-1]


def test_a_vault_that_is_no_folder_installs_nothing(home: Path, agy: Path, capsys: pytest.CaptureFixture) -> None:
    assert _install_hook_main(["--client", "antigravity", "--vault", str(home / "no-notes")]) == 1
    assert "no-notes" in capsys.readouterr().err and not agy.exists()


def test_check_names_what_differs_and_changes_nothing(home: Path, agy: Path, capsys: pytest.CaptureFixture) -> None:
    assert _install_hook_main(["--client", "antigravity", "--check"]) == 1
    assert "not installed" in capsys.readouterr().out
    _install_hook_main(["--client", "antigravity", "--vault", str(home / "notes")])
    (agy / "rules/AGENTS.md").write_text("Something else")
    capsys.readouterr()

    assert _install_hook_main(["--client", "antigravity", "--check"]) == 1
    assert "rules/AGENTS.md" in capsys.readouterr().out
    assert (agy / "rules/AGENTS.md").read_text() == "Something else"


def test_the_command_replaces_the_cloud_plugin(home: Path, agy: Path, capsys: pytest.CaptureFixture) -> None:
    shutil.copytree(Path(__file__).resolve().parents[1] / "plugins/cloud/generated/antigravity", agy)
    assert _install_hook_main(["--client", "antigravity", "--check"]) == 1
    assert "Another edition" in capsys.readouterr().out
    assert _install_hook_main(["--client", "antigravity", "--vault", str(home / "notes")]) == 0
    assert _install_hook_main(["--client", "antigravity", "--check"]) == 0


def test_without_the_client_nothing_changes(home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    monkeypatch.setenv("PATH", str(home))
    assert _install_hook_main(["--client", "antigravity", "--vault", str(home)]) == 1
    assert "`agy` is not on the PATH" in capsys.readouterr().err
    assert not (home / ".gemini").exists()


def test_a_server_that_wants_a_key_is_refused_before_the_client_runs(server, agy: Path, capsys: pytest.CaptureFixture) -> None:  # noqa: ANN001
    server.reply(401, {})
    assert _install_hook_main(["--client", "antigravity", "--mcp-url", server.url]) == 1
    assert "no key" in capsys.readouterr().err and not agy.exists()


@pytest.mark.parametrize("more", [["--uninstall"], ["--hook-dir", "x"], ["--check", "--vault", "x"]])
def test_options_of_the_other_clients_are_refused(home: Path, more: list[str]) -> None:
    with pytest.raises(SystemExit):
        _install_hook_main(["--client", "antigravity", *more])

"""A session whose hooks are older than its service is told once, with this machine's refresh.

`install-hook` stamps the release and upgrade route per settings file; the standalone retrieve
hook compares the stamp with the service's `/health`. These tests run the deployed hook as a
plain interpreter process with no site packages, against a local `/health`.
"""

from __future__ import annotations

import importlib.util
import json
import os
import socket
import stat
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from evermatter import hook_stamp, install_info
from evermatter import install_hook as hook_module
from evermatter._hooks import evermatter_retrieve_nudge as retrieve

PROMPT = "Please look at how the depot ledger reconciles and tell me what changed."
STALE = "999.0.0"


class _Health:
    """A local `/health` that answers with a settable release and counts its requests."""

    def __init__(self) -> None:
        self.version = STALE
        self.requests = 0
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802 - the http.server hook name
                outer.requests += 1
                # Like a common bot filter, refuse urllib's default user agent.
                if self.headers.get("User-Agent", "").startswith("Python-urllib"):
                    self.send_response(403)
                    self.end_headers()
                    return
                body = json.dumps({"status": "ok", "version": outer.version}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args) -> None:
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self._server.server_address[1]
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()


@pytest.fixture
def health():
    server = _Health()
    yield server
    server.close()


@pytest.fixture(autouse=True)
def _uv_tool_install(tmp_path, monkeypatch):
    """This test process looks like a uv tool install on a machine that hosts no managed service."""
    prefix = tmp_path / "uv-tool"
    prefix.mkdir()
    (prefix / "uv-receipt.toml").write_text(
        '[tool]\nrequirements = [{ name = "exomem", specifier = "==0.1.0" },'
        ' { name = "extra-pkg", specifier = ">=1" }]\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(sys, "prefix", str(prefix))
    monkeypatch.setattr(install_info, "_install_source", lambda: "wheel")
    monkeypatch.setenv("EVERMATTER_MANAGED_INSTALL_MANIFEST", str(tmp_path / "no-manifest.json"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)


def _install_profile(
    root: Path, name: str, port: int | None, hook_dir: Path | None = None, hook_home: Path | None = None
):
    """Install the hooks for one Claude profile; `port` registers Evermatter's HTTP server."""
    profile = root / name
    profile.mkdir(parents=True)
    if port is not None:
        registration = {"mcpServers": {"evermatter": {"type": "http", "url": f"http://127.0.0.1:{port}/mcp"}}}
        (profile / ".claude.json").write_text(json.dumps(registration), encoding="utf-8")
    hook_dir = hook_dir or profile / "hooks"
    settings = profile / "settings.json"
    report = hook_module.install_hook(
        hook_dir=hook_dir, settings_path=settings, client="claude", activation_mode="mcp", hook_home=hook_home
    )
    return profile, hook_dir, settings, report


def _run_hook(hook_dir: Path, profile: Path, session: str, **env: str) -> str:
    """The deployed hook as `python -I -S`: no site packages, so it can only use the standard library."""
    environment = {
        **os.environ,
        "HOME": os.environ["HOME"],
        "EVERMATTER_HOOK_CLIENT": "claude",
        **env,
    }
    for name in ("EVERMATTER_HOOK_HOME", "CLAUDE_PLUGIN_ROOT", "EVERMATTER_RETRIEVE_INJECT", "EVERMATTER_PROMINENCE"):
        environment.pop(name, None)
    environment.update(env)
    done = subprocess.run(
        [
            sys.executable, "-I", "-S", str(hook_dir / "evermatter_retrieve_nudge.py"),
            "--client", "claude", "--hook-home", str(profile), "--activation-mode", "mcp",
        ],
        input=json.dumps({"session_id": session, "prompt": PROMPT}),
        capture_output=True,
        text=True,
        env=environment,
        timeout=30,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    context = json.loads(done.stdout)["hookSpecificOutput"]["additionalContext"] if done.stdout.strip() else ""
    return "\n".join(line for line in context.splitlines() if "hooks out of date" in line)


def test_a_stale_hook_names_this_machines_exact_refresh(tmp_path, health):
    profile, hook_dir, settings, _ = _install_profile(tmp_path, "work", health.port)

    line = _run_hook(hook_dir, profile, "s1")

    installed = install_info.installed_version()
    assert line == (
        f"[Evermatter hooks out of date] The hooks in this profile are {installed} but the service "
        f"runs {STALE}. Tell the person once and give them this refresh: "
        f"uv tool install --force exomem=={STALE} --with 'extra-pkg>=1' && evermatter install-hook "
        f"--client claude --hook-dir {hook_dir} --settings {settings} "
        f"--activation-mode mcp --hook-home {profile}"
    )


def test_a_proxy_in_the_environment_does_not_hide_a_loopback_service(tmp_path, health):
    profile, hook_dir, _, _ = _install_profile(tmp_path, "work", health.port)

    line = _run_hook(hook_dir, profile, "s1", HTTP_PROXY="http://127.0.0.1:9", http_proxy="http://127.0.0.1:9")

    assert line.startswith("[Evermatter hooks out of date]")


def test_an_activation_mode_this_hook_does_not_know_is_still_restated(tmp_path, health):
    """A refresh that drops the mode would rewire the profile to another activation."""
    profile, hook_dir, _, _ = _install_profile(tmp_path, "work", health.port)
    stamp = hook_dir / hook_stamp.STAMP_NAME
    data = json.loads(stamp.read_text(encoding="utf-8"))
    for entry in data["profiles"].values():
        entry["activation_mode"] = "a-future-mode"
    stamp.write_text(json.dumps(data), encoding="utf-8")

    assert f"--activation-mode a-future-mode --hook-home {profile}" in _run_hook(hook_dir, profile, "s1")


def test_a_hook_that_matches_the_service_says_nothing(tmp_path, health):
    profile, hook_dir, _, _ = _install_profile(tmp_path, "work", health.port)
    health.version = install_info.installed_version()

    assert _run_hook(hook_dir, profile, "s1") == ""


def test_an_unreachable_service_says_nothing(tmp_path):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        closed_port = probe.getsockname()[1]
    profile, hook_dir, _, _ = _install_profile(tmp_path, "work", closed_port)

    assert _run_hook(hook_dir, profile, "s1") == ""


def test_a_profile_without_a_stamp_entry_says_nothing_and_asks_nothing(tmp_path, health):
    _, hook_dir, _, _ = _install_profile(tmp_path, "work", health.port)
    other = tmp_path / "never-installed"
    other.mkdir()

    assert _run_hook(hook_dir, other, "s1") == ""
    assert health.requests == 0


def test_the_plugin_copy_says_nothing_and_asks_nothing(tmp_path, health):
    profile, hook_dir, _, _ = _install_profile(tmp_path, "work", health.port)

    assert _run_hook(hook_dir, profile, "s1", CLAUDE_PLUGIN_ROOT=str(tmp_path)) == ""
    assert health.requests == 0


def test_the_service_is_asked_once_a_day_and_each_session_is_told_once(tmp_path, health):
    profile, hook_dir, _, _ = _install_profile(tmp_path, "work", health.port)

    first = _run_hook(hook_dir, profile, "s1")
    again = _run_hook(hook_dir, profile, "s1")
    second_session = _run_hook(hook_dir, profile, "s2")

    assert first and second_session == first
    assert again == ""
    assert health.requests == 1


def test_a_managed_host_is_refreshed_through_the_managed_cli_never_a_release_interpreter(
    tmp_path, health, monkeypatch
):
    manifest = tmp_path / "managed-install.json"
    manifest.write_text(json.dumps({"schema_version": 1, "service_version": STALE}), encoding="utf-8")
    monkeypatch.setenv("EVERMATTER_MANAGED_INSTALL_MANIFEST", str(manifest))
    # The managed upgrade runs `install-hook` from the release it just promoted, whose venv the
    # next upgrade prunes: a command that names it breaks once that release is gone.
    release_python = tmp_path / "service" / "releases" / ("a" * 32) / "bin" / "python"
    with monkeypatch.context() as at_install:
        at_install.setattr(sys, "executable", str(release_python))
        profile, hook_dir, settings, _ = _install_profile(tmp_path, "work", health.port)

    entry = json.loads((hook_dir / hook_stamp.STAMP_NAME).read_text())["profiles"][str(settings)]
    line = _run_hook(hook_dir, profile, "s1")

    assert entry["route"] == {"kind": "managed"}
    assert line.endswith(
        f"refresh: evermatter install-hook --client claude --hook-dir {hook_dir}"
        f" --settings {settings} --activation-mode mcp --hook-home {profile}"
    )
    assert "releases" not in line


def test_an_install_route_that_cannot_be_told_gets_the_refresh_and_the_install_docs(tmp_path, health, monkeypatch):
    monkeypatch.setattr(sys, "prefix", sys.base_prefix)  # a wheel outside a venv: no safe upgrade command
    profile, hook_dir, settings, _ = _install_profile(tmp_path, "work", health.port)

    line = _run_hook(hook_dir, profile, "s1")

    assert line.endswith(
        f"refresh: upgrade Evermatter as its install docs describe ({retrieve._INSTALL_DOCS_URL}), then "
        f"evermatter install-hook --client claude --hook-dir {hook_dir} --settings {settings}"
        f" --activation-mode mcp --hook-home {profile}"
    )


def test_a_uv_tool_with_receipt_settings_gets_no_command_that_would_drop_them(tmp_path):
    """`uv tool install --force` without them would move the tool to another interpreter or index."""
    prefix = Path(sys.prefix)
    receipt = prefix / "uv-receipt.toml"
    for extra in (
        'python = "3.11"\n',
        'constraints = [{ name = "numpy", specifier = "<2" }]\n',
        '[tool.options]\nindex-url = "https://mirror.example/simple"\n',
    ):
        receipt.write_text(
            '[tool]\nrequirements = [{ name = "exomem", specifier = "==0.1.0" }]\n' + extra, encoding="utf-8"
        )
        assert hook_stamp.detect_route()["kind"] == "unknown", extra


@pytest.mark.parametrize(
    ("in_venv", "has_pip", "kind"),
    [(True, True, "pip"), (False, True, "unknown"), (True, False, "unknown")],
)
def test_the_pip_route_is_offered_only_for_a_venv_that_has_pip(tmp_path, monkeypatch, in_venv, has_pip, kind):
    venv = tmp_path / "venv"
    venv.mkdir()
    monkeypatch.setattr(sys, "prefix", str(venv) if in_venv else sys.base_prefix)
    real_find_spec = importlib.util.find_spec
    monkeypatch.setattr(
        importlib.util, "find_spec", lambda name, *a: object() if name == "pip" and has_pip else real_find_spec(name, *a)
    )

    assert hook_stamp.detect_route()["kind"] == kind


def test_a_profile_bound_to_native_checkpoints_is_told_too(tmp_path, health):
    profile = tmp_path / "bound"
    profile.mkdir()
    (profile / ".claude.json").write_text(
        json.dumps({"mcpServers": {"evermatter": {"type": "http", "url": f"http://127.0.0.1:{health.port}/mcp"}}}),
        encoding="utf-8",
    )
    hook_module.install_hook(
        hook_dir=profile / "hooks",
        settings_path=profile / "settings.json",
        client="claude",
        activation_mode="mcp",
        refresh_bindings=("evermatter",),
    )
    environment = {**os.environ, "EVERMATTER_HOOK_CLIENT": "claude"}
    environment.pop("EVERMATTER_RETRIEVE_INJECT", None)
    done = subprocess.run(
        [
            sys.executable, "-I", "-S", str(profile / "hooks" / "evermatter_retrieve_nudge.py"),
            "--client", "claude", "--hook-home", str(profile), "--activation-mode", "mcp",
            "--refresh-event", "UserPromptSubmit",
        ],
        input=json.dumps({"hook_event_name": "UserPromptSubmit", "session_id": "s1", "prompt": PROMPT}),
        capture_output=True,
        text=True,
        env=environment,
        timeout=30,
        check=False,
    )

    assert "hooks out of date" in done.stdout


def test_a_state_that_cannot_be_saved_sends_no_request_on_any_prompt(tmp_path, health):
    profile, hook_dir, _, _ = _install_profile(tmp_path, "work", health.port)
    check = profile / ".cache" / "evermatter-nudge" / "stale_hooks_check.json"
    check.mkdir(parents=True)  # a directory where the state file belongs: it cannot be written

    lines = [_run_hook(hook_dir, profile, f"s{n}") for n in range(3)]

    assert lines == ["", "", ""]
    assert health.requests == 0


def _deployed_hook(hook_dir: Path, profile: Path, monkeypatch):
    """The deployed script as a module, so a test can hand `_stale_hooks_line` the clock it needs."""
    monkeypatch.setenv("EVERMATTER_HOOK_HOME", str(profile))
    monkeypatch.setenv("EVERMATTER_HOOK_CLIENT", "claude")
    monkeypatch.delenv("CLAUDE_PLUGIN_ROOT", raising=False)
    spec = importlib.util.spec_from_file_location("deployed_retrieve_hook", hook_dir / "evermatter_retrieve_nudge.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_a_check_with_no_time_left_sends_nothing_and_marks_nothing(tmp_path, health, monkeypatch):
    profile, hook_dir, _, _ = _install_profile(tmp_path, "work", health.port)
    hook = _deployed_hook(hook_dir, profile, monkeypatch)
    prompt = {"session_id": "s1", "prompt": PROMPT}

    # The retrieval ladder spent the hook's budget: the next prompt tries again.
    assert hook._stale_hooks_line(prompt, time.monotonic()) == ""
    assert health.requests == 0
    assert not (profile / ".cache" / "evermatter-nudge" / "stale_hooks_check.json").exists()

    assert hook._stale_hooks_line(prompt, time.monotonic() + 8, max_chars=32) == ""
    assert "hooks out of date" in hook._stale_hooks_line(prompt, time.monotonic() + 8)
    assert hook._stale_hooks_line(prompt, time.monotonic() + 8) == ""  # told once


def test_a_session_that_prompts_during_another_sessions_request_still_gets_its_line(tmp_path, health, monkeypatch):
    profile, hook_dir, _, _ = _install_profile(tmp_path, "work", health.port)
    hook = _deployed_hook(hook_dir, profile, monkeypatch)
    first, second = {"session_id": "s1", "prompt": PROMPT}, {"session_id": "s2", "prompt": PROMPT}
    requests, during = [], []

    def get_while_a_second_session_prompts(url):
        requests.append(url)
        during.append(hook._stale_hooks_line(second, time.monotonic() + 8))
        return STALE

    with monkeypatch.context() as in_flight:
        in_flight.setattr(hook, "_read_service_version", get_while_a_second_session_prompts)
        assert "hooks out of date" in hook._stale_hooks_line(first, time.monotonic() + 8)

    assert during == [""] and len(requests) == 1  # silent while the request runs, and sends none of its own
    assert "hooks out of date" in hook._stale_hooks_line(second, time.monotonic() + 8)
    assert health.requests == 0  # it read the finished check


class _HookKilled(BaseException):
    """The hook process dies mid-request: nothing after the GET runs, and no handler catches it."""


def test_a_request_that_never_finished_is_not_a_cached_failure(tmp_path, health, monkeypatch):
    profile, hook_dir, _, _ = _install_profile(tmp_path, "work", health.port)
    hook = _deployed_hook(hook_dir, profile, monkeypatch)
    first, second = {"session_id": "s1", "prompt": PROMPT}, {"session_id": "s2", "prompt": PROMPT}
    during = []

    def killed_while_a_second_session_prompts(url):
        during.append(hook._stale_hooks_line(second, time.monotonic() + 8))
        raise _HookKilled

    with monkeypatch.context() as in_flight, pytest.raises(_HookKilled):
        in_flight.setattr(hook, "_read_service_version", killed_while_a_second_session_prompts)
        hook._stale_hooks_line(first, time.monotonic() + 8)

    assert during == [""]
    assert hook._stale_hooks_line(second, time.monotonic() + 8) == ""  # the attempt may still be running
    assert health.requests == 0
    state = profile / ".cache" / "evermatter-nudge" / "stale_hooks_check.json"
    record = json.loads(state.read_text())
    record["attempt_at"] -= 3600  # long enough ago that the hook was killed, not slow
    state.write_text(json.dumps(record))

    assert "hooks out of date" in hook._stale_hooks_line(second, time.monotonic() + 8)
    assert health.requests == 1


def test_a_hook_home_that_is_not_the_settings_directory_still_finds_its_entry(tmp_path, health):
    hook_home = tmp_path / "shared-home"
    hook_home.mkdir()
    _, hook_dir, settings, _ = _install_profile(tmp_path, "work", health.port, hook_home=hook_home)

    line = _run_hook(hook_dir, hook_home, "s1")

    assert f"--settings {settings} --activation-mode mcp --hook-home {hook_home}" in line


# --- the stamp `install-hook` writes ---------------------------------------------


def test_each_settings_file_gets_its_own_entry_with_its_route_and_service(tmp_path, health):
    shared = tmp_path / "shared-hooks"
    _, _, work_settings, _ = _install_profile(tmp_path, "work", health.port, hook_dir=shared)
    _, _, home_settings, _ = _install_profile(tmp_path, "home", None, hook_dir=shared)
    # A later install for one profile refreshes its entry and leaves the other's alone.
    again = hook_module.install_hook(
        hook_dir=shared, settings_path=work_settings, client="claude", activation_mode="mcp"
    )
    assert again["stamp"] == {"written": True, "warning": None}

    stamp = json.loads((shared / hook_stamp.STAMP_NAME).read_text(encoding="utf-8"))
    entries = stamp["profiles"]
    assert set(entries) == {str(work_settings), str(home_settings)}
    work, home = entries[str(work_settings)], entries[str(home_settings)]
    assert work["version"] == install_info.installed_version()
    assert work["health_url"] == f"http://127.0.0.1:{health.port}/health"
    assert work["route"] == {
        "kind": "uv-tool",
        "package": "exomem",
        "extras": [],
        "with": ["extra-pkg>=1"],
    }
    assert (work["hook_dir"], work["settings"]) == (str(shared), str(work_settings))
    assert "health_url" not in home  # that profile registers no Evermatter server
    if os.name != "nt":  # Windows has no POSIX file modes
        assert stat.S_IMODE((shared / hook_stamp.STAMP_NAME).stat().st_mode) == 0o600


def test_the_registration_comes_from_the_named_profile_not_the_callers(tmp_path, health, monkeypatch):
    other = tmp_path / "callers-profile"
    other.mkdir()
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(other))
    (other / ".claude.json").write_text(
        json.dumps({"mcpServers": {"evermatter": {"type": "http", "url": "https://wrong.example/mcp"}}}),
        encoding="utf-8",
    )

    _, hook_dir, settings, _ = _install_profile(tmp_path, "work", health.port)

    entry = json.loads((hook_dir / hook_stamp.STAMP_NAME).read_text(encoding="utf-8"))["profiles"][str(settings)]
    assert entry["health_url"] == f"http://127.0.0.1:{health.port}/health"


def test_a_stamp_that_cannot_be_written_warns_and_the_install_succeeds(tmp_path):
    profile = tmp_path / "work"
    (profile / "hooks" / hook_stamp.STAMP_NAME).mkdir(parents=True)

    report = hook_module.install_hook(
        hook_dir=profile / "hooks",
        settings_path=profile / "settings.json",
        client="claude",
        activation_mode="mcp",
    )

    assert report["wired"] is True
    assert report["stamp"]["written"] is False
    assert hook_stamp.STAMP_NAME in report["stamp"]["warning"]


def test_the_all_clients_install_shows_a_stamp_warning_instead_of_dropping_it(tmp_path, monkeypatch, capsys):
    from evermatter.__main__ import main

    shared = tmp_path / "shared"
    (shared / "hooks" / hook_stamp.STAMP_NAME).mkdir(parents=True)
    monkeypatch.setenv("EVERMATTER_HOOK_HOME", str(shared))

    assert main(["install-hook", "--client", "all"]) == 0

    assert hook_stamp.STAMP_NAME in capsys.readouterr().err


def test_releases_compare_as_numbers_and_an_unordered_one_stays_silent():
    assert retrieve._is_older("0.9.0", "0.10.0")  # a string compare says 0.9.0 is newer
    assert retrieve._is_older("0.209", "0.209.1")
    assert not retrieve._is_older("0.214.0", "0.214.0")
    assert not retrieve._is_older("0.214.0", "0.214.0.dev3+local")
    assert not retrieve._is_older("0.215.0", "0.214.0")


def test_the_hook_reads_the_stamp_name_the_installer_writes():
    assert retrieve._STAMP_NAME == hook_stamp.STAMP_NAME
    assert retrieve._STAMP_MAX_BYTES == hook_stamp.STAMP_MAX_BYTES
